"""Resolve dated timeline questions from a reviewed window and its small event log."""

import json
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .client import NOTE_LIMIT, check_receipt
from .questions import (
    CALENDAR,
    LIMIT,
    TAG,
    Event,
    calendar_day,
    choices,
    invalid_number,
    iso_day,
    items,
    unique_fields,
    words,
)
from .records import string
from .store import plain_file
from .timeline import IncompleteCoverage, Timeline, bounds, check, review_window

EVENT_OPS = ("first", "last", "all")
STATE_OPS = (*EVENT_OPS, "periods", "through-end")
SYNONYMS = {"last": "last|final", "all": "all|every"}


@dataclass(frozen=True)
class Profile:
    project: str
    run_prefix: str
    reviewer: str
    tag: str
    source_tag: str
    capacity: int
    events: dict
    conditions: dict
    rules: tuple


def tag(name):
    check(TAG.fullmatch(string(name, 80)))
    return name


def load_profile(path):
    """Compile only literal word alternatives from trusted operator configuration."""
    file = Path(path)
    if not plain_file(file):
        raise ValueError("Use a regular timeline profile")
    with file.open("rb") as f:
        raw = f.read(65537)
    if len(raw) > 65536:
        raise ValueError("Timeline profile exceeds 64 KiB")
    spec = tomllib.loads(raw.decode("utf-8-sig"))
    phrases = spec.pop("phrases", {})
    check(
        set(spec)
        == {
            "project",
            "run_prefix",
            "reviewer",
            "tag",
            "source_tag",
            "capacity",
            "events",
            "conditions",
        }
    )
    capacity = spec["capacity"]
    check(type(capacity) is int and 1 <= capacity <= 2**31 - 1)
    events, conditions = spec["events"], spec["conditions"]
    check(isinstance(events, dict) and isinstance(conditions, dict))
    check(0 < len(events) <= 32 and len(conditions) <= 32)
    check(not events.keys() & conditions.keys())
    check(isinstance(phrases, dict) and phrases.keys() <= events.keys() | conditions.keys())
    check(all(type(d) is int and abs(d) <= capacity for d in events.values()))
    ranges = {name: bounds(pair, capacity) for name, pair in conditions.items()}
    rules = []
    for name in (*events, *conditions):
        tag(name)
        operators = EVENT_OPS if name in events else STATE_OPS
        terms = phrases.get(name, {})
        check(isinstance(terms, dict) and terms.keys() <= set(operators))
        for op in operators:
            patterns = [(choices(SYNONYMS.get(op, op)), choices(name))]
            if op in terms:
                for row in items(terms[op], 64):
                    patterns.append(tuple(choices(part) for part in items(row, 12)))
            rules.append((op, Event(name, (), tuple(patterns))))
    check(spec["tag"] != spec["source_tag"])
    return Profile(
        string(spec["project"]),
        string(spec["run_prefix"], 150, optional=True),
        string(spec["reviewer"]),
        tag(spec["tag"]),
        tag(spec["source_tag"]),
        capacity,
        events,
        ranges,
        tuple(rules),
    )


def plan(profile, question, date=None):
    text = " ".join(unicodedata.normalize("NFKC", string(question, 500)).casefold().split())
    try:
        days = {calendar_day(m) for m in CALENDAR.finditer(text)}
        if date is not None:
            days.add(iso_day(date))
    except ValueError:
        return {"status": "invalid_date"}
    if len(days) > 1:
        return {"status": "date_conflict"}
    text = " ".join(words(CALENDAR.sub(" ", text)))
    for prefix in ("please ", "could you ", "can you ", "tell me "):
        text = text.removeprefix(prefix)
    tokens = tuple(text.removesuffix(" please").split())
    hits = [(op, rule.tag) for op, rule in profile.rules if rule.matches(tokens)]
    if len(hits) != 1:
        return {"status": "ambiguous" if hits else "unsupported"}
    if not days:
        return {"status": "needs_date"}
    day = next(iter(days)).isoformat()
    select, subject = hits[0]
    return dict(
        project=profile.project,
        run=profile.run_prefix + day,
        date=day,
        subject=subject,
        select=select,
        kind="event" if subject in profile.events else "condition",
    )


def document(raw, scope, schema):
    data = json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique_fields, parse_constant=invalid_number
    )
    check(isinstance(data, dict) and data["schema"] == schema)
    check(all(data[key] == scope[key] for key in ("project", "run")))
    return data


def small_record(record, scope):
    return (
        record["project"] == scope["project"]
        and record["run"] == scope["run"]
        and record["name"].endswith(".json")
        and record["size"] <= NOTE_LIMIT
    )


def ask_timeline(client, profile, question, *, date=None):
    """Only a unique intent, date and review may authorize the two bounded reads."""
    scope = plan(profile, question, date)
    if "status" in scope:
        return scope
    with client.lookup() as reader:
        return resolve(reader, profile, scope)


def resolve(reader, profile, scope):
    page = reader.request(
        "find", project=scope["project"], run=scope["run"], query=profile.tag, limit=LIMIT
    )["records"]
    if len(page) >= LIMIT:
        return dict(scope, status="too_many_candidates")
    matches = [r for r in page if profile.tag in r["tags"] and r["agent"] == profile.reviewer]
    if len(matches) != 1:
        return dict(scope, status="ambiguous" if matches else "not_found")
    record = matches[0]
    check_receipt(record, record["id"])
    if not small_record(record, scope) or len(record["parents"]) != 1:
        return dict(scope, status="incomplete")
    raw = reader.read_note(record["id"])
    parent_id = record["parents"][0]
    try:
        note = document(raw, scope, "runkeep/timeline/1")
        window = review_window(note, scope["date"], profile.capacity)
        uncertainty = string(note["uncertainty"], 1000)
        ref = note["source"]
        check(isinstance(ref, dict) and ref["record_id"] == parent_id and type(ref["bytes"]) is int)
    except IncompleteCoverage:
        return dict(scope, status="incomplete_coverage")
    except (ValueError, KeyError, TypeError, RecursionError):
        return dict(scope, status="invalid_review")
    linked = reader.request("show", id=parent_id)
    parent = linked["record"]
    check_receipt(parent, parent_id)
    if (
        not small_record(parent, scope)
        or profile.source_tag not in parent["tags"]
        or record["id"] not in linked["children"]
        or ref.get("sha256") != parent["sha256"]
        or ref.get("bytes") != parent["size"]
        or ref.get("filename") != parent["name"]
    ):
        return dict(scope, status="incomplete")
    body = reader.read_note(parent_id)
    try:
        log = document(body, scope, "runkeep/changes/1")
        line = Timeline.build(window, log["events"], profile.capacity, profile.events)
    except (ValueError, KeyError, TypeError, RecursionError):
        return dict(scope, status="invalid_log")
    subject, select = scope["subject"], scope["select"]
    if scope["kind"] == "event":
        answer = line.event_times(subject, select)
    else:
        answer = line.condition(profile.conditions[subject], select)
    return dict(
        scope,
        **answer,
        window=line.summarize(),
        capacity=profile.capacity,
        review_id=record["id"],
        review_sha256=record["sha256"],
        source_id=parent_id,
        source_sha256=parent["sha256"],
        uncertainty=uncertainty,
    )
