"""Логотипы организаций для «Денег» (Макс 28.12: «значки организаций добавь», «тут тоже вставляй значки»).

Название организации или магазина → её сайт → значок, который этот сайт публикует сам
(apple-touch-icon / icon / favicon.ico). Сервер берёт значок только с сайтов из списка ниже,
кладёт его в кэш на диске и отдаёт странице с нашего адреса: браузер Макса никуда больше не ходит.
Нет сайта в списке или значок не нашёлся — страница оставляет кружок с буквами.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

# Шаблон названия (без регистра) → сайт. Известные организации Франции и России, не личные данные.
ORGS: list[tuple[str, str]] = [
    (r"urssaf", "urssaf.fr"),
    (r"impots|dgfip|finances publiques", "impots.gouv.fr"),
    (r"\bcaf\b", "caf.fr"),
    (r"ameli|cpam", "ameli.fr"),
    (r"\bedf\b", "edf.fr"),
    (r"engie", "engie.fr"),
    (r"\bfree\b", "free.fr"),
    (r"\bsfr\b", "sfr.fr"),
    (r"orange", "orange.fr"),
    (r"bouygues", "bouyguestelecom.fr"),
    (r"navigo|ratp", "ratp.fr"),
    (r"sncf", "sncf-connect.com"),
    (r"boursorama", "boursorama.com"),
    (r"qonto", "qonto.com"),
    (r"la poste", "laposte.fr"),
    (r"monoprix", "monoprix.fr"),
    (r"carrefour", "carrefour.fr"),
    (r"franprix", "franprix.fr"),
    (r"\blidl\b", "lidl.fr"),
    (r"picard", "picard.fr"),
    (r"decathlon", "decathlon.fr"),
    (r"fnac", "fnac.com"),
    (r"amazon", "amazon.fr"),
    (r"mcdonald", "mcdonalds.fr"),
    (r"pret a manger|pret-a-manger", "pret.fr"),
    (r"starbucks", "starbucks.fr"),
    (r"uber eats", "ubereats.com"),
    (r"\buber\b", "uber.com"),
    (r"bolt", "bolt.eu"),
    (r"netflix", "netflix.com"),
    (r"spotify", "spotify.com"),
    (r"icloud|apple", "apple.com"),
    (r"claude|anthropic", "claude.ai"),
    (r"openai|chatgpt", "openai.com"),
    (r"google", "google.com"),
    (r"youtube", "youtube.com"),
    (r"госуслуг|gosuslug", "gosuslugi.ru"),
    (r"сбер|sber", "sberbank.ru"),
    (r"мосэнергосбыт|mosenergosbyt", "mosenergosbyt.ru"),
    (r"фнс|nalog", "nalog.gov.ru"),
    (r"озон|ozon", "ozon.ru"),
    (r"wildberries|вайлдберриз", "wildberries.ru"),
    (r"яндекс|yandex", "ya.ru"),
    (r"т-банк|тинькофф|tbank|tinkoff", "tbank.ru"),
    (r"\bмтс\b|\bmts\b", "mts.ru"),
    (r"билайн|beeline", "beeline.ru"),
    (r"мегафон|megafon", "megafon.ru"),
    (r"мосводоканал", "mosvodokanal.ru"),
]
_COMPILED = [(re.compile(pattern, re.I), domain) for pattern, domain in ORGS]
DOMAINS = {domain for _, domain in ORGS}

MAX_BYTES = 300_000
HIT_TTL = 30 * 86400
MISS_TTL = 86400
TIMEOUT = 8
TYPES = {"image/png", "image/x-icon", "image/vnd.microsoft.icon", "image/svg+xml", "image/jpeg", "image/webp", "image/gif"}


def domain_for(name: str) -> str | None:
    text = str(name or "").strip()
    if not text or len(text) > 120:
        return None
    for pattern, domain in _COMPILED:
        if pattern.search(text):
            return domain
    return None


def _cache_dir() -> Path:
    custom = os.environ.get("AGENT_BRIDGE_DIR")
    base = Path(custom) if custom else Path.home() / ".agent-bridge"
    return base / "logo-cache"


class _Icons(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[int, str]] = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        rel = a.get("rel", "").lower()
        if "icon" not in rel or not a.get("href"):
            return
        size = 0
        match = re.search(r"(\d+)x\d+", a.get("sizes", ""))
        if match:
            size = int(match.group(1))
        elif "apple-touch" in rel:
            size = 180
        if a.get("href", "").lower().endswith(".svg"):
            size = max(size, 120)
        self.found.append((size, a["href"]))


def _same_site(url: str, domain: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and (host == domain or host.endswith("." + domain))


def _get(url: str, domain: str, limit: int) -> tuple[bytes, str, str] | None:
    if not _same_site(url, domain):
        return None
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) CommandCenter/1.0", "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310 — только https и только сайты из списка
            final = response.geturl()
            if not _same_site(final, domain):
                return None
            body = response.read(limit + 1)
            if len(body) > limit:
                return None
            return body, (response.headers.get_content_type() or "").lower(), final
    except Exception:  # noqa: BLE001 — нет значка = буквы на странице
        return None


def _looks_like_image(body: bytes, kind: str) -> str | None:
    if body.startswith(b"\x89PNG"):
        return "image/png"
    if body[:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"
    if body[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    if body[:3] == b"GIF":
        return "image/gif"
    if kind == "image/svg+xml" or body.lstrip()[:5].lower() in (b"<?xml", b"<svg ") and b"<svg" in body[:2000].lower():
        text = body.decode("utf-8", "ignore").lower()
        if "<script" in text or "javascript:" in text or "onload=" in text:
            return None
        return "image/svg+xml"
    return None


def _fetch(domain: str) -> tuple[bytes, str] | None:
    candidates: list[tuple[int, str]] = []
    for root in (f"https://{domain}/", f"https://www.{domain}/"):
        page = _get(root, domain, 2_000_000)
        if page and "html" in page[1]:
            parser = _Icons()
            try:
                parser.feed(page[0].decode("utf-8", "ignore"))
            except Exception:  # noqa: BLE001
                pass
            candidates += [(size, urllib.parse.urljoin(page[2], href)) for size, href in parser.found]
            break
    candidates.sort(key=lambda item: -item[0])
    urls = [url for _, url in candidates] + [f"https://{domain}/apple-touch-icon.png", f"https://www.{domain}/apple-touch-icon.png", f"https://{domain}/favicon.ico", f"https://www.{domain}/favicon.ico"]
    for url in urls:
        got = _get(url, domain, MAX_BYTES)
        if not got:
            continue
        kind = _looks_like_image(got[0], got[1])
        if kind:
            return got[0], kind
    return None


def logo(name: str, *, now: float | None = None) -> tuple[bytes, str] | None:
    """Значок организации по названию: (байты, тип) или None, если его нет."""
    domain = domain_for(name)
    if not domain or domain not in DOMAINS:
        return None
    now = time.time() if now is None else now
    folder = _cache_dir()
    meta_path = folder / f"{domain}.json"
    try:
        meta = json.loads(meta_path.read_text())
        age = now - float(meta.get("at", 0))
        if meta.get("type") and age < HIT_TTL:
            return (folder / f"{domain}.bin").read_bytes(), meta["type"]
        if not meta.get("type") and age < MISS_TTL:
            return None
    except Exception:  # noqa: BLE001 — нет кэша
        pass
    got = _fetch(domain)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if got:
            (folder / f"{domain}.bin").write_bytes(got[0])
        meta_path.write_text(json.dumps({"at": now, "type": got[1] if got else ""}))
    except OSError:
        pass
    return got
