"""Two events in one fictional shift. Build a temporary archive for question examples."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.questions import ask, load_profile
from runkeep_nas.store import initialize

PROFILE = Path(__file__).with_suffix(".toml")
DAY = "2031-02-12"


def observe(client, folder, day=DAY, *, closed=False, clock=None, edit=None, project="depot"):
    """The event note binds each source role to its exact archived record and bytes."""
    run = "shift-" + day
    tag = "gate-closure" if closed else "last-arrival"
    at = clock or ("19:48:00" if closed else "19:26:10")
    evidence = []
    for role in ["gate"] if closed else ["gate", "dock"]:
        path = folder / f"{role}.txt"
        path.write_bytes(f"Simulated {role} log for {day}\n".encode())
        record = client.put(path, project=project, run=run, agent="logger", tags=[role])["record"]
        evidence.append(
            dict(
                role=role,
                record_id=record["id"],
                filename=record["name"],
                sha256=record["sha256"],
                bytes=record["size"],
            )
        )
    parents = [e["record_id"] for e in evidence]
    note = dict(
        schema="depot/observation/1",
        project=project,
        run=run,
        event_type=tag,
        observed_at=f"{day}T{at}+01:00",
        uncertainty="The driver was not identified.",
        evidence=evidence,
    )
    if edit:
        edit(note)
    path = folder / f"{tag}.json"
    path.write_text(json.dumps(note, sort_keys=True), encoding="utf-8")
    description = (
        "The gate closed after the last van arrived." if closed else "The last van arrived."
    )
    return client.put(
        path,
        project=project,
        run=run,
        agent="reviewer",
        tags=[tag],
        note=description,
        parents=parents,
        retention="keep",
    )["record"]


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        vault = base / "depot"
        initialize(vault, reserve=0)
        archive = Client(vault)
        observe(archive, base)
        observe(archive, base, closed=True)
        scope = {"project": "depot", "run": "shift-" + DAY}
        q = "When did the last van arrive?"
        for text in [q, "last van"]:
            print(
                json.dumps(
                    {
                        "query": text,
                        "matches": len(archive.request("find", query=text, **scope)["records"]),
                    }
                )
            )
        print(json.dumps(ask(archive, load_profile(PROFILE), q, date=DAY), indent=2))
