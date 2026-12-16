"""One Paris calendar day of scheduled Media delivery."""

from contextlib import closing
from datetime import datetime, time, timedelta, timezone
import sqlite3

from . import media_factory, media_growth, media_schedule, media_schedule_runtime


PARIS = media_schedule.PARIS
LANES = {
    "instagram": ("art-euphoria", "Art Euphoria", "instagram", "Instagram"),
    "x": ("art-euphoria", "Art Euphoria", "x", "X"),
    "instagram-ai": ("ai-singularity", "AI Singularity", "instagram", "Instagram"),
    "x-ai": ("ai-singularity", "AI Singularity", "x", "X"),
}
GROUPS = ("published", "failed", "cancelled", "queued", "pending")
REASONS = {
    "delivery_failed": "Площадка не подтвердила публикацию",
    "delivery_retry": "Назначена повторная попытка",
    "provider_restricted": "Instagram ограничил публикации",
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
    "schedule_inactive": "Расписание выключено",
    "send_failed": "Не удалось отправить пост",
    "owner_cancelled": "Снято тобой",
}


def _clock(at):
    return at.astimezone(PARIS).strftime("%H:%M")


def _stamp_local(at):
    return at.astimezone(PARIS).strftime("%d.%m %H:%M")


def summarize(day, *, now, plans, rows, pauses, metrics):
    """Build the report from supplied data without reading or mutating any source.

    Rows use a resolved lane, UTC queue timestamps and, when available, the
    confirmed publication timestamp. Metrics are keyed by growth's social key.
    """
    lanes = {
        key: {"id": key, "brand": brand, "network": network, "network_label": label,
              "plan": plans.get(key), **{group: [] for group in GROUPS}}
        for key, (_, brand, network, label) in LANES.items()
    }
    start = datetime.combine(day, time.min, tzinfo=PARIS)
    stop = datetime.combine(day + timedelta(days=1), time.min, tzinfo=PARIS)
    for lane, until in pauses.items():
        if lane in lanes and until > start and until - media_schedule.RESTRICTION_PAUSE < stop:
            lanes[lane]["pause"] = _stamp_local(until)

    included = set()
    # A post that returns to its original day supersedes the earlier move.
    for row in sorted(rows, key=lambda row: row["status"] == "moved"):
        key, status = row["lane"], row["status"]
        lane = lanes[key]
        due = media_growth._timestamp(row["due_at"])
        if due is None:
            continue
        sent = media_growth._timestamp(row.get("published_at")) if status == "published" else None
        reason = row.get("reason")
        note = None
        at = due
        if status == "published" and start <= (sent or due) < stop and (sent or due) <= now:
            group, at = "published", sent or due
        elif not start <= due < stop:
            continue
        elif status == "published":
            if not sent or sent <= due or sent > now:
                continue
            group, note = "failed", f"Опубликовано позже · {_stamp_local(sent)}"
        elif row.get("owner_cancelled") or reason == "owner_cancelled":
            group, note = "cancelled", REASONS["owner_cancelled"]
        elif status in ("blocked", "missed") or (status == "cancelled" and reason == "slot_expired"):
            group = "failed"
            note = REASONS.get(reason, "Отправка остановлена" if status == "blocked" else "Пропущено время публикации")
            if status == "missed" and row.get("missed_reason") == "paused_restriction":
                note = f"{REASONS['paused_restriction']} · свободного времени после паузы нет"
        elif status == "sending":
            lease = media_growth._timestamp(row.get("lease_until")) or due
            claimed = media_growth._timestamp(row.get("claimed_at")) or due
            if max(lease, claimed) <= now - media_schedule.STALE_CLAIM:
                group, note = "failed", REASONS["reconciliation_required"]
            else:
                group, note = "pending", REASONS.get(reason, "Пост отправляется")
        elif status == "queued":
            until = pauses.get(key)
            paused = until is not None and until - media_schedule.RESTRICTION_PAUSE <= due < until
            if due > now:
                group = "queued"
                note = REASONS["paused_restriction"] if paused else REASONS.get(reason)
            elif due >= now - media_schedule.GRACE and not paused and day == now.astimezone(PARIS).date():
                group, note = "pending", REASONS.get(reason, "Ждёт отправки")
            else:
                group = "failed"
                note = REASONS["paused_restriction"] if paused else "Время прошло, пост остался в очереди"
        elif status == "moved":
            if row["id"] in included:
                continue
            group, note = "failed", REASONS.get(reason, "Время публикации изменилось")
            note += " · перенесено на другой день"
        else:
            continue  # E.g. a superseded draft that was replaced in the same slot.

        item = {"time": _clock(at), "at": at.astimezone(PARIS).isoformat(), "title": row["title"]}
        if note:
            item["note"] = note
        if group == "published":
            item["url"] = media_factory.safe_http_url(row.get("url"))
            if not sent:
                item["note"] = "Время по расписанию"
            brand, _, network, _ = LANES[key]
            sample = metrics.get(media_growth._social_key(brand, network, item["url"]))
            if sample:
                item["metrics"] = sample
        lane[group].append(item)
        included.add(row["id"])

    for lane in lanes.values():
        for group in GROUPS:
            lane[group].sort(key=lambda item: media_growth._timestamp(item["at"]))
    counts = {group: sum(len(lane[group]) for lane in lanes.values()) for group in GROUPS}
    counts["plan"] = sum(plans.values()) if all(key in plans for key in LANES) else None
    return {"date": day.isoformat(), "lanes": list(lanes.values()), "totals": counts}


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
                             for name in ("owner_cancelled", "lease_until", "missed_reason"))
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
            rows.extend(dict(row) for row in conn.execute("""
                SELECT q.id, q.account, q.title, m.due_at, 'moved' AS status, m.reason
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


def overview(period="today", *, now=None, db_path=None, metrics_path=None):
    if period not in ("today", "yesterday"):
        raise ValueError("invalid_period")
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(PARIS).date() - timedelta(days=period == "yesterday")
    plans = {}
    accounts = {
        media_schedule._queue_account({"platform": lane.network, "account": lane.account}): key
        for key, lane in media_schedule_runtime.LANES.items() if lane.account
    }
    for key in LANES:
        try:
            schedule = media_schedule_runtime.config(key)
        except (OSError, ValueError, media_schedule.ScheduleError):
            continue
        if schedule is not None:
            accounts[media_schedule._queue_account(schedule)] = key
            plans[key] = media_schedule_runtime.per_day(key, media_schedule_runtime._slots_a_day(schedule))

    def lane_for(account):
        # The Art lane is the only one with a configurable Instagram account.
        return accounts.get(account) if ":" in account else accounts.get(account, "instagram")

    stored, restricted = _read_queue(db_path or media_factory.default_db_path(), day)
    rows = [{**row, "lane": lane} for row in stored if (lane := lane_for(row["account"]))]
    pauses = {lane: until for account, until in restricted.items()
              if (lane := lane_for(account)) in ("instagram", "instagram-ai")}
    start = datetime.combine(day, time.min, tzinfo=PARIS).astimezone(timezone.utc)
    # A queue receipt and a capture can disagree slightly on the timestamp, but
    # a matching social permalink still identifies the same post.
    metrics = (media_growth.latest_metrics(now, start - timedelta(days=1), metrics_path)
               if any(row["status"] == "published" for row in rows) else {})
    return summarize(day, now=now, plans=plans, rows=rows, pauses=pauses, metrics=metrics)
