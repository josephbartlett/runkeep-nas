"""Resolve a dated time question against explicit, operator-owned event vocabulary."""

import json
import re
import tomllib
import unicodedata
from dataclasses import dataclass
from datetime import date as Day
from datetime import datetime
from pathlib import Path

from .client import NOTE_LIMIT, check_receipt
from .records import SHA, string
from .store import plain_file

MONTHS = "january february march april may june july august september october november december"
MONTH = {k: i for i, name in enumerate(MONTHS.split(), 1) for k in (name, name[:3])}
MONTH["sept"] = 9
NAMES = "(?:" + "|".join(MONTH) + ")"
CALENDAR = re.compile(
    rf"\b(?:on |for )?(?:(\d{{4}}-\d{{2}}-\d{{2}})|"
    rf"({NAMES})\.? (\d{{1,2}})(st|nd|rd|th)?,? (\d{{4}})|"
    rf"(\d{{1,2}})(st|nd|rd|th)? ({NAMES})\.?,? (\d{{4}}))\b"
)
LEAD = re.compile(
    r"^(?:please )?(?:(?:(?:can|could) you )?tell me )?"
    r"(?:when|(?:at )?what time) (?:did |does |was |were |is )?(?:the )?"
)
TAG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LIMIT = 100


def words(text):
    return tuple(re.findall(r"\w+(?:['’]\w+)?", unicodedata.normalize("NFKC", text).casefold()))


def require(condition, reason="Invalid question profile"):
    if not condition:
        raise ValueError(reason)


def items(values, limit):
    require(isinstance(values, list) and 0 < len(values) <= limit)
    return values


def choices(part):
    options = []
    for alias in items(string(part, 500).split("|"), 32):
        tokens = words(alias)
        require(0 < len(tokens) <= 16)
        options.append(tokens)
    return tuple(options)


@dataclass(frozen=True)
class Event:
    tag: str
    roles: tuple[str, ...]
    patterns: tuple

    def matches(self, tokens):
        # Keep reachable positions instead of expanding the product of all aliases.
        for pattern in self.patterns:
            starts = {0}
            for options in pattern:
                starts = {
                    i + len(variant)
                    for i in starts
                    for variant in options
                    if tokens[i : i + len(variant)] == variant
                }
                if not starts:
                    break
            if len(tokens) in starts:
                return True
        return False


@dataclass(frozen=True)
class Profile:
    project: str
    run_prefix: str
    reviewer: str
    schema: str
    events: tuple[Event, ...]


def load_profile(path):
    file = Path(path)
    require(plain_file(file), "Use a regular question profile")
    with file.open("rb") as f:
        raw = f.read(65537)
    require(len(raw) <= 65536, "Question profile exceeds 64 KiB")
    data = tomllib.loads(raw.decode("utf-8-sig"))
    require(set(data) == {"project", "run_prefix", "reviewer", "schema", "events"})
    events = []
    for spec in items(data["events"], 32):
        require(isinstance(spec, dict) and set(spec) == {"tag", "roles", "patterns"})
        tag = string(spec["tag"], 80)
        roles = tuple(string(r, 80) for r in items(spec["roles"], 32))
        require(TAG.fullmatch(tag) and all(TAG.fullmatch(r) for r in roles))
        require(len(set(roles)) == len(roles) and all(e.tag != tag for e in events))
        patterns = tuple(
            tuple(choices(part) for part in items(row, 12)) for row in items(spec["patterns"], 64)
        )
        events.append(Event(tag, roles, patterns))
    return Profile(
        string(data["project"]),
        string(data["run_prefix"], 150, optional=True),
        string(data["reviewer"]),
        string(data["schema"]),
        tuple(events),
    )


def iso_day(text):
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise ValueError("Use a date in YYYY-MM-DD format")
    return Day.fromisoformat(text)


def calendar_day(match):
    iso, month, day, suffix, year, d, s, m, y = match.groups()
    if iso:
        return iso_day(iso)
    number = int(day or d)
    if suffix or s:
        endings = {1: "st", 2: "nd", 3: "rd"} if not 11 <= number <= 13 else {}
        require((suffix or s) == endings.get(number % 10, "th"), "Invalid day suffix")
    return Day(int(year or y), MONTH[month or m], number)


def plan(profile, question, date):
    text = " ".join(unicodedata.normalize("NFKC", string(question, 500)).casefold().split())
    matches = list(CALENDAR.finditer(text))
    try:
        days = {calendar_day(m) for m in matches}
        if date is not None:
            days.add(iso_day(date))
    except ValueError:
        return None, {"status": "invalid_date"}
    if len(days) > 1:
        return None, {"status": "date_conflict"}
    cleaned = " ".join(words(CALENDAR.sub(" ", text))).removesuffix(" please")
    prefix = LEAD.match(cleaned)
    tokens = tuple(cleaned[prefix.end() :].split()) if prefix else ()
    events = [event for event in profile.events if event.matches(tokens)]
    if len(events) != 1:
        return None, {"status": "ambiguous" if events else "unsupported"}
    if not days:
        return None, {"status": "needs_date"}
    day = next(iter(days)).isoformat()
    return events[0], {
        "project": profile.project,
        "run": profile.run_prefix + day,
        "event_type": events[0].tag,
        "date": day,
    }


def unique_fields(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "Repeated observation field")
    return obj


def invalid_number(_):
    raise ValueError("Non-finite JSON constant")


def parse_note(raw, record, profile, event, scope):
    """Only structured time and linked evidence fields can contribute to an answer."""
    data = json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique_fields, parse_constant=invalid_number
    )
    require(isinstance(data, dict))
    for name in ("project", "run", "event_type"):
        require(data[name] == scope[name])
    require(data["schema"] == profile.schema)
    stamp = data["observed_at"]
    require(
        isinstance(stamp, str)
        and not stamp.endswith("-00:00")
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
            stamp,
        )
    )
    at = datetime.fromisoformat(stamp)
    require(at.date().isoformat() == scope["date"])
    refs = items(data["evidence"], 32)
    require(len(refs) == len(event.roles))
    require(sorted(s["record_id"] for s in refs) == record["parents"])
    require(sorted(s["role"] for s in refs) == sorted(event.roles))
    for ref in refs:
        string(ref["filename"], 255)
        require(SHA.fullmatch(ref["sha256"]))
        require(type(ref["bytes"]) is int and 0 <= ref["bytes"] < 2**63)
    return stamp, refs, string(data.get("uncertainty", ""), 1000, optional=True)


def sources(client, record, event, refs):
    verified = []
    for ref in refs:
        key = ref["record_id"]
        result = client.request("show", id=key)
        parent = result["record"]
        check_receipt(parent, key)
        role = ref["role"]
        if (
            record["id"] not in result["children"]
            or record["run"] != parent["run"]
            or record["project"] != parent["project"]
            or set(parent["tags"]).intersection(event.roles) != {role}
            or ref["filename"] != parent["name"]
            or ref["sha256"] != parent["sha256"]
            or ref["bytes"] != parent["size"]
        ):
            return None
        verified.append(
            dict(role=role, record_id=key, sha256=parent["sha256"], bytes=parent["size"])
        )
    return verified


def ask(client, profile, question, *, date=None):
    """Answer only a single supported event with a complete, consistent source chain."""
    event, scope = plan(profile, question, date)
    if not event:
        return scope
    with client.lookup() as reader:
        return resolve(reader, profile, event, scope)


def resolve(client, profile, event, scope):
    page = client.request(
        "find", project=scope["project"], run=scope["run"], query=event.tag, limit=LIMIT
    )["records"]
    if len(page) >= LIMIT:
        return dict(scope, status="too_many_candidates")
    candidates = [r for r in page if event.tag in r["tags"] and r["agent"] == profile.reviewer]
    if len(candidates) != 1:
        return dict(scope, status="ambiguous" if candidates else "not_found")
    record = candidates[0]
    check_receipt(record, record["id"])
    if (
        record["project"] != scope["project"]
        or record["run"] != scope["run"]
        or not record["name"].endswith(".json")
        or record["size"] > NOTE_LIMIT
        or len(record["parents"]) != len(event.roles)
    ):
        return dict(scope, status="incomplete")
    raw = client.read_note(record["id"])
    try:
        stamp, refs, uncertainty = parse_note(raw, record, profile, event, scope)
    except (ValueError, KeyError, TypeError, RecursionError):
        return dict(scope, status="invalid_observation")
    linked = sources(client, record, event, refs)
    if not linked:
        return dict(scope, status="incomplete")
    return dict(
        scope,
        status="answered",
        observed_at=stamp,
        observation_id=record["id"],
        observation_sha256=record["sha256"],
        uncertainty=uncertainty,
        sources=linked,
    )
