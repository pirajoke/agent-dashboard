"""«Решения» as a kanban of sessions and PRs with their history (Mark 2026-12-07)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard_builder import work_board  # noqa: E402

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def session(state, title, minutes_ago=5, **extra):
    return {"tool": "claude", "id": title, "title": title, "project": "hq", "app": "Тред проекта", "state": state,
            "last_at": iso(minutes_ago), "started_at": iso(minutes_ago + 30), **extra}


class WorkBoardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.live, self.daily = root / "live", root / "daily"
        self.live.mkdir(); self.daily.mkdir()
        (self.live / "maxxs-mac-mini.json").write_text(json.dumps({"machine": "maxxs-mac-mini", "collected_at": iso(1), "sessions": [
            session("working", "Чиню сессии"),
            session("waiting", "Нужен ответ", ask="Слить PR сейчас?", reply="Готово. Слить PR сейчас?"),
            session("stopped", "Упала"),
            session("waiting", "Отчиталась", reply="Готово, всё слито."),
        ]}))
        (self.daily / "github.json").write_text(json.dumps({"ok": True, "since": "2026-10-23", "collected_at": iso(10), "prs": [
            {"repo": "pirajoke/agent-dashboard", "number": 283, "title": "Настройки", "url": "https://github.com/pirajoke/agent-dashboard/pull/283",
             "state": "closed", "merged_at": iso(60 * 26), "updated_at": iso(60 * 26)},
            {"repo": "pirajoke/offrys", "number": 900, "title": "Черновик", "url": "https://github.com/pirajoke/offrys/pull/900",
             "state": "open", "draft": True, "updated_at": iso(30)},
            {"repo": "pirajoke/hq", "number": 1, "title": "Старый PR", "url": "javascript:alert(1)", "state": "open", "updated_at": iso(60 * 24 * 5)},
            {"repo": "pirajoke/hq", "number": 2, "title": "Закрыт", "state": "closed", "merged_at": None, "updated_at": iso(5)},
        ]}))

    def columns(self, owner=True):
        data = work_board.projection(self.live, self.daily, owner=owner, now=NOW)
        return data, {c["id"]: [card["title"] for card in c["cards"]] for c in data.get("columns", [])}

    def test_sessions_and_prs_land_in_their_columns(self):
        data, cols = self.columns()
        self.assertEqual(cols["wait"], ["Нужен ответ"])
        self.assertEqual(set(cols["work"]), {"Чиню сессии", "Черновик"})
        self.assertEqual(set(cols["stuck"]), {"Упала", "Старый PR"})
        self.assertEqual(cols["done"], ["Отчиталась", "Настройки"])  # newest first: history
        self.assertNotIn("Закрыт", sum(cols.values(), []))
        cards = {card["title"]: card for c in data["columns"] for card in c["cards"]}
        self.assertEqual(cards["Нужен ответ"]["need"], "Слить PR сейчас?")
        self.assertIsNone(cards["Старый PR"]["url"])
        self.assertEqual(cards["Настройки"]["tag"], "Слит #283")

    def test_pr_merged_since_the_snapshot_leaves_its_column(self):
        # Mark 2026-12-07: «когда я смержил карточка не пропала».
        github = json.loads((self.daily / "github.json").read_text())
        github["login"] = "pirajoke"
        (self.daily / "github.json").write_text(json.dumps(github))
        asked = []

        def check(login, keys):
            asked.append((login, sorted(keys)))
            return {"pirajoke/hq#1": {"merged_at": iso(2)}, "pirajoke/offrys#900": {"merged_at": None, "unknown": True}}

        data = work_board.projection(self.live, self.daily, owner=True, now=NOW, pr_check=check)
        cols = {c["id"]: [card["title"] for card in c["cards"]] for c in data["columns"]}
        self.assertEqual(asked, [("pirajoke", ["pirajoke/hq#1", "pirajoke/offrys#900"])])
        self.assertEqual(cols["stuck"], ["Упала"])
        self.assertEqual(cols["work"], ["Чиню сессии"])
        self.assertEqual(cols["done"][0], "Старый PR")
        cards = {card["title"]: card for c in data["columns"] for card in c["cards"]}
        self.assertEqual(cards["Старый PR"]["tag"], "Слит #1")

    def test_unreachable_github_keeps_the_snapshot(self):
        data = work_board.projection(self.live, self.daily, owner=True, now=NOW, pr_check=lambda login, keys: None)
        cols = {c["id"]: [card["title"] for card in c["cards"]] for c in data["columns"]}
        self.assertEqual(set(cols["stuck"]), {"Упала", "Старый PR"})

    def test_public_view_never_asks_github(self):
        def check(login, keys):
            raise AssertionError("public view must not call GitHub")
        work_board.projection(self.live, self.daily, owner=False, now=NOW, pr_check=check)

    def test_live_check_finds_closed_prs(self):
        replies = {"/search/issues": {"items": [{"repository_url": "https://api.github.com/repos/pirajoke/hq", "number": 1}]},
                   "/repos/pirajoke/offrys/pulls/813": {"state": "closed", "merged_at": "2026-12-07T15:00:00Z"}}
        calls = []

        def fake_get(path, params=None):
            calls.append(path)
            return replies[path]

        original = work_board._github_get
        work_board._github_get = fake_get
        work_board._live_open.update(login=None, at=0.0, open=None)
        work_board._live_closed.clear()
        try:
            closed = work_board.live_pr_check("pirajoke", ["pirajoke/hq#1", "pirajoke/offrys#813"])
            again = work_board.live_pr_check("pirajoke", ["pirajoke/hq#1", "pirajoke/offrys#813"])
        finally:
            work_board._github_get = original
            work_board._live_open.update(login=None, at=0.0, open=None)
            work_board._live_closed.clear()
        self.assertEqual(closed, {"pirajoke/offrys#813": {"merged_at": "2026-12-07T15:00:00Z", "closed_at": None}})
        self.assertEqual(again, closed)
        self.assertEqual(calls, ["/search/issues", "/repos/pirajoke/offrys/pulls/813"])  # cached

    def test_public_gets_only_counts(self):
        data, _ = self.columns(owner=False)
        self.assertEqual(data, {"state": "owner_required", "counts": {"wait": 1, "work": 2, "stuck": 2, "done": 2}})

    def test_missing_sources_still_give_a_board(self):
        data = work_board.projection(self.live / "none", self.daily / "none", owner=True, now=NOW)
        self.assertEqual(data["state"], "ready")
        self.assertFalse(data["sources"]["github"]["ok"])
        self.assertTrue(all(not c["cards"] for c in data["columns"]))


if __name__ == "__main__":
    unittest.main()
