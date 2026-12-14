"""Local price versions and short-lived daily accounting. No database or daemon."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from zoneinfo import ZoneInfo


def owned(fd):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise PermissionError('expected a private regular file')


@contextmanager
def exclusive(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe accounting directory')
    with os.fdopen(os.open(root / 'lock', os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CREAT | os.O_RDWR,
                           0o600), 'r+') as lock:
        owned(lock.fileno())
        fcntl.flock(lock, fcntl.LOCK_EX)
        for path in root.glob('.pending-*'):
            path.unlink(missing_ok=True)
        yield


def read(path):
    try:
        with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8') as f:
            owned(f.fileno())
            data = json.load(f)
            if not isinstance(data, dict) or data.get('version') != 1:
                raise ValueError('unknown accounting format')
            return data
    except FileNotFoundError:
        return None


def daily_ok(data):
    return (isinstance(data.get('zone'), str)
            and isinstance(data.get('day'), list) and len(data['day']) == 2
            and all(type(v) is int for v in data['day'])
            and isinstance(data.get('rows'), dict))


def write(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.pending-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(data, out, separators=(',', ':'), allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def system_zone(now):
    name = os.environ.get('TZ', '').lstrip(':')
    if not name:
        name = os.path.realpath('/etc/localtime').partition('/zoneinfo/')[-1]
    if name:
        try:
            ZoneInfo(name)
            return name
        except (KeyError, ValueError):
            pass
    # Some minimal Linux installs only supply /etc/localtime.
    return datetime.fromtimestamp(now).astimezone().strftime('%z')


def bounds(now, name):
    if re.fullmatch(r'[+-][0-9]{4}', name):
        zone = datetime.strptime(name, '%z').tzinfo
    else:
        zone = ZoneInfo(name)
    start = datetime.fromtimestamp(now, zone).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def parse_date(text):
    stamp = datetime.fromisoformat(text.removesuffix('Z') + ('+00:00' if text.endswith('Z') else ''))
    if stamp.tzinfo is None:
        raise ValueError('price changes require an explicit offset')
    return int(stamp.timestamp())


def rate_values(values):
    if len(values) != 5 or not all(re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,12})?', v) for v in values):
        raise ValueError('invalid rate')
    return tuple(map(Decimal, values))


class History:
    """Call under exclusive(). Price events are independent of session checkpoints."""

    def __init__(self, root, now, zone, overrides, dated, standard):
        self.root = root
        path = root / 'prices.json'
        state = read(path) or dict(version=1, events={}, active={}, zone=system_zone(now))
        old = json.dumps(state)
        if zone:
            state['zone'] = zone
        self.day = bounds(now, state['zone'])
        events = state['events']
        active = {k: list(map(str, v)) for k, v in overrides.items()}
        for model in set(active) | set(state['active']):
            if active.get(model) != state['active'].get(model):
                events.setdefault(model, {})[str(int(now))] = [active.get(model), 'observed']
        state['active'] = active
        # A dated correction overrides a previously observed change at the same instant.
        for item in filter(None, dated.split(';')):
            date, model, *values = item.split(',')
            stamp = str(parse_date(date))
            rate_values(values)
            events.setdefault(model.lower(), {})[stamp] = [values, 'explicit']
        # Keep each built-in schedule with its verification date, including the long tier.
        catalog = state.setdefault('catalog', {})
        catalog['2026-12-14'] = {k: list(map(str, v)) for k, v in standard.items()}
        self.catalog = sorted((parse_date(d + 'T00:00:00+08:00'),
                               {k: rate_values(v) for k, v in table.items()})
                              for d, table in catalog.items())
        self.events = {model: sorted((int(ts), rate_values(v) if v is not None else None)
                                    for ts, (v, source) in entries.items())
                       for model, entries in events.items()}
        if old != json.dumps(state):
            write(path, state)
        self.daily = root / 'today.json'
        try:
            prior = read(self.daily)
        except ValueError:
            prior = None
        if prior is not None and not daily_ok(prior):
            prior = None
        self.changed_zone = bool(prior and prior['zone'] != state['zone'])
        self.zone = state['zone']
        self.sweep = not prior or prior['day'] != list(self.day)
        if prior is None or self.sweep:
            self.daily.unlink(missing_ok=True)
            prior = None
        self.previous = prior
        if prior:
            self.changed_zone |= prior.get('changed_zone', False)

    def rates(self, model, base, stamp, long_context):
        uncertain = None
        for key in ((model, base) if model != base else (base,)):
            records = self.events.get(key)
            if not records:
                continue
            for start, values in reversed(records):
                if start <= stamp:
                    if values is not None:
                        return values, False
                    break
            else:
                # A future price is not proof of an earlier price; it is only a fallback.
                if records[0][1] is not None:
                    uncertain = (records[0][0], records[0][1])
        key = base + ':long' if long_context else base
        for ts, table in reversed(self.catalog):
            if key in table:
                if ts <= stamp:
                    return table[key], False
                if uncertain is None or ts < uncertain[0]:
                    uncertain = (ts, table[key])
        return (uncertain[1], True) if uncertain else (None, True)

    def retain(self, rows, sources):
        """Keep deleted sources, replace corrected live files, deduplicate restored copies."""
        if self.previous:
            removed = set()
            for key, item in self.previous['rows'].items():
                source, row, conflict = item
                if (not re.fullmatch('[0-9a-f]{64}', key) or not re.fullmatch('[0-9a-f]{64}', source)
                        or type(conflict) is not bool or len(row) != 8 or not isinstance(row[0], str)
                        or not all(type(v) is int and 0 <= v < 10**18 for v in row[1:])
                        or not self.day[0] <= row[6] < self.day[1] or row[7] not in (0, 1)):
                    raise ValueError('invalid daily record')
                if key not in rows and item[0] not in sources:
                    rows[key] = item
                    removed.add(source)
            self.sweep |= removed != set(self.previous.get('deleted', []))
        data = dict(version=1, zone=self.zone, day=list(self.day), rows=rows,
                    changed_zone=self.changed_zone, deleted=sorted({v[0] for v in rows.values() if v[0] not in sources}))
        if self.previous != data:
            write(self.daily, data)
        return rows.values()


def purge_checkpoints(cache, day):
    """Drop private cursor files referencing removed transcripts, including subtasks."""
    if not cache.is_dir() or cache.is_symlink() or cache.stat().st_uid != os.getuid():
        return
    for pattern in ('.claude-sl-day-*.json', 'claude-statusline-*.json'):
        for path in cache.glob(pattern):
            try:
                with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8') as f:
                    owned(f.fileno())
                    before = os.fstat(f.fileno())
                    state = json.load(f)
                stale = 'day' in state and state['day'] != list(day)
                if not stale and all(os.path.isfile(p) for p in state['files']):
                    continue
                if not os.path.samestat(before, path.lstat()):
                    continue
                path.unlink()
                if path.name.startswith('claude-statusline-'):
                    sid = path.stem[len('claude-statusline-'):]
                    for name in (f'claude-sl-tok-{sid}.cache', f'claude-sl-skip-{sid}'):
                        (cache / name).unlink(missing_ok=True)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                continue


def expire(root, cache, now):
    path = root / 'today.json'
    try:
        prior = read(path)
        stale = prior is not None and (not daily_ok(prior) or not prior['day'][0] <= now < prior['day'][1])
    except ValueError:
        stale = True
    if stale:
        path.unlink(missing_ok=True)
        purge_checkpoints(cache, ())


def manage(root, cache, command):
    with exclusive(root):
        if command == 'expire':
            expire(root, cache, time.time())
        elif command == 'prices':
            print(json.dumps(read(root / 'prices.json') or {}, ensure_ascii=False, indent=2))
        elif command in ('clear-prices', 'clear-day'):
            name = 'prices.json' if command == 'clear-prices' else 'today.json'
            # Clearing prices must not silently reset a pinned budget timezone.
            zone = None
            if command == 'clear-prices':
                try:
                    zone = (read(root / name) or {}).get('zone')
                except ValueError:
                    pass
            if zone:
                write(root / name, dict(version=1, zone=zone, active={}, events={}))
            else:
                (root / name).unlink(missing_ok=True)
            purge_checkpoints(cache, ())
            if cache.is_dir() and not cache.is_symlink() and cache.stat().st_uid == os.getuid():
                for pattern in ('.claude-sl-day-*.json', 'claude-sl-tok-*.cache', 'claude-sl-skip-*'):
                    for path in cache.glob(pattern):
                        if path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid():
                            path.unlink(missing_ok=True)
        else:
            raise ValueError('choose prices, clear-prices, clear-day or expire')


if __name__ == '__main__':
    import sys
    try:
        manage(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    except (IndexError, ValueError, OSError) as error:
        sys.exit(str(error))
