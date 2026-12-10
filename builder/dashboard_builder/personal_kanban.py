"""Owner-only GitHub issue board. The local ledger stores operation hashes, not tasks."""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo
from pathlib import Path

MARKER = re.compile(r'^<!-- cc-task (.+?) -->$', re.MULTILINE)
STATES = ('todo', 'doing', 'done')
# Card types (Max 2026-12-08): a plain card is a «дело»; ideas, goals and «жду» carry a type:* label.
# The old `idea` label still reads as an idea. Kind lives in labels, not in the marker, so revisions stay stable.
KINDS = ('task', 'idea', 'goal', 'waiting')
KIND_LABELS = {'idea': 'type:idea', 'goal': 'type:goal', 'waiting': 'type:waiting'}
LEGACY_LABELS = {'idea': 'idea'}
TYPE_LABELS = {*KIND_LABELS.values(), *LEGACY_LABELS}


def label_names(issue):
    return [label.get('name', '') if isinstance(label, dict) else str(label) for label in issue.get('labels') or []]


def kind_of(issue):
    names = set(label_names(issue))
    for kind, label in KIND_LABELS.items():
        if label in names:
            return kind
    for label, kind in LEGACY_LABELS.items():
        if label in names:
            return kind
    return 'task'


def checked_kind(value):
    if value not in KINDS:
        raise ValueError('Неизвестный тип карточки')
    return value


class Conflict(ValueError):
    pass


class RequestRejected(RuntimeError):
    """The remote create request was definitely rejected before creating an issue."""

def gh(method, path, payload=None):
    exe = shutil.which('gh')
    if not exe:
        local = Path.home() / '.local' / 'bin' / 'gh'
        exe = str(local) if local.is_file() else '/opt/homebrew/bin/gh'
    args = [exe, 'api', '--hostname', 'github.com', '-X', method, path]
    if payload is not None:
        args.extend(['--input', '-'])
    result = subprocess.run(args, input=json.dumps(payload) if payload is not None else None,
                            text=True, capture_output=True, timeout=20)
    if result.returncode:
        error = result.stderr.lower()
        if method == 'POST' and (
            re.search(r'http (?:400|401|403|404|405|413|415|422|429)\b', error)
            or 'connection refused' in error or 'no such host' in error
        ):
            raise RequestRejected('GitHub отклонил создание задачи. Можно повторить.')
        raise RuntimeError('GitHub недоступен для этой операции')
    return json.loads(result.stdout)


def checked_date(value):
    if not isinstance(value, str) or (value and date.fromisoformat(value).isoformat() != value):
        raise ValueError('Нужна дата ГГГГ-ММ-ДД')
    return value


def short(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError('Некорректное поле задачи')
    value = value.strip()
    if required and not value:
        raise ValueError('Пустое обязательное поле')
    return value


def marker(meta):
    return '<!-- cc-task ' + json.dumps(meta, ensure_ascii=False).replace('<', r'\u003c').replace('>', r'\u003e') + ' -->'


# Each board request used to spend two extra GitHub calls (who am I, is the repo private) before the real
# one, so a tick took ~2 s (Mark 2026-11-25 «не тыкаются кнопки»). The answers are kept for 10 minutes,
# only for the real GitHub client; a repo that stops being private is noticed within that window.
_CHECKED = {}
CHECK_TTL_S = 600


class IssueCache:
    """A recent copy of the board's issues (open and closed) per repository, shared by all requests.

    Max 2026-12-09 «очень долго загружаются задачки»: every board or «Сегодня» read paged through all
    issues with `gh` (1–3 s each time). Now a read younger than FRESH_S is answered from memory, an older
    one (up to KEEP_S) is answered at once and refreshed in the background (the reply says it is stale, so
    the page asks again a moment later), and only a cold cache waits for GitHub. Writes go through GitHub
    as before and put the issue they got back into the copy, so a card never jumps back after a click.
    """

    FRESH_S = 15
    KEEP_S = 24 * 3600

    def __init__(self, *, clock=time.monotonic, background=None):
        self._clock = clock
        self._lock = threading.Lock()
        self._rows = {}  # repo -> ({number: issue}, loaded_at)
        self._touched = {}  # repo -> {number: when a write put it in}
        self._refreshing = set()
        self._background = background or (lambda work: threading.Thread(target=work, daemon=True).start())

    @staticmethod
    def _ordered(rows):
        return sorted(rows.values(), key=lambda issue: issue.get('number') or 0, reverse=True)

    def read(self, repo, load):
        """Issues of `repo` and whether they may be out of date (a refresh is then already running)."""
        now = self._clock()
        with self._lock:
            entry = self._rows.get(repo)
            age = now - entry[1] if entry else None
            if entry and age < self.FRESH_S:
                return self._ordered(entry[0]), False
            if entry and age < self.KEEP_S:
                if repo not in self._refreshing:
                    self._refreshing.add(repo)
                    self._background(lambda: self._refresh(repo, load))
                return self._ordered(entry[0]), True
        issues = load()
        self.store(repo, issues, now)
        with self._lock:
            return self._ordered(self._rows[repo][0]), False

    def _refresh(self, repo, load):
        try:
            started = self._clock()
            self.store(repo, load(), started)
        except Exception:  # noqa: BLE001 - the old copy stays; the next read tries again
            pass
        finally:
            with self._lock:
                self._refreshing.discard(repo)

    def store(self, repo, issues, loaded_at):
        with self._lock:
            old = self._rows.get(repo, ({}, None))[0]
            touched = self._touched.get(repo, {})
            rows = {}
            for issue in issues:
                number = issue.get('number')
                kept = old.get(number)
                # A write answered while this list was loading is newer than the list: keep it.
                if kept and (kept.get('updated_at') or '') > (issue.get('updated_at') or ''):
                    issue = kept
                rows[number] = issue
            # A card created or changed after this list started loading is not in it yet: keep it.
            for number, at in touched.items():
                if at >= loaded_at and number not in rows and number in old:
                    rows[number] = old[number]
            self._touched[repo] = {n: at for n, at in touched.items() if at >= loaded_at}
            self._rows[repo] = (rows, loaded_at)

    def remember(self, repo, issue):
        if not isinstance(issue, dict) or 'number' not in issue:
            return
        with self._lock:
            entry = self._rows.get(repo)
            if entry:
                entry[0][issue['number']] = issue
                self._touched.setdefault(repo, {})[issue['number']] = self._clock()

    def clear(self):
        with self._lock:
            self._rows.clear()
            self._touched.clear()


ISSUES = IssueCache()


_RECHECKING = set()
_RECHECK_LOCK = threading.Lock()


def _recheck_in_background(key, repo):
    with _RECHECK_LOCK:
        if key in _RECHECKING:
            return
        _RECHECKING.add(key)

    def work():
        try:
            if gh('GET', f'repos/{repo}').get('private') is True:
                _CHECKED[key] = (repo, time.monotonic())
            else:
                _CHECKED.pop(key, None)
                ISSUES.clear()
        except Exception:  # noqa: BLE001 - keep the last answer; the next read tries again
            pass
        finally:
            with _RECHECK_LOCK:
                _RECHECKING.discard(key)

    threading.Thread(target=work, daemon=True).start()


def warm():
    """Load the board once when the server starts, so the first «Задачи» or «Сегодня» after a deploy is instant."""
    try:
        Board().all_issues()
    except Exception:  # noqa: BLE001 - no GitHub yet: the first read loads it
        pass


class Board:
    def __init__(self, *, api=gh, repo=None, ledger=None, cache=None):
        self.api = api
        # Only the real GitHub client shares the cache; tests and other clients read live unless they pass one.
        self.cache = cache if cache is not None else (ISSUES if api is gh else None)
        self.stale = False
        cached = api is gh and _CHECKED.get(repo or '')
        if cached:
            self.repo = cached[0]
            if time.monotonic() - cached[1] >= CHECK_TTL_S:
                # Re-check in the background (Max 2026-12-09 «долго»): a repo that stopped being private is
                # dropped from _CHECKED, so the next read checks again and refuses.
                _recheck_in_background(repo or '', self.repo)
        else:
            self.repo = repo or os.environ.get('COMMAND_CENTER_TASK_REPO') or (api('GET', 'user')['login'] + '/HQ')
            if not re.fullmatch(r'[\w.-]+/[\w.-]+', self.repo):
                raise ValueError('Некорректный репозиторий')
            if api('GET', f'repos/{self.repo}').get('private') is not True:
                raise RuntimeError('Для личных задач нужен закрытый репозиторий')
            if api is gh:
                _CHECKED[repo or ''] = (self.repo, time.monotonic())
        self.root = f'repos/{self.repo}'
        self.ledger = ledger or Path.home() / '.agent-bridge' / 'kanban-requests.sqlite3'

    def task(self, issue):
        match = MARKER.search(issue.get('body') or '')
        if not match or 'pull_request' in issue:
            return None
        meta = json.loads(match[1])
        revision = hashlib.sha256(json.dumps([issue['title'], issue['body'], issue['state'],
                                               issue.get('updated_at')]).encode()).hexdigest()
        return dict(id=issue['number'], title=issue['title'], project=meta['project'],
                    status='done' if issue['state'] == 'closed' else meta['lane'],
                    plan=meta.get('plan', ''), due=meta.get('due', ''), kind=kind_of(issue), revision=revision,
                    url=f"https://github.com/{self.repo}/issues/{issue['number']}")

    def issues(self, state='all'):
        page = 1
        while True:
            batch = self.api('GET', f'{self.root}/issues?labels=command-center&state={state}&per_page=100&page={page}')
            yield from batch
            if len(batch) < 100:
                break
            page += 1

    def all_issues(self):
        """Open and closed issues, from the shared copy when there is one (see IssueCache)."""
        if self.cache is None:
            return list(self.issues('all'))
        rows, self.stale = self.cache.read(self.repo, lambda: list(self.issues('all')))
        return rows

    def remember(self, issue):
        if self.cache is not None:
            self.cache.remember(self.repo, issue)
        return issue

    def list(self, include_done=False):
        if self.cache is None:
            rows = self.issues('all' if include_done else 'open')
        else:
            rows = [i for i in self.all_issues() if include_done or i.get('state') == 'open']
        return [t for i in rows if (t := self.task(i))]

    def apply(self, action, fields):
        if action == 'list_tasks':
            view = fields.get('view', 'all' if fields.get('include_done') is True else 'open')
            if view not in ('all', 'open', 'day', 'overdue'):
                raise ValueError('Неизвестный вид списка')
            kind = fields.get('kind')
            if kind is not None:
                checked_kind(kind)
            cards = self.list(include_done=view == 'all')
            if kind is not None:
                cards = [card for card in cards if card['kind'] == kind]
            today = datetime.now(ZoneInfo('Europe/Paris')).date().isoformat()
            if view in ('day', 'overdue'):
                # The day plan and overdue list are about things to do, not ideas, goals or waiting.
                cards = [card for card in cards if card['kind'] == 'task']
            if view == 'day':
                return [card for card in cards if card['plan'] == today]
            if view == 'overdue':
                return [card for card in cards if card['due'] and card['due'] < today]
            return cards
        if action not in ('create_task', 'update_task'):
            raise ValueError('Неизвестная операция')
        self.ledger.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        db = sqlite3.connect(self.ledger, timeout=60, isolation_level=None)
        try:
            db.execute('CREATE TABLE IF NOT EXISTS requests (key TEXT PRIMARY KEY, signature TEXT, number INTEGER)')
            # A process lock covers reconciliation and remote writes including ambiguous timeouts.
            import fcntl
            with self.ledger.with_suffix('.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                if action == 'create_task':
                    return self.create(fields, db)
                return self.update(fields)
        finally:
            db.close()

    def create(self, f, db):
        key = short(f['source_key'], 200, required=True)
        title = short(f['title'], 250, required=True)
        project = short(f.get('project') or 'Личное', 120, required=True)
        kind = checked_kind(f.get('kind', 'task'))
        meta = dict(key=hashlib.sha256(key.encode()).hexdigest(), project=project, lane='todo',
                    plan=checked_date(f.get('plan', '')), due=checked_date(f.get('due', '')))
        # A plain task keeps the old signature, so retries of requests made before types still match.
        sig = hashlib.sha256(json.dumps([title, meta] if kind == 'task' else [title, meta, kind],
                                        sort_keys=True).encode()).hexdigest()
        # GitHub issue numbers are unique only within one repository.
        ledger_key = self.repo.casefold() + ':' + meta['key']
        row = db.execute('SELECT signature, number FROM requests WHERE key=?', (ledger_key,)).fetchone()
        if row:
            if row[0] != sig:
                raise Conflict('Этот запрос уже использован для другой задачи')
            if row[1]:
                return self.task(self.remember(self.api('GET', f'{self.root}/issues/{row[1]}')))
        for issue in self.issues():
            m = MARKER.search(issue.get('body') or '')
            if m and json.loads(m[1]).get('key') == meta['key']:
                db.execute('INSERT OR REPLACE INTO requests VALUES (?,?,?)', (ledger_key, sig, issue['number']))
                return self.task(self.remember(issue))
        if row:
            raise Conflict('GitHub ещё не подтвердил предыдущую попытку. Обнови список.')
        db.execute('INSERT INTO requests VALUES (?,?,NULL)', (ledger_key, sig))
        try:
            created = self.api('POST', f'{self.root}/issues',
                               {'title': title, 'body': marker(meta),
                                'labels': ['command-center'] + ([KIND_LABELS[kind]] if kind != 'task' else [])})
        except (RequestRejected, ConnectionRefusedError, FileNotFoundError):
            db.execute('DELETE FROM requests WHERE key=?', (ledger_key,))
            raise
        db.execute('UPDATE requests SET number=? WHERE key=?', (created['number'], ledger_key))
        return self.task(self.remember(created))

    def update(self, f):
        number = f['id']
        if type(number) is not int or number <= 0:
            raise ValueError('Некорректный номер задачи')
        path = f'{self.root}/issues/{number}'
        issue = self.remember(self.api('GET', path))
        task = self.task(issue)
        if not task or task['revision'] != f['revision']:
            raise Conflict('Обнови список: карточка изменилась')
        body = issue['body']
        m = MARKER.search(body)
        meta = json.loads(m[1])
        status = f.get('status', task['status'])
        if status not in STATES:
            raise ValueError('Неизвестный статус')
        if status != 'done':
            meta['lane'] = status
        for field in ('due','plan'):
            if field in f:
                meta[field] = checked_date(f[field])
        change = {'body': body[:m.start()] + marker(meta) + body[m.end():],
                  'state': 'closed' if status == 'done' else 'open'}
        if 'kind' in f:
            kind = checked_kind(f['kind'])
            # PATCH labels replaces the whole set: keep every non-type label (command-center included).
            labels = [name for name in label_names(issue) if name and name not in TYPE_LABELS]
            if 'command-center' not in labels:
                labels.insert(0, 'command-center')
            labels += [KIND_LABELS[kind]] if kind != 'task' else []
            # Send labels only when they change: PATCH replaces the set, so a label added meanwhile would be lost.
            if labels != label_names(issue):
                change['labels'] = labels
        return self.task(self.remember(self.api('PATCH', path, change)))
