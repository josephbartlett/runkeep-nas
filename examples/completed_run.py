"""A producer closes three fictional files, approves their hashes and checks a fresh restore."""

import hashlib
import json
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run, restore_run
from runkeep_nas.store import initialize
from runkeep_nas.trace import trace


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        out = work / "finished"
        out.mkdir()
        files = {
            "runner.log": b"request timed out after 2000 ms\n",
            "tests.xml": b'<testsuite><testcase name="pay"><failure/></testcase></testsuite>',
            "finding.md": b"Checkout failed. The log reports a timeout.\n",
        }
        # This example produces every byte itself. In a real integration, take
        # these approved hashes and file names from the producer's trusted record.
        approved = {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}
        for name, content in files.items():
            (out / name).write_bytes(content)

        home, plan, receipt = work / "vault", work / "job.plan.json", work / "job.receipt.json"
        vault_id = initialize(home, reserve=0)["vault_id"]
        c = Client(home, expect=vault_id)
        preview = plan_run(
            c,
            out,
            plan,
            project="checkout",
            run="build-12",
            agent="test-runner",
            revision="r23",
            keep=["runner.log", "tests.xml"],
            report="finding.md",
            index_text=["runner.log"],
        )
        selection = {row["path"]: row["sha256"] for row in preview["items"]}
        if selection != approved or preview["vault_id"] != vault_id:
            raise RuntimeError("Producer and archive plan disagree")
        saved = archive_run(c, out, plan, receipt, preview["plan_sha256"])

        reader = Client(home, expect=vault_id)
        result = reader.request("find", query="report", project="checkout", run="build-12")
        (finding,) = result["records"]
        lineage = trace(reader, finding["id"])
        if lineage["status"] != "complete" or set(lineage["sources"]) != set(
            saved["record_ids"][:2]
        ):
            raise RuntimeError("Check the source links")
        dest = work / "restored"
        proof = restore_run(reader, receipt, dest, saved["receipt_sha256"])
        for name, expected in approved.items():
            with (dest / name).open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise RuntimeError("Recovered evidence differs")
        print(
            json.dumps(
                dict(
                    status=lineage["status"],
                    verified_files=proof["verified_files"],
                    sources=len(lineage["sources"]),
                    independent_hashes_match=True,
                    source_cleanup=False,
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
