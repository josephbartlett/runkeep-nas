# Contributing to Runkeep

A good first change starts with a small, reproducible failure. For example, store the
same log under two run IDs, hold one record, and check how many bytes the retention
preview counts. Use [the code map](docs/architecture.md) to find the responsible test
and implementation. Coding agents should also read [AGENTS.md](AGENTS.md).

For a bug report, describe the environment, a synthetic reproduction and the expected
and actual results. For a proposal, describe the workflow, what should change and
how to verify it. Report suspected vulnerabilities [privately](SECURITY.md).

## Set up locally

Use Git and Python 3.11 or newer with SQLite FTS5 and JSON support. Work on a local
filesystem that permits hard links. Start with `git status --short --branch` and create
a short-lived branch with a purpose-based name such as `fix/retention-estimate`.
Preserve unrelated edits. Keep archives outside the checkout.

```sh
python -m venv .venv
```

Activate with `.\.venv\Scripts\Activate.ps1` in PowerShell or `. .venv/bin/activate`
in a POSIX shell. Then install the pinned development tool.

```sh
python -m pip install -e ".[test]"
```

The core suite and example also work directly from source with no package installation.
Use a clean shell with no live archive or SSH target configured. Run tests against
temporary, fictional inputs only. These checks run without a storage appliance.

## Check a change

1. Reproduce the behavior and add a regression case. Keep each change focused. Update the
   relevant guide and examples when commands, output or assumptions change.
2. Run the following from the repository root, **before `git add`**. Staging already
   writes objects into Git, even if a subsequent commit fails.

```sh
python -B -m unittest discover -s tests -v
python -B examples/first_run.py
python -B examples/completed_run.py
python -B examples/on_demand.py
python -B examples/audio_pair.py
python -B examples/verified_retrieval.py
python -B tools/evaluate_retrieval.py
python -B tools/evaluate_layout.py
ruff check .
ruff format --check .
python -I -B tools/repo_guard.py worktree
```

3. Stage only the files you reviewed. Check the staged diff and actual index.

```sh
git diff --cached --check
git diff --cached
python -I -B tools/repo_guard.py staged
```

4. Use a commit subject that describes the change. Before pushing, run
   `python -I -B tools/repo_guard.py history`. To check proposed commit or review text
   before it reaches Git or a hosting service, use `python -I -B tools/repo_guard.py message PATH`
   with a plain text draft outside this checkout.
5. Open a pull request when authorized. Give a reproduction, actual results, skipped
   checks and any compatibility or recovery impact. The maintainer reviews and merges.
   A green check does not authorize deployment, publication, device changes or data removal.

### Optional coverage

| Changed area | Additional check |
| --- | --- |
| Runs, backups or storage | Run `python -B tools/evaluate_storage.py`. Increase `--mib` on a disposable disk for a larger check. See [storage testing](#test-storage-and-recovery). |
| Installation or documentation | Install a newly built wheel in an empty environment. Run `python -I -B tools/check_install.py` and the [completed-run lab](docs/completed-runs.md). |
| MCP or directory boundaries | Install `python -m pip install -e ".[mcp]"` and rerun the suite. It starts a local stdio process. |
| Timeline queries | Run `python -B examples/shift.py` and `python -B tools/evaluate_timeline.py`. Check starts, stops, unresolved counts and review boundaries. |
| Run comparisons | Run `python -B examples/service.py` and `python -B tools/evaluate_comparison.py`. Check shared coverage, request order, ties and withheld results against the [guide](docs/comparisons.md). |
| Semantic search | Run `python -m pip install -e ".[semantic]"`, verify the [separate model files](docs/semantic.md) and set `RUNKEEP_TEST_MODEL` to that local directory before rerunning tests. |
| Previews | Run `python -m pip install -e ".[previews]"` and inspect a report built from trusted synthetic images. Check the default export omits image content. |
| SSH transfer | Exercise the local synthetic transfer tests. Device acceptance is a separate operator decision. |

Report optional skips as skips. Never fetch private fixtures or point a test at a real vault
to make a check pass.

Before shipping, build from a clean checkout with `python -m build` and run
`python -I -B tools/check_sdist.py`. It compares each tracked file with the
source archive, including the PowerShell examples. Review generated metadata
and wheel contents separately.

## Test storage and recovery

The [storage exercise](tools/evaluate_storage.py) creates one synthetic file
in a temporary producer directory. It plans, uploads, retries, backs up and
rebuilds. After offload review, the producer directory expires. Each retrieval
then checks the independent original hash. The command accepts size and repeat
counts only. It needs at least 1 GiB of free space plus five payloads.

```sh
python -B tools/evaluate_storage.py --mib 128 --repeats 5
```

Check `new_bytes_on_retry`, `preview_unique_bytes`, `verified_retrievals` and
the median, minimum and maximum restore times. A change in filesystem free
space can include concurrent activity. Results on one disk cannot demonstrate
fault isolation. [Durability tests](tests/test_durability.py) terminate a
disposable writer in three places. Power loss still requires disposable hardware.

The [concurrent recovery exercise](tools/evaluate_recovery.py) holds verified
pairs open in separate readers on the original vault and a rebuild. It
interrupts a further transfer before the first payload byte, halfway through,
one byte short and just before verification. It checks the surviving readers,
a fresh retry, both archives, the source and cleanup.

```sh
python -B tools/evaluate_recovery.py --mib 8 --readers 4 --reserve-mib 1024
```

Choose 2–8 readers and 1–128 MiB per payload. Leave the reserve plus
`(readers + 5) × payload size + 32 MiB` free in the temporary directory.
Allow more for other work and filesystem allocation. Each entry in `stops`
counts the open recovery files and their allocated bytes at that interruption.
`max_observed_scratch_file_bytes` is the largest of those four measurements.
The producer, vaults, backup, directory overhead and unsampled peaks are
outside that number. To repeat with a different floor, set `--reserve-mib`
to the free space your workstation needs.

## Keep Git free of private data

Keep real evidence, private conversations, identifying details, credentials and host
configuration out of Git. This includes screenshots, transcripts, previews, catalogs,
indexes, recovery material and exports. Describe the general problem in your own words.
Use fictional data and role names such as `collector`. Keep model selection and unreleased
model names outside the repository, including paths, branch and tag names, commit
identities, messages, trailers, issues and pull requests.

[The guard](tools/repo_guard.py) checks small UTF-8 source files up to 1 MiB each.
It allows the packaged HTML template and rejects other HTML exports, binary files,
links and private directories. Review the extension list when introducing a new source
format. A restricted release marker and several common credential formats are checked
without storing private names in the project. For extra local checks set
`RUNKEEP_PRIVATE_TERMS_FILE` to an absolute path outside Git containing one literal
term per line. Keep that file private. Matching ignores case and normalizes Unicode.
For names with at least six letters or digits, the guard also checks variants
with spaces, hyphens, underscores, slashes or periods between the words.
Keep this list outside the project. Review short abbreviations separately.

| Check | What it sees |
| --- | --- |
| `worktree` | Tracked files on disk and non-ignored new files |
| `staged` | The actual index, including force-added files, plus Git identities |
| `history` | Reachable snapshots, blobs, refs, commits and annotated tags in a full clone |
| `message` | A local text draft or a proposed commit message |

The guard reports a reason and a short object or path fingerprint without printing
the matching content. Inspect failures locally. If sensitive material was already
staged, committed or pushed, stop sharing it and contact the maintainer privately.
Removing the visible file may leave copies in history or caches. Do not rewrite shared
history on your own. See [Security](SECURITY.md).

### Optional local Git hooks

Review [the installer](tools/install_hooks.py) and [guard](tools/repo_guard.py) first.
Run this once per clone using a Python installation you intend to keep.

```sh
python -I -B tools/install_hooks.py
```

The installer copies the reviewed guard to the clone's Git hooks directory and records
the current Python executable in four hook scripts. They check names when Git updates
local branches and tags, the index before commit, the commit message, and outgoing refs
and history before push. Switching branches leaves this copy unchanged. A custom
`core.hooksPath` or a conflicting hook stops installation. No global settings change.

To refresh or remove the hooks, locate the directory with `git rev-parse --git-path hooks`.
Inspect `pre-commit`, `commit-msg`, `pre-push`, `reference-transaction` and
`runkeep-guard.py`. Move only Runkeep's copies to a private backup outside the checkout.
Rerun the installer from a reviewed revision to refresh them.

## Review and enforcement

[CI](.github/workflows/checks.yml) checks pull requests and pushes to `main` on Linux
with Python 3.13 and Windows with Python 3.11. It checks fetched history and pull request
text, runs the core suite and example, installs the package, checks the CLI and runs Ruff.
It uses read-only repository permissions
and no deployment secrets. Optional integrations and physical-device tests stay separate.

Local [Git hooks](https://git-scm.com/docs/githooks) can be bypassed. CI runs **after**
upload and has no access to private local terms. Neither can infer confidentiality, detect
every secret or approve a change. Inspect the diff, attribution and review text yourself.
Review edits to workflows, hooks, policy and tests especially carefully. Do not assume
branch protection is enabled.

For changes to the catalog, record IDs, retention, the wire protocol, CLI receipts or
agent permissions, describe what existing clients and vaults will observe. Include a
failure case and a recovery path. Use [the security guide](SECURITY.md) for private reports.
Contributions to the software use the [MIT license](LICENSE).

Summarize user-visible changes under [Unreleased](CHANGELOG.md). Follow the
[versioning and release guide](docs/releasing.md) when preparing a release. Ordinary
contributions do not create tags or change repository visibility.
