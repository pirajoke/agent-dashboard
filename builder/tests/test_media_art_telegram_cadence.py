"""Verify that Art accounts can keep the Telegram publishing cadence."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dashboard_builder import media_schedule
from test_media_art_x_schedule import image


ACCOUNTS = {"instagram": "art_euphoria_club", "x": "arteuphoriaclub"}
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TELEGRAM_HOURS = ("09:00", "13:00", "15:00", "17:00", "20:00", "22:00")
PARIS = ZoneInfo("Europe/Paris")


def schedule(platform, hours=TELEGRAM_HOURS, source="telegram"):
    return {
        "account": ACCOUNTS[platform],
        "timezone": "Europe/Paris",
        "week": {
            day: [{"time": hour, "source": source} for hour in reversed(hours)]
            for day in DAYS
        },
    }


def draft(platform, index):
    images = (
        [image(index)]
        if platform == "x"
        else ["https://images.example.com/one.jpg", "https://images.example.com/two.jpg"]
    )
    return {
        "idempotency_key": f"art-cadence-{platform}-{index}",
        "title": f"Art study {index}",
        "caption": f"Look closely at the brushwork. {index}",
        "images": images,
    }


class MediaArtTelegramCadenceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "factory.db"

    def test_six_daily_slots_follow_paris_time_in_both_seasons(self):
        for platform in ACCOUNTS:
            for now, expected_utc_hour in (
                (datetime(2026, 12, 14, 6, tzinfo=timezone.utc), 8),
                (datetime(2027, 7, 12, 6, tzinfo=timezone.utc), 7),
            ):
                with self.subTest(platform=platform, now=now):
                    config = media_schedule.validate_config(schedule(platform), platform=platform)
                    view = media_schedule.overview(config, db_path=self.db, now=now)
                    self.assertEqual(len(view["slots"]), 42)
                    monday = view["slots"][:6]
                    self.assertEqual(tuple(slot["time"] for slot in monday), TELEGRAM_HOURS)
                    self.assertEqual({slot["source"] for slot in view["slots"]}, {"telegram"})
                    due = [datetime.fromisoformat(slot["due_at"]) for slot in monday]
                    self.assertEqual(tuple(at.astimezone(PARIS).strftime("%H:%M") for at in due),
                                     TELEGRAM_HOURS)
                    self.assertEqual(due[0].hour, expected_utc_hour)

    def test_booking_uses_all_six_slots_before_moving_to_the_next_day(self):
        now = datetime(2026, 12, 14, 6, tzinfo=timezone.utc)
        for platform in ACCOUNTS:
            with self.subTest(platform=platform):
                config = media_schedule.validate_config(schedule(platform), platform=platform)
                expected = media_schedule.overview(config, db_path=self.db, now=now)["slots"][:7]
                jobs = [
                    media_schedule.enqueue(config, draft(platform, index), db_path=self.db, now=now)
                    for index in range(7)
                ]
                self.assertEqual([job["due_at"] for job in jobs], [slot["due_at"] for slot in expected])
                self.assertEqual(len({job["id"] for job in jobs}), 7)
                self.assertTrue(all(job["status"] == "queued" for job in jobs))
                self.assertEqual(expected[-1]["date"], "2026-12-15")
                self.assertEqual(expected[-1]["time"], "09:00")
                persisted = media_schedule.overview(config, db_path=self.db, now=now)
                self.assertEqual({job["id"] for job in persisted["queue"]},
                                 {job["id"] for job in jobs})

    def test_traditional_three_slot_configs_remain_compatible(self):
        now = datetime(2026, 12, 14, 6, tzinfo=timezone.utc)
        for platform in ACCOUNTS:
            with self.subTest(platform=platform):
                raw = schedule(platform, hours=("11:31", "14:20", "18:17"), source="buffer")
                config = media_schedule.validate_config(raw, platform=platform)
                view = media_schedule.overview(config, db_path=self.db, now=now)
                self.assertEqual(len(view["slots"]), 21)
                self.assertEqual({slot["source"] for slot in view["slots"]}, {"buffer"})

    def test_rejects_bad_sources_duplicate_times_and_out_of_bounds_slot_counts(self):
        for platform in ACCOUNTS:
            for label, hours, source, reason in (
                ("forged source", TELEGRAM_HOURS, "forged", "invalid_schedule_slot"),
                ("duplicates", (*TELEGRAM_HOURS[:-1], TELEGRAM_HOURS[0]), "telegram", "invalid_schedule_slot"),
                ("zero", (), "telegram", "invalid_schedule_day"),
                ("seven", (*TELEGRAM_HOURS, "23:00"), "telegram", "invalid_schedule_day"),
            ):
                with self.subTest(platform=platform, scenario=label):
                    with self.assertRaisesRegex(media_schedule.ScheduleError, reason):
                        media_schedule.validate_config(schedule(platform, hours, source), platform=platform)
