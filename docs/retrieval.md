# Read verified bytes on demand

**v0.4.0-rc.1** / Verified reads since v0.3.0 / Python 3.11+

A dashboard needs one log from a completed test. A notebook needs two channels
from a packed measurement. A viewer needs a frame at a known time. Each can ask
for a logical path and receive immutable bytes without a temporary file.

Try the [runnable example](../examples/verified_retrieval.py) from the checkout.

```sh
python -B examples/verified_retrieval.py
```

The producer directory expires first. The dashboard reads a report and a log,
then repeats the log read. Expect two object loads and one cache hit. A second
reader requests samples 1 and 0, in that order. It returns 456 and 123 from
one load. The example creates its own disposable vault.

## Choose a reader

| Application needs | Use |
| --- | --- |
| Verified bytes from one approved receipt, including small packed artifacts | `VerifiedReader` |
| File paths, a local-first policy, large files or a rebuilt vault with a new ID | [`open_evidence` or the CLI](on-demand.md) |
| Metadata discovery across runs | [`EvidenceIndex` or `locate`](on-demand.md) before selecting one receipt |

Retrieval is automatic **inside a configured application**. Nothing intercepts
filesystem reads, scans a directory, installs a system service or unlocks a device.
Even if a local copy exists, this reader only uses its selected provider.

## Integrate a consumer

The host obtains the receipt path, its independently saved SHA-256, the
project, run and vault ID from a trusted registration. The vault and credentials
are operator choices. Refuse ambiguous or stale registrations.

```python
import json
from runkeep_nas.client import Client
from runkeep_nas.retrieval import VerifiedReader


def review(vault, vault_id, receipt, pin, expected_log_sha256):
    with VerifiedReader(
        receipt,
        pin,
        project="checkout",
        run="trial-42",
        vault_id=vault_id,
        connect=lambda: Client(vault, expect=vault_id),
        max_bytes=2 * 1024**2,
        cache_bytes=4 * 1024**2,
    ) as reader:
        log = reader.read("build.log", role="keep", sha256=expected_log_sha256)
        report = json.loads(reader.read("result.json"))
        return report["failed"], log.decode("utf-8")
```

Construction verifies the version 1 receipt, plan, ordered record IDs and
expected scope. This is a snapshot for one operation. The first uncached read
calls `connect()`. The returned Runkeep client must identify the pinned vault.
An authorized host can supply a restricted SSH client using the same factory.
Local receipt and vault access require the existing read permissions. The
reader creates no recovery directories and grants no additional permissions.

- `read(path, *, role=None, sha256=None, record_id=None)` returns `bytes`.
  Extra expectations must match the binding, even on a cache hit. For packed
  data, `record_id` names the containing object.
- `read_many(["result.json", "build.log"])` preflights every name and budget
  before a fetch. It returns a tuple of bytes in request order after all
  checks pass. Choose this for required companions. No partial tuple escapes.
- Use exact relative names with forward slashes. Avoid hidden, absolute,
  repeated, case-ambiguous and traversal paths. Equal content can occur under
  distinct paths or roles. A digest or basename alone cannot select an artifact.
- Scope a reader to a single synchronous operation. Give concurrent callers
  separate readers. Close with `with`. A read failure closes the reader and
  discards its cache. Stop the dependent operation, preserve the failed
  binding, inspect the provider and retry with a new reader after correction.
  Already returned bytes remain with their caller.

## Supply a storage provider

Choose one of `connect` and `fetch`. The latter is for an approved host with
its own read-only transport. `fetch(member)` receives the stored receipt path,
record ID, SHA-256 and size as `member.path`, `member.record_id`,
`member.sha256` and `member.size`. Return exact immutable plaintext `bytes`.
Bound the read **before allocation**. Authenticate the provider and archive
identity, check any encrypted envelope and decrypt within the trusted host.
Runkeep checks the returned length and digest before calling any decoder.
The host owns credentials, resource handles, timeouts and cancellation.

For packed files, supply both `artifacts` and `unpack`. See the second half
of the [example](../examples/verified_retrieval.py).

1. Build a list or tuple of `Artifact(path, role, size, sha256, stored_path)`
   from an independently authenticated mapping. The host binds it to the exact
   receipt, workspace, run and application revision. Preserve application
   IDs, source times, ordering, permissions and exact sibling roles. The
   archive receipt authenticates the stored object. It cannot authenticate
   a mapping chosen by an untrusted caller.
2. Implement `unpack(member, raw)` as a bounded iterable of
   `(logical_path, immutable_bytes)` pairs. Decode only the expected format.
   Check declared counts, names, expansion limits and internal metadata.
   Do not extract files, evaluate payloads or open paths from the payload.
   A stored object can contain multiple logical paths for the same bytes.
3. For each fetched object, yield exactly its complete registered group.
   The reader verifies every member and exhausts the iterable, including
   any final validation, before returning or caching content. An extra,
   missing, duplicate, damaged or misbound member rejects the entire read.
   A provider error propagates. There is no fallback to another collection.

## Resource and trust limits

| Limit | Behavior |
| --- | --- |
| Receipt | One receipt up to 1 MiB, up to 32 selected files plus an optional report |
| Logical catalog | Up to 50,000 entries and 1,024 distinct paths per call |
| `max_bytes` | Default 64 MiB. Bounds each of requested bytes, distinct stored paths' total bytes and all registered outputs of those objects per call, including cache hits |
| `cache_bytes` | Default 64 MiB. Per-reader least-recently-used cache of whole decoded groups. Zero disables caching. Oversized groups are served uncached |
| Both byte settings | Integers from zero through 512 MiB |

These are payload limits. Allow additional memory for the provider, ciphertext,
decoder working space, metadata and any previously returned data. A custom
callback is trusted code. The library cannot limit allocations inside it.
The read limit counts every logical member. The cache charges a shared immutable
buffer once within its group. Equal bytes in distinct buffers count separately.
The incoming object is verified before admission, so budget working memory
for a full cache plus the current read. `loads`
counts completely verified object loads, `hits` counts object cache hits,
`cached_bytes` reports current occupancy and `peak_bytes` reports high water.
Closing drops internal references. It cannot guarantee memory erasure.

Verification establishes byte identity against the trusted records. It cannot
establish authorship, safety to execute or the truth of the contents. Do not
grant arbitrary query access to a vault because a project name matched.
See the [agent procedure](agents.md#retrieve-bytes-automatically) and
[security policy](../SECURITY.md).

## Measure retrieval

Run `python -B tools/evaluate_retrieval.py` from the checkout. The tool
creates a disposable archive containing one 2 MiB object. Each of its
32 blocks has two separate logical paths. The producer expires before
the reader opens. Seven fresh readers each verify the group and perform
4,096 warm reads. The report gives the median for each measurement.

| Field | What it measures |
| --- | --- |
| `setup_ms` | Receipt checks and registration, before contacting storage |
| `first_group_ms` | The first ordered request, including local transfer, unpacking and verification |
| `warm_read_us` | Mean time per cached single read within a round, including role and digest expectations |
| `loads_per_round`, `peak_cached_bytes` | Check for one load and 2,097,152 bytes, with zero retained at close |

For a comparison, use the same interpreter, workload and machine. Alternate
the order of the builds and include slow results. Cold means a fresh reader.
The operating system may still cache files. In the application, also measure
process startup, provider work, decoding, rendering and closeout. Keep
latency observations separate from tests of correctness.

For full replay, run the same ordered workload in a fresh process per
variant. Fix the interpreter, CPU allocation, worker count, reader budget,
support files and renderer. Alternate which variant runs first. Separate
archive creation from replay. Measure elapsed time with `time.perf_counter()`
and process CPU time with `time.process_time()`. The latter includes all
threads in the process and can exceed elapsed time. Record memory and
other load alongside slow windows. Timing a provider inside a packet
also counts that time in the packet. Do not add nested measurements.

### Check decoded PNGs during replay

Install the optional `previews` extra for consumers that compare pixels.
Given an independently approved file binding and expected pixel result,
use the reader inside its existing operation. For every logical role,
including two roles that share the same file bytes, run the check separately.

```python
from runkeep_nas.replay import png_pixels

data = reader.read(path, role=role, sha256=file_sha256, record_id=record_id)
if png_pixels(data) != (width, height, rgba_sha256):
    raise ValueError("Image dimensions or decoded pixels changed")
```

The helper accepts immutable bytes in memory, with no source file access or
fallback. It accepts a single PNG up to 16 MiB, 10,000 pixels per side and
16 million pixels total. It requires strict decoding. The digest covers
row-major RGBA bytes, eight bits per channel, before orientation or display
transforms. Compare both dimensions as well. Ordinary RGB and RGBA use the
decoder's raw output directly. Palette images, transparency keys and other
modes use an explicit RGBA conversion. Budget decoded buffers separately
from the reader cache and bound parallel work. A pixel match alone cannot
distinguish two files with different metadata. Preserve the file digest,
ordered path bindings, timing and final renderer checks.

Run `python -B tools/evaluate_replay.py` with the preview dependency to
compare the two pixel calculations on generated images in memory. It
alternates the order over eight rounds and compares every result. It
excludes archive access and rendering. Use the full application replay
to decide whether a workflow is faster.

### Development changes for v0.4.0

Path validation and group size calculation happen when the reader opens.
Pass exact, plain Python strings. Each lookup still checks the catalog,
the caller's expectations and the complete logical budget. A group with
two paths for one 2 MiB buffer needs at least 4 MiB of logical read budget.

Within one decoder iteration, aliases of the **same immutable bytes object**
can reuse one SHA-256 calculation. Each alias must agree with its own size
and digest. Returning two separate buffers with identical content still
costs two checks and two cache allocations. The reader consumes the entire
decoder before admitting the group. It never shares verification across
loads, operations or providers.

To avoid repeated setup, group related requests under one authorized
`with VerifiedReader(...)` block. Use one bounded `read_many` for companions
that must succeed together. If the host needs several calls for a larger
review, withhold the combined output until every call and the final
application checks succeed. A new request from another user or another
receipt requires its own reader.

### Plan new packs around the way people read them

Try `python -B tools/evaluate_layout.py`. It creates two temporary archives
from the same generated samples. One packs in digest order. The other
keeps samples used together in one part, with the same payload ceiling.
Each of 24 independent requests needs both roles for five samples. The tool
opens a fresh reader per request, checks every pair in order and reports
the number of actual verified object loads.

Use the [planner](../runkeep_nas/packing.py) when small groups of files
are often read together. For a full scan, both layouts may already read
every part once. Smaller parts can increase setup costs.

```python
from hashlib import sha256
from runkeep_nas.packing import Source, plan_parts

inputs = {"left.bin": b"12", "right.bin": b"34", "report.bin": b"12"}
files = [
    Source(name, "sample", len(data), sha256(data).hexdigest()) for name, data in inputs.items()
]
requests = [["right.bin", "left.bin"], ["report.bin"]]
parts = plan_parts(files, requests, part_bytes=4, expanded_bytes=6)
assert len(parts) == 1
blocks = parts[0].collect(lambda source: inputs[source.path])
assert len(blocks) == 2
mapping = parts[0].artifacts("part-0.bin")
assert len(mapping) == 3
```

1. Supply a trusted selection of 1 to 50,000 nonempty files with distinct
   portable paths, roles, byte lengths and SHA-256 digests. Use a list or
   tuple of 1 to 50,000 requests covering **every path**, with 1 to 1,024
   distinct exact names per request and at most one million references in
   total. Requests can overlap. Include both roles when needed.
2. The planner joins requests through shared files and equal content. It
   places the largest connected groups first, breaking ties by digest.
   It chooses the first part with room for both the unique bytes and the
   expanded logical bytes. This is deterministic, without an optimality
   guarantee. The default cap is 32 parts. Set a lower `max_parts` when
   other files share the receipt. A component that cannot fit or a plan
   that needs more parts raises `ValueError` before any source read.
3. Set `part_bytes` for unique payloads after reserving space for encoding
   overhead. Set `expanded_bytes` for the sum of all logical lengths,
   counting each alias. Both must be positive integers up to 512 MiB.
   The planner defaults to 128 MiB expanded. A default reader allows
   64 MiB. Choose compatible limits explicitly. Check the final encoded
   size, host memory, available storage and transport ceiling separately.
   A combined read of several requests must fit the aggregate read limit.
4. For each part, `collect(read)` calls the trusted callback on every
   `Source`. It returns a digest-to-bytes dictionary in digest order only
   after verifying every immutable buffer. Missing inputs, late failures
   and changed aliases stop the operation. Discard any incomplete output.
   The callback owns safe opening, bounded reads and origin checks.
5. Encode the verified blocks into **new** files using the host's format.
   Use `part.artifacts(stored_path)` for the logical bindings. Seal the
   paths, roles, lengths, digests, member order and format together with
   the resulting receipt identity in a separately trusted map. Supply its
   bindings and a matching bounded decoder to `VerifiedReader`. The reader
   verifies the stored object and every logical member before returning
   data in the requested order.

The [working example](../tools/evaluate_layout.py) uses length-delimited
blocks with an in-memory map. A production host must keep the trusted map
for future readers. Never infer identities from filenames or digests
alone. The planner performs no I/O. Keep existing receipts, vaults,
permissions and clients intact. Roll back by selecting the earlier
receipt and mapping together.

## Acceptance and rollback

Start with a synthetic collection. Exercise a cold read, a warm read, two paths
with identical data, an oversized selection, a changed byte, a missing sibling
and a decoder that fails after its last yield. Prove which provider ran. Test
again with originals unavailable and compare the consumer result to a known
baseline. Keep receipts private and source removal separate.

To roll back, close the operation, disable the host integration and restart
with the previous pinned reader and its configuration. Recheck identity and
a known read. No vault, protocol, receipt or database migration is required.
