"""Compare two producer layouts using exact verified reads of generated samples."""

import hashlib
import json
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from runkeep_nas.client import Client
from runkeep_nas.packing import Part, Source, plan_parts
from runkeep_nas.receipts import require
from runkeep_nas.retrieval import VerifiedReader
from runkeep_nas.runs import archive_run, plan_run
from runkeep_nas.store import initialize


def inputs(samples, requests):
    sources = {}
    for key, data in samples.items():
        for role in ("trace", "report"):
            path = f"{role}/sample-{key}.bin"
            sources[path] = Source(path, role, len(data), hashlib.sha256(data).hexdigest())
    names = [
        [f"{role}/sample-{k}.bin" for k in keys for role in ("report", "trace")]
        for keys in requests
    ]
    return sources, names


def compare(root, name, groups, requests, samples):
    sources, demands = inputs(samples, requests)
    lookup = {
        f"{role}/sample-{k}.bin": value
        for k, value in samples.items()
        for role in ("trace", "report")
    }
    vault = root / "store"
    client = Client(vault, expect=initialize(vault, reserve=0)["vault_id"])
    plan, receipt = root / "plan", root / "receipt"
    artifacts, layout = [], {}
    with tempfile.TemporaryDirectory(dir=root) as temp:
        source = Path(temp)
        for i, part in enumerate(groups):
            path = f"part-{i}.bin"
            blocks = part.collect(lambda item: lookup[item.path])
            artifacts.extend(part.artifacts(path))
            aliases = {}
            for s in part.files:
                require(s == sources[s.path], "Input map changed")
                aliases.setdefault(s.sha256, []).append(s.path)
            layout[path] = [(len(data), aliases[h]) for h, data in blocks.items()]
            with (source / path).open("xb") as stream:
                stream.writelines(blocks.values())
        selection = plan_run(
            client, source, plan, project="lab", run=name, agent="collector", keep=list(layout)
        )
        pin = archive_run(client, source, plan, receipt, selection["plan_sha256"])["receipt_sha256"]

    def unpack(member, raw):
        offset = 0
        for length, aliases in layout[member.path]:
            block = raw[offset : offset + length]
            offset += length
            for alias in aliases:
                yield alias, block
        require(offset == len(raw), "Unexpected trailing data")

    calls = 0
    for keys, paths in zip(requests, demands, strict=True):
        # One new reader per consumer demand. No cached data crosses requests.
        with VerifiedReader(
            receipt,
            pin,
            project="lab",
            run=name,
            vault_id=client.identity,
            connect=lambda: client,
            artifacts=artifacts,
            unpack=unpack,
        ) as reader:
            expected = tuple(samples[k] for k in keys for _ in range(2))
            require(reader.read_many(paths) == expected, "Wrong data or order")
            calls += reader.loads
        require(reader.cached_bytes == 0, "Cache retained")
    return dict(parts=len(layout), loads=calls, verified_requests=len(requests))


def main():
    samples = {i: bytes([i]) * 4096 for i in range(120)}
    requests = [list(range(i, i + 5)) for i in range(0, len(samples), 5)]
    order = sorted(samples, key=lambda k: hashlib.sha256(samples[k]).digest())
    sources, demands = inputs(samples, requests)
    baseline = []
    for i in range(0, len(order), 15):
        keys = order[i : i + 15]
        members = tuple(
            sources[f"{role}/sample-{k}.bin"] for k in keys for role in ("trace", "report")
        )
        unique = sum(len(samples[k]) for k in keys)
        baseline.append(Part(members, unique, 2 * unique))
    layouts = {
        "by_digest": baseline,
        "by_request": plan_parts(list(sources.values()), demands, part_bytes=15 * 4096),
    }
    result = {}
    for name, layout in layouts.items():
        with tempfile.TemporaryDirectory() as directory:
            result[name] = compare(Path(directory).resolve(), name, layout, requests, samples)
    require(result["by_request"]["loads"] == len(requests), "Unexpected extra fetch")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
