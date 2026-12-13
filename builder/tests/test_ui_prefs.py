"""One look of Command Center on every device (Max 2026-12-13: «сделай как на мак про»)."""
from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from dashboard_builder.ui_prefs import SYNC_KEYS, load_prefs, save_prefs, validate_change

BUILDER = Path(__file__).resolve().parents[1]
PAGE = BUILDER / "mac-mini-dashboard" / "index.html"
spec = importlib.util.spec_from_file_location("dashboard_ui_prefs_test", BUILDER / "dashboard-server-m4.py")
SERVER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SERVER)
ORDER, THEME = "command-center.tab-order.v2", "command-center.theme.v3"


class UiPrefsStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "nested" / "ui-prefs.json"

    def test_nothing_is_shared_until_one_device_takes_the_lead(self):
        self.assertEqual(load_prefs(self.path), {"seeded": False, "prefs": {}, "updated_at": None})
        with self.assertRaisesRegex(ValueError, "not_seeded"):
            save_prefs(self.path, {"set": {THEME: "dark"}})
        self.assertFalse(self.path.exists())

    def test_replace_then_single_changes_merge_and_null_removes(self):
        save_prefs(self.path, {"replace": {ORDER: '["system","overview"]', THEME: "dark"}})
        save_prefs(self.path, {"set": {THEME: None, "command-center.links-hidden.v1": "true"}})
        record = load_prefs(self.path)
        self.assertTrue(record["seeded"])
        self.assertEqual(record["prefs"], {ORDER: '["system","overview"]', "command-center.links-hidden.v1": "true"})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        # A new lead device replaces everything, so keys it does not have go back to the default.
        save_prefs(self.path, {"replace": {THEME: "dark"}})
        self.assertEqual(load_prefs(self.path)["prefs"], {THEME: "dark"})

    def test_tokens_and_unknown_keys_or_bad_values_are_refused(self):
        for bad in ({}, [], {"set": {"command-center.jarvis-run-token": "x"}}, {"set": {THEME: 1}},
                    {"set": {THEME: "x" * 9000}}, {"set": {}, "replace": {}}, {"other": {}}):
            with self.subTest(bad=str(bad)[:60]), self.assertRaises(ValueError):
                validate_change(bad)

    def test_broken_store_means_not_shared(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{oops")
        self.assertFalse(load_prefs(self.path)["seeded"])


class UiPrefsEndpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "ui-prefs.json"

    def call(self, method, body=None, *, token="fixture-owner", origin=None):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = "/api/ui-prefs", method
        data = json.dumps(body or {}).encode()
        handler.headers = {"Host": "localhost:9999", "Content-Length": str(len(data)), "Content-Type": "application/json"}
        if token is not None:
            handler.headers["X-Dashboard-Run-Token"] = token
        if origin is not None:
            handler.headers["Origin"] = origin
        handler.rfile = io.BytesIO(data)
        output = {}
        handler._json_response = lambda status, payload: output.update(status=status, payload=payload)
        with (patch.object(SERVER, "UI_PREFS_FILE", self.path),
              patch.object(SERVER, "_dashboard_run_token", return_value="fixture-owner"),
              patch.object(SERVER.Handler, "_cloudflare_access_owner", return_value=False)):
            getattr(handler, f"do_{method}")()
        return output

    def test_both_devices_read_what_one_shared(self):
        self.assertEqual(self.call("POST", {"set": {THEME: "dark"}})["status"], 409)
        self.assertEqual(self.call("POST", {"replace": {THEME: "dark"}}, origin="http://localhost:9999")["status"], 200)
        read = self.call("GET")
        self.assertEqual((read["status"], read["payload"]["seeded"], read["payload"]["prefs"]), (200, True, {THEME: "dark"}))

    def test_anonymous_or_cross_origin_cannot_read_or_write(self):
        self.assertEqual(self.call("GET", token=None)["status"], 401)
        self.assertEqual(self.call("POST", {"replace": {}}, token=None)["status"], 401)
        self.assertEqual(self.call("POST", {"replace": {}}, origin="https://evil.example")["status"], 403)
        self.assertEqual(self.call("POST", {"replace": {"command-center.jarvis-run-token": "x"}})["status"], 400)
        self.assertFalse(self.path.exists())


class UiPrefsPageTests(unittest.TestCase):
    def test_page_mirrors_exactly_the_server_keys_from_head(self):
        page = PAGE.read_text(encoding="utf-8")
        block = re.search(r"const KEYS = Object\.freeze\(\[(.*?)\]\);", page, re.S)
        self.assertIsNotNone(block)
        self.assertEqual(tuple(re.findall(r"'([^']+)'", block.group(1))), SYNC_KEYS)
        # The mirror is set up in <head>, before the menu, Platforms and services code read their choices.
        self.assertLess(page.index("window.ccUiPrefs = (() =>"), page.index("</head>"))

if __name__ == "__main__":
    unittest.main()
