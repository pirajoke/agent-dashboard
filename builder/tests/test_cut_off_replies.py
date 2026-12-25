"""A reply cut off midway (http.client.IncompleteRead) is not an OSError; each reader must still degrade quietly."""
from __future__ import annotations

import http.client
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main_manager_status_publisher as publisher  # noqa: E402
import verify_release  # noqa: E402
from dashboard_builder import jarvis_voice, linear, work_board, work_tools  # noqa: E402


class CutOffReply:
    status = 200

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


if __name__ == "__main__":
    unittest.main()
