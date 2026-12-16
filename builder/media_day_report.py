"""Print or send the daily Media report through the local Jarvis route."""

import argparse
from datetime import date, datetime
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sqlite3
import sys

from dashboard_builder import media_day_report


STATE_DIR = Path.home() / ".agent-bridge" / "content-factory" / "day-report"
ROUTE_PATH = Path.home() / "hermes-jarvis" / "inbox" / "route.py"


class ReportError(ValueError):
    pass


def render(report):
    day = date.fromisoformat(report["date"]).strftime("%d.%m")
    lines = [report["status"], f"📊 Медиа · {'итог' if report['closed'] else 'сегодня'} {day}"]
    details = []
    brand = None
    for lane in report["lanes"]:
        if lane["brand"] != brand:
            brand = lane["brand"]
            lines.extend(("", brand))
        name = lane["network_label"]
        lines.append(f"{name} · {lane['progress']}")
        if lane.get("pause"):
            lines.append(f"Пауза {name} до {lane['pause']} по Парижу")
        for group, label in (("failed", "Не вышло"), ("moved", "Перенесено"), ("cancelled", "Снято тобой")):
            posts = lane[group]
            by_reason = {}
            for post in posts:
                reason = post["note"] if group != "cancelled" else ""
                by_reason.setdefault(reason, []).append(post["title"])
            for reason, titles in by_reason.items():
                sample = ", ".join(" ".join(title.split())[:55] for title in titles[:2])
                extra = f" и ещё {len(titles) - 2}" if len(titles) > 2 else ""
                where = f"{brand}, {name}"
                if group != "moved" and not reason.startswith("Не вышло: "):
                    where = f"{label} · {where}"
                details.append((f"{where} · {reason}" if reason else where, sample + extra))
    totals = report["totals"]
    progress = totals["progress"]
    total = f"Вышло {progress}" if report["closed"] else progress
    for group, label in (("cancelled", "снято тобой"), ("pending", "в обработке")):
        if totals[group]:
            total += f" · {label} {totals[group]}"
    # Keep one short message even on a day with many distinct delivery errors.
    if details:
        lines.append("")
    available = 3400 - len("\n".join(lines)) - len(total)
    for where, titles in details:
        line = f"{where} — {titles}" if titles else where
        if len(line) + 1 <= available - 60:
            lines.append(line)
            available -= len(line) + 1
        else:
            lines.append("Подробности об остальных постах есть в «Медиа».")
            break
    return "\n".join([*lines, "", total])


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
        result = route.api("sendMessage", {"chat_id": str(route.OWNER), "text": body,
                                           "parse_mode": "HTML", "disable_web_page_preview": "true"})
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
        text = render(media_day_report.overview(period, now=now))
        if args.dry_run:
            print(text)
        else:
            notify(text, now=now, state=state, route_loader=route_loader)
            print("Jarvis подтвердил отправку")
    except ReportError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, ValueError, ImportError, AttributeError, sqlite3.Error):
        print("Не удалось подготовить или отправить отчёт Медиа", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
