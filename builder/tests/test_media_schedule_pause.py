"""Posts displaced by an Instagram restriction pause keep their place after the pause."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

from dashboard_builder import media_schedule


PARIS = ZoneInfo("Europe/Paris")
ACCOUNT = "fixture_art"


def paris(day, hour=18):
    return datetime(2026, 12, day, hour, tzinfo=PARIS).astimezone(timezone.utc)


class PauseKeepsPostsTest(unittest.TestCase):
    """One post a day out of three daily slots: the live Art lane's shape."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "factory.db"
        self.config = media_schedule.validate_config({
            "account": ACCOUNT, "timezone": "Europe/Paris",
            "week": {day: [{"time": at, "source": "buffer"} for at in ("09:00", "13:00", "18:00")]
                     for day in media_schedule.DAYS},
        })

    def put(self, key, due, status="queued"):
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("""
                INSERT INTO media_schedule_queue (id, account, request_key, title, due_at, status, payload, text)
                VALUES (?, ?, ?, ?, ?, ?, '', '')
            """, (key, ACCOUNT, key, key, media_schedule._stamp(due), status))

    def pause_until(self, until, now):
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            media_schedule._pause_lane(conn, ACCOUNT, until - media_schedule.RESTRICTION_PAUSE)
            media_schedule._defer_paused(conn, self.config, ACCOUNT, now, until, 1)

    def rows(self):
        with media_schedule._db(self.db) as conn:
            return {row["id"]: dict(row) for row in conn.execute(
                "SELECT id, due_at, status, reason, missed_reason FROM media_schedule_queue")}

    def day(self, row):
        return datetime.fromisoformat(row["due_at"]).astimezone(PARIS).date().day

    def test_pause_across_the_week_boundary_moves_every_post_after_it_in_order(self):
        # Thursday to Saturday are displaced; the pause ends on Sunday after its last slot.
        for day in (17, 18, 19):
            self.put(f"d{day}", paris(day))
        self.put("kept", paris(22))  # Tuesday already has its post.
        self.pause_until(paris(20, 20), now=paris(17, 12))
        rows = self.rows()
        self.assertEqual([(rows[f"d{day}"]["status"], rows[f"d{day}"]["reason"]) for day in (17, 18, 19)],
                         [("queued", "paused_restriction")] * 3)
        self.assertEqual([self.day(rows[f"d{day}"]) for day in (17, 18, 19)], [21, 23, 24])
        self.assertEqual(rows["kept"]["due_at"], media_schedule._stamp(paris(22)))
        days = [self.day(row) for row in rows.values()]
        self.assertEqual(len(days), len(set(days)), "one post per day")
        with media_schedule._db(self.db) as conn:
            moves = {row["job_id"]: row["paris_day"] for row in
                     conn.execute("SELECT job_id, paris_day FROM media_schedule_day_moves")}
        self.assertEqual(moves, {"d17": "2026-12-17", "d18": "2026-12-18", "d19": "2026-12-19"})

    def test_extended_pause_moves_the_deferred_posts_again_without_doubling_a_day(self):
        for day in (17, 18):
            self.put(f"d{day}", paris(day))
        self.put("kept", paris(25))
        self.pause_until(paris(19, 20), now=paris(17, 12))
        self.assertEqual([self.day(self.rows()[key]) for key in ("d17", "d18")], [20, 21])
        self.pause_until(paris(22, 20), now=paris(19, 21))  # Instagram refuses again.
        rows = self.rows()
        self.assertEqual([self.day(rows[key]) for key in ("d17", "d18", "kept")], [23, 24, 25])
        self.assertTrue(all(row["status"] == "queued" for row in rows.values()))

    def test_no_free_day_within_the_horizon_is_still_missed(self):
        self.put("displaced", paris(17))
        until = paris(19, 20)
        for offset in range(36):
            self.put(f"full{offset}", paris(20) + timedelta(days=offset))
        self.pause_until(until, now=paris(17, 12))
        row = self.rows()["displaced"]
        self.assertEqual((row["status"], row["reason"], row["missed_reason"]),
                         ("missed", "no_free_slot", "paused_restriction"))

    def test_late_worker_without_a_pause_keeps_the_planning_week(self):
        # Saturday's post was not sent and the worker wakes after its grace: Sunday starts the next week.
        self.put("late", paris(19))
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._roll_forward(conn, self.config, ACCOUNT, paris(19, 19), "slot_missed", 1)
        row = self.rows()["late"]
        self.assertEqual((row["status"], row["reason"], row["missed_reason"]),
                         ("missed", "no_free_slot", "slot_missed"))


if __name__ == "__main__":
    unittest.main()
