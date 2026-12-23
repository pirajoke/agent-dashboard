"""«Медиа → Рост → Вручную»: storage, CLI and owner routes. All data here is test data."""
import contextlib
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from unittest.mock import patch

from dashboard_builder import media_growth, media_manual
import test_media_channel_directory as media_test

NOW = datetime(2026, 12, 19, 16, tzinfo=timezone.utc)  # Saturday; the Paris week starts 2026-12-14.
PATH = "/api/media/manual"
LINK = "https://www.linkedin.com/posts/test-author_test-post-activity-7000000000000000001-AbCd"
Err = media_manual.ManualError


class MediaManualStoreTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name) / "media-growth"

    def add(self, **fields):
        fields.setdefault("network", "linkedin")
        fields.setdefault("published", "2026-12-16")
        return media_manual.add(base=self.base, now=NOW, **fields)

    def report(self, period="current"):
        return media_manual.overview(period=period, base=self.base, now=NOW, names={})

    def stored(self):
        return json.loads((self.base / media_manual.FILENAME).read_text())["posts"]

    def test_unknown_stays_null_and_zero_stays_zero(self):
        self.add(url=LINK, title="Test post", values={"views": 0, "comments": None, "reactions": ""})
        post = self.report()["posts"][0]
        self.assertEqual(post["metrics"]["views"], 0)
        self.assertIsNone(post["metrics"]["comments"])
        self.assertIsNone(post["metrics"]["reactions"])
        self.assertEqual(self.stored()[0]["measurements"][0]["values"], {"views": 0})
        linkedin = self.report()["networks"][0]
        self.assertEqual(linkedin["stats"]["views"], {"value": 0, "count": 1, "eligible": 1})
        self.assertEqual(linkedin["stats"]["comments"], {"value": None, "count": 0, "eligible": 1})

    def test_post_without_numbers_has_no_measurement(self):
        self.add(network="telegram", title="Test note without link")
        post = self.report()["posts"][0]
        self.assertIsNone(post["url"])
        self.assertIsNone(post["measured_at"])
        self.assertEqual(set(post["metrics"].values()), {None})
        self.assertEqual(self.report()["networks"][2]["stats"]["views"]["value"], None)

    def test_same_link_with_tracking_is_the_same_post_and_history_grows(self):
        first = self.add(url=LINK, title="Test post", values={"views": 10})
        later = media_manual.add(network="linkedin", url="https://linkedin.com/posts/other-slug-activity-7000000000000000001-x?utm_source=share#c",
                                 values={"views": 25, "reactions": 3}, base=self.base, now=NOW + timedelta(hours=2))
        self.assertTrue(later["reused"])
        self.assertEqual(later["post"]["id"], first["post"]["id"])
        report = self.report()
        self.assertEqual(len(report["posts"]), 1)
        self.assertEqual(report["posts"][0]["metrics"]["views"], 25)
        self.assertEqual(report["posts"][0]["measurements"], 2)
        self.assertEqual([m["values"] for m in self.stored()[0]["measurements"]], [{"views": 10}, {"views": 25, "reactions": 3}])

    def test_link_spellings(self):
        cases = [
            ("instagram", "https://www.instagram.com/p/TestCode1/?igsh=abc", "https://instagram.com/reel/TestCode1"),
            ("telegram", "https://t.me/test_channel/42?single", "https://telegram.me/Test_Channel/42/"),
            ("linkedin", "https://www.linkedin.com/feed/update/urn:li:activity:7000000000000000002/", LINK.replace("7000000000000000001", "7000000000000000002")),
        ]
        for network, one, two in cases:
            with self.subTest(network=network):
                self.assertEqual(media_manual.post_key(network, media_manual.clean_url(network, one)),
                                 media_manual.post_key(network, media_manual.clean_url(network, two)))
        self.assertEqual(media_manual.clean_url("instagram", "https://www.instagram.com/p/TestCode1/?utm_source=x"),
                         "https://www.instagram.com/p/TestCode1")

    def test_reels_and_reel_are_the_same_post(self):
        keys = {media_manual.post_key("instagram", f"https://www.instagram.com{path}/TestCode1")
                for path in ("/reel", "/reels", "/p", "/test.author/reel", "/test.author/reels")}
        self.assertEqual(keys, {"instagram:TestCode1"})

    def test_link_without_a_post_number_never_joins_posts(self):
        for network, url in (("linkedin", "https://www.linkedin.com/in/test-author"), ("telegram", "https://t.me/test_channel"),
                             ("instagram", "https://www.instagram.com/test.author"), ("instagram", "https://www.instagram.com/reels")):
            with self.subTest(url=url):
                first = self.add(network=network, url=url, title="Test one", values={"views": 1})
                second = self.add(network=network, url=url, title="Test two", values={"views": 2})
                self.assertFalse(second["reused"])
                self.assertNotEqual(first["post"]["id"], second["post"]["id"])
                self.assertEqual((second["post"]["title"], second["post"]["metrics"]["views"]), ("Test two", 2))

    def test_partial_measurement_keeps_the_other_numbers(self):
        post_id = self.add(url=LINK, title="Test post", values={"views": 1000, "reactions": 40, "comments": 6},
                           measured_at="2026-12-17T10:00:00Z")["post"]["id"]
        media_manual.measure(post_id=post_id, values={"views": 1500, "comments": 0}, base=self.base, now=NOW)
        # Typed last but measured earlier: it only fills what later measurements do not know.
        media_manual.measure(post_id=post_id, values={"views": 1200, "saves": 3}, measured_at="2026-12-18T10:00:00Z",
                             base=self.base, now=NOW)
        report = self.report()
        metrics = report["posts"][0]["metrics"]
        self.assertEqual({key: metrics[key] for key in ("views", "reactions", "comments", "saves", "reach")},
                         {"views": 1500, "reactions": 40, "comments": 0, "saves": 3, "reach": None})
        self.assertEqual(report["posts"][0]["measured_at"], "2026-12-19T16:00:00Z")
        self.assertEqual(report["networks"][0]["stats"]["reactions"]["value"], 40)

    def test_older_measurement_of_a_known_link_uses_the_date_of_that_post(self):
        self.add(url=LINK, title="Test post", published="2026-12-10")
        again = media_manual.add(network="linkedin", url=LINK, values={"views": 7}, measured_at="2026-12-15T10:00:00Z",
                                 base=self.base, now=NOW)
        self.assertTrue(again["reused"])
        self.assertEqual(again["post"]["published"], "2026-12-10")
        with self.assertRaisesRegex(Err, "invalid_measured_at"):
            media_manual.add(network="linkedin", url=LINK, values={"views": 7}, measured_at="2026-12-05T10:00:00Z",
                             base=self.base, now=NOW)

    def test_link_hosts_are_checked(self):
        for network, url in (("linkedin", "https://evil.example/posts/x"), ("linkedin", "http://www.linkedin.com/posts/x"),
                             ("instagram", "https://www.linkedin.com/posts/x"), ("telegram", "https://user@t.me/x/1"),
                             ("telegram", "https://t.me:8443/x/1"), ("telegram", "https://t.me/"),
                             ("linkedin", "javascript:alert(1)"), ("linkedin", "https://www.linkedin.com/posts/a b")):
            with self.subTest(url=url), self.assertRaisesRegex(Err, "invalid_url"):
                self.add(network=network, url=url, title="Test")
        self.assertFalse((self.base / media_manual.FILENAME).exists())

    def test_bad_input_is_refused(self):
        for fields, code in (({"network": "x", "title": "Test"}, "invalid_network"),
                             ({"title": ""}, "title_or_url_required"),
                             ({"title": "T", "values": {"views": -1}}, "invalid_number"),
                             ({"title": "T", "values": {"views": True}}, "invalid_number"),
                             ({"title": "T", "values": {"views": 1.5}}, "invalid_number"),
                             ({"title": "T", "values": {"likes": 1}}, "invalid_metrics"),
                             ({"title": "T", "published": "2027-01-05"}, "invalid_published"),
                             ({"title": "T", "published": "16.12.2026"}, "invalid_published"),
                             ({"title": "T", "source": "api"}, "invalid_source"),
                             ({"title": "T", "values": {"views": 1}, "measured_at": "2027-01-01T00:00:00Z"}, "invalid_measured_at"),
                             ({"title": "x" * 201}, "invalid_title")):
            with self.subTest(code=code), self.assertRaisesRegex(Err, code):
                self.add(**fields)

    def test_storage_is_private_atomic_and_locked(self):
        self.add(url=LINK, title="Test post", values={"views": 1})
        mode = stat.S_IMODE((self.base / media_manual.FILENAME).stat().st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(stat.S_IMODE((self.base / media_manual.LOCK_NAME).stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.base.iterdir() if p.name.startswith(media_manual.TEMP_PREFIX)], [])
        post_id = self.report()["posts"][0]["id"]
        threads = [threading.Thread(target=media_manual.measure, kwargs={
            "post_id": post_id, "values": {"views": i}, "base": self.base, "now": NOW}) for i in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.stored()[0]["measurements"]), 13)

    def test_a_damaged_record_is_reported_and_left_as_it_is(self):
        link = "https://t.me/example/12"
        post_id = self.add(network="telegram", url=link)["post"]["id"]
        path = self.base / media_manual.FILENAME
        data = json.loads(path.read_text())
        del data["posts"][0]["published"]
        path.write_text(json.dumps(data))
        before = path.read_text()
        with self.assertRaisesRegex(Err, "manual_unavailable"):
            self.add(network="telegram", url=link, values={"views": 5})
        with self.assertRaisesRegex(Err, "manual_unavailable"):
            media_manual.measure(post_id=post_id, values={"views": 5}, base=self.base, now=NOW)
        self.assertEqual(path.read_text(), before)

    def test_damaged_or_linked_storage_is_never_overwritten(self):
        self.base.mkdir()
        path = self.base / media_manual.FILENAME
        path.write_text("{broken")
        self.assertEqual(self.report()["state"], "unavailable")
        with self.assertRaisesRegex(Err, "manual_unavailable"):
            self.add(title="Test")
        self.assertEqual(path.read_text(), "{broken")
        path.unlink()
        target = self.base / "elsewhere.json"
        target.write_text('{"posts": []}')
        path.symlink_to(target)
        with self.assertRaisesRegex(Err, "manual_unavailable"):
            self.add(title="Test")
        self.assertEqual(target.read_text(), '{"posts": []}')
        path.unlink()
        path.write_bytes(b" " * (media_manual.MAX_BYTES + 1))
        self.assertEqual(self.report()["state"], "unavailable")

    def test_size_limits(self):
        post = self.add(title="Test", values={"views": 1})["post"]
        with patch.object(media_manual, "MAX_MEASUREMENTS", 2):
            media_manual.measure(post_id=post["id"], values={"views": 2}, base=self.base, now=NOW)
            with self.assertRaisesRegex(Err, "too_many_measurements"):
                media_manual.measure(post_id=post["id"], values={"views": 3}, base=self.base, now=NOW)
        with patch.object(media_manual, "MAX_POSTS", 1), self.assertRaisesRegex(Err, "too_many_posts"):
            self.add(title="Test two")
        size = (self.base / media_manual.FILENAME).stat().st_size
        with patch.object(media_manual, "MAX_BYTES", size + 120), self.assertRaisesRegex(Err, "manual_too_large"):
            self.add(title="Test three " + "y" * 150)
        self.assertEqual(len(self.stored()), 1)
        with self.assertRaisesRegex(Err, "numbers_required"):
            media_manual.measure(post_id=post["id"], values={"views": None}, base=self.base, now=NOW)

    def test_edit_and_remove_keep_history(self):
        one = self.add(url=LINK, title="Test post", values={"views": 5})["post"]
        two = self.add(network="instagram", url="https://www.instagram.com/p/TestCode2/", title="Test two")["post"]
        with self.assertRaisesRegex(Err, "duplicate_post"):
            media_manual.edit(post_id=two["id"], changes={"network": "linkedin", "url": LINK}, base=self.base, now=NOW)
        edited = media_manual.edit(post_id=one["id"], changes={"title": "Test fixed", "published": "2026-12-15"},
                                   base=self.base, now=NOW)["post"]
        self.assertEqual((edited["title"], edited["published"], edited["metrics"]["views"]), ("Test fixed", "2026-12-15", 5))
        media_manual.remove(post_id=one["id"], base=self.base, now=NOW)
        self.assertEqual([p["id"] for p in self.report()["posts"]], [two["id"]])
        stored = {p["id"]: p for p in self.stored()}
        self.assertEqual(stored[one["id"]]["removed_at"], "2026-12-19T16:00:00Z")
        self.assertEqual(len(stored[one["id"]]["measurements"]), 1)
        with self.assertRaisesRegex(Err, "post_not_found"):
            media_manual.measure(post_id=one["id"], values={"views": 1}, base=self.base, now=NOW)
        again = self.add(url=LINK + "?utm_medium=test", title="Test again")
        self.assertFalse(again["reused"])

    def test_period_and_network_totals(self):
        self.add(url=LINK, values={"views": 100, "reactions": 7}, published="2026-12-14")
        self.add(network="linkedin", title="Test other", values={"views": 50}, published="2026-12-18")
        self.add(network="instagram", url="https://www.instagram.com/p/TestOld/", values={"views": 9}, published="2026-12-13")
        current = self.report()
        linkedin, instagram, telegram = current["networks"]
        self.assertEqual((linkedin["posts"], linkedin["stats"]["views"]["value"]), (2, 150))
        self.assertEqual(linkedin["stats"]["reactions"], {"value": 7, "count": 1, "eligible": 2})
        self.assertEqual((instagram["posts"], instagram["stats"]["views"]["value"]), (0, None))
        self.assertEqual(telegram["posts"], 0)
        self.assertEqual([p["published"] for p in current["posts"]], ["2026-12-18", "2026-12-14"])
        self.assertEqual([p["network"] for p in self.report("previous")["posts"]], ["instagram"])
        self.assertEqual(len(self.report("four")["posts"]), 3)
        self.assertEqual(self.report("bogus")["period"], "current")

    def test_names_come_from_the_owner_directory(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(Path(folder) / "factory.db")}):
            (Path(folder) / "channel-directory.json").write_text(json.dumps({"channels": media_test.CHANNELS}))
            report = media_manual.overview(base=self.base, now=NOW)
        self.assertEqual(report["networks"][0]["name"], "LinkedIn")
        self.assertEqual(report["networks"][0]["url"], "https://www.linkedin.com/in/example/")
        self.assertIsNone(report["networks"][1]["name"])
        self.assertEqual(report["state"], "empty")

    def test_autoposting_report_does_not_change(self):
        log = self.base / "metrics.jsonl"
        self.base.mkdir()
        sent = NOW - timedelta(days=1)
        log.write_text(json.dumps({"buffer_post_id": "test", "brand": "art-euphoria", "network": "instagram",
                                   "sentAt": sent.isoformat(), "captured_at": (sent + timedelta(hours=20)).isoformat(),
                                   "metrics": {"views": 3}}) + "\n")
        before = media_growth.overview(now=NOW, metrics_path=log, db_path=self.base / "none.db")
        self.add(network="instagram", url="https://www.instagram.com/p/TestCode3/", values={"views": 999, "reach": 999})
        after = media_growth.overview(now=NOW, metrics_path=log, db_path=self.base / "none.db")
        self.assertEqual(before, after)
        self.assertEqual(after["groups"][0]["totals"]["views"]["value"], 3)

    def test_cli_add_and_list(self):
        out = io.StringIO()
        with patch.dict(os.environ, {"MEDIA_MANUAL_DIR": str(self.base)}), contextlib.redirect_stdout(out):
            code = media_manual.main(["add", "--network", "telegram", "--title", "Test CLI post", "--published", "2026-12-17",
                                      "--views", "40", "--comments", "0"])
        self.assertEqual(code, 0)
        created = json.loads(out.getvalue())["post"]
        self.assertEqual((created["metrics"]["views"], created["metrics"]["comments"], created["metrics"]["reactions"]), (40, 0, None))
        self.assertEqual(created["source"], "screenshot")
        out = io.StringIO()
        with patch.dict(os.environ, {"MEDIA_MANUAL_DIR": str(self.base)}), contextlib.redirect_stdout(out):
            media_manual.main(["list"])
        self.assertEqual(json.loads(out.getvalue())["total"], 1)
        err = io.StringIO()
        with patch.dict(os.environ, {"MEDIA_MANUAL_DIR": str(self.base)}), contextlib.redirect_stderr(err):
            self.assertEqual(media_manual.main(["add", "--network", "telegram", "--url", "https://example.test/1"]), 2)
        self.assertIn("invalid_url", err.getvalue())


class MediaManualRouteTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        environment = patch.dict(os.environ, {"MEDIA_MANUAL_DIR": str(self.home / "media-growth"),
                                              "CONTENT_FACTORY_DB": str(self.home / "factory" / "factory.db")})
        environment.start()
        self.addCleanup(environment.stop)
        self.request = media_test.MediaChannelDirectoryTest.request.__get__(self)

    def post(self, body, **options):
        return self.request("POST", PATH, body=body, **options)

    def test_non_owner_can_neither_read_nor_write(self):
        self.assertEqual(self.post({"action": "add", "network": "telegram", "title": "Test"})["status"], 200)
        with patch.object(media_manual, "overview") as overview, patch.object(media_manual, "apply") as apply:
            self.assertEqual(self.request(path=PATH, owner=False)["status"], 401)
            self.assertEqual(self.post({"action": "add", "network": "telegram", "title": "Test"}, owner=False)["status"], 401)
            overview.assert_not_called()
            apply.assert_not_called()
        self.assertEqual(self.post({"action": "add", "network": "telegram", "title": "Test"},
                                   origin="https://evil.example")["status"], 403)
        self.assertEqual(len(media_manual.overview(period="all", names={})["posts"]), 1)

    def test_owner_round_trip(self):
        added = self.post({"action": "add", "network": "linkedin", "url": LINK, "title": "Test post",
                           "published": "2026-12-16", "values": {"views": 12, "comments": None}}, origin="http://localhost:7777")
        self.assertEqual(added["status"], 200, added)
        post_id = added["json"]["post"]["id"]
        self.assertEqual(self.post({"action": "measure", "id": post_id, "values": {"views": 30}})["status"], 200)
        self.assertEqual(self.post({"action": "measure", "id": post_id, "values": {}})["json"], {"error": "numbers_required"})
        self.assertEqual(self.post({"action": "remove", "id": "mp-000000000000"})["status"], 404)
        self.assertEqual(self.post({"action": "drop", "id": post_id})["status"], 400)
        self.assertEqual(self.post({"action": "add", "network": "linkedin", "title": "T", "extra": 1})["status"], 400)
        report = self.request(path=PATH + "?period=all")
        self.assertEqual(report["status"], 200)
        self.assertEqual(report["json"]["posts"][0]["metrics"]["views"], 30)
        self.assertIsNone(report["json"]["posts"][0]["metrics"]["comments"])
        self.assertEqual(self.post({"action": "remove", "id": post_id})["status"], 200)
        self.assertEqual(self.request(path=PATH + "?period=all")["json"]["posts"], [])

    def test_body_limit(self):
        response = self.post({"action": "add", "network": "telegram", "title": "x" * (media_manual.BODY_LIMIT + 10)})
        self.assertEqual(response["status"], 400)
        self.assertFalse((self.home / "media-growth" / media_manual.FILENAME).exists())


if __name__ == "__main__":
    unittest.main()
