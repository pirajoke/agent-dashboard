"""CPU-сторож (builder/macbook/cpu_guard.py) with a fake Mac: no real ps, killall or notifications."""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("mac_care_collector_for_guard", ROOT / "mac_care_collector.py")
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)

NOW = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)

PS_BLUETOOTH = """
  123  99,0 /usr/libexec/BTLEServer
  456  14,0 /System/Library/Frameworks/WebKit.framework/Versions/A/XPCServices/com.apple.WebKit.WebContent.xpc/Contents/MacOS/com.apple.WebKit.WebContent
  457  13,0 /System/Library/Frameworks/WebKit.framework/Versions/A/XPCServices/com.apple.WebKit.WebContent.xpc/Contents/MacOS/com.apple.WebKit.WebContent
  789  24,0 /System/Library/PrivateFrameworks/SkyLight.framework/Resources/WindowServer
  900 120,0 /opt/homebrew/bin/node
  901  90,0 claude
"""


class FakeMac:
    def __init__(self, ps, battery=True, restart_ok=True):
        self.ps_text, self.battery, self.restart_ok = ps, battery, restart_ok
        self.notes, self.restarts, self.apps = [], [], []

    def ps(self):
        return self.ps_text

    def on_battery(self):
        return self.battery

    def battery_percent(self):
        return 41 if self.battery else None

    def restart_daemon(self, name):
        self.restarts.append(name)
        return self.restart_ok

    def restart_app(self, app, reopen):
        self.apps.append((app, reopen))
        return True

    def notify(self, title, subtitle, body):
        self.notes.append((title, subtitle, body))


def load_guard():
    spec = importlib.util.spec_from_file_location("cpu_guard", ROOT / "macbook" / "cpu_guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CpuGuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"CPU_GUARD_STATE_DIR": str(self.dir / "state"),
                                           "CPU_GUARD_LOG": str(self.dir / "cpu-watchdog.log")})
        env.start()
        self.addCleanup(env.stop)
        self.guard = load_guard()

    def events(self):
        return json.loads((self.dir / "state" / "events.json").read_text())

    def test_known_processes_get_a_plain_cause(self):
        g = self.guard
        self.assertEqual(g.classify("BTLEServer")["id"], "bluetooth")
        self.assertEqual(g.classify("com.apple.WebKit.WebContent")["id"], "safari-tab")
        self.assertEqual(g.classify("Google Chrome Helper (Renderer)")["id"], "chrome-tab")
        self.assertEqual(g.classify("mds_stores")["id"], "spotlight")
        self.assertEqual(g.classify("com.apple.Virtualization.VirtualMachine")["id"], "vm")
        self.assertEqual(g.classify("python3.11")["id"], "agent")
        unknown = g.classify("Figma")
        self.assertEqual(unknown["id"], "proc:Figma")
        self.assertIn("Figma", unknown["cause"])

    def test_same_cause_adds_up_and_french_decimals_parse(self):
        causes = {c["rule"]["id"]: c for c in self.guard.group_causes(self.guard.parse_ps(PS_BLUETOOTH))}
        self.assertEqual(causes["safari-tab"]["cpu"], 27)
        self.assertEqual(causes["agent"]["cpu"], 210)
        self.assertEqual(causes["bluetooth"]["top_name"], "BTLEServer")

    def test_stuck_bluetooth_is_restarted_on_the_second_check_and_then_verified(self):
        mac = FakeMac(PS_BLUETOOTH, battery=False)
        self.assertEqual(self.guard.decide(mac, NOW), [])  # first time: just counting
        self.assertEqual(mac.restarts, [])
        events = self.guard.decide(mac, NOW + timedelta(minutes=5))
        self.assertEqual(mac.restarts, ["BTLEServer"])
        bt = [e for e in events if e["cause_id"] == "bluetooth"][0]
        self.assertTrue(bt["action_ok"])
        self.assertEqual(bt["outcome"], "pending")
        title, subtitle, body = mac.notes[0]
        self.assertEqual(title, "CPU-сторож")
        self.assertIn("BTLEServer 99%", subtitle)
        self.assertIn("Bluetooth", body)
        self.assertIn("✅", body)
        self.assertIn("💡", body)
        # Next run: Bluetooth is calm again → «помогло»; no second restart.
        mac.ps_text = "  123  1,0 /usr/libexec/BTLEServer\n"
        self.guard.decide(mac, NOW + timedelta(minutes=10))
        stored = [e for e in self.events() if e["cause_id"] == "bluetooth"][0]
        self.assertEqual(stored["outcome"], "helped")
        self.assertEqual(mac.restarts, ["BTLEServer"])

    def test_failed_or_repeated_steps_turn_into_advice(self):
        mac = FakeMac(PS_BLUETOOTH, battery=False, restart_ok=False)
        self.guard.decide(mac, NOW)
        events = self.guard.decide(mac, NOW + timedelta(minutes=5))
        bt = [e for e in events if e["cause_id"] == "bluetooth"][0]
        self.assertFalse(bt["action_ok"])
        self.assertIn("не получилось", bt["action"])
        self.assertIn("⚠️", mac.notes[-1][2])
        # Still stuck: no retry within 2 hours, and no new notification within the hour.
        for minutes in (10, 15, 20):
            self.guard.decide(mac, NOW + timedelta(minutes=minutes))
        self.assertEqual(mac.restarts, ["BTLEServer"])

    def test_battery_heavy_load_names_the_main_cause_once_an_hour(self):
        mac = FakeMac(PS_BLUETOOTH, battery=True)
        events = self.guard.decide(mac, NOW)
        battery = [e for e in events if e["kind"] == "battery"][0]
        self.assertEqual(battery["process"], "node")  # node + claude = agents, 210%
        self.assertIn("mini run", battery["advice"])
        self.assertEqual(len(mac.notes), 1)
        self.assertIn("На батарее (41%)", mac.notes[0][1])
        self.guard.decide(mac, NOW + timedelta(minutes=5))
        self.assertEqual(len([n for n in mac.notes if "батарее" in n[1]]), 1)
        log = (self.dir / "cpu-watchdog.log").read_text()
        self.assertIn("battery heavy load", log)

    def test_never_touches_the_owners_apps_or_agents(self):
        mac = FakeMac("  900 400,0 /opt/homebrew/bin/node\n  901 300,0 /Applications/Figma.app/Contents/MacOS/Figma\n",
                      battery=False)
        for step in range(8):
            self.guard.decide(mac, NOW + timedelta(minutes=5 * step))
        self.assertEqual(mac.restarts, [])
        self.assertEqual(mac.apps, [])
        hogs = [e for e in self.events() if e["kind"] == "hog"]
        self.assertEqual({e["cause_id"] for e in hogs}, {"agent", "proc:Figma"})
        self.assertTrue(all("action" not in e for e in hogs))

    def test_plaud_is_restarted_after_thirty_minutes_like_before(self):
        mac = FakeMac("  10 180,0 /Applications/Plaud.app/Contents/MacOS/Plaud\n", battery=False)
        for step in range(6):
            self.guard.decide(mac, NOW + timedelta(minutes=5 * step))
        self.assertEqual(mac.apps, [("Plaud", False)])

    def test_bluetooth_root_failure_gives_sudo_advice(self):
        mac = FakeMac(PS_BLUETOOTH, battery=False, restart_ok=False)
        self.guard.decide(mac, NOW)
        events = self.guard.decide(mac, NOW + timedelta(minutes=5))
        bt = [e for e in events if e["cause_id"] == "bluetooth"][0]
        self.assertIn("sudo killall BTLEServer", bt["advice"])

    def test_overload_detects_saturation_and_renices_background_builds(self):
        class RichFakeMac(FakeMac):
            def __init__(self, detailed, load1=42.5):
                super().__init__("", battery=False)
                self.detailed = detailed
                self.load1 = load1
                self.reniced = []
                self.killed = []
                self.args_by_pid = {}

            def ps_detailed(self):
                return list(self.detailed)

            def ps_args(self, pids):
                return {p: self.args_by_pid.get(p, "") for p in pids}

            def ncpu(self):
                return 18

            def loadavg(self):
                return self.load1

            def renice(self, pids, priority=10):
                self.reniced.append((list(pids), priority))
                return list(pids)

            def terminate_pid(self, pid):
                self.killed.append(pid)
                return True

        rows = [
            {"pid": 100 + i, "ppid": 90, "cpu": 95.0, "nice": 0, "name": "node"} for i in range(14)
        ] + [
            {"pid": 500, "ppid": 1, "cpu": 40.0, "nice": 0, "name": "T3 Code (Nightly)"},
            {"pid": 501, "ppid": 1, "cpu": 30.0, "nice": 0, "name": "WindowServer"},
        ]
        mac = RichFakeMac(rows, load1=40.0)
        # First check counts strike 1 (load 40 < 54 extreme threshold, total 1400 < 1620 extreme).
        self.assertEqual(self.guard.decide(mac, NOW), [])
        self.assertEqual(mac.reniced, [])
        # Second check triggers overload and renices only the 14 node workers, never T3 Code / WindowServer.
        events = self.guard.decide(mac, NOW + timedelta(minutes=5))
        overload = [e for e in events if e["kind"] == "overload"][0]
        self.assertTrue(overload["action_ok"])
        self.assertEqual(overload["outcome"], "pending")
        self.assertEqual(mac.reniced, [([100 + i for i in range(14)], 10)])
        self.assertIn("renice +10", overload["action"])
        # Next check: calm down → outcome becomes helped.
        mac.detailed = [{"pid": 500, "ppid": 1, "cpu": 5.0, "nice": 0, "name": "T3 Code (Nightly)"}]
        mac.load1 = 2.0
        self.guard.decide(mac, NOW + timedelta(minutes=10))
        stored = [e for e in self.events() if e["kind"] == "overload"][0]
        self.assertEqual(stored["outcome"], "helped")

    def test_orphaned_test_workers_killed_only_after_two_checks(self):
        class OrphanFakeMac(FakeMac):
            def __init__(self, detailed, args_by_pid):
                super().__init__("", battery=False)
                self.detailed = detailed
                self.args_by_pid = args_by_pid
                self.killed = []

            def ps_detailed(self):
                return list(self.detailed)

            def ps_args(self, pids):
                return {p: self.args_by_pid.get(p, "") for p in pids}

            def ncpu(self):
                return 18

            def loadavg(self):
                return 3.0

            def terminate_pid(self, pid):
                self.killed.append(pid)
                return True

        detailed = [
            {"pid": 701, "ppid": 1, "cpu": 95.0, "nice": 0, "name": "node"},
            {"pid": 702, "ppid": 1, "cpu": 85.0, "nice": 0, "name": "node"},
        ]
        args = {
            701: "/opt/homebrew/bin/node --test-isolation=process lib/foo.test.ts",
            702: "/opt/homebrew/bin/node server.js",
        }
        mac = OrphanFakeMac(detailed, args)
        self.guard.decide(mac, NOW)
        self.assertEqual(mac.killed, [])  # First sight: only tracks candidate PIDs.
        events = self.guard.decide(mac, NOW + timedelta(minutes=5))
        self.assertEqual(mac.killed, [701])  # Only the orphaned test worker is terminated; server.js untouched.
        self.assertTrue(any("остановил 1 осиротевших воркеров" in e.get("action", "") for e in events))

    def test_hygiene_cleans_old_installers_oversized_logs_and_old_reports(self):
        fake_home = self.dir / "home"
        downloads = fake_home / "Downloads"
        trash = fake_home / ".Trash"
        logs = fake_home / "Library" / "Logs"
        reports = fake_home / "Reports" / "mac-hygiene"
        for d in (downloads, trash, logs, reports):
            d.mkdir(parents=True)

        old_dmg = downloads / "old-app.dmg"
        old_dmg.write_bytes(b"x" * 1024)
        old_ts = (NOW - timedelta(days=20)).timestamp()
        os.utime(old_dmg, (old_ts, old_ts))

        fresh_dmg = downloads / "fresh-app.dmg"
        fresh_dmg.write_bytes(b"y" * 1024)
        fresh_ts = (NOW - timedelta(days=2)).timestamp()
        os.utime(fresh_dmg, (fresh_ts, fresh_ts))

        big_log = logs / "huge.log"
        big_log.write_bytes(b"A" * 1000 + b"TAIL")
        old_report = reports / "2026-10-01.md"
        old_report.write_text("old")
        old_rep_ts = (NOW - timedelta(days=40)).timestamp()
        os.utime(old_report, (old_rep_ts, old_rep_ts))

        with mock.patch.object(self.guard, "HOME", fake_home), \
             mock.patch.object(self.guard, "LOG_MAX_BYTES", 500), \
             mock.patch.object(self.guard, "LOG_KEEP_BYTES", 100):
            mac = self.guard.Mac()
            mac.ps_detailed = lambda: []
            mac.on_battery = lambda: False
            mac.loadavg = lambda: 1.0
            mac.notify = lambda *a: None
            events = self.guard.decide(mac, NOW)

        self.assertFalse(old_dmg.exists())
        self.assertTrue((trash / "old-app.dmg").exists())
        self.assertTrue(fresh_dmg.exists())
        self.assertEqual(big_log.stat().st_size, 100)
        self.assertTrue(big_log.read_bytes().endswith(b"TAIL"))
        self.assertFalse(old_report.exists())
        cleanup = [e for e in events if e["kind"] == "cleanup"][0]
        self.assertTrue(cleanup["action_ok"])
        self.assertIn("old-app.dmg", cleanup["action"])
        # Second run within 6 hours does not repeat hygiene.
        with mock.patch.object(self.guard, "HOME", fake_home):
            self.assertEqual(self.guard.decide(mac, NOW + timedelta(minutes=10)), [])


class CollectorGuardTests(unittest.TestCase):
    def test_collector_counts_the_week_and_keeps_the_newest_first(self):
        events = [
            {"t": "2026-11-20T10:00:00Z", "kind": "hog", "cause": "старое"},
            {"t": "2026-12-03T14:00:00Z", "kind": "hog", "cause_id": "bluetooth", "process": "BTLEServer", "cpu": 99,
             "cause": "Bluetooth", "action": "перезапустил", "action_ok": True, "outcome": "helped", "advice": "x",
             "secret_field": "не передаётся"},
            {"t": "2026-12-03T15:00:00Z", "kind": "battery", "total": 347, "cause": "агенты", "advice": "mini run",
             "top": [{"name": "node", "cpu": 210, "cause": "x"}]},
        ]
        status = collector.cpu_guard_status(events, {"com.mark.cpu-watchdog": 0}, NOW + timedelta(minutes=30))
        self.assertEqual(status["job"], "loaded")
        self.assertEqual((status["week"], status["fixed_week"], status["helped_week"]), (2, 1, 1))
        self.assertEqual(status["recent"][0]["kind"], "battery")
        self.assertEqual(status["recent"][0]["top"], [{"name": "node", "cpu": 210}])
        self.assertNotIn("secret_field", status["recent"][1])

    def test_no_file_yet_is_unknown_not_zero(self):
        status = collector.cpu_guard_status(None, None, NOW)
        self.assertIsNone(status["week"])
        self.assertEqual(status["recent"], [])

    def test_page_shows_the_decisions(self):
        html = (ROOT / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn("CPU-сторож: решения", html)
        self.assertIn("rows.push(...cpuGuardRows(care.cpu_guard, now));", html)


if __name__ == "__main__":
    unittest.main()
