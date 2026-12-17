"""Owner-only projection. Read a bounded aggregate, never CRM or issue bodies."""
import json
import time
import re

def _read(path):
    if path.is_symlink() or not path.is_file() or path.resolve() != path.absolute():
        raise ValueError
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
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
