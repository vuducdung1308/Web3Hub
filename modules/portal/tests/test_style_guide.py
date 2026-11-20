"""Square house-style guide wiring. Run from modules/portal:

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from portal.content import ai_rewriter, hot_movers_writer, signal_writer, trending_topics_writer  # noqa: E402
from portal.content.news_fetcher import NewsItem  # noqa: E402
from portal.content.style_guide import core_guide, full_guide  # noqa: E402
from portal.content.text_utils import append_before_tags, ensure_disclaimer  # noqa: E402

MARK = "HƯỚNG DẪN VĂN PHONG BÀI ĐĂNG BINANCE SQUARE"


class GuideTests(unittest.TestCase):
    def test_full_has_every_section(self):
        g = full_guide()
        for s in ("## 1.", "## 2.", "## 3.", "Dạng A", "Dạng E", "## 4.", "## 5.", "## 6.", "Cách áp dụng"):
            self.assertIn(s, g)

    def test_core_drops_post_types_only(self):
        g = core_guide()
        for s in ("## 3.", "Dạng A", "Dạng D"):
            self.assertNotIn(s, g)
        for s in ("## 1.", "## 2.", "## 4.", "## 5.", "## 6.", "format cố định"):
            self.assertIn(s, g)

    def test_examples_only_in_full_guide(self):
        self.assertIn("Ví dụ minh hoạ", full_guide())
        self.assertIn("KHÔNG viết như thế này", full_guide())
        self.assertNotIn("Ví dụ minh hoạ", core_guide())

    def test_english_hedge_ban_in_both(self):
        for g in (full_guide(), core_guide()):
            self.assertIn('"could"', g)
            self.assertIn('"remains to be seen"', g)

    def test_prompts_carry_the_right_variant(self):
        full = [ai_rewriter.REWRITE_SYSTEM_PROMPT, trending_topics_writer.TRENDING_TOPIC_SYSTEM_PROMPT]
        core = [hot_movers_writer.HOT_MOVERS_SYSTEM_PROMPT, signal_writer.SIGNAL_SYSTEM_PROMPT,
                signal_writer.MARKET_READ_SYSTEM_PROMPT]
        for p in full:
            self.assertIn(MARK, p); self.assertIn("Dạng A", p)
        for p in core:
            self.assertIn(MARK, p); self.assertNotIn("Dạng A", p)

    def test_old_conflicting_rules_removed(self):
        for p in (ai_rewriter.REWRITE_SYSTEM_PROMPT, trending_topics_writer.TRENDING_TOPIC_SYSTEM_PROMPT):
            self.assertNotIn("Luôn kết thúc bằng một dòng miễn trừ", p)
            self.assertNotIn("Luôn kết một dòng miễn trừ", p)
            self.assertNotIn("tối thiểu ~50", p)
        self.assertNotIn('"BREAKING"/"KHẨN CẤP"', ai_rewriter.REWRITE_SYSTEM_PROMPT)


class TextTests(unittest.TestCase):
    def test_append_before_tag_line(self):
        out = append_before_tags("Tin.\n\n$BTC #BinancePick", "Không phải lời khuyên đầu tư. DYOR.")
        self.assertEqual(out, "Tin.\n\nKhông phải lời khuyên đầu tư. DYOR.\n\n$BTC #BinancePick")

    def test_append_without_tag_line(self):
        self.assertEqual(append_before_tags("Tin. Giá $BTC tăng.", "X"), "Tin. Giá $BTC tăng.\n\nX")

    def test_disclaimer_not_duplicated(self):
        body = "Tin.\nĐây không phải lời khuyên đầu tư."
        self.assertEqual(ensure_disclaimer(body, "vi"), body)

    def test_disclaimer_english(self):
        self.assertTrue(ensure_disclaimer("News.", "en").endswith("Not financial advice. DYOR."))


class WriterTests(unittest.TestCase):
    def test_news_tags_last_disclaimer_before(self):
        payload = {"title": "🚨TIN NÓNG: $BTC vượt 100.000 USD",
                   "body": "BTC lên 100.000 USD lúc 9h UTC.\nCòn ai chưa lên tàu?\n\n$BTC",
                   "image_prompt": ""}
        item = NewsItem(title="Bitcoin tops $100,000", summary="BTC and ETH rally", url="u", source="s",
                        **_news_extra())
        with mock.patch.object(ai_rewriter, "generate_json", return_value=payload) as gen:
            post = ai_rewriter.rewrite_news_item(item, "openai", "k", "m", language="vi")
        self.assertIn(MARK, gen.call_args[0][1])
        lines = post.body.split("\n")
        self.assertEqual(lines[-1].split()[0], "$BTC")
        self.assertIn("Không phải lời khuyên đầu tư. DYOR.", post.body)
        self.assertLess(post.body.index("DYOR"), post.body.rindex("$BTC"))

    def test_trending_adds_disclaimer_both_paths(self):
        payload = {"relevant": True, "title": "😱 $SOL bùng nổ", "body": "SOL được nhắc 12.000 lần.\nBạn chọn phe nào?",
                   "image_prompt": ""}
        stats = {"contentCount": 12000, "contentCount7days": 9000, "viewCount": 438800}
        with mock.patch.object(trending_topics_writer, "generate_json", return_value=payload):
            a = trending_topics_writer.generate_trending_topic_post("#SolanaRally", stats, "openai", "k", "m")
            b = trending_topics_writer.generate_trending_topic_post(
                "#SolanaRally", stats, "openai", "k", "m", fallback_cashtags=["$BTC"])
        for post in (a, b):
            self.assertIn("DYOR", post.body)
            last = post.body.rstrip().split("\n")[-1]
            self.assertTrue(all(tok[0] in "#$" for tok in last.split()), last)


class TrendingPublishTests(unittest.TestCase):
    def test_title_is_posted_above_body(self):
        from types import SimpleNamespace
        from portal.content import pipelines
        post = trending_topics_writer.TrendingTopicPost(
            relevant=True, title="🚨 BREAKING: $BTC DROPS BELOW 60K", body="Body.\n\n#BTCdropunder60k $BTC")
        cfg = SimpleNamespace(gemini_api_key="k", openai_api_key="", trending_topics_text_provider="gemini",
                              trending_topics_text_model="m", trending_topics_scan_limit=5,
                              trending_topics_dedupe_hours=24, content_language="en", dry_run=False)
        topic = {"hashtag": "#BTCdropunder60k"}
        with mock.patch.object(pipelines, "fetch_trending_topics", return_value=[topic]), \
                mock.patch.object(pipelines, "generate_trending_topic_post", return_value=post), \
                mock.patch.object(pipelines, "_load_dedupe", return_value={}), \
                mock.patch.object(pipelines, "_save_dedupe"), \
                mock.patch.object(pipelines, "_publish", return_value=(False, "queued")) as pub, \
                mock.patch.object(pipelines.approval, "is_queued", return_value=True):
            pipelines._try_trending_topic_locked(cfg, None, square_api_key="s", use_extension=False,
                                                 account_label="", attach_image=False)
        text = pub.call_args[0][1]
        self.assertTrue(text.startswith("🚨 BREAKING: $BTC DROPS BELOW 60K\n\nBody."), text)


def _news_extra() -> dict:
    """NewsItem may grow fields; fill any required ones beyond the four used here."""
    import dataclasses
    extra = {}
    for f in dataclasses.fields(NewsItem):
        if f.name in ("title", "summary", "url", "source"):
            continue
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            extra[f.name] = ""
    return extra


if __name__ == "__main__":
    unittest.main()
