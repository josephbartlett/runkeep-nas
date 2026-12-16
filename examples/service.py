"""Compare three synthetic software runs. The first two started on the same day."""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.store import initialize
from runkeep_nas.time_queries import load_profile

PROFILE = Path(__file__).with_suffix(".toml")
# A clock label and a duration in seconds precede the probe's state changes.
TESTS = {
    "2031-05-06@a": (
        "09:00:00",
        600,
        [
            (60, "started"),
            (90, "retry"),
            (140, "stopped"),
            (240, "started"),
            (320, "stopped"),
            (400, "started"),
        ],
    ),
    "2031-05-06@b": ("13:30:00", 540, [(120, "started"), (270, "stopped"), (300, "started")]),
    "2031-05-07@c": ("06:10:00", 600, [(105, "started")]),
}


def record(client, folder, selector, *, edit=None):
    day, name = selector.split("@")
    clock, length, probes = TESTS[selector]
    base = datetime.fromisoformat(f"{day}T{clock}+01:00")
    scope = dict(project="service-test", run="build-" + name)
    changes = {"started": 1, "stopped": -1, "retry": 0}

    def at(seconds):
        return (base + timedelta(seconds=seconds)).isoformat()

    rows = [
        dict(id=f"probe-{i}", at=at(t), kind=k, delta=changes[k])
        for i, (t, k) in enumerate(probes, 1)
    ]
    log = dict(schema="runkeep/changes/1", **scope, events=rows)
    path = folder / "probe.json"
    path.write_text(json.dumps(log), encoding="utf-8")
    source = client.put(path, **scope, agent="monitor", tags=["probe-log"])["record"]
    review = dict(
        schema="runkeep/timeline/1",
        **scope,
        source=dict(
            record_id=source["id"],
            filename=source["name"],
            sha256=source["sha256"],
            bytes=source["size"],
        ),
        capacity=1,
        initial=[0, 0],
        start=at(0),
        end=at(length),
        coverage=[[at(0), at(length)]],
        uncertainty="The test covers the probe endpoint only.",
    )
    if edit:
        edit(review)
    path = folder / "review.json"
    path.write_text(json.dumps(review), encoding="utf-8")
    return client.put(
        path,
        **scope,
        agent="verifier",
        tags=["availability-review"],
        parents=[source["id"]],
        retention="keep",
    )["record"]


if __name__ == "__main__":
    from runkeep_nas.comparison import compare_runs

    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        initialize(folder / "vault", reserve=0)
        client = Client(folder / "vault")
        for selector in TESTS:
            record(client, folder, selector)
        result = compare_runs(client, load_profile(PROFILE), "ready", list(TESTS), basis="elapsed")
        print(json.dumps(result, indent=2))
