"""Interpretations can change while their source and earlier reading remain addressable."""

import json
import tempfile
import unittest
from pathlib import Path

from examples.revised_finding import run
from runkeep_nas.backup import backup, recover
from runkeep_nas.client import Client
from runkeep_nas.trace import trace


class RevisionTests(unittest.TestCase):
    def test_rebuild_preserves_two_readings_and_the_reason_for_the_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ids = run(root)
            original = Client(root / "vault", expect=ids["vault"])
            manifest = backup(original, root / "copy", reserve=0)
            fresh = recover(root / "copy", root / "fresh", manifest["manifest_sha256"])
            reader = Client(root / "fresh", expect=fresh["vault_id"])
            self.assertNotEqual(reader.identity, original.identity)
            old, new = ids["first"], ids["corrected"]
            self.assertNotEqual(old, new)
            self.assertEqual(trace(reader, old)["sources"], [ids["reading"]])
            graph = trace(reader, new)
            self.assertEqual(graph["status"], "complete")
            self.assertEqual(set(graph["sources"]), {ids["reading"], ids["calibration"]})
            self.assertEqual(len(graph["records"]), 4)
            self.assertEqual(trace(reader, new, limit=2)["status"], "incomplete")
            docs = [json.loads(reader.read_note(key)) for key in (old, new)]
            self.assertEqual([d["duration_ms"] for d in docs], [125, 1250])
            self.assertEqual([d["resolution_ms"] for d in docs], [1, 10])
            self.assertIsNone(docs[0]["supersedes"])
            self.assertEqual(docs[1]["supersedes"], old)
            raw = reader.verify(ids["reading"])
            for i, doc in enumerate(docs, 1):
                self.assertEqual(doc["extractor"], f"ticks/{i}")
                self.assertTrue(doc["limitation"])
                self.assertEqual(doc["source_sha256"], raw["sha256"])
            rows = reader.request("find", query="duration", project="bench", run="trial-9")[
                "records"
            ]
            self.assertEqual({row["id"] for row in rows}, {old, new})
            self.assertEqual(reader.request("audit")["verified_objects"], 4)
