"""Wire-safe evidence records, independent of the storage backend."""

import hashlib
import json
import re
from pathlib import Path

DAYS = {"scratch": 7, "standard": 30, "keep": None}
ID = re.compile("[0-9a-f]{32}")
SHA = re.compile("[0-9a-f]{64}")
MIB = 1024**2


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def record_id(metadata):
    return hashlib.sha256(canonical(metadata).encode()).hexdigest()[:32]


def string(value, limit=160, optional=False):
    if not isinstance(value, str) or len(value) > limit or (not optional and not value.strip()):
        raise ValueError(f"Expected a text field of at most {limit} characters")
    if any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError("Control characters and unpaired surrogates are not allowed")
    return value


def validate(meta):
    required = {
        "name",
        "project",
        "run",
        "agent",
        "revision",
        "note",
        "tags",
        "parents",
        "retention",
        "sha256",
        "size",
        "index_text",
    }
    if not isinstance(meta, dict) or set(meta) != required:
        raise ValueError("Unexpected or missing evidence fields")
    for field in ("project", "run", "agent"):
        string(meta[field])
    string(meta["revision"], optional=True)
    string(meta["note"], 2000, optional=True)
    name = string(meta["name"], 255)
    if "/" in name or "\\" in name or name in (".", "..") or ":" in name:
        raise ValueError("Use a filename without a path")
    if (
        not isinstance(meta["retention"], str)
        or meta["retention"] not in DAYS
        or type(meta["index_text"]) is not bool
    ):
        raise ValueError("Invalid retention class or text indexing option")
    if (
        not isinstance(meta["sha256"], str)
        or not SHA.fullmatch(meta["sha256"])
        or type(meta["size"]) is not int
        or not 0 <= meta["size"] < 2**63
    ):
        raise ValueError("Invalid digest or byte count")
    for field in ("tags", "parents"):
        items = meta[field]
        if not isinstance(items, list) or len(items) > 32:
            raise ValueError("Expected a list with at most 32 entries")
        for item in items:
            string(item, 80)
            if field == "parents" and not ID.fullmatch(item):
                raise ValueError("Invalid parent ID")
        if items != sorted(set(items)):
            raise ValueError("Lists must be sorted and unique")
    return meta


def kind(name):
    ext = Path(name).suffix.lower()
    if ext in {".png", ".jpeg", ".jpg", ".webp", ".gif", ".bmp"}:
        return "Image"
    if ext in {".mp4", ".mkv", ".webm", ".mov", ".avi"}:
        return "Video"
    if ext in {".log", ".txt", ".jsonl", ".ndjson"}:
        return "Log"
    if ext in {".zip", ".tar", ".gz", ".7z", ".zst"}:
        return "Archive"
    return "Document"


def transfer(source, target, size):
    """Copy one framed payload, rejecting truncation and hashing as we go."""
    h = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = source.read(min(MIB, remaining))
        if not chunk:
            raise ValueError("Truncated evidence stream")
        remaining -= len(chunk)
        h.update(chunk)
        if target.write(chunk) != len(chunk):
            raise OSError("Incomplete write")
    return h.hexdigest()


def digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def retention(records, now):
    """Protect the full ancestry of every held artifact. Count unique bytes once."""
    by_id = {r["id"]: r for r in records}
    held = {}
    for key, r in by_id.items():
        days = DAYS[r["retention"]]
        if r["pinned"]:
            held[key] = "Pinned"
        elif days is None:
            held[key] = "Keep"
        elif r["created"] + days * 86400 > now:
            held[key] = "Within window"
    queue = list(held)
    while queue:
        for parent in by_id[queue.pop()]["parents"]:
            if parent not in held:
                held[parent] = "Required by retained evidence"
                queue.append(parent)
    held_hashes = {by_id[key]["sha256"] for key in held}
    unique = {}
    pending = []
    for key, r in by_id.items():
        if key in held:
            continue
        shared = r["sha256"] in held_hashes
        pending.append({"id": key, "name": r["name"], "shared_with_retained": shared})
        if not shared:
            unique[r["sha256"]] = r["size"]
    return {
        "preview_only": True,
        "as_of": now,
        "review": pending,
        "held": held,
        "potential_unique_bytes": sum(unique.values()),
    }
