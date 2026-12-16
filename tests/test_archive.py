import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from runkeep_nas.adapter import input_file
from runkeep_nas.client import Client, send, serve
from runkeep_nas.records import MIB
from runkeep_nas.report import report
from runkeep_nas.store import Store, initialize


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "vault with spaces"
        self.id = initialize(self.root, reserve=MIB)["vault_id"]
        self.client = Client(self.root, expect=self.id)
        self.src = self.base / "worker.log"
        self.src.write_bytes(b"driver disconnected\n")
        self.kw = dict(project="demo", run="first", agent="worker")

    def add(self, **overrides):
        return self.client.put(self.src, **(self.kw | overrides))["record"]

    def test_retries_and_distinct_runs(self):
        first = self.add()
        self.assertTrue(self.client.put(self.src, **self.kw)["replayed"])
        second = self.add(run="second", parents=[first["id"]])
        self.assertNotEqual(first["id"], second["id"])
        stats = self.client.request("stats")
        self.assertEqual((stats["objects"], stats["records"]), (1, 2))
        self.assertEqual(stats["deduplicated_bytes"], len(self.src.read_bytes()))
        self.assertEqual(self.client.request("show", id=first["id"])["children"], [second["id"]])
        self.assertTrue(self.client.request("audit")["ok"])

    def test_restore_verifies_and_never_replaces(self):
        key = self.add()["id"]
        dest = self.base / "output"
        result = self.client.restore(key, dest)
        self.assertTrue(result["verified"])
        self.assertEqual(dest.read_bytes(), self.src.read_bytes())
        dest.write_bytes(b"unrelated")
        with self.assertRaises(FileExistsError):
            self.client.restore(key, dest)
        self.assertEqual(dest.read_bytes(), b"unrelated")
        with self.assertRaises(ValueError):
            self.client.restore(key, self.root / "bad")
        self.assertEqual(self.src.read_bytes(), b"driver disconnected\n")

    def test_keyword_opt_in_and_filters(self):
        a = self.add(note="Time out", tags=["nightly"])
        self.assertEqual(self.client.request("find", query="disconnected")["records"], [])
        b = self.add(run="other", index_text=True)
        for q in ["DRIVER disconn", "disconnected"]:
            self.assertEqual(self.client.request("find", query=q)["records"], [b])
        self.assertEqual(
            self.client.request("find", query="night", project="demo", run="first")["records"], [a]
        )
        self.assertFalse(self.client.request("find", project="' or 1=1")["records"])
        self.assertEqual(self.client.request("find", limit=1, offset=1)["records"], [a])
        with self.assertRaises(ValueError):
            self.client.request("find", query="***")
        with self.assertRaises(ValueError):
            self.client.request("find", query="disk", semantic=True)

    def test_retention_protects_transitive_ancestry_and_shared_bytes(self):
        a = self.add(retention="scratch")
        b = self.add(retention="scratch", parents=[a["id"]])
        c = self.add(parents=[b["id"]], retention="keep")
        d = self.add(run="repeat", retention="scratch")
        self.src.write_bytes(b"another")
        self.add(retention="scratch")
        self.add(run="another", retention="scratch")
        plan = self.client.request("plan", in_days=31)
        self.assertEqual(plan["held"][a["id"]], "Required by retained evidence")
        self.assertEqual(plan["held"][b["id"]], "Required by retained evidence")
        self.assertEqual(plan["held"][c["id"]], "Keep")
        self.assertTrue(
            next(x for x in plan["review"] if x["id"] == d["id"])["shared_with_retained"]
        )
        self.assertEqual(plan["potential_unique_bytes"], 7)
        self.client.request("pin", id=d["id"])
        self.assertEqual(self.client.request("plan", in_days=31)["held"][d["id"]], "Pinned")
        self.assertEqual(self.client.request("stats")["records"], 6)

    def test_full_drive_missing_parents_and_interrupted_stream(self):
        with patch(
            "runkeep_nas.store.shutil.disk_usage",
            return_value=shutil.disk_usage(self.root)._replace(free=MIB),
        ):
            with self.assertRaisesRegex(ValueError, "reserve"):
                self.add()
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.add(parents=["0" * 32])
        with patch("runkeep_nas.store.transfer", side_effect=OSError("storage disconnected")):
            with self.assertRaises(OSError):
                self.add()
        self.assertEqual(list((self.root / "objects").iterdir()), [])
        self.assertEqual(self.client.request("stats")["records"], 0)

    def test_crash_after_install_leaves_recoverable_unreferenced_object(self):
        with patch.object(self.client.store, "verify_blob", side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                self.add()
        self.assertEqual(self.client.request("stats")["records"], 0)
        audit = self.client.request("audit")
        self.assertFalse(audit["ok"])
        self.assertEqual(audit["unreferenced"], [hashlib.sha256(self.src.read_bytes()).hexdigest()])
        self.add()
        self.assertTrue(self.client.request("audit")["ok"])

    def test_tampering_missing_and_partial(self):
        r = self.add()
        obj = self.client.store.path(r["sha256"])
        obj.write_bytes(b"x" * r["size"])
        with self.assertRaisesRegex(ValueError, "Corrupt"):
            self.add()
        with self.assertRaisesRegex(ValueError, "digest"):
            self.client.restore(r["id"], self.base / "broken")
        self.assertFalse((self.base / "broken").exists())
        self.assertFalse(list(self.base.glob(".restore-*")))
        self.assertFalse(self.client.request("audit")["ok"])
        obj.unlink()
        (self.root / "objects" / ".part-leftover").touch()
        self.assertEqual(self.client.request("audit")["staging"], [".part-leftover"])
        with self.assertRaisesRegex(ValueError, "missing"):
            self.add()

    def test_mount_and_identity_fail_closed(self):
        with self.assertRaises(ValueError):
            Store(self.root, expect="f" * 32)
        with self.assertRaises(ValueError):
            Store(self.root, mount=self.base)
        with self.assertRaises(FileExistsError):
            initialize(self.root, reserve=0)
        (self.root / "runkeep.id").write_text("1" * 32)
        with self.assertRaises(ValueError):
            self.add()
        with self.assertRaises(ValueError):
            Store(self.root).request("stats", {})
        (self.root / "catalog.sqlite").unlink()
        with self.assertRaises(ValueError):
            Store(self.root)
        self.assertFalse((self.root / "catalog.sqlite").exists())

    def test_parallel_writers(self):
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda n: self.add(run=str(n % 3)), range(10)))
        self.assertEqual(len({r["id"] for r in results}), 3)
        self.assertEqual(self.client.request("stats")["objects"], 1)
        self.assertTrue(self.client.request("audit")["ok"])

    def test_invalid_names_and_limits(self):
        for name in [
            "../worker.log",
            str(self.src),
            "C:stream",
            "a/../worker.log",
            "..",
            r"..\a",
            "NUL.txt",
        ]:
            with self.assertRaises(ValueError):
                input_file(self.base, name)
        os.link(self.src, self.base / "alias")
        with self.assertRaises(ValueError):
            input_file(self.base, "alias")
        (self.base / "alias").unlink()
        for args in [
            {"note": "x" * 2001},
            {"tags": ["\x00"]},
            {"parents": ["bad"]},
            {"retention": "delete"},
        ]:
            with self.assertRaises(ValueError):
                self.add(**args)
        with self.assertRaises(ValueError):
            Client(ssh="-oProxyCommand=bad", expect=self.id)

    @unittest.skipUnless(os.name == "nt", "Windows OpenSSH executable selection")
    def test_windows_ssh_uses_the_system_client_even_without_a_config(self):
        config = self.base / "trusted-config"
        config.write_text("Host paired\n", encoding="ascii")
        for path in (None, config):
            with self.subTest(config=path is not None):
                c = Client(ssh="paired", expect=self.id, ssh_config=path)
                self.assertEqual(
                    Path(c.command[0]), Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
                )

    def test_report_escapes_metadata_and_has_no_contents_by_default(self):
        self.add(note="</script><script>alert(1)</script>", index_text=True)
        page = self.base / "library.html"
        report(self.client, page)
        body = page.read_text("utf-8")
        data = json.loads(body.split('id="payload">', 1)[1].split("</script>", 1)[0])
        self.assertEqual(len(data["records"]), 1)
        self.assertNotIn("</script><script>alert", body)
        self.assertNotIn("driver disconnected", body)
        self.assertIn(r"\u003c/script>", body)
        with self.assertRaises(FileExistsError):
            report(self.client, page)

    def test_gateway_rejects_maintenance_and_malformed_payloads(self):
        def call(op, params, body=b"", identity=None, read_only=False):
            reader, writer = io.BytesIO(), io.BytesIO()
            send(reader, dict(version=1, vault_id=identity or self.id, op=op, params=params))
            reader.write(body)
            reader.seek(0)
            self.assertEqual(serve(self.client.store, reader, writer, read_only), 1)
            self.assertIn("error", json.loads(writer.getvalue().splitlines()[-1]))

        call("pin", {})
        call("stats", {}, identity="0" * 32)
        call("put", {}, read_only=True)
        meta = self.add()
        for key in ("id", "created", "pinned"):
            del meta[key]
        meta["sha256"] = "a" * 64
        call("put", meta, b"short")
        call("put", meta, b"x" * meta["size"])
        self.assertTrue(self.client.request("audit")["ok"])

    def gateway_client(self):
        # Replace only the SSH process. Exercise the real binary stdin/stdout protocol.
        other = Client(ssh="archive", expect=self.id)
        other.command = [
            sys.executable,
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.root),
            "--expect",
            self.id,
            "--mount",
            str(next(p for p in self.root.resolve().parents if os.path.ismount(p))),
            "gateway",
        ]
        return other

    def test_read_only_gateway_allows_restore_but_refuses_a_valid_upload(self):
        other = self.gateway_client()
        other.command.append("--read-only")
        with self.assertRaisesRegex(ValueError, "Operation denied by gateway"):
            other.put(self.src, **self.kw)
        self.assertEqual(self.client.request("stats")["records"], 0)
        self.assertEqual(list((self.root / "objects").iterdir()), [])
        key = self.add()["id"]
        dest = self.base / "restored"
        self.assertTrue(other.restore(key, dest)["verified"])
        self.assertEqual(dest.read_bytes(), self.src.read_bytes())

    def test_gateway_process_round_trip(self):
        other = self.gateway_client()
        self.src.write_bytes(bytes(range(256)) * 10000)
        r = other.put(self.src, **self.kw)
        self.assertTrue(other.put(self.src, **self.kw)["replayed"])
        self.assertEqual(other.request("stats")["records"], 1)
        dest = self.base / "result"
        other.restore(r["record"]["id"], dest)
        self.assertEqual(dest.read_bytes(), self.src.read_bytes())

    def test_cli_audit_failure_has_nonzero_exit(self):
        (self.root / "objects" / ".part-orphan").touch()
        result = subprocess.run(
            [sys.executable, "-B", "-m", "runkeep_nas", "--vault", str(self.root), "audit"],
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertFalse(json.loads(result.stdout)["ok"])


if __name__ == "__main__":
    unittest.main()
