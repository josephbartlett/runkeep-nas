"""Overlapping consumers, framed transfer failures and restart without adopting leftovers."""

import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

from runkeep_nas.access import EvidenceIndex
from runkeep_nas.client import Client
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize
from tools.evaluate_recovery import evaluate

# A local pipe models the single request/response transport. No network or SSH.
GATEWAY = """
import os, sys
from pathlib import Path
from runkeep_nas.client import receive, send
from runkeep_nas.store import Store

store = Store(Path(sys.argv[1]))
mode = sys.argv[2]
req = receive(sys.stdin.buffer)
if req["op"] != "restore" or req["vault_id"] != store.identity:
    raise ValueError("Unexpected request")
item = store.request("show", req["params"])["record"]
if item["name"] != "timing.json":
    mode = "normal"
out = sys.stdout.buffer
if mode == "header":
    out.write(b'{"record":')
    sys.exit(0)
send(out, {"record": item})
data = store.path(item["sha256"]).read_bytes()
if mode == "prefix":
    data = data[:-1]
elif mode == "corrupt":
    data = b"!" + data[1:]
elif mode == "extra":
    data += b"!"
out.write(data)
out.flush()
if mode == "failed":
    os._exit(9)
"""

CRASH = """
import os, sys
from pathlib import Path
from runkeep_nas.access import open_evidence
from runkeep_nas.client import Client

base = Path(sys.argv[1])
class Stop(Client):
    def _copy_verified(self, key, out, **kw):
        if key == sys.argv[3]:
            out.write(b"partial")
            out.flush()
            os.fsync(out.fileno())
            os._exit(71)
        return super()._copy_verified(key, out, **kw)

with open_evidence(base/"receipt.json", sys.argv[2], "nested/data.bin",
                   companions=["nested/timing.json"], destination=base/"attempt",
                   connect=lambda: Stop(base/"vault"), reserve_bytes=0):
    raise AssertionError("Incomplete handoff")
"""


ABANDON = """
import os, sys
from pathlib import Path
from runkeep_nas.access import open_evidence
from runkeep_nas.client import Client

base = Path(sys.argv[1])
with open_evidence(base/"receipt.json", sys.argv[2], "nested/data.bin",
                   companions=["nested/timing.json"], scratch=base/"scratch",
                   connect=lambda: Client(base/"vault"), reserve_bytes=0) as view:
    print(view.root.name, flush=True)
    os._exit(72)
"""


class OverlapTests(unittest.TestCase):
    def test_measured_overlap_and_retry(self):
        result = evaluate(1, 2, 0)
        self.assertTrue(result["fixture_closed"] and result["source_verified"])
        self.assertTrue(result["retry_verified"])
        self.assertEqual(result["temporary_files_left"], 0)
        self.assertEqual(result["rebuilt_readers"], 1)
        self.assertEqual([x["offset"] for x in result["stops"]], [0, 524288, 1048575, 1048576])
        self.assertTrue(all(x["files"] == 6 for x in result["stops"]))

    def test_invalid_load_refused_before_fixture(self):
        for args in [(0, 2, 0), (129, 2, 0), (1, 1, 0), (1, 9, 0), (1, 2, -1)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                evaluate(*args)


class RecoveryLifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "producer"
        self.scratch = self.root / "scratch"
        self.vault = self.root / "vault"
        self.scratch.mkdir()
        (self.source / "nested").mkdir(parents=True)
        self.main = "nested/data.bin"
        self.side = "nested/timing.json"
        self.payload = bytes(range(251)) * 4271
        self.metadata = b'{"start": 0}'
        (self.source / self.main).write_bytes(self.payload)
        (self.source / self.side).write_bytes(self.metadata)
        self.identity = initialize(self.vault, reserve=0)["vault_id"]
        self.client = Client(self.vault, expect=self.identity)
        plan = self.root / "plan.json"
        receipt = self.root / "receipt.json"
        preview = plan_run(
            self.client,
            self.source,
            plan,
            project="sensors",
            run="trial",
            agent="collector",
            keep=[self.main, self.side],
        )
        saved = archive_run(self.client, self.source, plan, receipt, preview["plan_sha256"])
        self.pin = saved["receipt_sha256"]
        self.side_id = saved["record_ids"][1]
        self.ref = EvidenceIndex([(receipt, self.pin)]).one(
            project="sensors", run="trial", path=self.main
        )

    def recover(self, connect=None, **options):
        return self.ref.open(
            companions=[self.side],
            expected_vault=self.identity,
            reserve_bytes=0,
            connect=connect or (lambda: self.client),
            **(options or {"scratch": self.scratch}),
        )

    def check_view(self, view):
        self.assertEqual(view.access, "recovered")
        self.assertEqual(view.path.read_bytes(), self.payload)
        self.assertEqual(view.file(self.side).read_bytes(), self.metadata)

    def check_clean(self):
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual((self.source / self.main).read_bytes(), self.payload)
        self.assertEqual((self.source / self.side).read_bytes(), self.metadata)
        self.assertTrue(self.client.request("audit")["ok"])

    def test_reader_failure_does_not_close_other_views(self):
        ready = Barrier(3, timeout=30)
        departed = Event()

        class ConsumerStopped(Exception):
            pass

        def read(fail):
            try:
                with self.recover() as view:
                    self.check_view(view)
                    ready.wait()
                    if fail:
                        raise ConsumerStopped
                    self.assertTrue(departed.wait(30))
                    self.check_view(view)
                    return view.root
            except ConsumerStopped:
                self.assertFalse(view.root.exists())
                departed.set()
                return view.root

        with ThreadPoolExecutor(max_workers=3) as pool:
            roots = list(pool.map(read, [False, True, False]))
        self.assertEqual(len(set(roots)), 3)
        self.check_clean()

    def test_two_writers_compete_for_one_new_destination(self):
        # Both requests pass the initial existence check before either creates the root.
        gate = Barrier(2, timeout=30)
        destination = self.root / "kept"

        def connect():
            gate.wait()
            return Client(self.vault, expect=self.identity)

        def write(_):
            try:
                with self.recover(connect, destination=destination) as view:
                    self.check_view(view)
                    self.assertFalse(view.temporary)
                    return "complete"
            except FileExistsError:
                return "refused"

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(write, range(2)), ["complete", "refused"])
        self.assertEqual((destination / self.main).read_bytes(), self.payload)
        self.assertEqual((destination / self.side).read_bytes(), self.metadata)
        self.check_clean()

    def test_disconnected_gateway_never_hands_off_a_partial_set(self):
        for mode, reason in (
            ("header", "truncated or oversized message"),
            ("prefix", "Truncated evidence stream"),
            ("corrupt", "Restore digest mismatch"),
            ("extra", "Unexpected response"),
            ("failed", "gateway failure"),
        ):
            with self.subTest(mode=mode):
                remote = Client(ssh="archive", expect=self.identity)
                remote.command = [sys.executable, "-B", "-c", GATEWAY, str(self.vault), mode]
                remote.request_timeout = 30
                dest = self.root / "retry"
                with (
                    self.assertRaisesRegex(ValueError, reason),
                    self.recover(lambda remote=remote: remote, destination=dest),
                ):
                    self.fail("Unexpected success")
                self.assertFalse(dest.exists())
                self.check_clean()
        with self.recover(destination=dest) as view:
            self.check_view(view)
        self.assertTrue(view.path.is_file())

    def test_another_process_exiting_cannot_discard_our_reader_or_adopt_its_neighbor(self):
        with self.recover() as first, first.path.open("rb") as handle:
            result = subprocess.run(
                [sys.executable, "-B", "-c", ABANDON, str(self.root), self.pin],
                capture_output=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(result.returncode, 72, result.stderr)
            abandoned = self.scratch / result.stdout.decode("ascii").strip()
            self.assertEqual(set(self.scratch.iterdir()), {first.root, abandoned})
            with self.recover() as retry:
                self.assertEqual(len({first.root, abandoned, retry.root}), 3)
                self.check_view(retry)
            self.assertEqual(handle.read(), self.payload)
            self.check_view(first)
        self.assertEqual(list(self.scratch.iterdir()), [abandoned])
        self.assertEqual((abandoned / self.main).read_bytes(), self.payload)
        self.assertEqual((abandoned / self.side).read_bytes(), self.metadata)
        self.assertTrue(self.client.request("audit")["ok"])

    def test_hard_stop_never_resumes_inside_a_partial_destination(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c", CRASH, str(self.root), self.pin, self.side_id],
            capture_output=True,
            check=False,
            timeout=30,
        )
        self.assertEqual(result.returncode, 71, result.stderr)
        self.assertFalse(result.stdout)
        interrupted = self.root / "attempt"
        self.assertEqual((interrupted / self.main).read_bytes(), self.payload)
        self.assertFalse((interrupted / self.side).exists())
        (partial,) = (interrupted / "nested").glob(".restore-*")
        self.assertEqual(partial.read_bytes(), b"partial")
        with self.assertRaises(FileExistsError), self.recover(destination=interrupted):
            self.fail("Adopted ambiguous output")
        with self.recover() as view:
            self.check_view(view)
        self.assertEqual(partial.read_bytes(), b"partial")
        self.assertEqual((interrupted / self.main).read_bytes(), self.payload)
        self.check_clean()
