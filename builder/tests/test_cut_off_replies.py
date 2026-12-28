"""A reply cut off midway (http.client.IncompleteRead) is not an OSError; each reader must still degrade quietly."""
from __future__ import annotations

from datetime import datetime, timezone
import http.client
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main_manager_status_publisher as publisher  # noqa: E402
import verify_release  # noqa: E402
from dashboard_builder import jarvis_voice, linear, media_linkedin, work_board, work_tools  # noqa: E402

BUILDER = Path(__file__).resolve().parents[1]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, BUILDER / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CutOffReply:
    status = 200
    headers = {"Content-Type": "image/png"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, *args):
        raise http.client.IncompleteRead(b"{", 10)


class CutOffRepliesTest(unittest.TestCase):
    def setUp(self):
        for patcher in (
            patch("urllib.request.urlopen", lambda *args, **kwargs: CutOffReply()),
            patch.dict(os.environ, {"LINEAR_API_KEY": "t", "GITHUB_TOKEN": "t"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_work_board_says_github_cannot_be_asked(self):
        with patch.dict(work_board._live_open, {"login": None, "at": 0.0, "open": None}):
            self.assertIsNone(work_board.live_pr_check("pirajoke", ["pirajoke/hq#1"]))

    def test_work_board_marks_a_pr_unknown_when_its_lookup_is_cut_off(self):
        def reply(path, params=None):
            if path == "/search/issues":
                return {"items": []}
            raise http.client.IncompleteRead(b"{", 10)

        with patch.dict(work_board._live_open, {"login": None, "at": 0.0, "open": None}), \
                patch.dict(work_board._live_closed, clear=True), patch.object(work_board, "_github_get", reply):
            closed = work_board.live_pr_check("pirajoke", ["pirajoke/hq#1"])
        self.assertTrue(closed["pirajoke/hq#1"]["unknown"])

    def test_linear_returns_no_data(self):
        self.assertEqual(linear._linear_gql("query { x }"), {})

    def test_work_tools_card_is_unavailable(self):
        self.assertEqual(work_tools._safe(work_tools.fetch_github), {"state": "unavailable", "items": []})

    def test_publisher_reports_a_failed_post(self):
        with self.assertRaisesRegex(publisher.PublisherError, "bridge_post_failed"):
            publisher.post_snapshot({}, bridge_url="http://127.0.0.1:8899", token="t")

    def test_voice_backend_is_unavailable(self):
        with patch.object(jarvis_voice, "_token", return_value="t"):
            with self.assertRaises(jarvis_voice.Unavailable):
                jarvis_voice._http("GET", "/x", None)

    def test_release_check_sees_no_answer(self):
        code, _ = verify_release.fetch("https://example.test")
        self.assertEqual(code, 0)


class CutOffDashboardTest(unittest.TestCase):
    """The LinkedIn tab, the bridge behind manager decisions and the digests (bead 0h5.244)."""

    def test_linkedin_is_unavailable(self):
        with patch.dict(os.environ, {"JARVIS_NEWS_URL": "http://127.0.0.1:8790", "JARVIS_NEWS_CONTROL_TOKEN": "t" * 32}), \
                patch.object(media_linkedin._OPENER, "open", lambda *args, **kwargs: CutOffReply()):
            self.assertEqual(media_linkedin.overview(), {"state": "unavailable"})
            with self.assertRaises(media_linkedin.MediaUnavailable):
                media_linkedin.image("00000000-0000-0000-0000-000000000001")

    def test_bridge_and_health_read_as_a_lost_connection(self):
        server = load("dashboard_cut_off_test", "dashboard-server-m4.py")
        with patch("urllib.request.urlopen", lambda *args, **kwargs: CutOffReply()), \
                patch.object(server, "_bridge_api_token", return_value=""):
            with self.assertRaises(ConnectionError):
                server._bridge_request_live("GET", "/api/tasks")
            with self.assertRaises(ConnectionError):
                server._health_request_live("GET", "/health")
            with self.assertRaises(ConnectionError):
                server._remote_health_request("http://air.test", "GET", "/health")
            self.assertIn("http://air.test", server._remote_health_down_until)

    def test_digests_record_the_failure_and_send_once(self):
        token = "123456789:" + "A" * 35
        for file, extra in (("daily_digest.py", {"fresh": False}), ("weekly_digest.py", {"inboxes": []})):
            with self.subTest(file=file), tempfile.TemporaryDirectory() as temp:
                digest, root, calls = load(file[:-3] + "_cut_off_test", file), Path(temp), []
                (root / "telegram.json").write_text(json.dumps({"bot_token": token, "chat_id": "161537"}))

                def opener(request, timeout=None):
                    calls.append(request)
                    return CutOffReply()
                result = digest.run(now=datetime(2026, 10, 26, 7, tzinfo=timezone.utc), root=root / "dw",
                                    todo_file=root / "none.json", out=root / "out",
                                    config_file=root / "telegram.json", opener=opener, **extra)
                status = json.loads((root / "out" / "status.json").read_text())
                self.assertEqual((result["ok"], result["sent"], status["ok"]), (False, False, False))
                self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
