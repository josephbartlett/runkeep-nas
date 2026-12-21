"""Workload-driven parts are an opt-in producer choice."""

import hashlib
import random
import unittest
from itertools import permutations

from runkeep_nas.packing import Source, plan_parts


def src(path, data, role="log"):
    return Source(path, role, len(data), hashlib.sha256(data).hexdigest())


class PackingTests(unittest.TestCase):
    def setUp(self):
        self.files = [src("a", b"1"), src("b", b"22"), src("c", b"1", "copy"), src("d", b"333")]
        self.reads = [["a", "b"], ["c"], ["d"]]

    def test_stable_grouping_and_complete_aliases(self):
        result = plan_parts(self.files, self.reads, part_bytes=3, expanded_bytes=4)
        for requests in permutations(self.reads):
            self.assertEqual(
                result, plan_parts(self.files[::-1], requests, part_bytes=3, expanded_bytes=4)
            )
        self.assertEqual(len(result), 2)
        part = next(p for p in result if len(p.files) > 1)
        self.assertEqual((part.payload_bytes, part.expanded_bytes), (3, 4))
        self.assertEqual({s.path for s in part.files}, {"a", "b", "c"})
        inputs = dict(a=b"1", b=b"22", c=b"1")
        self.assertEqual(set(part.collect(lambda item: inputs[item.path]).values()), {b"1", b"22"})
        for bad in [b"X", b"", bytearray(b"1")]:
            inputs["c"] = bad
            with self.assertRaises(ValueError):
                part.collect(lambda item: inputs[item.path])

    def test_transitive_and_expansion_limits(self):
        for demands, n, expanded in [
            (self.reads, 2, 9),
            (self.reads, 3, 3),
            (self.reads + [["c", "d"]], 5, 9),
        ]:
            with self.assertRaises(ValueError):
                plan_parts(self.files, demands, part_bytes=n, expanded_bytes=expanded)
        self.assertEqual(len(plan_parts(self.files, self.reads, part_bytes=6, expanded_bytes=6)), 2)
        with self.assertRaises(ValueError):
            plan_parts(self.files, self.reads, part_bytes=3, max_parts=1)

    def test_exact_coverage_and_integrity(self):
        for rows in ([], [[]], [["x"]], self.reads[:-1], self.reads + [["a", "a"]], ["abcd"]):
            with self.assertRaises(ValueError):
                plan_parts(self.files, rows, part_bytes=9)
        for bad in (
            src("A", b"x"),
            src("a/file", b"x"),
            src("../x", b"x"),
            Source("e", "ok", 5, self.files[0].sha256),
            Source("e", "ok", True, "0" * 64),
        ):
            with self.assertRaises(ValueError):
                plan_parts([*self.files, bad], self.reads + [[bad.path]], part_bytes=10)
        for kwargs in (
            dict(part_bytes=True),
            dict(part_bytes=9, expanded_bytes=-1),
            dict(part_bytes=9, max_parts=33),
        ):
            with self.assertRaises(ValueError):
                plan_parts(self.files, self.reads, **kwargs)

    def test_partition_invariants_across_overlapping_requests(self):
        rng = random.Random(300)
        for _ in range(40):
            files = []
            requests = []
            data = {}
            for family in range(15):
                names = []
                for slot in range(4):
                    # Two logical copies in the same family share one object.
                    path = f"series-{family}/channel-{slot}"
                    raw = bytes([family, min(slot, 2)]) * (family % 3 + 1)
                    names.append(path)
                    data[path] = raw
                    files.append(src(path, raw))
                requests.extend((names[:2], names[1:3], names[3:]))
            rng.shuffle(files)
            rng.shuffle(requests)
            parts = plan_parts(files, requests, part_bytes=42, expanded_bytes=52)
            self.assertEqual(
                parts,
                plan_parts(
                    files[::-1], [r[::-1] for r in requests[::-1]], part_bytes=42, expanded_bytes=52
                ),
            )
            located = {}
            unique = set()
            for i, part in enumerate(parts):
                self.assertLessEqual(part.payload_bytes, 42)
                self.assertLessEqual(part.expanded_bytes, 52)
                self.assertEqual(part.expanded_bytes, sum(item.size for item in part.files))
                blocks = part.collect(lambda f, lookup=data: lookup[f.path])
                self.assertTrue(unique.isdisjoint(blocks))
                unique.update(blocks)
                for item in part.artifacts(f"group-{i}.bin"):
                    self.assertNotIn(item.path, located)
                    located[item.path] = item.stored_path
                    self.assertEqual(blocks[item.sha256], data[item.path])
            self.assertEqual(set(located), set(data))
            for r in requests:
                self.assertEqual(len({located[path] for path in r}), 1)

    def test_last_source_error_never_yields_a_partial_group(self):
        (part,) = plan_parts(self.files, self.reads, part_bytes=6, expanded_bytes=8)
        data = {"a": b"1", "b": b"22", "c": b"1", "d": b"333"}
        seen = []

        def read(s):
            seen.append(s.path)
            if len(seen) == 4:
                raise OSError("source interrupted")
            return data[s.path]

        with self.assertRaisesRegex(OSError, "interrupted"):
            part.collect(read)
        self.assertCountEqual(seen, data)
        self.assertEqual(len(part.collect(lambda s: data[s.path])), 3)

    def test_portability_and_read_limits(self):
        for path in ("../escape", "CON", "trailing.", "bad\\key", "x" * 256):
            with self.assertRaises(ValueError):
                plan_parts([src(path, b"x")], [[path]], part_bytes=1)
        for size in (False, 0, -1, 1 << 30):
            with self.assertRaises(ValueError):
                plan_parts(self.files, self.reads, part_bytes=10, expanded_bytes=size)
        bad = src("bad", b"value")
        for row in (
            Source("bad", "role", 1, "x" * 64),
            Source("bad", "", 1, bad.sha256),
            src("bad", b""),
        ):
            with self.assertRaises(ValueError):
                plan_parts([row], [["bad"]], part_bytes=15)
        with self.assertRaises(ValueError):
            plan_parts(
                [src("Dir/file", b"x"), src("dir/other", b"y")],
                [["Dir/file", "dir/other"]],
                part_bytes=10,
            )
