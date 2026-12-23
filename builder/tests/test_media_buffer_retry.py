"""Reconcile a failed Buffer delivery before using its only automatic retry."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from dashboard_builder import media_buffer, media_direct_publish, media_schedule
from test_media_art_x_schedule import image
from test_media_buffer import FakeBuffer, PublishError, SETTINGS
from test_media_schedule import config_input


TEMPORARY = {"message": "An unknown error occurred. Please retry the post."}
PERMANENT = {"message": "Please try again.", "rawError": "Media rejected: unsupported aspect ratio"}
SPAM = "Instagram flagged this post as potential spam. Please edit the content and try again."
RESTRICTED = ("Error broadcasting to Instagram: Application request limit reached: Failed to publish Instagram media: "
              "Request failed with status code 403: We restrict certain activity to protect our community. "
              "Tell us if you think we made a mistake.")
FIRST, SECOND = "bufferpost000001", "bufferpost000002"
NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
LINK = "https://www.instagram.com/p/Example123/"


class RetryBuffer(FakeBuffer):
    def __init__(self):
        super().__init__("instagram")
        self.failures = {FIRST: TEMPORARY}
        self.sent_pages = {None: ([], None)}
        self.sent_checks = []
        self.sent_error = None

    def graphql(self, query, variables):
        if query == media_buffer._POST:
            data = super().graphql(query, variables)["post"]
            post_id = variables["id"]
            error = self.failures.get(post_id)
            return {"post": {**data, "text": "Example caption.", "externalLink": LINK,
                             "status": "error" if error else "sent", "error": error}}
        if query == media_buffer._POST_ASSETS:
            return {"post": {"id": variables["id"], "channelId": self.channel["id"], "assets": [
                {"id": f"asset{n:08d}", "status": "ready"} for n in (1, 2)]}}
        if query == media_buffer._SENT:
            self.sent_checks.append(variables.copy())
            if self.sent_error:
                raise self.sent_error
            nodes, cursor = self.sent_pages[variables.get("after")]
            return {"posts": {"edges": [{"node": node} for node in nodes],
                              "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}}
        if query == media_buffer._CREATE and self.created:
            self.create_reply = {"__typename": "PostActionSuccess", "post": {"id": SECOND}}
        return super().graphql(query, variables)


class MediaBufferRetryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "factory.db"
        self.buffer = RetryBuffer()
        self.schedule = media_schedule.validate_config({**config_input(), "account": self.buffer.channel["name"]})
        self.record = Mock(return_value={"id": 81})
        self.use_row(self.enqueue())

    def use_row(self, row):
        self.row = row
        self.due = datetime.fromisoformat(row["due_at"])
        self.journal = self.db.parent / "journal" / f"{row['id']}.json"

    def enqueue(self, key="example", caption="Example caption.", images=None):
        return media_schedule.enqueue(self.schedule, {
            "idempotency_key": f"test-retry-{key}", "title": "Example draft", "caption": caption,
            "images": images if images is not None else [image(1), image(2)],
        }, db_path=self.db, now=NOW)

    def tick(self, at=None, *, enabled=True, per_day=None, check_restriction=None):
        now = at or self.due

        def publish(manifest, **options):
            def guard():
                if now > datetime.fromisoformat(manifest["publish_at"]) + media_schedule.GRACE:
                    raise media_direct_publish.NotSent("slot_expired")

            journal = self.journal.with_name(f"{manifest['id']}.json")
            return media_buffer.publish(manifest, journal, SETTINGS, self.buffer, self.record,
                                        guard=guard, sleep=lambda _: None, **options)

        return media_schedule.dispatch_due(self.schedule, publish, db_path=self.db, now=now,
                                           provider_configured=True, resumable=True, recover_delivery=enabled,
                                           per_day=per_day, check_restriction=check_restriction)

    def attempt(self):
        return json.loads(self.journal.read_text())

    def end_network_check(self):
        """As if every look for the network's own record of the refused post found none."""
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET network_check_at = NULL")

    def sent(self, **fields):
        return {
            "id": "differentpost001", "status": "sent", "channelId": self.buffer.channel["id"],
            "text": "Example caption.\r\n", "externalLink": LINK,
            # Use UTC in Buffer's wire format, including its trailing Z.
            "sentAt": (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
            "assets": [{"id": f"asset{n:08d}"} for n in (1, 2)],
            **fields,
        }

    def test_confirmed_absence_requeues_once_and_sends_a_new_buffer_post(self):
        occupied = self.enqueue("another", "A different draft.")
        [moved] = self.tick()
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "delivery_retry"))
        self.assertGreater(moved["due_at"], occupied["due_at"])
        self.assertEqual(self.attempt()["previous_buffer_post"]["id"], FIRST)
        self.assertIsNone(self.attempt()["buffer_post"])
        self.assertEqual(len(self.buffer.created), 1)
        self.assertEqual(self.enqueue("same-edition")["id"], self.row["id"])
        self.assertEqual(self.tick(), [])
        self.assertEqual(len(self.buffer.sent_checks), 1)
        self.assertEqual(self.buffer.sent_checks[0]["input"]["filter"],
                         {"channelIds": [self.buffer.channel["id"]], "status": ["sent"]})
        media_schedule.cancel(self.schedule, occupied["id"], db_path=self.db, now=self.due)
        retry_at = datetime.fromisoformat(moved["due_at"])
        [published] = self.tick(retry_at)
        self.assertEqual((published["status"], published["url"]), ("published", LINK))
        self.assertEqual(len(self.buffer.created), 2)
        self.assertEqual(self.attempt()["buffer_post"], SECOND)
        self.assertEqual(self.attempt()["previous_buffer_post"]["id"], FIRST)
        self.assertEqual(self.tick(retry_at), [])

    def test_sent_match_uses_a_later_page_and_no_second_create(self):
        self.buffer.sent_pages = {
            None: ([self.sent(assets=[{"id": "otherasset01"}, {"id": "otherasset02"}]),
                    self.sent(sentAt="2020-01-01T00:00:00Z")], "more"),
            "more": ([self.sent()], None),
        }
        [published] = self.tick()
        self.assertEqual((published["status"], published["url"]), ("published", LINK))
        self.assertEqual(len(self.buffer.created), 1)
        self.assertNotIn("previous_buffer_post", self.attempt())
        self.assertEqual([query.get("after") for query in self.buffer.sent_checks], [None, "more"])

    def test_sent_history_skips_rows_without_text_or_assets(self):
        self.buffer.sent_pages = {None: ([None, self.sent(text=None), self.sent(assets=None),
                                         self.sent(assets=[{}, {}]), self.sent()], None)}
        [published] = self.tick()
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 1)

    def test_our_text_with_unreadable_attachments_is_unknown_not_absent(self):
        for assets in (None, [{"id": None}, {"id": None}], "broken"):
            with self.subTest(assets=assets):
                self.setUp()  # a fresh queue and journal for each case
                self.buffer.sent_pages = {None: ([self.sent(assets=assets)], None)}
                [waiting] = self.tick()
                self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
                self.assertEqual(len(self.buffer.created), 1)
                self.assertNotIn("previous_buffer_post", self.attempt())

    def test_out_of_order_history_is_not_cut_short(self):
        old = (NOW - timedelta(days=30)).isoformat().replace("+00:00", "Z")
        new = (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        self.buffer.sent_pages = {
            None: ([self.sent(id="unrelated00001", text="Other.", createdAt=old),
                    self.sent(id="unrelated00002", text="Other.", createdAt=new)], "more"),
            "more": ([self.sent(createdAt=new)], None),
        }
        [published] = self.tick()
        self.assertEqual(published["status"], "published")
        self.assertEqual([query.get("after") for query in self.buffer.sent_checks], [None, "more"])

    def test_moves_that_keep_the_retry_stop_after_two_weeks(self):
        [row] = self.tick()
        for _ in range(200):
            if row["status"] != "queued":
                break
            at = datetime.fromisoformat(row["due_at"])
            self.buffer.sent_error = media_buffer.RateLimited("900")
            self.tick(at)
            self.buffer.sent_error = None
            [row] = self.tick(at + timedelta(minutes=15))
        self.assertEqual((row["status"], row["reason"]), ("blocked", "delivery_failed"))
        self.assertLessEqual(datetime.fromisoformat(row["due_at"]), self.due + timedelta(days=15))
        self.assertEqual(len(self.buffer.created), 1)
        self.assertEqual(self.enqueue("same-edition")["id"], self.row["id"])

    def test_sent_history_stops_paging_at_old_creation_time(self):
        self.buffer.sent_pages = {
            None: ([self.sent(text="Old post.", createdAt="2020-01-01T00:00:00Z")], "older"),
        }
        [moved] = self.tick()
        self.assertEqual(moved["reason"], "delivery_retry")
        self.assertEqual([query.get("after") for query in self.buffer.sent_checks], [None])

    def test_sent_history_accepts_provider_clock_behind_ours(self):
        self.tick(enabled=False)
        attempted_at = media_direct_publish.parse_timestamp(self.attempt()["pending_at"])
        earlier = (attempted_at - timedelta(minutes=5)).isoformat()
        self.buffer.sent_pages = {None: ([self.sent(createdAt=earlier, sentAt=earlier)], None)}
        [published] = self.tick()
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 1)

    def test_uncertain_absence_is_rechecked_without_archiving_or_sending(self):
        self.buffer.sent_error = PublishError("provider_response_unavailable")
        [waiting] = self.tick()
        self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
        self.assertEqual(self.attempt()["buffer_post"], FIRST)
        self.assertEqual(self.tick(self.due + timedelta(minutes=1)), [])
        self.assertEqual(len(self.buffer.created), 1)
        self.buffer.sent_error = None
        [moved] = self.tick(self.due + timedelta(minutes=15))
        self.assertEqual(moved["reason"], "delivery_retry")

    def test_repeat_hint_does_not_override_media_failure(self):
        self.buffer.failures[FIRST] = PERMANENT
        [blocked] = self.tick()
        self.assertEqual((blocked["status"], blocked["reason"], blocked["actions"]),
                         ("blocked", "delivery_failed", ["cancel"]))
        self.assertEqual(self.tick(), [])
        self.assertEqual(len(self.buffer.created), 1)
        self.assertEqual(self.buffer.sent_checks, [])

    def test_second_delivery_failure_stays_blocked(self):
        [moved] = self.tick()
        self.buffer.failures[SECOND] = TEMPORARY
        retry_at = datetime.fromisoformat(moved["due_at"])
        [blocked] = self.tick(retry_at)
        self.assertEqual((blocked["status"], blocked["reason"], blocked["actions"]),
                         ("blocked", "delivery_failed", ["cancel"]))
        self.assertEqual(self.tick(retry_at + timedelta(hours=1)), [])
        self.assertEqual(len(self.buffer.created), 2)
        self.assertEqual(len(self.buffer.sent_checks), 2)

    def test_delayed_retry_check_moves_an_expired_slot_without_sending(self):
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        self.buffer.sent_error = media_buffer.RateLimited("900")
        [waiting] = self.tick(retry_at)
        self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
        self.buffer.sent_error = None
        [rescheduled] = self.tick(retry_at + timedelta(minutes=15))
        self.assertEqual((rescheduled["status"], rescheduled["reason"]), ("queued", "delivery_retry"))
        self.assertGreater(rescheduled["due_at"], moved["due_at"])
        self.assertEqual(self.enqueue("same-edition")["id"], moved["id"])
        self.assertEqual(len(self.buffer.created), 1)
        [published] = self.tick(datetime.fromisoformat(rescheduled["due_at"]))
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 2)

    def test_expired_retry_with_no_free_slot_keeps_duplicate_protection(self):
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        self.buffer.sent_error = media_buffer.RateLimited("900")
        self.tick(retry_at)
        self.buffer.sent_error = None
        [blocked] = self.tick(retry_at + timedelta(minutes=15), per_day=0)
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "delivery_failed"))
        self.assertEqual(self.enqueue("same-edition")["id"], moved["id"])
        self.assertEqual(len(self.buffer.created), 1)

    def test_roll_forward_keeps_duplicate_protection_after_account_rename(self):
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        self.assertEqual(self.tick(retry_at + media_schedule.GRACE + timedelta(seconds=1)), [])
        rescheduled = self.enqueue("same-edition")
        self.assertEqual((rescheduled["id"], rescheduled["reason"]), (moved["id"], "delivery_retry"))
        self.assertGreater(rescheduled["due_at"], moved["due_at"])
        self.schedule = {**self.schedule, "account": "renamed"}
        self.assertEqual(self.enqueue("after-rename")["id"], moved["id"])
        self.assertEqual(len(self.buffer.created), 1)

    def test_owner_cancelled_retry_cannot_be_edited_or_enqueued_again(self):
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        cancelled = media_schedule.cancel(self.schedule, moved["id"], db_path=self.db, now=retry_at)
        self.assertEqual((cancelled["status"], cancelled["reason"], cancelled["actions"]),
                         ("cancelled", "owner_cancelled", ["restore"]))
        with self.assertRaisesRegex(media_schedule.ScheduleError, "job_already_claimed"):
            media_schedule.edit(self.schedule, moved["id"], "New title", "New caption.", db_path=self.db, now=retry_at)
        self.assertEqual(self.enqueue("same-edition")["id"], moved["id"])
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            self.assertEqual(self.tick(retry_at + timedelta(days=8)), [])
        compacted = self.enqueue("same-edition-after-compaction")
        self.assertEqual(compacted["id"], moved["id"])
        self.assertFalse(compacted["has_draft"])
        self.assertEqual(len(self.buffer.created), 1)

    def test_compacted_failure_from_an_older_worker_is_recovered_in_a_later_week(self):
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            [blocked] = self.tick(enabled=False)
        self.assertEqual((blocked["status"], blocked["reason"], blocked["has_draft"]),
                         ("blocked", "delivery_failed", False))
        later = self.due + timedelta(days=8)
        [moved] = self.tick(later)
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "delivery_retry"))
        self.assertGreater(datetime.fromisoformat(moved["due_at"]), later)
        [published] = self.tick(datetime.fromisoformat(moved["due_at"]))
        self.assertEqual(published["status"], "published")
        self.assertEqual(self.buffer.created[0]["assets"], self.buffer.created[1]["assets"])
        self.assertEqual(len(self.buffer.uploads), 2)

    def test_journal_from_a_worker_before_retries_is_recovered(self):
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            [blocked] = self.tick(enabled=False)
        state = self.attempt()
        state.pop("format")  # older workers didn't record it
        self.journal.write_text(json.dumps(state))
        later = self.due + timedelta(hours=3)
        [moved] = self.tick(later)
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "delivery_retry"))
        self.assertEqual(self.attempt()["previous_buffer_post"]["id"], FIRST)
        [published] = self.tick(datetime.fromisoformat(moved["due_at"]))
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 2)

    def test_journal_without_format_or_assets_is_not_replayed(self):
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            self.tick(enabled=False)
        state = self.attempt()
        state.pop("format")
        state.pop("buffer_assets", None)
        self.journal.write_text(json.dumps(state))
        [blocked] = self.tick(self.due + timedelta(hours=3))
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "delivery_failed"))
        self.assertEqual(len(self.buffer.created), 1)

    def test_legacy_sweep_defers_on_query_failure_and_rechecks_later(self):
        self.tick(enabled=False)
        self.buffer.sent_error = media_buffer.RateLimited("900")
        [blocked] = self.tick()
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "delivery_failed"))
        self.assertEqual(self.tick(self.due + timedelta(minutes=1)), [])
        self.buffer.sent_error = None
        [moved] = self.tick(self.due + timedelta(minutes=15))
        self.assertEqual(moved["reason"], "delivery_retry")
        self.assertEqual(len(self.buffer.created), 1)

    def test_legacy_sweep_gives_up_after_one_day_of_unavailable_checks(self):
        self.tick(enabled=False)
        start = self.due + timedelta(days=8)
        self.buffer.sent_error = media_buffer.RateLimited("900")
        [waiting] = self.tick(start)
        self.assertEqual(waiting["reason"], "delivery_failed")
        [blocked] = self.tick(start + media_schedule.CHECK_PATIENCE)
        self.assertEqual((blocked["status"], blocked["reason"], blocked["actions"]),
                         ("blocked", "delivery_failed", ["cancel"]))
        self.buffer.sent_error = None
        self.assertEqual(self.tick(start + media_schedule.CHECK_PATIENCE + timedelta(minutes=15)), [])
        self.assertEqual(len(self.buffer.sent_checks), 2)
        self.assertEqual(len(self.buffer.created), 1)

    def test_legacy_sweep_does_not_read_attempts_over_fourteen_days_old(self):
        self.tick(enabled=False)
        self.assertEqual(self.tick(self.due + timedelta(days=14, seconds=1)), [])
        self.assertEqual(self.buffer.sent_checks, [])
        self.assertEqual(self.enqueue("same-edition")["id"], self.row["id"])

    def test_compacted_linked_slides_match_by_ordered_source_urls(self):
        media_schedule.cancel(self.schedule, self.row["id"], db_path=self.db, now=NOW)
        urls = ["https://example.com/first.jpg", "https://example.com/second.jpg"]
        self.use_row(self.enqueue("linked", images=urls))
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            [blocked] = self.tick(enabled=False)
        self.assertFalse(blocked["has_draft"])
        graphql = self.buffer.graphql

        def linked(query, variables):
            if query == media_buffer._POST_ASSETS:
                return {"post": {"id": variables["id"], "channelId": self.buffer.channel["id"],
                                 "assets": [{"id": None, "source": url, "status": "ready"} for url in urls]}}
            return graphql(query, variables)

        self.buffer.sent_pages = {None: ([self.sent(assets=[{"source": url} for url in urls])], None)}
        with patch.object(self.buffer, "graphql", linked):
            [published] = self.tick()
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 1)

    def test_other_worker_cannot_recover_the_same_row_during_the_lease(self):
        self.tick(enabled=False)
        entered, release = Event(), Event()
        graphql = self.buffer.graphql

        def hold(query, variables):
            if query == media_buffer._SENT:
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test timed out waiting for the second worker")
            return graphql(query, variables)

        with patch.object(self.buffer, "graphql", hold), ThreadPoolExecutor(max_workers=1) as workers:
            first = workers.submit(self.tick)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.tick(), [])
            finally:
                release.set()
            [moved] = first.result(timeout=5)
        self.assertEqual(moved["reason"], "delivery_retry")
        self.assertEqual(len(self.buffer.sent_checks), 1)
        self.assertEqual(self.tick(), [])

    def test_retry_respects_daily_limit_and_rechecks_at_the_new_slot(self):
        occupied = self.enqueue("another", "A different draft.")
        [moved] = self.tick(per_day=1)
        retry_at = datetime.fromisoformat(moved["due_at"])
        self.assertGreater(retry_at.date(), self.due.date())
        media_schedule.cancel(self.schedule, occupied["id"], db_path=self.db, now=self.due)
        self.buffer.sent_pages = {None: ([self.sent()], None)}
        [published] = self.tick(retry_at)
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 1)

    def test_interrupted_slot_update_cannot_turn_the_original_claim_into_a_send(self):
        with patch.object(media_schedule, "_move_to_free_slot", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.tick()
        self.assertIsNone(self.attempt()["buffer_post"])
        [moved] = self.tick(self.due + media_schedule.CLAIM_LEASE)
        self.assertEqual(moved["reason"], "delivery_retry")
        self.assertEqual(len(self.buffer.created), 1)

    def test_interrupted_worker_does_not_repeat_a_second_create_that_buffer_refused(self):
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        self.buffer.create_error = "provider_http_403"
        with patch.object(media_schedule, "_verified_receipt", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.tick(retry_at)
        [blocked] = self.tick(retry_at + media_schedule.CLAIM_LEASE)
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "delivery_failed"))
        self.assertEqual(len(self.buffer.created), 2)

    def test_incomplete_sent_history_never_proves_absence(self):
        graphql = self.buffer.graphql

        def partial(query, variables):
            if query == media_buffer._SENT:
                return {"posts": {"edges": []}}
            return graphql(query, variables)

        with patch.object(self.buffer, "graphql", partial):
            [waiting] = self.tick()
        self.assertEqual(waiting["status"], "sending")
        self.assertEqual(self.attempt()["buffer_post"], FIRST)
        self.assertEqual(len(self.buffer.created), 1)

    def test_error_classification(self):
        for error in (TEMPORARY, {"rawError": "HTTP_503"}, {"message": "Connection timed out"},
                      {"message": "Temporarily unavailable"}, {"rawError": "502"}):
            with self.subTest(error=error):
                self.assertTrue(media_buffer._retryable(error))
        for error in (PERMANENT, None, {"message": "Something failed"}, {"message": "Please retry",
                      "rawError": '{"status": 403}'}, {"message": "Please try again: account disconnected"},
                      {"message": "Temporary failure: caption too long"}, {"message": "Violates content policy"}):
            with self.subTest(error=error):
                self.assertFalse(media_buffer._retryable(error))

    def test_instagram_post_restrictions_override_retry_hints(self):
        for error in ({"message": SPAM}, {"rawError": RESTRICTED}, {**TEMPORARY, "rawError": RESTRICTED},
                      {"message": "Action blocked. Please try again later."},
                      {"message": "You are temporarily blocked."},
                      {"rawError": "Error broadcasting to Instagram: rate limit exceeded"},
                      {"rawError": "HTTP 403 from Instagram: rate limit exceeded"},
                      {"message": "Instagram API rate limit reached"}):
            with self.subTest(error=error):
                self.assertTrue(media_buffer.is_restriction(error, "instagram"))
                self.assertFalse(media_buffer._retryable(error))
                self.assertFalse(media_buffer.is_restriction(error, "x"))
        for error in ({"message": "An unknown error occurred: request timeout. Try again."}, PERMANENT,
                      {"message": "Invalid caption"}, {"rawError": "HTTP 403"}, None,
                      {"message": "Buffer API rate limit for Instagram channels"}):
            with self.subTest(error=error):
                self.assertFalse(media_buffer.is_restriction(error, "instagram"))
        self.assertTrue(media_buffer._retryable({"message": "An unknown error occurred: request timeout. Try again."}))

    def test_restriction_pauses_just_this_lane_and_displaced_posts_resume_in_order(self):
        queued = [self.enqueue(f"draft-{i}", f"Example caption {i}.") for i in range(3)]
        self.buffer.failures[FIRST] = {"message": SPAM, "rawError": RESTRICTED}
        [failed] = self.tick()
        # Instagram may have published it anyway: nothing can send it again until that is checked.
        self.assertEqual((failed["status"], failed["reason"], failed["actions"], failed["network_check"]),
                         ("blocked", "provider_restricted", [], True))
        until = self.due + timedelta(hours=24)
        overview = media_schedule.overview(self.schedule, db_path=self.db, now=self.due)
        self.assertEqual(datetime.fromisoformat(overview["paused_until"]), until)
        rows = [row for row in overview["queue"] if row["status"] == "queued"]
        self.assertEqual([row["id"] for row in rows], [row["id"] for row in queued])
        expected = [slot for due, slot in media_schedule._calendar(self.schedule, until, 2) if due > until][:3]
        self.assertEqual([row["due_at"] for row in rows], [slot["due_at"] for slot in expected])
        self.assertTrue(all(row["reason"] == "paused_restriction" for row in rows))
        self.assertTrue(any(slot["status"] == "paused" for slot in overview["slots"]))
        self.assertEqual(self.tick(until - timedelta(seconds=1)), [])
        self.assertEqual(len(self.buffer.created), 1)
        for config in ({**self.schedule, "account": "other_account"}, {**self.schedule, "platform": "x"}):
            self.assertFalse(media_schedule.lane_paused(config, db_path=self.db, now=self.due))
        with self.assertRaisesRegex(media_schedule.ScheduleError, "paused_restriction"):
            media_schedule.publish_now(self.schedule, rows[0]["id"], db_path=self.db, now=self.due)
        next_time = datetime.fromisoformat(rows[0]["due_at"])
        self.assertIsNone(media_schedule.overview(self.schedule, db_path=self.db, now=next_time)["paused_until"])
        [published] = self.tick(next_time)
        self.assertEqual((published["id"], published["status"]), (rows[0]["id"], "published"))

    def test_spent_retry_can_report_a_restriction(self):
        [moved] = self.tick()
        self.buffer.failures[SECOND] = {"rawError": RESTRICTED}
        retry_at = datetime.fromisoformat(moved["due_at"])
        [blocked] = self.tick(retry_at)
        self.assertEqual(blocked["reason"], "provider_restricted")
        self.assertTrue(media_schedule.lane_paused(self.schedule, db_path=self.db, now=retry_at))
        self.assertEqual(self.tick(retry_at + timedelta(hours=2)), [])
        self.assertEqual(len(self.buffer.created), 2)

    def test_sending_checks_continue_during_a_pause_and_can_extend_it(self):
        self.buffer.sent_error = media_buffer.RateLimited("900")
        [waiting] = self.tick()
        self.assertEqual(waiting["status"], "sending")
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, self.schedule["account"], self.due)
        checked_at = self.due + timedelta(minutes=15)
        self.buffer.failures[FIRST] = {"message": SPAM}
        [blocked] = self.tick(checked_at)
        self.assertEqual(blocked["reason"], "provider_restricted")
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, self.schedule["account"], self.due)
            self.assertEqual(media_schedule._pause_deadline(conn, self.schedule["account"]),
                             checked_at + timedelta(hours=24))
        self.assertEqual(len(self.buffer.created), 1)

    def test_pause_defers_staged_retries_and_prevents_the_legacy_retry_sweep(self):
        legacy = self.enqueue("legacy", "An earlier draft.")
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET status = 'blocked', reason = 'delivery_failed' WHERE id = ?",
                         (legacy["id"],))
            media_schedule._pause_lane(conn, self.schedule["account"], self.due)
        self.assertEqual(self.tick(retry_at), [])
        self.assertEqual(len(self.buffer.created), 1)
        self.assertEqual(len(self.buffer.sent_checks), 1)
        rows = {row["id"]: row for row in media_schedule.overview(self.schedule, db_path=self.db, now=retry_at)["queue"]}
        self.assertEqual(rows[legacy["id"]]["reason"], "delivery_failed")
        self.assertEqual(rows[moved["id"]]["reason"], "paused_restriction")
        [published] = self.tick(datetime.fromisoformat(rows[moved["id"]]["due_at"]))
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(self.buffer.created), 2)

    def test_a_claim_with_no_buffer_post_cannot_create_during_a_pause(self):
        [moved] = self.tick()
        retry_at = datetime.fromisoformat(moved["due_at"])
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._claim(conn, self.schedule["account"], retry_at, True, True, check_only=False)
            media_schedule._pause_lane(conn, self.schedule["account"], retry_at)
        [deferred] = self.tick(retry_at + media_schedule.CLAIM_LEASE)
        self.assertEqual((deferred["status"], deferred["reason"]), ("queued", "paused_restriction"))
        self.assertEqual(len(self.buffer.created), 1)
        self.assertEqual(len(self.buffer.uploads), 2)

    def test_restriction_past_planning_window_moves_the_post_after_the_pause(self):
        saturday = NOW + timedelta(days=5, hours=5)
        row = media_schedule.enqueue(self.schedule, {
            "idempotency_key": "last-in-week", "title": "Example", "caption": "Last draft this week.",
            "images": [image(1), image(2)],
        }, db_path=self.db, now=saturday)
        with media_schedule._db(self.db) as conn, conn:
            media_schedule._pause_lane(conn, self.schedule["account"], saturday)
        self.assertEqual(self.tick(saturday), [])
        rows = {row["id"]: row for row in media_schedule.overview(self.schedule, db_path=self.db, now=saturday)["queue"]}
        moved = rows[row["id"]]
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "paused_restriction"))
        self.assertGreater(datetime.fromisoformat(moved["due_at"]), saturday + media_schedule.RESTRICTION_PAUSE)
        self.buffer.failures.clear()
        self.assertEqual(self.tick(datetime.fromisoformat(moved["due_at"]) - timedelta(seconds=1)), [])
        [published] = self.tick(datetime.fromisoformat(moved["due_at"]))
        self.assertEqual((published["id"], published["status"]), (row["id"], "published"))
        self.assertEqual(len(self.buffer.created), 1)

    def test_edited_restriction_uses_a_new_draft_and_keeps_original_text_protected(self):
        self.buffer.failures[FIRST] = {"message": SPAM}
        [blocked] = self.tick()
        self.end_network_check()
        self.assertEqual(self.enqueue("same-edition")["id"], blocked["id"])
        with self.assertRaisesRegex(media_schedule.ScheduleError, "job_already_claimed"):
            media_schedule.restore(self.schedule, blocked["id"], db_path=self.db, now=self.due)
        with self.assertRaisesRegex(media_schedule.ScheduleError, "restriction_edit_text"):
            media_schedule.edit(self.schedule, blocked["id"], "New title", "Example  caption.",
                                db_path=self.db, now=self.due)
        edited = media_schedule.edit(self.schedule, blocked["id"], "New title", "Changed caption.",
                                     db_path=self.db, now=self.due)
        self.assertNotEqual(edited["id"], blocked["id"])
        self.assertEqual(self.enqueue("same-edition-new-key")["id"], blocked["id"])
        returned = media_schedule.restore(self.schedule, edited["id"], db_path=self.db, now=self.due)
        self.assertEqual(returned["status"], "queued")
        self.assertGreater(datetime.fromisoformat(returned["due_at"]), self.due + timedelta(hours=24))

    def test_backfill_checks_a_recent_spent_retry_before_any_new_claim(self):
        [moved] = self.tick()
        self.buffer.failures[SECOND] = PERMANENT  # Simulate the old worker's generic reason.
        retry_at = datetime.fromisoformat(moved["due_at"])
        [failed] = self.tick(retry_at)
        self.assertEqual(failed["reason"], "delivery_failed")
        self.buffer.failures[SECOND] = {"message": SPAM, "rawError": RESTRICTED}
        now = retry_at + timedelta(hours=2)
        queued = self.enqueue("before-backfill", "Another draft.")
        media_schedule.publish_now(self.schedule, queued["id"], db_path=self.db, now=now)
        journal_before = self.journal.read_bytes()
        check = Mock(side_effect=lambda _: media_buffer.check_restriction(
            self.journal, "instagram", SETTINGS, self.buffer))
        self.assertEqual(self.tick(now, check_restriction=check), [])
        self.assertEqual(self.tick(now + timedelta(minutes=1), check_restriction=check), [])
        check.assert_called_once_with(failed["id"])
        self.assertEqual(self.journal.read_bytes(), journal_before)
        self.assertEqual(len(self.buffer.created), 2)
        overview = media_schedule.overview(self.schedule, db_path=self.db, now=now)
        self.assertEqual(datetime.fromisoformat(overview["paused_until"]), retry_at + timedelta(hours=24))
        self.assertIn("provider_restricted", {row.get("reason") for row in overview["queue"]})
        self.assertEqual(self.enqueue("protected-after-backfill")["id"], failed["id"])

    def test_backfill_skips_expired_failures_and_does_not_restart_their_pause_in_the_sweep(self):
        self.buffer.failures[FIRST] = PERMANENT
        [failed] = self.tick(enabled=False)
        self.assertEqual(failed["reason"], "delivery_failed")
        self.buffer.failures[FIRST] = {"message": SPAM}
        check = Mock()
        after = self.due + timedelta(hours=25)
        [blocked] = self.tick(after, check_restriction=check)
        check.assert_not_called()
        self.assertEqual(blocked["reason"], "provider_restricted")
        self.assertFalse(media_schedule.lane_paused(self.schedule, db_path=self.db, now=after))
