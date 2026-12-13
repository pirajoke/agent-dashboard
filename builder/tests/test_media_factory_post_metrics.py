"""Contract tests for importing observed Buffer post impressions into Media."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard_builder import media_factory


LINKEDIN_URL = "https://www.linkedin.com/feed/update/urn:li:activity:7300000000000000001/"
X_URL = "https://x.com/Example/status/1800000000000000001"
PUBLISHED_AT = "2026-12-07T08:30:00Z"
OBSERVED_AT = "2026-12-09T05:30:00Z"
TELEGRAM_HTML = """
<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="technoosingularity/99">
  <div class="tgme_widget_message_text">Telegram post</div>
  <time datetime="2026-12-08T10:00:00+00:00"></time>
  <span class="tgme_widget_message_views">21</span>
</div></div>
"""


def observation(url=LINKEDIN_URL, **overrides):
    return {
        "url": url,
        "title": "Buffer title",
        "published_at": PUBLISHED_AT,
        "captured_at": OBSERVED_AT,
        "views": 310,
        **overrides,
    }


def platform_results(*, linkedin=(), x=(), x_state="ready"):
    return {
        "state": "ready",
        "platforms": {
            "linkedin": {"state": "ready", "posts": list(linkedin)},
            "x": {"state": x_state, "posts": list(x)},
        },
    }


class BufferPostMetricsCollectorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.db = self.root / "factory.db"

    def collect(self, **kwargs):
        return media_factory.collect(
            pages=1,
            db_path=self.db,
            corp_media_dir=self.root / "missing",
            tg_opener=lambda _url: TELEGRAM_HTML,
            news_overview_fn=lambda: {"state": "not_configured"},
            **kwargs,
        )

    def publications(self, platform):
        return media_factory.overview(platform=platform, db_path=self.db)["publications"]

    def test_art_x_publications_are_separate_from_buffer_x_metrics(self):
        art_url = "https://x.com/arteuphoriaclub/status/1800000000000000002"
        art = {
            "platform": "x_art", "title": "Art Euphoria story",
            "url": art_url, "source_kind": "direct-publisher", "views": 10,
        }
        media_factory.create_publication(art, db_path=self.db)
        self.collect(post_metrics_fn=lambda: platform_results(x=[observation(X_URL, views=100)]))

        (buffer_post,) = self.publications("x")
        (art_post,) = self.publications("x_art")
        self.assertEqual((buffer_post["url"], buffer_post["median"]), (X_URL, 100.0))
        self.assertEqual((art_post["url"], art_post["median"]), (art_url, 10.0))

    def test_ac_imports_verified_posts_with_source_timestamps_and_real_zero(self):
        result = self.collect(post_metrics_fn=lambda: platform_results(
            linkedin=[observation()],
            x=[observation(X_URL, title="X title", views=0)],
        ))

        self.assertEqual(result["status"], "ok")
        platforms = result["sources"]["buffer-metrics"]["platforms"]
        self.assertEqual(platforms["linkedin"]["status"], "ok")
        self.assertEqual(platforms["x"]["status"], "ok")
        self.assertEqual(result["items_added"], 3)
        self.assertEqual(result["snapshots_added"], 3)
        self.assertEqual(self.publications("telegram")[0]["views"], 21)
        for platform, title, views, median in (
            ("linkedin", "Buffer title", 310, 310.0),
            ("x", "X title", 0, None),
        ):
            with self.subTest(platform=platform):
                (post,) = self.publications(platform)
                self.assertEqual(post["title"], title)
                self.assertEqual(post["views"], views)
                self.assertEqual(post["median"], median)
                self.assertEqual(post["status"], "published")
                self.assertEqual(post["published_at"], PUBLISHED_AT)
                self.assertEqual(post["captured_at"], OBSERVED_AT)

    def test_linkedin_card_keeps_the_bot_post_id_for_its_picture(self):
        # Max 13.12: «ты не показываешь фотки» — Buffer rows name the bot post behind them.
        bot_id = "44444444-4444-4444-8444-444444444444"
        self.collect(post_metrics_fn=lambda: platform_results(linkedin=[
            observation(candidate_id=bot_id),
            observation("https://www.linkedin.com/feed/update/urn:li:share:2/", title="Other",
                        candidate_id="not-a-uuid"),
        ]))
        ids = {post["title"]: post["candidate_id"] for post in self.publications("linkedin")}
        self.assertEqual(ids, {"Buffer title": bot_id, "Other": None})

    def test_ac_reuses_cards_and_preserves_history_on_identical_buffer_refresh(self):
        conn = media_factory.open_db(self.db)
        try:
            with conn:
                chain_id = media_factory.upsert_chain(conn, slug="sample", title="Existing chain")
        finally:
            conn.close()
        linkedin = media_factory.create_publication({
            "platform": "linkedin", "title": "Existing LinkedIn title",
            "url": LINKEDIN_URL + "?utm_source=share", "source_kind": "corp-media",
            "chain_id": chain_id, "views": 75, "captured_at": "2026-12-08T05:30:00Z",
        }, db_path=self.db)
        x = media_factory.create_publication({
            "platform": "x", "title": "Existing X title",
            "url": "https://twitter.com/example/status/1800000000000000001?s=20",
            "views": 500, "captured_at": "2026-12-10T09:00:00Z",
        }, db_path=self.db)
        fetch = lambda: platform_results(
            linkedin=[observation("https://linkedin.com/feed/update/urn:li:activity:7300000000000000001")],
            x=[observation(X_URL, views=100)],
        )

        self.collect(post_metrics_fn=fetch)
        self.collect(post_metrics_fn=fetch)

        (linkedin_card,) = self.publications("linkedin")
        self.assertEqual(linkedin_card["id"], linkedin["id"])
        self.assertEqual(linkedin_card["title"], "Existing LinkedIn title")
        self.assertEqual(linkedin_card["source_kind"], "corp-media")
        self.assertEqual(linkedin_card["chain"]["id"], chain_id)
        self.assertEqual(linkedin_card["delta"], 235)
        (x_card,) = self.publications("x")
        self.assertEqual(x_card["id"], x["id"])
        self.assertEqual(x_card["title"], "Existing X title")
        self.assertEqual(x_card["source_kind"], "manual")
        self.assertEqual(x_card["views"], 500)
        for card, expected in ((linkedin_card, [75, 310]), (x_card, [100, 500])):
            snapshots = media_factory.detail(card["id"], db_path=self.db)["snapshots"]
            self.assertEqual([snapshot["views"] for snapshot in snapshots], expected)
            self.assertEqual(sum(row["captured_at"] == OBSERVED_AT for row in snapshots), 1)

    def test_ac_attaches_chain_to_buffer_card_created_before_manual_link_import(self):
        buffer_url = "https://www.linkedin.com/posts/example_sample-post-activity-7300000000000000001-abcd"
        self.collect(post_metrics_fn=lambda: platform_results(linkedin=[observation(buffer_url)]))
        (buffer_card,) = self.publications("linkedin")
        conn = media_factory.open_db(self.db)
        try:
            with conn:
                chain_id = media_factory.upsert_chain(conn, slug="sample", title="Existing chain")
        finally:
            conn.close()

        updated = media_factory.create_publication({
            "platform": "linkedin", "title": "Curated post title",
            "url": LINKEDIN_URL + "?utm_source=share", "chain_id": chain_id,
        }, db_path=self.db)

        self.assertEqual(updated["id"], buffer_card["id"])
        self.assertFalse(updated["created"])
        (card,) = self.publications("linkedin")
        self.assertEqual(card["title"], "Curated post title")
        self.assertEqual(card["chain"]["id"], chain_id)
        snapshots = media_factory.detail(card["id"], db_path=self.db)["snapshots"]
        self.assertEqual([(row["captured_at"], row["views"]) for row in snapshots], [(OBSERVED_AT, 310)])

    def test_err_rejects_bad_rows_without_losing_valid_or_other_source_data(self):
        fetched = platform_results(
            linkedin=[
                observation(),
                observation("https://www.linkedin.com/feed/update/urn:li:activity:7300000000000000011/", views=None),
                observation("https://www.linkedin.com/feed/update/urn:li:activity:7300000000000000012/", views=True),
                observation("https://www.linkedin.com/feed/update/urn:li:activity:7300000000000000013/", views=-12),
                observation("https://www.linkedin.com/feed/update/urn:li:activity:7300000000000000014/", captured_at=None),
                observation("https://www.linkedin.com/feed/update/urn:li:activity:7300000000000000015/", captured_at="today"),
                observation("https://linkedin.com.example.org/feed/update/urn:li:activity:7300000000000000016"),
                observation("https://www.linkedin.com/in/example/"),
                observation(X_URL),
                None,
            ],
            x_state="unavailable",
        )
        result = self.collect(post_metrics_fn=lambda: fetched)

        self.assertEqual(result["status"], "partial")
        platforms = result["sources"]["buffer-metrics"]["platforms"]
        self.assertEqual(platforms["linkedin"]["status"], "ok")
        self.assertEqual(platforms["x"]["status"], "error")
        self.assertEqual(result["sources"]["telegram"]["status"], "ok")
        self.assertEqual(self.publications("telegram")[0]["views"], 21)
        self.assertEqual([item["views"] for item in self.publications("linkedin")], [310])
        self.assertEqual(self.publications("x"), [])

    def test_ec_missing_endpoint_or_unconfigured_source_is_skipped(self):
        not_configured = self.collect(post_metrics_fn=lambda: {"state": "not_configured"})
        with patch("dashboard_builder.media_linkedin.call", return_value=(404, {})):
            legacy_service = self.collect()

        for result in (not_configured, legacy_service):
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["sources"]["buffer-metrics"]["status"], "skipped")
            self.assertEqual(result["sources"]["telegram"]["status"], "ok")

    def test_err_bridge_distinguishes_unconfigured_news_from_service_failure(self):
        for detail, expected_run, expected_source in (
            ("News publishing is not configured", "ok", "skipped"),
            ("Service temporarily unavailable", "partial", "error"),
        ):
            with self.subTest(detail=detail):
                with patch("dashboard_builder.media_linkedin.call", return_value=(503, {"detail": detail})):
                    result = self.collect()

                self.assertEqual(result["status"], expected_run)
                self.assertEqual(result["sources"]["buffer-metrics"]["status"], expected_source)
                self.assertEqual(result["sources"]["telegram"]["status"], "ok")
                self.assertEqual(self.publications("telegram")[0]["views"], 21)
