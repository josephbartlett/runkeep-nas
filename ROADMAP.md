# Runkeep roadmap

Runkeep keeps the evidence behind a result accessible after the working
directory is gone. The archive owns bytes, identity and links. Each project
owns the interpretation, time model and decision about which files to keep.

## v0.1.0 · Software

| What you can do | How to verify it |
| --- | --- |
| Try the archive on a local disk | [Create a fictional checkout and inspect its two runs](README.md#try-it-in-one-minute) |
| Recover the exact file behind a finding | [Archive a selection, follow the links and restore one path](docs/completed-runs.md) |
| Prepare to free workstation space | [Verify a backup, rebuild and preview what remains held](docs/backup-and-restore.md) |
| Connect a harness | [Start with read-only access](docs/agents.md) and [choose a client](docs/connect-a-harness.md) |
| Investigate repeated events | [Identify coverage gaps](docs/timeline.md) and [compare runs](docs/comparisons.md) |

The core requires Python 3.11+ with SQLite. The optional integrations have
their own dependencies. A private local filesystem is the simplest starting
point. The SSH client needs an existing, independently secured endpoint.

## v0.2.0 · Open evidence on demand

An application can ask for a run and a path, get verified data in its
expected layout and release temporary space when it closes the reader.

| Milestone | How to verify it |
| --- | --- |
| Find exact references in pinned receipts | [Locate a log](docs/on-demand.md#command-line) across runs. Refuse ambiguous requests. |
| Prefer a complete local selection, recover missing inputs together | Run [the sensor example](examples/on_demand.py) and compare the two readings. |
| Support ordinary media readers | [Recover a WAV and its cue](docs/on-demand.md#verify-an-audio-cue) and check the sample offset while the originals remain present. |
| Verify archive-only and independent recovery | Exercise the [rebuilt vault](docs/on-demand.md#reading-an-independent-rebuild) with both IDs. |
| Protect the workstation | [Test](tests/test_access.py) capacity drops, damaged inputs, locked archives, interrupted transfers and scratch cleanup. |

Runkeep reads existing version 1 receipts. [Exercise concurrent readers](CONTRIBUTING.md#test-storage-and-recovery)
and [retry an interrupted transfer](docs/on-demand.md#concurrent-readers-and-interrupted-transfers)
before adoption. Project-specific adapters stay outside the core. Direct
filesystem links still require an application integration.

## v0.3.0 · Automatic verified retrieval

The [on-demand reader](docs/retrieval.md) lets applications consume verified
bytes from ordinary receipts and host-mapped packages without a staging directory.

| Milestone | Evidence to require |
| --- | --- |
| Read only the objects behind the requested paths | [Try the report and sample example](examples/verified_retrieval.py) and compare cold and warm loads |
| Preserve exact identity and isolation | [Test](tests/test_retrieval.py) equal-content paths, wrong scope, incomplete transfers, corrupt siblings and late decoder failures |
| Integrate existing consumers | Check rendered or computed results against trusted baselines with source fallback denied |
| Prepare for release | Validate a fresh install, verify supported platforms and review compatibility, resource limits and rollback |

Keep private project bindings and deployment decisions with the host. Ship
only after separate release review. Existing file-based readers remain supported.

## v0.4.0 · Retrieval performance · Release candidate

Keep the same receipt and storage formats. Measure time to first verified
result separately from repeated reads during one bounded operation.

| Target | Check |
| --- | --- |
| Keep related files in one part on new runs | [Compare layouts](tools/evaluate_layout.py) using fresh readers, shared inputs and verified aliases |
| Reduce repeated work on large groups | [Benchmark](tools/evaluate_retrieval.py) setup, cold verification and warm reads against the previous release |
| Preserve verification on faster paths | [Exercise](tests/test_retrieval.py) distinct identities, wrong roles, damaged siblings, late errors and cache release |
| Compare decoded images | [Check PNG replay](tools/evaluate_replay.py) against reference RGBA pixels with the optional previews dependency |
| Verify the actual application | Match its ordered results and output digests, record memory and provider calls, then test rollback |

Keep private application measurements separate from reusable fixtures. Review
platform results, compatibility and release approval before shipping.

## Further software priorities

1. Make it easier to explain why a file must stay local. Show which receipt,
   parent, shared use or external hold still needs attention. Keep the final
   removal decision with the operator.
2. Improve interrupted transfers for large files. Require a verified prefix,
   bounded temporary storage and a final digest before issuing a receipt.
3. Test larger catalogs and more filesystems. Publish repeatable measurements
   using generated data. Preserve compatibility with existing vaults.

## Separate appliance work

Deployment is deferred. Before recommending a hardware configuration, test
missing and wrong media, recovery from a separately protected key and header
on a disposable clone, denial from a second client, rollback, capacity refusal
and interrupted power. Keep these exercises away from the only copy of data.
Software tests alone cannot establish hardware readiness.

See the [contributor checks](CONTRIBUTING.md) and [release process](docs/releasing.md).
