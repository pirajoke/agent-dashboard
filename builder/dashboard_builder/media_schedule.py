"""Owner-only recurring calendar and delivery queue for Instagram and X."""

from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import media_direct_publish, media_factory


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
GRACE = timedelta(minutes=10)
STALE_CLAIM = timedelta(minutes=30)
# A claim outlives any single send. Link checks run at these ages of the claim; after the last
# one the post needs reconciliation.
CLAIM_LEASE = timedelta(minutes=12)
CHECK_LEASE = timedelta(minutes=3)
CHECKS = (timedelta(minutes=5), STALE_CLAIM)
CHECK_PATIENCE = timedelta(days=1)
MAX_QUEUED = 90
DISPLAY_LIMIT = 100
ROW_COLUMNS = "id, title, due_at, status, claimed_at, lease_until, reason, url, publication_id"
X_DEFAULT_TEXT_LIMIT = 280
COMPACT_ABOVE = 128 * 1024


class ScheduleError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def validate_config(raw: dict, *, platform: str = "instagram") -> dict:
    if not isinstance(raw, dict):
        raise ScheduleError("invalid_schedule")
    if platform not in ("instagram", "x"):
        raise ScheduleError("invalid_schedule_platform")
    account = raw.get("account")
    pattern = r"[A-Za-z0-9_]{1,15}" if platform == "x" else r"[A-Za-z0-9_.]{1,30}"
    if not isinstance(account, str) or not re.fullmatch(pattern, account):
        raise ScheduleError("invalid_account")
    zone = raw.get("timezone")
    if not isinstance(zone, str) or not zone:
        raise ScheduleError("invalid_timezone")
    try:
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise ScheduleError("invalid_timezone") from None

    week = raw.get("week")
    if not isinstance(week, dict) or set(week) != set(DAYS):
        raise ScheduleError("invalid_schedule_week")
    normalized = {}
    for day in DAYS:
        slots = week[day]
        if not isinstance(slots, list) or len(slots) not in (3, 6):
            raise ScheduleError("invalid_schedule_day")
        times = {}
        for slot in slots:
            if not isinstance(slot, dict):
                raise ScheduleError("invalid_schedule_slot")
            clock, source = slot.get("time"), slot.get("source")
            if (not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)
                    or source not in ("buffer", "reference", "telegram") or clock in times):
                raise ScheduleError("invalid_schedule_slot")
            times[clock] = source
        normalized[day] = [{"time": clock, "source": times[clock]} for clock in sorted(times)]
    config = {"account": account.casefold(), "timezone": zone, "week": normalized}
    if platform == "x":
        config["platform"] = platform
        limit = raw.get("max_text_length", X_DEFAULT_TEXT_LIMIT)
        if type(limit) is not int or limit not in (X_DEFAULT_TEXT_LIMIT, media_direct_publish.X_POST_TEXT_LIMIT):
            raise ScheduleError("invalid_x_text_limit")
        config["max_text_length"] = limit
    return config


def _queue_account(config: dict) -> str:
    # Keep historical Instagram rows and indexes usable without a migration.
    # A colon cannot be part of a validated Instagram account name.
    account = config["account"]
    return f"x:{account}" if config.get("platform") == "x" else account


def _utc(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ScheduleError("invalid_schedule_timestamp")
    return now.astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.isoformat(timespec="microseconds")


def _calendar(config: dict, now: datetime, days: int):
    zone = ZoneInfo(config["timezone"])
    today = now.astimezone(zone).date()
    for offset in range(days):
        day = today + timedelta(days=offset)
        for slot in config["week"][DAYS[day.weekday()]]:
            wall = datetime.combine(day, time.fromisoformat(slot["time"]))
            due = wall.replace(tzinfo=zone).astimezone(timezone.utc)
            # A skipped spring-forward time has no corresponding local instant.
            if due.astimezone(zone).replace(tzinfo=None) == wall:
                yield due, {**slot, "date": day.isoformat(), "due_at": _stamp(due)}


def _add_columns(conn) -> None:
    """2026-12-13: when a claimed row is looked at again, and what a row publishes."""
    def missing() -> set:
        return {"lease_until", "edition"} - {row[1] for row in conn.execute("PRAGMA table_info(media_schedule_queue)")}

    if not missing():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for column in sorted(missing()):
            conn.execute(f"ALTER TABLE media_schedule_queue ADD COLUMN {column} TEXT")
        for row in conn.execute(
                "SELECT id, payload FROM media_schedule_queue WHERE substr(payload, 1, 1) = '{'").fetchall():
            conn.execute("UPDATE media_schedule_queue SET edition = ? WHERE id = ?",
                         (_edition(row["payload"]), row["id"]))


@contextmanager
def _db(db_path: Path | str | None):
    try:
        with closing(media_factory.open_db(db_path)) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS media_schedule_queue (
                    id TEXT PRIMARY KEY,
                    account TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    title TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    claimed_at TEXT,
                    reason TEXT,
                    url TEXT,
                    publication_id INTEGER,
                    UNIQUE (account, request_key)
                );
                CREATE UNIQUE INDEX IF NOT EXISTS media_schedule_occupied_slot
                    ON media_schedule_queue (account, due_at) WHERE status <> 'cancelled';
            """)
            _add_columns(conn)
            yield conn
    except (OSError, sqlite3.Error):
        raise ScheduleError("schedule_unavailable", 503) from None


def _draft(body: dict, platform: str) -> tuple[str, str, str]:
    if not isinstance(body, dict) or set(body) != {"idempotency_key", "title", "caption", "images"}:
        raise ScheduleError("invalid_draft")
    key, title, caption, images = (body[name] for name in ("idempotency_key", "title", "caption", "images"))
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{7,63}", key):
        raise ScheduleError("invalid_idempotency_key")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 300:
        raise ScheduleError("invalid_title")
    title = title.strip()
    if platform == "x":
        try:
            media_direct_publish.validate_x_post(caption, images)
            # Reject unpaired UTF-16 surrogates from hand-built JSON requests.
            title.encode("utf-8")
            caption.encode("utf-8")
        except media_direct_publish.PublishError as error:
            raise ScheduleError(str(error)) from None
        except UnicodeEncodeError:
            raise ScheduleError("invalid_draft") from None
        payload = {"title": title, "text": caption.strip(), "images": images}
    else:
        if not isinstance(caption, str) or not 1 <= len(caption.strip()) <= 2200:
            raise ScheduleError("invalid_caption")
        try:
            media_direct_publish.validate_carousel(images)
        except media_direct_publish.PublishError as error:
            raise ScheduleError(str(error)) from None
        payload = {"title": title, "caption": caption.strip(), "images": images}
    return key, title, json.dumps(payload, ensure_ascii=False)


def _public_row(row, now: datetime) -> dict:
    result = {key: row[key] for key in ("id", "title", "due_at", "status")}
    for key in ("reason", "url", "publication_id"):
        if row[key] is not None:
            result[key] = row[key]
    if result["status"] == "sending" and max(row["claimed_at"], row["lease_until"] or "") <= _stamp(now - STALE_CLAIM):
        result.update(status="blocked", reason="reconciliation_required")
    return result


def _check_x_length(config: dict, text: str) -> None:
    from twitter_text import parse_tweet

    if parse_tweet(text).weightedLength > config.get("max_text_length", X_DEFAULT_TEXT_LIMIT):
        raise ScheduleError("x_text_too_long")


def _payload_digest(payload: str) -> str:
    return "sha256:" + sha256(payload.encode("utf-8")).hexdigest()


def _edition(payload: str) -> str:
    # One text is one post, however its title reads and its images were attached (files or links).
    draft = json.loads(payload)
    return _payload_digest(" ".join(draft.get("text", draft.get("caption")).split()))


def _compact_finished(conn, account: str) -> None:
    # Keep the idempotency key and digest, not a second copy of the images. Instagram rows
    # with public links are small and stay readable. An unresolved post keeps its draft.
    for row in conn.execute("""
        SELECT id, payload FROM media_schedule_queue
        WHERE account = ? AND status IN ('published', 'blocked', 'missed', 'cancelled')
            AND COALESCE(reason, '') <> 'reconciliation_required'
            AND substr(payload, 1, 1) = '{' AND (substr(account, 1, 2) = 'x:' OR length(payload) > ?)
    """, (account, COMPACT_ABOVE)).fetchall():
        conn.execute("UPDATE media_schedule_queue SET payload = ? WHERE id = ?",
                     (_payload_digest(row["payload"]), row["id"]))


def enqueue(config: dict, body: dict, *, db_path=None, now: datetime | None = None) -> dict:
    platform = config.get("platform", "instagram")
    key, title, payload = _draft(body, platform)
    edition = _edition(payload)
    now = _utc(now)
    account = _queue_account(config)
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM media_schedule_queue WHERE account = ? AND request_key = ?", (account, key),
        ).fetchone()
        if row is not None:
            if row["payload"] not in (payload, _payload_digest(payload)):
                raise ScheduleError("idempotency_conflict", 409)
            return _public_row(row, now)
        # A reloaded form has a new key. The same text is never queued beside an edition that is
        # waiting, published or possibly published. A post that Buffer took but could not deliver
        # counts too: it can still be retried there. A draft refused before that can be corrected.
        # The whole network is searched, because a renamed account keeps its posts.
        row = conn.execute("""
            SELECT * FROM media_schedule_queue WHERE (substr(account, 1, 2) = 'x:') = ? AND (edition = ? OR payload = ?)
                AND (status IN ('queued', 'sending', 'published')
                     OR reason IN ('reconciliation_required', 'delivery_failed'))
            ORDER BY due_at DESC LIMIT 1
        """, (platform == "x", edition, _payload_digest(payload))).fetchone()
        if row is not None and row["status"] == "queued" and row["account"] != account:
            # Nobody sends for the old handle any more, so the draft moves to the new one.
            conn.execute("UPDATE media_schedule_queue SET status = 'cancelled' WHERE id = ?", (row["id"],))
        elif row is not None:
            return {**_public_row(row, now), "reused": True}
        if platform == "x":
            _check_x_length(config, body["caption"].strip())
        count = conn.execute(
            "SELECT COUNT(*) FROM media_schedule_queue WHERE account = ? AND status IN ('queued', 'sending')",
            (account,),
        ).fetchone()[0]
        if count >= MAX_QUEUED:
            raise ScheduleError("queue_full", 409)
        occupied = {row[0] for row in conn.execute(
            "SELECT due_at FROM media_schedule_queue WHERE account = ? AND due_at > ? AND status <> 'cancelled'",
            (account, _stamp(now)),
        )}
        due_at = next((slot["due_at"] for due, slot in _calendar(config, now, 35)
                       if due > now and slot["due_at"] not in occupied), None)
        if due_at is None:
            raise ScheduleError("no_free_slot", 409)
        job_id = f"media-scheduled-{uuid4().hex}"
        conn.execute("""
            INSERT INTO media_schedule_queue (id, account, request_key, payload, edition, title, due_at, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'queued')
        """, (job_id, account, key, payload, edition, title, due_at))
        return {"id": job_id, "title": title, "due_at": due_at, "status": "queued"}


def cancel(config: dict, job_id: str, *, db_path=None, now: datetime | None = None) -> dict:
    if not isinstance(job_id, str) or not re.fullmatch(r"media-scheduled-[a-f0-9]{32}", job_id):
        raise ScheduleError("invalid_job_id")
    now = _utc(now)
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE id = ? AND account = ?",
            (job_id, _queue_account(config)),
        ).fetchone()
        if row is None:
            raise ScheduleError("job_not_found", 404)
        if row["status"] not in ("queued", "cancelled"):
            raise ScheduleError("job_already_claimed", 409)
        conn.execute("UPDATE media_schedule_queue SET status = 'cancelled' WHERE id = ?", (job_id,))
        _compact_finished(conn, _queue_account(config))
        return {**_public_row(row, now), "status": "cancelled"}


def overview(config: dict, *, db_path=None, now: datetime | None = None, provider_configured=False) -> dict:
    now = _utc(now)
    calendar = list(_calendar(config, now, 7))
    account = _queue_account(config)
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN")
        queue = [_public_row(row, now) for row in conn.execute(f"""
            SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE account = ?
            ORDER BY CASE status WHEN 'queued' THEN 0 WHEN 'sending' THEN 0 ELSE 1 END,
                CASE WHEN status IN ('queued', 'sending') THEN due_at END, due_at DESC, id
            LIMIT ?
        """, (account, DISPLAY_LIMIT))]
        last_slot = calendar[-1][1]["due_at"]
        occupied = {row["due_at"]: _public_row(row, now) for row in conn.execute(f"""
            SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE account = ? AND status <> 'cancelled'
                AND due_at BETWEEN ? AND ?
        """, (account, calendar[0][1]["due_at"], last_slot))}
    slots = []
    for due, slot in calendar:
        row = occupied.get(slot["due_at"])
        status = "free" if due > now else "passed"
        slots.append({**slot, "status": status, **(row or {})})
    return {**config, "slots": slots, "queue": queue, "provider_configured": bool(provider_configured)}


def _verified_receipt(receipt: object, manifest: dict) -> bool:
    if (not isinstance(receipt, dict) or receipt.get("status") != "published"
            or type(receipt.get("publication_id")) is not int or receipt["publication_id"] <= 0
            or not media_direct_publish._https_url(receipt.get("url"))):
        return False
    parts = urlsplit(receipt["url"])
    if manifest["platform"] == "x":
        external_id = receipt.get("external_id")
        return (
            receipt.get("platform") == "x" and receipt.get("id") == manifest["id"]
            and isinstance(external_id, str) and re.fullmatch(r"[1-9][0-9]{0,31}", external_id) is not None
            and parts.hostname == "x.com" and not parts.query
            and parts.path == f"/{manifest['account']}/status/{external_id}"
        )
    return parts.hostname in ("instagram.com", "www.instagram.com") and bool(
        re.fullmatch(r"/p/[A-Za-z0-9_-]+/?", parts.path)
    )


def _roll_forward(conn, config: dict, account: str, now: datetime, reason: str) -> None:
    # Mark 2026-12-13: a post whose slot passed without a send (no API access yet, worker
    # offline) waits for the next free slot of the same calendar instead of being lost.
    # It never catches up immediately: the new slot is strictly in the future.
    expired = conn.execute("""
        SELECT id FROM media_schedule_queue WHERE account = ? AND status = 'queued' AND due_at < ?
        ORDER BY due_at, id
    """, (account, _stamp(now - GRACE))).fetchall()
    _move_to_free_slots(conn, config, account, now, expired, reason)


def _move_to_free_slots(conn, config: dict, account: str, now: datetime, rows, reason: str) -> None:
    if not rows:
        return
    occupied = {row[0] for row in conn.execute(
        "SELECT due_at FROM media_schedule_queue WHERE account = ? AND due_at > ? AND status <> 'cancelled'",
        (account, _stamp(now)),
    )}
    free = (slot["due_at"] for due, slot in _calendar(config, now, 35)
            if due > now and slot["due_at"] not in occupied)
    for row in rows:
        due_at = next(free, None)
        if due_at is None:
            conn.execute("UPDATE media_schedule_queue SET status = 'missed', reason = 'no_free_slot' WHERE id = ?",
                         (row["id"],))
        else:
            conn.execute("""
                UPDATE media_schedule_queue
                SET status = 'queued', claimed_at = NULL, lease_until = NULL, due_at = ?, reason = ?
                WHERE id = ?
            """, (due_at, reason, row["id"]))


UNAVAILABLE_REASONS = ("waiting_provider", "editorial_filter_unavailable")


def _claim(conn, account: str, now: datetime, resumable: bool):
    """Lease one row: a claimed one whose check is due, otherwise the next post in its slot."""
    row, lease = None, _stamp(now + CHECK_LEASE)
    if resumable:
        row = conn.execute("""
            SELECT * FROM media_schedule_queue WHERE account = ? AND status = 'sending'
                AND COALESCE(lease_until, claimed_at) <= ? ORDER BY due_at LIMIT 1
        """, (account, _stamp(now))).fetchone()
    if row is not None:
        conn.execute("UPDATE media_schedule_queue SET lease_until = ? WHERE id = ?", (lease, row["id"]))
        return row, lease
    row = conn.execute("""
        SELECT * FROM media_schedule_queue WHERE account = ? AND status = 'queued' AND due_at <= ?
        ORDER BY due_at LIMIT 1
    """, (account, _stamp(now))).fetchone()
    lease = _stamp(now + CLAIM_LEASE)
    if row is not None:
        conn.execute("""
            UPDATE media_schedule_queue SET status = 'sending', claimed_at = ?, lease_until = ?, reason = ?
            WHERE id = ?
        """, (_stamp(now), lease, "awaiting_confirmation" if resumable else None, row["id"]))
    return row, lease


def dispatch_due(config: dict, publish, *, db_path=None, now: datetime | None = None,
                 provider_configured=False, unavailable_reason: str = "waiting_provider",
                 resumable=False) -> list[dict]:
    """Send or check one post. `resumable` means that publish() never sends the same row twice."""
    if unavailable_reason not in UNAVAILABLE_REASONS:
        raise ScheduleError("invalid_unavailable_reason")
    now = _utc(now)
    is_x = config.get("platform") == "x"
    account = _queue_account(config)
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        if not resumable:
            conn.execute("""
                UPDATE media_schedule_queue SET status = 'blocked', reason = 'reconciliation_required'
                WHERE account = ? AND status = 'sending' AND claimed_at <= ?
                    AND COALESCE(reason, '') <> 'awaiting_confirmation'
            """, (account, _stamp(now - STALE_CLAIM)))
        _roll_forward(conn, config, account, now,
                      unavailable_reason if not provider_configured else "slot_missed")
        _compact_finished(conn, account)
        if not provider_configured:
            return []
        row, lease = _claim(conn, account, now, resumable)
        if row is None:
            return []

    # Commit the claim before the network call. Ambiguous delivery must be reconciled by an operator.
    manifest = {**json.loads(row["payload"]), "id": row["id"], "platform": config.get("platform", "instagram"),
                "account": config["account"], "publish_at": row["due_at"]}
    status, reason, url, publication_id = "blocked", "reconciliation_required", None, None
    receipt, not_sent, lease_until = None, False, None
    try:
        if is_x and row["status"] == "queued":
            # Only before the first send: a claimed post may already be out under an older limit.
            _check_x_length(config, manifest["text"])
    except ScheduleError as error:
        reason = error.message
    else:
        try:
            receipt = publish(manifest)
        except media_direct_publish.CheckLater as error:
            # Nothing was learned about the post, so this does not use up a check. A check that
            # keeps failing for a day, for example with a revoked key, needs a person.
            age = now - datetime.fromisoformat(row["claimed_at"] or _stamp(now))
            if str(error) != "buffer_check_failed" or age < CHECK_PATIENCE:
                wait = timedelta(seconds=max(error.seconds, 60))
                status, reason, lease_until = "sending", "awaiting_confirmation", _stamp(now + wait)
        except media_direct_publish.AwaitingDelivery:
            age = now - datetime.fromisoformat(row["claimed_at"] or _stamp(now))
            later = next((check - age for check in CHECKS if check > age), None)
            if later is not None:
                status, reason, lease_until = "sending", "awaiting_confirmation", _stamp(now + later)
        except media_direct_publish.Rejected as error:
            reason = "delivery_failed" if str(error) == "delivery_failed" else "provider_rejected"
        except media_direct_publish.NotSent:
            not_sent = True
        except Exception:
            pass
    if _verified_receipt(receipt, manifest):
        status, reason, url, publication_id = "published", None, receipt["url"], receipt["publication_id"]

    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # A run that lost its lease leaves the row to the newer one; the journal keeps the result.
        owned = conn.execute(
            "SELECT 1 FROM media_schedule_queue WHERE id = ? AND status = 'sending' AND lease_until = ?",
            (row["id"], lease)).fetchone()
        if owned and not_sent:
            _move_to_free_slots(conn, config, account, now, [row], "send_failed")
        elif owned:
            conn.execute("""
                UPDATE media_schedule_queue SET status = ?, reason = ?, url = ?, publication_id = ?, lease_until = ?
                WHERE id = ?
            """, (status, reason, url, publication_id, lease_until, row["id"]))
        _compact_finished(conn, account)
        saved = conn.execute(f"SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE id = ?", (row["id"],)).fetchone()
        return [_public_row(saved, now)]
