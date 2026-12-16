# Open evidence on demand

An existing reader might need a sensor table and its units file, or a recording
and its timing metadata. Give Runkeep the exact paths and a trusted run receipt.
It checks the originals first. If a member is missing, it recovers the selected
set together. The reader gets the layout it expects, including nested folders.

**Available since v0.2.0** · The current release reports `0.2.1` when you
run `runkeep-nas --version`. Existing version 1 run receipts work as they are. The v0.1.1
client can still restore files with its original commands.

## Try it

From the repository root, with Python 3.11+ and no configured archive targets:

```sh
python -B examples/on_demand.py
```

[The example](../examples/on_demand.py) creates a fictional sensor run and
calls the same CSV reader twice. The producer has both files. The second folder
is empty. Both readings report 21 °C. The second request recovers the pair,
skips an unrelated binary file, and leaves zero temporary files.

## Verify an audio cue

A recorder writes a WAV and a JSON file that marks the expected peak.
The playback tool needs both files from the same run. Try this synthetic
[example](../examples/audio_pair.py) from the source directory.

```sh
python -B examples/audio_pair.py
```

It generates one second of 8 kHz mono audio, with a single pulse and a
cue at sample 2,000. The reader receives a verified pair in a private
temporary directory. Python's `wave` module decodes the samples and the
example compares the measured peak with the cue. No sound device or
external dependency is needed.

Expect `access` to be `recovered`, `peak_sample` to be `2000` and `time_ms`
to be `250.0`. The producer's files stay in place. Passing `source=None`
forces the archive path even while the originals exist. A mismatched cue
raises an error. Closing the context releases the recovered files.

## Connect a reader

Keep the receipt and the SHA-256 returned by [archive-run](completed-runs.md)
in separately trusted places. A digest calculated from an untrusted receipt
at read time cannot establish that it is the right receipt.

```python
from runkeep_nas.access import EvidenceIndex
from runkeep_nas.client import Client


def read_trial(receipt, trusted_pin, source, scratch, vault, consume):
    index = EvidenceIndex([(receipt, trusted_pin)])
    ref = index.one(project="climate", run="trial-7", path="sensors/readings.csv")
    with ref.open(
        companions=["sensors/units.json"],
        source=source,
        scratch=scratch,
        connect=lambda: Client(vault, expect=ref.vault_id),
        max_bytes=4 * 1024**2,
        reserve_bytes=2 * 1024**3,
    ) as view:
        result = consume(view.path, view.file("sensors/units.json"))
        return result, view.access
```

Pass an existing producer directory as `source`. Pass `None` when the entire
directory is gone or when an archive-only replay is required. An explicitly
supplied source root must exist. A typo, an unreadable input, a link or a
digest mismatch stops the request. To test a backup, explicitly use the backup
route described below.

- **Discovery** reads 1–64 local receipt files, each at most 1 MiB. It checks
  every digest, plan, ID and parent binding. It never scans the workspace or
  contacts a vault. `index.find(project=...)`, `index.find(run=...)` and
  `index.find(path=...)` accept any nonempty combination of exact filters.
  Paths use forward slashes, relative to the original run. A record ID alone
  can name identical content at more than one location.
- **Selection** with `one` requires all three fields and one unambiguous result.
  If several receipts describe that path, choose a trusted receipt explicitly.
  If the harness already has the receipt, call
  `open_evidence(receipt, trusted_pin, path, record_id=expected_id, ...)`
  from `runkeep_nas.access` directly. A primary and its companions must be in
  the same receipt. Opening a reference rechecks the receipt against its pin.
- **Local access** verifies each present member against the recorded size and
  SHA-256. A complete match needs neither a client connection nor scratch
  space. Even if another file is missing, a changed member stops the read.
- **Recovery** calls the zero-argument `connect` factory only after selection
  and space checks. It verifies the vault ID, each transfer and the readback.
  It never fills in part of a set from a different provider. Client, storage
  or verification errors propagate. Nothing retries against a second provider.
- **Consumption** must finish inside the context. Close file handles, subprocesses
  and memory maps before returning. Keep the measured result and durable binding.
  A returned lazy iterator might still need a path that cleanup has removed.

### Space and privacy

The default selection limit is 64 MiB, including companions. It counts each path,
even when two records share storage. This bounds the selected logical bytes.
Verification can read bytes more than once. The default free-space floor on the
recovery volume is 1 GiB. Before connecting and before each file, Runkeep checks
that free space covers the remaining selection, the floor and a 4 MiB margin.
It checks the floor again before handing back the result. If another writer
has consumed that reserve, Runkeep refuses the handoff and attempts cleanup.
This check cannot reserve disk space. Include concurrent reservations in the
floor or use your scheduler's admission check.

Choose an operator-controlled local scratch parent outside the producer, vaults
and backups. Do not share it with untrusted writers. New directories and files
are private (0700 and 0600 on POSIX, protected user and SYSTEM access on
Windows). They contain plaintext. Use a protected volume for sensitive data.
Consumers must treat source and recovered inputs as read-only. Use trusted
readers. The context manager does not sandbox the consumer.

With `scratch=`, Runkeep removes only its own checked outputs on normal return,
reader error or failed transfer. A changed identity, added file, open Windows
handle or interrupted process can leave private files. A cleanup error names the
directory to inspect. Stop readers and review that directory before retrying.
Never delete the scratch parent as a recovery strategy. With `destination=`,
a successful recovery belongs to the caller and survives context exit. An
existing destination is never used for recovery.

### Concurrent readers and interrupted transfers

Give each consumer its own context. They may share a private scratch parent.
Each recovery creates a different child directory, even for an identical
selection. Budget the sum of all copies and allow for filesystem overhead.
If two callers race for the same retained destination, only one can create
it. Never read a directory merely because it has appeared on disk. Wait for
the context to yield or the CLI to exit successfully.

1. After a failed transfer, keep the receipt and its trusted digest. Stop the
   affected reader. Other contexts can finish with their own verified copies.
2. A killed process may leave plaintext, including a verified first file and a
   partial companion named `.restore-*`. Treat the entire attempt as incomplete.
   Preserve any unrecognized files for inspection. Runkeep never adopts or
   sweeps another attempt's directory.
3. Check space again. Retry the same selection from the beginning using a fresh
   destination or a new context with the same scratch parent. Compare the
   returned bindings and test the consumer before relying on the result.

The [recovery exercise](../CONTRIBUTING.md#test-storage-and-recovery)
reproduces overlapping readers and transfer failures using generated files.

## Command line

For a disposable demonstration, use the [checkout example](../README.md#try-it-in-one-minute).
The following PowerShell reads the example's own proof as a convenience for
fictional data. For real use, supply your independently stored pins.

```powershell
python -B -m runkeep_nas demo ../access-demo
$proof = Get-Content -Raw ../access-demo/proof.json | ConvertFrom-Json
$pin = $proof.receipts.'build-184'
$receipt = '../access-demo/receipts/build-184.json'
python -B -m runkeep_nas locate --receipt $receipt $pin --run build-184 --path checkout.log
python -B -m runkeep_nas resolve $receipt checkout.log --sha256 $pin --companion timings.json --source ../access-demo/finished/build-184 --destination ../access-demo/pair
python -B -m runkeep_nas --vault ../access-demo/vault --expect $proof.vault_id resolve $receipt checkout.log --sha256 $pin --companion timings.json --archive-only --destination ../access-demo/pair
```

The first resolve uses the producer and leaves the destination unused. The
second reads only the log and timings from the vault into a new folder. Pass
`--vault` and `--expect` on a `--source` request too when you want automatic
recovery on a miss. Use a new destination for every archive read. To require an
additional primary identity, pass `--record-id`. Use `--max-bytes` for the total
and `--reserve-mib` for the floor. The CLI leaves successful outputs available
for a separate program. Use Python for automatic cleanup.

### Reading an independent rebuild

After [verified recovery](backup-and-restore.md), a rebuilt vault has a different
ID. Require archive-only access, the receipt's original ID and a separately
trusted rebuilt ID. A mismatch fails before handing off any data.

```powershell
python -B -m runkeep_nas --vault ../access-demo/recovered --expect $proof.recovered_id resolve $receipt checkout.log --sha256 $pin --companion timings.json --archive-only --recovered-from $proof.vault_id --destination ../access-demo/rebuilt-pair
```

In Python, omit `source`, supply `recovered_from=ref.vault_id` and
`expected_vault=rebuilt_id`, and connect to the rebuilt vault with its new ID.

## Read the result

| Field | Meaning |
| --- | --- |
| `locate.count`, `matches` | Number and list of exact references. Zero is an ordinary miss. More than one requires disambiguation. No payload availability is implied. |
| `receipt`, `receipt_sha256` | Local receipt path and trusted pin on a match. The paths in the result can be private. |
| `access` | `local` means all selected originals verified. `recovered` means the complete selection came through the client. |
| `root`, `temporary` | Current filesystem root and whether Runkeep will clean it up on context exit. Use only the named members under this root. |
| `project`, `run`, `original_vault_id`, `vault_id` | Receipt provenance and selected provider ID. A local hit reports the original ID without opening a vault. |
| `files`, `verified_bytes` | Primary followed by companions, with each relative `path`, `record_id`, `sha256` and `size`, plus the logical total for the selection. |

The CLI returns JSON on success. A failed operation returns a nonzero exit
code. Check the exit code before using any path. Discovery does not grant
access, a successful read does not authorize deletion, and the reader does
not intercept absolute filesystem links. Existing applications must opt in.
