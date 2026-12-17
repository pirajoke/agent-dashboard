"""«Деньги»: подписки из почты и траты из SMS банков (Макс 03.12: «к мейлу по подпискам чтобы отслеживал по
сообщениям и инфу закидывал в команд центр», «чтобы Jarvis видел мои траты»). Owner only, read only.

Данные собирает Jarvis на Mac mini (``~/hermes-jarvis/money``), здесь их только читают:

  ~/.agent-bridge/subscriptions-mail.json   сервисы из обеих почт: статус, цена, цикл, следующее продление, тревоги
  ~/.agent-bridge/spend-sms.json            траты из SMS банков: сегодня / неделя / месяц, где больше всего, последние
  ~/.agent-bridge/money-stats.json          статистика по месяцам в ₽ (копейки): итоги, категории, среднее
  ~/.agent-bridge/money-advice.json         советы агента, куда тратить лучше (Макс 16.12)

Command Center ничего не отменяет и не оплачивает: кнопок действий с деньгами нет.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import Path
from typing import Any

STATUSES = {"active", "trial", "failed", "stale", "canceled"}
CYCLES = {"monthly", "quarterly", "yearly"}
KINDS = {"purchase", "cash", "transfer", "refund", "income"}
ACCESS = {"ok", "no_access", "never", "stale"}
SOURCES = {"sms", "mail", "applepay"}
MAX_DAYS = 31
MAX_SPLIT = 6
MAX_CATEGORIES = 12  # столько цветов в палитре кольца на странице
MAX_SERVICES = 60
MAX_RECENT = 30
MAX_PERIOD_OPS = 1500  # все операции выбранного периода (Макс 15.12): страница показывает их порциями
PERIODS = ("today", "week", "month", "year")
FRESH_SOURCES = ("sms", "applepay", "bank", "mail")  # свежесть источников под фильтром периода
FRESH_STATES = {"ok", "stale", "no_access", "never", "off"}
FX_TARGETS = ("RUB", "EUR", "USD")  # переключатель «Как есть · ₽ · € · $» (Макс 15.12: «конвертить по запросу в валюту одну»)
MAX_FX_DATES = 400  # год с запасом: курсы с period_start по as_of
MAX_FX_CURRENCIES = 8
MAX_FX_USED = 32  # EUR, USD и валют операций на дату — с запасом, их обычно единицы
FX_FIRST = {"EUR": 0, "USD": 1}  # при лимите валют на дату эти остаются всегда


def _base() -> Path:
    custom = os.environ.get("DASHBOARD_MONEY_DIR")
    return Path(custom) if custom else Path.home() / ".agent-bridge"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # слишком глубокий JSON — тоже «файла нет» (ревью #364)
        return {}
    return data if isinstance(data, dict) else {}


def _text(value: Any, limit: int = 80) -> str:
    """Только строка: объект или список из чужого JSON не превращается в текст на странице (ревью #351)."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return round(number, 2) if math.isfinite(number) else None


def _amount(value: Any) -> float | None:
    """Сумма операции до копейки — тем же правилом, что fx.cents у Jarvis: половина от нуля по кратчайшей записи
    числа (1.005 → 1.01). round() дал бы 1.0, и пересчёт строки разошёлся бы с итогом периода (ревью #357)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    if not math.isfinite(number):
        return None
    return float(Decimal(repr(number)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP, context=Context(prec=400)))


def _list(value: Any, limit: int) -> list:
    return [x for x in value[:limit] if isinstance(x, dict)] if isinstance(value, list) else []


def _pick(value: Any, allowed: set) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


# Точная форма (только цифры ASCII) и настоящая дата по календарю: 31 февраля и «²» в часах — None, вкладка живёт (ревью #351)
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_OP_STAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}")
_STAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{1,6})?)?(Z|[+-][0-9]{2}:[0-9]{2})?")
_CLOCK_RE = re.compile(r"[0-9]{1,2}:[0-9]{2}")


def _day(value: Any) -> str | None:
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _clock(value: Any) -> str:
    """Время операции ``H:MM`` или ``HH:MM``; всё остальное — пусто."""
    if not isinstance(value, str) or not _CLOCK_RE.fullmatch(value):
        return ""
    hours, minutes = value.split(":")
    return value if int(hours) < 24 and int(minutes) < 60 else ""


def _cur(value: Any) -> str:
    text = str(value or "").upper()
    return text if text.isalpha() and len(text) == 3 else ""


def _stamp(value: Any) -> str | None:
    """ISO-время с датой и часами (``2026-12-15T18:42:00+01:00``); всё остальное — None."""
    if not isinstance(value, str) or not _STAMP_RE.fullmatch(value):
        return None
    try:
        datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return value


def _op_stamp(value: Any) -> str | None:
    """Время последней операции: ``YYYY-MM-DD`` или ``YYYY-MM-DDTHH:MM``."""
    if _day(value):
        return value
    if not isinstance(value, str) or not _OP_STAMP_RE.fullmatch(value):
        return None
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M")
    except ValueError:
        return None
    return value


def _totals(value: Any) -> dict:
    if not isinstance(value, dict):
        return {}
    return {_cur(k): _num(v) for k, v in value.items() if _cur(k) and _num(v) is not None}


def _unrepresented_failures(failed: dict, finance_view: dict) -> list:
    if not finance_view.get("updated_at"):
        return list(failed.values())
    covered = {
        (row["id"], row["due"])
        for key in ("due", "hidden")
        for row in finance_view[key]
        if row["kind"] == "failed" and row.get("id") and row["due"]
    }
    dates = {due for _, due in covered}
    # Jarvis obligations.item uses _id("failed", full_service_name, due) for these rows.
    # Match the existing payment ID before truncating a label for display.
    return [
        notice for service, notice in failed.items()
        if not any(
            (hashlib.sha1(f"failed|{service}|{due}".encode(), usedforsecurity=False).hexdigest()[:12], due) in covered
            for due in dates
        )
    ]


def subscriptions(base: Path | None = None, finance_view: dict | None = None) -> dict:
    raw = _read((base or _base()) / "subscriptions-mail.json")
    services, failed = [], {}
    for s in _list(raw.get("services"), MAX_SERVICES):
        status = _pick(s.get("status"), STATUSES)
        if not status:
            continue
        service = s.get("service")
        label = _text(service, 40)
        services.append({
            "service": label, "status": status,
            "cycle": _pick(s.get("cycle"), CYCLES),
            "amount": _num(s.get("amount")), "currency": _cur(s.get("currency")), "monthly": _num(s.get("monthly")),
            "last_paid": _day(s.get("last_paid")), "next_on": _day(s.get("next_on")),
            "price_changed": bool(s.get("price_changed")),
        })
        if status == "failed" and isinstance(service, str) and label:
            failed[service] = {"service": label, "kind": "failed", "date": None, "text": "Оплата не прошла"}
    alerts = []
    for a in _list(raw.get("alerts"), 20):
        kind = _pick(a.get("kind"), {"failed", "renewal", "price"})
        if kind:
            service = a.get("service")
            alert = {"service": _text(service, 40), "kind": kind, "date": _day(a.get("date")), "text": _text(a.get("text"), 60)}
            alerts.append(alert)
            if kind == "failed" and isinstance(service, str) and alert["service"]:
                failed[service] = alert
    return {"updated_at": _text(raw.get("updated_at"), 32) or None, "services": services, "alerts": alerts[:20],
            "failures": _unrepresented_failures(failed, finance_view or {}),
            "monthly_totals": _totals(raw.get("monthly_totals"))}


def spend(base: Path | None = None) -> dict:
    raw = _read((base or _base()) / "spend-sms.json")
    raw_recent = raw.get("recent")
    recent = _ops(raw_recent, MAX_RECENT)
    raw_period = raw.get("period_ops")
    period_ops = _ops(raw_period, MAX_PERIOD_OPS) if isinstance(raw_period, list) else None
    daily = {}
    raw_daily = raw.get("daily") if isinstance(raw.get("daily"), dict) else {}
    for cur, series in list(raw_daily.items())[:6]:
        if not _cur(cur) or not isinstance(series, list):
            continue
        points = [[_day(p[0]), _num(p[1])] for p in series[-MAX_DAYS:]
                  if isinstance(p, list) and len(p) == 2 and _day(p[0]) and _num(p[1]) is not None]
        if points:
            daily[_cur(cur)] = points
    def _split(key: str, limit: int) -> dict:
        out = {}
        raw_parts = raw.get(key) if isinstance(raw.get(key), dict) else {}
        for cur, parts in list(raw_parts.items())[:6]:
            rows = [{"label": _text(p.get("label"), 30), "amount": _num(p.get("amount"))}
                    for p in _list(parts, limit) if (_num(p.get("amount")) or 0) > 0]
            if _cur(cur) and rows:
                out[_cur(cur)] = rows
        return out

    top = [{"merchant": _text(t.get("merchant"), 40), "amount": _num(t.get("amount")), "currency": _cur(t.get("currency"))}
           for t in _list(raw.get("top_month"), 5) if _num(t.get("amount")) is not None]
    return {"updated_at": _text(raw.get("updated_at"), 32) or None, "as_of": _day(raw.get("as_of")),
            "access": _pick(raw.get("access"), ACCESS) or "never",
            "today": _totals(raw.get("today")), "week": _totals(raw.get("week")), "month": _totals(raw.get("month")),
            "year": _totals(raw["year"]) if isinstance(raw.get("year"), dict) else None,
            "top_month": top, "recent": recent, "recent_capped": isinstance(raw_recent, list) and len(raw_recent) >= MAX_RECENT,
            "daily": daily, "month_split": _split("month_split", MAX_SPLIT),
            "month_categories": _split("month_categories", MAX_CATEGORIES),
            "prev_month_same_days": _totals(raw.get("prev_month_same_days")),
            "period_start": _day(raw.get("period_start")), "period_ops": period_ops,
            "period_ops_capped": period_ops is not None and (
                raw.get("period_ops_capped") is True or len(raw_period) > MAX_PERIOD_OPS),
            "internal_totals": _internal_totals(raw.get("internal_totals")),
            "sources": _fresh_sources(raw.get("sources")),
            "fx": _fx(raw.get("fx"), period_ops if period_ops is not None else recent), "totals_fx": _totals_fx(raw.get("totals_fx")),
            "internal_totals_fx": _totals_fx(raw.get("internal_totals_fx"))}


def _ops(value: Any, limit: int) -> list:
    """Операции из SMS, Apple Pay и почты: только разрешённые поля, без карт, балансов и текста SMS.
    ``internal`` — перевод между своими счетами (Jarvis 15.12): не расход и не поступление."""
    out = []
    for o in _list(value, limit):
        kind = _pick(o.get("kind"), KINDS)
        if not kind or _amount(o.get("amount")) is None:
            continue
        out.append({"date": _day(o.get("date")), "time": _clock(o.get("time")), "kind": kind,
                    "amount": _amount(o.get("amount")), "currency": _cur(o.get("currency")),
                    "merchant": _text(o.get("merchant"), 40), "bank": _text(o.get("bank"), 30),
                    "source": _pick(o.get("source"), SOURCES) or "sms", "category": _text(o.get("category"), 30),
                    "internal": o.get("internal") is True})
    return out


def _internal_totals(value: Any) -> dict:
    if not isinstance(value, dict):
        return {}
    out = {}
    for period in PERIODS:
        totals = {cur: amount for cur, amount in _totals(value.get(period)).items() if amount > 0}
        if totals:
            out[period] = totals
    return out


def _rate(value: Any) -> float | None:
    """Курс: рублей за 1 единицу валюты, только положительное конечное число."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    # Без округления: Jarvis считает итоги по тому же курсу, иначе итог и шапка дня разойдутся (ревью #357)
    return number if math.isfinite(number) and number > 0 else None


def _fx(value: Any, ops: list = ()) -> dict | None:
    """Курсы ЦБ по дням от Jarvis: ``{"source", "updated_at", "rates": {"YYYY-MM-DD": {"EUR": 98.12}}}``.
    Рубль — всегда 1 и в таблицу не попадает. Без единого настоящего курса — None, переключатель не показывается."""
    if not isinstance(value, dict) or not isinstance(value.get("rates"), dict):
        return None
    used_on = {}  # дата → валюты операций этой даты: их курс нужен шапке дня и строкам
    for o in ops:
        used_on.setdefault(o["date"], set()).add(o["currency"])
    rates = {}
    for day in sorted((day for day in value["rates"] if _day(day)), reverse=True):  # последние даты важнее
        used = used_on.get(_day(day), set())
        row = value["rates"][day]
        if len(rates) >= MAX_FX_DATES:
            break
        if not isinstance(row, dict):
            continue
        clean, kept = {}, 0
        # EUR и USD (валюты переключателя) и валюты операций ленты остаются всегда (до MAX_FX_USED); лимит
        # MAX_FX_CURRENCIES — только для прочих: иначе итог периода есть, а день и строка без курса (ревью #357)
        def rank(item):
            cur = _cur(item[0])
            return FX_FIRST.get(cur, len(FX_FIRST) + (0 if cur in used else 1))
        for key, rate in sorted(row.items(), key=rank):
            cur = _cur(key)
            if not (cur.isascii() and cur and cur != "RUB" and cur not in clean and _rate(rate) is not None):
                continue
            if cur in FX_FIRST or cur in used:
                if kept >= MAX_FX_USED:
                    continue
                kept += 1
            elif len(clean) >= MAX_FX_CURRENCIES:
                break
            clean[cur] = _rate(rate)
        if clean:
            rates[day] = clean
    if not rates:
        return None
    return {"source": _text(value.get("source"), 40), "updated_at": _stamp(value.get("updated_at")),
            "rates": dict(sorted(rates.items()))}


def _totals_fx(value: Any) -> dict:
    """Итоги периода в одной валюте: ``{"EUR": {"today": 9.5, "week": null, ...}}``. null — у части операций нет курса."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for cur in FX_TARGETS:
        row = value.get(cur)
        if isinstance(row, dict):
            out[cur] = {period: _num(row.get(period)) for period in PERIODS}
    return out


def _fresh_sources(value: Any) -> dict:
    if not isinstance(value, dict):
        return {}
    out = {}
    for key in FRESH_SOURCES:
        row = value.get(key)
        state = _pick(row.get("state"), FRESH_STATES) if isinstance(row, dict) else None
        if state:
            out[key] = {"state": state, "checked_at": _stamp(row.get("checked_at")), "last_op": _op_stamp(row.get("last_op"))}
    return out


FIN_SOURCES = ("sms", "mail", "applepay", "financial_os", "taxes", "telegram")
DUE_KINDS = {"card", "autopay", "topup", "phone", "invoice", "failed", "renewal", "property", "tax", "telegram", "bank",
             "negative", "bill", "debt", "fine", "utility"}
MARKS = {"paid", "ignored"}  # «оплачено», «скрыть»; «вернуть» — снять отметку
_MARKS_LOCK = threading.Lock()  # сервер многопоточный: два быстрых клика не должны терять отметку (ревью #270)
DUE_ORDER = {"overdue": 0, "due": 1, "check": 2, "plan": 3, "auto": 4}
MAX_HIDDEN = 30
DUE_STATUSES = {"overdue", "due", "check", "plan", "auto"}
DUE_SOURCES = {"sms", "mail", "financial-os", "taxes", "telegram"}
MAX_DUE = 40


def finance(base: Path | None = None) -> dict:
    """Финансовый агент (Макс 05.12, HQ #475): «К оплате», бюджет месяца и состояние источников.
    Файл ~/.agent-bridge/finance-agent.json пишет Jarvis (~/hermes-jarvis/money/obligations.py), здесь только чтение."""
    raw = _read((base or _base()) / "finance-agent.json")
    src = raw.get("sources") if isinstance(raw.get("sources"), dict) else {}
    sources = {}
    for k in FIN_SOURCES:
        v = src.get(k)
        if isinstance(v, dict):
            sources[k] = {"ok": v.get("ok") is True}
    marks = _marks(base)
    due, hidden = [], []
    for key, limit in (("due", MAX_DUE), ("hidden", MAX_HIDDEN)):
        for d in _list(raw.get(key), limit):
            kind, status = _pick(d.get("kind"), DUE_KINDS), _pick(d.get("status"), DUE_STATUSES)
            if not kind or not status:
                continue
            row = {"kind": kind, "status": status, "title": _text(d.get("title"), 80), "amount": _num(d.get("amount")),
                   "currency": _cur(d.get("currency")), "due": _day(d.get("due")),
                   "source": _pick(d.get("source"), DUE_SOURCES) or "", "note": _text(d.get("note"), 120)}
            did = _id(d.get("id"))
            if did:
                row["id"] = did
            # отметка из файла важнее снимка агента: кнопка срабатывает сразу, не через 10 минут
            mark = marks.get(did) if did else None
            if mark:  # «вернуть» снимает отметку — пункт сразу снова в «К оплате», не ждёт прохода агента
                hidden.append(dict(row, mark=mark))
            else:
                due.append(row)
    due.sort(key=lambda d: (DUE_ORDER.get(d["status"], 9), d["due"] or "9999"))  # как у агента: «вернуть» — на своё место
    due, hidden = due[:MAX_DUE], hidden[:MAX_HIDDEN]
    budget = {}
    raw_budget = raw.get("budget") if isinstance(raw.get("budget"), dict) else {}
    for cur, rows in list(raw_budget.items())[:6]:
        clean = [{"category": _text(r.get("category"), 30), "spent": _num(r.get("spent")) or 0.0, "plan": _num(r.get("plan")),
                  "plan_source": _text(r.get("plan_source"), 30)} for r in _list(rows, MAX_CATEGORIES)]
        if _cur(cur) and clean:
            budget[_cur(cur)] = clean
    return {"updated_at": _text(raw.get("updated_at"), 32) or None, "sources": sources, "due": due, "hidden": hidden,
            "budget": budget}


def _id(value: Any) -> str | None:
    text = str(value or "")
    return text if len(text) == 12 and all(c in "0123456789abcdef" for c in text) else None


def _marks(base: Path | None = None) -> dict:
    raw = _read((base or _base()) / "finance-marks.json")
    return {k: v["status"] for k, v in raw.items()
            if _id(k) and isinstance(v, dict) and v.get("status") in MARKS}


def mark(body: Any, base: Path | None = None) -> dict:
    """Отметка Макса по пункту «К оплате»: paid / ignored / open (вернуть). Пишет только ~/.agent-bridge/finance-marks.json,
    ничего не оплачивает. Финансовый агент (~/hermes-jarvis/money/obligations.py) читает этот файл каждый проход."""
    if not isinstance(body, dict):
        raise ValueError("object_required")
    did, status = _id(body.get("id")), _pick(body.get("status"), MARKS | {"open"})
    if not did or not status:
        raise ValueError("id_and_status_required")
    folder = base or _base()
    raw = _read(folder / "finance-agent.json")
    known = {str(d.get("id")) for key in ("due", "hidden") for d in _list(raw.get(key), 200)}
    with _MARKS_LOCK:
        marks = _read(folder / "finance-marks.json")
        if did not in known and did not in marks:
            raise LookupError("unknown_id")
        if status == "open":
            marks.pop(did, None)
        else:
            marks[did] = {"status": status, "at": datetime.now().astimezone().isoformat(timespec="seconds")}
        fd, tmp = tempfile.mkstemp(prefix=".finance-marks.", suffix=".tmp", dir=folder)  # сразу 0600, своё имя
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(marks, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, folder / "finance-marks.json")
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return {"state": "ready", "id": did, "status": status}


# Статистика и советы агента (Макс 16.12: «статистику веди и агент чтобы мог давать советы куда тратить лучше").
# Суммы — целые копейки в рублях; Jarvis считает их сам, здесь только проверка формы и лимиты.
MAX_STAT_MONTHS = 24
MAX_STAT_CATEGORIES = 30
MAX_STAT_TOP = 10
MAX_UNCONVERTED = 8
MAX_ADVICE = 5
MAX_CENTS = 10 ** 15 - 1  # тот же предел, что у страницы (MONEY_MAX_CENTS) и у Jarvis
ADVICE_STATUSES = {"ok", "error", "stale"}
_MONTH_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")


def _cents(value: Any, signed: bool = False) -> int | None:
    """Целые копейки: только int (не bool и не float), в пределах MAX_CENTS; без signed — не меньше нуля."""
    if isinstance(value, bool) or not isinstance(value, int) or abs(value) > MAX_CENTS:
        return None
    return value if signed or value >= 0 else None


def _pct(value: Any) -> float | None:
    number = _num(value)
    # Точность и знак сохраняются (ревью #364: −0,04 не должно стать «0% как обычно»)
    return None if number is None or abs(number) > 1e6 else round(number, 4)


def _month_row(m: dict) -> dict | None:
    month, total = m.get("month"), _cents(m.get("total_cents"), signed=True)
    # Итог `null` (у части операций нет курса, #380) — месяц остаётся с посчитанной частью `converted_cents`
    # и никогда не полный; нет и её — месяца нет.
    converted = _cents(m.get("converted_cents"), signed=True)
    if not isinstance(month, str) or not _MONTH_RE.fullmatch(month) or (total is None and converted is None):
        return None
    days = m.get("days_with_data")
    categories = [{"label": _text(c.get("label"), 30), "cents": _cents(c.get("cents"), signed=True)}
                  for c in _list(m.get("categories"), MAX_STAT_CATEGORIES)]
    top = [{"merchant": _text(t.get("merchant"), 40), "cents": _cents(t.get("cents"), signed=True)}
           for t in _list(m.get("top"), MAX_STAT_TOP)]
    return {"month": month, "total_cents": total, "converted_cents": total if total is not None else converted,
            "complete": total is not None and m.get("complete") is True,
            "days_with_data": days if isinstance(days, int) and not isinstance(days, bool) and 0 <= days <= 31 else None,
            "categories": [c for c in categories if c["label"] and c["cents"] is not None],
            "top": [t for t in top if t["merchant"] and t["cents"] is not None]}


def stats(base: Path | None = None) -> dict | None:
    """~/.agent-bridge/money-stats.json от Jarvis. Нет файла, он битый или не в рублях — None: карточки нет."""
    raw = _read((base or _base()) / "money-stats.json")
    if not raw or _cur(raw.get("currency")) != "RUB":
        return None
    months = {}
    raw_months = raw.get("months")
    for m in _list(raw_months[-MAX_STAT_MONTHS * 2:] if isinstance(raw_months, list) else None, MAX_STAT_MONTHS * 2):
        row = _month_row(m)
        if row:
            months[row["month"]] = row  # повтор месяца — берём последний
    categories = []
    for c in _list(raw.get("categories"), MAX_STAT_CATEGORIES):
        label, avg, last = _text(c.get("label"), 30), _cents(c.get("avg_cents"), signed=True), _cents(c.get("last_cents"), signed=True)
        if not label or avg is None or last is None:
            continue
        share = _pct(c.get("share_pct"))
        categories.append({"label": label, "avg_cents": avg, "last_cents": last, "change_pct": _pct(c.get("change_pct")),
                           "share_pct": share if share is not None and 0 <= share <= 100 else None})
    unconverted = [{"currency": _cur(u.get("currency")), "cents": _cents(u.get("cents"), signed=True)}
                   for u in _list(raw.get("unconverted"), MAX_UNCONVERTED)]
    return {"updated_at": _stamp(raw.get("updated_at")), "currency": "RUB", "since": _day(raw.get("since")),
            "months": [months[k] for k in sorted(months)][-MAX_STAT_MONTHS:],
            "average_month_cents": _cents(raw.get("average_month_cents"), signed=True),
            "categories": categories,
            "unconverted": [u for u in unconverted if u["currency"] and u["currency"] != "RUB" and u["cents"]]}


ADVICE_TEMPLATES = 2


def advice(base: Path | None = None) -> dict | None:
    """~/.agent-bridge/money-advice.json: советы агента. Нет файла или он битый — None, остаются советы-правила."""
    raw = _read((base or _base()) / "money-advice.json")
    if not raw:
        return None
    # Советы показываем только от шаблонной версии Jarvis (HQ #791, «templates: 2»): текст старой версии, который
    # писала модель, не выводится, даже если старый процесс успел дописать файл после установки.
    templates = raw.get("templates")
    if isinstance(templates, bool) or not isinstance(templates, int) or templates < ADVICE_TEMPLATES:
        return None
    items = []
    for a in _list(raw.get("items"), MAX_ADVICE * 4):
        title, text = _text(a.get("title"), 80), _text(a.get("text"), 400)
        if not title and not text:
            continue
        items.append({"title": title, "text": text, "category": _text(a.get("category"), 30) or None,
                      "saving_cents": _cents(a.get("saving_cents")) or None})
        if len(items) >= MAX_ADVICE:
            break
    out = {"updated_at": _stamp(raw.get("updated_at")), "based_on": _day(raw.get("based_on")),
           "status": _pick(raw.get("status"), ADVICE_STATUSES) or "stale", "model": _text(raw.get("model"), 40),
           "items": items}
    if out["status"] == "error":
        out["error"] = _text(raw.get("error"), 160)
    return out


def overview(base: Path | None = None) -> dict:
    finances = finance(base)
    return {"state": "ready", "subscriptions": subscriptions(base, finances), "spend": spend(base), "finance": finances,
            "stats": stats(base), "advice": advice(base)}
