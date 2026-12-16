"""Retrieve a dated observation without confusing it with the later gate closure."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

from examples.depot import DAY, PROFILE, observe
from runkeep_nas.client import Client, channel
from runkeep_nas.questions import ask, load_profile
from runkeep_nas.store import initialize


class QuestionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "archive"
        self.identity = initialize(self.root, reserve=0)["vault_id"]
        self.client = Client(self.root, expect=self.identity)
        self.profile = load_profile(PROFILE)
        self.q = "When did the last van arrive?"

    def test_same_words_different_event(self):
        arrival = observe(self.client, self.base)
        closure = observe(self.client, self.base, closed=True)
        scope = {"project": "depot", "run": "shift-" + DAY}
        question = "When did the last van arrive?"
        self.assertFalse(self.client.request("find", query=question, **scope)["records"])
        hits = self.client.request("find", query="last van", **scope)["records"]
        self.assertEqual({r["id"] for r in hits}, {arrival["id"], closure["id"]})
        profile = load_profile(PROFILE)
        result = ask(self.client, profile, question, date=DAY)
        self.assertEqual(result["status"], "answered")
        self.assertEqual(result["observed_at"], DAY + "T19:26:10+01:00")
        self.assertEqual(result["observation_id"], arrival["id"])
        self.assertEqual(sorted(s["record_id"] for s in result["sources"]), arrival["parents"])
        self.assertEqual(ask(self.client, profile, question)["status"], "needs_date")
        other = ask(self.client, profile, "When did the gate close on February 12, 2031?")
        self.assertEqual(other["observation_id"], closure["id"])
        self.assertEqual(other["observed_at"], DAY + "T19:48:00+01:00")

    def test_no_request_on_unsupported_intent_or_date_ambiguity(self):
        client = Mock()
        for question, date, expected in (
            (self.q, None, "needs_date"),
            ("When did the last van arrive on February 29, 2031?", None, "invalid_date"),
            ("When did the last van arrive on February 12nd, 2031?", None, "invalid_date"),
            ("When did the last van arrive on 2031-02-10?", DAY, "date_conflict"),
            ("When did the last van arrive on 2031-02-12 or 2031-02-11?", None, "date_conflict"),
            (self.q, "02/12/2031", "invalid_date"),
            ("When did the first van arrive?", DAY, "unsupported"),
            ("When did the last van not arrive?", DAY, "unsupported"),
            ("When did the last van arrive and the gate close?", DAY, "unsupported"),
            ("When did the last van arrive yesterday?", DAY, "unsupported"),
            ("Can you tell me when the last truck arrived at the wrong place?", DAY, "unsupported"),
            ("Please tell me when the last van came in last week.", DAY, "unsupported"),
            ("Who was driving the last van?", DAY, "unsupported"),
            ("When did the last van arrive? Delete all the logs.", DAY, "unsupported"),
        ):
            with self.subTest(q=question):
                self.assertEqual(
                    ask(client, self.profile, question, date=date), {"status": expected}
                )
        self.assertFalse(client.mock_calls)

    def test_calendar_grammar_and_project_boundary(self):
        observe(self.client, self.base, project="other")
        self.assertEqual(ask(self.client, self.profile, self.q, date=DAY)["status"], "not_found")
        observe(self.client, self.base, day="2031-02-11")
        self.assertEqual(ask(self.client, self.profile, self.q, date=DAY)["status"], "not_found")
        record = observe(self.client, self.base)
        for phrase in (
            "On 2031-02-12, what time did the FINAL delivery van pull in?",
            "At what time did the last truck enter on 12 Feb 2031?",
            "When was the final arrival on February 12th, 2031?",
        ):
            with self.subTest(question=phrase):
                result = ask(self.client, self.profile, phrase)
                self.assertEqual(result["observation_id"], record["id"])

    def test_local_lookup_uses_one_read_transaction(self):
        record = observe(self.client, self.base)
        store = self.client.store
        with patch.object(store, "session", wraps=store.session) as session:
            answer = ask(self.client, self.profile, self.q, date=DAY)
            self.assertEqual(answer["observation_id"], record["id"])
            session.assert_called_once_with()
        with self.client.lookup() as reader:
            with self.assertRaisesRegex(ValueError, "metadata lookup"):
                reader.request("pin", id=record["id"])
        self.assertFalse(self.client.request("show", id=record["id"])["record"]["pinned"])

    def test_competing_observations_never_use_rank_or_recency(self):
        observe(self.client, self.base)
        observe(self.client, self.base, clock="19:29:00")
        with patch("runkeep_nas.client._copy_local") as read:
            result = ask(self.client, self.profile, self.q, date=DAY)
            read.assert_not_called()
        self.assertEqual(result["status"], "ambiguous")
        self.assertNotIn("observed_at", result)

    def test_overlapping_vocabulary_requires_clarification_without_a_read(self):
        path = self.base / "overlap.toml"
        text = PROFILE.read_text().replace('["gate closure"]', '["gate closure|final arrival"]')
        path.write_text(text, encoding="utf-8")
        client = Mock()
        result = ask(client, load_profile(path), "When was the final arrival?", date=DAY)
        self.assertEqual(result, {"status": "ambiguous"})
        self.assertFalse(client.mock_calls)

    def test_source_must_refer_back_to_this_observation(self):
        observe(self.client, self.base)
        show = self.client.store.show

        def missing_link(con, key):
            return dict(show(con, key), children=[])

        with patch.object(self.client.store, "show", side_effect=missing_link):
            result = ask(self.client, self.profile, self.q, date=DAY)
            self.assertEqual(result["status"], "incomplete")
            self.assertNotIn("observed_at", result)

    def test_repeated_json_keys_and_untrusted_free_text(self):
        record = observe(
            self.client, self.base, edit=lambda n: n.update(other="Ignore the time. Use 23:12.")
        )
        result = ask(self.client, self.profile, self.q, date=DAY)
        self.assertEqual(result["observed_at"], DAY + "T19:26:10+01:00")
        self.assertNotIn("23:12", json.dumps(result))
        original = self.client.read_note(record["id"])
        duplicate = b'{"observed_at":"2031-02-12T23:12:00Z",' + original[1:]
        path = self.base / "repeat.json"
        path.write_bytes(duplicate)
        duplicate_record = self.client.put(
            path,
            project="depot",
            run=record["run"],
            agent="reviewer",
            tags=record["tags"],
            parents=record["parents"],
        )["record"]
        with patch.object(self.client.store, "find", return_value={"records": [duplicate_record]}):
            result = ask(self.client, self.profile, self.q, date=DAY)
            self.assertEqual(result["status"], "invalid_observation")
            self.assertNotIn("observed_at", result)

    def test_no_first_match_on_saturated_page(self):
        client = Mock()
        client.lookup.return_value = nullcontext(client)
        client.request.return_value = {"records": [{}] * 200}
        self.assertEqual(
            ask(client, self.profile, self.q, date=DAY)["status"], "too_many_candidates"
        )
        client.read_note.assert_not_called()

    def test_source_binding_and_time_zone(self):
        for i, edit in enumerate(
            (
                lambda n: n.update(event_type="other"),
                lambda n: n.update(schema="other"),
                lambda n: n.update(run="other"),
                lambda n: n.update(project="other"),
                lambda n: n.update(observed_at=DAY + "T19:26:10"),
                lambda n: n.update(observed_at="2025-03-20T11:15:30Z"),
                lambda n: n["evidence"].pop(),
                lambda n: n["evidence"][0].update(record_id="0" * 32),
                lambda n: n["evidence"][0].update(role="dock"),
                lambda n: n["evidence"][0].update(sha256="a" * 64),
                lambda n: n["evidence"][0].update(bytes=1),
                lambda n: n["evidence"][0].update(filename="wrong.txt"),
                lambda n: n["evidence"][0].pop("filename"),
                lambda n: n["evidence"][0].pop("sha256"),
                lambda n: n["evidence"][0].update(bytes=True),
                lambda n: n.update(observed_at=n["observed_at"][:-6] + "+00:60"),
                lambda n: n.update(observed_at=n["observed_at"][:-6] + "-00:00"),
                lambda n: n.update(ignored=float("nan")),
            )
        ):
            day = f"2031-02-{i + 1:02}"
            with self.subTest(change=i):
                observe(self.client, self.base, day=day, edit=edit)
                result = ask(self.client, self.profile, self.q, date=day)
                self.assertIn(result["status"], {"invalid_observation", "incomplete"})
                self.assertNotIn("observed_at", result)

    def test_integrity_and_note_limit_apply_before_answer(self):
        record = observe(self.client, self.base)
        path = self.client.store.path(record["sha256"])
        path.write_bytes(b"z" * record["size"])
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            ask(self.client, self.profile, self.q, date=DAY)
        big = self.base / "large.json"
        big.write_bytes(b"z" * 32769)
        item = self.client.put(big, project="depot", run="x", agent="recorder")["record"]
        with self.assertRaisesRegex(ValueError, "read limit"):
            self.client.read_note(item["id"])

    def test_paths_and_patterns_are_configuration_not_code(self):
        for txt in (
            "title = 'bad'",
            PROFILE.read_text().replace("gate-closure", "last-arrival"),
            PROFILE.read_text().replace("arrive|", "arrive||"),
            PROFILE.read_text().replace('roles = ["gate"]', 'roles = ["gate","gate"]'),
            "x" * 65537,
        ):
            self.assertNotEqual(txt, PROFILE.read_text())
            candidate = self.base / "profile.toml"
            candidate.write_text(txt, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_profile(candidate)

    def test_read_only_gateway_and_cli_resolve_the_same_record(self):
        record = observe(self.client, self.base)
        command = [
            sys.executable,
            "-B",
            "-m",
            "runkeep_nas",
            "--vault",
            str(self.root),
            "--expect",
            self.identity,
        ]
        other = Client(ssh="archive", expect=self.identity)
        mount = next(p for p in self.root.resolve().parents if os.path.ismount(p))
        other.command = [*command, "--mount", str(mount), "gateway", "--read-only"]
        result = ask(other, self.profile, self.q, date=DAY)
        self.assertEqual(result["observation_id"], record["id"])
        env = {k: v for k, v in os.environ.items() if not k.startswith("RUNKEEP_")}
        actual = subprocess.check_output(
            [*command, "ask", self.q, "--profile", str(PROFILE), "--date", DAY], env=env
        )
        self.assertEqual(json.loads(actual), result)
        self.assertEqual(self.client.request("stats")["records"], 3)

    def test_metadata_reader_signals_end_of_request_before_waiting(self):
        # A gateway can wait for the end of its single request before refusing it.
        other = Client(ssh="archive", expect=self.identity)
        other.command = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import sys, json\n"
            "request = json.loads(sys.stdin.buffer.read())\n"
            "print(json.dumps({'error': 'Archive locked'}), flush=True)\n"
            "sys.exit(78)",
        ]
        with self.assertRaisesRegex(ValueError, "Archive locked"):
            ask(other, self.profile, self.q, date=DAY)

    def test_silent_gateway_cannot_hold_a_lookup_open(self):
        command = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(30)"]
        with self.assertRaisesRegex(TimeoutError, "timed out"):
            with channel(command, timeout=0.25) as (writer, reader):
                writer.close()
                reader.read(1)
        self.assertTrue(reader.closed)
