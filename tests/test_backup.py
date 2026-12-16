"""Restoring a backup must reproduce the evidence, including mutable holds and archive time."""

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
from runkeep_nas.store import initialize


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "archive"
        initialize(self.root, reserve=128)
        self.source = Client(self.root)
        self.snapshot = self.base / "snapshot"
        self.recovered = self.base / "recovered"

    def seed(self):
        path = self.base / "run.log"
        path.write_bytes(b"semaphore threshold crossed")
        opts = dict(project="service", agent="tester", retention="scratch", index_text=True)
        with patch("runkeep_nas.store.time.time", return_value=1000000):
            log = self.source.put(path, run="1", **opts)["record"]
            retry = self.source.put(path, run="2", **opts)["record"]
            path.write_bytes(b"")
            report = self.source.put(path, run="2", parents=[log["id"]], **opts)["record"]
        self.source.request("pin", id=report["id"])
        return log, retry, report

    def test_recover_retains_identity_of_records_age_holds_order_and_index(self):
        log, retry, report = self.seed()
        with patch.object(self.source, "restore", wraps=self.source.restore) as fetch:
            receipt = backup(self.source, self.snapshot)
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual((receipt["records"], receipt["objects"]), (3, 2))
        pin = receipt["manifest_sha256"]
        self.assertEqual(
            pin, hashlib.sha256((self.snapshot / "manifest.json").read_bytes()).hexdigest()
        )
        self.assertEqual(check_backup(self.snapshot, pin), receipt)
        result = recover(self.snapshot, self.recovered, pin)
        self.assertNotEqual(result["vault_id"], self.source.identity)
        new = Client(self.recovered, expect=result["vault_id"])
        self.assertEqual(new.request("stats")["reserve_bytes"], 128)
        self.assertEqual(new.request("find"), self.source.request("find"))
        self.assertEqual(
            new.request("find", query="semaphore"), self.source.request("find", query="semaphore")
        )
        for record in (log, retry, report):
            self.assertEqual(
                new.request("show", id=record["id"]), self.source.request("show", id=record["id"])
            )
        holds = new.request("plan")["held"]
        self.assertEqual(
            holds, {report["id"]: "Pinned", log["id"]: "Required by retained evidence"}
        )
        self.assertTrue(new.restore(log["id"], self.base / "restored.log")["verified"])
        self.assertTrue(new.request("audit")["ok"])

    def test_bad_digest_changed_payload_and_extra_files_stop_before_creation(self):
        log, _, _ = self.seed()
        pin = backup(self.source, self.snapshot)["manifest_sha256"]
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            recover(self.snapshot, self.recovered, "0" * 64)
        rogue = self.snapshot / "extra"
        rogue.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "Unexpected backup contents"):
            check_backup(self.snapshot, pin)
        rogue.unlink()
        obj = self.snapshot / "objects" / log["sha256"]
        obj.write_bytes(b"!" * log["size"])
        with self.assertRaisesRegex(ValueError, "object digest"):
            recover(self.snapshot, self.recovered, pin)
        obj.unlink()
        with self.assertRaisesRegex(ValueError, "inventory"):
            check_backup(self.snapshot, pin)
        self.assertFalse(self.recovered.exists())

    def test_external_digest_does_not_allow_malformed_metadata_or_aliases(self):
        self.seed()
        pin = backup(self.source, self.snapshot)["manifest_sha256"]
        manifest = self.snapshot / "manifest.json"
        link = self.base / "alias"
        os.link(manifest, link)
        with self.assertRaisesRegex(ValueError, "unlinked"):
            check_backup(self.snapshot, pin)
        link.unlink()
        original = manifest.read_bytes()

        def rejected(body):
            manifest.write_bytes(body)
            fingerprint = hashlib.sha256(body).hexdigest()
            with self.assertRaises(ValueError):
                recover(self.snapshot, self.recovered, fingerprint)
            self.assertFalse(self.recovered.exists())

        rejected(b'{"vault_id":"extra",' + original[1:])
        for key, value in [
            ("created", True),
            ("pinned", 1),
            ("created", -1),
            ("size", 1.5),
            ("sha256", "../escape"),
        ]:
            data = json.loads(original)
            data["records"][0][key] = value
            rejected(json.dumps(data).encode())
        data = json.loads(original)
        rejected(json.dumps(dict(data, records=data["records"][::-1])).encode())
        rejected(json.dumps(dict(data, records=data["records"] * 2)).encode())

    def test_partial_backup_has_no_completion_manifest_and_never_overwrites(self):
        self.seed()
        fetch = self.source.restore

        def interrupt(key, path):
            if any(path.parent.iterdir()):
                raise OSError("Disconnected")
            return fetch(key, path)

        with (
            patch.object(self.source, "restore", side_effect=interrupt),
            self.assertRaisesRegex(OSError, "Disconnected"),
        ):
            backup(self.source, self.snapshot)
        self.assertFalse((self.snapshot / "manifest.json").exists())
        self.assertEqual(len(list((self.snapshot / "objects").iterdir())), 1)
        with self.assertRaises(FileExistsError):
            backup(self.source, self.snapshot)
        self.assertTrue(self.source.request("audit")["ok"])

    def test_mutable_pin_change_invalidates_in_flight_inventory(self):
        _, retry, _ = self.seed()
        restore = self.source.restore

        def changed(key, path):
            self.source.request("pin", id=retry["id"])
            return restore(key, path)

        with (
            patch.object(self.source, "restore", side_effect=changed),
            self.assertRaisesRegex(ValueError, "changed during backup"),
        ):
            backup(self.source, self.snapshot)
        self.assertFalse((self.snapshot / "manifest.json").exists())

    def test_nested_alias_never_writes_through_an_ancestor_link(self):
        alias, folder = self.base / "alias", self.base / "actual"
        (folder / "child").mkdir(parents=True)
        try:
            alias.symlink_to(folder, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                raise
            subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(folder)],
                capture_output=True,
                check=True,
            )
        with self.assertRaisesRegex(ValueError, "unlinked"):
            backup(self.source, alias / "child" / "backup")
        self.assertEqual(list((folder / "child").iterdir()), [])

    def test_unclean_source_nested_paths_and_capacity_refuse(self):
        self.seed()
        with self.assertRaisesRegex(ValueError, "outside"):
            backup(self.source, self.root / "new")
        with self.assertRaisesRegex(ValueError, "space"):
            backup(self.source, self.snapshot, reserve=2**62)
        self.assertFalse(self.snapshot.exists())
        stray = self.root / "objects" / ".part-sample"
        stray.write_bytes(b"partial")
        with self.assertRaisesRegex(ValueError, "audit"):
            backup(self.source, self.snapshot)
        self.assertEqual(stray.read_bytes(), b"partial")
        self.assertFalse(self.snapshot.exists())

    def test_recovery_never_uses_an_existing_folder_or_an_incomplete_backup(self):
        self.seed()
        pin = backup(self.source, self.snapshot)["manifest_sha256"]
        self.recovered.mkdir()
        with self.assertRaises(FileExistsError):
            recover(self.snapshot, self.recovered, pin)
        with self.assertRaisesRegex(ValueError, "outside"):
            recover(self.snapshot, self.snapshot / "recovery", pin)
        with (
            patch("runkeep_nas.store.Store.put", side_effect=OSError("out of space")),
            self.assertRaises(OSError),
        ):
            recover(self.snapshot, self.base / "interrupted", pin)
        self.assertFalse((self.base / "interrupted/runkeep.id").exists())
        self.assertTrue(check_backup(self.snapshot, pin)["ok"])

    def test_more_than_one_page_and_empty_backup(self):
        for size in (0, 201):
            if size:
                p = self.base / "one.txt"
                p.write_bytes(b"one")
                for i in range(size):
                    self.source.put(p, project="test", run=str(i), agent="tester")
            path = self.base / f"backup-{size}"
            receipt = backup(self.source, path, reserve=0)
            self.assertEqual(receipt["records"], size)
            self.assertEqual(receipt["objects"], int(bool(size)))
            self.assertEqual(check_backup(path, receipt["manifest_sha256"]), receipt)

    def test_cli_and_read_only_gateway_round_trip(self):
        self.seed()
        cli = [sys.executable, "-B", "-m", "runkeep_nas"]
        target = ["--vault", str(self.root), "--expect", self.source.identity]
        remote = Client(ssh="example", expect=self.source.identity)
        mount = next(p for p in self.root.resolve().parents if os.path.ismount(p))
        remote.command = [*cli, *target, "--mount", str(mount), "gateway", "--read-only"]
        receipt = backup(remote, self.snapshot)
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNKEEP_")}

        def command(*args, extra=None):
            return json.loads(subprocess.check_output([*cli, *args], env={**env, **(extra or {})}))

        compare = command(*target, "backup", self.base / "other")
        self.assertEqual(compare, receipt)
        self.assertEqual(
            command("check-backup", self.snapshot, "--sha256", receipt["manifest_sha256"]), receipt
        )
        result = command(
            "recover",
            self.snapshot,
            self.recovered,
            "--sha256",
            receipt["manifest_sha256"],
            extra={"RUNKEEP_SSH": "unused"},
        )
        self.assertEqual(result["source_vault_id"], self.source.identity)
        self.assertEqual(result["objects"], 2)
