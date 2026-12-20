# Runkeep

**Keep the evidence behind a run. Find the original file when you need it.**

A test failed last week. The retry passed. Which log explains the failure, which
recording goes with it, and can you still get both back? Runkeep stores finished
files with their run, producer, revision and source links. Separate runs can share
one copy of the same bytes. A restore checks the file against its SHA-256 digest.

**[MIT](LICENSE) · v0.4.0-rc.1 · Python 3.11+ · SQLite**

Runkeep now supports [on-demand reads](docs/on-demand.md). A reader
can open a log and its timing file together, even after both originals have
left the workstation. Try the [small example](examples/on_demand.py) with
generated data. For audio, [recover a recording and its cue](docs/on-demand.md#verify-an-audio-cue)
without installing a media library or opening a microphone.

Start on a local disk with Python's standard library. For remote storage, the
client can use an existing restricted SSH gateway. This software release
includes no device image, deployment scripts or hardware certification.

**Before removing any source**, verify an independent backup, restore the
selected files and test the application that uses them. Runkeep can preview
an offload. It never deletes your originals.

**Try the v0.4.0 release candidate** · [Read verified bytes on demand](docs/retrieval.md)
or [plan new packs](docs/retrieval.md#plan-new-packs-around-the-way-people-read-them)
so files that you usually request together fit in one part. Existing packs
need no migration. Run `python -B examples/verified_retrieval.py` and
`python -B tools/evaluate_layout.py` from this checkout with generated data.

## Try it in one minute

From the source directory, choose a new sibling folder on a local disk.

```sh
python -B -m runkeep_nas demo ../runkeep-example
```

Open the `library.html` path printed under `open`. The page works offline.

1. Select **Inspect the failed log**. The payment step took 3.42 seconds against
   a two-second limit. Follow **Used by** to see the finding and its other sources.
2. Select **build-185** in the chart. The retry took 0.48 seconds. Follow its
   cart fixture to **Same bytes** to see what the two runs shared.
3. Look in `restored/build-184`. The demo recovered the two run receipts from
   its backup, rebuilt a second vault and checked all eight files against
   their originals. Seven unique objects were enough. The two vaults on
   this disk still share the risk of a single disk failure.

The example creates only fictional files beneath the new folder and ignores
configured archive targets. Repeating it requires a different destination.
For a temporary example with JSON output, run `python -B examples/first_run.py`.

## Install the command line

Use a Python build with SQLite JSON and FTS5. Work on a local filesystem that
supports hard links and SQLite locking. From the source root, run
`python -m venv .venv`. Activate it in PowerShell with
`.\.venv\Scripts\Activate.ps1` or in a POSIX shell with `. .venv/bin/activate`.

```sh
python -m pip install .
runkeep-nas --version
runkeep-nas --help
```

A source install may fetch build tools. With a verified wheel, run
`python -m pip install --no-index --no-deps PATH_TO_WHEEL` in the environment.
The installed demo is `runkeep-nas demo NEW_FOLDER`. See [installation and compatibility](docs/operations.md).

## Choose your first workflow

- **Developers** can follow the [completed-run lab](docs/completed-runs.md)
  to save selected logs and a finding, then recover one file by receipt.
- **Agent authors** can start with the [read-only task](docs/agents.md)
  and use the CLI, Python or the optional [MCP adapter](docs/connect-a-harness.md).
- **Application authors** can [open evidence on demand](docs/on-demand.md)
  with a pinned receipt. Run `python -B examples/on_demand.py`
  to read a dataset and its units locally, then from the archive.
- **Operators** can [rebuild a vault](docs/backup-and-restore.md) before
  trusting a backup. Save trusted digests separately from the files they verify.

## Keep one file

From this checkout, with the environment active and `RUNKEEP_*` target settings
unset, use an unused directory outside the checkout. This example archives a
copy of the README. Initialization returns a vault ID. Save it separately.

```sh
runkeep-nas --vault ../trial-vault init
runkeep-nas --vault ../trial-vault put README.md --project guide --run first --agent collector --tag introduction --retention keep
runkeep-nas --vault ../trial-vault find introduction --project guide --run first
runkeep-nas --vault ../trial-vault audit
```

Replace `RECORD_ID` with the full `record.id` from `put`. Restore to a new path.

```sh
runkeep-nas --vault ../trial-vault restore RECORD_ID ../restored-readme.md
```

Check `verified`, `size` and `sha256`. A matching digest establishes a byte
match with the record. Authorship and the interpretation of a file require
separate evidence. For a persistent connection, pin the ID with `--expect`.

## Reference guides

| You want to… | Start here |
| --- | --- |
| Save a finished run, including a finding and its sources | [Review a file list, archive it and restore a subset](docs/completed-runs.md) |
| Automate a run without giving a model the keys | [Agent guide](docs/agents.md) · [Python, SSH and MCP](docs/connect-a-harness.md) |
| Rebuild on another disk or check an offload | [Backup, recovery and offload review](docs/backup-and-restore.md) |
| Investigate a result | [Trace source links and handle incomplete answers](docs/agents.md#follow-the-evidence) |
| Ask when something happened | [Reviewed events](docs/questions.md) · [Repeated events and durations](docs/timeline.md) · [Compare runs](docs/comparisons.md) |
| Search by meaning | [Optional local text index](docs/semantic.md) |
| Operate a vault | [Installation, capacity and rollback](docs/operations.md) · [Security boundaries](SECURITY.md) |
| Test a paired storage host | [Verified synthetic transfer](docs/connect-a-harness.md#verify-a-transfer) |
| Contribute as a person or a coding agent | [Contributing](CONTRIBUTING.md) · [AGENTS.md](AGENTS.md) · [Code map](docs/architecture.md) |
| Review the release | [Changes](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Release process](docs/releasing.md) |

## Know what is protected

- **One vault is one trust domain.** A project filter narrows search results.
  Every authorized reader of that vault can access every project in it.
- **Select closed files.** A plan lists explicit paths. No background scan or
  automatic upload runs. Metadata search is on by default. Text indexing is
  opt-in and reads up to 32 KiB per selected file. A timestamped answer needs
  a reviewed observation or log.
- **Separate retention from cleanup.** `scratch` enters review after 7 days,
  `standard` after 30, and `keep` stays held. Pins also protect parent records.
  `plan --in-days 30` estimates unique archive bytes. `review-offload` evaluates
  specific workstation copies. Neither changes files.
- **Protect the copies.** Runkeep supplies integrity checks. Encrypt sensitive
  media and backups separately. Keep live vaults out of source control and sync
  folders. A `report` is a private metadata snapshot. Only request `--previews`
  for images you trust.

The software is available under the [MIT license](LICENSE). Evidence and
separately obtained model files retain their own rights.
