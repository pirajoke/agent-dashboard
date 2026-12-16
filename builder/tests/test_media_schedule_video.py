"""Video drafts use the existing owner queue and one Buffer publication attempt."""

import base64
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from dashboard_builder import media_buffer, media_direct_publish, media_schedule, media_schedule_runtime, media_video
import media_schedule_worker
from test_media_buffer import FakeBuffer, NOW, SETTINGS
import test_media_channel_directory as media_test
from test_media_schedule import config_input


MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isommp42"
JPEG = b"\xff\xd8\xff\xe0cover\xff\xd9"
ACCOUNTS = {"instagram": "example_studio", "x": "example_studio"}
PATH = "/api/media/factory/schedule/x"


def b64(data):
    return base64.b64encode(data).decode("ascii")


def probe_data(**stream_fields):
    return {
        "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "15.000"},
        "streams": [{
            "codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920,
            "avg_frame_rate": "30000/1001", **stream_fields,
        }],
    }


class VideoScheduleTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.db = self.home / "factory.db"
        environment = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.db)})
        environment.start()
        self.addCleanup(environment.stop)
        self.request = media_test.MediaChannelDirectoryTest.request.__get__(self)

    def config(self, platform):
        return media_schedule.validate_config({**config_input(), "account": ACCOUNTS[platform]}, platform=platform)

    def body(self, **fields):
        return {"idempotency_key": "video-draft-example", "title": "A study in blue", "caption": "Two shapes in motion.",
                "video": b64(MP4), "cover": b64(JPEG), "thumbnailOffset": 1200, **fields}

    def enqueue(self, platform, body=None):
        with patch.object(media_video, "_probe", return_value=probe_data()):
            return media_schedule.enqueue(self.config(platform), body or self.body(), db_path=self.db, now=NOW)

    def test_video_cover_and_idempotency_survive_an_owner_text_edit(self):
        platform = "instagram"
        row = self.enqueue(platform)
        self.assertEqual(self.enqueue(platform)["id"], row["id"])
        self.assertEqual((row["format"], row["image_count"], row["has_cover"]), ("video", 0, True))
        with self.assertRaisesRegex(media_schedule.ScheduleError, "idempotency_conflict"):
            self.enqueue(platform, self.body(thumbnailOffset=1300))
        with patch.object(media_video, "_probe") as probe:
            row = media_schedule.edit(self.config(platform), row["id"], "New title", "A different caption.",
                                      db_path=self.db, now=NOW)
        probe.assert_not_called()
        self.assertEqual(row["text"], "A different caption.")
        self.assertEqual(media_schedule.image(self.config(platform), row["id"], "0", db_path=self.db),
                         (JPEG, "image/jpeg"))
        self.assertIsNone(media_schedule.image(self.config(platform), row["id"], "1", db_path=self.db))
        public = json.dumps(media_schedule.overview(self.config(platform), db_path=self.db, now=NOW))
        self.assertNotIn(b64(MP4), public)
        self.assertNotIn(b64(JPEG), public)

    def test_rejects_bad_video_before_reserving_a_slot(self):
        cases = (
            (self.body(), probe_data(codec_name="hevc"), "invalid_video_codec"),
            (self.body(), probe_data(duration="60.001"), "invalid_video_duration"),
            (self.body(), probe_data(duration="2.999"), "invalid_video_duration"),
            (self.body(), probe_data(width=1280, height=720), "invalid_video_aspect"),
            (self.body(), probe_data(avg_frame_rate="61/1"), "invalid_video_fps"),
            (self.body(), probe_data(avg_frame_rate="22/1"), "invalid_video_fps"),
            (self.body(thumbnailOffset=15_000), probe_data(), "invalid_thumbnail_offset"),
            (self.body(video=b64(MP4.replace(b"isom", b"qt  ", 1))), probe_data(), "invalid_video_container"),
            (self.body(cover=b64(MP4)), probe_data(), "invalid_video_cover"),
            (self.body(images=[b64(JPEG)]), probe_data(), "invalid_draft"),
        )
        for body, info, reason in cases:
            with self.subTest(reason=reason), patch.object(media_video, "_probe", return_value=info):
                with self.assertRaisesRegex(media_schedule.ScheduleError, f"^{reason}$"):
                    media_schedule.enqueue(self.config("instagram"), body, db_path=self.db, now=NOW)
        with patch.object(media_video, "MAX_BYTES", len(MP4) - 1), patch.object(media_video, "_probe") as probe:
            with self.assertRaisesRegex(media_schedule.ScheduleError, "^video_too_large$"):
                media_schedule.enqueue(self.config("instagram"), self.body(), db_path=self.db, now=NOW)
            probe.assert_not_called()
        self.assertEqual(media_schedule.overview(self.config("instagram"), db_path=self.db, now=NOW)["queue"], [])

    def test_requires_ffprobe_and_accepts_a_wide_x_video(self):
        with patch.object(media_video.shutil, "which", return_value=None):
            with self.assertRaisesRegex(media_schedule.ScheduleError, "video_probe_unavailable") as error:
                media_schedule.enqueue(self.config("x"), self.body(), db_path=self.db, now=NOW)
            self.assertEqual(error.exception.status, 503)
        with patch.object(media_video, "_probe", return_value=probe_data(width=1280, height=720)):
            self.assertEqual(media_schedule.enqueue(self.config("x"), self.body(), db_path=self.db, now=NOW)["format"],
                             "video")

    def test_larger_owner_body_applies_only_to_a_video_draft(self):
        with patch.object(media_schedule_runtime, "config", return_value=self.config("x")):
            cover = self.body()["cover"]
            clip = b64(MP4 + b"\0" * (5 * 1024 * 1024))
            with patch.object(media_video, "_probe", return_value=probe_data()) as probe:
                self.assertEqual(self.request("POST", PATH, owner=False, body=self.body(video=clip))["status"], 401)
                self.assertEqual(self.request("POST", PATH, body=self.body(video=clip),
                                              origin="https://elsewhere.test")["status"], 403)
                probe.assert_not_called()
                video = self.request("POST", PATH, body=self.body(video=clip))
                self.assertEqual((video["status"], video["json"]["format"]), (200, "video"))
                probe.assert_called_once()
            images = {key: value for key, value in self.body().items() if key not in media_video.FIELDS}
            response = self.request("POST", PATH, body={**images, "images": [cover, clip]})
            self.assertEqual((response["status"], response["json"]["error"]), (400, "invalid_request"))

    def buffer(self, platform):
        buffer = FakeBuffer(platform)
        buffer.channel["name"] = ACCOUNTS[platform]
        buffer.link = ("https://instagram.com/example_studio/reel/VideoExample/?source=example"
                       if platform == "instagram" else "https://x.com/example_studio/status/12345")
        return buffer

    def tick(self, platform, row, buffer, *, after=timedelta(), record=None):
        journal = self.home / "journal" / f"{row['id']}.json"
        record = record or Mock(return_value={"id": 7})

        def publish(manifest):
            self.assertNotIn("cover", manifest)
            return media_buffer.publish(manifest, journal, SETTINGS, buffer, record, sleep=lambda _: None)

        return media_schedule.dispatch_due(self.config(platform), publish, db_path=self.db,
                                           now=datetime.fromisoformat(row["due_at"]) + after,
                                           provider_configured=True, resumable=True)

    def test_buffer_reel_and_x_post_use_one_mp4_and_write_receipts(self):
        for platform in ("instagram", "x"):
            with self.subTest(platform=platform):
                row, buffer = self.enqueue(platform), self.buffer(platform)
                record = Mock(return_value={"id": 7})
                published, = self.tick(platform, row, buffer, record=record)
                self.assertEqual(buffer.uploads, [("video.mp4", MP4, SETTINGS["organization_id"])])
                asset = {"id": "asset00000001"}
                expected = {"text": self.body()["caption"], "channelId": SETTINGS["channels"][platform],
                            "schedulingType": "automatic", "mode": "shareNow", "assets": [{"video": asset}]}
                if platform == "instagram":
                    asset["metadata"] = {"thumbnailOffset": 1200}
                    expected["metadata"] = {"instagram": {"type": "reel", "shouldShareToFeed": True}}
                    url = "https://www.instagram.com/reel/VideoExample/"
                else:
                    url = buffer.link
                self.assertEqual(buffer.created, [expected])
                self.assertEqual((published["status"], published["url"], published["format"]), ("published", url, "video"))
                self.assertEqual(record.call_args.args[0]["format"], "video")
                state = json.loads((self.home / "journal" / f"{row['id']}.json").read_text())
                self.assertEqual((state["format"], state["receipt"]["url"]), ("video", url))
                self.assertFalse(published["has_draft"])
                self.assertEqual(media_schedule.image(self.config(platform), row["id"], "0", db_path=self.db),
                                 (JPEG, "image/jpeg"))

    def test_lost_create_reply_reconciles_using_the_same_video_asset(self):
        row, buffer = self.enqueue("instagram"), self.buffer("instagram")
        buffer.create_error = "provider_response_unavailable"
        waiting, = self.tick("instagram", row, buffer)
        self.assertEqual((waiting["status"], waiting["reason"]), ("sending", "awaiting_confirmation"))
        buffer.recent = [{
            "id": "bufferpost000001", "text": self.body()["caption"],
            "channelId": SETTINGS["channels"]["instagram"], "assets": [{"id": "asset00000001"}],
        }]
        published, = self.tick("instagram", row, buffer, after=timedelta(minutes=5))
        self.assertEqual(published["status"], "published")
        self.assertEqual((len(buffer.created), len(buffer.uploads), len(buffer.lookups)), (1, 1, 1))

    def test_without_buffer_the_worker_never_calls_the_direct_x_api_for_video(self):
        row = self.enqueue("x")
        due = datetime.fromisoformat(row["due_at"])
        dispatch = media_schedule.dispatch_due
        token = media_schedule_worker.ART_X_TOKEN_NAME
        with patch.dict(os.environ, {token: "test-placeholder"}), \
                patch.object(media_schedule_runtime, "buffer_settings", return_value=None), \
                patch.object(media_schedule_worker, "_load_blocked_topic", return_value=lambda *_: False), \
                patch.object(media_schedule_worker, "api_request") as direct, \
                patch.object(media_schedule, "dispatch_due", side_effect=lambda *args, **kw: dispatch(*args, now=due, **kw)):
            self.assertEqual(media_schedule_worker._process_schedule("x", self.config("x")), 0)
        direct.assert_not_called()
        waiting, = media_schedule.overview(self.config("x"), db_path=self.db, now=due)["queue"]
        self.assertEqual((waiting["status"], waiting["reason"]), ("queued", "waiting_provider"))
        self.assertGreater(datetime.fromisoformat(waiting["due_at"]), due)

        with self.assertRaisesRegex(media_direct_publish.PublishError, "video_requires_buffer"):
            media_direct_publish.publish(
                {"id": row["id"], "platform": "x", "account": ACCOUNTS["x"], "text": "Test", **self.body()},
                self.home / "unused.json", direct, Mock())
        direct.assert_not_called()
