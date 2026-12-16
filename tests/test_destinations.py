"""An unused name inside somebody else's vault or backup is not a safe destination."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runkeep_nas.adapter import directory as transfer_folder
from runkeep_nas.backup import backup, check_backup, recover
from runkeep_nas.client import Client
from runkeep_nas.demo import demo
from runkeep_nas.report import report
from runkeep_nas.runs import archive_run, plan_run, restore_run, review_offload
from runkeep_nas.store import initialize


def snapshot(root):
    return {
        p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        for p in root.rglob("*")
    }


class DestinationTests(unittest.TestCase):
    def setUp(self):
        space = tempfile.TemporaryDirectory()
        self.addCleanup(space.cleanup)
        self.root = Path(space.name)
        self.vault = self.root / "vault"
        self.client = Client(self.vault, expect=initialize(self.vault, reserve=0)["vault_id"])
        self.input = self.root / "closed"
        self.input.mkdir()
        (self.input / "log").write_bytes(b"reviewed")
        self.plan = self.root / "plan"
        self.receipt = self.root / "receipt"
        self.options = dict(project="build", run="one", agent="tester", offload=["log"])
        self.pin = plan_run(self.client, self.input, self.plan, **self.options)["plan_sha256"]
        run = archive_run(self.client, self.input, self.plan, self.receipt, self.pin)
        self.key = run["record_ids"][0]
        self.sha = run["receipt_sha256"]
        self.pair = (self.receipt, self.sha)
        self.copy = self.root / "backup"
        self.digest = backup(self.client, self.copy, reserve=0, receipts=[self.pair])[
            "manifest_sha256"
        ]
        self.other = self.root / "other"
        self.foreign = Client(self.other, expect=initialize(self.other, reserve=0)["vault_id"])

    def test_new_outputs_refuse_existing_vaults_and_backups_before_any_writes(self):
        source = self.root / "second-backup"
        digest = backup(self.client, source, reserve=0, receipts=[self.pair])["manifest_sha256"]
        fresh = self.root / "fresh"
        before = snapshot(self.root)
        actions = {
            "create": lambda p: initialize(p, reserve=0),
            "demo": demo,
            "report": lambda p: report(self.client, p),
            "restore": lambda p: self.client.restore(self.key, p),
            "restore run": lambda p: restore_run(self.client, self.receipt, p, self.sha),
            "plan": lambda p: plan_run(self.client, self.input, p, **self.options),
            "archive": lambda p: archive_run(self.client, self.input, self.plan, p, self.pin),
            "backup": lambda p: backup(self.client, p, reserve=0),
            "recover": lambda p: recover(source, p, digest),
            "export receipts": lambda p: recover(source, fresh, digest, receipts_to=p),
        }
        with patch.object(
            self.client, "put", side_effect=AssertionError("Uploaded before refusal")
        ):
            for parent in (self.other, self.copy):
                for where in (parent, parent / "objects"):
                    for name, action in actions.items():
                        with self.subTest(action=name, target=where.relative_to(self.root)):
                            with self.assertRaisesRegex(ValueError, "outside"):
                                action(where / "new.html")
                            self.assertEqual(snapshot(self.root), before)
        self.assertTrue(check_backup(self.copy, self.digest)["ok"])
        self.assertTrue(self.foreign.request("audit")["ok"])

    def test_preview_refuses_legacy_nested_recovery_material(self):
        # Simulate a previous client placing a recovery vault in a working archive.
        fresh = self.root / "recovery"
        recover(self.copy, fresh, self.digest)
        buried = self.other / "nested"
        for item in (fresh, self.copy):
            with self.subTest(location=item.name):
                item.rename(buried)
                before = snapshot(self.root)
                with self.assertRaisesRegex(ValueError, "outside"):
                    review_offload(
                        self.client,
                        self.input,
                        *self.pair,
                        backup_path=buried if item == self.copy else self.copy,
                        backup_sha256=self.digest,
                        recovered=buried if item == fresh else fresh,
                    )
                self.assertEqual(snapshot(self.root), before)
                buried.rename(item)

    def test_mcp_transfer_folder_cannot_be_someone_elses_storage(self):
        for root in (self.copy, self.other):
            for folder in (root, root / "objects"):
                with self.assertRaisesRegex(ValueError, "outside"):
                    transfer_folder(self.client, folder)
        self.assertEqual(transfer_folder(self.client, self.input), self.input.resolve())

    def test_marker_probe_never_opens_a_file_or_ignores_permission_errors(self):
        parent = self.root / "unrelated"
        parent.mkdir()
        marker = parent / "runkeep.id"
        marker.write_bytes(b"unknown contents")
        with patch.object(Path, "open", side_effect=AssertionError("Read a marker")):
            with self.assertRaisesRegex(ValueError, "outside"):
                self.client.restore(self.key, parent / "out")
        # The destination check resolves its parent before probing the marker.
        probed_marker = marker.resolve(strict=True)
        original = Path.lstat

        def denied(path, *args, **kwargs):
            if path == probed_marker:
                raise PermissionError("Marker status unavailable")
            return original(path, *args, **kwargs)

        with (
            patch.object(Path, "lstat", denied),
            self.assertRaisesRegex(PermissionError, "Marker status unavailable"),
        ):
            self.client.restore(self.key, parent / "out")
        self.assertEqual(list(parent.iterdir()), [marker])

    def test_run_contents_cannot_be_mistaken_for_preexisting_storage(self):
        # This is a producer's ordinary data. Some of its names resemble archive markers.
        folder = self.input / "objects"
        folder.mkdir()
        names = ["runkeep.id", "catalog.sqlite", "manifest.json", "objects/file", "last.log"]
        for name in names:
            (self.input / name).write_bytes(name.encode())
        plan, receipt = self.root / "two.plan", self.root / "two.receipt"
        preview = plan_run(
            self.client, self.input, plan, project="build", run="two", agent="tester", keep=names
        )
        saved = archive_run(self.client, self.input, plan, receipt, preview["plan_sha256"])
        out = self.root / "recreated"
        result = restore_run(self.client, receipt, out, saved["receipt_sha256"])
        self.assertEqual(result["verified_files"], len(names))
        self.assertEqual([(out / n).read_bytes() for n in names], [n.encode() for n in names])

    def test_existing_project_manifest_alone_does_not_make_a_backup(self):
        (self.root / "manifest.json").write_text("{}", encoding="utf-8")
        out = self.root / "restored"
        self.assertTrue(self.client.restore(self.key, out)["verified"])
        self.assertEqual(out.read_bytes(), b"reviewed")

    def test_cli_refuses_nested_recovery_without_creating_a_target(self):
        dest = self.other / "objects" / "rebuild"
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "runkeep_nas",
                "recover",
                self.copy,
                dest,
                "--sha256",
                self.digest,
            ],
            capture_output=True,
            check=False,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("outside", json.loads(proc.stderr)["error"])
        self.assertFalse(dest.exists())
        self.assertTrue(self.foreign.request("audit")["ok"])
