"""Run the same unmodified reader on a producer and a second, empty workstation."""

import csv
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.access import EvidenceIndex
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize


def measure(path):
    """An ordinary reader that expects its metadata beside the data file."""
    unit = json.loads(path.with_name("units.json").read_bytes())["temperature"]
    with path.open(encoding="utf-8", newline="") as stream:
        peak = max(int(row["temperature"]) for row in csv.DictReader(stream))
    return {"peak": peak, "unit": unit}


def main():
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        producer, reader, scratch = work / "producer", work / "reader", work / "scratch"
        reader.mkdir()
        scratch.mkdir()
        (producer / "sensors").mkdir(parents=True)
        primary, sidecar = "sensors/readings.csv", "sensors/units.json"
        payload = {
            primary: b"minute,temperature\n0,18\n1,21\n2,19\n",
            sidecar: b'{"temperature":"C"}',
            "diagnostics.bin": bytes(32768),
        }
        for name, data in payload.items():
            (producer / name).write_bytes(data)

        vault = work / "vault"
        vault_id = initialize(vault, reserve=0)["vault_id"]
        writer = Client(vault, expect=vault_id)
        plan, receipt = work / "plan.json", work / "receipt.json"
        review = plan_run(
            writer,
            producer,
            plan,
            project="climate",
            run="trial-7",
            agent="collector",
            keep=list(payload),
        )
        approved = {name: hashlib.sha256(data).hexdigest() for name, data in payload.items()}
        if {row["path"]: row["sha256"] for row in review["items"]} != approved:
            raise RuntimeError("The selection differs from the synthetic inputs")
        saved = archive_run(writer, producer, plan, receipt, review["plan_sha256"])

        # In a real application, load this pin from the trusted producer handoff.
        index = EvidenceIndex([(receipt, saved["receipt_sha256"])])
        ref = index.one(project="climate", run="trial-7", path=primary)
        results = []
        for source in (producer, reader):
            with ref.open(
                source=source,
                companions=[sidecar],
                scratch=scratch,
                connect=lambda: Client(vault, expect=vault_id),
                max_bytes=1024,
            ) as view:
                result = measure(view.path)
                if result != {"peak": 21, "unit": "C"}:
                    raise RuntimeError("Consumer output changed")
                if view.temporary and (view.root / "diagnostics.bin").exists():
                    raise RuntimeError("Unexpected extra evidence")
                results.append(dict(access=view.access, **result))
        if [r["access"] for r in results] != ["local", "recovered"] or any(scratch.iterdir()):
            raise RuntimeError("Access or cleanup failed")
        print(json.dumps({"reads": results, "temporary_files_left": 0}, indent=2))


if __name__ == "__main__":
    main()
