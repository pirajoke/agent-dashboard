"""Published Instagram carousels in the owner Media feed."""

import tempfile
import unittest
from pathlib import Path

from dashboard_builder import media_factory


class InstagramPublicationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "factory.db"
        self.carousel = {
            "platform": "instagram",
            "external_id": "carousel:sample",
            "url": "https://www.instagram.com/p/ABCdef_123/",
            "title": "Where to look in the Great Wave",
            "excerpt": "Find the three boats, then look a little higher.",
            "format": "карусель",
            "status": "published",
            "published_at": "2026-12-12T10:00:00Z",
        }

    def test_ac1_published_carousel_metadata_and_platform_filters(self):
        x_post = media_factory.create_publication(
            {"platform": "x", "title": "The Great Wave thread", "url": "https://x.com/example/status/123"},
            db_path=self.db,
        )
        result = media_factory.create_publication(self.carousel, db_path=self.db)

        self.assertTrue(result["created"])
        (row,) = media_factory.overview(platform="instagram", db_path=self.db)["publications"]
        self.assertEqual(row["id"], result["id"])
        for field in ("platform", "url", "title", "excerpt", "format", "status", "published_at"):
            self.assertEqual(row[field], self.carousel[field], field)
        self.assertEqual(row["snapshots_count"], 0)
        for field in ("views", "likes", "comments", "reposts"):
            self.assertIsNone(row[field], field)

        (x_row,) = media_factory.overview(platform="x", db_path=self.db)["publications"]
        self.assertEqual(x_row["id"], x_post["id"])
        self.assertEqual(x_row["platform"], "x")
        self.assertEqual(x_row["status"], "published")

    def test_ec1_tracked_permalink_reimport_updates_the_same_carousel(self):
        first = media_factory.create_publication(self.carousel, db_path=self.db)
        second = media_factory.create_publication(
            {
                **self.carousel,
                "external_id": "buffer:sample",
                "url": self.carousel["url"] + "?utm_source=ig_web_copy_link&igsh=sample",
                "views": 21,
                "likes": 4,
                "captured_at": "2026-12-12T11:00:00Z",
            },
            db_path=self.db,
        )

        self.assertFalse(second["created"])
        self.assertEqual(second["id"], first["id"])
        (row,) = media_factory.overview(platform="instagram", db_path=self.db)["publications"]
        self.assertEqual(row["views"], 21)
        self.assertEqual(row["likes"], 4)
        self.assertIsNone(row["comments"])
