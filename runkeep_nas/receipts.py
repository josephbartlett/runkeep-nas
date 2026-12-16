"""Small, private handoff files. A digest must come from a separately trusted source."""

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path

from .records import SHA, canonical


def sync_dir(path):
    if os.name == "posix":
        fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def require(valid, message):
    if not valid:
        raise ValueError(message)


def unlinked(path, *, folder=False):
    """Reject aliases, including Windows reparse points on Python 3.11."""
    info = path.lstat()
    regular = stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode)
    linked = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    require(regular and not linked and (folder or info.st_nlink == 1), "Expected an unlinked path")
    return info


def directory(path):
    path = Path(path).absolute()
    for segment in (*reversed(path.parents), path):
        unlinked(segment, folder=True)
    return path.resolve(strict=True)


def unused(path):
    path = Path(path)
    require(path.name not in ("", ".", ".."), "Choose a new destination")
    target = directory(path.parent) / path.name
    if os.path.lexists(target):
        raise FileExistsError("Destination already exists")
    return target


def _present(path):
    """Check a marker without opening it or following a redirect. Fail closed on other errors."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def outside_archives(folder):
    """Reject storage roots and their descendants, including another client's storage."""
    for parent in (folder, *folder.parents):
        if _present(parent / "runkeep.id") or (
            _present(parent / "manifest.json") and _present(parent / "objects")
        ):
            raise ValueError("Choose a location outside existing vaults and backups")


def new_output(path):
    """Validate an operator-selected output before starting work or creating anything."""
    target = unused(path)
    outside_archives(target.parent)
    return target


def _unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "Duplicate JSON field")
    return result


def _invalid(value):
    raise ValueError("Expected integers in receipt")


def read_sealed(path, fingerprint, limit):
    path = Path(path)
    require(isinstance(fingerprint, str) and SHA.fullmatch(fingerprint), "Expected a SHA-256")
    directory(path.parent)
    require(unlinked(path).st_size <= limit, "Receipt exceeds size limit")
    with path.open("rb") as f:
        body = f.read(limit + 1)
    require(len(body) <= limit, "Receipt exceeds size limit")
    require(hashlib.sha256(body).hexdigest() == fingerprint, "Receipt digest mismatch")
    try:
        data = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique,
            parse_float=_invalid,
            parse_constant=_invalid,
        )
    except RecursionError as exc:
        raise ValueError("Receipt is too deeply nested") from exc
    require(type(data) is dict, "Expected a JSON object")
    return data


def encode(data, limit, *, pretty=False):
    body = json.dumps(data, sort_keys=True, indent=2) if pretty else canonical(data)
    raw = (body + "\n").encode("ascii")
    require(len(raw) <= limit, "Receipt exceeds size limit")
    return raw


def write_new(path, data, limit, *, pretty=False):
    """Publish complete bytes at an unused path. Never replace a file or link."""
    path = new_output(path)
    raw = encode(data, limit, pretty=pretty)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".receipt-", delete=False) as tmp:
        stage = Path(tmp.name)
    try:
        with stage.open("wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        require(stage.read_bytes() == raw, "Receipt readback failed")
        os.link(stage, path)
    finally:
        stage.unlink(missing_ok=True)
    sync_dir(path.parent)
    return hashlib.sha256(raw).hexdigest()
