"""💸 Сколько стоит голосовой Jarvis (Макс 2026-12-08: «сделай понимание, сколько я трачу, какой-нибудь интерфейсик»).

Две статьи расходов:
- живой голос GPT-Live (OpenAI) — поминутно. Страница /voice сообщает сюда длительность каждого разговора
  (раз в 30 с и в конце), строка на событие в `~/.agent-bridge/jarvis-voice/usage.jsonl`;
- «мозг» Jarvis и голосовые ответы в Telegram — их считает сам Jarvis (Hermes), берём из его аналитики через
  локальный бэкенд (`/api/analytics/usage`), если она отвечает.

Цены — оценка по прайсу OpenAI (GPT-Live-1: $0.05 за минуту активного разговора, 08.12.2026), переопределяются
переменными окружения. Это не счёт OpenAI: точная сумма — в кабинете OpenAI.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

USAGE_FILE = Path(os.environ.get("JARVIS_VOICE_USAGE_FILE",
                                 Path.home() / ".agent-bridge/jarvis-voice/usage.jsonl"))
VOICE_USD_PER_MIN = float(os.environ.get("JARVIS_VOICE_USD_PER_MIN", "0.05"))
VIDEO_USD_PER_MIN = float(os.environ.get("JARVIS_VOICE_VIDEO_USD_PER_MIN", "0.07"))
MAX_SESSION_S = 4 * 3600
_SID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
_TALK = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_lock = threading.Lock()


def device_of(user_agent: str) -> str:
    ua = user_agent or ""
    if "iPhone" in ua or "Android" in ua:
        return "phone"
    if "iPad" in ua:
        return "tablet"
    if "Macintosh" in ua:
        return "mac"
    return "other"


def record(session_id: str, seconds, *, device: str = "other", source: str = "page", now: float | None = None,
           talk=None, video_seconds=None) -> dict:
    """Сколько секунд идёт разговор `session_id` (повторные сообщения — нормально, берётся максимум).

    talk — метка, с которой Orange Audio открыл страницу (`/voice?talk=…`): по ней Mac находит в журнале свой
    разговор и не путает его с разговором на другом Mac (HQ#828). Чужое значение не пишется."""
    if not isinstance(session_id, str) or not _SID.match(session_id):
        raise ValueError("invalid_session")
    try:
        sec = float(seconds)
    except (TypeError, ValueError):
        raise ValueError("invalid_seconds") from None
    if not 0 <= sec <= MAX_SESSION_S:
        raise ValueError("invalid_seconds")
    vsec = 0.0
    if video_seconds is not None:
        try:
            vsec = float(video_seconds)
        except (TypeError, ValueError):
            raise ValueError("invalid_video_seconds") from None
        if not 0 <= vsec <= MAX_SESSION_S:
            raise ValueError("invalid_video_seconds")
        vsec = min(vsec, sec)
    row = {"sid": session_id, "ts": round(now if now is not None else time.time(), 3), "seconds": round(sec, 1),
           "device": device if device in {"phone", "tablet", "mac", "other"} else "other",
           "source": source if source in {"page", "wake", "dock"} else "page"}
    if vsec > 0:
        row["video_seconds"] = round(vsec, 1)
    if isinstance(talk, str) and _TALK.fullmatch(talk):
        row["talk"] = talk
    with _lock:
        USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with USAGE_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True}


def _sessions() -> dict:
    out: dict[str, dict] = {}
    try:
        lines = USAGE_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
            sid, ts, sec = r["sid"], float(r["ts"]), float(r["seconds"])
            vsec = max(0.0, float(r.get("video_seconds") or 0.0))
        except (ValueError, KeyError, TypeError):
            continue
        s = out.setdefault(sid, {"end": ts, "seconds": 0.0, "video_seconds": 0.0,
                                 "device": r.get("device", "other"),
                                 "source": r.get("source", "page")})
        s["seconds"] = max(s["seconds"], min(sec, MAX_SESSION_S))
        s["video_seconds"] = min(s["seconds"], max(s["video_seconds"], vsec))
        s["end"] = max(s["end"], ts)
        if r.get("source") == "wake":
            s["source"] = "wake"
    return out


def _session_usd(session: dict) -> float:
    total = session["seconds"]
    video = min(total, session.get("video_seconds", 0.0))
    audio_only = max(0.0, total - video)
    return (audio_only / 60) * VOICE_USD_PER_MIN + (video / 60) * VIDEO_USD_PER_MIN


def _bucket(sessions, since: float) -> dict:
    picked = [s for s in sessions.values() if s["end"] >= since]
    minutes = sum(s["seconds"] for s in picked) / 60
    usd = sum(_session_usd(s) for s in picked)
    return {"talks": len(picked), "minutes": round(minutes, 1), "usd": round(usd, 2)}


def _day_start(now: float) -> float:
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def voice_summary(now: float | None = None) -> dict:
    now = now if now is not None else time.time()
    sessions = _sessions()
    today = _day_start(now)
    days = []
    for back in range(6, -1, -1):
        start = _day_start(today - back * 86400 + 3600)
        end = start + 86400
        sec = sum(s["seconds"] for s in sessions.values() if start <= s["end"] < end)
        days.append({"day": time.strftime("%d.%m", time.localtime(start)), "minutes": round(sec / 60, 1),
                     "usd": round(sum(_session_usd(s) for s in sessions.values() if start <= s["end"] < end), 2)})
    lt = time.localtime(now)
    month_start = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    return {"price_per_min": VOICE_USD_PER_MIN, "video_price_per_min": VIDEO_USD_PER_MIN,
            "today": _bucket(sessions, today), "week": _bucket(sessions, today - 6 * 86400),
            "month": _bucket(sessions, month_start), "days": days}


def summary(brain_loader=None, now: float | None = None) -> dict:
    """Всё для экрана «💸 Расходы»: голос (наш учёт) + мозг Jarvis (его аналитика, если доступна)."""
    out = {"voice": voice_summary(now), "brain": None, "brain_error": None,
           "note": "Оценка по прайсу OpenAI; точная сумма — в кабинете OpenAI."}
    if brain_loader is not None:
        try:
            out["brain"] = brain_loader()
        except Exception as exc:  # аналитика Jarvis — дополнительная, её сбой не ломает экран
            out["brain_error"] = type(exc).__name__
    voice_m = out["voice"]["month"]["usd"]
    brain_m = ((out["brain"] or {}).get("month") or {}).get("usd")
    # Unknown brain spend is not $0: without it there is no month total, only the voice part.
    out["month_total_usd"] = round(voice_m + brain_m, 2) if brain_m is not None else None
    return out
