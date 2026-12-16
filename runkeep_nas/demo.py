"""A fictional checkout incident, using the public archive and recovery APIs."""

import hashlib
import json

from .backup import backup, recover
from .client import Client
from .receipts import new_output, require, write_new
from .records import MIB
from .report import report
from .runs import archive_run, plan_run, restore_run, review_offload
from .store import initialize

LIMIT_MS = 2000
EXAMPLES = (("build-184", 3420), ("build-185", 480))


def _finish(folder, milliseconds):
    folder.mkdir(mode=0o700)
    late = milliseconds > LIMIT_MS
    outcome = "Failed" if late else "Passed"
    message = "Client deadline exceeded" if late else "Order accepted"
    timing = dict(step="payment", duration_ms=milliseconds, limit_ms=LIMIT_MS, outcome=outcome)
    finding = (
        f"The payment step took {milliseconds:,} ms. "
        + ("It exceeded" if late else "It stayed within")
        + f" the {LIMIT_MS:,} ms limit."
    )
    # Generate real repeated bytes. Neither record is a reference to a simulated payload.
    files = {
        "checkout.log": f"START   cart loaded\nPAYMENT {milliseconds} ms\n{outcome.upper():7} {message}\n".encode(),
        "timings.json": (json.dumps(timing, indent=2) + "\n").encode(),
        "cart-fixture.bin": hashlib.shake_256(b"fictional checkout fixture").digest(256 * 1024),
        "finding.md": (f"# {outcome} checkout\n\n{finding}\n").encode(),
    }
    for name, content in files.items():
        with (folder / name).open("xb") as out:
            out.write(content)
    return finding


def demo(destination):
    """Keep everything beneath a new directory. Never use a configured archive or model."""
    root = new_output(destination)
    root.mkdir(mode=0o700)
    for name in ("finished", "receipts", "restored"):
        (root / name).mkdir(mode=0o700)
    target = initialize(root / "vault", reserve=0)
    client = Client(root / "vault", expect=target["vault_id"])
    runs = []
    for run, ms in EXAMPLES:
        folder = root / "finished" / run
        note = _finish(folder, ms)
        plan = root / "receipts" / f"{run}.plan.json"
        receipt = root / "receipts" / f"{run}.json"
        preview = plan_run(
            client,
            folder,
            plan,
            project="Corner Shop",
            run=run,
            revision="checkout-r12",
            agent="browser-tests",
            note=note,
            keep=["checkout.log", "timings.json"],
            offload=["cart-fixture.bin"],
            report="finding.md",
            index_text=["checkout.log"],
        )
        saved = archive_run(client, folder, plan, receipt, preview["plan_sha256"])
        runs.append((run, folder, receipt, saved["receipt_sha256"]))

    saved = backup(
        client,
        root / "backup",
        reserve=0,
        receipts=[(path, sha) for _, _, path, sha in runs],
    )
    pin = saved["manifest_sha256"]
    handoff = root / "recovered-receipts"
    recovered = recover(root / "backup", root / "recovered", pin, receipts_to=handoff)
    require(
        saved["records_without_receipts"] == 0 and recovered["receipts_written"] == len(runs),
        "Incomplete handoff for the example",
    )
    rebuilt = Client(root / "recovered", expect=recovered["vault_id"])
    example = {"limit": LIMIT_MS, "runs": [], "texts": {}}
    count = 0
    for run, folder, receipt, sha in runs:
        dest = root / "restored" / run
        result = restore_run(
            rebuilt, handoff / f"{sha}.json", dest, sha, recovered_from=client.identity
        )
        count += result["verified_files"]
        review = review_offload(
            client,
            folder,
            receipt,
            sha,
            backup_path=root / "backup",
            backup_sha256=pin,
            recovered=root / "recovered",
        )
        require(
            review["candidate_unique_bytes"] == 256 * 1024 and review["bytes_removed"] == 0,
            "Unexpected offload estimate",
        )
        rows = {
            r["name"]: r for r in rebuilt.request("find", project="Corner Shop", run=run)["records"]
        }
        require(
            len(rows) == 4
            and set(rows["finding.md"]["parents"])
            == {r["id"] for name, r in rows.items() if name != "finding.md"},
            "Missing report source",
        )
        for name, row in rows.items():
            require(
                (folder / name).read_bytes() == (dest / name).read_bytes(),
                "Example restore mismatch",
            )
            if name != "cart-fixture.bin":
                example["texts"][row["id"]] = (dest / name).read_text(encoding="utf-8")
        timing = json.loads((dest / "timings.json").read_bytes())
        example["runs"].append(
            dict(
                run=run,
                ms=timing["duration_ms"],
                outcome=timing["outcome"],
                report=rows["finding.md"]["id"],
                log=rows["checkout.log"]["id"],
            )
        )
    stats = client.request("stats")
    require(stats["records"] == 8 and stats["objects"] == 7 and count == 8, "Incomplete example")
    example["verified_files"] = count
    overview = report(client, root / "library.html", example=example)
    details = dict(
        vault_id=client.identity,
        recovered_id=rebuilt.identity,
        manifest_sha256=pin,
        receipts={run: sha for run, _, _, sha in runs},
    )
    write_new(root / "proof.json", details, MIB, pretty=True)
    return dict(
        ok=True,
        open=overview["path"],
        vault_id=client.identity,
        records=stats["records"],
        objects=stats["objects"],
        deduplicated_bytes=stats["deduplicated_bytes"],
        verified_files=count,
        bytes_removed=0,
        next_step="Open library.html and select the failed checkout log.",
    )
