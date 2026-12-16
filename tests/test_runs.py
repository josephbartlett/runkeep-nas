"""A run receipt binds a bounded, reviewed file selection to one verified archive."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runkeep_nas.backup import backup, recover
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run, restore_run, review_offload
from runkeep_nas.store import initialize
from runkeep_nas.trace import trace


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.vault = self.base / "vault"
        initialize(self.vault, reserve=0)
        self.client = Client(self.vault)
        self.source = self.base / "done"
        (self.source / "logs").mkdir(parents=True)
        self.files = {
            "logs/test.log": b"upstream refused request",
            "metrics.json": b'{"retries":4}',
            "trace.zip": b"large file",
            "again.zip": b"large file",
            "report.md": b"Retry after service startup.",
            "debug.tmp": b"unrelated intermediate",
        }
        for name, body in self.files.items():
            (self.source / name).write_bytes(body)
        (self.source / "ignored.txt").write_text("private excluded data", encoding="utf-8")
        self.plan = self.base / "plan.json"
        self.receipt = self.base / "receipt.json"
        self.params = dict(
            project="service",
            run="build-2",
            revision="a0b1c2",
            agent="tester",
            keep=["logs/test.log", "metrics.json"],
            offload=["trace.zip", "again.zip"],
            report="report.md",
            scratch=["debug.tmp"],
            index_text=["logs/test.log"],
            note="Readiness check failed",
        )

    def prepare(self):
        return plan_run(self.client, self.source, self.plan, **self.params)["plan_sha256"]

    def archive(self):
        return archive_run(self.client, self.source, self.plan, self.receipt, self.prepare())

    def test_selection_links_retry_and_partial_restore(self):
        h = self.prepare()
        self.assertEqual(h, hashlib.sha256(self.plan.read_bytes()).hexdigest())
        self.assertEqual(self.client.request("stats")["records"], 0)
        result = archive_run(self.client, self.source, self.plan, self.receipt, h)
        self.assertEqual(result["new_records"], 6)
        self.assertEqual(result["new_objects"], 5)
        self.assertEqual(result["new_payload_bytes"], sum(map(len, set(self.files.values()))))
        self.assertEqual(self.client.request("stats")["objects"], 5)
        self.assertNotIn(str(self.base), self.receipt.read_text("utf-8"))
        self.assertNotIn("ignored.txt", self.plan.read_text("utf-8"))
        rows = {r["name"]: r for r in self.client.request("find")["records"]}
        self.assertEqual(set(rows), {Path(name).name for name in self.files})
        self.assertEqual(
            rows["report.md"]["parents"],
            sorted(rows[f]["id"] for f in ["test.log", "metrics.json", "trace.zip", "again.zip"]),
        )
        self.assertEqual(rows["debug.tmp"]["retention"], "scratch")
        self.assertEqual(rows["trace.zip"]["retention"], "keep")
        self.assertEqual(
            self.client.request("find", query="upstream")["records"], [rows["test.log"]]
        )
        retry = self.base / "retry.json"
        again = archive_run(self.client, self.source, self.plan, retry, h)
        self.assertEqual((again["new_records"], again["new_objects"], again["replayed"]), (0, 0, 6))
        self.assertEqual(self.receipt.read_bytes(), retry.read_bytes())
        pin = result["receipt_sha256"]
        new = self.base / "partial"
        restored = restore_run(self.client, self.receipt, new, pin, only=["logs/test.log"])
        self.assertEqual(restored["verified_files"], 1)
        self.assertEqual((new / "logs/test.log").read_bytes(), self.files["logs/test.log"])
        self.assertFalse((new / "trace.zip").exists())
        with self.assertRaises(FileExistsError):
            restore_run(self.client, self.receipt, new, pin)
        full = self.base / "full"
        self.assertEqual(restore_run(self.client, self.receipt, full, pin)["verified_files"], 6)
        self.assertEqual(
            {
                f.relative_to(full).as_posix(): f.read_bytes()
                for f in full.rglob("*")
                if f.is_file()
            },
            self.files,
        )

    def test_copy_recovery_and_source_holds(self):
        run = self.archive()
        copy = self.base / "copy"
        rebuilt = self.base / "rebuilt"
        pin = backup(self.client, copy)["manifest_sha256"]
        recovered = recover(copy, rebuilt, pin)
        args = (self.client, self.source, self.receipt, run["receipt_sha256"])
        opts = dict(backup_path=copy, backup_sha256=pin, recovered=rebuilt)
        preview = review_offload(*args, **opts)
        self.assertTrue(preview["preview_only"])
        self.assertFalse(preview["receipt_in_backup"])
        self.assertIn("separate-receipt", preview["operator_checks"])
        self.assertFalse(preview["deletion_authorized"])
        self.assertEqual(preview["candidate_logical_bytes"], 20)
        self.assertEqual(preview["candidate_unique_bytes"], 10)
        self.assertEqual(preview["bytes_removed"], 0)
        self.assertEqual(preview["verified_files"], 6)
        self.assertEqual(
            review_offload(*args, **opts, hold=["trace.zip"])["candidate_unique_bytes"], 0
        )
        with self.assertRaisesRegex(ValueError, "different"):
            review_offload(*args, **dict(opts, recovered=self.vault))
        new = Client(rebuilt, expect=recovered["vault_id"])
        with self.assertRaisesRegex(ValueError, "archive"):
            restore_run(new, self.receipt, self.base / "unbound", run["receipt_sha256"])
        result = restore_run(
            new,
            self.receipt,
            self.base / "fetched",
            run["receipt_sha256"],
            recovered_from=self.client.identity,
        )
        self.assertEqual(result["verified_files"], 6)
        (self.source / "again.zip").write_bytes(b"no match")
        with self.assertRaisesRegex(ValueError, "changed"):
            review_offload(*args, **opts)
        self.assertTrue((self.source / "trace.zip").exists())

    def test_plan_is_a_read_boundary_and_never_a_glob(self):
        bad = [
            "",
            ".",
            "..",
            "../file",
            "/file",
            "a/../b",
            "./file",
            "a//b",
            "file/",
            "C:/secret",
            r"logs\test.log",
            "file:stream",
            ".git/config",
            "thing. ",
            "strange\u202efile",
            "logs/*",
            "NUL.log",
            "COM1",
            "LPT².log",
            "con .txt",
            "conin$",
            "aux",
            "a\nfile",
        ]
        for name in bad:
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan_run(self.client, self.source, self.plan, **dict(self.params, keep=[name]))
        for change in (
            {"keep": ["metrics.json", "METRICS.JSON"]},
            {"keep": ["file", "file/nested"]},
            {"keep": "metrics.json"},
            {"keep": ["trace.zip"]},
            {"keep": ["logs", "logs/test.log"]},
            {"keep": ["logs/test.log", "Logs/other.log"]},
            {"keep": ["café/early.log", "cafe\u0301/later.log"]},
            {"keep": ["raw/Left/early.log", "raw/left/later.log"]},
            {"keep": [str(i) for i in range(33)]},
            {"index_text": ["ignored.txt"]},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                plan_run(self.client, self.source, self.plan, **dict(self.params, **change))
        with self.assertRaises(ValueError):
            plan_run(self.client, self.source, self.source / "plan", **self.params)
        with self.assertRaises(ValueError):
            plan_run(self.client, self.base, self.plan, **self.params)
        os.link(self.source / "metrics.json", self.base / "duplicate")
        with self.assertRaisesRegex(ValueError, "unlinked"):
            self.prepare()
        self.assertFalse(self.plan.exists())

    def test_refuse_tampering_drift_and_wrong_target_before_first_upload(self):
        pin = self.prepare()
        other = self.base / "other"
        initialize(other, reserve=0)
        wrong = Client(other)
        with self.assertRaisesRegex(ValueError, "different archive"):
            archive_run(wrong, self.source, self.plan, self.receipt, pin)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            archive_run(self.client, self.source, self.plan, self.receipt, "0" * 64)
        (self.source / "report.md").write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "changed"):
            archive_run(self.client, self.source, self.plan, self.receipt, pin)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.client.request("stats")["records"], 0)
        self.assertEqual(wrong.request("stats")["records"], 0)

    def test_same_size_change_between_preflight_and_upload_is_not_sent(self):
        pin = self.prepare()
        put = self.client.put

        def replace(path, **kw):
            path.write_bytes(b"x" * path.stat().st_size)
            return put(path, **kw)

        with (
            patch.object(self.client, "put", side_effect=replace),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            archive_run(self.client, self.source, self.plan, self.receipt, pin)
        self.assertEqual(self.client.request("stats")["records"], 0)
        self.assertFalse(self.receipt.exists())

    def test_retry_after_partial_upload_finishes_only_missing_work(self):
        pin = self.prepare()
        put = self.client.put

        def disconnect(path, **kw):
            if path.name == "trace.zip":
                raise ConnectionError("simulated disconnect")
            return put(path, **kw)

        with (
            patch.object(self.client, "put", side_effect=disconnect),
            self.assertRaises(ConnectionError),
        ):
            archive_run(self.client, self.source, self.plan, self.receipt, pin)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.client.request("stats")["records"], 2)
        stats = archive_run(self.client, self.source, self.plan, self.receipt, pin)
        self.assertEqual((stats["replayed"], stats["new_records"]), (2, 4))
        with self.assertRaises(FileExistsError):
            archive_run(self.client, self.source, self.plan, self.receipt, pin)
        self.assertTrue(self.client.request("audit")["ok"])

    def test_tampered_receipt_and_bad_restore_paths_do_not_create_output(self):
        result = self.archive()
        dest = self.base / "restored"
        pin = result["receipt_sha256"]
        for only in [[], ["../escape"], ["ignored.txt"], ["again.zip", "again.zip"]]:
            with self.assertRaises(ValueError):
                restore_run(self.client, self.receipt, dest, pin, only=only)
        doc = json.loads(self.receipt.read_bytes())
        doc["record_ids"].reverse()
        for name in ("logs/test.log", "../../escape", "CON"):
            doc["plan"]["files"][0]["path"] = name
            self.receipt.write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaises(ValueError):
                restore_run(
                    self.client,
                    self.receipt,
                    dest,
                    hashlib.sha256(self.receipt.read_bytes()).hexdigest(),
                )
        self.assertFalse(dest.exists())

    def test_later_finding_does_not_invalidate_an_earlier_plan(self):
        saved = self.archive()
        self.client.put(
            self.source / "ignored.txt",
            project="service",
            run="follow-up",
            agent="reviewer",
            parents=saved["record_ids"][:2],
        )
        retry = archive_run(
            self.client, self.source, self.plan, self.base / "retry.json", saved["plan_sha256"]
        )
        self.assertEqual(retry["receipt_sha256"], saved["receipt_sha256"])
        self.assertEqual(retry["new_records"], 0)

    def test_broken_reverse_link_blocks_retry_receipts_and_offload_review(self):
        saved = self.archive()
        copy, rebuilt = self.base / "backup", self.base / "rebuilt"
        seal = backup(self.client, copy, reserve=0)["manifest_sha256"]
        recover(copy, rebuilt, seal)
        with self.client.store.session(write=True) as db:
            db.execute("DELETE FROM links WHERE parent=?", (saved["record_ids"][0],))
        self.assertFalse(self.client.request("audit")["ok"])
        self.assertEqual(trace(self.client, saved["record_ids"][-1])["status"], "incomplete")
        retry = self.base / "replayed.json"
        with self.subTest("receipt"), self.assertRaisesRegex(ValueError, "link"):
            archive_run(self.client, self.source, self.plan, retry, saved["plan_sha256"])
        self.assertFalse(retry.exists())
        with self.subTest("review"), self.assertRaisesRegex(ValueError, "link"):
            review_offload(
                self.client,
                self.source,
                self.receipt,
                saved["receipt_sha256"],
                backup_path=copy,
                backup_sha256=seal,
                recovered=rebuilt,
            )

    def test_offload_checks_every_copy_and_changes_to_pins(self):
        run = self.archive()
        copy = self.base / "copy"
        rebuilt = self.base / "rebuilt"
        pin = backup(self.client, copy)["manifest_sha256"]
        recover(copy, rebuilt, pin)

        def review():
            return review_offload(
                self.client,
                self.source,
                self.receipt,
                run["receipt_sha256"],
                backup_path=copy,
                backup_sha256=pin,
                recovered=rebuilt,
            )

        row = next(r for r in self.client.request("find")["records"] if r["name"] == "trace.zip")
        for blob in (
            copy / "objects" / row["sha256"],
            rebuilt / "objects" / row["sha256"],
            self.vault / "objects" / row["sha256"],
        ):
            with self.subTest(location=blob.parent.parent.name):
                original = blob.read_bytes()
                blob.write_bytes(b"X" * len(original))
                with self.assertRaises(ValueError):
                    review()
                blob.write_bytes(original)
        self.client.request("pin", id=row["id"])
        with self.assertRaisesRegex(ValueError, "hold differs"):
            review()
        self.assertTrue((self.source / "trace.zip").exists())

    def test_gateway_reads_completed_run_after_write_access_is_removed(self):
        remote = Client(ssh="fixture", expect=self.client.identity)
        remote.command = [
            sys.executable,
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.vault),
            "--expect",
            self.client.identity,
            "--mount",
            str(next(p for p in self.vault.resolve().parents if os.path.ismount(p))),
            "gateway",
        ]
        pin = plan_run(
            remote,
            self.source,
            self.plan,
            project="shop",
            run="job",
            agent="tester",
            offload=["logs/test.log"],
            report="report.md",
        )["plan_sha256"]
        accepted = archive_run(remote, self.source, self.plan, self.receipt, pin)
        remote.command.append("--read-only")
        denied = self.base / "forbidden"
        with self.assertRaisesRegex(ValueError, "denied"):
            archive_run(remote, self.source, self.plan, denied, pin)
        self.assertFalse(denied.exists())
        sha = accepted["receipt_sha256"]
        graph = trace(remote, accepted["record_ids"][-1])
        self.assertEqual(graph["sources"], accepted["record_ids"][:1])
        self.assertEqual(graph["status"], "complete")
        copy, rebuilt = self.base / "copy", self.base / "rebuilt"
        proof = backup(remote, copy, reserve=0)
        recover(copy, rebuilt, proof["manifest_sha256"])
        report = review_offload(
            remote,
            self.source,
            self.receipt,
            sha,
            backup_path=copy,
            backup_sha256=proof["manifest_sha256"],
            recovered=rebuilt,
        )
        self.assertEqual(report["candidates"], ["logs/test.log"])
        dest = self.base / "remote-files"
        self.assertEqual(restore_run(remote, self.receipt, dest, sha)["verified_files"], 2)
        self.assertEqual((dest / "logs/test.log").read_bytes(), self.files["logs/test.log"])

    def test_a_changed_rebuilt_catalog_does_not_count_as_a_full_recovery(self):
        run = self.archive()
        copy, rebuilt = self.base / "copy", self.base / "rebuilt"
        pin = backup(self.client, copy)["manifest_sha256"]
        recover(copy, rebuilt, pin)
        replica = Client(rebuilt)
        replica.put(self.source / "ignored.txt", project="later", run="another", agent="tester")
        self.assertTrue(replica.request("audit")["ok"])
        with self.assertRaisesRegex(ValueError, "catalog differs|audit"):
            review_offload(
                self.client,
                self.source,
                self.receipt,
                run["receipt_sha256"],
                backup_path=copy,
                backup_sha256=pin,
                recovered=rebuilt,
            )

    def test_cli_round_trip_and_safe_offload(self):
        def cli(*args):
            p = subprocess.run(
                [sys.executable, "-B", "-m", "runkeep_nas", *map(str, args)],
                check=False,
                capture_output=True,
                text=True,
                env={k: v for k, v in os.environ.items() if not k.upper().startswith("RUNKEEP_")},
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)

        target = ["--vault", self.vault, "--expect", self.client.identity]
        plan = cli(
            *target,
            "plan-run",
            self.source,
            self.plan,
            "--project",
            "example",
            "--run",
            "1",
            "--agent",
            "tester",
            "--offload",
            "trace.zip",
            "--report",
            "report.md",
        )
        result = cli(
            *target,
            "archive-run",
            self.source,
            self.plan,
            self.receipt,
            "--sha256",
            plan["plan_sha256"],
        )
        proof = ["--sha256", result["receipt_sha256"]]
        selected = cli(
            *target, "restore-run", self.receipt, self.base / "new", *proof, "--only", "report.md"
        )
        self.assertEqual(selected["verified_files"], 1)
        copy, rebuilt = self.base / "copy", self.base / "new-vault"
        pin = cli(*target, "backup", copy)["manifest_sha256"]
        cli("recover", copy, rebuilt, "--sha256", pin)
        preview = cli(
            *target,
            "review-offload",
            self.source,
            self.receipt,
            *proof,
            "--backup",
            copy,
            "--backup-sha256",
            pin,
            "--recovered",
            rebuilt,
        )
        self.assertEqual(preview["candidates"], ["trace.zip"])
        self.assertEqual(preview["bytes_removed"], 0)
        self.assertEqual((self.source / "trace.zip").read_bytes(), self.files["trace.zip"])
