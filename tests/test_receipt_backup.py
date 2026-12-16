"""Recover a producer's exact layout when its workstation is unavailable."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runkeep_nas.backup import backup, check_backup, recover
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run, restore_run, review_offload
from runkeep_nas.store import initialize


class ReceiptBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.copy = self.root / "copy"
        self.fresh = self.root / "fresh"
        self.receipts = self.root / "recovered receipts"

    def produce(self, work, run="build-4"):
        vault = work / "vault"
        client = Client(vault, expect=initialize(vault, reserve=0)["vault_id"])
        source = work / "closed"
        for folder in ("left", "right"):
            (source / folder).mkdir(parents=True)
            (source / folder / "same.log").write_bytes(b"one event")
        (source / "finding.md").write_bytes(b"Both logs agree.")
        plan, receipt = work / "plan", work / "receipt"
        preview = plan_run(
            client,
            source,
            plan,
            project="service",
            run=run,
            agent="tester",
            keep=["left/same.log"],
            offload=["right/same.log"],
            report="finding.md",
        )
        result = archive_run(client, source, plan, receipt, preview["plan_sha256"])
        return client, (receipt, result["receipt_sha256"])

    def test_recover_exact_paths_and_decisions_without_workstation(self):
        with tempfile.TemporaryDirectory() as work:
            client, pair = self.produce(Path(work))
            path, pin = pair
            saved = backup(client, self.copy, receipts=[pair])
            self.assertEqual(saved["receipt_sha256s"], [pin])
            self.assertEqual(saved["receipt_files"], 3)
            self.assertEqual(saved["records"], 2)
            self.assertEqual(saved["records_without_receipts"], 0)
            self.assertNotIn(
                str(path.absolute()).encode(), (self.copy / "manifest.json").read_bytes()
            )
        self.assertFalse(path.exists())
        self.assertFalse(Path(work).exists())
        trust = saved["manifest_sha256"]
        self.assertEqual(check_backup(self.copy, trust), saved)
        fresh = recover(self.copy, self.fresh, trust, receipts_to=self.receipts)
        self.assertEqual(fresh["receipts_written"], 1)
        recovered = self.receipts / f"{pin}.json"
        self.assertEqual(hashlib.sha256(recovered.read_bytes()).hexdigest(), pin)
        rows = json.loads(recovered.read_bytes())["plan"]["files"]
        self.assertEqual([r["role"] for r in rows], ["keep", "offload", "report"])
        restored = self.root / "restored"
        new = Client(self.fresh, expect=fresh["vault_id"])
        result = restore_run(new, recovered, restored, pin, recovered_from=saved["vault_id"])
        self.assertEqual(result["verified_files"], 3)
        for folder in ("left", "right"):
            self.assertEqual((restored / folder / "same.log").read_bytes(), b"one event")
        self.assertEqual((restored / "finding.md").read_bytes(), b"Both logs agree.")

    def test_exact_path_selects_one_entry_when_record_ids_match(self):
        client, (receipt, pin) = self.produce(self.root)
        left, right, _ = json.loads(receipt.read_bytes())["record_ids"]
        self.assertEqual(left, right)
        for folder in ("left", "right"):
            with self.subTest(folder=folder):
                name = f"{folder}/same.log"
                target = self.root / f"only-{folder}"
                result = restore_run(client, receipt, target, pin, only=[name])
                self.assertEqual(result["record_ids"], [left])
                self.assertEqual(result["verified_files"], 1)
                self.assertEqual(
                    [p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()],
                    [name],
                )
                self.assertEqual((target / name).read_bytes(), b"one event")
        ambiguous = self.root / "basename"
        with self.assertRaisesRegex(ValueError, "exact paths"):
            restore_run(client, receipt, ambiguous, pin, only=["same.log"])
        self.assertFalse(ambiguous.exists())
        for folder in ("left", "right"):
            self.assertEqual(
                (self.root / "closed" / folder / "same.log").read_bytes(), b"one event"
            )

    def test_partial_coverage_is_explicit_and_offload_stays_a_preview(self):
        client, pair = self.produce(self.root)
        client.put(self.root / "closed/finding.md", project="service", run="5", agent="tester")
        saved = backup(client, self.copy, receipts=[pair])
        self.assertEqual(saved["records_without_receipts"], 1)
        fresh = recover(self.copy, self.fresh, saved["manifest_sha256"])
        self.assertEqual(fresh["receipts_written"], 0)
        self.assertFalse(self.receipts.exists())
        review = review_offload(
            client,
            self.root / "closed",
            *pair,
            backup_path=self.copy,
            backup_sha256=saved["manifest_sha256"],
            recovered=self.fresh,
        )
        self.assertEqual(review["held"], ["right/same.log"])
        self.assertEqual(review["candidates"], [])
        self.assertTrue(review["receipt_in_backup"])
        self.assertNotIn("separate-receipt", review["operator_checks"])
        self.assertFalse(review["deletion_authorized"])

    def test_older_ambiguous_folders_restore_separately(self):
        client, (path, _) = self.produce(self.root)
        doc = json.loads(path.read_bytes())
        # Earlier producers could use the same directory with two spellings.
        doc["plan"]["files"][1]["path"] = "LEFT/other/same.log"

        def raw(value):
            return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()

        doc["plan_sha256"] = hashlib.sha256(raw(doc["plan"])).hexdigest()
        path.write_bytes(raw(doc))
        pin = hashlib.sha256(raw(doc)).hexdigest()
        with self.assertRaisesRegex(ValueError, "Ambiguous folder"):
            restore_run(client, path, self.fresh, pin)
        self.assertFalse(self.fresh.exists())
        for i, name in enumerate(["left/same.log", "LEFT/other/same.log"]):
            target = self.root / f"separate-{i}"
            restore_run(client, path, target, pin, only=[name])
            self.assertEqual((target / name).read_bytes(), b"one event")

    def test_receipt_space_and_interruption_refuse_success(self):
        client, pair = self.produce(self.root)
        with patch("runkeep_nas.backup.MAX_RECEIPT_BYTES", 1), self.assertRaises(ValueError):
            backup(client, self.copy, receipts=[pair])
        self.assertFalse(self.copy.exists())
        pin = backup(client, self.copy, receipts=[pair])["manifest_sha256"]
        with patch("runkeep_nas.backup.write_new", side_effect=OSError("full")):
            with self.assertRaisesRegex(OSError, "full"):
                recover(self.copy, self.fresh, pin, receipts_to=self.receipts)
        self.assertFalse(self.fresh.exists())
        self.assertEqual(list(self.receipts.iterdir()), [])
        self.assertTrue(check_backup(self.copy, pin)["ok"])

    def test_same_records_cannot_substitute_for_the_selected_receipt(self):
        client, pair = self.produce(self.root)
        # A retry can have the same evidence IDs with a different placement decision.
        source = self.root / "closed"
        plan, receipt = self.root / "other.plan", self.root / "other.json"
        preview = plan_run(
            client,
            source,
            plan,
            project="service",
            run="build-4",
            agent="tester",
            keep=["left/same.log", "right/same.log"],
            report="finding.md",
        )
        saved = archive_run(client, source, plan, receipt, preview["plan_sha256"])
        self.assertEqual(saved["new_records"], 0)
        self.assertNotEqual(saved["receipt_sha256"], pair[1])
        pin = backup(client, self.copy, receipts=[(receipt, saved["receipt_sha256"])])[
            "manifest_sha256"
        ]
        recover(self.copy, self.fresh, pin)
        review = review_offload(
            client, source, *pair, backup_path=self.copy, backup_sha256=pin, recovered=self.fresh
        )
        self.assertFalse(review["receipt_in_backup"])
        self.assertIn("separate-receipt", review["operator_checks"])

    def test_only_selected_matching_receipts_are_copied(self):
        client, pair = self.produce(self.root)
        with tempfile.TemporaryDirectory() as other:
            _, wrong = self.produce(Path(other))
            for pairs in ([wrong], [pair, pair], [(pair[0], "f" * 64)], [(pair[0], "bad")]):
                with self.assertRaises(ValueError):
                    backup(client, self.copy, receipts=pairs)
                self.assertFalse(self.copy.exists())
        with patch("runkeep_nas.backup.MAX_RECEIPTS", 0), self.assertRaises(ValueError):
            backup(client, self.copy, receipts=[pair])
        self.assertFalse(self.copy.exists())
        alias = self.root / "alias"
        os.link(pair[0], alias)
        with self.assertRaisesRegex(ValueError, "unlinked"):
            backup(client, self.copy, receipts=[pair])
        self.assertFalse(self.copy.exists())

    def test_legacy_manifests_and_destination_boundaries(self):
        client, pair = self.produce(self.root)
        plain = self.root / "ordinary"
        legacy = backup(client, plain)
        self.assertNotIn("receipt_sha256s", legacy)
        spec = json.loads((plain / "manifest.json").read_bytes())
        self.assertEqual(spec["schema"], "runkeep/backup/1")
        self.assertNotIn("receipts", spec)
        with self.assertRaisesRegex(ValueError, "no run receipts"):
            recover(plain, self.fresh, legacy["manifest_sha256"], receipts_to=self.receipts)
        saved = backup(client, self.copy, receipts=[pair])
        for path in [self.fresh, self.copy / "extra", self.root / "vault" / "receipts"]:
            with self.assertRaises(ValueError):
                recover(self.copy, self.fresh, saved["manifest_sha256"], receipts_to=path)
            self.assertFalse(self.fresh.exists())
        self.receipts.mkdir()
        with self.assertRaises(FileExistsError):
            recover(self.copy, self.fresh, saved["manifest_sha256"], receipts_to=self.receipts)
        self.assertFalse(self.fresh.exists())
        self.assertEqual(list(self.receipts.iterdir()), [])

    def test_resealed_manifests_cannot_smuggle_inconsistent_receipts(self):
        client, pair = self.produce(self.root)
        saved = backup(client, self.copy, receipts=[pair])
        manifest = self.copy / "manifest.json"
        original = manifest.read_bytes()
        for case in ("digest", "records", "empty", "outside", "malformed", "version", "size"):
            with self.subTest(case=case):
                doc = json.loads(original)
                receipt = doc["receipts"].pop(pair[1])
                if case == "records":
                    receipt["record_ids"][0] = "f" * 32
                if case == "outside":
                    doc["records"] = doc["records"][:-1]
                if case == "malformed":
                    receipt = 3
                if case == "version":
                    doc["schema"] = "runkeep/backup/1"
                if case == "size":
                    receipt["plan"]["files"][0]["size"] = -1
                raw = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
                pin = "0" * 64 if case == "digest" else hashlib.sha256(raw).hexdigest()
                if case != "empty":
                    doc["receipts"][pin] = receipt
                body = json.dumps(doc).encode()
                manifest.write_bytes(body)
                with self.assertRaises(ValueError):
                    recover(
                        self.copy,
                        self.fresh,
                        hashlib.sha256(body).hexdigest(),
                        receipts_to=self.receipts,
                    )
                self.assertFalse(self.fresh.exists())
                self.assertFalse(self.receipts.exists())
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            check_backup(self.copy, saved["manifest_sha256"])

    def test_cli_multiple_receipts_and_ambient_targets(self):
        client, pair = self.produce(self.root)
        source = self.root / "closed"
        plan, receipt = self.root / "second.plan", self.root / "second.receipt"
        preview = plan_run(
            client,
            source,
            plan,
            project="service",
            run="build-5",
            agent="tester",
            keep=["finding.md"],
        )
        saved = archive_run(client, source, plan, receipt, preview["plan_sha256"])
        other_pin = saved["receipt_sha256"]
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RUNKEEP_")}

        def command(*args, **extra):
            result = subprocess.run(
                [sys.executable, "-B", "-m", "runkeep_nas", *args],
                capture_output=True,
                env={**env, **extra},
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        result = command(
            "--vault",
            self.root / "vault",
            "--expect",
            client.identity,
            "backup",
            self.copy,
            "--receipt",
            *pair,
            "--receipt",
            receipt,
            other_pin,
        )
        pins = sorted([pair[1], other_pin])
        self.assertEqual(result["receipt_sha256s"], pins)
        self.assertEqual(result["receipt_files"], 4)
        checked = command("check-backup", self.copy, "--sha256", result["manifest_sha256"])
        self.assertEqual(checked, result)
        fresh = command(
            "recover",
            self.copy,
            self.fresh,
            "--sha256",
            result["manifest_sha256"],
            "--receipts-to",
            self.receipts,
            RUNKEEP_SSH="unavailable",
            RUNKEEP_VAULT="unexpected",
            RUNKEEP_EXPECT="wrong-id",
        )
        self.assertEqual(fresh["receipts_written"], 2)
        self.assertEqual(sorted(p.stem for p in self.receipts.iterdir()), pins)
