"""Review a test failure from a pinned receipt without extracting any files."""

import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.retrieval import Artifact, VerifiedReader
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize


def main():
    with TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        vault = work / "vault"
        vault_id = initialize(vault, reserve=0)["vault_id"]
        writer = Client(vault, expect=vault_id)
        plan, receipt = work / "plan.json", work / "run.json"
        log = b"test_checkout failed at step 3"
        report = b'{"failed":1}'
        samples = (b"123", b"456")
        with TemporaryDirectory(dir=work) as source:
            root = Path(source)
            (root / "result.json").write_bytes(report)
            (root / "build.log").write_bytes(log)
            (root / "samples.bin").write_bytes(b"".join(samples))
            selection = plan_run(
                writer,
                root,
                plan,
                project="checkout",
                run="trial-42",
                agent="collector",
                keep=["result.json", "build.log", "samples.bin"],
            )
            pin = archive_run(writer, root, plan, receipt, selection["plan_sha256"])[
                "receipt_sha256"
            ]

        # The temporary producer is gone. In a real application the host supplies
        # the approved receipt, pin, scope and client factory from trusted configuration.
        def connect():
            return Client(vault, expect=vault_id)

        settings = dict(
            project="checkout",
            run="trial-42",
            vault_id=vault_id,
            connect=connect,
            max_bytes=1024,
            cache_bytes=1024,
        )
        with VerifiedReader(receipt, pin, **settings) as reader:
            if reader.loads:
                raise RuntimeError("Unexpected eager read")
            raw, line = reader.read_many(["result.json", "build.log"])
            if raw != report or line != log or reader.read("build.log") != log:
                raise RuntimeError("Unexpected result")
            result = dict(
                failed=json.loads(raw)["failed"],
                log=line.decode(),
                loads=reader.loads,
                hits=reader.hits,
            )
        if reader.cached_bytes or (reader.loads, reader.hits) != (2, 1):
            raise RuntimeError("Cache accounting changed")

        # Another consumer uses fixed-width samples inside one stored object.
        # Pin the mapping independently of the storage provider.
        artifacts = [
            Artifact(f"sample/{i}", "reading", 3, hashlib.sha256(value).hexdigest(), "samples.bin")
            for i, value in enumerate(samples)
        ]

        def split(record, raw):
            if record.path != "samples.bin" or len(raw) != 6:
                raise ValueError("Unexpected sample format")
            yield "sample/0", raw[:3]
            yield "sample/1", raw[3:]

        with VerifiedReader(receipt, pin, artifacts=artifacts, unpack=split, **settings) as reader:
            last, first = reader.read_many(["sample/1", "sample/0"])
            if (first, last) != samples or reader.loads != 1:
                raise RuntimeError("Sample order or load count changed")
            result.update(samples=[int(last), int(first)], sample_loads=reader.loads)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
