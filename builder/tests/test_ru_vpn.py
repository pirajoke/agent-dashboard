"""Moscow route card on Архитектура (Mark 2026-12-04): «закинь его в команд центр»."""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

BUILDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BUILDER))


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, BUILDER / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SWITCH = _load("ru_vpn_switch_test", "ru_vpn_switch.py")
SERVER = _load("dashboard_ru_vpn_test", "dashboard-server-m4.py")
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text()


class FakeMac:
    """launchctl, scutil, curl and ru-proxy as the switcher sees them."""

    def __init__(self, on=True, exit_ok=True, script_fails=False):
        self.on, self.exit_ok, self.script_fails, self.calls = on, exit_ok, script_fails, []

    def __call__(self, args, timeout=30):
        self.calls.append(args)
        out, code = "", 0
        if args[0] == "launchctl":
            code = 0 if self.on else 113
        elif args[0] == "scutil":
            out = "ProxyAutoConfigEnable : 1\n  ProxyAutoConfigURLString : http://127.0.0.1:1090/ru.pac\n" if self.on else "ProxyAutoConfigEnable : 0\n"
        elif args[0] == "curl":
            out = json.dumps({"ip": "203.0.113.5", "city": "Moscow", "country": "RU"}) if self.exit_ok else ""
        elif args[-1] in ("on", "off"):
            code = 1 if self.script_fails else 0
            if not self.script_fails:
                self.on = args[-1] == "on"
        return subprocess.CompletedProcess(args, code, out, "")


class SwitchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.script = self.home / "ru-proxy"
        self.script.write_text("#!/bin/sh\n")
        env = patch.dict("os.environ", {"RU_VPN_DIR": str(self.home / ".ru-vpn"), "RU_VPN_CONTROL": str(self.script)})
        env.start()
        self.addCleanup(env.stop)
        self.now = 1_800_000_000.0

    def ask(self, action, *, rid="1800000000-abcdef12", at=None):
        inbox = self.home / ".ru-vpn" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / f"{rid}.json").write_text(json.dumps({"id": rid, "action": action, "requested_at": at or self.now, "token": "jwt"}))

    def test_owner_turns_off_and_on(self):
        mac = FakeMac(on=True)
        self.ask("off")
        state = SWITCH.process(self.home, lambda t: "owner@example.com", self.now, mac)
        self.assertEqual((state["state"], state["last_request"]["event"]), ("off", "switched"))
        self.assertIn([str(self.script), "off"], mac.calls)
        self.ask("on", rid="1800000001-abcdef12")
        state = SWITCH.process(self.home, lambda t: "owner@example.com", self.now, mac)
        self.assertEqual((state["state"], state["exit"]["country"], state["exit"]["ok"]), ("on", "RU", True))
        self.assertEqual(state["last_ok_at"], state["observed_at"])
        self.assertNotIn("jwt", json.dumps(state))

    def test_refuses_unsigned_stale_repeated_and_unknown(self):
        mac = FakeMac()
        self.ask("off")
        self.assertEqual(SWITCH.process(self.home, lambda t: None, self.now, mac)["last_request"]["reason"], "not_signed_in_owner")
        self.ask("off")
        self.assertEqual(SWITCH.process(self.home, lambda t: "o", self.now, mac)["last_request"]["reason"], "bad_or_repeated_id")
        self.ask("off", rid="1800000002-abcdef12", at=self.now - 600)
        self.assertEqual(SWITCH.process(self.home, lambda t: "o", self.now, mac)["last_request"]["reason"], "stale_request")
        self.ask("reboot", rid="1800000003-abcdef12")
        self.assertEqual(SWITCH.process(self.home, lambda t: "o", self.now, mac)["last_request"]["reason"], "unknown_action")
        self.assertFalse(any(call[-1] in ("on", "off") for call in mac.calls))

    def test_dead_server_and_failed_script_are_reported(self):
        state = SWITCH.process(self.home, lambda t: "o", self.now, FakeMac(exit_ok=False))
        self.assertEqual((state["state"], state["exit"]["ok"], state["last_ok_at"]), ("on", False, None))
        self.ask("off")
        state = SWITCH.process(self.home, lambda t: "o", self.now, FakeMac(script_fails=True))
        self.assertEqual(state["last_request"]["reason"], "control_script_failed")

    def test_script_that_exits_zero_but_changes_nothing_is_not_a_switch(self):
        mac = FakeMac(on=True)
        # ru-proxy exits 0 but the services stay up.
        stuck = lambda args, timeout=30: subprocess.CompletedProcess(args, 0, "", "") if args[-1] in ("on", "off") else mac(args, timeout)
        self.ask("off")
        pauses = []
        state = SWITCH.process(self.home, lambda t: "o", self.now, stuck, sleep=pauses.append)
        self.assertEqual((state["state"], state["last_request"]["reason"]), ("on", "not_applied"))
        self.assertEqual(len(pauses), SWITCH.SETTLE_TRIES - 1)
        # Waiting checks only services and PAC; the slow exit probe runs once per route, for the final state.
        self.assertEqual(sum(1 for call in mac.calls if call[0] == "curl"), len(SWITCH.ROUTES))

    def test_own_server_first_friend_as_fallback(self):
        # Max 2026-12-16 «теперь доступ к 2 VPN»: own St Petersburg server first, the friend's Moscow one behind it.
        mac = FakeMac(on=True)
        state = SWITCH.observe(mac)
        self.assertEqual((state["exit"]["route"], state["routes"]["own"]["ok"], state["routes"]["friend"]["ok"]), ("own", True, True))
        own_down = lambda args, timeout=30: subprocess.CompletedProcess(args, 0, "", "") if args[0] == "curl" and "127.0.0.1:1084" in args else mac(args, timeout)
        state = SWITCH.observe(own_down)
        self.assertEqual((state["exit"]["route"], state["routes"]["own"]["ok"]), ("friend", False))
        self.assertIn("ru-vpn-routes", PAGE)
        # Public repo: no server address or panel login in the page, only in own.json on the Mac mini.
        for leak in ("155.212.208.35", "thegre7h", "nonpareil", "root@"):
            self.assertNotIn(leak, PAGE)

    def test_routes_and_own_info_reach_the_card(self):
        (self.home / ".config" / "ru-proxy").mkdir(parents=True)
        (self.home / ".config" / "ru-proxy" / "own.json").write_text(json.dumps({"ip": "198.51.100.7", "city": "СПб", "secret": "x"}))
        state = SWITCH.process(self.home, lambda t: "o", self.now, FakeMac(on=True))
        self.assertEqual(state["own_info"], {"ip": "198.51.100.7", "city": "СПб"})
        with patch.object(SERVER, "RU_VPN_DIR", self.home / ".ru-vpn"):
            view = SERVER._ru_vpn_view()
        self.assertEqual((view["routes"]["own"]["ok"], view["own_info"]["ip"]), (True, "198.51.100.7"))

    def test_services_that_unload_a_moment_later_count_as_switched(self):
        # Seen live 04.12: launchctl still listed the services right after ru-proxy off returned.
        mac = FakeMac(on=True)
        lag = {"left": 2}

        def slow(args, timeout=30):
            if args[-1] == "off":
                return subprocess.CompletedProcess(args, 0, "", "")
            if args[0] == "launchctl" and lag["left"] > 0:
                if args[-1].endswith("ru-proxy-pac"):
                    lag["left"] -= 1
                return subprocess.CompletedProcess(args, 0, "", "")
            mac.on = False
            return mac(args, timeout)

        self.ask("off")
        state = SWITCH.process(self.home, lambda t: "o", self.now, slow, sleep=lambda s: None)
        self.assertEqual((state["state"], state["last_request"]["event"]), ("off", "switched"))


class EndpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / ".ru-vpn"

    def call(self, method, body=None, *, access=True, token="fixture-owner"):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = "/api/ru-vpn", method
        data = json.dumps(body or {}).encode()
        handler.headers = {"Host": "command.meshly.fr", "Content-Length": str(len(data)), "Content-Type": "application/json",
                           "Origin": "https://command.meshly.fr", "Cf-Access-Jwt-Assertion": "jwt" if access else ""}
        if token is not None:
            handler.headers["X-Dashboard-Run-Token"] = token
        handler.rfile = io.BytesIO(data)
        output = {}
        handler._json_response = lambda status, payload: output.update(status=status, payload=payload)
        with (patch.object(SERVER, "RU_VPN_DIR", self.base),
              patch.object(SERVER, "_dashboard_run_token", return_value="fixture-owner"),
              patch.object(SERVER.Handler, "_cloudflare_access_owner", return_value=access)):
            getattr(handler, f"do_{method}")()
        return output

    def test_signed_in_owner_queues_and_reads_back(self):
        reply = self.call("POST", {"action": "off"})
        self.assertEqual(reply["status"], 202)
        files = list((self.base / "inbox").iterdir())
        self.assertEqual(json.loads(files[0].read_text())["action"], "off")
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        view = self.call("GET")["payload"]
        self.assertEqual((view["agent"], len(view["pending"])), ("missing", 1))
        self.assertNotIn("jwt", json.dumps(view))
        (self.base / "state.json").write_text(json.dumps({"state": "on", "observed_at": SWITCH._iso(time.time()), "exit": {"ok": True}}))
        self.assertEqual(self.call("GET")["payload"]["agent"], "ok")

    def test_owner_key_alone_and_bad_actions_are_refused(self):
        self.assertEqual(self.call("POST", {"action": "off"}, access=False)["status"], 401)
        self.assertEqual(self.call("POST", {"action": "rm"})["status"], 400)
        self.assertEqual(self.call("GET", access=False, token=None)["status"], 401)

    def test_inbox_is_never_served(self):
        for path in ("/.ru-vpn/inbox/1800000000-abcdef12.json", "/.RU-VPN/state.json"):
            handler = SERVER.Handler.__new__(SERVER.Handler)
            handler.path, handler.command = path, "GET"
            errors = []
            handler.send_error = lambda code, message=None: errors.append(code)
            with patch.object(SERVER.http.server.SimpleHTTPRequestHandler, "send_head", side_effect=AssertionError(path)):
                self.assertIsNone(handler.send_head())
            self.assertEqual(errors, [403], path)


if __name__ == "__main__":
    unittest.main()
