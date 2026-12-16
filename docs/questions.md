# Ask when an event happened

Use this interface for a single named observation. If a condition can recur,
use the [timeline guide](timeline.md) for its first or last onset, every onset
and the periods when it held. A final arrival alone cannot establish continuous occupancy.

A reviewer records two events during a fictional depot shift. The last van arrives at
**19:26:10** and the gate closes at **19:48:00**. The notes mention the same van.
Searching for the whole question finds neither note, while searching for `last van`
finds both. Which time should a harness report?

Run the example with Python 3.11+ from a checkout. It creates a temporary vault, adds the
two notes and their source records, runs both searches and prints the answer with its
source IDs. The temporary directory goes away when the example ends.

```sh
python -B examples/depot.py
```

The [profile](../examples/depot.toml) translates the words in a question to an event
tag. It contains no times, answers or record IDs. The time comes from one checked
observation. The service runs locally or through the existing SSH gateway. The core
needs no model, remote service or new index.

## Ask from a client

For an existing vault containing records in this format, select a trusted profile and
a study date. Use a full date in the question or pass `--date`. A different date in
the question produces `date_conflict`. The client never assumes today or the newest run.

```sh
runkeep-nas --vault /path/to/archive ask "When did the last van arrive?" --date 2031-02-12 --profile examples/depot.toml
runkeep-nas --vault /path/to/archive ask "What time did the gate close on 12 Feb 2031?" --profile examples/depot.toml
```

The same commands work with the [paired SSH options](connect-a-harness.md#verify-a-transfer)
in place of `--vault /path/to/archive`. To use Python with an existing client, call

```python
from runkeep_nas.questions import ask, load_profile

profile = load_profile("examples/depot.toml")
result = ask(client, profile, "When did the last van arrive?", date="2031-02-12")
if result["status"] == "answered":
    print(result["observed_at"], result["uncertainty"])
    print(result["observation_id"], result["observation_sha256"])
    for source in result["sources"]:
        print(source["role"], source["record_id"], source["sha256"], source["bytes"])
else:
    print(result["status"])
```

The [stdio adapter](connect-a-harness.md#mcp-over-stdio) adds `ask_evidence(question, date)`
only when the operator supplies `mcp --questions /trusted/depot.toml`. The date is optional
when given in the question. The caller cannot select a profile, submit a record ID for
a content read or choose a destination through this tool. Keep the profile out of
writable inboxes. Enabling the tool allows selected fields from small observation files
to reach the caller even with file transfers disabled. Treat those fields as untrusted
data. Project filters and producer labels offer no access control or proof of authorship.

## Describe one study

Each profile has one `project`, a `run_prefix` followed by the study date in `YYYY-MM-DD`,
a `reviewer` matching the catalog's `agent` field, a note `schema` and one or more events.
The profile is a regular TOML file up to 64 KiB. Give each event a unique lowercase
hyphenated tag and a list of the source roles it requires.

```toml
[[events]]
tag = "last-arrival"
roles = ["gate", "dock"]
patterns = [
  ["last|final", "van|delivery van", "arrive|pull in"],
  ["final arrival"],
]
```

Each row is a complete phrase in spoken order. The `|` separates literal alternatives
within one part. The client normalizes case, whitespace and punctuation and recognizes
English time questions beginning with `when` or `what time`, including common polite
forms. It accepts ISO dates, `February 12, 2031` and `12 Feb 2031`. Relative dates,
missing years, extra qualifiers and unsupported questions are left unresolved.
Patterns match all remaining words. Avoid adding broad aliases that erase distinctions
such as arrival versus departure. If two event types match, request clarification.

## Record an observation

See [the example writer](../examples/depot.py) for a complete upload. First save the
source files in the same project and run. Give each source exactly one of the configured
role tags. Copy the verified receipt fields into the note. Submit the UTF-8 JSON
file with the event tag, the configured producer and exactly those source IDs as parents.

| Note field | Required value |
| --- | --- |
| `schema`, `project`, `run`, `event_type` | The profile schema, project, dated run and exact event tag |
| `observed_at` | Local study date and clock time with seconds and a known offset, such as `2031-02-12T19:26:10+01:00` or `2031-02-12T18:26:10Z` |
| `evidence` | One object per role with `role`, `record_id`, `filename`, `sha256` and integer `bytes` matching the archive |
| `uncertainty` | Optional plain text up to 1,000 characters explaining what the observation leaves unresolved |

The date is the calendar date written in the note's timestamp. The client keeps its
offset. It does not infer a time zone, apply a clock correction, use the upload time
or take a time from free text. Duplicate JSON keys and unknown offsets are rejected.
Extra fields cannot supply an answer. Choose retention deliberately. A `keep` note
holds its parents through the normal [retention rules](architecture.md#follow-the-references).

## Understand a result

Only `answered` contains a timestamp. A valid request can exit successfully with a
non-answer. Check the status field before using any result.

| Status | What to do |
| --- | --- |
| `needs_date`, `invalid_date`, `date_conflict` | Supply one valid, consistent study date. |
| `unsupported` | Ask about a configured event or use `find` for exploratory search. |
| `ambiguous` | Clarify the event or inspect competing observations. The client never picks by rank or recency. |
| `not_found` | Check the project, dated run, author label and event tag. |
| `too_many_candidates` | The search returned a full page of 100 records. Inspect the run and narrow its vocabulary. |
| `invalid_observation`, `incomplete` | Check the JSON, timestamp, metadata and both directions of the links. Preserve the originals. |

An invalid profile, a failed transfer, a damaged object or an inconsistent record ID
raises an error. The CLI exits nonzero for those failures. Do not fall back to an
unverified time.

For a successful question the client makes one scoped keyword search, reads one
`.json` payload of at most 32 KiB into memory and inspects one metadata record per
role. It checks the note's record ID and SHA-256, both directions of each source link,
and each source's record ID, role, filename, digest and size. Source payloads stay
in the vault. Use a separate audit or restore to verify those bytes. The result
preserves the reviewer's claim and uncertainty. It does not independently confirm
what happened.

Local reads use a single catalog transaction. Each SSH question request has a
30-second default timeout. SSH uses existing independent requests,
so concurrent submissions can change the set of candidates after the initial search.
Use a closed run when completeness matters. No gateway update or catalog migration
is required.

## Evaluate an improvement

Run `python -B tools/evaluate_questions.py` for a disposable, labeled set of event,
date, ambiguity and refusal cases. The command prints JSON and exits nonzero on a
miss, a wrong answer, a wrong refusal or an exceeded read bound. The two-source
fixture allows four operations and one note. Median and 95th-percentile times cover
local positive lookups only. Compare timings on the same machine under similar load.

When a new question fails, first write its intended event or reason to decline.
Reproduce the failure, change one phrase or check, then rerun the entire set.
Include a nearby wrong event, a wrong date and a negated version. Stop when the
intended cases work, refusals stay correct and no additional data is read. Keep real
records, private vocabulary and measurement logs outside the repository.
