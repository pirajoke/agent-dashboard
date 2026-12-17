"""📝 Резюме голосового разговора с Jarvis — на экран и в Telegram (Макс 2026-12-17, HQ#811).

Макс: после конца сессии (фразой «Джарвис, выключись», кнопкой или закрытием окна) показывать резюме как в Granola —
о чём говорили, что сделано (задачи агентам с номерами, настройки, отправленное), что ждёт Макса; то же резюме
присылать в Telegram (структура и смайлики, минимум технических деталей) с MD-файлом полной расшифровки
(«<дата> <время> — Jarvis голос.md»); короткие сессии без содержания не слать.

Как работает:
- история (jarvis_voice_history) зовёт `Summaries.start(id)`, когда разговор впервые стал законченным;
- через несколько секунд (догоняют последние реплики) резюме пишет Claude Code CLI на Mac mini, без инструментов —
  тот же вызов, что «Спросить по звонку». Не ответил — простое резюме по правилам (номера задач из ответов Jarvis);
- резюме ложится в файл разговора (`summary`), страница /voice забирает его по `/api/jarvis-voice/summary`;
- в Telegram уходит один раз на разговор (`telegram` в файле разговора) через существующую точку отправки Jarvis
  `~/hermes-jarvis/inbox/route.py` (текст — `route.send`, файл — `route.api("sendDocument")`). Токен читает route.py,
  сюда он не попадает. Выключить отправку: JARVIS_VOICE_SUMMARY_TELEGRAM=0.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from dashboard_builder import jarvis_voice_history as H

MODEL = "claude-sonnet-5-5"
SETTLE_S = 5              # ждём последние реплики (ответ Jarvis мог прийти после «выключись»)
STALE_THINKING_S = 600    # «думаю» дольше — сервер перезапускался, можно собрать заново
MIN_MAX_WORDS = 8         # меньше слов Макса (без фразы выключения) — разговора не было, в Telegram не шлём
LIST_MAX = 6
ITEM_MAX = 220
TRANSCRIPT_MAX = 60_000
ROUTE_DIR = Path(os.environ.get("JARVIS_VOICE_ROUTE_DIR", Path.home() / "hermes-jarvis/inbox"))

SYSTEM = """Ты пишешь короткое резюме голосового разговора Макса с его ассистентом Jarvis, как заметки Granola.
Пиши по-русски, просто, без технических деталей (без путей, команд, названий файлов и служб).
Верни только JSON без пояснений:
{"topic": "тема в 3–8 словах",
 "talked": ["о чём говорили, 1–5 пунктов"],
 "done": ["что Jarvis реально сделал: задачи агентам с номерами (#123), изменённые настройки, отправленные сообщения; 0–6 пунктов"],
 "waiting": ["что ждёт решения или действия Макса; 0–4 пункта"]}
В «done» — только то, что Jarvis подтвердил в разговоре, не обещания. Номера задач пиши как в разговоре (#811).
Нечего сказать — пустой список. Каждый пункт — одна короткая фраза."""

_ISSUE = re.compile(r"(?<![\w/])#\d{2,6}\b")
_DONE_HINT = re.compile(r"(?i)\b(поставил|завёл|завел|создал|отправил|записал|сохранил|настроил|включил|выключил|"
                        r"поменял|изменил|добавил|напомню|передал|готово)\b")
_WAIT_HINT = re.compile(r"(?i)(ждёт тебя|ждет тебя|нужно твоё|нужно твое|нужен твой|подтверди|твоё решение|твое решение|"
                        r"реши|выбери|needs-max)")
_STOP = re.compile(r"(?i)(выключ|отключ|заверш|законч|стоп|хватит|отбой|пока|спасибо за работу|конец связи|до свидания|"
                   r"на сегодня|это вс|bye|thank|stop|that'?s all)")
_INNER = re.compile(r"(~/|/Users/|\b[\w-]+\.(?:py|sh|json|jsonl|plist)\b)")


def _words(text: str) -> int:
    return len(re.findall(r"\w+", text or ""))


def _short(text: str, limit: int = ITEM_MAX) -> str:
    text = " ".join(str(text or "").split()).strip(" -•*")
    text = _INNER.sub("…", text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def has_substance(turns: list[dict]) -> bool:
    """Был ли разговор: слова Макса (без последней фразы выключения) и хоть один ответ."""
    mine = [t for t in turns if t.get("who") == "you"]
    if mine and _words(mine[-1].get("text")) <= 7 and _STOP.search(mine[-1].get("text") or ""):
        mine = mine[:-1]  # «Джарвис, выключись» содержанием не считается, короткая просьба — считается
    answered = any(t.get("who") in ("voice", "jarvis") for t in turns)
    return answered and sum(_words(t.get("text")) for t in mine) >= MIN_MAX_WORDS


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def fallback(conv: dict) -> dict:
    """Резюме без модели: первые фразы Макса, сделанное с номерами задач из ответов Jarvis, просьбы к Максу."""
    turns = conv.get("turns") or []
    talked, done, waiting = [], [], []
    for t in turns:
        if t.get("who") == "you" and _words(t.get("text")) > 3 and len(talked) < 4:
            talked.append(_short(t["text"], 140))
        if t.get("who") in ("jarvis", "voice"):
            for s in _sentences(t.get("text")):
                # Сначала «ждёт Макса»: «нужно твоё решение по #811» — не сделанное. Номер задачи сам по себе
                # не доказывает, что дело сделано: нужен глагол «поставил / отправил / настроил…».
                if _WAIT_HINT.search(s):
                    if len(waiting) < 4 and _short(s) not in waiting:
                        waiting.append(_short(s))
                elif _DONE_HINT.search(s) and len(done) < LIST_MAX and _short(s) not in done:
                    done.append(_short(s))
    return {"topic": _short(conv.get("title") or "Разговор с Jarvis", 80), "talked": talked, "done": done,
            "waiting": waiting, "by": "rules"}


def transcript_text(conv: dict, limit: int = TRANSCRIPT_MAX) -> str:
    lines = [f"{H.WHO.get(t.get('who'), '?')}: {t.get('text', '')}" for t in conv.get("turns") or []]
    text = "\n".join(lines)
    return text if len(text) <= limit else "…\n" + text[-limit:]


def parse_answer(text: str) -> dict | None:
    """JSON от модели → проверенное резюме. Мусор — None (тогда резюме по правилам)."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return None
    try:
        raw = json.loads(match.group(0))
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None

    def items(key, top):
        value = raw.get(key)
        if not isinstance(value, list):
            return []
        return [_short(v) for v in value if isinstance(v, str) and v.strip()][:top]

    topic = _short(raw.get("topic") if isinstance(raw.get("topic"), str) else "", 80)
    out = {"topic": topic, "talked": items("talked", 5), "done": items("done", LIST_MAX),
           "waiting": items("waiting", 4), "by": "model"}
    return out if (topic or out["talked"]) else None


def _when(conv: dict) -> time.struct_time:
    return time.localtime(float(conv.get("started") or time.time()))


def _minutes(conv: dict) -> int:
    try:
        return max(1, round((float(conv.get("updated")) - float(conv.get("started"))) / 60))
    except (TypeError, ValueError):
        return 1


def file_name(conv: dict) -> str:
    return time.strftime("%Y-%m-%d %H-%M", _when(conv)) + " — Jarvis голос.md"


def _block(title: str, items: list[str], empty: str | None = None) -> list[str]:
    if not items and empty is None:
        return []
    return ["", title] + ([f"• {i}" for i in items] if items else [empty])


def telegram_text(conv: dict, summary: dict) -> str:
    head = f"🎙 Jarvis голосом · {time.strftime('%d.%m, %H:%M', _when(conv))} · {_minutes(conv)} мин"
    topic = (summary.get("topic") or conv.get("title") or "Разговор").replace("*", "")
    lines = [head, f"**{topic}**"]
    lines += _block("🗣 **О чём говорили**", summary.get("talked") or [])
    lines += _block("✅ **Что сделано**", summary.get("done") or [], "• ничего не менял, только разговор")
    lines += _block("⏳ **Ждёт тебя**", summary.get("waiting") or [], "• ничего, всё закрыто")
    lines += ["", "📎 Полная расшифровка — в файле ниже"]
    return "\n".join(lines)


def markdown(conv: dict, summary: dict | None) -> str:
    when = _when(conv)
    out = [f"# Jarvis голосом · {time.strftime('%d.%m.%Y %H:%M', when)}", "",
           f"Длительность: {_minutes(conv)} мин · реплик: {len(conv.get('turns') or [])}", ""]
    if summary:
        out += [f"## {summary.get('topic') or conv.get('title') or 'Разговор'}"]
        for title, key in (("🗣 О чём говорили", "talked"), ("✅ Что сделано", "done"), ("⏳ Ждёт тебя", "waiting")):
            out += ["", f"### {title}"] + ([f"- {i}" for i in summary.get(key) or []] or ["- —"])
        out += [""]
    out += ["## Расшифровка", ""]
    for t in conv.get("turns") or []:
        stamp = time.strftime("%H:%M:%S", time.localtime(t["at"] / 1000)) if t.get("at") else ""
        out += [f"**{H.WHO.get(t.get('who'), '?')}**{(' ' + stamp) if stamp else ''}: {t.get('text', '')}", ""]
    return "\n".join(out).rstrip() + "\n"


_SEND_SCRIPT = r"""
import json, sys
job = json.load(sys.stdin)
sys.path.insert(0, job["route_dir"])
import route
ok = route.send(job["text"])
to = route.target(None).split(":")
payload = {"chat_id": to[1], "caption": "📎 Расшифровка разговора с Jarvis"}
if len(to) > 2:
    payload["message_thread_id"] = to[2]
doc = route.api("sendDocument", payload, files={"document": (job["name"], job["md"].encode("utf-8"), "text/markdown")},
                source="jarvis_voice_summary")
print(json.dumps({"text": bool(ok), "file": bool(isinstance(doc, dict) and doc.get("ok"))}))
"""


def route_sender(text: str, name: str, md: str) -> dict:
    """Отправка через ~/hermes-jarvis/inbox/route.py отдельным процессом: токен читает он, не Command Center."""
    if "unittest" in sys.modules:  # тесты в Telegram не ходят, даже если забыли подменить sender
        return {"text": False, "file": False, "error": "test_run"}
    if not (ROUTE_DIR / "route.py").is_file():
        return {"text": False, "file": False, "error": "no_route"}
    job = json.dumps({"route_dir": str(ROUTE_DIR), "text": text, "name": name, "md": md}, ensure_ascii=False)
    try:
        p = subprocess.run([sys.executable, "-I", "-c", _SEND_SCRIPT], input=job, text=True, capture_output=True,
                           timeout=120, cwd=str(ROUTE_DIR))
        return json.loads((p.stdout or "").strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {"text": False, "file": False, "error": "send_failed"}


class Summaries:
    """`runner(system, prompt, model) -> str` — модель; `sender(text, name, md) -> dict` — Telegram."""

    def __init__(self, runner: Callable[[str, str, str], str] | None, sender: Callable[[str, str, str], dict] | None = None,
                 *, settle_s: float = SETTLE_S, spawn: Callable[[Callable[[], None]], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self._runner = runner
        self._sender = sender if sender is not None else route_sender
        self._settle = settle_s
        self._spawn = spawn or (lambda work: threading.Thread(target=work, daemon=True).start())
        self._clock = clock
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def telegram_on(self) -> bool:
        return os.environ.get("JARVIS_VOICE_SUMMARY_TELEGRAM", "1") != "0"

    def start(self, conv_id: str, *, orphaned: bool = False) -> bool:
        """orphaned=True — «думаю» остался от прошлого запуска сервера (поток умер вместе с ним), собрать заново."""
        conv = H.get(conv_id)
        if not conv or not conv.get("ended"):
            return False
        old = conv.get("summary") or {}
        if old.get("state") in ("ready", "skipped"):
            return False
        if (old.get("state") == "thinking" and not orphaned
                and self._clock() - float(old.get("at") or 0) < STALE_THINKING_S):
            return False
        with self._lock:
            if conv_id in self._busy:
                return False
            self._busy.add(conv_id)
        H.update(conv_id, {"summary": {"state": "thinking", "at": round(self._clock(), 3)}})

        def work():
            try:
                self.run(conv_id)
            finally:
                with self._lock:
                    self._busy.discard(conv_id)
            # Чат продолжили и снова закончили, пока резюме собиралось (HQ#839): собрать заново по всему чату.
            again = H.get(conv_id) or {}
            if again.get("ended") and not again.get("summary"):
                self.start(conv_id)
        self._spawn(work)
        return True

    def run(self, conv_id: str) -> dict:
        if self._settle:
            time.sleep(self._settle)
        conv = H.get(conv_id) or {}
        turns = conv.get("turns") or []

        def same(data):  # чат не продолжили, пока думали: резюме по этому содержимому ещё верно
            return bool(data.get("ended")) and len(data.get("turns") or []) == len(turns)
        if not has_substance(turns):
            summary = {"state": "skipped", "at": round(self._clock(), 3)}
            H.update(conv_id, {"summary": summary}, only_if=same)
            return summary
        summary = None
        if self._runner is not None:
            try:
                summary = parse_answer(self._runner(SYSTEM, "Разговор:\n" + transcript_text(conv), MODEL))
            except Exception:  # noqa: BLE001 - нет модели или лимит: резюме по правилам
                summary = None
        summary = dict(summary or fallback(conv), state="ready", at=round(self._clock(), 3))
        if H.update(conv_id, {"summary": summary}, only_if=same) is None:
            return summary
        if self.telegram_on() and not conv.get("telegram"):
            sent = self._sender(telegram_text(conv, summary), file_name(conv), markdown(conv, summary)) or {}
            H.update(conv_id, {"telegram": {"at": round(self._clock(), 3), "text": bool(sent.get("text")),
                                            "file": bool(sent.get("file"))}})
        return summary

    def recover(self, max_age_s: float = 86400) -> list[str]:
        """При старте сервера: законченные за сутки разговоры, чьё резюме прервал рестарт (автодеплой), собрать заново."""
        now, out = self._clock(), []
        try:
            paths = list(H.ROOT.glob("*.json"))
        except OSError:
            return out
        for path in paths:
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (d.get("ended") and (d.get("summary") or {}).get("state") == "thinking"
                    and now - float(d.get("updated") or 0) < max_age_s and self.start(str(d.get("id")), orphaned=True)):
                out.append(str(d.get("id")))
        return out

    def view(self, conv_id: str) -> dict | None:
        conv = H.get(conv_id)
        if conv is None:
            return None
        old = conv.get("summary") or {}
        if (conv.get("ended") and old.get("state") == "thinking"
                and self._clock() - float(old.get("at") or 0) >= STALE_THINKING_S and self.start(conv_id)):
            conv = H.get(conv_id) or conv
        summary = conv.get("summary") or {"state": "waiting" if not conv.get("ended") else "thinking"}
        tg = conv.get("telegram") or {}
        return {"id": conv_id, "title": conv.get("title"), "started": conv.get("started"),
                "minutes": _minutes(conv), "summary": summary, "telegram": bool(tg.get("text") or tg.get("file"))}
