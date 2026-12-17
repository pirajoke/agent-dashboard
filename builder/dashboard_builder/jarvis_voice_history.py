"""🗂 История голосовых разговоров с Jarvis и их копия в corp-crm (Макс 2026-12-13: «где сохраняется разговор наш?»,
«хочу видеть список наших разговоров в менюшке», «разговоры закидывай в corp crm»).

До этого текст разговора жил только в открытой вкладке: закрыл панель — пропал. Теперь страница /voice
присылает сюда реплики (раз в несколько секунд и в конце), а этот модуль:
- хранит разговор в `~/.agent-bridge/jarvis-voice/conversations/<id>.json` (папка 0700, файлы 0600, только Mac mini);
- отдаёт список и один разговор владельцу (меню «История» в панели Jarvis);
- когда разговор закончен, пишет запись в corp-crm: `~/HQ/corp-crm/raw/jarvis-voice/<дата>--<ЧЧММ>--jarvis-voice.md`,
  тем же видом, что записи звонков (`raw/calls`), чтобы разбор CRM видел её рядом с Orange Audio и Granola.
  Файл одного разговора перезаписывается только им самим (тот же id); чужие файлы не трогаются.

В GitHub, Obsidian и другие сервисы ничего не уходит: corp-crm — локальная папка Mac mini.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

ROOT = Path(os.environ.get("JARVIS_VOICE_HISTORY_DIR", Path.home() / ".agent-bridge/jarvis-voice/conversations"))
CRM_DIR = Path(os.environ.get("JARVIS_VOICE_CRM_DIR", Path.home() / "HQ/corp-crm/raw/jarvis-voice"))
MAX_TURNS = 3000          # stored per talk (≈ several hours of speech)
MAX_BATCH = 400           # turns per request: the page sends only what is new
MAX_TEXT = 4000
MAX_BODY = MAX_BATCH * (MAX_TEXT * 2 + 200)
STALE_S = 600             # a talk silent this long is over (tab closed mid-talk): it goes to the CRM too
LIST_LIMIT = 60
RECENT_S = 1800           # «Hey Jarvis» продолжает последний чат, если в нём говорили не раньше чем 30 мин назад
LINE_MAX = 700            # одна реплика в контексте Jarvis (длинные ответы обрезаются, чтобы влезло больше реплик)
CTX_WHO = {"you": "User", "voice": "Voice assistant", "jarvis": "Jarvis"}
WHO = {"you": "Макс", "voice": "Jarvis (голос)", "jarvis": "Jarvis"}
_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
_lock = threading.Lock()
# Кого позвать, когда разговор впервые стал законченным (резюме на экран и в Telegram, HQ#811). Сервер ставит сюда
# jarvis_voice_summary; вызывается вне блокировки, ошибки хука историю не ломают.
ENDED_HOOK = None


def _ended(conv_id: str) -> None:
    hook = ENDED_HOOK
    if hook is None:
        return
    try:
        hook(conv_id)
    except Exception:  # noqa: BLE001 - резюме не должно мешать сохранению разговора
        pass


def _clean(text) -> str:
    return " ".join(str(text or "").split())[:MAX_TEXT]


def _turns(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError("invalid_turns")
    out = []
    for item in raw[:MAX_BATCH]:
        if not isinstance(item, dict) or item.get("who") not in WHO:
            continue
        text = _clean(item.get("text"))
        if not text:
            continue
        try:
            at = float(item.get("at") or 0)
        except (TypeError, ValueError):
            at = 0.0
        out.append({"who": item["who"], "text": text, "at": round(at, 3)})
    return out


def _title(turns: list[dict]) -> str:
    first = next((t["text"] for t in turns if t["who"] == "you"), "") or (turns[0]["text"] if turns else "")
    first = first.strip(" .,!?")
    return (first[:70] + "…") if len(first) > 70 else (first or "Разговор с Jarvis")


def _path(conv_id: str) -> Path:
    if not isinstance(conv_id, str) or not _ID.match(conv_id):
        raise ValueError("invalid_id")
    return ROOT / f"{conv_id}.json"


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def save(conv_id: str, turns, *, start: int = 0, ended: bool = False, device: str = "other",
         now: float | None = None, _answer: bool = False) -> dict:
    """Дописать реплики разговора (страница шлёт только новое, `start` — сколько она уже отправила).

    start больше, чем знает сервер, — 409, страница пришлёт всё заново. Меньше — реплики только дописываются, уже
    сохранённые не заменяются и не обрезаются: один чат могут продолжать две вкладки или два Mac (HQ#839), и старая
    вкладка не должна стереть новое. Удалённый чат не создаётся заново (410). Законченный разговор (ended) с
    репликами Макса пишется в corp-crm.
    """
    path = _path(conv_id)
    clean = _turns(turns)
    try:
        start = int(start or 0)
    except (TypeError, ValueError):
        raise ValueError("invalid_start") from None
    now = now if now is not None else time.time()
    with _lock:
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            old = {}
        except ValueError as exc:
            raise OSError("history_unreadable") from exc
        if not isinstance(old, dict) or not isinstance(old.get("turns", []), list):
            raise OSError("history_unreadable")
        if not old and _deleted(conv_id):
            return {"ok": False, "error": "deleted", "have": 0}
        have = old.get("turns") or []
        if start < 0 or start > len(have):
            return {"ok": False, "error": "resend_all", "have": len(have)}
        was_ended = bool(old.get("ended"))
        known = {(t.get("who"), t.get("text"), t.get("at")) for t in have}
        merged = have + [t for t in clean if (t["who"], t["text"], t["at"]) not in known]
        if _answer and len(merged) > MAX_TURNS:
            raise ValueError("history_full")
        truncated = len(merged) > MAX_TURNS
        merged = merged[:MAX_TURNS]
        if not merged and not old:
            return {"ok": True, "saved": False, "have": 0}
        # Чат продолжили после конца разговора (HQ#839): он снова открыт. Старое резюме убираем, чтобы следующий конец
        # собрал новое по всему чату; отметка `telegram` остаётся — в Telegram второй раз не шлём.
        reopened = was_ended and not _answer and len(merged) > len(have)
        if reopened:
            was_ended = False
        started = old.get("started") or (merged[0]["at"] / 1000 if merged and merged[0]["at"] else now)
        data = {"id": conv_id, "started": round(float(started), 3), "updated": round(now, 3),
                "ended": bool(ended or (old.get("ended") and not reopened)),
                "device": device or old.get("device") or "other",
                "title": _title(merged), "turns": merged, "crm": old.get("crm")}
        # Completed summaries describe the call at hang-up. Preserve them and
        # their delivery flags. A worker still composing a summary will restart
        # on changed content when it finds the empty summary.
        rethink = (_answer and len(merged) > len(have)
                   and (old.get("summary") or {}).get("state") == "thinking")
        for key in ("summary", "telegram"):  # их пишет jarvis_voice_summary, сохранение реплик их не стирает
            if old.get(key) is not None and not ((reopened or rethink) and key == "summary"):
                data[key] = old[key]
        if data["ended"]:
            data["crm"] = _write_crm(data) or data.get("crm")
        _write_private(path, json.dumps(data, ensure_ascii=False, indent=1))
    if data["ended"] and not was_ended:
        _ended(conv_id)
    result = {"ok": True, "saved": True, "have": len(merged), "crm": data.get("crm"), "truncated": truncated}
    # A worker may have appended a reply between the client's last read and
    # this write. Acknowledge actual indices, including retried questions.
    if clean and not truncated:
        positions = {(t["who"], t["text"], t["at"]): i for i, t in enumerate(merged)}
        result["positions"] = [positions[t["who"], t["text"], t["at"]] for t in clean]
    return result


def save_answer(conv_id: str, text: str, stamp=None) -> list[dict]:
    """Append even after pagehide, without reopening the chat or firing another end notification."""
    stamp = stamp if stamp is not None else time.time_ns() // 1_000_000
    text = " ".join(text.split())
    parts = [{"who": "jarvis", "text": text[i:i + MAX_TEXT].strip(), "at": stamp + i // MAX_TEXT}
             for i in range(0, len(text), MAX_TEXT)]
    if len(parts) > MAX_BATCH:
        raise ValueError("history_full")
    result = save(conv_id, parts, device="", _answer=True)
    return [dict(t, position=i) for t, i in zip(parts, result.get("positions", []))]


def _write_crm(data: dict) -> str | None:
    """Запись разговора в corp-crm/raw/jarvis-voice. None, если corp-crm на этом Mac нет."""
    crm_root = CRM_DIR.parent.parent
    if not crm_root.is_dir() or not any(t["who"] == "you" for t in data["turns"]):
        return None
    lt = time.localtime(data["started"])
    name = time.strftime("%Y-%m-%d--%H%M", lt) + f"--jarvis-voice-{data['id'][-6:]}.md"
    minutes = max(1, round((data["updated"] - data["started"]) / 60))
    head = ["---", "source: jarvis-voice", "app: Command Center · Jarvis голосом",
            f"recorded_at: {time.strftime('%Y-%m-%dT%H:%M:%S%z', lt)}", f"duration_min: {minutes}",
            f"conversation_id: {data['id']}", f"device: {data.get('device') or 'other'}",
            "participants: [Макс, Jarvis]", "---", "",
            f"# Jarvis голосом · {time.strftime('%d.%m.%Y %H:%M', lt)}", "",
            f"Тема (первая фраза Макса): {data['title']}", "", "## Расшифровка", ""]
    lines = []
    for turn in data["turns"]:
        stamp = time.strftime("%H:%M", time.localtime(turn["at"] / 1000)) if turn.get("at") else ""
        lines.append(f"**{WHO[turn['who']]}**{(' ' + stamp) if stamp else ''}: {turn['text']}")
        lines.append("")
    target = CRM_DIR / name
    try:
        CRM_DIR.mkdir(parents=True, exist_ok=True)
        _write_private(target, "\n".join(head + lines).rstrip() + "\n")
    except OSError:
        return None
    return f"corp-crm/raw/jarvis-voice/{name}"


def _deleted(conv_id: str) -> bool:
    return any((ROOT / "deleted").glob(f"{conv_id}-*.json"))


def _close_stale(now: float) -> None:
    """Разговор, оборванный закрытием вкладки, считается законченным через STALE_S и тоже уходит в CRM."""
    closed = []
    for path in ROOT.glob("*.json"):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if d.get("ended") or now - float(d.get("updated") or 0) < STALE_S:
            continue
        with _lock:
            try:  # перечитать под блокировкой: чат могли дописать или удалить
                d = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if d.get("ended") or now - float(d.get("updated") or 0) < STALE_S:
                continue
            d["ended"] = True
            d["crm"] = _write_crm(d) or d.get("crm")
            _write_private(path, json.dumps(d, ensure_ascii=False, indent=1))
        closed.append(d.get("id"))
    for conv_id in closed:
        if conv_id:
            _ended(conv_id)


def listing(limit: int = LIST_LIMIT, now: float | None = None) -> dict:
    try:
        _close_stale(now if now is not None else time.time())
    except OSError:
        pass
    items = []
    try:
        files = sorted(ROOT.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    except OSError:
        files = []
    for path in files:
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        turns = d.get("turns") or []
        last = next((t["text"] for t in reversed(turns) if t.get("who") != "you"), "")
        summary = d.get("summary") or {}
        topic = summary.get("topic") if summary.get("state") == "ready" else None
        # Название чата: тема из резюме модели, пока его нет — первая фраза Макса.
        items.append({"id": d.get("id"), "title": _clean(topic)[:80] or d.get("title") or "Разговор с Jarvis",
                      "started": d.get("started"), "updated": d.get("updated"), "ended": bool(d.get("ended")),
                      "turns": len(turns), "preview": last[:140], "in_crm": bool(d.get("crm"))})
    return {"items": items, "crm_dir": "corp-crm/raw/jarvis-voice", "now": round(time.time(), 3),
            "recent_s": RECENT_S}


def update(conv_id: str, fields: dict, only_if=None) -> dict | None:
    """Дописать поля (резюме, отметку об отправке) в сохранённый разговор. None — разговора нет или only_if(data)
    под блокировкой сказал «нет» (резюме собрано по старому содержимому, а чат уже продолжили)."""
    path = _path(conv_id)
    with _lock:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if only_if is not None and not only_if(data):
            return None
        data.update(fields)
        _write_private(path, json.dumps(data, ensure_ascii=False, indent=1))
    return data


def get(conv_id: str) -> dict | None:
    try:
        return json.loads(_path(conv_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def valid_id(conv_id) -> bool:
    return isinstance(conv_id, str) and bool(_ID.match(conv_id))


def context_for(conv_id, live: str, budget: int, ask: str = "") -> str:
    """Контекст хода Jarvis в чате (HQ#839): сохранённые реплики этого чата + свежая расшифровка со страницы.

    Так продолжение старого чата (после закрытия вкладки, с другого Mac) помнит, о чём говорили. Свежая расшифровка
    важнее и идёт последней; реплики, которые в ней уже есть, второй раз не попадают. Всё вместе — не больше budget.
    """
    live = str(live or "")
    conv = get(conv_id) if valid_id(conv_id) else None
    turns = (conv or {}).get("turns") or []
    if turns and ask and turns[-1].get("who") == "you" and _clean(turns[-1].get("text")) == _clean(ask):
        turns = turns[:-1]  # сам вопрос придёт текстом хода, второй раз в контекст не кладём
    if not turns:
        return live[-budget:]
    recent = live[-budget:]
    live = recent[-(budget * 3 // 5):]  # минимум 40% места — истории чата
    head = "Earlier in this chat:"
    room = budget - len(live) - len(head) - 2
    picked: list[str] = []
    for turn in reversed(turns):
        text = turn.get("text") or ""
        if not text or (live and text[:200] in live):
            continue
        if len(text) > LINE_MAX:
            text = text[:LINE_MAX - 1] + "…"
        line = f"{CTX_WHO.get(turn.get('who'), 'User')}: {text}"
        if len(line) + 1 > room:
            break
        picked.append(line)
        room -= len(line) + 1
    if not picked:
        return recent
    return (head + "\n" + "\n".join(reversed(picked)) + ("\n\n" + live if live else ""))[-budget:]


def delete(conv_id: str) -> bool:
    """Убрать чат из списка: файл уходит в `deleted/` рядом (не стирается, вернуть — перенести обратно).

    Запись в corp-crm остаётся: это отдельная копия для CRM.
    """
    path = _path(conv_id)
    with _lock:
        if not path.exists():
            return False
        bin_dir = ROOT / "deleted"
        bin_dir.mkdir(mode=0o700, exist_ok=True)
        os.replace(path, bin_dir / f"{conv_id}-{int(time.time())}.json")
    return True
