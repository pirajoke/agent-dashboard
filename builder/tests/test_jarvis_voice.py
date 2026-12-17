"""🎙 Jarvis голосом (Макс 2026-12-08): мост к бэкенду Jarvis, задания для страницы, маршруты только владельцу."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from dashboard_builder import jarvis_voice as V
from dashboard_builder import jarvis_voice_usage as U
from dashboard_builder import jarvis_voice_history as H
from dashboard_builder.jarvis_dock import SCRIPT as DOCK
from dashboard_builder.jarvis_voice_page import PAGE, CSP

BUILDER = Path(__file__).resolve().parents[1]


class FakeWS:
    """Отвечает как tui_gateway: session.create → id, prompt.submit → status, затем события хода."""

    def __init__(self, events=None, fail_submit=False):
        self.sent = []
        self.inbox = []
        self.cv = threading.Condition()
        self.closed = False
        self.events = events if events is not None else [
            ("message.delta", {"text": "Сейчас "}), ("tool.start", {"name": "jarvis_system_status"}),
            ("message.delta", {"text": "в работе 2 задачи."}), ("message.complete", {"text": "Сейчас в работе 2 задачи."})]
        self.fail_submit = fail_submit

    def _push(self, obj):
        with self.cv:
            self.inbox.append(json.dumps(obj))
            self.cv.notify_all()

    def send_text(self, text, opcode=1):
        msg = json.loads(text)
        self.sent.append(msg)
        if msg["method"] == "session.create":
            self._push({"jsonrpc": "2.0", "id": msg["id"], "result": {"session_id": "s1"}})
        elif msg["method"] == "prompt.submit":
            if self.fail_submit:
                self._push({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": 4090, "message": "busy"}})
                return
            self._push({"jsonrpc": "2.0", "id": msg["id"], "result": {"status": "streaming"}})
            for kind, payload in self.events:
                self._push({"jsonrpc": "2.0", "method": "event",
                            "params": {"type": kind, "session_id": msg["params"]["session_id"], "payload": payload}})

    def recv_text(self):
        with self.cv:
            while not self.inbox:
                if self.closed:
                    raise ConnectionError("closed")
                self.cv.wait(0.2)
            return self.inbox.pop(0)

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()


class BridgeTests(unittest.TestCase):
    def test_ask_creates_session_once_and_returns_final_text(self):
        ws = FakeWS()
        b = V.Bridge(connect=lambda: ws)
        seen = []
        self.assertEqual(b.ask("что в системе?", "User: что в системе?", on_progress=lambda t, tool: seen.append(tool)),
                         "Сейчас в работе 2 задачи.")
        self.assertEqual(b.ask("а ещё?", ""), "Сейчас в работе 2 задачи.")
        methods = [m["method"] for m in ws.sent]
        self.assertEqual(methods.count("session.create"), 1)  # одна сессия на весь разговор
        submit = [m for m in ws.sent if m["method"] == "prompt.submit"][0]["params"]
        self.assertEqual(submit["surface"], "voice-live")  # как голос Desktop: права _desktop_owner
        self.assertTrue(submit["voice_turn"])
        self.assertEqual(submit["voice_context"], "User: что в системе?")
        self.assertIn("jarvis_system_status", seen)
        b.reset()
        b.ask("новый разговор", "")
        self.assertEqual([m["method"] for m in ws.sent].count("session.create"), 2)

    def test_deltas_used_when_complete_has_no_text(self):
        ws = FakeWS(events=[("message.delta", {"text": "Привет, "}), ("message.delta", {"text": "Макс."}),
                            ("message.complete", {"usage": {}})])
        self.assertEqual(V.Bridge(connect=lambda: ws).ask("привет", ""), "Привет, Макс.")

    def test_failed_status_without_text_is_error(self):
        ws = FakeWS(events=[("message.complete", {"text": "", "status": "error"})])
        with self.assertRaises(V.Unavailable):
            V.Bridge(connect=lambda: ws).ask("x", "")
        ok = FakeWS(events=[("message.complete", {"text": "Готово.", "status": "complete"})])
        self.assertEqual(V.Bridge(connect=lambda: ok).ask("x", ""), "Готово.")

    def test_rpc_error_and_turn_error(self):
        with self.assertRaises(V.Unavailable):
            V.Bridge(connect=lambda: FakeWS(fail_submit=True)).ask("x", "")
        with self.assertRaises(V.Unavailable):
            V.Bridge(connect=lambda: FakeWS(events=[("turn.error", {"message": "model down"})])).ask("x", "")

    def test_disconnect_fails_turn_fast(self):
        ws = FakeWS(events=[])
        b = V.Bridge(connect=lambda: ws)
        threading.Timer(0.3, ws.close).start()
        t0 = time.time()
        with self.assertRaises(V.Unavailable):
            b.ask("x", "")
        self.assertLess(time.time() - t0, 5)

    def test_no_token_means_unavailable(self):
        with tempfile.TemporaryDirectory() as d, patch.object(V, "TOKEN_FILE", Path(d) / "none"):
            with self.assertRaises(V.Unavailable):
                V.Bridge().ask("x", "")
            self.assertEqual(V.status(), {"state": "not_installed"})


class JobsTests(unittest.TestCase):
    def test_job_lifecycle(self):
        jobs = V.Jobs(V.Bridge(connect=lambda: FakeWS()))
        jid = jobs.start("  что   в системе  ", "ctx")
        for _ in range(50):
            if jobs.get(jid)["state"] != "running":
                break
            time.sleep(0.05)
        out = jobs.get(jid)
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["text"], "Сейчас в работе 2 задачи.")
        self.assertIsNone(jobs.get("nope"))
        with self.assertRaises(ValueError):
            jobs.start("   ")

    def test_job_error_is_reported_not_raised(self):
        jobs = V.Jobs(V.Bridge(connect=lambda: (_ for _ in ()).throw(OSError("refused"))))
        jid = jobs.start("x")
        for _ in range(50):
            if jobs.get(jid)["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(jobs.get(jid)["state"], "error")


class RealWebSocketTests(unittest.TestCase):
    def test_handshake_and_frames_against_local_server(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def serve():
            import base64, hashlib, struct
            conn, _ = srv.accept()
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(4096)
            key = [l.split(b": ", 1)[1] for l in req.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0]
            acc = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + acc + b"\r\n\r\n")
            b1, b2 = conn.recv(2)
            n = b2 & 0x7F
            mask = conn.recv(4)
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(conn.recv(n)))
            reply = ("echo:" + data.decode()).encode() * 30  # > 125 байт: расширенная длина
            conn.sendall(bytes([0x89, 0]) + bytes([0x81, 126]) + struct.pack(">H", len(reply)) + reply)
            conn.recv(64)  # pong
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        ws = V.WebSocket(f"ws://127.0.0.1:{port}/api/ws?token=t")
        ws.send_text("привет")
        self.assertTrue(ws.recv_text().startswith("echo:привет"))
        ws.close()
        srv.close()

    def test_only_local(self):
        with self.assertRaises(ValueError):
            V.WebSocket("ws://example.com/api/ws")


class LiveSessionTests(unittest.TestCase):
    def test_sdp_validation_and_answer(self):
        with self.assertRaises(ValueError):
            V.create_live_session("  ")
        with self.assertRaises(ValueError):
            V.create_live_session("x" * (V.SDP_MAX + 1))
        with patch.object(V, "_http", return_value={"ok": True, "session": {"id": "L1"}, "transport": {"sdp": "v=0\r\n"}}) as h:
            self.assertEqual(V.create_live_session("v=0\r\n"), {"sdp": "v=0\r\n", "session_id": "L1"})
            self.assertEqual(h.call_args[0][2]["sdp"], "v=0\r\n")  # оффер байт в байт
        with patch.object(V, "_http", return_value={"ok": False}):
            with self.assertRaises(V.Unavailable):
                V.create_live_session("v=0\r\n")


class RouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("dashboard_jarvis_voice_test", BUILDER / "dashboard-server-m4.py")
        cls.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.server)

    def call(self, method, path, body=None, token="fixture-owner", origin=None):
        server = self.server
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
        with (patch.object(server, "_dashboard_run_token", return_value="fixture-owner"),
              patch.object(server.Handler, "_cloudflare_access_owner", return_value=False),
              patch.object(server.local_owner, "is_owner_window", return_value=False)):
            (handler.do_POST if method == "POST" else handler.do_GET)()
        return out

    def test_all_api_routes_owner_only(self):
        with patch.object(V, "create_live_session") as live, patch.object(V, "jobs") as jobs:
            for method, path, body in (("GET", "/api/jarvis-voice/status", None), ("GET", "/api/jarvis-voice/ask?id=x", None),
                                       ("POST", "/api/jarvis-voice/live", {"sdp": "v=0"}),
                                       ("POST", "/api/jarvis-voice/ask", {"text": "привет"}),
                                       ("POST", "/api/jarvis-voice/reset", {"fresh": True}),
                                       ("POST", "/api/jarvis-voice/usage", {"session_id": "a", "seconds": 5}),
                                       ("GET", "/api/jarvis-voice/costs", None),
                                       ("GET", "/api/jarvis-voice/history", None),
                                       ("GET", "/api/jarvis-voice/history?id=v123456", None),
                                       ("POST", "/api/jarvis-voice/history", {"id": "v123456", "turns": []})):
                self.assertEqual(self.call(method, path, body, token=None)["status"], 401, path)
                self.assertEqual(self.call(method, path, body, token="wrong")["status"], 401, path)
            live.assert_not_called()
            jobs.assert_not_called()
            self.assertEqual(self.call("POST", "/api/jarvis-voice/ask", {"text": "x"}, origin="https://evil.example")["status"], 403)

    def test_owner_flow(self):
        with patch.object(V, "create_live_session", return_value={"sdp": "ans", "session_id": "L"}):
            out = self.call("POST", "/api/jarvis-voice/live", {"sdp": "v=0"}, origin="http://localhost:9999")
            self.assertEqual(out, {"status": 200, "payload": {"sdp": "ans", "session_id": "L"}})
        with patch.object(V, "create_live_session", side_effect=V.Unavailable("http_502")):
            self.assertEqual(self.call("POST", "/api/jarvis-voice/live", {"sdp": "v=0"})["status"], 503)
        fake = V.Jobs(V.Bridge(connect=lambda: FakeWS()))
        with patch.object(V, "jobs", return_value=fake):
            jid = self.call("POST", "/api/jarvis-voice/ask", {"text": "что в системе", "context": "c"})["payload"]["id"]
            for _ in range(50):
                got = self.call("GET", f"/api/jarvis-voice/ask?id={jid}")
                if got["payload"]["state"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(got["payload"]["text"], "Сейчас в работе 2 задачи.")
            self.assertEqual(self.call("GET", "/api/jarvis-voice/ask?id=nope")["status"], 404)
            self.assertEqual(self.call("POST", "/api/jarvis-voice/ask", {"text": "  "})["status"], 400)

    def test_page_has_no_data_and_strict_csp(self):
        text = PAGE.decode()
        self.assertIn("/api/jarvis-voice/live", text)
        self.assertIn("session.commentary.append", text)
        self.assertIn("oai-events", text)
        self.assertNotIn("token", text.lower().replace("owner_token_required", "").replace("tokens_today", ""))
        self.assertIn("frame-ancestors 'self'", CSP)
        self.assertNotIn("http", CSP)

    def test_usage_and_costs_owner_flow(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(U, "USAGE_FILE", Path(tmp) / "u.jsonl"), \
                patch.object(V, "brain_usage_cached", side_effect=V.Unavailable("no_token")):
            ok = self.call("POST", "/api/jarvis-voice/usage", {"session_id": "s1", "seconds": 120, "source": "dock",
                                                               "talk": "T-828"})
            self.assertEqual(ok["status"], 200)
            self.assertEqual(json.loads((Path(tmp) / "u.jsonl").read_text().splitlines()[0])["talk"], "T-828")
            self.assertEqual(self.call("POST", "/api/jarvis-voice/usage", {"session_id": "../x", "seconds": 1})["status"], 400)
            self.assertEqual(self.call("POST", "/api/jarvis-voice/usage", {"session_id": "s1", "seconds": -1})["status"], 400)
            costs = self.call("GET", "/api/jarvis-voice/costs")["payload"]
            self.assertEqual(costs["voice"]["today"], {"talks": 1, "minutes": 2.0, "usd": 0.1})
            self.assertIsNone(costs["brain"])
            self.assertEqual(costs["brain_error"], "Unavailable")
            self.assertIsNone(costs["month_total_usd"])

    def test_dock_script_served_and_injected(self):
        handler = self.server.Handler.__new__(self.server.Handler)
        handler.path, handler.command = "/jarvis-dock.js", "GET"
        handler.headers = {"Host": "localhost:9999"}
        handler.wfile = io.BytesIO()
        sent = []
        handler.send_response = lambda code, *a: sent.append(code)
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler.do_GET()
        self.assertEqual(sent, [200])
        body = handler.wfile.getvalue().decode()
        self.assertIn("/voice?embed=1", body)
        self.assertNotIn("/api/", body)
        index = (BUILDER / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<script src="/jarvis-dock.js" defer></script>', index)

    def test_call_page_still_served(self):
        handler = self.server.Handler.__new__(self.server.Handler)
        handler.path, handler.command = "/call", "GET"
        handler.headers = {"Host": "localhost:9999"}
        handler.wfile = io.BytesIO()
        sent = []
        handler.send_response = lambda code, *a: sent.append(code)
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler.do_GET()
        self.assertEqual(sent, [200])
        self.assertIn("Orange Audio", handler.wfile.getvalue().decode())


class UsageTests(unittest.TestCase):
    def test_sessions_take_max_seconds_and_bucket_by_day(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(U, "USAGE_FILE", Path(tmp) / "u.jsonl"):
            now = time.mktime((2026, 12, 8, 21, 0, 0, 0, 0, -1))
            U.record("a", 30, now=now - 60)
            U.record("a", 90, now=now)
            U.record("b", 600, now=now - 2 * 86400)
            U.record("c", 60, now=now - 40 * 86400)
            v = U.voice_summary(now)
            self.assertEqual(v["today"], {"talks": 1, "minutes": 1.5, "usd": 0.08})
            self.assertEqual(v["week"]["minutes"], 11.5)
            self.assertEqual(v["month"]["talks"], 2)
            self.assertEqual(len(v["days"]), 7)
            self.assertEqual(v["days"][-1]["minutes"], 1.5)
            total = U.summary(brain_loader=lambda: {"month": {"usd": 3.0}}, now=now)
            self.assertEqual(total["month_total_usd"], round(v["month"]["usd"] + 3.0, 2))

    def test_talk_tag_recorded_only_when_valid(self):
        # HQ#828: Orange Audio finds its own talk by the tag it put in the page URL
        with tempfile.TemporaryDirectory() as tmp, patch.object(U, "USAGE_FILE", Path(tmp) / "u.jsonl"):
            U.record("a", 0, talk="6F1C2B7E-0A4D-4F55-9E7B-1D2C3B4A5F60")
            U.record("a", 30, talk="../../etc")
            U.record("a", 60, talk=7)
            U.record("a", 75, talk="A" * 64 + "\n")
            U.record("a", 90)
            rows = [json.loads(line) for line in (Path(tmp) / "u.jsonl").read_text().splitlines()]
        self.assertEqual(rows[0]["talk"], "6F1C2B7E-0A4D-4F55-9E7B-1D2C3B4A5F60")
        self.assertTrue(all("talk" not in r for r in rows[1:]))

    def test_page_sends_its_talk_tag(self):
        from dashboard_builder.jarvis_voice_page import PAGE
        self.assertIn(b"params.get('talk')", PAGE)
        self.assertIn(b"talk: TALK && talk.id === talkSid ? TALK : undefined", PAGE)
        self.assertIn(b"history.replaceState", PAGE)  # gone from the address once read

    def test_device_of(self):
        self.assertEqual(U.device_of("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0)"), "phone")
        self.assertEqual(U.device_of("Mozilla/5.0 (Macintosh; Intel Mac OS X 15_0)"), "mac")

    def test_brain_usage_normalizes_hermes_analytics(self):
        now = time.mktime((2026, 12, 8, 21, 0, 0, 0, 0, -1))
        data = {"daily": [{"day": "2026-12-08", "estimated_cost": 1.25, "actual_cost": None, "input_tokens": 1000, "output_tokens": 200},
                          {"day": "2026-12-03", "estimated_cost": 2.0},
                          {"day": "2026-12-04", "actual_cost": 0, "estimated_cost": 0.5},
                          {"day": "2026-12-05", "actual_cost": 0.2, "estimated_cost": 9.0},
                          {"day": "2026-11-30", "estimated_cost": 9.0}],
                "by_model": [{"model": "claude-sonnet-5-5", "estimated_cost": 3.1}]}
        with patch.object(V, "_token", return_value="t"), patch.object(V, "_http", return_value=data) as http:
            out = V.brain_usage(now)
        self.assertIn("/api/analytics/usage", http.call_args[0][1])
        self.assertEqual(out["today"]["usd"], 1.25)
        self.assertEqual(out["week"]["usd"], 3.95)   # 1.25 + 2.0 + 0.5 (actual 0 = no data) + 0.2 (actual wins)
        self.assertEqual(out["month"]["usd"], 3.95)
        self.assertEqual(out["tokens_today"], 1200)
        self.assertEqual(out["models_31d"], [{"model": "claude-sonnet-5-5", "usd": 3.1}])


class HistoryTests(unittest.TestCase):
    """13.12: разговор переживает закрытие панели — история на Mac mini и запись в corp-crm."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "HQ/corp-crm/raw").mkdir(parents=True)
        self.patches = [patch.object(H, "ROOT", root / "conv"), patch.object(H, "CRM_DIR", root / "HQ/corp-crm/raw/jarvis-voice")]
        for p in self.patches:
            p.start()
        self.root = root

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def turns(self, n=2):
        t0 = time.mktime((2026, 12, 13, 16, 0, 0, 0, 0, -1)) * 1000
        base = [{"who": "you", "text": "  Расскажи про   Энди Гроува ", "at": t0},
                {"who": "voice", "text": "Энди Гроув — сооснователь Intel.", "at": t0 + 4000},
                {"who": "jarvis", "text": "Подробно: президент с 1979.", "at": t0 + 9000},
                {"who": "hacker", "text": "x", "at": t0}, {"who": "you", "text": "", "at": t0}]
        return base[:n] + base[3:]

    def test_save_list_get_and_crm_only_when_ended(self):
        out = H.save("v123456", self.turns(2), now=time.time())
        self.assertEqual(out["saved"], True)
        self.assertIsNone(out["crm"])
        self.assertFalse((self.root / "HQ/corp-crm/raw/jarvis-voice").exists())
        conv = H.get("v123456")
        self.assertEqual([t["who"] for t in conv["turns"]], ["you", "voice"])
        self.assertEqual(conv["turns"][0]["text"], "Расскажи про Энди Гроува")
        self.assertEqual(conv["title"], "Расскажи про Энди Гроува")
        self.assertEqual(oct((self.root / "conv/v123456.json").stat().st_mode & 0o777), "0o600")
        out = H.save("v123456", self.turns(3)[2:3], start=2, ended=True)
        self.assertTrue(out["crm"].startswith("corp-crm/raw/jarvis-voice/2026-12-13--1600--jarvis-voice-123456"))
        md = (self.root / "HQ" / out["crm"]).read_text(encoding="utf-8")
        self.assertIn("source: jarvis-voice", md)
        self.assertIn("**Макс** 16:00: Расскажи про Энди Гроува", md)
        self.assertIn("**Jarvis** 16:00: Подробно", md)
        # only new turns are sent; a start past what the server has asks for everything again
        self.assertEqual(H.save("v123456", [], start=9), {"ok": False, "error": "resend_all", "have": 3})
        H.save("v123456", [], start=3, ended=True)
        self.assertEqual(len(H.get("v123456")["turns"]), 3)
        self.assertEqual(oct((self.root / "HQ" / out["crm"]).stat().st_mode & 0o777), "0o600")
        items = H.listing()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["turns"], 3)
        self.assertTrue(items[0]["in_crm"])
        self.assertEqual(items[0]["preview"], "Подробно: президент с 1979.")

    def test_bad_ids_and_no_crm_folder(self):
        for bad in ("../x", "a", "v1/../../etc", None, 5):
            with self.assertRaises(ValueError):
                H.save(bad, [])
        self.assertIsNone(H.get("../../etc/passwd"))
        with self.assertRaises(ValueError):
            H.save("v123456", "not-a-list")
        with patch.object(H, "CRM_DIR", self.root / "nope/corp-crm/raw/jarvis-voice"):
            self.assertIsNone(H.save("v654321", self.turns(2), ended=True)["crm"])
        self.assertEqual(H.save("v777777", [])["saved"], False)

    def test_tab_closed_mid_talk_goes_to_crm_later(self):
        now = time.time()
        H.save("v888888", self.turns(2), now=now - 2 * H.STALE_S)
        H.save("v999999", self.turns(2), now=now)
        items = {i["id"]: i for i in H.listing(now=now)["items"]}
        self.assertTrue(items["v888888"]["ended"] and items["v888888"]["in_crm"])
        self.assertFalse(items["v999999"]["ended"])


class PageBehaviourTests(unittest.TestCase):
    """Фразы выключения, «Hey Jarvis», шапка панели — проверка на реальном JS (node), а не по тексту исходника."""

    def node(self, code):
        import shutil
        import subprocess
        if not shutil.which("node"):
            self.skipTest("node not installed")
        r = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_stop_phrases(self):
        text = PAGE.decode()
        only = text.split("const STOP_ONLY = ", 1)[1].split(";\n", 1)[0]
        any_ = text.split("const STOP_END = ", 1)[1].split(";\n", 1)[0]
        phrases = ["Спасибо за работу, выключайся.", "спасибо за работу", "Отключайся", "Стоп!", "Хватит, Джарвис",
                   "конец связи", "пока, Джарвис", "Thank you, Jarvis", "на сегодня всё",
                   "Пока не надо", "стоп-лист покажи", "выключи свет в комнате", "расскажи про Intel", "Все",
                   "передай команде большое спасибо за их хорошую работу и спасибо за работу",
                   "давай закончим разговор про бюджет и перейдём к найму"]
        out = self.node(f"const a={only},b={any_};console.log(JSON.stringify({json.dumps(phrases)}.map(p=>a.test(p.trim())||(b.test(p.trim())&&p.trim().split(/\\s+/).length<=7))))")
        self.assertEqual(out, [True] * 9 + [False] * 7)

    def test_volume_phrases_and_steps(self):
        """«громче» / «тише» / «на максимум» (HQ#833): короткая реплика = команда, шаги в пределах, уровень помнится."""
        text = PAGE.decode()
        block = text.split("  const GAINS = ", 1)[1].split("  // Голосовая модель иногда", 1)[0]
        said = ["Громче", "сделай погромче, пожалуйста", "Джарвис, потише", "Громкость на максимум", "давай на полную",
                "louder please", "убавь звук",
                "Джарвис, говори чуть громче!", "turn it up", "сделай звук громче", "сделай погромче звук", "звук потише",
                "прибавь десять минут к таймеру", "в деревне стало тише и спокойнее, чем было в прошлом году летом",
                "расскажи про погоду", "запомни слово тише", "напомни завтра сделать музыку тише",
                "почему ты стал громче", "louder than before"]
        code = ("const store={};global.localStorage={getItem:k=>store[k]??null,setItem:(k,v)=>{store[k]=v}};"
                "const notes=[];const note=t=>notes.push(t);let audio=null;"
                f"const GAINS = {block}"
                f"const cmds={json.dumps(said)}.map(volumeCmd);"
                "const start=GAINS[gainIdx],lv=[];for(const c of ['up','up','up','up','up','down','max','up']){"
                "setVolume(c);lv.push(GAINS[gainIdx]);}"
                "console.log(JSON.stringify({cmds,start,lv,saved:store[VOL_KEY],notes,said:volumeSay('up')}))")
        out = self.node(code)
        self.assertEqual(out["cmds"], ["up", "up", "down", "max", "max", "up", "down", "up", "up", "up", "up", "down"] + [None] * 7)
        self.assertEqual(out["start"], 1)
        self.assertEqual(out["lv"], [1.3, 1.7, 2.2, 3, 3, 2.2, 3, 3])
        self.assertEqual(out["saved"], "3")
        self.assertEqual(out["notes"][-1], "🔊 Громкость голоса 300% — это максимум")
        self.assertEqual(out["said"], "Это уже максимум, громкость 300 процентов.")
        for needle in ("localStorage.setItem(VOL_KEY", "routeAudio(s)", "createDynamicsCompressor",
                       "const vc = volumeCmd(prompt); if (vc)", "boostOut.ctx.close()"):
            self.assertIn(needle, text)

    def test_volume_gain_routing(self):
        """Выше 100% — плеер приглушён и звук идёт через усиление; WebAudio не запущен — плеер играет сам (голос не пропадает)."""
        text = PAGE.decode()
        block = text.split("  const GAINS = ", 1)[1].split("  // Голосовая модель иногда", 1)[0]
        code = ("global.localStorage={getItem:()=>null,setItem:()=>{}};const note=()=>{};"
                "let audio={muted:false,volume:1};"
                f"const GAINS = {block}"
                "const out={};const mk=st=>({ctx:{state:st,resume:()=>Promise.resolve(),close:()=>Promise.resolve()},gain:{gain:{value:0}}});"
                "setVolume('max');boostOut=mk('suspended');applyGain();out.susp={m:audio.muted,v:audio.volume,g:boostOut.gain.gain.value};"
                "boostOut.ctx.state='running';applyGain();out.run={m:audio.muted,v:audio.volume,g:boostOut.gain.gain.value};"
                "setVolume('down');setVolume('down');setVolume('down');setVolume('down');setVolume('down');"
                "out.low={m:audio.muted,v:audio.volume,g:boostOut.gain.gain.value};"
                "boostOut=null;setVolume('max');out.none={m:audio.muted,v:audio.volume,said:volumeSay('max')};"
                "console.log(JSON.stringify(out))")
        out = self.node(code)
        self.assertEqual(out["susp"], {"m": False, "v": 1, "g": 0})
        self.assertEqual(out["run"], {"m": True, "v": 1, "g": 3})
        self.assertEqual(out["low"], {"m": False, "v": 0.7, "g": 0})
        self.assertFalse(out["none"]["m"])
        self.assertIn("не усиливает", out["none"]["said"])

    def test_wake_word_regex(self):
        from dashboard_builder.jarvis_dock import WAKE_JS
        rx = WAKE_JS.split("WAKE = ", 1)[1].split(";\n", 1)[0]
        said = ["Hey Jarvis", "хей джарвис", "Джарвис, привет", "эй Жарвис", "jarvis", "журнал", "джарвисы молчат тут"]
        out = self.node(f"const r={rx};console.log(JSON.stringify({json.dumps(said)}.map(s=>r.test(s))))")
        self.assertEqual(out, [True, True, True, True, True, False, False])

    def test_page_and_dock_wiring(self):
        page, dock = PAGE.decode(), DOCK.decode()
        for needle in ("/api/jarvis-voice/history", "jarvis-dock-minimize", "jarvis-dock-off", "jarvis-wake-set",
                       "makeJarvisWake", "command-center.theme.v3", 'id="m-wake"', 'id="hist"'):
            self.assertIn(needle, page)
        for needle in ("jarvis-dock-minimize", "jarvis-wake-set", "jarvis-voice-start", "makeJarvisWake"):
            self.assertIn(needle, dock)
        self.assertNotIn("/api/", dock)
        self.assertNotIn("jd-bar", dock)  # шапка теперь внутри страницы

    def test_back_button_to_command_center(self):
        """«← Назад» (HQ#809): видна в шапке разговора, закрывает и сохраняет разговор, потом ведёт на главную."""
        page = PAGE.decode()
        header = page.split('<header class="top">', 1)[1].split("</header>", 1)[0]
        self.assertTrue(header.lstrip().startswith('<a class="home" id="home" href="/"'))
        self.assertIn("Назад</a>", header)
        self.assertNotIn('aria-label="Command Center"', header)  # старая незаметная иконка-домик убрана
        self.assertIn('body:not([data-view="talk"]) .home { display:none; }', page)
        handler = page.split("let leaving = false;", 1)[1].split("// «Hey Jarvis»", 1)[0]
        harness = """
const run = (embed, finished0) => {
  const log = []; let h = null, finished = finished0, saving = null; const EMBED = embed;
  const $ = () => ({ addEventListener: (t, f) => { h = f; } });
  const send = m => { log.push('send:' + m.type); return true; };
  const finish = r => { finished = true; log.push('finish:' + r); saving = Promise.resolve(); };
  const toParent = m => log.push('parent:' + m.type);
  const statusEl = {}; const location = { set href(v) { log.push('go:' + v); } };
  const setTimeout = (f) => 0;
  let leaving = false;
  eval(HANDLER);
  let prevented = false; h({ preventDefault() { prevented = true; } });
  h({ preventDefault() {} });  // двойной клик не закрывает дважды
  return new Promise(r => global.setTimeout(() => r({ log, prevented }), 20));
};
Promise.all([run(false, false), run(true, false), run(false, true)]).then(o => console.log(JSON.stringify(o)));
""".replace("HANDLER", json.dumps(handler))
        talking, embed, idle = self.node(harness)
        self.assertEqual(talking, {"log": ["send:session.close", "finish:close_requested", "go:/"], "prevented": True})
        self.assertEqual(embed, {"log": ["parent:jarvis-dock-minimize", "parent:jarvis-dock-minimize"], "prevented": True})
        self.assertEqual(idle, {"log": [], "prevented": False})

def _chrome():
    import shutil
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if shutil.which(name):
            return shutil.which(name)
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return mac if os.path.exists(mac) else None


class OrangeAudioButtonTests(unittest.TestCase):
    """HQ#807: «Orange Audio» сразу над Jarvis, ведёт на /call; прячется под открытыми панелями Jarvis и «Спросить».
    Проверка в настоящем браузере: скрипт кнопки выполняется, кнопки отрисованы, меряем их места."""

    PROBE = r"""
<script>
window.addEventListener('load', () => setTimeout(() => {
  const r = el => { const b = el.getBoundingClientRect(); return { top: b.top, bottom: b.bottom, right: innerWidth - b.right,
                                                                  shown: getComputedStyle(el).display !== 'none' }; };
  const oa = document.getElementById('oa-btn'), jd = document.getElementById('jd-btn');
  const out = { href: oa && oa.getAttribute('href'), target: oa && oa.target, rel: oa && oa.rel,
                text: oa && oa.textContent.trim(), mascot: !!(oa && oa.querySelector('svg')), oa: r(oa), jd: r(jd) };
  jd.click(); out.oaWithJarvisPanel = r(oa).shown; jd.click(); out.oaAfterJarvisPanel = r(oa).shown;
  document.getElementById('ask').setAttribute('open', ''); out.oaWithAsk = r(oa).shown; out.jdWithAsk = r(jd).shown;
  const pre = document.createElement('pre'); pre.id = 'result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
}, 50));
</script>"""

    def render(self, width):
        import re
        import subprocess
        chrome = _chrome()
        if not chrome:
            self.skipTest("chrome not installed")
        index = (BUILDER / "mac-mini-dashboard" / "index.html").read_text(encoding="utf-8")
        # Правила Командного центра для кнопок у «Спросить» — как есть из index.html.
        rules = "\n".join(line for line in index.splitlines()
                          if "#jd-btn" in line or "#oa-btn" in line or line.startswith("body { --jd-"))
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page.html"
            page.write_text(
                "<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                f"<style>{rules}</style></head><body><details class='cc-ask-panel' id='ask'><summary>Спросить</summary></details>"
                f"<script>{DOCK.decode()}</script>{self.PROBE}</body></html>", encoding="utf-8")
            r = subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={tmp}/prof",
                                f"--window-size={width},800", "--virtual-time-budget=3000", "--dump-dom", page.as_uri()],
                               capture_output=True, text=True, timeout=60)
        found = re.search(r'<pre id="result">(.*?)</pre>', r.stdout, re.S)
        self.assertIsNotNone(found, r.stderr[-800:])
        import html as _html
        return json.loads(_html.unescape(found.group(1)))

    def test_desktop_button_sits_right_above_jarvis_and_opens_call(self):
        out = self.render(1200)
        self.assertEqual((out["href"], out["target"], out["rel"]), ("/call", "_blank", "noopener"))
        self.assertEqual(out["text"], "Orange Audio")
        self.assertTrue(out["mascot"])
        self.assertTrue(out["oa"]["shown"] and out["jd"]["shown"])
        self.assertAlmostEqual(out["oa"]["right"], out["jd"]["right"], delta=1)   # та же колонка, что Jarvis
        gap = out["jd"]["top"] - out["oa"]["bottom"]
        self.assertTrue(4 <= gap <= 24, gap)                                   # сразу над Jarvis, не наезжает
        self.assertFalse(out["oaWithJarvisPanel"])                             # панель Jarvis открыта — прячется
        self.assertTrue(out["oaAfterJarvisPanel"])
        self.assertFalse(out["oaWithAsk"])                                     # «Спросить» открыта — прячутся обе
        self.assertFalse(out["jdWithAsk"])

    def test_phone_button_still_above_jarvis(self):
        out = self.render(390)
        gap = out["jd"]["top"] - out["oa"]["bottom"]
        self.assertTrue(4 <= gap <= 24, gap)
        self.assertAlmostEqual(out["oa"]["right"], out["jd"]["right"], delta=1)


if __name__ == "__main__":
    unittest.main()
