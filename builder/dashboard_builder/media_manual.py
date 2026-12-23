"""«Медиа → Рост → Вручную»: numbers for posts Max publishes himself.

Max 2026-12-22: «Мне нужно, чтобы была отдельно по ручному постингу тоже статистика.»
His own LinkedIn, Instagram and Telegram posts are not published by the factory,
and those accounts give no numbers without signing in, so the numbers are typed:
by Max in the form on the Growth tab, or by an agent from a screenshot he sends:

  python3 -m dashboard_builder.media_manual add --network linkedin \
      --url https://www.linkedin.com/posts/... --title "Пост про агентов" \
      --published 2026-12-20 --views 1200 --reactions 40 --comments 6
  python3 -m dashboard_builder.media_manual list

These numbers are kept apart from the autoposting report and are never added to it.

Storage lives outside git, next to the autoposting capture log:
  ~/.agent-bridge/media-growth/manual-posts.json   (MEDIA_MANUAL_DIR overrides the folder)
Every post keeps its whole history of measurements; a new one is appended and an
old one is never overwritten. A wrong post is marked removed, not deleted. A value
that was not typed is unknown (null) and never 0. Everything here is owner-only;
the server checks the owner before calling it.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid
from urllib.parse import unquote, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from . import media_factory

PARIS = ZoneInfo("Europe/Paris")
FILENAME = "manual-posts.json"
LOCK_NAME = ".manual-posts.lock"
TEMP_PREFIX = ".manual-posts-"
NETWORKS = ("linkedin", "instagram", "telegram")
METRICS = ("views", "reach", "reactions", "comments", "shares", "saves", "follows")
SOURCES = ("hand", "screenshot")
ACTIONS = ("add", "measure", "edit", "remove")
HOSTS = {
    "linkedin": {"linkedin.com", "www.linkedin.com", "m.linkedin.com"},
    "instagram": {"instagram.com", "www.instagram.com", "m.instagram.com"},
    "telegram": {"t.me", "www.t.me", "telegram.me", "www.telegram.me"},
}
MAX_BYTES = 2 * 1024 * 1024
MAX_POSTS = 2000
MAX_MEASUREMENTS = 200
MAX_TITLE = 200
MAX_URL = 1024
MAX_NUMBER = 10**12
BODY_LIMIT = 4096
ID_RE = re.compile(r"mp-[a-f0-9]{12}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
WEEK = timedelta(weeks=1)


class ManualError(ValueError):
    """A refusal with the HTTP status the server answers with."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def root() -> Path:
    custom = os.environ.get("MEDIA_MANUAL_DIR", "").strip()
    return Path(custom) if custom else Path.home() / ".agent-bridge" / "media-growth"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"  # Python 3.9 on the Mac mini rejects the "Z".
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


# ---- validation -------------------------------------------------------------------------

def clean_url(network: str, value) -> str | None:
    """An https link on the network's own host, without tracking query or fragment."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_URL:
        raise ManualError(400, "invalid_url")
    value = value.strip()
    if not value:
        return None
    if "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        raise ManualError(400, "invalid_url")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as error:
        raise ManualError(400, "invalid_url") from error
    host = (parts.hostname or "").lower()
    if (parts.scheme.lower() != "https" or port is not None or parts.username is not None
            or parts.password is not None or host not in HOSTS[network] or not parts.path.strip("/")):
        raise ManualError(400, "invalid_url")
    # utm_*, igsh, ?single and similar never name another post on these networks.
    return urlunsplit(("https", host, parts.path.rstrip("/") or "/", "", ""))


def post_key(network: str, url: str | None) -> str | None:
    """One key for every spelling of the same post's link; None when the link names no single post.

    A profile, channel or short link must never join different posts together.
    """
    if not url:
        return None
    parts = urlsplit(url)
    host = parts.netloc.lower()
    bare = host[4:] if host.startswith("www.") else host[2:] if host.startswith("m.") else host
    path = unquote(parts.path).rstrip("/")
    if network == "instagram":
        path = re.sub(r"^((?:/[A-Za-z0-9._]+)?)/reels/(?=[^/]+$)", r"\1/reel/", path)
    if network in ("linkedin", "instagram"):
        found = media_factory._social_post_key(network, f"https://{bare}{path}")
        if found:
            return f"{network}:{found}"
    if network == "telegram":
        match = re.fullmatch(r"/(?:s/)?(c/[0-9]+|[A-Za-z0-9_]+)/([0-9]+)", path)
        if match:
            return f"telegram:{match[1].lower()}/{match[2]}"
    return None


def _title(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ManualError(400, "invalid_title")
    text = " ".join(value.split())
    if len(text) > MAX_TITLE:
        raise ManualError(400, "invalid_title")
    return text


def _published(value, today: date) -> str:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise ManualError(400, "invalid_published")
    try:
        day = date.fromisoformat(value)
    except ValueError as error:
        raise ManualError(400, "invalid_published") from error
    if day.year < 2000 or day > today + timedelta(days=1):
        raise ManualError(400, "invalid_published")
    return value


def _number(value):
    """A typed count: a whole number from 0, or None when it was not typed."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ManualError(400, "invalid_number")
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and re.fullmatch(r"\s*[0-9][0-9 \u00a0]*\s*", value):
        value = int(re.sub(r"[ \u00a0]", "", value))
    if not isinstance(value, int) or not 0 <= value <= MAX_NUMBER:
        raise ManualError(400, "invalid_number")
    return value


def _values(raw) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) - set(METRICS):
        raise ManualError(400, "invalid_metrics")
    values = {key: _number(raw[key]) for key in METRICS if key in raw}
    return {key: value for key, value in values.items() if value is not None}


def _source(value) -> str:
    if value not in SOURCES:
        raise ManualError(400, "invalid_source")
    return value


def _measured_at(value, now: datetime, published: str) -> datetime:
    if value is None:
        return now
    moment = _parse_time(value)
    if not moment or moment > now + timedelta(minutes=5) or moment.date() < date.fromisoformat(published) - timedelta(days=1):
        raise ManualError(400, "invalid_measured_at")
    return moment.replace(microsecond=0)


# ---- storage -----------------------------------------------------------------------------

def _path(base: Path) -> Path:
    return base / FILENAME


def _read(base: Path) -> list:
    """The stored posts; [] when there is no file yet. Damaged storage raises."""
    path = _path(base)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if not stat.S_ISREG(info.st_mode):
        raise ManualError(503, "manual_unavailable")
    if info.st_size > MAX_BYTES:
        raise ManualError(503, "manual_unavailable")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    try:
        document = json.loads(raw)
    except ValueError as error:
        raise ManualError(503, "manual_unavailable") from error
    posts = document.get("posts") if isinstance(document, dict) else None
    if not isinstance(posts, list):
        raise ManualError(503, "manual_unavailable")
    return posts


def _write(base: Path, posts: list) -> None:
    raw = (json.dumps({"version": 1, "posts": posts}, ensure_ascii=False, indent=1) + "\n").encode()
    if len(raw) > MAX_BYTES:
        raise ManualError(413, "manual_too_large")
    fd, temporary = tempfile.mkstemp(prefix=TEMP_PREFIX, dir=base)  # mkstemp creates it 0600.
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, _path(base))
    finally:
        Path(temporary).unlink(missing_ok=True)


def _locked(base: Path, change):
    """Run change(posts) under one exclusive lock and save what it returns."""
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(base / LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise ManualError(503, "manual_unavailable") from error
    with os.fdopen(fd, "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # Max's form and an agent's CLI may write at once.
        try:
            posts = _read(base)
            result = change(posts)
            _write(base, posts)
        except OSError as error:
            raise ManualError(503, "manual_unavailable") from error
        return result


def _active(posts: list) -> list:
    return [post for post in posts if isinstance(post, dict) and not post.get("removed_at")]


def _find(posts: list, post_id) -> dict:
    if not isinstance(post_id, str) or not ID_RE.fullmatch(post_id):
        raise ManualError(400, "invalid_id")
    for post in _active(posts):
        if post.get("id") == post_id:
            return post
    raise ManualError(404, "post_not_found")


def _same_link(posts: list, network: str, url: str | None, skip: str = "") -> dict | None:
    key = post_key(network, url)
    if not key:
        return None
    return next((post for post in _active(posts) if post.get("id") != skip
                 and post.get("network") == network and post_key(network, post.get("url")) == key), None)


def _undamaged(post: dict) -> dict:
    if project(post) is None:
        raise ManualError(503, "manual_unavailable")
    return post


def _measurement(values: dict, source: str, at: datetime) -> dict:
    return {"at": _iso(at), "source": source, "values": values}


def _append(post: dict, measurement: dict) -> None:
    history = post.setdefault("measurements", [])
    if len(history) >= MAX_MEASUREMENTS:
        raise ManualError(409, "too_many_measurements")
    history.append(measurement)


# ---- changes -----------------------------------------------------------------------------

def add(*, network, url=None, title=None, published=None, values=None, source="hand",
        measured_at=None, base: Path | None = None, now: datetime | None = None) -> dict:
    """Add a post, or a new measurement to the post that already has this link."""
    now = now or _now()
    if network not in NETWORKS:
        raise ManualError(400, "invalid_network")
    link = clean_url(network, url)
    text = _title(title)
    if not link and not text:
        raise ManualError(400, "title_or_url_required")
    day = _published(published or now.astimezone(PARIS).date().isoformat(), now.astimezone(PARIS).date())
    numbers = _values(values)
    kind = _source(source)

    def change(posts):
        same = _same_link(posts, network, link)
        if same:
            _undamaged(same)
        # A known post keeps its own date, so an older measurement is checked against that one.
        at = _measured_at(measured_at, now, same["published"] if same else day)
        if same:
            if numbers:
                _append(same, _measurement(numbers, kind, at))
            if text and not same.get("title"):
                same["title"] = text
            same["updated_at"] = _iso(now)
            return {"post": project(same), "reused": True}
        if len(posts) >= MAX_POSTS:
            raise ManualError(409, "too_many_posts")
        post = {"id": f"mp-{uuid.uuid4().hex[:12]}", "network": network, "url": link, "title": text,
                "published": day, "created_at": _iso(now), "updated_at": _iso(now), "removed_at": None,
                "measurements": [_measurement(numbers, kind, at)] if numbers else []}
        posts.append(post)
        return {"post": project(post), "reused": False}

    return _locked(base or root(), change)


def measure(*, post_id, values, source="hand", measured_at=None, base: Path | None = None,
            now: datetime | None = None) -> dict:
    now = now or _now()
    numbers = _values(values)
    if not numbers:
        raise ManualError(400, "numbers_required")
    kind = _source(source)

    def change(posts):
        post = _undamaged(_find(posts, post_id))
        _append(post, _measurement(numbers, kind, _measured_at(measured_at, now, post["published"])))
        post["updated_at"] = _iso(now)
        return {"post": project(post)}

    return _locked(base or root(), change)


def edit(*, post_id, changes: dict, base: Path | None = None, now: datetime | None = None) -> dict:
    """Correct the network, link, title or date of a post; its measurements stay."""
    now = now or _now()
    if not isinstance(changes, dict) or not changes or set(changes) - {"network", "url", "title", "published"}:
        raise ManualError(400, "invalid_request")

    def change(posts):
        post = _find(posts, post_id)
        network = changes.get("network", post["network"])
        if network not in NETWORKS:
            raise ManualError(400, "invalid_network")
        link = clean_url(network, changes["url"]) if "url" in changes else clean_url(network, post.get("url"))
        text = _title(changes["title"]) if "title" in changes else post.get("title", "")
        day = (_published(changes["published"], now.astimezone(PARIS).date())
               if "published" in changes else post["published"])
        if not link and not text:
            raise ManualError(400, "title_or_url_required")
        if _same_link(posts, network, link, skip=post["id"]):
            raise ManualError(409, "duplicate_post")
        post.update(network=network, url=link, title=text, published=day, updated_at=_iso(now))
        return {"post": project(post)}

    return _locked(base or root(), change)


def remove(*, post_id, base: Path | None = None, now: datetime | None = None) -> dict:
    """Hide a wrong post from the report; it stays in the file with the time it was removed."""
    now = now or _now()

    def change(posts):
        post = _find(posts, post_id)
        post["removed_at"] = _iso(now)
        post["updated_at"] = _iso(now)
        return {"removed": post["id"]}

    return _locked(base or root(), change)


def apply(body, *, base: Path | None = None, now: datetime | None = None) -> dict:
    """One owner write from the Growth tab: {"action": "add" | "measure" | "edit" | "remove", ...}."""
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        raise ManualError(400, "invalid_request")
    action = body["action"]
    allowed = {
        "add": {"network", "url", "title", "published", "values", "source", "measured_at"},
        "measure": {"id", "values", "source", "measured_at"},
        "edit": {"id", "changes"},
        "remove": {"id"},
    }[action]
    if set(body) - allowed - {"action"}:
        raise ManualError(400, "invalid_request")
    if action == "add":
        return add(network=body.get("network"), url=body.get("url"), title=body.get("title"),
                   published=body.get("published"), values=body.get("values"), source=body.get("source", "hand"),
                   measured_at=body.get("measured_at"), base=base, now=now)
    if action == "measure":
        return measure(post_id=body.get("id"), values=body.get("values"), source=body.get("source", "hand"),
                       measured_at=body.get("measured_at"), base=base, now=now)
    if action == "edit":
        return edit(post_id=body.get("id"), changes=body.get("changes"), base=base, now=now)
    return remove(post_id=body.get("id"), base=base, now=now)


# ---- report ------------------------------------------------------------------------------

def project(post: dict) -> dict | None:
    """The shown form of a stored post; None for a damaged record.

    Each number comes from the newest measurement that has it: one with views only keeps the known reactions.
    """
    if not isinstance(post, dict) or not ID_RE.fullmatch(str(post.get("id", ""))):
        return None
    network = post.get("network")
    if network not in NETWORKS or not isinstance(post.get("published"), str) or not DATE_RE.fullmatch(post["published"]):
        return None
    try:
        url = clean_url(network, post.get("url"))
        title = _title(post.get("title"))
    except ManualError:
        return None
    history = []
    for order, raw in enumerate(post.get("measurements") or []):
        if not isinstance(raw, dict):
            continue
        at = _parse_time(raw.get("at"))
        try:
            values = _values(raw.get("values"))
        except ManualError:
            continue
        if at and values and raw.get("source") in SOURCES:
            history.append((at, order, raw["source"], values))
    # The newest by time; of two in the same second, the one typed later.
    history.sort(key=lambda item: item[:2])
    latest = history[-1] if history else None
    metrics = dict.fromkeys(METRICS)
    for *_, values in history:
        metrics.update(values)
    return {"id": post["id"], "network": network, "url": url, "title": title, "published": post["published"],
            "measured_at": _iso(latest[0]) if latest else None, "source": latest[2] if latest else None,
            "measurements": len(history),
            "metrics": metrics}


def _summary(posts: list, key: str) -> dict:
    counted = [post["metrics"][key] for post in posts if post["metrics"][key] is not None]
    return {"value": sum(counted) if counted else None, "count": len(counted), "eligible": len(posts)}


def _directory_names() -> dict:
    """Display names and profile links of Max's own accounts, from the owner's channel directory."""
    from . import media_channel_directory  # Imported late: tests point it at a temporary folder.

    try:
        channels = media_channel_directory.overview()["channels"]
    except (media_channel_directory.DirectoryError, OSError, KeyError):
        return {}
    return {row["platform"]: {"name": row["name"], "url": row["url"] or None}
            for row in channels if row["group"] == "personal" and row["platform"] in NETWORKS}


def overview(*, period: str = "current", base: Path | None = None, now: datetime | None = None,
             names: dict | None = None) -> dict:
    now = now or _now()
    today = now.astimezone(PARIS).date()
    monday = today - timedelta(days=today.weekday())
    weeks = [(monday - i * WEEK).isoformat() for i in range(4)]
    period = period if period in ("current", "previous", "four", "all") else "current"
    start, end = {"current": (weeks[0], None), "previous": (weeks[1], weeks[0]),
                  "four": (weeks[3], None), "all": (None, None)}[period]
    try:
        stored = _read(base or root())
        state = "ready" if stored else "empty"
    except (ManualError, OSError):
        stored, state = [], "unavailable"
    rows = [row for row in (project(post) for post in _active(stored)) if row]
    rows.sort(key=lambda row: (row["published"], row["measured_at"] or ""), reverse=True)
    shown = [row for row in rows if (not start or row["published"] >= start) and (not end or row["published"] < end)]
    names = _directory_names() if names is None else names
    networks = []
    for network in NETWORKS:
        mine = [row for row in shown if row["network"] == network]
        known = names.get(network) or {}
        networks.append({"network": network, "name": known.get("name"), "url": known.get("url"),
                         "posts": len(mine), "measured": sum(row["measured_at"] is not None for row in mine),
                         "stats": {key: _summary(mine, key) for key in ("views", "reactions", "comments")}})
    updated = max((row["measured_at"] for row in rows if row["measured_at"]), default=None)
    return {"state": state, "period": period, "weeks": weeks, "updated_at": updated,
            "total": len(rows), "networks": networks, "posts": shown}


# ---- CLI -----------------------------------------------------------------------------------

def _cli_values(args) -> dict:
    return {key: getattr(args, key) for key in METRICS if getattr(args, key) is not None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m dashboard_builder.media_manual",
                                     description="Numbers for posts Max publishes himself («Медиа → Рост → Вручную»).")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def numbers(command):
        for key in METRICS:
            command.add_argument(f"--{key}", type=int, help="leave out when unknown; 0 means a real zero")
        command.add_argument("--source", choices=SOURCES, default="screenshot")
        command.add_argument("--measured-at", help="when the numbers were seen, ISO time with zone; default now")

    a = sub.add_parser("add", help="add a post, or new numbers for the post with the same link")
    a.add_argument("--network", choices=NETWORKS, required=True)
    a.add_argument("--url")
    a.add_argument("--title")
    a.add_argument("--published", help="YYYY-MM-DD, default today in Paris")
    numbers(a)
    m = sub.add_parser("measure", help="new numbers for a post by its id")
    m.add_argument("--id", required=True)
    numbers(m)
    e = sub.add_parser("edit", help="correct a post's network, link, title or date")
    e.add_argument("--id", required=True)
    e.add_argument("--network", choices=NETWORKS)
    e.add_argument("--url")
    e.add_argument("--title")
    e.add_argument("--published")
    r = sub.add_parser("remove", help="hide a wrong post (kept in the file, marked removed)")
    r.add_argument("--id", required=True)
    ls = sub.add_parser("list", help="the report as JSON")
    ls.add_argument("--period", choices=("current", "previous", "four", "all"), default="all")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "list":
            result = overview(period=args.period, names={})
        elif args.cmd == "add":
            result = add(network=args.network, url=args.url, title=args.title, published=args.published,
                         values=_cli_values(args), source=args.source, measured_at=args.measured_at)
        elif args.cmd == "measure":
            result = measure(post_id=args.id, values=_cli_values(args), source=args.source, measured_at=args.measured_at)
        elif args.cmd == "edit":
            changes = {key: getattr(args, key) for key in ("network", "url", "title", "published")
                       if getattr(args, key) is not None}
            result = edit(post_id=args.id, changes=changes)
        else:
            result = remove(post_id=args.id)
    except ManualError as error:
        print(f"error: {error.code}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
