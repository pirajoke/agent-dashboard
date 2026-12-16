"""«Спросить» по всему Командному центру (Макс 16.12: «агент по команд центру должен отвечать по всей инфе по команд
центру»): короткая сводка всех вкладок для подсказки модели.

Сервер даёт список источников: вкладка → функция, которая уже отдаёт данные этой вкладки владельцу, и функция,
которая превращает их в несколько строк простого текста (числа, названия, статусы, даты — не JSON). Здесь:
- каждый раздел пишет только выбранные поля своей вкладки (не весь ответ API); вкладка SIM-карт — только счёт
  и статусы, без номеров, подписей и балансов;
- каждый источник читается в своём потоке; вся сводка вместе с текстом и очисткой укладывается в общий дедлайн
  (TIME_BUDGET), опоздавший или упавший источник становится «нет данных» и ответу не мешает;
- у раздела свой предел SECTION_LIMIT, у всей сводки TOTAL_LIMIT; разделы идут в порядке списка (самое полезное
  первым), не влезший раздел остаётся строкой «не влезло»;
- текст каждого раздела проходит assistant_scrub.scrub (вторая линия: ключи, токены, пути, ссылки, почты, телефоны,
  id чатов, длинные номера);
- источники только читают: ничего не создают и не пишут (тест test_assistant_digest_readonly);
- готовая сводка живёт CACHE_SECONDS секунд: несколько вопросов подряд не перечитывают все вкладки.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Any, Callable

from .assistant_scrub import scrub

__all__ = ["Digest", "Source", "build", "result_by", "scrub"]

SECTION_LIMIT = 2500
TOTAL_LIMIT = 30000
TIME_BUDGET = 3.0
RENDER_SHARE = 0.25  # часть бюджета, оставленная на текст разделов и очистку после ожидания источников
CACHE_SECONDS = 60
LATE_KEEP = 15 * 60  # опоздавший раздел берётся из прошлой сводки не старше 15 минут
MAX_WORKERS = 32
NO_DATA = "нет данных"


@dataclass(frozen=True)
class Source:
    """Раздел сводки. `load` — одна функция или словарь частей {имя: функция}: части читаются параллельно, и опоздавшая
    или упавшая часть приходит в `render` как None, не опустошая весь раздел."""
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


def _ok(future: Future) -> bool:
    return future.done() and not future.cancelled() and future.exception() is None


def _seq(futures: dict[str, Future]) -> int:
    return max((getattr(f, "cc_seq", 0) for f in futures.values()), default=0)


class Digest:
    """Сводка всех вкладок (ревью #367):

    - общий дедлайн: `text(deadline)` возвращается не позже дедлайна, вместе с текстом разделов и очисткой — сборка
      идёт в своём потоке, а опоздавшая сборка ложится в кэш для следующего вопроса;
    - у каждой части источника не больше одного незавершённого чтения: пока прошлое не закончилось, новое не ставится,
      поэтому очередь пула не растёт (частей ~25, потоков MAX_WORKERS); сборка тоже одна за раз;
    - запись в кэш и в память разделов — по номеру: у каждого чтения и каждой сборки свой растущий номер, и более
      старые данные никогда не заменяют более новые;
    - кэш живёт `ttl` секунд: несколько вопросов подряд не перечитывают все вкладки."""

    def __init__(self, sources: Callable[[], list[Source]], *, clock: Callable[[], float] = time.monotonic,
                 ttl: float = CACHE_SECONDS, budget: float = TIME_BUDGET, section_limit: int = SECTION_LIMIT,
                 total_limit: int = TOTAL_LIMIT, max_workers: int = MAX_WORKERS):
        self._sources = sources
        self._clock = clock  # возраст кэша и памяти разделов; ожидание всегда по time.monotonic
        self._ttl = ttl
        self._budget = budget
        self._section_limit = section_limit
        self._total_limit = total_limit
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="cc-digest")
        self._builder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cc-digest-build")
        self._number = 0
        self._inflight: dict[str, Future] = {}
        self._sections: dict[str, tuple[str, float, int]] = {}  # ключ → (текст, когда, номер данных)
        self._text: str | None = None
        self._text_at = 0.0
        self._text_seq = 0
        self._build: Future | None = None

    def close(self) -> None:
        self._builder.shutdown(wait=False, cancel_futures=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _next(self) -> int:
        self._number += 1
        return self._number

    def read(self, key: str, loader: Callable[[], Any]) -> Future:
        """Чтение одной части. Пока прошлое чтение той же части идёт, отдаётся оно, а не новое."""
        with self._lock:
            current = self._inflight.get(key)
            if current is not None and not current.done():
                return current
            number = self._next()
            future = self._pool.submit(loader)
            future.cc_seq = number  # type: ignore[attr-defined]
            self._inflight[key] = future
            return future

    def text(self, deadline: float | None = None) -> str:
        deadline = time.monotonic() + self._budget if deadline is None else deadline
        with self._lock:
            if self._text is not None and self._clock() - self._text_at < self._ttl:
                return self._text
            if self._build is None or self._build.done():
                self._build = self._builder.submit(self._run, deadline)
            build, fallback = self._build, self._text
        try:
            return build.result(timeout=max(0.0, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001 - late build: the previous digest or «нет данных»; the next question gets it
            return fallback or NO_DATA

    # ── сборка (в потоке сборки) ──

    def _run(self, deadline: float) -> str:
        with self._lock:
            number = self._next()
        try:
            sources = list(self._sources())
        except Exception:  # noqa: BLE001 - no digest is still an answer: the page text and the map remain
            return NO_DATA
        reserve = max(0.0, deadline - time.monotonic()) * RENDER_SHARE
        reads = {s.key: {name: self.read(f"{s.key}:{name}", loader) for name, loader in s.parts().items()}
                 for s in sources}
        wait([f for futures in reads.values() for f in futures.values()],
             timeout=max(0.0, deadline - reserve - time.monotonic()))
        bodies = []
        for source in sources:
            futures = reads[source.key]
            if all(f.done() for f in futures.values()):
                body = self._render(source, futures)
                if body:
                    self._store(source.key, body, _seq(futures))
            else:
                self._render_when_done(source, futures)
                body = self._fresh(source.key) or self._render(source, futures)
            bodies.append((source, body))
        text = self._assemble(bodies)
        with self._lock:
            if number > self._text_seq:
                self._text, self._text_at, self._text_seq = text, self._clock(), number
        return text

    def _render(self, source: Source, futures: dict[str, Future]) -> str | None:
        if isinstance(source.load, dict):
            payload: Any = {name: f.result() if _ok(f) else None for name, f in futures.items()}
            if all(value is None for value in payload.values()):
                return None
        else:
            future = futures[""]
            if not _ok(future):
                return None
            payload = future.result()
        try:
            raw = str(source.render(payload) or "")[: self._section_limit * 20]
            return _clip(scrub(raw), self._section_limit) or None
        except Exception:  # noqa: BLE001 - a broken renderer only empties its own section
            return None

    def _store(self, key: str, body: str, number: int) -> None:
        with self._lock:
            kept = self._sections.get(key)
            if kept is None or number >= kept[2]:
                self._sections[key] = (body, self._clock(), number)

    def _fresh(self, key: str) -> str | None:
        with self._lock:
            kept = self._sections.get(key)
            return kept[0] if kept and self._clock() - kept[1] < LATE_KEEP else None

    def _render_when_done(self, source: Source, futures: dict[str, Future]) -> None:
        """Опоздавший раздел дописывается в память, когда все его части закончат: следующий вопрос его уже увидит.
        Берутся самые свежие чтения частей, и запись идёт по номеру — старое не затирает новое."""
        left = [len(futures)]
        lock = threading.Lock()

        def done(_future: Future) -> None:
            with lock:
                left[0] -= 1
                if left[0]:
                    return
            with self._lock:
                latest = {name: self._inflight.get(f"{source.key}:{name}") for name in source.parts()}
            if any(f is None or not f.done() for f in latest.values()):
                return  # идёт более новое чтение: раздел запишет оно
            body = self._render(source, latest)  # type: ignore[arg-type]
            if body:
                self._store(source.key, body, _seq(latest))  # type: ignore[arg-type]

        for future in futures.values():
            future.add_done_callback(done)

    def _assemble(self, bodies: list[tuple[Source, str | None]]) -> str:
        parts, used = [], 0
        for source, body in bodies:
            section = f"### {source.title} (?tab={source.key})\n{_clip(body or NO_DATA, self._section_limit)}"
            if used + len(section) + 2 > self._total_limit:
                section = f"### {source.title} (?tab={source.key})\nне влезло в сводку — смотри вкладку"
                if used + len(section) + 2 > self._total_limit:
                    break
            parts.append(section)
            used += len(section) + 2
        return "\n\n".join(parts)


def result_by(future: Future, deadline: float) -> Any:
    """Результат чтения, если оно успело к дедлайну, иначе None (например «Архитектура» рядом со сводкой)."""
    try:
        return future.result(timeout=max(0.0, deadline - time.monotonic()))
    except Exception:  # noqa: BLE001 - late or broken source is simply absent
        return None


def build(sources: list[Source], *, budget: float = TIME_BUDGET, section_limit: int = SECTION_LIMIT,
          total_limit: int = TOTAL_LIMIT) -> str:
    """Одна сводка без кэша, не дольше `budget` секунд вместе с текстом и очисткой."""
    digest = Digest(lambda: sources, ttl=0, budget=budget, section_limit=section_limit, total_limit=total_limit)
    try:
        return digest.text()
    finally:
        digest.close()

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
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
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


def render_weekly(weeks: Any) -> str:
    weeks = _dict(weeks).get("weeks") if isinstance(weeks, dict) else weeks
    lines = []
    for week in _list(weeks)[:2]:
        if not isinstance(week, dict):
            continue
        story = _dict(week.get("story"))
        lines.append(f"{_t(week.get('title'), 80)} ({week.get('from', '?')} — {week.get('to', '?')}): "
                     f"{_t(story.get('gist') or week.get('text'), 400)}")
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
        lines.append("Сигналы подписок: " + "; ".join(f"{_t(a.get('service'), 30)}: {_t(a.get('text'), 60)}" for a in alerts[:6]))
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
    lines += _bullets([_t(w, 120) for w in _list(p.get("warnings"))], 3)
    records = [r for r in _list(p.get("records")) if isinstance(r, dict)]
    if records:
        lines.append("Последние:")
        lines += _bullets([f"{_t(r.get('name'), 60)} — {_t(r.get('label') or r.get('status'), 40)}" for r in records], 6)
    return "\n".join(lines)


def render_media(payload: dict) -> str:
    factory, linkedin, personal = (_dict(payload.get(k)) for k in ("factory", "linkedin", "personal"))
    lines = []
    kpi = _dict(factory.get("kpi"))
    if kpi:
        pubs = _dict(kpi.get("publications"))
        lines.append(f"Контент-завод: публикаций {pubs.get('total', 0)}, с метриками {pubs.get('with_metrics', 0)}, площадки: "
                     + ", ".join(map(str, _list(_dict(kpi.get("platforms")).get("names")))))
        chain = _dict(kpi.get("active_chain"))
        if chain:
            lines.append(f"Текущая цепочка: {_t(chain.get('title'), 80)} ({chain.get('status', '?')}).")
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
                           + (f", ждёт: {_t(s.get('need'), 60)}" if s.get("need") else "")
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
    operators = [s.get("operator_name") for s in sims if isinstance(s.get("operator_name"), str)]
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
