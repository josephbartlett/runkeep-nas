"""An isolated end-to-end demo with no live archive or network required."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from runkeep_nas.client import Client
    from runkeep_nas.store import initialize

    with TemporaryDirectory() as tmp:
        base = Path(tmp)
        vault = base / "evidence"
        identity = initialize(vault, reserve=0)["vault_id"]
        archive = Client(vault, expect=identity)
        log = base / "browser.log"
        log.write_text("Checkout failed while loading the payment form.\n", encoding="utf-8")
        capture = dict(
            project="storefront", agent="browser-tests", retention="scratch", index_text=True
        )
        first = archive.put(log, run="build-42", **capture)["record"]
        retry = archive.put(log, run="build-43", **capture)
        report = base / "analysis.md"
        report.write_text("Reproduced at the payment step.", encoding="utf-8")
        archive.put(
            report,
            project="storefront",
            run="build-43",
            agent="triage",
            retention="keep",
            parents=[first["id"]],
            tags=["regression"],
        )
        found = archive.request("find", query="checkout", run="build-42")["records"]
        restored = archive.restore(found[0]["id"], base / "recovered.log")
        if (base / "recovered.log").read_bytes() != log.read_bytes():
            raise RuntimeError("Restored file differs from source")
        print(
            json.dumps(
                {
                    "second_run_reused_bytes": retry["deduplicated"],
                    "restored": restored,
                    "capacity": archive.request("stats"),
                    "after_8_days": archive.request("plan", in_days=8),
                    "audit": archive.request("audit"),
                },
                indent=2,
            )
        )
