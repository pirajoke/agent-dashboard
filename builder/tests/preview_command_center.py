"""Isolated browser fixtures. Binds loopback, never contacts live services.

Run: PYTHONPATH=builder python3 builder/tests/preview_command_center.py
The printed local URL accepts ?fixture=ready|google-owner|empty|stale|unavailable|anonymous|changed|long-label|unknown|failure|signin|offline.
Navigation uses the real strict owner endpoint and synthetic registry only.
Default navigation has a fresh Mini and stale Pro. No private source is read.
The default waiting scenario provides one choice and one active task.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.server
import os
import json
import mimetypes
import socket
from pathlib import Path
import tempfile
from urllib.parse import parse_qs, urlsplit

from test_owner_decisions import SERVER, event, snapshot
from docxx_fixture import fixture as docxx_fixture

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_TOKEN = "isolated-preview-owner"
STARTED = datetime.now(timezone.utc)
MODE = "waiting"


FIXTURE_STATE = None

# Synthetic «Точки роста» notes: example wording only, shaped like the real Obsidian notes.
GROWTH_FIXTURE_NOTE = """# Точки роста

## Пример: покупка бизнеса
- Картинка: pe
- Зачем: Пример причины.
- [x] Пример шага один
- [x] Пример шага два
- [ ] Пример шага три
- [ ] Пример шага четыре
- [ ] Пример шага пять

## Пример: свой digital-продукт
- Зачем: Пример причины одной строкой.
- [x] Пример шага
- [x] Пример шага
- [x] Пример шага
- [x] Пример шага
- [ ] Пример шага
- [ ] Пример шага

## Пример: сертификат
- Зачем: Пример причины.
- [x] Пример шага
- [ ] Пример шага
- [ ] Пример шага
- [ ] Пример шага

## Пример: подкаст
"""
GROWTH_FIXTURE_TRACTION = "# Трекшн\n\n" + "".join(
    f"## {year}\n- Тема: Пример темы года\n" + "".join(
        f"### {area}\n" + "".join(f"- Пример: {area.lower()} {n + 1} (01.0{n + 1}.{year}), подробности\n  - Пруф: Пример/папка/{n + 1}\n" for n in range(count))
        for area, count in areas)
    for year, areas in (("2024", (("Учёба", 3), ("Карьера", 4), ("Недвижимость", 3), ("Проекты", 2), ("Франция", 1))),
                        ("2025", (("Карьера", 2), ("Учёба", 2), ("Недвижимость", 2), ("Проекты", 3), ("Франция", 2))),
                        ("2026", (("Учёба", 1), ("Карьера", 1), ("Франция", 3), ("Проекты", 4), ("Недвижимость", 1))))
) + "## 2027\n- План: Пример плана один\n- План: Пример плана два\n- План: Пример плана три\n"

# Synthetic service list shaped like the Mac mini health API (names only, no owner data).
FIXTURE_SERVICES = [
    {"name": "Lexi Admin", "label": "fixture.lexi-admin", "desc": "Lexi / MyDictionary admin", "status": "running", "runtime": "Docker", "port": 8791, "port_ok": True, "cat": "core"},
    {"name": "Lexi PostgreSQL", "label": "fixture.lexi-db", "desc": "Lexi / MyDictionary database", "status": "running", "runtime": "Docker", "port": 55434, "port_ok": True, "cat": "core"},
    {"name": "Context News Web", "label": "fixture.cn-web", "desc": "Context News web app + admin", "status": "running", "runtime": "Python", "port": 8790, "port_ok": True, "cat": "core"},
    {"name": "Context News Worker", "label": "fixture.cn-worker", "desc": "@contextnews_bot digest delivery", "status": "running", "runtime": "Python", "cat": "core"},
    {"name": "Context News PostgreSQL", "label": "fixture.cn-db", "desc": "Context News database", "status": "running", "runtime": "Postgres", "port": 55432, "port_ok": True, "cat": "core"},
    {"name": "Accountable OS", "label": "fixture.accountable", "desc": "Accountability workspace", "status": "running", "runtime": "Python", "port": 4174, "port_ok": True, "cat": "core"},
    {"name": "Pixel Agents", "label": "fixture.pixel", "desc": "Pixel agents runtime", "status": "running", "runtime": "Node", "port": 3100, "port_ok": True, "cat": "core"},
    {"name": "Closeness Mirror", "label": "fixture.closeness", "desc": "Closeness Mirror app", "status": "running", "runtime": "Node", "cat": "core"},
    {"name": "Krisp Import", "label": "fixture.krisp", "desc": "Legacy Krisp import job · не загружена в launchd", "status": "stopped", "runtime": "Node", "interval": 3600, "cat": "core"},
    {"name": "TGBot Watchdog", "label": "fixture.tgbot-watchdog", "desc": "Restarts Telegram bot if unhealthy · последний запуск с ошибкой (код 1)", "status": "stopped", "runtime": "Python", "interval": 300, "exit_code": 1, "cat": "core"},
    {"name": "Database Backup", "label": "fixture.db-backup", "desc": "Nightly PostgreSQL backup · не загружена в launchd", "status": "stopped", "runtime": "Bash", "interval": 86400, "cat": "core"},
    {"name": "Alert Monitor", "label": "fixture.alert-monitor", "desc": "Periodic alert monitor · не загружена в launchd", "status": "stopped", "runtime": "Python", "interval": 300, "cat": "core"},
    {"name": "M4 Healthcheck", "label": "fixture.m4-health", "desc": "Mac Mini health alert checks · не загружена в launchd", "status": "stopped", "runtime": "Python", "interval": 300, "cat": "core"},
]


def orange_fixture(meeting_id=None, q=""):
    """Synthetic Orange Audio catalog shaped like orange_catalog.py output."""
    from dashboard_builder.orange_audio import orange_audio_projection
    base = STARTED.replace(minute=0, second=0, microsecond=0)
    turns = [{"t": "00:00:04", "who": "Макс", "text": "Привет! Давай пройдёмся по запуску."},
             {"t": "00:00:11", "who": "Собеседник", "text": "Да, по плану всё готово, осталось проверить оплату."},
             {"t": "00:01:02", "who": "Макс", "text": "Тогда я пишу инструкцию, а ты проверяешь оплату до пятницы."}]
    summary = ("## Итог\n- Запуск готов, осталась проверка оплаты.\n- Договорились о сроке: пятница.\n"
               "## Договорённости\n- Демо в понедельник в 10:00.\n"
               "## Задачи Макса\n- [ ] Написать инструкцию — до четверга\n"
               "## Задачи собеседника\n- [ ] Проверить оплату — до пятницы\n")
    rows = [
        ("1" * 32, "Пример: созвон о запуске", 0, 34, ["granola", "orange"], "granola", "", ["Пример Собеседник"], summary),
        ("2" * 32, "Звонок Telegram", 3, 12, ["orange"], "orange", "Telegram", [], ""),
        ("3" * 32, "Пример: еженедельная встреча", 26, 58, ["granola"], "granola", "", ["Команда"], summary),
        ("4" * 32, "Пример: звонок в Chrome", 50, 128, ["orange"], "orange", "Chrome", [], summary),
    ]
    meetings = []
    for mid, title, hours_ago, minutes, sources, primary, app, people, text in rows:
        start = base - timedelta(hours=hours_ago)
        meetings.append({"id": mid, "title": title, "start": start.isoformat(), "end": (start + timedelta(minutes=minutes)).isoformat(),
                         "duration_min": minutes, "primary": primary, "sources": sources, "app": app, "people": people,
                         "summary": text, "transcripts": {s: turns for s in sources}})
    catalog = {"schema": 1, "generated_at": STARTED.isoformat(), "state": "ready", "issues": [],
               "sources": [{"source": "orange", "state": "observed"}, {"source": "granola", "state": "observed"}], "meetings": meetings}
    path = Path(tempfile.gettempdir()) / "orange-audio-preview.json"
    path.write_text(json.dumps(catalog, ensure_ascii=False))
    return orange_audio_projection(path, owner=True, query=q, meeting_id=meeting_id)


def prepare_navigation_fixture():
    if FIXTURE_STATE is None:
        raise RuntimeError("preview fixture needs its isolated temporary state")
    path = SERVER.JARVIS_VAULT_ROOT / "35-Systems" / "PORTFOLIO-REGISTRY.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 2, "navigation": {"command_center": {
        "verified_at": STARTED.isoformat(), "platforms": {
            "financial": {"resources": [
                {"kind": "code", "label": "Synthetic project code", "url": "https://github.com/example/navigation-fixture", "scope": "current"},
                {"kind": "documents", "label": "Synthetic archive", "url": "https://drive.google.com/drive/folders/fixture-archive", "scope": "archive"}],
                "note": "Only synthetic links; no owner documents."},
            "pixel-agents": {"resources": [{"kind": "code", "label": "Synthetic upstream source", "url": "https://github.com/example/upstream-fixture", "scope": "upstream"}]}}}}}
    # Uneven resource counts reproduce the dense private card without owner data.
    payload["navigation"]["command_center"]["platforms"]["jarvis"] = {
        "resources": [
            {"kind": kind, "label": label, "url": f"https://github.com/example/fixture-{i}", "scope": scope}
            for i, (kind, label, scope) in enumerate([
                ("code", "Synthetic project repository", "current"),
                ("notes", "Synthetic project notes", "current"),
                ("tasks", "Synthetic project tasks", "current"),
                ("documents", "Synthetic historical configuration", "archive"),
                ("notes", "Synthetic system map and responsibilities", "current"),
                ("documents", "Synthetic system map PDF", "reference"),
                ("notes", "Synthetic Inbox processing verification", "current"),
                ("documents", "Synthetic document with a deliberately long descriptive title for narrow screens", "reference"),
            ])],
        "note": "Synthetic status: Inbox processing runs on the always-on computer. "
                "The laptop can be off. Keep the processor logged in and online. "
                "This preview contains no owner documents or private project links."
    }
    # One synthetic owner project card for «Личное» in MAIN MANAGER.
    payload["navigation"]["command_center"]["projects"] = [{
        "id": "fixture-personal", "name": "SYNTHETIC PERSONAL PROJECT", "status": "Preparing documents; nothing filed.",
        "checked": STARTED.date().isoformat(),
        "facts": [{"label": "Route", "text": "Synthetic route with a deliberately long description so the row wraps on narrow phone screens."},
                  {"label": "Confirmed", "text": "Synthetic confirmed facts."},
                  {"label": "Filing date", "text": "Not set."}],
        "tasks": ["Synthetic open task one", "Synthetic open task two"],
        "links": [{"label": "Inventory", "url": "https://docs.google.com/document/d/fixture-doc/edit"},
                  {"label": "Checklist", "url": "https://docs.google.com/spreadsheets/d/fixture-sheet/edit"}]}]
    if MODE == "empty":
        payload = {"schema_version": 2}
    elif MODE == "long-label":
        payload["navigation"]["command_center"]["platforms"]["financial"]["resources"][0]["label"] = '<img src=x onerror=alert(1)> Long synthetic label ' + 'W' * 70
        payload["navigation"]["command_center"]["platforms"]["financial"]["note"] = '<script>alert(2)</script> This must be displayed as text.'
    path.write_text("malformed fixture" if MODE == "unavailable" else json.dumps(payload))
    for name, age in (("mac-mini", 600), ("macbook-pro", 28800)):
        day = STARTED.date().isoformat()
        daily = SERVER.DAILY_WORK_DIR / "sessions" / name / f"{day}.json"
        daily.parent.mkdir(parents=True, exist_ok=True)
        data = {"schema": 2, "machine": name, "date": day,
                "collected_at": (STARTED - timedelta(seconds=age)).isoformat(),
                "sources": {"claude": {"ok": True}, "codex": {"ok": MODE != "failure"}}, "sessions": []}
        if MODE == "unknown" and name == "macbook-pro":
            data["collected_at"] = "invalid fixture timestamp"
        daily.write_text(json.dumps(data))
    (SERVER.DAILY_WORK_DIR / "github.json").write_text(json.dumps({
        "ok": MODE != "failure", "collected_at": (STARTED - timedelta(minutes=15)).isoformat(),
        "prs": [], "commits": [], "open_issues": []}))


def fixture_tasks():
    if MODE == "unavailable":
        raise OSError("fixture unavailable")
    updated = STARTED - timedelta(minutes=31) if MODE == "stale" else STARTED
    work = event(task_id="preview-active", event_id="preview-work", status="testing",
                 project="ACCOUNTABLE OS", updated_at=updated.isoformat(),
                 work_summary="Проверяем результат и собираем подтверждения",
                 next_step="Отчёт проверки с результатами")
    waiting = event(updated_at=updated.isoformat(), task_id="preview-choice", event_id="preview-choice-event")
    waiting["decision"]["question"] = "Как подготовить следующий результат?"
    if MODE == "changed":
        waiting["decision"]["options"][0]["cons"] = "Новая оценка ограничений"
    data = snapshot([work] if MODE == "empty" else [waiting, work])
    data["tasks"][0]["updated_at"] = updated.isoformat()
    return data


def fixture_bridge(method, path, payload=None):
    if method != "GET":
        raise AssertionError("fixture must not dispatch work")
    return fixture_tasks()


SERVER._bridge_request = fixture_bridge
SERVER._dashboard_run_token = lambda **kw: FIXTURE_TOKEN


class PreviewHandler(SERVER.Handler):
    def _cloudflare_access_owner(self):
        # Only this isolated loopback fixture simulates a Google-authenticated owner.
        # No actual JWT, Google header, account, or authentication network call.
        return MODE == "google-owner"

    def log_message(self, *_args):
        pass

    def end_headers(self):
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-src 'self'")
        super().end_headers()

    def document(self, text, content_type="text/html; charset=utf-8"):
        data = text.encode() if isinstance(text, str) else text
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        global MODE
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/fixture-deploy":
            # Simulates the Mac mini deploying a newer version while a tab stays open.
            SERVER.AUTO_DEPLOY_STATE_FILE.write_text(json.dumps({"deployed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}))
            self._json_response(200, {"deployed": True})
            return
        if parsed.path in {"/api/site-version", "/api/assistant", "/api/telephony", "/api/rent"}:
            super().do_GET()
            return
        if parsed.path == "/api/iterations":
            # «Итерации»: the real module over a synthetic plan; ?fixture=empty shows the card before any plan.
            os.environ["DASHBOARD_TODAY_HOME"] = str(FIXTURE_STATE / ("today-empty" if MODE == "empty" else "today-home"))
            super().do_GET()
            return
        if parsed.path == "/api/today":
            # «Сегодня»: the real projection over synthetic Jarvis files; ?fixture=empty shows the day before any data.
            os.environ["DASHBOARD_TODAY_HOME"] = str(FIXTURE_STATE / ("today-empty" if MODE == "empty" else "today-home"))
            super().do_GET()
            return
        if parsed.path.startswith('/fixture/'):
            mode = parsed.path.removeprefix('/fixture/')
            if mode in {'sorting', 'waiting', 'ready', 'google-owner', 'changed', 'empty', 'stale', 'unavailable', 'anonymous', 'long-label', 'unknown', 'failure', 'signin', 'offline'}:
                MODE = mode
                self._json_response(200, {'fixture': MODE})
            else:
                self.send_error(404)
            return
        if MODE in {"signin", "offline"} and parsed.path in {"/api/work/daily", "/api/services/detailed"}:
            if MODE == "signin":
                # Like Cloudflare Access after the sign-in expired: a redirect to another origin's login page.
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.2:9/cdn-cgi/access/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                # Dropped like a lost connection.
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
            return
        if parsed.path == "/":
            MODE = query.get("fixture", ["waiting"])[0]
            html = (ROOT / "mac-mini-dashboard/index.html").read_text()
            # Only the served fixture copy changes origin selection. Product
            # telemetry functions remain byte-for-byte the existing source.
            html = html.replace("const IS_LOCALHOST_PAGE = ['localhost', '127.0.0.1', ''].includes(window.location.hostname);", "const IS_LOCALHOST_PAGE = false;")
            html = html.replace("const LOCAL_API = 'http://localhost:8880';", "const LOCAL_API = window.location.origin;")
            html = html.replace("const IS_PUBLIC_DASHBOARD = window.location.hostname === 'command.meshly.fr';", "const IS_PUBLIC_DASHBOARD = true;")
            token = "localStorage.removeItem('command-center.jarvis-run-token');" if MODE in {"anonymous", "google-owner"} else f"localStorage.setItem('command-center.jarvis-run-token', {json.dumps(FIXTURE_TOKEN)});"
            html = html.replace("<script>", "<script>" + token, 1)
            self.document(html)
            return
        if parsed.path == "/api/platform-resources":
            prepare_navigation_fixture()
            super().do_GET()  # Exercise the product's strict auth and resource projection.
            return
        if parsed.path == "/api/work-tools":
            # Synthetic live lists; the real endpoint reads GitHub, Linear and Notion on the Mac mini.
            def fixture_tools():
                return {
                    "github": lambda: [{"title": "Пример PR: новая карточка", "url": "https://github.com/example/fixture/pull/1"},
                                       {"title": "Пример PR: исправить меню на телефоне", "url": "https://github.com/example/fixture/pull/2"}],
                    "linear": lambda: [] if MODE == "empty" else [{"title": "Пример задачи в работе", "url": "https://linear.app/example/issue/EX-1"}],
                    "notion": lambda: None,
                }
            from dashboard_builder import work_tools
            work_tools.reset_cache()
            owner = self._decision_owner_authorized()
            self._json_response(200, work_tools.work_tools_projection(owner=owner, fetchers=fixture_tools()))
            return
        if parsed.path == "/api/shared-tasks":
            if not self._decision_owner_authorized():
                self._json_response(401, {"state": "owner_required", "tasks": []})
                return
            self._json_response(200, {"state": "ready", "source": "notion", "board_url": "https://www.notion.so/preview",
                                      "tasks": [{"id": "preview", "title": "Пример новой задачи из PLAUD",
                                                 "status": "doing", "project": "JARVIS", "due_date": "",
                                                 "url": "https://www.notion.so/preview", "revision": STARTED.isoformat()}]})
            return
        if parsed.path in {"/api/docxx", "/api/docxx/folders"} and MODE == "sorting":
            prepare_docxx_sorting()
            super().do_GET()  # The real projection and sorting over a synthetic library.
            return
        if parsed.path == "/api/docxx":
            self._json_response(200, docxx_fixture(MODE))
            return
        if parsed.path == "/api/orange-audio":
            # Synthetic meetings only (Orange Audio + Granola shape); nothing from the owner's catalog.
            if not self._decision_owner_authorized():
                self._json_response(200, {"state": "owner_required", "meetings": []})
                return
            self._json_response(200, orange_fixture(query.get("id", [None])[0], query.get("q", [""])[0]))
            return
        if parsed.path == "/api/context-library":
            # Synthetic content only. Never read the operator's vault for previews.
            if not self._decision_owner_authorized():
                self._json_response(200, {"state": "owner_required", "records": []})
                return
            record = {
                "id": "a" * 32, "source": "plaud", "kind": "transcript",
                "title": "10-26 Пример: проверка продукта перед запуском", "date": STARTED.date().isoformat(),
                "modified_at": STARTED.isoformat(), "project": "Демонстрация интерфейса",
                "obsidian_url": "obsidian://open?vault=Synthetic&file=preview",
            }
            payload = {"state": "ready", "generated_at": STARTED.isoformat(),
                       "sources": [{"source": "plaud", "state": "observed"}], "total": 1}
            if query.get("id"):
                # Shaped like a real PLAUD export: image card link, «---» separators, emoji and bold headings.
                record["body"] = """# 10-26 Пример: проверка продукта перед запуском
## 📝 Краткое резюме

[](plaud://image?type=summaryCard&id=preview_fixture_i1)

На встрече прошли весь путь нового пользователя: регистрацию, заполнение профиля и первые результаты. Основной сценарий работает, но нашли две ошибки в интерфейсе и договорились исправить их до запуска.

---

**Регистрация и профиль**

Регистрацию прошли заново, как новый пользователь. Профиль заполняется текстом, файлом и голосом; голосовой ввод сам отбрасывает лишние слова. Подсказки в форме пока непонятные, их стоит переписать простыми словами.

---

**Подбор результатов**

Подбор работает и показывает подходящие варианты. Фильтр по городу иногда сбрасывается после обновления страницы.

---

**Рассылка и уведомления**

Письма уходят, но в части из них не подставляется имя. Уведомления в Telegram приходят вовремя.

---

**🎯 Следующие шаги**

- **Переписать подсказки** в профиле простыми словами.
- Починить фильтр по городу.
- Открыть [задачу-пример](https://github.com/example/context-fixture/issues/23).

## Транскрипт
**[00:03] Участник:** Давайте пройдём всё как новый пользователь.
**[00:41] Участник:** Затем обсудим, что исправить до запуска.
"""
                payload["record"] = record
            else:
                # A few synthetic project updates so the list shows as a table, like the real catalog.
                updates = [
                    ("Демо-проект - Telegram receipt prepared; change still waiting on checks", "Демо-проект"),
                    ("Демо-проект - release gate recheck", "Демо-проект"),
                    ("Новости установлены, но запуск пока не завершён", "Демо-проект"),
                    ("Аудит записей за неделю", "Пример студии"),
                    ("Проверка цепочки перед выпуском", "Пример студии"),
                ]
                payload["records"] = [record] + [
                    {"id": f"{index:x}" * 32 if index < 10 else "b" * 32, "source": "project-update", "kind": "update",
                     "title": title, "date": (STARTED - timedelta(days=index // 2)).date().isoformat(),
                     "modified_at": STARTED.isoformat(), "project": project}
                    for index, (title, project) in enumerate(updates, start=1)
                ]
            self._json_response(200, payload)
            return
        if parsed.path in {"/api/platform-edits", "/api/platform-cards", "/api/owner-todo", "/api/growth", "/api/machine-layout"}:
            super().do_GET()  # The product's owner-only read of card edits and owner-made cards.
            return
        if parsed.path == "/api/owner-projects":
            prepare_navigation_fixture()
            super().do_GET()  # The product's strict owner check and card projection.
            return
        if parsed.path == "/api/work/daily":
            prepare_navigation_fixture()
            self._json_response(200, SERVER.work_projection(SERVER.DAILY_WORK_DIR,
                now=datetime.now(timezone.utc), owner=self._decision_owner_authorized(),
                days=int((query.get("days") or ["30"])[0]), calendar=(query.get("calendar") or ["0"])[0] == "1"))
            return
        if parsed.path in {"/api/manager/decisions", "/api/manager/decisions/responses"}:
            self._handle_manager_decisions(responses=parsed.path.endswith("/responses"))
            return
        if parsed.path == "/api/manager/departments":
            try:
                payload = SERVER._department_campus_payload(fixture_tasks(), owner_view=self._decision_owner_authorized())
                payload = SERVER.apply_campus_archive(payload, SERVER.CAMPUS_ARCHIVE_FILE, now=datetime.now(timezone.utc))
            except OSError:
                payload = {"state": "unavailable", "events": []}
            self._json_response(200, payload)
            return
        if parsed.path == "/department-campus.html":
            self.document(SERVER._department_campus_document())
            return
        if parsed.path.startswith("/dashboard-assets/"):
            path = ROOT / parsed.path.lstrip("/")
            if path.is_file() and path.resolve().is_relative_to((ROOT / "dashboard-assets").resolve()):
                self.document(path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            else:
                self.send_error(404)
            return
        if parsed.path in {"/api/all", "/api/air/all", "/api/pro/all"}:
            payload = {
                # The Pro is the busy one, so «перегружена» and «заполняется» can be seen next to a calm Mac mini.
                # A raw macOS host name: the page must still say «MacBook Pro».
                "system": {"hostname": "MacBook-Pro-de-Example.local", "cpu_percent": 72, "gpu_percent": 91, "gpu_memory_gb": 17.6, "memory_wired_gb": 18.4, "memory_compressed_gb": 2.1, "memory_used_gb": 15.2, "memory_total_gb": 16, "disk_used_gb": 420, "disk_total_gb": 500, "uptime": "5 days"}
                if parsed.path == "/api/pro/all" else
                {"hostname": "Preview computer", "cpu_percent": 23, "memory_used_gb": 7, "memory_total_gb": 16, "disk_used_gb": 80, "disk_total_gb": 256, "uptime": "2 days"},
                "services": [dict(service, status="stopped") if MODE == "failure" else dict(service) for service in FIXTURE_SERVICES],
            }
            if parsed.path == "/api/pro/all":
                # Switched off on purpose: shown as «Выключен» in the archive, never as «Нужно внимание».
                payload["services"].append({"name": "Agent Supervisor", "label": "fixture.agent-supervisor", "desc": "Agent supervisor", "status": "stopped", "runtime": "Python", "pid": None, "cat": "core"})
                # Qwen (Ollama) is on and the model is in memory, so the switch shows «работает» and how much it takes.
                payload["ollama"] = {"installed": True, "running": True, "disk_gb": 17.3,
                                     "loaded": [{"name": "qwen3.8:27b", "size_gb": 18.2}]}
            if parsed.path == "/api/all" and self._decision_owner_authorized():
                # A running job the health registry does not list is added by the product rule.
                payload = SERVER.normalize_payload(payload, loaded={"com.example.fixture-extra": 0}, disabled=set(),
                                                   running={"com.example.fixture-extra"}, plist_exists=lambda path: True)
            self._json_response(200, payload)
            return
        if parsed.path == "/api/live-sessions":
            super().do_GET()
            return
        if parsed.path == "/api/machines/care":
            # Synthetic MacBook care status: the firewall is off and an update waits, as on 2026-11-02.
            if MODE == "anonymous":
                self._json_response(200, {"ok": True, "state": "owner_only", "machine": "macbook-pro"})
                return
            if MODE == "empty":
                self._json_response(200, {"ok": True, "state": "not_installed", "machine": "macbook-pro"})
                return
            now = datetime.now(timezone.utc)
            stamp = lambda delta: (now - delta).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            self._json_response(200, {
                "ok": True, "state": "stale" if MODE == "stale" else "fresh", "machine": "macbook-pro",
                "generated_at": stamp(timedelta(hours=3) if MODE == "stale" else timedelta(minutes=4)),
                "age_seconds": 10800 if MODE == "stale" else 240,
                "watchdog": {"job": "loaded", "events_7d": None, "last_event_at": None, "last_event": "", "log": "missing"},
                "hygiene": {"job": "loaded", "report_at": stamp(timedelta(hours=14)), "headline": "Замечаний: 4", "attention": 4},
                # The Sunday restart missed: running for three weeks.
                "restart": {"scheduled": True, "schedule": "restart at 4:00AM Sunday", "boot_at": stamp(timedelta(days=21))},
                "firewall": {"enabled": False},
                "updates": {"pending": ["macOS 26.7.2"], "checked_at": stamp(timedelta(hours=6))},
                "swap": {"used_gb": 0.8, "total_gb": 2.0},
                "top_processes": [{"name": "Example Browser", "cpu": 31}, {"name": "WindowServer", "cpu": 12}, {"name": "Example Sync", "cpu": 4}],
                "disabled_agents": 16,
                "janitor": {"job": "loaded", "schedule": "21:30", "last_run_at": stamp(timedelta(hours=19)), "last_run_found": 18,
                            "last_run": {"drive": 3, "nov": 12, "trash": 2, "leave": 1, "skip": 0, "error": 0},
                            "week": {"drive": 3, "nov": 12, "trash": 2, "leave": 1, "skip": 0, "error": 0},
                            "recent": [{"at": stamp(timedelta(hours=19)), "action": "drive", "title": "Пример: план поездки"},
                                       {"at": stamp(timedelta(hours=19)), "action": "nov", "title": "Пример: слайд курса"},
                                       {"at": stamp(timedelta(hours=19)), "action": "trash", "title": "Пустой тёмный скриншот"}]},
            })
            return
        if parsed.path.startswith("/api/"):
            self._json_response(200, {"status": "ok", "tasks": [], "services": [], "history": [], "counts": {}})
            return
        self.send_error(404)

    def do_POST(self):
        if urlsplit(self.path).path == "/api/manager/decisions/respond":
            self._handle_manager_decision_response()
        elif urlsplit(self.path).path == "/api/platform-edits":
            self._handle_platform_edits_save()  # Writes only to the isolated fixture state.
        elif urlsplit(self.path).path == "/api/platform-cards":
            self._handle_platform_cards_save()
        elif urlsplit(self.path).path == "/api/machine-layout":
            self._handle_machine_layout_save()  # Writes only to the isolated fixture state.
        elif urlsplit(self.path).path == "/api/growth":
            self._handle_growth_edit()  # Writes only the synthetic note in the fixture state.
        elif urlsplit(self.path).path == "/api/docxx/decide":
            self._handle_docxx_decide()  # Moves only synthetic files in the fixture library.
        elif urlsplit(self.path).path == "/api/owner-todo":
            self._handle_owner_todo_save()  # Writes only to the isolated fixture state.
        elif urlsplit(self.path).path == "/api/manager/campus-archive":
            self._handle_campus_archive_change()  # Writes only to the isolated fixture state.
        elif urlsplit(self.path).path == "/api/assistant":
            super().do_POST()  # «Спросить»: the synthetic runner below answers; no model is called.
        elif urlsplit(self.path).path == "/api/iterations":
            os.environ["DASHBOARD_TODAY_HOME"] = str(FIXTURE_STATE / ("today-empty" if MODE == "empty" else "today-home"))
            super().do_POST()  # Writes only iterations.json in the isolated fixture state.
        elif urlsplit(self.path).path == "/api/today/sport":
            super().do_POST()  # Writes only today-sport.json in the isolated fixture state.
        else:
            self._json_response(403, {"error": "fixture_read_only"})


def fixture_assistant_answer(_system, prompt):
    """Synthetic «Спросить» answer: shows the formatting the page supports, never calls a model."""
    import time as _time
    _time.sleep(1.2)
    if "сломал" in prompt:
        raise RuntimeError("claude_limit: synthetic")
    return ("**Synthetic answer.** На этой странице видно, как устроены агенты.\n"
            "- **Штаб** решает, кому отдать задачу\n- Отделы делают работу\n"
            "Подробнее про службы — на вкладке [Техника](?tab=machines).")


def prepare_today_fixture():
    """Synthetic Jarvis files for «Сегодня»: weather, week results, chats (counts only), sport days."""
    import sqlite3
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("Europe/Paris"))
    today, home = now.date(), FIXTURE_STATE / "today-home"
    (FIXTURE_STATE / "today-empty").mkdir()
    state = home / "hermes-jarvis" / "day-plan-live" / "state"
    topics, chats, bridge = home / "HQ" / "hq" / "jarvis-topics", home / "HQ" / "corp-crm" / "telegram", home / ".agent-bridge"
    for folder in (state, topics, chats, bridge):
        folder.mkdir(parents=True)
    stamp = now.replace(hour=max(now.hour - 1, 0), minute=40).timestamp() if now.hour else now.timestamp()
    (state / "summary-cache.json").write_text(json.dumps({"day": str(today), "at": stamp, "weather": {
        "city": "Париже", "now": 4, "min": 2, "max": 5, "rain": 15, "text": "небольшой дождь",
        "sunrise": "08:28", "sunset": "16:54"}}), encoding="utf-8")
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    (topics / "week.md").write_text(
        f"# 📆 Неделя {monday:%d.%m} – {sunday:%d.%m.%Y}\n\n1. Пример: 5 из 17 тестеров пользуются продуктом\n"
        "2. Пример: бот отвечает без ошибок\n3. Пример: оффер на сайте и в рассылке\n", encoding="utf-8")
    (topics / "week-marks.json").write_text(json.dumps({"1": "✅", "2": "✖"}), encoding="utf-8")
    journal = home / "hermes-jarvis" / "state"
    journal.mkdir(parents=True, exist_ok=True)
    start = now.replace(hour=0, minute=5, second=0).timestamp()
    span = max(now.timestamp() - start, 60)
    (journal / "close-journal.jsonl").write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in [
        {"at": start + span * 0.2, "kind": "cc_create", "cc": "cc103", "title": "Пример: ответить подрядчику по смете"},
        {"at": start + span * 0.6, "kind": "cc_close", "cc": "cc099", "title": "Пример: оплатить хостинг"},
        {"at": start + span * 0.9, "kind": "cc_create", "cc": "cc104", "title": "Пример: записаться к врачу"}]), encoding="utf-8")
    db = sqlite3.connect(chats / "messages.db")
    db.execute("CREATE TABLE messages (chat_id INTEGER, msg_id INTEGER, peer_name TEXT, peer_username TEXT, date TEXT, "
               "direction TEXT, text TEXT, reply_to INTEGER, media_type TEXT, stored_at TEXT, PRIMARY KEY (chat_id, msg_id))")
    for chat in range(1, 13):  # 12 chats in the window; in three the other side has waited longer than a day.
        waiting = chat <= 3
        at = (datetime.now(timezone.utc) - timedelta(days=chat if waiting else 0, hours=chat)).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute("INSERT INTO messages (chat_id, msg_id, date, direction) VALUES (?, 1, ?, ?)",
                   (chat, at, "in" if waiting else "out"))
    db.commit()
    db.close()
    days = [str(today - timedelta(days=n)) for n in (1, 3, 6, 8, 11, 14) if (today - timedelta(days=n)).month == today.month]
    (bridge / "today-sport.json").write_text(json.dumps({"days": days}), encoding="utf-8")
    # Synthetic iterations (never the owner's plan): this week, this month, next year, five years, ten years.
    month_end = (today.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    item = lambda n, text, done=False: {"id": f"fx{n:04d}", "text": text, "done": done}
    (bridge / "iterations.json").write_text(json.dumps({"iterations": [
        {"id": "fxweek01", "level": "week", "from": str(monday), "to": str(sunday), "title": "", "goal": "Пример: запустить режим недели",
         "items": [item(1, "Пример: выбрать клуб и сходить на пробную тренировку", True), item(2, "Пример: список документов для заявки"),
                   item(3, "Пример: сходить на одно событие основателей")]},
        {"id": "fxmonth1", "level": "month", "from": str(today.replace(day=1)), "to": str(month_end), "title": "",
         "goal": "Пример: подготовить следующий месяц", "items": [item(4, "Пример: документы готовы"), item(5, "Пример: первые платежи", True)]},
        {"id": "fxyear01", "level": "year", "from": f"{today.year + 1}-01-01", "to": f"{today.year + 1}-12-31", "title": "",
         "goal": "Пример: стабильный доход и документы", "items": [item(6 + n, f"Пример: цель года {n + 1}") for n in range(7)]},
    ]}, ensure_ascii=False), encoding="utf-8")
    # Board cards planned for today, without a GitHub call; the empty fixture has none.
    SERVER.today_view.day_cards = lambda day: [] if os.environ.get("DASHBOARD_TODAY_HOME", "").endswith("today-empty") else [
        {"text": "Пример: отправить оффер первым клиентам", "done": False},
        {"text": "Пример: собрать демо для воскресного обзора", "done": False, "doing": True},
        {"text": "Пример: созвон с юристом по договору", "done": True}]


def prepare_docxx_sorting():
    """Synthetic «Нужен разбор» documents in a throwaway DOCXXx library (?fixture=sorting)."""
    state = SERVER.HOME / "Library/Application Support/DOCXX-intake"
    if (state / "status.json").exists():
        status = json.loads((state / "status.json").read_text())
        status["checked_at"] = datetime.now(timezone.utc).isoformat()
        (state / "status.json").write_text(json.dumps(status))
        return
    library = SERVER.HOME / "Drive/DOCXXx"
    review = library / "10 — 📥 To review/Documents to review"
    for folder in ("10 — 📥 To review/Documents to review", "20 — France/Médiathèque", "20 — France/Impôts",
                   "20 — France/Logement", "30 — Santé", "40 — Travail/Bulletins de paie", "90 — Archive"):
        (library / folder).mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    attachments = {}
    for index, name in enumerate(("ticketa4_a4_24102026-115416.pdf", "scan_0042.pdf", "IMG_2291.jpeg")):
        (review / name).write_bytes(b"synthetic")
        attachments[name] = {"state": "delivered", "needs_review": True, "name": name, "destination": str(review / name),
                             "delivered_at": (now - timedelta(hours=index + 1)).isoformat(),
                             "thread_id": f"18f0c0ffee{index:06d}"}
    attachments["IMG_2291.jpeg"]["source_account"] = "work.example@gmail.com"  # A second mailbox.
    for copy in range(4):  # The same attachment from four mails: the list shows it once.
        attachments[f"copy{copy}"] = {"state": "pending", "name": "3_Справка_о_рождении_Пример_1941.jpg",
                                      "attempted_at": (now - timedelta(minutes=30 + copy)).isoformat(),
                                      "thread_id": f"18f0c0ffee{copy + 100:06d}"}
    (library / "20 — France/Impôts/Avis d'impôt 2026.pdf").write_bytes(b"synthetic")
    attachments["avis.pdf"] = {"state": "delivered", "name": "avis.pdf", "cloud_file_id": "synthetic_document_1234",
                               "destination": str(library / "20 — France/Impôts/Avis d'impôt 2026.pdf"),
                               "delivered_at": (now - timedelta(days=2)).isoformat(), "thread_id": "18f0c0ffee999999"}
    (state / "gmail-journal.json").write_text(json.dumps({"schema_version": 1, "source_account": "owner.example@gmail.com",
                                                          "attachments": attachments}))
    for name in ("journal.json", "drive-ingress-journal.json", "config.json"):
        (state / name).write_text("{}")
    (state / "runner.lock").touch()
    (state / "status.json").write_text(json.dumps({
        "checked_at": now.isoformat(), "phase": "needs_review", "model_calls": 0,
        "catalog": {"status": "ready", "documents": 42}, "results": [],
        "drive_ingress": {"status": "idle", "pending": 0, "results": []}, "review_pending": []}))
    # What docxx_suggest.py would answer for these three documents on the Mac mini.
    from dashboard_builder.docxx import docxx_projection
    from dashboard_builder.docxx_actions import suggestions_path
    guesses = {"ticketa4_a4_24102026-115416.pdf": {"folder": "20 — France/Médiathèque", "junk": False,
                                                   "why": "билет Médiathèque Ormesson"},
               "scan_0042.pdf": {"folder": None, "junk": True, "why": "пустой скан без текста"},
               "IMG_2291.jpeg": {"folder": None, "junk": False, "why": "фото без понятного содержания"}}
    items = {row["key"]: {"name": row["name"], **guesses[row["original_name"]]}
             for row in docxx_projection(state, owner=True)["records"] if row.get("original_name") in guesses}
    out = suggestions_path(SERVER.HOME)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"schema_version": 1, "items": items}, ensure_ascii=False))


def prepare_live_sessions():
    """Synthetic sessions for Агенты → Сессии: one Mac answering, one silent."""
    now = datetime.now(timezone.utc)
    at = lambda minutes: (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = [
        ("claude", "Терминал", "Дашборд сессий в командном центре", "agent-dashboard", "approve", 4,
         "Запускаю проверки сайта.", "https://claude.ai/code/session_01PreviewAAAA"),
        ("codex", "Приложение Codex", "Починить корзину в магазине", "shop", "waiting", 12,
         "Готово: корзина снова считает доставку, PR открыт.", "codex://threads/0199aaaa-bbbb-cccc-dddd-eeeeffff0000"),
        ("claude", "Приложение Claude", "Документы для натурализации", "naturalisation", "waiting", 35,
         "Собрал список справок, двух не хватает. Скажи, искать дальше?", None),
        ("claude", "Терминал", "Выкладка Lexi", "lexi", "working", 0, None, "https://claude.ai/code/session_01PreviewBBBB"),
        ("codex", "ChatGPT", "Разбор писем работодателей", "ChatGPT · Работа", "working", 1, None, "codex://threads/0199aaaa-bbbb-cccc-dddd-eeeeffff0001"),
        ("claude", "Терминал", "Резервные копии на Mac mini", "scripts", "waiting", 190, "Копия за ночь на месте.", None),
        ("codex", "Приложение Codex", "Проверка Doctolib", "doctolib", "waiting", 20,
         "Проверка Doctolib закончена: свободных окон нет.", "codex://threads/0199aaaa-bbbb-cccc-dddd-eeeeffff0006"),
        ("codex", "Приложение Codex", "Добавить парсер Doctolib", "doctolib", "stopped", 50,
         "Сначала проверю страницу записи, потом настрою парсер.", "codex://threads/0199aaaa-bbbb-cccc-dddd-eeeeffff0007"),
        # A busy campus: two sessions in one room, and rooms that stay empty.
        ("claude", "Терминал", "Штаб: правила и память", "hq", "working", 0, None, None),
        ("claude", "Терминал", "Медиа: карусель на неделю", "media", "working", 0, None, None),
        ("codex", "Терминал", "Публикации: десять вариантов", "media", "working", 1, None, None),
        ("claude", "Терминал", "Магазин: новая шапка сайта", "shop", "working", 0, None, None),
    ]
    sessions = [{"id": f"0199aaaa-bbbb-cccc-dddd-eeeeffff00{index:02d}", "tool": tool, "app": app, "title": title,
                 "project": project, "branch": None, "state": state, "started_at": at(minutes + 30), "last_at": at(minutes),
                 "reply": reply, "link": link, "approval": "Разрешить команду: npm run check" if state == "approve" else None, "resume": f"cd ~/{project} && {'claude --resume' if tool == 'claude' else 'codex resume'} 0199aaaa-bbbb-cccc-dddd-eeeeffff00{index:02d}"}
                for index, (tool, app, title, project, state, minutes, reply, link) in enumerate(rows)]
    SERVER.LIVE_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    (SERVER.LIVE_SESSIONS_DIR / "mac-mini.json").write_text(json.dumps(
        {"schema": 1, "machine": "mac-mini", "collected_at": at(0), "sessions": sessions[:4] + sessions[5:8]}))
    (SERVER.LIVE_SESSIONS_DIR / "macbook-pro.json").write_text(json.dumps(
        {"schema": 1, "machine": "macbook-pro", "collected_at": at(0), "sessions": sessions[4:5] + sessions[8:]}))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="command-center-preview-") as state:
        FIXTURE_STATE = Path(state)
        SERVER.MANAGER_DECISIONS_FILE = FIXTURE_STATE / "responses.jsonl"
        SERVER.PLATFORM_EDITS_FILE = FIXTURE_STATE / "platform-edits.json"
        SERVER.PLATFORM_CARDS_FILE = FIXTURE_STATE / "platform-cards.json"
        SERVER.MACHINE_LAYOUT_FILE = FIXTURE_STATE / "machine-layout.json"
        SERVER.OWNER_TODO_FILE = FIXTURE_STATE / "owner-todo.json"
        SERVER.CAMPUS_ARCHIVE_FILE = FIXTURE_STATE / "campus-archive.json"
        SERVER.LIVE_SESSIONS_DIR = FIXTURE_STATE / "live-sessions"
        SERVER.HOME = FIXTURE_STATE / "home"  # Synthetic DOCXX state and library for ?fixture=sorting.
        SERVER.JARVIS_VAULT_ROOT = FIXTURE_STATE / "fixture-vault"
        SERVER.DAILY_WORK_DIR = FIXTURE_STATE / "daily-work"
        SERVER.GROWTH_NOTE_FILE = FIXTURE_STATE / "growth-note.md"
        SERVER.GROWTH_EDITS_JOURNAL = FIXTURE_STATE / "growth-edits.jsonl"
        # Synthetic SIM cards for «Телефония» (made-up numbers).
        os.environ["DASHBOARD_TELEPHONY_FILE"] = str(FIXTURE_STATE / "telephony.json")
        (FIXTURE_STATE / "telephony.json").write_text(json.dumps({"sims": [
            {"id": "megafon", "operator": "megafon", "number": "+79990000001", "label": "основной", "kind": "esim", "status": "no_sms", "note": "Пример заметки."},
            {"id": "beeline", "operator": "beeline", "number": "+79990000002", "label": "для банков", "kind": "sim", "status": "active", "balance": 240, "currency": "RUB", "balance_on": "2026-12-01"},
            {"id": "mts", "operator": "mts", "number": "+79990000003", "label": "запасной", "kind": "sim", "status": "unknown"},
            {"id": "t2", "operator": "t2", "number": "+79990000004", "label": "старый", "kind": "sim", "status": "archived"}]}), encoding="utf-8")
        # Synthetic listing stats for «Аренда» (made-up numbers, names and messages).
        os.environ["DASHBOARD_RENT_FILE"] = str(FIXTURE_STATE / "rent.json")
        day = lambda n, h: (STARTED - timedelta(days=n)).replace(hour=h, minute=13, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        (FIXTURE_STATE / "rent.json").write_text(json.dumps({
            "schema": 1, "listing": "Пример: 3-комн., 120 м²", "price_rub": 250000,
            "platforms": [{"id": "cian", "name": "Циан", "url": "https://example.com/cian", "status": "active"},
                          {"id": "domclick", "name": "Домклик", "url": "https://example.com/domclick", "status": "active"},
                          {"id": "yandex", "name": "Яндекс Недвижимость", "status": "moderation"}],
            "snapshots": [{"at": day(n, h), "cian": {"impressions": 400 * (8 - n) + h * 10, "views": 30 * (8 - n) + h, "favorites": 8 - n, "calls": 1, "chats": 4 - n // 2},
                           "domclick": {"impressions": 150 * (8 - n), "views": 9 * (8 - n), "favorites": (8 - n) // 2, "chats": 1}}
                          for n in range(6, -1, -1) for h in (9, 18) if not (n == 0 and h == 18)],
            "inbox": [{"id": "c1", "platform": "cian", "who": "Пример Анна", "text": "Здравствуйте! Можно посмотреть квартиру в субботу днём?", "at": day(0, 8), "answered": False, "url": "https://example.com/chat/1"},
                      {"id": "d1", "platform": "domclick", "who": "Пример Олег", "text": "Рассматриваете семью с собакой?", "at": day(1, 17), "answered": False, "url": "https://example.com/chat/2"},
                      {"id": "c2", "platform": "cian", "who": "Пример Ирина", "text": "Спасибо, понятно.", "at": day(2, 12), "answered": True}]},
            ensure_ascii=False), encoding="utf-8")
        SERVER.GROWTH_NOTE_FILE.write_text(GROWTH_FIXTURE_NOTE, encoding="utf-8")
        (FIXTURE_STATE / "ТРЕКШН.md").write_text(GROWTH_FIXTURE_TRACTION, encoding="utf-8")
        SERVER.AUTO_DEPLOY_STATE_FILE = FIXTURE_STATE / "auto-deploy-state.json"
        SERVER.AUTO_DEPLOY_STATE_FILE.write_text(json.dumps({"deployed_at": (STARTED - timedelta(minutes=7)).strftime("%Y-%m-%dT%H:%M:%SZ")}))
        prepare_navigation_fixture()
        prepare_live_sessions()
        prepare_today_fixture()
        SERVER.CC_ASSISTANT = SERVER.cc_assistant.Assistant(fixture_assistant_answer)
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), PreviewHandler) as server:
            print(f"http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
