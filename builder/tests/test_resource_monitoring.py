"""Overload warnings on MacBook and the Mac mini queue's dashboard contract."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from builder.tests.test_cpu_guard import FakeMac, load_guard
from dashboard_builder.env_routing import env_routing_projection

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)


class RoutingResourceGateTests(unittest.TestCase):
    def project(self, gate, *, owner, ci=None):
        snapshot = {
            "at": NOW.isoformat(),
            "groups": {},
            "macmini": {"seen_at": NOW.isoformat(), "resource_gate": gate},
        }
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "env-routing.json"
            path.write_text(json.dumps(snapshot))
            status_path = Path(work) / "offrys-ci-admission.json"
            if ci is not None:
                status_path.write_text(json.dumps(ci))
            return env_routing_projection(path, owner=owner, now=NOW, offrys_ci_path=status_path)["macmini"]

    def test_gate_projects_recent_transitions_without_internal_fields(self):
        records = [
            {
                "event": "resumed" if index % 2 else "paused",
                "at": (NOW - timedelta(minutes=10 - index)).isoformat(),
                "reason": "memory",
            }
            for index in range(9)
        ]
        gate = {
            "paused": True,
            "reason": "cpu_memory",
            "checked_at": NOW.isoformat(),
            "paused_at": records[-1]["at"],
            "resumed_at": records[-2]["at"],
            "history": [
                dict(record, internal_path="private") for record in records
            ] + [
                {"event": "paused", "at": NOW.isoformat(), "reason": "unrecognized"},
                {"event": "starting", "at": NOW.isoformat(), "reason": "cpu"},
                {"event": "paused", "at": "yesterday", "reason": "cpu"},
            ],
            "cpu_percent": 96.5,
            "internal_path": "private",
        }
        for owner in (False, True):
            with self.subTest(owner=owner):
                projected = self.project(gate, owner=owner)["resource_gate"]
                self.assertIs(projected["paused"], True)
                self.assertEqual(projected["reason"], "cpu_memory")
                for field in ("checked_at", "paused_at", "resumed_at"):
                    self.assertEqual(datetime.fromisoformat(projected[field]), datetime.fromisoformat(gate[field]))
                self.assertEqual(
                    [dict(event, at=datetime.fromisoformat(event["at"])) for event in projected["history"]],
                    [dict(event, at=datetime.fromisoformat(event["at"])) for event in records[-6:]],
                )
                self.assertNotIn("internal_path", projected)
                self.assertNotIn("cpu_percent", projected)

    def test_legacy_or_invalid_gate_keeps_the_old_projection(self):
        for gate in (None, {}, {"paused": "true", "checked_at": NOW.isoformat()},
                     {"paused": False, "checked_at": "yesterday"}):
            with self.subTest(gate=gate):
                projected = self.project(gate, owner=False)
                self.assertNotIn("resource_gate", projected)
                self.assertFalse(projected["paused"])

    def test_owner_sees_offrys_wait_and_admission_times(self):
        wait_started = (NOW - timedelta(minutes=2)).isoformat()
        ci = {
            "status": "waiting", "reason": "memory", "checked_at": NOW.isoformat(),
            "waiting_since": wait_started, "run_id": "49283842734", "detail": "private",
        }
        projection = self.project(None, owner=True, ci=ci)["offrys_ci"]
        self.assertEqual(projection, {
            "status": "waiting", "reason": "memory", "checked_at": NOW.isoformat(),
            "waiting_since": wait_started, "url": "https://github.com/pirajoke/offrys/actions/runs/49283842734",
        })
        admitted = self.project(None, owner=True, ci=dict(ci, status="admitted", reason=None))["offrys_ci"]
        self.assertEqual((admitted["status"], admitted["waiting_since"]), ("admitted", wait_started))
        self.assertNotIn("offrys_ci", self.project(None, owner=False, ci=ci))

    def test_cancelled_offrys_run_does_not_leave_a_stale_wait(self):
        ci = {"status": "waiting", "reason": "cpu",
              "checked_at": (NOW - timedelta(seconds=61)).isoformat()}
        self.assertNotIn("offrys_ci", self.project(None, owner=True, ci=ci))


class FakeLoadMac(FakeMac):
    ncpu = 8
    load = (0.0, 0.0, 0.0)

    def loadavg(self):
        return self.load


class MacBookOverloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, {
            "CPU_GUARD_STATE_DIR": str(self.root / "state"),
            "CPU_GUARD_LOG": str(self.root / "cpu-watchdog.log"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.guard = load_guard()

    def overloads(self, mac, minutes):
        return [
            event for event in self.guard.decide(mac, NOW + timedelta(minutes=minutes))
            if event["kind"] == "overload"
        ]

    def test_two_high_samples_on_ac_alert_log_and_do_not_change_processes(self):
        mac = FakeLoadMac(" 100 450.0 /opt/homebrew/bin/node\n 200 200.0 /usr/bin/clang\n", battery=False)
        self.assertEqual(self.overloads(mac, 0), [])
        alerts = self.overloads(mac, 5)
        self.assertEqual(len(alerts), 1)
        event = alerts[0]
        self.assertEqual((event["total"], event["process"]), (650, "node"))
        self.assertTrue(event["advice"])
        self.assertFalse(event.get("action"))
        self.assertEqual(mac.restarts, [])
        self.assertEqual(mac.apps, [])
        self.assertTrue(any("node" in " ".join(note) and "💡" in " ".join(note) for note in mac.notes))
        event_path = self.root / "state" / "events.json"
        self.assertIn(event, json.loads(event_path.read_text()))
        self.assertIn("overload", (self.root / "cpu-watchdog.log").read_text())

    def test_severe_load_alerts_immediately_on_battery_and_is_rate_limited(self):
        mac = FakeLoadMac(" 100 140.0 /opt/homebrew/bin/node\n", battery=True)
        mac.load = (24.0, 0.0, 0.0)
        first = self.overloads(mac, 0)
        self.assertEqual(len(first), 1)
        self.assertTrue(first[0]["battery"])
        self.assertEqual(first[0]["process"], "node")
        for minutes in (5, 10, 15, 20, 25):
            self.assertEqual(self.overloads(mac, minutes), [])
        self.assertEqual(len(self.overloads(mac, 30)), 1)

    def test_normal_sample_breaks_a_moderate_overload_streak(self):
        mac = FakeLoadMac(" 100 140.0 /opt/homebrew/bin/node\n", battery=False)
        mac.load = (12.0, 0.0, 0.0)
        self.assertEqual(self.overloads(mac, 0), [])
        mac.load = (1.0, 0.0, 0.0)
        self.assertEqual(self.overloads(mac, 5), [])
        mac.load = (12.0, 0.0, 0.0)
        self.assertEqual(self.overloads(mac, 10), [])
        self.assertEqual(len(self.overloads(mac, 15)), 1)

    def test_overload_does_not_suppress_legacy_advice_for_the_same_cause(self):
        mac = FakeLoadMac(" 100 650.0 /opt/homebrew/bin/node\n", battery=False)
        self.assertEqual(self.overloads(mac, 0), [])
        self.assertEqual([event["cause_id"] for event in self.overloads(mac, 5)], ["agent"])
        for minutes in (10, 15, 20):
            self.guard.decide(mac, NOW + timedelta(minutes=minutes))
        events = self.guard.decide(mac, NOW + timedelta(minutes=25))
        self.assertEqual(
            [(event["kind"], event["cause_id"], event["minutes"]) for event in events],
            [("hog", "agent", 30)],
        )

    def test_combined_warning_retains_battery_context_and_legacy_action_outcome(self):
        bluetooth = " 123 99.0 /usr/libexec/BTLEServer\n"
        mac = FakeLoadMac(bluetooth, battery=False)
        self.assertEqual(self.guard.decide(mac, NOW), [])
        mac.battery = True
        mac.ps_text = bluetooth + " 100 650.0 /opt/homebrew/bin/node\n"
        events = {event["kind"]: event for event in self.guard.decide(mac, NOW + timedelta(minutes=5))}
        self.assertEqual(set(events), {"hog", "battery", "overload"})
        self.assertEqual(mac.restarts, ["BTLEServer"])
        self.assertTrue(events["hog"]["action_ok"])
        self.assertEqual(events["hog"]["outcome"], "pending")
        self.assertEqual(events["battery"]["action"], events["hog"]["action"])
        notification = "\n".join(" ".join(note) for note in mac.notes).casefold()
        self.assertIn("на батарее (41%)", notification)
        self.assertIn(events["hog"]["action"].casefold(), notification)
        self.assertIn(events["overload"]["advice"].casefold(), notification)


if __name__ == "__main__":
    unittest.main()
