"""One Paris calendar day of scheduled Media delivery."""

from contextlib import closing
from datetime import datetime, time, timedelta, timezone
import sqlite3
from urllib.parse import urlsplit

from . import media_channel_directory, media_factory, media_growth, media_schedule, media_schedule_runtime


PARIS = media_schedule.PARIS
LANES = {
    "instagram": ("art-euphoria", "Art Euphoria", "instagram", "Instagram"),
    "x": ("art-euphoria", "Art Euphoria", "x", "X"),
    "instagram-ai": ("ai-singularity", "AI Singularity", "instagram", "Instagram"),
    "x-ai": ("ai-singularity", "AI Singularity", "x", "X"),
}
GROUPS = ("published", "failed", "moved", "cancelled", "queued", "pending")
ART_DISPLAY_NAME = "Art Euphoria Club"
RESTRICTION_MISS = "Не вышло: Instagram ограничил публикации"
PLAN_NOTES = {
    "yesterday": "из вчерашнего плана",
    "earlier": "из плана прошлых дней",
    "later": "из плана следующих дней",
    "early": "вышло заранее",
}
REASONS = {
    "delivery_failed": "Площадка не подтвердила публикацию",
    "delivery_retry": "Назначена повторная попытка",
    "provider_restricted": "Instagram ограничил публикации",
    "network_check": "Instagram ответил «спам» · проверяем, вышел ли пост",
    "paused_restriction": "Пауза из-за ограничения Instagram",
    "provider_refused": "Площадка отклонила пост",
    "provider_rejected": "Площадка отклонила пост",
    "invalid_carousel_images": "Площадка отклонила изображения",
    "waiting_provider": "Площадка недоступна для отправки",
    "editorial_filter_unavailable": "Редакционный фильтр недоступен",
    "editorial_topic_blocked": "Редакционный фильтр остановил пост",
    "x_text_too_long": "Текст длиннее лимита X",
    "draft_unavailable": "У поста больше нет медиафайлов",
    "restriction_edited": "Текст исправлен, пост ждёт возврата в план",
    "reconciliation_required": "Публикацию нужно проверить",
    "awaiting_confirmation": "Ждём подтверждения площадки",
    "slot_expired": "Время публикации прошло",
    "slot_missed": "Пропущено время публикации",
    "no_free_slot": "Не нашлось свободного времени",
    "replaced": "Заменено новой версией поста",
    "schedule_inactive": "Расписание выключено",
    "send_failed": "Не удалось отправить пост",
    "owner_cancelled": "Снято тобой",
}


def _clock(at):
    return at.astimezone(PARIS).strftime("%H:%M")


def _stamp_local(at):
    return at.astimezone(PARIS).strftime("%d.%m %H:%M")


def _title(row, brand):
    prefix, _, title = row["title"].partition("·")
    names = {brand.casefold(), row.get("display_name", "").casefold()}
    if brand == "Art Euphoria":
        names.add(ART_DISPLAY_NAME.casefold())
    return title.strip() if prefix.strip() and title.strip() and prefix.strip().casefold() in names else row["title"]


def _progress(stats, *, closed):
    extras = stats["off_plan"]
    published, plan = stats["published_count"] - sum(extras.values()), stats["due"]
    parts = []
    if closed:
        parts.append(f"{published}/{plan}")
    elif plan and any(extras.values()):
        parts.append(f"Вышло {published}/{plan}")
    elif plan or published:
        parts.append(f"Вышло {published} из {plan}" if plan else f"Вышло {published}")
    for key, label in PLAN_NOTES.items():
        if extras[key]:
            parts.append(f"+{extras[key]} {label}")
    if stats["ahead"]:
        parts.append(f"{'впереди' if parts else 'Впереди'} {stats['ahead']}")
        parts.append(f"ближайший {stats['next_time']}")
    if stats["moved_count"]:
        parts.append(f"{'перенесено' if parts else 'Перенесено'} {stats['moved_count']}")
    return " · ".join(parts) or "Публикаций в плане нет"


def _move_note(row):
    next_due = media_growth._timestamp(row.get("next_due_at"))
    when = f" на {next_due.astimezone(PARIS):%d.%m}" if next_due else ""
    reason = row.get("reason")
    why = REASONS["provider_restricted"] if reason == "paused_restriction" else REASONS.get(reason)
    return f"Перенесено{when}" + (f": {why}" if why else "")


def _headline(lanes, counts, active_pauses, now):
    parts = []
    for brand, until in active_pauses:
        tomorrow = until.astimezone(PARIS).date() > now.astimezone(PARIS).date()
        parts.append(f"⏸ Instagram на паузе до {_clock(until)}{' завтра' if tomorrow else ''} · {brand}")
    failures = list(dict.fromkeys(
        post["note"].removeprefix("Не вышло: ") for lane in lanes for post in lane["failed"]
    ))
    if failures:
        reasons = " · ".join(failures[:2])
        parts.append(f"⚠️ Не вышло {counts['failed']} · {reasons}")
    if not parts and counts["moved"]:
        parts.append(f"⏸ Перенесено {counts['moved']}")
    if not parts:
        return "✅ Всё по плану", "ok"
    return " · ".join(parts), "pause" if active_pauses or not failures else "warning"


def summarize(day, *, now, rows, pauses, metrics):
    """Build the report from supplied data without reading or mutating any source.

    Rows use a resolved lane, UTC queue timestamps and, when available, the
    confirmed publication timestamp. The plan follows the Paris date of the
    slot and delivery follows the Paris date of the receipt.
    """
    now = now.astimezone(timezone.utc)
    lanes = {
        key: {"id": key, "brand": brand, "network": network, "network_label": label,
              "plan": 0, "due": 0,
              **{group: [] for group in GROUPS}}
        for key, (_, brand, network, label) in LANES.items()
    }
    start = datetime.combine(day, time.min, tzinfo=PARIS)
    stop = datetime.combine(day + timedelta(days=1), time.min, tzinfo=PARIS)
    closed = day < now.astimezone(PARIS).date()
    active_pauses = []
    for lane, until in pauses.items():
        if lane not in lanes:
            continue
        began = until - media_schedule.RESTRICTION_PAUSE
        if until > start and began < stop:
            lanes[lane]["pause"] = _stamp_local(until)
        if began <= now < until:
            active_pauses.append((lanes[lane]["brand"], until))

    included = set()
    future = {key: [] for key in LANES}
    # A post that returns to its original day supersedes the earlier move.
    for row in sorted(rows, key=lambda row: row["status"] == "moved"):
        key, status = row["lane"], row["status"]
        lane = lanes[key]
        due = media_growth._timestamp(row["due_at"])
        if due is None:
            continue
        sent = media_growth._timestamp(row.get("published_at")) if status == "published" else None
        reason = row.get("reason")
        cancelled = row.get("owner_cancelled") or reason == "owner_cancelled"
        due_today = start <= due < stop
        arrived = (sent or due) if status == "published" and (sent or due) <= now else None
        plan_note = None
        if due_today and not cancelled and status != "moved":
            # A move belongs to the new slot's day. The old entry only explains the move.
            lane["plan"] += 1
            lane["due"] += int(due <= now)
        if status == "moved" and row["id"] in included:
            continue
        until = row.get("paused_until", pauses.get(key))
        paused = until is not None and until - media_schedule.RESTRICTION_PAUSE <= due <= until
        note = None
        at = due
        if arrived and (start <= arrived < stop or (due_today and arrived < start)):
            group, at = "published", arrived
            due_day = due.astimezone(PARIS).date()
            if due_day < day:
                plan_note = "yesterday" if due_day == day - timedelta(days=1) else "earlier"
            elif due_day > day:
                plan_note = "later"
            elif arrived < start or due > now:
                note = f"Вышло заранее · {_stamp_local(arrived)}"
                if due > now:
                    plan_note = "early"
            if plan_note in ("yesterday", "earlier", "later"):
                note = PLAN_NOTES[plan_note].capitalize()
        elif not due_today:
            continue
        elif cancelled:
            group, note = "cancelled", REASONS["owner_cancelled"]
        elif status == "moved":
            group, note = "moved", _move_note(row)
        elif due > now and status != "missed":
            group = "queued"
            if paused:
                note = REASONS["paused_restriction"]
            elif status == "queued":
                note = REASONS.get(reason)
        elif status == "published":
            if not arrived:
                continue
            group, note = "failed", f"Опубликовано позже · {_stamp_local(arrived)}"
        elif (status == "blocked" and reason == "provider_restricted"
              and media_schedule.network_check_open(row.get("network_check_at"), now)):
            # Such posts often go out all the same; the outcome is unknown until the check ends.
            group, note = "pending", REASONS["network_check"]
        elif status in ("blocked", "missed", "cancelled"):
            group = "failed"
            note = REASONS.get(reason, "Пропущено время публикации" if status == "missed" else "Отправка остановлена")
            if reason == "no_free_slot":
                missed_reason = row.get("missed_reason")
                if missed_reason == "paused_restriction" or (missed_reason is None and paused):
                    note = RESTRICTION_MISS
                elif missed_reason:
                    note = REASONS.get(missed_reason, note)
        elif status == "sending":
            lease = media_growth._timestamp(row.get("lease_until")) or due
            claimed = media_growth._timestamp(row.get("claimed_at")) or due
            if max(lease, claimed) <= now - media_schedule.STALE_CLAIM:
                group, note = "failed", REASONS["reconciliation_required"]
            else:
                group, note = "pending", REASONS.get(reason, "Пост отправляется")
        elif status == "queued":
            if due >= now - media_schedule.GRACE and not paused and not closed:
                group, note = "pending", REASONS.get(reason, "Ждёт отправки")
            else:
                group = "failed"
                note = REASONS["paused_restriction"] if paused else "Время прошло, пост остался в очереди"
        else:
            continue

        # A terminal miss with no replacement slot is already an outcome. Count it
        # in the progress denominator even before its original time, like every failure.
        if group == "failed" and due > now:
            lane["due"] += 1
        elif group == "queued":
            future[key].append(due)

        item = {"time": _clock(at), "at": at.astimezone(PARIS).isoformat(), "title": _title(row, lane["brand"])}
        if note:
            item["note"] = note
        if group == "published":
            if plan_note:
                item["plan_note"] = plan_note
            item["url"] = media_factory.safe_http_url(row.get("url"))
            if not sent:
                item["note"] = "Время по расписанию"
            brand, _, network, _ = LANES[key]
            sample = metrics.get(media_growth._social_key(brand, network, item["url"]))
            if sample:
                item["metrics"] = sample
        lane[group].append(item)
        included.add(row["id"])

    next_slots = []
    for key, lane in lanes.items():
        lane["ahead"] = len(future[key])
        next_at = min(future[key], default=None)
        if next_at is not None:
            next_slots.append(next_at)
        lane["next_time"] = _clock(next_at) if next_at is not None else None
        lane["published_count"] = len(lane["published"])
        lane["moved_count"] = len(lane["moved"])
        lane["off_plan"] = {note: sum(post.get("plan_note") == note for post in lane["published"]) for note in PLAN_NOTES}
        lane["progress"] = _progress(lane, closed=closed)
        for group in GROUPS:
            lane[group].sort(key=lambda item: media_growth._timestamp(item["at"]))
    counts = {group: sum(len(lane[group]) for lane in lanes.values()) for group in GROUPS}
    for field in ("plan", "due", "ahead", "published_count", "moved_count"):
        counts[field] = sum(lane[field] for lane in lanes.values())
    counts["off_plan"] = {note: sum(lane["off_plan"][note] for lane in lanes.values()) for note in PLAN_NOTES}
    counts["next_time"] = _clock(min(next_slots)) if next_slots else None
    counts["progress"] = _progress(counts, closed=closed)
    status_text, tone = _headline(lanes.values(), counts, active_pauses, now)
    return {"date": day.isoformat(), "closed": closed, "status": status_text, "tone": tone,
            "lanes": list(lanes.values()), "totals": counts}


def _read_queue(db, day):
    start = datetime.combine(day, time.min, tzinfo=PARIS).astimezone(timezone.utc)
    stop = datetime.combine(day + timedelta(days=1), time.min, tzinfo=PARIS).astimezone(timezone.utc)
    # Publication receipts are stored as UTC ISO strings with Z. Select UTC dates
    # here, then apply the exact Paris boundaries in the pure summary.
    window = (start.date().isoformat(), (stop.date() + timedelta(days=1)).isoformat())
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "media_schedule_queue" not in tables:
            return [], {}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(media_schedule_queue)")}
        optional = ", ".join(f"q.{name}" if name in columns else f"NULL AS {name}"
                             for name in ("owner_cancelled", "lease_until", "missed_reason", "network_check_at"))
        published = "publications" in tables
        join = "LEFT JOIN publications p ON q.status = 'published' AND p.id = q.publication_id" if published else ""
        sent = "p.published_at" if published else "NULL AS published_at"
        sent_window = "OR p.published_at >= ? AND p.published_at < ?" if published else ""
        rows = [dict(row) for row in conn.execute(f"""
            SELECT q.id, q.account, q.title, q.due_at, q.status, q.reason, q.url, q.claimed_at,
                   {optional}, {sent}
            FROM media_schedule_queue q {join}
            WHERE q.due_at >= ? AND q.due_at < ? {sent_window}
            ORDER BY q.due_at, q.id
        """, (*window, *window) if published else window)]
        if "media_schedule_day_moves" in tables:
            owner_cancelled = "q.owner_cancelled" if "owner_cancelled" in columns else "NULL AS owner_cancelled"
            rows.extend(dict(row) for row in conn.execute(f"""
                SELECT q.id, q.account, q.title, m.due_at, q.due_at AS next_due_at, 'moved' AS status, {owner_cancelled},
                       CASE WHEN q.reason = 'owner_cancelled' THEN q.reason ELSE m.reason END AS reason
                FROM media_schedule_day_moves m JOIN media_schedule_queue q ON q.id = m.job_id
                WHERE m.paris_day = ?
                ORDER BY m.due_at, q.id
            """, (day.isoformat(),)))
        pauses = {}
        if "media_schedule_pauses" in tables:
            for row in conn.execute("SELECT account, paused_until FROM media_schedule_pauses"):
                until = media_growth._timestamp(row["paused_until"])
                if until:
                    pauses[row["account"]] = until
    return rows, pauses


def _display_names(db):
    try:
        _, channels = media_channel_directory._load(db.with_name(media_channel_directory.FILENAME))
    except media_channel_directory.DirectoryError:
        return {}
    return {(channel["platform"], urlsplit(channel["url"]).path.strip("/").casefold()): channel["name"]
            for channel in channels if channel["url"]}


def overview(period="today", *, now=None, db_path=None, metrics_path=None):
    if period not in ("today", "yesterday"):
        raise ValueError("invalid_period")
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(PARIS).date() - timedelta(days=period == "yesterday")
    accounts = {
        media_schedule._queue_account({"platform": lane.network, "account": lane.account}): key
        for key, lane in media_schedule_runtime.LANES.items() if lane.account
    }

    def lane_for(account):
        # The Art lane is the only one with a configurable Instagram account.
        return accounts.get(account) if ":" in account else accounts.get(account, "instagram")

    db = db_path or media_factory.default_db_path()
    stored, restricted = _read_queue(db, day)
    display_names = _display_names(db)
    rows = []
    for row in stored:
        lane = lane_for(row["account"])
        if lane:
            network = LANES[lane][2]
            handle = row["account"].split(":", 1)[-1].casefold()
            rows.append({**row, "lane": lane, "display_name": display_names.get((network, handle), ""),
                         "paused_until": restricted.get(row["account"]) if network == "instagram" else None})
    pauses = {}
    for account, until in restricted.items():
        lane = lane_for(account)
        if lane in ("instagram", "instagram-ai"):
            pauses[lane] = max(until, pauses.get(lane, until))
    start = datetime.combine(day, time.min, tzinfo=PARIS).astimezone(timezone.utc)
    # A queue receipt and a capture can disagree slightly on the timestamp, but
    # a matching social permalink still identifies the same post.
    metrics = (media_growth.latest_metrics(now, start - timedelta(days=1), metrics_path)
               if any(row["status"] == "published" for row in rows) else {})
    return summarize(day, now=now, rows=rows, pauses=pauses, metrics=metrics)
