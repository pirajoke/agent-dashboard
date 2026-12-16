import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import media_schedule_worker
import test_media_channel_directory as media_test
from dashboard_builder import media_day_report


PATH = "/api/media/factory/schedule"


class MediaScheduleRouteTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        env = patch.dict(os.environ, {"CONTENT_FACTORY_DB": str(self.home / "factory.db")})
        env.start()
        self.addCleanup(env.stop)
        self.request = media_test.MediaChannelDirectoryTest.request.__get__(self)

    def test_schedule_is_owner_only_and_guards_write_origin(self):
        self.assertEqual(self.request(path=PATH, owner=False)["status"], 401)
        self.assertEqual(self.request("POST", PATH, owner=False, body={})["status"], 401)
        self.assertEqual(self.request("POST", PATH, body={}, origin="https://elsewhere.test")["status"], 403)

    def test_daily_report_reads_only_for_owner(self):
        path = "/api/media/day-report"
        with patch.object(media_day_report, "overview", return_value={"date": "2026-12-17"}) as overview:
            self.assertEqual(self.request(path=path, owner=False)["status"], 401)
            self.assertEqual(self.request(path=path + "?period=invalid")["status"], 400)
            overview.assert_not_called()
            self.assertEqual(self.request(path=path + "?period=yesterday")["json"], {"date": "2026-12-17"})
            overview.assert_called_once_with("yesterday")

    def test_owner_can_read_unconfigured_and_queue_one_edition(self):
        self.assertEqual(self.request(path=PATH)["json"]["state"], "unconfigured")
        config = {
            "account": "art_history_test", "timezone": "Europe/Paris",
            "week": {d: [{"time": t, "source": "buffer"} for t in ("09:00", "13:00", "18:00")]
                     for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")},
        }
        path = self.home / "posting-schedule.json"
        path.write_text(json.dumps(config))
        path.chmod(0o600)
        body = {"idempotency_key": "art-history-submit", "title": "Composition", "caption": "A closer look",
                "images": ["https://example.com/one.jpg", "https://example.com/two.jpg"]}
        result = self.request("POST", PATH, body=body)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["json"]["status"], "queued")
        view = self.request(path=PATH)["json"]
        self.assertEqual(view["queue"][0]["id"], result["json"]["id"])
        self.assertFalse(view["provider_configured"])
        self.assertNotIn("example.com", json.dumps(view))

    def test_worker_stops_during_deploy_and_when_rolled_back(self):
        state = self.home / "state.json"
        self.assertFalse(media_schedule_worker.release_has_worker(self.home, self.home))
        state.write_text(json.dumps({"deployed_sha": "1" * 40}))
        with patch.object(media_schedule_worker.subprocess, "run") as git:
            git.return_value.returncode = 0
            self.assertTrue(media_schedule_worker.release_has_worker(self.home, self.home))
            self.assertIn(":builder/media_schedule_worker.py", git.call_args.args[0][-1])
            git.return_value.returncode = 1
            self.assertFalse(media_schedule_worker.release_has_worker(self.home, self.home))
            git.reset_mock()
            (self.home / "lock").mkdir()
            self.assertFalse(media_schedule_worker.release_has_worker(self.home, self.home))
            git.assert_not_called()
