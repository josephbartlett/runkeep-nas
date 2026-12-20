"""The layout experiment changes grouping only. Identity remains independent."""

import tempfile
import unittest
from pathlib import Path

from runkeep_nas.packing import plan_parts
from tools.evaluate_layout import compare, inputs


class LayoutTests(unittest.TestCase):
    def test_shared_requests_join_before_binning(self):
        samples = {k: k.encode() for k in "abcdef"}
        requests = [["b", "a"], ["a", "c"], ["d", "f", "e"]]
        sources, paths = inputs(samples, requests)
        plan = plan_parts(list(sources.values()), paths, part_bytes=3)
        self.assertEqual(len(plan), 2)
        with tempfile.TemporaryDirectory() as folder:
            report = compare(Path(folder).resolve(), "shared", plan, requests, samples)
            self.assertEqual(report, dict(parts=2, loads=3, verified_requests=3))

    def test_missing_extra_and_excess_parts_rejected(self):
        samples = {i: bytes([i]) for i in range(33)}
        sources, paths = inputs(samples, [[i] for i in samples])
        for bad in (paths[:-1], paths + [["unknown"]], paths):
            with self.assertRaises(ValueError):
                plan_parts(list(sources.values()), bad, part_bytes=1)

    def test_equal_content_under_distinct_ids_keeps_each_role(self):
        samples = {1: b"unit-test", 2: b"unit-test", 3: b"signal", 4: b"sample"}
        requests = [[1, 3], [4, 2]]
        sources, paths = inputs(samples, requests)
        plan = plan_parts(list(sources.values()), paths, part_bytes=21)
        self.assertEqual((len(plan), plan[0].payload_bytes, plan[0].expanded_bytes), (1, 21, 60))
        with tempfile.TemporaryDirectory() as folder:
            report = compare(Path(folder).resolve(), "trial", plan, requests, samples)
            self.assertEqual(report, dict(parts=1, loads=2, verified_requests=2))
