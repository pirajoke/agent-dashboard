"""Статистика публикаций за 7 дней для темы «Медиа» в Jarvis (Макс 27.12: «в треде надо добавить медиа тред со статой»).

Только чтение, сеть не нужна. Источники уже собираются сами:
  ~/.agent-bridge/media-growth/metrics.jsonl            Instagram и X, замер каждые 3 часа (corp-media growth_metrics.py)
  ~/.agent-bridge/content-factory/content-factory.db    Telegram-канал и LinkedIn-страница студии
«Просмотры за 7 дней» = сколько прибавилось у всех постов за это время, старые посты тоже считаются. Показываем число,
только если замеры покрывают всю неделю: первый замер аккаунта не позже её начала.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

HOME = Path.home()
METRICS = HOME / ".agent-bridge/media-growth/metrics.jsonl"
DB = HOME / ".agent-bridge/content-factory/content-factory.db"
WEEK = dt.timedelta(days=7)
SLACK = dt.timedelta(hours=12)  # замеры идут не по минутам: начало недели может попасть между ними
BRANDS = {"ai-singularity": "AI Singularity", "art-euphoria": "Art Euphoria"}
NETWORKS = {"instagram": "Instagram", "x": "X"}
STUDIO = {"telegram": "Telegram-канал", "linkedin": "LinkedIn студии"}


def _at(raw) -> dt.datetime:
    at = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _posts(rows) -> dict:
    """{аккаунт: {пост: {"sent", "url", "seen": [(когда, просмотры, реакции)]}}} из потока замеров."""
    lanes: dict = {}
    for lane, post, sent, url, at, views, likes in rows:
        try:
            sent, at = _at(sent), _at(at)
        except (TypeError, ValueError):
            continue
        p = lanes.setdefault(lane, {}).setdefault(post, {"sent": sent, "url": url or "", "seen": []})
        p["seen"].append((at, _num(views), _num(likes)))
    return lanes


def buffer_rows(path: Path):
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
                m = r["metrics"] or {}
                lane = f"{BRANDS[r['brand']]}, {NETWORKS[r['network']]}"
                views = m.get("views") if r["network"] == "instagram" else m.get("impressions")
                yield lane, r["buffer_post_id"], r["sentAt"], r.get("permalink"), r["captured_at"], views, m.get("reactions")
            except (ValueError, KeyError, TypeError, AttributeError):
                continue


def studio_rows(path: Path, since: dt.datetime):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        for slug, *rest in con.execute(
                "SELECT f.slug, p.id, p.published_at, p.url, s.captured_at, s.views, s.likes FROM metric_snapshots s "
                "JOIN publications p ON p.id = s.publication_id JOIN platforms f ON f.id = p.platform_id "
                "WHERE f.slug IN ('telegram', 'linkedin') AND s.captured_at >= ?", (f"{since:%Y-%m-%dT%H:%M:%SZ}",)):
            yield (STUDIO[slug], *rest)
    finally:
        con.close()


def _value(seen: list, at: dt.datetime, i: int):
    """Последнее известное число не позже at; None — ещё не мерили."""
    known = [(s[0], s[i]) for s in seen if s[0] <= at and s[i] is not None]
    return max(known, key=lambda x: x[0])[1] if known else None


def gained(post: dict, start: dt.datetime, end: dt.datetime, i: int):
    last = _value(post["seen"], end, i)
    if last is None:
        return None
    first = _value(post["seen"], start, i)
    if first is None:  # вышел за неделю — считаем с нуля; старый пост без замера на начало — не считаем
        return last if post["sent"] >= start - SLACK else None
    return max(0, last - first)


def lane_week(posts: dict, end: dt.datetime) -> dict | None:
    """Неделя одного аккаунта; views=None — замеров на всю неделю не хватает."""
    start = end - WEEK
    covered = min(s[0] for p in posts.values() for s in p["seen"]) <= start + SLACK
    views = {k: gained(p, start, end, 1) for k, p in posts.items()}
    likes = [gained(p, start, end, 2) for p in posts.values()]
    known = {k: v for k, v in views.items() if v is not None}
    return {"posts": sum(start <= p["sent"] < end for p in posts.values()),
            "views": sum(known.values()) if covered and known else None,
            "likes": sum(x for x in likes if x is not None) if covered and any(x is not None for x in likes) else None,
            "best": max(((v, posts[k]) for k, v in known.items()), key=lambda x: x[0], default=None)}


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        word = one
    else:
        word = few if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else many
    return f"{n:,}".replace(",", " ") + f" {word}"


def _kind(lane: str, url: str) -> str:
    if "Instagram" in lane:
        return "ролик" if "/reel/" in url else "карусель"
    return "пост"


def lines(now: dt.datetime, metrics: Path = METRICS, db: Path = DB) -> list[str]:
    """Строки блока «За 7 дней» (Markdown). Источник не прочитался — так и пишем, остальные считаем."""
    lanes, broken = {}, []
    for name, load in (("Instagram и X", lambda: buffer_rows(metrics)),
                       ("Telegram и LinkedIn", lambda: studio_rows(db, now - 2 * WEEK - 2 * dt.timedelta(days=1)))):
        try:
            lanes.update(_posts(load()))
        except (OSError, sqlite3.Error):
            broken.append(name)
    out, best = [], None
    for lane, posts in lanes.items():
        week, before = lane_week(posts, now), lane_week(posts, now - WEEK) if _measured(posts, now - WEEK) else None
        if not week["posts"] and not week["views"]:
            continue
        parts = [plural(week["posts"], "пост", "поста", "постов") if week["posts"] else "новых постов нет"]
        if week["views"] is not None:
            was = f" (неделей раньше {plural(before['views'], '', '', '').strip()})" if before and before["views"] is not None else ""
            parts.append(plural(week["views"], "просмотр", "просмотра", "просмотров") + was)
        if week["likes"]:
            parts.append(plural(week["likes"], "реакция", "реакции", "реакций"))
        out.append(f"• {lane}: {', '.join(parts)}")
        if week["best"] and week["best"][0] and (best is None or week["best"][0] > best[0]):
            best = (*week["best"], lane)
    if best:
        views, post, lane = best
        name = f"{_kind(lane, post['url'])} от {post['sent'].astimezone(now.tzinfo):%d.%m} ({lane})"
        link = f"[{name}]({post['url']})" if post["url"].startswith("https://") else name
        out.append(f"• Больше всего просмотров: {link}, {plural(views, 'просмотр', 'просмотра', 'просмотров')}")
    return out + [f"• {name}: цифры сегодня не прочитались" for name in broken]


def _measured(posts: dict, end: dt.datetime) -> bool:
    return any(s[0] <= end - WEEK + SLACK for p in posts.values() for s in p["seen"])
