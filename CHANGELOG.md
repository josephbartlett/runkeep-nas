# Runkeep changes

## Unreleased

## 0.4.0-rc.1 · Release candidate

- [Compare decoded PNGs](docs/retrieval.md#check-decoded-pngs-during-replay)
  from verified bytes using the optional preview dependency. RGB and RGBA
  inputs without a transparency key avoid a separate converted image.

- [Plan parts for frequent requests](docs/retrieval.md#plan-new-packs-around-the-way-people-read-them)
  with the optional Python producer API. Overlapping requests stay together.
  Every input is verified before sharing its bytes. Existing archives,
  receipts and reader defaults stay unchanged.

- The Python reader validates portable paths at registration and uses exact
  string lookups during reads. Pass plain strings for artifact names.
  The reader still checks expectations and byte limits on every cache hit.
- Packed aliases can share digest work within a single decode when the
  decoder returns the same immutable buffer. A conflicting size or digest
  rejects the entire group. Separate buffers and later loads are verified
  independently. Receipts and stored objects need no migration.
- [Measure retrieval](docs/retrieval.md#measure-retrieval) with generated data.

## 0.3.0 · 2026-12-18

- [Verified retrieval](docs/retrieval.md) adds an opt-in Python reader for
  individual files and packed artifacts. Exact paths resolve on first use.
  Failed reads discard the operation cache and return no partial selection.
  Existing receipts, vaults, CLI behavior and MCP permissions are unchanged.
- Packed reads verify each member and complete the decoder before returning
  bytes. Shared buffers count once in the cache. The request budget still
  includes every logical file.
- Try the [generated example](examples/verified_retrieval.py). The new API
  requires no external packages, configuration migration or background service.
  To roll back, disable the integration and resume using the previous reader.

## 0.2.1 · 2026-12-15

- The [audio example](docs/on-demand.md#verify-an-audio-cue) now works with
  the Python standard library. It checks the recording against its timing
  cue and verifies that the originals remain intact.
- The repository guard recognizes common spelling variations in a local
  list of excluded names. See [the setup guide](CONTRIBUTING.md#keep-git-free-of-private-data).
- Runtime files match v0.2.0. Existing receipts, vaults and clients need no migration.

## 0.2.0 · 2026-12-15

- Find original relative paths across pinned run receipts with `locate`.
  No vault connection or workstation scan is needed for discovery.
- Use `resolve` to verify local inputs or recover an exact selection with
  its companion files. Require the operator's two vault IDs for an explicit
  [rebuild](docs/on-demand.md#reading-an-independent-rebuild).
- Use [the Python reader](docs/on-demand.md) for lazy connections, byte
  limits and temporary output cleanup. A changed original stops the read.
  Existing receipts, object IDs, catalogs, gateway messages and MCP
  permissions are unchanged. No migration is required.

### Recovery limits

Each reader needs space for its own selection. On interruption, retry from
the beginning in a fresh directory. A hard stop can leave private plaintext
to inspect. See [recovery steps](docs/on-demand.md#concurrent-readers-and-interrupted-transfers)
and the [repeatable test](CONTRIBUTING.md#test-storage-and-recovery).
Direct filesystem links still require their original path or a reader integration.

## 0.1.1 · 2026-12-15

Use this version for the optional Windows supervised read example. The
0.1.0 example could refuse a new journal before unlocking when Windows
assigned a different owner. The example now sets the current account as
owner and protects the journal from inherited permissions when it creates
the file. It still refuses an existing journal or insecure parent folder.

The archive format, record IDs, Python API and CLI are unchanged. No vault
migration is needed.

## 0.1.0 · 2026-12-15

First software release under the [MIT license](LICENSE).

- Save closed files with their project, run, producer, revision and parent
  records. Identical content shares storage while keeping separate provenance.
- Review a file list, archive a run and restore selected paths with a pinned
  receipt. Verify an independent backup and rebuild a new vault.
- Find a result, trace it to its inputs and explore the evidence offline.
  Question and timeline tools work on reviewed observations, including gaps.
- Connect through the command line, Python, an existing restricted SSH gateway
  or optional MCP tools. Start with the [one-minute demo](README.md#try-it-in-one-minute).

### Limits

A vault has one audience. Encryption is external. Retention and offload are
previews only. A backup on the same disk cannot protect against disk loss.
Hardware deployment, automatic source removal and multi-tenant isolation are
outside this release. See [security boundaries](SECURITY.md).
