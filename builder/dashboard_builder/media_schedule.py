"""Owner-only recurring calendar and delivery queue for Instagram and X."""

from __future__ import annotations

import base64
from collections import Counter
from contextlib import contextmanager, closing
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import media_buffer, media_direct_publish, media_factory, media_video


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
PARIS = ZoneInfo("Europe/Paris")
GRACE = timedelta(minutes=10)
STALE_CLAIM = timedelta(minutes=30)
# A claim outlives any single send. Link checks run at these ages of the claim; after the last
# one the post needs reconciliation.
CLAIM_LEASE = timedelta(minutes=12)
CHECK_LEASE = timedelta(minutes=3)
CHECKS = (timedelta(minutes=5), STALE_CLAIM)
CHECK_PATIENCE = timedelta(days=1)
DELIVERY_SWEEP_MAX_AGE = timedelta(days=14)
RESTRICTION_PAUSE = timedelta(hours=24)
# Instagram can call a post potential spam and publish it all the same; Buffer lists the network's
# record of it some minutes later. A refused post is looked for at these ages of its attempt.
NETWORK_CHECKS = (timedelta(minutes=2), timedelta(minutes=5), timedelta(minutes=15), timedelta(hours=1),
                  timedelta(hours=4), timedelta(hours=12), timedelta(hours=24))
# A working lane gives a look up a day after it was due. When nobody looks at all (Buffer was
# disconnected), the post goes back to the owner instead of being "checked" forever.
NETWORK_CHECK_ABANDONED = 2 * CHECK_PATIENCE
MAX_QUEUED = 90
CAPACITY_STATUSES = ("queued", "sending", "published")
# Finished posts shown with the queue. A post that waits or needs the owner is never left out.
DISPLAY_LIMIT = 100
ROW_COLUMNS = ("id, title, due_at, status, claimed_at, lease_until, reason, url, publication_id, text, image_count, "
               "owner_cancelled, format, delivery_retries, substr(payload, 1, 1) = '{' AS has_draft, "
               "cover IS NOT NULL AS has_cover, network_check_at, network_retry_at, ai_generated")
# The post reached the provider, or may have: it never goes back into the plan from here.
SENT_REASONS = ("reconciliation_required", "delivery_failed", "provider_restricted")
PROTECTED_REASONS = (*SENT_REASONS, "delivery_retry")
PROTECTED_PARAMS = ", ".join("?" for _ in PROTECTED_REASONS)
# A stopped or refused draft keeps its media this long, so the owner can still bring it back.
RESTORE_FOR = timedelta(days=7)
JOB_ID = re.compile(r"media-scheduled-[a-f0-9]{32}")
X_DEFAULT_TEXT_LIMIT = 280
# Accounts of another project than Art Euphoria, as they are written in the queue.
AI_INSTAGRAM_ACCOUNT, AI_X_ACCOUNT = "ai_singularitinst", "ai_singularitx"
OWN_PROJECT = (AI_INSTAGRAM_ACCOUNT, f"x:{AI_X_ACCOUNT}")
COMPACT_ABOVE = 128 * 1024
INSTAGRAM_CAPTION_LIMIT = 2200


def video_body_limit(platform: str) -> int:
    caption = media_direct_publish.X_POST_TEXT_LIMIT if platform == "x" else INSTAGRAM_CAPTION_LIMIT
    # An escaped supplementary Unicode character may occupy 12 JSON bytes.
    return (media_video.encoded_size(media_video.MAX_BYTES) + media_video.encoded_size(media_video.MAX_COVER_BYTES)
            + 12 * (caption + 300) + 1024)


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


COLUMNS = {
    "lease_until": "TEXT",  # when a claimed row is looked at again
    "edition": "TEXT",  # what a row publishes
    "text": "TEXT",
    "image_count": "INTEGER",
    "format": "TEXT NOT NULL DEFAULT 'images'",
    "refusals": "INTEGER NOT NULL DEFAULT 0",
    "delivery_retries": "INTEGER NOT NULL DEFAULT 0",
    "delivery_checked": "INTEGER NOT NULL DEFAULT 0",
    "delivery_check_started_at": "TEXT",
    "restriction_checked": "INTEGER NOT NULL DEFAULT 0",  # old delivery failures still need a read check
    "owner_cancelled": "INTEGER NOT NULL DEFAULT 0",  # retain the delivery reason for duplicate protection
    "missed_reason": "TEXT",  # cause that displaced a post when no free slot remained
    "cover": "BLOB",  # a small first picture that outlives the draft
    "experiments": "TEXT",  # growth tags, separate from the provider payload
    # Instagram's own "made with AI" label. Kept beside the payload, so a text's edition digest,
    # its idempotency and its delivery journal stay what they were before the label existed.
    "ai_generated": "INTEGER NOT NULL DEFAULT 0",
    # A restriction refusal is not final while the network's own record of the post may appear.
    "network_check_since": "TEXT",  # the attempt; records created before it are not this post
    "network_check_at": "TEXT",  # the next look, NULL when none is left
    "network_checks": "INTEGER NOT NULL DEFAULT 0",
    "network_retry_at": "TEXT",  # a look in progress or one that failed: not before this time
}


def _add_columns(conn) -> None:
    def missing() -> set:
        return set(COLUMNS) - {row[1] for row in conn.execute("PRAGMA table_info(media_schedule_queue)")}

    if missing():
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for column in sorted(missing()):
                conn.execute(f"ALTER TABLE media_schedule_queue ADD COLUMN {column} {COLUMNS[column]}")
    # A release before these columns, or a rollback to one, leaves rows without them.
    conn.execute("CREATE INDEX IF NOT EXISTS media_schedule_unread ON media_schedule_queue (id) WHERE text IS NULL")
    unread = "SELECT id, payload FROM media_schedule_queue WHERE text IS NULL"
    if conn.execute(unread + " LIMIT 1").fetchone() is None:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in conn.execute(unread).fetchall():
            draft = json.loads(row["payload"]) if row["payload"].startswith("{") else None
            conn.execute("UPDATE media_schedule_queue SET edition = COALESCE(?, edition), text = ?, image_count = ? "
                         "WHERE id = ?", (_edition(row["payload"]) if draft else None, _text(draft) if draft else "",
                                          len(draft.get("images", [])) if draft else 0, row["id"]))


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
                CREATE TABLE IF NOT EXISTS media_schedule_pauses (
                    account TEXT PRIMARY KEY,
                    paused_until TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS media_schedule_day_moves (
                    job_id TEXT NOT NULL,
                    paris_day TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    PRIMARY KEY (paris_day, job_id)
                );
            """)
            _add_columns(conn)
            yield conn
    except (OSError, sqlite3.Error):
        raise ScheduleError("schedule_unavailable", 503) from None


def _draft(body: dict, platform: str, *, editing: bool = False) -> tuple[str, str, str, bytes | None]:
    fields = {"idempotency_key", "title", "caption"}
    video = "video" in body
    media_fields = media_video.FIELDS if video else {"images"}
    if set(body) != fields | media_fields:
        raise ScheduleError("invalid_draft")
    key, title, caption = (body[name] for name in ("idempotency_key", "title", "caption"))
    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{7,63}", key):
        raise ScheduleError("invalid_idempotency_key")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 300:
        raise ScheduleError("invalid_title")
    title = title.strip()
    cover = None
    try:
        if platform == "x":
            if video:
                media_direct_publish.validate_x_text(caption)
            else:
                media_direct_publish.validate_x_post(caption, body["images"])
        else:
            if not isinstance(caption, str) or not 1 <= len(caption.strip()) <= INSTAGRAM_CAPTION_LIMIT:
                raise ScheduleError("invalid_caption")
            if not video:
                media_direct_publish.validate_carousel(body["images"])
        if platform == "x" or video:
            # Reject unpaired UTF-16 surrogates from hand-built JSON requests.
            title.encode("utf-8")
            caption.encode("utf-8")
        if video and not editing:
            cover = media_video.validate(body["video"], body["cover"], body["thumbnailOffset"], platform)
    except media_direct_publish.PublishError as error:
        raise ScheduleError(str(error)) from None
    except media_video.VideoError as error:
        raise ScheduleError(str(error), 503 if str(error) == "video_probe_unavailable" else 400) from None
    except UnicodeEncodeError:
        raise ScheduleError("invalid_draft") from None
    payload = {"title": title, "text" if platform == "x" else "caption": caption.strip()}
    payload.update({name: body[name] for name in sorted(media_fields)})
    return key, title, json.dumps(payload, ensure_ascii=False), cover


def _public_row(row, now: datetime) -> dict:
    result = {key: row[key] for key in ("id", "title", "due_at", "status")}
    for key in ("reason", "url", "publication_id"):
        if row[key] is not None:
            result[key] = row[key]
    if row["owner_cancelled"]:
        result["reason"] = "owner_cancelled"
    if _checking_network(row, now):
        result["network_check"] = True
    elif row["status"] == "blocked" and row["reason"] == "provider_restricted" and row["network_check_at"]:
        result["network_unchecked"] = True  # Given up on: nobody knows whether the post is out.
    if row["format"] == "video":
        result["format"] = "video"
    if row["ai_generated"]:
        result["ai_generated"] = True
    if result["status"] == "sending" and max(row["claimed_at"], row["lease_until"] or "") <= _stamp(now - STALE_CLAIM):
        result.update(status="blocked", reason="reconciliation_required")
    return {**result, "text": row["text"] or "", "image_count": row["image_count"] or 0,
            "has_cover": bool(row["has_cover"]), "has_draft": bool(row["has_draft"]), "actions": _actions(row, now)}


def network_check_open(check_at: str | None, now: datetime) -> bool:
    """Whether the next look at the network, planned for `check_at`, is still to be expected."""
    return check_at is not None and now <= datetime.fromisoformat(check_at) + NETWORK_CHECK_ABANDONED


def _checking_network(row, now: datetime) -> bool:
    if row["status"] != "blocked" or row["reason"] != "provider_restricted":
        return False
    # A worker back after the check was given up may be looking right now; it holds the row till then.
    held = row["network_retry_at"] is not None and datetime.fromisoformat(row["network_retry_at"]) > now
    return held or network_check_open(row["network_check_at"], now)


def _actions(row, now: datetime) -> list[str]:
    """What the owner can still do with this row; the page shows exactly these buttons."""
    if _checking_network(row, now):
        return []  # The post may be out: nothing may send it, or a copy of it, again yet.
    if row["status"] == "queued":
        return ["cancel", "now", "move"] if row["delivery_retries"] else ["cancel", "now", "move", "edit"]
    if row["status"] not in ("missed", "blocked", "cancelled"):
        return []
    again = []
    if row["has_draft"] and row["reason"] == "provider_restricted" and row["status"] == "blocked":
        again = ["edit"]
    elif row["has_draft"] and row["reason"] not in SENT_REASONS:
        if row["reason"] == "delivery_retry":
            again = ["restore"]
        elif not row["delivery_retries"]:
            again = ["restore", "edit"]
    return again if row["status"] == "cancelled" else [*again, "cancel"]


def _check_x_length(config: dict, text: str) -> None:
    from twitter_text import parse_tweet

    if parse_tweet(text).weightedLength > config.get("max_text_length", X_DEFAULT_TEXT_LIMIT):
        raise ScheduleError("x_text_too_long")


def _payload_digest(payload: str) -> str:
    return "sha256:" + sha256(payload.encode("utf-8")).hexdigest()


def _text(draft: dict) -> str:
    return draft["text"] if "text" in draft else draft["caption"]


def _edition(payload: str) -> str:
    # One text is one post, however its title reads and its media were attached.
    return _payload_digest(" ".join(_text(json.loads(payload)).split()))


def _same_post(conn, config: dict, edition: str, payload: str, job_id: str = ""):
    """Another row with this text that is waiting, published or possibly published.

    The whole network is searched, because a renamed account keeps its posts. Another project is not
    a renamed account: its posts are neither repeated here nor taken over. A post that Buffer
    took but could not deliver counts too: it can still be retried there.
    """
    account = _queue_account(config)
    return conn.execute(f"""
        SELECT * FROM media_schedule_queue WHERE (substr(account, 1, 2) = 'x:') = ?
            AND {"account = ?" if account in OWN_PROJECT else "account NOT IN (?, ?)"} AND (edition = ? OR payload = ?)
            AND (status IN ('queued', 'sending', 'published') OR delivery_retries > 0
                 OR reason IN ({PROTECTED_PARAMS})) AND id <> ?
        ORDER BY due_at DESC LIMIT 1
    """, (config.get("platform") == "x", *((account,) if account in OWN_PROJECT else OWN_PROJECT),
          edition, payload if payload.startswith("sha256:") else _payload_digest(payload),
          *PROTECTED_REASONS, job_id)).fetchone()


def _cover(images: list) -> bytes | None:
    """A small JPEG of the first uploaded slide. Without macOS `sips` the page shows an icon."""
    if images[0].startswith("https://"):
        return None
    try:
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / "slide", Path(folder) / "cover.jpg"
            source.write_bytes(base64.b64decode(images[0]))
            subprocess.run(["/usr/bin/sips", "-Z", "640", "-s", "format", "jpeg", "-s", "formatOptions", "70",
                            str(source), "--out", str(target)], capture_output=True, timeout=20, check=True)
            return target.read_bytes()
    except (OSError, subprocess.SubprocessError):
        return None


def _compact_finished(conn, account: str, now: datetime) -> None:
    # Keep the idempotency key and digest, not a second copy of the media. Instagram rows
    # with public links are small and stay readable. An unresolved post keeps its draft, and a
    # stopped one keeps it for RESTORE_FOR.
    finished = conn.execute("""
        SELECT id FROM media_schedule_queue
        WHERE account = ? AND status IN ('published', 'blocked', 'missed', 'cancelled')
            AND COALESCE(reason, '') <> 'reconciliation_required'
            AND (status = 'published' OR reason = 'delivery_failed' OR due_at < ?)
            AND substr(payload, 1, 1) = '{' AND (format = 'video' OR substr(account, 1, 2) = 'x:' OR length(payload) > ?)
    """, (account, _stamp(now - RESTORE_FOR), COMPACT_ABOVE)).fetchall()
    for row in finished:
        payload = conn.execute("SELECT payload FROM media_schedule_queue WHERE id = ?", (row["id"],)).fetchone()[0]
        conn.execute("UPDATE media_schedule_queue SET payload = ? WHERE id = ?", (_payload_digest(payload), row["id"]))


def experiment_tags(raw: object) -> dict:
    if not isinstance(raw, dict) or len(raw) > 12 or not all(
        isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name) and role in ("variant", "control")
        and name not in ("all", "untagged") for name, role in raw.items()
    ):
        raise ScheduleError("invalid_experiments")
    return raw


def _ai_label(config: dict, value: object) -> bool:
    """The owner's request for Instagram's AI disclosure; X has no such label."""
    if type(value) is not bool:
        raise ScheduleError("invalid_ai_generated")
    if value and config.get("platform", "instagram") != "instagram":
        raise ScheduleError("ai_generated_instagram_only")
    return value


def enqueue(config: dict, body: dict, *, db_path=None, now: datetime | None = None, per_day=None) -> dict:
    """Plan a new post in the owner's slot, or in the next free one when `due_at` is absent."""
    platform = config.get("platform", "instagram")
    if not isinstance(body, dict):
        raise ScheduleError("invalid_draft")
    wanted = body.get("due_at")
    tags = experiment_tags(body["experiments"]) if "experiments" in body else None
    experiments = json.dumps(tags, sort_keys=True) if tags is not None else None
    ai_generated = _ai_label(config, body["ai_generated"]) if "ai_generated" in body else False
    key, title, payload, cover = _draft({name: value for name, value in body.items()
                                        if name not in ("due_at", "experiments", "ai_generated")}, platform)
    edition = _edition(payload)
    now = _utc(now)
    account = _queue_account(config)
    video = "video" in body
    if not video:
        cover = _cover(body["images"])
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {ROW_COLUMNS}, payload, experiments FROM media_schedule_queue WHERE account = ? AND request_key = ?",
            (account, key),
        ).fetchone()
        if row is not None:
            # A repeat that asks for the label is not answered with a post that would go out without it.
            if (row["payload"] not in (payload, _payload_digest(payload))
                    or (tags is not None and tags != json.loads(row["experiments"] or "{}"))
                    or (ai_generated and not row["ai_generated"])):
                raise ScheduleError("idempotency_conflict", 409)
            return _public_row(row, now)
        # A reloaded form has a new key. The same text is never queued beside an edition that is
        # waiting, published or possibly published. A draft refused before that can be corrected.
        row = _same_post(conn, config, edition, payload)
        if (row is not None and row["status"] == "queued" and row["account"] != account
                and not row["delivery_retries"] and row["reason"] != "delivery_retry"):
            # Nobody sends for the old handle any more, so the draft moves to the new one, label included.
            conn.execute("UPDATE media_schedule_queue SET status = 'cancelled', reason = 'replaced' WHERE id = ?",
                         (row["id"],))
            ai_generated = ai_generated or bool(row["ai_generated"])
        elif row is not None:
            if ((tags is not None and tags != json.loads(row["experiments"] or "{}"))
                    or (ai_generated and not row["ai_generated"])):
                raise ScheduleError("idempotency_conflict", 409)
            return {**_public_row(_row(conn, row["id"]), now), "reused": True}
        # This text is planned again, so its earlier refused copy no longer waits for a decision.
        conn.execute(f"""
            UPDATE media_schedule_queue SET status = 'cancelled', reason = 'replaced'
            WHERE account = ? AND edition = ? AND status IN ('missed', 'blocked')
                AND COALESCE(reason, '') NOT IN ({PROTECTED_PARAMS})
        """, (account, edition, *PROTECTED_REASONS))
        if platform == "x":
            _check_x_length(config, body["caption"].strip())
        count = conn.execute(
            "SELECT COUNT(*) FROM media_schedule_queue WHERE account = ? AND status IN ('queued', 'sending')",
            (account,),
        ).fetchone()[0]
        if count >= MAX_QUEUED:
            raise ScheduleError("queue_full", 409)
        free = list(_free_slots(conn, config, account, now, per_day))
        if "due_at" in body and wanted not in free:
            raise ScheduleError("slot_unavailable", 409)
        if not free:
            raise ScheduleError("no_free_slot", 409)
        due_at = wanted if "due_at" in body else free[0]
        job_id = f"media-scheduled-{uuid4().hex}"
        conn.execute("""
            INSERT INTO media_schedule_queue
                (id, account, request_key, payload, edition, title, due_at, status, text, image_count, cover, format,
                 experiments, ai_generated)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)
        """, (job_id, account, key, payload, edition, title, due_at, body["caption"].strip(),
              len(body.get("images", [])), cover, "video" if video else "images", experiments, int(ai_generated)))
        return _public_row(_row(conn, job_id), now)


def _row(conn, job_id: str):
    return conn.execute(f"SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE id = ?", (job_id,)).fetchone()


def _pause_deadline(conn, account: str) -> datetime | None:
    row = conn.execute("SELECT paused_until FROM media_schedule_pauses WHERE account = ?", (account,)).fetchone()
    return datetime.fromisoformat(row["paused_until"]) if row else None


def _pause_lane(conn, account: str, failure_at: datetime) -> None:
    conn.execute("""
        INSERT INTO media_schedule_pauses (account, paused_until) VALUES (?, ?)
        ON CONFLICT(account) DO UPDATE SET paused_until = MAX(paused_until, excluded.paused_until)
    """, (account, _stamp(failure_at + RESTRICTION_PAUSE)))


def lane_paused(config: dict, *, db_path=None, now: datetime | None = None) -> bool:
    with _db(db_path) as conn:
        until = _pause_deadline(conn, _queue_account(config))
    return until is not None and until > _utc(now)


def _daily_limit(config, per_day):
    return min(len(slots) for slots in config["week"].values()) if per_day is None else per_day


def _slot_usage(conn, account, zone, first_day, stop_day, *, exclude_id="", moving_until=None):
    """Occupied times and daily usage over whole calendar days, including earlier releases."""
    start = datetime.combine(first_day, time.min, tzinfo=zone).astimezone(timezone.utc)
    stop = datetime.combine(stop_day, time.min, tzinfo=zone).astimezone(timezone.utc)
    occupied, filled = set(), Counter()
    for row in conn.execute("""
        SELECT due_at, status FROM media_schedule_queue
        WHERE account = ? AND id <> ? AND due_at >= ? AND due_at < ? AND status <> 'cancelled'
    """, (account, exclude_id, _stamp(start), _stamp(stop))):
        occupied.add(row["due_at"])
        if moving_until is not None and row["status"] == "queued" and row["due_at"] <= moving_until:
            continue  # The worker is moving these reservations out of the pause.
        if row["status"] in CAPACITY_STATUSES:
            day = datetime.fromisoformat(row["due_at"]).astimezone(zone).date()
            filled[day.isoformat()] += 1
    return occupied, filled


def _free_slots(conn, config: dict, account: str, now: datetime, per_day, *, exclude_id=""):
    now = max(now, _pause_deadline(conn, account) or now)
    limit = _daily_limit(config, per_day)
    zone = ZoneInfo(config["timezone"])
    first_day = now.astimezone(zone).date()
    occupied, filled = _slot_usage(conn, account, zone, first_day, first_day + timedelta(days=35),
                                   exclude_id=exclude_id)
    return (slot["due_at"] for due, slot in _calendar(config, now, 35)
            if due > now and slot["due_at"] not in occupied and filled[slot["date"]] < limit)


@contextmanager
def _owned_row(config: dict, job_id: object, action: str, db_path, now: datetime):
    """One row in a write transaction, only while `action` is still possible for it."""
    if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
        raise ScheduleError("invalid_job_id")
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE id = ? AND account = ?",
            (job_id, _queue_account(config)),
        ).fetchone()
        if row is None:
            raise ScheduleError("job_not_found", 404)
        # Repeating a stop or a return after a lost reply is harmless.
        done = {"cancel": "cancelled", "restore": "queued"}.get(action) == row["status"]
        if action == "label":
            # The label changes what is sent, so it is set while the wording may still change: before
            # any send. A refused post may be out already; only its edited copy is a new post.
            allowed = "edit" in _actions(row, now) and row["reason"] != "provider_restricted"
        else:
            allowed = action in _actions(row, now)
        if not done and not allowed:
            raise ScheduleError("job_already_claimed", 409)
        yield conn, row


def cancel(config: dict, job_id: str, *, db_path=None, now: datetime | None = None) -> dict:
    """Stop a post while retaining its delivery state for duplicate protection."""
    now = _utc(now)
    with _owned_row(config, job_id, "cancel", db_path, now) as (conn, row):
        if row["status"] != "cancelled":
            conn.execute("UPDATE media_schedule_queue SET status = 'cancelled', owner_cancelled = 1 WHERE id = ?",
                         (row["id"],))
        _compact_finished(conn, _queue_account(config), now)
        return _public_row(_row(conn, row["id"]), now)


def restore(config: dict, job_id: str, *, db_path=None, now: datetime | None = None, per_day=None) -> dict:
    """Return a stopped post to its own slot, or to the next free one when that is gone."""
    now = _utc(now)
    account = _queue_account(config)
    with _owned_row(config, job_id, "restore", db_path, now) as (conn, row):
        if row["status"] == "queued":
            return _public_row(row, now)
        saved = conn.execute("SELECT edition, payload FROM media_schedule_queue WHERE id = ?", (row["id"],)).fetchone()
        if _same_post(conn, config, saved["edition"], saved["payload"], row["id"]):
            raise ScheduleError("duplicate_post", 409)
        free = list(_free_slots(conn, config, account, now, per_day, exclude_id=row["id"]))
        if not free:
            raise ScheduleError("no_free_slot", 409)
        _plan(conn, row["id"], row["due_at"] if row["due_at"] in free else free[0])
        return _public_row(_row(conn, row["id"]), now)


def return_unsent(config: dict, job_id: object, confirm, *, db_path=None, now: datetime | None = None,
                  per_day=None, dry_run: bool = False) -> dict:
    """An operator's step: a post stopped for reconciliation goes back into the next free slot.

    `confirm(manifest, now, dry_run)` never sends; it raises unless the provider's own list proves
    that the post was not created. With dry_run the answer names the slot and nothing is written.
    """
    if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
        raise ScheduleError("invalid_job_id")
    now = _utc(now)
    account = _queue_account(config)

    def waiting(conn):
        row = conn.execute("SELECT * FROM media_schedule_queue WHERE id = ? AND account = ?",
                           (job_id, account)).fetchone()
        if row is None:
            raise ScheduleError("job_not_found", 404)
        if (row["status"] != "blocked" or row["reason"] != "reconciliation_required" or row["delivery_retries"]
                or not row["payload"].startswith("{")):
            raise ScheduleError("job_not_waiting", 409)
        if _same_post(conn, config, row["edition"], row["payload"], row["id"]):
            raise ScheduleError("duplicate_post", 409)
        free = next(iter(_free_slots(conn, config, account, now, per_day, exclude_id=row["id"])), None)
        if free is None:
            raise ScheduleError("no_free_slot", 409)
        return row, free

    with _db(db_path) as conn:
        row, due_at = waiting(conn)
    confirm(_network_manifest(config, row), now, dry_run)
    if dry_run:
        return {"id": row["id"], "status": row["status"], "due_at": due_at}
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row, due_at = waiting(conn)  # The queue may have changed while the provider answered.
        _plan(conn, row["id"], due_at)
        return _public_row(_row(conn, row["id"]), now)


def _plan(conn, job_id: str, due_at: str) -> None:
    conn.execute("""
        UPDATE media_schedule_queue
        SET status = 'queued', claimed_at = NULL, lease_until = NULL, owner_cancelled = 0, due_at = ?,
            reason = CASE WHEN delivery_retries > 0 THEN 'delivery_retry' END,
            refusals = 0
        WHERE id = ?
    """, (due_at, job_id))


def move(config: dict, job_id: str, due_at: object, *, db_path=None, now: datetime | None = None, per_day=None) -> dict:
    """Give a planned post another free slot of the same calendar."""
    now = _utc(now)
    with _owned_row(config, job_id, "move", db_path, now) as (conn, row):
        if due_at != row["due_at"]:
            if due_at not in _free_slots(conn, config, _queue_account(config), now, per_day, exclude_id=row["id"]):
                raise ScheduleError("slot_unavailable", 409)
            _plan(conn, row["id"], due_at)
        return _public_row(_row(conn, row["id"]), now)


def publish_now(config: dict, job_id: str, *, db_path=None, now: datetime | None = None, per_day=None) -> dict:
    """Make a planned post due at once. The worker sends it like any other, exactly once."""
    now = _utc(now)
    account = _queue_account(config)
    with _owned_row(config, job_id, "now", db_path, now) as (conn, row):
        if (_pause_deadline(conn, account) or now) > now:
            raise ScheduleError("paused_restriction", 409)
        if datetime.fromisoformat(row["due_at"]) > now:
            zone = ZoneInfo(config["timezone"])
            day = now.astimezone(zone).date()
            # Count today's other posts so this post is counted once. A day
            # already over its limit still cannot accept an immediate send.
            _, filled = _slot_usage(conn, account, zone, day, day + timedelta(days=1), exclude_id=row["id"])
            if filled[day.isoformat()] >= _daily_limit(config, per_day):
                raise ScheduleError("daily_limit_reached", 409)
            _plan(conn, row["id"], _stamp(now))
        return _public_row(_row(conn, row["id"]), now)


def edit(config: dict, job_id: str, title: object, text: object, *, db_path=None,
         now: datetime | None = None) -> dict:
    """Save the owner's wording with the same media."""
    now = _utc(now)
    platform = config.get("platform", "instagram")
    with _owned_row(config, job_id, "edit", db_path, now) as (conn, row):
        saved = conn.execute("SELECT payload, edition FROM media_schedule_queue WHERE id = ?", (row["id"],)).fetchone()
        draft = json.loads(saved["payload"])
        files = media_video.FIELDS if row["format"] == "video" else {"images"}
        _, title, payload, _ = _draft(
            {"idempotency_key": "owner-edit", "title": title, "caption": text,
             **{name: draft[name] for name in files}}, platform, editing=True)
        text, edition = _text(json.loads(payload)), _edition(payload)
        if platform == "x":
            _check_x_length(config, text)
        if _same_post(conn, config, edition, payload, row["id"]):
            raise ScheduleError("duplicate_post", 409)
        job_id = f"media-scheduled-{uuid4().hex}"
        if row["reason"] == "provider_restricted":
            if edition == saved["edition"]:
                raise ScheduleError("restriction_edit_text", 409)
            # Keep the original Buffer identity protected. Only the changed text is a new draft.
            conn.execute("UPDATE media_schedule_queue SET status = 'cancelled' WHERE id = ?", (row["id"],))
            conn.execute("""
                INSERT INTO media_schedule_queue (id, account, request_key, payload, edition, title, due_at,
                    status, reason, text, image_count, cover, format, experiments, ai_generated)
                SELECT ?, account, ?, ?, ?, ?, due_at, 'blocked', 'restriction_edited', ?,
                    image_count, cover, format, experiments, ai_generated FROM media_schedule_queue WHERE id = ?
            """, (job_id, job_id, payload, edition, title, text, row["id"]))
            return _public_row(_row(conn, job_id), now)
        # The delivery journal belongs to one exact text. Nothing was sent under the old id, so
        # the new wording gets its own, and a page that still shows the old one cannot act on it.
        conn.execute("""
            UPDATE media_schedule_queue SET id = ?, title = ?, text = ?, payload = ?, edition = ?, refusals = 0
            WHERE id = ?
        """, (job_id, title, text, payload, edition, row["id"]))
        return _public_row(_row(conn, job_id), now)


def label(config: dict, job_id: str, ai_generated: object, *, db_path=None, now: datetime | None = None) -> dict:
    """Set or clear Instagram's AI disclosure on a post that nothing has sent yet."""
    now = _utc(now)
    value = _ai_label(config, ai_generated)
    with _owned_row(config, job_id, "label", db_path, now) as (conn, row):
        conn.execute("UPDATE media_schedule_queue SET ai_generated = ? WHERE id = ?", (int(value), row["id"]))
        return _public_row(_row(conn, row["id"]), now)


def act(config: dict, body: dict, *, db_path=None, now: datetime | None = None, per_day=None) -> dict:
    """One owner request from the page: an action on a row, or a new post."""
    keys, options = set(body), {"db_path": db_path, "now": now}
    if keys == {"cancel_id"}:
        return cancel(config, body["cancel_id"], **options)
    if keys == {"restore_id"}:
        return restore(config, body["restore_id"], per_day=per_day, **options)
    if keys == {"now_id"}:
        return publish_now(config, body["now_id"], per_day=per_day, **options)
    if keys == {"move_id", "due_at"}:
        return move(config, body["move_id"], body["due_at"], per_day=per_day, **options)
    if keys == {"edit_id", "title", "text"}:
        return edit(config, body["edit_id"], body["title"], body["text"], **options)
    if keys == {"label_id", "ai_generated"}:
        return label(config, body["label_id"], body["ai_generated"], **options)
    return enqueue(config, body, per_day=per_day, **options)


def image(config: dict, job_id: object, number: object, *, db_path=None) -> tuple[bytes, str] | None:
    """Slide 1, 2, … of a kept draft, or the small cover as number 0."""
    if (not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id)
            or not isinstance(number, str) or not re.fullmatch(r"[0-9]{1,2}", number)):
        raise ScheduleError("invalid_image")
    number = int(number)
    with _db(db_path) as conn:
        row = conn.execute("SELECT cover, CASE WHEN ? > 0 AND format = 'images' THEN payload END AS payload "
                           "FROM media_schedule_queue WHERE id = ? AND account = ?",
                           (number, job_id, _queue_account(config))).fetchone()
    if row is None:
        return None
    if number == 0:
        return (row["cover"], "image/jpeg") if row["cover"] else None
    slides = json.loads(row["payload"])["images"] if (row["payload"] or "").startswith("{") else []
    if number > len(slides) or slides[number - 1].startswith("https://"):
        return None
    data = base64.b64decode(slides[number - 1])
    return data, "image/png" if data.startswith(b"\x89PNG") else "image/jpeg"


def overview(config: dict, *, db_path=None, now: datetime | None = None, provider_configured=False,
             per_day=None) -> dict:
    now = _utc(now)
    calendar = list(_calendar(config, now, 7))
    account = _queue_account(config)
    limit = _daily_limit(config, per_day)
    zone = ZoneInfo(config["timezone"])
    first_day = now.astimezone(zone).date()
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN")
        paused_until = _pause_deadline(conn, account)
        if paused_until is not None and paused_until <= now:
            paused_until = None
        queue = [_public_row(row, now) for row in conn.execute(f"""
            SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE account = ? AND (
                status IN ('queued', 'sending', 'blocked', 'missed') OR id IN (
                    SELECT id FROM media_schedule_queue WHERE account = ? AND status IN ('published', 'cancelled')
                    ORDER BY due_at DESC, id LIMIT ?))
            ORDER BY CASE status WHEN 'queued' THEN 0 WHEN 'sending' THEN 0 ELSE 1 END,
                CASE WHEN status IN ('queued', 'sending') THEN due_at END, due_at DESC, id
        """, (account, account, DISPLAY_LIMIT))]
        for row in queue:
            if row["status"] == "queued":
                row["schedule_date"] = datetime.fromisoformat(row["due_at"]).astimezone(zone).date().isoformat()
        last_slot = calendar[-1][1]["due_at"]
        occupied = {row["due_at"]: _public_row(row, now) for row in conn.execute(f"""
            SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE account = ? AND status <> 'cancelled'
                AND due_at BETWEEN ? AND ?
        """, (account, calendar[0][1]["due_at"], last_slot))}
        _, filled = _slot_usage(conn, account, zone, first_day, first_day + timedelta(days=7))
    slots = []
    for due, slot in calendar:
        row = occupied.get(slot["due_at"])
        used = filled[slot["date"]]
        status = "free" if used < limit else "full"
        if due <= now:
            status = "passed"
        elif paused_until and due <= paused_until:
            status = "paused"
        # A slot at the exact limit is only viable if a post vacates another
        # reservation on this same day. An over-limit or paused day stays closed.
        projected = {**slot, "status": status, **(row or {})}
        if row is None and status == "full" and used == limit and limit > 0:
            projected["move_within_day"] = True
        slots.append(projected)
    return {**config, "slots": slots, "queue": queue, "provider_configured": bool(provider_configured),
            "paused_until": _stamp(paused_until) if paused_until else None}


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
        re.fullmatch(r"/(?:p|reel)/[A-Za-z0-9_-]+/?", parts.path)
    )


def _roll_forward(conn, config: dict, account: str, now: datetime, reason: str, per_day: int) -> None:
    # An expired post can move to a future slot in its own planning week.
    expired = conn.execute("""
        SELECT id, due_at, delivery_retries FROM media_schedule_queue
        WHERE account = ? AND status = 'queued' AND due_at < ?
        ORDER BY due_at, id
    """, (account, _stamp(now - GRACE))).fetchall()
    for row in expired:
        _move_to_free_slot(conn, config, account, now, row,
                           "delivery_retry" if row["delivery_retries"] else reason, per_day)


def _defer_paused(conn, config: dict, account: str, now: datetime, until: datetime, per_day: int) -> None:
    # Reserve the next free slots in the order the displaced posts would have run.
    displaced = conn.execute("""
        SELECT id, due_at, delivery_retries FROM media_schedule_queue
        WHERE account = ? AND status = 'queued' AND due_at <= ? ORDER BY due_at, id
    """, (account, _stamp(until))).fetchall()
    for row in displaced:
        _move_to_free_slot(conn, config, account, now, row, "paused_restriction", per_day, paused_until=until)


def _move_to_free_slot(conn, config: dict, account: str, now: datetime, row, reason: str, per_day: int, *,
                       paused_until: datetime | None = None) -> bool:
    earliest = max(now, paused_until or now)
    zone = ZoneInfo(config["timezone"])
    today = earliest.astimezone(zone).date()
    original_day = datetime.fromisoformat(row["due_at"]).astimezone(zone).date()
    # Weekly planning starts on Sunday. A late worker must not displace the next week's posts.
    end = original_day + timedelta(days=7 - (original_day.weekday() + 1) % 7)
    retry_until = None
    retry = reason == "delivery_retry" or (reason == "paused_restriction" and row["delivery_retries"])
    if reason == "paused_restriction" and not retry:
        # A pause can cover the rest of the week. Its posts were not late, so they take the
        # next free days after it, like a new post would (see _free_slots).
        end = today + timedelta(days=35)
    if retry:
        end = today + timedelta(days=35)  # A provider failure can be discovered after its planning week.
        # Moves that don't spend the retry are bounded: two weeks after the failure, the owner decides.
        started = conn.execute("SELECT delivery_check_started_at FROM media_schedule_queue WHERE id = ?",
                               (row["id"],)).fetchone()
        started = started["delivery_check_started_at"] if started is not None else None
        retry_until = (datetime.fromisoformat(started) if started else now) + DELIVERY_SWEEP_MAX_AGE
        if retry_until <= earliest:
            end = today
    days = max(0, (end - today).days)
    if days and per_day:
        occupied, filled = _slot_usage(conn, account, zone, today, end, exclude_id=row["id"],
                                       moving_until=_stamp(paused_until) if paused_until is not None else None)
        for due, slot in _calendar(config, earliest, days):
            if retry_until is not None and due > retry_until:
                break
            if due > earliest and slot["due_at"] not in occupied and filled[slot["date"]] < per_day:
                # The queue overwrites due_at. Keep the displaced day for the owner's report.
                report_day = datetime.fromisoformat(row["due_at"]).astimezone(PARIS).date()
                if report_day != due.astimezone(PARIS).date():
                    conn.execute("""
                        INSERT INTO media_schedule_day_moves (job_id, paris_day, due_at, reason)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT (paris_day, job_id) DO UPDATE SET
                            due_at = excluded.due_at, reason = excluded.reason
                    """, (row["id"], report_day.isoformat(), row["due_at"], reason))
                conn.execute("""
                    UPDATE media_schedule_queue
                    SET status = 'queued', claimed_at = NULL, lease_until = NULL, due_at = ?, reason = ?
                    WHERE id = ?
                """, (slot["due_at"], reason, row["id"]))
                return True
    if retry:
        conn.execute("""
            UPDATE media_schedule_queue SET status = 'blocked', reason = 'delivery_failed',
                delivery_checked = 1, lease_until = NULL WHERE id = ?
        """, (row["id"],))
        return False
    conn.execute("""
        UPDATE media_schedule_queue SET status = 'missed', reason = 'no_free_slot', missed_reason = ?,
            claimed_at = NULL, lease_until = NULL
        WHERE id = ?
    """, (reason, row["id"]))
    return False


UNAVAILABLE_REASONS = ("waiting_provider", "editorial_filter_unavailable")


def _refused(reason: str) -> bool:
    """Buffer itself said no: wrong or locked channel, no access, a limit, or slides it never takes."""
    return (reason in ("provider_refused", "invalid_carousel_images", *media_buffer.CHANNEL_PROBLEMS)
            or media_buffer.REFUSED.fullmatch(reason) is not None)


def _claim(conn, account: str, now: datetime, resumable: bool, recover_delivery: bool, *, check_only: bool):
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
    if check_only:
        return None, lease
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
    elif recover_delivery:
        row = conn.execute("""
            SELECT * FROM media_schedule_queue WHERE account = ? AND status = 'blocked'
                AND reason = 'delivery_failed' AND delivery_retries = 0 AND delivery_checked = 0
                AND COALESCE(claimed_at, due_at) >= ?
                AND (lease_until IS NULL OR lease_until <= ?) ORDER BY due_at LIMIT 1
        """, (account, _stamp(now - DELIVERY_SWEEP_MAX_AGE), _stamp(now))).fetchone()
        if row is not None:
            conn.execute("""
                UPDATE media_schedule_queue SET lease_until = ?,
                    delivery_check_started_at = COALESCE(delivery_check_started_at, ?) WHERE id = ?
            """, (lease, _stamp(now), row["id"]))
    return row, lease


def _start_network_check(conn, job_id: str, since: datetime, now: datetime, *, last_only=False) -> None:
    """Plan the looks for the network's record of a refused post, once per row."""
    ages = NETWORK_CHECKS[-1:] if last_only else NETWORK_CHECKS
    done = len(NETWORK_CHECKS) - len(ages)
    conn.execute("""
        UPDATE media_schedule_queue SET network_check_since = ?, network_check_at = ?, network_checks = ?,
            network_retry_at = NULL
        WHERE id = ? AND network_check_since IS NULL
    """, (_stamp(since), _stamp(now if last_only else max(since + ages[0], now)), done, job_id))


def _network_manifest(config: dict, row) -> dict:
    """What the post said. A compacted row keeps its text and title, which is all the look needs."""
    draft = json.loads(row["payload"]) if row["payload"].startswith("{") else None
    manifest = {**(draft or {}), "id": row["id"], "platform": config.get("platform", "instagram"),
                "account": config["account"], "publish_at": row["due_at"]}
    manifest.pop("cover", None)
    if draft is None:
        manifest.update(title=row["title"], **{"text" if manifest["platform"] == "x" else "caption": row["text"]})
        if row["format"] == "video":
            manifest["video"] = None
    return manifest


def _next_network_check(row, now: datetime) -> str | None:
    since = datetime.fromisoformat(row["network_check_since"])
    later = [since + age for age in NETWORK_CHECKS[row["network_checks"] + 1:] if since + age > now]
    return _stamp(later[0]) if later else None


def _check_network(config: dict, confirm, db_path, now: datetime, *, job_id: str | None = None) -> list[dict]:
    """One due look for a refused post. Found once: published. Otherwise it stays refused."""
    account = _queue_account(config)
    lease = _stamp(now + CHECK_LEASE)
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""
            SELECT * FROM media_schedule_queue WHERE account = ? AND status = 'blocked'
                AND reason = 'provider_restricted' AND network_check_at <= ?
                AND (network_retry_at IS NULL OR network_retry_at <= ?) AND (? IS NULL OR id = ?)
            ORDER BY network_check_at LIMIT 1
        """, (account, _stamp(now), _stamp(now), job_id, job_id)).fetchone()
        if row is None:
            return []
        conn.execute("UPDATE media_schedule_queue SET network_retry_at = ? WHERE id = ?", (lease, row["id"]))
    receipt, retry_at = None, None
    manifest = _network_manifest(config, row)
    try:
        receipt = confirm(manifest, datetime.fromisoformat(row["network_check_since"]))
    except media_direct_publish.CheckLater as error:
        # Nothing was learned, so the look is not used up; it is repeated, for a day at most.
        retry_at = now + timedelta(seconds=max(error.seconds, 60))
        if retry_at - datetime.fromisoformat(row["network_check_at"]) > CHECK_PATIENCE:
            retry_at = None
    except Exception:
        retry_at = None
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        owned = conn.execute("""
            SELECT 1 FROM media_schedule_queue WHERE id = ? AND status = 'blocked'
                AND reason = 'provider_restricted' AND network_retry_at = ?
        """, (row["id"], lease)).fetchone()
        if not owned:
            return []
        if _verified_receipt(receipt, manifest):
            # The pause stays: the warning may still be real for the next post.
            conn.execute("""
                UPDATE media_schedule_queue SET status = 'published', reason = NULL, url = ?, publication_id = ?,
                    network_check_at = NULL, network_retry_at = NULL, network_checks = network_checks + 1
                WHERE id = ?
            """, (receipt["url"], receipt["publication_id"], row["id"]))
        elif retry_at is not None:
            conn.execute("UPDATE media_schedule_queue SET network_retry_at = ? WHERE id = ?",
                         (_stamp(retry_at), row["id"]))
        else:
            conn.execute("""
                UPDATE media_schedule_queue SET network_check_at = ?, network_retry_at = NULL,
                    network_checks = network_checks + 1 WHERE id = ?
            """, (_next_network_check(row, now), row["id"]))
        return [_public_row(_row(conn, row["id"]), now)]


def check_old_refusals(config: dict, confirm, *, db_path=None, now: datetime | None = None,
                       dry_run: bool = False) -> list[dict]:
    """Look once for the network's record of each refusal made before these checks existed.

    With dry_run, `confirm` gets dry_run=True and the queue is not written. A failed look stays
    planned for the ordinary worker pass.
    """
    now = _utc(now)
    account = _queue_account(config)
    with _db(db_path) as conn:
        rows = conn.execute("""
            SELECT * FROM media_schedule_queue WHERE account = ? AND status = 'blocked'
                AND reason = 'provider_restricted' AND network_check_since IS NULL ORDER BY due_at, id
        """, (account,)).fetchall()
    report = []
    for row in rows:
        since = datetime.fromisoformat(row["claimed_at"] or row["due_at"])
        if dry_run:
            try:
                receipt = confirm(_network_manifest(config, row), since, dry_run=True)
            except Exception:  # One post that cannot be looked up must not hide the others.
                report.append({"id": row["id"], "result": "check_failed"})
                continue
            found = isinstance(receipt, dict) and media_direct_publish._https_url(receipt.get("url"))
            report.append({"id": row["id"], "result": "published", "url": receipt["url"]} if found
                          else {"id": row["id"], "result": "blocked"})
            continue
        with _db(db_path) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            _start_network_check(conn, row["id"], since, now, last_only=True)
        [checked] = _check_network(config, confirm, db_path, now, job_id=row["id"]) or [None]
        if checked is None:
            report.append({"id": row["id"], "result": "busy"})
        elif checked["status"] == "published":
            report.append({"id": row["id"], "result": "published", "url": checked["url"]})
        else:
            report.append({"id": row["id"], "result": "check_failed" if checked.get("network_check") else "blocked"})
    return report


def _backfill_restrictions(account: str, now: datetime, db_path, check_restriction) -> bool:
    """Check recent legacy failures before the first new claim, including spent retries."""
    with _db(db_path) as conn:
        candidates = conn.execute("""
            SELECT id, COALESCE(claimed_at, due_at) AS failed_at FROM media_schedule_queue
            WHERE account = ? AND status = 'blocked' AND reason = 'delivery_failed'
                AND restriction_checked = 0 AND COALESCE(claimed_at, due_at) > ?
            ORDER BY failed_at DESC
        """, (account, _stamp(now - RESTRICTION_PAUSE))).fetchall()
    for row in candidates:
        try:
            restricted = check_restriction(row["id"])
        except media_direct_publish.CheckLater:
            return True
        with _db(db_path) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            updated = conn.execute("""
                UPDATE media_schedule_queue SET reason = ?, restriction_checked = 1
                WHERE id = ? AND status IN ('blocked', 'cancelled') AND reason = 'delivery_failed'
                    AND restriction_checked = 0
            """, ("provider_restricted" if restricted else "delivery_failed", row["id"]))
            if updated.rowcount and restricted:
                # The older worker kept the time of the actual claim, but no failure timestamp.
                _pause_lane(conn, account, datetime.fromisoformat(row["failed_at"]))
                _start_network_check(conn, row["id"], datetime.fromisoformat(row["failed_at"]), now)
    return False


def dispatch_due(config: dict, publish, *, db_path=None, now: datetime | None = None,
                 provider_configured=False, unavailable_reason: str = "waiting_provider",
                 resumable=False, per_day: int | None = None, on_provider_outcome=None,
                 recover_delivery=False, check_restriction=None, confirm_network=None) -> list[dict]:
    """Send or check one post. `resumable` means that publish() never sends the same row twice.

    `confirm_network(manifest, since)` looks for the network's own record of a refused post; it
    never sends. One due look runs per call, before the ordinary claim.
    """
    if unavailable_reason not in UNAVAILABLE_REASONS:
        raise ScheduleError("invalid_unavailable_reason")
    fixed_now, now = now, _utc(now)
    is_x = config.get("platform") == "x"
    account = _queue_account(config)
    per_day = _daily_limit(config, per_day)
    checking_legacy = (provider_configured and check_restriction is not None
                       and _backfill_restrictions(account, now, db_path, check_restriction))
    confirmed = (_check_network(config, confirm_network, db_path, now)
                 if provider_configured and confirm_network is not None else [])
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        until = _pause_deadline(conn, account)
        paused = until is not None and until > now
        if until is not None:
            _defer_paused(conn, config, account, now, until, per_day)
        if not resumable:
            conn.execute("""
                UPDATE media_schedule_queue SET status = 'blocked', reason = 'reconciliation_required'
                WHERE account = ? AND status = 'sending' AND claimed_at <= ?
                    AND COALESCE(reason, '') <> 'awaiting_confirmation'
            """, (account, _stamp(now - STALE_CLAIM)))
        if not (paused or checking_legacy):
            _roll_forward(conn, config, account, now,
                          unavailable_reason if not provider_configured else "slot_missed", per_day)
        _compact_finished(conn, account, now)
        if not provider_configured:
            return []
        check_only = paused or checking_legacy
        row, lease = _claim(conn, account, now, resumable, recover_delivery, check_only=check_only)
        if row is None:
            return confirmed

    # Commit the claim before the network call. Ambiguous delivery must be reconciled by an operator.
    draft = json.loads(row["payload"]) if row["payload"].startswith("{") else None
    if draft is not None:
        draft.pop("cover", None)  # The JPEG is only for the owner preview.
    manifest = {**(draft or {}), "id": row["id"], "platform": config.get("platform", "instagram"),
                "account": config["account"], "publish_at": row["due_at"]}
    if row["ai_generated"] and not is_x:
        # Every send of the row carries it: the first, a retry, a replay of a compacted draft.
        manifest["ai_generated"] = True
    sweep = row["status"] == "blocked"
    sweep_deadline = None
    if sweep:
        started = datetime.fromisoformat(row["delivery_check_started_at"]) if row["delivery_check_started_at"] else now
        sweep_deadline = started + CHECK_PATIENCE
    retry = bool(row["delivery_retries"])
    if recover_delivery and draft is None and (sweep or retry):
        manifest.update(title=row["title"], **{"text" if is_x else "caption": row["text"]})
        if row["format"] == "video":
            manifest["video"] = None
    status, reason, url, publication_id = "blocked", "reconciliation_required", None, None
    receipt, not_sent, lease_until = None, None, None
    restriction_at = None
    move_retry = False
    try:
        if draft is None and not (recover_delivery and (sweep or retry)):
            raise ScheduleError("draft_unavailable")
        if is_x and row["status"] == "queued":
            # Only before the first send: a claimed post may already be out under an older limit.
            _check_x_length(config, manifest["text"])
    except ScheduleError as error:
        reason = error.message
    else:
        try:
            if recover_delivery:
                mode = "retry" if retry else ("sweep" if sweep else "eligible")
                receipt = publish(manifest, delivery_retry=mode, compacted=draft is None,
                                  **({"check_only": True} if check_only else {}))
            else:
                receipt = publish(manifest, check_only=True) if check_only else publish(manifest)
        except media_buffer.ProviderRestricted:
            reason = "provider_restricted"
            restriction_at = (datetime.fromisoformat(row["claimed_at"] or row["due_at"])
                              if sweep else _utc(fixed_now))
        except media_buffer.RetryDelivery:
            move_retry = recover_delivery and not retry
        except media_direct_publish.CheckLater as error:
            # Nothing was learned about the post, so this does not use up a check. A check that
            # keeps failing for a day, for example with a revoked key, needs a person.
            age = now - datetime.fromisoformat(row["claimed_at"] or _stamp(now))
            wait = timedelta(seconds=max(error.seconds, 60))
            if sweep_deadline is not None:
                if now < sweep_deadline:
                    lease_until = _stamp(min(now + wait, sweep_deadline))
            elif str(error) != "buffer_check_failed" or age < CHECK_PATIENCE:
                status, reason, lease_until = "sending", "awaiting_confirmation", _stamp(now + wait)
        except media_direct_publish.AwaitingDelivery:
            age = now - datetime.fromisoformat(row["claimed_at"] or _stamp(now))
            later = next((check - age for check in CHECKS if check > age), None)
            if sweep_deadline is not None:
                if now < sweep_deadline:
                    lease_until = _stamp(min(now + CHECKS[0], sweep_deadline))
            elif later is not None:
                status, reason, lease_until = "sending", "awaiting_confirmation", _stamp(now + later)
        except media_direct_publish.Rejected as error:
            known = ("delivery_failed", "editorial_topic_blocked")
            reason = (str(error) if str(error) in known else "delivery_failed" if retry else "provider_rejected")
        except media_direct_publish.NotSent as error:
            local_reason = str(error)
            if local_reason in ("slot_expired", "schedule_inactive", "waiting_provider", "paused_restriction"):
                not_sent = local_reason
            elif retry:
                reason = "delivery_failed"
            elif _refused(local_reason):
                not_sent = "provider_refused"
            else:
                # A network or server hiccup before the post existed: the next slot may work.
                not_sent = "transient"
        except Exception:
            pass
    if _verified_receipt(receipt, manifest):
        status, reason, url, publication_id = "published", None, receipt["url"], receipt["publication_id"]
    elif sweep and reason != "provider_restricted":
        status, reason = "blocked", "delivery_failed"

    outcome = None
    with _db(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # A run that lost its lease leaves the row to the newer one; the journal keeps the result.
        owned = conn.execute(
            "SELECT 1 FROM media_schedule_queue WHERE id = ? AND status = ? AND lease_until = ?",
            (row["id"], "blocked" if sweep else "sending", lease)).fetchone()
        until = _pause_deadline(conn, account)
        new_pause = owned and restriction_at is not None and restriction_at + RESTRICTION_PAUSE > now
        if new_pause:
            _pause_lane(conn, account, restriction_at)
            until = _pause_deadline(conn, account)
        if owned and move_retry:
            conn.execute("""
                UPDATE media_schedule_queue SET delivery_check_started_at = COALESCE(delivery_check_started_at, ?)
                WHERE id = ?
            """, (_stamp(now), row["id"]))
            if _same_post(conn, config, row["edition"], row["payload"], row["id"]):
                conn.execute("""
                    UPDATE media_schedule_queue SET status = 'blocked', reason = 'delivery_failed',
                        lease_until = NULL, delivery_checked = 1 WHERE id = ?
                """, (row["id"],))
            elif _move_to_free_slot(conn, config, account, now, row, "delivery_retry", per_day,
                                    paused_until=until if until and until > now else None):
                conn.execute("UPDATE media_schedule_queue SET delivery_retries = 1 WHERE id = ?", (row["id"],))
        elif owned and not_sent == "paused_restriction":
            _move_to_free_slot(conn, config, account, now, row, "paused_restriction", per_day, paused_until=until)
        elif owned and not_sent == "provider_refused":
            refusals = row["refusals"] + 1
            conn.execute("UPDATE media_schedule_queue SET refusals = ? WHERE id = ?", (refusals, row["id"]))
            outcome = "provider_refused"
            if refusals == 1:
                _move_to_free_slot(conn, config, account, now, row, "send_failed", per_day)
            else:
                conn.execute("""
                    UPDATE media_schedule_queue SET status = 'blocked', reason = 'provider_refused',
                        claimed_at = NULL, lease_until = NULL WHERE id = ?
                """, (row["id"],))
        elif owned and (not_sent in ("schedule_inactive", "transient", "waiting_provider")
                        or (retry and not_sent == "slot_expired")):
            _move_to_free_slot(conn, config, account, now, row,
                               "delivery_retry" if retry else
                               ("waiting_provider" if not_sent == "waiting_provider" else "send_failed"), per_day)
        elif owned:
            if not_sent == "slot_expired":
                status, reason = "cancelled", not_sent
            elif status == "published":
                outcome = "published"
            conn.execute("""
                UPDATE media_schedule_queue SET status = ?, reason = ?, url = ?, publication_id = ?, lease_until = ?,
                    delivery_checked = ?, restriction_checked = MAX(restriction_checked, ?)
                WHERE id = ?
            """, (status, reason, url, publication_id, lease_until,
                  int(recover_delivery and reason == "delivery_failed" and lease_until is None),
                  int(check_restriction is not None and reason == "delivery_failed" and lease_until is None),
                  row["id"]))
        if owned and reason == "provider_restricted" and status == "blocked":
            _start_network_check(conn, row["id"], datetime.fromisoformat(row["claimed_at"] or row["due_at"]), now)
        if new_pause:
            _defer_paused(conn, config, account, now, until, per_day)
        _compact_finished(conn, account, now)
        saved = conn.execute(f"SELECT {ROW_COLUMNS} FROM media_schedule_queue WHERE id = ?", (row["id"],)).fetchone()
    if outcome is not None and on_provider_outcome is not None:
        on_provider_outcome(outcome)
    return [*confirmed, _public_row(saved, now)]
