"""Verify a file before transfer, including zero-byte and failed restores."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runkeep_nas import staging
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run, restore_run
from runkeep_nas.store import initialize


class RecoveryAccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "closed"
        (self.source / "bundle/deep").mkdir(parents=True)
        self.files = {"bundle/deep/report.txt": b"checked", "bundle/empty.txt": b""}
        for name, content in self.files.items():
            (self.source / name).write_bytes(content)
        vault = self.root / "vault"
        self.client = Client(vault, expect=initialize(vault, reserve=0)["vault_id"])
        plan = self.root / "plan"
        self.receipt = self.root / "receipt"
        preview = plan_run(
            self.client,
            self.source,
            plan,
            project="build",
            run="test",
            agent="runner",
            keep=list(self.files),
        )
        run = archive_run(self.client, self.source, plan, self.receipt, preview["plan_sha256"])
        self.pin = run["receipt_sha256"]
        self.key = run["record_ids"][0]
        self.dest = self.root / "restored"

    def restore(self):
        return restore_run(self.client, self.receipt, self.dest, self.pin)

    def test_protected_outputs_and_shared_parents(self):
        self.assertEqual(self.restore()["verified_files"], 2)
        for folder in [self.dest, self.dest / "bundle", self.dest / "bundle/deep"]:
            staging.check_directory(folder, folder.stat())
        for name, content in self.files.items():
            final = self.dest / name
            self.assertEqual(final.read_bytes(), content)
            self.assertEqual(final.stat().st_nlink, 1)
            if os.name == "nt":
                from runkeep_nas import _windows

                _windows.check_file(final)
            else:
                self.assertEqual(final.stat().st_mode & 0o077, 0)
        self.assertFalse(list(self.root.rglob(".restore-*")))

    def test_refuse_unsafe_directory_before_transfer(self):
        with (
            patch.object(staging, "check_directory", side_effect=PermissionError("access")),
            patch.object(self.client, "_copy_verified") as transfer,
        ):
            with self.assertRaises(PermissionError):
                self.restore()
            transfer.assert_not_called()
        self.assertFalse(any(self.dest.iterdir()))

    def test_reject_a_preexisting_child_and_different_parent(self):
        tree = staging.RecoveryTree(self.dest)
        (self.dest / "other").mkdir()
        with self.assertRaises(FileExistsError):
            tree.target("other/readme")
        for relative in ("../unrelated", str(self.root / "outside")):
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                tree.target(relative)
        old = self.root / "old"
        self.dest.rename(old)
        self.dest.mkdir()
        with self.assertRaisesRegex(ValueError, "replaced"):
            tree.target("inside.txt")

    def test_failed_direct_copy_cannot_publish_partial_bytes(self):
        def interrupt(key, out):
            out.write(b"partial")
            raise RuntimeError("test interruption")

        with patch.object(self.client, "_copy_verified", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "interruption"):
                self.client.restore(self.key, self.dest)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".restore-*")))

    def test_temporary_name_collision_preserves_the_existing_file(self):
        occupied = self.root / ".restore-fixed"
        occupied.write_bytes(b"existing")
        with (
            patch.object(staging.secrets, "token_hex", return_value="fixed"),
            self.assertRaises(FileExistsError),
        ):
            self.client.restore(self.key, self.dest)
        self.assertEqual(occupied.read_bytes(), b"existing")
        self.assertFalse(self.dest.exists())

    @unittest.skipUnless(os.name == "nt", "Windows descriptors")
    def test_failed_final_permission_check_does_not_publish(self):
        from runkeep_nas import _windows

        with (
            patch.object(_windows, "check_file", side_effect=[None, PermissionError("changed")]),
            self.assertRaises(PermissionError),
        ):
            self.client.restore(self.key, self.dest)
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".restore-*")))

    @unittest.skipUnless(os.name == "nt", "Windows descriptors")
    def test_actual_file_access_before_copy_and_after_hard_link(self):
        from runkeep_nas import _windows

        original = self.client._copy_verified

        def inspect(key, out):
            (stage,) = self.root.glob(".restore-*")
            self.assertEqual(stage.stat().st_size, 0)
            _windows.check_file(stage)
            return original(key, out)

        with patch.object(self.client, "_copy_verified", side_effect=inspect):
            self.client.restore(self.key, self.dest)
        _windows.check_file(self.dest)
        with self.assertRaises(FileExistsError):
            _windows.open_new(self.dest)

    @unittest.skipUnless(os.name == "nt", "Windows descriptors")
    def test_reject_unverified_file_before_any_bytes(self):
        from runkeep_nas import _windows

        with (
            patch.object(_windows, "check_file", side_effect=PermissionError("access")),
            patch.object(self.client, "_copy_verified") as transfer,
        ):
            with self.assertRaises(PermissionError):
                self.client.restore(self.key, self.dest)
            transfer.assert_not_called()
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.glob(".restore-*")))

    @unittest.skipUnless(os.name == "nt", "Windows descriptors")
    def test_legacy_directory_is_not_remediated_in_place(self):
        from runkeep_nas import _windows

        self.dest.mkdir(mode=0o700)
        with self.assertRaises(PermissionError):
            _windows.check_directory(self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
