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
    def test_long_context_keeps_newest_20k_and_uses_background_deadline(self):
        ws = FakeWS()
        jobs = V.Jobs(V.Bridge(connect=lambda: ws))
        ctx = "x" * 8000 + "я" * 19995 + "12345"
        jid = jobs.start("short", ctx)
        self.wait_done(jobs, jid)
        self.assertEqual(next(m["params"] for m in ws.sent if m["method"] == "prompt.submit")["voice_context"], ctx[-20000:])
        self.assertEqual(V.TURN_TIMEOUT_S, 1800)
        self.assertEqual(H.context_for(None, ctx, V.CONTEXT_MAX), ctx[-20000:])

    def wait_done(self, jobs, jid):
        with jobs._ready:
            self.assertTrue(jobs._ready.wait_for(lambda: jobs._jobs[jid]["state"] != "running", 3))

    def test_background_two_chats_progress_cancel_queued_and_running(self):
        seen, started, release = [], threading.Event(), threading.Event()

        class Bridge:
            def ask(self, text, ctx, on_progress, conv, cancel):
                seen.append(text)
                if text == "first":
                    started.set()
                    release.wait(3)
                return "result " + text

        with tempfile.TemporaryDirectory() as tmp, patch.object(H, "ROOT", Path(tmp)):
            jobs = V.Jobs(Bridge())
            first = jobs.start("first", conv="chat111", managed=True)
            self.assertTrue(started.wait(2))
            second = jobs.start("second", conv="chat111", managed=True)
            other = jobs.start("other", conv="chat222", managed=True)
            self.wait_done(jobs, other)
            self.assertEqual(H.get("chat222")["turns"][0]["text"], "result other")
            self.assertEqual({j["id"] for j in jobs.active()}, {first, second})
            self.assertTrue(jobs.cancel_job(second))
            self.wait_done(jobs, second)
            self.assertTrue(jobs.cancel_job(first))
            release.set()
            self.wait_done(jobs, first)
            self.assertEqual([jobs.get(j)["error"] for j in (first, second)], ["turn_cancelled"] * 2)
            self.assertEqual(seen, ["first", "other"])
            self.assertIsNone(H.get("chat111"))
            self.assertFalse(jobs.cancel_job(other))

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

    def test_status_exposes_model(self):
        with (patch.object(V, "_token", return_value="tok"),
              patch.object(V, "_http", return_value={"available": True, "mode": "gpt-live",
                                                      "voice": "marin", "model": "gpt-live-1.2"})):
            st = V.status()
            self.assertEqual(st["state"], "ready")
            self.assertEqual(st["model"], "gpt-live-1.2")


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
                                       ("GET", "/api/jarvis-voice/ask?active=1", None),
                                       ("POST", "/api/jarvis-voice/ask", {"cancel_job": "0123456789abcdef"}),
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

    def test_active_and_cancel_only_managed_jobs(self):
        path = "/api/jarvis-voice/ask"
        with patch.object(V, "jobs") as factory:
            jobs = factory.return_value
            jobs.active.return_value = [{"id": "0123456789abcdef"}]
            jobs.cancel_job.return_value = True
            self.assertEqual(self.call("GET", path + "?active=1")["payload"]["items"], jobs.active.return_value)
            self.assertEqual(self.call("POST", path, {"cancel_job": "0123456789abcdef"}, origin="https://evil.example")["status"], 403)
            self.assertEqual(self.call("POST", path, {"cancel_job": []})["status"], 400)
            self.assertEqual(self.call("POST", path, {"cancel_job": "0123456789abcdef"})["payload"], {"requested": True})
            jobs.cancel_job.assert_called_once_with("0123456789abcdef")
            jobs.start.assert_not_called()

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
        self.assertIn("microphone; camera; display-capture; autoplay", body)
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

    def test_voice_page_allows_camera_and_screen_permissions(self):
        handler = self.server.Handler.__new__(self.server.Handler)
        handler.path, handler.command = "/voice", "GET"
        handler.headers = {"Host": "localhost:9999"}
        handler.wfile = io.BytesIO()
        sent, hdrs = [], {}
        handler.send_response = lambda code, *a: sent.append(code)
        handler.send_header = lambda k, v: hdrs.setdefault(k, v)
        handler.end_headers = lambda: None
        handler.do_GET()
        self.assertEqual(sent, [200])
        self.assertEqual(hdrs.get("Permissions-Policy"), "microphone=(self), camera=(self), display-capture=(self)")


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

    def test_video_seconds_billed_at_video_rate_and_validated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(U, "USAGE_FILE", Path(tmp) / "u.jsonl"):
            now = time.mktime((2026, 12, 18, 12, 0, 0, 0, 0, -1))
            U.record("v1", 120, video_seconds=60, now=now)
            U.record("v2", 60, video_seconds=90, now=now)  # clamps to total session length
            with self.assertRaises(ValueError):
                U.record("v3", 60, video_seconds=-1, now=now)
            with self.assertRaises(ValueError):
                U.record("v3", 60, video_seconds="bad", now=now)
            summary = U.voice_summary(now)
            self.assertEqual(summary["video_price_per_min"], U.VIDEO_USD_PER_MIN)
            # 1 min audio-only ($0.05) + 1 min video ($0.07) + 1 min clamped video ($0.07) = $0.19
            self.assertEqual(summary["today"], {"talks": 2, "minutes": 3.0, "usd": 0.19})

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

    def test_stop_running_and_queued_turn_only(self):
        ws = FakeWS(events=[])
        original = ws.send_text

        def send(text):
            original(text)
            msg = json.loads(text)
            if msg["method"] == "session.interrupt":
                ws._push({"jsonrpc": "2.0", "id": msg["id"], "result": {}})

        ws.send_text = send
        jobs = V.Jobs(V.Bridge(connect=lambda: ws))
        first = jobs.start("one", conv="chat1", call="callA")
        deadline = time.monotonic() + 3
        while not any(m["method"] == "prompt.submit" for m in ws.sent) and time.monotonic() < deadline:
            time.sleep(.01)
        second = jobs.start("two", conv="chat1", call="callA")
        jobs.cancel_call("callA")
        with self.assertRaisesRegex(ValueError, "call_stopped"):
            jobs.start("late", conv="chat1", call="callA")
        while any(jobs.get(j)["state"] == "running" for j in (first, second)) and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual([jobs.get(j)["error"] for j in (first, second)], ["turn_cancelled"] * 2)
        self.assertEqual([m["method"] for m in ws.sent], ["session.create", "prompt.submit", "session.interrupt"])
        self.assertEqual(ws.sent[-1]["params"], {"session_id": "s1"})
        ws.close()

    def test_stop_during_submit_wait_interrupts_before_ack(self):
        ws = CountingWS()
        original = ws.send_text
        pending = threading.Event()
        interrupted = threading.Event()

        def send(text):
            msg = json.loads(text)
            if msg["method"] == "prompt.submit" and not pending.is_set():
                ws.sent.append(msg)
                pending.set()  # Hermes received it but does not acknowledge.
            elif msg["method"] == "session.interrupt":
                ws.sent.append(msg)
                ws._push({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
                interrupted.set()
            else:
                original(text)

        ws.send_text = send
        self.addCleanup(ws.close)
        bridge = V.Bridge(connect=lambda: ws)
        jobs = V.Jobs(bridge)
        first = jobs.start("one", conv="chat1", call="callA")
        self.assertTrue(pending.wait(2))
        jobs.cancel_call("callA")
        self.assertTrue(interrupted.wait(1), "Stop waited for the submit timeout")
        self.assertEqual(ws.sent[-1]["params"], {"session_id": "s1"})
        ws._push({"jsonrpc": "2.0", "id": ws.sent[1]["id"], "result": {}})
        second = jobs.start("two", conv="chat1", call="callB")
        deadline = time.monotonic() + 2
        while jobs.get(second)["state"] == "running" and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(jobs.get(first)["error"], "turn_cancelled")
        self.assertEqual(jobs.get(second)["state"], "done")
        self.assertEqual(ws.sent[-1]["params"]["session_id"], "s2")
        self.assertFalse(bridge._waiting)

    def test_timeout_before_stop_interrupts_only_unconfirmed_turn(self):
        for failure in ("prompt.submit_timeout", "turn_timeout", "prompt.submit: busy"):
            with self.subTest(failure=failure):
                bridge = V.Bridge()
                cancel = threading.Event()
                def rpc(method, params, **kwargs):
                    if method == "session.create":
                        return {"session_id": "old"}
                    if method == "prompt.submit" and failure != "turn_timeout":
                        raise V.Unavailable(failure)
                with patch.object(bridge, "rpc", side_effect=rpc) as calls, patch.object(V, "TURN_TIMEOUT_S", 0):
                    with self.assertRaisesRegex(V.Unavailable, failure):
                        bridge.ask("one", "", conv="chat1", cancel=cancel)
                    cancel.set()  # Stop arrives after the job already returned an error.
                    self.assertNotIn("chat1", bridge._sessions)
                    interrupts = [c.args[1] for c in calls.call_args_list if c.args[0] == "session.interrupt"]
                    self.assertEqual(interrupts, [] if failure.endswith("busy") else [{"session_id": "old"}])

    def test_submit_timeout_does_not_reuse_session(self):
        bridge = V.Bridge()
        cancel = threading.Event()
        def rpc(method, params, **kwargs):
            if method == "session.create":
                return {"session_id": "old"}
            if method == "prompt.submit":
                cancel.set()
                raise V.Unavailable("prompt.submit_timeout")
            self.assertEqual((method, params), ("session.interrupt", {"session_id": "old"}))
        with patch.object(bridge, "rpc", side_effect=rpc) as calls:
            with self.assertRaisesRegex(V.Unavailable, "prompt.submit_timeout"):
                bridge.ask("one", "", conv="chat1", cancel=cancel)
            self.assertNotIn("chat1", bridge._sessions)
            self.assertEqual(calls.call_count, 3)

    def test_immediate_stop_late_post_and_stale_timer(self):
        page = PAGE.decode()
        def part(a, b):
            return page[page.index(a):page.index(b, page.index(a))]
        js = part("let voiceCall =", "async function onDelegation") + part("function stop(why)", "const toggle") + part("function ensureBrain", "function onEvent")
        result = self.node(js + """
        function newConvId(){ return "first"; }
        let finished=false, convId='one', lastDelegationAt=0, activeDelegation=null;
        const log=[], timers=[], setTimeout=f=>timers.push(f);
        const send=()=>true, finish=()=>{finished=true;log.push('closed')};
        let resolve;
        const api=async (m,path,b)=>b.cancel_call ? log.push(b.voice_call) : new Promise(r=>resolve=r);
        (async()=>{
          const late=askVoice(voiceCall,{});
          ensureBrain('напомни');
          stop('phrase'); stop('phrase');
          finished=false; voiceCall={stopped:false,jobs:new Set(['other'])};
          resolve({id:'late'}); await late;
          await timers[0]();
          console.log(JSON.stringify(log));
        })();
        """)
        self.assertEqual(result, ["closed", "first"])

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

    def test_off_stops_call_and_keeps_summary(self):
        page = PAGE.decode()
        handler = page[page.index("$('off').addEventListener"):page.index("// «← Назад»")]
        self.assertEqual(self.node("""
        const log=[], document={body:{dataset:{}}}, finished=false;
        const stop=()=>{log.push('stop');document.body.dataset.view='sum'};
        const $=()=>({addEventListener:(name,f)=>f()});
        """ + handler + "console.log(JSON.stringify(log))"), ["stop"])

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
  const stop = () => { finished = true; log.push('stop'); saving = Promise.resolve(); };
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
        self.assertEqual(talking, {"log": ["stop", "go:/"], "prevented": True})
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
            r = subprocess.run([chrome, "--headless=new", "--use-mock-keychain", "--disable-gpu", "--no-sandbox", f"--user-data-dir={tmp}/prof",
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


class ChatsTests(unittest.TestCase):
    """HQ#839: несколько чатов — продолжить старый чат с тем же контекстом, своя сессия Jarvis на чат, удалить из списка."""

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

    def test_continued_chat_reopens_and_gets_a_fresh_summary_without_second_telegram(self):
        t0 = time.time() * 1000
        H.save("vchat01", [{"who": "you", "text": "Кодовое слово бегемот", "at": t0},
                           {"who": "jarvis", "text": "Запомнил: бегемот.", "at": t0 + 1}], ended=True)
        H.update("vchat01", {"summary": {"state": "ready", "topic": "Кодовое слово"}, "telegram": {"text": True}})
        ended = []
        with patch.object(H, "ENDED_HOOK", ended.append):
            # the chat is opened again and continued: open again, old summary gone, Telegram mark kept
            H.save("vchat01", [{"who": "you", "text": "Какое слово?", "at": t0 + 9}], start=2)
            conv = H.get("vchat01")
            self.assertFalse(conv["ended"])
            self.assertNotIn("summary", conv)
            self.assertEqual(conv["telegram"], {"text": True})
            self.assertEqual(len(conv["turns"]), 3)
            # ending it again calls the summary hook again (it will not resend to Telegram)
            H.save("vchat01", [], start=3, ended=True)
            self.assertEqual(ended, ["vchat01"])
            self.assertTrue(H.get("vchat01")["ended"])
            # a resend of the same turns (409 path) does not reopen an ended chat
            H.save("vchat01", H.get("vchat01")["turns"], start=0)
            self.assertTrue(H.get("vchat01")["ended"])

    def test_list_uses_model_topic_as_title_and_reports_server_time(self):
        H.save("vchat02", [{"who": "you", "text": "Длинная первая фраза про отпуск", "at": time.time() * 1000}])
        self.assertEqual(H.listing()["items"][0]["title"], "Длинная первая фраза про отпуск")
        H.update("vchat02", {"summary": {"state": "ready", "topic": "План отпуска"}})
        out = H.listing()
        self.assertEqual(out["items"][0]["title"], "План отпуска")
        self.assertAlmostEqual(out["now"], time.time(), delta=5)
        self.assertEqual(out["recent_s"], H.RECENT_S)

    def test_context_for_mixes_saved_turns_with_live_transcript(self):
        t0 = time.time() * 1000
        H.save("vchat03", [{"who": "you", "text": "Кодовое слово бегемот", "at": t0},
                           {"who": "jarvis", "text": "Запомнил.", "at": t0 + 1},
                           {"who": "you", "text": "Какое слово?", "at": t0 + 2}])
        ctx = H.context_for("vchat03", "User: Какое слово?", 6000)
        self.assertTrue(ctx.startswith("Earlier in this chat:\nUser: Кодовое слово бегемот\nJarvis: Запомнил."))
        self.assertTrue(ctx.endswith("\n\nUser: Какое слово?"))
        self.assertEqual(ctx.count("Какое слово?"), 1)  # already in the live part, not repeated
        self.assertEqual(H.context_for(None, "live", 6000), "live")
        self.assertEqual(H.context_for("../etc", "live", 6000), "live")
        self.assertEqual(H.context_for("vnone00", "", 6000), "")
        # the budget holds: newest turns win, long answers are cut
        many = [{"who": "jarvis" if i % 2 else "you", "text": f"реплика {i} " + "х" * 2000, "at": t0 + i} for i in range(40)]
        H.save("vchat04", many)
        ctx = H.context_for("vchat04", "", 6000)
        self.assertLessEqual(len(ctx), 6000)
        self.assertIn("реплика 39", ctx)
        self.assertNotIn("реплика 0 ", ctx)

    def test_delete_moves_the_chat_out_of_the_list(self):
        H.save("vchat05", [{"who": "you", "text": "тест", "at": time.time() * 1000}])
        self.assertTrue(H.delete("vchat05"))
        self.assertIsNone(H.get("vchat05"))
        self.assertEqual(H.listing()["items"], [])
        self.assertEqual(len(list((self.root / "conv/deleted").glob("vchat05-*.json"))), 1)
        self.assertFalse(H.delete("vchat05"))
        with self.assertRaises(ValueError):
            H.delete("../x")

    def test_stale_tab_cannot_cut_turns_added_elsewhere(self):
        t0 = time.time() * 1000
        two = [{"who": "you", "text": "Кодовое слово бегемот", "at": t0}, {"who": "jarvis", "text": "Запомнил.", "at": t0 + 1}]
        H.save("vchat07", two)
        H.save("vchat07", [{"who": "you", "text": "С Mac mini", "at": t0 + 5}], start=2)   # another Mac continued
        H.save("vchat07", [], start=2, ended=True)                                       # the old MacBook tab closes
        self.assertEqual([t["text"] for t in H.get("vchat07")["turns"]], ["Кодовое слово бегемот", "Запомнил.", "С Mac mini"])
        H.save("vchat07", [{"who": "you", "text": "С MacBook", "at": t0 + 6}], start=2)  # its own new turn is kept
        H.save("vchat07", two, start=0)                                                  # a full resend adds nothing twice
        self.assertEqual(len(H.get("vchat07")["turns"]), 4)

    def test_deleted_chat_is_not_brought_back_by_a_late_save(self):
        t0 = time.time() * 1000
        H.save("vchat08", [{"who": "you", "text": "тест", "at": t0}])
        H.delete("vchat08")
        self.assertEqual(H.save("vchat08", [], start=1, ended=True), {"ok": False, "error": "deleted", "have": 0})
        self.assertEqual(H.save("vchat08", [{"who": "you", "text": "тест", "at": t0}])["error"], "deleted")
        self.assertIsNone(H.get("vchat08"))
        self.assertEqual(H.listing(now=time.time() + 2 * H.STALE_S)["items"], [])

    def test_summary_of_old_content_is_not_written_after_the_chat_was_continued(self):
        from dashboard_builder import jarvis_voice_summary as S
        t0 = time.time() * 1000
        H.save("vchat09", [{"who": "you", "text": "раз два три четыре пять шесть семь восемь девять", "at": t0},
                           {"who": "jarvis", "text": "Готово.", "at": t0 + 1}], ended=True)

        def runner(system, prompt, model):  # while the model thinks, Max continues the chat
            H.save("vchat09", [{"who": "you", "text": "ещё вопрос", "at": t0 + 9}], start=2)
            return json.dumps({"topic": "старое", "talked": ["x"], "done": [], "waiting": []})
        sums = S.Summaries(runner, sender=lambda *a: {"text": True}, settle_s=0, spawn=lambda w: w())
        self.assertTrue(sums.start("vchat09"))
        conv = H.get("vchat09")
        self.assertNotIn("summary", conv)        # the stale summary was not written
        self.assertNotIn("telegram", conv)
        self.assertFalse(conv["ended"])

    def test_read_error_and_invalid_json_never_replace_existing_chat(self):
        H.save("closed2", [{"who": "you", "text": "first", "at": 1}])
        path = H.ROOT / "closed2.json"
        before = path.read_bytes()
        with patch.object(Path, "read_text", side_effect=OSError("EIO")), self.assertRaises(OSError):
            H.save_answer("closed2", "late")
        self.assertEqual(path.read_bytes(), before)
        path.write_text("{")
        with self.assertRaises(OSError):
            H.save_answer("closed2", "late")
        self.assertEqual(path.read_text(), "{")

    def test_answer_retries_after_lost_disk_ack_with_no_second_model_turn(self):
        H.save("closed3", [{"who": "you", "text": "first", "at": 1}])
        ws = FakeWS()
        jobs = V.Jobs(V.Bridge(connect=lambda: ws))
        saved = H._write_private
        writes = []
        def lost_ack(path, text):
            saved(path, text)
            writes.append(str(path))
            if len(writes) == 1:
                raise OSError("EIO")
        with patch.object(H, "_write_private", side_effect=lost_ack):
            jid = jobs.start("first", conv="closed3", managed=True)
            with jobs._ready:
                self.assertTrue(jobs._ready.wait_for(lambda: jobs._jobs[jid]["state"] != "running", 3))
            self.assertEqual(jobs.get(jid)["error"], "history_unwritable")
            self.assertTrue(jobs.get(jid)["text"])
            self.assertEqual(jobs.active()[0]["id"], jid)
            with jobs._ready:
                self.assertTrue(jobs._ready.wait_for(lambda: jobs._jobs[jid]["state"] == "done", 4))
        self.assertFalse(jobs.active())
        self.assertEqual(len(H.get("closed3")["turns"]), 2)
        self.assertEqual(sum(m["method"] == "prompt.submit" for m in ws.sent), 1)

    def test_unsaved_reply_blocks_only_its_chat_until_retry(self):
        class Echo:
            def ask(self, text, ctx, on_progress, conv, cancel):
                return text
        jobs = V.Jobs(Echo())
        store = H.save_answer
        failed = []
        def outage(conv, answer, stamp):
            if answer == "answer1" and not failed:
                failed.append(1)
                raise OSError("disk")
            return store(conv, answer, stamp)
        def wait(jid, state):
            with jobs._ready:
                self.assertTrue(jobs._ready.wait_for(lambda: jobs._jobs[jid]["state"] == state, 4))
        with patch.object(H, "save_answer", side_effect=outage):
            first = jobs.start("answer1", conv="ordered", managed=True)
            wait(first, "unsaved")
            second = jobs.start("answer2", conv="ordered", managed=True)
            other = jobs.start("answer3", conv="another", managed=True)
            wait(other, "done")
            self.assertEqual(jobs.get(second)["state"], "running")
            wait(first, "done")
            wait(second, "done")
        self.assertEqual([t["text"] for t in H.get("ordered")["turns"]], ["answer1", "answer2"])

    def test_committed_positions_for_questions_and_speech_survive_retries(self):
        cid = "pos123"
        question = {"who": "you", "text": "first", "at": 100}
        self.assertEqual(H.save(cid, [question])["positions"], [0])
        self.assertEqual(H.save_answer(cid, "answer", 1)[0]["position"], 1)
        batch = [question, {"who": "you", "text": "second", "at": 101},
                 {"who": "voice", "text": "thinking", "at": 102}]
        for _ in range(2):
            self.assertEqual(H.save(cid, batch, start=1)["positions"], [0, 2, 3])
        self.assertEqual(len(H.get(cid)["turns"]), 4)

    def test_late_answer_keeps_completed_summary_and_delivery_marker(self):
        for state in ("ready", "skipped"):
            cid = "test_" + state
            H.save(cid, [{"who": "you", "text": "hello", "at": 1}], ended=True)
            H.update(cid, {"summary": {"state": state}, "telegram": {"text": True}})
            H.save_answer(cid, "late answer")
            self.assertEqual(H.get(cid)["summary"]["state"], state)
            self.assertTrue(H.get(cid)["telegram"]["text"])

    def test_closed_tab_persists_long_answer_once_without_reopening_or_resending(self):
        with patch.object(H, "ENDED_HOOK") as end:
            H.save("closed1", [{"who": "you", "text": "first", "at": 1}], ended=True)
            parts = H.save_answer("closed1", "x" * 4000 + "tail")
            self.assertEqual(len(parts), 2)
            H.save("closed1", parts)
            self.assertTrue(H.get("closed1")["ended"])
            self.assertEqual([t["position"] for t in parts], [1, 2])
            self.assertEqual(H.get("closed1")["turns"][1:], [{k: v for k, v in t.items() if k != "position"} for t in parts])
            end.assert_called_once_with("closed1")
            H.delete("closed1")
            self.assertEqual(H.save_answer("closed1", "late"), [])
            self.assertIsNone(H.get("closed1"))

    def test_typed_question_is_not_repeated_in_context(self):
        t0 = time.time() * 1000
        H.save("vchat10", [{"who": "you", "text": "Кодовое слово бегемот", "at": t0},
                           {"who": "jarvis", "text": "Запомнил.", "at": t0 + 1},
                           {"who": "you", "text": "Какое слово?", "at": t0 + 2}])
        ctx = H.context_for("vchat10", "", 6000, ask="Какое  слово?")
        self.assertEqual(ctx, "Earlier in this chat:\nUser: Кодовое слово бегемот\nJarvis: Запомнил.")


class CountingWS(FakeWS):
    def send_text(self, text, opcode=1):
        msg = json.loads(text)
        if msg["method"] == "session.create":
            self.sent.append(msg)
            n = sum(1 for m in self.sent if m["method"] == "session.create")
            self._push({"jsonrpc": "2.0", "id": msg["id"], "result": {"session_id": f"s{n}"}})
            return
        super().send_text(text, opcode)


class ChatSessionTests(unittest.TestCase):
    def test_each_chat_has_its_own_jarvis_session(self):
        ws = CountingWS()
        b = V.Bridge(connect=lambda: ws)
        b.ask("a", "", conv="vchatAA")
        b.ask("b", "", conv="vchatBB")
        b.ask("c", "", conv="vchatAA")
        subs = [m["params"]["session_id"] for m in ws.sent if m["method"] == "prompt.submit"]
        self.assertEqual(subs, ["s1", "s2", "s1"])
        jobs = V.Jobs(b)
        jid = jobs.start("d", "ctx", conv="vchatBB")
        for _ in range(50):
            if jobs.get(jid)["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual([m["params"]["session_id"] for m in ws.sent if m["method"] == "prompt.submit"][-1], "s2")


class ChatRouteTests(unittest.TestCase):
    call = RouteTests.call

    @classmethod
    def setUpClass(cls):
        RouteTests.setUpClass()
        cls.server = RouteTests.server

    def test_ask_with_chat_gets_chat_context_and_delete_is_owner_only(self):
        with tempfile.TemporaryDirectory() as d, patch.object(H, "ROOT", Path(d) / "conv"):
            H.save("vchat06", [{"who": "you", "text": "Кодовое слово бегемот", "at": time.time() * 1000}])
            seen = {}

            class Jobs:
                def start(self, text, context="", conv=None, call=None):
                    seen.update(text=text, context=context, conv=conv)
                    return "j1"
            with patch.object(V, "jobs", return_value=Jobs()):
                out = self.call("POST", "/api/jarvis-voice/ask", {"text": "Какое слово?", "conv": "vchat06"})
                self.assertEqual(out["status"], 200)
                self.assertEqual(seen["conv"], "vchat06")
                self.assertIn("User: Кодовое слово бегемот", seen["context"])
                self.assertEqual(self.call("POST", "/api/jarvis-voice/ask", {"text": "x", "conv": "../x"})["status"], 400)
                self.call("POST", "/api/jarvis-voice/ask", {"text": "x", "context": "live"})
                self.assertEqual((seen["conv"], seen["context"]), (None, "live"))  # old pages work as before
            path = "/api/jarvis-voice/history/delete"
            self.assertEqual(self.call("POST", path, {"id": "vchat06"}, token=None)["status"], 401)
            self.assertEqual(self.call("POST", path, {"id": "vchat06"}, token="wrong")["status"], 401)
            self.assertIsNotNone(H.get("vchat06"))
            self.assertEqual(self.call("POST", path, {"id": "vchat06"}), {"status": 200, "payload": {"deleted": True}})
            self.assertEqual(self.call("POST", path, {"id": "vchat06"})["status"], 404)
            self.assertEqual(self.call("POST", path, {"id": "../x"})["status"], 400)



class ChatsPageBrowserTests(unittest.TestCase):
    """HQ#839 в настоящем браузере (headless Chrome) с подменённым API: список, новый чат, продолжение старого,
    ответ после переключения, удаление, «Hey Jarvis»."""

    MOCK = r"""<script>
(() => {
  const CFG = __CFG__; const now = () => Date.now() / 1000;
  window.__JV_SAVE_BATCH = 1;  // like the server's MAX_BATCH, but tiny: every save must arrive in full, in parts
  const STORE = window.STORE = {}; const ASKS = window.ASKS = []; const JOBS = {};
  STORE.vold0001 = { id: 'vold0001', title: 'Кодовое слово бегемот', started: now() - CFG.age, updated: now() - CFG.age, ended: true,
    turns: [{ who: 'you', text: 'Кодовое слово бегемот', at: 1 }, { who: 'jarvis', text: 'Запомнил: бегемот.', at: 2 }] };
  const switching = String(CFG.restore).startsWith('switch');
  if (switching) {
    STORE.vold0001.turns = [{who:'you',text:'Q1',at:10},{who:'jarvis',text:'A1',at:11}];
    STORE.vother01 = { ...STORE.vold0001, id:'vother01', turns:[{who:'you',text:'OTHER',at:1}] };
    window.FAILED_ONCE = true;
  }
  const res = (o, status = 200) => Promise.resolve(new Response(JSON.stringify(o), { status, headers: { 'Content-Type': 'application/json' } }));
  window.fetch = (url, opt = {}) => {
    const u = new URL(url, 'http://cc.test'), p = u.pathname, m = (opt.method || 'GET').toUpperCase();
    const body = opt.body ? JSON.parse(opt.body) : {};
    if (p === '/api/jarvis-voice/status') return res({ state: 'voice_off' });
    if (p === '/api/jarvis-voice/history' && m === 'GET') {
      const id = u.searchParams.get('id');
      if (id && String(CFG.restore).endsWith('Offline')) return res({}, 503);
      if (id && CFG.restore === 'click' && !window.SLOW) { window.SLOW = true; const snapshot = res(STORE[id]); return new Promise(r => setTimeout(() => r(snapshot), 1800)); }
      if (id) return STORE[id] ? res(STORE[id]) : res({ error: 'unknown_conversation' }, 404);
      const items = Object.values(STORE).sort((a, b) => b.updated - a.updated).map(c => ({ id: c.id, title: c.title, started: c.started,
        updated: c.updated, ended: c.ended, turns: c.turns.length }));
      return res({ items, crm_dir: 'corp-crm/raw/jarvis-voice', now: now(), recent_s: 1800 });
    }
    if (p === '/api/jarvis-voice/history' && m === 'POST') {
      if (switching && body.turns.some(t => t.text === 'Q2')) {
        if (!window.DELAYED) {
          window.DELAYED = true;
          if (CFG.restore === 'switchFailed') STORE.vold0001.turns.push({who:'jarvis',text:'A0',at:12});
          return new Promise(r => setTimeout(() => r(window.fetch(url, opt)), 1600));
        }
        if (CFG.restore === 'switchFailed') return res({}, 503);
      }
      if (window.FAIL_SAVES) return res({}, 503);
      if (!window.FAILED_ONCE) { window.FAILED_ONCE = true; return res({ error: 'busy' }, 500); }  // next save resends 2 turns at once
      const c = STORE[body.id] || (STORE[body.id] = { id: body.id, title: body.turns[0].text, started: now(), turns: [] });
      if (body.from > c.turns.length) return res({ ok: false, error: 'resend_all', have: c.turns.length }, 409);
      const seen = new Set(c.turns.map(t => t.who + '|' + t.text + '|' + t.at));  // appends only, like the server
      c.turns = c.turns.concat(body.turns.slice(0, 1).filter(t => !seen.has(t.who + '|' + t.text + '|' + t.at))); c.updated = now(); c.ended = !!body.ended;
      const positions = body.turns.map(t => c.turns.findIndex(o => o.who === t.who && o.at === t.at && o.text === t.text));
      return res({ ok: true, have: c.turns.length, positions });
    }
    if (p === '/api/jarvis-voice/history/delete') { delete STORE[body.id]; return res({ deleted: true }); }
    if (p === '/api/jarvis-voice/ask' && u.searchParams.has('active')) {
      if (['reverse','reverseOffline','between','betweenOffline'].includes(CFG.restore)) {
        return new Promise(r=>setTimeout(()=>{
          const job = {id:'late',label:'Q1',conv:ASKS[0].conv};
          JOBS.late = {b:{text:'Q1',conv:job.conv},polls:0};
          r(res({items:[job]}));
        },650));
      }
      if (!CFG.restore || switching || CFG.restore === 'order' || String(CFG.restore).startsWith('voiceAck')) return res({ items: [] });
      const job = { id: 'bg01', label: 'поздно', conv: 'vold0001' };
      JOBS.bg01 = job;
      return res({ items: [job] });
    }
    if (p === '/api/jarvis-voice/ask' && u.searchParams.get('id') === 'bg01') {
      const t = { who: 'jarvis', text: 'Уже готово', at: 3 };
      return res({ state: 'done', text: t.text, saved_turns: [t] });
    }
    if (p === '/api/jarvis-voice/ask' && body.cancel_job) { JOBS[body.cancel_job].cancelled = true; return res({ requested: true }); }
    if (p === '/api/jarvis-voice/ask' && m === 'POST') {
      ASKS.push(body); const id = 'j' + ASKS.length; JOBS[id] = { b: body, polls: 0 };
      if (body.voice_call) return new Promise(r => setTimeout(() => r(res({id})), 450));
      return res({ id });
    }
    if (p === '/api/jarvis-voice/ask') { const j = JOBS[u.searchParams.get('id')];
      if (j.b.text === 'Q1' && ++j.polls === 1) return res({ state: 'unsaved', text: 'A1', error: 'history_unwritable' });
      if (j.b.text === 'Q1' || j.b.text === 'Q2') {
        const c = STORE[j.b.conv];
        if (c.turns.some(t => t.text === 'A1') && !c.turns.some(t => t.text === 'A2')) {
          c.turns.push({who:'jarvis', text:'A2', at:102, position:c.turns.length});
          c.replies = c.turns.filter(t => t.who === 'jarvis');
        }
        const answers = c.replies || (c.replies = [1,2].map(n => ({who:'jarvis', text:'A'+n, at:100+n, position:c.turns.length+n-1})));
        if (!c.turns.some(t => t.text === 'A1')) c.turns.push(...answers);
        const t = answers[j.b.text === 'Q1' ? 0 : 1];
        return res({ state: 'done', text:t.text, saved_turns:[t] });
      }
      if (j.cancelled) return res({ state: 'error', error: 'turn_cancelled' });
      if (j.b.text === 'Отмени') return res({ state: 'running', seconds: 300 });
      if (j.b.text.startsWith('Долгий') && ++j.polls < 4) return res({ state: 'running', seconds: 300 });
      return res({ state: 'done', text: 'Ответ на «' + j.b.text + '»' }); }
    return res({}, 404);
  };
})();
</script>"""

    PROBE = r"""<script>
(async () => {
  const $ = id => document.getElementById(id), sleep = ms => new Promise(r => setTimeout(r, ms));
  const until = async (f, what) => { for (let i = 0; i < 300; i++) { if (f()) return; await sleep(50); } throw new Error('timeout: ' + what); };
  const rows = box => document.querySelectorAll(box + ' .chat-row').length;
  const texts = () => [...document.querySelectorAll('#log .msg:not(.sys)')].map(m => m.querySelector('.txt') ? m.querySelector('.txt').textContent : m.textContent);
  const say = t => { $('say').value = t; $('compose').requestSubmit(); };
  const out = {};
  try {
    await sleep(300);
    if (String(__RESTORE__).startsWith('switch')) {
      const open = id => document.querySelector('#side-list .chat-row[data-id="' + id + '"] .chat').click();
      open('vold0001'); await until(()=>texts().length===2, 'first chat'); say('Q2');
      await sleep(300); open('vother01'); await until(()=>texts()[0]==='OTHER', 'switch');
      await sleep(300); open('vold0001'); await until(()=>texts()[0]==='Q1', 'reopen');
      await sleep(3500);
      out.asks = ASKS.map(a=>[a.conv,a.text]); out.screen = texts();
      out.stored = STORE.vold0001.turns.map(t=>t.text);
      out.refused = $('log').textContent.includes('Запрос не запущен');
      throw null;
    }
    if (['between','betweenOffline','voiceAck','voiceAckOffline'].includes(__RESTORE__)) {
      if (window.simulateSpeech) window.simulateSpeech(); else say('Q1');
      await until(() => ASKS.length, 'Q1 submitted');
      const c = STORE[ASKS[0].conv];
      // The server committed A1 before Q2, but Q2's result is observed first.
      c.turns.push({who:'jarvis', text:'A1', at:101, position:1});
      say('Q2'); await sleep(5500);
      out.ordered = texts(); out.stored = c.turns.map(t => t.text); throw null;
    }
    if (['reverse','reverseOffline'].includes(__RESTORE__)) {
      say('Q2'); await sleep(5500); out.ordered = texts(); throw null;
    }
    if (__RESTORE__ === 'order') {
      say('Q1'); await sleep(100); say('Q2');
      await sleep(4500); out.ordered = texts(); throw null;
    }
    if (__RESTORE__ === 'click') document.querySelector('#pending button').click();
    if (__RESTORE__) { await sleep(2200); out.restored = texts(); throw null; }
    if (__WAKE__) { await sleep(1500); out.wakeLog = texts(); throw null; }
    await until(() => rows('#side-list') === 1, 'list');
    out.side = getComputedStyle($('side')).display !== 'none';
    if (!out.side) { $('hist').click(); await until(() => rows('#hist-body') === 1, 'phone list'); out.phoneList = true; throw null; }
    say('Привет, это тест'); await until(() => texts().length === 2, 'first answer');
    out.first = { ask: ASKS[0], log: texts(), kept: sessionStorage.getItem('jarvis-voice.chat.v1') };
    await until(() => (STORE[ASKS[0].conv] || { turns: [] }).turns.length === 2, 'both turns saved in parts');
    await until(() => rows('#side-list') === 2, 'new chat in list');
    out.current = document.querySelector('.chat-row[data-current="true"]').dataset.id;
    $('side-new').click(); out.afterNew = texts().length;
    document.querySelector('.chat-row[data-id="vold0001"] .chat').click(); await until(() => texts().length === 2, 'old chat');
    out.opened = texts();
    say('Какое слово?'); await until(() => texts().length === 4, 'old chat answer');
    out.second = ASKS[1];
    say('Долгий вопрос'); await sleep(200); $('side-new').click();
    await until(() => STORE.vold0001.turns.some(t => t.who === 'jarvis' && t.text.includes('Долгий')), 'answer kept after switch');
    out.oldTurns = STORE.vold0001.turns.map(t => t.who + ': ' + t.text);
    window.confirm = () => true; const test = ASKS[0].conv;
    document.querySelector('.chat-row[data-id="' + test + '"] .del').click(); await until(() => !STORE[test] && rows('#side-list') === 1, 'deleted');
    out.deleted = true;
    say('Отмени'); await until(() => $('pending').textContent.includes('В фоне'), 'background');
    $('pending').querySelector('button:last-child').click();
    await until(() => !$('pending').children.length, 'cancel');
    out.cancelled = $('log').textContent.includes('Задача остановлена.');
    window.FAIL_SAVES = true; const count = ASKS.length;
    say('Диск недоступен'); await sleep(400);
    out.refused = count === ASKS.length && $('log').textContent.includes('Запрос не запущен');
  } catch (e) { if (e) out.error = String(e); }
  const pre = document.createElement('pre'); pre.id = 'result'; pre.textContent = JSON.stringify(out); document.body.appendChild(pre);
})();
</script>"""

    def render(self, width, *, wake=False, age=90000, restore=False):
        import html as _html
        import re
        import subprocess
        chrome = _chrome()
        if not chrome:
            self.skipTest("chrome not installed")
        page = PAGE.decode().replace("<head>", "<head>" + self.MOCK.replace("__CFG__", json.dumps({"age": age, "restore": restore})), 1)
        if restore is True:
            page = page.replace("<head>", "<head><script>sessionStorage.setItem('jarvis-voice.chat.v1','vold0001')</script>", 1)
        if str(restore).startswith("voiceAck"):
            page = page.replace("let typing = false;", """let typing = false;
              window.simulateSpeech = () => {
                convId = newConvId(); userBuf = 'Q1'; userBubble = bubble('you live', userBuf);
                transcript = [{who:'user',text:'Q1',start:0,end:1}]; onDelegation('first');
              };""")
        probe = self.PROBE.replace("__RESTORE__", json.dumps(restore))
        page = page.replace("</body>", probe.replace("__WAKE__", "true" if wake else "false") + "</body>", 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice.html"
            path.write_text(page, encoding="utf-8")
            r = subprocess.run([chrome, "--headless=new", "--use-mock-keychain", "--disable-gpu", "--no-sandbox", f"--user-data-dir={tmp}/prof",
                                f"--window-size={width},800", "--virtual-time-budget=60000", "--dump-dom",
                                path.as_uri() + ("?autostart=1&talk=oa-1" if wake else "")],
                               capture_output=True, text=True, timeout=90)
        found = re.search(r'<pre id="result">(.*?)</pre>', r.stdout, re.S)
        self.assertIsNotNone(found, r.stderr[-800:])
        out = json.loads(_html.unescape(found.group(1)))
        self.assertNotIn("error", out)
        return out

    def test_late_restore_does_not_determine_reply_order(self):
        for mode in ("reverse", "reverseOffline"):
            result = self.render(390, restore=mode)
            self.assertEqual([t for t in result["ordered"] if t in ("A1", "A2")], ["A1", "A2"])

    def test_pending_question_survives_switch_back_to_stale_history(self):
        result = self.render(1100, restore="switchSave")
        self.assertEqual(result["asks"], [["vold0001", "Q2"]])
        self.assertFalse(result["refused"])
        self.assertEqual(result["screen"], ["Q1", "A1", "Q2", "A2"])
        self.assertEqual(result["stored"], result["screen"])

    def test_unrelated_committed_turn_cannot_acknowledge_failed_question(self):
        result = self.render(1100, restore="switchFailed")
        self.assertEqual(result["asks"], [])
        self.assertTrue(result["refused"])
        self.assertEqual(result["screen"], ["Q1", "A1", "A0"])
        self.assertEqual(result["stored"], result["screen"])

    def test_answer_already_committed_before_second_question(self):
        for mode in ("between", "betweenOffline", "voiceAck", "voiceAckOffline"):
            with self.subTest(mode=mode):
                result = self.render(390, restore=mode)
                self.assertEqual(result["stored"], ["Q1", "A1", "Q2", "A2"])
                self.assertEqual(result["ordered"], result["stored"])

    def test_slow_save_poll_does_not_invert_answers_on_screen(self):
        result = self.render(390, restore="order")
        self.assertEqual(result["ordered"], ["Q1", "Q2", "A1", "A2"])

    def test_job_finishes_while_restoring_history(self):
        result = self.render(390, restore=True)
        self.assertEqual(result["restored"].count("Уже готово"), 1)

    def test_job_finishes_while_opening_from_pending_button(self):
        result = self.render(390, restore="click")
        self.assertEqual(result["restored"].count("Уже готово"), 1)

    def test_desktop_new_chat_continue_old_switch_and_delete(self):
        out = self.render(1280)
        self.assertTrue(out["side"])
        first = out["first"]
        self.assertEqual(first["log"], ["Привет, это тест", "Ответ на «Привет, это тест»"])
        self.assertEqual((first["ask"]["text"], first["ask"]["context"]), ("Привет, это тест", ""))
        self.assertTrue(first["ask"]["conv"].startswith("v"))
        self.assertTrue(first["ask"]["background"])
        self.assertTrue(out["cancelled"])
        self.assertTrue(out["refused"])
        self.assertEqual(first["kept"], first["ask"]["conv"])            # a reload reopens this chat
        self.assertEqual(out["current"], first["ask"]["conv"])
        self.assertEqual(out["afterNew"], 0)
        self.assertEqual(out["opened"], ["Кодовое слово бегемот", "Запомнил: бегемот."])
        self.assertEqual(out["second"]["conv"], "vold0001")              # Jarvis is asked inside the old chat
        self.assertEqual(out["oldTurns"][-2:], ["you: Долгий вопрос", "jarvis: Ответ на «Долгий вопрос»"])
        self.assertTrue(out["deleted"])

    def test_phone_lists_chats_in_the_chats_view(self):
        self.assertEqual(self.render(390), {"side": False, "phoneList": True})

    def test_hey_jarvis_continues_a_recent_chat_only(self):
        self.assertEqual(self.render(390, wake=True, age=60)["wakeLog"][:2], ["Кодовое слово бегемот", "Запомнил: бегемот."])
        self.assertEqual(self.render(390, wake=True, age=7200)["wakeLog"], [])


class VideoVisionBrowserTests(unittest.TestCase):
    def _run_browser(self, model="gpt-live-1.2", has_display=True, width=390):
        import html as _html
        import re
        import subprocess
        chrome = _chrome()
        if not chrome:
            self.skipTest("chrome not installed")
        mock = """<script>
(() => {
  const LOG = window.__VLOG = { transceivers: [], replaced: [], stopped: [], events: [], usage: [] };
  const makeTrack = kind => {
    const ls = {};
    return {
      kind, readyState: 'live', enabled: true,
      stop() { this.readyState = 'ended'; LOG.stopped.push(kind); },
      addEventListener(ev, fn) { (ls[ev] = ls[ev] || []).push(fn); },
      _fire(ev) { this.readyState = 'ended'; (ls[ev] || []).forEach(fn => fn()); },
    };
  };
  let lastCam = null, lastScreen = null;
  window.AudioContext = class {
    constructor() { this.state = 'running'; this.destination = {}; }
    createGain() { return { gain: { value: 0 }, connect() {} }; }
    createDynamicsCompressor() { return { threshold: {}, knee: {}, ratio: {}, attack: {}, release: {}, connect() {} }; }
    createAnalyser() { return { fftSize: 0, frequencyBinCount: 4 }; }
    createMediaStreamSource() { return { connect() {} }; }
    resume() { return Promise.resolve(); }
    close() { return Promise.resolve(); }
  };
  const wrapStream = track => {
    let s;
    if (track.kind === 'camera' || track.kind === 'screen') {
      const cv = document.createElement('canvas'); cv.width = 640; cv.height = 360;
      const ctx = cv.getContext('2d'); ctx.fillStyle = '#334'; ctx.fillRect(0, 0, 640, 360);
      s = cv.captureStream(1);
    } else {
      s = new MediaStream();
    }
    s.getTracks = () => [track];
    s.getVideoTracks = () => (track.kind === 'camera' || track.kind === 'screen' ? [track] : []);
    s.getAudioTracks = () => (track.kind === 'audio' ? [track] : []);
    return s;
  };
  let denyDisplay = false;
  const md = {
    getUserMedia: async c => {
      if (c && c.video) { lastCam = makeTrack('camera'); return wrapStream(lastCam); }
      const t = makeTrack('audio'); return wrapStream(t);
    },
  };
  if (__HAS_DISPLAY__) {
    md.getDisplayMedia = async () => {
      if (denyDisplay) throw Object.assign(new Error('denied'), { name: 'NotAllowedError' });
      lastScreen = makeTrack('screen'); return wrapStream(lastScreen);
    };
  }
  window.__setDenyDisplay = v => { denyDisplay = !!v; };
  Object.defineProperty(navigator, 'mediaDevices', { value: md, configurable: true });
  window.RTCPeerConnection = class {
    constructor() { this.iceGatheringState = 'complete'; this.localDescription = { sdp: 'v=0' }; this._dc = null; }
    addTrack() {}
    addTransceiver(kind, opts) {
      LOG.transceivers.push([kind, opts && opts.direction]);
      const tx = {
        currentDirection: 'sendonly',
        sender: { replaceTrack: async t => { LOG.replaced.push(t ? t.kind : null); } },
      };
      return tx;
    }
    createDataChannel(name) {
      this._dc = { readyState: 'open', send: s => LOG.events.push(JSON.parse(s)), close() {} };
      return this._dc;
    }
    async createOffer() { return { type: 'offer', sdp: 'v=0' }; }
    async setLocalDescription(d) { this.localDescription = d; }
    async setRemoteDescription() {
      setTimeout(() => this._dc && this._dc.onmessage && this._dc.onmessage({ data: JSON.stringify({ type: 'session.started', session: { id: 'live_test' } }) }), 10);
    }
    close() {}
  };
  window.fetch = async (url, opt = {}) => {
    const p = new URL(url, 'http://cc.test').pathname;
    if (p === '/api/jarvis-voice/status') return new Response(JSON.stringify({ state: 'ready', model: __MODEL__, voice: 'marin' }), { status: 200 });
    if (p === '/api/jarvis-voice/live') return new Response(JSON.stringify({ sdp: 'v=0', session_id: 'live_test' }), { status: 200 });
    if (p === '/api/jarvis-voice/usage') { LOG.usage.push(JSON.parse(opt.body)); return new Response(JSON.stringify({ ok: true }), { status: 200 }); }
    if (p === '/api/jarvis-voice/history') return new Response(JSON.stringify({ items: [], now: 0, recent_s: 1800, ok: true }), { status: 200 });
    if (p === '/api/jarvis-voice/ask') return new Response(JSON.stringify({ items: [], requested: true }), { status: 200 });
    return new Response('{}', { status: 200 });
  };
  window.__fireScreenEnd = () => lastScreen && lastScreen._fire('ended');
})();
</script>""".replace("__MODEL__", json.dumps(model)).replace("__HAS_DISPLAY__", "true" if has_display else "false")

        probe = """<script>
(async () => {
  const $ = id => document.getElementById(id), sleep = ms => new Promise(r => setTimeout(r, ms));
  const until = async (f, what) => { for (let i = 0; i < 120; i++) { if (f()) return; await sleep(25); } throw new Error('timeout: ' + what); };
  const out = {};
  try {
    await sleep(100);
    out.screenHidden = $('screen').hidden;
    out.initialBarOverflow = document.getElementById('bar').scrollWidth > window.innerWidth;
    $('main').click();
    await until(() => $('sub').textContent === 'слушаю', 'connected');
    await sleep(30);
    out.camDisabledAfterConnect = $('cam').disabled;
    out.screenDisabledAfterConnect = $('screen').disabled;
    if (!out.camDisabledAfterConnect) {
      $('cam').click();
      await until(() => !$('vprev').hidden, 'cam preview');
      await sleep(50);
      out.camPressed = $('cam').getAttribute('aria-pressed');
      out.camLabel = $('vlabel').textContent;
      out.docOverflowWithVideo = document.documentElement.scrollWidth > window.innerWidth;
      out.barOverflowWithVideo = document.getElementById('bar').scrollWidth > window.innerWidth;
      if (__HAS_DISPLAY__) {
        window.__setDenyDisplay(true);
        $('screen').click();
        await until(() => document.querySelector('#log .msg.sys:last-child')?.textContent?.includes('экрану'), 'screen denied keeps cam');
        out.camStillOnAfterDeniedSwitch = $('cam').getAttribute('aria-pressed') === 'true' && !$('vprev').hidden;
        window.__setDenyDisplay(false);
        $('screen').click();
        await until(() => $('screen').getAttribute('aria-pressed') === 'true', 'switch to screen');
        out.camPressedAfterSwitch = $('cam').getAttribute('aria-pressed');
        out.screenLabel = $('vlabel').textContent;
        window.__fireScreenEnd();
        await until(() => $('vprev').hidden, 'screen ended');
        out.screenPressedAfterEnd = $('screen').getAttribute('aria-pressed');
        $('cam').click();
        await until(() => !$('vprev').hidden, 'cam restart');
        $('vstop').click();
        await until(() => $('vprev').hidden, 'vstop button');
        out.stoppedByVstop = $('cam').getAttribute('aria-pressed') === 'false';
      }
    }
    $('main').click();
    await until(() => $('mute').disabled, 'stopped');
    out.log = window.__VLOG;
  } catch (e) { out.error = e.message; }
  const pre = document.createElement('pre'); pre.id = 'vresult'; pre.textContent = JSON.stringify(out);
  document.body.appendChild(pre);
})();
</script>""".replace("__HAS_DISPLAY__", "true" if has_display else "false")

        page = PAGE.decode().replace("<head>", "<head>" + mock, 1).replace("</body>", probe + "</body>", 1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice.html"
            path.write_text(page, encoding="utf-8")
            r = subprocess.run([chrome, "--headless=new", "--use-mock-keychain", "--disable-gpu", "--no-sandbox",
                                f"--user-data-dir={tmp}/prof", f"--window-size={width},800",
                                "--virtual-time-budget=30000", "--dump-dom", path.as_uri()],
                               capture_output=True, text=True, timeout=60)
        found = re.search(r'<pre id="vresult">(.*?)</pre>', r.stdout, re.S)
        self.assertIsNotNone(found, r.stderr[-800:])
        out = json.loads(_html.unescape(found.group(1)))
        self.assertNotIn("error", out)
        return out

    def test_video_camera_and_screen_lifecycle_on_gpt_live_1_2(self):
        out = self._run_browser(model="gpt-live-1.2", has_display=True, width=360)
        self.assertFalse(out["screenHidden"])
        self.assertFalse(out["initialBarOverflow"])
        self.assertFalse(out["docOverflowWithVideo"])
        self.assertFalse(out["barOverflowWithVideo"])
        self.assertFalse(out["camDisabledAfterConnect"])
        self.assertFalse(out["screenDisabledAfterConnect"])
        self.assertEqual(out["camPressed"], "true")
        self.assertEqual(out["camLabel"], "Камера видна Jarvis")
        self.assertTrue(out["camStillOnAfterDeniedSwitch"])
        self.assertEqual(out["camPressedAfterSwitch"], "false")
        self.assertEqual(out["screenLabel"], "Экран виден Jarvis")
        self.assertEqual(out["screenPressedAfterEnd"], "false")
        self.assertTrue(out["stoppedByVstop"])
        self.assertEqual(out["log"]["transceivers"], [["video", "sendonly"]])
        self.assertEqual(out["log"]["replaced"], ["camera", "screen", None, "camera", None])
        self.assertIn("camera", out["log"]["stopped"])
        self.assertIn("screen", out["log"]["stopped"])
        self.assertTrue(all("video_seconds" in u for u in out["log"]["usage"]))
        types = [e["type"] for e in out["log"]["events"]]
        self.assertIn("session.thinking.append", types)
        self.assertIn("session.instructions.append", types)

    def test_screen_hidden_without_display_media_and_video_off_on_legacy_model(self):
        mobile = self._run_browser(model="gpt-live-1.2", has_display=False, width=390)
        self.assertTrue(mobile["screenHidden"])
        self.assertFalse(mobile["docOverflowWithVideo"])
        self.assertFalse(mobile["camDisabledAfterConnect"])
        double_digit = self._run_browser(model="gpt-live-1.10", has_display=False, width=390)
        self.assertEqual(double_digit["log"]["transceivers"], [["video", "sendonly"]])
        legacy = self._run_browser(model="gpt-live-1.1", has_display=True, width=390)
        self.assertTrue(legacy["camDisabledAfterConnect"])
        self.assertTrue(legacy["screenDisabledAfterConnect"])
        self.assertEqual(legacy["log"]["transceivers"], [])


if __name__ == "__main__":
    unittest.main()
