"""Max answers a waiting agent from Command Center (Max 2026-12-28, «сделай, чтобы я мог сразу давать ок»)."""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

BUILDER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BUILDER))

from dashboard_builder import live_replies  # noqa: E402
from dashboard_builder.live_sessions import projection  # noqa: E402


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, BUILDER / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RUNNER = _load("live_session_reply_test", "live_session_reply.py")
SERVER = _load("dashboard_live_reply_test", "dashboard-server-m4.py")
NOW = datetime(2026, 12, 28, 15, 20, tzinfo=timezone.utc)
SID = "5ff21c27-34d1-4011-ac63-0123456789ab"


def z(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.sessions_dir = self.home / "live-sessions"
        self.replies = self.home / "live-replies"
        self.folder = self.home / "ai-hub"
        self.folder.mkdir()
        self.write_sessions()

    def raw(self, **extra):
        return {"id": SID, "tool": "claude", "app": "Приложение Claude", "title": "AGENTS EMPLOYUS", "project": "ai-hub",
                "branch": "ai-hub-v2", "state": "waiting", "started_at": z(NOW - timedelta(hours=1)),
                "last_at": z(NOW - timedelta(minutes=1)), "reply": "Готово. Научить Ника читать ответы прямо в задачах?",
                "ask": None, "approval": None, "link": None, "cwd": str(self.folder),
                "resume": f"cd {self.folder} && claude --resume {SID}", **extra}

    def write_sessions(self, machine="mac-mini", collected=None, **extra):
        self.sessions_dir.mkdir(exist_ok=True)
        (self.sessions_dir / f"{machine}.json").write_text(json.dumps({
            "schema": 1, "machine": machine, "collected_at": z(collected or NOW), "sessions": [self.raw(**extra)]}))


class StoreTests(Fixture):
    def test_text_is_checked(self):
        self.assertEqual(live_replies.clean_text("  Ок, давай.\r\n"), "Ок, давай.")
        for bad, code in ((None, "text_required"), ("  ", "text_required"), ("/clear", "text_is_command"),
                          ("!rm", "text_is_command"), ("a" * 2001, "text_too_long")):
            with self.assertRaises(live_replies.ReplyRefused) as caught:
                live_replies.clean_text(bad)
            self.assertEqual(caught.exception.code, code)

    def test_only_a_finished_turn_of_this_machine_can_be_answered(self):
        found = live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
        self.assertEqual(found["cwd"], str(self.folder))
        cases = [({"state": "working"}, "session_busy"), ({"state": "approve"}, "session_not_waiting")]
        for extra, code in cases:
            self.write_sessions(**extra)
            with self.assertRaises(live_replies.ReplyRefused) as caught:
                live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
            self.assertEqual(caught.exception.code, code)
        self.write_sessions(collected=NOW - timedelta(minutes=30))
        with self.assertRaises(live_replies.ReplyRefused) as caught:
            live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
        self.assertEqual(caught.exception.code, "machine_unavailable")
        self.write_sessions()
        for tool, sid, code in (("codex", SID, "session_gone"), ("claude", "x;rm -rf", "bad_session"), ("bash", SID, "bad_session")):
            with self.assertRaises(live_replies.ReplyRefused) as caught:
                live_replies.find_session(self.sessions_dir, "mac-mini", tool, sid, NOW)
            self.assertEqual(caught.exception.code, code)
        with self.assertRaises(live_replies.ReplyRefused):
            live_replies.find_session(self.sessions_dir, "macbook-pro", "claude", SID, NOW)

    def test_an_old_collector_without_cwd_gives_the_folder_by_its_resume_command(self):
        raw = {"resume": "cd '/Users/pirajoke/Mon Drive' && claude --resume abc"}
        self.assertEqual(live_replies.cwd_of(raw), "/Users/pirajoke/Mon Drive")
        self.assertEqual(live_replies.cwd_of({"resume": "claude --resume abc"}), None)

    def test_one_answer_at_a_time_and_a_lost_runner_is_said(self):
        session = live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
        record = live_replies.create(self.replies, "mac-mini", session, "Ок, давай.", NOW)
        self.assertEqual((self.replies / f"{record['id']}.json").stat().st_mode & 0o777, 0o600)
        with self.assertRaises(live_replies.ReplyRefused):
            live_replies.create(self.replies, "mac-mini", session, "Ещё", NOW + timedelta(seconds=5))
        later = NOW + timedelta(minutes=6)
        self.assertEqual(live_replies.latest_by_key(self.replies, later)[record["key"]]["state"], "failed")
        live_replies.create(self.replies, "mac-mini", session, "Ещё раз", later)

    def test_the_page_sees_the_answer_and_who_can_be_answered(self):
        self.write_sessions(machine="macbook-pro")
        self.write_sessions()
        view = projection(self.sessions_dir, NOW, self.replies, "mac-mini")
        by_machine = {s["machine"]: s for s in view["sessions"]}
        self.assertEqual((by_machine["Mac mini"]["can_reply"], by_machine["MacBook Pro"]["can_reply"]), (True, False))
        self.assertNotIn("_key", json.dumps(view))
        self.assertNotIn("cwd", by_machine["Mac mini"])
        session = live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
        record = live_replies.create(self.replies, "mac-mini", session, "Ок, давай.", NOW)
        live_replies.update(self.replies, record["id"], NOW, state="sent")
        mini = next(s for s in projection(self.sessions_dir, NOW + timedelta(minutes=1), self.replies, "mac-mini")["sessions"]
                    if s["machine"] == "Mac mini")
        self.assertEqual((mini["state"], mini["need"], mini["can_reply"], mini["answer"]["text"]), ("working", None, False, "Ок, давай."))
        # No step for a quarter of an hour: the session shows its own state again, with the answer on it.
        late = next(s for s in projection(self.sessions_dir, NOW + timedelta(minutes=9), self.replies, "mac-mini")["sessions"]
                    if s["machine"] == "Mac mini")
        self.write_sessions(collected=NOW + timedelta(minutes=20))
        late = next(s for s in projection(self.sessions_dir, NOW + timedelta(minutes=20), self.replies, "mac-mini")["sessions"]
                    if s["machine"] == "Mac mini")
        self.assertEqual((late["state"], late["answer"]["state"]), ("waiting", "sent"))
        # Without the replies the projection is what it was.
        self.assertNotIn("can_reply", projection(self.sessions_dir, NOW)["sessions"][0])

    def test_a_new_question_after_an_answer_can_be_answered_again(self):
        session = live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
        record = live_replies.create(self.replies, "mac-mini", session, "Ок, давай.", NOW)
        live_replies.update(self.replies, record["id"], NOW, state="sent")
        # The agent worked on it and asks the next thing: the old answer is not this turn's.
        self.write_sessions(collected=NOW + timedelta(minutes=4), last_at=z(NOW + timedelta(minutes=3)),
                            reply="Сделал. Выкатывать?")
        mini = projection(self.sessions_dir, NOW + timedelta(minutes=4), self.replies, "mac-mini")["sessions"][0]
        self.assertEqual((mini["state"], mini["can_reply"]), ("waiting", True))
        self.assertNotIn("answer", mini)

    def test_two_answers_at_once_start_one_runner(self):
        import threading
        session = live_replies.find_session(self.sessions_dir, "mac-mini", "claude", SID, NOW)
        results, gate = [], threading.Barrier(8)
        real_all = live_replies.all_records

        def slow_all(directory):
            records = real_all(directory)
            threading.Event().wait(0.05)  # widen the gap between the check and the write
            return records

        def press():
            gate.wait()
            try:
                results.append(live_replies.create(self.replies, "mac-mini", session, "Ок, давай.", NOW)["id"])
            except live_replies.ReplyRefused as refused:
                results.append(refused.code)

        with patch.object(live_replies, "all_records", slow_all):
            threads = [threading.Thread(target=press) for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(sum(1 for r in results if r.startswith("r2")), 1, results)
        self.assertEqual(len(list(self.replies.glob("r*.json"))), 1)


class RunnerTests(Fixture):
    def request(self, tool="claude", text="Ок, давай. @secrets.txt"):
        session = {**self.raw(tool=tool), "cwd": str(self.folder)}
        return live_replies.create(self.replies, "mac-mini", session, text, NOW)

    def test_claude_gets_the_answer_in_its_folder(self):
        record = self.request()
        calls = []

        def run(args, **kwargs):
            calls.append((args, kwargs))
            return subprocess.CompletedProcess(args, 0, "Continuing session in the background: 7c5dcf5d\n", "")

        with patch.object(RUNNER.subprocess, "run", run), patch.object(RUNNER, "token_env", return_value={}):
            outcome = RUNNER.run(record["id"], self.replies, claude="/opt/homebrew/bin/claude")
        args, kwargs = calls[0]
        self.assertEqual(args[:4], ["/opt/homebrew/bin/claude", "--bg", "--resume", SID])
        self.assertEqual(args[4], "Ок, давай. \uff20secrets.txt")
        self.assertEqual((kwargs["cwd"], kwargs["stdin"]), (str(self.folder), subprocess.DEVNULL))
        self.assertEqual(outcome["state"], "sent")
        self.assertEqual(live_replies.load(self.replies, record["id"])["state"], "sent")
        # A second start of the same request does nothing.
        self.assertEqual(RUNNER.run(record["id"], self.replies, claude="x")["detail"], "already_handled")

    def test_an_open_window_makes_a_copy_and_a_refusal_is_kept(self):
        record = self.request()
        out = "Session is already running; started a copy in the background: 1a2b3c4d\n"
        with patch.object(RUNNER.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, out, "")):
            outcome = RUNNER.run(record["id"], self.replies, claude="claude")
        self.assertEqual((outcome["detail"], outcome["copy_id"]), ("copy", "1a2b3c4d"))
        self.assertTrue(live_replies.latest_by_key(self.replies, NOW)[record["key"]]["copy"])
        other = live_replies.create(self.replies, "mac-mini", {**self.raw(id="other-session-1"), "cwd": str(self.folder)}, "Ок", NOW)
        with patch.object(RUNNER.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "Error: Workspace not trusted sk-ant-abc123\n")):
            outcome = RUNNER.run(other["id"], self.replies, claude="claude")
        self.assertEqual(outcome["state"], "failed")
        self.assertIn("Workspace not trusted", outcome["detail"])
        self.assertNotIn("sk-ant-abc123", json.dumps(live_replies.load(self.replies, other["id"])))

    def test_codex_reads_the_answer_from_stdin(self):
        record = self.request(tool="codex", text="Нет, не надо.")
        seen = {}

        class Process:
            returncode = 0

            def __init__(self, args, **kwargs):
                seen["args"], seen["cwd"] = args, kwargs["cwd"]
                seen["state_while_running"] = live_replies.load(self_replies, record["id"])["state"]

            def communicate(self, text=None, timeout=None):
                seen["text"] = text
                return "", ""

        self_replies = self.replies
        with patch.object(RUNNER.subprocess, "Popen", Process):
            outcome = RUNNER.run(record["id"], self.replies, codex="/opt/homebrew/bin/codex")
        self.assertEqual(seen["args"][:4], ["/opt/homebrew/bin/codex", "exec", "resume", "--skip-git-repo-check"])
        self.assertEqual(seen["args"][-2:], [SID, "-"])
        self.assertEqual((seen["text"], seen["cwd"], outcome["state"]), ("Нет, не надо.", str(self.folder), "done"))

    def test_a_missing_folder_or_cli_is_said(self):
        record = self.request()
        with patch.object(RUNNER, "find_cli", return_value=None):
            self.assertEqual(RUNNER.run(record["id"], self.replies)["detail"], "claude_not_found")
        self.folder.rmdir()
        other = live_replies.create(self.replies, "mac-mini", {**self.raw(id="other-session-2"), "cwd": str(self.folder)}, "Ок", NOW)
        self.assertEqual(RUNNER.run(other["id"], self.replies, claude="claude")["detail"], "session_folder_missing")


class EndpointTests(Fixture):
    def call(self, body, *, owner=True, origin="https://command.meshly.fr"):
        handler = SERVER.Handler.__new__(SERVER.Handler)
        handler.path, handler.command = "/api/live-sessions/reply", "POST"
        data = json.dumps(body).encode()
        handler.headers = {"Host": "command.meshly.fr", "Content-Length": str(len(data)), "Content-Type": "application/json",
                           "Origin": origin}
        handler.rfile = io.BytesIO(data)
        output, started = {}, []
        handler._json_response = lambda status, payload: output.update(status=status, payload=payload)
        with (patch.object(SERVER, "LIVE_SESSIONS_DIR", self.sessions_dir), patch.object(SERVER, "LIVE_REPLIES_DIR", self.replies),
              patch.object(SERVER, "LIVE_REPLY_MACHINE", "mac-mini"),
              patch.object(SERVER, "_start_live_reply", side_effect=lambda rid: started.append(rid) or True),
              patch.object(SERVER.Handler, "_decision_owner_authorized", return_value=owner),
              patch.object(live_replies, "datetime") as clock):
            clock.now.return_value = NOW
            clock.fromisoformat = datetime.fromisoformat
            handler.do_POST()
        return output, started

    def test_owner_answer_is_queued_and_started(self):
        output, started = self.call({"id": SID, "tool": "claude", "text": "Ок, давай."})
        self.assertEqual((output["status"], output["payload"]["answer"]["state"]), (202, "sending"))
        self.assertEqual(len(started), 1)
        record = live_replies.load(self.replies, started[0])
        self.assertEqual((record["cwd"], record["text"], record["machine"]), (str(self.folder), "Ок, давай.", "mac-mini"))

    def test_strangers_and_bad_answers_are_refused(self):
        self.assertEqual(self.call({"id": SID, "tool": "claude", "text": "Ок"}, owner=False)[0]["status"], 401)
        self.assertEqual(self.call({"id": SID, "tool": "claude", "text": "Ок"}, origin="https://evil.example")[0]["status"], 403)
        self.assertEqual(self.call({"id": SID, "tool": "claude", "text": "/clear"})[0]["payload"]["error"], "text_is_command")
        self.assertEqual(self.call({"id": "nope-session", "tool": "claude", "text": "Ок"})[0]["status"], 404)
        self.assertFalse(self.replies.exists() and any(self.replies.glob("r*.json")))

    def test_the_runner_is_started_apart_from_the_server(self):
        calls = []
        self.assertTrue(SERVER._start_live_reply("r20261228152000-abcdef12", start=lambda args, **kw: calls.append((args, kw))))
        args, kwargs = calls[0]
        self.assertTrue(args[1].endswith("live_session_reply.py"))
        self.assertEqual((args[2], kwargs["start_new_session"]), ("r20261228152000-abcdef12", True))


class WiringTests(unittest.TestCase):
    def test_the_runner_is_deployed(self):
        deploy = (BUILDER / "deploy_to_scripts.sh").read_text()
        self.assertIn('cp "$SRC_DIR/live_session_reply.py"', deploy)
        self.assertIn("live_session_reply.py", deploy.split("py_compile live_sessions_collector.py", 1)[1].splitlines()[0])


PAGE_SCRIPT = r"""
const assert = require('node:assert/strict');
const { chromium } = require('playwright');
(async () => {
  const [url, now] = process.argv.slice(2);
  const browser = await chromium.launch();
  const errors = [];
  const run = async (width, theme, shots) => {
    const context = await browser.newContext({ viewport: { width, height: 1000 }, timezoneId: 'Europe/Paris', reducedMotion: 'reduce', deviceScaleFactor: 2 });
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    await page.clock.setFixedTime(new Date(now));
    await page.addInitScript(value => localStorage.setItem('command-center.theme.v3', value), theme);
    await page.request.get(`${url}reset`);
    const open = async () => { await page.goto(`${url}?tab=agents&view=sessions`); await page.waitForFunction(() => liveSessionsData && !liveSessionsBusy); };
    await open();
    const hero = page.locator('.ag-hero');
    // «Ок» stands right on the page, the window opens with «Ответить иначе».
    assert.equal(await hero.getByRole('button', { name: /Ответить «Ок, давай» агенту/ }).isVisible(), true);
    await hero.getByRole('button', { name: 'Ответить иначе' }).click();
    const dialog = page.locator('#cc-info-dialog');
    assert.equal(await page.locator('#cc-info-title').innerText(), 'AGENTS EMPLOYUS');
    assert.match(await dialog.locator('.live-ask').innerText(), /Агент спрашивает\s*Научить Ника читать ответы Александра прямо в задачах Битрикса\?/i);
    assert.match(await dialog.locator('.live-meta').textContent(), /^Claude · Mac mini · ai-hub · ветка ai-hub-v2$/);
    // The terminal and the long reply are folded away.
    assert.equal(await dialog.locator('.live-command').isVisible(), false);
    assert.equal(await dialog.locator('.live-fold .live-reply').isVisible(), false);
    const overflow = await dialog.evaluate(node => node.scrollWidth > node.clientWidth + 1);
    assert.equal(overflow, false, `dialog scrolls sideways at ${width}`);
    if (shots) await page.screenshot({ path: `${shots}/reply-${theme}-${width}-ask.png` });
    // Own words: the box opens, Cmd+Enter sends.
    await dialog.getByRole('button', { name: 'Свой ответ' }).click();
    await dialog.getByRole('textbox', { name: 'Свой ответ агенту' }).fill('Да, но сначала покажи макет');
    if (shots) await page.screenshot({ path: `${shots}/reply-${theme}-${width}-own.png` });
    await dialog.getByRole('textbox', { name: 'Свой ответ агенту' }).fill('');
    await dialog.getByRole('button', { name: 'Ответить агенту: Ок, давай.' }).click();
    await dialog.locator('.live-answer-status[data-tone="ok"]').waitFor();
    assert.match(await dialog.locator('.live-answer-status .live-sr').textContent(), /ты ответил «Ок, давай\.»\. Агент взял в работу\./);
    assert.equal(await dialog.locator('.live-me-text').innerText(), 'Ок, давай.');
    assert.equal(await dialog.locator('.live-answer-quick').isHidden(), true);
    const posted = await (await page.request.get(`${url}posted`)).json();
    assert.deepEqual(posted, [{ id: 'sid-ask', tool: 'claude', text: 'Ок, давай.' }]);
    if (shots) await page.screenshot({ path: `${shots}/reply-${theme}-${width}-sent.png` });
    await page.keyboard.press('Escape');
    // A refusal is said in words and the buttons stay.
    await page.request.get(`${url}refuse`);
    await open();
    await hero.getByRole('button', { name: /Ответить «Ок, давай» агенту/ }).click();
    await hero.locator('.live-quick-error').waitFor();
    assert.equal(await hero.locator('.live-quick-error').innerText(), 'Агент уже снова работает. Ответишь, когда он спросит.');
    // A MacBook session says why it can't be answered here.
    await page.request.get(`${url}reset`);
    await open();
    await page.locator('.ag-side .ag-row').filter({ hasText: 'MACBOOK ASK' }).click();
    assert.match(await dialog.innerText(), /Сессия идёт на MacBook Pro\. Отсюда пока отвечаются только сессии Mac mini/);
    assert.equal(await dialog.locator('.live-answer').count(), 0);
    await context.close();
  };
  for (const theme of ['dark', 'light']) for (const width of [1440, 390, 320]) await run(width, theme, process.env.CONSOLE_SHOTS && width !== 320 ? process.env.CONSOLE_SHOTS : null);
  assert.deepEqual(errors, []);
  await browser.close();
})().catch(error => { console.error(error); process.exit(1); });
"""


def page_session(sid, title, machine, need, **extra):
    return {"id": sid, "tool": "claude", "app": "Приложение Claude", "title": title, "project": "ai-hub", "branch": "ai-hub-v2",
            "state": "waiting", "started_at": "2026-12-28T14:00:00Z", "last_at": "2026-12-28T15:18:00Z",
            "reply": "✅ **Задача «ВОК» создана в Битриксе.** Прочитал её обратно: исполнитель, срок и компания верные. "
                     "Научить Ника читать ответы Александра прямо в задачах Битрикса?",
            "need": need, "quiet": False, "link": None, "resume": f"cd /Users/pirajoke/ai-hub && claude --resume {sid}",
            "machine": machine, "spans": [["2026-12-28T14:00:00Z", "2026-12-28T15:18:00Z"]], "department": "development", **extra}


try:
    from test_media_publication_feed import has_playwright  # noqa: E402
except ImportError:  # run alone, without builder/tests on the path
    sys.path.insert(0, str(BUILDER / "tests"))
    from test_media_publication_feed import has_playwright  # noqa: E402


@unittest.skipUnless(has_playwright(), "Playwright and Chromium are needed to render the session window")
class PageTests(unittest.TestCase):
    def test_ok_from_the_page_and_from_the_window(self):
        import os
        import shutil
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import urlparse
        page = (BUILDER / "mac-mini-dashboard" / "index.html").read_bytes()
        ask = "Научить Ника читать ответы Александра прямо в задачах Битрикса?"
        sessions = [page_session("sid-ask", "AGENTS EMPLOYUS", "Mac mini", ask, can_reply=True),
                    page_session("sid-mb", "MACBOOK ASK", "MacBook Pro", "Какой вариант оставить?", can_reply=False,
                                 last_at="2026-12-28T15:10:00Z")]
        state = {"posted": [], "refuse": False}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status, body, mime="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/":
                    return self.reply(200, page, "text/html; charset=utf-8")
                if path in ("/reset", "/refuse"):
                    state.update(posted=[], refuse=path == "/refuse")
                    return self.reply(200, b"{}")
                if path == "/posted":
                    return self.reply(200, json.dumps(state["posted"]).encode())
                if path == "/api/live-sessions":
                    return self.reply(200, json.dumps({"state": "ready", "sessions": sessions, "machines": [
                        {"machine": "mac-mini", "label": "Mac mini", "fresh": True}]}).encode())
                return self.reply(503, b"{}")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if urlparse(self.path).path != "/api/live-sessions/reply":
                    return self.reply(404, b"{}")
                if state["refuse"]:
                    return self.reply(409, json.dumps({"error": "session_busy"}).encode())
                state["posted"].append(body)
                return self.reply(202, json.dumps({"state": "sending", "answer": {
                    "state": "sent", "at": "2026-12-28T15:20:00Z", "text": body["text"], "detail": None, "copy": False}}).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "reply.cjs"
            script.write_text(PAGE_SCRIPT, encoding="utf-8")
            result = subprocess.run([shutil.which("node"), str(script), f"http://127.0.0.1:{server.server_address[1]}/",
                                     "2026-12-28T15:20:00Z"], capture_output=True, text=True, timeout=240, env=os.environ)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
