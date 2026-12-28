"""«Сегодня»: уровни дня из файлов Jarvis. Только синтетические данные во временной папке."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dashboard_builder import today  # noqa: E402

NOW = datetime(2026, 12, 2, 19, 30, tzinfo=today.PARIS)  # среда; неделя 30.11 – 06.12
PAGE = (Path(__file__).resolve().parents[1] / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")


def no_cards(day):
    return None  # доска задач не ответила


class TodayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        patch = mock.patch.dict(os.environ, {"DASHBOARD_TODAY_HOME": self.tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def write(self, relative, data):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def chats(self, rows):
        path = self.home / "HQ" / "corp-crm" / "telegram" / "messages.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE messages (chat_id INTEGER, msg_id INTEGER, date TEXT, direction TEXT, text TEXT, "
                   "PRIMARY KEY (chat_id, msg_id))")
        for chat, (hours_ago, direction) in enumerate(rows, 1):
            at = (NOW.astimezone(timezone.utc) - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.execute("INSERT INTO messages VALUES (?, 1, ?, ?, 'секрет')", (chat, at, direction))
        db.commit()
        db.close()


class EmptyDay(TodayCase):
    def test_nothing_from_jarvis_gives_unknown_levels_not_zeros(self):
        view = today.overview(NOW, no_cards)
        self.assertEqual(view["state"], "ready")
        self.assertEqual(view["date"], "2026-12-02")
        self.assertIsNone(view["weather"])
        self.assertIsNone(view["main"])
        self.assertIsNone(view["week"])
        self.assertIsNone(view["talk"])
        self.assertEqual(view["jarvis"], {"seen": None, "actions": []})
        # Спорт знает свой знаменатель (цель недели), поэтому 0 тренировок — это честный 0 %.
        # Но одного уровня мало, чтобы называть среднее уровнем дня.
        self.assertEqual(view["levels"], {"body": 0, "tasks": None, "talk": None, "day": None})

    def test_broken_files_are_ignored(self):
        self.write("hermes-jarvis/day-plan-live/state/summary-cache.json", "[]")
        self.write("hermes-jarvis/state/close-journal.jsonl", "oops\n[1]\n{\"at\": \"x\"}\n")
        self.write("HQ/corp-crm/telegram/messages.db", "not a database")
        self.write(".agent-bridge/today-sport.json", {"days": ["2026-13-40", 5, None, "2026-12-01"]})
        view = today.overview(NOW, no_cards)
        self.assertIsNone(view["main"])
        self.assertIsNone(view["talk"])
        self.assertEqual(view["sport"]["days"], ["2026-12-01"])


class MainTasks(TodayCase):
    def test_day_tasks_come_from_the_board_and_not_from_the_jarvis_plan(self):
        # План Jarvis 07.12: в «главном» стояли результаты недели, а не дела. Страница его больше не читает.
        self.write("hermes-jarvis/day-plan-live/plans/2026-12-02.json", {"date": "2026-12-02", "blocks": [
            {"kind": "main", "items": [{"n": 1, "text": "Н1: результат недели", "page": ""}]}]})
        asked = []

        def cards(day):
            asked.append(day)
            return [{"text": " <b>Первое</b>  **дело** ", "done": False}, {"text": "Второе дело", "done": True},
                    {"text": "", "done": True}, "мусор", {"text": "Третье дело", "done": "да"}]

        view = today.overview(NOW, cards)
        self.assertEqual(asked, ["2026-12-02"])
        self.assertEqual(view["main"], {"items": [{"text": "Первое дело", "done": False},
                                                  {"text": "Второе дело", "done": True},
                                                  {"text": "Третье дело", "done": False}],
                                        "more": 0, "done": 1, "total": 3})
        self.assertEqual(view["levels"]["tasks"], 33)

    def test_card_in_progress_keeps_its_column(self):
        view = today.overview(NOW, lambda day: [{"text": "Делаю", "done": False, "doing": True},
                                                {"text": "Сделал", "done": True, "doing": True}])
        self.assertEqual(view["main"]["items"], [{"text": "Делаю", "done": False, "doing": True},
                                                 {"text": "Сделал", "done": True}])

    def test_long_day_counts_columns_over_all_cards(self):
        rows = [{"text": f"Делаю {n}", "done": False, "doing": True} for n in range(5)]
        rows += [{"text": "Жду", "done": False}, {"text": "Сделал", "done": True}]
        main = today.overview(NOW, lambda day: rows)["main"]
        self.assertEqual((len(main["items"]), main["more"]), (5, 2))
        self.assertEqual(main["columns"], {"todo": 1, "doing": 5, "done": 1})

    def test_nothing_planned_is_an_empty_day_without_a_level(self):
        view = today.overview(NOW, lambda day: [])
        self.assertEqual(view["main"], {"items": [], "more": 0, "done": 0, "total": 0})
        self.assertIsNone(view["levels"]["tasks"])

    def test_long_day_shows_the_first_cards_and_counts_all(self):
        rows = [{"text": f"Дело {n}", "done": n > 5} for n in range(1, 8)]
        main = today.overview(NOW, lambda day: rows)["main"]
        self.assertEqual([item["text"] for item in main["items"]], [f"Дело {n}" for n in range(1, 6)])
        self.assertEqual((main["more"], main["done"], main["total"]), (2, 2, 7))

    def board(self, calls, fail=False):
        from dashboard_builder import personal_kanban

        def card(number, lane, plan="", due="", state="open"):
            meta = {"project": "Личное", "lane": lane, "plan": plan, "due": due}
            return {"number": number, "title": f"Карточка {number}", "state": state, "updated_at": "x",
                    "body": f"текст\n{personal_kanban.marker(meta)}"}

        def api(method, path, payload=None):
            if path == "repos/x/HQ":
                return {"private": True}
            calls.append(path)
            if fail:
                raise RuntimeError("GitHub недоступен")
            if "state=closed" in path:
                return [card(4, "todo", plan="2026-12-02", state="closed"),
                        card(5, "todo", plan="2026-12-01", state="closed")]
            return [card(1, "todo", plan="2026-12-02"), card(2, "doing", due="2026-12-02"),
                    card(3, "todo", plan="2026-12-03"), {"number": 9, "title": "Не карточка", "state": "open", "body": ""}]

        real = personal_kanban.Board  # до подмены, иначе подмена вызовет саму себя
        return lambda: real(api=api, repo="x/HQ")

    def test_board_cards_planned_or_due_today_open_and_closed_today(self):
        calls = []
        today._CARDS.clear()
        self.addCleanup(today._CARDS.clear)
        with mock.patch("dashboard_builder.personal_kanban.Board", self.board(calls)):
            rows = today.day_cards("2026-12-02")
            self.assertEqual(rows, [{"text": "Карточка 2", "done": False, "doing": True}, {"text": "Карточка 1", "done": False},
                                    {"text": "Карточка 4", "done": True}])
            seen = len(calls)
            self.assertEqual(today.day_cards("2026-12-02"), rows)
            self.assertEqual(len(calls), seen, "second read within a minute comes from the cache")
        # Закрытые берутся только те, что менялись с полуночи по Парижу (23:00 UTC накануне).
        self.assertTrue(any("state=closed" in path and "since=2026-12-01T23%3A00%3A00Z" in path for path in calls))

    def test_board_failure_is_unknown_and_not_an_empty_day(self):
        today._CARDS.clear()
        self.addCleanup(today._CARDS.clear)
        with mock.patch("dashboard_builder.personal_kanban.Board", self.board([], fail=True)):
            self.assertIsNone(today.day_cards("2026-12-02"))
            view = today.overview(NOW)
        self.assertIsNone(view["main"])
        self.assertIsNone(view["levels"]["tasks"])


class WeekWeatherJarvis(TodayCase):
    def test_week_results_only_for_the_current_week(self):
        self.write("HQ/hq/jarvis-topics/week.md", "# 📆 Неделя 30.11 – 06.12.2026\n\nИсточник\n\n1. Первый\n2) Второй\n3. Третий\n4. Лишний\n")
        self.write("HQ/hq/jarvis-topics/week-marks.json", {"1": "✅", "2": "✖"})
        week = today.overview(NOW, no_cards)["week"]
        self.assertEqual(week, {"items": [{"text": "Первый", "mark": "done"}, {"text": "Второй", "mark": "open"},
                                          {"text": "Третий", "mark": "unknown"}], "done": 1, "total": 3, "to": "2026-12-06"})
        self.write("HQ/hq/jarvis-topics/week-marks.json", {"1": ["✅"], "2": 7})  # кривые отметки = «не отмечено»
        self.assertEqual([i["mark"] for i in today.overview(NOW, no_cards)["week"]["items"]], ["unknown"] * 3)
        self.write("HQ/hq/jarvis-topics/week.md", "# 📆 Неделя 23.11 – 29.11.2026\n\n1. Прошлая неделя\n")
        self.assertIsNone(today.overview(NOW, no_cards)["week"])

    def test_weather_of_another_day_is_hidden_and_text_is_bounded(self):
        cache = {"day": "2026-12-02", "at": NOW.timestamp() - 600, "weather": {
            "city": "Париже", "now": 4.4, "min": 2, "max": 5, "rain": 150, "text": "дождь " * 40,
            "sunrise": "08:28", "sunset": "<b>16"}}
        self.write("hermes-jarvis/day-plan-live/state/summary-cache.json", cache)
        view = today.overview(NOW, no_cards)
        self.assertEqual(view["weather"]["now"], 4)
        self.assertIsNone(view["weather"]["rain"])
        self.assertEqual(view["weather"]["sunset"], "")
        self.assertLessEqual(len(view["weather"]["text"]), 60)
        self.assertNotIn("city", view["weather"])
        self.assertEqual(view["jarvis"]["seen"], "19:20")
        self.write("hermes-jarvis/day-plan-live/state/summary-cache.json", {**cache, "day": "2026-12-01"})
        self.assertIsNone(today.overview(NOW, no_cards)["weather"])

    def test_actions_are_todays_known_kinds_newest_first(self):
        at = lambda hour: NOW.replace(hour=hour, minute=5).timestamp()
        rows = [{"at": at(9), "kind": "cc_create", "title": "Завёл утром", "pos": "p1", "cc": "cc1"},
                {"at": at(15), "kind": "cc_close", "title": "Закрыл днём"},
                {"at": at(16), "kind": "something_else", "title": "Чужой тип"},
                {"at": at(12) - 86400, "kind": "cc_create", "title": "Вчера"},
                {"undo_of": "x", "at": at(17), "reopened": ["текст"]}]
        self.write("hermes-jarvis/state/close-journal.jsonl", "\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
        self.assertEqual(today.overview(NOW, no_cards)["jarvis"]["actions"],
                         [{"time": "15:05", "kind": "closed", "title": "Закрыл днём"},
                          {"time": "09:05", "kind": "created", "title": "Завёл утром"}])


class Talk(TodayCase):
    def test_counts_chats_where_the_other_side_waits_longer_than_a_day(self):
        # Свежий входящий, мой ответ, два ожидающих дольше суток, чат вне окна в 14 дней.
        self.chats([(2, "in"), (30, "out"), (30, "in"), (24 * 5, "in"), (24 * 20, "in")])
        view = today.overview(NOW, no_cards)
        self.assertEqual(view["talk"], {"active": 4, "waiting": 2, "window_days": 14, "oldest_days": 5})
        self.assertEqual(view["levels"]["talk"], 50)
        self.assertEqual(view["levels"]["day"], 25)  # тело 0 % и общение 50 %; дела неизвестны и в среднее не идут
        self.assertNotIn("секрет", json.dumps(view, ensure_ascii=False))

    def test_no_chats_in_window_gives_no_level(self):
        self.chats([(24 * 30, "in")])
        view = today.overview(NOW, no_cards)
        self.assertEqual(view["talk"]["active"], 0)
        self.assertIsNone(view["levels"]["talk"])


class Sport(TodayCase):
    def test_mark_and_unmark_write_one_private_file(self):
        view = today.mark_sport({"day": "2026-12-02", "done": True}, NOW, no_cards)
        today.mark_sport({"day": "2026-11-30", "done": True}, NOW, no_cards)
        view = today.mark_sport({"day": "2026-11-28", "done": True}, NOW, no_cards)
        self.assertEqual(view["sport"], {"today": True, "week": 2, "goal": 3, "days": ["2026-12-02"]})
        self.assertEqual(view["levels"]["body"], 67)
        path = self.home / ".agent-bridge" / "today-sport.json"
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["days"], ["2026-11-28", "2026-11-30", "2026-12-02"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in path.parent.iterdir()], ["today-sport.json"])
        view = today.mark_sport({"day": "2026-12-02", "done": False}, NOW, no_cards)
        self.assertFalse(view["sport"]["today"])

    def test_more_than_the_goal_is_still_a_hundred(self):
        for day in ("2026-11-30", "2026-12-01", "2026-12-02"):
            today.mark_sport({"day": day, "done": True}, NOW, no_cards)
        self.write(".agent-bridge/today-sport.json", {"days": ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03"]})
        self.assertEqual(today.overview(NOW + timedelta(days=1), no_cards)["levels"]["body"], 100)

    def test_bad_marks_are_refused(self):
        for body in (None, [], {"day": "2026-12-02"}, {"day": "2026-12-02", "done": "yes"}, {"day": 5, "done": True}):
            with self.assertRaisesRegex(ValueError, "day_and_done_required|day_out_of_range"):
                today.mark_sport(body, NOW, no_cards)
        for day in ("2026-12-03", "2026-09-01", "../../etc", "2026-02-30"):
            with self.assertRaisesRegex(ValueError, "day_out_of_range"):
                today.mark_sport({"day": day, "done": True}, NOW, no_cards)
        self.assertFalse((self.home / ".agent-bridge").exists())


class ServerAndPage(TodayCase):
    def call(self, method, path, body=None, token="fixture-owner", origin=None):
        """Через настоящий обработчик сервера, без сети."""
        import importlib.util
        import io
        builder = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("dashboard_today_route_test", builder / "dashboard-server-m4.py")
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
        with (mock.patch.object(server, "_dashboard_run_token", return_value="fixture-owner"),
              mock.patch.object(server.Handler, "_cloudflare_access_owner", return_value=False),
              mock.patch.object(server.today_view, "day_cards", no_cards)):
            handler.do_POST() if method == "POST" else handler.do_GET()
        return out

    def test_overview_route_is_owner_only(self):
        self.write(".agent-bridge/today-sport.json", {"days": ["2026-12-01"]})
        for token in (None, "wrong"):
            refused = self.call("GET", "/api/today", token=token)
            self.assertEqual(refused["status"], 401)
            self.assertNotIn("sport", refused["payload"])
        allowed = self.call("GET", "/api/today")
        self.assertEqual((allowed["status"], allowed["payload"]["state"]), (200, "ready"))

    def test_sport_route_is_owner_only_and_checks_the_body(self):
        day = datetime.now(today.PARIS).date().isoformat()
        mark = {"day": day, "done": True}
        self.assertEqual(self.call("POST", "/api/today/sport", mark, token=None)["status"], 401)
        self.assertEqual(self.call("POST", "/api/today/sport", mark, origin="https://evil.example")["status"], 403)
        self.assertEqual(self.call("POST", "/api/today/sport", {"day": "2020-01-01", "done": True})["status"], 400)
        self.assertEqual(self.call("POST", "/api/today/sport", {"day": day, "done": True, "pad": "x" * 600})["status"], 400)
        self.assertFalse((self.home / ".agent-bridge").exists())  # отказы ничего не записали
        saved = self.call("POST", "/api/today/sport", mark, origin="http://localhost:9999")
        self.assertEqual(saved["status"], 200)
        self.assertTrue(saved["payload"]["sport"]["today"])

    def test_page_has_no_owner_data_and_no_hours(self):
        block = PAGE.split('<div class="td" id="td">', 1)[1].split('<button type="button" class="td-more"', 1)[0]
        for card in ("td-hero", "td-main", "td-week", "td-sport", "td-jarvis"):
            self.assertRegex(block, rf'id="{card}"[^>]*></article>')  # пусто до ответа /api/today
        strip = PAGE.split("function mmRenderWeek(data) {", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("работы", strip)
        done = PAGE.split("function mmRenderDoneToday() {", 1)[1].split("\n}\n", 1)[0]
        self.assertNotIn("minutes", done)


if __name__ == "__main__":
    unittest.main()
