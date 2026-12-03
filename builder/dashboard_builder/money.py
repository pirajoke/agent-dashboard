"""«Деньги»: подписки из почты и траты из SMS банков (Макс 03.12: «к мейлу по подпискам чтобы отслеживал по
сообщениям и инфу закидывал в команд центр», «чтобы Jarvis видел мои траты»). Owner only, read only.

Данные собирает Jarvis на Mac mini (``~/hermes-jarvis/money``), здесь их только читают:

  ~/.agent-bridge/subscriptions-mail.json   сервисы из обеих почт: статус, цена, цикл, следующее продление, тревоги
  ~/.agent-bridge/spend-sms.json            траты из SMS банков: сегодня / неделя / месяц, где больше всего, последние

Command Center ничего не отменяет и не оплачивает: кнопок действий с деньгами нет.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

STATUSES = {"active", "trial", "failed", "stale", "canceled"}
CYCLES = {"monthly", "quarterly", "yearly"}
KINDS = {"purchase", "cash", "transfer", "refund", "income"}
ACCESS = {"ok", "no_access", "never", "stale"}
MAX_SERVICES = 60
MAX_RECENT = 30


def _base() -> Path:
    custom = os.environ.get("DASHBOARD_MONEY_DIR")
    return Path(custom) if custom else Path.home() / ".agent-bridge"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(value: Any, limit: int = 80) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(float(value), 2)


def _day(value: Any) -> str | None:
    text = str(value or "")
    return text if len(text) == 10 and text[4] == "-" and text[7] == "-" and text.replace("-", "").isdigit() else None


def _cur(value: Any) -> str:
    text = str(value or "").upper()
    return text if text.isalpha() and len(text) == 3 else ""


def _totals(value: Any) -> dict:
    if not isinstance(value, dict):
        return {}
    return {_cur(k): _num(v) for k, v in value.items() if _cur(k) and _num(v) is not None}


def subscriptions(base: Path | None = None) -> dict:
    raw = _read((base or _base()) / "subscriptions-mail.json")
    services = []
    for s in (raw.get("services") or [])[:MAX_SERVICES]:
        if not isinstance(s, dict) or s.get("status") not in STATUSES:
            continue
        services.append({
            "service": _text(s.get("service"), 40), "status": s["status"],
            "cycle": s.get("cycle") if s.get("cycle") in CYCLES else None,
            "amount": _num(s.get("amount")), "currency": _cur(s.get("currency")), "monthly": _num(s.get("monthly")),
            "last_paid": _day(s.get("last_paid")), "next_on": _day(s.get("next_on")),
            "price_changed": bool(s.get("price_changed")),
        })
    alerts = []
    for a in raw.get("alerts") or []:
        if isinstance(a, dict) and a.get("kind") in {"failed", "renewal", "price"}:
            alerts.append({"service": _text(a.get("service"), 40), "kind": a["kind"], "date": _day(a.get("date")),
                           "text": _text(a.get("text"), 60)})
    return {"updated_at": _text(raw.get("updated_at"), 32) or None, "services": services, "alerts": alerts[:20],
            "monthly_totals": _totals(raw.get("monthly_totals"))}


def spend(base: Path | None = None) -> dict:
    raw = _read((base or _base()) / "spend-sms.json")
    recent = []
    for o in (raw.get("recent") or [])[:MAX_RECENT]:
        if not isinstance(o, dict) or o.get("kind") not in KINDS or _num(o.get("amount")) is None:
            continue
        recent.append({"date": _day(o.get("date")), "time": _text(o.get("time"), 5), "kind": o["kind"],
                       "amount": _num(o.get("amount")), "currency": _cur(o.get("currency")),
                       "merchant": _text(o.get("merchant"), 40), "bank": _text(o.get("bank"), 30)})
    top = [{"merchant": _text(t.get("merchant"), 40), "amount": _num(t.get("amount")), "currency": _cur(t.get("currency"))}
           for t in (raw.get("top_month") or [])[:5] if isinstance(t, dict) and _num(t.get("amount")) is not None]
    return {"updated_at": _text(raw.get("updated_at"), 32) or None,
            "access": raw.get("access") if raw.get("access") in ACCESS else "never",
            "today": _totals(raw.get("today")), "week": _totals(raw.get("week")), "month": _totals(raw.get("month")),
            "top_month": top, "recent": recent}


def overview(base: Path | None = None) -> dict:
    return {"state": "ready", "subscriptions": subscriptions(base), "spend": spend(base)}
