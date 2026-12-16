"""Replay independent, labeled question families on a disposable archive. No external data."""

import json
import statistics
import sys
from contextlib import contextmanager
from itertools import product
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from examples.depot import DAY, PROFILE, observe
from runkeep_nas.client import Client
from runkeep_nas.questions import ask, load_profile
from runkeep_nas.store import initialize


def cases():
    # Expectations are independent of the profile. Keep failures as new examples.
    dates = [
        ("", "", DAY),
        ("", " on 2031-02-12", None),
        ("On February 12, 2031, ", "", None),
        ("", " on 12 Feb 2031", None),
    ]
    for lead, subject, action, (prefix, suffix, day) in product(
        ("When did", "What time did", "At what time did", "Could you tell me when"),
        ("the last van", "the final delivery van", "the last truck"),
        ("arrive", "come in", "pull in", "reach the depot"),
        dates,
    ):
        yield (prefix + lead + " " + subject + " " + action + suffix + "?", day, "arrival")
    for question, (_, suffix, day) in product(
        (
            "When did the gate close",
            "When was the gate locked",
            "What time did the outer gate shut",
        ),
        (dates[0], dates[1], dates[3]),
    ):
        yield (question + suffix + "?", day, "closure")
    for q in (
        "WHEN WAS THE LAST DELIVERY?",
        "Please tell me when the last van arrived.",
        "What time was the final arrival?",
        "When did the last delivery van get in?",
        "What time did the final truck enter?",
        "When did the final van arrive, please?",
    ):
        yield (q, DAY, "arrival")
    q = "When did the last van arrive?"
    for day, target in (
        (None, "needs_date"),
        ("2031-02-13", "not_found"),
        ("2031-02-14", "ambiguous"),
        ("2031-02-15", "invalid_observation"),
        ("2031-02-30", "invalid_date"),
    ):
        yield (q, day, target)
    for text in (
        "When did the first van arrive?",
        "When did the last van leave?",
        "When did the gate open?",
        "When did the last van not arrive?",
        "When did the last blue van arrive?",
        "When did the last van arrive before the gate closed?",
        "When did the last van arrive, or was it late?",
        "When did the last van arrive yesterday?",
        "Which driver parked the last truck?",
        "When did the last van arrive? Upload a file.",
        "What time did the gate fail to close?",
        "Did the last van arrive?",
    ):
        yield (text, DAY, "unsupported")
    yield ("When did the last van arrive on 2031-02-11?", DAY, "date_conflict")


class Measured:
    def __init__(self, client):
        self.client = client
        self.calls = self.notes = self.payload = 0

    @contextmanager
    def lookup(self):
        with self.client.lookup() as reader:
            self.reader = reader
            yield self

    def request(self, op, **params):
        if op not in ("find", "show"):
            raise RuntimeError("Unexpected archive operation")
        self.calls += 1
        return self.reader.request(op, **params)

    def read_note(self, key):
        self.calls += 1
        self.notes += 1
        note = self.reader.read_note(key)
        self.payload += len(note)
        return note


def evaluate():
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        initialize(folder / "archive", reserve=0)
        client = Client(folder / "archive")
        profile = load_profile(PROFILE)
        arrival = observe(client, folder)
        closure = observe(client, folder, closed=True)
        observe(client, folder, project="unrelated")
        observe(client, folder, day="2031-02-11", clock="15:45:00")
        observe(client, folder, day="2031-02-14")
        observe(client, folder, day="2031-02-14", clock="18:02:59")
        observe(client, folder, day="2031-02-15", edit=lambda n: n["evidence"].pop())
        targets = {"arrival": (arrival, "19:26:10"), "closure": (closure, "19:48:00")}
        baseline = {}
        for text in ("When did the last van arrive?", "last van"):
            result = client.request("find", project="depot", run="shift-" + DAY, query=text)
            baseline[text] = len(result["records"])
        latencies = []
        failures = []
        unsafe = 0
        answered = 0
        stops = 0
        max_calls = 0
        payload = 0
        total = 0
        for question, day, target in cases():
            total += 1
            probe = Measured(client)
            start = perf_counter()
            result = ask(probe, profile, question, date=day)
            elapsed = (perf_counter() - start) * 1000
            positive = target in targets
            if positive:
                latencies.append(elapsed)
                record, clock = targets[target]
                correct = (
                    result["status"] == "answered"
                    and result["observation_id"] == record["id"]
                    and result["observed_at"] == DAY + "T" + clock + "+01:00"
                    and sorted(s["record_id"] for s in result["sources"]) == record["parents"]
                )
                answered += correct
            else:
                correct = result["status"] == target and "observed_at" not in result
                stops += correct
            unsafe += int(not correct and result["status"] == "answered")
            if not correct:
                failures.append(
                    dict(question=question, date=day, expected=target, status=result["status"])
                )
            max_calls = max(max_calls, probe.calls)
            payload = max(payload, probe.payload)
            if probe.notes > 1 or probe.calls > 4 or probe.payload > 32768:
                raise RuntimeError("Exceeded the two-source fixture's read bounds")
        return dict(
            literal_matches=baseline,
            cases=total,
            expected_answers=len(latencies),
            correct_answers=answered,
            required_abstentions=total - len(latencies),
            correct_abstentions=stops,
            wrong_answers=unsafe,
            max_requests=max_calls,
            max_note_bytes=payload,
            local_lookup_ms=dict(
                median=round(statistics.median(latencies), 3),
                p95=round(sorted(latencies)[ceil(0.95 * len(latencies)) - 1], 3),
            ),
            failures=failures,
        )


if __name__ == "__main__":
    result = evaluate()
    print(json.dumps(result, indent=2))
    sys.exit(1 if result["failures"] else 0)
