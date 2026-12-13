"""Art X leaves the Instagram queue intact and posts ordered illustrations once."""

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

from dashboard_builder import media_direct_publish, media_schedule
import test_media_channel_directory as media_test
from test_media_schedule import config_input


ACCOUNT = "arteuphoriaclub"
X_PATH = "/api/media/factory/schedule/x"
IG_PATH = "/api/media/factory/schedule"
NOW = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
PERMALINK = f"https://x.com/{ACCOUNT}/status/101"


def image(red):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">2I5B", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes((0, red, 0, 0))))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode("ascii")


class MediaArtXScheduleTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.db = self.folder / "factory.db"
        self.journal = self.folder / "journal.json"
        self.raw = {**config_input(), "account": ACCOUNT}
        self.body = {
            "idempotency_key": "art-wave-test",
            "title": "Hokusai’s Great Wave",
            "caption": "Look past the foam to the small peak in the distance.",
            "images": [image(10), image(45), image(200)],
        }
        self.receipt = {
            "url": PERMALINK, "status": "published", "platform": "x",
            "publication_id": 81, "external_id": "101",
        }
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db)})
        env.start()
        self.addCleanup(env.stop)
        self.home = self.folder
        self.request = media_test.MediaChannelDirectoryTest.request.__get__(self)

    def x_config(self):
        return media_schedule.validate_config(self.raw, platform="x")

    def enqueue(self, schedule, **changes):
        return media_schedule.enqueue(schedule, {**self.body, **changes}, db_path=self.db, now=NOW)

    def dispatch(self, schedule, publish, now, provider_configured=True):
        return media_schedule.dispatch_due(
            schedule, publish, db_path=self.db, now=now, provider_configured=provider_configured,
        )

    def manifest(self):
        return {
            "id": "art-x-post", "platform": "x", "account": ACCOUNT,
            "title": self.body["title"], "text": self.body["caption"],
            "images": self.body["images"],
        }

    def write_config(self, name, data):
        path = self.folder / name
        path.touch(mode=0o600)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_platforms_reserve_slots_and_deduplicate_independently_for_same_account(self):
        instagram = media_schedule.validate_config(self.raw)
        existing = self.enqueue(instagram, images=["https://images.example.com/one.jpg",
                                                  "https://images.example.com/two.jpg"])
        x = self.x_config()
        self.assertEqual(x["platform"], "x")
        assigned = self.enqueue(x)
        self.assertEqual(existing["due_at"], assigned["due_at"])
        self.assertNotEqual(existing["id"], assigned["id"])
        self.assertEqual(self.enqueue(x), assigned)
        view = media_schedule.overview(x, db_path=self.db, now=NOW)
        self.assertEqual([row["id"] for row in view["queue"]], [assigned["id"]])
        self.assertNotIn(self.body["images"][0], json.dumps(view))
        with self.assertRaises(media_schedule.ScheduleError):
            media_schedule.cancel(x, existing["id"], db_path=self.db, now=NOW)
        with self.assertRaises(media_schedule.ScheduleError):
            self.enqueue(x, caption="Changed text under the same request key")
        still_queued, = media_schedule.overview(instagram, db_path=self.db, now=NOW)["queue"]
        self.assertEqual((still_queued["id"], still_queued["status"]), (existing["id"], "queued"))

    def test_rejects_bad_image_uploads_and_does_not_consume_a_slot(self):
        x = self.x_config()
        oversized = base64.b64encode(b"\xff\xd8\xff" + b"x" * (1024 * 1024)).decode("ascii")
        bad = ([], [image(0)] * 5, [oversized], [image(0) + "\n"],
               [base64.b64encode(b"plain text").decode("ascii")], ["/Users/mark/picture.png"])
        for images in bad:
            with self.subTest(count=len(images), first_size=len(images[0]) if images else 0):
                with self.assertRaises(media_schedule.ScheduleError):
                    self.enqueue(x, images=images)
        self.assertEqual(media_schedule.overview(x, db_path=self.db, now=NOW)["queue"], [])
        self.assertEqual(self.enqueue(x, images=[image(1)])["status"], "queued")

    def test_dispatch_at_its_slot_with_one_x_manifest_and_a_matching_receipt(self):
        x = self.x_config()
        row = self.enqueue(x)
        due = datetime.fromisoformat(row["due_at"])
        publish = Mock(return_value={**self.receipt, "id": row["id"]})
        self.assertEqual(self.dispatch(x, publish, due - timedelta(seconds=1)), [])
        self.assertEqual(self.dispatch(x, publish, due, provider_configured=False), [])
        publish.assert_not_called()

        published, = self.dispatch(x, publish, due)
        publish.assert_called_once_with({**self.manifest(), "id": row["id"], "publish_at": row["due_at"]})
        self.assertEqual((published["status"], published["url"]), ("published", PERMALINK))
        self.assertEqual(self.dispatch(x, publish, due + timedelta(seconds=30)), [])
        publish.assert_called_once()

    def test_ambiguous_dispatch_and_mismatched_external_links_do_not_retry(self):
        x = self.x_config()
        mismatches = ("https://x.com/ai_singularitx/status/101", f"https://x.com/{ACCOUNT}/status/102")
        for index, url in enumerate((None, *mismatches)):
            with self.subTest(index=index):
                row = self.enqueue(x, idempotency_key=f"art-ambiguous-{index}", caption=f"Edition {index}")
                due = datetime.fromisoformat(row["due_at"])
                publish = (
                    Mock(side_effect=TimeoutError("Provider might have already accepted this post"))
                    if url is None else Mock(return_value={**self.receipt, "url": url, "id": row["id"]})
                )
                blocked, = self.dispatch(x, publish, due)
                self.assertEqual((blocked["id"], blocked["status"]), (row["id"], "blocked"))
                self.assertNotIn("url", blocked)
                self.assertEqual(self.dispatch(x, publish, due + timedelta(seconds=30)), [])
                publish.assert_called_once()

    def test_owner_x_route_has_its_own_private_configuration_and_queue(self):
        self.write_config("posting-schedule.json", config_input())
        self.assertEqual(self.request(path=X_PATH, owner=False)["status"], 401)
        self.assertEqual(self.request("POST", X_PATH, owner=False, body=self.body)["status"], 401)
        self.assertEqual(self.request("POST", X_PATH, body=self.body, origin="https://elsewhere.test")["status"], 403)
        self.assertEqual(self.request(path=X_PATH)["json"]["state"], "unconfigured")

        self.write_config("posting-schedule-x.json", self.raw)
        queued = self.request("POST", X_PATH, body=self.body)
        self.assertEqual(queued["status"], 200)
        result = self.request(path=X_PATH)["json"]
        self.assertEqual(result["account"], ACCOUNT)
        self.assertFalse(result["provider_configured"])
        self.assertEqual([row["id"] for row in result["queue"]], [queued["json"]["id"]])
        self.assertNotIn(self.body["images"][0], json.dumps(result))
        self.assertEqual(self.request(path=IG_PATH)["json"]["queue"], [])

        self.write_config("posting-schedule-x.json", {**self.raw, "account": "ai_singularitx"})
        self.assertNotEqual(self.request("POST", X_PATH, body=self.body)["status"], 200)

    def test_x_publisher_uploads_in_order_and_creates_only_one_post(self):
        request = Mock(side_effect=[
            {"data": {"id": "700", "username": ACCOUNT}},
            *[{"data": {"id": str(number)}} for number in range(500, 503)],
            {"data": {"id": "101"}},
        ])
        record = Mock(return_value={"id": 81})
        manifest = self.manifest()
        receipt = media_direct_publish.publish(manifest, self.journal, request, record)
        calls = [call.args for call in request.call_args_list]
        self.assertEqual(calls[0], ("GET", "/2/users/me", None))
        self.assertEqual([step[1] for step in calls[1:]], ["/2/media/upload"] * 3 + ["/2/tweets"])
        self.assertEqual([step[2]["media"] for step in calls[1:4]], manifest["images"])
        self.assertEqual(calls[-1], (
            "POST", "/2/tweets", {"text": manifest["text"], "media": {"media_ids": ["500", "501", "502"]}},
        ))
        self.assertEqual(receipt["url"], PERMALINK)
        self.assertEqual(media_direct_publish.publish(manifest, self.journal, request, record), receipt)
        self.assertEqual(request.call_count, len(calls))
        record.assert_called_once()

    def test_x_publisher_refuses_wrong_account_before_any_write(self):
        request = Mock(return_value={"data": {"id": "900", "username": "ai_singularitx"}})
        record = Mock()
        with self.assertRaises(media_direct_publish.PublishError):
            media_direct_publish.publish(self.manifest(), self.journal, request, record)
        request.assert_called_once_with("GET", "/2/users/me", None)
        record.assert_not_called()

    def test_x_publisher_parks_a_lost_publication_receipt(self):
        request = Mock(side_effect=[
            {"data": {"id": "700", "username": ACCOUNT}},
            *[{"data": {"id": str(number)}} for number in range(500, 503)],
            TimeoutError("Lost connection during the public post"),
        ])
        record = Mock()
        manifest = self.manifest()
        with self.assertRaises((media_direct_publish.PublishError, TimeoutError)):
            media_direct_publish.publish(manifest, self.journal, request, record)
        self.assertEqual([call.args[1] for call in request.call_args_list].count("/2/tweets"), 1)
        initial_calls = request.call_args_list.copy()
        with self.assertRaises(media_direct_publish.PublishError):
            media_direct_publish.publish(manifest, self.journal, request, record)
        self.assertEqual(request.call_args_list, initial_calls)
        record.assert_not_called()


if __name__ == "__main__":
    unittest.main()
