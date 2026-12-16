"""Check the event sweep against an independent clock-by-clock counter simulation."""

import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations_with_replacement, product
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.timeline import Timeline

START = datetime.fromisoformat("2031-02-12T18:00:00+01:00")
CHANGES = {"leave": -1, "inspect": 0, "arrive": 1}
TICKS = (1, 3, 4, 8, 10)


def at(t):
    return START + timedelta(seconds=t)


def simulate(events, initial, end):
    """Try each possible initial value and observe every clock tick including the end."""
    traces = []
    for n in range(initial[0], initial[1] + 1):
        trace = [n]
        for tick in range(1, end + 1):
            n += events.get(tick, 0)
            if not 0 <= n <= 2:
                break
            trace.append(n)
        else:
            traces.append(trace)
    return traces


def verify(actual, expected, case):
    if actual != expected:
        raise AssertionError((case, actual, expected))


def score(line, traces, target, case):
    states = {tuple(target[0] <= n <= target[1] for n in t) for t in traces}
    result = line.condition(target, "periods")
    if len(states) != 1:
        verify(result, {"status": "indeterminate"}, case)
        return "uncertain"
    truth = states.pop()
    starts = [t for t in range(1, len(truth)) if truth[t] and not truth[t - 1]]
    ends = [t for t in range(1, len(truth)) if truth[t - 1] and not truth[t]]
    left = ([0] if truth[0] else []) + starts
    right = ends + ([len(truth) - 1] if truth[-1] else [])
    spans = [
        (at(a).isoformat(), at(b).isoformat(), b - a) for a, b in zip(left, right, strict=True)
    ]
    actual = [(p["start"], p["end"], p["seconds"]) for p in result["periods"]]
    verify(actual, spans, case)
    verify(result["status"], "answered" if spans else "not_observed", case)
    verify(result["total_seconds"], sum(truth[:-1]), case)
    verify(result["active_at_start"], truth[0], case)
    verify(result["active_at_end"], truth[-1], case)
    through = line.condition(target, "through-end")
    verify(through["periods"], result["periods"][-1:] if truth[-1] else [], case)
    for op, selected in (("first", starts[:1]), ("last", starts[-1:]), ("all", starts)):
        answer = line.condition(target, op)
        verify(answer["count"], len(starts), case)
        verify(
            answer["occurrences"],
            [dict(at=at(i).isoformat(), event_id=f"tick-{i}") for i in selected],
            case,
        )
    return "determinate"


def evaluate():
    counts = Counter()
    ranges = tuple(combinations_with_replacement(range(3), 2))
    for length in range(len(TICKS) + 1):
        for seq in product(CHANGES, repeat=length):
            events = [
                dict(at=at(t).isoformat(), id=f"tick-{t}", kind=k, delta=CHANGES[k])
                for t, k in zip(TICKS[:length], seq, strict=True)
            ]
            deltas = dict(zip(TICKS[:length], (CHANGES[k] for k in seq), strict=True))
            for initial in ranges:
                case = (seq, initial)
                counts["traces"] += 1
                traces = simulate(deltas, initial, TICKS[-1])
                try:
                    line = Timeline.build((START, at(TICKS[-1]), initial), events, 2, CHANGES)
                except ValueError:
                    verify(traces, [], case)
                    counts["impossible"] += 1
                    continue
                if not traces:
                    raise AssertionError(("Impossible sequence accepted", case))
                verify(line.feasible, (traces[0][0], traces[-1][0]), case)
                for target in ranges:
                    counts[score(line, traces, target, (case, target))] += 1
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
