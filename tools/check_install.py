"""Smoke-test the installed distribution and its console entry point outside the source tree."""

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
from importlib.metadata import distribution
from pathlib import Path


def check(value, message):
    if not value:
        raise RuntimeError(message)


def main():
    pkg = distribution("runkeep-nas")
    cli = Path(sysconfig.get_path("scripts")) / (
        "runkeep-nas.exe" if os.name == "nt" else "runkeep-nas"
    )
    check(cli.is_file(), "Install the wheel in this environment first")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("RUNKEEP_", "PYTHON"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    with tempfile.TemporaryDirectory(prefix="runkeep-install-") as tmp:
        work = Path(tmp)

        def call(*args, expected=0):
            proc = subprocess.run(
                [cli, *args], cwd=work, env=env, capture_output=True, timeout=90, check=False
            )
            check(proc.returncode == expected, "Unexpected exit during " + str(args[0]))
            return proc

        check(
            call("--version").stdout.decode().strip() == "runkeep-nas " + pkg.version,
            "Wrong version",
        )
        check(b"plan-run" in call("--help").stdout, "Expected completed-run commands")
        result = json.loads(call("demo", "example").stdout)
        check(
            result["verified_files"] == 8 and result["objects"] == 7 and result["records"] == 8,
            "Demo mismatch",
        )
        folder = work / "example"
        check(
            Path(result["open"]).resolve() == (folder / "library.html").resolve(),
            "Unexpected report location",
        )
        check(
            "Evidence library" in Path(result["open"]).read_text("utf-8"), "Missing HTML template"
        )
        proof = json.loads((folder / "proof.json").read_bytes())
        args = ["--vault", "example/vault", "--expect", result["vault_id"]]
        rows = json.loads(call(*args, "find", "deadline", "--run", "build-184").stdout)["records"]
        check(len(rows) == 1 and rows[0]["name"] == "checkout.log", "Missing indexed evidence")
        key = rows[0]["id"]
        restored = json.loads(call(*args, "restore", key, "checked.log").stdout)
        original = folder / "finished" / "build-184" / "checkout.log"
        expected = hashlib.sha256(original.read_bytes()).hexdigest()
        check(
            restored["sha256"]
            == expected
            == hashlib.sha256((work / "checked.log").read_bytes()).hexdigest(),
            "Independent digest mismatch",
        )
        refused = call(*args, "restore", key, "checked.log", expected=1)
        check(
            "error" in json.loads(refused.stderr)
            and (work / "checked.log").read_bytes() == original.read_bytes(),
            "Existing destination was not protected",
        )
        failed = call("recover", "example/backup", "rejected", "--sha256", "0" * 64, expected=1)
        check(
            "error" in json.loads(failed.stderr) and not (work / "rejected").exists(),
            "Wrong digest accepted",
        )
        copy = json.loads(
            call("check-backup", "example/backup", "--sha256", proof["manifest_sha256"]).stdout
        )
        check(copy["objects"] == 7 and copy["ok"], "Bad backup")
        pins = sorted(proof["receipts"].values())
        check(
            len(pins) == 2
            and copy["receipt_sha256s"] == pins
            and copy["receipt_files"] == 8
            and copy["records_without_receipts"] == 0,
            "Incomplete run layout in the backup",
        )
        for pin in pins:
            raw = (folder / "recovered-receipts" / f"{pin}.json").read_bytes()
            check(hashlib.sha256(raw).hexdigest() == pin, "Recovered receipt changed")
        receipt_args = []
        for pin in pins:
            receipt_args.extend(["--receipt", f"example/recovered-receipts/{pin}.json", pin])
        locations = json.loads(call("locate", *receipt_args, "--path", "checkout.log").stdout)
        check(locations["count"] == 2, "Expected both checkouts")
        (match,) = [ref for ref in locations["matches"] if ref["run"] == "build-184"]
        check(match["record_id"] == key, "Lookup returned the wrong run")
        from runkeep_nas.client import Client
        from runkeep_nas.retrieval import VerifiedReader

        with VerifiedReader(
            match["receipt"],
            match["receipt_sha256"],
            project=match["project"],
            run="build-184",
            vault_id=result["vault_id"],
            connect=lambda: Client(folder / "vault", expect=result["vault_id"]),
        ) as reader:
            data = reader.read(match["path"], record_id=key, sha256=expected)
            check(data == original.read_bytes() and reader.loads == 1, "Installed reader mismatch")
        check(reader.cached_bytes == 0, "Installed reader cache remained")
        request = [
            "resolve",
            match["receipt"],
            match["path"],
            "--sha256",
            match["receipt_sha256"],
            "--record-id",
            key,
            "--companion",
            "timings.json",
            "--destination",
            "pair",
        ]
        local = json.loads(call(*request, "--source", "example/finished/build-184").stdout)
        dest = work / "pair"
        check(local["access"] == "local" and not dest.exists(), "Unexpected local restore")
        rebuilt = json.loads(
            call(
                "--vault",
                "example/recovered",
                "--expect",
                proof["recovered_id"],
                *request,
                "--archive-only",
                "--recovered-from",
                proof["vault_id"],
            ).stdout
        )
        check(
            rebuilt["access"] == "recovered"
            and Path(rebuilt["root"]) == dest.resolve()
            and rebuilt["files"] == local["files"]
            and not rebuilt["temporary"]
            and {f.name for f in dest.iterdir()} == {"checkout.log", "timings.json"}
            and (dest / "checkout.log").read_bytes() == original.read_bytes()
            and json.loads((dest / "timings.json").read_bytes())["duration_ms"] == 3420,
            "The installed reader did not recover the verified pair",
        )
        one = json.loads(call(*args, "find", "report", "--run", "build-184").stdout)["records"]
        graph = json.loads(call(*args, "trace", one[0]["id"]).stdout)
        check(graph["status"] == "complete" and key in graph["sources"], "Source relation missing")
        print(
            json.dumps(
                dict(
                    version=pkg.version,
                    python=sys.version.split()[0],
                    verified_files=8,
                    recovered_receipts=len(pins),
                    entry_point=True,
                    verified_lookup=True,
                    local_and_rebuilt_pair=True,
                    template=True,
                    refusals=2,
                    trace=True,
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
