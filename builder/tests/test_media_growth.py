import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dashboard_builder import media_factory, media_growth, media_schedule
import test_media_channel_directory as media_test
import test_media_console as console_test


NOW = datetime(2026, 12, 19, 16, tzinfo=timezone.utc)
PATH = "/api/media/growth"


class MediaGrowthTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.db = self.home / "factory.db"
        self.log = self.home / "metrics.jsonl"

    def capture(self, post_id, sent, age, metrics, *, network="instagram", url=None, brand="art-euphoria"):
        row = {"buffer_post_id": post_id, "brand": brand, "network": network, "sentAt": sent.isoformat(),
               "captured_at": (sent + timedelta(hours=age)).isoformat(), "metrics": metrics, "permalink": url}
        with self.log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")

    def report(self, **filters):
        return media_growth.overview(now=NOW, db_path=self.db, metrics_path=self.log, **filters)

    def publish(self, slug, sent, url, form):
        with media_factory.open_db(self.db) as conn:
            conn.execute("""
                INSERT INTO publications (platform_id, external_id, title, format, url, published_at)
                SELECT id, ?, ?, ?, ?, ? FROM platforms WHERE slug = ?
            """, (url, "Fixture " + form, form, url, sent.isoformat(), slug))
            return conn.execute("SELECT id FROM publications WHERE url = ?", (url,)).fetchone()[0]

    def enqueue(self, **extras):
        return media_schedule.enqueue(console_test.config("instagram"),
                                      {"idempotency_key": "growth-fixture", "title": "Test queue title", "caption": "Test body",
                                       "images": ["https://example.test/one.jpg", "https://example.test/two.jpg"], **extras},
                                      db_path=self.db, now=NOW)

    def test_snapshot_uses_first_capture_after_age_and_keeps_real_zero(self):
        sent = NOW - timedelta(days=4)
        for age, value in ((96, 7), (25, 4), (23, 3), (24, 0), (74, 6), (50, 5)):
            self.capture("test", sent, age, {"impressions": value, "saves": 42}, network="x")
        for snapshot, views in (("24h", 0), ("72h", 6), ("latest", 7)):
            data = self.report(snapshot=snapshot)
            post = data["groups"][0]["posts"][0]
            self.assertEqual(NOW.isoformat(), data["updated_at"])
            self.assertEqual(views, post["metrics"]["views"])
            self.assertEqual("na", post["metrics"]["saves"])
            self.assertIsNone(post["metrics"]["comments"])
            self.assertIsNone(post["missing"])
            self.assertEqual({"value": views, "count": 1, "eligible": 1}, data["groups"][0]["totals"]["views"])
        self.assertEqual("pending", self.report(snapshot="7d")["groups"][0]["posts"][0]["missing"])

    def test_aged_windows_do_not_use_a_late_or_future_capture(self):
        sent = NOW - timedelta(days=9)
        for age in (47, 49, 100, 177, 300):
            self.capture("test", sent, age, {"reach": age})
        for snapshot, expected in (("24h", 47), ("72h", None), ("7d", 177), ("latest", 177)):
            group = self.report(snapshot=snapshot)["groups"][0]
            self.assertEqual(group["posts"][0]["metrics"]["reach"], expected)
            self.assertEqual(group["posts"][0]["missing"], "no_matching_capture" if expected is None else None)

    def test_paris_week_boundaries_and_newest_first(self):
        monday_paris = datetime(2026, 12, 13, 23, tzinfo=timezone.utc)
        for i, sent in enumerate((monday_paris, monday_paris - timedelta(seconds=1), monday_paris + timedelta(hours=5),
                                  monday_paris - timedelta(weeks=3), monday_paris - timedelta(weeks=4))):
            self.capture(str(i), sent, 1, {"views": i})
        groups = self.report()["groups"]
        self.assertEqual([group["start"] for group in groups], ["2026-12-14", "2026-12-07"])
        self.assertEqual([p["metrics"]["views"] for p in groups[0]["posts"]], [2, 0])
        self.assertEqual([g["start"] for g in self.report(period="previous")["groups"]], ["2026-12-07"])
        self.assertEqual([g["start"] for g in self.report(period="four")["groups"]], ["2026-12-14", "2026-12-07", "2026-11-23"])

    def test_join_by_permalink_and_median_with_sample_size(self):
        sent = NOW - timedelta(hours=30)
        for i, (form, reach) in enumerate((("video", 0), ("video", 15), ("карусель", 7), ("карусель", None))):
            url = f"https://instagram.com/p/fixture-{i}/"
            self.publish("instagram", sent, url, form)
            self.capture(str(i), sent, 25, {"reach": reach}, url=url.replace("instagram.com", "www.instagram.com") + "?test=1")
        data = self.report(snapshot="24h")
        card = data["brands"][1]
        self.assertEqual(card["comparison"], {"reel": {"median": 7.5, "n": 2}, "carousel": {"median": 7, "n": 1}})
        self.assertEqual(card["stats"]["reach"], {"value": 22, "count": 3, "eligible": 4})
        self.assertEqual(card["posts"], 4)
        self.assertEqual(self.report(form="reel")["groups"][0]["posts"][0]["title"], "Fixture video")
        self.assertEqual(len(self.report(form="carousel")["groups"][0]["posts"]), 2)

    def test_publication_time_with_z_suffix_still_joins(self):
        # The live publications table stores "2026-12-16T16:00:19Z"; Python 3.9 rejects the "Z".
        sent = NOW - timedelta(hours=30)
        url = "https://x.com/fixture_account/status/1"
        self.publish("x_art", sent, url, "пост")
        with media_factory.open_db(self.db) as conn:
            conn.execute("UPDATE publications SET published_at = ? WHERE url = ?",
                         (sent.strftime("%Y-%m-%dT%H:%M:%SZ"), url))
        self.capture("z", sent, 25, {"impressions": 3}, network="x", url=url)
        post = self.report(snapshot="24h")["groups"][0]["posts"][0]
        self.assertEqual(post["title"], "Fixture пост")
        self.assertEqual(post["metrics"]["views"], 3)
        self.assertEqual(media_growth._timestamp("2026-12-16T16:00:19Z"),
                         datetime(2026, 12, 16, 16, 0, 19, tzinfo=timezone.utc))

    def test_missing_capture_keeps_published_queue_metadata_and_experiment(self):
        sent = NOW - timedelta(days=2)
        url = "https://www.instagram.com/p/fixture-tag/"
        row = self.enqueue(experiments={"fake-experiment": "variant"})
        self.assertEqual(row, self.enqueue(experiments={"fake-experiment": "variant"}))
        with self.assertRaisesRegex(media_schedule.ScheduleError, "idempotency_conflict"):
            self.enqueue(experiments={"fake-experiment": "control"})
        with self.assertRaisesRegex(media_schedule.ScheduleError, "invalid_experiments"):
            self.enqueue(experiments={"fake-experiment": "unsupported"})
        publication = self.publish("instagram", sent, url, "карусель")
        with media_factory.open_db(self.db) as conn:
            conn.execute("UPDATE media_schedule_queue SET publication_id=?, status='published', url=?, cover=? WHERE id=?",
                         (publication, url, b"fixture-cover", row["id"]))
            raw = conn.execute("SELECT payload FROM media_schedule_queue WHERE id=?", (row["id"],)).fetchone()[0]
        self.assertNotIn("experiments", json.loads(raw))
        data = self.report(experiment="fake-experiment")
        post = data["groups"][0]["posts"][0]
        self.assertEqual(post["missing"], "source_missing")
        self.assertEqual(post["title"], "Test queue title")
        self.assertEqual(post["cover"], f"queue|instagram|{row['id']}|0")
        self.assertEqual(post["experiments"], {"fake-experiment": "variant"})
        self.assertEqual(data["brands"][1]["experiment"], {"name": "fake-experiment", "total": 1,
                                                          "measured": 0, "variant": 1, "control": 0})
        self.assertFalse(self.report(experiment="untagged")["groups"])
        self.assertFalse(self.log.exists())

    def test_missing_database_and_invalid_log_records_are_read_only(self):
        self.log.write_text('{broken\n[]\n{"brand":"art-euphoria","network":{}}\n')
        sent = NOW - timedelta(days=1)
        self.capture("test", sent, 24, {"views": False, "reach": 0, "comments": -1})
        data = self.report()
        self.assertFalse(self.db.exists())
        self.assertEqual(data["publications_state"], "unavailable")
        post = data["groups"][0]["posts"][0]
        self.assertEqual(post["metrics"]["reach"], 0)
        self.assertIsNone(post["metrics"]["views"])
        self.assertIsNone(post["metrics"]["comments"])

    def test_growth_route_uses_owner_gate_before_reading_sources(self):
        request = media_test.MediaChannelDirectoryTest.request.__get__(self)
        with patch.object(media_growth, "overview", return_value={"groups": []}) as overview:
            self.assertEqual(request(path=PATH, owner=False)["status"], 401)
            overview.assert_not_called()
            self.assertEqual(request(path=PATH + "?snapshot=72h&form=reel")["json"], {"groups": []})
            overview.assert_called_once_with(snapshot="72h", form="reel")
