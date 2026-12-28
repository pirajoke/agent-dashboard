#!/usr/bin/env python3
"""Monday digest of last week's work, sent to Mark in Telegram (Mark 2026-10-22).

Runs on the Mac mini (launchd ``com.pirajoke.weekly-digest``, Mondays at 09:00). It reads the same
data as MAIN MANAGER (``work_projection`` over the Daily Work files: Claude Code and Codex sessions,
merged PRs, Claude's day summaries) and the «Ждёт тебя» list, and writes a short Russian text:
hours this week and the week before, the Claude Code / Codex split, PRs merged, what moved in the
main projects, and what waits on Mark.

The text is always saved to ``~/.agent-bridge/weekly-digest/<week>.md``. It is sent only when
``~/.agent-bridge/telegram_digest.json`` holds ``{"bot_token": "...", "chat_id": "..."}`` (mode 600,
written by Mark); without it the run records ``telegram_not_configured`` and sends nothing.
A week is sent once; ``--force`` sends it again.

Mark 2026-11-07 («Итоги недели»): projects drop weekly notes into an inbox (see
``dashboard_builder/weekly_reports.py``); they show up «По направлениям» with «Сделано», «Ждёт тебя» and
«Дальше». Each week is also saved as ``<monday>.json`` for the «Итоги недели» page. ``--now`` builds the
week so far (the page button and Jarvis use it) without marking the week as sent.

Mark 2026-12-07 («как это изменить?»): the message follows his format — bold title with an emoji, one line of
gist, «what really moved» as a quote with an emoji per project (Claude's line about the week or the merged PRs,
readable names instead of folder names), the rest named in one «Ещё работали» line, hours at the bottom. Temp
folders, probes and screenshot sorters are left out. Telegram gets HTML; the saved file, the page and Jarvis
``--text`` get the same layout as plain text.

Max 2026-12-08 («слито 19 PR ни о чём не говорит, не говори техническим языком», «про часы убери»): no hours,
no PR counts, no Claude Code / Codex split. Each project says what it got, in Claude's plain day lines for the
reported week (up to two); a project without such a line is only named in «Ещё работали».
"""
from __future__ import annotations

import argparse
import html
import http.client
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dashboard_builder.daily_work import load_summaries, product_for, work_projection  # noqa: E402
from dashboard_builder.weekly_reports import collect_notes, direction_lines, group_by_direction, report_week  # noqa: E402

HOME = Path.home()
DAILY_WORK_DIR = HOME / ".agent-bridge" / "daily-work"
OWNER_TODO_FILE = HOME / ".agent-bridge" / "owner-todo.json"
OUT_DIR = HOME / ".agent-bridge" / "weekly-digest"
CONFIG_FILE = HOME / ".agent-bridge" / "telegram_digest.json"
SITE = "https://command.meshly.fr/"
MAX_PROJECTS = 7
MAX_TODO = 5
PR_WEIGHT = 20  # minutes a merged PR counts for when ordering projects (cloud work leaves PRs without local hours)
SUMMARY_MAX = 140
STORY_VERSION = 2  # 2: plain words only (Max 2026-12-08); the page rebuilds older stories
QUIET_MINUTES = 60  # a project without a line and without PRs is named in «Ещё работали» only from an hour up
# Folders that are not projects: temp dirs, probes, screenshot sorters, sessions outside any project.
JUNK = re.compile(r"^(?:.|tmp.*|ss-?sorter.*|sstest|claude-probe.*|grilltest.*|без проекта|before|after|escaped|branch|cwd)$"
                  r"|\.[A-Za-z0-9_]{5,}$", re.IGNORECASE)
# Mark 2026-12-07: «Итоги недели» in his format, readable names instead of folder names, an emoji per project.
NAMES = {"obsidian-vault": "Заметки Obsidian", "hermes-nikita": "Бот Никиты", "genai-caller": "Звонилка",
         "corp-crm": "CRM", "corp-it": "IT", "corp-ai": "Агенты", "day-plan-live": "План дня",
         "chatgpt · docxx drive commun": "Документы на Drive",
         "offrys": "Offrys", "jobradar / financial os": "Offrys / Financial OS", "agent-dashboard": "Command Center", "hq": "HQ",
         "jarvis": "Jarvis", "ai-hub": "EmployUs", "grachev-ai-studio": "Grachev AI Studio",
         "scripts": "Скрипты Mac mini"}
EMOJI = [("command center", "🧭"), ("hq", "🏛"), ("jarvis", "🤖"), ("бот", "🤖"), ("агент", "🤖"),
         ("offrys", "💼"), ("job radar", "💼"), ("lexi", "📚"), ("obsidian", "📚"), ("gen.ai", "🌳"),
         ("myheritage", "🌳"), ("звонилка", "📞"), ("crm", "📇"), ("singularity", "📰"), ("news", "📰"),
         ("health", "🩺"), ("financial", "💰"), ("property", "🏠"), ("drive", "🗂"), ("it", "🖥"),
         ("план", "🗓"), ("design", "🎨")]
MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
TELEGRAM_LIMIT = 4000
TOKEN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")


def hours(minutes: int) -> str:
    minutes = max(0, int(minutes or 0))
    if minutes < 60:
        return f"{minutes} мин"
    value = minutes / 60
    text = f"{value:.0f}" if value >= 10 else f"{value:.1f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{text} ч"


def day_label(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]}"


def week_points(summaries: dict[str, dict[str, Any]], project_id: object, first: date, last: date) -> list[str]:
    """Claude's plain lines about one project for the reported week, newest day first, without repeats."""
    points: list[str] = []
    day = last
    while day >= first:
        bullets = ((summaries.get(day.isoformat()) or {}).get("projects") or {}).get(str(project_id or ""))
        for bullet in bullets if isinstance(bullets, list) else []:
            text = " ".join(str(bullet).split())
            if text and text not in points:
                points.append(text)
        day -= timedelta(days=1)
    return points


def digest_data(projection: dict[str, Any], todo: list[dict[str, Any]], today: date,
                blocks: list[dict[str, Any]] | None = None,
                summaries: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The week as data: the page shows it, ``render`` turns it into the Telegram text."""
    first, last = report_week(today), today - timedelta(days=1)
    week = (projection.get("traction") or {}).get("last_7") or {}
    before = (projection.get("traction") or {}).get("previous_7") or {}
    numbers = {"total_minutes": int(week.get("total_minutes") or 0),
               "claude_minutes": int(week.get("claude_minutes") or 0),
               "codex_minutes": int(week.get("codex_minutes") or 0),
               "prs_merged": int(week.get("prs_merged") or 0),
               "previous_minutes": int(before.get("total_minutes") or 0),
               # The hours always cover the last seven full days; mid-week that is more than this week.
               "last_7_days": first != today - timedelta(days=7)}
    moved = []
    for project in projection.get("projects") or []:
        claude = sum((project.get("daily_claude_minutes") or [])[-8:-1])
        codex = sum((project.get("daily_codex_minutes") or [])[-8:-1])
        merged = sum((project.get("daily_prs_merged") or [])[-8:-1])
        if not (claude or codex or merged):
            continue
        summary = project.get("last_summary") or {}
        bullet = (summary.get("bullets") or [None])[0]
        # Only a line written about the reported week, not today's summary.
        if not (bullet and (today - timedelta(days=7)).isoformat() <= str(summary.get("date") or "") <= last.isoformat()):
            bullet = None
        points = week_points(summaries or {}, project.get("id"), first, last)  # only the reported week
        moved.append({"main": bool(project.get("main")), "id": project.get("id"),
                      "name": project.get("name") or project.get("id"),
                      "minutes": claude + codex, "claude_minutes": claude, "codex_minutes": codex,
                      "prs_merged": merged, "summary": (points or [bullet])[0], "points": points[:3]})
    moved.sort(key=lambda item: (item["main"], item["minutes"]), reverse=True)
    waiting = [item["text"] for item in todo if not item.get("done")]
    return {"week": first.isoformat(), "from": first.isoformat(), "to": last.isoformat(),
            "title": f"Итоги недели · {day_label(first)} – {day_label(last)}",
            "numbers": numbers, "directions": blocks or [], "moved": moved, "waiting": waiting}


def display_name(raw: object) -> str:
    name = str(raw or "").strip()
    if name.lower().startswith("mh-"):
        return "MyHeritage"
    return NAMES.get(name.lower(), name)


def emoji(name: str) -> str:
    low = name.lower()
    for key, mark in EMOJI:
        if key == low or (len(key) > 2 and key in low):
            return mark
    return "🔹"


def short(text: str, limit: int = SUMMARY_MAX) -> str:
    text = " ".join(str(text or "").split()).rstrip(".")
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:—- ")
    return cut + "…"


def highlights(moved: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """What really moved: projects with Claude's plain line about the week, biggest first, one entry per name.
    Projects without such a line (only time or only PRs) are named once at the end; temp folders and probes
    are left out."""
    told: dict[str, dict[str, Any]] = {}
    quiet: dict[str, int] = {}
    for item in moved:
        if JUNK.search(str(item.get("name") or "").strip()):
            continue
        name = display_name(item.get("name"))
        if item.get("summary"):
            entry = told.setdefault(name, {"name": name, "summary": None, "points": [], "prs_merged": 0, "minutes": 0})
            entry["summary"] = entry["summary"] or item.get("summary")
            entry["points"] += [point for point in item.get("points") or [] if point not in entry["points"]]
            entry["prs_merged"] += int(item.get("prs_merged") or 0)
            entry["minutes"] += int(item.get("minutes") or 0)
        else:
            quiet[name] = quiet.get(name, 0) + int(item.get("minutes") or 0) + PR_WEIGHT * int(item.get("prs_merged") or 0)
    ranked = sorted(told.values(), key=lambda e: -(e["minutes"] + PR_WEIGHT * e["prs_merged"]))
    rest = [name for name, minutes in sorted(quiet.items(), key=lambda kv: -kv[1])
            if minutes >= QUIET_MINUTES and name not in told]
    rest = [entry["name"] for entry in ranked[MAX_PROJECTS:]] + rest
    return ranked[:MAX_PROJECTS], rest


def _point(name: str, text: str) -> str:
    text = " ".join(str(text).split())
    if text.lower().startswith(name.lower() + " "):  # «Бот Никиты: Бот Никиты снова…»
        text = text[len(name) + 1:]
    return short(text[:1].upper() + text[1:])


def item_text(entry: dict[str, Any]) -> str:
    """What the project got this week in plain words: up to two of Claude's day lines, no PR counts."""
    points = entry.get("points") or ([entry["summary"]] if entry.get("summary") else [])
    return ". ".join(_point(entry["name"], point) for point in points[:2])


def plural(count: int, one: str, few: str, many: str) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return one
    return few if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14 else many


def gist(top: list[dict[str, Any]], worked: bool) -> str:
    """The one line on top, in plain words: how many projects moved. No hours, no PRs (Max 2026-12-08)."""
    if not top:
        return "Работа шла, но описаний результатов за неделю нет." if worked else "За неделю работы в проектах не было."
    count = len(top)
    verb = "продвинулся" if plural(count, "1", "", "") else "продвинулись"
    return f"За неделю {verb} {count} {plural(count, 'проект', 'проекта', 'проектов')}, главное по каждому ниже."


def worked(data: dict[str, Any]) -> bool:
    """Any work at all in the source numbers, before the notable results are picked."""
    numbers = data.get("numbers") or {}
    return bool(numbers.get("total_minutes") or numbers.get("prs_merged")
                or any(item.get("minutes") or item.get("prs_merged") for item in data.get("moved") or []))


def blocks(data: dict[str, Any], rich: bool) -> list[str]:
    """The message as blocks separated by an empty line. ``rich`` is Telegram HTML (bold title, quote),
    otherwise plain text for the saved file, the page and Jarvis /recap."""
    e = (lambda value: html.escape(str(value), quote=False)) if rich else str
    b = (lambda value: f"<b>{value}</b>") if rich else (lambda value: value)
    out = [f"📊 {b(e(data['title']))}" if rich else data["title"]]
    top, rest = highlights(data["moved"])
    out.append(e(gist(top, worked(data))))
    if top:
        lines = [f"{emoji(entry['name'])} {e(entry['name'])}: {e(item_text(entry))}" for entry in top]
        out.append(f"<blockquote>{chr(10).join(lines)}</blockquote>" if rich else "\n".join(lines))
    if rest:
        out.append("➕ Ещё работали: " + e(", ".join(rest[:6]) + (f" и ещё {len(rest) - 6}" if len(rest) > 6 else "")))
    if data["directions"]:
        lines = direction_lines(data["directions"])[1:]
        out.append(b("🗂 По направлениям") + "\n" + "\n".join(e(line) for line in lines))
    waiting = data["waiting"]
    if waiting:
        lines = [b(f"👉 Ждёт тебя ({len(waiting)})")] + [f"{i}. {e(text)}" for i, text in enumerate(waiting[:MAX_TODO], 1)]
        if len(waiting) > MAX_TODO:
            lines.append(f"и ещё {len(waiting) - MAX_TODO}")
        out.append("\n".join(lines))
    out.append(f"🔗 Подробно: {SITE}?tab=weekly")
    return out


def story(data: dict[str, Any]) -> dict[str, Any]:
    """The same week as the Telegram message, as fields for the «Итоги недели» page (Max 2026-12-08
    «покажи лучшую версию»): one line of gist, what really moved with an emoji per project, the rest named once."""
    top, rest = highlights(data.get("moved") or [])
    return {"version": STORY_VERSION, "gist": gist(top, worked(data)),
            "items": [{"emoji": emoji(entry["name"]), "name": entry["name"], "text": item_text(entry)} for entry in top],
            "rest": rest, "split": ""}


def saved_story(week: dict[str, Any], root: Path = DAILY_WORK_DIR) -> dict[str, Any]:
    """The plain-words story for a week saved before STORY_VERSION 2: its projects get Claude's day lines for
    that week from the summaries files (the saved file only kept one line per project)."""
    try:
        last = date.fromisoformat(str(week.get("to")))
        first = date.fromisoformat(str(week.get("from") or week.get("week") or ""))
    except ValueError:
        return story(week)
    summaries = load_summaries(root, [(first + timedelta(days=n)).isoformat() for n in range(7)])
    moved = []
    for item in week.get("moved") or []:
        if "points" not in item:
            project_id = item.get("id") or product_for(item.get("name"), None)["id"]
            points = week_points(summaries, project_id, first, last)
            item = {**item, "points": points[:3], "summary": (points or [item.get("summary")])[0]}
        moved.append(item)
    return story({**week, "moved": moved})


def render(data: dict[str, Any]) -> str:
    """The digest as plain text. Only real numbers: a week without data says so instead of showing zeros."""
    return "\n\n".join(blocks(data, rich=False))


def render_html(data: dict[str, Any]) -> str:
    """The Telegram message (parse_mode HTML)."""
    return "\n\n".join(blocks(data, rich=True))


def html_chunks(data: dict[str, Any], limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Telegram parts that never cut a tag: whole blocks, and a too-long block line by line."""
    parts, current = [], ""
    for block in blocks(data, rich=True):
        piece = f"{current}\n\n{block}" if current else block
        if len(piece) <= limit:
            current = piece
            continue
        if current:
            parts.append(current)
        current = block if len(block) <= limit else ""
        if not current:
            plain = html.unescape(re.sub(r"</?(?:b|blockquote)>", "", block))
            parts.extend(chunks("\n".join(piece for line in plain.split("\n") for piece in escaped_slices(line, limit)), limit))
    return parts + [current] if current else parts


def escaped_slices(line: str, limit: int) -> list[str]:
    """Escape a plain line and cut it so no piece is over ``limit`` and no «&amp;» is cut in half."""
    pieces, current = [], ""
    for char in line:
        mark = html.escape(char, quote=False)
        if len(current) + len(mark) > limit:
            pieces.append(current)
            current = ""
        current += mark
    return pieces + [current]


def compose(projection: dict[str, Any], todo: list[dict[str, Any]], today: date,
            blocks: list[dict[str, Any]] | None = None) -> str:
    return render(digest_data(projection, todo, today, blocks))


def chunks(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Telegram takes 4096 characters a message; split on line breaks."""
    parts, current = [], ""
    for line in text.split("\n"):
        line = line[:limit]
        if current and len(current) + 1 + len(line) > limit:
            parts.append(current)
            current = line
        else:
            current = f"{current}\n{line}" if current else line
    return parts + [current] if current else parts


def load_todo(path: Path) -> list[dict[str, Any]]:
    """Open «Ждёт тебя» items; nothing when the list is missing or damaged."""
    try:
        items = json.loads(path.read_text(encoding="utf-8")).get("items")
    except (OSError, ValueError, AttributeError):
        return []
    return [item for item in items or [] if isinstance(item, dict) and isinstance(item.get("text"), str)
            and item["text"].strip() and not item.get("done")]


def load_config(path: Path = CONFIG_FILE) -> dict[str, str] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    token, chat = str(data.get("bot_token") or "").strip(), str(data.get("chat_id") or "").strip()
    if not TOKEN.match(token) or not re.fullmatch(r"-?\d{3,20}|@[A-Za-z0-9_]{5,}", chat):
        return None
    return {"bot_token": token, "chat_id": chat}


def send(config: dict[str, str], text: str, opener=urllib.request.urlopen) -> None:
    body = json.dumps({"chat_id": config["chat_id"], "text": text, "parse_mode": "HTML",
                       "disable_web_page_preview": True}).encode()
    request = urllib.request.Request(f"https://api.telegram.org/bot{config['bot_token']}/sendMessage", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
    with opener(request, timeout=20) as response:
        answer = json.loads(response.read() or b"{}")
    if not answer.get("ok"):
        raise RuntimeError(f"telegram_refused: {str(answer.get('description') or '')[:120]}")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.chmod(0o600)
    temp.replace(path)


def run(*, now: datetime | None = None, root: Path = DAILY_WORK_DIR, todo_file: Path = OWNER_TODO_FILE,
        out: Path = OUT_DIR, config_file: Path = CONFIG_FILE, force: bool = False, dry_run: bool = False,
        manual: bool = False, send_now: bool = False, inboxes: list[Path] | None = None,
        opener=urllib.request.urlopen) -> dict[str, Any]:
    """Build the week, save it, and send it.

    The Monday job (default) sends the finished week once. ``manual`` is «Собрать сводку сейчас»: it saves
    the week so far and sends only with ``send_now``; it never marks the week as sent, so Monday still
    sends the whole week."""
    now = now or datetime.now(timezone.utc)
    today = now.astimezone().date()
    week_start = report_week(today)
    week = week_start.isoformat()
    status_path = out / "status.json"
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    # Today is in the window but not in the totals: 15 days give two complete weeks.
    projection = work_projection(root, now=now, days=15, owner=True)
    todo = load_todo(todo_file)
    blocks = group_by_direction(collect_notes(week_start, inboxes))
    summaries = load_summaries(root, [(today - timedelta(days=n)).isoformat() for n in range(1, 8)])
    data = digest_data(projection, todo, today, blocks, summaries)
    text = render(data)
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    write(out / f"{week}.md", text + "\n")
    write(out / f"{week}.json", json.dumps({**data, "text": text, "story": story(data), "built_at": stamp}, ensure_ascii=False, indent=2))
    result: dict[str, Any] = {"week": week, "at": stamp, "file": str(out / f"{week}.md"),
                              "notes": sum(len(block["projects"]) for block in blocks)}
    if dry_run:
        result.update(ok=True, sent=False, reason="dry_run")
        print(text)
        return result
    if manual and not send_now:
        result.update(ok=True, sent=False, reason="built")
    elif status.get("sent_week") == week and not force and not manual:
        result.update(ok=True, sent=False, reason="already_sent")
    else:
        config = load_config(config_file)
        if config is None:
            result.update(ok=False, sent=False, reason="telegram_not_configured")
        else:
            try:
                for part in html_chunks(data):
                    send(config, part, opener)
                result.update(ok=True, sent=True)
                if not manual:
                    result["sent_week"] = week
            except (OSError, ValueError, RuntimeError, urllib.error.URLError, http.client.HTTPException) as error:
                reason = str(error).replace(config["bot_token"], "[token]")
                result.update(ok=False, sent=False, reason=reason[:200])
    if manual:
        status["last_manual"] = {key: value for key, value in result.items() if key != "file"}
    else:
        status.update({key: value for key, value in result.items() if key != "file"})
        if not result.get("sent"):
            status.pop("sent", None)
    write(status_path, json.dumps(status, ensure_ascii=False, indent=2))
    result["text"] = text
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="send this week again")
    parser.add_argument("--dry-run", action="store_true", help="print the text, send nothing")
    parser.add_argument("--now", action="store_true", help="build the week so far and save it (Jarvis, the page)")
    parser.add_argument("--send", action="store_true", help="with --now: also send it to Telegram")
    parser.add_argument("--text", action="store_true", help="print only the text (for Jarvis)")
    parser.add_argument("--rebuild", metavar="MONDAY", action="append", default=[],
                        help="save a past week again (the Monday after it, YYYY-MM-DD), send nothing")
    args = parser.parse_args(argv)
    for monday in args.rebuild:
        when = datetime.combine(date.fromisoformat(monday), datetime.min.time()).replace(hour=10).astimezone()
        print(json.dumps({key: value for key, value in run(now=when, dry_run=True).items() if key != "text"}, ensure_ascii=False))
    if args.rebuild:
        return 0
    result = run(force=args.force, dry_run=args.dry_run, manual=args.now, send_now=args.send)
    if args.text:
        print(result.get("text", ""))
    elif not args.dry_run:
        print(json.dumps({key: value for key, value in result.items() if key != "text"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
