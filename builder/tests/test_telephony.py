"""«Телефония» (Mark 2026-12-03): his SIM cards — owner only, numbers never leave the Mac mini file."""
from __future__ import annotations

import json
import re
import stat
import tempfile
import unittest
from datetime import date
from pathlib import Path

from dashboard_builder import telephony

BUILDER = Path(__file__).resolve().parents[1]
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text()
SERVER = (BUILDER / "dashboard-server-m4.py").read_text()
TODAY = date(2026, 12, 3)


class OverviewTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "telephony.json"

    def test_missing_file_is_ready_and_empty(self):
        data = telephony.overview(self.path, today=TODAY)
        self.assertEqual((data["state"], data["sims"], data["problems"]), ("ready", [], 0))

    def test_cleans_sorts_and_explains(self):
        self.path.write_text(json.dumps({"sims": [
            {"id": "beeline", "operator": "beeline", "number": "+7 900 000-00-00", "status": "active",
             "balance": 50, "currency": "rub", "balance_on": "2026-12-01", "last_activity_on": "2026-09-01",
             "password": "secret"},
            {"id": "megafon", "operator": "megafon", "number": "+79000000001", "status": "cooling", "kind": "esim"},
            {"id": "bad id!", "operator": "megafon"},
            {"id": "x", "operator": "nokia"},
            {"id": "y", "operator": "t2", "number": "<script>"},
            {"id": "megafon", "operator": "megafon", "status": "active"},
        ]}))
        data = telephony.overview(self.path, today=TODAY)
        self.assertEqual([s["id"] for s in data["sims"]], ["megafon", "beeline"])  # problem first, duplicate dropped
        megafon, beeline = data["sims"]
        self.assertEqual(megafon["kind"], "esim")
        self.assertIn("0500", megafon["hints"][0]["text"])
        self.assertEqual(megafon["help"]["unlock_url"], "https://dostup.megafon.ru")
        self.assertNotIn("password", beeline)
        self.assertEqual((beeline["balance"], beeline["currency"]), (50.0, "RUB"))
        self.assertTrue(any("не пользовались 93" in h["text"] for h in beeline["hints"]))
        self.assertEqual(data["problems"], 1)
        json.dumps(data, allow_nan=False)

    def test_broken_store_gives_empty_not_crash(self):
        self.path.write_text('{"sims": {"a": 1}}')
        self.assertEqual(telephony.overview(self.path, today=TODAY)["sims"], [])
        self.path.write_text('not json')
        self.assertEqual(telephony.overview(self.path, today=TODAY)["sims"], [])

    def test_save_edit_delete_and_private_file(self):
        sim = {"id": "t2", "operator": "t2", "number": "+7 900 111-22-33", "status": "no_sms", "balance": -12.5}
        data = telephony.change({"action": "save", "sim": sim}, self.path)
        self.assertEqual(data["sims"][0]["number"], "+7 900 111-22-33")
        self.assertTrue(any(h["level"] == "bad" for h in data["sims"][0]["hints"]))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        data = telephony.change({"action": "save", "sim": {**sim, "status": "active", "balance": 100}}, self.path)
        self.assertEqual((len(data["sims"]), data["sims"][0]["status"]), (1, "active"))
        data = telephony.change({"action": "delete", "id": "t2"}, self.path)
        self.assertEqual(data["sims"], [])
        with self.assertRaises(LookupError):
            telephony.change({"action": "delete", "id": "t2"}, self.path)
        for bad in ({"action": "save", "sim": {"id": "a", "operator": "nope"}}, {"action": "drop"}, []):
            with self.assertRaises(ValueError):
                telephony.change(bad, self.path)


class RouteAndPageTests(unittest.TestCase):
    def test_routes_are_owner_only(self):
        blocks = [part[:400] for part in SERVER.split("if parsed.path == '/api/telephony':")[1:]]
        self.assertEqual(len(blocks), 2)  # one read, one write
        self.assertTrue(any("_decision_owner_authorized" in b and "telephony_view.overview" in b for b in blocks))
        self.assertTrue(any("_platform_owner_body" in b and "telephony_view.change" in b for b in blocks))

    def test_tab_section_and_loader(self):
        self.assertIn('id="section-telephony"', PAGE)
        self.assertIn("telephony: 'machines'", PAGE)
        self.assertIn("showSection('telephony')", PAGE)
        self.assertIn("if (name === 'telephony') setTimeout(telLoad, 0);", PAGE)
        self.assertIsNone(re.search(r"\+7 ?9[0-9]{2} ?[0-9]{3}", PAGE), "no phone numbers in the public page")


if __name__ == "__main__":
    unittest.main()
