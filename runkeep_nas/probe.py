"""A repeatable transfer test using only fixed, fictional data."""

import hashlib
import tempfile
from pathlib import Path

PROJECT = "runkeep-check"
RUN = "first-transfer-v1"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify_transfer(client):
    """Keep three linked records backed by two objects, including on retries."""
    common = {"project": PROJECT, "run": RUN, "tags": ["transfer-check"]}
    before = client.request("stats")
    require(before["vault_id"] == client.identity, "Unexpected archive identity")
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = root / "sample.bin"
        source.write_bytes(bytes(range(256)) * 1024)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        summary = root / "verification.txt"
        summary.write_bytes(f"Quartzbridge synthetic transfer\nPayload SHA-256 {digest}\n".encode())

        first = client.put(source, agent="collector", **common)
        retry = client.put(source, agent="collector", **common)
        second = client.put(source, agent="verifier", **common)
        a, b = first["record"]["id"], second["record"]["id"]
        require(retry["replayed"] and retry["record"]["id"] == a, "Retry created another record")
        require(a != b and second["deduplicated"], "Identical content was not reused")
        report = client.put(
            summary, agent="reporter", retention="keep", index_text=True, parents=[a, b], **common
        )
        key = report["record"]["id"]
        found = client.request("find", project=PROJECT, run=RUN, query="quartzbridge")["records"]
        require(any(row["id"] == key for row in found), "Could not find the saved report")
        require(
            set(client.request("show", id=key)["record"]["parents"]) == {a, b},
            "Incorrect report ancestry",
        )
        for record_id, original in ((a, source), (b, source), (key, summary)):
            target = root / record_id
            receipt = client.restore(record_id, target)
            require(
                receipt["verified"] and target.read_bytes() == original.read_bytes(),
                "Restored bytes differ from the submitted sample",
            )
        after = client.request("stats")
        require(after["vault_id"] == client.identity, "Archive changed during transfer")
        return {
            "ok": True,
            "project": PROJECT,
            "run": RUN,
            "report_id": key,
            "source_ids": [a, b],
            "payload_sha256": digest,
            "verified_restores": 3,
            "retry_replayed": True,
            "shared_payload": True,
            "records_added": sum(not r["replayed"] for r in (first, second, report)),
            "objects_added": sum(not r["deduplicated"] for r in (first, second, report)),
            "archive_records": after["records"],
            "archive_objects": after["objects"],
        }
