"""Compare verified observations on a local clock or by elapsed time since review start."""

import re
from datetime import datetime

from .questions import iso_day
from .time_queries import resolve

MAX_RUNS = 12
SUFFIX = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,149}")


def _targets(profile, runs):
    """A date alone uses the profile's dated run. An explicit suffix allows repeated builds."""
    if not isinstance(runs, (list, tuple)) or not 2 <= len(runs) <= MAX_RUNS:
        return None
    targets = {}
    for selector in runs:
        if not isinstance(selector, str):
            return None
        day, sep, suffix = selector.partition("@")
        try:
            iso_day(day)
        except ValueError:
            return None
        if sep and not SUFFIX.fullmatch(suffix):
            return None
        run = profile.run_prefix + (suffix if sep else day)
        if len(run) > 160 or run in targets:
            return None
        targets[run] = (day, selector)
    return targets


def _second(stamp):
    at = datetime.fromisoformat(stamp)
    return at.hour * 3600 + at.minute * 60 + at.second


def _measure(row, origin, left, right):
    """Use the state in effect at left. Count changes strictly after left through right."""

    def at(stamp):
        return _second(stamp) - origin

    if row["kind"] == "event":
        ticks = [at(x["at"]) for x in row["occurrences"]]
        return _occurrences([t for t in ticks if left < t <= right])

    hits, lengths, breaks = [], [], []
    active_start = active_end = False
    terminal_start = terminal_length = previous_exit = None
    for period in row["periods"]:
        start, end = at(period["start"]), at(period["end"])
        if start > right:
            break
        if period["start_event_id"] is not None and left < start:
            hits.append(start)
            if previous_exit is not None and left < previous_exit:
                breaks.append(start - previous_exit)
        exited = period["end_event_id"] is not None
        previous_exit = end if exited else None
        if end <= left:
            continue
        length = min(end, right) - max(start, left)
        lengths.append(length)
        if start <= left:
            active_start = True
        if end > right or (end == right and not exited):
            active_end = True
            terminal_length = length
            # An active left edge supplies no witnessed onset in the selected window.
            terminal_start = start if left < start and period["start_event_id"] else None

    return dict(
        **_occurrences(hits),
        total_seconds=sum(lengths),
        longest_seconds=max(lengths, default=0),
        interruptions=len(breaks),
        interrupted_seconds=sum(breaks),
        through_end_start=terminal_start,
        through_end_seconds=terminal_length,
        active_at_start=active_start,
        active_at_end=active_end,
    )


def _occurrences(ticks):
    return dict(
        count=len(ticks), first=ticks[0] if ticks else None, last=ticks[-1] if ticks else None
    )


def _series(values, selectors, *, shared):
    """Withhold rankings and range flags if a requested value is absent."""
    base = values[0]
    series = dict(
        values=values,
        delta_from_first=[None if v is None or base is None else v - base for v in values],
    )
    if not shared:
        return series
    low, high, change = [], [], None
    if None not in values:
        lo, hi = min(values), max(values)
        low = [key for key, v in zip(selectors, values, strict=True) if v == lo]
        high = [key for key, v in zip(selectors, values, strict=True) if v == hi]
        if len(values) >= 3:
            prior, current = values[:-1], values[-1]
            change = (
                "below" if current < min(prior) else "above" if current > max(prior) else "within"
            )
    return dict(series, minimum=low, maximum=high, last_vs_prior=change)


def _report(measures, selectors, *, shared):
    metrics = {}
    report = {"metrics": metrics}
    for key in measures[0]:
        values = [m[key] for m in measures]
        if key in ("active_at_start", "active_at_end"):
            report[key] = values
        else:
            metrics[key] = _series(values, selectors, shared=shared)
    return report


def _align(rows, basis):
    windows = [r["window"] for r in rows]
    offsets = {datetime.fromisoformat(w["start"]).utcoffset() for w in windows}
    if basis == "clock" and len(offsets) != 1:
        return {"status": "incompatible_clock"}
    bounds = []
    for w in windows:
        start, end = _second(w["start"]), _second(w["end"])
        origin = start if basis == "elapsed" else 0
        bounds.append((origin, start - origin, end - origin))
    left = max(b[1] for b in bounds)
    right = min(b[2] for b in bounds)
    if left >= right:
        return {"status": "no_overlap"}
    selectors = [row["selector"] for row in rows]
    entire = [_measure(r, *b) for r, b in zip(rows, bounds, strict=True)]
    aligned = [_measure(r, b[0], left, right) for r, b in zip(rows, bounds, strict=True)]
    return dict(
        status="compared",
        reference=selectors[0],
        windows_differ=len({(a, b) for _, a, b in bounds}) > 1,
        observed=dict(
            window_seconds=[b - a for _, a, b in bounds],
            **_report(entire, selectors, shared=False),
        ),
        shared=dict(
            start_second=left,
            end_second=right,
            seconds=right - left,
            **_report(aligned, selectors, shared=True),
        ),
    )


def compare_runs(client, profile, subject, runs, *, basis):
    """Compare one configured subject across ordered runs, in one local read transaction.

    Selectors are YYYY-MM-DD or YYYY-MM-DD@suffix. The first run is the reference.
    Clock coordinates are seconds since local midnight. Elapsed coordinates start
    at each review's opening. Only the common portion is ranked.
    """
    if basis not in ("clock", "elapsed"):
        return {"status": "invalid_basis"}
    if not isinstance(subject, str) or subject not in (*profile.events, *profile.conditions):
        return {"status": "unsupported_subject"}
    targets = _targets(profile, runs)
    if not targets:
        return {"status": "invalid_runs"}
    kind = "event" if subject in profile.events else "condition"
    query = dict(project=profile.project, subject=subject, kind=kind)
    rows = []
    with client.lookup() as reader:
        for run, (day, selector) in targets.items():
            scope = dict(query, run=run, date=day, select="all" if kind == "event" else "periods")
            rows.append(dict(resolve(reader, profile, scope), selector=selector))
    result = dict(query, basis=basis, runs=rows, capacity=profile.capacity)
    if kind == "condition":
        result["range"] = list(profile.conditions[subject])
    if any(r["status"] not in ("answered", "not_observed") for r in rows):
        return dict(result, status="incomplete")
    return dict(result, **_align(rows, basis))
