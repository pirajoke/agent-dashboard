"""Art posts leave through Buffer once, and only a proven non-send may be repeated."""

import base64
from datetime import datetime, timedelta, timezone
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from dashboard_builder import media_buffer, media_direct_publish, media_schedule, media_schedule_runtime
import media_buffer_setup
import media_schedule_worker
from test_media_art_x_schedule import image
from test_media_schedule import config_input


KEY = "buffer-test-key-not-real"
ORG = "organization0001"
IG, X = "instagramchannel1", "xchannel00000001"
SETTINGS = {"api_key": KEY, "organization_id": ORG, "channels": {"instagram": IG, "x": X}}
ACCOUNTS = {"instagram": "art_euphoria_club", "x": "arteuphoriaclub"}
LINKS = {"instagram": "https://www.instagram.com/p/Dg46K1JEQCW/",
         "x": "https://x.com/2131399920477237248/status/2132094019790672050"}
NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
PublishError = media_direct_publish.PublishError


class FakeBuffer:
    """Buffer's side of the contract, recording every write."""

    def __init__(self, platform):
        self.platform = platform
        self.channel = {
            "id": SETTINGS["channels"][platform], "name": ACCOUNTS[platform], "organizationId": ORG,
            "service": media_buffer.SERVICES[platform], "type": "business" if platform == "instagram" else "profile",
            "isDisconnected": False, "isLocked": False,
        }
        self.status, self.link = "sent", LINKS[platform]
        self.uploads, self.created, self.checks = [], [], 0
        self.upload_error = self.create_error = self.lookup_error = None
        self.lookups, self.recent = [], []
        self.create_reply = {"__typename": "PostActionSuccess", "post": {"id": "bufferpost000001"}}

    def upload(self, name, data, organization_id):
        if self.upload_error and len(self.uploads) == 1:
            raise PublishError(self.upload_error)
        self.uploads.append((name, data, organization_id))
        return {"id": f"asset{len(self.uploads):08d}", "status": "ready"}

    def graphql(self, query, variables):
        if self.lookup_error and "createPost" not in query:
            raise self.lookup_error
        if "posts(" in query:
            self.lookups.append(variables["input"])
            return {"posts": {"edges": [{"node": node} for node in self.recent]}}
        if "createPost" in query:
            self.created.append(variables["input"])
            if self.create_error:
                raise (self.create_error if isinstance(self.create_error, BaseException)
                       else PublishError(self.create_error))
            return {"createPost": self.create_reply}
        if "post(input" in query:
            self.checks += 1
            return {"post": {"id": variables["id"], "status": self.status, "externalLink": self.link,
                             "sentAt": "2026-12-14T10:31:20.000Z", "channelId": self.channel["id"]}}
        return {"channel": self.channel}


class MediaBufferTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.db = self.folder / "factory.db"
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db), "HOME": str(self.folder)})
        env.start()
        self.addCleanup(env.stop)
        self.record = Mock(return_value={"id": 81})
        self.clock = NOW

    def schedule(self, platform):
        return media_schedule.validate_config({**config_input(), "account": ACCOUNTS[platform]}, platform=platform)

    def enqueue(self, platform, slides=None, key="arnolfini", title="The Arnolfini Portrait",
                caption="One candle burns in daylight.", now=NOW):
        slides = slides or (8 if platform == "instagram" else 4)
        body = {"idempotency_key": f"{key}-{platform}", "title": title,
                "caption": caption, "images": [image(n) for n in range(slides)]}
        return media_schedule.enqueue(self.schedule(platform), body, db_path=self.db, now=now)

    def tick(self, platform, buffer, at, resumable=True):
        def publish(manifest):
            return media_buffer.publish(manifest, self.db.parent / "journal" / f"{manifest['id']}.json", SETTINGS,
                                        buffer, self.record, sleep=lambda _: None)

        return media_schedule.dispatch_due(self.schedule(platform), publish, db_path=self.db, now=at,
                                           provider_configured=True, resumable=resumable)

    def due(self, row):
        return datetime.fromisoformat(row["due_at"])

    def test_eight_slide_carousel_and_x_post_publish_with_their_public_links(self):
        expected = {"instagram": "https://www.instagram.com/p/Dg46K1JEQCW/",
                    "x": "https://x.com/arteuphoriaclub/status/2132094019790672050"}
        for platform, slides in (("instagram", 8), ("x", 4)):
            with self.subTest(platform=platform):
                buffer = FakeBuffer(platform)
                row = self.enqueue(platform)
                published, = self.tick(platform, buffer, self.due(row))
                self.assertEqual((published["status"], published["url"]), ("published", expected[platform]))
                self.assertEqual([data for _, data, _ in buffer.uploads],
                                 [base64.b64decode(image(n)) for n in range(slides)])
                sent, = buffer.created
                self.assertEqual(sent["channelId"], SETTINGS["channels"][platform])
                self.assertEqual((sent["mode"], sent["schedulingType"]), ("shareNow", "automatic"))
                self.assertEqual([asset["image"]["id"] for asset in sent["assets"]],
                                 [f"asset{n:08d}" for n in range(1, slides + 1)])
                self.assertEqual("metadata" in sent, platform == "instagram")
                if platform == "instagram":
                    self.assertEqual(sent["metadata"], {"instagram": {"type": "post", "shouldShareToFeed": True}})
                journal = json.loads((self.folder / "journal" / f"{row['id']}.json").read_text())
                self.assertEqual(journal["format"], "images")
                self.assertEqual(journal["media_record"]["format"], "пост" if platform == "x" else "карусель")
                self.assertEqual(self.tick(platform, buffer, self.due(row) + timedelta(seconds=30)), [])
                self.assertEqual(len(buffer.created), 1)

    def test_slow_delivery_is_confirmed_later_without_a_second_post(self):
        buffer = FakeBuffer("instagram")
        buffer.status, buffer.link = "sending", None
        row = self.enqueue("instagram")
        waiting, = self.tick("instagram", buffer, self.due(row))
        self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
        for seconds in (30, 60, 240):
            self.assertEqual(self.tick("instagram", buffer, self.due(row) + timedelta(seconds=seconds)), [])
        self.assertEqual(buffer.checks, 1, "the Free request quota must survive 30-second ticks")
        buffer.status, buffer.link = "sent", LINKS["instagram"]
        published, = self.tick("instagram", buffer, self.due(row) + timedelta(minutes=5))
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(buffer.created), 1)

    def test_unconfirmed_delivery_goes_to_reconciliation_after_half_an_hour(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        row = self.enqueue("x")
        start = self.due(row)
        statuses = [(seen["status"], seen["reason"]) for minutes in range(60)
                    for seen in self.tick("x", buffer, start + timedelta(minutes=minutes))]
        waiting = ("sending", "awaiting_confirmation")
        self.assertEqual(statuses, [waiting, waiting, ("blocked", "reconciliation_required")])
        self.assertEqual((len(buffer.created), buffer.checks), (1, 3))

    def test_waiting_post_does_not_hold_back_the_next_one(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        first = self.enqueue("x")
        second = self.enqueue("x", key="second", caption="Another edition.")
        self.tick("x", buffer, self.due(first))
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET due_at = ? WHERE id = ?",
                         (media_schedule._stamp(self.due(first) + timedelta(seconds=1)), second["id"]))
        sent, = self.tick("x", buffer, self.due(first) + timedelta(seconds=30))
        self.assertEqual((sent["id"], len(buffer.created)), (second["id"], 2))

    def test_crash_after_the_post_resumes_from_the_journal(self):
        buffer = FakeBuffer("instagram")
        row = self.enqueue("instagram")
        buffer.status = "sending"
        with patch.object(media_schedule, "_verified_receipt", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.tick("instagram", buffer, self.due(row))
        buffer.status = "sent"
        self.assertEqual(self.tick("instagram", buffer, self.due(row) + timedelta(minutes=11)), [])
        published, = self.tick("instagram", buffer, self.due(row) + timedelta(hours=3))
        self.assertEqual((published["status"], len(buffer.created)), ("published", 1))

    def test_crash_during_the_post_is_never_sent_again(self):
        buffer = FakeBuffer("x")
        row = self.enqueue("x")
        buffer.create_error = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.tick("x", buffer, self.due(row))
        buffer.create_error = None
        blocked, = self.tick("x", buffer, self.due(row) + timedelta(hours=1))
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "reconciliation_required"))
        self.assertEqual(len(buffer.created), 1)

    def test_overlapping_run_neither_blocks_nor_overwrites_the_owner(self):
        buffer = FakeBuffer("instagram")
        row = self.enqueue("instagram")
        overlap = []

        class Overlapping(FakeBuffer):
            def upload(inner, *args):
                if not overlap:
                    overlap.append(None)
                    # The lease ran out while the first run was still uploading.
                    overlap[0] = self.tick("instagram", buffer, self.due(row) + timedelta(minutes=13))
                return super().upload(*args)

        slow = Overlapping("instagram")
        self.tick("instagram", slow, self.due(row))
        self.assertEqual((overlap[0][0]["status"], overlap[0][0]["reason"]), ("sending", "awaiting_confirmation"))
        self.assertEqual((len(slow.created), buffer.created), (1, []))
        published, = self.tick("instagram", buffer, self.due(row) + timedelta(minutes=31))
        self.assertEqual((published["status"], len(slow.created) + len(buffer.created)), ("published", 1))

    def test_a_post_never_changes_transport(self):
        post = {"id": "art-x-transport", "platform": "x", "account": ACCOUNTS["x"], "title": "T",
                "text": "Text", "images": [image(1)]}
        folder = self.folder / "journal"
        buffer, request = FakeBuffer("x"), Mock()
        buffer.status = "sending"
        with self.assertRaises(media_direct_publish.AwaitingDelivery):
            media_buffer.publish(post, folder / "a.json", SETTINGS, buffer, self.record, sleep=lambda _: None)
        with self.assertRaisesRegex(PublishError, "reconciliation"):
            media_direct_publish.publish(post, folder / "a.json", request, self.record)
        request.assert_not_called()
        # A journal that the direct path began has no transport field.
        digest = media_direct_publish._digest(post)[0]
        for state in ({"pending": "x_post"}, {"x_post": "2132094019790672050"}, {"account_id": "1"}):
            media_direct_publish._Journal(folder / "b.json", digest).save(
                **{"pending": None, "x_post": None, "account_id": None, **state})
            with self.assertRaisesRegex(PublishError, "reconciliation"):
                media_buffer.publish(post, folder / "b.json", SETTINGS, buffer, self.record, sleep=lambda _: None)
        self.assertEqual(len(buffer.created), 1)

    def test_linked_slides_keep_their_order_and_are_fetched_by_buffer(self):
        links = [f"https://images.example.com/{n}.jpg" for n in range(8)]
        row = media_schedule.enqueue(
            self.schedule("instagram"),
            {"idempotency_key": "linked-slides", "title": "T", "caption": "C", "images": links},
            db_path=self.db, now=NOW)
        buffer = FakeBuffer("instagram")
        published, = self.tick("instagram", buffer, self.due(row))
        self.assertEqual(published["status"], "published")
        self.assertEqual([asset["image"] for asset in buffer.created[0]["assets"]], [{"url": url} for url in links])
        self.assertEqual(buffer.uploads, [])

    def test_failure_before_the_post_moves_it_to_the_next_slot_and_reuses_uploads(self):
        buffer = FakeBuffer("instagram")
        buffer.upload_error = "provider_response_unavailable"
        row = self.enqueue("instagram")
        moved, = self.tick("instagram", buffer, self.due(row))
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "send_failed"))
        self.assertGreater(moved["due_at"], row["due_at"])
        self.assertEqual(buffer.created, [])
        buffer.upload_error = None
        published, = self.tick("instagram", buffer, self.due(moved))
        self.assertEqual(published["status"], "published")
        self.assertEqual((len(buffer.uploads), len(buffer.created)), (8, 1))

    def test_request_refused_by_buffer_is_safe_to_repeat_in_a_later_slot(self):
        def failure(code):
            return media_buffer.GraphQLFailure([{"extensions": {"code": code}}], {"createPost": None})

        for error in ("provider_http_401", "provider_http_403", "provider_http_429", failure("UNAUTHORIZED"),
                      failure("RATE_LIMIT_EXCEEDED")):
            with self.subTest(error=str(error)), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.create_error = error
                row = self.enqueue("x")
                moved, = self.tick("x", buffer, self.due(row))
                self.assertEqual((moved["status"], moved["reason"]), ("queued", "send_failed"))
                buffer.create_error = None
                published, = self.tick("x", buffer, self.due(moved))
                self.assertEqual(published["status"], "published")

    def test_second_refusal_blocks_the_post_and_degrades_only_its_lane_until_success(self):
        buffer = FakeBuffer("x")
        buffer.create_reply = {"__typename": "LimitReachedError"}
        row = self.enqueue("x")

        def tick(at):
            def publish(manifest):
                return media_buffer.publish(manifest, self.folder / "journal" / f"{manifest['id']}.json",
                                            SETTINGS, buffer, self.record, sleep=lambda _: None)

            def health(outcome=None):
                media_schedule_runtime.record_health(platform="x", provider_configured=True,
                                                     editorial_filter=True, outcome=outcome)

            health()
            return media_schedule.dispatch_due(self.schedule("x"), publish, db_path=self.db, now=at,
                                               provider_configured=True, resumable=True, per_day=1,
                                               on_provider_outcome=health)

        moved, = tick(self.due(row))
        self.assertEqual((moved["status"], moved["reason"]), ("queued", "send_failed"))
        self.assertTrue(media_schedule_runtime._health("x")["provider_configured"])
        blocked, = tick(self.due(moved))
        # A proven refusal permits one retry. A third create must never be attempted automatically.
        self.assertEqual((blocked["status"], blocked["reason"], blocked["due_at"]),
                         ("blocked", "provider_refused", moved["due_at"]))
        self.assertEqual(tick(self.due(moved) + timedelta(hours=1)), [])
        self.assertEqual(len(buffer.created), 2)
        health = media_schedule_runtime._health("x")
        self.assertFalse(health["provider_configured"])
        self.assertEqual(health["last_error"], "provider_refused")
        self.assertIsNone(health["last_success_at"])
        media_schedule_runtime.record_health(platform="instagram", provider_configured=True, editorial_filter=True)
        self.assertTrue(media_schedule_runtime._health("instagram")["provider_configured"])

        self.assertTrue(health["credentials"])

        other = self.enqueue("x", key="recovery", caption="A different post.",
                             now=self.due(moved) + timedelta(hours=1))
        # Red only from refusals: «publish now» still works, so a repaired channel can be checked at once.
        media_schedule_runtime.act("x", self.schedule("x"), {"now_id": other["id"]})
        media_schedule_runtime.record_health(platform="x", provider_configured=False, editorial_filter=True)
        with self.assertRaises(media_schedule.ScheduleError):
            media_schedule_runtime.act("x", self.schedule("x"), {"now_id": other["id"]})
        media_schedule_runtime.record_health(platform="x", provider_configured=True, editorial_filter=True)
        buffer.create_reply = {"__typename": "PostActionSuccess", "post": {"id": "bufferpost000002"}}
        published, = tick(self.due(other))
        self.assertEqual(published["status"], "published")
        health = media_schedule_runtime._health("x")
        self.assertTrue(health["provider_configured"])
        self.assertIsNone(health["last_error"])
        self.assertIsNotNone(health["last_success_at"])

    def test_lost_create_reply_never_sends_again(self):
        unexpected = media_buffer.GraphQLFailure([{"extensions": {"code": "UNEXPECTED"}}], {"createPost": None})
        for failure in ("provider_response_unavailable", "provider_http_500", unexpected):
            with self.subTest(failure=str(failure)), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.create_error = failure
                row = self.enqueue("x")
                waiting, = self.tick("x", buffer, self.due(row))
                self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
                buffer.create_error = None
                # Same text, other slides: this is somebody else's post.
                buffer.recent = [{"id": "someotherpost001", "channelId": X, "assets": [{"id": "asset99999999"}]},
                                 {"id": "someotherpost002", "channelId": X, "assets": []}]
                for minutes in (5, 30):
                    blocked, = self.tick("x", buffer, self.due(row) + timedelta(minutes=minutes))
                self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "reconciliation_required"))
                self.assertEqual((len(buffer.created), len(buffer.lookups)), (1, 2))
                # The draft stays available, and the same edition cannot be queued again meanwhile.
                with media_schedule._db(self.db) as conn:
                    payload = conn.execute("SELECT payload FROM media_schedule_queue").fetchone()[0]
                self.assertTrue(payload.startswith("{"))
                self.assertEqual(self.enqueue("x", key="reloaded")["id"], row["id"])

    def test_post_behind_a_lost_create_reply_is_found_and_confirmed(self):
        buffer = FakeBuffer("instagram")
        buffer.create_error = "provider_response_unavailable"
        row = self.enqueue("instagram")
        self.tick("instagram", buffer, self.due(row))
        slides, text = [{"id": f"asset{n:08d}"} for n in range(1, 9)], "One candle burns in daylight."
        buffer.recent = [{"id": "someotherpost001", "channelId": IG, "assets": slides[::-1], "text": text},
                         {"id": "someotherpost002", "channelId": IG, "assets": slides, "text": "Another"},
                         {"id": "bufferpost000001", "channelId": IG, "assets": slides, "text": text + "\n"}]
        published, = self.tick("instagram", buffer, self.due(row) + timedelta(minutes=5))
        self.assertEqual((published["status"], len(buffer.created)), ("published", 1))
        self.assertEqual(buffer.lookups[0]["filter"]["channelIds"], [IG])

    def test_error_below_the_mutation_is_not_a_refusal(self):
        for path, status in ((["createPost", "post", "id"], "sending"), (["createPost"], "queued"), (None, "queued")):
            with self.subTest(path=path), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.create_error = media_buffer.GraphQLFailure(
                    [{"path": path, "extensions": {"code": "FORBIDDEN"}}], None)
                done, = self.tick("x", buffer, self.due(self.enqueue("x")))
                self.assertEqual(done["status"], status)

    def test_lost_reply_with_linked_slides_needs_a_person(self):
        links = [f"https://images.example.com/{n}.jpg" for n in range(2)]
        row = media_schedule.enqueue(
            self.schedule("instagram"),
            {"idempotency_key": "linked-lost", "title": "T", "caption": "C", "images": links},
            db_path=self.db, now=NOW)
        buffer = FakeBuffer("instagram")
        buffer.create_error = "provider_response_unavailable"
        for minutes in (0, 5, 30):
            last, = self.tick("instagram", buffer, self.due(row) + timedelta(minutes=minutes))
        self.assertEqual((last["status"], last["reason"]), ("blocked", "reconciliation_required"))
        self.assertEqual((len(buffer.created), buffer.lookups), (1, []))

    def test_failed_last_check_is_repeated(self):
        for failure in (PublishError("provider_http_503"), PublishError("provider_response_unavailable"),
                        media_buffer.GraphQLFailure([{"extensions": {"code": "UNAUTHORIZED"}}], None)):
            with self.subTest(failure=str(failure)), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.status = "sending"
                row = self.enqueue("x")
                for minutes in (0, 5):
                    self.tick("x", buffer, self.due(row) + timedelta(minutes=minutes))
                buffer.lookup_error = failure
                waiting, = self.tick("x", buffer, self.due(row) + timedelta(minutes=30))
                self.assertEqual(waiting["status"], "sending")
                buffer.lookup_error, buffer.status = None, "sent"
                published, = self.tick("x", buffer, self.due(row) + timedelta(minutes=45))
                self.assertEqual((published["status"], len(buffer.created)), ("published", 1))

    def test_check_that_fails_for_a_day_needs_a_person_and_keeps_the_edition_reserved(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        row = self.enqueue("x")
        self.tick("x", buffer, self.due(row))
        buffer.lookup_error = PublishError("provider_http_401")
        last, = self.tick("x", buffer, self.due(row) + timedelta(hours=25))
        self.assertEqual((last["status"], last["reason"]), ("blocked", "reconciliation_required"))
        self.assertEqual(self.enqueue("x", key="reloaded")["id"], row["id"])

    def test_delivery_error_keeps_the_edition_reserved(self):
        buffer = FakeBuffer("x")
        buffer.status = "error"
        row = self.enqueue("x")
        self.tick("x", buffer, self.due(row))
        self.assertEqual(self.enqueue("x", key="reloaded", title="Again")["id"], row["id"])

    def test_same_text_with_linked_slides_is_the_same_edition(self):
        row = self.enqueue("instagram")
        linked = media_schedule.enqueue(
            self.schedule("instagram"),
            {"idempotency_key": "linked-again", "title": "T", "caption": "One candle burns\nin daylight.",
             "images": [f"https://images.example.com/{n}.jpg" for n in range(8)]}, db_path=self.db, now=NOW)
        self.assertEqual(linked["id"], row["id"])

    def test_lower_text_limit_does_not_release_a_post_already_sent(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        text = "Long text. " * 40
        short = self.schedule("x")
        with patch.object(self, "schedule", return_value={**short, "max_text_length": 25_000}):
            row = self.enqueue("x", caption=text)
            self.tick("x", buffer, self.due(row))
        buffer.status = "sent"
        published, = self.tick("x", buffer, self.due(row) + timedelta(minutes=5))
        self.assertEqual(published["status"], "published")
        again = self.enqueue("x", key="reloaded", caption=text)
        self.assertEqual((again["id"], again["reused"], len(buffer.created)), (row["id"], True, 1))

    def test_renamed_account_keeps_its_editions_reserved(self):
        row = self.enqueue("instagram")
        self.tick("instagram", FakeBuffer("instagram"), self.due(row))
        with patch.dict(ACCOUNTS, {"instagram": "art_euphoria"}):
            self.assertEqual(self.enqueue("instagram", key="renamed")["id"], row["id"])
            waiting = self.enqueue("instagram", key="waiting", caption="Queued before the rename.")
        moved = self.enqueue("instagram", key="moved", caption="Queued before the rename.")
        self.assertNotIn("reused", moved)
        with media_schedule._db(self.db) as conn:
            self.assertEqual([tuple(r) for r in conn.execute(
                "SELECT id, status FROM media_schedule_queue WHERE id IN (?, ?) ORDER BY status",
                (waiting["id"], moved["id"]))], [(waiting["id"], "cancelled"), (moved["id"], "queued")])
        # The same text on the other network is its own post.
        self.assertEqual(self.enqueue("x")["status"], "queued")

    def test_repeated_request_tells_when_the_post_is_no_longer_waiting(self):
        buffer = FakeBuffer("x")
        buffer.status = "error"
        row = self.enqueue("x")
        self.tick("x", buffer, self.due(row))
        again = self.enqueue("x")
        self.assertEqual((again["status"], again["reason"]), ("blocked", "delivery_failed"))

    def test_old_compacted_rows_still_guard_their_edition(self):
        row = self.enqueue("x")
        self.tick("x", FakeBuffer("x"), self.due(row))
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET edition = NULL")
        self.assertEqual(self.enqueue("x", key="reloaded")["id"], row["id"])

    def test_truncated_reply_is_an_unavailable_provider(self):
        client = media_buffer.Client(KEY)
        reply = MagicMock()
        reply.__enter__.return_value.read.side_effect = IncompleteRead(b"{")
        reply.__exit__.return_value = False
        with patch.object(client, "_opener", Mock(open=Mock(return_value=reply))), \
                self.assertRaisesRegex(PublishError, "provider_response_unavailable"):
            client.graphql("query", {})

    def test_uploads_older_than_buffer_keeps_them_are_made_again(self):
        buffer = FakeBuffer("instagram")
        buffer.create_error = "provider_http_429"
        row = self.enqueue("instagram")
        moved, = self.tick("instagram", buffer, self.due(row))
        path = self.db.parent / "journal" / f"{row['id']}.json"
        state = json.loads(path.read_text())
        state["buffer_assets_at"] = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        path.write_text(json.dumps(state))
        buffer.create_error = None
        published, = self.tick("instagram", buffer, self.due(moved))
        self.assertEqual((published["status"], len(buffer.uploads)), ("published", 16))
        self.assertEqual(buffer.created[-1]["assets"][0]["image"]["id"], "asset00000009")

    def test_unreadable_slide_is_not_carried_from_slot_to_slot(self):
        buffer = FakeBuffer("instagram")
        buffer.upload_error = "provider_http_422"
        blocked, = self.tick("instagram", buffer, self.due(self.enqueue("instagram")))
        self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "provider_rejected"))
        self.assertEqual(buffer.created, [])
        corrected = self.enqueue("instagram", slides=7, key="corrected")
        self.assertEqual((corrected["status"], corrected["id"] != blocked["id"]), ("queued", True))

    def test_live_queue_gains_the_new_columns_once(self):
        row = self.enqueue("x")
        with media_schedule._db(self.db) as conn:
            for column in ("lease_until", "edition", "text"):
                values = [tuple(r) for r in conn.execute("SELECT * FROM media_schedule_queue")]
                names = [r[1] for r in conn.execute("PRAGMA table_info(media_schedule_queue)") if r[1] != column]
                conn.executescript(f"""
                    CREATE TABLE old AS SELECT {', '.join(names)} FROM media_schedule_queue;
                    DROP TABLE media_schedule_queue;
                    ALTER TABLE old RENAME TO media_schedule_queue;
                """)
                self.assertEqual(len(values), 1)
        self.assertEqual(self.enqueue("x", key="reloaded")["id"], row["id"])
        published, = self.tick("x", FakeBuffer("x"), self.due(row))
        self.assertEqual(published["status"], "published")

    def test_rate_limited_last_check_waits_for_the_reset(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        row = self.enqueue("x")
        for minutes in (0, 5):
            self.tick("x", buffer, self.due(row) + timedelta(minutes=minutes))
        buffer.lookup_error = media_buffer.RateLimited(str(3 * 24 * 3600))
        waiting, = self.tick("x", buffer, self.due(row) + timedelta(minutes=30))
        self.assertEqual(waiting["status"], "sending")
        buffer.lookup_error, buffer.status = None, "sent"
        self.assertEqual(self.tick("x", buffer, self.due(row) + timedelta(days=3)), [])
        queue = media_schedule.overview(self.schedule("x"), db_path=self.db,
                                        now=self.due(row) + timedelta(days=3))["queue"]
        self.assertEqual(queue[0]["status"], "sending")
        published, = self.tick("x", buffer, self.due(row) + timedelta(days=3, minutes=30))
        self.assertEqual((published["status"], len(buffer.created)), ("published", 1))

    def test_public_post_survives_a_failed_local_record(self):
        buffer = FakeBuffer("x")
        self.record.side_effect = [OSError("database is locked"), {"id": 81}]
        row = self.enqueue("x")
        waiting, = self.tick("x", buffer, self.due(row))
        self.assertEqual(waiting["status"], "sending")
        published, = self.tick("x", buffer, self.due(row) + timedelta(minutes=1))
        self.assertEqual((published["status"], len(buffer.created), buffer.checks), ("published", 1, 1))

    def test_busy_journal_at_the_last_check_does_not_block_the_post(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        row = self.enqueue("x")
        for minutes in (0, 5):
            self.tick("x", buffer, self.due(row) + timedelta(minutes=minutes))
        buffer.status = "sent"
        with media_direct_publish._locked_journal(self.db.parent / "journal" / f"{row['id']}.json"):
            busy, = self.tick("x", buffer, self.due(row) + timedelta(minutes=33))
        self.assertEqual(busy["status"], "sending")
        published, = self.tick("x", buffer, self.due(row) + timedelta(minutes=34))
        self.assertEqual(published["status"], "published")

    def test_post_waits_while_buffer_settings_are_missing(self):
        buffer = FakeBuffer("x")
        row = self.enqueue("x")
        with patch.object(media_schedule, "_verified_receipt", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.tick("x", buffer, self.due(row))
        self.assertEqual(self.tick("x", buffer, self.due(row) + timedelta(hours=1), resumable=False), [])
        published, = self.tick("x", buffer, self.due(row) + timedelta(hours=2))
        self.assertEqual((published["status"], len(buffer.created)), ("published", 1))

    def test_same_edition_from_a_reloaded_form_is_queued_once(self):
        buffer = FakeBuffer("x")
        row = self.enqueue("x")
        self.assertEqual(self.enqueue("x", key="reloaded", title="Corrected title")["id"], row["id"])
        self.tick("x", buffer, self.due(row))
        again = self.enqueue("x", key="reloaded")
        self.assertEqual((again["id"], again["status"]), (row["id"], "published"))

    def test_create_reply_is_read_by_type_and_by_post_id(self):
        created = {"__typename": "PostActionSuccess", "post": {"id": "bufferpost000001"}}
        partial = media_buffer.GraphQLFailure([{"extensions": {"code": "UNEXPECTED"}}], {"createPost": created})
        cases = ((partial, None, "published", None),
                 (None, {"__typename": "LimitReachedError"}, "queued", "send_failed"),
                 (None, {"__typename": "UnexpectedError"}, "sending", "awaiting_confirmation"),
                 (None, {"__typename": "RestProxyError"}, "sending", "awaiting_confirmation"))
        for error, reply, status, reason in cases:
            with self.subTest(status=status, reply=reply), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.create_error, buffer.create_reply = error, reply
                done, = self.tick("x", buffer, self.due(self.enqueue("x")))
                self.assertEqual((done["status"], done.get("reason")), (status, reason))

    def test_post_refused_by_buffer_or_the_network_needs_a_person(self):
        refused, failed = FakeBuffer("x"), FakeBuffer("instagram")
        refused.create_reply = {"__typename": "InvalidInputError", "message": "Text is too long"}
        failed.status = "error"
        for platform, buffer, reason in (("x", refused, "provider_rejected"), ("instagram", failed, "delivery_failed")):
            with self.subTest(platform=platform):
                blocked, = self.tick(platform, buffer, self.due(self.enqueue(platform)))
                self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", reason))

    def test_wrong_locked_or_personal_channel_gets_no_upload_and_no_post(self):
        changes = ({"name": "technoosingularity"}, {"service": "facebook"}, {"isDisconnected": True},
                   {"isLocked": True}, {"type": "profile"})
        for change in changes:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("instagram")
                buffer.channel.update(change)
                moved, = self.tick("instagram", buffer, self.due(self.enqueue("instagram")))
                self.assertEqual(moved["reason"], "send_failed")
                self.assertEqual((buffer.uploads, buffer.created), ([], []))

    def test_a_channel_lookup_buffer_refuses_counts_as_a_refusal(self):
        for codes, refused in ((["UNAUTHORIZED"], True), (["FORBIDDEN"], True), (["UNEXPECTED"], False)):
            with self.subTest(codes=codes):
                buffer = FakeBuffer("x")
                buffer.lookup_error = media_buffer.GraphQLFailure(
                    [{"extensions": {"code": code}} for code in codes], {})
                manifest = {"id": "art-x-lookup", "platform": "x", "account": ACCOUNTS["x"], "title": "T",
                            "text": "Text", "images": [image(1)]}
                with self.assertRaises(media_direct_publish.NotSent) as caught:
                    media_buffer.publish(manifest, self.folder / "journal" / f"lookup-{codes[0]}.json", SETTINGS,
                                         buffer, self.record, sleep=lambda _: None)
                self.assertEqual(str(caught.exception) == "provider_refused", refused)
                self.assertEqual(buffer.created, [])

    def test_closed_guard_stops_before_the_post(self):
        buffer = FakeBuffer("x")
        manifest = {"id": "art-x-guard", "platform": "x", "account": ACCOUNTS["x"], "title": "T",
                    "text": "Text", "images": [image(1)]}
        guard = Mock(side_effect=media_direct_publish.NotSent("slot_expired"))
        with self.assertRaises(media_direct_publish.NotSent):
            media_buffer.publish(manifest, self.folder / "journal" / "guard.json", SETTINGS, buffer,
                                 self.record, guard=guard, sleep=lambda _: None)
        self.assertEqual(buffer.created, [])

    def test_links_to_other_sites_or_formats_are_not_accepted(self):
        for platform, link in (("x", "https://example.com/a/status/12"), ("x", "http://x.com/a/status/12"),
                               ("instagram", "https://www.instagram.com/stories/a/12/"), ("instagram", None)):
            with self.subTest(link=link):
                self.assertIsNone(media_buffer._public_link(platform, ACCOUNTS[platform], link))

    def test_uploaded_slides_are_checked_and_dropped_from_finished_rows(self):
        schedule = self.schedule("instagram")
        good = {"idempotency_key": "carousel-check", "title": "T", "caption": "C"}
        for images in ([image(1)], [image(1)] * 11, [image(1), "https://images.example.com/a.jpg"],
                       [image(1), base64.b64encode(b"GIF89a").decode()]):
            with self.subTest(count=len(images)), self.assertRaises(media_schedule.ScheduleError):
                media_schedule.enqueue(schedule, {**good, "images": images}, db_path=self.db, now=NOW)
        with patch.object(media_schedule, "COMPACT_ABOVE", 100):
            row = self.enqueue("instagram")
            self.tick("instagram", FakeBuffer("instagram"), self.due(row))
            with media_schedule._db(self.db) as conn:
                payload = conn.execute("SELECT payload FROM media_schedule_queue").fetchone()[0]
            self.assertRegex(payload, r"^sha256:[a-f0-9]{64}$")
            self.assertEqual(self.enqueue("instagram")["status"], "published")

    def test_direct_meta_path_refuses_uploaded_slides_before_any_request(self):
        request = Mock()
        manifest = {"id": "carousel-meta", "platform": "instagram", "account": ACCOUNTS["instagram"],
                    "title": "T", "caption": "C", "images": [image(1), image(2)]}
        with self.assertRaisesRegex(media_direct_publish.NotSent, "invalid_carousel_images"):
            media_direct_publish.publish(manifest, self.folder / "journal" / "meta.json", request, self.record)
        request.assert_not_called()

    def run_worker(self, platform, buffer, blocked):
        os.environ.pop(media_schedule_worker.ART_X_TOKEN_NAME, None)
        schedule = self.schedule(platform)
        with patch.object(media_schedule_worker, "_load_blocked_topic", return_value=lambda *_: blocked), \
                patch.object(media_schedule_worker, "release_has_worker", return_value=True), \
                patch.object(media_schedule_runtime, "config", return_value=schedule), \
                patch.object(media_buffer, "FIRST_CHECK", 0), \
                patch.object(media_buffer, "Client", return_value=buffer):
            self.assertEqual(media_schedule_worker._process_schedule(platform, schedule), 0)
        row, = media_schedule.overview(schedule, db_path=self.db)["queue"]
        return row

    def planned_now(self, platform):
        row = media_schedule.enqueue(self.schedule(platform), {
            "idempotency_key": "arnolfini-now", "title": "The Arnolfini Portrait", "caption": "One candle.",
            "images": [image(1), image(2)]}, db_path=self.db)
        media_schedule.publish_now(self.schedule(platform), row["id"], db_path=self.db)
        return row["id"]

    def test_worker_uses_buffer_without_network_tokens_and_keeps_the_topic_filter(self):
        media_schedule_runtime.save_buffer_settings(SETTINGS)
        for platform in ("x", "instagram"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as folder, \
                    patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(Path(folder) / "factory.db")}):
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer(platform)
                self.planned_now(platform)
                row = self.run_worker(platform, buffer, blocked=True)
                self.assertEqual((row["status"], row["reason"]), ("blocked", "editorial_topic_blocked"))
                self.assertEqual(buffer.created, [])
                self.assertIn("edit", row["actions"])

    def test_filter_that_changes_after_the_send_never_turns_a_sent_post_into_a_refused_one(self):
        media_schedule_runtime.save_buffer_settings(SETTINGS)
        buffer = FakeBuffer("x")
        buffer.link = None
        self.planned_now("x")
        row = self.run_worker("x", buffer, blocked=False)
        self.assertEqual((row["status"], row["reason"], row["actions"]), ("sending", "awaiting_confirmation", []))
        with media_schedule._db(self.db) as conn, conn:
            conn.execute("UPDATE media_schedule_queue SET lease_until = claimed_at")
        buffer.link = LINKS["x"]
        row = self.run_worker("x", buffer, blocked=True)
        self.assertEqual((row["status"], row["actions"]), ("published", []))
        self.assertEqual(len(buffer.created), 1)

    def test_setup_finds_both_channels_and_saves_a_private_file_without_printing_the_key(self):
        for platform in ACCOUNTS:
            path = self.folder / media_schedule_runtime.LANES[platform].config
            path.touch(mode=0o600)
            path.write_text(json.dumps({**config_input(), "account": ACCOUNTS[platform]}))
        rows = [FakeBuffer("instagram").channel, FakeBuffer("x").channel]
        client = Mock()
        client.graphql.side_effect = lambda query, _: (
            {"channels": rows} if "channels(" in query else {"account": {"organizations": [{"id": ORG}]}})

        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(media_buffer_setup.media_buffer, "Client", return_value=client), \
                    patch("sys.stdin", io.StringIO(KEY + "\n")), patch("sys.stdout", out), patch("sys.stderr", err):
                code = media_buffer_setup.main(list(argv))
            self.assertNotIn(KEY, out.getvalue() + err.getvalue())
            return code, json.loads(out.getvalue())

        path = self.folder / ".agent-bridge" / "art-buffer.json"
        self.assertEqual(run(), (0, {"connected": ["instagram", "x"], "problems": {}, "saved": False}))
        self.assertFalse(path.exists())
        self.assertEqual(run("--save")[0], 0)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(media_schedule_runtime.buffer_settings("x"), SETTINGS)
        rows[0]["type"] = "profile"
        code, report = run()
        self.assertEqual((code, report["problems"]),
                         (1, {"instagram": "buffer_instagram_needs_professional_account"}))


if __name__ == "__main__":
    unittest.main()
