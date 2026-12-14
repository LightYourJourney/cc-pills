"""Replay completed, anonymous quota windows. Read JSON Lines from stdin only."""
import importlib.util
import json
import math
from pathlib import Path
import sys

spec = importlib.util.spec_from_file_location(
    'tokens', Path(__file__).resolve().parents[1] / 'src' / 'statusline-tokens.py')
tokens = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tokens)


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def evaluate(windows):
    errors = []
    hits = misses = false = correct = skipped = 0
    for window in windows:
        kind, reset = window['kind'], window['reset']
        if kind not in (*tokens.WINDOW, *tokens.SP_WINDOW) or not number(reset):
            raise ValueError('invalid window')
        # Missing outcome means censored. Only explicit null means confirmed unused at reset.
        if 'exhausted_at' not in window:
            skipped += 1
            continue
        actual = window['exhausted_at']
        if actual is not None and not (number(actual) and 0 < actual <= reset):
            raise ValueError('invalid exhaustion time')
        state = {'trk': {}}
        key = kind if kind in tokens.WINDOW else 'sp'
        last = 0
        for now, pct in window['observations']:
            if not (number(now) and last < now < reset and number(pct) and 0 <= pct <= 100):
                raise ValueError('invalid observation')
            last = now
            if actual is not None and now >= actual:
                break
            if pct >= 100:
                raise ValueError('observation contradicts outcome')
            if kind in ('q5', 'daily'):
                tokens.track(state, key, pct, now, epoch=reset)
            fields = {}
            tokens.forecast(state, kind, pct, reset, now, [50, 80], fields)
            predicted = fields.get(key + 'eta')
            if actual is None:
                false += int(predicted is not None)
                correct += int(predicted is None)
            elif predicted is None:
                misses += 1
            else:
                hits += 1
                errors.append(int(predicted) - actual)

    def ratio(n, d):
        return n / d if d else None

    return dict(samples=hits + misses + false + correct, skipped_windows=skipped,
                matched=hits, mae_seconds=ratio(sum(map(abs, errors)), hits),
                early_rate=ratio(sum(e < 0 for e in errors), hits),
                late_rate=ratio(sum(e > 0 for e in errors), hits),
                false_positive_rate=ratio(false, false + correct),
                miss_rate=ratio(misses, hits + misses))


if __name__ == '__main__':
    try:
        print(json.dumps(evaluate(json.loads(line) for line in sys.stdin if line.strip()), indent=2))
    except (TypeError, KeyError, ValueError, OverflowError):
        sys.exit('Invalid forecast history. See docs/ACCOUNTING.md.')
