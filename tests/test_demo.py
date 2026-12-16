"""The documented first command is self-contained, even with a target in the environment."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from runkeep_nas.client import Client
from runkeep_nas.report import report
from runkeep_nas.store import initialize


class DemoTests(unittest.TestCase):
    def test_guide_shows_a_real_restore_and_does_not_use_ambient_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "new example"
            cmd = [sys.executable, "-B", "-m", "runkeep_nas", "demo", str(root)]
            env = dict(
                os.environ,
                RUNKEEP_VAULT="missing",
                RUNKEEP_MODEL="missing",
                RUNKEEP_SSH="unavailable",
                RUNKEEP_EXPECT="wrong-archive",
            )
            p = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            result = json.loads(p.stdout)
            self.assertTrue(result["ok"])
            self.assertEqual(
                (result["records"], result["objects"], result["verified_files"]), (8, 7, 8)
            )
            self.assertEqual(result["deduplicated_bytes"], 262144)
            proof = json.loads((root / "proof.json").read_bytes())
            for run, pin in proof["receipts"].items():
                self.assertEqual(
                    (root / "recovered-receipts" / f"{pin}.json").read_bytes(),
                    (root / "receipts" / f"{run}.json").read_bytes(),
                )
            vault = Client(root / "vault", expect=result["vault_id"])
            self.assertEqual(
                len(vault.request("find", query="deadline", run="build-184")["records"]), 1
            )
            self.assertTrue(vault.request("audit")["ok"])
            page = Path(result["open"]).read_text("utf-8")
            data = json.loads(re.search(r'id="payload">\s*(.*?)\s*</script>', page, re.S)[1])
            self.assertNotIn("free_bytes", data["stats"])
            self.assertEqual([run["ms"] for run in data["example"]["runs"]], [3420, 480])
            self.assertNotIn(str(root), page)
            for run in data["example"]["runs"]:
                row = vault.request("show", id=run["report"])["record"]
                self.assertIn(run["log"], row["parents"])
                for name in ("checkout.log", "finding.md", "timings.json", "cart-fixture.bin"):
                    self.assertEqual(
                        (root / "restored" / row["run"] / name).read_bytes(),
                        (root / "finished" / row["run"] / name).read_bytes(),
                    )
            p = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
            self.assertEqual(p.returncode, 1)
            self.assertIn("exists", json.loads(p.stderr)["error"])
            self.assertEqual(Path(result["open"]).read_text("utf-8"), page)

    def test_normal_snapshot_never_includes_walkthrough_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            initialize(folder / "vault", reserve=0)
            archive = Client(folder / "vault")
            path = folder / "log.txt"
            path.write_bytes(b"THIS MUST STAY PRIVATE")
            archive.put(
                path,
                project="demo",
                run="build-184",
                agent="worker",
                index_text=True,
                note="</script><img onerror=bad()>",
            )
            report(archive, folder / "out.html")
            text = (folder / "out.html").read_text("utf-8")
            self.assertNotIn("THIS MUST STAY PRIVATE", text)
            self.assertNotIn("</script><img", text)
            data = json.loads(re.search(r'id="payload">\s*(.*?)\s*</script>', text, re.S)[1])
            self.assertNotIn("example", data)
