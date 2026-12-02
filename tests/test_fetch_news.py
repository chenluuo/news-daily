import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

import fetch_news as news


NOW = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)
CONFIG = {"name": "Example", "name_cn": "示例", "rss": "https://example.com/rss?q=site:example.com"}


def article(name, age=1, now=NOW):
    return {
        "title": name,
        "url": f"https://example.com/{name}",
        "published": (now - timedelta(hours=age)).isoformat(),
        "summary": name,
    }


class TimeFilterTests(unittest.TestCase):
    def test_exact_boundaries_future_missing_and_naive_dates(self):
        records = [article("old", 24.001), article("boundary", 24),
                   article("new", 0), article("future", -0.001),
                   dict(article("missing"), published=""),
                   dict(article("naive"), published="2026-12-01T23:00:00")]
        self.assertEqual([a["title"] for a in news.select_recent(records, NOW, 24)],
                         ["new", "boundary"])

    def test_rss_date_with_offset(self):
        self.assertEqual(news.publication_time("Wed, 02 Dec 2026 08:00:00 +0800"), NOW)

    def test_filter_before_limit_and_sort_before_limit(self):
        records = [article(f"old-{i}", 48) for i in range(20)]
        records += [article(f"recent-{i}", 20 - i) for i in range(20)]
        result = news.select_recent(records, NOW, 24)
        self.assertEqual(len(result), 15)
        self.assertEqual(result[0]["title"], "recent-19")
        self.assertEqual(result[-1]["title"], "recent-5")

    def test_duplicates_use_latest_version(self):
        record = article("same", 2)
        updated = dict(record, published=article("unused", 1)["published"])
        self.assertEqual(news.select_recent([record, updated], NOW, 24), [updated])

    def test_custom_window(self):
        self.assertEqual(news.select_recent([article("a", 12)], NOW, 6), [])

    def test_real_rss_parser_and_server_query(self):
        xml = b'''<?xml version="1.0"?><rss version="2.0"><channel>
        <title>Example</title><link>https://example.com</link><description>News</description>
        <item><title>News</title><link>https://example.com/news</link>
        <pubDate>Tue, 01 Dec 2026 23:00:00 GMT</pubDate></item></channel></rss>'''
        with patch.object(news, "urlopen") as opener:
            opener.return_value.__enter__.return_value.read.return_value = xml
            result = news.fetch_source(CONFIG, NOW, 24)
            self.assertEqual(len(result), 1)
            self.assertIn("when%3A24h", opener.call_args.args[0].full_url)
            self.assertEqual(opener.call_args.kwargs["timeout"], 20)

    def test_invalid_rss_is_failure(self):
        with patch.object(news, "urlopen") as opener:
            opener.return_value.__enter__.return_value.read.return_value = b"<html>Error</html>"
            with self.assertRaises(ValueError):
                news.fetch_source(CONFIG, NOW, 24)


class RetryTests(unittest.TestCase):
    def test_temporary_error_retries_and_recovers(self):
        error = HTTPError("https://example.com", 503, "unavailable", {}, None)
        with patch.object(news, "urlopen") as opener, patch.object(news.time, "sleep") as sleep:
            response = opener.return_value
            response.__enter__.return_value.read.return_value = b"rss"
            opener.side_effect = [error, response]
            self.assertEqual(news.download_feed(Request("https://example.com")), b"rss")
            self.assertEqual(opener.call_count, 2)
            sleep.assert_called_once_with(2)

    def test_exhausted_retries_fail(self):
        with patch.object(news, "urlopen", side_effect=TimeoutError("offline")) as opener, patch.object(news.time, "sleep") as sleep:
            with self.assertRaises(TimeoutError):
                news.download_feed(Request("https://example.com"))
            self.assertEqual(opener.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])

    def test_permanent_error_does_not_retry(self):
        error = HTTPError("https://example.com", 404, "missing", {}, None)
        with patch.object(news, "urlopen", side_effect=error) as opener, patch.object(news.time, "sleep") as sleep:
            with self.assertRaises(HTTPError):
                news.download_feed(Request("https://example.com"))
            self.assertEqual(opener.call_count, 1)
            sleep.assert_not_called()

    def test_retry_after_is_respected(self):
        error = HTTPError("https://example.com", 429, "limited", {"Retry-After": "5"}, None)
        with patch.object(news, "urlopen") as opener, patch.object(news.time, "sleep") as sleep:
            response = opener.return_value
            response.__enter__.return_value.read.return_value = b"rss"
            opener.side_effect = [error, response]
            self.assertEqual(news.download_feed(Request("https://example.com")), b"rss")
            sleep.assert_called_once_with(5)

    def test_long_retry_after_preserves_limit(self):
        error = HTTPError("https://example.com", 429, "limited", {"Retry-After": "60"}, None)
        with patch.object(news, "urlopen", side_effect=error) as opener, patch.object(news.time, "sleep") as sleep:
            with self.assertRaises(HTTPError):
                news.download_feed(Request("https://example.com"))
            self.assertEqual(opener.call_count, 1)
            sleep.assert_not_called()


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.sources = patch.object(news, "SOURCES", {"example": CONFIG})
        self.sources.start()
        self.addCleanup(self.sources.stop)
        self.addCleanup(self.temporary.cleanup)

    def run_with(self, records, now=NOW):
        with patch.object(news, "fetch_source", return_value=records):
            return news.run(now, output_dir=self.root, translate=False)

    def test_same_day_accumulates_and_deduplicates(self):
        first = article("morning")
        self.run_with([first])
        evening = NOW + timedelta(hours=12)
        second = article("evening", now=evening)
        self.run_with([second, first], evening)
        self.run_with([second], evening + timedelta(minutes=1))
        archived = json.loads((self.root / "archive/2026/12/2026-12-02.json").read_text(encoding="utf-8"))
        self.assertEqual(archived["sources"]["example"]["count"], 2)
        self.assertEqual(archived["first_updated"], NOW.isoformat())
        latest = json.loads((self.root / "news.json").read_text(encoding="utf-8"))
        self.assertEqual(latest["sources"]["example"]["count"], 1)

    def test_beijing_midnight_creates_new_day_without_changing_previous(self):
        before = NOW + timedelta(hours=15, minutes=59)
        self.run_with([article("before", now=before)], before)
        old = self.root / "archive/2026/12/2026-12-02.json"
        old_bytes = old.read_bytes()
        after = before + timedelta(minutes=2)
        self.run_with([article("after", now=after)], after)
        self.assertTrue((self.root / "archive/2026/12/2026-12-03.md").exists())
        self.assertEqual(old.read_bytes(), old_bytes)
        index = (self.root / "archive/README.md").read_text(encoding="utf-8")
        self.assertLess(index.index("2026-12-03"), index.index("2026-12-02"))

    def test_total_failure_or_empty_result_preserves_every_file(self):
        self.run_with([article("saved")])
        before = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        for response in ([], TimeoutError("network timeout")):
            options = {"side_effect": response} if isinstance(response, Exception) else {"return_value": response}
            with patch.object(news, "fetch_source", **options):
                with self.assertRaises(RuntimeError):
                    news.run(NOW + timedelta(hours=1), output_dir=self.root, translate=False)
            after = {p.relative_to(self.root): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
            self.assertEqual(after, before)

    def test_partial_failure_retains_only_recent_old_articles_and_marks_source(self):
        self.run_with([article("recent", 1), article("will-expire", 23)])
        sources = {"example": CONFIG, "other": dict(CONFIG, name="Other")}
        with patch.object(news, "SOURCES", sources), patch.object(news, "fetch_source", side_effect=[
            TimeoutError("offline"), [article("other", now=NOW + timedelta(hours=2))]
        ]):
            result = news.run(NOW + timedelta(hours=2), output_dir=self.root, translate=False)
        source = result["sources"]["example"]
        self.assertEqual(source["status"], "error")
        self.assertEqual(source["last_successful"], NOW.isoformat())
        self.assertEqual([a["title"] for a in source["articles"]], ["recent"])

    def test_archive_can_exceed_latest_per_source_limit(self):
        morning = [article(f"morning-{i}") for i in range(15)]
        self.run_with(morning)
        self.run_with([article(f"evening-{i}") for i in range(15)], NOW + timedelta(hours=12))
        archive = json.loads((self.root / "archive/2026/12/2026-12-02.json").read_text(encoding="utf-8"))
        self.assertEqual(archive["sources"]["example"]["count"], 30)

    def test_markdown_and_index_links_resolve(self):
        self.run_with([article("title - with hyphen - Example")])
        daily = self.root / "archive/2026/12/2026-12-02.md"
        text = daily.read_text(encoding="utf-8")
        self.assertIn("title - with hyphen]", text)
        self.assertIn("北京时间", text)
        for target in ("../../../news.md", "../../README.md"):
            self.assertTrue((daily.parent / target).resolve().is_file())

    def test_cli_failure_returns_nonzero(self):
        with patch.object(news, "run", side_effect=RuntimeError("empty")), patch("sys.argv", ["fetch_news.py"]):
            self.assertEqual(news.main(), 1)


if __name__ == "__main__":
    unittest.main()
