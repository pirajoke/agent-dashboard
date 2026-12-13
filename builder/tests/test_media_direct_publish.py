"""Direct publication behavior at the provider and Media recording boundaries."""

import base64
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from dashboard_builder.media_direct_publish import PublishError, publish


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
)
IG_PERMALINK = "https://www.instagram.com/p/GreatWave/"


class DirectPublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.journal = self.folder / "journal.json"
        self.instagram = {
            "id": "wave-instagram",
            "platform": "instagram",
            "account": "art_euphoria_club",
            "title": "Hokusai’s Great Wave",
            "caption": "Can you spot Mount Fuji?",
            "images": [f"https://images.example.com/wave/{index}.jpg" for index in range(1, 6)],
        }
        self.thread = {
            "id": "wave-x",
            "platform": "x",
            "account": "arteuphoriaclub",
            "title": "Hokusai’s Great Wave on X",
            "posts": [],
        }
        for index in range(1, 4):
            image = self.folder / f"wave-{index}.png"
            image.write_bytes(PNG)
            self.thread["posts"].append({"text": f"Detail {index}", "image": str(image)})
        self.record = Mock(return_value={"id": 71, "created": True})

    def instagram_request(self, username="art_euphoria_club", *, wrapped=True):
        next_image = iter(range(8101, 8106))

        def request(method, path, body):
            if (method, path) == ("GET", "/me?fields=user_id,username"):
                account = {"user_id": "9000", "username": username}
                return {"data": [account]} if wrapped else account
            if (method, path) == ("POST", "/9000/media"):
                if body.get("media_type") == "CAROUSEL":
                    return {"id": "8100"}
                return {"id": str(next(next_image))}
            if (method, path) == ("GET", "/8100?fields=status_code"):
                return {"status_code": "FINISHED"}
            if (method, path) == ("POST", "/9000/media_publish"):
                return {"id": "8000"}
            if (method, path) == ("GET", "/8000?fields=permalink,timestamp"):
                return {"permalink": IG_PERMALINK, "timestamp": "2026-12-12T10:00:00+0000"}
            self.fail(f"Unexpected provider request: {method} {path}")

        return Mock(side_effect=request)

    def thread_request(self, fail_on_post=None):
        next_image = iter(range(201, 204))
        next_post = iter(range(101, 104))

        def request(method, path, body):
            if (method, path) == ("GET", "/2/users/me"):
                return {"data": {"id": "7000", "username": "arteuphoriaclub"}}
            if (method, path) == ("POST", "/2/media/upload"):
                return {"data": {"id": str(next(next_image))}}
            if (method, path) == ("POST", "/2/tweets"):
                post = next(next_post)
                if post == fail_on_post:
                    raise TimeoutError("Connection closed after handing off the request")
                return {"data": {"id": str(post)}}
            self.fail(f"Unexpected provider request: {method} {path}")

        return Mock(side_effect=request)

    def assert_record(self, manifest, url):
        self.record.assert_called_once()
        row, = self.record.call_args.args
        self.assertEqual(row["platform"], manifest["platform"])
        self.assertEqual(row["title"], manifest["title"])
        self.assertEqual(row["url"], url)
        self.assertEqual(row["status"], "published")

    def test_ac1_instagram_creates_ordered_carousel_then_records_permalink(self):
        request = self.instagram_request()
        publish(self.instagram, self.journal, request, self.record)

        calls = [call.args for call in request.call_args_list]
        routes = [(method, path) for method, path, _ in calls]
        self.assertEqual(routes[0], ("GET", "/me?fields=user_id,username"))
        self.assertEqual(
            [(method, path) for method, path in routes if method == "POST"],
            [("POST", "/9000/media")] * 6 + [("POST", "/9000/media_publish")],
        )
        children = [body for method, path, body in calls if (method, path) == ("POST", "/9000/media")]
        self.assertEqual([body["image_url"] for body in children[:-1]], self.instagram["images"])
        self.assertTrue(all(body["is_carousel_item"] in (True, "true") for body in children[:-1]))
        parent = children[-1]
        ordered_ids = parent["children"].split(",") if isinstance(parent["children"], str) else parent["children"]
        self.assertEqual(ordered_ids, [str(index) for index in range(8101, 8106)])
        self.assertEqual(parent["media_type"], "CAROUSEL")
        self.assertEqual(parent["caption"], self.instagram["caption"])
        self.assertLess(routes.index(("GET", "/8100?fields=status_code")), routes.index(("POST", "/9000/media_publish")))
        self.assertEqual(routes[-1], ("GET", "/8000?fields=permalink,timestamp"))
        self.assert_record(self.instagram, IG_PERMALINK)

    def test_instagram_can_read_a_bare_account_and_rejects_an_ambiguous_envelope(self):
        unknown = Mock(return_value={"data": [
            {"user_id": "9000", "username": "art_euphoria_club"},
            {"user_id": "9001", "username": "unexpected"},
        ]})
        with self.assertRaises(PublishError):
            publish(self.instagram, self.journal, unknown, self.record)
        unknown.assert_called_once_with("GET", "/me?fields=user_id,username", None)
        self.record.assert_not_called()

        publish(self.instagram, self.journal, self.instagram_request(wrapped=False), self.record)
        self.assert_record(self.instagram, IG_PERMALINK)

    def test_ac2_x_uploads_each_image_and_replies_to_previous_post(self):
        request = self.thread_request()
        publish(self.thread, self.journal, request, self.record)

        calls = [call.args for call in request.call_args_list]
        self.assertEqual(calls[0][:2], ("GET", "/2/users/me"))
        writes = [(path, body) for method, path, body in calls if method == "POST"]
        self.assertEqual([path for path, _ in writes], ["/2/media/upload", "/2/tweets"] * 3)
        tweets = [body for path, body in writes if path == "/2/tweets"]
        self.assertEqual([body["text"] for body in tweets], [f"Detail {index}" for index in range(1, 4)])
        self.assertEqual([body["media"]["media_ids"] for body in tweets], [["201"], ["202"], ["203"]])
        target_ids = [(body.get("reply") or {}).get("in_reply_to_tweet_id") for body in tweets]
        self.assertEqual(target_ids, [None, "101", "102"])
        self.assert_record(self.thread, "https://x.com/arteuphoriaclub/status/101")

    def test_ec1_duplicate_returns_receipt_and_changed_manifest_is_rejected(self):
        request = self.instagram_request()
        first = publish(self.instagram, self.journal, request, self.record)
        before = [call for call in request.call_args_list if call.args[0] == "POST"]
        second = publish(self.instagram, self.journal, request, self.record)

        self.assertEqual(first, second)
        self.record.assert_called_once()
        changed = copy.deepcopy(self.instagram)
        changed["images"].reverse()
        with self.assertRaises(PublishError):
            publish(changed, self.journal, request, self.record)
        self.assertEqual([call for call in request.call_args_list if call.args[0] == "POST"], before)

    def test_err1_unexpected_account_refuses_all_writes(self):
        request = self.instagram_request(username="another_account")
        with self.assertRaises(PublishError):
            publish(self.instagram, self.journal, request, self.record)
        self.assertEqual([call.args[:2] for call in request.call_args_list], [("GET", "/me?fields=user_id,username")])
        self.record.assert_not_called()

    def test_err2_ambiguous_x_create_is_parked_without_record_or_duplicate(self):
        for failure in (101, 102):
            with self.subTest(failed_post=failure):
                journal = self.folder / f"ambiguous-{failure}.json"
                request = self.thread_request(fail_on_post=failure)
                with self.assertRaises((PublishError, TimeoutError)):
                    publish(self.thread, journal, request, self.record)
                before = [call for call in request.call_args_list if call.args[0] == "POST"]
                self.assertEqual(len([call for call in before if call.args[1] == "/2/tweets"]), failure - 100)
                with self.assertRaises(PublishError):
                    publish(self.thread, journal, request, self.record)
                self.assertEqual([call for call in request.call_args_list if call.args[0] == "POST"], before)
                self.record.assert_not_called()

    def test_err3_record_failure_retries_without_publishing_again(self):
        request = self.instagram_request()
        bad_record = Mock(side_effect=OSError("Media unavailable"))
        with self.assertRaises((PublishError, OSError)):
            publish(self.instagram, self.journal, request, bad_record)
        bad_record.assert_called_once()
        before = [call for call in request.call_args_list if call.args[0] == "POST"]

        publish(self.instagram, self.journal, request, self.record)

        self.assertEqual([call for call in request.call_args_list if call.args[0] == "POST"], before)
        self.assert_record(self.instagram, IG_PERMALINK)
