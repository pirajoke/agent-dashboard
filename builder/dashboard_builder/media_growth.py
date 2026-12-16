"""Owner-only growth report from local Buffer captures and published queue rows."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import json
import math
from pathlib import Path
import sqlite3
from statistics import median
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import media_factory, media_schedule

PARIS = ZoneInfo("Europe/Paris")
WEEK = timedelta(weeks=1)
BRANDS = ("ai-singularity", "art-euphoria")
# Factory platform slug -> growth brand, network, queue lane.
LANES = {
    media_factory.AI_INSTAGRAM_PLATFORM: ("ai-singularity", "instagram", "instagram-ai"),
    "x": ("ai-singularity", "x", "x-ai"),
    "instagram": ("art-euphoria", "instagram", "instagram"),
    media_factory.ART_X_PLATFORM: ("art-euphoria", "x", "x"),
}
SNAPSHOTS = {"24h": 24, "72h": 72, "7d": 168}
# Counts use the collector's Buffer metric type, with the same table column
# representing views or impressions, and shares or reposts, by network.
METRICS = {
    "instagram": {"views": "views", "reach": "reach", "saves": "saves", "shares": "shares",
                  "follows": "follows", "comments": "comments"},
    "x": {"views": "impressions", "shares": "reposts", "comments": "comments"},
}
METRIC_KEYS = (*dict.fromkeys(key for fields in METRICS.values() for key in fields), "retention")


def _timestamp(value):
    try:
        # Python before 3.11 (the Mac mini runs 3.9) rejects a trailing "Z",
        # which is how the publications table stores its times.
        if isinstance(value, str) and value.endswith(("Z", "z")):
            value = value[:-1] + "+00:00"
        parsed = datetime.fromisoformat(value)
        return parsed.astimezone(timezone.utc) if parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def _social_key(brand, network, url):
    post = media_factory._social_post_key(network, url)
    return (brand, network, post) if post else None


def _format(network, url, saved=None):
    if saved in ("video", "ролик", "reel"):
        return "reel" if network == "instagram" else "video"
    if network == "instagram" and url and "/reel/" in urlsplit(url).path:
        return "reel"
    if saved in ("карусель", "carousel"):
        return "carousel"
    return "post" if network == "x" and saved == "пост" else None


def _number(value):
    return value if (type(value) in (int, float) and 0 <= value <= 2**53 - 1 and math.isfinite(value)) else None


def _captures(path, now, first_day):
    posts, updated = {}, None
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue  # Keep the intact records after a partial append or damaged line.
                if not isinstance(row, dict):
                    continue
                brand, network, post_id = (row.get(key) for key in ("brand", "network", "buffer_post_id"))
                if brand not in BRANDS or network not in ("instagram", "x") or not isinstance(post_id, str) or not post_id:
                    continue
                sent, captured = _timestamp(row.get("sentAt")), _timestamp(row.get("captured_at"))
                if not sent or not captured or not sent <= captured <= now:
                    continue
                updated = max(updated or captured, captured)
                if sent < first_day:
                    continue
                raw = row.get("metrics")
                metrics = {key: _number(raw.get(source)) for key, source in METRICS[network].items()} if isinstance(raw, dict) else {}
                url = media_factory.safe_http_url(row.get("permalink"))
                if not _social_key(brand, network, url):
                    url = None
                post = posts.setdefault((brand, network, post_id), {"samples": {}, "sent": sent, "url": url, "seen": captured})
                if captured >= post["seen"]:
                    post.update(sent=sent, url=url or post["url"], seen=captured)
                post["samples"][captured] = metrics
    except FileNotFoundError:
        return {}, None, "missing"
    except OSError:
        return {}, None, "unavailable"
    return posts, updated, "ready" if updated else "empty"


def latest_metrics(now, first_day, metrics_path=None):
    """Newest measured snapshot per social permalink, excluding missing values."""
    path = metrics_path or Path.home() / ".agent-bridge" / "media-growth" / "metrics.jsonl"
    captures, _, _ = _captures(path, now, first_day)
    latest = {}
    for (brand, network, _), post in captures.items():
        key = _social_key(brand, network, post["url"])
        if not key:
            continue
        for captured, sample in post["samples"].items():
            values = {name: value for name, value in sample.items() if value is not None}
            if values and (key not in latest or captured > latest[key][0]):
                latest[key] = (captured, values)
    return {key: values for key, (_, values) in latest.items()}


def _publications(path, first_day, now):
    """Use a read-only connection so visiting Growth cannot create or migrate the queue."""
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            conn.row_factory = sqlite3.Row
            columns = {row[1] for row in conn.execute("PRAGMA table_info(media_schedule_queue)")}
            cover = "q.cover IS NOT NULL" if "cover" in columns else "0"
            experiments = "q.experiments" if "experiments" in columns else "NULL"
            queue_title = "COALESCE(q.title, p.title)" if columns else "p.title"
            queue_format = "q.format" if "format" in columns else "NULL"
            image_count = "q.image_count" if "image_count" in columns else "NULL"
            join = ("LEFT JOIN media_schedule_queue q ON q.publication_id = p.id AND q.status = 'published'"
                    if columns else "LEFT JOIN (SELECT NULL AS id) q ON 0")
            rows = conn.execute(f"""
                SELECT {queue_title} AS title, p.format, p.url, p.published_at, pf.slug, q.id AS queue_id,
                       {cover} AS has_cover, {experiments} AS experiments, {queue_format} AS queue_format,
                       {image_count} AS image_count
                FROM publications p JOIN platforms pf ON pf.id = p.platform_id
                {join}
                WHERE p.status = 'published' AND p.published_at >= ? AND pf.slug IN (?, ?, ?, ?)
                ORDER BY q.id IS NOT NULL, p.id, q.id
            """, (first_day.date().isoformat(), *LANES)).fetchall()
    except (sqlite3.Error, OSError):
        return {}, "unavailable"
    posts = {}
    for row in rows:
        brand, network, lane = LANES[row["slug"]]
        url = media_factory.safe_http_url(row["url"])
        key = _social_key(brand, network, url)
        sent = _timestamp(row["published_at"])
        if not key or not sent or not first_day <= sent <= now:
            continue
        # The generic X factory lane includes other publications. Only its linked
        # schedule rows are verified as AI Singularity without a Buffer capture.
        queue_id = row["queue_id"]
        if lane == "x-ai" and not queue_id and urlsplit(url).path.split("/")[1].lower() != media_schedule.AI_X_ACCOUNT.lower():
            continue
        try:
            tags = media_schedule.experiment_tags(json.loads(row["experiments"])) if row["experiments"] else {}
        except (ValueError, media_schedule.ScheduleError):
            tags = {}
        saved_format = row["format"]
        if row["queue_format"] == "video":
            saved_format = "video"
        elif saved_format == "пост" and (row["image_count"] or 0) > 1:
            saved_format = "carousel"
        posts[key] = {"brand": brand, "network": network, "sent": sent, "url": url, "title": row["title"],
                      "format": _format(network, url, saved_format), "experiments": tags,
                      "cover": f"queue|{lane}|{queue_id}|0" if row["has_cover"] else None}
    return posts, "ready"


def _snapshot(samples, sent, age, now, state):
    hours = SNAPSHOTS.get(age)
    target = sent + timedelta(hours=hours) if hours else None
    if target and target > now:
        return None, "pending", target
    if not samples:
        return None, "not_collected" if state == "ready" else "source_" + state, target
    if not target:
        return max(samples), None, None
    # Take the first capture on or after the target, at most one day late. A
    # substantially older post cannot stand in for its early engagement.
    cutoff = target + timedelta(days=1)
    capture = min((at for at in samples if target <= at < cutoff), default=None)
    return capture, None if capture else "no_matching_capture", target


def _post(metadata, samples, snapshot, now, state):
    sent, network = metadata["sent"], metadata["network"]
    captured, missing, target = _snapshot(samples, sent, snapshot, now, state)
    values = samples.get(captured, {})
    metrics = {key: values.get(key) if key in METRICS[network] else "na" for key in METRIC_KEYS}
    return {**{key: value for key, value in metadata.items() if key != "sent"}, "sent_at": sent.isoformat(),
            "metrics": metrics, "missing": missing or (None if any(v is not None for v in values.values()) else "no_metrics"),
            "captured_at": captured.isoformat() if captured else None, "target_at": target.isoformat() if target else None}


def _summarize(posts, key):
    values = [row["metrics"][key] for row in posts if row["metrics"][key] != "na"]
    counted = [value for value in values if value is not None]
    return {"value": sum(counted) if counted else None if values or not posts else "na",
            "count": len(counted), "eligible": len(values)}


def _brand_card(brand, posts, selected, monday):
    posts = [row for row in posts if row["brand"] == brand]
    period = [row for row in posts if row["week"] in selected]
    ig = [row for row in period if row["network"] == "instagram"]
    x = [row for row in period if row["network"] == "x"]
    comparison = {}
    for form in ("reel", "carousel"):
        values = [row["metrics"]["reach"] for row in posts if row["network"] == "instagram"
                  and row["format"] == form and row["metrics"]["reach"] is not None]
        comparison[form] = {"median": median(values) if values else None, "n": len(values)}
    tags = next((row["experiments"] for row in posts if row["week"] == monday and row["experiments"]), {})
    experiment = None
    if tags:
        name = next(iter(tags))
        tagged = [row for row in posts if name in row["experiments"]]
        experiment = {"name": name, "measured": sum(not row["missing"] for row in tagged), "total": len(tagged),
                      **{role: sum(row["experiments"][name] == role for row in tagged) for role in ("variant", "control")}}
    return {"brand": brand, "posts": len(period), "missing": sum(bool(row["missing"]) for row in period),
            "stats": {"reach": _summarize(ig, "reach"), "impressions": _summarize(x, "views"),
                      "follows": _summarize(ig, "follows"), "saves": _summarize(ig, "saves"),
                      "comments": _summarize(period, "comments")},
            "comparison": comparison, "experiment": experiment}


def overview(*, snapshot="latest", period="current", brand="all", network="all", form="all", experiment="all",
             metrics_path=None, db_path=None, now=None):
    now = now or datetime.now(timezone.utc)
    today = now.astimezone(PARIS).date()
    monday = today - timedelta(days=today.weekday())
    weeks = [(monday - i * WEEK).isoformat() for i in range(4)]
    first_day = datetime.fromisoformat(weeks[-1]).replace(tzinfo=PARIS).astimezone(timezone.utc)
    captures, updated, metrics_state = _captures(metrics_path or Path.home() / ".agent-bridge" / "media-growth" / "metrics.jsonl", now, first_day)
    metadata, publications_state = _publications(db_path or media_factory.default_db_path(), first_day, now)
    posts = []
    for (post_brand, net, _), capture in captures.items():
        url = capture["url"]
        saved = metadata.pop(_social_key(post_brand, net, url), {})
        row = {"brand": post_brand, "network": net, "url": url, "title": None, "cover": None,
               "format": _format(net, url), "experiments": {}, **saved, "sent": capture["sent"]}
        posts.append(_post(row, capture["samples"], snapshot, now, metrics_state))
    posts.extend(_post(row, {}, snapshot, now, metrics_state) for row in metadata.values())
    posts.sort(key=lambda row: row["sent_at"], reverse=True)
    for row in posts:
        day = _timestamp(row["sent_at"]).astimezone(PARIS).date()
        row["week"] = (day - timedelta(days=day.weekday())).isoformat()
    groups = defaultdict(list)
    shown_weeks = {"current": weeks[:2], "previous": weeks[1:2], "four": weeks}.get(period, weeks[:2])
    for row in posts:
        if (row["week"] in shown_weeks and brand in ("all", row["brand"]) and network in ("all", row["network"])
                and form in ("all", row["format"]) and (experiment == "all" or experiment in row["experiments"]
                                                         or (experiment == "untagged" and not row["experiments"]))):
            groups[row["week"]].append(row)
    selected = {"previous": weeks[1:2], "four": weeks}.get(period, weeks[:1])
    return {"updated_at": updated.isoformat() if updated else None, "metrics_state": metrics_state,
            "publications_state": publications_state, "weeks": weeks,
            "experiments": sorted({tag for row in posts for tag in row["experiments"]}),
            "brands": [_brand_card(name, posts, selected, weeks[0]) for name in BRANDS],
            "groups": [{"start": week, "posts": groups[week],
                        "totals": {key: _summarize(groups[week], key) for key in METRIC_KEYS}}
                       for week in shown_weeks if groups[week]]}
