import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fetch_news as news
import translate_titles as translation


def document(titles):
    return {
        "updated": "2026-12-02T08:00:00+00:00",
        "archive_date": "2026-12-02", "window_hours": 24,
        "sources": {"example": {
            "name": "Example", "name_cn": "示例", "status": "ok",
            "count": len(titles),
            "articles": [{"title": title, "url": f"https://example.com/{index}",
                          "published": "Wed, 02 Dec 2026 07:00:00 GMT", "summary": title}
                         for index, title in enumerate(titles)],
        }},
    }


class TranslationTests(unittest.TestCase):
    def test_real_response_segments_keep_title_order(self):
        payload = [[["全球股市上涨\n", "Stocks rise\n"], ["黄金下跌", "Gold falls"]]]
        with patch.object(translation, "urlopen") as opener:
            opener.return_value.__enter__.return_value = io.StringIO(json.dumps(payload))
            self.assertEqual(translation.translate_batch(["Stocks rise", "Gold falls"]),
                             ["全球股市上涨", "黄金下跌"])
            request = opener.call_args.args[0]
            self.assertIn("tl=zh-CN", request.full_url)

    def test_mismatched_line_count_is_rejected(self):
        with patch.object(translation, "urlopen") as opener:
            opener.return_value.__enter__.return_value = io.StringIO('[[["只有一行"]]]')
            with self.assertRaises(ValueError):
                translation.translate_batch(["first", "second"])

    def test_malformed_response_is_rejected(self):
        for payload in ('{"error":"unavailable"}', '"error"', '[["invalid segment"]]'):
            with self.subTest(payload=payload), patch.object(translation, "urlopen") as opener:
                opener.return_value.__enter__.return_value = io.StringIO(payload)
                with self.assertRaises(ValueError):
                    translation.translate_batch(["first"])

    def test_shared_cache_reuses_titles_across_latest_archive_and_next_run(self):
        latest = document(["Stocks rise - Example"])
        archive = document(["Stocks rise - Example", "Gold falls - Example"])
        translator = translation.TitleTranslator()
        with patch.object(translation, "translate_batch", return_value=["股市上涨", "黄金下跌"]) as service:
            translator.enrich(latest, archive)
            service.assert_called_once_with(["Stocks rise", "Gold falls"])
        self.assertEqual(latest["sources"]["example"]["articles"][0]["title"], "Stocks rise - Example")
        self.assertEqual(latest["sources"]["example"]["articles"][0]["title_cn"], "股市上涨")
        self.assertEqual(archive["translation"]["translated"], 2)
        next_run = document(["Stocks rise - Example"])
        with patch.object(translation, "translate_batch") as service:
            translation.TitleTranslator(translator.cache_data()).enrich(next_run)
            service.assert_not_called()

    def test_changed_title_gets_new_translation_even_with_same_article_url(self):
        translator = translation.TitleTranslator()
        with patch.object(translation, "translate_batch", return_value=["股市上涨"]):
            translator.enrich(document(["Stocks rise"]))
        changed = document(["Stocks fall"])
        with patch.object(translation, "translate_batch", return_value=["股市下跌"]) as service:
            translator.enrich(changed)
            service.assert_called_once_with(["Stocks fall"])
        self.assertEqual(changed["sources"]["example"]["articles"][0]["title_cn"], "股市下跌")

    def test_failure_keeps_cached_chinese_and_remaining_english(self):
        translator = translation.TitleTranslator()
        with patch.object(translation, "translate_batch", return_value=["股市上涨"]):
            translator.enrich(document(["Stocks rise"]))
        data = document(["Stocks rise", "Gold falls"])
        with patch.object(translation, "translate_batch", side_effect=TimeoutError("offline")):
            translator.enrich(data)
        records = data["sources"]["example"]["articles"]
        self.assertEqual(records[0]["title_cn"], "股市上涨")
        self.assertNotIn("title_cn", records[1])
        self.assertEqual(data["translation"]["failed"], 1)
        self.assertEqual(len(translator.cache_data()["entries"]), 1)

    def test_title_cleanup_preserves_internal_hyphen_and_removes_newlines(self):
        self.assertEqual(translation.clean_title("A - B\n - Example", {"name": "Example"}), "A - B")

    def test_invalid_cache_does_not_block_translation(self):
        data = document(["Stocks rise"])
        with patch.object(translation, "translate_batch", return_value=["股市上涨"]):
            translation.TitleTranslator(["invalid cache"]).enrich(data)
        self.assertEqual(data["translation"]["translated"], 1)

    def test_timeout_budget_stops_new_requests_without_failing_documents(self):
        data = document(["Stocks rise"])
        with patch.object(translation.time, "monotonic", side_effect=[0, 121]), patch.object(translation, "translate_batch") as service:
            translation.TitleTranslator().enrich(data)
            service.assert_not_called()
        self.assertEqual(data["translation"]["failed"], 1)

    def test_translation_failure_still_writes_latest_and_archive(self):
        data = document(["Stocks rise"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(translation, "translate_batch", side_effect=TimeoutError("offline")):
                news.write_outputs(data, root, translate=True)
            self.assertTrue((root / "news.md").is_file())
            self.assertTrue((root / "archive/2026/12/2026-12-02.json").is_file())
            self.assertTrue((root / "translations/zh-CN.json").is_file())
            text = (root / "news.md").read_text(encoding="utf-8")
            self.assertIn("[Stocks rise]", text)
            self.assertIn("已翻译 0/1", text)

    def test_markdown_shows_chinese_and_english_and_archive_also_gets_chinese(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            news.write_outputs(document(["Morning news - Example"]), root)
            latest = document(["Evening news - Example"])
            latest["sources"]["example"]["articles"][0]["url"] = "https://example.com/evening"
            with patch.object(translation, "translate_batch", side_effect=lambda titles: [
                {"Morning news": "早间新闻", "Evening news": "晚间新闻"}[title] for title in titles
            ]):
                news.write_outputs(latest, root, translate=True)
            text = (root / "news.md").read_text(encoding="utf-8")
            self.assertIn("[晚间新闻]", text)
            self.assertIn("英文原题：Evening news", text)
            archive = (root / "archive/2026/12/2026-12-02.md").read_text(encoding="utf-8")
            self.assertIn("[早间新闻]", archive)
            self.assertIn("[晚间新闻]", archive)


if __name__ == "__main__":
    unittest.main()
