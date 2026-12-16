# Backup, recovery and offload review

A successful upload proves too little to retire a source. Keep the original,
a verified archive, an independently protected backup and trusted receipts.
Practice restoring where the original vault is unavailable. The live archive,
backup and workstation can all contain sensitive data. Runkeep does not encrypt
any of them.

## What to keep separately

- The vault ID recorded at initialization, acquisition receipts, original file
  digests and producer decisions about ownership and holds.
- The backup directory **and a trusted record of its manifest SHA-256 stored
  separately**. A digest copied from an untrusted backup cannot authenticate it.
- Any disk-encryption recovery material and protected volume-header backup.
  Test those independently on a trusted host. A logical backup of an unlocked
  vault cannot recover the encryption key or replace the volume header.

Use controlled, private directories on tested local filesystems. A second
folder, partition or drive letter cannot establish physical independence.
Check the real media, controller and failure domains with the operator.
If using a remote source, the backup destination is on the **client**.

## Make a logical backup

The following commands continue the [completed-run lab](completed-runs.md).
For the lab, `copy`, `rebuilt` and `extracted` are disposable sibling directories. For
valuable data, place the backup and recovery destination on appropriate
independent media. All destination parent directories must already exist.
Keep new files outside every existing vault and backup. For example, use
`recovered/` beside `copy/`. Putting `copy/recovered/` inside the backup
would change its inventory. See [location checks](operations.md#choose-a-location).
If an earlier client already mixed their contents, preserve the entire
directory. Investigate the extra entries and verify a separate reconstruction
against independently held hashes before considering any cleanup.

1. Stop all writers, including holds and index jobs. Keep them stopped until
   the backup returns. Run `audit` and reconcile any findings first.
2. For this lab, include the run receipt. Replace `VAULT_ID` with the original
   ID and `RECEIPT_SHA` with the trusted digest returned by `archive-run`.
   Choose an unused backup destination.

```sh
runkeep-nas --vault lab --expect VAULT_ID audit
runkeep-nas --vault lab --expect VAULT_ID backup copy --receipt kept.receipt.json RECEIPT_SHA
```

For a paired host, replace the local target with
`--ssh ALIAS --ssh-config TRUSTED_FILE --expect VAULT_ID`. The gateway needs
only `stats`, `find`, `audit` and `restore`. There is no remote maintenance step.
Allow enough time to hash the archive twice and transfer one copy of each
unique object. The client leaves 1 GiB free by default. Set `--reserve-mib` on
`backup` to change the backup destination's reserve.

3. Save `manifest_sha256` outside `copy`. Recheck the directory against that
   saved value before trusting it.

```sh
runkeep-nas check-backup copy --sha256 BACKUP_SHA
```

The directory contains only `manifest.json` and `objects/SHA256` files. The
manifest records the original vault ID, reserve, and all records in insertion
order. The client compares the inventory and audit
before and after transfer and writes the manifest last. This detects observed
changes. It cannot freeze other writers. The current limits are 50,000 records
and a 64 MiB manifest. An incomplete folder has no trusted success receipt.
Preserve it for investigation and retry into another new folder.

## Preserve the run layout

The archive keeps basenames. The receipt keeps the relative paths and which
workstation copies the producer wanted to retain. If the workstation fails,
the vault alone cannot reconstruct those decisions.

| Choice | Contents and compatibility |
| --- | --- |
| Omit `--receipt` | `runkeep/backup/1` stores the vault catalog and objects. Keep a protected external copy of each receipt. |
| Repeat `--receipt FILE SHA256` for selected runs | `runkeep/backup/2` also stores those exact Runkeep receipts in the manifest. Use the second candidate or newer to recover. |

Both options copy the **whole vault**. The receipt selection controls which
producer paths are included. Check the backup destination's access before
including these paths. Runkeep never scans a folder to find receipts. For
Python, pass `receipts=[(path, trusted_digest)]` to `backup`. Check each digest
against the value saved at acquisition. Keep those values and the new manifest
digest separately from the backup.

The client checks each receipt's exact bytes, vault ID, plan digest, record
IDs, metadata and parents. Use unedited receipts from `archive-run`. The limits
are 256 distinct receipts, 1 MiB each and 16 MiB combined, all within the
64 MiB manifest. A malformed or foreign receipt stops the backup before any
payload is copied.

For this lab, `backup` and `check-backup` should report one digest in
`receipt_sha256s`, four paths in `receipt_files` and zero in
`records_without_receipts`. Compare the **exact digest list** with the runs
you selected. A single record can appear at several paths or in multiple
receipts. Zero uncovered records alone cannot prove every layout was saved.

## Recover without the source

Disconnect from the source, or otherwise establish that these commands cannot
use it. `recover` and `check-backup` ignore ambient target settings. Provide
only explicit local paths. For recovery to a required mount, use the global
`--mount MOUNT` before `recover`. This checks the vault location only. Choose
the receipt destination separately. Do not pass the original vault as a target.
Use `vault_id` from `recover` as `NEW_ID` in the next two commands.
Replace `RECEIPT_SHA` in **both** the filename and the digest argument.

```sh
runkeep-nas recover copy rebuilt --sha256 BACKUP_SHA --receipts-to extracted
runkeep-nas --vault rebuilt --expect NEW_ID audit
runkeep-nas --vault rebuilt --expect NEW_ID restore-run extracted/RECEIPT_SHA.json recovered-files --sha256 RECEIPT_SHA --recovered-from VAULT_ID
```

Expect `receipts_written` to be one. Runkeep writes each receipt to
`DIGEST.json` in a new, private directory outside the backup and vaults.
In Python use `recover(..., receipts_to=path)`. Omit this option to rebuild
only the vault. For a version 1 backup, omit it and supply your original
external receipt to `restore-run`.
If recovery fails, preserve partial output and retry with new paths.

Runkeep checks both the backup and the rebuilt archive. A fresh vault ID
prevents an accidental switch of trust.
The evidence IDs, archive times, revision, pins, parent links, retention and
text-index choices survive. Search terms are rebuilt. Rebuild optional
[semantic vectors](semantic.md) separately. The live database file, old vault
marker, system configuration, SSH keys and encryption secrets are excluded.

Compare every extracted file with the producer's prior digest. Reproduce at
least one important finding. Check a pinned record and its ancestry. Keep the
old vault and receipts. Any transfer of service to the new ID, including
gateway settings, host trust and rollback, is a separate operator decision.

## Review workstation copies

Reconnect to the original archive for this step. Supply the original run
receipt and the checked backup and rebuilt vault. The restored vault must
still match the backup inventory. Use `--hold PATH` for each known local hold.

```sh
runkeep-nas --vault lab --expect VAULT_ID review-offload finished/build-184 kept.receipt.json --sha256 RECEIPT_SHA --backup copy --backup-sha256 BACKUP_SHA --recovered rebuilt
```

The review refuses a backup or recovery vault nested inside other storage
recognized by Runkeep. It verifies the backup, audits the entire recovery, checks every
selected record and reads the corresponding payloads from both archives.
It rehashes the selected workstation files. A changed pin, changed source,
missing record, wrong identity or corrupt object stops the check. On a remote
archive this may transfer substantial data. Schedule it deliberately.

- Only `offload` entries are considered. An explicit hold, pin or protected
  copy in the same selection protects every matching digest in that selection.
- `receipt_in_backup` checks whether this exact receipt is embedded. If false,
  `operator_checks` includes `separate-receipt`. Locate and verify an independent
  copy before relying on the preview. The same records can appear in a
  different receipt with different workstation decisions.
- `candidate_logical_bytes` sums candidate file lengths. `candidate_unique_bytes`
  counts identical content once. Neither predicts exactly how much disk space
  the filesystem will return. Other runs, open handles, snapshots, compression
  and external holds are outside this estimate.
- `preview_only` stays true, `deletion_authorized` stays false and `bytes_removed`
  stays zero. The operator must still verify independent media, source ownership,
  other dependencies and current authority. A rehearsal on one disk cannot
  satisfy that decision. Runkeep has no source cleanup command.

## When something fails

| Observation | Action |
| --- | --- |
| Wrong vault ID or missing mount | Stop. Check device and path. Never initialize a replacement at the missing path. |
| Audit lists `staging` | Preserve the interrupted file. Keep producers stopped and reconcile against the original. A retry leaves old staging evidence intact. |
| Audit lists `unreferenced` | An object may have been installed before the record committed. Investigate it. A retry of the same input can verify and reuse it. |
| The caller lost its receipt | Inspect the run and retry the approved plan into a new receipt path. Check counts and IDs. |
| A checksum or catalog check fails | Preserve the suspect vault. Use an independently trusted backup and a new destination. Never substitute a new checksum for the one that failed. |
| Recovery stops partway | Treat the destination, including any `.building` folder, as incomplete. Preserve diagnostics and use a fresh path. |

The [storage exercise](../tools/evaluate_storage.py) runs this sequence with
generated input and records retrieval latency after the temporary producer
folder expires. It has no argument for selecting existing source material.
