"""🎙 Jarvis голосом с телефона, Mac mini и MacBook (Макс 2026-12-08: «хочу в любой момент через телефон, Mac mini
и Mac Pro говорить с ним голосом как живой про весь контекст», «давай», «заверши все»).

Command Center становится тем же клиентом Jarvis, что приложение Hermes Desktop:
- живой голос — GPT-Live (OpenAI, WebRTC). Страница шлёт SDP-предложение сюда, а сюда — в локальный бэкенд Jarvis
  `hermes -p jarvis serve` (`POST /api/audio/voice-live/session`); ключ OpenAI остаётся в профиле Jarvis на Mac mini;
- думает Jarvis: на каждое `session.delegation.created` страница присылает сюда, что сказал Макс, а этот модуль
  отдаёт вопрос бэкенду по его JSON-RPC (`prompt.submit`, `surface: voice-live`) — с теми же правами и
  инструментами, что голос в Desktop (бэкенд запущен с `HERMES_DESKTOP=1`, проверка `_desktop_owner` в плагинах).

Бэкенд — служба launchd `com.pirajoke.jarvis-voice-backend` (127.0.0.1:9131, токен в
`~/.config/jarvis-voice/session-token`, 600). Всё здесь только для владельца: проверку делает сервер Command Center.
Ответ Jarvis долгий (10–60 с), а Cloudflare рвёт запрос через 100 с, поэтому вопрос — задание с номером, а
страница спрашивает его состояние раз в секунду.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import secrets
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

BACKEND = os.environ.get("JARVIS_VOICE_BACKEND", "http://127.0.0.1:9131")
TOKEN_FILE = Path(os.environ.get("JARVIS_VOICE_TOKEN_FILE", Path.home() / ".config/jarvis-voice/session-token"))
SDP_MAX = 60_000
TEXT_MAX = 2_000
CONTEXT_MAX = 20_000
TURN_TIMEOUT_S = 30 * 60  # hard stop for a stalled background turn
FAILED_STATUSES = {"error", "failed", "interrupted", "cancelled", "canceled"}
JOBS_KEEP = 30
PING_EVERY_S = 15
SESSIONS_KEEP = 20        # сессий Jarvis на чаты (HQ#839): старые забываются, контекст чата всё равно придёт из истории


class Unavailable(RuntimeError):
    """Бэкенд Jarvis не отвечает или не настроен."""


def _token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def status() -> dict:
    """Готов ли голос: есть токен, бэкенд отвечает, режим gpt-live доступен."""
    if not _token():
        return {"state": "not_installed"}
    try:
        data = _http("GET", "/api/audio/voice-live/status", None, timeout=5)
    except Unavailable as exc:
        return {"state": "backend_down", "reason": str(exc)[:120]}
    ok = bool(data.get("available")) and data.get("mode") == "gpt-live"
    return {"state": "ready" if ok else "voice_off", "mode": data.get("mode"), "voice": data.get("voice"),
            "model": data.get("model"), "reason": data.get("reason")}


def _http(method: str, path: str, body, timeout: float = 45) -> dict:
    token = _token()
    if not token:
        raise Unavailable("no_token")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BACKEND + path, data=data, method=method,
                                 headers={"X-Hermes-Session-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raise Unavailable(f"http_{exc.code}") from None
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        raise Unavailable(type(exc).__name__) from None


def create_live_session(sdp: str) -> dict:
    """SDP-предложение браузера → ответ GPT-Live. Ключ OpenAI в браузер не попадает."""
    if not isinstance(sdp, str) or not sdp.strip() or len(sdp) > SDP_MAX:
        raise ValueError("invalid_sdp")
    data = _http("POST", "/api/audio/voice-live/session", {"sdp": sdp, "history": []}, timeout=45)
    transport = data.get("transport") or {}
    if not data.get("ok") or not transport.get("sdp"):
        raise Unavailable("no_answer")
    return {"sdp": transport["sdp"], "session_id": (data.get("session") or {}).get("id")}


_BRAIN_CACHE: dict = {}


def brain_usage_cached(ttl: float = 60) -> dict:
    hit = _BRAIN_CACHE.get("v")
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    value = brain_usage()
    _BRAIN_CACHE["v"] = (time.time(), value)
    return value


def brain_usage(now: float | None = None) -> dict:
    """Расход «мозга» Jarvis (Claude по API: Telegram, Desktop, голос) из его аналитики `/api/analytics/usage`.

    Hermes считает `estimated_cost` по прайсу провайдера; `actual_cost` пока пустой.
    """
    if not _token():
        raise Unavailable("no_token")
    data = _http("GET", "/api/analytics/usage?days=31&profile=jarvis", None, timeout=8)
    now = now if now is not None else time.time()
    today, month = time.strftime("%Y-%m-%d", time.localtime(now)), time.strftime("%Y-%m", time.localtime(now))

    def cost(row):
        # Hermes v0.22 writes actual_cost as COALESCE(..., 0): 0 means "no invoice data", not "free".
        # So a positive actual cost wins; otherwise the price-list estimate (checked on the Mac mini 08.12).
        def num(key):
            try:
                return float(row.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0
        actual = num("actual_cost")
        return actual if actual > 0 else num("estimated_cost")

    def tokens(row):
        total = 0
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens"):
            try:
                total += int(row.get(key) or 0)
            except (TypeError, ValueError):
                pass
        return total

    daily = [r for r in (data.get("daily") or []) if isinstance(r, dict)]
    day_rows = [r for r in daily if str(r.get("day", ""))[:10] == today]
    month_rows = [r for r in daily if str(r.get("day", ""))[:7] == month]
    week_days = {time.strftime("%Y-%m-%d", time.localtime(now - i * 86400)) for i in range(7)}
    week_rows = [r for r in daily if str(r.get("day", ""))[:10] in week_days]
    models = []
    for r in (data.get("by_model") or [])[:6]:
        if isinstance(r, dict):
            models.append({"model": str(r.get("model") or "?")[:60], "usd": round(cost(r), 2)})
    return {"today": {"usd": round(sum(map(cost, day_rows)), 2)},
            "week": {"usd": round(sum(map(cost, week_rows)), 2)},
            "month": {"usd": round(sum(map(cost, month_rows)), 2)},
            "tokens_today": sum(map(tokens, day_rows)), "models_31d": models}


# ---------- минимальный WebSocket-клиент (только 127.0.0.1, без TLS; stdlib) ----------

class WebSocket:
    def __init__(self, url: str, timeout: float = 10):
        u = urlsplit(url)
        if u.scheme != "ws" or u.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("local ws only")
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        path = u.path + ("?" + u.query if u.query else "")
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                           f"Origin: http://{u.hostname}:{u.port}\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise Unavailable("ws_handshake_closed")
            head += chunk
            if len(head) > 65536:
                raise Unavailable("ws_handshake_too_big")
        head, self._buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise Unavailable("ws_handshake_" + head.split(b"\r\n", 1)[0].decode(errors="replace")[-20:])
        self.sock.settimeout(None)
        self._send_lock = threading.Lock()

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("ws closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_text(self, text: str, opcode: int = 1) -> None:
        payload = text.encode() if isinstance(text, str) else text
        head = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = secrets.token_bytes(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(head + mask + masked)

    def recv_text(self) -> str:
        """Следующее текстовое сообщение (склеивает фрагменты, отвечает на ping)."""
        parts = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if b2 & 0x80 else b""
            data = self._recv_exact(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 8:
                raise ConnectionError("ws close")
            if opcode == 9:
                self.send_text(data, opcode=10)
                continue
            if opcode == 10:
                continue
            parts.append(data)
            if fin:
                return b"".join(parts).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


# ---------- мост к JSON-RPC бэкенда ----------

def _text_of(payload) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("text", "delta", "content", "message"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
    return ""


def _default_connect():
    token = _token()
    if not token:
        raise Unavailable("no_token")
    return WebSocket(BACKEND.replace("http://", "ws://") + "/api/ws?token=" + token)


class Bridge:
    """Одно постоянное соединение с бэкендом: своя сессия Jarvis на каждый чат (HQ#839), чаты не смешиваются."""

    def __init__(self, connect=None):
        self._connect = connect or _default_connect
        self._lock = threading.Lock()
        self._ws = None
        self._rid = 0
        self._waiting: dict = {}
        self._listeners: dict = {}
        self._sessions: dict = {}   # чат → сессия Jarvis; None — без чата (старые страницы)
        self._last_used = 0.0

    @property
    def session_id(self):
        return self._sessions.get(None)

    # соединение
    def _ensure(self):
        with self._lock:
            if self._ws is not None:
                return self._ws
            try:
                ws = self._connect()
            except Unavailable:
                raise
            except (OSError, ValueError) as exc:
                raise Unavailable(type(exc).__name__) from None
            self._ws = ws
            self._sessions.clear()
            threading.Thread(target=self._reader, args=(ws,), daemon=True).start()
            threading.Thread(target=self._pinger, args=(ws,), daemon=True).start()
            return ws

    def _drop(self, ws):
        with self._lock:
            if self._ws is not ws:
                return  # the old pinger must not drop a reconnected session
            self._ws = None
            self._sessions.clear()
            listeners = list(self._listeners.values())
            waiting, self._waiting = self._waiting, {}
        for slot in waiting.values():
            slot["error"] = "disconnected"
            slot["event"].set()
        for fn in listeners:
            fn({"type": "_disconnected"})
        ws.close()

    def _reader(self, ws):
        try:
            while True:
                raw = ws.recv_text()
                for line in raw.splitlines() or [raw]:
                    line = line.strip()
                    if line:
                        self._handle(line)
        except (ConnectionError, OSError, ValueError):
            self._drop(ws)

    def _pinger(self, ws):
        while self._ws is ws:
            time.sleep(PING_EVERY_S)
            if self._ws is not ws:
                return
            try:
                ws.send_text(json.dumps({"jsonrpc": "2.0", "id": "ping", "method": "gateway.ping", "params": {}}))
            except OSError:
                self._drop(ws)
                return

    def _handle(self, line: str):
        try:
            msg = json.loads(line)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        if msg.get("method") == "event":
            params = msg.get("params") or {}
            fn = self._listeners.get(params.get("session_id"))
            if fn:
                fn({"type": params.get("type") or "", "payload": params.get("payload")})
            return
        slot = self._waiting.get(str(msg.get("id")))
        if slot is not None:
            slot["reply"] = msg
            slot["event"].set()

    def rpc(self, method: str, params: dict, timeout: float = 30, *, cancel=None) -> dict:
        ws = self._ensure()
        with self._lock:
            self._rid += 1
            rid = str(self._rid)
            slot = {"event": threading.Event()}
            self._waiting[rid] = slot
        try:
            ws.send_text(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
            deadline = time.monotonic() + timeout
            while not slot["event"].is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Unavailable(f"{method}_timeout")
                if cancel is not None and cancel.is_set():
                    # Prefer an already delivered reply (especially a busy rejection).
                    if slot["event"].is_set():
                        break
                    raise Unavailable("turn_cancelled")
                slot["event"].wait(remaining if cancel is None else min(remaining, 0.05))
        finally:
            self._waiting.pop(rid, None)
        if slot.get("error"):
            raise Unavailable(slot["error"])
        reply = slot["reply"]
        if reply.get("error"):
            err = reply["error"]
            raise Unavailable(f"{method}: {(err.get('message') if isinstance(err, dict) else err) or 'error'}"[:160])
        return reply.get("result") or {}

    def _session(self, conv=None) -> str:
        sid = self._sessions.get(conv)
        if sid:
            return sid
        result = self.rpc("session.create", {})
        sid = result.get("session_id")
        if not sid:
            raise Unavailable("no_session")
        self._sessions[conv] = sid
        while len(self._sessions) > SESSIONS_KEEP:
            self._sessions.pop(next(iter(self._sessions)))
        return sid

    def ask(self, text: str, context: str, on_progress=None, conv=None, cancel=None) -> str:
        """Один ход Jarvis в чате conv. on_progress(text_so_far, tool_label) — для «думаю…» в голосе."""
        sid = self._session(conv)
        done = threading.Event()
        state = {"text": "", "final": None, "error": None}

        def listener(ev):
            kind, payload = ev.get("type", ""), ev.get("payload")
            if kind == "message.delta":
                state["text"] += _text_of(payload)
                if on_progress:
                    on_progress(state["text"], None)
            elif kind == "message.complete":
                final = _text_of(payload)
                state["final"] = final if final.strip() else state["text"]
                status = str((payload or {}).get("status") or "") if isinstance(payload, dict) else ""
                if status.lower() in FAILED_STATUSES and not state["final"].strip():
                    state["error"] = "turn_" + status.lower()
                done.set()
            elif kind.startswith("tool.") and on_progress:
                label = (payload or {}).get("name") or (payload or {}).get("tool") if isinstance(payload, dict) else None
                on_progress(state["text"], label)
            elif kind in ("_disconnected",) or kind.endswith(".error") or kind == "error":
                state["error"] = (_text_of(payload) or kind)[:200]
                done.set()

        self._listeners[sid] = listener
        submitted = False
        interrupt = False
        try:
            if cancel is not None and cancel.is_set():
                raise Unavailable("turn_cancelled")
            submitted = True
            self.rpc("prompt.submit", {"session_id": sid, "text": text[:TEXT_MAX], "surface": "voice-live",
                                       "voice_context": context[-CONTEXT_MAX:], "voice_turn": True}, cancel=cancel)
            interrupt = True  # Hermes accepted this turn.
            deadline = time.monotonic() + TURN_TIMEOUT_S
            while not done.wait(0.05):
                if cancel is not None and cancel.is_set():
                    raise Unavailable("turn_cancelled")
                if time.monotonic() >= deadline:
                    raise Unavailable("turn_timeout")
        except Unavailable as exc:
            # Lost acknowledgement: stop now, before the job leaves the queue.
            # An explicit rejection (e.g. busy) may refer to another turn.
            if str(exc) in ("prompt.submit_timeout", "turn_cancelled"):
                interrupt = True
            raise
        finally:
            self._listeners.pop(sid, None)
            # Even a timed-out submit may have reached Hermes. Never reuse
            # that session for a new job, even if interruption itself fails.
            if submitted and (not done.is_set() or state["error"]):
                if self._sessions.get(conv) == sid:
                    self._sessions.pop(conv)
                if interrupt and not done.is_set():
                    self.rpc("session.interrupt", {"session_id": sid}, timeout=5)
        if state["error"] and not (state["final"] or "").strip():
            raise Unavailable(state["error"])
        self._last_used = time.time()
        return (state["final"] or state["text"]).strip()

    def reset(self):
        """Новый разговор: следующая реплика каждого чата откроет новую сессию Jarvis."""
        self._sessions.clear()


# ---------- задания для страницы ----------

class Jobs:
    def __init__(self, bridge: Bridge | None = None):
        self.bridge = bridge or Bridge()
        self._jobs: dict = {}
        self._lock = threading.Lock()
        self._ready = threading.Condition(self._lock)
        self._running = set()  # at most two different sessions, FIFO within a chat

        self._stopped = {}

    def cancel_call(self, call):
        # Keep a tombstone for a POST still in flight at the time of stop.
        with self._lock:
            now = time.monotonic()
            self._stopped = {key: expiry for key, expiry in self._stopped.items() if expiry > now}
            self._stopped[call] = now + 600
            for job in self._jobs.values():
                if job["call"] == call and job["state"] == "running" and not job.get("finishing"):
                    job["cancel"].set()
            self._ready.notify_all()

    def cancel_job(self, job_id):
        with self._ready:
            job = self._jobs.get(job_id)
            if not job or not job["managed"] or job["state"] != "running" or job.get("finishing"):
                return False
            job["cancel"].set()
            self._ready.notify_all()
            return True

    def active(self):
        with self._lock:
            return [{k: job[k] for k in ("id", "conv", "label")} for job in self._jobs.values()
                    if job["managed"] and job["state"] in ("running", "unsaved")]

    def start(self, text: str, context: str = "", conv=None, call=None, managed=False) -> str:
        text = " ".join(str(text or "").split())[:TEXT_MAX]
        if not text:
            raise ValueError("empty_text")
        context = str(context or "")[-CONTEXT_MAX:]
        job_id = secrets.token_hex(8)
        job = {"id": job_id, "state": "running", "text": "", "partial": "", "tool": None, "started": time.time()}
        with self._lock:
            if call and call in self._stopped:
                raise ValueError("call_stopped")
            job.update(call=call, conv=conv, managed=bool(managed and conv), label=text[:80])
            job["cancel"] = threading.Event()
            self._jobs[job_id] = job
            for old in sorted(self._jobs.values(), key=lambda j: j["started"])[:-JOBS_KEEP]:
                if old["state"] in ("done", "error"):
                    self._jobs.pop(old["id"], None)
        threading.Thread(target=self._run, args=(job, text, context, conv), daemon=True).start()
        return job_id

    def _run(self, job, text, context, conv=None):
        def progress(partial, tool):
            job["partial"] = partial[-4000:]
            if tool:
                job["tool"] = str(tool)[:60]
        def ready():
            if job["cancel"].is_set():
                return True
            if len(self._running) >= 2:
                return False
            for other in self._jobs.values():
                if other is job:
                    return True
                # A failed write blocks only this chat until its reply is on
                # disk. Never let a later answer overtake the retry.
                if other["conv"] == conv and (other["state"] == "running" or
                                              other.get("error") == "history_unwritable"):
                    return False
            return False

        result = {"state": "error", "error": "turn_cancelled"}
        try:
            with self._ready:
                self._ready.wait_for(ready)
                if job["cancel"].is_set():
                    return
                self._running.add(job["id"])
            answer = self.bridge.ask(text, context, on_progress=progress, conv=conv, cancel=job["cancel"])
            with self._lock:
                if job["cancel"].is_set():
                    return
                job["finishing"] = True
            result = {"state": "done", "text": answer}
            if job["managed"]:
                # Reuse the timestamp even if the acknowledgement of a successful
                # write is lost. No retry ever resubmits the prompt to Hermes.
                stamp = time.time_ns() // 1_000_000
                result = self._persist(conv, answer or "Готово.", stamp)
        except Unavailable as exc:
            result = {"state": "error", "error": str(exc)[:160]}
        except Exception as exc:
            result = {"state": "error", "error": type(exc).__name__}
        finally:
            with self._ready:
                job.update(result)
                self._running.discard(job["id"])
                self._ready.notify_all()

        # Release the session and capacity first. During a disk outage the
        # owner can retrieve the answer and see the failure after a reload.
        delay = 1
        while result.get("error") == "history_unwritable":
            time.sleep(delay)
            delay = min(delay * 2, 60)
            result = self._persist(conv, result["text"], stamp)
            with self._ready:
                job.update(result)
                self._ready.notify_all()

    @staticmethod
    def _persist(conv, answer, stamp):
        from . import jarvis_voice_history as history
        try:
            parts = history.save_answer(conv, answer, stamp)
        except (OSError, ValueError) as exc:
            reason = "history_full" if str(exc) == "history_full" else "history_unwritable"
            return {"state": "unsaved", "text": answer, "error": reason}
        if not parts:
            return {"state": "error", "text": "", "error": "chat_deleted"}
        return {"state": "done", "text": answer, "saved_turns": parts, "error": None}

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(str(job_id or ""))
            if job is None:
                return None
            out = {k: job.get(k) for k in ("id", "state", "text", "partial", "tool", "error", "saved_turns")}
        out["seconds"] = round(time.time() - job["started"], 1)
        return out


_JOBS = None
_JOBS_LOCK = threading.Lock()


def jobs() -> Jobs:
    global _JOBS
    with _JOBS_LOCK:
        if _JOBS is None:
            _JOBS = Jobs()
        return _JOBS
