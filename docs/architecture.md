# How a run becomes evidence

[The local example](../examples/first_run.py) follows two builds of a fictional storefront.
They produce identical logs. A triage report cites the first build. The archive needs two
copies of the metadata for the logs, but only one copy of their bytes.

## Follow one upload

1. [Client.put](../runkeep_nas/client.py) hashes a closed file and builds metadata, including its
   basename, run, producer, digest, size and parent IDs. [The record rules](../runkeep_nas/records.py)
   validate the fields and derive a 32-character ID from the SHA-256 of canonical metadata.
   The 64-character content digest identifies the bytes. Changing the run changes the record ID.
2. A local client calls [Store.put](../runkeep_nas/store.py) directly. Over SSH, the gateway
   handles one versioned request and checks the expected vault ID. The client waits for
   `ready` before streaming a body. Existing objects can be verified without a second transfer.
3. The store checks the vault marker, catalog and object directory. A SQLite write transaction
   serializes admission, parent checks and capacity checks. Identical retries return the
   original receipt without changing the archive time.
4. New bytes travel through a temporary file on the object filesystem. The store checks the
   digest, flushes the file, links it into place without replacement, and reads it back.
   It records the metadata, search terms and links in SQLite before returning success.
5. A failed database commit can leave verified bytes without a record. `audit` reports these
   objects. Retry from the original source with the same metadata. If a catalogued object
   is missing or corrupted, preserve the vault and follow [recovery guidance](../SECURITY.md).

## Follow the references

| Record | Content | Retention after eight days |
| --- | --- | --- |
| Build 42 log | Log bytes | Held as the report's parent |
| Build 43 log | Same log bytes | Eligible for review |
| Triage report | Report bytes | Held by `keep` |

The review can reclaim **zero** unique bytes. The first record still needs the log.
Holds propagate through parents, including indirect ancestors. `plan` only previews.
A restore writes to a temporary file, verifies the requested record and digest, then
links to an unused destination. Keep a separate backup even when the audit is clean.

## Where to change behavior

| Concern | Source | First checks |
| --- | --- | --- |
| IDs, deduplication, capacity, retention, recovery | [Records](../runkeep_nas/records.py) · [Store](../runkeep_nas/store.py) | [Archive tests](../tests/test_archive.py) cover retries, interrupted writes, corruption and shared bytes |
| CLI, SSH and receipts | [CLI](../runkeep_nas/__main__.py) · [Client and gateway](../runkeep_nas/client.py) | [Gateway tests](../tests/test_archive.py) exercise framing, denied operations and process round trips |
| Completed runs | [Selection](../runkeep_nas/selection.py) · [Plans and receipts](../runkeep_nas/runs.py) · [File checks](../runkeep_nas/receipts.py) | [Run tests](../tests/test_runs.py) exercise drift, retries, source holds and partial restore |
| On-demand reads | [Reader](../runkeep_nas/access.py) · [Consumer contract](on-demand.md) | [Discovery](../tests/test_evidence_index.py) checks exact receipt bindings. [Access](../tests/test_access.py) covers local, gateway and rebuilt reads. [Lifecycle tests](../tests/test_recovery_lifecycle.py) cover overlapping consumers, interrupted transfers and retry. |
| Output locations | [Storage boundaries](../runkeep_nas/receipts.py) · [Location guide](operations.md#choose-a-location) | [Destination tests](../tests/test_destinations.py) keep new outputs and transfer folders out of existing storage |
| Restore permissions | [Output creation](../runkeep_nas/staging.py) · [Windows descriptors](../runkeep_nas/_windows.py) | [Staging tests](../tests/test_staging.py) check access before transfer and before publication. [Operator tests](../tests/test_supervised_read.py) exercise interrupted reads and relocking. |
| Recovery | [Backup and rebuild](../runkeep_nas/backup.py) · [Operator guide](backup-and-restore.md) | [Backup tests](../tests/test_backup.py), [producer loss](../tests/test_receipt_backup.py) and [process exits](../tests/test_durability.py) cover independent checks and interruptions |
| Source tracing | [Parent traversal](../runkeep_nas/trace.py) | [Metadata tests](../tests/test_trace.py) distinguish broken links from bounded reads |
| First run | [Walkthrough](../runkeep_nas/demo.py) · [Demo tests](../tests/test_demo.py) | [Installed smoke test](../tools/check_install.py) executes outside the checkout |
| Dated event questions | [Question matching and source checks](../runkeep_nas/questions.py) · [Profile guide](questions.md) | [Question tests](../tests/test_questions.py) and [evaluation](../tools/evaluate_questions.py) cover time, identity, ambiguity and read limits |
| Repeated events and duration | [Timeline](../runkeep_nas/timeline.py) · [Queries](../runkeep_nas/time_queries.py) · [Guide](timeline.md) | [Timeline tests](../tests/test_timeline.py) cover bounds, provenance and incomplete inputs. [Simulation](../tools/evaluate_timeline.py) checks the sweep against every tick of small runs |
| Cross-run comparison | [Alignment and metrics](../runkeep_nas/comparison.py) · [Guide](comparisons.md) | [Comparison tests](../tests/test_comparison.py) check scope and evidence. An [independent simulator](../tools/evaluate_comparison.py) checks both clocks, clipping and ties |
| End-to-end verification | [Transfer check](../runkeep_nas/probe.py) | [Transfer tests](../tests/test_transfer.py) cover explicit writes, retries and pinned SSH clients. |
| MCP tools and semantic search | [Adapter](../runkeep_nas/adapter.py) · [Index](../runkeep_nas/semantic.py) | [Integration tests](../tests/test_integrations.py) use optional extras and local files |
| Offline catalog | [Exporter](../runkeep_nas/report.py) · [HTML template](../runkeep_nas/explorer.html) | [Report test](../tests/test_archive.py) checks escaping and default privacy |
| Contribution checks | [Repository guard](../tools/repo_guard.py) · [CI](../.github/workflows/checks.yml) | [Guard tests](../tests/test_repo_guard.py) use disposable Git repositories |

## Plan a new layout

[The producer planner](../runkeep_nas/packing.py) takes trusted logical
sources and request groups. It computes connected components, then bins
them under physical payload and expanded byte limits. [Planner tests](../tests/test_packing.py)
exercise alias verification and refusal. [Round trips](../tests/test_retrieval_layout.py)
cover actual vault reads with the standard receipt and reader.

## Verified retrieval in memory

[VerifiedReader](../runkeep_nas/retrieval.py) validates one receipt with the
existing run validator. It maps exact logical names to stored receipt paths,
preflights the whole selection, verifies the stored bytes and checks every
decoded member before caching a group. The host owns the scope, trusted
mapping, credentials, decoding policy and interpretation. State is local to
the reader. See [the contract](retrieval.md) and [failure tests](../tests/test_retrieval.py).

An optional [PNG consumer](../runkeep_nas/replay.py) computes a pixel digest
from verified bytes. It never opens a source path or shares decoded state
between calls. The host supplies the independent expected result.

## Trust boundaries

A vault is one trust domain. A project filter does not restrict access. The SSH gateway
can read, audit, restore and, unless configured read-only, ingest. Initialization, pins,
index construction and report generation remain local. The stdio adapter exposes a smaller
surface and requires explicit directories for file transfer. See [Connect a harness](connect-a-harness.md).

The archive detects divergence from the catalog. It cannot authenticate submitted claims
or detect coordinated replacement of both catalog and content. See [Security](../SECURITY.md)
before changing permissions, exporting data or testing recovery.
