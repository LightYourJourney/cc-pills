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


def daily_record_ok(key, item, day):
    if not (isinstance(key, str) and re.fullmatch('[0-9a-f]{64}', key)
            and isinstance(item, list) and len(item) == 3):
        return False
    source, row, conflict = item
    return (isinstance(source, str) and re.fullmatch('[0-9a-f]{64}', source)
            and type(conflict) is bool and isinstance(row, list) and len(row) == 8
            and isinstance(row[0], str)
            and all(type(v) is int and 0 <= v < 10**18 for v in row[1:])
            and day[0] <= row[6] < day[1] and row[7] in (0, 1))


def daily_ok(data):
    day = data.get('day')
    deleted = data.get('deleted', [])
    quality = data.get('quality', {})
    return (isinstance(data.get('zone'), str)
            and isinstance(day, list) and len(day) == 2
            and all(type(v) is int for v in day)
            and isinstance(data.get('changed_zone', False), bool)
            and isinstance(data.get('rows'), dict)
            and isinstance(deleted, list) and all(isinstance(v, str) for v in deleted)
            and all(daily_record_ok(k, v, day) for k, v in data['rows'].items())
            and isinstance(quality, dict) and quality.keys() <= data['rows'].keys()
            and all(isinstance(rank, list) and len(rank) == 5
                    and all(type(v) is int and v in (0, 1) for i, v in enumerate(rank) if i != 1)
                    and type(rank[1]) is int and rank[1] == data['rows'][key][1][2]
                    for key, rank in quality.items()))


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
    # fold=0：午夜 DST 回拨当天的 00:30 本身属于第二段 00:00–01:00（fold=1），不能据此挪后一天起点
    start = datetime.fromtimestamp(now, zone).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def parse_date(text):
    stamp = datetime.fromisoformat(text.removesuffix('Z') + ('+00:00' if text.endswith('Z') else ''))
    if stamp.tzinfo is None:
        raise ValueError('price changes require an explicit offset')
    return int(stamp.timestamp())


def rate_values(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 5
            or not all(isinstance(v, str) and re.fullmatch(r'[0-9]{1,6}(?:\.[0-9]{1,12})?', v)
                       for v in values)):
        raise ValueError('invalid rate')
    return tuple(map(Decimal, values))


def price_strings(values):
    # str(Decimal('0.000000000')) is '0E-9', which is not an accepted fixed-point rate.
    return [format(v, 'f') if isinstance(v, Decimal) else str(v) for v in values]


def update_price_events(state, overrides, dated, now):
    """Record effective price changes without reinterpreting an old interval after a config edit."""
    events = state['events']
    active = {model: price_strings(v) for model, v in overrides.items()}
    configured = {}
    for item in filter(None, dated.split(';')):
        date, model, *values = item.split(',')
        rate_values(values)
        configured.setdefault(model.lower(), {})[str(parse_date(date))] = values

    def latest(table):
        return max((key for key in table if int(key) <= now), key=int, default=None)

    previous = state.get('dated_active')
    since = state.setdefault('undated_since', {})
    if not isinstance(since, dict) or any(type(v) is not int for v in since.values()):
        raise ValueError('invalid override timestamp')
    if previous is None:
        # Older snapshots did not record which dated entries were still enabled. Preserve the
        # legacy fallback where the current config proves it; do not invent a past removal date.
        previous = {}
        for model, entries in events.items():
            previous[model] = {at: values for at, (values, kind) in entries.items() if kind == 'explicit'}
            for at, (values, kind) in tuple(entries.items()):
                if values is None and kind == 'observed':
                    applicable = [t for t in configured.get(model, {}) if int(t) <= int(at)]
                    if applicable:
                        entries[at] = [configured[model][max(applicable, key=int)], 'observed']
            if model in state['active'] and model not in since:
                starts = [int(at) for at, (values, kind) in entries.items()
                          if kind == 'observed' and values == state['active'][model]]
                since[model] = max(starts, default=now)
    if not isinstance(previous, dict) or any(not isinstance(v, dict) for v in previous.values()):
        raise ValueError('invalid dated override history')

    for model in set(active) | set(state['active']) | set(configured) | set(previous):
        actual = active.get(model)
        prior = state['active'].get(model)
        dates = configured.get(model, {})
        old_dates = previous.get(model, {})
        if actual == prior and dates == old_dates:
            continue
        entries = events.setdefault(model, {})
        # A scheduled future price that was removed from config never came into effect.
        for at in old_dates.keys() - dates.keys():
            if int(at) > now and entries.get(at) == [old_dates[at], 'explicit']:
                del entries[at]
        if actual != prior:
            if actual is None:
                since.pop(model, None)
            else:
                since[model] = now
        for at, values in dates.items():
            entries[at] = [values, 'explicit']
        latest_dated = latest(dates)
        if (latest_dated is not None
                and (actual is None or int(latest_dated) >= since.get(model, now))):
            actual = dates[latest_dated]
        at = latest(entries)
        if actual != (entries[at][0] if at is not None else None):
            entries[str(now)] = [actual, 'observed']
    state['active'] = active
    state['dated_active'] = configured


class History:
    """Call under exclusive(). Price events are independent of session checkpoints."""

    def __init__(self, root, now, zone, overrides, dated, standard, standard_date, more=()):
        self.root = root
        path = root / 'prices.json'
        state = read(path) or dict(version=1, events={}, active={}, zone=system_zone(now))
        if not isinstance(state.get('events'), dict) or not isinstance(state.get('active'), dict):
            raise ValueError('invalid price history')
        if not isinstance(state.get('catalog', {}), dict):
            raise ValueError('invalid price catalog')
        old = json.dumps(state)
        if zone:
            state['zone'] = zone
        if not isinstance(state.get('zone'), str):
            raise ValueError('invalid budget zone')
        self.day = bounds(now, state['zone'])
        update_price_events(state, overrides, dated, int(now))
        # Keep each built-in schedule with its verification date, including the long tier.
        catalog = state.setdefault('catalog', {})
        # 每张内置表各占一个核对日；较新的表（如 DeepSeek）单独成表，旧版只会重写自己那一天，
        # 且表里每项都是五个定点数字符串（高峰价用 ':peak' 键），旧版读到也不报错。
        builtin = {}
        for day, table in ((standard_date, standard), *more):
            builtin.setdefault(day, {}).update({k: price_strings(v) for k, v in table.items()})
        catalog.update(builtin)
        parsed_catalog = []
        for day, table in catalog.items():
            if not isinstance(day, str) or not isinstance(table, dict):
                raise ValueError('invalid price catalog')
            parsed_catalog.append((parse_date(day + 'T00:00:00+08:00'),
                                   {k: rate_values(v) for k, v in table.items()}))
        self.catalog = sorted(parsed_catalog)
        parsed_events = {}
        for model, entries in state['events'].items():
            if not isinstance(model, str) or not isinstance(entries, dict):
                raise ValueError('invalid price events')
            records = []
            for stamp, item in entries.items():
                if not isinstance(item, list) or len(item) != 2 or not isinstance(item[1], str):
                    raise ValueError('invalid price event')
                records.append((int(stamp), None if item[0] is None else rate_values(item[0])))
            parsed_events[model] = sorted(records)
        self.events = parsed_events
        if old != json.dumps(state):
            write(path, state)
        self.daily = root / 'today.json'
        try:
            prior = read(self.daily)
        except (ValueError, OSError, RecursionError):
            prior = None
        if prior is not None and not daily_ok(prior):
            prior = None
        self.changed_zone = bool(prior and prior['zone'] != state['zone'])
        self.zone = state['zone']
        self.sweep = not prior or prior['day'] != list(self.day)
        if prior is None or self.sweep:
            # 时区变化使旧日界作废时留下空记录：本轮没扫完，「过渡日不完整」标记也不能丢。
            carry = bool(prior and self.changed_zone)
            try:
                self.daily.unlink(missing_ok=True)
            except OSError:
                pass
            prior = None
            if carry:
                prior = dict(version=1, zone=self.zone, day=list(self.day), rows={},
                             changed_zone=True, deleted=[])
                try:
                    write(self.daily, prior)
                except OSError:
                    pass
        self.previous = prior
        if prior:
            self.changed_zone |= prior.get('changed_zone', False)

    def rates(self, model, base, stamp, long_context, table=None):
        """table 指定内置价表里的键（如 DeepSeek 的平时 / 高峰价）；不给时按 base 与长上下文选键。
        自定义价永远按 model / base 先查，table 只影响内置表。"""
        uncertain = None
        for key in ((model, base) if model != base else (base,)):
            records = self.events.get(key)
            if not records:
                continue
            for start, values in reversed(records):
                if start <= stamp:
                    if values is not None:
                        return values, False
                    # A persisted removal applies only from its recorded second onward.
                    break
            else:
                # A future price is not proof of an earlier price; it is only a fallback.
                if records[0][1] is not None:
                    uncertain = (records[0][0], records[0][1])
        key = table or (base + ':long' if long_context else base)
        for ts, prices in reversed(self.catalog):
            if key in prices:
                if ts <= stamp:
                    return prices[key], False
                if uncertain is None or ts < uncertain[0]:
                    uncertain = (ts, prices[key])
        return (uncertain[1], True) if uncertain else (None, True)

    def retain(self, rows, sources, quality=None):
        """Keep deleted sources, replace corrected live files, deduplicate restored copies."""
        quality = {} if quality is None else quality
        if self.previous:
            removed = set()
            old_quality = self.previous.get('quality', {})
            for key, item in self.previous['rows'].items():
                if not daily_record_ok(key, item, self.day):
                    raise ValueError('invalid daily record')
                source, row, conflict = item
                if source in sources:
                    continue
                if key in rows:
                    if key in old_quality and key in quality:
                        # Same ordering as live matching (terminal, output, counting details).
                        if old_quality[key] <= quality[key]:
                            continue
                    else:
                        # v1 snapshots without quality keep their previous comparison rule.
                        new = rows[key][1]
                        if not (row[2] > new[2] or (row[2] == new[2] and not row[7] and new[7])):
                            continue
                rows[key] = item
                if key in old_quality:
                    quality[key] = old_quality[key]
                else:
                    quality.pop(key, None)
                removed.add(source)
            self.sweep |= removed != set(self.previous.get('deleted', []))
        # Optional alongside the unchanged rows: older versions can still read retained charges.
        data = dict(version=1, zone=self.zone, day=list(self.day), rows=rows, quality=quality,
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
    except (ValueError, OSError, RecursionError):
        stale = True
    if stale:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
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
                    if zone is not None:
                        bounds(time.time(), zone)
                except (ValueError, KeyError, TypeError, OSError, OverflowError, RecursionError):
                    zone = None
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
