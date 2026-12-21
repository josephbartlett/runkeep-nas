"""Measure receipt setup, cold group verification and warm reads separately."""

import hashlib
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.receipts import require
from runkeep_nas.retrieval import Artifact, VerifiedReader
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize

WIDTH = 65536
COUNT = 32
ROLES = ("trace", "report")


def unpack(member, raw):
    require(member.path == "blocks.bin" and len(raw) == COUNT * WIDTH, "Unexpected blocks")
    for i in range(COUNT):
        block = raw[i * WIDTH : (i + 1) * WIDTH]
        for role in ROLES:
            yield f"{role}/batch/series-{i}/sample.bin", block


def evaluate(rounds=7, passes=64):
    require(type(rounds) is int and 1 <= rounds <= 20, "Choose 1 to 20 rounds")
    require(type(passes) is int and 1 <= passes <= 256, "Choose 1 to 256 passes")
    raw = b"".join(bytes([i]) * WIDTH for i in range(COUNT))
    artifacts = [
        Artifact(
            f"{role}/batch/series-{i}/sample.bin",
            role,
            WIDTH,
            hashlib.sha256(bytes([i]) * WIDTH).hexdigest(),
            "blocks.bin",
        )
        for i in range(COUNT)
        for role in ROLES
    ]
    setup, first, repeat = [], [], []
    calls = passes * len(artifacts)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        vault, plan, receipt = (root / name for name in ("vault", "plan", "receipt"))
        vault_id = initialize(vault, reserve=0)["vault_id"]
        client = Client(vault, expect=vault_id)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            source = Path(temp)
            (source / "blocks.bin").write_bytes(raw)
            selection = plan_run(
                client,
                source,
                plan,
                project="meter",
                run="series",
                agent="collector",
                keep=["blocks.bin"],
            )
            pin = archive_run(client, source, plan, receipt, selection["plan_sha256"])[
                "receipt_sha256"
            ]
        for _ in range(rounds):
            start = time.perf_counter_ns()
            with VerifiedReader(
                receipt,
                pin,
                project="meter",
                run="series",
                vault_id=vault_id,
                connect=lambda: Client(vault, expect=vault_id),
                artifacts=artifacts,
                unpack=unpack,
                cache_bytes=len(raw),
                max_bytes=2 * len(raw),
            ) as reader:
                ready = time.perf_counter_ns()
                values = reader.read_many([a.path for a in artifacts])
                loaded = time.perf_counter_ns()
                for i, value in enumerate(values):
                    require(value == bytes([i // 2]) * WIDTH, "Wrong bytes or order")
                warm = time.perf_counter_ns()
                for _ in range(passes):
                    for a, value in zip(artifacts, values, strict=True):
                        data = reader.read(a.path, role=a.role, sha256=a.sha256)
                        require(data is value, "Missed immutable buffer")
                end = time.perf_counter_ns()
                require((reader.loads, reader.hits) == (1, calls), "Unexpected provider call")
                require(reader.peak_bytes == len(raw), "Wrong cache charge")
            require(not reader.cached_bytes, "Cache retained")
            setup.append((ready - start) / 1e6)
            first.append((loaded - ready) / 1e6)
            repeat.append((end - warm) / calls / 1e3)
    return dict(
        rounds=rounds,
        warm_reads_per_round=calls,
        loads_per_round=1,
        peak_cached_bytes=len(raw),
        setup_ms=round(statistics.median(setup), 3),
        first_group_ms=round(statistics.median(first), 3),
        warm_read_us=round(statistics.median(repeat), 3),
    )


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
