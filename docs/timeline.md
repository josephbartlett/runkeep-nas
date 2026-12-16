# When did it happen, and how long did it last?

A two-bay depot fills at 18:03. A van leaves at 18:04:30 and another pulls in
at 18:05:10. The shift ends at 18:07 with both bays occupied. The depot was full
for **90 seconds and 110 seconds**. Counting from the first arrival or treating
the departure as part of one long interval gives a different answer.

Run the [fictional shift](../examples/shift.py) from the checkout. It creates a
temporary vault, stores a small counter log and review, and prints four answers.

```sh
python -B examples/shift.py
```

## Choose the question

For two or more runs, use [compare](comparisons.md) with an explicit clock and
ordered run list. A single timeline question still accepts just one date.

A trusted [profile](../examples/shift.toml) defines event names, their signed changes
to a counter, and named conditions as inclusive count ranges. The example uses
`arrival = 1`, `departure = -1` and `inspection = 0`. The `full` range is
`[2, 2]`. The `occupied` range is `[1, 2]`.

| Query | What it selects | Result in this shift |
| --- | --- | --- |
| `first arrival` | First matching event | 18:02 |
| `first full` | First observed transition into the range | 18:03 |
| `last full` | Final observed transition into the range | 18:05:10 |
| `all full` | Every such transition | 18:03 and 18:05:10 |
| `periods full` | Every continuous stretch in the range | 200 seconds total |
| `through-end full` | Only the stretch still active at the end | 110 seconds through 18:07 |

`final` and `every` also work for `last` and `all`. A new inspection while the
depot is full leaves the period open. A later departure can make `through-end`
empty even when `last` has an answer. If the condition is already true at the
start, `periods` includes the observed portion with `start_boundary=review_start`.
The onset queries count only witnessed changes from false to true.

For a vault with records like the example's, try the following commands. Use the
[paired SSH options](connect-a-harness.md#verify-a-transfer) in place of `--vault`
to read the same records through a gateway.

```sh
runkeep-nas --vault /path/to/archive timeline "all arrival" --profile examples/shift.toml --date 2031-02-12
runkeep-nas --vault /path/to/archive timeline "When was the depot full on 12 Feb 2031?" --profile examples/shift.toml
```

With an existing Python client, keep the boundary information when using durations.

```python
from runkeep_nas.time_queries import ask_timeline, load_profile

profile = load_profile("examples/shift.toml")
result = ask_timeline(client, profile, "periods full", date="2031-02-12")
if result["status"] == "answered":
    for period in result["periods"]:
        print(period["start"], period["end"], period["seconds"], period["end_boundary"])
    print(result["review_id"], result["source_id"], result["uncertainty"])
else:
    print(result["status"])
```

For agents, `mcp --timeline /trusted/shift.toml` adds `ask_timeline(question, date)`.
Enabling the tool allows two small content reads even when transfers are disabled.
Keep the operator's profile outside writable inboxes. Treat returned text as
untrusted. Prefer the short forms for automation. Optional `[phrases.full]` rows
match complete questions with literal alternatives separated by `|`. Map a broad
question like “When was the depot full?” to `periods` so the caller sees every
interruption. Unsupported qualifiers and competing interpretations get no answer.

## Record a reviewed window

Use a closed run and an explicit study date. See [the writer](../examples/shift.py)
for the full JSON and upload order. Both files must be UTF-8 JSON with unique
fields, at most 32 KiB each, with matching `project` and `run`. The run is the
profile's prefix plus the local date in `YYYY-MM-DD` form.

1. Store a `runkeep/changes/1` log under `source_tag`. Each row of `events` has
   exactly `id`, `at`, `kind` and `delta`. IDs are unique, up to 96 characters,
   starting with a letter or digit and using ASCII letters, digits, dots, dashes
   or underscores. The integer change must match its configured event kind.
   An empty list is valid when the reviewer has established complete coverage.
2. Store a `runkeep/timeline/1` review under `tag` using the configured `reviewer`
   label. Set the log as its only parent. Copy `record_id`, `filename`, `sha256`
   and integer `bytes` into `source` from that exact receipt. Include `capacity`,
   the inclusive opening bounds `initial`, `start`, `end`, a list of reviewed
   `coverage` pairs and a short `uncertainty` statement. A `keep` review holds the
   log under ordinary [retention rules](architecture.md#follow-the-references).
3. Use one date, one known UTC offset and whole seconds, for example
   `2031-02-12T18:00:00+01:00`. The opening count is effective at `start`.
   Changes must be strictly ordered after `start` through `end` inclusive.
   Split studies at clock or date changes. Resolve tied timestamps in the source
   review instead of choosing an arbitrary order. Coverage spans can overlap
   or meet and must lie within the window. A gap stops the query.

The starting count may be imprecise. At each prefix with net change `d` the
starting value must lie between `-d` and `capacity - d`. Runkeep intersects
those bounds with `initial`. The surviving range is `window.feasible_initial`.
This uses all reviewed changes, including later evidence. It assumes the counter
changes only through the logged events and cannot exceed the stated capacity.
A condition is determinate only when every surviving start gives the same truth
value throughout the review. Event queries can still work with an uncertain count.

## Read the answer carefully

- `answered` supplies `occurrences` with event IDs and times, or `periods` with
  boundary IDs and `total_seconds`. For first and last, `count` counts all matches.
  A transition ends a half-open stretch. A null ending ID and `review_end` mean
  it held through the review boundary. No later duration is implied. An onset at
  the last tick can have zero elapsed seconds. Never add one second for a clock label.
- `not_observed` means the requested event, transition or period was absent in
  this window. Inspect `active_at_start` before claiming a condition never held.
  `indeterminate` means different feasible counts give different histories.
  `incomplete_coverage` means a reviewer needs to resolve missing time.
- `needs_date`, `invalid_date`, `date_conflict`, `unsupported` and `ambiguous` call
  for clarification. `not_found` and `too_many_candidates` call for checking study
  scope. The client declines a full 100-record page. It never picks by recency.
- `invalid_review`, `invalid_log` and `incomplete` call for checking the inputs or
  links. Receipt and transfer failures raise errors. Preserve the original records
  and use a new reviewed run when correcting the study.

The client checks both record IDs, payload digests, the exact source reference and
both directions of the link. A success uses one search, one metadata lookup and
two in-memory payload reads. This verifies the archived account. It cannot prove
the reviewer was correct or that an event was never missed. Local queries use one
catalog transaction. SSH requests are separate, so use a finished run. No catalog
migration, gateway update or change to [single-event questions](questions.md) is needed.

Use one counter per profile, up to 32 kinds of change, 32 conditions, 512 events
and 256 coverage spans. The byte limits apply first. Choose a separate tag for
each review series. A counter can model a binary state with a capacity of one.
Only use this method when the change log accounts for every transition. Isolated
samples without continuous review cannot establish durations between readings.

Run `python -B tools/evaluate_timeline.py` to compare the event-based calculation
with a small simulator that tries every feasible opening value and checks every
clock tick. It covers repeated changes, inspections, impossible traces and conditions
already true at either boundary. Only synthetic data belongs in this checkout.
