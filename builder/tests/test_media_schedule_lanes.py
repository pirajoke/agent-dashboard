"""Two projects share the queue, the worker and the page, but never an account."""

import base64
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib

from dashboard_builder import media_buffer, media_factory, media_schedule, media_schedule_runtime
import media_schedule_worker
import test_media_channel_directory as media_test


ROOT = "/api/media/factory/schedule"
KEY = "shared-key-of-the-news-bot"
ACCOUNTS = {"instagram": "art_euphoria_club", "x": "arteuphoriaclub",
            "instagram-ai": "ai_singularitinst", "x-ai": "ai_singularitx"}


def picture(shade=10):
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    pixels = (b"\0" + bytes((shade, 20, 30)) * 64) * 80
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 80, 8, 2, 0, 0, 0))
                            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")).decode()


def body(lane, key="ai-first-post", caption="A model wrote this test."):
    return {"idempotency_key": key, "title": "One idea", "caption": caption,
            "images": [picture(1)] if lane.startswith("x") else [picture(1), picture(2)]}


class MediaScheduleLanesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        for change in (patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.home / "factory.db")}),
                       patch.object(Path, "home", return_value=self.home)):
            change.start()
            self.addCleanup(change.stop)
        (self.home / ".agent-bridge").mkdir(mode=0o700)
        self.request = media_test.MediaChannelDirectoryTest.request.__get__(self)
        for lane, account in ACCOUNTS.items():
            self.private(media_schedule_runtime.LANES[lane].config, json.dumps({
                "account": account, "timezone": "Europe/Paris",
                "week": {day: [{"time": at, "source": "buffer"} for at in ("09:30", "14:30", "19:30")]
                         for day in media_schedule.DAYS}}))

    def private(self, name, text):
        path = self.home / name
        path.parent.mkdir(exist_ok=True)
        path.touch(mode=0o600)
        path.write_text(text)
        return path

    def path(self, lane):
        return ROOT if lane == "instagram" else f"{ROOT}/{lane}"

    def test_every_lane_has_its_own_queue_even_for_the_same_text(self):
        rows = {}
        for lane in ACCOUNTS:
            got = self.request("POST", self.path(lane), body=body(lane))
            self.assertEqual(got["status"], 200, got)
            self.assertNotIn("reused", got["json"])
            rows[lane] = got["json"]["id"]
        self.assertEqual(len(set(rows.values())), 4)
        for lane, account in ACCOUNTS.items():
            view = self.request(path=self.path(lane))["json"]
            self.assertEqual((view["account"], [(row["id"], row["status"]) for row in view["queue"]]),
                             (account, [(rows[lane], "queued")]))
        # Another lane cannot stop, return or show this post.
        self.assertEqual(self.request("POST", self.path("x"), body={"cancel_id": rows["x-ai"]})["status"], 404)
        self.assertEqual(self.request(path=f"{ROOT}/image?platform=x&id={rows['x-ai']}&n=1")["status"], 404)
        self.assertEqual(self.request(path=f"{ROOT}/image?platform=x-ai&id={rows['x-ai']}&n=1")["status"], 200)
        # Within one lane the same text is still one post.
        again = self.request("POST", self.path("x-ai"), body=body("x-ai", key="ai-second-key"))["json"]
        self.assertEqual((again["id"], again["reused"]), (rows["x-ai"], True))

    def test_lanes_are_owner_only_and_unknown_ones_do_not_exist(self):
        for lane in ("x-ai", "instagram-ai"):
            self.assertEqual(self.request(path=self.path(lane), owner=False)["status"], 401)
            self.assertEqual(self.request("POST", self.path(lane), owner=False, body={})["status"], 401)
            self.assertEqual(self.request("POST", self.path(lane), body={}, origin="https://elsewhere.test")["status"], 403)
        self.assertEqual(self.request(path=f"{ROOT}/image?platform=telegram&id=1&n=1")["status"], 404)

    def test_a_lane_never_accepts_another_account(self):
        for lane in ("x", "x-ai", "instagram-ai"):
            path = self.home / media_schedule_runtime.LANES[lane].config
            path.write_text(path.read_text().replace(ACCOUNTS[lane], "somebody_else"))
            with self.assertRaisesRegex(ValueError, "unexpected_schedule_account"):
                media_schedule_runtime.config(lane)
        # Art Euphoria may rename its Instagram, but not into the account of the other project.
        path = self.home / media_schedule_runtime.LANES["instagram"].config
        path.write_text(path.read_text().replace(ACCOUNTS["instagram"], media_schedule.AI_INSTAGRAM_ACCOUNT))
        with self.assertRaisesRegex(ValueError, "unexpected_schedule_account"):
            media_schedule_runtime.config("instagram")

    def test_the_first_project_does_not_take_over_the_posts_of_the_second(self):
        for later, earlier in (("instagram", "instagram-ai"), ("x", "x-ai")):
            first = self.request("POST", self.path(earlier), body=body(earlier))["json"]
            second = self.request("POST", self.path(later), body=body(later))["json"]
            self.assertNotIn("reused", second)
            self.assertNotEqual(first["id"], second["id"])

    def test_the_owner_sets_how_many_posts_a_day_are_prepared(self):
        numbers = {lane: self.request(path=self.path(lane))["json"] for lane in ACCOUNTS}
        self.assertEqual({lane: (view["per_day"], view["max_per_day"]) for lane, view in numbers.items()},
                         {"instagram": (1, 3), "x": (1, 3), "instagram-ai": (1, 3), "x-ai": (1, 3)})
        self.assertEqual(self.request("POST", self.path("x-ai"), body={"per_day": 2})["json"],
                         {"per_day": 2, "max_per_day": 3})
        self.assertEqual(self.request("POST", self.path("instagram"), body={"per_day": 0})["status"], 200)
        for wrong in (4, -1, "2", True, None, 1.5):
            self.assertEqual(self.request("POST", self.path("x-ai"), body={"per_day": wrong})["status"], 400, wrong)
        self.assertEqual([self.request(path=self.path(lane))["json"]["per_day"] for lane in ACCOUNTS], [0, 1, 1, 2])
        self.assertEqual(self.request("POST", self.path("x-ai"), owner=False, body={"per_day": 1})["status"], 401)

    def test_the_shared_key_is_read_where_it_lives_and_nowhere_else(self):
        env = self.private("bot/.env", f'OTHER=1\nBUFFER_API_KEY=replaced\nBUFFER_API_KEY="{KEY}"\n')
        settings = {"organization_id": "org-ai-singularity", "channels": {"instagram": "channel-ig-ai", "x": "channel-x-ai"}}
        path = self.private(".agent-bridge/ai-buffer.json",
                            json.dumps({**settings, "key_from": {"file": "bot/.env", "name": "BUFFER_API_KEY"}}))
        for lane in ("instagram-ai", "x-ai"):
            self.assertEqual(media_schedule_runtime.buffer_settings(lane), {**settings, "api_key": KEY})
        self.assertIsNone(media_schedule_runtime.buffer_settings("x"))
        env.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "unsafe_schedule_file"):
            media_schedule_runtime.buffer_settings("x-ai")
        env.chmod(0o600)
        for wrong in ({"file": "../elsewhere", "name": "BUFFER_API_KEY"}, {"file": "bot/.env", "name": "MISSING"},
                      {"file": "bot/.env"}, "bot/.env"):
            path.write_text(json.dumps({**settings, "key_from": wrong}))
            with self.assertRaises((ValueError, OSError)):
                media_schedule_runtime.buffer_settings("x-ai")

    def test_worker_sends_through_the_lane_and_never_with_the_art_tokens(self):
        schedule = media_schedule_runtime.config("x-ai")
        with patch.dict(os.environ, {"MEDIA_ART_X_ACCESS_TOKEN": "art-only"}), \
                patch.object(media_schedule_worker, "api_request") as direct:
            self.assertEqual(media_schedule_worker._process_schedule("x-ai", schedule), 0)
        direct.assert_not_called()
        self.assertFalse(media_schedule_runtime.overview("x-ai")["provider_configured"])

        self.private("bot/.env", f"BUFFER_API_KEY={KEY}\n")
        self.private(".agent-bridge/ai-buffer.json", json.dumps({
            "organization_id": "org-ai-singularity", "channels": {"instagram": "channel-ig-ai", "x": "channel-x-ai"},
            "key_from": {"file": "bot/.env", "name": "BUFFER_API_KEY"}}))
        for lane, platform, link in (("x-ai", "x", "https://x.com/ai_singularitx/status/77"),
                                     ("instagram-ai", media_factory.AI_INSTAGRAM_PLATFORM, "https://www.instagram.com/p/AbC/")):
            schedule = media_schedule_runtime.config(lane)
            row = media_schedule.enqueue(schedule, body(lane))
            media_schedule.publish_now(schedule, row["id"])
            sent = []

            def publish(manifest, journal, settings, client, record, *, guard, delivery_retry, compacted, check_only):
                self.assertEqual(delivery_retry, "eligible")
                self.assertFalse(compacted)
                self.assertFalse(check_only)
                guard()
                sent.append((manifest["account"], settings["channels"][manifest["platform"]]))
                saved = record({"external_id": "77", "url": link, "title": manifest["title"], "status": "published",
                                "platform": manifest["platform"], "published_at": "2026-12-14T12:00:00+00:00",
                                "format": "пост", "source_kind": "buffer", "excerpt": "text"})
                return {"status": "published", "publication_id": saved["id"], "url": link, "external_id": "77",
                        "platform": manifest["platform"], "id": manifest["id"]}

            with patch.object(media_schedule_worker, "_load_blocked_topic", return_value=lambda *_: None), \
                    patch.object(media_schedule_worker, "release_has_worker", return_value=True), \
                    patch.object(media_buffer, "publish", side_effect=publish):
                self.assertEqual(media_schedule_worker._process_schedule(lane, schedule), 0)
            self.assertEqual(sent, [(ACCOUNTS[lane], f"channel-{'x' if lane == 'x-ai' else 'ig'}-ai")])
            self.assertEqual([(item["status"], item["url"]) for item in media_schedule.overview(schedule)["queue"]],
                             [("published", link)])
            conn = media_factory.open_db(None)
            self.addCleanup(conn.close)
            self.assertEqual(conn.execute("""SELECT COUNT(*) FROM publications JOIN platforms
                ON platforms.id = platform_id WHERE slug = ?""", (platform,)).fetchone()[0], 1)

    @unittest.skipUnless(shutil.which("git"), "git is needed to look into a release")
    def test_worker_knows_this_release_and_waits_with_lanes_older_ones_do_not_have(self):
        repo = self.home / "repo"
        server, runtime = "builder/dashboard-server-m4.py", "builder/dashboard_builder/media_schedule_runtime.py"

        def git(*command):
            return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *command],
                                  check=True, capture_output=True, text=True).stdout.strip()

        def release(files):
            for name, text in files.items():
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(text)
            git("add", "-A")
            git("commit", "-qm", "release")
            (self.home / "state.json").write_text(json.dumps({"deployed_sha": git("rev-parse", "HEAD")}))
            return {lane: media_schedule_worker.release_has_worker(self.home, repo, platform=lane) for lane in ACCOUNTS}

        repo.mkdir()
        git("init", "-q")
        worker = {"builder/media_schedule_worker.py": ""}
        self.assertEqual(release({**worker, server: "", runtime: ""}),
                         {"instagram": True, "x": False, "instagram-ai": False, "x-ai": False})
        self.assertEqual(release({server: 'if parsed.path == "/api/media/factory/schedule/x":'}),
                         {"instagram": True, "x": True, "instagram-ai": False, "x-ai": False})
        here = Path(media_schedule_worker.__file__).parent
        self.assertEqual(release({server: (here / "dashboard-server-m4.py").read_text(),
                                  runtime: Path(media_schedule_runtime.__file__).read_text()}), dict.fromkeys(ACCOUNTS, True))

    def test_both_links_of_one_instagram_post_are_one_post_in_every_project(self):
        for platform in ("instagram", media_factory.AI_INSTAGRAM_PLATFORM):
            keys = {media_factory._social_post_key(platform, f"https://www.instagram.com/{path}")
                    for path in ("p/AbC/", "ai_singularitinst/p/AbC/")}
            self.assertEqual(keys, {"AbC"}, platform)


if __name__ == "__main__":
    unittest.main()
