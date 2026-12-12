#!/usr/bin/env python3
"""
通过 Google News RSS 聚合财经新闻，过滤发布时间并按北京时间日期归档。
"""
import argparse
import copy
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import escape
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

import feedparser

from translate_titles import TitleTranslator, clean_title

# ========== 新闻源配置 ==========
SOURCES = {
    "reuters": {
        "name": "Reuters",
        "name_cn": "路透社",
        "rss": "https://news.google.com/rss/search?q=site:reuters.com&hl=en-US&gl=US&ceid=US:en",
    },
    "bloomberg": {
        "name": "Bloomberg",
        "name_cn": "彭博社",
        "rss": "https://news.google.com/rss/search?q=site:bloomberg.com&hl=en-US&gl=US&ceid=US:en",
    },
    "wsj": {
        "name": "Wall Street Journal",
        "name_cn": "华尔街日报",
        "rss": "https://news.google.com/rss/search?q=site:wsj.com&hl=en-US&gl=US&ceid=US:en",
    },
    "ft": {
        "name": "Financial Times",
        "name_cn": "金融时报",
        "rss": "https://news.google.com/rss/search?q=site:ft.com&hl=en-US&gl=US&ceid=US:en",
    },
    "cnbc": {
        "name": "CNBC",
        "name_cn": "CNBC",
        "rss": "https://news.google.com/rss/search?q=site:cnbc.com&hl=en-US&gl=US&ceid=US:en",
    },
    "scmp": {
        "name": "South China Morning Post",
        "name_cn": "南华早报",
        "rss": "https://news.google.com/rss/search?q=site:scmp.com&hl=en-US&gl=US&ceid=US:en",
    },
    "marketwatch": {
        "name": "MarketWatch",
        "name_cn": "MarketWatch",
        "rss": "https://news.google.com/rss/search?q=site:marketwatch.com&hl=en-US&gl=US&ceid=US:en",
    },
    "yahoofinance": {
        "name": "Yahoo Finance",
        "name_cn": "雅虎财经",
        "rss": "https://news.google.com/rss/search?q=site:finance.yahoo.com&hl=en-US&gl=US&ceid=US:en",
    },
}

OUTPUT_DIR = Path(__file__).parent
MAX_ARTICLES = 15
BEIJING = timezone(timedelta(hours=8))
REQUEST_ATTEMPTS = 3


def download_feed(request):
    """对临时网络错误有限重试；较长的限流等待交给下一次定时运行。"""
    for attempt in range(REQUEST_ATTEMPTS):
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except (HTTPError, URLError, TimeoutError) as exc:
            if isinstance(exc, HTTPError) and exc.code not in {408, 429, 500, 502, 503, 504}:
                raise
            if attempt == REQUEST_ATTEMPTS - 1:
                raise
            delay = 2 ** (attempt + 1)
            retry_after = exc.headers.get("Retry-After") if isinstance(exc, HTTPError) and exc.headers else None
            if retry_after:
                try:
                    delay = max(delay, int(retry_after))
                except ValueError:
                    try:
                        delay = max(delay, (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds())
                    except (TypeError, ValueError, OverflowError):
                        pass
            if delay > 30:
                raise
            print(f"  临时请求错误，{delay:.0f} 秒后重试（{attempt + 2}/{REQUEST_ATTEMPTS}）", flush=True)
            time.sleep(delay)


def publication_time(value):
    """兼容 RSS 的 RFC 2822 时间和已保存的 ISO 时间，统一成 UTC。"""
    if not value:
        raise ValueError("缺少发布时间")
    try:
        result = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("发布时间缺少时区")
    return result.astimezone(timezone.utc)


def select_recent(articles, now, hours, limit=MAX_ARTICLES):
    """先过滤全部条目，再排序和截取，避免旧条目挤占名额。"""
    cutoff = now - timedelta(hours=hours)
    by_url = {}
    for article in articles:
        try:
            published = publication_time(article.get("published", ""))
        except (TypeError, ValueError, OverflowError):
            continue
        url = article.get("url", "").strip()
        if not url or not article.get("title", "").strip():
            continue
        if not cutoff <= published <= now:
            continue
        candidate = dict(article, url=url)
        previous = by_url.get(url)
        if previous is None or published > publication_time(previous["published"]):
            by_url[url] = candidate
    ordered = sorted(
        by_url.values(), key=lambda a: publication_time(a["published"]), reverse=True
    )
    return ordered[:limit]


def fetch_source(config, now, hours):
    print(f"  正在抓取 {config['name_cn']}...")
    # 服务端限制召回范围；精确的时间判断仍由 select_recent 完成。
    parts = urlsplit(config["rss"])
    query = dict(parse_qsl(parts.query))
    query["q"] = f"{query.get('q', '')} when:{hours}h".strip()
    url = urlunsplit(parts._replace(query=urlencode(query)))
    request = Request(url, headers={"User-Agent": "news-daily/1.0"})
    feed = feedparser.parse(download_feed(request))
    if feed.bozo or not feed.version:
        raise ValueError(f"无效的 RSS: {feed.get('bozo_exception', '无法识别格式')}")
    articles = [
        {
            "title": entry.get("title", ""),
            "url": entry.get("link", ""),
            "published": entry.get("published", ""),
            "summary": entry.get("summary", ""),
        }
        for entry in feed.entries
    ]
    recent = select_recent(articles, now, hours)
    print(f"  {config['name_cn']}: RSS {len(articles)} 条，保留 {len(recent)} 条")
    return recent


def generate_markdown(data, archive=False):
    updated = datetime.fromisoformat(data["updated"]).astimezone(BEIJING)
    if archive:
        heading = f"# 📰 {data['archive_date']} 财经新闻归档"
        scope = "> 本日累计收录；每次抓取仅纳入当时最近 " + str(data["window_hours"]) + " 小时的新闻。"
        navigation = "[最新新闻](../../../news.md) · [全部归档](../../README.md)"
    else:
        heading = "# 📰 每日财经新闻"
        scope = f"> 仅显示发布于最近 {data['window_hours']} 小时的新闻，按发布时间倒序排列。"
        navigation = "[按日期查看历史归档](archive/README.md)"
    lines = [
        heading,
        f"**更新时间：{updated:%Y-%m-%d %H:%M}（北京时间）**",
        "",
        scope,
        "> 来源：" + " · ".join(source["name_cn"] for source in data["sources"].values()),
        "",
        navigation,
        "",
    ]
    if data.get("translation"):
        translated = data["translation"]
        lines.extend([
            f"> 中文标题为机器翻译，附英文原题。本页已翻译 {translated['translated']}/{translated['total']} 条；未译条目保留英文。",
            "",
        ])
    for source in data["sources"].values():
        lines.extend([f"## {source['name_cn']} ({source['name']})", ""])
        if source["status"] == "error":
            lines.extend(["> ⚠️ 本次抓取失败；保留仍在时间范围内的旧数据。", ""])
        if not source["articles"]:
            lines.extend(["> 本次没有符合时间条件的新闻。", ""])
        for index, article in enumerate(source["articles"], 1):
            original = clean_title(article["title"], source)
            title = escape(article.get("title_cn") or original, quote=False)
            title = title.replace("[", r"\[").replace("]", r"\]")
            published = publication_time(article["published"]).astimezone(BEIJING)
            lines.append(f"{index}. [{title}]({article['url']}) — {published:%m-%d %H:%M}")
            if article.get("title_cn"):
                original = escape(original, quote=False).replace("[", r"\[").replace("]", r"\]")
                lines.append(f"   <br>英文原题：{original}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def merge_archive(previous, latest):
    """同一北京日期累计合并，不因第二次抓取而丢失早间新闻。"""
    merged = copy.deepcopy(latest)
    merged["first_updated"] = previous.get("first_updated", previous.get("updated", latest["updated"]))
    for key, source in merged["sources"].items():
        articles = {}
        for article in previous.get("sources", {}).get(key, {}).get("articles", []):
            articles[article["url"]] = article
        for article in source["articles"]:
            articles[article["url"]] = article
        source["articles"] = sorted(
            articles.values(), key=lambda a: publication_time(a["published"]), reverse=True
        )
        source["count"] = len(source["articles"])
    return merged


def read_json(path):
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def write_outputs(data, output_dir, translate=False):
    day = data["archive_date"]
    archive_dir = output_dir / "archive"
    daily_path = archive_dir / day[:4] / day[5:7] / f"{day}.json"
    archive = merge_archive(read_json(daily_path), data)
    translator = None
    cache_path = output_dir / "translations" / "zh-CN.json"
    if translate:
        try:
            cache = read_json(cache_path)
        except (OSError, ValueError):
            print("  翻译缓存无法读取，本次重新生成", file=sys.stderr)
            cache = {}
        translator = TitleTranslator(cache, model_path=os.environ.get("NEWS_TRANSLATION_MODEL"))
        translator.enrich(archive, data)
    # 先完成所有读取、合并和渲染，避免解析失败后改写最新文件。
    latest_md = generate_markdown(data)
    daily_md = generate_markdown(archive, archive=True)
    json_text = lambda value: json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    atomic_write(daily_path, json_text(archive))
    atomic_write(daily_path.with_suffix(".md"), daily_md)
    days = sorted(archive_dir.glob("*/*/????-??-??.json"), reverse=True)
    index = ["# 财经新闻日期归档", "", "日期采用北京时间；同日多次抓取累计合并。", "",
             "[返回最新新闻](../news.md)", ""]
    for path in days:
        relative = path.relative_to(archive_dir).as_posix()
        index.append(f"- [{path.stem}]({relative[:-5]}.md) · [JSON]({relative})")
    atomic_write(archive_dir / "README.md", "\n".join(index) + "\n")
    if translator:
        atomic_write(cache_path, json_text(translator.cache_data()))
    atomic_write(output_dir / "news.json", json_text(data))
    atomic_write(output_dir / "news.md", latest_md)


def run(now, hours=24, output_dir=OUTPUT_DIR, translate=True):
    previous = read_json(output_dir / "news.json")
    data = {
        "updated": now.isoformat(),
        "timezone": "Asia/Shanghai",
        "archive_date": now.astimezone(BEIJING).date().isoformat(),
        "window_hours": hours,
        "window_start": (now - timedelta(hours=hours)).isoformat(),
        "sources": {},
    }
    fresh_count = 0
    for key, config in SOURCES.items():
        old_source = previous.get("sources", {}).get(key, {})
        try:
            articles = fetch_source(config, now, hours)
            fresh_count += len(articles)
            status, error, last_successful = "ok", None, now.isoformat()
        except Exception as exc:
            print(f"  抓取失败 {config['name_cn']}: {exc}", file=sys.stderr)
            articles = select_recent(old_source.get("articles", []), now, hours)
            status, error = "error", str(exc)
            last_successful = old_source.get("last_successful", previous.get("updated"))
        data["sources"][key] = {
            "name": config["name"],
            "name_cn": config["name_cn"],
            "status": status,
            "error": error,
            "last_successful": last_successful,
            "count": len(articles),
            "articles": articles,
        }
    if fresh_count == 0:
        raise RuntimeError("本次未抓取到任何符合时间条件的新闻，保留原有文件和归档")
    write_outputs(data, output_dir, translate=translate)
    print(f"完成：新抓取 {fresh_count} 条，归档日期 {data['archive_date']}")
    return data


def main():
    parser = argparse.ArgumentParser(description="抓取最近一段时间的财经新闻并按北京日期归档")
    parser.add_argument("--hours", type=int, default=24, help="发布时间范围，默认 24 小时")
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR, help="输出目录")
    parser.add_argument("--no-translate", action="store_true", help="跳过中文标题翻译")
    args = parser.parse_args()
    if not 1 <= args.hours <= 168:
        parser.error("--hours 必须在 1 到 168 之间")
    try:
        run(datetime.now(timezone.utc), args.hours, args.output_dir, translate=not args.no_translate)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
