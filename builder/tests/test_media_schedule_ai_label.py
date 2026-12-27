"""A reel with a synthetic voice goes out with Instagram's own AI label, and only such a post does."""

from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import patch

from dashboard_builder import media_schedule, media_schedule_runtime
import media_schedule_worker
from test_media_art_x_schedule import image
from test_media_buffer import NOW
import test_media_buffer_retry as retry_tests
from test_media_buffer_retry import FIRST, SPAM
import test_media_schedule_video as video_tests


PLAIN = {"type": "reel", "shouldShareToFeed": True}
LABELLED = {**PLAIN, "isAiGenerated": True}


class AiLabelTest(unittest.TestCase):
    """Reels through the owner queue and Buffer, with the video tests' fixtures."""

    fixture = video_tests.VideoScheduleTest
    setUp, config, body, enqueue, buffer, tick = (
        fixture.setUp, fixture.config, fixture.body, fixture.enqueue, fixture.buffer, fixture.tick)

    def label(self, job_id, value=True, platform="instagram"):
        return media_schedule.act(self.config(platform), {"label_id": job_id, "ai_generated": value},
                                  db_path=self.db, now=NOW)

    def sent(self, buffer):
        return [post["metadata"]["instagram"] for post in buffer.created]

    def test_label_is_stored_shown_and_sent_only_when_asked(self):
        plain = self.enqueue("instagram")
        labelled = self.enqueue("instagram", self.body(idempotency_key="voice-reel-example",
                                                       caption="A synthetic voice reads.", ai_generated=True))
        self.assertNotIn("ai_generated", plain)
        self.assertIs(labelled["ai_generated"], True)
        queue = {row["id"]: row for row in
                 media_schedule.overview(self.config("instagram"), db_path=self.db, now=NOW)["queue"]}
        self.assertNotIn("ai_generated", queue[plain["id"]])
        self.assertIs(queue[labelled["id"]]["ai_generated"], True)
        for row, expected in ((plain, PLAIN), (labelled, LABELLED)):
            with self.subTest(labelled=row is labelled):
                buffer = self.buffer("instagram")
                published, = self.tick("instagram", row, buffer)
                self.assertEqual(published["status"], "published")
                self.assertEqual(self.sent(buffer), [expected])
                # The receipt and the journal know the post, not the label.
                state = json.loads((self.home / "journal" / f"{row['id']}.json").read_text())
                self.assertNotIn("ai_generated", json.dumps(state))

    def test_label_leaves_edition_and_idempotency_of_the_text_unchanged(self):
        labelled = self.enqueue("instagram", self.body(ai_generated=True))
        self.assertEqual(self.enqueue("instagram", self.body(ai_generated=True))["id"], labelled["id"])
        # A repeat that does not mention the label gets the same labelled post.
        self.assertEqual(self.enqueue("instagram")["ai_generated"], True)
        # The same text under a new key is the same post, with or without asking for the label.
        self.assertTrue(self.enqueue("instagram", self.body(idempotency_key="video-draft-reload"))["reused"])
        plain = self.enqueue("instagram", self.body(idempotency_key="plain-reel-example", caption="Plain words."))
        for body in (self.body(idempotency_key="plain-reel-example", caption="Plain words.", ai_generated=True),
                     self.body(idempotency_key="plain-reel-reload", caption="Plain words.", ai_generated=True)):
            with self.subTest(key=body["idempotency_key"]):
                with self.assertRaisesRegex(media_schedule.ScheduleError, "^idempotency_conflict$"):
                    self.enqueue("instagram", body)
        self.assertEqual(self.enqueue("instagram", self.body(idempotency_key="plain-reel-example",
                                                             caption="Plain words.", ai_generated=False))["id"],
                         plain["id"])
        editions = {}
        with media_schedule._db(self.db) as conn:
            for row in conn.execute("SELECT id, edition, payload FROM media_schedule_queue"):
                editions[row["id"]] = row["edition"]
                self.assertNotIn("ai_generated", row["payload"])
        self.assertEqual(editions[labelled["id"]], media_schedule._payload_digest("Two shapes in motion."))

    def test_label_is_refused_for_x_and_for_anything_but_a_boolean(self):
        for platform, value, reason in (("x", True, "ai_generated_instagram_only"),
                                        ("instagram", "yes", "invalid_ai_generated"),
                                        ("instagram", 1, "invalid_ai_generated")):
            with self.subTest(platform=platform, value=value):
                with self.assertRaisesRegex(media_schedule.ScheduleError, f"^{reason}$"):
                    self.enqueue(platform, self.body(ai_generated=value))
        self.assertNotIn("ai_generated", self.enqueue("x", self.body(ai_generated=False)))
        self.assertEqual(media_schedule.overview(self.config("instagram"), db_path=self.db, now=NOW)["queue"], [])

    def test_owner_labels_a_queued_post_and_the_label_survives_move_now_and_edit(self):
        row = self.enqueue("instagram")
        labelled = self.label(row["id"])
        self.assertEqual((labelled["id"], labelled["ai_generated"], labelled["status"]), (row["id"], True, "queued"))
        self.assertEqual(self.label(row["id"])["ai_generated"], True, "repeating after a lost reply is harmless")
        self.assertNotIn("ai_generated", self.label(row["id"], False))
        self.label(row["id"])
        later = media_schedule.overview(self.config("instagram"), db_path=self.db, now=NOW)["slots"][-1]["due_at"]
        moved = media_schedule.act(self.config("instagram"), {"move_id": row["id"], "due_at": later},
                                   db_path=self.db, now=NOW)
        self.assertEqual((moved["due_at"], moved["ai_generated"]), (later, True))
        edited = media_schedule.act(self.config("instagram"),
                                    {"edit_id": row["id"], "title": "New title", "text": "A synthetic voice reads."},
                                    db_path=self.db, now=NOW)
        self.assertNotEqual(edited["id"], row["id"])
        self.assertEqual(edited["ai_generated"], True)
        due = datetime.fromisoformat(media_schedule.publish_now(self.config("instagram"), edited["id"],
                                                                db_path=self.db, now=NOW)["due_at"])
        buffer = self.buffer("instagram")
        published, = self.tick("instagram", {"id": edited["id"], "due_at": due.isoformat()}, buffer)
        self.assertEqual((published["status"], published["ai_generated"]), ("published", True))
        self.assertEqual(self.sent(buffer), [LABELLED])
        self.assertEqual(buffer.created[0]["text"], "A synthetic voice reads.")
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^job_already_claimed$"):
            self.label(edited["id"], False)

    def test_label_is_refused_for_x_lane_rows_and_unknown_ids(self):
        row = self.enqueue("x")
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^ai_generated_instagram_only$"):
            self.label(row["id"], platform="x")
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^invalid_job_id$"):
            self.label("not-a-job")
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^job_not_found$"):
            self.label(row["id"])  # Another lane's row.
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^invalid_ai_generated$"):
            self.label(self.enqueue("instagram")["id"], None)

    def test_label_set_after_a_refused_send_does_not_break_its_journal(self):
        row = self.enqueue("instagram")
        buffer = self.buffer("instagram")
        buffer.channel["isLocked"] = True
        moved, = self.tick("instagram", row, buffer)
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "send_failed"))
        self.assertTrue((self.home / "journal" / f"{row['id']}.json").is_file())
        self.assertEqual(buffer.created, [])
        self.label(row["id"])
        buffer.channel["isLocked"] = False
        published, = self.tick("instagram", moved, buffer)
        self.assertEqual(published["status"], "published")
        self.assertEqual(self.sent(buffer), [LABELLED])

    def test_old_queue_rows_without_the_column_keep_working(self):
        row = self.enqueue("instagram")
        with media_schedule._db(self.db) as conn:
            conn.execute("ALTER TABLE media_schedule_queue DROP COLUMN ai_generated")
        self.assertEqual(self.enqueue("instagram")["id"], row["id"])
        queued, = media_schedule.overview(self.config("instagram"), db_path=self.db, now=NOW)["queue"]
        self.assertNotIn("ai_generated", queued)
        buffer = self.buffer("instagram")
        self.tick("instagram", row, buffer)
        self.assertEqual(self.sent(buffer), [PLAIN])

    def test_without_buffer_a_labelled_post_waits_instead_of_going_out_unlabelled(self):
        config = self.config("instagram")
        body = {"idempotency_key": "labelled-carousel", "title": "Slides", "caption": "Slides read aloud.",
                "images": [image(1), image(2)], "ai_generated": True}
        row = media_schedule.enqueue(config, body, db_path=self.db, now=NOW)
        due = datetime.fromisoformat(row["due_at"])
        dispatch = media_schedule.dispatch_due
        with patch.dict(os.environ, {media_schedule_worker.TOKEN_NAMES["instagram"]: "test-placeholder"}), \
                patch.object(media_schedule_runtime, "buffer_settings", return_value=None), \
                patch.object(media_schedule_worker, "_load_blocked_topic", return_value=lambda *_: False), \
                patch.object(media_schedule_worker, "api_request") as direct, \
                patch.object(media_schedule, "dispatch_due", side_effect=lambda *args, **kw: dispatch(*args, now=due, **kw)):
            self.assertEqual(media_schedule_worker._process_schedule("instagram", config), 0)
        direct.assert_not_called()
        waiting, = media_schedule.overview(config, db_path=self.db, now=due)["queue"]
        self.assertEqual((waiting["status"], waiting["reason"], waiting["ai_generated"]),
                         ("queued", "waiting_provider", True))


class AiLabelRetryTest(unittest.TestCase):
    """A labelled post keeps its label through Buffer's automatic retry and a restriction edit."""

    fixture = retry_tests.MediaBufferRetryTest
    setUp, use_row, tick, end_network_check = fixture.setUp, fixture.use_row, fixture.tick, fixture.end_network_check

    def enqueue(self, key="example", caption="Example caption.", images=None):
        return media_schedule.enqueue(self.schedule, {
            "idempotency_key": f"test-retry-{key}", "title": "Example draft", "caption": caption,
            "images": images if images is not None else [image(1), image(2)], "ai_generated": True,
        }, db_path=self.db, now=NOW)

    def labels(self):
        return [post["metadata"]["instagram"].get("isAiGenerated") for post in self.buffer.created]

    def test_retry_of_a_failed_delivery_is_labelled_again(self):
        [moved] = self.tick()
        self.assertEqual((moved["reason"], moved["ai_generated"]), ("delivery_retry", True))
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^job_already_claimed$"):
            media_schedule.act(self.schedule, {"label_id": moved["id"], "ai_generated": False},
                               db_path=self.db, now=self.due)
        [published] = self.tick(datetime.fromisoformat(moved["due_at"]))
        self.assertEqual(published["status"], "published")
        self.assertEqual(self.labels(), [True, True])

    def test_retry_of_a_compacted_draft_is_labelled_again(self):
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            [blocked] = self.tick(enabled=False)
        self.assertFalse(blocked["has_draft"])
        later = self.due + timedelta(days=8)
        [moved] = self.tick(later)
        [published] = self.tick(datetime.fromisoformat(moved["due_at"]))
        self.assertEqual((published["status"], published["ai_generated"]), ("published", True))
        self.assertEqual(self.labels(), [True, True])

    def test_restricted_post_cannot_be_relabelled_but_its_edited_copy_keeps_the_label(self):
        self.buffer.failures[FIRST] = {"message": SPAM}
        [blocked] = self.tick()
        self.end_network_check()
        with self.assertRaisesRegex(media_schedule.ScheduleError, "^job_already_claimed$"):
            media_schedule.act(self.schedule, {"label_id": blocked["id"], "ai_generated": False},
                               db_path=self.db, now=self.due)
        edited = media_schedule.edit(self.schedule, blocked["id"], "New title", "Changed caption.",
                                     db_path=self.db, now=self.due)
        self.assertEqual((edited["reason"], edited["ai_generated"]), ("restriction_edited", True))


if __name__ == "__main__":
    unittest.main()
