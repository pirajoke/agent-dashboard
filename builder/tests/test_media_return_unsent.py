"""`media_schedule_worker.py --return-unsent ID`: a post whose Buffer reply was lost and that never went out."""

import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import media_schedule_worker
from dashboard_builder import media_buffer, media_schedule, media_schedule_runtime
from dashboard_builder.media_direct_publish import PublishError
from test_media_art_x_schedule import image
from test_media_buffer import ACCOUNTS, NOW, SETTINGS, FakeBuffer
from test_media_schedule import config_input

TEXT = "A rhinoceros drawn unseen. https://example.org/a"


class ListBuffer(FakeBuffer):
    def __init__(self):
        super().__init__("x")
        self.pages, self.any_checks = {None: ([], None)}, []

    def graphql(self, query, variables):
        if query == media_buffer._ANY:
            self.any_checks.append(json.loads(json.dumps(variables)))
            page = self.pages[variables.get("after")]
            if page is None:
                return {"posts": {"edges": []}}
            nodes, cursor = page
            return {"posts": {"edges": [{"node": node} for node in nodes],
                              "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}}
        return super().graphql(query, variables)


class ReturnUnsentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "factory.db"
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db), "HOME": folder.name})
        env.start()
        self.addCleanup(env.stop)
        media_schedule_runtime.save_buffer_settings(SETTINGS)
        self.buffer = ListBuffer()
        self.schedule = media_schedule.validate_config({**config_input(), "account": ACCOUNTS["x"]}, platform="x")
        self.record = Mock(return_value={"id": 81})
        self.row = self.enqueue("rhino", TEXT)
        self.journal = self.db.parent / "direct-publisher" / f"{self.row['id']}.json"
        self.due = datetime.fromisoformat(self.row["due_at"])
        self.buffer.create_error = "provider_request_failed"
        self.tick(self.due)
        self.tick(self.due + timedelta(minutes=5))
        self.tick(self.due + timedelta(minutes=31))
        self.buffer.create_error = None
        self.assertEqual((self.saved()["status"], self.saved()["reason"]), ("blocked", "reconciliation_required"))
        self.assertEqual(self.attempt()["pending"], "buffer_post")
        self.later = datetime.now(timezone.utc) + timedelta(hours=2)

    def enqueue(self, key, text):
        return media_schedule.enqueue(self.schedule, {
            "idempotency_key": f"return-{key}", "title": "The Rhinoceros", "caption": text,
            "images": [image(1), image(2)]}, db_path=self.db, now=NOW)

    def tick(self, now):
        def publish(manifest, **options):
            return media_buffer.publish(manifest, self.journal.with_name(f"{manifest['id']}.json"), SETTINGS,
                                        self.buffer, self.record, sleep=lambda _: None, **options)

        return media_schedule.dispatch_due(self.schedule, publish, db_path=self.db, now=now,
                                           provider_configured=True, resumable=True, recover_delivery=True)

    def saved(self, job_id=None):
        with media_schedule._db(self.db) as conn:
            return dict(conn.execute("SELECT * FROM media_schedule_queue WHERE id = ?",
                                     (job_id or self.row["id"],)).fetchone())

    def attempt(self):
        return json.loads(self.journal.read_text())

    def return_unsent(self, *, dry_run=False, now=None, job_id=None):
        def confirm(manifest, at, dry):
            media_buffer.confirm_unsent(manifest, self.journal, SETTINGS, self.buffer, now=now or self.later, dry_run=dry)

        return media_schedule.return_unsent(self.schedule, job_id or self.row["id"], confirm, db_path=self.db,
                                            now=self.due + timedelta(hours=2), dry_run=dry_run)

    def node(self, **fields):
        return {"id": "otherpost0001", "channelId": self.buffer.channel["id"], "text": "Another post.",
                "createdAt": "2026-12-28T12:00:00Z", "assets": [{"id": "asset99999999"}], **fields}

    def refused(self, reason, error=PublishError, **options):
        before = self.saved(), self.attempt()
        with self.assertRaisesRegex(error, reason):
            self.return_unsent(**options)
        self.assertEqual((self.saved(), self.attempt()), before)

    def test_a_proven_absence_sends_the_same_post_exactly_once_more(self):
        self.buffer.pages = {None: ([self.node()], "next"), "next": ([], None)}
        back = self.return_unsent()
        self.assertEqual(back["status"], "queued")
        self.assertNotIn("reason", back)
        self.assertGreater(back["due_at"], self.row["due_at"])
        self.assertEqual(len(self.buffer.any_checks), 2)
        self.assertNotIn("status", self.buffer.any_checks[0]["input"]["filter"])
        self.assertEqual(len(self.buffer.created), 1)
        [sent] = self.tick(datetime.fromisoformat(back["due_at"]))
        self.assertEqual(sent["status"], "published")
        first, second = self.buffer.created
        self.assertEqual((first["text"], first["assets"]), (second["text"], second["assets"]))
        self.assertEqual(self.tick(datetime.fromisoformat(back["due_at"]) + timedelta(minutes=5)), [])
        self.refused("job_not_waiting", media_schedule.ScheduleError)

    def test_a_dry_run_names_the_slot_and_writes_nothing(self):
        before = self.saved(), self.attempt()
        planned = self.return_unsent(dry_run=True)
        self.assertEqual((self.saved(), self.attempt()), before)
        self.assertEqual(self.return_unsent()["due_at"], planned["due_at"])

    def test_the_text_or_one_file_in_buffer_keeps_the_post_stopped(self):
        asset = self.attempt()["buffer_assets"][1]
        for node in (self.node(text="A rhinoceros  drawn unseen. https://t.co/x"), self.node(assets=[{"id": asset}])):
            with self.subTest(node=node):
                self.buffer.pages = {None: ([self.node()], "next"), "next": ([node], None)}
                self.refused("possibly_published")

    def test_an_unreadable_answer_proves_nothing(self):
        for page in (None, ([self.node(assets=None)], None), ([self.node(text=None)], None), ([], "loop")):
            with self.subTest(page=page):
                self.buffer.pages = {None: page, "loop": ([], "loop")}
                self.refused("buffer_check_failed")
        with patch.object(self.buffer, "graphql", side_effect=PublishError("provider_request_failed")):
            self.refused("buffer_check_failed")

    def test_a_recent_attempt_and_a_known_buffer_post_are_left_alone(self):
        self.refused("attempt_too_recent", now=datetime.now(timezone.utc) + timedelta(minutes=30))
        state = {**self.attempt(), "pending": None, "buffer_post": "bufferpost000001"}
        self.journal.write_text(json.dumps(state))
        self.refused("possibly_published")
        self.assertEqual(self.buffer.any_checks, [])

    def test_an_interrupted_return_can_be_repeated(self):
        with patch.object(media_schedule, "_plan", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.return_unsent()
        self.assertEqual(self.saved()["reason"], "reconciliation_required")
        self.assertIsNone(self.attempt()["pending"])
        self.assertEqual(self.return_unsent()["status"], "queued")

    def test_other_rows_are_refused(self):
        queued = self.enqueue("other", "A different text.")
        self.refused("job_not_waiting", media_schedule.ScheduleError, job_id=queued["id"])
        media_schedule.cancel(self.schedule, self.row["id"], db_path=self.db, now=self.due + timedelta(hours=1))
        self.refused("job_not_waiting", media_schedule.ScheduleError)

    def run_worker(self, *args):
        out, err = io.StringIO(), io.StringIO()
        lanes = {name: media_schedule_runtime.LANES[name] for name in ("instagram", "x")}
        with patch.object(media_schedule_worker, "release_has_worker", return_value=True), \
                patch.object(media_schedule_runtime, "config",
                             side_effect=lambda platform: self.schedule if platform == "x" else None), \
                patch.object(media_schedule_runtime, "LANES", lanes), \
                patch.object(media_buffer, "UNSENT_AFTER", timedelta(0)), \
                patch.object(media_buffer, "Client", return_value=self.buffer), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = media_schedule_worker.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_the_command_touches_one_named_post_and_never_sends(self):
        job = self.row["id"]
        code, out, _ = self.run_worker("--return-unsent", job, "--dry-run")
        self.assertEqual((code, out.split()[:3]), (0, ["x", job, "would_queue"]))
        self.assertEqual(self.saved()["status"], "blocked")
        code, out, _ = self.run_worker("--return-unsent", job)
        self.assertEqual((code, out.split()[:3]), (0, ["x", job, "queued"]))
        self.assertEqual(self.saved()["status"], "queued")
        self.assertEqual(self.run_worker("--return-unsent", job), (1, "", f"x {job} job_not_waiting\n"))
        self.assertEqual(self.run_worker("--return-unsent", f"media-scheduled-{'0' * 32}"), (1, "", "job_not_found\n"))
        self.assertEqual(self.run_worker("--return-unsent")[0], 2)
        self.assertEqual(self.run_worker("--return-unsent", job, "--now")[0], 2)
        self.assertEqual(len(self.buffer.created), 1)


if __name__ == "__main__":
    unittest.main()
