"""Trace provenance through records without fetching any underlying evidence."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runkeep_nas.client import Client
from runkeep_nas.store import initialize
from runkeep_nas.trace import trace


class TraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        initialize(self.home / "vault", reserve=0)
        self.client = Client(self.home / "vault")

        def put(name, *parents):
            p = self.home / name
            p.write_bytes(b"private original")
            return self.client.put(p, project="example", run="1", agent="tester", parents=parents)[
                "record"
            ]["id"]

        self.first = put("raw.bin")
        self.left = put("left.log", self.first)
        self.right = put("right.log", self.first)
        self.report = put("summary.md", self.left, self.right)
        self.other = put("unrelated.md", self.first)

    def test_shared_ancestor_is_checked_once_and_descendants_are_excluded(self):
        with (
            patch.object(self.client, "restore", side_effect=AssertionError("No file access")),
            patch.object(self.client, "read_note", side_effect=AssertionError("No file access")),
            patch.object(self.client.store, "show", wraps=self.client.store.show) as calls,
        ):
            result = trace(self.client, self.report)
        self.assertEqual(calls.call_count, 4)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["sources"], [self.first])
        self.assertEqual(result["issues"], [])
        self.assertEqual(
            [r["id"] for r in result["records"]],
            [self.report, *sorted([self.left, self.right]), self.first],
        )
        self.assertNotIn(self.other, str(result))
        self.assertNotIn("private original", str(result))

    def test_limit_or_missing_record_never_masquerades_as_complete(self):
        for limit in (0, True, 65):
            with self.assertRaises(ValueError):
                trace(self.client, self.report, limit=limit)
        partial = trace(self.client, self.report, limit=3)
        self.assertEqual(partial["status"], "incomplete")
        self.assertEqual(partial["issues"], [{"id": self.first, "reason": "limit"}])
        with self.client.store.session(write=True) as con:
            con.execute("DELETE FROM links WHERE child=? AND parent=?", (self.right, self.first))
        problem = trace(self.client, self.report)
        self.assertEqual(problem["status"], "incomplete")
        self.assertEqual(
            problem["issues"], [{"id": self.first, "child": self.right, "reason": "missing_link"}]
        )
        missing = trace(self.client, "0" * 32)
        self.assertEqual(missing["issues"], [{"id": "0" * 32, "reason": "missing_record"}])
        self.assertEqual(missing["status"], "incomplete")
        self.assertFalse(missing["records"])

    def test_invalid_record_or_transport_error_is_not_a_missing_source(self):
        with (
            patch.object(self.client.store, "show", side_effect=TimeoutError("offline")),
            self.assertRaises(TimeoutError),
        ):
            trace(self.client, self.report)
        with self.client.store.session(write=True) as con:
            con.execute("UPDATE evidence SET size=size+1 WHERE id=?", (self.left,))
        with self.assertRaisesRegex(ValueError, "identity"):
            trace(self.client, self.report)
