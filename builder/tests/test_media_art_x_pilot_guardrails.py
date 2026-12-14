"""Exercise the Art X guardrails through the live scheduler entry points."""

from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from dashboard_builder import media_schedule
import media_schedule_worker
from test_media_art_x_schedule import ACCOUNT, NOW, PERMALINK, image
from test_media_schedule import config_input


class ArtXPilotGuardrailsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "factory.db"
        self.raw = {**config_input(), "account": ACCOUNT}
        self.body = {
            "idempotency_key": "art-pilot",
            "title": "The Great Wave",
            "caption": "Look past the foam.",
            "images": [image(23)],
        }

    def schedule(self, **overrides):
        return media_schedule.validate_config({**self.raw, **overrides}, platform="x")

    def enqueue(self, schedule, **overrides):
        return media_schedule.enqueue(schedule, {**self.body, **overrides}, db_path=self.db, now=NOW)

    def test_default_text_limit_requires_explicit_long_post_configuration(self):
        standard = self.schedule()
        with self.assertRaises(media_schedule.ScheduleError):
            self.enqueue(standard, caption="a" * 281)
        self.assertEqual(self.enqueue(standard, caption="a" * 280)["status"], "queued")
        premium = self.schedule(max_text_length=25_000)
        self.assertEqual(
            self.enqueue(premium, idempotency_key="art-long-pilot", caption="a" * 281)["status"],
            "queued",
        )

    def test_composite_emoji_uses_two_units_at_enqueue_and_dispatch(self):
        schedule = self.schedule()
        for index, emoji in enumerate(("🙋🏽", "👨‍👩‍👧‍👦", "🇫🇷", "1️⃣", "🏳️‍🌈")):
            with self.subTest(emoji=emoji):
                with self.assertRaisesRegex(media_schedule.ScheduleError, "x_text_too_long"):
                    self.enqueue(schedule, caption="a" * 279 + emoji)
                caption = "a" * 278 + emoji
                queued = self.enqueue(schedule, idempotency_key=f"art-emoji-{index}", caption=caption)
                publish = Mock(return_value={
                    "id": queued["id"], "status": "published", "platform": "x",
                    "external_id": "101", "publication_id": index + 1, "url": PERMALINK,
                })
                due = datetime.fromisoformat(queued["due_at"])
                (saved,) = media_schedule.dispatch_due(schedule, publish, db_path=self.db, now=due,
                                                       provider_configured=True)
                self.assertEqual(saved["status"], "published")
                self.assertEqual(publish.call_args.args[0]["text"], caption)

    def test_links_without_protocol_use_x_weight_at_enqueue_and_dispatch(self):
        schedule = self.schedule()
        address = "example.com/" + "b" * 30
        caption = "a" * 250 + " " + address
        queued = self.enqueue(schedule, caption=caption)
        with self.assertRaisesRegex(media_schedule.ScheduleError, "x_text_too_long"):
            self.enqueue(schedule, idempotency_key="art-over-limit-url", caption="a" * 257 + " example.com")
        self.assertEqual(
            self.enqueue(schedule, idempotency_key="art-email-boundary", caption="a" * 270 + " a@me.com")["status"],
            "queued",
        )
        publish = Mock(return_value={
            "id": queued["id"], "status": "published", "platform": "x",
            "external_id": "101", "publication_id": 81, "url": PERMALINK,
        })
        (saved,) = media_schedule.dispatch_due(
            schedule, publish, db_path=self.db, now=datetime.fromisoformat(queued["due_at"]), provider_configured=True,
        )
        self.assertEqual(saved["status"], "published")
        self.assertEqual(publish.call_args.args[0]["text"], caption)

    def test_terminal_jobs_forget_images_but_preserve_idempotent_acknowledgements(self):
        schedule = self.schedule()
        for expected_status in ("cancelled", "published"):
            with self.subTest(status=expected_status):
                key = f"art-pilot-{expected_status}"
                queued = self.enqueue(schedule, idempotency_key=key)
                due = datetime.fromisoformat(queued["due_at"])
                if expected_status == "cancelled":
                    acknowledged = media_schedule.cancel(schedule, queued["id"], db_path=self.db, now=NOW)
                else:
                    publish = Mock(return_value={
                        "id": queued["id"],
                        "status": "published",
                        "platform": "x",
                        "external_id": "101",
                        "publication_id": 81,
                        "url": PERMALINK,
                    })
                    acknowledged, = media_schedule.dispatch_due(
                        schedule, publish, db_path=self.db, now=due, provider_configured=True,
                    )
                    self.assertEqual(publish.call_args.args[0]["images"], self.body["images"])
                self.assertEqual(acknowledged["status"], expected_status)
                self.assertEqual(self.enqueue(schedule, idempotency_key=key), acknowledged)
                with self.assertRaises(media_schedule.ScheduleError) as conflict:
                    self.enqueue(schedule, idempotency_key=key, images=[image(24)])
                self.assertEqual(conflict.exception.status, 409)
                connection = sqlite3.connect(self.db)
                try:
                    stored, = connection.execute(
                        "SELECT payload FROM media_schedule_queue WHERE id = ?", (queued["id"],)
                    ).fetchone()
                finally:
                    connection.close()
                if expected_status == "cancelled":
                    # A stopped post keeps its draft for a week so the owner can put it back.
                    self.assertIn(self.body["images"][0], stored)
                    media_schedule.dispatch_due(
                        schedule, Mock(), db_path=self.db, provider_configured=True,
                        now=due + media_schedule.RESTORE_FOR + timedelta(minutes=1),
                    )
                    connection = sqlite3.connect(self.db)
                    try:
                        stored, = connection.execute(
                            "SELECT payload FROM media_schedule_queue WHERE id = ?", (queued["id"],)
                        ).fetchone()
                    finally:
                        connection.close()
                self.assertNotIn(self.body["images"][0], stored or "")

    def test_x_worker_runs_while_instagram_is_busy_and_survives_its_failure(self):
        instagram_started = Event()
        x_started = Event()

        def process(platform, _schedule):
            if platform == "instagram":
                instagram_started.set()
                if not x_started.wait(1):
                    self.fail("X did not run while Instagram was blocked")
                raise SyntaxError("simulate an unexpected error in the Instagram path")
            self.assertTrue(instagram_started.wait(1))
            x_started.set()
            return 0

        with patch.object(media_schedule_worker.os, "umask"), \
                patch.object(media_schedule_worker, "release_has_worker", return_value=True), \
                patch.object(media_schedule_worker.media_schedule_runtime, "config", return_value={"ready": True}), \
                patch.object(media_schedule_worker, "_process_schedule", side_effect=process) as run:
            result = media_schedule_worker.main()
        self.assertTrue(x_started.is_set())
        self.assertCountEqual([call.args[0] for call in run.call_args_list],
                              ["instagram", "x", "instagram-ai", "x-ai"])
        self.assertEqual(result, 1)
