"""«Телефония»: все SIM-карты владельца на одной странице (Марк 2026-12-03: «у меня есть симки ещё разные
и хочу их видеть в командном центре, можно назвать телефония»). Owner only.

Список хранится на Mac mini в ``~/.agent-bridge/telephony.json`` и не попадает в репозиторий:

  {"updated_at": "...", "sims": [{"id": "megafon-ru", "operator": "megafon", "number": "+7...",
    "label": "основной", "kind": "esim", "country": "RU", "balance": 120.5, "currency": "RUB",
    "balance_on": "2026-12-03", "status": "cooling", "last_activity_on": "2026-12-01", "note": "..."}]}

Макс 2026-12-16 («хочу видеть все симкарты, которые я приобрёл в поездках… иностранные, российские, новофон
также»): страница делит список на российские и иностранные номера, знает виртуальные номера (Новофон) и
дорожные eSIM только с интернетом (Trip.com, Airalo, Klook), хранит дату покупки. Вид (Макс выбрал макет №5
«с лентой»): сверху «Мои номера» картами, ниже лента поездок; ``section`` говорит, куда идёт SIM.

Запись идёт только через ``POST /api/telephony`` (владелец) или Jarvis на Mac mini. Command Center
не пополняет баланс, не меняет тарифы и не входит в кабинеты операторов: кнопок с деньгами нет.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

MAX_SIMS = 30
STATUSES = ("active", "cooling", "blocked", "no_sms", "unknown", "archived")
KINDS = ("sim", "esim", "virtual")
BALANCE_STALE_DAYS = 30
# A Russian number unused for long can be taken back; the page warns well before the operator does.
IDLE_WARN_DAYS = 60
_ID = re.compile(r"^[a-z0-9-]{1,40}$")
_NUMBER = re.compile(r"^\+?[0-9 ()-]{5,22}$")
_COUNTRY = re.compile(r"^[A-Za-z]{2}$")  # ASCII on the raw value: "ß".upper() == "SS" must not pass
# A travel eSIM can still be switched on only while nothing says it is dead or blocked.
ACTIVATABLE = ("active", "unknown")

# What Mark can do himself when SMS stop coming. Public operator facts, no account data.
# Cooling period (since 2025-11-10): a SIM off the network for >72 h or back from abroad gets
# SMS and mobile internet blocked for 24 h; calls work. Source: t-j.ru/dont-cool-down-my-sim (2026-01-26).
OPERATORS: dict[str, dict[str, Any]] = {
    "megafon": {"name": "МегаФон", "country": "RU", "balance_ussd": "*100#", "support": "0500",
                "support_intl": "+7 800 550-05-00", "unlock_url": "https://dostup.megafon.ru",
                "cabinet_url": "https://lk.megafon.ru"},
    "beeline": {"name": "Билайн", "country": "RU", "balance_ussd": "*102#", "support": "0611",
                "support_intl": "+7 800 700-06-11", "unlock_url": "https://balance.beeline.ru/unlocked",
                "cabinet_url": "https://my.beeline.ru"},
    "t2": {"name": "Т2 (Теле2)", "country": "RU", "balance_ussd": "*105#", "support": "611",
           "support_intl": "+7 800 101-06-11", "unlock_url": "https://t2.ru/dostup",
           "cabinet_url": "https://t2.ru/lk"},
    "mts": {"name": "МТС", "country": "RU", "balance_ussd": "*100#", "support": "0890",
            "support_intl": "+7 800 250-08-90", "unlock_url": "https://captcha.mts.ru",
            "cabinet_url": "https://lk.mts.ru"},
    # Cloud telephony: a virtual number with an account balance, no SIM and no USSD.
    "novofon": {"name": "Новофон", "country": "RU", "balance_ussd": "", "support": "", "support_intl": "",
                "unlock_url": "", "cabinet_url": "https://my.novofon.ru"},
    "sfr": {"name": "SFR", "country": "FR", "balance_ussd": "", "support": "1023", "support_intl": "",
            "unlock_url": "", "cabinet_url": "https://www.sfr.fr/mon-espace-client/"},
    # Travel eSIM shops: the plan lives in the shop's app, usually data only and without a number.
    "tripcom": {"name": "Trip.com eSIM", "country": "", "balance_ussd": "", "support": "", "support_intl": "",
                "unlock_url": "", "cabinet_url": "https://fr.trip.com/m/tntorder/"},
    "airalo": {"name": "Airalo", "country": "", "balance_ussd": "", "support": "", "support_intl": "",
               "unlock_url": "", "cabinet_url": "https://www.airalo.com/my-esims"},
    "klook": {"name": "Klook eSIM", "country": "", "balance_ussd": "", "support": "", "support_intl": "",
              "unlock_url": "", "cabinet_url": "https://www.klook.com/fr/bookings/"},
    "other": {"name": "Другой оператор", "country": "", "balance_ussd": "", "support": "", "support_intl": "",
              "unlock_url": "", "cabinet_url": ""},
}


def store_path() -> Path:
    custom = os.environ.get("DASHBOARD_TELEPHONY_FILE")
    return Path(custom) if custom else Path.home() / ".agent-bridge" / "telephony.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(value: Any, limit: int = 80) -> str:
    return " ".join(str(value or "").split())[:limit]


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return round(number, 2) if math.isfinite(number) else None


def _day(value: Any) -> str | None:
    text = str(value or "")
    try:
        return date.fromisoformat(text).isoformat() if len(text) == 10 else None
    except ValueError:
        return None


def _cur(value: Any) -> str:
    text = str(value or "").upper()
    return text if text.isalpha() and len(text) == 3 else ""


def _clean_sim(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    sim_id = str(raw.get("id") or "")
    country = _text(raw.get("country"), 8)  # validated whole: "Georgia" must not become "GE"
    country = country.upper() if _COUNTRY.match(country) else ""
    operator = raw.get("operator") if raw.get("operator") in OPERATORS else None
    number = _text(raw.get("number"), 22)
    if not _ID.match(sim_id) or not operator or (number and not _NUMBER.match(number)):
        return None
    return {
        "id": sim_id, "operator": operator, "number": number,
        "label": _text(raw.get("label"), 40),
        "kind": raw.get("kind") if raw.get("kind") in KINDS else "sim",
        "country": country
        or OPERATORS[operator]["country"] or ("RU" if number.replace(" ", "").startswith("+7") else ""),
        # Shown instead of «Другой оператор» (e.g. an eSIM a coworking gave out).
        "operator_label": _text(raw.get("operator_label"), 30) if operator == "other" else "",
        "data_only": raw.get("data_only") is True,
        "bought_on": _day(raw.get("bought_on")),
        "activate_by": _day(raw.get("activate_by")),  # unused travel eSIM: last day to switch it on
        "balance": _num(raw.get("balance")), "currency": _cur(raw.get("currency")),
        "balance_on": _day(raw.get("balance_on")),
        "status": raw.get("status") if raw.get("status") in STATUSES else "unknown",
        "last_activity_on": _day(raw.get("last_activity_on")),
        "note": _text(raw.get("note"), 160),
    }


def _days_since(day: str | None, today: date) -> int | None:
    return (today - date.fromisoformat(day)).days if day else None


def _activatable(sim: dict, today: date) -> int | None:
    """Days left to switch on an unused travel eSIM, or None. One rule for the badge and the hint."""
    if not sim["data_only"] or sim["status"] not in ACTIVATABLE or not sim["activate_by"]:
        return None
    left = (date.fromisoformat(sim["activate_by"]) - today).days
    return left if left >= 0 else None


def _hints(sim: dict, today: date) -> list[dict]:
    """Plain-language warnings for one SIM, worst first. An archived SIM needs nothing done."""
    hints = []
    if sim["status"] == "archived":
        return hints
    info = OPERATORS[sim["operator"]]
    if sim["status"] in ("cooling", "no_sms"):
        ways = [f"позвонить {info['support']}" if info["support"] else "", f"открыть {info['unlock_url']}" if info["unlock_url"] else ""]
        how = " или ".join(w for w in ways if w) or "позвонить оператору"
        hints.append({"level": "warn", "text": f"SMS не приходят. Если это «период охлаждения», он снимется сам через 24 часа; быстрее — {how}."})
    if sim["status"] == "blocked":
        hints.append({"level": "bad", "text": "Номер заблокирован оператором. Нужен звонок в поддержку или салон."})
    if sim["balance"] is not None and sim["balance"] < 0:
        hints.append({"level": "bad", "text": "Баланс ниже нуля: исходящие SMS и звонки могут не работать."})
    if sim["data_only"]:  # travel data plan: no number to lose and no balance to check
        left = _activatable(sim, today)
        if left is not None:
            hints.append({"level": "info", "text": f"Если ещё не включал — её можно активировать до {sim['activate_by']} (осталось {left} дн.)."})
        return hints
    idle = _days_since(sim["last_activity_on"], today)
    if idle is not None and idle >= IDLE_WARN_DAYS:
        hints.append({"level": "warn", "text": f"Номером не пользовались {idle} дн. Сделай платное действие (SMS или звонок), чтобы оператор его не забрал."})
    stale = _days_since(sim["balance_on"], today)
    if sim["balance"] is None or stale is None:
        hints.append({"level": "info", "text": f"Баланс неизвестен. Проверка: {info['balance_ussd']} с этой SIM." if info["balance_ussd"] else "Баланс неизвестен."})
    elif stale >= BALANCE_STALE_DAYS:
        hints.append({"level": "info", "text": f"Баланс проверяли {stale} дн. назад."})
    return hints


def overview(path: Path | None = None, today: date | None = None) -> dict:
    raw = _read(path or store_path())
    today = today or datetime.now(timezone.utc).date()
    sims = []
    seen = set()
    for item in (raw.get("sims") if isinstance(raw.get("sims"), list) else [])[:MAX_SIMS]:
        sim = _clean_sim(item)
        if not sim or sim["id"] in seen:
            continue
        seen.add(sim["id"])
        info = OPERATORS[sim["operator"]]
        sim["operator_name"] = sim["operator_label"] or info["name"]
        sim["group"] = "ru" if sim["country"] == "RU" else "foreign"
        sim["section"] = "trips" if sim["data_only"] or sim["status"] == "archived" else "wallet"
        sim["usable"] = _activatable(sim, today) is not None
        sim["help"] = {key: info[key] for key in ("balance_ussd", "support", "support_intl", "unlock_url", "cabinet_url")}
        sim["hints"] = _hints(sim, today)
        sims.append(sim)
    order = {"blocked": 0, "cooling": 1, "no_sms": 1, "unknown": 2, "active": 3, "archived": 4}
    # Problems first; inside a status the latest purchase first.
    sims.sort(key=lambda s: (order[s["status"]], -date.fromisoformat(s["bought_on"] or "0001-01-01").toordinal(),
                             s["operator_name"], s["label"]))
    problems = sum(1 for s in sims if s["status"] in ("blocked", "cooling", "no_sms")
                   or any(h["level"] == "bad" for h in s["hints"]))
    return {"state": "ready", "updated_at": _text(raw.get("updated_at"), 32) or None, "sims": sims,
            "problems": problems, "operators": {k: v["name"] for k, v in OPERATORS.items()},
            "statuses": list(STATUSES), "kinds": list(KINDS)}


def change(body: Any, path: Path | None = None, now: datetime | None = None) -> dict:
    """Owner write: {"action": "save", "sim": {...}} or {"action": "delete", "id": "..."}."""
    if not isinstance(body, dict):
        raise ValueError("object_required")
    path = path or store_path()
    raw = _read(path)
    sims = [s for s in (raw.get("sims") if isinstance(raw.get("sims"), list) else []) if isinstance(s, dict)]
    action = body.get("action")
    if action == "save":
        sim = _clean_sim(body.get("sim"))
        if not sim:
            raise ValueError("invalid_sim")
        sims = [s for s in sims if s.get("id") != sim["id"]] + [sim]
        if len(sims) > MAX_SIMS:
            raise ValueError("too_many_sims")
    elif action == "delete":
        sim_id = body.get("id")
        if not isinstance(sim_id, str) or not any(s.get("id") == sim_id for s in sims):
            raise LookupError("sim_not_found")
        sims = [s for s in sims if s.get("id") != sim_id]
    else:
        raise ValueError("unknown_action")
    stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False, suffix=".tmp") as handle:
        json.dump({"updated_at": stamp, "sims": sims}, handle, ensure_ascii=False, indent=2)
        temp = Path(handle.name)
    os.chmod(temp, 0o600)  # phone numbers: owner file only
    temp.replace(path)
    return overview(path)
