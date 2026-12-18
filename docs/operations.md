# Install and operate Runkeep

## Choose a location

Use a private local directory on a filesystem that supports SQLite locking,
hard links and durable file writes. Keep the parent directory under your
control. Avoid links, junctions, network shares, cloud sync roots and shared
writable directories. Each vault has one audience. Put different trust groups
in different vaults. Encrypt media and backups where confidentiality matters.

Choose **separate directories** for the vault, a backup, a recovery vault,
receipts and restored files. An unused filename under `backup/objects` can
still invalidate the backup. Before creating output, Runkeep checks the
destination's ancestors for `runkeep.id` or the pair `manifest.json` and
`objects`. It checks the names without reading the files. A directory with
these markers is reserved even when another program put them there.
Select another location if refused. Leave the markers in place.

This is a check for recognizable storage layouts. An incomplete directory
may lack its markers. Keep failed attempts separate and avoid concurrent
changes to parent paths. Distinct paths alone cannot prove independent media.

The core targets Python 3.11 and newer with SQLite JSON and FTS5. The core
test suite runs on Windows, Linux and macOS. Windows does not use the POSIX
directory flush path. A process-interruption test cannot certify behavior
during power loss. Test your target filesystem separately.

On macOS the system temporary path can include a symbolic link. Runkeep
refuses linked ancestors. For an example that creates its own temporary
vault, select a physical temporary directory for that command only.

```sh
TMPDIR="$(cd "${TMPDIR:-/tmp}" && pwd -P)" python3 -B examples/verified_retrieval.py
```

For a persistent vault, choose a trusted private directory with no linked
ancestors. Do not rewrite or follow a path from an untrusted receipt.

## Protect recovery files on Windows

Use an existing private local parent. Verify the account, filesystem, free
space and expected record IDs before starting. Keep receipts outside the
recovery directory. Each recovery needs a fresh destination.

### Check what the file hash covers

Runkeep verifies the bytes of the selected file. An NTFS file can also
have named streams, such as the Windows `Zone.Identifier` download mark.
An ordinary restore does not reproduce those streams. In PowerShell,
`Get-Item -LiteralPath $path -Stream *` lists the streams on a local file.
Inventory them before considering removal. Review sensitive metadata
privately and preserve required streams and their association with the
original through an approved process. Verify recovery on the intended
filesystem. Keep the original if a required stream cannot be recovered.

### Protect the destination

On Windows, [Python's directory mode](https://docs.python.org/3.13/library/os.html#os.mkdir)
can allow local administrators as well as the current user. The updated
client supplies a [Windows security descriptor](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createdirectoryw)
when creating each restore directory and temporary file. It checks the owner
and protected access list before writing evidence. Only the process account
and SYSTEM receive explicit full access. Directory rules pass to new children.
The reader checks the file again before publishing it at the requested name.
It leaves existing directories and their permissions alone.

This applies to `restore` and `restore-run` in a build containing this change.
It does not retroactively protect existing files, backups, vaults or derived
media created by other applications. A separately pinned reader must be
reviewed and updated independently. Privileged administrators still control
the machine. Keep the computer and disk protected.

If the filesystem cannot create or report the requested permissions, stop.
Preserve any partial output for inspection. Do not grant broader access or
retry in a shared folder. Multi-file operations can leave earlier verified
files behind if a later file fails.

### Keep the lock record separate

The [PowerShell 7 example](../examples/Invoke-SupervisedRead.ps1) is for a
trusted Windows operator who already has authority for one supervised read.
It contains no device address, unlock command or credentials. Supply callbacks
from reviewed local code. Never read them from an archive or media file.

1. Choose an existing private `StagingRoot` and an unused `Journal` file
   outside it. Use separate local directories owned by the current account
   with full access for that account and SYSTEM only. Supply a unique list of
   one to 32 approved record IDs. No input can expand the selection.
2. `State` must verify the pinned device. Return exactly `locked` after
   confirming the empty mountpoint or `mounted-verified` after checking the
   vault identity, filesystem and mount protections. Throw on uncertainty.
3. `Unlock` and `Lock` perform only the authorized state transitions.
   `Read` receives a copy of the IDs and the staging root. Check the reader
   version and exact receipt before opening the device. Validate the response
   against those IDs and throw on failure, including nonzero native exit codes.
4. The example opens a new journal before unlock and holds the handle through
   relocking. Even when the read fails, it attempts to lock and checks status
   independently. It writes `locked-after` only on confirmation. Treat a
   missing final lock record or `lock-unconfirmed` as requiring an immediate
   device check. Never infer a lock from an exit code or a missing folder.

The journal records the approved IDs, event names and UTC times.
`read-returned` records a normal callback return. Verify the recovered bytes
and downstream study separately. Run the [synthetic tests](../tests/test_supervised_read.py)
without a device using `python -B -m unittest discover -s tests -p test_supervised_read.py`.
The example cannot guarantee relocking after loss of power or process termination.

## Install from a reviewed copy

Follow the [quickstart](../README.md#install-the-command-line). From an active
virtual environment, install only the extras needed by this process.

| Command from the source root | Purpose |
| --- | --- |
| `python -m pip install .` | Standard-library CLI, client, gateway and HTML export |
| `python -m pip install ".[mcp]"` | Optional local stdio server |
| `python -m pip install ".[previews]"` | Decode trusted JPEG, PNG and WebP previews |
| `python -m pip install ".[semantic]"` | Local text vectors, with [separately verified model files](semantic.md) |
| `python -m pip install -e ".[test]"` | Contributor environment with the pinned linter |

Installing from source or requesting extras can contact a package index. For
offline installation, verify the distribution digest against a separately
trusted checksum, then use `python -m pip install --no-index --no-deps PATH_TO_WHEEL`
for the core. Use a reviewed, platform-specific wheelhouse and hash-locked
requirements for offline extras. Run `python -m pip check`, `runkeep-nas --version`
and `runkeep-nas demo NEW_DIRECTORY` outside the checkout. If SQLite lacks JSON
or FTS5, install a compatible Python build before creating a production vault.

## Pin every unattended target

Run `init` once, locally, in a new directory. Record the returned `vault_id`
away from the archive. Set `--expect ID` on every later operation. Choose
`--vault PATH` for local use or `--ssh ALIAS --ssh-config CONFIG` for a
[paired host](connect-a-harness.md#verify-a-transfer). SSH always requires
the expected ID. To require a local filesystem mount, pass `--mount MOUNT`.
The gateway additionally needs its deployment-specific media checks.

Global options precede the command. With neither target flag, the CLI reads
`RUNKEEP_VAULT` or `RUNKEEP_SSH`. Never set both. An explicit target overrides
those two variables. `RUNKEEP_EXPECT` and `RUNKEEP_MODEL` are separate defaults.
Use a clean environment for initialization. `demo`, `check-backup` and `recover`
use their own explicit paths. They never select a source from the environment.

## Estimate capacity

`stats` exposes record and object counts, logical and stored payload bytes,
deduplicated bytes, free bytes and the configured reserve. SQLite, filesystem
allocation, staging, previews and other applications also use space. Actual
capacity decisions use the filesystem's free space at the time of each write.

- Choose the reserve at initialization with `init --reserve-mib N`. The default
  is 1024 MiB. Leave at least the reserve, the largest incoming unique object,
  a 4 MiB margin and room for database growth. No writer receives a quota.
- For a rough planning horizon, divide available bytes above the reserve and
  margin by a measured positive daily change in stored bytes. Include busy
  days and backups. Zero growth on one day cannot establish infinite capacity.
- `plan --in-days N` estimates possible archive savings after holds and
  dependencies. It counts a digest only when every reference is eligible.
  `pin ID` is a permanent local hold in this version. There is no unpin or
  deletion command. [Review workstation copies](backup-and-restore.md#review-workstation-copies)
  separately.

## Check health and recover

Before and after significant imports, check `stats`. Schedule `audit` during a
quiet period. It reads every object. Keep results private. Investigate a
changing identity, unexpected hold, growing staging list or shortage of free
space before continuing. The [operator recovery guide](backup-and-restore.md)
explains partial uploads, recovery checks and why one disk is insufficient.
Before using a dedicated host, separately check power, temperature, filesystem,
SSH access, firewall policy and safe refusal when storage is missing or incorrect.

## Upgrade and roll back

1. Stop writers. Record the current package version, vault ID, audit, counts,
   important lookups and a known file digest. Preserve the old environment.
2. Create and check a [logical backup](backup-and-restore.md). Rebuild a
   separate trial vault and compare known outputs. Test authentication and
   host policy changes separately.
3. Install the candidate in a new environment. Run the demo, open the trial
   vault with its new ID, run `audit`, trace a finding and verify a restore.
   Test any MCP host, preview or index you depend on.
4. With the operator's approval, switch the client or service to that
   environment. Confirm the intended vault ID and repeat the read checks.
   Reopen writers only after the checks match.
5. To roll back this candidate, stop writers, switch back to the preserved
   environment and repeat the checks. Preserve newer records. Never copy an
   older database over live objects or silently rebind an old client to a
   newly recovered ID.

The candidate keeps the existing record ID rules, SQLite schema and version 1
SSH protocol. There is no catalog migration. New clients can use the original
gateway operations for completed runs, traces and backups. Older clients do
not interpret the new plan, receipt or backup files. They can still work with
ordinary records. New checks refuse unexpected filesystem aliases, invalid
retention fields and malformed archive settings. Investigate failures before
switching back. See [release policy](releasing.md) for future format changes.

The second and third candidates read version 1 and 2 backups. The first reads only
version 1. Only `backup --receipt` produces version 2. Before a rollback,
retain a compatible recovery client and the trusted manifest digest for each
backup. To create a version 1 backup with this client, omit `--receipt` and
protect the run receipts separately. Keep the original backup intact.
