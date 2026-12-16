"""«Спросить» по всему Командному центру (Макс 16.12: «агент по команд центру должен отвечать по всей инфе по команд
центру»): короткая сводка всех вкладок для подсказки модели.

Устройство (упрощено по ревью #367, круг 2, Макс 16.12: «Упростить и круг»):
- один фоновый поток (`Digest.start`) пересобирает сводку раз в REFRESH_SECONDS, первый раз — при старте сервера;
- вопрос не ждёт ничего: подсказка берёт последнюю готовую сводку (`Digest.text`) или строку PENDING;
- каждая часть источника читается в своём потоке, и у части не бывает двух чтений сразу: пока прошлое не закончилось,
  новое не ставится. Упавшее чтение оставляет прошлые данные, медленное — тоже; раздел со старыми данными помечен
  временем. Круг ждёт чтения не дольше ROUND_WAIT и собирает текст из того, что есть;
- раздел пишут только render_*-функции из выбранных полей вкладки (числа, статусы, названия, даты, счёт) — без
  заметок, сырых сообщений, токенов, настроек, номеров и подписей SIM-карт. assistant_scrub.scrub — страховка поверх;
- у раздела предел SECTION_LIMIT, у всей сводки TOTAL_LIMIT; не влезший раздел остаётся строкой «не влезло»;
- источники только читают (тест test_assistant_digest_readonly).
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from .assistant_scrub import scrub

__all__ = ["Digest", "Source", "build", "scrub"]

SECTION_LIMIT = 2500
TOTAL_LIMIT = 30000
REFRESH_SECONDS = 60
ROUND_WAIT = 20.0  # сколько круг ждёт свежих чтений; опоздавшие допишутся к следующему кругу
NO_DATA = "нет данных"
PENDING = "сводка вкладок ещё собирается (сервер только что запустился): цифр других вкладок пока нет"


@dataclass(frozen=True)
class Source:
    """Раздел сводки. `load` — одна функция или словарь частей {имя: функция}: части читаются отдельно, и часть без
    данных приходит в `render` как None, не опустошая весь раздел."""
    key: str
    title: str
    load: Callable[[], Any] | dict[str, Callable[[], Any]]
    render: Callable[[Any], str]

    def parts(self) -> dict[str, Callable[[], Any]]:
        return self.load if isinstance(self.load, dict) else {"": self.load}


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    tail = "\n…"
    cut = text[: max(0, limit - len(tail))]
    if "\n" in cut[limit // 2:]:
        cut = cut[: cut.rindex("\n")]
    return cut.rstrip() + tail


class Digest:
    """Сводка всех вкладок, которую собирает один фоновый поток. `text()` и `extra()` отдают готовое и не ждут."""

    def __init__(self, sources: Callable[[], list[Source]], *, extras: dict[str, Callable[[], Any]] | None = None,
                 interval: float = REFRESH_SECONDS, round_wait: float = ROUND_WAIT,
                 clock: Callable[[], float] = time.time, section_limit: int = SECTION_LIMIT,
                 total_limit: int = TOTAL_LIMIT):
        self._sources = sources
        self._extras = dict(extras or {})  # данные рядом со сводкой (например «Архитектура»), без своего раздела
        self._interval = interval
        self._round_wait = round_wait
        self._clock = clock  # время данных: возраст раздела и пометка «данные на ЧЧ:ММ»
        self._section_limit = section_limit
        self._total_limit = total_limit
        self._lock = threading.Lock()
        self._round = threading.Lock()  # круг сборки один за раз
        self._thread: threading.Thread | None = None
        self._loading: dict[str, threading.Thread] = {}
        self._payloads: dict[str, tuple[Any, float]] = {}  # часть → (данные, когда прочитаны)
        self._text: str | None = None

    # ── для подсказки: только готовое ──

    def text(self) -> str:
        with self._lock:
            return self._text or PENDING

    def extra(self, name: str) -> Any:
        with self._lock:
            kept = self._payloads.get(f"extra:{name}")
        return kept[0] if kept else None

    def extra_note(self, name: str) -> str:
        """Пометка возраста для данных рядом со сводкой, как у разделов: пусто, пока чтение свежее (ревью #367, круг 3).
        Зависшее чтение оставляет старый снимок — тогда модель видит, на какое время эти данные."""
        with self._lock:
            kept = self._payloads.get(f"extra:{name}")
        return self._stale_note(kept[1]) if kept else ""

    def _stale_note(self, at: float) -> str:
        if self._clock() - at <= 3 * self._interval:
            return ""
        return f"(данные на {time.strftime('%d.%m %H:%M', time.localtime(at))}: свежее чтение не пришло)"

    # ── фоновый поток ──

    def start(self) -> None:
        """Запустить фоновую сборку (повторный вызов ничего не делает)."""
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._loop, name="cc-digest", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                self.refresh()
            except Exception:  # noqa: BLE001 - the next round tries again
                pass
            time.sleep(self._interval)

    def refresh(self) -> bool:
        """Один круг: поставить чтения, подождать их до ROUND_WAIT, собрать текст. Круг идёт уже — False."""
        if not self._round.acquire(blocking=False):
            return False
        try:
            try:
                sources = list(self._sources())
            except Exception:  # noqa: BLE001 - no digest is still an answer: the page text and the map remain
                sources = []
            loads = {f"{s.key}:{name}": loader for s in sources for name, loader in s.parts().items()}
            loads.update({f"extra:{name}": loader for name, loader in self._extras.items()})
            threads = [self._kick(key, loader) for key, loader in loads.items()]
            until = time.monotonic() + self._round_wait
            for thread in threads:
                thread.join(max(0.0, until - time.monotonic()))
            text = self._assemble(sources) or NO_DATA
            with self._lock:
                self._text = text
            return True
        finally:
            self._round.release()

    def join(self, timeout: float) -> bool:
        """Дождаться всех идущих чтений (для тестов). True — все закончились."""
        until = time.monotonic() + timeout
        with self._lock:
            threads = list(self._loading.values())
        for thread in threads:
            thread.join(max(0.0, until - time.monotonic()))
        return not any(thread.is_alive() for thread in threads)

    def _kick(self, key: str, loader: Callable[[], Any]) -> threading.Thread:
        with self._lock:
            running = self._loading.get(key)
            if running is not None and running.is_alive():
                return running  # прошлое чтение ещё идёт: второе не ставим
            thread = threading.Thread(target=self._load, args=(key, loader), name=f"cc-digest:{key}", daemon=True)
            self._loading[key] = thread
            thread.start()
            return thread

    def _load(self, key: str, loader: Callable[[], Any]) -> None:
        try:
            value = loader()
        except Exception:  # noqa: BLE001 - a failed read keeps the previous data
            return
        with self._lock:
            self._payloads[key] = (value, self._clock())

    # ── текст (в фоновом потоке) ──

    def _section(self, source: Source) -> str | None:
        with self._lock:
            kept = {name: self._payloads.get(f"{source.key}:{name}") for name in source.parts()}
        present = [k for k in kept.values() if k is not None]
        if not present:
            return None
        payload: Any = ({name: k[0] if k else None for name, k in kept.items()} if isinstance(source.load, dict)
                        else present[0][0])
        try:
            raw = str(source.render(payload) or "")[: self._section_limit * 20]
            body = _clip(scrub(raw), self._section_limit)
        except Exception:  # noqa: BLE001 - a broken renderer only empties its own section
            return None
        if not body:
            return None
        note = self._stale_note(min(at for _, at in present))
        if note:
            body = _clip(body, self._section_limit - 60) + "\n" + note.replace("(данные на ", "(данные раздела на ", 1)
        return body

    def _assemble(self, sources: list[Source]) -> str:
        parts, used = [], 0
        for source in sources:
            section = f"### {source.title} (?tab={source.key})\n{self._section(source) or NO_DATA}"
            if used + len(section) + 2 > self._total_limit:
                section = f"### {source.title} (?tab={source.key})\nне влезло в сводку — смотри вкладку"
                if used + len(section) + 2 > self._total_limit:
                    break
            parts.append(section)
            used += len(section) + 2
        return "\n\n".join(parts)


def build(sources: list[Source], *, round_wait: float = 5.0, section_limit: int = SECTION_LIMIT,
          total_limit: int = TOTAL_LIMIT) -> str:
    """Одна сводка без фонового потока (тесты): один круг, ждёт чтения не дольше `round_wait`."""
    digest = Digest(lambda: sources, round_wait=round_wait, section_limit=section_limit, total_limit=total_limit)
    digest.refresh()
    return digest.text()

# ── Формат ──────────────────────────────────────────────────────────────────────────────────────────

_CUR = {"RUB": "₽", "EUR": "€", "USD": "$", "GBP": "£"}


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def money(amount: Any, currency: str = "RUB") -> str:
    number = _num(amount)
    if number is None:
        return "?"
    sign = "−" if number < 0 else ""
    whole, frac = divmod(round(abs(number) * 100), 100)
    text = f"{whole:,}".replace(",", " ") + (f",{frac:02d}" if frac else "")
    return f"{sign}{text} {_CUR.get(str(currency or '').upper(), str(currency or '').upper())}".strip()


def cents(value: Any) -> str:
    number = _num(value)
    return "?" if number is None else money(number / 100, "RUB")


def totals(value: Any) -> str:
    if not isinstance(value, dict) or not value:
        return "—"
    return ", ".join(money(amount, cur) for cur, amount in value.items() if _num(amount) is not None) or "—"


def hours(minutes: Any) -> str:
    number = _num(minutes)
    if number is None:
        return "?"
    return f"{int(number) // 60} ч {int(number) % 60:02d} мин" if number >= 60 else f"{int(number)} мин"


def _t(value: Any, limit: int = 120) -> str:
    # Сначала очистка, потом обрезка (ревью #367, круг 9): обрезка не отрывает метку («…verification c…») от кода.
    text = scrub(re.sub(r"\s+", " ", str(value if value is not None else "")).strip())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _bullets(rows: list[str], limit: int, more_label: str = "ещё") -> list[str]:
    rows = [r for r in rows if r]
    out = [f"- {r}" for r in rows[:limit]]
    if len(rows) > limit:
        out.append(f"- …{more_label} {len(rows) - limit}")
    return out


def _pct(value: Any) -> str:
    """Как на вкладке: десятые доли остаются (+0,4%, а не +0%), совсем малые — сотые; знак по исходному числу."""
    number = _num(value)
    if number is None:
        return ""
    digits = 2 if number and abs(number) < 0.1 else 1
    shown = f"{abs(number):.{digits}f}".rstrip("0").rstrip(".").replace(".", ",")
    sign = "+" if number > 0 else "−" if number < 0 else ""
    return f"{sign}{shown}%"


# ── Вкладки ─────────────────────────────────────────────────────────────────────────────────────────

def render_today(payload: dict) -> str:
    today, work = _dict(payload.get("today")), _dict(payload.get("work"))
    lines = []
    if today.get("state") == "ready" or today.get("date"):
        weather = _dict(today.get("weather"))
        if weather:
            lines.append(f"Дата {today.get('date', '?')}. Погода: {_t(weather.get('text'), 40)}, сейчас {weather.get('now')}°, "
                         f"{weather.get('min')}…{weather.get('max')}°, дождь {weather.get('rain')}%.")
        levels = _dict(today.get("levels"))
        if levels:
            lines.append("Уровни дня (0–100): тело {body}, дела {tasks}, общение {talk}, день {day}.".format(
                **{k: levels.get(k, "—") for k in ("body", "tasks", "talk", "day")}))
        main = _dict(today.get("main"))
        if main:
            lines.append(f"Главные дела: сделано {main.get('done', 0)} из {main.get('total', 0)}.")
            lines += _bullets([_t(i.get("text") if isinstance(i, dict) else i) for i in _list(main.get("items"))], 8)
        week = _dict(today.get("week"))
        if week:
            lines.append(f"Неделя (до {week.get('to', '?')}): {week.get('done', 0)} из {week.get('total', 0)}.")
            lines += _bullets([f"{_t(i.get('text'))} {i.get('mark', '')}".strip() for i in _list(week.get("items"))
                               if isinstance(i, dict)], 6)
        talk = _dict(today.get("talk"))
        if talk:
            lines.append(f"Переписки: активных {talk.get('active', 0)}, ждут ответа {talk.get('waiting', 0)}, "
                         f"самая старая {talk.get('oldest_days', 0)} дн.")
        sport = _dict(today.get("sport"))
        if sport:
            lines.append(f"Спорт: сегодня {'был' if sport.get('today') else 'не было'}, за неделю {sport.get('week', 0)} "
                         f"из {sport.get('goal', '?')}.")
    traction = _dict(work.get("traction"))
    if traction:
        last, prev = _dict(traction.get("last_7")), _dict(traction.get("previous_7"))
        lines.append(f"Работа агентов за 7 дней: {hours(last.get('total_minutes'))} (до этого {hours(prev.get('total_minutes'))}), "
                     f"PR влито {last.get('prs_merged', 0)}, коммитов {last.get('commits', 0)}, "
                     f"серия {traction.get('streak_days', 0)} дн.")
    day = _dict(work.get("day"))
    if day:
        lines.append(f"За {day.get('date', '?')}: {hours(day.get('total_minutes'))}, сессий {day.get('sessions', 0)}, "
                     f"проектов {day.get('project_count', 0)}, PR влито {day.get('prs_merged', 0)}.")
        summary = _dict(day.get("summary"))
        if summary.get("headline"):
            lines.append(f"Итог дня: {_t(summary.get('headline'), 300)}")
        lines += _bullets([f"{_t(p.get('name'), 40)}: {_t('; '.join(map(str, _list(p.get('bullets'))[:2])), 200)}"
                           for p in _list(summary.get("projects")) if isinstance(p, dict)], 8, "проектов ещё")
        merged = [_t(pr.get("title"), 90) for pr in _list(day.get("merged")) if isinstance(pr, dict)]
        if merged:
            lines.append("Влитые PR:")
            lines += _bullets(merged, 8)
    return "\n".join(lines)


_WEEK_DAY = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}(?:\.\d{2,4})?")


def render_weekly(weeks: Any) -> str:
    weeks = _dict(weeks).get("weeks") if isinstance(weeks, dict) else weeks
    lines = []
    for week in _list(weeks)[:2]:
        if not isinstance(week, dict):
            continue
        story = _dict(week.get("story"))
        # Заголовок — из проверенных дат, не `title` (ревью #367, круг 4): у старой недели из одного Markdown
        # `title` — первая строка отчёта.
        start, end = (v if isinstance(v, str) and _WEEK_DAY.fullmatch(v) else "?" for v in (week.get("from"), week.get("to")))
        head = f"Неделя {start} — {end}"
        # Только поля сводки недели (story). Сырой отчёт недели (`text`, Markdown заметок) сюда не идёт никогда
        # (ревью #367, круг 3): у старой недели без сводки — только название и даты.
        gist = _t(story.get("gist"), 400)
        lines.append(f"{head}: {gist}" if gist
                     else f"{head}: короткой сводки нет, отчёт — на вкладке [Итоги недели](?tab=weekly)")
        lines += _bullets([f"{_t(i.get('name'), 40)}: {_t(i.get('text'), 200)}" for i in _list(story.get("items"))
                           if isinstance(i, dict)], 7)
    return "\n".join(lines)


def render_growth(payload: dict) -> str:
    growth, iterations = _dict(payload.get("growth")), _dict(payload.get("iterations"))
    lines = []
    for level in _list(iterations.get("levels")):
        current = _dict(_dict(level).get("current"))
        if current:
            lines.append(f"Итерация «{_t(level.get('name'), 20)}» ({current.get('from', '?')} — {current.get('to', '?')}): "
                         f"{_t(current.get('title'), 80)}; цель: {_t(current.get('goal'), 160)}; "
                         f"сделано {current.get('done', 0)} из {current.get('total', 0)}, осталось {current.get('days_left', '?')} дн.")
    areas = [a for a in _list(growth.get("areas")) if isinstance(a, dict)]
    if areas:
        lines.append(f"Точки роста ({len(areas)}):")
        lines += _bullets([f"{_t(a.get('title'), 60)} — шагов {_dict(a.get('progress')).get('done', 0)} из "
                           f"{_dict(a.get('progress')).get('total', 0)}" for a in areas], 12)
    return "\n".join(lines)


_SUB_STATUS = {"active": "активна", "trial": "пробная", "failed": "оплата не прошла", "stale": "давно не было писем",
               "canceled": "отменена"}
_CYCLE = {"monthly": "в месяц", "quarterly": "в квартал", "yearly": "в год"}
_SOURCE_STATE = {"stale": "давно не обновлялся", "no_access": "нет доступа", "never": "ещё не подключён", "off": "выключен"}
_SESSION_STATE = {"working": "работает", "waiting": "ждёт Макса", "approve": "ждёт разрешения", "done": "закончила",
                  "stopped": "остановлена"}


def render_money(p: dict) -> str:
    spend, fin, subs = _dict(p.get("spend")), _dict(p.get("finance")), _dict(p.get("subscriptions"))
    stats, advice = p.get("stats"), p.get("advice")
    lines = []
    # Статистика и советы первыми: на них опирается ответ «куда лучше тратить» (Макс 16.12).
    # Как вкладка: статистика готова, когда есть хоть один полный месяц, иначе «копится».
    if not isinstance(stats, dict) or not any(isinstance(m, dict) and m.get("complete") is True
                                              for m in _list(stats.get("months"))):
        lines.append("Статистика по месяцам: ещё копится (полных месяцев пока нет).")
    else:
        lines.append(f"Статистика (в рублях, с {stats.get('since') or '?'}, обновлена {stats.get('updated_at') or '?'}): "
                     f"средний месяц {cents(stats.get('average_month_cents'))}.")
        months = [m for m in _list(stats.get("months")) if isinstance(m, dict)][-6:]
        lines += _bullets([f"{m.get('month')}: {cents(m.get('total_cents'))}"
                           + ("" if m.get("complete") else f" (неполный, дней с данными {m.get('days_with_data') or '?'})")
                           for m in months], 6)
        cats = [c for c in _list(stats.get("categories")) if isinstance(c, dict)]
        if cats:
            lines.append("Категории (в среднем за месяц / прошлый месяц / изменение / доля):")
            lines += _bullets([f"{_t(c.get('label'), 30)}: {cents(c.get('avg_cents'))} / {cents(c.get('last_cents'))}"
                               f" / {_pct(c.get('change_pct')) or '—'} / "
                               + (f"{c['share_pct']:.0f}%" if _num(c.get("share_pct")) is not None else "—") for c in cats], 12)
        unconverted = [u for u in _list(stats.get("unconverted")) if isinstance(u, dict)]
        if unconverted:
            lines.append("Не пересчитано в рубли: " + ", ".join(money((_num(u.get("cents")) or 0) / 100, u.get("currency"))
                                                                for u in unconverted))
    if not isinstance(advice, dict):
        lines.append("Советы агента: пока нет.")
    else:
        state = {"ok": "свежие", "stale": "устарели", "error": "ошибка"}.get(advice.get("status"), "?")
        lines.append(f"Советы агента ({state}, по данным на {advice.get('based_on') or '?'}):")
        lines += _bullets([f"{_t(a.get('title'), 80)} — {_t(a.get('text'), 300)}"
                           + (f" (экономия ~{cents(a.get('saving_cents'))})" if a.get("saving_cents") else "")
                           for a in _list(advice.get("items")) if isinstance(a, dict)], 5)
    if spend:
        lines.append(f"Траты (на {spend.get('as_of') or '?'}): сегодня {totals(spend.get('today'))}; неделя "
                     f"{totals(spend.get('week'))}; месяц {totals(spend.get('month'))}; тот же период прошлого месяца "
                     f"{totals(spend.get('prev_month_same_days'))}.")
        for cur, rows in _dict(spend.get("month_categories")).items():
            lines.append(f"Категории месяца ({cur}): " + ", ".join(f"{_t(r.get('label'), 30)} {money(r.get('amount'), cur)}"
                                                                   for r in _list(rows)[:8] if isinstance(r, dict)))
        top = [t for t in _list(spend.get("top_month")) if isinstance(t, dict)]
        if top:
            lines.append("Крупнее всего за месяц: " + ", ".join(f"{_t(t.get('merchant'), 30)} {money(t.get('amount'), t.get('currency'))}"
                                                               for t in top[:5]))
        stale = [f"{k} — {_SOURCE_STATE.get(_dict(v).get('state'), _dict(v).get('state'))}"
                 for k, v in _dict(spend.get("sources")).items() if _dict(v).get("state") not in (None, "ok")]
        if stale:
            lines.append("Источники трат с вопросами: " + ", ".join(stale))
    for cur, rows in _dict(fin.get("budget")).items():
        lines.append(f"Бюджет месяца ({cur}): " + ", ".join(
            f"{_t(r.get('category'), 30)} {money(r.get('spent'), cur)}" + (f" из {money(r.get('plan'), cur)}" if _num(r.get('plan')) else "")
            for r in _list(rows)[:10] if isinstance(r, dict)))
    due = [d for d in _list(fin.get("due")) if isinstance(d, dict)]
    if due:
        status = {"overdue": "просрочено", "due": "к оплате", "check": "проверить", "plan": "в плане", "auto": "автоплатёж"}
        lines.append(f"К оплате ({len(due)}):")
        lines += _bullets([f"{status.get(d.get('status'), d.get('status'))}: {_t(d.get('title'), 70)}"
                           + (f", {money(d.get('amount'), d.get('currency'))}" if _num(d.get("amount")) is not None else "")
                           + (f", срок {d.get('due')}" if d.get("due") else "") for d in due], 10)
    services = [s for s in _list(subs.get("services")) if isinstance(s, dict)]
    if services:
        active = [s for s in services if s.get("status") == "active"]
        lines.append(f"Подписки: всего {len(services)}, активных {len(active)}, в месяц {totals(subs.get('monthly_totals'))}.")
        lines += _bullets([f"{_t(s.get('service'), 40)} — {_SUB_STATUS.get(s.get('status'), s.get('status'))}"
                           + (f", {money(s.get('amount'), s.get('currency'))}" if _num(s.get("amount")) is not None else "")
                           + (f" ({_CYCLE.get(s.get('cycle'), s.get('cycle'))})" if s.get("cycle") else "")
                           + (f", следующая {s.get('next_on')}" if s.get("next_on") else "") for s in services], 12, "подписок ещё")
    alerts = [a for a in _list(subs.get("alerts")) + _list(subs.get("failures")) if isinstance(a, dict)]
    if alerts:
        lines.append(f"Сигналы подписок ({len(alerts)}): " + ", ".join(_t(a.get("service"), 30) for a in alerts[:6]))
    return "\n".join(lines)


def render_tasks(payload: dict) -> str:
    lines = []
    cards = payload.get("cards")
    if isinstance(cards, list):
        names = {"todo": "сделать", "doing": "в работе", "waiting": "жду", "done": "сделано"}
        by_status: dict[str, list] = {}
        for card in cards:
            if isinstance(card, dict):
                by_status.setdefault(str(card.get("status")), []).append(card)
        lines.append(f"Канбан: открытых задач {sum(len(v) for k, v in by_status.items() if k != 'done')}.")
        for status, rows in by_status.items():
            lines.append(f"{names.get(status, status)} ({len(rows)}):")
            lines += _bullets([f"{_t(c.get('title'), 90)} [{_t(c.get('project'), 30)}]"
                               + (f", срок {c.get('due')}" if c.get("due") else "") for c in rows], 10)
    calls = [c for c in _list(_dict(payload.get("calls")).get("calls")) if isinstance(c, dict)]
    open_steps = []
    for call in calls:
        for step in _list(call.get("steps")):
            if isinstance(step, dict) and not step.get("done"):
                open_steps.append(f"{_t(step.get('text'), 100)} (звонок «{_t(call.get('title'), 50)}», {call.get('date', '?')})")
    if calls:
        lines.append(f"Задачи из звонков: звонков {len(calls)}, открытых шагов {len(open_steps)}.")
        lines += _bullets(open_steps, 10)
    return "\n".join(lines)


def render_context(payload: dict) -> str:
    meetings = [m for m in _list(_dict(payload).get("meetings")) if isinstance(m, dict)]
    lines = [f"Записи встреч и звонков: всего {payload.get('total', len(meetings))}."] if meetings else []
    lines += _bullets([f"{str(m.get('start') or '?')[:16].replace('T', ' ')} — {_t(m.get('title'), 80)}"
                       + (f", {m.get('duration_min')} мин" if m.get("duration_min") else "")
                       + (f", людей {len(_list(m.get('people')))}" if m.get("people") else "")
                       for m in meetings], 12, "встреч ещё")
    return "\n".join(lines)


def render_platforms(payload: dict) -> str:
    projects = [p for p in _list(_dict(payload).get("projects")) if isinstance(p, dict)]
    lines = []
    for p in projects[:14]:
        tasks = "; ".join(_t(t, 60) for t in _list(p.get("tasks"))[:3])
        lines.append(f"- {_t(p.get('name'), 50)} — {_t(p.get('status'), 40)}" + (f". Дальше: {tasks}" if tasks else ""))
    return "\n".join(lines)


def render_documents(p: dict) -> str:
    if not isinstance(p, dict):
        return ""
    counts = _dict(_dict(p.get("operations")).get("counts"))
    lines = [f"Документы DOCXX: в каталоге {p.get('catalog_count', '?')}, ждут разбора {p.get('pending', 0)}, "
             f"на проверке у Макса {p.get('review_count', 0)}, состояние {p.get('state', '?')}."]
    if counts:
        lines.append("Операции: " + ", ".join(f"{k} {v}" for k, v in counts.items() if v))
    warnings = _list(p.get("warnings"))
    if warnings:
        lines.append(f"Предупреждений: {len(warnings)} — смотри вкладку [Документы](?tab=documents).")
    records = [r for r in _list(p.get("records")) if isinstance(r, dict)]
    if records:  # имена файлов документов не идут: только счёт по видам
        lines.append(f"Последние записи ({len(records)}): " + _counts([_t(r.get("label") or r.get("status"), 40) for r in records]) + ".")
    return "\n".join(lines)


MEDIA_FACTORY_NOTE = "Контент-завод (публикации, метрики, цепочки): в сводке нет — смотри вкладку [Медиа](?tab=media)."


def render_media(payload: dict) -> str:
    linkedin, personal = (_dict(_dict(payload).get(k)) for k in ("linkedin", "personal"))
    # Счётчики контент-завода сводка не читает: вкладка читает базу через open_db, а он пишет (ревью #367, круг 2).
    lines = [MEDIA_FACTORY_NOTE]
    schedule = _dict(linkedin.get("schedule"))
    posts = [p for p in _list(schedule.get("posts")) if isinstance(p, dict)]
    if posts:
        lines.append("LinkedIn, ближайшие посты:")
        lines += _bullets([f"{str(p.get('due_at') or '?')[:16].replace('T', ' ')} — {_t(p.get('title'), 80)} ({p.get('state')})"
                           for p in posts], 5)
    budget = _dict(schedule.get("budget"))
    if budget:
        lines.append(f"LinkedIn сегодня: опубликовано {budget.get('published', 0)} из {budget.get('limit', '?')}.")
    news = [n for n in _list(linkedin.get("news")) if isinstance(n, dict)]
    if news:
        lines.append(f"Новостей в ленте: {len(news)}.")
    items = [i for i in _list(personal.get("items")) if isinstance(i, dict)]
    if items:
        lines.append(f"Личные медиа: {len(items)}, последнее — {_t(items[0].get('title'), 60)}.")
    return "\n".join(lines)


def render_agents(payload: dict) -> str:
    live, board = _dict(payload.get("live")), _dict(payload.get("board"))
    sessions = [s for s in _list(live.get("sessions")) if isinstance(s, dict)]
    lines = []
    if sessions:
        states: dict[str, int] = {}
        for s in sessions:
            state = _SESSION_STATE.get(s.get("state"), str(s.get("state")))
            states[state] = states.get(state, 0) + 1
        lines.append(f"Сессии агентов сейчас: {len(sessions)} (" + ", ".join(f"{k} {v}" for k, v in states.items()) + ").")
        lines += _bullets([f"{_t(s.get('title'), 70)} — {s.get('tool')}, {_t(s.get('project'), 30)}, {s.get('machine')}, "
                           f"{_SESSION_STATE.get(s.get('state'), s.get('state'))}"
                           for s in sessions if not s.get("quiet")], 12, "сессий ещё")
    for column in _list(board.get("columns")):
        column = _dict(column)
        cards = [c for c in _list(column.get("cards")) if isinstance(c, dict)]
        lines.append(f"Доска «{_t(column.get('title'), 30)}»: {len(cards)}")
        lines += _bullets([_t(c.get("title"), 90) for c in cards], 5)
    return "\n".join(lines)


def render_decisions(payload: dict) -> str:
    decisions = [d for d in _list(_dict(payload).get("decisions")) if isinstance(d, dict)]
    lines = [f"Выборы, которые ждут Макса: {len(decisions)}."]
    lines += _bullets([f"{_t(d.get('department'), 30)} / {_t(d.get('project'), 30)}: {_t(d.get('question'), 160)}"
                       + (" Варианты: " + "; ".join(_option(o) for o in _list(d.get("options"))[:4])
                          if d.get("options") else "") for d in decisions], 8)
    activity = [a for a in _list(payload.get("activity")) if isinstance(a, dict)]
    if activity:
        lines.append(f"Недавняя активность отделов: {len(activity)} событий.")
    return "\n".join(lines)


def _option(option: Any) -> str:
    if isinstance(option, dict):
        return _t(option.get("label") or option.get("title") or option.get("text") or "", 50)
    return _t(option, 50)


def _system_line(name: str, data: Any) -> str:
    if not isinstance(data, dict) or not data:
        return f"{name}: нет данных (машина не ответила вовремя)."
    system = _dict(data.get("system"))
    services = [s for s in _list(data.get("services_detailed") or data.get("services")) if isinstance(s, dict)]
    bad = [_t(s.get("name"), 40) for s in services if str(s.get("status")) not in ("running", "ok", "idle", "scheduled")]
    line = f"{name}: "
    if system:
        line += (f"CPU {system.get('cpu_percent', '?')}%, память {system.get('memory_used_gb', '?')}/{system.get('memory_total_gb', '?')} ГБ, "
                 f"диск {system.get('disk_used_gb', '?')}/{system.get('disk_total_gb', '?')} ГБ, работает {_t(system.get('uptime'), 30)}. ")
    if services:
        line += f"Служб {len(services)}, с проблемой {len(bad)}" + (f": {', '.join(bad[:8])}" if bad else "") + "."
    return line.strip()


def render_machines(payload: dict) -> str:
    lines = [_system_line("Mac mini", payload.get("mini")), _system_line("MacBook Air", payload.get("air")),
             _system_line("MacBook Pro", payload.get("pro"))]
    care = _dict(payload.get("care"))
    if care.get("ok"):
        thermal, swap = _dict(care.get("thermal")), _dict(care.get("swap"))
        lines.append(f"Mac mini, уход: CPU {thermal.get('cpu_c', '?')} °C (давление {thermal.get('pressure', '?')}), своп "
                     f"{swap.get('used_gb', '?')}/{swap.get('total_gb', '?')} ГБ, обновлений ждут {len(_list(_dict(care.get('updates')).get('pending')))}, "
                     f"файрвол {'включён' if _dict(care.get('firewall')).get('enabled') else 'выключен'}.")
        top = [f"{_t(p.get('name'), 30)} {p.get('cpu')}%" for p in _list(care.get("top_processes")) if isinstance(p, dict)]
        if top:
            lines.append("Больше всего CPU: " + ", ".join(top[:3]))
        hygiene = _dict(care.get("hygiene"))
        if hygiene.get("headline"):
            lines.append(f"Уборка: {_t(hygiene.get('headline'), 160)}")
    frame = _dict(payload.get("frame"))
    if frame.get("ok"):
        beads = _dict(frame.get("beads"))
        lines.append(f"Каркас: бидов открыто {beads.get('open', 0)}, новых {beads.get('new', 0)}, закрыто {beads.get('closed', 0)}; "
                     f"ночь {'прошла хорошо' if frame.get('night_ok') else 'с проблемами'}"
                     + (f"; упавшие службы: {', '.join(_t(s, 40) for s in _list(frame.get('failed_services'))[:6])}"
                        if frame.get("failed_services") else "") + ".")
    return "\n".join(lines)


_SIM_STATUS = {"active": "активна", "cooling": "охлаждение", "blocked": "заблокирована", "no_sms": "не приходят SMS",
               "unknown": "неизвестно", "archived": "в архиве"}


def _counts(values: list[str]) -> str:
    seen: dict[str, int] = {}
    for value in values:
        seen[value] = seen.get(value, 0) + 1
    return ", ".join(f"{k} {v}" for k, v in seen.items())


def render_telephony(payload: dict) -> str:
    """Только счёт и статусы (ревью #367): ни номеров, ни подписей, ни балансов, ни подсказок — в них бывают цифры номера."""
    sims = [s for s in _list(_dict(payload).get("sims")) if isinstance(s, dict)]
    if not sims:
        return ""
    problems = _num(_dict(payload).get("problems"))
    lines = [f"SIM-карт {len(sims)}, с проблемами {int(problems) if problems is not None else '?'}."]
    lines.append("По статусу: " + _counts([_SIM_STATUS.get(s.get("status"), "неизвестно") for s in sims]) + ".")
    # Название — только из фиксированного справочника по коду оператора (ревью #367, круг 4): `operator_name`
    # у «Другого оператора» — подпись, которую ввёл владелец, в ней может быть что угодно.
    names = {k: v for k, v in _dict(_dict(payload).get("operators")).items() if isinstance(k, str) and isinstance(v, str)}
    operators = [names.get(s.get("operator"), "другой") for s in sims if s.get("operator") is not None]
    if operators:
        lines.append("Операторы: " + _counts([_t(o, 20) for o in operators]) + ".")
    countries = [s.get("country") for s in sims if isinstance(s.get("country"), str) and re.fullmatch(r"[A-Z]{2}", s["country"])]
    if countries:
        lines.append("Страны: " + _counts(countries) + ".")
    lines.append("Номера, подписи и балансы — на вкладке [SIM-карты](?tab=telephony).")
    return "\n".join(lines)


def render_rules(payload: dict) -> str:
    rules, mode, vpn = _dict(payload.get("rules")), _dict(payload.get("claude_mode")), _dict(payload.get("ru_vpn"))
    lines = []
    if mode:
        lines.append(f"Права Claude Code на Mac mini: режим {mode.get('mode', '?')} (переключатель {mode.get('agent', '?')}).")
    if vpn:
        lines.append(f"Российский VPN: {vpn.get('state', '?')} (переключатель {vpn.get('agent', '?')}).")
    for group in _list(rules.get("groups")):
        group = _dict(group)
        files = [_t(_dict(f).get("title"), 60) for f in _list(group.get("files"))]
        lines.append(f"{_t(group.get('title'), 40)} ({len(files)}): " + ", ".join(files[:12]))
    return "\n".join(lines)


_WATCHER = re.compile(r"\{\s*id:\s*'[^']+',\s*group:\s*'([^']+)',\s*name:\s*'([^']+)',\s*watches:\s*'([^']*)'.*?when:\s*'([^']*)'")
_WATCH_GROUP = re.compile(r"\{\s*id:\s*'([^']+)',\s*title:\s*'([^']+)'")


def watchers_from_page(html: str) -> list[dict]:
    """Список «Кто за чем следит» живёт в самой странице (WATCHERS): берём имя, группу, за чем следит и когда."""
    if "const WATCHERS = [" not in html:
        return []
    groups_block = html.split("const WATCH_GROUPS = [", 1)[-1].split("];", 1)[0]
    groups = dict(_WATCH_GROUP.findall(groups_block))
    block = html.split("const WATCHERS = [", 1)[1].split("\n];", 1)[0]
    return [{"group": groups.get(g, g), "name": n, "watches": w, "when": when}
            for g, n, w, when in (m.groups() for m in _WATCHER.finditer(block))]


def render_watchers(rows: Any) -> str:
    return "\n".join(f"- {_t(r.get('name'), 40)} ({_t(r.get('group'), 20)}): {_t(r.get('watches'), 80)}; {_t(r.get('when'), 40)}"
                     for r in _list(rows) if isinstance(r, dict))
