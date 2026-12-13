"""Art posts leave through Buffer once, and only a proven non-send may be repeated."""

import base64
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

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
        self.upload_error = self.create_error = None
        self.create_reply = {"__typename": "PostActionSuccess", "post": {"id": "bufferpost000001"}}

    def upload(self, name, data, organization_id):
        if self.upload_error and len(self.uploads) == 1:
            raise PublishError(self.upload_error)
        self.uploads.append((name, data, organization_id))
        return {"id": f"asset{len(self.uploads):08d}", "status": "ready"}

    def graphql(self, query, variables):
        if "createPost" in query:
            self.created.append(variables["input"])
            if self.create_error:
                raise PublishError(self.create_error)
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
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db)})
        env.start()
        self.addCleanup(env.stop)
        self.record = Mock(return_value={"id": 81})
        self.clock = NOW

    def schedule(self, platform):
        return media_schedule.validate_config({**config_input(), "account": ACCOUNTS[platform]}, platform=platform)

    def enqueue(self, platform, slides=None):
        slides = slides or (8 if platform == "instagram" else 4)
        body = {"idempotency_key": f"arnolfini-{platform}", "title": "The Arnolfini Portrait",
                "caption": "One candle burns in daylight.", "images": [image(n) for n in range(slides)]}
        return media_schedule.enqueue(self.schedule(platform), body, db_path=self.db, now=NOW)

    def tick(self, platform, buffer, at):
        def publish(manifest):
            return media_buffer.publish(manifest, self.folder / "journal" / f"{manifest['id']}.json", SETTINGS,
                                        buffer, self.record, sleep=lambda _: None)

        return media_schedule.dispatch_due(self.schedule(platform), publish, db_path=self.db, now=at,
                                           provider_configured=True)

    def due(self, row):
        return datetime.fromisoformat(row["due_at"])

    def allow_next_check(self, row):
        path = self.folder / "journal" / f"{row['id']}.json"
        state = json.loads(path.read_text())
        state["checked_at"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        path.write_text(json.dumps(state))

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
                self.assertEqual(self.tick(platform, buffer, self.due(row) + timedelta(seconds=30)), [])
                self.assertEqual(len(buffer.created), 1)

    def test_slow_delivery_is_confirmed_later_without_a_second_post(self):
        buffer = FakeBuffer("instagram")
        buffer.status, buffer.link = "sending", None
        row = self.enqueue("instagram")
        waiting, = self.tick("instagram", buffer, self.due(row))
        self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
        checks = buffer.checks
        self.tick("instagram", buffer, self.due(row) + timedelta(seconds=30))
        self.assertEqual(buffer.checks, checks, "the Free request quota must survive 30-second ticks")
        buffer.status, buffer.link = "sent", LINKS["instagram"]
        self.allow_next_check(row)
        published, = self.tick("instagram", buffer, self.due(row) + timedelta(minutes=3))
        self.assertEqual(published["status"], "published")
        self.assertEqual(len(buffer.created), 1)

    def test_unconfirmed_delivery_goes_to_reconciliation_after_half_an_hour(self):
        buffer = FakeBuffer("x")
        buffer.status = "sending"
        row = self.enqueue("x")
        self.tick("x", buffer, self.due(row))
        self.assertEqual(self.tick("x", buffer, self.due(row) + timedelta(minutes=31)), [])
        queue = media_schedule.overview(self.schedule("x"), db_path=self.db, now=NOW)["queue"]
        self.assertEqual((queue[0]["status"], queue[0]["reason"]), ("blocked", "reconciliation_required"))
        self.assertEqual(len(buffer.created), 1)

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
        for code in (401, 403, 429):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.create_error = f"provider_http_{code}"
                row = self.enqueue("x")
                moved, = self.tick("x", buffer, self.due(row))
                self.assertEqual((moved["status"], moved["reason"]), ("queued", "send_failed"))
                buffer.create_error = None
                published, = self.tick("x", buffer, self.due(moved))
                self.assertEqual(published["status"], "published")

    def test_lost_create_reply_never_sends_again(self):
        for failure in ("provider_response_unavailable", "provider_http_500", "provider_graphql_error"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as folder:
                self.db = Path(folder) / "factory.db"
                buffer = FakeBuffer("x")
                buffer.create_error = failure
                row = self.enqueue("x")
                blocked, = self.tick("x", buffer, self.due(row))
                self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "reconciliation_required"))
                buffer.create_error = None
                self.assertEqual(self.tick("x", buffer, self.due(row) + timedelta(seconds=30)), [])
                self.assertEqual(len(buffer.created), 1)

    def test_post_refused_by_buffer_or_the_network_needs_a_person(self):
        refused, failed = FakeBuffer("x"), FakeBuffer("instagram")
        refused.create_reply = {"__typename": "InvalidInputError", "message": "Text is too long"}
        failed.status = "error"
        for platform, buffer in (("x", refused), ("instagram", failed)):
            with self.subTest(platform=platform):
                blocked, = self.tick(platform, buffer, self.due(self.enqueue(platform)))
                self.assertEqual((blocked["status"], blocked["reason"]), ("blocked", "provider_rejected"))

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
        with self.assertRaisesRegex(PublishError, "invalid_carousel_images"):
            media_direct_publish.publish(manifest, self.folder / "journal" / "meta.json", request, self.record)
        request.assert_not_called()

    def test_worker_uses_buffer_without_network_tokens_and_keeps_the_topic_filter(self):
        media_schedule_runtime.save_buffer_settings(SETTINGS)
        schedule = self.schedule("x")
        dispatch = Mock(return_value=[])
        with patch.object(media_schedule_worker, "_load_blocked_topic", return_value=lambda *_: True), \
                patch.object(media_schedule_worker.media_schedule, "dispatch_due", dispatch), \
                patch.object(media_schedule_worker.media_buffer, "publish") as publish:
            os.environ.pop(media_schedule_worker.ART_X_TOKEN_NAME, None)
            self.assertEqual(media_schedule_worker._process_schedule("x", schedule), 0)
            self.assertTrue(dispatch.call_args.kwargs["provider_configured"])
            with self.assertRaisesRegex(PublishError, "editorial_topic_blocked"):
                dispatch.call_args.args[1]({"title": "T", "text": "Text"})
            publish.assert_not_called()

    def test_setup_finds_both_channels_and_saves_a_private_file_without_printing_the_key(self):
        for platform in ACCOUNTS:
            path = self.folder / media_schedule_runtime.SCHEDULE_FILES[platform][0]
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

        path = self.folder / media_buffer.CONFIG_FILE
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
