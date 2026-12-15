"""Агенты → Сессии (Mark 2026-10-25): every Claude Code and Codex session open on his Macs, in one place."""
from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

BUILDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BUILDER))

import live_sessions_collector as collector  # noqa: E402
from dashboard_builder.department_campus import DEPARTMENT_ZONES  # noqa: E402
from dashboard_builder.live_sessions import DEPARTMENT_RULES, ask_of, department_of, projection  # noqa: E402

spec = importlib.util.spec_from_file_location("dashboard_live_sessions_test", BUILDER / "dashboard-server-m4.py")
SERVER = importlib.util.module_from_spec(spec)
spec.loader.exec_module(SERVER)
PAGE = (BUILDER / "mac-mini-dashboard" / "index.html").read_text()
NOW = datetime(2026, 10, 25, 22, 0, tzinfo=timezone.utc)


def ts(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")


def write_jsonl(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n")
    return path


def claude_user(minutes_ago, text, **extra):
    return {"type": "user", "sessionId": "c1a2b3c4-0000", "timestamp": ts(minutes_ago), "cwd": "/tmp/agent-dashboard",
            "entrypoint": "cli", "message": {"role": "user", "content": text}, **extra}


def claude_assistant(minutes_ago, content, stop="end_turn"):
    return {"type": "assistant", "sessionId": "c1a2b3c4-0000", "timestamp": ts(minutes_ago), "cwd": "/tmp/agent-dashboard",
            "entrypoint": "cli", "message": {"role": "assistant", "stop_reason": stop, "content": content}}


TOOL_USE = [{"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "ls"}}]


class ClaudeStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "c1a2b3c4-0000.jsonl"

    def parse(self, records, links=None):
        write_jsonl(self.path, records)
        with patch.object(collector, "repo_for_cwd", return_value="pirajoke/agent-dashboard"):
            return collector.parse_claude(self.path, NOW, links)

    def test_answered_turn_waits_for_mark_with_title_and_reply(self):
        session = self.parse([
            claude_user(30, "Сделай дашборд сессий"),
            {"type": "ai-title", "aiTitle": "Дашборд сессий"},
            claude_assistant(5, [{"type": "text", "text": "Готово, PR открыт. token=abcdefghijk"}]),
        ])
        self.assertEqual(session["state"], "waiting")
        self.assertEqual(session["title"], "Дашборд сессий")
        self.assertEqual(session["project"], "agent-dashboard")
        self.assertIn("Готово, PR открыт", session["reply"])
        self.assertNotIn("abcdefghijk", session["reply"])
        self.assertIsNone(session["approval"])

    def test_ask_keeps_the_end_of_a_long_reply(self):
        long = "Сделал. " + "Проверил всё по шагам. " * 40 + "Сливать PR #154?"
        session = self.parse([claude_user(30, "go"), claude_assistant(5, [{"type": "text", "text": long}])])
        self.assertTrue(session["ask"].endswith("Сливать PR #154?"))
        self.assertTrue(session["ask"].startswith("Проверил"))
        self.assertEqual(ask_of(session["ask"]), "Сливать PR #154?")
        self.assertEqual(session["resume"], "cd /tmp/agent-dashboard && claude --resume c1a2b3c4-0000")

    def test_tool_call_left_waiting_reads_as_a_permission_question(self):
        waiting = self.parse([claude_user(10, "go"), claude_assistant(5, TOOL_USE, "tool_use")])
        self.assertEqual((waiting["state"], waiting["approval"]), ("approve", "Разрешить команду: ls"))
        self.assertEqual(self.parse([claude_user(1, "go"), claude_assistant(0.5, TOOL_USE, "tool_use")])["state"], "working")

    def test_tool_result_means_working_until_it_stalls(self):
        result = {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]}
        fresh = self.parse([claude_user(3, "go"), claude_assistant(2, TOOL_USE, "tool_use"),
                            {**claude_user(1, ""), "message": result}])
        self.assertEqual(fresh["state"], "working")
        stalled = self.parse([claude_user(40, "go"), claude_assistant(35, TOOL_USE, "tool_use"),
                              {**claude_user(30, ""), "message": result}])
        self.assertEqual(stalled["state"], "stopped")

    def test_interrupted_turn_waits(self):
        self.assertEqual(self.parse([claude_user(3, "go"), claude_user(1, "[Request interrupted by user]")])["state"], "waiting")

    def test_remote_control_link_is_found_even_deep_in_the_log(self):
        links = {}
        session = self.parse([claude_user(3, "go"),
                              {"type": "system", "content": "Remote Control: https://claude.ai/code/session_01ABCdefGHIjkl"},
                              claude_assistant(1, [{"type": "text", "text": "ok"}])], links)
        self.assertEqual(session["link"], "https://claude.ai/code/session_01ABCdefGHIjkl")
        self.assertEqual(links, {"c1a2b3c4-0000": "https://claude.ai/code/session_01ABCdefGHIjkl"})

    def test_link_is_searched_again_once_the_log_grows(self):
        links = {}
        first = self.parse([claude_user(3, "go"), claude_assistant(2, [{"type": "text", "text": "ok"}])], links)
        self.assertIsNone(first["link"])
        self.assertIsInstance(links["c1a2b3c4-0000"], dict)
        with self.path.open("a") as handle:
            handle.write(json.dumps({"type": "system", "content": "https://claude.ai/code/session_01LaterOnABC"}) + "\n")
        with patch.object(collector, "repo_for_cwd", return_value=None):
            later = collector.parse_claude(self.path, NOW, links)
        self.assertEqual(later["link"], "https://claude.ai/code/session_01LaterOnABC")

    def test_title_skips_wrappers_and_falls_back_to_the_project(self):
        wrapped = self.parse([claude_user(3, "[MESSAGE FROM NON-USER SOURCE] wake"), claude_assistant(1, [{"type": "text", "text": "ok"}])])
        self.assertEqual(wrapped["title"], "Сессия в agent-dashboard")
        renamed = self.parse([claude_user(3, "go"), {"type": "ai-title", "aiTitle": "Авто"},
                              {"type": "custom-title", "customTitle": "Моё имя"}, claude_assistant(1, [{"type": "text", "text": "ok"}])])
        self.assertEqual(renamed["title"], "Моё имя")

    def test_headless_runs_are_left_out(self):
        record = {**claude_user(1, "summarise"), "entrypoint": "sdk-cli"}
        self.assertIsNone(self.parse([record]))
        self.assertIsNone(self.parse([record], {}))

    def test_remote_control_and_project_threads_are_kept_although_they_start_as_sdk(self):
        start = {**claude_user(3, "Почини сессии"), "entrypoint": "sdk-cli"}
        link = {"type": "attachment", "attachment": {"text": "https://claude.ai/code/session_01ThreadABCdef"}}
        reply = {**claude_assistant(1, [{"type": "text", "text": "Работаю"}], stop=None), "entrypoint": "sdk-cli"}
        reply["message"]["content"] = TOOL_USE
        for links in (None, {}):
            session = self.parse([start, link, reply], links)
            self.assertIsNotNone(session)
            self.assertEqual(session["link"], "https://claude.ai/code/session_01ThreadABCdef")
            self.assertEqual(session["app"], "Тред проекта")


class CodexStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "rollout-2026-10-25T21-00-00-0199aaaa-bbbb-cccc-dddd-eeeeffff0000.jsonl"

    def meta(self, **extra):
        return {"type": "session_meta", "timestamp": ts(60), "payload": {
            "id": "0199aaaa-bbbb-cccc-dddd-eeeeffff0000", "cwd": "/tmp/shop", "originator": "Codex Desktop", **extra}}

    def parse(self, records, names=None):
        write_jsonl(self.path, records)
        with patch.object(collector, "repo_for_cwd", return_value=None):
            return collector.parse_codex(self.path, NOW, names or {})

    def test_finished_task_waits_and_opens_in_the_codex_app(self):
        session = self.parse([
            self.meta(),
            {"type": "event_msg", "timestamp": ts(20), "payload": {"type": "user_message", "message": "Почини корзину"}},
            {"type": "event_msg", "timestamp": ts(4), "payload": {"type": "task_complete", "last_agent_message": "Корзина починена"}},
        ])
        self.assertEqual((session["state"], session["title"], session["app"]), ("waiting", "Почини корзину", "Приложение Codex"))
        self.assertEqual(session["link"], "codex://threads/0199aaaa-bbbb-cccc-dddd-eeeeffff0000")
        self.assertEqual(session["reply"], "Корзина починена")
        self.assertTrue(session["resume"].endswith("codex resume 0199aaaa-bbbb-cccc-dddd-eeeeffff0000"))

    def test_final_response_item_ends_the_turn(self):
        session = self.parse([self.meta(),
                              {"type": "response_item", "timestamp": ts(3), "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "go"}]}},
                              {"type": "response_item", "timestamp": ts(2), "payload": {"type": "message", "role": "assistant", "channel": "commentary", "content": [{"type": "output_text", "text": "смотрю"}]}},
                              {"type": "response_item", "timestamp": ts(1), "payload": {"type": "message", "role": "assistant", "channel": "final", "content": [{"type": "output_text", "text": "Готово"}]}}])
        self.assertEqual((session["state"], session["reply"]), ("waiting", "Готово"))

    def test_approval_request_and_running_call(self):
        approval = self.parse([self.meta(),
                               {"type": "event_msg", "timestamp": ts(3), "payload": {"type": "task_started"}},
                               {"type": "response_item", "timestamp": ts(2), "payload": {"type": "function_call", "call_id": "c1"}},
                               {"type": "event_msg", "timestamp": ts(2), "payload": {"type": "exec_approval_request",
                                                                                     "command": ["npm", "install"]}}])
        self.assertEqual((approval["state"], approval["approval"]), ("approve", "Разрешить команду: npm install"))
        running = self.parse([self.meta(),
                              {"type": "event_msg", "timestamp": ts(1), "payload": {"type": "task_started"}},
                              {"type": "response_item", "timestamp": ts(0.5), "payload": {"type": "function_call", "call_id": "c1"}}])
        self.assertEqual(running["state"], "working")
        # A scheduled run's long command is not a permission question: Codex logs those as events.
        long = self.parse([self.meta(),
                           {"type": "event_msg", "timestamp": ts(6), "payload": {"type": "task_started"}},
                           {"type": "response_item", "timestamp": ts(5), "payload": {"type": "function_call", "call_id": "c1"}}])
        self.assertEqual(long["state"], "working")

    def test_app_title_wins_and_helpers_and_exec_runs_are_skipped(self):
        session = self.parse([self.meta(), {"type": "event_msg", "timestamp": ts(1), "payload": {"type": "user_message", "message": "x"}}],
                             {"0199aaaa-bbbb-cccc-dddd-eeeeffff0000": "Корзина"})
        self.assertEqual(session["title"], "Корзина")
        self.assertIsNone(self.parse([self.meta(originator="codex_exec")]))
        self.assertIsNone(self.parse([self.meta(source={"subagent": "review"})]))


class ProjectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def write(self, machine, collected_minutes_ago, sessions):
        (self.dir / f"{machine}.json").write_text(json.dumps(
            {"schema": 1, "machine": machine, "collected_at": ts(collected_minutes_ago), "sessions": sessions}))

    def session(self, sid, state, minutes_ago, link=None, **extra):
        return {"id": sid, "tool": "claude", "app": "Терминал", "title": sid, "project": "p", "state": state,
                "started_at": ts(minutes_ago + 10), "last_at": ts(minutes_ago), "link": link,
                "resume": f"claude --resume {sid}", "reply": "Сливать #154?", **extra}

    def test_order_quiet_and_stale_machines(self):
        self.write("mac-mini", 1, [self.session("work", "working", 0), self.session("old", "waiting", 300),
                                   self.session("done", "waiting", 5, "javascript:alert(1)"), self.session("ask", "approve", 3)])
        self.write("macbook-pro", 60, [self.session("gone", "waiting", 61)])
        result = projection(self.dir, NOW)
        self.assertEqual([s["id"] for s in result["sessions"]], ["ask", "done", "work", "old"])
        self.assertTrue(result["sessions"][-1]["quiet"])
        self.assertIsNone(result["sessions"][1]["link"])
        self.assertEqual(result["sessions"][0]["machine"], "Mac mini")
        self.assertEqual({m["label"]: m["fresh"] for m in result["machines"]}, {"Mac mini": True, "MacBook Pro": False})

    def test_a_mac_with_an_unreadable_file_is_silent_not_idle(self):
        self.write("mac-mini", 1, [])
        for text in ("{not json", "[]", '{"sessions": null}'):
            (self.dir / "macbook-pro.json").write_text(text, encoding="utf-8")
            result = projection(self.dir, NOW)
            self.assertEqual({m["label"]: m["fresh"] for m in result["machines"]},
                             {"Mac mini": True, "MacBook Pro": False}, text)

    def test_only_a_question_or_permission_waits_for_mark(self):
        # Mark 2026-10-26: a scheduled check that reported its result and a turn that only laid out a
        # plan wanted nothing from him, yet showed «Ждёт тебя».
        self.write("mac-mini", 1, [
            self.session("doctolib", "waiting", 5, reply="Vérification Doctolib terminée : aucun créneau disponible."),
            self.session("plan", "waiting", 5, reply="I'll check the parser first, then set up the scheduled run."),
            self.session("offer", "waiting", 5, reply="Готово, PR #12 слит. Если хочешь, могу добавить тесты?"),
            self.session("question", "waiting", 5, reply="Сделал два варианта.", ask="Сделал два варианта. Какой оставить?"),
            self.session("perm", "approve", 5, approval="Разрешить команду: git push -u origin x"),
            self.session("stuck", "stopped", 40)])
        sessions = {s["id"]: s for s in projection(self.dir, NOW)["sessions"]}
        self.assertEqual({k: (s["state"], s["quiet"]) for k, s in sessions.items()}, {
            "doctolib": ("done", True), "plan": ("done", True), "offer": ("done", True),
            "question": ("waiting", False), "perm": ("approve", False), "stuck": ("stopped", True)})
        self.assertEqual(sessions["question"]["need"], "Какой оставить?")
        self.assertEqual(sessions["perm"]["need"], "Разрешить команду: git push -u origin x")
        self.assertIsNone(sessions["doctolib"]["need"])

    def test_ask_words_without_a_question_mark(self):
        self.assertEqual(ask_of("Всё готово к выкату. Нужно твоё подтверждение, чтобы слить PR."),
                         "Нужно твоё подтверждение, чтобы слить PR.")
        self.assertIsNone(ask_of("Тесты прошли. PR слит."))
        # A report of what was confirmed is not a request to confirm.
        for report in ("Проверка подтвердила прежнее состояние: новых задач нет.", "Скрипт подтвердил загрузку шрифтов.",
                       "Тесты подтвердили правку.", "Запуск разрешили вчера.", "Не удалось подтвердить причину.",
                       "Осталось разрешить конфликт слияния."):
            self.assertIsNone(ask_of(report), report)
        for request in ("Подтверди выкат.", "Подтвердите, пожалуйста, выкат.", "Разреши, пожалуйста, запуск.", "Выбери вариант: А или Б.",
                        "Тебе нужно подтвердить вход в GitHub.", "Осталось только подтвердить вход.", "Тебе надо подтвердить вход.",
                        "Прошу вас подтвердить выкат.", "Нужно, чтобы ты подтвердил вход.", "Прошу подтвердить выкат.", "_Подтверди_ выкат.", "**Разреши** запуск.",
                        "I'm waiting for your decision.", "Waiting for your go-ahead to merge."):
            self.assertEqual(ask_of(request), request)
        self.assertIsNone(ask_of("Сейчас этим занимаются: MAIN MANAGER на Mac mini отвечает за продолжение: "
                                 "проверяет результаты и запускает следующие разрешённые шаги."))

    def test_missing_folder_is_empty(self):
        self.assertEqual(projection(self.dir / "nope", NOW)["sessions"], [])


class CampusRoomTests(unittest.TestCase):
    """Max 2026-12-13: the campus figures are the open sessions, each in the room of its work."""

    def test_the_name_of_a_session_says_more_than_its_folder(self):
        for title, project, room in (
                ("OFFRYS PROD", "obsidian-vault", "development"), ("MEDIA CORP", "agent-dashboard", "design"),
                ("Brainstorm: 10 пультов публикаций", "без проекта", "design"), ("HQ FIXING", "t3-d0c041ea", "hq"),
                ("НАГРУЗКА НА МАК", "без проекта", "infrastructure"), ("Бюджет месяца", None, "finance"),
                ("Без имени", "financial-os", "finance"), ("Новый клиент", "", "sales"),
                ("Документы для семьи", None, "internal"),
                ("Immediate fix in invoicing", "finance", "finance"), ("Медиана ответов", "offrys", "development"), (None, None, "development")):
            with self.subTest(title=title):
                self.assertEqual(department_of(title, project), room)

    def test_every_rule_leads_to_a_room_that_exists(self):
        self.assertLessEqual({room for room, _ in DEPARTMENT_RULES}, set(DEPARTMENT_ZONES))

    def test_who_gets_a_figure(self):
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        script = (BUILDER / "dashboard-assets" / "script.js").read_text(encoding="utf-8")
        start = script.index("    function campusSessionFigures(payload, openKey = null) {")
        function = script[start:script.index("    function closeCampusSession(", start)]
        constants = "\n".join(re.findall(r"^    const (?:SESSION_TOOLS|SESSION_DONE_MS|SESSIONS_PER_ROOM) = .*$", script, re.M))
        code = constants + function + """
        const now = new Date().toISOString();
        const make = (id, fields) => ({id, tool: 'claude', department: 'development', last_at: now, quiet: false, ...fields});
        const result = campusSessionFigures({sessions: [
            make('work', {state: 'working'}), make('long', {state: 'approve'}), make('ask', {state: 'approve', tool: 'codex'}),
            make('need', {state: 'waiting', need: '?'}), make('old-need', {state: 'waiting', quiet: true}),
            make('done', {state: 'done', quiet: true}), make('old', {state: 'done', last_at: '2020-01-01T00:00:00Z'}),
            make('stopped', {state: 'stopped'}), make('stranger', {state: 'working', tool: 'other'}), null,
        ]});
        const eight = {sessions: [...Array(8)].map((_, i) => make('c' + i, {state: i === 7 ? 'waiting' : 'working'}))};
        const crowd = campusSessionFigures(eight);
        const read = campusSessionFigures(eight, crowd.figures.find(f => f.session.id === 'c6').key);
        console.log(JSON.stringify({shown: Object.fromEntries(result.shown.map(f => [f.session.id, f.status])),
            crowd: [crowd.shown.length, crowd.hidden, crowd.shown[0].session.id],
            read: [read.hidden, read.shown.map(f => f.session.id)]}));
        """
        done = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        # A long Claude step is only maybe a question, so it never says «Нужен твой ответ».
        self.assertEqual(result["shown"], {"ask": "waiting", "need": "waiting", "old-need": "waiting", "work": "running",
                                           "long": "uncertain", "done": "idle"})
        # A crowded room keeps whoever needs an answer and says how many did not fit.
        self.assertEqual(result["crowd"], [6, 2, "c7"])
        # The chat Max is reading keeps its place; the one waiting for him keeps it too.
        self.assertEqual(result["read"], [2, ["c7", "c0", "c1", "c2", "c3", "c6"]])


class EndpointTests(unittest.TestCase):
    def call(self, token):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = "/api/live-sessions", "GET"
        handler.headers = {"Host": "command.meshly.fr"}
        if token:
            handler.headers["X-Dashboard-Run-Token"] = token
        handler.rfile = io.BytesIO(b"")
        output = {}
        handler._json_response = lambda status, payload: output.update(status=status, payload=payload)
        with (patch.object(SERVER, "_dashboard_run_token", return_value="fixture-owner"),
              patch.object(SERVER.Handler, "_cloudflare_access_owner", return_value=False),
              patch.object(SERVER, "LIVE_SESSIONS_DIR", Path(tempfile.gettempdir()) / "no-live-sessions-here")):
            handler.do_GET()
        return output

    def test_owner_only(self):
        self.assertEqual(self.call(None)["status"], 401)
        self.assertEqual(self.call(None)["payload"]["sessions"], [])
        self.assertEqual(self.call("wrong")["status"], 401)
        owner = self.call("fixture-owner")
        self.assertEqual((owner["status"], owner["payload"]["state"]), (200, "ready"))


class PageTests(unittest.TestCase):
    def test_agents_open_on_the_day(self):
        self.assertIn('aria-controls="agents-day" aria-pressed="true" onclick="showAgentsView(\'day\')">День</button>', PAGE)
        self.assertIn('<section id="agents-day" aria-label="День">', PAGE)
        self.assertIn("/api/live-sessions", PAGE)
        self.assertIn("if (name === 'agents') setTimeout(liveSessionsLoad, 0);", PAGE)

    def test_installed_on_every_mac_and_deployed(self):
        install = (BUILDER / "install_daily_work_collector.sh").read_text()
        self.assertIn("install_agent com.pirajoke.live-sessions live_sessions_collector.py 60", install)
        deploy = (BUILDER / "deploy_to_scripts.sh").read_text()
        self.assertIn('cp "$SRC_DIR/live_sessions_collector.py" "$SCRIPTS_DIR/live_sessions_collector.py"', deploy)


class CampusLabelTest(unittest.TestCase):
    """On a small stage names meet: they step aside, but a room keeps its own sign."""

    def test_session_arrival_refresh_and_exit(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = (BUILDER / "dashboard-assets" / "script.js").read_text(encoding="utf-8")
        code = script[script.index("        function walkSession("):script.index("        function sessionSpot(")]
        check = code + """
const assert = require('node:assert/strict');
const ROOMS = {hq: {doorOuter: {}, doorInner: {clone: () => ({})}, x: 0, aisleZ: 1}};
ROOMS.hq.doorOuter.clone = () => ({});
const THREE = {Vector3: class {}};
const roomPath = () => [{}, {}], lively = () => true;
const placeActor = (a, p) => { a.position = p; a.steps = []; };
const stopCheering = () => {}, disposePerson = () => {}, scene = {remove() {}};
const label = () => ({el: {remove() {}}, visible: true});
const setLabelText = () => {};
const a = {destinationKey: null, session: true, label: label(), bubble: label(),
    person: {group: {}, ring: {}}, button: {}, routeId: 'original'};
const other = label(), labels = [a.label, a.bubble, other], actors = [a], pickRoots = [a.person.group, {}];
const d = {room: 'hq', key: 'hq:0', point: {clone: () => ({})}};
assert.equal(moveSession(a, d, 'running', false, 1), true);
assert.equal(a.steps[0].wait, 0.2);
a.destinationKey = d.key;
a.status = 'running';
const trip = a.steps;
moveSession(a, d, 'running', false, 0);
assert.equal(a.steps, trip, 'refresh must not restart the entry');
moveSession(a, d, 'running', true, 0);
assert.equal(a.steps.length, 0);
assert.equal(a.position, d.point);
assert.equal(a.room, 'hq');
leaveRoom(a);
assert.equal(a.routeId, null);
assert.equal(a.button, null);
assert.equal(a.steps.length, 3);
assert.deepEqual(labels, [other], 'closed chat loses its tap targets immediately');
removeActor(a);
assert.deepEqual(labels, [other], 'finishing the exit must not remove another chat');
assert.equal(pickRoots.length, 1);
assert.equal(actors.length, 0);
"""
        subprocess.run([node, "-e", check], check=True, timeout=10)

    def test_names_do_not_cover_each_other_and_signs_stay_out_of_other_rooms(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = (Path(__file__).resolve().parents[1] / "dashboard-assets" / "script.js").read_text(encoding="utf-8")
        start = script.index("        // Who stays and who steps aside when names meet.")
        code = script[start:script.index("        function placeLabels(", start)]
        check = code + """
const label = (names, more) => ({...more, el: {classList: {contains: (name) => names.includes(name)}}});
const asker = {}, worker = {};
const ask = {label: label(['is-session', 'is-waiting'], {actor: asker}), x: 110, top: 140, w: 90, h: 16};
const second = {label: label(['is-session'], {actor: worker}), x: 112, top: 146, w: 90, h: 16};
const sign = {label: label(['is-department'], {roomId: 'below'}), x: 150, top: 135, w: 60, h: 17};
const edge = {label: label(['is-department'], {roomId: 'right'}), x: 370, top: 300, w: 90, h: 17};
// Its figure has left the stage: the name leaves too.
const gone = {label: label(['is-session'], {actor: {}}), x: 200, top: 560, w: 90, h: 16, away: true};
const all = [edge, sign, second, ask, gone];
const square = (l, t, r, b) => [[l, t], [r, t], [r, b], [l, b]];
const rooms = [{id: 'above', corners: square(50, 60, 170, 170)}, {id: 'below', corners: square(50, 175, 170, 280)}];
tidyLabels(all, 390, 480, [{actor: asker, x: 110, y: 120}, {actor: worker, x: 112, y: 126}], rooms);
const boxes = all.map(({left, top, w, h}) => ({l: left, r: left + w, t: top, b: top + h}));
let covered = 0;
boxes.forEach((a, i) => boxes.slice(i + 1).forEach((b) => {
    if (a.l < b.r && b.l < a.r && a.t < b.b && b.t < a.b) covered += 1;
}));
// The whole strip above its room belongs to another one: the sign goes inside its own room.
const lost = {label: label(['is-department'], {roomId: 'below'}), x: 200, top: 100, w: 60, h: 17};
const wide = [{id: 'above', corners: square(0, 0, 390, 200)}, {id: 'below', corners: square(50, 205, 350, 400)}];
tidyLabels([lost], 390, 480, [], wide);
// Its own room is packed with names and the next one is empty: the sign still stays at home.
const next = [{id: 'above', corners: square(0, 0, 390, 200)}, {id: 'below', corners: square(0, 200, 390, 400)}];
const tight = {label: label(['is-department'], {roomId: 'below'}), x: 200, top: 188, w: 60, h: 17};
const pack = [...Array(12)].map(() => ({label: label(['is-session'], {actor: {}}), x: 195, top: 206, w: 386, h: 250, away: true}));
tidyLabels([tight, ...pack], 390, 480, [], next);
// The place above its room is free, but it is at the wall of another one: the sign goes to its own.
const stray = {label: label(['is-department'], {roomId: 'below'}), x: 200, top: 120, w: 60, h: 17};
const apart = [{id: 'above', corners: square(0, 0, 390, 115)}, {id: 'below', corners: square(0, 200, 390, 400)}];
tidyLabels([stray], 390, 480, [], apart);
// Between two figures a name takes the colleague, not the stranger from another room.
const name = {label: label(['is-session'], {actor: {chatRoom: 'above'}}), x: 200, top: 100, w: 60, h: 100};
const crowd = [...Array(14)].map((_, i) => ({actor: {}, x: 178 + i * 3.3, y: i % 2 ? 78 : 222, room: i % 2 ? 'above' : 'below'}));
tidyLabels([name], 390, 480, [{actor: {}, x: 200, y: 150, room: 'below'}, {actor: {}, x: 200, y: 150, room: 'below'}, ...crowd], []);
const on = (room) => crowd.filter((one) => one.room === room && one.y > name.top && one.y < name.top + name.h).length;
console.log(JSON.stringify({
    inside: insideRoom(wide[1].corners, lost.left + lost.w / 2, lost.top + lost.h / 2), strangers: on('below'), stray: stray.top + stray.h / 2 > 150,
    packed: insideRoom(next[0].corners, tight.left + tight.w / 2, tight.top + tight.h / 2),
    covered, ask: [ask.left, ask.top], gone: [gone.left, gone.top], edge: edge.left + edge.w <= 390,
    foreign: insideRoom(rooms[0].corners, sign.left + sign.w / 2, sign.top + sign.h / 2),
}));
"""
        result = subprocess.run([node, "-e", check], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"inside": True, "strangers": 0, "stray": True, "packed": False, "covered": 0, "ask": [65, 140], "gone": [155, 560], "edge": True, "foreign": False})


if __name__ == "__main__":
    unittest.main()
