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
                                       ("POST", "/api/jarvis-voice/reset", {"fresh": True})):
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
        self.assertNotIn("token", text.lower().replace("owner_token_required", ""))
        self.assertIn("frame-ancestors 'none'", CSP)
        self.assertNotIn("http", CSP)


if __name__ == "__main__":
    unittest.main()
