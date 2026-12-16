# What changed between runs?

A service came up after 60 seconds in build A and 120 seconds in build B.
It then dropped out twice in A and once in B. B took longer to come up, yet it
started staying up **100 seconds earlier**. Picking a single time would hide that
distinction.

Run the [software example](../examples/service.py) with Python 3.11 or newer.
It writes three fictional tests to a temporary vault, compares them and removes
the temporary directory when it exits.

```sh
python -B examples/service.py
```

| Seconds from the start of each test | A | B | C |
| --- | ---: | ---: | ---: |
| Reviewed length | 600 | 540 | 600 |
| First transition to ready | 60 | 120 | 105 |
| Start of readiness that lasts through second 540 | 400 | 300 | 105 |
| Interruptions followed by recovery | 2 | 1 | 0 |
| Seconds ready during the first 540 seconds | 300 | 390 | 435 |
| Seconds ready during the whole review | 360 | 390 | 495 |

B gained 30 seconds over A across their original reviews. Over the **same
540 seconds** the difference was 90 seconds. This is why the result separates
the original observations from the comparison window.

## Select the runs and the clock

Use one [trusted timeline profile](timeline.md#record-a-reviewed-window) and one
exact event or condition name. A project defines the counter, what changes it,
which windows are comparable and what the observations mean. The example's
[profile](../examples/service.toml) uses a binary counter. The same operation
can compare a shift's occupancy or the frequency of a logged event.

With those records in an existing vault, run this command from the checkout.

```sh
runkeep-nas --vault /path/to/archive compare ready --profile examples/service.toml --basis elapsed --run 2031-05-06@a --run 2031-05-06@b --run 2031-05-07@c
```

- Give 2 to 12 distinct runs. The **first** is the reference. The **last** is
  compared with the preceding range. The order is yours, including on the same
  date. Archive arrival time has no role.
- `YYYY-MM-DD` looks up `run_prefix` plus that date. `YYYY-MM-DD@suffix` looks
  up the prefix plus the suffix. For example, `2031-05-06@a` selects `build-a`
  on May 6. The date must match the review. Suffixes have 1–150 ASCII letters,
  digits, dots, dashes or underscores, starting with a letter or digit. The full
  run ID must fit 160 characters. Two selectors for one run are rejected.
- Choose `clock` for comparable local times of day on the same UTC offset.
  Times are whole seconds since midnight. The caller must establish comparable
  clocks and circumstances. A shared offset alone cannot establish either.
- Choose `elapsed` for comparable starts such as a test launch. Times are
  whole seconds since **each review opened**. Make sure that opening is a
  meaningful common origin. Neither mode converts time zones or guesses a start.

For a client connected to a local vault or a [paired gateway](connect-a-harness.md),
use the same arguments in Python.

```python
from runkeep_nas.comparison import compare_runs
from runkeep_nas.time_queries import load_profile

result = compare_runs(
    client,
    load_profile("examples/service.toml"),
    "ready",
    ["2031-05-06@a", "2031-05-06@b", "2031-05-07@c"],
    basis="elapsed",
)
if result["status"] == "compared":
    window = result["shared"]
    series = window["metrics"]["total_seconds"]
    print(window["seconds"], series["values"], series["delta_from_first"])
    for row in result["runs"]:
        print(row["selector"], row["review_id"], row["source_id"], row["uncertainty"])
else:
    print(result["status"], [(r["selector"], r["status"]) for r in result.get("runs", [])])
```

## Interpret the result

`runs` keeps each resolved timeline, including original timestamps, changes or
periods, boundary IDs, review and log IDs and digests, feasible counts and
uncertainty. Use those references when reporting a finding. `observed` measures
each full review. `shared` uses the latest opening and earliest closing in the
chosen coordinates. Check `start_second`, `end_second` and `seconds`. With more
runs the intersection can shrink, so a new group can change the answer.
`windows_differ` refers to the chosen coordinates.

All arrays follow the request order. Each metric has `values` and signed
`delta_from_first`. Positive time differences mean later or longer.
Only `shared` gives `minimum` and `maximum`, with every tie. With at least
three complete values, `last_vs_prior` is `above`, `below` or `within` the
inclusive range of the earlier selections. This describes the selected sample.
It gives no probability, significance, trend, causal explanation or guarantee of
a regression. With any missing value that metric gets no extrema or range flag.
A delta needs both its value and the reference value.

| Metric | Meaning within the selected window |
| --- | --- |
| `count`, `first`, `last` | Number and times of observed events or transitions **into** the condition. An absent time is `null`. |
| `total_seconds`, `longest_seconds` | Sum of the clipped periods and the longest continuous portion. Both are zero when the condition never held. |
| `interruptions`, `interrupted_seconds` | Number and total duration of breaks with **both** a departure and a return in the window. A final departure without recovery has no measured return time. |
| `through_end_start` | Witnessed onset of the period still active at the closing tick. `null` if inactive then or already active at the opening with no later return. |
| `through_end_seconds` | Observed length of that final period, clipped to the window. `null` if inactive at the end. |

Only conditions have duration metrics and the `active_at_start` and
`active_at_end` flags. The state at the opening is already in effect. Changes
are counted **after** the opening through the closing tick, `(start, end]`.
Duration counts elapsed time in `[start, end)`. A transition exactly at the end
can have zero seconds. A period cut by the opening contributes duration without
a fabricated onset. A final onset can be followed by a departure. Use
`through_end_start` when continuity through the boundary matters. Nothing
here establishes what happened beyond the review.

## When to withhold a comparison

Check `status` before reading any metric. A handled refusal is a JSON result.
A failed transfer or a corrupt receipt raises an error.

- `invalid_runs`, `invalid_basis` or `unsupported_subject` stops before lookup.
- `incomplete` returns the individual results without a group summary. Inspect
  each [timeline status](timeline.md#read-the-answer-carefully). A gap, missing
  review, ambiguous match, invalid link or indeterminate condition must remain
  visible. Never drop a run and present a smaller group as the original answer.
- `not_observed` on a complete run is a valid zero count. A known event can
  still be counted when the starting range makes a condition indeterminate.
- `incompatible_clock` or `no_overlap` preserves the runs without ranking them.
  Explicitly request elapsed time only when that answers the intended question.

Local comparison uses one catalog read transaction. SSH uses separate requests
against completed runs. Each successful run needs one search, one metadata read
and two verified JSON payloads up to 32 KiB each. The comparison reads no
original media, creates no derived archive record and changes no server schema.
The [optional MCP tool](connect-a-harness.md#give-a-harness-access-to-reviewed-times)
has the same content access. Treat every returned text field as untrusted.

The [behavior tests](../tests/test_comparison.py) exercise both profiles, the
CLI and a read-only gateway. Run `python -B tools/evaluate_comparison.py` for
an independent calculation over every binary sequence on two short clocks,
including clipped periods, missing onsets, ties and windows that merely touch.
