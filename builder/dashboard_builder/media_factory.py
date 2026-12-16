"""Content Factory data layer for Command Center «Медиа» (SQLite + collectors + median math).

Stores per-platform publication snapshots in SQLite outside git:
  ~/.agent-bridge/content-factory/content-factory.db   (overridable via CONTENT_FACTORY_DB)

Strict invariants:
- Views/impressions are never summed across platforms; medians are per platform.
- Only ``published`` items with ``views > 0`` enter the platform median.
- Score is ``log2(v / m)``; delta is ``latest.views - previous.views``.
"""
from __future__ import annotations

import csv
import fcntl
import html
import io
import json
import math
import os
import re
import sqlite3
import stat
import threading
import urllib.error
import urllib.request
import uuid
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

DEFAULT_TELEGRAM_URL = "https://t.me/s/technoosingularity"
ART_X_PLATFORM = "x_art"
AI_INSTAGRAM_PLATFORM = "instagram_ai"
PLATFORMS = (
    ("telegram", "Telegram", "@technoosingularity", "просмотры", 1),
    ("linkedin", "LinkedIn", "GRACHEV AI STUDIO", "показы", 2),
    ("x", "X", "@technoosingularity", "просмотры", 3),
    ("instagram", "Instagram", "", "просмотры", 4),
    (ART_X_PLATFORM, "X · Art Euphoria", "@arteuphoriaclub", "просмотры", 5),
    (AI_INSTAGRAM_PLATFORM, "Instagram · AI Singularity", "@ai_singularitinst", "просмотры", 6),
)
MAX_POST_TEXT = 4096  # a whole Telegram post: the owner reads it in «Медиа»
_COLLECT_LOCK = threading.Lock()
_CAROUSEL_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_CAROUSEL_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_CAROUSEL_MAX_BYTES = 6 * 1024 * 1024
_SAFE_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)
_TELEGRAM_IMAGE_URL_RE = re.compile(
    r"https://cdn[0-9]+\.telesco\.pe/[a-z0-9._~:/?@!$&()*+,;=%-]+",
    re.IGNORECASE | re.ASCII,
)
_BACKGROUND_IMAGE_RE = re.compile(
    r"""(?:^|;)\s*background-image\s*:\s*url\(\s*(?:'([^']*)'|"([^"]*)"|([^'"()\s]+))\s*\)""",
    re.IGNORECASE,
)
_MAX_SAFE_INT = (1 << 53) - 1
_TRACKING_QUERY_KEYS = frozenset({
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref_src", "ref_url",
    "trk", "trkinfo", "trackingid", "rcm", "lipi",
})


class FactoryError(ValueError):
    """Client/input validation error mapped to HTTP 400/404/409."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def default_db_path() -> Path:
    custom = os.environ.get("CONTENT_FACTORY_DB", "").strip()
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".agent-bridge" / "content-factory" / "content-factory.db"


def default_corp_media_dir() -> Path:
    custom = os.environ.get("CORP_MEDIA_DIR", "").strip()
    if custom:
        return Path(custom).expanduser()
    for candidate in (Path.home() / "HQ" / "corp-media", Path.home() / "HQ-shtab" / "corp-media"):
        if candidate.exists():
            return candidate
    return Path.home() / "HQ" / "corp-media"


def open_db(db_path: Path | str | None = None) -> sqlite3.Connection:
    target = str(db_path) if db_path is not None else str(default_db_path())
    if target != ":memory:":
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if target != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS platforms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            handle TEXT NOT NULL,
            metric_label TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS chains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            topic TEXT,
            date TEXT,
            brief_path TEXT,
            status TEXT,
            doors TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
        );
        CREATE TABLE IF NOT EXISTS chain_materials (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chain_id INTEGER NOT NULL REFERENCES chains(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            path TEXT NOT NULL,
            title TEXT NOT NULL,
            UNIQUE(chain_id, path)
        );
        CREATE TABLE IF NOT EXISTS publications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform_id INTEGER NOT NULL REFERENCES platforms(id),
            chain_id INTEGER REFERENCES chains(id) ON DELETE SET NULL,
            external_id TEXT NOT NULL,
            title TEXT NOT NULL,
            format TEXT NOT NULL DEFAULT 'пост',
            url TEXT,
            published_at TEXT,
            source_kind TEXT NOT NULL DEFAULT 'manual',
            status TEXT NOT NULL DEFAULT 'published',
            excerpt TEXT,
            links_json TEXT,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
            UNIQUE(platform_id, external_id)
        );
        CREATE TABLE IF NOT EXISTS publication_candidates (
            publication_id INTEGER PRIMARY KEY REFERENCES publications(id) ON DELETE CASCADE,
            candidate_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS telegram_post_images (
            publication_id INTEGER PRIMARY KEY REFERENCES publications(id) ON DELETE CASCADE,
            thumbnail_url TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS metric_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            publication_id INTEGER NOT NULL REFERENCES publications(id) ON DELETE CASCADE,
            captured_at TEXT NOT NULL,
            views INTEGER,
            likes INTEGER,
            comments INTEGER,
            reposts INTEGER,
            collector_run_id INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_snap_pub ON metric_snapshots(publication_id, captured_at, id);
        CREATE TABLE IF NOT EXISTS collector_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            sources_json TEXT NOT NULL DEFAULT '{}',
            items_added INTEGER NOT NULL DEFAULT 0,
            snapshots_added INTEGER NOT NULL DEFAULT 0,
            error_text TEXT
        );
        """
    )
    conn.executemany(
        """
        INSERT INTO platforms (slug, name, handle, metric_label, sort_order)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(slug) DO UPDATE SET
            name = excluded.name,
            handle = excluded.handle,
            metric_label = excluded.metric_label,
            sort_order = excluded.sort_order
        """,
        PLATFORMS,
    )
    conn.commit()


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def calc_median(values: list[float | int | None]) -> float | None:
    nums = sorted(float(v) for v in values if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0)
    if not nums:
        return None
    mid = len(nums) // 2
    if len(nums) % 2 == 1:
        return nums[mid]
    return (nums[mid - 1] + nums[mid]) / 2.0


def calc_deviation(views: int | None, median_value: float | None) -> dict:
    if views is None or median_value is None or views <= 0 or median_value <= 0:
        return {"ratio": None, "log2Score": None, "bar": 0.0}
    ratio = views / median_value
    score = math.log2(ratio)
    bar = max(-1.0, min(1.0, score / 3.0))
    return {"ratio": ratio, "log2Score": score, "bar": bar}


def safe_http_url(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not _SAFE_URL_RE.match(s):
        return None
    return s


def _canon_url(raw: object) -> str | None:
    safe = safe_http_url(raw)
    if not safe:
        return None
    parts = urlsplit(safe)
    host = parts.netloc.lower()
    if host == "linkedin.com":
        host = "www.linkedin.com"
    path = parts.path or "/"
    if host in ("t.me", "telegram.me") and path.startswith("/s/"):
        path = path[2:]
    if len(path) > 1:
        path = path.rstrip("/")
    if host == "www.linkedin.com" and path.startswith(("/posts/", "/feed/update/")):
        query = ""
    elif parts.query:
        kept = [
            (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_KEYS
        ]
        query = urlencode(kept, doseq=True)
    else:
        query = ""
    return urlunsplit((parts.scheme.lower(), host, path, query, ""))


def _opt_int(value: object, name: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise FactoryError(400, f"Поле {name} должно быть неотрицательным целым числом")
    if value < 0 or value > _MAX_SAFE_INT:
        raise FactoryError(400, f"Поле {name} должно быть неотрицательным целым числом")
    return value


def _opt_iso(value: object, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise FactoryError(400, f"Поле {name}: неверная дата")
    raw = value.strip()
    try:
        if raw.endswith("Z"):
            dt = datetime.fromisoformat(raw[:-1] + "+00:00")
        else:
            dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise FactoryError(400, f"Поле {name}: неверная дата") from None


def _norm_search(text: str | None) -> str:
    return (text or "").casefold().replace("ё", "е").strip()


def _platform_id(conn: sqlite3.Connection, slug: str) -> int:
    row = conn.execute("SELECT id FROM platforms WHERE slug = ?", (slug,)).fetchone()
    if not row:
        raise FactoryError(400, f"Неизвестная площадка: {slug}")
    return int(row["id"])


def upsert_chain(
    conn: sqlite3.Connection,
    *,
    slug: str,
    title: str,
    topic: str | None = None,
    date: str | None = None,
    brief_path: str | None = None,
    status: str | None = None,
    doors: str | None = None,
) -> int:
    conn.execute(
        """
        INSERT INTO chains (slug, title, topic, date, brief_path, status, doors)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(slug) DO UPDATE SET
            title = excluded.title,
            topic = COALESCE(excluded.topic, chains.topic),
            date = COALESCE(excluded.date, chains.date),
            brief_path = COALESCE(excluded.brief_path, chains.brief_path),
            status = COALESCE(excluded.status, chains.status),
            doors = COALESCE(excluded.doors, chains.doors)
        """,
        (slug, title, topic, date, brief_path, status, doors),
    )
    row = conn.execute("SELECT id FROM chains WHERE slug = ?", (slug,)).fetchone()
    return int(row["id"])


def upsert_material(conn: sqlite3.Connection, chain_id: int, *, kind: str, path: str, title: str) -> None:
    conn.execute(
        """
        INSERT INTO chain_materials (chain_id, kind, path, title)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(chain_id, path) DO UPDATE SET kind = excluded.kind, title = excluded.title
        """,
        (chain_id, kind, path, title),
    )


def _upsert_publication_in_tx(conn: sqlite3.Connection, payload: dict) -> tuple[int, bool]:
    platform = payload.get("platform")
    title = payload.get("title")
    if not isinstance(platform, str) or not platform.strip():
        raise FactoryError(400, "Нужно поле platform")
    if not isinstance(title, str) or not title.strip():
        raise FactoryError(400, "Нужно поле title")
    pid = _platform_id(conn, platform.strip())
    external_id = payload.get("external_id")
    if external_id is not None and not isinstance(external_id, str):
        raise FactoryError(400, "Поле external_id должно быть строкой")
    url = payload.get("url")
    if url is not None and not isinstance(url, str):
        raise FactoryError(400, "Поле url должно быть строкой")
    canon_url = _canon_url(url)
    tg_match = re.match(r"^https?://(?:t\.me|telegram\.me)/(?:s/)?([^/?#]+/\d+)$", canon_url or "", re.I)
    ext = (external_id or "").strip() or (tg_match.group(1) if platform.strip() == "telegram" and tg_match else "") or (url or "").strip() or f"manual:{now_iso()}:{os.urandom(3).hex()}"
    fmt = payload.get("format") if isinstance(payload.get("format"), str) and payload.get("format") else "пост"
    source_kind = payload.get("source_kind") if isinstance(payload.get("source_kind"), str) and payload.get("source_kind") else "manual"
    status = payload.get("status") if isinstance(payload.get("status"), str) and payload.get("status") else "published"
    excerpt = payload.get("excerpt") if isinstance(payload.get("excerpt"), str) else None
    published_at = _opt_iso(payload.get("published_at"), "published_at")

    links = payload.get("links")
    if links is not None:
        if not isinstance(links, list) or not all(isinstance(x, str) for x in links):
            raise FactoryError(400, "Поле links должно быть массивом строк")
        links_json = json.dumps(links, ensure_ascii=False)
    else:
        links_json = None

    chain_id = payload.get("chain_id")
    if chain_id is not None:
        if isinstance(chain_id, bool) or not isinstance(chain_id, int) or chain_id <= 0 or chain_id > _MAX_SAFE_INT:
            raise FactoryError(400, "Поле chain_id должно быть целым числом")
        if not conn.execute("SELECT 1 FROM chains WHERE id = ?", (chain_id,)).fetchone():
            raise FactoryError(404, f"Цепочка {chain_id} не найдена")
    elif isinstance(payload.get("chain_slug"), str) and payload["chain_slug"].strip():
        row = conn.execute("SELECT id FROM chains WHERE slug = ?", (payload["chain_slug"].strip(),)).fetchone()
        chain_id = int(row["id"]) if row else None

    existing = conn.execute(
        "SELECT id, source_kind FROM publications WHERE platform_id = ? AND external_id = ?",
        (pid, ext),
    ).fetchone()
    if not existing and canon_url:
        social_key = _social_post_key(platform, url)
        for cand in conn.execute(
            "SELECT id, url, source_kind FROM publications WHERE platform_id = ? AND url IS NOT NULL ORDER BY id",
            (pid,),
        ).fetchall():
            if _canon_url(cand["url"]) == canon_url or (
                social_key and _social_post_key(platform, cand["url"]) == social_key
            ):
                existing = cand
                break
    title_clean = title.strip()[:300]
    if existing:
        pub_id = int(existing["id"])
        next_source = existing["source_kind"] if source_kind == "manual" and existing["source_kind"] else source_kind
        conn.execute(
            """
            UPDATE publications SET
                title = ?, format = ?, url = COALESCE(?, url),
                published_at = COALESCE(?, published_at),
                source_kind = ?, status = ?,
                excerpt = COALESCE(?, excerpt),
                links_json = COALESCE(?, links_json),
                chain_id = COALESCE(?, chain_id)
            WHERE id = ?
            """,
            (title_clean, fmt, url, published_at, next_source, status, excerpt, links_json, chain_id, pub_id),
        )
        return pub_id, False

    cur = conn.execute(
        """
        INSERT INTO publications (platform_id, chain_id, external_id, title, format, url, published_at, source_kind, status, excerpt, links_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (pid, chain_id, ext, title_clean, fmt, url, published_at, source_kind, status, excerpt, links_json),
    )
    return int(cur.lastrowid), True


def _add_snapshot_in_tx(conn: sqlite3.Connection, payload: dict) -> int:
    raw_id = payload.get("publication_id")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0 or raw_id > _MAX_SAFE_INT:
        raise FactoryError(400, "Нужно поле publication_id")
    exists = conn.execute("SELECT 1 FROM publications WHERE id = ?", (raw_id,)).fetchone()
    if not exists:
        raise FactoryError(404, f"Публикация {raw_id} не найдена")
    views = _opt_int(payload.get("views"), "views")
    likes = _opt_int(payload.get("likes"), "likes")
    comments = _opt_int(payload.get("comments"), "comments")
    reposts = _opt_int(payload.get("reposts"), "reposts")
    if views is None and likes is None and comments is None and reposts is None:
        raise FactoryError(400, "Срез пустой: укажите хотя бы views")
    captured_at = _opt_iso(payload.get("captured_at"), "captured_at") or now_iso()
    run_id = payload.get("collector_run_id")
    cur = conn.execute(
        """
        INSERT INTO metric_snapshots (publication_id, captured_at, views, likes, comments, reposts, collector_run_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (raw_id, captured_at, views, likes, comments, reposts, run_id),
    )
    return int(cur.lastrowid)


def add_snapshot(body: dict, *, db_path: Path | str | None = None) -> dict:
    if not isinstance(body, dict):
        raise FactoryError(400, "Тело запроса должно быть JSON-объектом")
    conn = open_db(db_path)
    try:
        with conn:
            snap_id = _add_snapshot_in_tx(conn, body)
        return {"id": snap_id}
    finally:
        conn.close()


def create_publication(body: dict, *, db_path: Path | str | None = None) -> dict:
    if not isinstance(body, dict):
        raise FactoryError(400, "Тело запроса должно быть JSON-объектом")
    metric_keys = ("views", "likes", "comments", "reposts")
    wants_snap = any(body.get(k) not in (None, "") for k in metric_keys)
    # Pre-validate metrics before opening/committing transaction
    parsed_metrics = {k: _opt_int(body.get(k), k) for k in metric_keys}
    captured_at = _opt_iso(body.get("captured_at"), "captured_at")
    conn = open_db(db_path)
    try:
        with conn:
            pub_id, created = _upsert_publication_in_tx(conn, body)
            snap_id = None
            if wants_snap:
                snap_id = _add_snapshot_in_tx(conn, {"publication_id": pub_id, "captured_at": captured_at, **parsed_metrics})
        return {"id": pub_id, "created": created, "snapshot_id": snap_id}
    finally:
        conn.close()


def _parse_views_token(raw: str | None) -> int | None:
    if not raw:
        return None
    s = raw.strip().replace("\xa0", "").replace(" ", "").upper()
    m = re.match(r"^(\d+(?:[.,]\d+)?)([KM])?$", s)
    if not m:
        return None
    num = float(m.group(1).replace(",", "."))
    mult = {"K": 1_000, "M": 1_000_000}.get(m.group(2) or "", 1)
    return int(round(num * mult))


def _strip_tags(fragment: str) -> str:
    txt = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    txt = re.sub(r"</(?:p|div|li|blockquote|h[1-6])>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = html.unescape(txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _telegram_image_url(value: str | None) -> str | None:
    if value and len(value) <= 2048 and _TELEGRAM_IMAGE_URL_RE.fullmatch(value):
        return value
    return None


class _TelegramPostImages(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.photo: str | None = None
        self.preview: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        is_photo = "tgme_widget_message_photo_wrap" in classes
        if not is_photo and "link_preview_image" not in classes:
            return
        match = _BACKGROUND_IMAGE_RE.search(attributes.get("style") or "")
        if match:
            url = _telegram_image_url(next(value for value in match.groups() if value is not None))
            if is_photo:
                self.photo = self.photo or url
            else:
                self.preview = self.preview or url


def parse_telegram_html(page_html: str) -> dict:
    posts: list[dict] = []
    warnings: list[str] = []
    blocks = re.split(r'(?=<div class="tgme_widget_message_wrap\b)', page_html)
    min_id: int | None = None
    for block in blocks:
        m_id = re.search(r'data-post="([^"]+)"', block)
        if not m_id:
            continue
        ext = m_id.group(1)
        m_num = re.search(r"/(\d+)$", ext)
        if m_num:
            num_id = int(m_num.group(1))
            if min_id is None or num_id < min_id:
                min_id = num_id
        if "service_message" in block:
            continue
        m_dt = re.search(r'<time[^>]+datetime="([^"]+)"', block)
        if not m_dt:
            continue
        try:
            pub_iso = _opt_iso(m_dt.group(1), "published_at")
        except FactoryError:
            warnings.append(f"t.me: пропущен {ext} — неверная дата")
            continue
        m_views = re.search(r'class="tgme_widget_message_views"[^>]*>([^<]+)<', block)
        views = _parse_views_token(m_views.group(1) if m_views else None)
        m_text = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>([\s\S]*?)</div>\s*(?:<div class="tgme_widget_message_|<span class="tgme_widget_message_)', block)
        raw_text = m_text.group(1) if m_text else ""
        links = [u for u in re.findall(r'href="(https?://[^"]+)"', raw_text) if "t.me/" not in u or "/s/" not in u]
        clean = _strip_tags(raw_text)
        lines = clean.splitlines()
        title = (lines[0] if lines else ext)[:240]
        # A long first paragraph does not fit the title, so the text keeps it whole.
        excerpt = "\n".join(lines if lines and len(lines[0]) > 240 else lines[1:])[:MAX_POST_TEXT]
        has_media = bool(re.search(r"tgme_widget_message_(?:photo|video|document)", block))
        fmt = "ссылка" if links else ("медиа" if has_media else "пост")
        images = _TelegramPostImages()
        images.feed(block)
        posts.append(
            {
                "external_id": ext,
                "url": f"https://t.me/{ext}",
                "published_at": pub_iso,
                "views": views,
                "title": title,
                "excerpt": excerpt,
                "format": fmt,
                "links": links,
                "thumbnail_url": images.photo or images.preview,
            }
        )
    return {"posts": posts, "warnings": warnings, "before": min_id}


def fetch_telegram_channel(
    base_url: str = DEFAULT_TELEGRAM_URL,
    *,
    pages: int = 2,
    opener: Callable[[str], str] | None = None,
) -> dict:
    def _default_get(u: str) -> str:
        req = urllib.request.Request(u, headers={"User-Agent": "ContentFactory/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.read().decode("utf-8", errors="replace")

    getter = opener or _default_get
    seen: dict[str, dict] = {}
    warnings: list[str] = []
    before: int | None = None
    for page_idx in range(max(1, min(pages, 10))):
        target = base_url if before is None else f"{base_url}?before={before}"
        page_html = getter(target)
        parsed = parse_telegram_html(page_html)
        warnings.extend(parsed["warnings"])
        for p in parsed["posts"]:
            seen[p["external_id"]] = p
        if not parsed["before"] or parsed["before"] == before:
            break
        before = parsed["before"]
    return {"posts": list(seen.values()), "warnings": warnings}


def _is_inside(root: str, child: str) -> bool:
    rel = os.path.relpath(child, root)
    return rel != "." and rel != "" and not rel.startswith("..") and not os.path.isabs(rel)


def parse_corp_media(corp_dir: Path | str | None = None) -> dict:
    base = Path(corp_dir) if corp_dir is not None else default_corp_media_dir()
    warnings: list[str] = []
    if not base.exists():
        return {"chains": [], "warnings": [f"corp-media не найден: {base}"]}
    root = os.path.realpath(base)

    def safe_read(rel: str) -> str | None:
        lexical = os.path.abspath(os.path.join(root, rel))
        if not _is_inside(root, lexical):
            warnings.append(f"путь вне corp-media пропущен: {rel}")
            return None
        real = os.path.realpath(lexical)
        if not _is_inside(root, real):
            warnings.append(f"путь вне corp-media пропущен: {rel}")
            return None
        try:
            return Path(real).read_text(encoding="utf-8")
        except OSError:
            return None

    def list_md(sub: str) -> list[str]:
        lexical = os.path.abspath(os.path.join(root, sub))
        if not _is_inside(root, lexical):
            warnings.append(f"путь вне corp-media пропущен: {sub}")
            return []
        real = os.path.realpath(lexical)
        if not _is_inside(root, real):
            warnings.append(f"путь вне corp-media пропущен: {sub}")
            return []
        try:
            return sorted(f for f in os.listdir(real) if f.endswith(".md"))
        except OSError:
            return []

    def heading(md: str | None) -> str | None:
        if not md:
            return None
        m = re.search(r"^#\s+(.+)$", md, re.M)
        if not m:
            return None
        return re.sub(r"^(?:Бриф|Черновик)\s*[:·]\s*", "", m.group(1).strip())

    def field(md: str | None, name: str) -> str | None:
        if not md:
            return None
        m = re.search(rf"\*\*{re.escape(name)}:\*\*\s*(.+)", md)
        return m.group(1).strip() if m else None

    def parse_tables(md: str) -> list[dict]:
        out: list[dict] = []
        section = ""
        cur: dict | None = None
        for line in md.splitlines():
            s = line.strip()
            mh = re.match(r"^#{1,6}\s+(.*)$", s)
            if mh:
                section = mh.group(1).strip()
            if s.startswith("|"):
                cells = [c.strip() for c in s.strip("|").split("|")]
                if cur is None:
                    cur = {"section": section, "header": cells, "rows": []}
                    out.append(cur)
                elif not all(re.match(r"^:?-{2,}:?$", c) for c in cells):
                    cur["rows"].append(cells)
            else:
                cur = None
        return out

    index_md = safe_read("INDEX.md")
    schedule_md = safe_read("drafts/ready/SCHEDULE.md")
    chains: list[dict] = []
    by_slug: dict[str, dict] = {}
    tables = parse_tables(index_md) if index_md else []

    for t in tables:
        hdr = [h.lower() for h in t["header"]]
        if "бриф" not in hdr:
            continue
        i_brief = hdr.index("бриф")
        i_date = hdr.index("дата") if "дата" in hdr else -1
        i_draft = hdr.index("черновик") if "черновик" in hdr else -1
        i_status = hdr.index("статус") if "статус" in hdr else -1
        i_door = next((i for i, h in enumerate(hdr) if h in ("дверь", "куда")), -1)
        for r in t["rows"]:
            if i_brief >= len(r):
                continue
            brief_rel = r[i_brief].replace("`", "").strip()
            if not brief_rel:
                continue
            brief_md = safe_read(brief_rel)
            draft_rel = r[i_draft].replace("`", "").strip() if 0 <= i_draft < len(r) else ""
            draft_md = safe_read(draft_rel) if draft_rel else None
            # Reject external paths completely if outside corp-media
            if brief_md is None and not _is_inside(root, os.path.realpath(os.path.abspath(os.path.join(root, brief_rel)))):
                continue
            slug = Path(brief_rel).stem
            chain = {
                "slug": slug,
                "title": heading(brief_md) or slug,
                "topic": field(brief_md, "Мысль"),
                "date": r[i_date] if 0 <= i_date < len(r) and r[i_date] else None,
                "brief_path": brief_rel,
                "status": r[i_status] if 0 <= i_status < len(r) and r[i_status] else None,
                "doors": r[i_door] if 0 <= i_door < len(r) and r[i_door] else None,
                "materials": [],
                "publications": [],
            }
            if brief_md:
                chain["materials"].append({"kind": "бриф", "path": brief_rel, "title": heading(brief_md) or brief_rel})
            if draft_rel and draft_md:
                chain["materials"].append({"kind": "черновик", "path": draft_rel, "title": heading(draft_md) or draft_rel})
            chains.append(chain)
            by_slug[slug] = chain

    for fname in list_md("briefs"):
        slug = Path(fname).stem
        if slug in by_slug:
            continue
        rel = f"briefs/{fname}"
        md = safe_read(rel)
        if md is None:
            continue
        m_date = re.match(r"^(\d{4}-\d{2}-\d{2})", slug)
        chain = {
            "slug": slug,
            "title": heading(md) or slug,
            "topic": field(md, "Мысль"),
            "date": m_date.group(1) if m_date else None,
            "brief_path": rel,
            "status": "бриф",
            "doors": field(md, "Дверь"),
            "materials": [{"kind": "бриф", "path": rel, "title": heading(md) or rel}],
            "publications": [],
        }
        draft_rel = f"drafts/{fname}"
        draft_md = safe_read(draft_rel)
        if draft_md:
            chain["materials"].append({"kind": "черновик", "path": draft_rel, "title": heading(draft_md) or draft_rel})
        chains.append(chain)
        by_slug[slug] = chain

    link_by_file: dict[str, str] = {}
    if schedule_md:
        for t in parse_tables(schedule_md):
            hdr = [h.lower() for h in t["header"]]
            if "файл" in hdr and "ссылка" in hdr:
                i_f, i_l = hdr.index("файл"), hdr.index("ссылка")
                for r in t["rows"]:
                    if i_f < len(r) and i_l < len(r) and r[i_l].startswith(("http://", "https://")):
                        link_by_file[Path(r[i_f]).name] = r[i_l]

    queue_table = next(
        (t for t in tables if any("файл" in h.lower() for h in t["header"]) and any("время" in h.lower() for h in t["header"])),
        None,
    )
    if queue_table:
        hdr = [h.lower() for h in queue_table["header"]]
        i_file = hdr.index("файл")
        i_where = hdr.index("куда") if "куда" in hdr else -1
        i_id = hdr.index("id") if "id" in hdr else -1
        i_state = next((i for i, h in enumerate(hdr) if h in ("состояние", "статус")), -1)
        for r in queue_table["rows"]:
            if i_file >= len(r):
                continue
            file_rel = re.sub(r"\s*\(.*\)\s*$", "", r[i_file].replace("`", "")).strip()
            base_name = Path(file_rel).name
            m_key = re.match(r"^\d+-(tg|li|x)-(.+?)\.(?:txt|md)$", base_name, re.I)
            plat = {"tg": "telegram", "li": "linkedin", "x": "x"}.get(m_key.group(1).lower(), None) if m_key else None
            if not plat and 0 <= i_where < len(r):
                w = r[i_where].lower()
                plat = "telegram" if "tg" in w else ("linkedin" if "linkedin" in w else ("x" if w == "x" else None))
            if not plat:
                continue
            key = m_key.group(2) if m_key else Path(base_name).stem
            chain = next((c for c in chains if key in c["slug"]), None)
            if not chain:
                continue
            text = safe_read(file_rel)
            lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
            ext_id = f"corp-media:{r[i_id]}" if 0 <= i_id < len(r) and r[i_id] else f"corp-media:{key}-{plat}"
            state_raw = r[i_state].lower() if 0 <= i_state < len(r) else ""
            status = "published" if "publish" in state_raw or "опубликов" in state_raw else ("queued (Buffer)" if "buffer" in state_raw or "queued" in state_raw else "scheduled")
            chain["publications"].append(
                {
                    "platform": plat,
                    "external_id": ext_id,
                    "title": (lines[0] if lines else chain["title"])[:240],
                    "status": status,
                    "url": link_by_file.get(base_name),
                    "excerpt": "\n".join(lines if lines and len(lines[0]) > 240 else lines[1:])[:MAX_POST_TEXT],
                    "file": file_rel,
                }
            )
            if text and not any(m["path"] == file_rel for m in chain["materials"]):
                chain["materials"].append({"kind": "готовый текст", "path": file_rel, "title": (lines[0] if lines else base_name)[:90]})

    return {"chains": chains, "warnings": warnings}


def _social_post_key(platform: str, url: object) -> str | None:
    safe = safe_http_url(url)
    if not safe:
        return None
    try:
        parts = urlsplit(safe)
    except ValueError:
        return None
    host = parts.netloc.lower()
    path = unquote(parts.path).rstrip("/")
    if platform in ("x", ART_X_PLATFORM) and host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}:
        match = re.fullmatch(r"/(?:[A-Za-z0-9_]+/status|i/web/status)/([0-9]+)", path)
        return match[1] if match else None
    if platform in ("instagram", AI_INSTAGRAM_PLATFORM) and host in {"instagram.com", "www.instagram.com"}:
        match = re.fullmatch(r"/(?:[A-Za-z0-9._]+/)?(?:p|reel)/([A-Za-z0-9_-]+)", path)
        return match[1] if match else None
    if platform != "linkedin" or host not in {"www.linkedin.com", "linkedin.com"}:
        return None
    match = re.fullmatch(r"/feed/update/urn:li:((?:activity|share|ugcPost):[0-9]+)", path)
    if match:
        return match[1]
    if re.fullmatch(r"/posts/[^/]+", path):
        activity = re.search(r"-activity-([0-9]+)(?:-|$)", path)
        return f"activity:{activity[1]}" if activity else path
    return None


def _import_post_metrics(
    conn: sqlite3.Connection, platform: str, rows: list, run_id: int, *, provider: str
) -> tuple[int, int]:
    platform_id = _platform_id(conn, platform)
    existing = {}
    for candidate in conn.execute(
        "SELECT id, url FROM publications WHERE platform_id = ? AND url IS NOT NULL ORDER BY id",
        (platform_id,),
    ):
        key = _social_post_key(platform, candidate["url"])
        if key:
            existing.setdefault(key, candidate["id"])
    added = snapshots = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = row.get("url")
        key = _social_post_key(platform, url)
        title = row.get("title")
        if key is None or not isinstance(title, str) or not title.strip():
            continue
        try:
            views = _opt_int(row.get("views"), "views")
            published_at = _opt_iso(row.get("published_at"), "published_at")
            captured_at = _opt_iso(row.get("captured_at"), "captured_at")
        except (FactoryError, OverflowError):
            continue
        if views is None or not published_at or not captured_at or captured_at < published_at:
            continue
        pub_id = existing.get(key)
        if pub_id is None:
            pub_id, created = _upsert_publication_in_tx(conn, {
                "platform": platform,
                "external_id": f"{provider}:{key}",
                "url": url,
                "title": title,
                "published_at": published_at,
                "status": "published",
                "source_kind": provider,
            })
            added += int(created)
            existing[key] = pub_id
        else:
            conn.execute(
                """UPDATE publications SET published_at = ?, status = 'published'
                   WHERE id = ? AND (published_at IS NULL OR status != 'published')""",
                (published_at, pub_id),
            )
        candidate = _news_candidate_id(platform, f"linkedin:{row.get('candidate_id')}")
        if candidate:
            conn.execute(
                """INSERT INTO publication_candidates (publication_id, candidate_id) VALUES (?, ?)
                   ON CONFLICT(publication_id) DO UPDATE SET candidate_id = excluded.candidate_id""",
                (pub_id, candidate),
            )
        if conn.execute(
            """SELECT 1 FROM metric_snapshots WHERE publication_id = ? AND captured_at = ?
               AND collector_run_id IS NOT NULL""",
            (pub_id, captured_at),
        ).fetchone():
            continue
        _add_snapshot_in_tx(conn, {
            "publication_id": pub_id,
            "captured_at": captured_at,
            "views": views,
            "collector_run_id": run_id,
        })
        snapshots += 1
    return added, snapshots


def _collect_post_metrics(conn: sqlite3.Connection, bundle: dict, run_id: int) -> tuple[dict, int, int]:
    if isinstance(bundle, dict) and bundle.get("state") == "not_configured":
        return {"status": "skipped", "reason": "not_configured"}, 0, 0
    if not isinstance(bundle, dict) or bundle.get("state") != "ready" or not isinstance(bundle.get("platforms"), dict):
        return {"status": "error", "reason": "unavailable"}, 0, 0
    platforms = {}
    items = snapshots = 0
    for platform in ("linkedin", "x"):
        payload = bundle["platforms"].get(platform)
        if not isinstance(payload, dict):
            platforms[platform] = {"status": "error", "reason": "unavailable"}
            continue
        if payload.get("state") == "not_configured":
            platforms[platform] = {"status": "skipped", "reason": "not_configured"}
            continue
        rows = payload.get("posts")
        if payload.get("state") != "ready" or not isinstance(rows, list):
            platforms[platform] = {"status": "error", "reason": "unavailable"}
            continue
        provider = "fxtwitter" if platform == "x" and payload.get("provider") == "fxtwitter" else "buffer"
        try:
            with conn:
                added, measured = _import_post_metrics(conn, platform, rows, run_id, provider=provider)
        except sqlite3.Error:
            platforms[platform] = {"status": "error", "reason": "storage_error"}
            continue
        items += added
        snapshots += measured
        platforms[platform] = {"status": "ok", "items": added, "snapshots": measured, "provider": provider}
    states = {info["status"] for info in platforms.values()}
    if "error" in states:
        status = "partial" if "ok" in states else "error"
    else:
        status = "ok" if "ok" in states else "skipped"
    return {"status": status, "platforms": platforms}, items, snapshots


def collect(
    *,
    pages: int = 2,
    db_path: Path | str | None = None,
    corp_media_dir: Path | str | None = None,
    telegram_url: str = DEFAULT_TELEGRAM_URL,
    tg_opener: Callable[[str], str] | None = None,
    news_overview_fn: Callable[[], dict] | None = None,
    post_metrics_fn: Callable[[], dict] | None = None,
) -> dict:
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 1 or pages > 10:
        raise FactoryError(400, "Поле pages должно быть целым числом от 1 до 10")
    if not _COLLECT_LOCK.acquire(blocking=False):
        raise FactoryError(409, "Сбор уже идёт")
    lock_fd: int | None = None
    conn: sqlite3.Connection | None = None
    try:
        resolved_db = str(db_path) if db_path is not None else str(default_db_path())
        if resolved_db != ":memory:":
            lock_path = Path(resolved_db).with_suffix(".collect.lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                raise FactoryError(409, "Сбор уже идёт") from None
            except BaseException:
                os.close(fd)
                raise
            lock_fd = fd
        conn = open_db(db_path)
        started_at = now_iso()
        cur = conn.execute(
            "INSERT INTO collector_runs (started_at, status, sources_json) VALUES (?, 'running', '{}')",
            (started_at,),
        )
        run_id = int(cur.lastrowid)
        conn.commit()
        sources: dict[str, dict] = {}
        items_added = 0
        snaps_added = 0
        errors: list[str] = []

        # 1. corp-media (read-only)
        try:
            cm = parse_corp_media(corp_media_dir)
            cm_items = 0
            with conn:
                for ch in cm["chains"]:
                    cid = upsert_chain(
                        conn,
                        slug=ch["slug"],
                        title=ch["title"],
                        topic=ch["topic"],
                        date=ch["date"],
                        brief_path=ch["brief_path"],
                        status=ch["status"],
                        doors=ch["doors"],
                    )
                    for m in ch["materials"]:
                        upsert_material(conn, cid, kind=m["kind"], path=m["path"], title=m["title"])
                    for pub in ch["publications"]:
                        _, created = _upsert_publication_in_tx(
                            conn,
                            {
                                "platform": pub["platform"],
                                "external_id": pub["external_id"],
                                "title": pub["title"],
                                "format": "пост",
                                "url": pub["url"],
                                "source_kind": "corp-media",
                                "status": pub["status"],
                                "excerpt": pub["excerpt"],
                                "chain_id": cid,
                            },
                        )
                        if created:
                            cm_items += 1
            items_added += cm_items
            sources["corp-media"] = {"status": "ok", "chains": len(cm["chains"]), "warnings": cm["warnings"]}
        except Exception as exc:
            errors.append(f"corp-media: {exc}")
            sources["corp-media"] = {"status": "error", "error": str(exc)}

        # 2. Telegram public feed
        try:
            tg = fetch_telegram_channel(telegram_url, pages=pages, opener=tg_opener)
            captured = now_iso()
            tg_items = 0
            tg_snaps = 0
            with conn:
                for p in tg["posts"]:
                    pub_id, created = _upsert_publication_in_tx(
                        conn,
                        {
                            "platform": "telegram",
                            "external_id": p["external_id"],
                            "title": p["title"],
                            "format": p["format"],
                            "url": p["url"],
                            "published_at": p["published_at"],
                            "source_kind": "telegram-live",
                            "status": "published",
                            "excerpt": p["excerpt"],
                            "links": p["links"],
                        },
                    )
                    if created:
                        tg_items += 1
                    if p.get("thumbnail_url"):
                        conn.execute(
                            """
                            INSERT INTO telegram_post_images (publication_id, thumbnail_url)
                            VALUES (?, ?)
                            ON CONFLICT(publication_id) DO UPDATE SET thumbnail_url = excluded.thumbnail_url
                            """,
                            (pub_id, p["thumbnail_url"]),
                        )
                    if p["views"] is not None:
                        _add_snapshot_in_tx(
                            conn,
                            {
                                "publication_id": pub_id,
                                "captured_at": captured,
                                "views": p["views"],
                                "collector_run_id": run_id,
                            },
                        )
                        tg_snaps += 1
            items_added += tg_items
            snaps_added += tg_snaps
            sources["telegram"] = {"status": "ok", "fetched": len(tg["posts"]), "snapshots": tg_snaps}
        except Exception as exc:
            errors.append(f"telegram: {exc}")
            sources["telegram"] = {"status": "error", "error": str(exc)}

        # 3. Optional Command Center / news-bot bridge (schedule.posts + today.queued + today.channel)
        try:
            if news_overview_fn is None:
                from . import media_linkedin
                news_overview_fn = media_linkedin.overview
            ov = news_overview_fn()
            if not isinstance(ov, dict) or ov.get("state") != "ready":
                sources["media-control"] = {"status": "skipped", "reason": str((ov or {}).get("state", "unavailable"))}
            else:
                schedule = ov.get("schedule") or {}
                today = ov.get("today") or {}
                # Merge schedule.posts and today.queued by id just like mediaRenderTrain()
                merged: dict[str, dict] = {}
                for raw in (schedule.get("posts") or []):
                    if not isinstance(raw, dict):
                        continue
                    key = str(raw.get("id") or raw.get("candidate_id") or raw.get("title") or "")
                    if key:
                        merged[key] = dict(raw)
                for raw in (today.get("queued") or []) + (today.get("queue") or []) + (today.get("sent") or []):
                    if not isinstance(raw, dict):
                        continue
                    key = str(raw.get("id") or raw.get("candidate_id") or raw.get("title") or "")
                    if not key:
                        continue
                    cur_item = merged.get(key)
                    if cur_item is None:
                        merged[key] = dict(raw)
                    else:
                        # schedule.posts owns state/due_at; today.queued only enriches missing fields (like text).
                        for k, v in raw.items():
                            if v not in (None, "") and cur_item.get(k) in (None, ""):
                                cur_item[k] = v

                mc_items = 0
                imported = 0
                with conn:
                    for key, item in merged.items():
                        title = str(item.get("title") or "").strip()
                        if not title:
                            continue
                        state_raw = str(item.get("state") or item.get("status") or "").lower()
                        pub_status = "published" if state_raw == "sent" else (
                            "queued (Buffer)" if state_raw == "queued" else (state_raw or "queued (Buffer)")
                        )
                        ext_raw = item.get("candidate_id") or item.get("id") or title[:40]
                        _, created = _upsert_publication_in_tx(
                            conn,
                            {
                                "platform": "linkedin",
                                "external_id": f"linkedin:{ext_raw}",
                                "title": title,
                                "format": "пост",
                                "url": item.get("linkedin_url") or item.get("url"),
                                "published_at": item.get("due_at") or item.get("sent_at"),
                                "source_kind": "news-bot",
                                "status": pub_status,
                                "excerpt": str(item.get("text") or "")[:MAX_POST_TEXT] or None,
                            },
                        )
                        if created:
                            mc_items += 1
                        imported += 1

                    for ch_item in (today.get("channel") or []):
                        if not isinstance(ch_item, dict):
                            continue
                        raw_text = str(ch_item.get("text") or "")
                        first_line = raw_text.splitlines()[0] if raw_text.splitlines() else ""
                        ch_title = str(ch_item.get("title") or first_line).strip()
                        if not ch_title:
                            continue
                        ch_state = str(ch_item.get("state") or "").lower()
                        ch_status = "published" if ch_state == "sent" else (ch_state or "scheduled")
                        ch_ext = f"tg-owner:{ch_item.get('id') or ch_title[:40]}"
                        _, created = _upsert_publication_in_tx(
                            conn,
                            {
                                "platform": "telegram",
                                "external_id": ch_ext,
                                "title": ch_title,
                                "format": "пост",
                                "url": ch_item.get("url"),
                                "published_at": ch_item.get("due_at"),
                                "source_kind": "news-bot",
                                "status": ch_status,
                                "excerpt": str(ch_item.get("text") or "")[:MAX_POST_TEXT] or None,
                            },
                        )
                        if created:
                            mc_items += 1
                        imported += 1
                items_added += mc_items
                sources["media-control"] = {"status": "ok", "imported": imported}
        except Exception as exc:
            errors.append(f"media-control: {exc}")
            sources["media-control"] = {"status": "error", "error": str(exc)}

        # 4. Optional read-only metrics from the same owner news service.
        try:
            if post_metrics_fn is None:
                from . import media_linkedin
                post_metrics_fn = media_linkedin.post_metrics
            metrics_source, metrics_items, metrics_snapshots = _collect_post_metrics(conn, post_metrics_fn(), run_id)
            items_added += metrics_items
            snaps_added += metrics_snapshots
        except Exception:
            metrics_source = {"status": "error", "reason": "unavailable"}
        sources["buffer-metrics"] = metrics_source
        if metrics_source["status"] in {"error", "partial"}:
            errors.append("buffer-metrics: unavailable")
        ok_count = sum(1 for s in sources.values() if s.get("status") in {"ok", "partial"})
        final_status = "ok" if not errors else ("partial" if ok_count > 0 else "error")
        finished_at = now_iso()
        conn.execute(
            """
            UPDATE collector_runs
            SET finished_at = ?, status = ?, sources_json = ?, items_added = ?, snapshots_added = ?, error_text = ?
            WHERE id = ?
            """,
            (finished_at, final_status, json.dumps(sources, ensure_ascii=False), items_added, snaps_added, "; ".join(errors) or None, run_id),
        )
        conn.commit()
        return {
            "run_id": run_id,
            "status": final_status,
            "sources": sources,
            "items_added": items_added,
            "snapshots_added": snaps_added,
            "error_text": "; ".join(errors) or None,
        }
    finally:
        try:
            if conn is not None:
                conn.close()
        finally:
            try:
                if lock_fd is not None:
                    try:
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    finally:
                        os.close(lock_fd)
            finally:
                _COLLECT_LOCK.release()


def _title_key(text: str | None) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", _norm_search(text)).split())


def _news_candidate_id(platform: str, external_id: str | None) -> str | None:
    """The news bot's post id behind a LinkedIn publication, so its picture can be shown."""
    if platform != "linkedin" or not isinstance(external_id, str) or not external_id.startswith("linkedin:"):
        return None
    try:
        return str(uuid.UUID(external_id[len("linkedin:"):]))
    except ValueError:
        return None


def _query_publications(conn: sqlite3.Connection, *, platform: str | None = None, q: str | None = None) -> tuple[dict[str, float | None], list[dict]]:
    rows = conn.execute(
        """
        SELECT p.id, p.external_id, p.title, p.format, p.url, p.published_at, p.source_kind, p.status, p.excerpt, p.links_json,
               img.thumbnail_url, pc.candidate_id AS linked_candidate,
               pl.slug AS platform, pl.name AS platform_name, pl.metric_label,
               c.id AS chain_id, c.slug AS chain_slug, c.title AS chain_title,
               s1.views, s1.likes, s1.comments, s1.reposts, s1.captured_at,
               s2.views AS previous_views,
               (SELECT COUNT(*) FROM metric_snapshots x WHERE x.publication_id = p.id) AS snapshots_count
        FROM publications p
        JOIN platforms pl ON pl.id = p.platform_id
        LEFT JOIN chains c ON c.id = p.chain_id
        LEFT JOIN telegram_post_images img ON img.publication_id = p.id
        LEFT JOIN publication_candidates pc ON pc.publication_id = p.id
        LEFT JOIN metric_snapshots s1 ON s1.id = (
            SELECT id FROM metric_snapshots WHERE publication_id = p.id ORDER BY captured_at DESC, id DESC LIMIT 1
        )
        LEFT JOIN metric_snapshots s2 ON s2.id = (
            SELECT id FROM metric_snapshots WHERE publication_id = p.id ORDER BY captured_at DESC, id DESC LIMIT 1 OFFSET 1
        )
        ORDER BY COALESCE(p.published_at, p.created_at) DESC, p.id DESC
        """
    ).fetchall()

    # Strict median invariant: per platform, published only, views > 0 only.
    by_plat: dict[str, list[int]] = {}
    for r in rows:
        if r["status"] == "published" and r["views"] is not None and r["views"] > 0:
            by_plat.setdefault(r["platform"], []).append(int(r["views"]))
    medians: dict[str, float | None] = {slug: calc_median(by_plat.get(slug, [])) for slug, *_ in PLATFORMS}

    # Buffer's own records of a news bot post carry no bot id: find it by the same title,
    # so the card can still show the post's picture.
    candidates_by_title = {}
    for r in rows:
        candidate = _news_candidate_id(r["platform"], r["external_id"])
        if candidate:
            key = _title_key(r["title"])
            if key:
                candidates_by_title.setdefault(key, candidate)

    q_norm = _norm_search(q)
    out: list[dict] = []
    for r in rows:
        if platform and platform != "all" and r["platform"] != platform:
            continue
        if q_norm:
            hay = _norm_search(f"{r['title']} {r['excerpt'] or ''} {r['chain_title'] or ''}")
            if q_norm not in hay:
                continue
        med = medians.get(r["platform"]) if r["status"] == "published" else None
        dev = calc_deviation(r["views"], med) if r["status"] == "published" else {"ratio": None, "log2Score": None, "bar": 0.0}
        delta = (int(r["views"]) - int(r["previous_views"])) if (r["views"] is not None and r["previous_views"] is not None) else None
        raw_links = []
        if r["links_json"]:
            try:
                parsed_links = json.loads(r["links_json"])
                if isinstance(parsed_links, list):
                    raw_links = [u for u in (safe_http_url(x) for x in parsed_links) if u]
            except ValueError:
                raw_links = []
        out.append(
            {
                "id": int(r["id"]),
                "external_id": r["external_id"],
                "title": r["title"],
                "format": r["format"],
                "url": safe_http_url(r["url"]),
                "published_at": r["published_at"],
                "source_kind": r["source_kind"],
                "status": r["status"],
                "excerpt": r["excerpt"],
                "thumbnail_url": _telegram_image_url(r["thumbnail_url"]),
                "candidate_id": _news_candidate_id(r["platform"], r["external_id"])
                or _news_candidate_id(r["platform"], f"linkedin:{r['linked_candidate']}") or (
                    candidates_by_title.get(_title_key(r["title"])) if r["platform"] == "linkedin" else None),
                "links": raw_links,
                "platform": r["platform"],
                "platform_name": r["platform_name"],
                "metric_label": r["metric_label"],
                "chain": {"id": int(r["chain_id"]), "slug": r["chain_slug"], "title": r["chain_title"]} if r["chain_id"] else None,
                "views": r["views"],
                "likes": r["likes"],
                "comments": r["comments"],
                "reposts": r["reposts"],
                "captured_at": r["captured_at"],
                "previous_views": r["previous_views"],
                "snapshots_count": int(r["snapshots_count"]),
                "delta": delta,
                "median": med,
                "ratio": dev["ratio"],
                "log2Score": dev["log2Score"],
                "bar": dev["bar"],
            }
        )
    return medians, out


def _read_carousel_png(root: Path, draft_id: str, slide: int, *, probe: bool = False) -> bytes | None:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        with ExitStack() as stack:
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            stack.callback(os.close, directory)
            for name in ("instagram-carousels", draft_id):
                directory = os.open(name, directory_flags, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(
                f"{slide:02d}.png", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory,
            )
            image = stack.enter_context(os.fdopen(fd, "rb"))
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not len(_CAROUSEL_PNG_MAGIC) < info.st_size <= _CAROUSEL_MAX_BYTES:
                return None
            signature = image.read(len(_CAROUSEL_PNG_MAGIC))
            if signature != _CAROUSEL_PNG_MAGIC:
                return None
            if probe:
                return signature
            data = image.read(_CAROUSEL_MAX_BYTES + 1 - len(signature))
            return signature + data if len(signature) + len(data) == info.st_size else None
    except OSError:
        return None


def _carousel_preview(item: dict, root: Path) -> dict | None:
    draft_id, slides = item.get("id"), item.get("slides")
    if not isinstance(draft_id, str) or not _CAROUSEL_ID_RE.fullmatch(draft_id):
        return None
    if not isinstance(slides, list) or not 2 <= len(slides) <= 10:
        return None
    if not all(isinstance(alt, str) and 0 < len(alt.strip()) <= 500 for alt in slides):
        return None
    if not all(_read_carousel_png(root, draft_id, slide, probe=True) for slide in range(1, len(slides) + 1)):
        return None
    return {"id": draft_id, "slides": [alt.strip() for alt in slides]}


def _read_editorial_previews(db_path: Path | str, publications: list[dict]) -> list[dict]:
    if str(db_path) == ":memory:":
        return []
    path = Path(db_path).with_name("editorial-previews.json")
    max_bytes = 64 * 1024
    try:
        with path.open("rb") as source:
            raw = source.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return []
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return []

    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    limits = {"platform": 9, "account": 120, "title": 200, "text": 3000}
    # Drafts refer to stored Telegram posts, whose thumbnail URLs are already validated.
    covers = {
        pub["external_id"]: pub["thumbnail_url"]
        for pub in publications
        if pub["platform"] == "telegram" and pub["thumbnail_url"]
    }
    previews = []
    carousel_ids = set()
    for item in items[:20]:
        if not isinstance(item, dict):
            continue
        preview = {
            field: value.strip()
            for field in limits
            if isinstance((value := item.get(field)), str)
        }
        if not all(0 < len(preview.get(field, "")) <= limit for field, limit in limits.items()):
            continue
        if preview["platform"] == "instagram":
            carousel = _carousel_preview(item, path.parent)
            if carousel is None or carousel["id"] in carousel_ids:
                continue
            carousel_ids.add(carousel["id"])
            preview.update(carousel)
        elif preview["platform"] in {"x", "linkedin"}:
            cover_post = item.get("cover_post")
            if isinstance(cover_post, str) and cover_post in covers:
                preview["thumbnail_url"] = covers[cover_post]
        else:
            continue
        previews.append(preview)
    return previews


def carousel_slide(draft_id: str, index: str) -> bytes | None:
    if not _CAROUSEL_ID_RE.fullmatch(draft_id) or not re.fullmatch(r"[1-9]|10", index):
        raise FactoryError(400, "invalid_slide")
    slide = int(index)
    target = default_db_path()
    for draft in _read_editorial_previews(target, []):
        if draft["platform"] == "instagram" and draft["id"] == draft_id and slide <= len(draft["slides"]):
            return _read_carousel_png(target.parent, draft_id, slide)
    return None


def overview(*, platform: str | None = None, q: str | None = None, db_path: Path | str | None = None) -> dict:
    target = db_path if db_path is not None else default_db_path()
    conn = open_db(target)
    try:
        medians, all_pubs = _query_publications(conn)
        _, filtered_pubs = _query_publications(conn, platform=platform, q=q) if (platform and platform != "all") or q else (medians, all_pubs)
        plat_rows = conn.execute("SELECT slug, name, handle, metric_label FROM platforms ORDER BY sort_order").fetchall()
        platforms = []
        for pr in plat_rows:
            slug = pr["slug"]
            items = [p for p in all_pubs if p["platform"] == slug]
            platforms.append(
                {
                    "slug": slug,
                    "name": pr["name"],
                    "handle": pr["handle"],
                    "metric_label": pr["metric_label"],
                    "median": medians.get(slug),
                    "publications": len(items),
                    "with_metrics": sum(1 for p in items if p["snapshots_count"] > 0),
                }
            )
        chains = [
            dict(r)
            for r in conn.execute(
                """
                SELECT c.*,
                    (SELECT COUNT(*) FROM publications p WHERE p.chain_id = c.id) AS publications_count,
                    (SELECT COUNT(*) FROM chain_materials m WHERE m.chain_id = c.id) AS materials_count
                FROM chains c ORDER BY COALESCE(c.date, '') DESC, c.id DESC
                """
            ).fetchall()
        ]
        runs = [dict(r) for r in conn.execute("SELECT * FROM collector_runs ORDER BY id DESC LIMIT 10").fetchall()]
        for run in runs:
            try:
                run["sources"] = json.loads(run.pop("sources_json", "{}") or "{}")
            except ValueError:
                run["sources"] = {}
        active_chain = chains[0] if chains else None
        last_run = runs[0] if runs else None
        max_snap_row = conn.execute("SELECT MAX(captured_at) AS ts FROM metric_snapshots").fetchone()
        last_snap_at = max_snap_row["ts"] if max_snap_row and max_snap_row["ts"] else None
        return {
            "state": "ready",
            "kpi": {
                "active_chain": active_chain,
                "publications": {
                    "total": len(all_pubs),
                    "with_metrics": sum(1 for p in all_pubs if p["snapshots_count"] > 0),
                },
                "platforms": {"count": len(platforms), "names": [p["name"] for p in platforms]},
                "last_snapshot": {"captured_at": last_snap_at, "run": last_run},
            },
            "platforms": platforms,
            "chains": chains,
            "publications": filtered_pubs,
            "editorial_previews": _read_editorial_previews(target, all_pubs),
            "runs": runs,
        }
    finally:
        conn.close()


def _open_readonly(target: Path) -> sqlite3.Connection:
    """The existing database, strictly read-only: no file, table, WAL or schema is created and nothing is written.

    With a writer running (its -wal/-shm files exist) ``mode=ro`` sees its latest commits. Without one ``mode=ro``
    would leave fresh -wal/-shm files behind, so the file is opened ``immutable``: nobody is writing it right now."""
    wal = target.with_name(target.name + "-wal")
    shm = target.with_name(target.name + "-shm")
    mode = "mode=ro" if wal.exists() and shm.exists() else "mode=ro&immutable=1"
    conn = sqlite3.connect(f"{target.resolve().as_uri()}?{mode}", uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def digest_kpi(*, db_path: Path | str | None = None) -> dict:
    """Counts for the «Спросить» digest (review #367): read-only, unlike overview(), which opens the database for
    writing and refreshes the platform rows. A missing database is «no data», never a new file."""
    target = Path(db_path) if db_path is not None else default_db_path()
    if not target.is_file():
        return {"state": "missing"}
    conn = _open_readonly(target)
    try:
        total = conn.execute("SELECT COUNT(*) FROM publications").fetchone()[0]
        with_metrics = conn.execute("SELECT COUNT(DISTINCT publication_id) FROM metric_snapshots").fetchone()[0]
        names = [row["name"] for row in conn.execute("SELECT name FROM platforms ORDER BY sort_order").fetchall()]
        chain = conn.execute("SELECT title, status FROM chains ORDER BY COALESCE(date, '') DESC, id DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    return {"state": "ready", "kpi": {
        "publications": {"total": total, "with_metrics": with_metrics},
        "platforms": {"count": len(names), "names": names},
        "active_chain": {"title": chain["title"], "status": chain["status"]} if chain else None,
    }}


def detail(pub_id: int, *, db_path: Path | str | None = None) -> dict:
    if isinstance(pub_id, bool) or not isinstance(pub_id, int) or pub_id <= 0:
        raise FactoryError(400, "Неверный id публикации")
    conn = open_db(db_path)
    try:
        _, pubs = _query_publications(conn)
        pub = next((p for p in pubs if p["id"] == pub_id), None)
        if not pub:
            raise FactoryError(404, f"Публикация {pub_id} не найдена")
        snaps = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM metric_snapshots WHERE publication_id = ? ORDER BY captured_at ASC, id ASC",
                (pub_id,),
            ).fetchall()
        ]
        for i, s in enumerate(snaps):
            prev = snaps[i - 1]["views"] if i > 0 else None
            s["delta"] = (s["views"] - prev) if (s["views"] is not None and prev is not None) else None
        chain = None
        materials: list[dict] = []
        related: list[dict] = []
        if pub["chain"]:
            cid = pub["chain"]["id"]
            c_row = conn.execute("SELECT * FROM chains WHERE id = ?", (cid,)).fetchone()
            chain = dict(c_row) if c_row else None
            materials = [dict(r) for r in conn.execute("SELECT * FROM chain_materials WHERE chain_id = ? ORDER BY id", (cid,)).fetchall()]
            related = [p for p in pubs if p["chain"] and p["chain"]["id"] == cid and p["id"] != pub_id]
        return {"publication": pub, "chain": chain, "materials": materials, "related": related, "snapshots": snaps}
    finally:
        conn.close()


def _csv_safe(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(value, 3) if isinstance(value, float) else value
    s = str(value)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return "'" + s
    return s


def export_csv(*, platform: str | None = None, q: str | None = None, db_path: Path | str | None = None) -> bytes:
    conn = open_db(db_path)
    try:
        _, pubs = _query_publications(conn, platform=platform, q=q)
    finally:
        conn.close()
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(
        [
            "id", "Площадка", "Публикация", "Формат", "Цепочка",
            "Дата публикации", "Статус", "Источник", "Ссылка",
            "Просмотры", "Лайки", "Комментарии", "Репосты",
            "Медиана площадки", "v/m", "log2(v/m)", "Прирост", "Последний срез",
        ]
    )
    for p in pubs:
        writer.writerow(
            [
                _csv_safe(v)
                for v in (
                    p["id"], p["platform_name"], p["title"], p["format"],
                    p["chain"]["title"] if p["chain"] else "",
                    p["published_at"], p["status"], p["source_kind"], p["url"],
                    p["views"], p["likes"], p["comments"], p["reposts"],
                    p["median"], p["ratio"], p["log2Score"], p["delta"], p["captured_at"],
                )
            ]
        )
    return ("\ufeff" + buf.getvalue()).encode("utf-8")
