# Read verified bytes on demand

**v0.3.0-rc.1** · Python package `0.3.0rc1` · Python 3.11+ · Standard library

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

## Acceptance and rollback

Start with a synthetic collection. Exercise a cold read, a warm read, two paths
with identical data, an oversized selection, a changed byte, a missing sibling
and a decoder that fails after its last yield. Prove which provider ran. Test
again with originals unavailable and compare the consumer result to a known
baseline. Keep receipts private and source removal separate.

To roll back, close the operation, disable the host integration and restart
with the previous pinned reader and its configuration. Recheck identity and
a known read. No vault, protocol, receipt or database migration is required.
