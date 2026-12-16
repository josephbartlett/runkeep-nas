"""Abrupt process exit is different from a Python exception that runs finally blocks."""

import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from runkeep_nas.client import Client
from runkeep_nas.store import initialize

WORKER = """
import os, sys
from pathlib import Path
from runkeep_nas import store
from runkeep_nas.client import Client

folder, point = Path(sys.argv[1]), sys.argv[2]
c = Client(folder / "vault")
def abort(*args):
    os._exit(71)
def partial(source, out, size):
    out.write(source.read(1024))
    out.flush()
    os.fsync(out.fileno())
    abort()
if point == "stream":
    store.transfer = partial
elif point == "installed":
    c.store.verify_blob = abort
elif point == "committed":
    # Simulate losing the acknowledgement after the database commit.
    import runkeep_nas.client
    runkeep_nas.client.check_receipt = abort
c.put(folder/"capture.bin", project="shop",run="1",agent="worker")
raise RuntimeError("Unexpected success")
"""


class DurabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.vault = self.folder / "vault"
        self.identity = initialize(self.vault, reserve=0)["vault_id"]
        self.path = self.folder / "capture.bin"
        self.path.write_bytes(bytes(range(256)) * 1024)
        self.body = hashlib.sha256(self.path.read_bytes()).hexdigest()
        self.options = dict(project="shop", run="1", agent="worker")

    def crash(self, point):
        p = subprocess.run(
            [sys.executable, "-B", "-c", WORKER, str(self.folder), point],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(p.returncode, 71, p.stderr)
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), self.body)
        return Client(self.vault, expect=self.identity)

    def test_abrupt_exit_during_stream_preserves_auditable_stage(self):
        c = self.crash("stream")
        self.assertEqual(c.request("stats")["records"], 0)
        audit = c.request("audit")
        self.assertFalse(audit["ok"])
        self.assertEqual(len(audit["staging"]), 1)
        stage = self.vault / "objects" / audit["staging"][0]
        self.assertEqual(stage.stat().st_size, 1024)
        row = c.put(self.path, **self.options)
        self.assertFalse(row["replayed"])
        self.assertEqual(c.request("audit")["staging"], [stage.name])
        self.assertEqual(c.verify(row["record"]["id"])["sha256"], self.body)

    def test_installed_bytes_reconciled_by_ordinary_retry(self):
        c = self.crash("installed")
        self.assertEqual(c.request("audit")["unreferenced"], [self.body])
        self.assertEqual(c.request("stats")["records"], 0)
        retry = c.put(self.path, **self.options)
        self.assertTrue(retry["deduplicated"])
        self.assertFalse(retry["replayed"])
        self.assertTrue(c.request("audit")["ok"])

    def test_lost_acknowledgement_does_not_duplicate_a_record(self):
        c = self.crash("committed")
        self.assertEqual(c.request("stats")["records"], 1)
        retry = c.put(self.path, **self.options)
        self.assertTrue(retry["replayed"])
        self.assertEqual(c.request("stats")["records"], 1)
        self.assertTrue(c.request("audit")["ok"])

    def test_object_link_outside_vault_must_not_pass_audit(self):
        c = Client(self.vault)
        record = c.put(self.path, **self.options)["record"]
        os.link(c.store.path(self.body), self.folder / "outside")
        self.assertFalse(c.request("audit")["ok"])
        with self.assertRaises(ValueError):
            c.restore(record["id"], self.folder / "restored")

    def test_invalid_retention_fields_are_not_coerced_or_backed_up(self):
        c = Client(self.vault)
        c.put(self.path, **self.options)
        for column, value in (("created", -1), ("pinned", 2)):
            with self.subTest(column=column):
                with c.store.session(write=True) as con:
                    con.execute("UPDATE evidence SET created=1, pinned=0")
                    con.execute(f"UPDATE evidence SET {column}=?", (value,))
                self.assertFalse(c.request("audit")["ok"])
                with self.assertRaises(ValueError):
                    c.request("plan")

    def test_invalid_reserve_or_duplicate_configuration_stops_admission(self):
        c = Client(self.vault)
        for update in ("UPDATE config SET reserve=-1", "INSERT INTO config SELECT * FROM config"):
            with self.subTest(change=update):
                con = sqlite3.connect(self.vault / "catalog.sqlite")
                try:
                    con.execute("UPDATE config SET reserve=0")
                    con.execute(update)
                    con.commit()
                finally:
                    con.close()
                with self.assertRaises(ValueError):
                    c.put(self.path, **self.options)
