"""Monday digest in Telegram (Mark 2026-10-22)."""
from __future__ import annotations

import importlib.util
import io
import json
from datetime import date, datetime, timezone
from pathlib import Path
import plistlib
import tempfile
import unittest

BUILDER = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("weekly_digest_test", BUILDER / "weekly_digest.py")
DIGEST = importlib.util.module_from_spec(spec)
spec.loader.exec_module(DIGEST)
import sys
sys.path.insert(0, str(BUILDER))
from dashboard_builder import weekly_reports as REPORTS  # noqa: E402
TOKEN = "123456789:" + "A" * 35


def project(name, claude, codex, merged=0, main=True, bullet=None, day="2026-10-20"):
    pad = [0] * 7
    return {"id": name.lower(), "name": name, "main": main,
            "daily_claude_minutes": pad + [claude, 0, 0, 0, 0, 0, 0, 999],
            "daily_codex_minutes": pad + [codex, 0, 0, 0, 0, 0, 0, 999],
            "daily_prs_merged": pad + [merged, 0, 0, 0, 0, 0, 0, 5],
            "last_summary": {"date": day, "bullets": [bullet]} if bullet else None}


class ComposeTests(unittest.TestCase):
    def test_numbers_projects_and_waiting(self):
        projection = {"traction": {"last_7": {"total_minutes": 600, "claude_minutes": 420, "codex_minutes": 180, "prs_merged": 7},
                                   "previous_7": {"total_minutes": 300}},
                      "projects": [project("Lexi", 0, 60), project("Command Center", 300, 120, 4, bullet="Сайт сам предлагает обновиться"),
                                   project("tmp-folder", 30, 0, main=False), project("Idle", 0, 0),
                                   project("hq", 10, 0, 3, main=False),
                                   project("ss-sorter-ab12cd", 5, 0, main=False, bullet="Скрин разложен"),
                                   project("hermes-nikita", 20, 0, main=False, bullet="Бот Никиты снова отвечает")]}
        text = DIGEST.compose(projection, [{"text": "Поставить ИБП"}], date(2026, 10, 26))
        self.assertTrue(text.startswith("Итоги недели · 19 окт – 25 окт\n\n"))
        # Max 2026-12-08 «не говори тех языком», «про часы убери»: plain words, no hours, no PR counts.
        self.assertIn("За неделю продвинулись 2 проекта, главное по каждому ниже.", text)
        blocks = text.split("\n\n")
        self.assertEqual(blocks[2].splitlines(), [
            "🧭 Command Center: Сайт сам предлагает обновиться",
            "🤖 Бот Никиты: Снова отвечает",
        ])
        self.assertEqual(blocks[3], "➕ Ещё работали: HQ, Lexi")  # PRs or an hour without a plain line: named only
        for junk in ("tmp-folder", "ss-sorter", "Скрин", "Idle", "мин", "PR", "Claude Code", "Codex", " ч"):
            self.assertNotIn(junk, text)
        today_summary = DIGEST.compose({"traction": {}, "projects": [project("Lexi", 60, 0, bullet="Сегодняшняя строка", day="2026-10-26")]},
                                       [], date(2026, 10, 26))
        self.assertNotIn("Сегодняшняя строка", today_summary)
        self.assertIn("👉 Ждёт тебя (1)\n1. Поставить ИБП", text)
        self.assertTrue(text.endswith("🔗 Подробно: https://command.meshly.fr/?tab=weekly"))
        self.assertNotIn("999", text)  # today's unfinished day is not counted

    def test_telegram_version_is_html_with_a_quote(self):
        projection = {"traction": {"last_7": {"total_minutes": 120, "prs_merged": 1}},
                      "projects": [project("Lexi", 60, 0, 1, bullet="Кнопка <Старт> & меню")]}
        data = DIGEST.digest_data(projection, [{"text": "Да/нет <b>"}], date(2026, 10, 26))
        html = DIGEST.render_html(data)
        self.assertTrue(html.startswith("📊 <b>Итоги недели · 19 окт – 25 окт</b>\n\n"))
        self.assertIn("<blockquote>📚 Lexi: Кнопка &lt;Старт&gt; &amp; меню</blockquote>", html)
        self.assertIn("<b>👉 Ждёт тебя (1)</b>\n1. Да/нет &lt;b&gt;", html)
        self.assertEqual(DIGEST.html_chunks(data), [html])

    def test_long_html_never_cuts_a_tag(self):
        projects = [project(f"Проект {i}", 60 + i, 0, 1, bullet="длинная строка " * 6) for i in range(10)]
        blocks = [{"name": f"Направление {i}", "projects": [f"P{i}"], "done": ["x" * 80] * 20, "waiting": [], "next": []}
                  for i in range(5)]
        data = DIGEST.digest_data({"traction": {"last_7": {"total_minutes": 600}}, "projects": projects}, [], date(2026, 10, 26), blocks)
        parts = DIGEST.html_chunks(data, limit=1500)
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(len(part), 1500)
            self.assertEqual(part.count("<blockquote>"), part.count("</blockquote>"))
            self.assertEqual(part.count("<b>"), part.count("</b>"))
        huge = {"name": "N", "projects": ["N"], "done": ["&" * 3000], "waiting": [], "next": []}
        data = DIGEST.digest_data({"traction": {}, "projects": []}, [], date(2026, 10, 26), [huge])
        parts = DIGEST.html_chunks(data, limit=1000)
        self.assertTrue(all(len(part) <= 1000 for part in parts))
        self.assertTrue(all(not part.rstrip().endswith(("&", "&a", "&am")) for part in parts))
        self.assertEqual("".join(parts).count("&amp;"), 3000)

    def test_shared_financial_folder_is_not_called_offrys(self):
        text = DIGEST.compose({"traction": {}, "projects": [project("Offrys / Financial OS", 60, 0, 1, bullet="Аренда")]},
                              [], date(2026, 10, 26))
        self.assertIn("💼 Offrys / Financial OS: Аренда", text)
        self.assertIn("За неделю продвинулся 1 проект", text)

    def test_directions_keep_a_gap_between_them(self):
        blocks = [{"name": n, "projects": [n], "done": ["x"], "waiting": [], "next": []} for n in ("A", "B")]
        text = DIGEST.compose({"traction": {}, "projects": []}, [], date(2026, 10, 26), blocks)
        self.assertIn("• x\n\n▸ B", text)

    def test_an_empty_week_says_so(self):
        text = DIGEST.compose({"traction": {}, "projects": []}, [], date(2026, 10, 26))
        self.assertIn("За неделю работы в проектах не было.", text)
        self.assertNotIn("0 мин", text)


class StoryTests(unittest.TestCase):
    """The page shows the same week as the Telegram message (Max 2026-12-08 «покажи лучшую версию»)."""

    def test_story_matches_the_message(self):
        projection = {"traction": {"last_7": {"total_minutes": 600, "claude_minutes": 420, "codex_minutes": 180, "prs_merged": 7},
                                   "previous_7": {"total_minutes": 300}},
                      "projects": [project("Lexi", 0, 60), project("Command Center", 300, 120, 4, bullet="Сайт сам предлагает обновиться"),
                                   project("tmp-folder", 30, 0, main=False), project("hq", 10, 0, 3, main=False)]}
        data = DIGEST.digest_data(projection, [], date(2026, 10, 26))
        story = DIGEST.story(data)
        self.assertEqual(story["gist"], "За неделю продвинулся 1 проект, главное по каждому ниже.")
        self.assertEqual(story["items"], [
            {"emoji": "🧭", "name": "Command Center", "text": "Сайт сам предлагает обновиться"}])
        self.assertEqual(story["rest"], ["HQ", "Lexi"])
        self.assertEqual(story["split"], "")
        self.assertEqual(story["version"], 2)
        text = DIGEST.render(data)
        for item in story["items"]:
            self.assertIn(f"{item['emoji']} {item['name']}: {item['text']}", text)

    def test_empty_week_and_old_json_without_numbers(self):
        story = DIGEST.story({"numbers": {}, "moved": []})
        self.assertEqual(story, {"version": 2, "gist": "За неделю работы в проектах не было.", "items": [], "rest": [], "split": ""})
        # Work without a plain line is not «no work» (Codex review on #292).
        quiet = DIGEST.story({"numbers": {"total_minutes": 30, "prs_merged": 1}, "moved": [{"name": "Lexi", "minutes": 30, "prs_merged": 1}]})
        self.assertEqual(quiet["gist"], "Работа шла, но описаний результатов за неделю нет.")

    def test_each_project_says_what_it_got_from_the_day_lines(self):
        summaries = {"2026-10-24": {"projects": {"command-center": ["Раздел «Деньги» в новом дизайне"]}},
                     "2026-10-21": {"projects": {"command-center": ["Все SIM-карты на одной странице", "Раздел «Деньги» в новом дизайне"]}},
                     "2026-10-26": {"projects": {"command-center": ["Сегодняшнее не берём"]}}}
        cc = {**project("Command Center", 300, 0, 19), "id": "command-center"}
        data = DIGEST.digest_data({"traction": {}, "projects": [cc]}, [], date(2026, 10, 26), None, summaries)
        self.assertEqual(data["moved"][0]["points"], ["Раздел «Деньги» в новом дизайне", "Все SIM-карты на одной странице"])
        # Mid-week (Tuesday 27 Oct) only Monday 26 Oct belongs to the week, not Sunday 25 Oct.
        midweek = DIGEST.digest_data({"traction": {}, "projects": [{**cc, "daily_claude_minutes": [0] * 13 + [60, 0]}]}, [],
                                     date(2026, 10, 27), None, {**summaries, "2026-10-25": {"projects": {"command-center": ["Воскресенье"]}}})
        self.assertEqual(midweek["moved"][0]["points"], ["Сегодняшнее не берём"])
        self.assertEqual(DIGEST.story(data)["items"][0]["text"],
                         "Раздел «Деньги» в новом дизайне. Все SIM-карты на одной странице")

    def test_saved_week_gets_the_day_lines_by_project_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "summaries").mkdir()
            (root / "summaries" / "2026-12-03.json").write_text(json.dumps(
                {"date": "2026-12-03", "projects": {"command-center": ["Плитка «Где сейчас работа»"], "p-hq": ["Знания Jarvis в одном месте"]}}))
            (root / "summaries" / "2026-11-29.json").write_text(json.dumps(
                {"date": "2026-11-29", "projects": {"command-center": ["Строка прошлой недели"]}}))
            week = {"from": "2026-11-30", "to": "2026-12-06", "numbers": {"total_minutes": 60},
                    "moved": [{"name": "Command Center", "minutes": 60, "prs_merged": 19, "summary": None},
                              {"name": "hq", "minutes": 30, "prs_merged": 76, "summary": None}]}
            story = DIGEST.saved_story(week, root)
        self.assertEqual([item["text"] for item in story["items"]], ["Знания Jarvis в одном месте", "Плитка «Где сейчас работа»"])


class RunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sent = []

    def opener(self, request, timeout=None):
        self.sent.append((request.full_url, json.loads(request.data)))
        return io.BytesIO(json.dumps({"ok": True}).encode())

    def run_digest(self, **kwargs):
        return DIGEST.run(now=datetime(2026, 10, 26, 7, tzinfo=timezone.utc), root=self.root / "daily-work",
                          todo_file=self.root / "owner-todo.json", out=self.root / "out",
                          config_file=self.root / "telegram_digest.json", opener=self.opener,
                          inboxes=kwargs.pop("inboxes", []), **kwargs)

    def test_two_complete_weeks_are_compared(self):
        from unittest.mock import patch
        with patch.object(DIGEST, "work_projection", return_value={"traction": {}, "projects": []}) as projection:
            self.run_digest(dry_run=True)
        self.assertEqual(projection.call_args.kwargs["days"], 15)

    def test_without_config_it_saves_the_text_and_sends_nothing(self):
        result = self.run_digest()
        self.assertEqual((result["sent"], result["reason"]), (False, "telegram_not_configured"))
        self.assertTrue((self.root / "out" / "2026-10-19.md").read_text().startswith("Итоги недели"))
        self.assertEqual(self.sent, [])

    def test_sends_once_a_week_unless_forced(self):
        (self.root / "telegram_digest.json").write_text(json.dumps({"bot_token": TOKEN, "chat_id": "161537"}))
        (self.root / "owner-todo.json").write_text(json.dumps({"items": [{"text": "Решить по #61"}, {"text": "Сделано", "done": True}]}))
        self.assertTrue(self.run_digest()["sent"])
        url, body = self.sent[0]
        self.assertEqual(url, f"https://api.telegram.org/bot{TOKEN}/sendMessage")
        self.assertEqual((body["chat_id"], body["parse_mode"]), ("161537", "HTML"))
        self.assertIn("1. Решить по #61", body["text"])
        self.assertNotIn("Сделано", body["text"])
        self.assertEqual(self.run_digest()["reason"], "already_sent")
        self.assertTrue(self.run_digest(force=True)["sent"])
        self.assertEqual(len(self.sent), 2)

    def test_a_refusal_never_leaks_the_token(self):
        (self.root / "telegram_digest.json").write_text(json.dumps({"bot_token": TOKEN, "chat_id": "161537"}))

        def failing(request, timeout=None):
            raise OSError(f"cannot reach {request.full_url}")
        result = DIGEST.run(now=datetime(2026, 10, 26, 7, tzinfo=timezone.utc), root=self.root / "dw",
                            todo_file=self.root / "none.json", out=self.root / "out",
                            config_file=self.root / "telegram_digest.json", opener=failing)
        self.assertFalse(result["sent"])
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertNotIn(TOKEN, (self.root / "out" / "status.json").read_text())

    def test_bad_config_is_not_used(self):
        for config in ({"bot_token": "nope", "chat_id": "1"}, {"bot_token": TOKEN, "chat_id": "x;rm"}, []):
            (self.root / "telegram_digest.json").write_text(json.dumps(config))
            self.assertIsNone(DIGEST.load_config(self.root / "telegram_digest.json"))


class WeeklyNotesTests(unittest.TestCase):
    setUp = RunTests.setUp
    opener = RunTests.opener

    NOTE = """---
project: HARDWARE
direction: AI-инфраструктура
week: 2026-11-04
---
# Итоги HARDWARE

## ✅ Сделано
- Mac mini на ИБП
- [x] Time Machine на Seagate 4 ТБ

## Ждёт тебя:
1. Выбрать модель ИБП

## Дальше
* Сетевой бэкап MacBook Pro

## Заметки
- это не попадает в сводку
"""

    def inbox(self):
        folder = self.root / "inbox"
        folder.mkdir(exist_ok=True)
        return folder

    def test_note_is_parsed_into_three_lists(self):
        note = REPORTS.parse_note(self.NOTE)
        self.assertEqual(note["meta"]["project"], "HARDWARE")
        self.assertEqual(note["done"], ["Mac mini на ИБП", "Time Machine на Seagate 4 ТБ"])
        self.assertEqual(note["waiting"], ["Выбрать модель ИБП"])
        self.assertEqual(note["next"], ["Сетевой бэкап MacBook Pro"])

    def test_week_comes_from_front_matter_then_file_name(self):
        inbox = self.inbox()
        (inbox / "hardware.md").write_text(self.NOTE)
        (inbox / "2026-11-08-jobradar.md").write_text("---\nproject: Job Radar\n---\n## Сделано\n- Релиз 1.2\n")
        (inbox / "2026-10-30-old.md").write_text("## Сделано\n- Прошлая неделя\n")
        (inbox / "2026-11-05-empty.md").write_text("Просто текст без списков\n")
        notes = REPORTS.collect_notes(date(2026, 11, 2), [inbox, self.root / "missing"])
        self.assertEqual(sorted(n["project"] for n in notes), ["HARDWARE", "Job Radar"])
        self.assertEqual(next(n for n in notes if n["project"] == "Job Radar")["direction"], "Job Radar")

    def test_directions_merge_projects_and_drop_duplicates(self):
        blocks = REPORTS.group_by_direction([
            {"project": "HARDWARE", "direction": "AI-инфраструктура", "done": ["ИБП"], "waiting": [], "next": []},
            {"project": "IT отдел", "direction": "ai-инфраструктура", "done": ["ибп", "Tailscale"], "waiting": ["Да/нет"], "next": []},
        ])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["projects"], ["HARDWARE", "IT отдел"])
        self.assertEqual(blocks[0]["done"], ["ИБП", "Tailscale"])

    def test_manual_build_mid_week_saves_but_does_not_mark_sent(self):
        inbox = self.inbox()
        (inbox / "hardware.md").write_text(self.NOTE)
        (self.root / "telegram_digest.json").write_text(json.dumps({"bot_token": TOKEN, "chat_id": "161537"}))
        saturday = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
        kwargs = dict(now=saturday, root=self.root / "dw", todo_file=self.root / "none.json", out=self.root / "out",
                      config_file=self.root / "telegram_digest.json", opener=self.opener, inboxes=[inbox], manual=True)
        result = DIGEST.run(**kwargs)
        self.assertEqual((result["week"], result["sent"], result["reason"], result["notes"]), ("2026-11-02", False, "built", 1))
        self.assertEqual(self.sent, [])
        saved = json.loads((self.root / "out" / "2026-11-02.json").read_text())
        self.assertEqual(saved["title"], "Итоги недели · 2 ноя – 6 ноя")
        self.assertEqual(saved["directions"][0]["name"], "AI-инфраструктура")
        text = (self.root / "out" / "2026-11-02.md").read_text()
        self.assertIn("🗂 По направлениям\n▸ AI-инфраструктура (HARDWARE)\nСделано:\n• Mac mini на ИБП", text)
        self.assertIn("Ждёт тебя:\n• Выбрать модель ИБП", text)
        self.assertIn("Дальше:\n• Сетевой бэкап MacBook Pro", text)
        self.assertNotIn("не попадает", text)
        self.assertTrue(DIGEST.run(**kwargs, send_now=True)["sent"])
        status = json.loads((self.root / "out" / "status.json").read_text())
        self.assertNotIn("sent_week", status)
        self.assertEqual(status["last_manual"]["sent"], True)

    def test_history_is_newest_first_and_keeps_old_text_weeks(self):
        out = self.root / "out"
        out.mkdir()
        (out / "2026-10-19.md").write_text("Итоги недели · 19 окт – 25 окт\n\nСтарый текст\n")
        (out / "2026-10-26.json").write_text(json.dumps({"title": "Итоги недели · 26 окт – 1 ноя", "directions": [], "text": "x"}))
        (out / "2026-10-26.md").write_text("x\n")
        (out / "status.json").write_text("{}")
        weeks = REPORTS.history(out)
        self.assertEqual([w["week"] for w in weeks], ["2026-10-26", "2026-10-19"])
        self.assertEqual(weeks[1]["title"], "Итоги недели · 19 окт – 25 окт")
        self.assertEqual(REPORTS.history(self.root / "nowhere"), [])

    def test_long_text_is_split_for_telegram(self):
        parts = DIGEST.chunks("\n".join(f"• пункт {i} " + "x" * 90 for i in range(100)))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part) <= DIGEST.TELEGRAM_LIMIT for part in parts))


class WeeklyEndpointTests(unittest.TestCase):
    """GET /api/weekly and POST /api/weekly/build on the Command Center server."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("dashboard_weekly_test", BUILDER / "dashboard-server-m4.py")
        cls.SERVER = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.SERVER)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        (self.out / "2026-10-26.md").write_text("Итоги недели · 26 окт – 1 ноя\n\nСекретная строка\n")

    def call(self, method, path, body=None, *, token="fixture-owner", origin=None, host="localhost:9999"):
        from unittest.mock import patch
        server = self.SERVER
        handler = server.Handler.__new__(server.Handler)
        handler.path, handler.command = path, method
        data = json.dumps(body or {}).encode()
        handler.headers = {"Host": host, "Content-Length": str(len(data)), "Content-Type": "application/json"}
        if token is not None:
            handler.headers["X-Dashboard-Run-Token"] = token
        if origin is not None:
            handler.headers["Origin"] = origin
        handler.rfile = io.BytesIO(data)
        output = {}
        handler._json_response = lambda status, payload: output.update(status=status, payload=payload)
        self.runs = []

        class Digest:
            @staticmethod
            def run(**kwargs):
                self.runs.append(kwargs)
                return {"week": "2026-11-02", "sent": kwargs["send_now"], "reason": "built", "notes": 1, "text": "x"}
        with (patch.object(server, "WEEKLY_DIGEST_DIR", self.out),
              patch.object(server, "_weekly_digest_module", return_value=Digest),
              patch.object(server, "_dashboard_run_token", return_value="fixture-owner"),
              patch.object(server.Handler, "_cloudflare_access_owner", return_value=False)):
            getattr(handler, f"do_{method}")()
        return output

    def test_saved_weeks_get_the_story_for_the_page(self):
        (self.out / "2026-11-02.json").write_text(json.dumps({"week": "2026-11-02", "title": "t", "numbers": {"total_minutes": 60}, "moved": []}))
        with __import__("unittest.mock").mock.patch.object(self.SERVER, "WEEKLY_DIGEST_DIR", self.out), \
             __import__("unittest.mock").mock.patch.object(self.SERVER, "_weekly_digest_module", return_value=DIGEST):
            weeks = self.SERVER._weekly_payload(True)["weeks"]
        self.assertEqual(weeks[0]["story"]["gist"], "Работа шла, но описаний результатов за неделю нет.")
        self.assertNotIn("story", weeks[1])  # a text-only week stays text

    def test_owner_reads_the_weeks_others_only_a_count(self):
        owner = self.call("GET", "/api/weekly")
        self.assertEqual(owner["payload"]["weeks"][0]["week"], "2026-10-26")
        for host in ("localhost:9999", "command.meshly.fr"):
            public = self.call("GET", "/api/weekly", token=None, host=host)
            self.assertEqual(public["payload"], {"ok": True, "owner_view": False, "count": 1})
            self.assertNotIn("Секретная", json.dumps(public, ensure_ascii=False))

    def test_build_is_owner_only_and_sends_only_when_asked(self):
        built = self.call("POST", "/api/weekly/build", {}, origin="http://localhost:9999")
        self.assertEqual((built["status"], built["payload"]["build"]["sent"]), (200, False))
        self.assertEqual(self.runs[0], {"manual": True, "send_now": False})
        self.call("POST", "/api/weekly/build", {"send": True})
        self.assertEqual(self.runs[0]["send_now"], True)
        self.assertEqual(self.call("POST", "/api/weekly/build", {}, token=None)["status"], 401)
        self.assertEqual(self.runs, [])
        self.assertEqual(self.call("POST", "/api/weekly/build", {}, origin="https://evil.example")["status"], 403)


class InstallTests(unittest.TestCase):
    def test_plist_runs_on_monday_morning_and_deploy_installs_it(self):
        plist = plistlib.loads((BUILDER / "launchd" / "com.pirajoke.weekly-digest.plist.template").read_bytes())
        self.assertEqual(plist["StartCalendarInterval"], {"Weekday": 1, "Hour": 9, "Minute": 0})
        deploy = (BUILDER / "deploy_to_scripts.sh").read_text()
        self.assertIn('cp "$SRC_DIR/weekly_digest.py"', deploy)
        self.assertIn("com.pirajoke.weekly-digest", deploy)


if __name__ == "__main__":
    unittest.main()
