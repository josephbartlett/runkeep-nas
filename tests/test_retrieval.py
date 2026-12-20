"""A consumer asks for exact content, even when local inputs exist."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from runkeep_nas.client import Client
from runkeep_nas.retrieval import Artifact, VerifiedReader
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.vault = base / "vault"
        self.identity = initialize(self.vault, reserve=0)["vault_id"]
        self.client = Client(self.vault)
        self.connect = Mock(return_value=self.client)
        self.source = base / "source"
        self.receipt = base / "receipt"
        self.files = {"a/x": b"ab", "b/x": b"ab", "more": b"cde", "empty": b""}
        for name, raw in self.files.items():
            p = self.source / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        plan = base / "plan"
        pin = plan_run(
            self.client,
            self.source,
            plan,
            project="build",
            run="run1",
            agent="producer",
            keep=list(self.files),
        )["plan_sha256"]
        self.pin = archive_run(self.client, self.source, plan, self.receipt, pin)["receipt_sha256"]
        self.opts = dict(project="build", run="run1", vault_id=self.identity, connect=self.connect)

    def reader(self, **kw):
        return VerifiedReader(self.receipt, self.pin, **(self.opts | kw))

    def test_real_vault_ignores_originals_and_uses_exact_path(self):
        (self.source / "more").write_bytes(b"wrong")
        with self.reader() as reader:
            self.connect.assert_not_called()
            self.assertEqual(reader.read("more", sha256=sha(b"cde")), b"cde")
            self.assertEqual(reader.read_many(["empty", "a/x", "b/x"]), (b"", b"ab", b"ab"))
            self.assertEqual(reader.read("more"), b"cde")
            self.assertEqual((reader.loads, reader.hits), (4, 1))
            self.connect.assert_called_once_with()
        self.assertEqual(reader.cached_bytes, 0)
        with self.assertRaises(ValueError):
            reader.read("more")

    def test_wrong_scope_or_pin_refuses_before_connect(self):
        for field, value in [("project", "other"), ("run", "run2"), ("vault_id", "0" * 32)]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.reader(**{field: value})
        self.receipt.write_bytes(self.receipt.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.reader()
        self.connect.assert_not_called()

    def test_preflight_entire_request_before_fetch(self):
        for names in [
            [],
            ["a/x", "nope"],
            ["a/x", "a/x"],
            ["A/x"],
            ["../more"],
            ["/more"],
            ["a\\x"],
            ["more", "b/x"],
            ["a/x"] * 1025,
            "more",
        ]:
            with self.subTest(names=str(names)[:45]), self.reader(max_bytes=4) as r:
                with self.assertRaises(ValueError):
                    r.read_many(names)
                with self.assertRaisesRegex(ValueError, "closed"):
                    r.read("a/x")
        self.connect.assert_not_called()

    def test_mismatch_poisons_even_a_cache_hit(self):
        for options in [{"sha256": sha(b"wrong")}, {"role": "scratch"}, {"record_id": "1" * 32}]:
            with self.reader() as r:
                r.read("more")
                with self.assertRaises(ValueError):
                    r.read("more", **options)
                self.assertEqual(r.cached_bytes, 0)
                with self.assertRaises(ValueError):
                    r.read("more")

    def test_origin_is_checked_before_transfer(self):
        foreign = Mock(identity="0" * 32)
        with self.reader(connect=lambda: foreign) as r, self.assertRaises(ValueError):
            r.read("more")
        foreign._copy_verified.assert_not_called()

    def test_missing_object_with_healthy_source_never_falls_back(self):
        self.client.store.path(sha(b"cde")).unlink()
        with self.reader() as r, self.assertRaises(ValueError):
            r.read("more")
        self.assertEqual((self.source / "more").read_bytes(), b"cde")

    def test_provider_has_no_second_choice(self):
        for data in (b"cd", b"xxx", b"cdef", None, bytearray(b"cde")):
            with self.reader(connect=None, fetch=lambda obj, value=data: value) as r:
                with self.assertRaises(ValueError):
                    r.read("more")
                self.assertEqual((r.cached_bytes, r.loads), (0, 0))
        with self.assertRaises(ValueError):
            self.reader(fetch=lambda obj: b"")
        self.connect.assert_not_called()

    def test_cache_is_by_path_even_for_shared_ids(self):
        callback = Mock(side_effect=lambda obj: self.files[obj.path])
        with self.reader(connect=None, fetch=callback, cache_bytes=4) as r:
            r.read("a/x")
            r.read("b/x")
            a, b = [call.args[0] for call in callback.call_args_list]
            self.assertEqual(a.record_id, b.record_id)
            self.assertNotEqual(a.path, b.path)
            r.read("more")
            r.read("a/x")
            self.assertEqual((r.loads, r.peak_bytes, r.cached_bytes), (4, 4, 2))
        with self.reader(connect=None, fetch=callback, cache_bytes=0) as r:
            r.read("a/x")
            r.read("a/x")
            self.assertEqual((r.loads, r.cached_bytes), (2, 0))

    def test_no_partial_result_on_interruption(self):
        provider = Mock(side_effect=[b"ab", InterruptedError("transfer")])
        with self.reader(connect=None, fetch=provider) as r:
            with self.assertRaises(InterruptedError):
                r.read_many(["a/x", "more"])
            self.assertEqual(r.cached_bytes, 0)
            with self.assertRaises(ValueError):
                r.read("a/x")
        with self.reader() as r:
            self.assertEqual(r.read_many(["more", "a/x"]), (b"cde", b"ab"))

    def packed(self, unpack, **options):
        members = [
            Artifact("first", "preview", 1, sha(b"c"), "more"),
            Artifact("second", "detail", 2, sha(b"de"), "more"),
        ]
        return self.reader(
            connect=None,
            fetch=lambda obj: self.files[obj.path],
            unpack=unpack,
            **({"artifacts": members} | options),
        )

    def test_packed_data_is_lazy_and_ordered(self):
        def decode(obj, raw):
            self.assertEqual((obj.path, raw), ("more", b"cde"))
            yield "first", raw[:1]
            yield "second", raw[1:]

        with self.packed(decode) as r:
            self.assertEqual(r.loads, 0)
            self.assertEqual(r.read_many(["second", "first"]), (b"de", b"c"))
            self.assertEqual(r.read("first", role="preview"), b"c")
            self.assertEqual((r.hits, r.loads), (1, 1))
            with self.assertRaises(ValueError):
                r.read("more")

    def test_exhaust_decoder_and_check_siblings_before_returning(self):
        def late(*_):
            yield "first", b"c"
            yield "second", b"de"
            raise ValueError("incomplete transfer")

        for decoder in (
            late,
            lambda *_: [("first", b"c")],
            lambda *_: [("first", b"c"), ("second", b"xx")],
            lambda *_: [("first", b"c"), ("first", b"c")],
            lambda *_: [("first", b"c"), ("second", b"de"), ("extra", b"")],
        ):
            with self.packed(decoder) as r:
                with self.assertRaises(ValueError):
                    r.read("first")
                self.assertEqual((r.cached_bytes, r.loads), (0, 0))

    def test_bad_bindings_and_ambiguous_aliases(self):
        def artifact(name, stored="more", size=1):
            return Artifact(name, "attachment", size, sha(b"c"), stored)

        for members in (
            [],
            [artifact("one", "other")],
            [artifact("x", size=True)],
            [artifact("x"), artifact("X")],
            [artifact("x"), artifact("x/log")],
            [artifact("Dir/a"), artifact("dir/b")],
            [artifact("a/../x")],
        ):
            with self.assertRaises(ValueError):
                self.packed(Mock(), artifacts=members)

    def test_limit_includes_whole_object_and_decoded_group(self):
        decode = Mock()
        with self.packed(decode, max_bytes=1) as r, self.assertRaises(ValueError):
            r.read("first")
        members = [Artifact(str(n), "sample", 3, sha(b"cde"), "more") for n in range(2)]
        with (
            self.packed(decode, artifacts=members, max_bytes=4) as r,
            self.assertRaises(ValueError),
        ):
            r.read("0")
        decode.assert_not_called()

    def test_separate_readers_do_not_share_provider_state(self):
        with self.reader() as a, self.reader(connect=None, fetch=lambda obj: b"xx") as b:
            self.assertEqual(a.read("a/x"), b"ab")
            with self.assertRaises(ValueError):
                b.read("a/x")
            self.assertEqual(a.read("a/x"), b"ab")
            self.assertEqual(a.hits, 1)

    def test_recursive_provider_cannot_return_after_close(self):
        def nested(obj):
            with self.assertRaises(ValueError):
                r.read(obj.path)
            return b"ab"

        with self.reader(connect=None, fetch=nested) as r, self.assertRaises(ValueError):
            r.read("a/x")
        self.assertEqual(r.cached_bytes, 0)

    def test_same_run_and_path_in_different_projects(self):
        other = self.source.parent / "other"
        other.mkdir()
        (other / "more").write_bytes(b"xyz")
        plan, receipt = other.parent / "other-plan", other.parent / "other-receipt"
        pin = plan_run(
            self.client, other, plan, project="lab", run="run1", agent="collector", keep=["more"]
        )["plan_sha256"]
        expected = archive_run(self.client, other, plan, receipt, pin)["receipt_sha256"]
        settings = self.opts | {"project": "lab"}
        with self.reader() as a, VerifiedReader(receipt, expected, **settings) as b:
            self.assertEqual(a.read("more"), b"cde")
            self.assertEqual(b.read("more"), b"xyz")
            self.assertEqual(a.read("more"), b"cde")
        with self.assertRaises(ValueError):
            VerifiedReader(receipt, expected, **self.opts)

    def test_packed_sibling_with_same_bytes_requires_its_own_role(self):
        members = [
            Artifact(path, role, 3, sha(b"cde"), "more")
            for path, role in [("one", "preview"), ("two", "detail")]
        ]
        with self.packed(
            lambda obj, raw: [("two", raw), ("one", raw)], artifacts=members
        ) as reader:
            self.assertEqual(reader.read("one", role="preview"), b"cde")
            with self.assertRaises(ValueError):
                reader.read("two", role="preview")
        self.assertEqual(reader.cached_bytes, 0)

    def test_decoder_does_not_see_unverified_storage(self):
        decode = Mock()
        with self.reader(
            connect=None,
            fetch=lambda obj: b"xxx",
            unpack=decode,
            artifacts=[Artifact("one", "reading", 1, sha(b"c"), "more")],
        ) as r:
            with self.assertRaises(ValueError):
                r.read("one")
        decode.assert_not_called()

    def test_eviction_and_concurrent_readers(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        pair = Barrier(2, timeout=15)

        def run(_):
            with self.reader(cache_bytes=3) as reader:
                self.assertEqual(reader.read("more"), b"cde")
                pair.wait()
                reader.read("a/x")
                reader.read("more")
                return reader.loads, reader.hits, reader.peak_bytes

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(run, range(2))), [(3, 0, 3)] * 2)

    def test_cache_uses_least_recently_used_group(self):
        members = [Artifact(k, "metric", 1, sha(b"c"), k) for k in ("a/x", "b/x", "more")]

        # Each decoder produces a synthetic constant metric from a different record.
        def decoder(obj, raw):
            self.assertEqual(raw, self.files[obj.path])
            yield obj.path, b"c"

        with self.packed(decoder, artifacts=members, cache_bytes=2) as reader:
            for key in ("a/x", "b/x", "a/x", "more", "a/x", "b/x"):
                reader.read(key)
            self.assertEqual((reader.loads, reader.hits, reader.peak_bytes), (4, 2, 2))

    def test_shared_buffer_fits_without_weakening_logical_read_limit(self):
        members = [Artifact(path, "view", 3, sha(b"cde"), "more") for path in ("first", "last")]

        def split(obj, raw):
            yield "first", raw
            yield "last", raw

        with self.packed(split, artifacts=members, cache_bytes=3, max_bytes=6) as r:
            self.assertEqual(r.read("first"), r.read("last"))
            self.assertEqual((r.loads, r.hits, r.cached_bytes), (1, 1, 3))
        with self.packed(split, artifacts=members, cache_bytes=3, max_bytes=5) as r:
            with self.assertRaises(ValueError):
                r.read("first")
            self.assertEqual(r.loads, 0)

    def test_equal_data_in_separate_buffers_counts_twice(self):
        members = [Artifact(path, "view", 3, sha(b"cde"), "more") for path in ("first", "last")]

        def split(obj, raw):
            yield "first", raw
            yield "last", bytes(bytearray(raw))

        with self.packed(split, artifacts=members, cache_bytes=3) as r:
            self.assertEqual(r.read("first"), r.read("last"))
            self.assertEqual((r.loads, r.hits, r.cached_bytes), (2, 0, 0))

    def test_one_digest_per_immutable_buffer_per_decode(self):
        members = [Artifact(k, "view", 2, sha(b"cd"), "more") for k in ("one", "two", "three")]

        def decode(obj, raw):
            data = raw[:2]
            yield "one", data
            yield "two", data
            yield "three", bytes(bytearray(data))

        with self.packed(decode, artifacts=members, cache_bytes=0) as reader:
            with patch("hashlib.sha256", wraps=hashlib.sha256) as digest:
                for name in ("one", "two"):
                    self.assertEqual(reader.read(name), b"cd")
            self.assertEqual([c.args[0] for c in digest.call_args_list], [b"cde", b"cd", b"cd"] * 2)

    def test_shared_buffer_does_not_mask_an_invalid_sibling(self):
        for size, fingerprint in ((3, sha(b"xde")), (2, sha(b"cde"))):
            members = [
                Artifact("first", "detail", 3, sha(b"cde"), "more"),
                Artifact("second", "preview", size, fingerprint, "more"),
            ]
            with self.packed(
                lambda obj, raw: [("first", raw), ("second", raw)], artifacts=members
            ) as reader:
                with self.assertRaises(ValueError):
                    reader.read("first")
                self.assertEqual((reader.loads, reader.cached_bytes), (0, 0))

    def test_cached_path_requires_an_exact_plain_string(self):
        class Alias(str):
            def __hash__(self):
                return hash("more")

            def __eq__(self, other):
                return True

        for bad in (Alias("elsewhere"), "MORE", "../more", 42, [], None):
            with self.reader() as reader:
                reader.read("more")
                with self.assertRaises(ValueError):
                    reader.read(bad)
                self.assertEqual(reader.cached_bytes, 0)

    def test_invalid_options(self):
        for kw in (
            dict(cache_bytes=-1),
            dict(max_bytes=True),
            dict(max_bytes=2**31),
            dict(connect=None),
            dict(unpack=Mock()),
            dict(artifacts=[]),
        ):
            with self.assertRaises(ValueError):
                self.reader(**kw)
