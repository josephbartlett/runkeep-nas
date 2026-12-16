"""Separate individual arrivals, condition onsets and elapsed time in a closed run."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from examples.shift import DAY, PROFILE, archive
from runkeep_nas.client import Client
from runkeep_nas.store import initialize
from runkeep_nas.time_queries import ask_timeline, load_profile


class TimelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / "vault"
        self.identity = initialize(self.root, reserve=0)["vault_id"]
        self.client = Client(self.root)
        self.profile = load_profile(PROFILE)

    def ask(self, question, date=DAY):
        return ask_timeline(self.client, self.profile, question, date=date)

    def test_arrivals_and_continuous_periods_are_different(self):
        record = archive(self.client, self.folder)
        for query, rows in (
            ("When did the first van arrive?", [1]),
            ("When was the depot first full?", [2]),
            ("When did the depot fill up for the last time?", [5]),
            ("List every arrival", [1, 2, 5]),
            ("all full", [2, 5]),
        ):
            with self.subTest(query=query):
                result = self.ask(query)
                self.assertEqual(result["status"], "answered")
                self.assertEqual(
                    [x["event_id"] for x in result["occurrences"]], [f"row-{i}" for i in rows]
                )
        result = self.ask("How long was the depot full?")
        self.assertEqual(result["review_id"], record["id"])
        self.assertEqual(result["source_id"], record["parents"][0])
        self.assertEqual(result["total_seconds"], 200)
        self.assertEqual([p["seconds"] for p in result["periods"]], [90, 110])
        self.assertEqual(result["periods"][0]["end_event_id"], "row-4")
        self.assertIsNone(result["periods"][1]["end_event_id"])
        self.assertEqual(result["periods"][1]["end_boundary"], "review_end")
        self.assertEqual(self.ask("through-end full")["total_seconds"], 110)
        self.assertEqual(self.ask("periods occupied")["total_seconds"], 300)

    def test_no_event_is_different_from_no_review_or_an_unknown_count(self):
        self.assertEqual(self.ask("all arrival")["status"], "not_found")
        archive(self.client, self.folder, edit_log=lambda d: d.update(events=[]))
        result = self.ask("all arrival")
        self.assertEqual(result["status"], "not_observed")
        self.assertEqual(result["count"], 0)
        result = self.ask("periods full")
        self.assertEqual(result["status"], "indeterminate")
        self.assertNotIn("total_seconds", result)
        self.assertNotIn("periods", result)
        day = "2031-02-11"
        archive(
            self.client,
            self.folder,
            day,
            edit_log=lambda d: d.update(events=[]),
            edit_review=lambda n: n.update(initial=[1, 1]),
        )
        self.assertEqual(self.ask("periods full", day)["total_seconds"], 0)
        self.assertEqual(self.ask("first occupied", day)["status"], "not_observed")
        span = self.ask("periods occupied", day)["periods"][0]
        self.assertEqual(span["start_boundary"], "review_start")
        self.assertEqual(span["end_boundary"], "review_end")
        self.assertEqual(span["seconds"], 420)
        self.assertIsNone(span["start_event_id"])

    def test_last_onset_can_differ_from_a_condition_that_holds_through_the_end(self):
        archive(self.client, self.folder, edit_log=lambda d: d["events"].pop())
        self.assertEqual(self.ask("last full")["occurrences"][0]["event_id"], "row-2")
        self.assertEqual(self.ask("through-end full")["status"], "not_observed")
        self.assertEqual(self.ask("periods full")["total_seconds"], 90)

    def test_partial_initial_count_requires_a_proof_not_an_assumed_start(self):
        archive(self.client, self.folder, edit_log=lambda d: d.update(events=d["events"][:1]))
        self.assertEqual(self.ask("first full")["status"], "indeterminate")
        result = self.ask("all arrival")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["window"]["feasible_initial"], [0, 1])
        self.assertEqual(result["window"]["final"], [1, 2])

    def test_only_genuinely_contiguous_coverage_counts(self):
        def parts(note, clock):
            start, end = note["start"], note["end"]
            note["coverage"] = [
                [start[:11] + clock + start[19:], end],
                [start, start[:11] + "18:04:00" + start[19:]],
            ]

        for i, (split, status) in enumerate(
            (
                ("18:04:01", "incomplete_coverage"),
                ("18:04:00", "answered"),
                ("18:03:59", "answered"),
            )
        ):
            day = f"2031-02-0{i + 1}"
            archive(self.client, self.folder, day, edit_review=lambda note, t=split: parts(note, t))
            result = self.ask("periods full", day)
            self.assertEqual(result["status"], status)
            if status == "answered":
                self.assertEqual(result["total_seconds"], 200)
            else:
                self.assertNotIn("periods", result)
                self.assertEqual(self.ask("first arrival", day)["status"], status)

    def test_tied_reversed_duplicate_impossible_and_malformed_changes(self):
        edits = (
            lambda e: e[1].update(id=e[0]["id"]),
            lambda e: e[1].update(at=e[0]["at"]),
            lambda e: e.reverse(),
            lambda e: e[2].update(kind="arrival", delta=1),
            lambda e: e[0].update(delta=True),
            lambda e: e[0].update(delta=-1),
            lambda e: e[0].update(kind="other"),
            lambda e: e[0].update(id="../field"),
            lambda e: e[0].update(at=e[0]["at"][:11] + "18:00:00+01:00"),
            lambda e: e[0].update(at=e[0]["at"][:11] + "18:02:00-00:00"),
            lambda e: e[0].update(at=e[0]["at"][:11] + "18:02:00+01:60"),
            lambda e: e[0].update(at=e[0]["at"][:11] + "18:02:00"),
            lambda e: e[0].update(at=e[0]["at"][:11] + "18:02:00Z"),
            lambda e: e[0].update(at=e[0]["at"][:11] + "18:02:00.1+01:00"),
            lambda e: e[-1].update(at=e[0]["at"][:11] + "18:07:01+01:00"),
            lambda e: e[0].update(at="2030-01-01T18:02:00+01:00"),
        )
        for i, change in enumerate(edits, 1):
            day = f"2031-02-{i:02}"
            with self.subTest(i=i):
                archive(self.client, self.folder, day, edit_log=lambda d, f=change: f(d["events"]))
                result = self.ask("first arrival", day)
                self.assertEqual(result["status"], "invalid_log")
                self.assertNotIn("occurrences", result)

    def test_reject_bad_review_and_source_reference(self):
        for i, edit in enumerate(
            (
                lambda n: n.update(capacity=3),
                lambda n: n.update(initial=[0, True]),
                lambda n: n.update(initial=[2, 0]),
                lambda n: n.update(initial=[1, 1]),
                lambda n: n.update(coverage=[]),
                lambda n: n.update(end=n["start"]),
                lambda n: n.update(end="2030-02-01T18:07:00+01:00"),
                lambda n: n.update(project="other"),
                lambda n: n.update(run="other"),
                lambda n: n.update(schema="other"),
                lambda n: n["source"].update(bytes=True),
                lambda n: n["source"].update(record_id="a" * 32),
                lambda n: n["source"].update(sha256="b" * 64),
                lambda n: n["source"].update(filename="wrong.json"),
                lambda n: n["source"].pop("filename"),
            ),
            1,
        ):
            day = f"2031-02-{i:02}"
            with self.subTest(i=i):
                archive(self.client, self.folder, day, edit_review=edit)
                result = self.ask("first full", day)
                self.assertIn(
                    result["status"],
                    {"incomplete", "invalid_review", "invalid_log", "incomplete_coverage"},
                )
                self.assertNotIn("occurrences", result)

    def test_absent_link_mismatched_id_and_corrupt_bytes_are_never_used(self):
        note = archive(self.client, self.folder)
        show = self.client.store.show
        with patch.object(
            self.client.store,
            "show",
            side_effect=lambda con, key: dict(show(con, key), children=[]),
        ):
            self.assertEqual(self.ask("periods full")["status"], "incomplete")

        def wrong_size(con, key):
            row = show(con, key)
            row["record"]["size"] += 1
            return row

        with (
            patch.object(self.client.store, "show", side_effect=wrong_size),
            self.assertRaises(ValueError),
        ):
            self.ask("periods full")
        parent = self.client.request("show", id=note["parents"][0])["record"]
        for record in (parent, note):
            path = self.client.store.path(record["sha256"])
            original = path.read_bytes()
            path.write_bytes(b"z" * len(original))
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                self.ask("first full")
            path.write_bytes(original)

    def test_no_query_on_missing_ambiguous_or_unsupported_intent(self):
        c = Mock()
        for question, date, expected in (
            ("first arrival", None, "needs_date"),
            ("last arrival on 2031-02-11", DAY, "date_conflict"),
            ("first full on February 29, 2031", None, "invalid_date"),
            ("When did the first van not arrive?", DAY, "unsupported"),
            ("When was the depot full except Monday?", DAY, "unsupported"),
            ("first full or last full", DAY, "unsupported"),
            ("through-end arrival", DAY, "unsupported"),
            ("when was the depot full tomorrow", DAY, "unsupported"),
        ):
            self.assertEqual(
                ask_timeline(c, self.profile, question, date=date), {"status": expected}
            )
        path = self.folder / "ambiguous.toml"
        path.write_text(
            PROFILE.read_text().replace("when was the depot occupied", "when was the depot full")
        )
        result = ask_timeline(c, load_profile(path), "When was the depot full?", date=DAY)
        self.assertEqual(result, {"status": "ambiguous"})
        self.assertFalse(c.mock_calls)

    def test_one_snapshot_two_bounded_reads_and_no_partial_page(self):
        archive(self.client, self.folder)
        with patch.object(self.client.store, "session", wraps=self.client.store.session) as txn:
            self.assertEqual(self.ask("Every arrival on 12 Feb 2031", None)["count"], 3)
            txn.assert_called_once_with()
        c = Mock()
        c.lookup.return_value = nullcontext(c)
        c.request.return_value = {"records": [{}] * 100}
        result = ask_timeline(c, self.profile, "last full", date=DAY)
        self.assertEqual(result["status"], "too_many_candidates")
        c.read_note.assert_not_called()
        archive(self.client, self.folder, edit_review=lambda n: n.update(uncertainty="Alternative"))
        with patch("runkeep_nas.client._copy_local") as read:
            self.assertEqual(self.ask("first full")["status"], "ambiguous")
            read.assert_not_called()

    def test_size_limit_before_transfer_and_duplicate_json_keys(self):
        for day, log, note in (
            ("2031-02-10", lambda d: d.update(text="a" * 32768), None),
            ("2031-02-11", None, lambda n: n.update(text="a" * 32768)),
        ):
            archive(self.client, self.folder, day, edit_log=log, edit_review=note)
            self.assertEqual(self.ask("periods full", day)["status"], "incomplete")
        record = archive(self.client, self.folder)
        raw = self.client.read_note(record["id"])
        c = Mock()
        c.lookup.return_value = nullcontext(c)
        c.request.return_value = {"records": [record]}
        for payload in (b'{"start":"other",' + raw[1:], b'{"extra":NaN,' + raw[1:], b"\xff"):
            c.read_note.return_value = payload
            result = ask_timeline(c, self.profile, "first full", date=DAY)
            self.assertEqual(result["status"], "invalid_review")

    def test_one_date_one_profile_and_validation_of_literal_patterns(self):
        archive(self.client, self.folder)
        result = self.ask("Please tell me when was the depot full on February 12th, 2031?", None)
        self.assertEqual(result["total_seconds"], 200)
        self.assertEqual(self.ask("periods full", "2031-02-13")["status"], "not_found")
        path = self.folder / "rules.toml"
        original = PROFILE.read_text()
        for spec in (
            original.replace("capacity = 2", "capacity = true"),
            original.replace("arrival = 1", "arrival = false"),
            original.replace("full = [2, 2]", "full = [2, 3]"),
            original.replace("full = [2, 2]", "arrival = [2, 2]"),
            original.replace("pull in", "|pull in"),
            original.replace("last =", "periods ="),
            "x" * 65537,
        ):
            path.write_text(spec)
            with self.assertRaises(ValueError):
                load_profile(path)

    def test_read_only_gateway_and_cli_match_the_library(self):
        archive(self.client, self.folder)
        args = [
            sys.executable,
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.root),
            "--expect",
            self.identity,
        ]
        other = Client(ssh="example", expect=self.identity)
        mount = next(p for p in self.root.resolve().parents if os.path.ismount(p))
        other.command = [*args, "--mount", str(mount), "gateway", "--read-only"]
        q = "When was the depot full?"
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNKEEP_")}
        actual = subprocess.check_output(
            [*args, "timeline", q, "--profile", str(PROFILE), "--date", DAY], env=env
        )
        self.assertEqual(json.loads(actual), self.ask(q))
        self.assertEqual(ask_timeline(other, self.profile, q, date=DAY), self.ask(q))
        self.assertEqual(self.client.request("stats")["records"], 2)

    def test_decline_wrong_source_scope_or_role_before_reading_its_payload(self):
        note = archive(self.client, self.folder)
        raw = json.loads(self.client.read_note(note["id"]))
        source = self.client.request("show", id=note["parents"][0])["record"]
        keys = ("project", "run", "agent", "tags")
        for change in (dict(project="other"), dict(run="other"), dict(tags=["unrelated"])):
            opts = {k: source[k] for k in keys}
            opts.update(change)
            wrong = self.client.put(self.folder / "changes.json", **opts)["record"]
            raw["source"]["record_id"] = wrong["id"]
            path = self.folder / "replacement.json"
            path.write_text(json.dumps(raw))
            replacement = self.client.put(
                path,
                project="depot",
                run="shift-" + DAY,
                agent="reviewer",
                tags=["shift-review"],
                parents=[wrong["id"]],
            )["record"]
            reader = Mock()
            reader.lookup.return_value = nullcontext(reader)
            reader.request.side_effect = [
                {"records": [replacement]},
                self.client.request("show", id=wrong["id"]),
            ]
            reader.read_note.side_effect = self.client.read_note
            result = ask_timeline(reader, self.profile, "all full", date=DAY)
            self.assertEqual(result["status"], "incomplete")
            reader.read_note.assert_called_once_with(replacement["id"])

    def test_boundary_tick_can_witness_a_transition_with_no_elapsed_time(self):
        def last_tick(log):
            log["events"][-1]["at"] = DAY + "T18:07:00+01:00"

        archive(self.client, self.folder, edit_log=last_tick)
        result = self.ask("through-end full")
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["total_seconds"], 0)
        self.assertEqual(result["periods"][0]["start_event_id"], "row-5")
        self.assertEqual(result["periods"][0]["end_boundary"], "review_end")
        self.assertEqual(self.ask("periods full")["total_seconds"], 90)
