"""An Instagram «potential spam» refusal is often followed by the post going out anyway.

Buffer then lists the network's own record of it (status sent, via network). The queue looks for that
record a few times over a day before the refusal counts, and it never sends the post again meanwhile.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import contextlib
import io
import os
from unittest.mock import patch

import media_schedule_worker
from dashboard_builder import media_buffer, media_day_report, media_schedule, media_schedule_runtime
from test_media_art_x_schedule import image
from test_media_buffer import SETTINGS
import test_media_buffer_retry as retry_test
from test_media_buffer_retry import FIRST, LINK, SPAM, RetryBuffer
from test_media_schedule import config_input


def wire(at):
    return at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class NetworkBuffer(RetryBuffer):
    def __init__(self):
        super().__init__()
        self.failures = {FIRST: {"message": SPAM}}
        self.network = []  # (visible_from, node): Buffer syncs the network's record after a while
        self.network_checks = []
        self.network_error = None
        self.clock = None

    def graphql(self, query, variables):
        if query == media_buffer._NETWORK:
            self.network_checks.append(self.clock)
            if self.network_error:
                raise self.network_error
            nodes = [node for visible, node in self.network if visible <= self.clock]
            nodes.sort(key=lambda node: node["createdAt"], reverse=True)
            return {"posts": {"edges": [{"node": node} for node in nodes],
                              "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        return super().graphql(query, variables)


class NetworkCopyTest(unittest.TestCase):
    _base = retry_test.MediaBufferRetryTest
    use_row, enqueue, attempt = _base.use_row, _base.enqueue, _base.attempt

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "factory.db"
        self.buffer = NetworkBuffer()
        self.schedule = media_schedule.validate_config({**config_input(), "account": self.buffer.channel["name"]})
        self.record = Mock(return_value={"id": 81})
        self.use_row(self.enqueue())

    def confirm(self, manifest, since, *, dry_run=False):
        journal = self.journal.with_name(f"{manifest['id']}.json")
        return media_buffer.find_network_copy(manifest, journal, SETTINGS, self.buffer, self.record,
                                              since=since, dry_run=dry_run)

    def tick(self, at=None):
        now = at or self.due
        self.buffer.clock = now

        def publish(manifest, **options):
            journal = self.journal.with_name(f"{manifest['id']}.json")
            return media_buffer.publish(manifest, journal, SETTINGS, self.buffer, self.record,
                                        sleep=lambda _: None, **options)

        return media_schedule.dispatch_due(self.schedule, publish, db_path=self.db, now=now,
                                           provider_configured=True, resumable=True, recover_delivery=True,
                                           confirm_network=self.confirm)

    def network_copy(self, after, *, visible_after=None, **fields):
        created = self.due + after
        node = {"id": f"networkpost{len(self.buffer.network):05d}", "status": "sent", "via": "network",
                "channelId": self.buffer.channel["id"], "text": "Example caption.\n", "externalLink": LINK,
                "createdAt": wire(created), "sentAt": wire(created), **fields}
        self.buffer.network.append((self.due + (visible_after or after), node))
        return node

    def refuse(self):
        [blocked] = self.tick()
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "provider_restricted"))
        return blocked

    def queue_row(self, job_id, now):
        rows = media_schedule.overview(self.schedule, db_path=self.db, now=now)["queue"]
        return next(row for row in rows if row["id"] == job_id)

    def run_until(self, end, step=timedelta(minutes=1)):
        at, results = self.due + step, []
        while at <= self.due + end:
            results.extend(row for row in self.tick(at) if row["id"] == self.row["id"])
            at += step
        return results

    def test_a_refusal_waits_for_the_check_and_offers_no_way_to_send_again(self):
        blocked = self.refuse()
        self.assertTrue(blocked["network_check"])
        self.assertEqual(blocked["actions"], [])
        self.assertTrue(media_schedule.lane_paused(self.schedule, db_path=self.db, now=self.due))
        for action in (media_schedule.restore, media_schedule.publish_now, media_schedule.cancel):
            with self.assertRaisesRegex(media_schedule.ScheduleError, "job_already_claimed"):
                action(self.schedule, blocked["id"], db_path=self.db, now=self.due)
        with self.assertRaisesRegex(media_schedule.ScheduleError, "job_already_claimed"):
            media_schedule.edit(self.schedule, blocked["id"], "New", "Changed caption.", db_path=self.db, now=self.due)
        self.assertEqual(self.enqueue("same-text-again")["id"], blocked["id"])
        self.assertEqual(len(self.buffer.created), 1)

    def test_post_that_went_out_after_a_minute_becomes_published(self):
        self.refuse()
        self.network_copy(timedelta(seconds=54))
        self.assertEqual(self.tick(self.due + timedelta(minutes=1)), [])
        self.assertEqual(self.buffer.network_checks, [])
        [published] = self.tick(self.due + timedelta(minutes=2))
        self.assertEqual((published["status"], published["url"], published["publication_id"]),
                         ("published", LINK, 81))
        self.assertNotIn("network_check", published)
        self.record.assert_called_once()
        self.assertEqual(self.record.call_args.args[0]["url"], LINK)
        self.assertEqual(self.attempt()["receipt"]["url"], LINK)
        # The warning may be real: the pause stays.
        self.assertTrue(media_schedule.lane_paused(self.schedule, db_path=self.db, now=self.due + timedelta(hours=23)))
        self.assertEqual(self.run_until(timedelta(hours=26), step=timedelta(minutes=30)), [])
        self.assertEqual(len(self.buffer.network_checks), 1)
        self.assertEqual(len(self.buffer.created), 1)

    def test_post_that_went_out_after_twenty_minutes_is_found_on_a_later_check(self):
        self.refuse()
        self.network_copy(timedelta(minutes=20))
        found = self.run_until(timedelta(minutes=70))
        self.assertEqual([row["status"] for row in found], ["blocked", "blocked", "blocked", "published"])
        self.assertEqual(self.buffer.network_checks, [self.due + timedelta(minutes=m) for m in (2, 5, 15, 60)])
        self.assertEqual(found[-1]["url"], LINK)
        self.assertEqual(len(self.buffer.created), 1)

    def test_post_that_never_went_out_stays_refused_after_the_last_check(self):
        self.refuse()
        self.run_until(timedelta(hours=30), step=timedelta(minutes=1))
        self.assertEqual(len(self.buffer.network_checks), len(media_schedule.NETWORK_CHECKS))
        self.assertLessEqual(self.buffer.network_checks[-1], self.due + timedelta(hours=24, minutes=1))
        row = self.queue_row(self.row["id"], self.due + timedelta(hours=30))
        self.assertEqual((row["status"], row["reason"]), ("blocked", "provider_restricted"))
        self.assertNotIn("network_check", row)
        self.assertNotIn("network_unchecked", row)
        self.assertEqual(row["actions"], ["edit", "cancel"])
        self.record.assert_not_called()
        self.assertEqual(len(self.buffer.created), 1)

    def test_a_check_nobody_runs_gives_the_post_back_to_the_owner(self):
        self.refuse()
        planned = self.due + media_schedule.NETWORK_CHECKS[0]
        # The lane lost Buffer: no look is made. A look that can still be repeated keeps the lock.
        still = self.queue_row(self.row["id"], planned + media_schedule.CHECK_PATIENCE)
        self.assertEqual((still["network_check"], still["actions"]), (True, []))
        later = planned + media_schedule.NETWORK_CHECK_ABANDONED + timedelta(minutes=1)
        row = self.queue_row(self.row["id"], later)
        self.assertNotIn("network_check", row)
        self.assertTrue(row["network_unchecked"])
        self.assertEqual((row["status"], row["actions"]), ("blocked", ["edit", "cancel"]))
        media_schedule.cancel(self.schedule, row["id"], db_path=self.db, now=later)
        self.assertEqual(self.queue_row(self.row["id"], later)["status"], "cancelled")
        self.assertEqual(len(self.buffer.created), 1)

    def test_a_late_look_holds_the_post_until_it_answers(self):
        self.refuse()
        self.network_copy(timedelta(minutes=1))
        later = self.due + media_schedule.NETWORK_CHECKS[0] + media_schedule.NETWORK_CHECK_ABANDONED + timedelta(hours=1)
        confirm, seen = self.confirm, []

        def owner_acts_meanwhile(manifest, since, **options):
            seen.append(self.queue_row(self.row["id"], later))
            with self.assertRaises(media_schedule.ScheduleError):
                media_schedule.cancel(self.schedule, self.row["id"], db_path=self.db, now=later)
            return confirm(manifest, since, **options)

        self.confirm = owner_acts_meanwhile
        self.tick(later)
        self.assertEqual([(row["network_check"], row["actions"]) for row in seen], [(True, [])])
        row = self.queue_row(self.row["id"], later)
        self.assertEqual((row["status"], row["url"]), ("published", LINK))
        self.assertEqual(len(self.buffer.created), 1)

    def test_dry_run_goes_on_after_a_post_it_cannot_look_up(self):
        later = self.mark_legacy(timedelta(days=3))

        def broken(manifest, since, **options):
            raise ValueError("unreadable journal")

        self.assertEqual(media_schedule.check_old_refusals(self.schedule, broken, db_path=self.db, now=later,
                                                           dry_run=True),
                         [{"id": self.row["id"], "result": "check_failed"}])

    def test_other_posts_with_similar_text_are_not_taken_for_ours(self):
        self.refuse()
        self.network_copy(timedelta(minutes=1), text="Example caption, again.")
        self.network_copy(timedelta(minutes=1), channelId="otherchannel0001")
        self.network_copy(timedelta(minutes=1), via="buffer")
        self.network_copy(timedelta(minutes=1), status="error")
        self.network_copy(timedelta(minutes=1), externalLink="https://www.instagram.com/someoneelse/")
        self.network_copy(timedelta(minutes=1), id=FIRST)
        self.run_until(timedelta(hours=2))
        row = self.queue_row(self.row["id"], self.due + timedelta(hours=2))
        self.assertEqual(row["status"], "blocked")
        self.record.assert_not_called()

    def test_the_same_text_out_before_the_attempt_does_not_count(self):
        self.refuse()
        self.network_copy(-timedelta(minutes=5), visible_after=timedelta(minutes=1))
        self.run_until(timedelta(hours=2))
        self.assertEqual(self.queue_row(self.row["id"], self.due + timedelta(hours=2))["status"], "blocked")
        self.record.assert_not_called()

    def test_two_candidates_leave_the_post_refused(self):
        self.refuse()
        self.network_copy(timedelta(minutes=1))
        self.network_copy(timedelta(minutes=1, seconds=30), externalLink="https://www.instagram.com/p/Other456/")
        self.run_until(timedelta(hours=30), step=timedelta(minutes=5))
        row = self.queue_row(self.row["id"], self.due + timedelta(hours=30))
        self.assertEqual((row["status"], row["reason"]), ("blocked", "provider_restricted"))
        self.record.assert_not_called()
        self.assertEqual(len(self.buffer.created), 1)

    def test_a_failed_look_up_is_repeated_later_and_never_sends(self):
        self.refuse()
        self.network_copy(timedelta(minutes=1))
        self.buffer.network_error = media_buffer.RateLimited("600")
        self.assertEqual([row["status"] for row in self.tick(self.due + timedelta(minutes=2))], ["blocked"])
        self.assertEqual(self.tick(self.due + timedelta(minutes=5)), [])
        self.assertTrue(self.queue_row(self.row["id"], self.due + timedelta(minutes=5))["network_check"])
        self.buffer.network_error = None
        [published] = self.tick(self.due + timedelta(minutes=12, seconds=1))
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 1)

    def test_a_later_refusal_still_extends_the_pause(self):
        self.refuse()
        self.network_copy(timedelta(minutes=1))
        self.tick(self.due + timedelta(minutes=2))
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, self.schedule["account"], self.due + timedelta(hours=3))
            until = media_schedule._pause_deadline(conn, self.schedule["account"])
        self.assertEqual(until, self.due + timedelta(hours=27))

    def test_queued_posts_wait_out_the_pause_while_the_check_runs(self):
        later = self.enqueue("later", "A later draft.")
        self.refuse()
        self.network_copy(timedelta(minutes=1))
        self.run_until(timedelta(hours=3), step=timedelta(minutes=1))
        row = self.queue_row(later["id"], self.due + timedelta(hours=3))
        self.assertEqual((row["status"], row["reason"]), ("queued", "paused_restriction"))
        self.assertEqual(len(self.buffer.created), 1)

    def mark_legacy(self, age):
        """A row refused by a release without the check."""
        self.refuse()
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET network_check_at = NULL, network_check_since = NULL, "
                         "network_checks = 0 WHERE id = ?", (self.row["id"],))
        return self.due + age

    def test_old_refusals_get_one_check_and_dry_run_changes_nothing(self):
        later = self.mark_legacy(timedelta(days=3))
        self.network_copy(timedelta(seconds=54))
        self.buffer.clock = later
        self.assertEqual(self.tick(later), [])  # The ordinary pass leaves old rows alone.
        self.assertEqual(self.buffer.network_checks, [])
        journal = self.journal.read_bytes()
        report = media_schedule.check_old_refusals(self.schedule, self.confirm, db_path=self.db, now=later,
                                                   dry_run=True)
        self.assertEqual(report, [{"id": self.row["id"], "result": "published", "url": LINK}])
        self.assertEqual(self.journal.read_bytes(), journal)
        self.record.assert_not_called()
        self.assertEqual(self.queue_row(self.row["id"], later)["status"], "blocked")
        report = media_schedule.check_old_refusals(self.schedule, self.confirm, db_path=self.db, now=later)
        self.assertEqual(report, [{"id": self.row["id"], "result": "published", "url": LINK}])
        row = self.queue_row(self.row["id"], later)
        self.assertEqual((row["status"], row["url"]), ("published", LINK))
        self.assertEqual(media_schedule.check_old_refusals(self.schedule, self.confirm, db_path=self.db, now=later),
                         [])
        self.assertEqual(len(self.buffer.created), 1)

    def test_old_refusal_without_a_copy_is_checked_once_and_stays_refused(self):
        later = self.mark_legacy(timedelta(days=3))
        self.buffer.clock = later
        report = media_schedule.check_old_refusals(self.schedule, self.confirm, db_path=self.db, now=later)
        self.assertEqual(report, [{"id": self.row["id"], "result": "blocked"}])
        self.assertEqual(media_schedule.check_old_refusals(self.schedule, self.confirm, db_path=self.db, now=later),
                         [])
        self.run_until(timedelta(days=4), step=timedelta(hours=1))
        self.assertEqual(len(self.buffer.network_checks), 1)
        row = self.queue_row(self.row["id"], later)
        self.assertEqual((row["status"], row["actions"]), ("blocked", ["edit", "cancel"]))

    def test_compacted_old_refusal_is_matched_by_its_saved_text(self):
        later = self.mark_legacy(timedelta(days=9))
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET payload = 'sha256:compacted' WHERE id = ?", (self.row["id"],))
        self.network_copy(timedelta(minutes=1))
        self.buffer.clock = later
        report = media_schedule.check_old_refusals(self.schedule, self.confirm, db_path=self.db, now=later)
        self.assertEqual(report[0]["result"], "published")


class OldRefusalCommandTest(unittest.TestCase):
    """`media_schedule_worker.py --check-old-refusals [--dry-run]` on a refusal from an older release."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "factory.db"
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db), "HOME": folder.name})
        env.start()
        self.addCleanup(env.stop)
        media_schedule_runtime.save_buffer_settings(SETTINGS)
        self.buffer = NetworkBuffer()
        self.buffer.clock = datetime.now(timezone.utc) + timedelta(days=30)
        self.schedule = media_schedule.validate_config({**config_input(), "account": self.buffer.channel["name"]})
        self.addCleanup(media_schedule_worker.OLD_REFUSALS.update, enabled=False, dry_run=False)

    def run_worker(self, *args):
        output = io.StringIO()
        with patch.object(media_schedule_worker, "_load_blocked_topic", return_value=lambda *_: False), \
                patch.object(media_schedule_worker, "release_has_worker", return_value=True), \
                patch.object(media_schedule_runtime, "config", return_value=self.schedule), \
                patch.object(media_schedule_runtime, "LANES", {"instagram": media_schedule_runtime.LANES["instagram"]}), \
                patch.object(media_buffer, "FIRST_CHECK", 0), \
                patch.object(media_buffer, "Client", return_value=self.buffer), \
                contextlib.redirect_stdout(output):
            self.assertEqual(media_schedule_worker.main(list(args)), 0)
        return output.getvalue()

    def row(self):
        [row] = media_schedule.overview(self.schedule, db_path=self.db)["queue"]
        return row

    def test_dry_run_reports_and_the_real_run_publishes_once(self):
        row = media_schedule.enqueue(self.schedule, {
            "idempotency_key": "old-refusal", "title": "Example draft", "caption": "Example caption.",
            "images": [image(1), image(2)]}, db_path=self.db)
        media_schedule.publish_now(self.schedule, row["id"], db_path=self.db)
        self.run_worker()
        self.assertTrue(self.row()["network_check"])
        with media_schedule._db(self.db) as conn, conn:  # as an older release left it
            conn.execute("UPDATE media_schedule_queue SET network_check_at = NULL, network_check_since = NULL")
        created = datetime.now(timezone.utc) + timedelta(minutes=1)
        self.buffer.network.append((created, {
            "id": "networkpost00001", "status": "sent", "via": "network", "channelId": self.buffer.channel["id"],
            "text": "Example caption.", "externalLink": LINK, "createdAt": wire(created), "sentAt": wire(created)}))
        with media_schedule._db(self.db) as conn:
            before = [tuple(r) for r in conn.execute("SELECT * FROM media_schedule_queue")]
        self.assertEqual(self.run_worker("--check-old-refusals", "--dry-run"),
                         f"instagram {row['id']} published {LINK}\n")
        with media_schedule._db(self.db) as conn:
            self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM media_schedule_queue")], before)
        self.assertEqual(self.run_worker("--check-old-refusals"), f"instagram {row['id']} published {LINK}\n")
        self.assertEqual((self.row()["status"], self.row()["url"]), ("published", LINK))
        self.assertEqual(self.run_worker("--check-old-refusals"), "")
        self.assertEqual(len(self.buffer.created), 1)

    def test_unknown_arguments_do_nothing(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(media_schedule_worker.main(["--dry-run"]), 2)
            self.assertEqual(media_schedule_worker.main(["--check-old-refusals", "--now"]), 2)


class NetworkCopyReportTest(unittest.TestCase):
    def test_a_post_under_check_is_pending_and_a_found_one_counts_as_out(self):
        now = datetime(2026, 12, 17, 12, 5, tzinfo=timezone.utc)
        row = {"id": "a", "lane": "instagram", "title": "Example", "due_at": "2026-12-17T12:00:00+00:00",
               "status": "blocked", "reason": "provider_restricted", "network_check_at": "2026-12-17T12:15:00+00:00"}
        report = media_day_report.summarize(now.date(), now=now, rows=[row], pauses={}, metrics={})
        self.assertEqual(report["totals"]["failed"], 0)
        self.assertEqual(report["totals"]["pending"], 1)
        [lane] = [lane for lane in report["lanes"] if lane["pending"]]
        self.assertEqual(lane["pending"][0]["note"], media_day_report.REASONS["network_check"])
        out = {**row, "status": "published", "reason": None, "network_check_at": None, "url": LINK,
               "published_at": "2026-12-17T12:01:27Z"}
        report = media_day_report.summarize(now.date(), now=now, rows=[out], pauses={}, metrics={})
        self.assertEqual((report["totals"]["published_count"], report["totals"]["failed"]), (1, 0))
        for ended in (None, "2026-12-15T12:00:00+00:00"):  # finished, or nobody has looked for two days
            report = media_day_report.summarize(now.date(), now=now, rows=[{**row, "network_check_at": ended}],
                                                pauses={}, metrics={})
            self.assertEqual(report["totals"]["failed"], 1)


if __name__ == "__main__":
    unittest.main()
