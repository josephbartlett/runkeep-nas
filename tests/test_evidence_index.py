"""Pinned discovery across runs without scanning a workspace or opening a vault."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from runkeep_nas.access import EvidenceIndex
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault = self.base / "vault"
        initialize(self.vault, reserve=0)
        self.client = Client(self.vault)
        self.source = self.base / "source"
        self.source.mkdir()
        self.path = "measurements.csv"
        self.pins = [self.seal("run-1", 1), self.seal("run-2", 2)]

    def seal(self, run, value):
        suffix = f"{run}-{value}"
        (self.source / self.path).write_text(str(value), encoding="utf-8")
        plan, receipt = self.base / f"plan-{suffix}", self.base / f"run-{suffix}"
        pin = plan_run(
            self.client,
            self.source,
            plan,
            project="sensors",
            run=run,
            agent="collector",
            keep=[self.path],
        )["plan_sha256"]
        result = archive_run(self.client, self.source, plan, receipt, pin)
        return receipt, result["receipt_sha256"]

    def test_discover_exact_binding_then_use_after_source_is_gone(self):
        index = EvidenceIndex(self.pins)
        self.assertEqual(len(index.find(project="sensors")), 2)
        self.assertEqual(len(index.find(path=self.path)), 2)
        self.assertEqual(index.find(project="Sensors"), [])
        self.assertEqual(index.find(run="run-1", path="other.csv"), [])
        ref = index.one(project="sensors", run="run-1", path=self.path)
        self.assertEqual(ref.receipt, self.pins[0][0])
        (self.source / self.path).unlink()
        self.source.rmdir()
        with ref.open(connect=lambda: self.client, scratch=self.base, reserve_bytes=0) as view:
            self.assertEqual(view.path.read_text("utf-8"), "1")
            self.assertEqual(view.access, "recovered")
            self.assertEqual(view.files[0].record_id, ref.record_id)
        self.assertFalse(view.root.exists())

    def test_ambiguous_scope_and_unknown_inputs_never_choose_a_candidate(self):
        index = EvidenceIndex(self.pins + [self.seal("run-1", 3)])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            index.one(project="sensors", run="run-1", path=self.path)
        with self.assertRaisesRegex(ValueError, "No matching"):
            index.one(project="sensors", run="unknown", path=self.path)
        with self.assertRaises(ValueError):
            index.find()
        with self.assertRaises(ValueError):
            index.find(path="../foreign")
        with self.assertRaises(ValueError):
            EvidenceIndex(self.pins + [self.pins[0]])
        with self.assertRaises(ValueError):
            EvidenceIndex(self.pins * 100)
        with self.assertRaises(ValueError):
            EvidenceIndex([*self.pins, (self.pins[0][0], "0" * 64)])

    def test_reopen_rechecks_receipt_even_when_a_local_file_matches(self):
        ref = EvidenceIndex(self.pins).one(project="sensors", run="run-2", path=self.path)
        ref.receipt.write_bytes(self.pins[0][0].read_bytes())
        connect = Mock()
        with self.assertRaises(ValueError), ref.open(source=self.source, connect=connect):
            self.fail("receipt swap")
        connect.assert_not_called()

    def test_locate_cli_is_offline_and_does_not_print_notes(self):
        args = [sys.executable, "-B", "-m", "runkeep_nas", "locate", "--run", "run-2"]
        for path, pin in reversed(self.pins):
            args.extend(["--receipt", path, pin])
        result = subprocess.run(
            args,
            env={**os.environ, "RUNKEEP_VAULT": str(self.base / "unavailable")},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data["count"], 1)
        item = data["matches"][0]
        self.assertEqual(item["project"], "sensors")
        self.assertEqual(item["path"], self.path)
        self.assertEqual(item["receipt_sha256"], self.pins[1][1])
        self.assertNotIn("note", item)
        self.assertNotIn("access", item)
