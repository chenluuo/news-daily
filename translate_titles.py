"""为公开新闻标题提供简体中文机器翻译，并复用已成功的结果。"""
import hashlib
import json
import re
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from offline_translate import translate_offline

GOOGLE = "Google Translate"
OFFLINE = "Argos OPUS-MT"
BATCH_SIZE = 8
MAX_BATCH_CHARACTERS = 1800
TRANSLATION_BUDGET_SECONDS = 120


def clean_title(title, source):
    original = " ".join(title.split())
    body, separator, suffix = original.rpartition(" - ")
    if body and separator and suffix in {
        source.get("name"), source.get("name_cn"), "Bloomberg.com", "WSJ"
    }:
        return body
    return original


def translate_batch(titles):
    """按行批量翻译；行数不匹配时拒绝分配，避免译文串到其他新闻。"""
    query = urlencode({
        "client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t",
        "q": "\n".join(titles),
    })
    request = Request(
        "https://translate.googleapis.com/translate_a/single?" + query,
        headers={"User-Agent": "news-daily/1.0"},
    )
    with urlopen(request, timeout=10) as response:
        payload = json.load(response)
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], list):
        raise ValueError("翻译响应格式不正确")
    if any(not isinstance(segment, list) or not segment or not isinstance(segment[0], str)
           for segment in payload[0]):
        raise ValueError("翻译响应格式不正确")
    try:
        translated = "".join(segment[0] for segment in payload[0] if segment[0]).splitlines()
    except (IndexError, KeyError, TypeError) as exc:
        raise ValueError("翻译响应格式不正确") from exc
    translated = [line.strip() for line in translated]
    if len(translated) != len(titles) or not all(translated):
        raise ValueError("翻译结果的行数与标题数不一致")
    return translated


def title_key(title):
    return hashlib.sha256(title.encode("utf-8")).hexdigest()


def is_chinese(value):
    return isinstance(value, str) and re.search(r"[\u4e00-\u9fff]", value) is not None


class TitleTranslator:
    def __init__(self, cache=None, model_path=None):
        self.model_path = model_path
        cache = cache if isinstance(cache, dict) else {}
        entries = cache.get("entries", {}) if cache.get("language") == "zh-CN" else {}
        self.entries = dict(entries) if isinstance(entries, dict) else {}

    def cached(self, original):
        entry = self.entries.get(title_key(original), {})
        if isinstance(entry, dict) and entry.get("original") == original:
            translated = entry.get("translated")
            if is_chinese(translated):
                return translated
        return None

    def _save(self, titles, results, provider):
        if len(titles) != len(results):
            raise ValueError("翻译结果数量不匹配")
        for title, result in zip(titles, results):
            if is_chinese(result):
                self.entries[title_key(title)] = {
                    "original": title, "translated": result.strip(), "provider": provider,
                }

    def enrich(self, *documents):
        pending = {}
        for document in documents:
            for source in document["sources"].values():
                for article in source["articles"]:
                    original = clean_title(article["title"], source)
                    pending.setdefault(original, []).append(article)
        missing = [title for title in pending if not self.cached(title)]
        deadline = time.monotonic() + TRANSLATION_BUDGET_SECONDS
        offset = 0
        while offset < len(missing) and time.monotonic() < deadline:
            batch = []
            characters = 0
            for title in missing[offset:offset + BATCH_SIZE]:
                if batch and characters + len(title) + 1 > MAX_BATCH_CHARACTERS:
                    break
                batch.append(title)
                characters += len(title) + 1
            try:
                self._save(batch, translate_batch(batch), GOOGLE)
            except Exception as exc:
                print(f"  Google 翻译中断：{exc}", file=sys.stderr)
                break
            offset += len(batch)
            if offset < len(missing):
                time.sleep(0.25)
        remaining = [title for title in missing if not self.cached(title)]
        if remaining and self.model_path:
            print(f"尝试离线翻译剩余 {len(remaining)} 个标题", flush=True)
            try:
                self._save(remaining, translate_offline(remaining, self.model_path), OFFLINE)
            except Exception as exc:
                print(f"  离线翻译失败：{exc}", file=sys.stderr)
        failed = sum(not self.cached(title) for title in remaining)
        new_count = len(missing) - failed
        for original, articles in pending.items():
            chinese = self.cached(original)
            for article in articles:
                if chinese:
                    article["title_cn"] = chinese
                else:
                    article.pop("title_cn", None)
        for document in documents:
            articles = [a for s in document["sources"].values() for a in s["articles"]]
            count = sum(bool(a.get("title_cn")) for a in articles)
            providers = {
                self.entries[title_key(clean_title(a["title"], source))].get("provider", GOOGLE)
                for source in document["sources"].values() for a in source["articles"] if a.get("title_cn")
            }
            document["translation"] = {
                "provider": " + ".join(sorted(providers)) or GOOGLE, "language": "zh-CN",
                "translated": count, "total": len(articles), "failed": len(articles) - count,
            }
        print(f"中文标题：复用 {len(pending) - len(missing)} 条，新翻译 {new_count} 条，待重试 {failed} 条", flush=True)

    def cache_data(self):
        return {"version": 1, "language": "zh-CN", "entries": self.entries}
