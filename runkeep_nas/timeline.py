"""Reason over a continuously reviewed, bounded counter on one local clock."""

import re
from dataclasses import dataclass
from datetime import datetime

from .records import string

STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}")


class IncompleteCoverage(ValueError):
    """No continuity claim can cross a gap in the review."""


def check(condition):
    if not condition:
        raise ValueError("Invalid timeline")


def bounds(pair, capacity):
    check(isinstance(pair, list) and len(pair) == 2 and all(type(n) is int for n in pair))
    low, high = pair
    check(0 <= low <= high <= capacity)
    return low, high


def stamp(text, day, clock=None):
    check(isinstance(text, str) and STAMP.fullmatch(text) and not text.endswith("-00:00"))
    at = datetime.fromisoformat(text)
    check(at.date().isoformat() == day and (clock is None or at.utcoffset() == clock))
    return at


def review_window(note, day, capacity):
    check(type(note["capacity"]) is int and note["capacity"] == capacity)
    initial = bounds(note["initial"], capacity)
    start = stamp(note["start"], day)
    clock = start.utcoffset()
    end = stamp(note["end"], day, clock)
    check(start < end)
    parts = note["coverage"]
    check(isinstance(parts, list) and len(parts) <= 256)
    spans = []
    for part in parts:
        check(isinstance(part, list) and len(part) == 2)
        left, right = (stamp(t, day, clock) for t in part)
        check(start <= left < right <= end)
        spans.append((left, right))
    cursor = start
    for left, right in sorted(spans):
        if left > cursor:
            raise IncompleteCoverage()
        cursor = max(cursor, right)
    if cursor < end:
        raise IncompleteCoverage()
    return start, end, initial


@dataclass(frozen=True)
class Change:
    at: datetime
    key: str
    kind: str
    net: int


@dataclass(frozen=True)
class Timeline:
    start: datetime
    end: datetime
    initial: tuple[int, int]
    feasible: tuple[int, int]
    changes: tuple[Change, ...]

    @classmethod
    def build(cls, window, events, capacity, deltas):
        start, end, initial = window
        check(isinstance(events, list) and len(events) <= 512)
        seen = set()
        previous = start
        net = 0
        low, high = initial
        changes = []
        for item in events:
            check(isinstance(item, dict) and set(item) == {"id", "at", "kind", "delta"})
            key = string(item["id"], 96)
            check(KEY.fullmatch(key) and key not in seen)
            seen.add(key)
            kind, delta = item["kind"], item["delta"]
            check(type(delta) is int and kind in deltas and deltas[kind] == delta)
            at = stamp(item["at"], start.date().isoformat(), start.utcoffset())
            # The opening count is already in effect. Reject ties instead of inventing order.
            check(previous < at <= end)
            previous = at
            net += delta
            # Every prefix must fit. A later change can rule out an earlier possible count.
            low = max(low, -net)
            high = min(high, capacity - net)
            check(low <= high)
            changes.append(Change(at, key, kind, net))
        return cls(start, end, initial, (low, high), tuple(changes))

    def summarize(self):
        net = self.changes[-1].net if self.changes else 0
        return dict(
            start=self.start.isoformat(),
            end=self.end.isoformat(),
            precision="second",
            initial=list(self.initial),
            feasible_initial=list(self.feasible),
            final=[n + net for n in self.feasible],
            events=len(self.changes),
        )

    def event_times(self, kind, select):
        hits = [event for event in self.changes if event.kind == kind]
        return occurrences(hits, select)

    def condition(self, target, select):
        """Test all feasible starting counts. Never treat an unknown state as false."""
        lower, upper = target
        low, high = self.feasible

        def state(net):
            if lower <= low + net and high + net <= upper:
                return True
            if high + net < lower or low + net > upper:
                return False
            return None

        active = initial = state(0)
        if active is None:
            return {"status": "indeterminate"}
        opened = None
        starts = []
        spans = []
        for event in self.changes:
            after = state(event.net)
            if after is None:
                return {"status": "indeterminate"}
            if after and not active:
                opened = event
                starts.append(event)
            elif active and not after:
                spans.append(self.period(opened, event))
                opened = None
            active = after
        if active:
            spans.append(self.period(opened, None))
        if select in ("periods", "through-end"):
            if select == "through-end":
                spans = spans[-1:] if active else []
            result = dict(
                status="answered" if spans else "not_observed",
                periods=spans,
                total_seconds=sum(span["seconds"] for span in spans),
            )
        else:
            result = occurrences(starts, select)
        return dict(result, active_at_start=initial, active_at_end=active)

    def period(self, opened, closed):
        start = opened.at if opened else self.start
        end = closed.at if closed else self.end
        return dict(
            start=start.isoformat(),
            end=end.isoformat(),
            seconds=int((end - start).total_seconds()),
            start_event_id=opened.key if opened else None,
            end_event_id=closed.key if closed else None,
            start_boundary="transition" if opened else "review_start",
            end_boundary="transition" if closed else "review_end",
        )


def occurrences(hits, select):
    check(select in ("first", "last", "all"))
    chosen = hits[:1] if select == "first" else hits[-1:] if select == "last" else hits
    return dict(
        status="answered" if chosen else "not_observed",
        count=len(hits),
        occurrences=[dict(at=event.at.isoformat(), event_id=event.key) for event in chosen],
    )
