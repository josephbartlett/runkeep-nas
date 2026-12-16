"""Measure overlapping recovered files while another transfer stops. Generated data only."""

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Barrier, Event

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.access import EvidenceIndex
from runkeep_nas.backup import backup, recover
from runkeep_nas.client import Client
from runkeep_nas.receipts import require
from runkeep_nas.records import MIB
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize
from tools.evaluate_storage import fixture


def allocated(stream):
    """Count file allocation from an open handle, excluding directory and filesystem overhead."""
    stat = os.fstat(stream.fileno())
    if os.name != "nt":
        return stat.st_blocks * 512

    import ctypes
    import msvcrt
    import struct
    from ctypes import wintypes

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD
    query.restype = wintypes.BOOL
    buf = ctypes.create_string_buffer(24)
    if not query(msvcrt.get_osfhandle(stream.fileno()), 1, buf, len(buf)):
        raise ctypes.WinError(ctypes.get_last_error())
    size, end = struct.unpack_from("<qq", buf)
    require(end == stat.st_size, "Unexpected file length")
    return size


def measure_active(folder, partial):
    """All successful consumers still hold their files when the failing writer is paused."""
    partial.flush()
    os.fsync(partial.fileno())
    sizes = []
    for path in folder.rglob("*"):
        if path.is_file():
            if os.path.samestat(path.stat(), os.fstat(partial.fileno())):
                sizes.append(allocated(partial))
            else:
                with path.open("rb") as stream:
                    sizes.append(allocated(stream))
    return sum(sizes), len(sizes)


def interrupt(client, root, ref, options, offset):
    """Stop during the second member, after the first member was verified and published."""
    before = set(root.iterdir())
    measured = {}

    class Cut(Client):
        def _copy_verified(self, key, out, *, max_bytes=None):
            if key == ref.record_id:
                return super()._copy_verified(key, out, max_bytes=max_bytes)

            class Writer:
                def write(self, chunk):
                    remaining = offset - out.tell()
                    if remaining > len(chunk):
                        return out.write(chunk)
                    out.write(chunk[:remaining])
                    size, count = measure_active(root, out)
                    require(
                        count == 2 * (len(before) + 1) and out.tell() == offset,
                        "Incomplete overlap",
                    )
                    measured.update(offset=offset, files=count, allocated_bytes=size)
                    raise InterruptedError("Simulated interruption")

            return super()._copy_verified(key, Writer(), max_bytes=max_bytes)

    def connect():
        return Cut(client.store.root, expect=client.identity)

    try:
        with ref.open(connect=connect, **options):
            raise RuntimeError("Interrupted selection reached the consumer")
    except InterruptedError as error:
        if str(error) != "Simulated interruption":
            raise
    require(measured and set(root.iterdir()) == before, "Incomplete transfer was retained")
    return measured


def exercise(home, mib, readers, reserve):
    payload_bytes = mib * MIB
    require(
        shutil.disk_usage(home).free >= reserve + (readers + 5) * payload_bytes + 32 * MIB,
        "Insufficient space for source, vault, backup, rebuild and simultaneous readers",
    )
    source, vault, copy, rebuilt, scratch = (
        home / n for n in ("source", "vault", "copy", "rebuilt", "scratch")
    )
    source.mkdir()
    scratch.mkdir()
    head, body = "timing.json", "sample.bin"
    metadata = b'{"tick":1}'
    (source / head).write_bytes(metadata)
    expected = fixture(source / body, mib)
    client = Client(vault, expect=initialize(vault, reserve=reserve)["vault_id"])
    plan, receipt = home / "plan.json", home / "receipt.json"
    preview = plan_run(
        client, source, plan, project="lab", run="sample", agent="recorder", keep=[head, body]
    )
    pin = archive_run(client, source, plan, receipt, preview["plan_sha256"])["receipt_sha256"]
    saved = backup(client, copy, reserve=reserve, receipts=[(receipt, pin)])
    rebuilt_receipts = home / "receipts"
    new_id = recover(copy, rebuilt, saved["manifest_sha256"], receipts_to=rebuilt_receipts)[
        "vault_id"
    ]
    require(new_id != client.identity, "Expected an independent vault identity")

    def reference(p):
        return EvidenceIndex([(p, pin)]).one(project="lab", run="sample", path=head)

    ref = reference(receipt)
    other = reference(rebuilt_receipts / (pin + ".json"))
    options = dict(
        scratch=scratch,
        companions=[body],
        max_bytes=payload_bytes + len(metadata),
        reserve_bytes=reserve,
    )
    ready = Barrier(readers + 1, timeout=90)
    release = Event()

    def read(index):
        choice = ref
        params = dict(connect=lambda: Client(vault, expect=client.identity))
        if index % 2:
            choice = other
            params = dict(
                connect=lambda: Client(rebuilt, expect=new_id),
                expected_vault=new_id,
                recovered_from=client.identity,
            )
        try:
            with choice.open(**params, **options) as view, ExitStack() as handles:
                clock = handles.enter_context(view.path.open("rb"))
                sample = handles.enter_context(view.file(body).open("rb"))
                require(view.temporary and view.access == "recovered", "Unexpected access")
                ready.wait()
                require(release.wait(180), "Consumer release timed out")
                require(
                    clock.read() == metadata
                    and hashlib.file_digest(sample, "sha256").hexdigest() == expected,
                    "A concurrent reader lost its data",
                )
                return view.root
        except BaseException:
            ready.abort()
            raise

    with ThreadPoolExecutor(max_workers=readers) as pool:
        tasks = [pool.submit(read, i) for i in range(readers)]
        try:
            ready.wait()
            live = set(scratch.iterdir())
            require(len(live) == readers, "Overlapping scratch names")
            stops = [
                interrupt(client, scratch, ref, options, n)
                for n in (0, payload_bytes // 2, payload_bytes - 1, payload_bytes)
            ]
        finally:
            release.set()
        require({task.result() for task in tasks} == live, "Unexpected handoff roots")

    with ref.open(connect=lambda: client, **options) as retry:
        with retry.file(body).open("rb") as stream:
            require(
                hashlib.file_digest(stream, "sha256").hexdigest() == expected
                and retry.path.read_bytes() == metadata,
                "Retry differs",
            )
    require(not any(scratch.iterdir()), "Temporary recovery remains")
    require(
        client.request("audit")["ok"] and Client(rebuilt, expect=new_id).request("audit")["ok"],
        "Archive audit failed",
    )
    with (source / body).open("rb") as stream:
        require(
            hashlib.file_digest(stream, "sha256").hexdigest() == expected
            and (source / head).read_bytes() == metadata,
            "Source changed",
        )
    return dict(
        synthetic=True,
        readers=readers,
        rebuilt_readers=readers // 2,
        payload_bytes=payload_bytes,
        stops=stops,
        max_observed_scratch_file_bytes=max(x["allocated_bytes"] for x in stops),
        retry_verified=True,
        temporary_files_left=0,
        source_verified=True,
    )


def evaluate(mib=8, readers=4, reserve_mib=1024):
    require(type(mib) is int and 1 <= mib <= 128, "Choose 1 to 128 MiB")
    require(type(readers) is int and 2 <= readers <= 8, "Choose 2 to 8 readers")
    require(type(reserve_mib) is int and reserve_mib >= 0, "Choose a nonnegative reserve")
    with tempfile.TemporaryDirectory(prefix="runkeep-overlap-") as folder:
        result = exercise(Path(folder).resolve(), mib, readers, reserve_mib * MIB)
    require(not os.path.lexists(folder), "Fixture cleanup failed")
    return dict(result, fixture_closed=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mib", type=int, default=8, help="Generated payload size in MiB")
    parser.add_argument("--readers", type=int, default=4, help="Simultaneous successful recoveries")
    parser.add_argument("--reserve-mib", type=int, default=1024, help="Keep this much free")
    print(json.dumps(evaluate(**vars(parser.parse_args())), indent=2))
