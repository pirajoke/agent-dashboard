"""«Аренда» (Max 2026-12-25): listing stats from the HQ file — owner only, unknown stays unknown."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard_builder import rent_listings  # noqa: E402

NOW = datetime(2026, 12, 27, 19, 30, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[1]


def write(data) -> Path:
    path = Path(tempfile.mkdtemp()) / "stats.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


class RentOverviewTest(unittest.TestCase):
    def sample(self):
        return {
            "schema": 1, "listing": "3-комн., 120 м²", "price_rub": 250000,
            "platforms": [{"id": "cian", "name": "Циан", "url": "https://www.cian.ru/rent/flat/1/", "status": "active"},
                          {"id": "domclick", "status": "moderation", "url": "javascript:alert(1)"}],
            "snapshots": [
                {"at": "2026-12-25T18:13:00Z", "cian": {"views": 10, "impressions": 300, "favorites": 1}},
                {"at": "2026-12-26T09:13:00Z", "cian": {"views": 25, "impressions": 700, "favorites": 2}},
                {"at": "2026-12-26T18:13:00Z", "cian": {"views": 40, "impressions": 900, "favorites": 3},
                 "domclick": {"views": 5}},
                {"at": "2026-12-27T18:13:00Z", "cian": {"views": 70, "impressions": 1500, "favorites": 5, "chats": None},
                 "domclick": {"views": 12}},
            ],
            "inbox": [
                {"id": "cian-1", "platform": "cian", "who": "Анна", "text": "Можно посмотреть в субботу?",
                 "at": "2026-12-27T10:00:00Z", "answered": False, "url": "https://www.cian.ru/dialogs/?id=1"},
                {"id": "cian-2", "platform": "cian", "who": "Олег", "text": "С животными можно?",
                 "at": "2026-12-26T10:00:00Z", "answered": True},
                {"id": "x", "platform": "avito", "who": "?", "at": "2026-12-26T10:00:00Z"},
            ],
        }

    def test_totals_deltas_and_series(self):
        data = rent_listings.overview(write(self.sample()), now=NOW)
        self.assertEqual(data["state"], "ready")
        self.assertFalse(data["stale"])
        cian = data["platforms"][0]
        self.assertEqual(cian["latest"]["views"], 70)
        self.assertEqual(cian["day"]["views"], 30)  # vs 26.12 18:13, the last snapshot ≥ 20 h earlier
        self.assertIsNone(cian["latest"]["chats"])  # unknown, never 0
        self.assertIsNone(cian["day"]["chats"])
        self.assertEqual([d["views"] for d in cian["series"]], [10, 30, 30])
        self.assertEqual(data["totals"]["latest"]["views"], 82)
        self.assertEqual(data["totals"]["day"]["views"], 37)
        self.assertIsNone(data["totals"]["latest"]["calls"])

    def test_all_three_platforms_and_safe_links(self):
        data = rent_listings.overview(write(self.sample()), now=NOW)
        self.assertEqual([p["id"] for p in data["platforms"]], ["cian", "domclick", "yandex"])
        self.assertIsNone(data["platforms"][1]["url"])
        self.assertEqual(data["platforms"][1]["name"], "Домклик")
        self.assertIsNone(data["platforms"][2]["seen_at"])

    def test_to_reply_only_unanswered(self):
        data = rent_listings.overview(write(self.sample()), now=NOW)
        self.assertEqual([m["who"] for m in data["to_reply"]], ["Анна"])
        self.assertEqual(data["answered"], 1)

    def test_stale_and_empty(self):
        later = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(rent_listings.overview(write(self.sample()), now=later)["stale"])
        empty = rent_listings.overview(write({"schema": 1, "snapshots": [], "inbox": []}), now=NOW)
        self.assertEqual(empty["snapshots"], 0)
        self.assertTrue(empty["stale"])
        self.assertIsNone(empty["totals"]["latest"]["views"])

    def test_missing_and_broken_file(self):
        self.assertEqual(rent_listings.overview(Path(tempfile.mkdtemp()) / "none.json")["state"], "missing")
        path = Path(tempfile.mkdtemp()) / "bad.json"
        path.write_text("{", encoding="utf-8")
        self.assertEqual(rent_listings.overview(path)["state"], "unreadable")

    def test_empty_check_does_not_refresh_old_numbers(self):
        sample = self.sample()
        sample["snapshots"] = [{"at": "2026-12-25T09:13:00Z", "cian": {"views": 50}},
                               {"at": "2026-12-27T18:13:00Z", "cian": {}}]
        data = rent_listings.overview(write(sample), now=NOW)
        cian = data["platforms"][0]
        self.assertEqual(cian["latest"]["views"], 50)
        self.assertEqual(cian["seen_at"], "2026-12-25T09:13:00Z")
        self.assertTrue(cian["stale"])
        self.assertTrue(data["stale"])

    def test_partial_totals_name_their_sites(self):
        data = rent_listings.overview(write(self.sample()), now=NOW)
        self.assertEqual(data["totals"]["covered"]["views"], ["cian", "domclick"])
        self.assertEqual(data["totals"]["covered"]["favorites"], ["cian"])
        self.assertEqual(data["totals"]["covered"]["calls"], [])

    def test_bad_numbers_are_unknown(self):
        sample = self.sample()
        sample["snapshots"].append({"at": "2026-12-27T19:00:00Z", "cian": {"views": -3, "favorites": True}})
        cian = rent_listings.overview(write(sample), now=NOW)["platforms"][0]
        self.assertEqual(cian["latest"]["views"], 70)  # the bad value is skipped, the last good one stays
        self.assertEqual(cian["latest"]["favorites"], 5)


class RentRouteTest(unittest.TestCase):
    def test_api_is_owner_only(self):
        server = (ROOT / "dashboard-server-m4.py").read_text(encoding="utf-8")
        block = re.search(r"if parsed\.path == '/api/rent':\n(.*?)\n            return\n", server, re.DOTALL)
        self.assertIsNotNone(block)
        self.assertIn("_decision_owner_authorized()", block.group(1))

    def test_page_builds_text_without_innerhtml(self):
        page = (ROOT / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")
        start = page.index("const RENT_API")
        code = page[start:page.index("document.getElementById('rent-refresh')", start)]
        self.assertNotIn("innerHTML", code)
        self.assertIn("['rent', 'Аренда']", page)


if __name__ == "__main__":
    unittest.main()
