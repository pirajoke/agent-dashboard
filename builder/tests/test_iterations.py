"""«Итерации»: выбор текущей итерации, правки со страницы и доступ только владельцу. Только синтетические данные."""
import json
import os
import stat
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard_builder import iterations  # noqa: E402

NOW = datetime(2026, 12, 13, 18, 0, tzinfo=iterations.PARIS)  # воскресенье; неделя 07.12 – 13.12
PAGE = (Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")


def plan():
    return {"iterations": [
        {"id": "wk000001", "level": "week", "from": "2026-12-07", "to": "2026-12-13", "goal": "Пример недели",
         "items": [{"id": "it000001", "text": "Пример: первый пункт", "done": True},
                   {"id": "it000002", "text": "Пример: второй пункт", "done": False}]},
        {"id": "wk000002", "level": "week", "from": "2026-12-14", "to": "2026-12-20", "goal": "Следующая", "items": []},
        {"id": "yr000001", "level": "year", "from": "2027-01-01", "to": "2027-12-31", "goal": "Пример года", "items": []},
        {"id": "bad", "level": "decade", "from": "2026-01-01", "to": "2026-12-31"},  # неизвестный уровень пропускается
        {"id": "bad2", "level": "month", "from": "2026-12-31", "to": "2026-12-01"},  # конец раньше начала
        {"id": "five0001", "level": "five", "from": "2026-01-01", "to": "2031-12-31", "items": {"not": "a list"}},
    ]}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        patch = mock.patch.dict(os.environ, {"DASHBOARD_TODAY_HOME": self.tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def write(self, data):
        path = self.home / ".agent-bridge" / "iterations.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def level(self, view, name):
        return next(row for row in view["levels"] if row["level"] == name)["current"]


class Overview(Case):
    def test_no_file_gives_every_level_empty(self):
        view = iterations.overview(NOW)
        self.assertEqual((view["state"], view["count"]), ("ready", 0))
        self.assertEqual([row["level"] for row in view["levels"]], list(iterations.LEVELS))
        self.assertTrue(all(row["current"] is None for row in view["levels"]))

    def test_current_week_then_upcoming_year_and_broken_rows_skipped(self):
        self.write(plan())
        view = iterations.overview(NOW)
        week = self.level(view, "week")
        self.assertEqual((week["id"], week["done"], week["total"], week["state"], week["days_left"]),
                         ("wk000001", 1, 2, "now", 0))
        year = self.level(view, "year")
        self.assertEqual((year["id"], year["state"]), ("yr000001", "ahead"))
        self.assertIsNone(self.level(view, "month"))
        self.assertEqual(self.level(view, "five")["items"], [])
        self.assertEqual(view["count"], 4)

    def test_next_day_moves_to_next_week(self):
        self.write(plan())
        later = NOW.replace(day=14)
        self.assertEqual(self.level(iterations.overview(later), "week")["id"], "wk000002")


class Changes(Case):
    def test_toggle_edit_add_remove_goal(self):
        self.write(plan())
        view = iterations.change({"op": "toggle", "iteration": "wk000001", "item": "it000002", "done": True}, NOW)
        self.assertEqual(self.level(view, "week")["done"], 2)
        view = iterations.change({"op": "edit", "iteration": "wk000001", "item": "it000001", "text": "  Новый\nтекст "}, NOW)
        self.assertEqual(self.level(view, "week")["items"][0]["text"], "Новый текст")
        view = iterations.change({"op": "add", "iteration": "wk000001", "text": "Третий"}, NOW)
        self.assertEqual(self.level(view, "week")["total"], 3)
        view = iterations.change({"op": "remove", "iteration": "wk000001", "item": "it000001"}, NOW)
        self.assertEqual([i["text"] for i in self.level(view, "week")["items"]], ["Пример: второй пункт", "Третий"])
        view = iterations.change({"op": "goal", "iteration": "wk000001", "text": "Цель"}, NOW)
        self.assertEqual(self.level(view, "week")["goal"], "Цель")
        path = self.home / ".agent-bridge" / "iterations.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn("bad", path.read_text(encoding="utf-8"))

    def test_create_uses_calendar_span(self):
        view = iterations.change({"op": "create", "level": "month"}, NOW)
        month = self.level(view, "month")
        self.assertEqual((month["from"], month["to"], month["items"]), ("2026-12-01", "2026-12-31", []))
        view = iterations.change({"op": "create", "level": "week"}, NOW)
        self.assertEqual((self.level(view, "week")["from"], self.level(view, "week")["to"]), ("2026-12-07", "2026-12-13"))

    def test_bad_requests_change_nothing(self):
        self.write(plan())
        before = (self.home / ".agent-bridge" / "iterations.json").read_text(encoding="utf-8")
        for body, error in [
            ({"op": "explode"}, ValueError), ({"op": "add", "iteration": "wk000001", "text": " "}, ValueError),
            ({"op": "toggle", "iteration": "wk000001", "item": "it000001", "done": "yes"}, ValueError),
            ({"op": "edit", "iteration": "nope", "item": "it000001", "text": "x"}, LookupError),
            ({"op": "remove", "iteration": "wk000001", "item": "nope"}, LookupError),
            ({"op": "create", "level": "decade"}, ValueError), ([], ValueError)]:
            with self.assertRaises(error):
                iterations.change(body, NOW)
        self.assertEqual((self.home / ".agent-bridge" / "iterations.json").read_text(encoding="utf-8"), before)

    def test_item_limit(self):
        data = plan()
        data["iterations"][0]["items"] = [{"id": f"it{n:06d}", "text": f"п{n}"} for n in range(iterations.MAX_ITEMS)]
        self.write(data)
        with self.assertRaises(ValueError):
            iterations.change({"op": "add", "iteration": "wk000001", "text": "лишний"}, NOW)


class ServerAndPage(Case):
    def call(self, method, path, body=None, token="fixture-owner", origin=None):
        import importlib.util
        import io
        builder = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("dashboard_iter_route_test", builder / "dashboard-server-m4.py")
        server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(server)
        handler = server.Handler.__new__(server.Handler)
        handler.path, handler.command = path, method
        data = json.dumps(body).encode() if body is not None else b""
        handler.headers = {"Host": "localhost:9999", "Content-Length": str(len(data)), "Content-Type": "application/json"}
        if token:
            handler.headers["X-Dashboard-Run-Token"] = token
        if origin:
            handler.headers["Origin"] = origin
        handler.rfile = io.BytesIO(data)
        out = {}
        handler._json_response = lambda status, payload: out.update(status=status, payload=payload)
        # The server asks for «now» itself; the fixture week must stay the current one on any day.
        overview, change = iterations.overview, iterations.change
        with (mock.patch.object(iterations, "overview", lambda now=None: overview(now or NOW)),
              mock.patch.object(iterations, "change", lambda body, now=None: change(body, now or NOW)),
              mock.patch.object(server, "_dashboard_run_token", return_value="fixture-owner"),
              mock.patch.object(server.Handler, "_cloudflare_access_owner", return_value=False)):
            handler.do_POST() if method == "POST" else handler.do_GET()
        return out

    def test_routes_are_owner_only(self):
        self.write(plan())
        for token in (None, "wrong"):
            refused = self.call("GET", "/api/iterations", token=token)
            self.assertEqual(refused["status"], 401)
            self.assertNotIn("levels", refused["payload"])
        self.assertEqual(self.call("GET", "/api/iterations")["status"], 200)
        add = {"op": "add", "iteration": "wk000001", "text": "Новый"}
        self.assertEqual(self.call("POST", "/api/iterations", add, token=None)["status"], 401)
        self.assertEqual(self.call("POST", "/api/iterations", add, origin="https://evil.example")["status"], 403)
        self.assertEqual(self.call("POST", "/api/iterations", {"op": "add", "iteration": "nope", "text": "x"})["status"], 404)
        self.assertEqual(self.call("POST", "/api/iterations", {"op": "add", "iteration": "wk000001", "text": "x" * 3000})["status"], 400)
        saved = self.call("POST", "/api/iterations", add, origin="http://localhost:9999")
        self.assertEqual(saved["status"], 200)
        self.assertEqual(self.level(saved["payload"], "week")["total"], 3)

    def test_page_card_is_empty_until_owner_data(self):
        self.assertRegex(PAGE, r'<article class="td-card td-iter" id="td-week" aria-labelledby="td-week-title"></article>')
        self.assertNotIn("Результаты недели", PAGE)
        self.assertIn("/api/iterations", PAGE)


if __name__ == "__main__":
    unittest.main()
