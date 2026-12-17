"""Owner scheduling and the daily capacity shared with the publishing worker."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from dashboard_builder import media_direct_publish, media_schedule, media_schedule_runtime


NOW = datetime(2026, 12, 17, 7, tzinfo=timezone.utc)
CONFIG = media_schedule.validate_config({
    "account": "fixture_art", "timezone": "Europe/Paris",
    "week": {day: [{"time": at, "source": "buffer"} for at in ("09:00", "13:00", "20:00")]
             for day in media_schedule.DAYS},
})
IMAGES = ["https://example.test/one.jpg", "https://example.test/two.jpg"]


class ScheduleCapacityTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.db = self.folder / "factory.db"
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db)})
        env.start()
        self.addCleanup(env.stop)
        private = self.folder / "posting-schedule.json"
        private.write_text(json.dumps(CONFIG), encoding="utf-8")
        private.chmod(0o600)
        self.calendar = [slot for _, slot in media_schedule._calendar(CONFIG, NOW, 4)]

    def draft(self, name):
        return {"idempotency_key": f"capacity-{name}", "title": name, "caption": name, "images": IMAGES}

    def add(self, name, *, at=NOW, slot=None):
        body = self.draft(name)
        if slot is not None:
            body["due_at"] = self.calendar[slot]["due_at"]
        return media_schedule.enqueue(CONFIG, body, db_path=self.db, now=at)

    def act(self, body, *, at=NOW):
        # The real runtime reads posting-per-day.json and passes the value to the queue.
        with patch.object(media_schedule, "_utc", return_value=at):
            return media_schedule_runtime.act("instagram", CONFIG, body)

    def view(self, *, at=NOW):
        with patch.object(media_schedule, "_utc", return_value=at):
            return media_schedule_runtime.overview("instagram")

    def limit(self, number):
        media_schedule_runtime.set_per_day("instagram", CONFIG, number)

    def assert_rejected(self, reason, body, *, at=NOW):
        with self.assertRaisesRegex(media_schedule.ScheduleError, f"^{reason}$") as error:
            self.act(body, at=at)
        self.assertEqual(error.exception.status, 409)

    def test_returning_three_missed_posts_skips_the_full_day(self):
        missed = [self.add(f"miss-{index}", at=NOW - timedelta(days=1)) for index in range(3)]
        media_schedule.dispatch_due(CONFIG, None, db_path=self.db, now=NOW, per_day=0)
        self.assertTrue(all(row["status"] == "missed" for row in self.view()["queue"]))
        self.limit(2)
        for index in (0, 1):
            self.act(self.draft(f"already-{index}"))
        restored = [self.act({"restore_id": row["id"]})["due_at"] for row in missed]
        self.assertEqual(restored, [self.calendar[index]["due_at"] for index in (3, 4, 6)])
        self.assertEqual(self.act({"restore_id": missed[0]["id"]})["due_at"], restored[0])

    def test_return_prefers_its_own_slot_when_day_has_room(self):
        row = self.add("original", slot=2)
        self.act({"cancel_id": row["id"]})
        self.limit(2)
        self.act(self.draft("already"))
        self.assertEqual(self.act({"restore_id": row["id"]})["due_at"], self.calendar[2]["due_at"])

    def test_return_does_not_pick_a_slot_inside_an_active_pause(self):
        row = self.add("original", slot=0)
        self.act({"cancel_id": row["id"]})
        self.limit(2)
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, CONFIG["account"], NOW - timedelta(hours=18))
        self.assertEqual(self.act({"restore_id": row["id"]})["due_at"], self.calendar[2]["due_at"])
        self.assertEqual([slot["status"] for slot in self.view()["slots"][:2]], ["paused", "paused"])

    def test_move_targets_and_explicit_or_automatic_enqueue_share_the_limit(self):
        row = self.add("to-move", slot=3)
        self.limit(2)
        for index in (0, 1):
            self.act(self.draft(f"already-{index}"))
        target = self.calendar[2]["due_at"]
        self.assertEqual(self.view()["slots"][2]["status"], "full")
        self.assertEqual(self.view()["slots"][4]["status"], "free")
        self.assert_rejected("slot_unavailable", {"move_id": row["id"], "due_at": target})
        self.assert_rejected("slot_unavailable", {**self.draft("chosen"), "due_at": target})
        self.assertEqual(self.act(self.draft("automatic"))["due_at"], self.calendar[4]["due_at"])
        self.assertEqual(self.act({"move_id": row["id"], "due_at": self.calendar[6]["due_at"]})["due_at"],
                         self.calendar[6]["due_at"])

    def test_move_at_capacity_reuses_the_posts_reservation_for_its_own_day(self):
        first = self.add("early", slot=0)
        self.add("second", slot=1)
        later = self.add("other-day", slot=3)
        self.limit(2)
        view = self.view()
        target = view["slots"][2]
        rows = {row["id"]: row for row in view["queue"]}
        self.assertEqual(target["status"], "full")
        self.assertTrue(target["move_within_day"])
        self.assertEqual(rows[first["id"]]["schedule_date"], target["date"])
        self.assertNotEqual(rows[later["id"]]["schedule_date"], target["date"])
        self.assert_rejected("slot_unavailable", {"move_id": later["id"], "due_at": target["due_at"]})
        moved = self.act({"move_id": first["id"], "due_at": target["due_at"]})
        self.assertEqual(moved["due_at"], self.calendar[2]["due_at"])

        self.limit(1)
        old_slot = self.view()["slots"][0]
        self.assertEqual(old_slot["status"], "full")
        self.assertNotIn("move_within_day", old_slot)
        self.assert_rejected("slot_unavailable", {"move_id": first["id"], "due_at": old_slot["due_at"]})

    def test_publications_and_confirmations_count_for_the_whole_day(self):
        row = self.add("early-release")
        media_schedule.publish_now(CONFIG, row["id"], db_path=self.db, now=NOW)
        published, = media_schedule.dispatch_due(CONFIG, Mock(return_value={
            "status": "published", "url": "https://www.instagram.com/p/FixtureA/", "publication_id": 1,
        }), db_path=self.db, now=NOW, provider_configured=True)
        self.assertEqual(published["status"], "published")
        later = NOW + timedelta(hours=5)
        self.add("checking", at=later - timedelta(minutes=5))
        sending, = media_schedule.dispatch_due(CONFIG, Mock(side_effect=media_direct_publish.AwaitingDelivery()),
                                              db_path=self.db, now=later, provider_configured=True)
        self.assertEqual(sending["status"], "sending")
        self.limit(2)
        self.assertEqual(self.view(at=later)["slots"][2]["status"], "full")
        self.assertEqual(self.act(self.draft("new"), at=later)["due_at"], self.calendar[3]["due_at"])

    def test_zero_disables_new_reservations_and_unknown_lanes_are_rejected(self):
        row = self.add("stopped")
        self.act({"cancel_id": row["id"]})
        self.limit(0)
        self.assertEqual(self.view()["per_day"], 0)
        self.assertNotIn("free", [slot["status"] for slot in self.view()["slots"]])
        self.assert_rejected("no_free_slot", {"restore_id": row["id"]})
        self.assert_rejected("no_free_slot", self.draft("new"))
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^invalid_schedule_platform$"):
            media_schedule_runtime.overview("unknown")
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^invalid_schedule_platform$"):
            media_schedule_runtime.act("unknown", CONFIG, {"per_day": 1})

    def test_publish_now_cannot_pull_another_day_into_a_full_day(self):
        today = self.add("today", slot=0)
        tomorrow = self.add("tomorrow", slot=3)
        self.limit(1)
        with patch.object(media_schedule_runtime, "_health", return_value={
            "provider_configured": True, "editorial_filter": True,
        }):
            self.assert_rejected("daily_limit_reached", {"now_id": tomorrow["id"]})
            self.assertEqual(self.act({"now_id": today["id"]})["due_at"], media_schedule._stamp(NOW))
