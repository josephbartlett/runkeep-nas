"""Replay a reviewed counter log from a fictional two-bay depot."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.store import initialize
from runkeep_nas.time_queries import ask_timeline, load_profile

PROFILE = Path(__file__).with_suffix(".toml")
DAY = "2031-02-12"


def ledger(day=DAY):
    events = [
        ("18:02:00", "arrival", 1),
        ("18:03:00", "arrival", 1),
        ("18:03:15", "inspection", 0),
        ("18:04:30", "departure", -1),
        ("18:05:10", "arrival", 1),
    ]
    return {
        "schema": "runkeep/changes/1",
        "project": "depot",
        "run": "shift-" + day,
        "events": [
            dict(id=f"row-{i}", at=f"{day}T{clock}+01:00", kind=kind, delta=delta)
            for i, (clock, kind, delta) in enumerate(events, 1)
        ],
    }


def review(source, day=DAY):
    start, end = (f"{day}T{t}+01:00" for t in ("18:00:00", "18:07:00"))
    return {
        "schema": "runkeep/timeline/1",
        "project": "depot",
        "run": "shift-" + day,
        "source": {
            "record_id": source["id"],
            "sha256": source["sha256"],
            "bytes": source["size"],
            "filename": source["name"],
        },
        "capacity": 2,
        "initial": [0, 2],
        "start": start,
        "end": end,
        "coverage": [[start, end]],
        "uncertainty": "Whole-second clock. The depot was not observed after the shift.",
    }


def archive(client, folder, day=DAY, *, edit_log=None, edit_review=None):
    """Archive a closed event log first. Cite its receipt in the review."""
    scope = dict(project="depot", run="shift-" + day)
    log = ledger(day)
    if edit_log:
        edit_log(log)
    path = folder / "changes.json"
    path.write_text(json.dumps(log, sort_keys=True), encoding="utf-8")
    source = client.put(path, **scope, agent="recorder", tags=["counter-log"])["record"]
    note = review(source, day)
    if edit_review:
        edit_review(note)
    path = folder / "review.json"
    path.write_text(json.dumps(note, sort_keys=True), encoding="utf-8")
    return client.put(
        path,
        **scope,
        agent="reviewer",
        tags=["shift-review"],
        parents=[source["id"]],
        retention="keep",
    )["record"]


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        initialize(folder / "archive", reserve=0)
        client = Client(folder / "archive")
        archive(client, folder)
        vocabulary = load_profile(PROFILE)
        for query in ("first full", "last full", "all arrival", "How long was the depot full?"):
            print(json.dumps(ask_timeline(client, vocabulary, query, date=DAY), indent=2))
