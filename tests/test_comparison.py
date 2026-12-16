"""Behavioral checks for comparing verified, complete runs."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from examples.service import PROFILE, TESTS, record
from examples.shift import PROFILE as SHIFT
from examples.shift import archive
from runkeep_nas import client as transport
from runkeep_nas.client import Client
from runkeep_nas.comparison import compare_runs
from runkeep_nas.store import initialize
from runkeep_nas.time_queries import load_profile


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / "vault"
        initialize(self.root, reserve=0)
        self.client = Client(self.root)
        self.profile = load_profile(PROFILE)
        self.runs = list(TESTS)

    def ask(self, subject="ready", *, basis="elapsed", runs=None):
        return compare_runs(
            self.client, self.profile, subject, self.runs if runs is None else runs, basis=basis
        )

    def seed(self):
        return {k: record(self.client, self.folder, k) for k in reversed(self.runs)}

    def test_same_day_distinct_runs_unequal_lengths_and_recovery(self):
        records = self.seed()
        result = self.ask()
        self.assertEqual(result["status"], "compared")
        self.assertEqual(
            [r["review_id"] for r in result["runs"]], [records[k]["id"] for k in self.runs]
        )
        self.assertEqual(result["observed"]["window_seconds"], [600, 540, 600])
        self.assertEqual(result["observed"]["metrics"]["total_seconds"]["values"], [360, 390, 495])
        self.assertEqual(result["shared"]["seconds"], 540)
        metrics = result["shared"]["metrics"]
        self.assertEqual(metrics["first"]["values"], [60, 120, 105])
        self.assertEqual(metrics["through_end_start"]["delta_from_first"], [0, -100, -295])
        self.assertEqual(metrics["count"]["values"], [3, 2, 1])
        self.assertEqual(metrics["interruptions"]["values"], [2, 1, 0])
        self.assertEqual(metrics["interrupted_seconds"]["values"], [180, 30, 0])
        self.assertEqual(metrics["total_seconds"]["values"], [300, 390, 435])
        self.assertEqual(metrics["first"]["last_vs_prior"], "within")
        self.assertEqual(metrics["total_seconds"]["last_vs_prior"], "above")
        self.assertEqual(metrics["interruptions"]["last_vs_prior"], "below")
        self.assertEqual(metrics["interruptions"]["maximum"], [self.runs[0]])
        self.assertEqual(self.ask(basis="clock")["status"], "no_overlap")

    def test_request_order_sets_the_reference_and_never_follows_ingest_order(self):
        self.seed()
        a, b, c = self.runs
        result = self.ask(runs=[c, a, b])
        self.assertEqual(result["reference"], c)
        self.assertEqual([r["selector"] for r in result["runs"]], [c, a, b])
        metrics = result["shared"]["metrics"]
        self.assertEqual(metrics["first"]["delta_from_first"], [0, -45, 15])
        self.assertEqual(metrics["first"]["last_vs_prior"], "above")
        self.assertEqual(metrics["count"]["last_vs_prior"], "within")
        self.assertEqual(metrics["first"]["minimum"], [a])
        self.assertTrue(result["windows_differ"])
        self.assertNotIn("minimum", result["observed"]["metrics"]["first"])

    def test_event_absence_is_a_zero_count_but_never_a_time_or_rank(self):
        self.seed()
        result = self.ask("retry")
        self.assertEqual(result["status"], "compared")
        self.assertEqual(
            [r["status"] for r in result["runs"]], ["answered", "not_observed", "not_observed"]
        )
        self.assertEqual(result["runs"][0]["occurrences"][0]["event_id"], "probe-2")
        metrics = result["shared"]["metrics"]
        self.assertEqual(set(metrics), {"count", "first", "last"})
        self.assertEqual(metrics["first"]["values"], [90, None, None])
        self.assertEqual(metrics["first"]["minimum"], [])
        self.assertEqual(metrics["last"]["maximum"], [])
        self.assertIsNone(metrics["last"]["last_vs_prior"])
        self.assertEqual(metrics["count"]["minimum"], self.runs[1:])
        self.assertEqual(metrics["count"]["delta_from_first"], [0, -1, -1])
        self.assertEqual(metrics["count"]["last_vs_prior"], "within")

    def test_reject_bad_selection_before_any_archive_read(self):
        c = Mock()
        a, b, _ = self.runs
        for selection in (
            a,
            [],
            [a],
            [a, a],
            [a, "2031-05-07@a"],
            [a, "2031-05-06@a@"],
            [a, 1],
            [a, "2031-02-29"],
            [a, "2031-05-06@"],
            [a, "2031-05-06@../x"],
            ["2031-05-06", "2031-05-06@2031-05-06"],
            [a, "2031-05-06@" + "a" * 151],
            [f"2031-05-06@{i}" for i in range(13)],
        ):
            self.assertEqual(
                compare_runs(c, self.profile, "ready", selection, basis="clock"),
                {"status": "invalid_runs"},
            )
        for subject in (None, [], "almost-ready", "first ready"):
            self.assertEqual(
                compare_runs(c, self.profile, subject, [a, b], basis="clock"),
                {"status": "unsupported_subject"},
            )
        self.assertEqual(
            compare_runs(c, self.profile, "ready", [a, b], basis="auto"),
            {"status": "invalid_basis"},
        )
        c.lookup.assert_not_called()

    def test_never_select_a_convenient_subset_or_a_conflicting_review(self):
        a, b, c = self.runs
        record(self.client, self.folder, c)
        record(self.client, self.folder, a)
        for status in ("not_found", "ambiguous"):
            if status == "ambiguous":
                record(self.client, self.folder, b)
                record(
                    self.client,
                    self.folder,
                    b,
                    edit=lambda note: note.update(uncertainty="Alternative"),
                )
            result = self.ask()
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(
                [r["status"] for r in result["runs"]], ["answered", status, "answered"]
            )
            self.assertNotIn("shared", result)
            self.assertNotIn("observed", result)
            self.assertIn("uncertainty", result["runs"][0])
        wrong_day = self.ask(runs=["2031-05-08@a", c])
        self.assertEqual(wrong_day["runs"][0]["status"], "invalid_review")
        self.assertEqual(wrong_day["status"], "incomplete")

    def test_partial_page_avoids_bodies_even_at_the_run_limit(self):
        c = Mock()
        c.lookup.return_value = nullcontext(c)
        c.request.return_value = {"records": [{}] * 100}
        runs = [f"2031-05-06@{i}" for i in range(12)]
        result = compare_runs(c, self.profile, "ready", runs, basis="elapsed")
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual([r["status"] for r in result["runs"]], ["too_many_candidates"] * 12)
        c.read_note.assert_not_called()
        self.assertEqual(c.request.call_count, 12)

    def test_one_read_snapshot_only_reads_the_linked_log_and_review(self):
        saved = self.seed()
        store = self.client.store
        with (
            patch.object(store, "session", wraps=store.session) as session,
            patch.object(transport, "_copy_local", wraps=transport._copy_local) as read,
        ):
            result = self.ask()
            session.assert_called_once_with()
            self.assertEqual(read.call_count, 6)
        for row in result["runs"]:
            review = saved[row["selector"]]
            self.assertEqual(row["review_sha256"], review["sha256"])
            self.assertEqual(row["source_id"], review["parents"][0])
            source = self.client.request("show", id=row["source_id"])["record"]
            self.assertEqual(row["source_sha256"], source["sha256"])
        plan = self.client.request("plan", in_days=365)
        self.assertTrue(plan["preview_only"])
        for review in saved.values():
            self.assertEqual(plan["held"][review["id"]], "Keep")
            self.assertEqual(plan["held"][review["parents"][0]], "Required by retained evidence")
        damaged = store.path(saved[self.runs[1]]["sha256"])
        damaged.write_bytes(b"?" * damaged.stat().st_size)
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.ask()

    def test_read_only_gateway_and_cli_return_identical_results(self):
        self.seed()
        expected = self.ask(runs=self.runs[:2])
        args = [
            sys.executable,
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.root),
            "--expect",
            self.client.identity,
        ]
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNKEEP_")}
        query = [
            "compare",
            "ready",
            "--profile",
            str(PROFILE),
            "--basis",
            "elapsed",
            "--run",
            self.runs[0],
            "--run",
            self.runs[1],
        ]
        out = subprocess.check_output([*args, *query], env=env)
        self.assertEqual(json.loads(out), expected)
        other = Client(ssh="example", expect=self.client.identity)
        mount = next(p for p in self.root.resolve().parents if os.path.ismount(p))
        other.command = [*args, "--mount", str(mount), "gateway", "--read-only"]
        self.assertEqual(
            compare_runs(other, self.profile, "ready", self.runs[:2], basis="elapsed"), expected
        )
        self.assertEqual(self.client.request("stats")["records"], 6)

    def shifts(self, days, subject="full", basis="clock"):
        return compare_runs(self.client, load_profile(SHIFT), subject, days, basis=basis)

    def test_ties_and_first_onset_disagree_with_unbroken_time(self):
        days = ["2031-02-12", "2031-02-13"]
        archive(self.client, self.folder, days[0])

        def continuous(log):
            log["events"] = log["events"][:2]
            log["events"][-1]["at"] = days[1] + "T18:04:00+01:00"

        archive(self.client, self.folder, days[1], edit_log=continuous)
        report = self.shifts(days)
        self.assertFalse(report["windows_differ"])
        m = report["shared"]["metrics"]
        self.assertEqual(m["first"]["delta_from_first"], [0, 60])
        self.assertEqual(m["through_end_start"]["delta_from_first"], [0, -70])
        self.assertEqual(m["interruptions"]["values"], [1, 0])
        self.assertEqual(m["interrupted_seconds"]["values"], [40, 0])
        self.assertIsNone(m["first"]["last_vs_prior"])
        first = self.shifts(days, "arrival")["shared"]["metrics"]["first"]
        self.assertEqual(first["minimum"], days)
        self.assertEqual(first["maximum"], days)

    def test_shared_clock_never_manufactures_a_left_edge_transition(self):
        days = ["2031-02-12", "2031-02-13"]
        archive(self.client, self.folder, days[0])

        def later(note):
            note["start"] = days[1] + "T18:03:00+01:00"
            note["end"] = days[1] + "T18:04:30+01:00"
            note.update(initial=[2, 2], coverage=[[note["start"], note["end"]]])

        archive(
            self.client,
            self.folder,
            days[1],
            edit_log=lambda log: log.update(events=[]),
            edit_review=later,
        )
        answer = self.shifts(days)
        shared = answer["shared"]
        self.assertEqual(shared["seconds"], 90)
        self.assertEqual(shared["active_at_start"], [True, True])
        self.assertEqual(shared["active_at_end"], [False, True])
        m = shared["metrics"]
        self.assertEqual(m["total_seconds"]["values"], [90, 90])
        self.assertEqual(m["count"]["values"], [0, 0])
        self.assertEqual(m["interruptions"]["values"], [0, 0])
        self.assertEqual(m["through_end_start"]["values"], [None, None])
        self.assertEqual(m["through_end_seconds"]["values"], [None, 90])
        self.assertEqual(
            self.shifts(days, "arrival")["shared"]["metrics"]["count"]["values"], [0, 0]
        )
        self.assertEqual(
            self.shifts(days, "departure")["shared"]["metrics"]["count"]["values"], [1, 0]
        )

    def test_uncertainty_is_subject_specific_but_a_coverage_gap_blocks_events_too(self):
        days = ["2031-02-12", "2031-02-13", "2031-02-14"]
        archive(self.client, self.folder, days[0])
        archive(
            self.client,
            self.folder,
            days[1],
            edit_log=lambda log: log.update(events=log["events"][:1]),
        )
        archive(
            self.client, self.folder, days[2], edit_review=lambda note: note.update(coverage=[])
        )
        result = self.shifts(days)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(
            [r["status"] for r in result["runs"]],
            ["answered", "indeterminate", "incomplete_coverage"],
        )
        self.assertNotIn("shared", result)
        self.assertEqual(result["runs"][1]["window"]["final"], [1, 2])
        self.assertEqual(self.shifts(days[:2], "arrival")["status"], "compared")
        self.assertEqual(self.shifts(days, "arrival")["status"], "incomplete")

    def test_offset_change_needs_an_explicit_elapsed_request(self):
        days = ["2031-02-12", "2031-02-13"]
        archive(self.client, self.folder, days[0])

        def other_offset(note):
            for field in ("start", "end"):
                note[field] = note[field].replace("+01:00", "+02:00")
            note.update(initial=[0, 0], coverage=[[note["start"], note["end"]]])

        archive(
            self.client,
            self.folder,
            days[1],
            edit_log=lambda log: log.update(events=[]),
            edit_review=other_offset,
        )
        result = self.shifts(days)
        self.assertEqual(result["status"], "incompatible_clock")
        self.assertNotIn("shared", result)
        aligned = self.shifts(days, basis="elapsed")
        self.assertEqual(aligned["shared"]["metrics"]["count"]["values"], [2, 0])
        self.assertIsNone(aligned["shared"]["metrics"]["first"]["delta_from_first"][1])
        self.assertEqual(aligned["runs"][1]["status"], "not_observed")
