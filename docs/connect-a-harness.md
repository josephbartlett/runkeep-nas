# Connect a harness

This guide is for programs that use Runkeep. For work on the repository itself, start with [the contributor guide](../CONTRIBUTING.md) and [coding agent instructions](../AGENTS.md).

For a closed set of files, start with [completed runs](completed-runs.md) and
[the producer example](../examples/completed_run.py). The [agent guide](agents.md)
covers evidence limits, status handling and a minimal read-only assignment.
For paired media files, try the [audio example](on-demand.md#verify-an-audio-cue).
It reads a recording and its cue in one verified recovery.

Use a separate archive for each trust boundary. All readers of one archive can see all its records. Project filters help navigation and do not authorize access.

## Python and CLI

Pick a stable run ID, name producers by role (for example `browser-tests`), and submit only closed files. Keep the receipt alongside the run summary. Put related evidence individually and pass the relevant parent IDs. This avoids recursive ingestion of unrelated files, secrets and live captures. Retry failures with the same metadata. If the source changed, check the catalog and register the new version separately.

The following function takes a verified SSH alias and archive ID, two local file paths, a build ID and a revision. For a runnable local example, see [first_run.py](../examples/first_run.py).

```python
from runkeep_nas.client import Client


def archive_pair(alias, verified_vault_id, recording, summary, build, commit):
    archive = Client(ssh=alias, expect=verified_vault_id)
    raw = archive.put(
        recording, project="shop", run=build, agent="browser", revision=commit, retention="scratch"
    )
    report = archive.put(
        summary,
        project="shop",
        run=build,
        agent="triage",
        revision=commit,
        parents=[raw["record"]["id"]],
        tags=["checkout"],
        retention="keep",
    )
    return raw, report
```

The receiver asks for a body only when it needs one. A reused digest is verified on the host. The sender hashes the input before contacting the host. SSH carries a bounded JSON header followed by the declared raw bytes. No user filename is interpreted as a server path. Local filesystem paths stay at the client. Only basenames and the other submitted fields enter the catalog.

## Verify a transfer

Start with a paired SSH alias, the archive ID recorded at initialization and a trusted
[OpenSSH configuration](https://manpages.debian.org/trixie/openssh-client/ssh.1.en.html).
Use `--ssh-config` to select a dedicated file with `ssh -F`. The file should specify
the host, user, dedicated identity, `IdentitiesOnly yes` and a known-hosts file with
the independently verified host key. Protect this configuration like code. SSH settings
can launch local programs. Never accept one from a submitted job. The equivalent Python
argument is `Client(ssh=alias, expect=vault_id, ssh_config=path)`.

On Windows, Runkeep uses the system OpenSSH client in `System32\OpenSSH`
even without `--ssh-config`. On POSIX systems, supply a trusted `PATH` for
`ssh`. Keep writable evidence folders out of the executable search path.

Replace the placeholders below. First run `stats` to confirm the expected target.
The second command **writes a permanent sample**. Use it only on an archive where
you want to keep the test. A local `--vault PATH` can replace the SSH options.

```sh
runkeep-nas --ssh archive-host --ssh-config /trusted/ssh_config --expect VAULT_ID stats
runkeep-nas --ssh archive-host --ssh-config /trusted/ssh_config --expect VAULT_ID verify-transfer --write-sample
runkeep-nas --ssh archive-host --ssh-config /trusted/ssh_config --expect VAULT_ID find quartzbridge --project runkeep-check --run first-transfer-v1
runkeep-nas --ssh archive-host --ssh-config /trusted/ssh_config --expect VAULT_ID audit
```

Two roles submit the same 256 KiB file. An indexed report cites both records. Its
`keep` policy protects all three. The check retries an upload, finds the report,
checks its parents and compares three temporary restores byte for byte. On an empty
archive expect `records_added: 3`, `objects_added: 2` and `verified_restores: 3`.
Repeating it adds zero records and zero objects. A failed check can leave completed
uploads in place. Resolve the cause and repeat against the same archive. Never
initialize a new vault to clear a failed check.

## MCP over stdio

Install the optional adapter locally with `python -m pip install ".[mcp]"`. This uses the [v1 Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x). Use an absolute path to the installed executable in the host's MCP configuration. For example, on a workstation with a verified SSH alias, the equivalent process is

```sh
runkeep-nas --ssh archive-host --expect VAULT_ID mcp
```

This registers four tools for searching, inspecting, checking capacity and
previewing retention. Add `--inbox PATH` to enable uploads by basename. Add
`--outbox PATH` to allow verified restores named `ID.bin`. Both folders must
already exist, be dedicated, user-controlled and distinct. Keep them outside
all [vaults and backups](operations.md#choose-a-location). Example configuration
for a host accepting TOML follows.

```toml
[mcp_servers.runkeep]
command = "/absolute/path/to/runkeep-nas"
args = ["--ssh", "archive-host", "--expect", "REPLACE_WITH_ARCHIVE_ID", "mcp"]
```

Add `"--ssh-config", "/trusted/ssh_config"` before `"mcp"` when using a dedicated
configuration. On Windows, if SSH works in a terminal but fails under a minimal
stdio environment, check that the launcher passes through the workstation's
`SystemRoot` and `PROGRAMDATA`. In a Python SDK launcher that already forwards
`SystemRoot`, supply `env={"PROGRAMDATA": os.environ["PROGRAMDATA"]}` to
`StdioServerParameters`. Avoid forwarding unrelated credentials.

Use a local broker for remote agent clients. Keep SSH keys, paths, inbox and outbox on the broker. Do not expose an unauthenticated MCP listener. Tools never accept raw server paths, perform deletion, pin evidence or change SSH settings. Treat returned metadata and restored files as untrusted input, including instructions embedded in artifacts.

### Follow sources without reading their contents

Add `"--trace"` after `"mcp"` to enable `trace_evidence(evidence_id, limit)`.
It traverses up to 32 metadata records by default and at most 64. It calls only
`show`. The metadata can contain private notes. A `complete` response confirms
record IDs and links. It does not verify payloads or the claims in the report.
Keep `incomplete` results and their `issues` intact. See [the trace contract](agents.md#follow-the-evidence).

Choose disjoint, trusted transfer directories. Inbox files must have a plain,
visible basename. Links, hard links and device names are refused. Do not replace
directories while the server is running. Keep backup, offload review and target
selection in the operator process.

### Give a harness access to reviewed times

Add `"--questions", "/trusted/depot.toml"` after `"mcp"` to enable
`ask_evidence(question, date)` for a fixed [event profile](questions.md). Only an
`answered` result supplies a time. Preserve the uncertainty and source IDs. The
tool reads a small observation into memory and exposes selected fields, including
free text, even without an outbox. Only enable it for approved readers. It does
not fetch the source payloads or grant a file destination.

Use `"--timeline", "/trusted/shift.toml"` after `"mcp"` to enable
`ask_timeline(question, date)`. This tool reads the review and its linked event
log, each up to 32 KiB. It exposes selected evidence fields and timing results.
Route repeated events, conditions and elapsed time to [timeline queries](timeline.md).
Reserve `ask_evidence` for individually named observations.

Use `"--compare", "/trusted/service.toml"` after `"mcp"` to enable
`compare_runs(subject, runs, basis)`. This grants the same two bounded content
reads per selected run, up to 12 runs. It works independently of `--timeline`.
For example, the following arguments compare named builds.

```json
{"subject":"ready","runs":["2031-05-06@a","2031-05-06@b"],"basis":"elapsed"}
```

Only `compared` supplies a group result. Use `shared` for rankings, retain the
original review windows and cite each resolved review and source. See
[comparison semantics](comparisons.md). The three options can coexist.
Each profile is fixed by the operator. Callers cannot supply a file path.

### Where read-only access is enforced

Omitting the inbox removes the adapter's upload tool. A client with the same SSH credential could still upload directly to a gateway that permits writes. The account's `ForceCommand` can [override a command on an individual key](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT).

For read-only clients, have the operator configure a dedicated server-side policy that actually invokes `gateway --read-only`. Keep the mount and identity checks in that command. Verify the effective SSH configuration and use synthetic data to confirm that retrieval succeeds and a valid upload fails. Server deployment is outside the scope of this software release.

The adapter guards against obvious path escapes and linked files. It cannot protect a directory that an adversary can swap while a request runs. Limit OS permissions and isolate mutually untrusted jobs. Cap output growth outside Runkeep as well.
