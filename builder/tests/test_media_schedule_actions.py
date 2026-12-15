"""What the owner can do with a planned post from the «Пульт»: stop, return, move, edit, send now."""

import base64
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from dashboard_builder import media_direct_publish, media_schedule, media_schedule_runtime
from dashboard_builder.media_schedule import ScheduleError
import test_media_channel_directory as media_test


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
SLIDE = base64.b64encode(PNG).decode()
CONFIG = media_schedule.validate_config({
    "account": "art_test", "timezone": "Europe/Paris",
    "week": {day: [{"time": time, "source": "buffer"} for time in ("09:00", "13:00", "20:00")]
             for day in media_schedule.DAYS},
})
X_CONFIG = media_schedule.validate_config({**CONFIG, "platform": "x"}, platform="x")
NOW = datetime(2026, 12, 14, 7, tzinfo=timezone.utc)
RECEIPT = {"url": "https://www.instagram.com/p/TEST/", "publication_id": 81, "status": "published"}


class QueueActionsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.options = {"db_path": Path(folder.name) / "factory.db", "now": NOW}

    def add(self, text="Van Eyck signed the wall", config=CONFIG, **options):
        return media_schedule.enqueue(config, {
            "idempotency_key": f"edition-{abs(hash(text))}", "title": "Mirror", "caption": text,
            "images": [SLIDE, SLIDE]}, **{**self.options, **options})

    def act(self, config=CONFIG, *, at=NOW, **body):
        return media_schedule.act(config, body, **{**self.options, "now": at})

    def rows(self, at=NOW):
        return {row["id"]: row for row in media_schedule.overview(CONFIG, **{**self.options, "now": at})["queue"]}

    def dispatch(self, publish, at, **options):
        return media_schedule.dispatch_due(CONFIG, publish, provider_configured=True,
                                           **{**self.options, "now": at}, **options)

    def refuse(self, code, **body):
        with self.assertRaises(ScheduleError) as caught:
            self.act(**body)
        self.assertEqual(caught.exception.message, code)

    def test_stopped_post_returns_to_its_own_slot_with_its_slides(self):
        row = self.add()
        stopped = self.act(cancel_id=row["id"])
        self.assertEqual((stopped["status"], stopped["actions"]), ("cancelled", ["restore", "edit"]))
        self.assertEqual(self.act(cancel_id=row["id"])["reason"], "owner_cancelled")
        self.assertEqual(self.rows()[row["id"]]["reason"], "owner_cancelled")
        publish = Mock(return_value=RECEIPT)
        due = datetime.fromisoformat(row["due_at"])
        self.assertEqual(self.dispatch(publish, due - timedelta(seconds=30)), [])

        back = self.act(restore_id=row["id"])
        self.assertEqual((back["status"], back["due_at"]), ("queued", row["due_at"]))
        self.assertEqual(self.act(restore_id=row["id"])["due_at"], row["due_at"])
        self.dispatch(publish, due)
        publish.assert_called_once()
        self.assertEqual(publish.call_args.args[0]["images"], [SLIDE, SLIDE])
        self.refuse("job_already_claimed", cancel_id=row["id"])
        self.refuse("job_already_claimed", restore_id=row["id"])

    def test_returned_post_takes_the_next_free_slot_when_its_own_is_taken_or_past(self):
        first = self.add("one")
        self.act(cancel_id=first["id"])
        second = self.add("two")
        self.assertEqual(second["due_at"], first["due_at"])
        self.assertGreater(self.act(restore_id=first["id"])["due_at"], second["due_at"])
        self.act(cancel_id=second["id"])
        late = datetime.fromisoformat(second["due_at"]) + timedelta(days=2)
        self.assertGreater(self.act(at=late, restore_id=second["id"])["due_at"], late.isoformat())

    def test_same_text_is_never_planned_twice_by_returning_or_editing(self):
        first = self.add("one")
        self.act(cancel_id=first["id"])
        again = media_schedule.enqueue(CONFIG, {"idempotency_key": "another-key", "title": "Copy",
                                                "caption": "one", "images": [SLIDE, SLIDE]}, **self.options)
        self.assertEqual(again["status"], "queued")
        self.refuse("duplicate_post", restore_id=first["id"])
        other = self.add("two")
        self.refuse("duplicate_post", edit_id=other["id"], title="Copy", text="  one ")

    def test_move_takes_only_a_free_slot_of_the_calendar(self):
        first, second = self.add("one"), self.add("two")
        free = next(slot["due_at"] for slot in media_schedule.overview(CONFIG, **self.options)["slots"]
                    if slot["status"] == "free")
        for wrong in (second["due_at"], "2026-12-14T10:00:00+00:00", "2026-12-01T08:00:00.000000+00:00", None, 5):
            with self.subTest(due_at=wrong):
                self.refuse("slot_unavailable", move_id=first["id"], due_at=wrong)
        self.assertEqual(self.act(move_id=first["id"], due_at=free)["due_at"], free)
        third = self.add("three")
        self.assertEqual(third["due_at"], first["due_at"])

    def test_publish_now_goes_through_the_same_single_send(self):
        row, later = self.add("one"), self.add("two")
        publish = Mock(return_value=RECEIPT)
        self.assertEqual(self.act(now_id=later["id"])["status"], "queued")
        repeated = self.act(at=NOW + timedelta(seconds=3), now_id=later["id"])
        self.assertEqual(repeated["due_at"], NOW.isoformat(timespec="microseconds"))
        sent, = self.dispatch(publish, NOW + timedelta(seconds=20))
        self.assertEqual((sent["id"], sent["status"]), (later["id"], "published"))
        self.assertEqual(self.dispatch(publish, NOW + timedelta(seconds=50)), [])
        publish.assert_called_once()
        self.refuse("job_already_claimed", now_id=later["id"])
        self.assertEqual(self.rows()[row["id"]]["status"], "queued")

    def test_edit_keeps_slides_and_slot_and_old_page_cannot_act_on_old_wording(self):
        row = self.add()
        edited = self.act(edit_id=row["id"], title=" New title ", text="A better line")
        self.assertNotEqual(edited["id"], row["id"])
        self.assertEqual((edited["title"], edited["text"], edited["due_at"], edited["image_count"]),
                         ("New title", "A better line", row["due_at"], 2))
        self.refuse("job_not_found", now_id=row["id"])
        self.refuse("invalid_caption", edit_id=edited["id"], title="New title", text=" ")
        publish = Mock(return_value=RECEIPT)
        self.dispatch(publish, datetime.fromisoformat(row["due_at"]))
        manifest = publish.call_args.args[0]
        self.assertEqual((manifest["id"], manifest["caption"], manifest["images"]),
                         (edited["id"], "A better line", [SLIDE, SLIDE]))

    def test_x_edit_respects_the_account_text_limit(self):
        row = self.add(config=X_CONFIG)
        with self.assertRaises(ScheduleError) as caught:
            self.act(X_CONFIG, edit_id=row["id"], title="Mirror", text="long " * 80)
        self.assertEqual(caught.exception.message, "x_text_too_long")
        self.assertEqual(self.act(X_CONFIG, edit_id=row["id"], title="Mirror", text="short")["text"], "short")

    def test_refused_post_can_be_corrected_but_a_possibly_sent_one_cannot(self):
        outcomes = [
            (media_direct_publish.Rejected("provider_rejected"), "provider_rejected", ["restore", "edit", "cancel"]),
            (media_direct_publish.Rejected("editorial_topic_blocked"), "editorial_topic_blocked",
             ["restore", "edit", "cancel"]),
            (media_direct_publish.Rejected("delivery_failed"), "delivery_failed", ["cancel"]),
            (TimeoutError(), "reconciliation_required", ["cancel"]),
        ]
        for number, (error, reason, actions) in enumerate(outcomes):
            with self.subTest(reason=reason):
                row = self.add(f"post {number}")
                due = datetime.fromisoformat(row["due_at"])
                blocked, = self.dispatch(Mock(side_effect=error), due)
                self.assertEqual((blocked["status"], blocked["reason"], blocked["actions"]), ("blocked", reason, actions))
                if "restore" in actions:
                    self.assertEqual(self.act(at=due, restore_id=row["id"])["status"], "queued")
                    self.act(at=due, cancel_id=row["id"])
                    continue
                self.refuse("job_already_claimed", restore_id=row["id"])
                hidden = self.act(at=due, cancel_id=row["id"])
                self.assertEqual((hidden["status"], hidden["reason"], hidden["actions"]),
                                 ("cancelled", "owner_cancelled", []))
                # Taken off the list, the text still counts as possibly published.
                copy = media_schedule.enqueue(CONFIG, {
                    "idempotency_key": f"copy-of-{number}", "title": "Copy", "caption": f"post {number}",
                    "images": [SLIDE, SLIDE]}, **{**self.options, "now": due})
                self.assertTrue(copy["reused"])

    def test_planning_the_same_text_again_closes_its_refused_copy(self):
        row = self.add()
        due = datetime.fromisoformat(row["due_at"])
        self.dispatch(Mock(side_effect=media_direct_publish.Rejected("provider_rejected")), due)
        media_schedule.enqueue(CONFIG, {"idempotency_key": "second-try", "title": "Mirror", "images": [SLIDE, SLIDE],
                                        "caption": "Van Eyck signed the wall"}, **{**self.options, "now": due})
        rows = self.rows(due)
        self.assertEqual(sorted(item["status"] for item in rows.values()), ["cancelled", "queued"])
        self.assertEqual(rows[row["id"]]["reason"], "replaced")

    def test_expired_send_guard_keeps_its_system_cancellation_reason(self):
        row = self.add()
        due = datetime.fromisoformat(row["due_at"])
        self.dispatch(Mock(side_effect=media_direct_publish.NotSent("slot_expired")), due)
        expired = self.rows(due)[row["id"]]
        self.assertEqual((expired["status"], expired["reason"], expired["due_at"]),
                         ("cancelled", "slot_expired", row["due_at"]))

    def test_slides_stay_for_a_week_after_a_stop_then_only_text_and_cover_remain(self):
        big = base64.b64encode(PNG + b"\0" * media_schedule.COMPACT_ABOVE).decode()
        row = media_schedule.enqueue(CONFIG, {"idempotency_key": "big-slides", "title": "Mirror", "caption": "Big",
                                              "images": [big, big]}, **self.options)
        self.act(cancel_id=row["id"])
        week = datetime.fromisoformat(row["due_at"]) + media_schedule.RESTORE_FOR
        self.dispatch(None, week - timedelta(hours=1))
        self.assertEqual(self.rows(week)[row["id"]]["actions"], ["restore", "edit"])
        self.dispatch(None, week + timedelta(hours=1))
        kept = self.rows(week)[row["id"]]
        self.assertEqual((kept["actions"], kept["text"], kept["image_count"]), ([], "Big", 2))
        self.assertIsNone(media_schedule.image(CONFIG, row["id"], "1", db_path=self.options["db_path"]))
        self.refuse("job_already_claimed", restore_id=row["id"])

    def test_images_are_served_from_the_draft_only(self):
        row = self.add()
        db = self.options["db_path"]
        self.assertEqual(media_schedule.image(CONFIG, row["id"], "2", db_path=db), (PNG, "image/png"))
        self.assertIsNone(media_schedule.image(CONFIG, row["id"], "3", db_path=db))
        self.assertIsNone(media_schedule.image(X_CONFIG, row["id"], "1", db_path=db))
        for job_id, number in (("../x", "1"), (row["id"], "-1"), (row["id"], "1a"), (None, "1")):
            with self.subTest(number=number), self.assertRaises(ScheduleError):
                media_schedule.image(CONFIG, job_id, number, db_path=db)
        links = media_schedule.enqueue(CONFIG, {"idempotency_key": "linked-slides", "title": "Links", "caption": "Links",
                                                "images": ["https://example.com/1.jpg", "https://example.com/2.jpg"]},
                                       **self.options)
        self.assertIsNone(media_schedule.image(CONFIG, links["id"], "1", db_path=db))
        self.assertFalse(links["has_cover"])

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("sips"), "macOS only")
    def test_cover_is_a_small_jpeg_of_the_first_slide(self):
        row = self.add()
        self.assertTrue(row["has_cover"])
        data, mime = media_schedule.image(CONFIG, row["id"], "0", db_path=self.options["db_path"])
        self.assertEqual((data[:3], mime), (b"\xff\xd8\xff", "image/jpeg"))

    def test_old_database_gains_the_new_columns_with_text_for_waiting_drafts(self):
        db = self.options["db_path"]
        row = self.add()
        with sqlite3.connect(db) as conn:
            conn.execute("DROP INDEX media_schedule_unread")
            for column in ("text", "image_count", "cover"):
                conn.execute(f"ALTER TABLE media_schedule_queue DROP COLUMN {column}")
        saved = self.rows()[row["id"]]
        self.assertEqual((saved["text"], saved["image_count"], saved["actions"]),
                         ("Van Eyck signed the wall", 2, ["cancel", "now", "move", "edit"]))

    def test_rows_written_by_the_release_before_stay_readable_after_a_rollback(self):
        big = base64.b64encode(PNG + b"\0" * media_schedule.COMPACT_ABOVE).decode()
        row = media_schedule.enqueue(CONFIG, {"idempotency_key": "big-slides", "title": "Mirror", "caption": "Big",
                                              "images": [big, big]}, **self.options)
        self.act(cancel_id=row["id"])
        new_id = "media-scheduled-" + "a" * 32
        draft = json.dumps({"title": "Old", "caption": "Planned by the old release", "images": [SLIDE, SLIDE]})
        with sqlite3.connect(self.options["db_path"]) as conn:
            # What the old release does: drops a stopped draft at once and knows nothing of the new columns.
            conn.execute("UPDATE media_schedule_queue SET payload = 'sha256:' || hex(randomblob(32)) WHERE id = ?",
                         (row["id"],))
            conn.execute("INSERT INTO media_schedule_queue (id, account, request_key, payload, title, due_at, status) "
                         "VALUES (?, 'art_test', 'old-release', ?, 'Old', ?, 'queued')", (new_id, draft, row["due_at"]))
        rows = self.rows()
        self.assertEqual((rows[row["id"]]["has_draft"], rows[row["id"]]["actions"]), (False, []))
        self.refuse("job_already_claimed", restore_id=row["id"])
        self.refuse("job_already_claimed", edit_id=row["id"], title="Mirror", text="New")
        self.assertEqual((rows[new_id]["text"], rows[new_id]["image_count"]), ("Planned by the old release", 2))
        self.refuse("duplicate_post", edit_id=self.add("Other")["id"], title="Copy", text="Planned by the old release")
        publish = Mock(return_value=RECEIPT)
        self.assertEqual(self.dispatch(publish, datetime.fromisoformat(row["due_at"]))[0]["status"], "published")

    def test_planned_row_without_its_slides_is_refused_and_does_not_stop_the_queue(self):
        row, after = self.add("one"), self.add("two")
        with sqlite3.connect(self.options["db_path"]) as conn:
            conn.execute("UPDATE media_schedule_queue SET payload = 'sha256:0' WHERE id = ?", (row["id"],))
        publish = Mock(return_value=RECEIPT)
        refused, = self.dispatch(publish, datetime.fromisoformat(row["due_at"]))
        self.assertEqual((refused["status"], refused["reason"], refused["actions"]),
                         ("blocked", "draft_unavailable", ["cancel"]))
        publish.assert_not_called()
        self.assertEqual(self.dispatch(publish, datetime.fromisoformat(after["due_at"]))[0]["status"], "published")

    def test_new_post_is_planned_in_the_chosen_slot_or_not_at_all(self):
        first = self.add("first")
        body = {"idempotency_key": "chosen-slot", "title": "Mirror", "caption": "Later", "images": [SLIDE, SLIDE]}
        for wrong in (first["due_at"], "2026-12-14T03:21:00+00:00", None, 5):
            with self.subTest(due_at=wrong):
                self.refuse("slot_unavailable", **body, due_at=wrong)
        self.assertEqual(list(self.rows()), [first["id"]])
        free = [slot["due_at"] for slot in media_schedule.overview(CONFIG, **self.options)["slots"]
                if slot["status"] == "free"]
        saved = self.act(**body, due_at=free[3])
        self.assertEqual((saved["status"], saved["due_at"]), ("queued", free[3]))
        # A repeated request after a lost reply finds the same post instead of a taken slot.
        self.assertEqual(self.act(**body, due_at=free[3])["id"], saved["id"])

    def test_post_that_needs_the_owner_is_listed_next_to_a_full_queue(self):
        lost = self.add()
        with sqlite3.connect(self.options["db_path"]) as conn:
            conn.execute("UPDATE media_schedule_queue SET status = 'blocked', reason = 'reconciliation_required', due_at = '2026-08-01T07:00:00.000000+00:00' WHERE id = ?", (lost["id"],))
            conn.executemany(
                "INSERT INTO media_schedule_queue (id, account, request_key, payload, title, due_at, status) "
                "SELECT ?1, account, ?1, payload, title, ?2, ?3 FROM media_schedule_queue WHERE id = ?4",
                [(f"copy-{n}", (NOW + timedelta(days=n - 100, minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00"),
                  "published" if n < 100 else "queued", lost["id"]) for n in range(190)])
        conn.close()
        rows = self.rows()
        self.assertIn(lost["id"], rows)
        self.assertEqual(sum(row["status"] == "queued" for row in rows.values()), 90)


class QueueActionRoutesTest(unittest.TestCase):
    PATH = "/api/media/factory/schedule"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.home / "factory.db")})
        env.start()
        self.addCleanup(env.stop)
        self.request = media_test.MediaChannelDirectoryTest.request.__get__(self)
        path = self.home / "posting-schedule.json"
        path.write_text(json.dumps(CONFIG))
        path.chmod(0o600)

    def test_owner_acts_and_sees_slides_while_others_get_nothing(self):
        row = self.request("POST", self.PATH, body={
            "idempotency_key": "route-edition", "title": "Mirror", "caption": "Look", "images": [SLIDE, SLIDE]})["json"]
        image = f"{self.PATH}/image?platform=instagram&id={row['id']}&n=1"
        self.assertEqual(self.request(path=image, owner=False)["status"], 401)
        self.assertEqual(self.request("POST", self.PATH, owner=False, body={"now_id": row["id"]})["status"], 401)
        shown = self.request(path=image)
        self.assertEqual(shown["status"], 200)
        self.assertEqual(self.request(path=image.replace("n=1", "n=9"))["status"], 404)
        self.assertEqual(self.request(path=image.replace("instagram", "tiktok"))["status"], 404)
        self.assertEqual(self.request(path=image.replace("n=1", "n=x"))["status"], 400)

        # Without a live worker the post would only lose its slot.
        self.assertEqual(self.request("POST", self.PATH, body={"now_id": row["id"]})["status"], 409)
        media_schedule_runtime.record_health(provider_configured=True, editorial_filter=True)
        self.assertEqual(self.request("POST", self.PATH, body={"now_id": row["id"]})["status"], 200)
        self.assertEqual(self.request("POST", self.PATH, body={"cancel_id": row["id"]})["json"]["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
