# news-daily

通过 Google News RSS 聚合 8 家媒体的新闻标题：路透社、彭博社、华尔街日报、金融时报、CNBC、南华早报、MarketWatch、雅虎财经。

## 日常阅读

- [最新新闻](news.md)：中文标题为主，附英文原题和原文链接；默认只收录发布于最近 24 小时的新闻，各媒体按发布时间倒序排列，最多 15 条。
- [按日期查看归档](archive/README.md)：按北京时间日期保存，同一天的早晚抓取累计合并，按文章链接去重；归档每家可超过 15 条。
- [结构化数据](news.json)：适合后续接入个人阅读工具。

每天计划在北京时间 8:00 和 20:00 自动抓取。GitHub Actions 调度可能延迟，请以新闻文件顶部的实际更新时间为准。

归档路径为 `archive/YYYY/MM/YYYY-MM-DD.md` 和同名 JSON。归档日期表示抓取日期，文章本身可能发表于前一天；归档从启用此功能后的首次成功运行开始，不自动补齐过去日期。首次运行前，归档链接尚不可用。

## 在自己的账号启用

1. Fork 本仓库，在自己的仓库中打开 **Actions**，启用工作流。
2. 选择 **每日新闻抓取**，点击 **Run workflow**，保留 `hours=24` 即可。手动运行可将范围调整为 1–168 小时，定时运行固定使用 24 小时。
3. 运行后检查 `news.md` 的更新时间和 `archive/README.md`。不需要自行添加新闻 API Key 或个人令牌，工作流使用 GitHub 自动提供的仓库令牌提交新闻。

## 时间与故障处理

- 在全部 RSS 条目中过滤后再排序、截取，排除过期、未来、缺少发布时间或时区的条目。
- Markdown 显示北京时间；JSON 的抓取时间和筛选边界使用带时区的 ISO 时间。
- 单个媒体失败时，保留其仍在时间范围内的旧条目，并在 Markdown 和 JSON 中标注失败；该媒体上次成功时间记录在 `last_successful`。
- 对 429、503 等临时错误最多尝试 3 次，并遵守服务端的短期 `Retry-After` 等待；等待超过 30 秒时留待下一次运行，避免持续请求。
- 如果所有媒体都未获得符合时间条件的新闻，运行失败并保留全部旧文件；请根据失败日志检查网络和 RSS。
- `news.json` 保留原有 `updated`、`sources`、`articles` 字段，并增加时间范围、源状态等信息。

标题和 RSS 的 `summary` 字段不代表已读取新闻正文；阅读文章时仍需打开原链接。

## 中文标题

每次运行自动将新增标题翻译为简体中文，最新新闻和当天归档同步显示中文，并在下方保留英文原题。中文标题是机器翻译，专有名词和财经术语请结合原题核对。

默认使用 Google Translate 的公开网页接口，无需配置 API Key；这不是有稳定性承诺的官方 Cloud Translation API。按行批量请求，响应行数不符时拒绝分配译文，避免标题错配。翻译不可用或超过两分钟预算时继续输出英文，新闻抓取和归档正常完成，下次运行再试。

成功译文按原题内容保存在 `translations/zh-CN.json`，相同标题跨媒体、跨日期复用；失败结果不缓存。`news.json` 的 `title` 继续保存 RSS 原题，新增 `title_cn` 字段保存中文译题，顶层 `translation` 记录翻译覆盖数量。

## 本地运行

需要 Python 3.11 或更高版本，以及能访问 Google News 的网络。

```bash
python -m pip install -r requirements.txt
python fetch_news.py
python fetch_news.py --hours 48 --output-dir ./preview
python fetch_news.py --no-translate
python -m unittest discover -s tests -v
```

新闻源和每次抓取条数分别在 `fetch_news.py` 的 `SOURCES`、`MAX_ARTICLES` 中配置；自动运行时间在 `.github/workflows/daily-news.yml` 中配置。
