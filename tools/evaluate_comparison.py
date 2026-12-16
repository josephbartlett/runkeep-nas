"""Check shared-window metrics against every state of two short independent clocks."""

import json
import sys
from datetime import datetime, timedelta
from itertools import groupby, product
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.comparison import _align
from runkeep_nas.timeline import Timeline

START = datetime.fromisoformat("2031-05-06T00:00:00+01:00")


def reviewed(bits, offset, day):
    """Produce ordinary timeline answers from a recorded probe state at each tick."""
    start = START + timedelta(days=day, seconds=offset)
    end = start + timedelta(seconds=len(bits) - 1)
    events = [
        dict(
            id=f"change-{i}",
            at=(start + timedelta(seconds=i)).isoformat(),
            kind="up" if bits[i] else "down",
            delta=bits[i] - bits[i - 1],
        )
        for i in range(1, len(bits))
        if bits[i] != bits[i - 1]
    ]
    line = Timeline.build((start, end, (bits[0], bits[0])), events, 1, {"up": 1, "down": -1})
    return dict(
        line.condition((1, 1), "periods"),
        window=line.summarize(),
        selector=str(start.date()),
        kind="condition",
    )


def oracle(bits, left):
    """Count seconds and contiguous blocks directly. The final tick has no duration."""
    hits = [left + i for i in range(1, len(bits)) if bits[i] and not bits[i - 1]]
    blocks = [(state, len(list(group))) for state, group in groupby(bits)]
    interruptions = [length for active, length in blocks[1:-1] if not active]
    lengths = [len(list(group)) for state, group in groupby(bits[:-1]) if state]
    return dict(
        count=len(hits),
        first=hits[0] if hits else None,
        last=hits[-1] if hits else None,
        interruptions=len(interruptions),
        interrupted_seconds=sum(interruptions),
        longest_seconds=max(lengths, default=0),
        total_seconds=sum(bits[:-1]),
        through_end_start=hits[-1] if hits and bits[-1] else None,
        through_end_seconds=blocks[-1][1] - 1 if bits[-1] else None,
        active_at_start=bool(bits[0]),
        active_at_end=bool(bits[-1]),
    )


def check(got, expected, case):
    if got != expected:
        raise AssertionError((case, got, expected))


def verify(left, right, a, b, basis, origins):
    report = _align([left, right], basis)
    case = (a, b, basis, origins)
    starts = origins if basis == "clock" else (0, 0)
    lo = max(starts)
    hi = min(starts[0] + len(a) - 1, starts[1] + len(b) - 1)
    if hi <= lo:
        check(report, {"status": "no_overlap"}, case)
        return
    check(report["status"], "compared", case)
    shared = report["shared"]
    check(
        (shared["start_second"], shared["end_second"], shared["seconds"]), (lo, hi, hi - lo), case
    )
    for name in ("observed", "shared"):
        section = report[name]
        expected = [
            oracle(bits[lo - start : hi - start + 1], lo)
            if name == "shared"
            else oracle(bits, start)
            for bits, start in zip([a, b], starts, strict=True)
        ]
        for field in expected[0]:
            values = [m[field] for m in expected]
            if field.startswith("active_at_"):
                check(section[field], values, (case, field))
                continue
            metric = section["metrics"][field]
            check(metric["values"], values, (case, name, field))
            diff = None if None in values else values[1] - values[0]
            check(metric["delta_from_first"][1], diff, case)
            if name == "shared":
                for key, fn in (("minimum", min), ("maximum", max)):
                    labels = [left["selector"], right["selector"]]
                    selected = (
                        []
                        if None in values
                        else [
                            label
                            for label, v in zip(labels, values, strict=True)
                            if v == fn(values)
                        ]
                    )
                    check(metric[key], selected, case)


def main():
    count = 0
    # Six observations span five seconds. The second run is a second shorter.
    for origins in ((0, 0), (0, 2), (2, 0), (0, 5)):
        runs = [
            [(bits, reviewed(bits, offset, day)) for bits in product((0, 1), repeat=6 - day)]
            for day, offset in enumerate(origins)
        ]
        for (a, left), (b, right) in product(*runs):
            for basis in ("clock", "elapsed"):
                verify(left, right, a, b, basis, origins)
                count += 1
    print(json.dumps({"verified_comparisons": count}))


if __name__ == "__main__":
    main()
