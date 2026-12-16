"""Portable, explicit selections below an operator-controlled directory."""

import hashlib
import os
import re
import unicodedata
from pathlib import Path

from .receipts import directory, require, unlinked
from .records import MIB, digest, string

_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.I)
_FORBIDDEN = frozenset('/\\:*?"<>|')


def component(name):
    """Choose names with the same meaning on Windows and POSIX."""
    string(name, 255)
    require(
        name == name.strip()
        and not name.startswith(".")
        and not name.endswith(".")
        and not _FORBIDDEN.intersection(name)
        and not _DEVICE.fullmatch(name.split(".", 1)[0].rstrip())
        and not any(unicodedata.category(c) in {"Cc", "Cf"} for c in name)
        and len(name.encode()) <= 255,
        "Use a plain, non-hidden filename",
    )
    return name


def relative_name(text):
    parts = string(text, 1024).split("/")
    require(len(parts) <= 12, "Selected path is too deep")
    return "/".join(component(p) for p in parts)


def paths(names):
    """Check the full selection before resolving a single path."""
    require(isinstance(names, (tuple, list)), "Pass a list of relative paths")
    result, seen = [], set()
    for name in names:
        name = relative_name(name)
        key = unicodedata.normalize("NFC", name).casefold()
        require(key not in seen, "Repeated or ambiguous path")
        seen.add(key)
        result.append(name)
    for key in seen:
        require(
            not any(parent.as_posix() in seen for parent in Path(key).parents),
            "A selected file cannot also be a directory",
        )
    return result


def check_folders(names):
    """Do not merge distinct producer folders on case- or normalization-blind filesystems."""
    folders = {}
    for name in names:
        for parent in Path(name).parents:
            text = parent.as_posix()
            key = unicodedata.normalize("NFC", text).casefold()
            require(folders.setdefault(key, text) == text, "Ambiguous folder names")


def source_file(root, name):
    p = root / relative_name(name)
    parent = directory(p.parent)
    require(parent.is_relative_to(root), "File is outside the selected directory")
    unlinked(p)
    require(p.resolve(strict=True) == p, "Unexpected file alias")
    return p


def fingerprint(root, name, *, expected_size=None):
    p = source_file(root, name)
    first = unlinked(p)
    with p.open("rb") as f:
        opened = os.fstat(f.fileno())
        require(os.path.samestat(first, opened), "Source changed during selection")
        if expected_size is None:
            sha = digest(f)
        else:
            require(opened.st_size == expected_size, "Local file size differs from receipt")
            # A concurrent append must not turn a bounded request into a growing read.
            remaining = expected_size
            hasher = hashlib.sha256()
            while remaining:
                chunk = f.read(min(MIB, remaining))
                require(chunk, "Source changed during selection")
                hasher.update(chunk)
                remaining -= len(chunk)
            sha = hasher.hexdigest()
        last = os.fstat(f.fileno())
    current = unlinked(p)
    require(
        os.path.samestat(first, current)
        and first.st_size == last.st_size == current.st_size
        and first.st_mtime_ns == last.st_mtime_ns == current.st_mtime_ns,
        "Source changed during selection",
    )
    return {"size": last.st_size, "sha256": sha}
