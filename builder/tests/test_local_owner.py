from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from dashboard_builder import local_owner as lo

BUILDER = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dashboard_local_owner_test", BUILDER / "dashboard-server-m4.py")
SERVER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SERVER)

PORT = 7777
PAGE = {"Host": "localhost:7777", "Sec-Fetch-Site": "same-origin", "Origin": "http://localhost:7777"}


def lsof_output(client_port: int, command: str = "com.apple.WebKit.Networking", port: int = PORT) -> str:
    return (f"p4242\nc{command}\nf34\nn127.0.0.1:{client_port}->127.0.0.1:{port}\n"
            f"p93496\ncPython\nf4\nn127.0.0.1:{port}->127.0.0.1:{client_port}\n")


class FakeRun:
    def __init__(self, stdout: str):
        self.stdout, self.calls = stdout, []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=self.stdout, stderr="")


class LocalOwnerTests(unittest.TestCase):
    def setUp(self):
        lo.clear_cache()

    def owner(self, headers, client=("127.0.0.1", 57000), stdout=None):
        run = FakeRun(lsof_output(57000) if stdout is None else stdout)
        return lo.is_owner_window(headers, client, PORT, run=run, uid=501)

    def test_owner_window_on_the_mac_mini_is_the_owner(self):
        self.assertTrue(self.owner(PAGE))
        self.assertTrue(self.owner({"Host": "127.0.0.1:7777"}))  # direct tool, no browser headers

    def test_tunnel_requests_never_count_as_local(self):
        for header in ("Cf-Ray", "Cf-Connecting-Ip", "Cf-Access-Jwt-Assertion", "X-Forwarded-For"):
            with self.subTest(header=header):
                self.assertFalse(self.owner({**PAGE, header: "x"}))
        self.assertFalse(self.owner(PAGE, stdout=lsof_output(57000, command="cloudflared")))

    def test_other_sites_and_rebinding_are_refused(self):
        self.assertFalse(self.owner({**PAGE, "Sec-Fetch-Site": "cross-site"}))
        self.assertFalse(self.owner({**PAGE, "Origin": "https://evil.example"}))
        self.assertFalse(self.owner({**PAGE, "Host": "evil.example:7777"}))
        self.assertFalse(self.owner({**PAGE, "Host": "command.meshly.fr"}))
        self.assertFalse(self.owner({**PAGE, "Host": "localhost:9999"}))

    def test_other_accounts_and_unknown_sockets_fail_closed(self):
        self.assertFalse(self.owner(PAGE, stdout=""))  # lsof as the owner does not see Vlad's socket
        only_server_side = "p93496\ncPython\nf4\nn127.0.0.1:7777->127.0.0.1:57000\n"
        self.assertFalse(self.owner(PAGE, stdout=only_server_side))
        self.assertFalse(self.owner(PAGE, client=("100.64.0.9", 57000)))
        self.assertFalse(self.owner(PAGE, client=None))

    def test_lsof_is_pinned_to_the_owner_uid_and_cached_briefly(self):
        run = FakeRun(lsof_output(57000))
        now = [100.0]
        for _ in range(3):
            self.assertTrue(lo.peer_is_owner_process(("127.0.0.1", 57000), PORT, run=run, uid=501, clock=lambda: now[0]))
        self.assertEqual(len(run.calls), 1)
        self.assertIn("501", run.calls[0])
        now[0] += lo.CACHE_SECONDS
        lo.peer_is_owner_process(("127.0.0.1", 57000), PORT, run=run, uid=501, clock=lambda: now[0])
        self.assertEqual(len(run.calls), 2)


class ServerLocalOwnerTests(unittest.TestCase):
    def setUp(self):
        lo.clear_cache()

    def handler(self, headers, client=("127.0.0.1", 57000)):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.headers = headers
        handler.command = "GET"
        handler.client_address = client
        return handler

    def test_weekly_owner_check_accepts_the_owner_window_only(self):
        with patch.object(SERVER, "_dashboard_run_token", return_value="owner-token"), \
             patch.object(lo, "peer_is_owner_process", return_value=True):
            self.assertTrue(self.handler(PAGE)._decision_owner_authorized())
            self.assertFalse(self.handler({**PAGE, "Cf-Ray": "1"})._decision_owner_authorized())
        with patch.object(SERVER, "_dashboard_run_token", return_value="owner-token"), \
             patch.object(lo, "peer_is_owner_process", return_value=False):
            self.assertFalse(self.handler(PAGE)._decision_owner_authorized())


if __name__ == "__main__":
    unittest.main()
