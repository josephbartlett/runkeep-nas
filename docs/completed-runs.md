# Archive a completed run

Use this workflow when a producer has closed its outputs and decided which ones
may leave the machine. A run can be a test job, an experiment, a sensor review
or an export. The producer knows when it is complete. Runkeep never watches a
folder or guesses which files belong together.

This exercise reuses the fictional input from the [quickstart](../README.md#try-it-in-one-minute).
Install the CLI, change into `runkeep-example`, and leave the original demo vault
alone. Choose a private folder outside Git. Use a local drive with hard links.
All output names below must be unused.

## 1. Select files and review the cost

```sh
runkeep-nas --vault lab init
runkeep-nas --vault lab plan-run finished/build-184 proposed.plan.json --project checkout --run trial-184 --agent browser-tests --revision checkout-r12 --keep checkout.log --keep timings.json --offload cart-fixture.bin --report finding.md --index-text checkout.log
```

Open `proposed.plan.json` as text. It contains the target ID, metadata, four
relative paths, roles, sizes, digests and text-index choices. Check the target
against `vault_id` from `init`. Confirm each source, especially logs that may
contain secrets. There are no uploaded records yet. Save the returned
`plan_sha256` in a separate trusted run log. A person or the producer's policy
must approve the selection before the next command.

| Selection | Archive rule | Local review |
| --- | --- | --- |
| `--keep PATH` | Keep the record and bytes | Preserve the workstation copy |
| `--offload PATH` | Keep the record and bytes | Consider the workstation copy only after recovery |
| `--scratch PATH` | Eligible for archive review after seven days | Local ownership stays with the producer |
| `--report PATH` | Keep one finding linked to all keep and offload records | Preserve it locally |
| Omitted | No read or upload | No change |

Repeat source flags as needed. Use at most 32 source entries and one report.
The report requires a retained source. If an intermediate supports the finding,
select it as retained evidence. Scratch entries stay outside the report's ancestry.
`--index-text PATH` opts a selected file into keyword indexing of its first
32 KiB as UTF-8. `--note` applies a description to each record.

Use exact relative paths with `/`, including on Windows. Nested names such as
`logs/test.log` work. Globs, hidden names, parent traversal, Windows device names,
links, reparse points and ambiguous case or Unicode duplicates are refused.
Keep the source and live vault separate. File names in the vault contain
only the basename. The external plan and receipt preserve the relative layout.
Protect both. Two identical files named `same.log` can share one record even
when one lives in `left` and the other in `right`. A
[backup with the receipt](backup-and-restore.md#preserve-the-run-layout)
can recover both paths and their separate workstation decisions.

`logical_bytes` is the sum of selected lengths. `unique_bytes` counts each
content hash once across this selection. `available_payload_bytes` subtracts
the configured reserve and 4 MiB margin. `fits_before_deduplication` compares
that estimate to `unique_bytes` before accounting for objects already in the
vault. It is advisory. Each new write rechecks space. Leave headroom for catalog
growth, other writers and the filesystem.

## 2. Store the reviewed set

Replace `VAULT_ID` and `PLAN_SHA` with the saved values. Keep every flag before
the subcommand in the position shown.

```sh
runkeep-nas --vault lab --expect VAULT_ID archive-run finished/build-184 proposed.plan.json kept.receipt.json --sha256 PLAN_SHA
```

Runkeep checks the complete selection before the first write. Each upload
checks its digest again. The finding follows its sources. Runkeep checks the
record IDs and both directions of each planned link before issuing a receipt
or previewing offload. It writes the receipt to a new file and returns its
`receipt_sha256`. Save the receipt and that digest independently of the vault.
The digest binds the exact document bytes. Editing or reformatting breaks it.

In a fresh lab, expect four new records and four new objects. Repeating the same
plan with an unused receipt path returns four replays, zero new objects and the
same receipt digest. Identical bytes under different metadata retain distinct
record IDs. Identical metadata and bytes share one record. A retry preserves
the original archive time.

**Writes commit per record.** A failure can leave complete earlier records.
Keep the source and plan. Check `audit` and investigate unexpected objects.
After the cause is resolved, retry with the same plan and a new receipt path.
If inputs changed, create and review a new plan under an appropriate run ID.
An upload receipt alone never authorizes deletion.

## 3. Find the report and retrieve one file

```sh
runkeep-nas --vault lab --expect VAULT_ID find report --project checkout --run trial-184
runkeep-nas --vault lab --expect VAULT_ID trace REPORT_ID
runkeep-nas --vault lab --expect VAULT_ID restore-run kept.receipt.json fetched --sha256 RECEIPT_SHA --only checkout.log
```

Use the full report ID from the search and the trusted receipt digest.
`trace` should show one finding and three sources. The last command writes a
new `fetched/checkout.log`. Omit `--only` to recover every path, or repeat it
to fetch a subset. If a later file fails, earlier verified files can remain.
Use a fresh directory for another attempt. See [backup and offload](backup-and-restore.md)
before considering any source removal.

Use one spelling for each folder in a selection, including case and Unicode
normalization. If an older receipt contains `data/a` and `Data/b`, retrieve each
with `--only` into its own new directory. This avoids merging distinct folders
on a filesystem that treats their names as equivalent.

## Adapt this to a producer

Use a distinct run ID per execution, including retries with different outcomes.
Store the producer role and the revision it actually reports. Preserve existing
local-only decisions, ownership and holds. Link the summary to its exact inputs.
For software checks, compare the same test IDs and retain skipped and missing
cases. For a continuous measurement, preserve the reviewed time window and
precision. The same revision alone cannot establish identical test conditions.

The [Python example](../examples/completed_run.py) uses this contract on a
temporary directory. The [agent guide](agents.md) explains status handling
and what can be delegated.
