"""Keep an incorrect tick conversion, the correction and the evidence for each."""

import json
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.store import initialize
from runkeep_nas.trace import trace


def run(root):
    """Generate fictional evidence in an empty temporary folder. Return immutable record IDs."""
    identity = initialize(root / "vault", reserve=0)["vault_id"]
    client = Client(root / "vault", expect=identity)

    def save(name, data, role, parents=(), note=""):
        path = root / name
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, sort_keys=True)
        row = client.put(
            path,
            project="bench",
            run="trial-9",
            agent=role,
            parents=parents,
            note=note,
            retention="keep",
        )["record"]
        return row["id"]

    reading = save("counter.json", {"mode": "slow", "ticks": 125}, "counter")
    raw = json.loads(client.read_note(reading))
    source = client.verify(reading)["sha256"]

    def interpret(version, step, limitation, *, prior=None, calibration=None):
        finding = dict(
            extractor=f"ticks/{version}",
            source_sha256=source,
            duration_ms=raw["ticks"] * step,
            resolution_ms=step,
            limitation=limitation,
            supersedes=prior,
        )
        return save(
            f"estimate-{version}.json",
            finding,
            "timer-review",
            [key for key in (reading, prior, calibration) if key],
            note=f"Duration estimate using ticks/{version}",
        )

    first = interpret(1, 1, "Assumed a one millisecond tick without checking the mode.")
    table = save("calibration.json", {"tick_ms": {"slow": 10}}, "instrument")
    step = json.loads(client.read_note(table))["tick_ms"][raw["mode"]]
    corrected = interpret(
        2,
        step,
        "Mode-specific tick size. The instrument's clock accuracy is unknown.",
        prior=first,
        calibration=table,
    )
    return dict(
        vault=identity, first=first, corrected=corrected, reading=reading, calibration=table
    )


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ids = run(root)
        client = Client(root / "vault", expect=ids["vault"])
        graph = trace(client, ids["corrected"])
        if graph["status"] != "complete" or set(graph["sources"]) != {
            ids["reading"],
            ids["calibration"],
        }:
            raise RuntimeError("Incomplete evidence for the correction")
        for name in ("first", "corrected"):
            doc = json.loads(client.read_note(ids[name]))
            print(json.dumps(dict(record=ids[name], **doc), indent=2))


if __name__ == "__main__":
    main()
