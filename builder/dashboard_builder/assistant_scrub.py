"""Одна очистка для всего, что «Спросить» отправляет модели (ревью #367): сводка вкладок, текст открытой страницы,
проекция «Архитектура», прошлые реплики и сам вопрос.

Первая линия — сами источники: сводка строится из выбранных полей каждой вкладки (assistant_digest.py), а вкладка
SIM-карт вообще не даёт текста страницы. Эта очистка — вторая линия: всё, что похоже на ключ, токен, пароль, заголовок
авторизации, ссылку, почту, путь к файлу, телефон, id чата или длинный номер (ICCID, IMSI, карта), заменяется меткой.
Даты, время и суммы вида «1 234 567 ₽» остаются: на них держится ответ.
"""
from __future__ import annotations

import re

HIDDEN = "[скрыто]"
NUMBER = "[номер]"

_SEP = r"[ \t   ]"  # пробел, таб, неразрывный, тонкий, узкий неразрывный
# Ключи и токены по виду.
_TOKENS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.IGNORECASE | re.DOTALL),
    re.compile(r"\b(?:sk-ant-|sk-proj-|sk-|rk-|pk_live_|sk_live_|gh[pousr]_|github_pat_|glpat-|xox[abeprs]-|xapp-|hf_|"
               r"AIza|ya29\.|npm_|pypi-|shpat_|dop_v1_)[A-Za-z0-9_.\-]{8,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),  # JWT
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}"),  # токен Telegram-бота
]
# «Authorization: Bearer …», «Proxy-Authorization: Basic …», «Cookie: …» — вся строка после имени.
_AUTH_HEADER = re.compile(r"\b((?:proxy-)?authorization|cookie|set-cookie|x-api-key|x-auth-token)\b\s*[:=]\s*[^\n]*",
                          re.IGNORECASE)
_AUTH_SCHEME = re.compile(r"\b(bearer|basic|digest|token)\b(\s+)[A-Za-z0-9._~+/=\-]{6,}", re.IGNORECASE)
# «token=…», «api_key: …», «"password": "…"», «пароль — …»: имя остаётся, значения нет целиком (ревью #367, круг 2):
# значение в кавычках — до закрывающей кавычки, со всеми пробелами; без кавычек — до конца строки или «,;».
_KEY_VALUE = re.compile(
    r"(?<![\w-])(?P<key>[\w-]*?(?:api[_-]?key|apikey|access[_-]?key|secret|token|passw(?:or)?d|passwd|pwd|passphrase|"
    r"credential|private[_-]?key|key|session[_-]?id|auth[_-]?code|pin[_-]?code)[\w-]*|пароль|пин-код|секрет|"
    r"токен|ключ|код доступа)"
    r"(?P<sep>[\"'»”]?(?:[ \t]*(?:=>|:|=)[ \t]*|[ \t]+[—-][ \t]+))"  # тире — только с пробелами: «key-029» не пара
    r"(?P<value>\"[^\"\n]*\"?|'[^'\n]*'?|«[^»\n]*»?|“[^”\n]*”?|[^\s\"'«“\[,;][^\n,;]*)",
    re.IGNORECASE)
_HEX = re.compile(r"\b[A-Fa-f0-9]{24,}\b")
_LONG_TOKEN = re.compile(r"(?<![\w/])(?=[A-Za-z0-9_\-+/=]*\d)(?=[A-Za-z0-9_\-+/=]*[A-Za-z])[A-Za-z0-9_\-+/=]{32,}")
_URL = re.compile(r"\b(?:[a-z][a-z0-9+.-]{1,15}://|www\.)[^\s<>\"'»)\]]+", re.IGNORECASE)
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PATH = re.compile(
    r"(?:(?<![\w.:/\\])(?:~|\$HOME|\$\{HOME\}|\.{1,2})?/[^\s/,;)\]»\"'<>|]+(?:/[^\s/,;)\]»\"'<>|]*)+"
    r"|(?<![\w/])~/[^\s,;)\]»\"'<>|]+"
    r"|\b[A-Za-z]:\\[^\s,;)\]»\"'<>|]+)")
_CHAT_HANDLE = re.compile(r"(?:\bchat[_ -]?id|\bchat|\buser[_ -]?id|\bpeer)\s*[:=#]?\s*-?\d{5,}", re.IGNORECASE)
# Даты и время прячутся от поиска номеров и возвращаются как были.
_DATES = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
                    r"|\b\d{4}-\d{2}\b(?!-)"
                    r"|(?<![\d.])\d{1,2}\.\d{1,2}\.(?:\d{4}|\d{2})(?![.\d])"
                    r"|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_DIGIT_RUN = re.compile(r"\d{9,}")
_PHONE_LIKE = re.compile(r"(?<![\d\w])\+?\(?\d(?:[\d().\-/]|" + _SEP + r")+\d")
_SEP_RE = re.compile(_SEP)
_LOCAL_PHONE = re.compile(r"\d{3}[-.]\d{2}[-.]\d{2}")
# Суммы, как их пишут сводка и вкладки: «1 234 567», «1 234 567,89», «1 234 567.89», «4 990.00», «12.50».
_AMOUNT = re.compile(r"(?:\d{1,3}(?:" + _SEP + r"\d{3})+|\d{1,7})(?:[.,]\d{1,2})?")


def _phone(match: re.Match) -> str:
    value = match.group(0)
    digits = sum(c.isdigit() for c in value)
    if not value.startswith("+") and _AMOUNT.fullmatch(value) and (_SEP_RE.search(value) or re.search(r"[.,]", value)):
        return value  # «1 234 567» и «1 234 567.89» — суммы, а не телефоны
    if digits >= 9 or (value.startswith("+") and digits >= 7) or _LOCAL_PHONE.search(value):
        return NUMBER
    return value


def _numbers(text: str) -> str:
    kept: list[str] = []

    def hide(match: re.Match) -> str:
        kept.append(match.group(0))
        return f"\x01{len(kept) - 1}\x02"

    text = _DATES.sub(hide, text)
    text = _DIGIT_RUN.sub(NUMBER, text)
    text = _PHONE_LIKE.sub(_phone, text)
    return re.sub(r"\x01(\d+)\x02", lambda m: kept[int(m.group(1))], text)


def scrub(text: object) -> str:
    """Убрать из текста для модели всё приватное; повторная очистка ничего не меняет."""
    text = str(text if text is not None else "").replace("\x00", "").replace("\x01", "").replace("\x02", "")
    text = _AUTH_HEADER.sub(lambda m: f"{m.group(1)}: {HIDDEN}", text)
    for pattern in _TOKENS:
        text = pattern.sub(HIDDEN, text)
    text = _AUTH_SCHEME.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}", text)
    text = _URL.sub("[ссылка]", text)
    text = _EMAIL.sub("[почта]", text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group('key')}{m.group('sep')}{HIDDEN}", text)
    text = _CHAT_HANDLE.sub(lambda m: re.sub(r"-?\d{5,}", NUMBER, m.group(0)), text)
    text = _PATH.sub("[путь]", text)
    text = _HEX.sub(HIDDEN, text)
    text = _LONG_TOKEN.sub(HIDDEN, text)
    return _numbers(text)


def fence(text: str) -> str:
    """Данные внутри <digest>…</digest> и других блоков не могут закрыть блок или открыть свой: «<» → «‹»."""
    return re.sub(r"<(?=/?\s*[A-Za-z!?])", "‹", str(text or ""))
