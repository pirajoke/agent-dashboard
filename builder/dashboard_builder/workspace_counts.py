"""Owner-only projection. Only bounded aggregates and allowlisted CRM fields; never CRM or issue bodies."""
import json
import time
import re

def _read(path, limit=65536):
    if path.is_symlink() or not path.is_file() or path.resolve() != path.absolute():
        raise ValueError
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError
    return json.loads(raw)


def _number(value):
    if type(value) is not int or not 0 <= value <= 1_000_000:
        raise ValueError
    return value


def workspace_counts(home):
    config = home / '.config/dashboard-workspaces.json'
    try:
        if not config.exists():
            return None
        settings = _read(config)
        folder, keys, labels = settings['folder'], settings['keys'], settings['labels']
        if not isinstance(keys, list) or len(keys) != 7 or len(set(keys)) != 7:
            raise ValueError
        if not all(re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', k) for k in [folder, *keys]):
            raise ValueError
        if not isinstance(labels, list) or len(labels) != 3 or not all(
                isinstance(s, str) and s.isprintable() and 1 <= len(s.strip()) <= len(s) <= 32 for s in labels):
            raise ValueError
        data = _read(home / '.local/share' / folder / 'overview.json')
        now = time.time()
        for key in ('at', 'cycle'):
            if type(data[key]) is not int or not -60 <= now - data[key] < 900:
                raise ValueError
        rows = []
        for key in keys:
            cells = data['rows'][key]
            if not isinstance(cells, list) or len(cells) != 4:
                raise ValueError
            rows.append([_number(n) for n in cells])
        if not isinstance(data['bad'], list) or not isinstance(data['plans'], dict):
            raise ValueError
        errors = sorted({_number(n) for n in data['bad']})
        if errors and errors[-1] >= 5:
            raise ValueError
        return dict(state='ready', labels=labels, rows=rows, crm=data['at'], board=data['cycle'],
                    pending=len(data['plans']), tasks=_number(data['tasks']), failures=errors)
    except (OSError, KeyError, TypeError, ValueError, RecursionError, RuntimeError, OverflowError):
        return {'state': 'unavailable'}


def mini_queue(home):
    """Count dispatcher decisions, never the unfiltered issue search."""
    from datetime import datetime

    def epoch(value):
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError
        return int(stamp.timestamp())

    try:
        snapshot = _read(home / "mac-jobs/status.json")
        at = epoch(snapshot["at"])
        now = time.time()
        jobs = snapshot["jobs"]
        if not -60 <= now - at < 300 or not isinstance(jobs, list) or snapshot.get("dry_run"):
            raise ValueError
        states = [job["state"] for job in jobs]
        if set(states) - {"working", "waiting", "elsewhere", "held"}:
            raise ValueError
        limit = home / ".local/state/hq/claude-limit.json"
        value = _read(limit).get("paused_until") if limit.exists() else None
        reset = epoch(value) if value else 0
        engine = snapshot.get("engine")
        if engine not in ("codex", "claude"):
            engine = None
        gate = snapshot["resource_gate"]
        pause = None
        if gate["paused"]:
            pause = "cpu" if gate.get("reason") == "cpu" else "resources"
        elif snapshot["result"] == "paused":
            pause = "limit"
        elif snapshot["result"] == "fallback-held":
            pause = "held"
        return dict(state="ready", at=at, waiting=states.count("waiting"), working=states.count("working"),
                    held=states.count("held"), engine=engine, pause=pause, reset=reset if reset > now else None)
    except (OSError, KeyError, TypeError, ValueError, RecursionError, RuntimeError, OverflowError, AttributeError):
        return {"state": "unavailable"}


def _text(value, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or not value.isprintable() or (required and not value.strip()):
        raise ValueError
    return value


def crm_view(home):
    """Owner-only CRM opportunities by project, rebuilt from allowlisted fields of a local snapshot."""
    try:
        path = home / '.local/share/crm-view/crm-view.json'
        if not path.exists():
            return None
        data = _read(path, limit=262144)
        if data.get('version') != 1 or type(data.get('at')) is not int or not -60 <= time.time() - data['at'] < 1800:
            raise ValueError
        projects = data['projects']
        if not isinstance(projects, list) or len(projects) > 12:
            raise ValueError
        out, seen = [], set()
        for group in projects:
            key = group['key']
            if not isinstance(key, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,39}', key) or key in seen:
                raise ValueError
            seen.add(key)
            items = group['items']
            if not isinstance(items, list) or len(items) > 200:
                raise ValueError
            rows = []
            for item in items:
                updated = item['updated']
                if updated is not None and not (isinstance(updated, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', updated)):
                    raise ValueError
                if type(item['archived']) is not bool:
                    raise ValueError
                rows.append(dict(title=_text(item['title'], 240, required=True), stage=_text(item['stage'], 240),
                                 updated=updated, next=_text(item['next'], 240), archived=item['archived'],
                                 reason=_text(item['reason'], 240)))
            out.append(dict(key=key, label=_text(group['label'], 32, required=True), meetings=_number(group['meetings_30d']), items=rows))
        return dict(state='ready', at=data['at'], projects=out)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, RecursionError, RuntimeError, OverflowError):
        return {'state': 'unavailable'}
