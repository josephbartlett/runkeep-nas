"""A consumer requests exact evidence, regardless of whether the originals are present."""

import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from runkeep_nas.access import open_evidence
from runkeep_nas.backup import backup, recover
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.source, self.scratch = base / "source", base / "scratch"
        self.scratch.mkdir()
        self.vault = base / "vault"
        initialize(self.vault, reserve=0)
        self.client = Client(self.vault)
        self.main, self.twin, self.sidecar = "a/data.csv", "b/data.csv", "a/meta.json"
        self.files = {
            self.main: b"x,y\n1,2\n",
            self.twin: b"x,y\n1,2\n",
            self.sidecar: b'{"unit":"m"}',
            "large.bin": bytes(8192),
        }
        for name, data in self.files.items():
            path = self.source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
        self.receipt = base / "receipt.json"
        plan = base / "plan.json"
        pin = plan_run(
            self.client,
            self.source,
            plan,
            project="lab",
            run="r2",
            agent="collector",
            keep=list(self.files),
        )["plan_sha256"]
        archived = archive_run(self.client, self.source, plan, self.receipt, pin)
        self.pin = archived["receipt_sha256"]
        self.connect = Mock(return_value=self.client)
        self.options = dict(
            source=self.source,
            scratch=self.scratch,
            connect=self.connect,
            reserve_bytes=0,
            companions=[self.sidecar],
        )
        self.size = len(self.files[self.main]) + len(self.files[self.sidecar])

    def access(self, **options):
        return open_evidence(self.receipt, self.pin, self.main, **(self.options | options))

    def assert_empty(self):
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_local_has_no_archive_or_scratch_dependency(self):
        self.scratch.rmdir()
        with self.access(max_bytes=self.size) as view:
            self.assertEqual(view.access, "local")
            self.assertEqual(view.root, self.source)
            self.assertEqual(view.path, self.source / self.main)
            self.assertEqual(view.file(self.sidecar).read_bytes(), self.files[self.sidecar])
            with self.assertRaises(ValueError):
                view.file(self.twin)
            self.assertFalse(view.temporary)
        self.connect.assert_not_called()
        self.assertTrue(view.path.is_file())
        self.assertFalse(self.scratch.exists())

    def test_one_missing_member_recovers_the_exact_pair_as_a_unit(self):
        (self.source / self.sidecar).unlink()
        with self.access(max_bytes=self.size) as view:
            self.assertEqual(view.access, "recovered")
            self.assertTrue(view.temporary)
            self.assertEqual(view.root.parent, self.scratch)
            self.assertEqual(view.path.read_bytes(), self.files[self.main])
            self.assertEqual(view.path, view.root / self.main)
            self.assertEqual(view.file(self.sidecar), view.root / self.sidecar)
            self.assertEqual(view.file(self.sidecar).read_bytes(), self.files[self.sidecar])
            self.assertFalse((view.root / self.twin).exists())
            self.assertFalse((view.root / "large.bin").exists())
            self.assertEqual(view.as_dict()["verified_bytes"], self.size)
        self.assert_empty()
        self.assertFalse((self.source / self.sidecar).exists())
        self.assertEqual((self.source / self.main).read_bytes(), self.files[self.main])

    def test_damage_is_not_absence_even_if_another_member_is_missing(self):
        (self.source / self.main).unlink()
        (self.source / self.sidecar).write_bytes(b"!" * len(self.files[self.sidecar]))
        with self.assertRaises(ValueError), self.access():
            self.fail("damaged input accepted")
        self.connect.assert_not_called()
        self.assert_empty()

    def test_archive_only_and_duplicate_record_ids_preserve_both_paths(self):
        (self.source / self.main).write_bytes(b"untrusted")
        with self.access(source=None, companions=[self.twin]) as view:
            result = view.as_dict()
            self.assertEqual(result["receipt_sha256"], self.pin)
            a, b = result["files"]
            self.assertEqual(a["record_id"], b["record_id"])
            self.assertEqual([a["path"], b["path"]], [self.main, self.twin])
            self.assertEqual(view.path.read_bytes(), self.files[self.main])
            self.assertFalse(view.path.samefile(view.file(self.twin)))
        self.assert_empty()

    def test_refuse_before_fetch_or_output(self):
        for options in [
            {"companions": ["a/absent"]},
            {"companions": [self.main]},
            {"companions": ["A/data.csv"]},
            {"companions": ["../data.csv"]},
            {"companions": self.sidecar},
            {"max_bytes": self.size - 1},
            {"max_bytes": True},
            {"reserve_bytes": -1},
            {"record_id": "0" * 32},
        ]:
            with (
                self.subTest(options=options),
                self.assertRaises(ValueError),
                self.access(source=None, **options),
            ):
                self.fail("invalid request accepted")
        with (
            self.assertRaises(ValueError),
            open_evidence(self.receipt, "0" * 64, self.main, **self.options),
        ):
            self.fail("invalid pin accepted")
        self.connect.assert_not_called()
        self.assert_empty()

    def test_missing_or_changed_local_root_is_an_explicit_decision(self):
        with self.assertRaises(FileNotFoundError), self.access(source=self.source / "gone"):
            self.fail("unexpected root")
        self.connect.assert_not_called()
        (self.source / self.main).unlink()
        with self.assertRaises(ValueError), self.access(connect=None):
            self.fail("implicit connection")
        with self.assertRaises(ValueError), self.access(scratch=None):
            self.fail("implicit temporary path")
        with self.assertRaises(ValueError), self.access(scratch=self.source):
            self.fail("recovery into source")
        with self.assertRaises(ValueError), self.access(scratch=self.vault):
            self.fail("recovery into vault")
        self.assert_empty()

    def test_local_alias_is_never_a_miss(self):
        local = self.source / self.main
        local.unlink()
        os.link(self.source / self.twin, local)
        with self.assertRaises(ValueError), self.access():
            self.fail("hard link")
        self.connect.assert_not_called()
        self.assert_empty()

    def test_budget_counts_paths_not_objects_before_connecting(self):
        size = len(self.files[self.main])
        with (
            self.assertRaises(ValueError),
            self.access(companions=[self.twin], max_bytes=size, source=None),
        ):
            self.fail("duplicate payloads charged once")
        with patch("runkeep_nas.access.disk_usage") as usage:
            usage.return_value.free = 1024 + self.size - 1
            with self.assertRaises(ValueError), self.access(source=None, reserve_bytes=1024):
                self.fail("capacity estimate ignored")
        self.connect.assert_not_called()
        self.assert_empty()

    def test_wrong_vault_locked_gateway_corruption_and_caller_error(self):
        other = self.scratch.parent / "other"
        initialize(other, reserve=0)
        with self.assertRaises(ValueError), self.access(source=None, connect=lambda: Client(other)):
            self.fail("wrong vault")
        self.assert_empty()
        self.connect.side_effect = PermissionError("locked")
        with self.assertRaises(PermissionError), self.access(source=None):
            self.fail("locked vault")
        self.connect.side_effect = None
        with self.assertRaisesRegex(RuntimeError, "consumer"), self.access(source=None):
            raise RuntimeError("consumer")
        self.assert_empty()
        with self.access() as view:
            digest = view.as_dict()["files"][1]["sha256"]
        self.client.store.path(digest).write_bytes(b"!" * len(self.files[self.sidecar]))
        with self.assertRaises(ValueError), self.access(source=None):
            self.fail("local fallback hid archive corruption")
        self.assert_empty()

    def test_interrupt_mid_pair_discards_only_new_outputs(self):
        restore = self.client._copy_verified

        def interrupt(key, out, **kwargs):
            if list(self.scratch.glob("*/a/data.csv")):
                out.write(b"partial")
                raise InterruptedError("cancelled")
            return restore(key, out, **kwargs)

        with patch.object(self.client, "_copy_verified", side_effect=interrupt):
            with self.assertRaises(InterruptedError), self.access(source=None):
                self.fail("incomplete restore")
        self.assert_empty()

    def test_unexpected_files_and_replacements_survive_cleanup(self):
        for replace in (False, True):
            with self.subTest(replace=replace), self.assertRaisesRegex(RuntimeError, "cleanup"):
                with self.access(source=None) as view:
                    extra = view.root / "unexpected"
                    extra.write_bytes(b"owned by reader")
                    if replace:
                        extra.replace(view.path)
                        extra = view.path
            self.assertEqual(extra.read_bytes(), b"owned by reader")

    def test_a_real_reader_opens_only_the_recovered_pair(self):
        real_open = io.open
        opened = []

        def observed(filename, *args, **kwargs):
            if isinstance(filename, os.PathLike | str):
                path = Path(filename)
                if path.is_relative_to(self.source):
                    self.fail("unexpected local fallback")
                if path.is_relative_to(self.scratch) and path.name in ("data.csv", "meta.json"):
                    opened.append(path)
            return real_open(filename, *args, **kwargs)

        with (
            patch("io.open", side_effect=observed),
            patch.object(self.client, "_copy_verified", wraps=self.client._copy_verified) as copy,
            self.access(source=None) as view,
        ):
            with view.path.open(encoding="utf-8", newline="") as f:
                rows = list(csv.DictReader(f))
            unit = json.loads(view.file(self.sidecar).read_bytes())["unit"]
            self.assertEqual((rows[0]["y"], unit), ("2", "m"))
            self.assertEqual(opened, [view.path, view.file(self.sidecar)])
            self.assertEqual(
                [x.args[0] for x in copy.call_args_list], [item.record_id for item in view.files]
            )
        self.assert_empty()

    def test_source_grows_or_vault_pin_disagrees_before_local_hit(self):
        with self.assertRaisesRegex(ValueError, "Vault ID"), self.access(expected_vault="f" * 32):
            self.fail("ignored vault pin")
        (self.source / self.main).write_bytes(b"much larger" * 100)
        with self.assertRaisesRegex(ValueError, "size"), self.access():
            self.fail("unexpected size")
        self.connect.assert_not_called()

    def test_capacity_drop_between_members_rolls_back_even_in_retained_mode(self):
        enough = Mock(free=16 * 1024**2)
        dest = self.scratch / "kept"
        with (
            patch("runkeep_nas.access.disk_usage", side_effect=[enough, enough, Mock(free=0)]),
            patch.object(self.client, "_copy_verified", wraps=self.client._copy_verified) as copy,
            self.assertRaisesRegex(ValueError, "space"),
            self.access(source=None, destination=dest, scratch=None),
        ):
            self.fail("capacity drop ignored")
        self.assertEqual(copy.call_count, 1)
        self.assert_empty()

    def test_final_write_cannot_hand_back_a_volume_below_the_floor(self):
        enough = Mock(free=16 * 1024**2)
        with (
            patch("runkeep_nas.access.disk_usage", side_effect=[enough, enough, Mock(free=99)]),
            self.assertRaisesRegex(ValueError, "reserve"),
            self.access(source=None, companions=[], reserve_bytes=100),
        ):
            self.fail("handed off a recovery below the reserve")
        self.assert_empty()

    def test_replaced_parent_is_not_followed_on_cleanup(self):
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            with self.access(source=None) as view:
                parent = view.path.parent
                parent.rename(view.root / "old")
                parent.mkdir()
                view.path.write_bytes(b"replacement")
        self.assertEqual(view.path.read_bytes(), b"replacement")
        self.assertEqual((view.root / "old" / "data.csv").read_bytes(), self.files[self.main])

    def test_incomplete_or_stale_transfer_never_reaches_reader(self):
        restore = self.client._restore_file

        def swap(key, dest, **kwargs):
            result = restore(key, dest, **kwargs)
            if dest.name == "meta.json":
                (dest.parent / "data.csv").write_bytes(b"replacement")
            return result

        with (
            patch.object(self.client, "_restore_file", side_effect=swap),
            self.assertRaisesRegex(RuntimeError, "cleanup"),
            self.access(source=None),
        ):
            self.fail("unverified paths reached consumer")
        self.assertEqual(next(self.scratch.glob("*/a/data.csv")).read_bytes(), b"replacement")

    def test_gateway_still_rejects_a_wrong_mount(self):
        with self.assertRaisesRegex(ValueError, "mount"):
            Client(self.vault, expect=self.client.identity, mount=self.scratch)
        if self.vault.stat().st_dev != Path(self.vault.anchor).stat().st_dev:
            with self.assertRaisesRegex(ValueError, "mount"):
                Client(self.vault, expect=self.client.identity, mount=self.vault.anchor)

    def test_protocol_reader_uses_only_the_requested_objects(self):
        # Substitute a disposable stdio process for SSH. No live endpoint.
        reader = Client(ssh="archive", expect=self.client.identity)
        reader.command = [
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
            "--read-only",
        ]
        with self.access(source=None, connect=lambda: reader) as view:
            self.assertEqual(view.access, "recovered")
            self.assertEqual(view.path.read_bytes(), self.files[self.main])
            self.assertEqual(view.file(self.sidecar).read_bytes(), self.files[self.sidecar])
            self.assertEqual(len(view.files), 2)
        self.assert_empty()

    def test_rebuilt_vault_is_an_explicit_archive_only_choice(self):
        base = self.scratch.parent
        saved = backup(self.client, base / "backup", reserve=0)
        second = base / "rebuilt"
        rebuilt = recover(base / "backup", second, saved["manifest_sha256"])
        client = Client(second, expect=rebuilt["vault_id"])
        options = dict(
            connect=lambda: client,
            expected_vault=client.identity,
            recovered_from=self.client.identity,
        )
        for override in [
            {},
            {"source": None, "expected_vault": None},
            {"source": None, "recovered_from": "0" * 32},
            {"source": None, "expected_vault": self.client.identity},
            {"source": None, "connect": self.connect},
        ]:
            with (
                self.subTest(override=override),
                self.assertRaises(ValueError),
                self.access(**(options | override)),
            ):
                self.fail("ambiguous or incorrect recovery binding")
        with self.access(source=None, **options) as view:
            self.assertEqual(view.vault_id, client.identity)
            self.assertEqual(view.original_vault_id, self.client.identity)
            self.assertEqual(view.file(self.sidecar).read_bytes(), self.files[self.sidecar])
        self.assert_empty()

    def test_resolve_command_returns_persistent_paths_and_refuses_overwrite(self):
        dest = self.scratch / "result"

        def run(*flags):
            return subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "runkeep_nas",
                    "--vault",
                    self.vault,
                    "resolve",
                    self.receipt,
                    self.main,
                    "--sha256",
                    self.pin,
                    "--companion",
                    self.sidecar,
                    "--destination",
                    dest,
                    *flags,
                ],
                text=True,
                capture_output=True,
                check=False,
            )

        local = run("--source", self.source)
        self.assertEqual(local.returncode, 0, local.stderr)
        self.assertEqual(json.loads(local.stdout)["access"], "local")
        self.assertFalse(dest.exists())
        restored = run("--archive-only")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        result = json.loads(restored.stdout)
        self.assertEqual(result["access"], "recovered")
        self.assertFalse(result["temporary"])
        self.assertEqual(Path(result["root"]), dest)
        self.assertEqual((dest / self.main).read_bytes(), self.files[self.main])
        self.assertEqual((dest / self.sidecar).read_bytes(), self.files[self.sidecar])
        self.assertNotEqual(run("--archive-only").returncode, 0)
