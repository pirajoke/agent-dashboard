"""Вечерний отчёт «Медиа» в теме группы Jarvis: что вышло за день и статистика за 7 дней (launchd, 22:30).

Макс 27.12: «в обычный бот ничего не должно приходить», «в треде надо добавить медиа тред со статой». Данные дня
собирает dashboard_builder, статистику media_stats.py рядом. В ~/scripts оба файла кладёт deploy_to_scripts.sh.
"""

import argparse
from datetime import date, datetime
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sqlite3
import sys

import media_stats
from dashboard_builder import media_day_report


STATE_DIR = Path.home() / ".agent-bridge" / "content-factory" / "day-report"
ROUTE_PATH = Path.home() / "hermes-jarvis" / "inbox" / "route.py"
TOPIC = "media"
LIMIT = 3400  # route.to_html режет исходник на 3500


class ReportError(ValueError):
    pass


def clean(text, size=70):
    """Заголовок поста одной строкой: скобки и звёздочки ломают ссылку и жирный."""
    text = " ".join(str(text).split()).translate(str.maketrans({"[": "(", "]": ")", "*": ""}))
    return text if len(text) <= size else text[:size].rsplit(" ", 1)[0] + "…"


def linked(post):
    url = str(post.get("url") or "")
    title = clean(post["title"])
    return f"[{title}]({url})" if url.startswith("https://") and " " not in url and ")" not in url else title


def names(posts, show=3):
    return "; ".join(linked(p) for p in posts[:show]) + (f" и ещё {len(posts) - show}" if len(posts) > show else "")


def pause_on(pause, now):
    """Пауза из базы не снимается сама: «до 27.12 16:05» в 22:30 уже не пауза."""
    if not pause or now is None:
        return bool(pause)
    try:
        end = datetime.strptime(f"{now.year}.{pause}", "%Y.%d.%m %H:%M")
    except ValueError:
        return True  # другой вид даты: лучше показать
    end = end.replace(tzinfo=media_day_report.PARIS)
    if (end - now).days < -180:  # пауза в январе, а сейчас декабрь
        end = end.replace(year=end.year + 1)
    return end > now


def blocks(report, now=None):
    """Блоки «смайлик **Заголовок**» и строки «•»: одна структура Jarvis (hq/jarvis-topics/_rules.md)."""
    out, failed, waiting = [], [], []
    for lane in report["lanes"]:
        where = f"{lane['brand']}, {lane['network_label']}"
        if lane["published"]:
            out.append(f"• {where}: {names(lane['published'])}")
        by_reason = {}
        for post in lane["failed"]:
            by_reason.setdefault(clean(post.get("note") or "", 160).removeprefix("Не вышло: "), []).append(post)
        for reason, posts in by_reason.items():
            failed.append(f"• {where}: {names(posts, 2)}" + (f". Причина: {reason}" if reason else ""))
        waits = []
        pause = f"пауза до {lane['pause']}" if pause_on(lane.get("pause"), now) else ""
        by_move = {}
        for post in lane["moved"]:  # «Перенесено на 31.12: Instagram ограничил публикации»
            by_move.setdefault(clean(post.get("note") or "Перенесено").partition(":")[0], []).append(post)
        for when, posts in by_move.items():
            waits.append(f"{when[:1].lower()}{when[1:]}: {names(posts, 2)}")
        for group, word in (("cancelled", "снято тобой"), ("pending", "ещё в обработке"), ("queued", "в очереди")):
            if lane.get(group):
                waits.append(f"{word}: {names(lane[group], 2)}")
        if waits:  # один аккаунт — одна строка
            waiting.append(f"• {where}{f' ({pause})' if pause else ''}, {'; '.join(waits)}")
        elif pause:
            waiting.append(f"• {where}: {pause}")
    return [("✅ **Вышло**", out), ("⚠️ **Не вышло**", failed), ("⏳ **Ждёт**", waiting)]


def render(report, stats=(), now=None):
    day = date.fromisoformat(report["date"]).strftime("%d.%m")
    progress = str(report["totals"]["progress"])
    if not report["totals"]["plan"]:
        head = "постов в плане нет"
    elif report["closed"]:
        head = f"вышло {progress}"
    else:
        head = progress[:1].lower() + progress[1:]
    text = f"📋 **Медиа {day}: {head}**"
    parts = blocks(report, now)
    if stats:
        parts.insert(2, ("🔢 **Статистика за 7 дней**", list(stats)))
    for title, lines in parts:
        lines = list(lines)
        while lines:
            block = "\n\n" + "\n".join([title, *lines])
            if len(text) + len(block) <= LIMIT:
                text += block
                break
            lines.pop()  # не влезло — убираем с конца, остальное видно в Command Center
    return text


def stats_lines(now):
    """Статистика не должна мешать отчёту о дне: сбой виден в журнале, отчёт уходит без неё."""
    try:
        return media_stats.lines(now)
    except Exception as error:
        print(f"Статистика не посчитана ({type(error).__name__})", file=sys.stderr)
        return []


def load_route():
    spec = spec_from_file_location("route", ROUTE_PATH)
    if spec is None or spec.loader is None:
        raise ReportError("Маршрут Jarvis недоступен")
    route = module_from_spec(spec)
    spec.loader.exec_module(route)
    return route


def check_hours(now):
    # Only the evening window: a run launchd catches up after the Mac slept would
    # otherwise report an unfinished day and use up that day's receipt.
    if not 22 <= now.astimezone(media_day_report.PARIS).hour < 23:
        raise ReportError("Отчёт отправляется только с 22:00 до 23:00 по Парижу")


def payload(route, body, quiet):
    _, chat, *thread = route.target(TOPIC).split(":")
    out = {"chat_id": chat, "text": body, "parse_mode": "HTML", "disable_web_page_preview": "true"}
    if thread:
        out["message_thread_id"] = thread[0]
    if quiet:
        out["disable_notification"] = "true"
    return out


def notify(text, *, now, state, route_loader):
    check_hours(now)
    route = route_loader()
    body = route.to_html(text)
    if route.is_test(text) or route.is_test(body):
        raise ReportError("Тестовое сообщение остановлено")

    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    receipt = state / f"{now.astimezone(media_day_report.PARIS):%Y-%m-%d}.txt"
    try:
        with receipt.open("x", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write("attempted\n")
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError:
        raise ReportError("Попытка за этот день уже записана") from None

    try:
        result = route.api("sendMessage", payload(route, body, quiet="⚠️ **Не вышло**" not in text))
    except Exception:
        raise ReportError("Результат отправки неизвестен. Сверь доставку в Jarvis") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ReportError("Jarvis не подтвердил отправку. Сверь доставку")
    receipt.write_text("sent\n", encoding="utf-8")


def main(argv=None, *, now=None, state=STATE_DIR, route_loader=load_route):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="print the report without sending")
    mode.add_argument("--send", action="store_true", help="send today's report once through Jarvis")
    parser.add_argument("--yesterday", action="store_true", help="show the previous Paris day with --dry-run")
    args = parser.parse_args(argv)
    if args.send and args.yesterday:
        parser.error("--yesterday requires --dry-run")
    now = now or datetime.now(media_day_report.PARIS)
    try:
        if args.send:
            check_hours(now)
        period = "yesterday" if args.yesterday else "today"
        paris = now.astimezone(media_day_report.PARIS)
        text = render(media_day_report.overview(period, now=now), stats_lines(paris), paris)
        if args.dry_run:
            print(text)
        else:
            notify(text, now=now, state=state, route_loader=route_loader)
            print("Jarvis подтвердил отправку")
    except ReportError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, ImportError, AttributeError, sqlite3.Error):
        print("Не удалось подготовить или отправить отчёт Медиа", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
