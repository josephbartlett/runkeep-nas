"""Portable logical backups using the existing read-only protocol. Stop writers first."""

import hashlib
import os
import shutil

from .client import Client, check_receipt
from .receipts import (
    directory,
    encode,
    new_output,
    read_sealed,
    require,
    unlinked,
    unused,
    write_new,
)
from .records import ID, MIB, digest
from .runs import MAX_DOCUMENT, validate_receipt
from .store import check_mount, initialize, sync_dir

SCHEMA = "runkeep/backup/1"
WITH_RECEIPTS = "runkeep/backup/2"
MAX_RECEIPTS = 256
MAX_RECEIPT_BYTES = 16 * MIB
MANIFEST = "manifest.json"
MAX_RECORDS = 50000
MAX_BYTES = 64 * MIB


def _metadata(row):
    return {k: v for k, v in row.items() if k not in ("id", "created", "pinned")}


def _inventory(doc):
    """Validate every row and require the original parent-before-child insertion order."""
    require(set(doc) == {"schema", "vault_id", "reserve_bytes", "records"}, "Invalid backup")
    require(
        doc["schema"] == SCHEMA
        and isinstance(doc["vault_id"], str)
        and ID.fullmatch(doc["vault_id"]),
        "Invalid backup identity",
    )
    reserve, rows = doc["reserve_bytes"], doc["records"]
    require(type(reserve) is int and 0 <= reserve <= 2**62, "Invalid archive reserve")
    require(isinstance(rows, list) and len(rows) <= MAX_RECORDS, "Invalid backup record count")
    seen, unique = set(), {}
    for row in rows:
        require(
            isinstance(row, dict)
            and type(row.get("created")) is int
            and 0 <= row["created"] < 2**63
            and type(row.get("pinned")) is bool,
            "Invalid record time or hold",
        )
        try:
            check_receipt(row, row["id"])
        except (KeyError, TypeError) as exc:
            raise ValueError("Invalid backup record") from exc
        require(row["id"] not in seen, "Repeated backup record")
        require(set(row["parents"]) <= seen, "Missing or unordered backup parent")
        seen.add(row["id"])
        prior = unique.setdefault(row["sha256"], row)
        require(prior["size"] == row["size"], "Inconsistent object sizes")
    return unique


def _catalog(client):
    stats = client.request("stats")
    count = stats["records"]
    require(stats["vault_id"] == client.identity, "Unexpected source archive")
    require(type(count) is int and 0 <= count <= MAX_RECORDS, "Too many records for one backup")
    rows, size = [], 0
    for offset in range(0, count, 200):
        page = client.request("find", limit=200, offset=offset)["records"]
        require(
            type(page) is list and len(page) == min(count - offset, 200),
            "Archive changed during inventory",
        )
        size += len(encode(page, MAX_BYTES)) - 2
        require(size <= MAX_BYTES, "Backup inventory exceeds size limit")
        rows.extend(page)
    doc = dict(
        schema=SCHEMA,
        vault_id=client.identity,
        reserve_bytes=stats["reserve_bytes"],
        records=rows[::-1],
    )
    unique = _inventory(doc)
    encode(doc, MAX_BYTES)
    require(
        len(unique) == stats["objects"]
        and sum(r["size"] for r in unique.values()) == stats["stored_bytes"]
        and sum(r["size"] for r in rows) == stats["logical_bytes"],
        "Catalog totals differ",
    )
    return doc, unique


def _validate_receipts(doc, receipts):
    """Only a selected, byte-exact producer receipt may add paths to the backup."""
    require(
        isinstance(receipts, dict) and 0 < len(receipts) <= MAX_RECEIPTS,
        "Invalid backup receipt count",
    )
    rows = {row["id"]: row for row in doc["records"]}
    total = 0
    for pin, receipt in receipts.items():
        plan, entries = validate_receipt(receipt)
        raw = encode(receipt, MAX_DOCUMENT, pretty=True)
        total += len(raw)
        require(total <= MAX_RECEIPT_BYTES, "Run receipts exceed the combined size limit")
        require(hashlib.sha256(raw).hexdigest() == pin, "Noncanonical receipt or digest mismatch")
        require(plan["vault_id"] == doc["vault_id"], "Receipt belongs to a different archive")
        for _, meta, key in entries:
            require(
                key in rows and _metadata(rows[key]) == meta,
                "Receipt references evidence outside the backup",
            )


def _manifest(doc, selected):
    require(isinstance(selected, (list, tuple)), "Expected a list of receipt and digest pairs")
    if not selected:
        return doc
    require(len(selected) <= MAX_RECEIPTS, "Too many run receipts")
    receipts, total = {}, 0
    for path, pin in selected:
        receipt = read_sealed(path, pin, MAX_DOCUMENT)
        require(pin not in receipts, "Repeated run receipt")
        total += len(encode(receipt, MAX_DOCUMENT, pretty=True))
        require(total <= MAX_RECEIPT_BYTES, "Run receipts exceed the combined size limit")
        receipts[pin] = receipt
    _validate_receipts(doc, receipts)
    result = dict(doc, schema=WITH_RECEIPTS, receipts=receipts)
    encode(result, MAX_BYTES)
    return result


def _summary(doc, unique, fingerprint, receipts):
    result = dict(
        ok=True,
        vault_id=doc["vault_id"],
        manifest_sha256=fingerprint,
        records=len(doc["records"]),
        objects=len(unique),
        stored_bytes=sum(r["size"] for r in unique.values()),
        logical_bytes=sum(r["size"] for r in doc["records"]),
    )
    if receipts:
        keys = [key for item in receipts.values() for key in item["record_ids"]]
        result.update(
            receipt_sha256s=sorted(receipts),
            receipt_files=len(keys),
            records_without_receipts=len(doc["records"]) - len(set(keys)),
        )
    return result


def _check_payloads(root, unique):
    objects = root / "objects"
    unlinked(objects, folder=True)
    require({p.name for p in objects.iterdir()} == set(unique), "Backup object inventory differs")
    for key, row in unique.items():
        item = objects / key
        require(unlinked(item).st_size == row["size"], "Backup object size mismatch")
        with item.open("rb") as f:
            require(digest(f) == key, "Backup object digest mismatch")


def _read(root, fingerprint):
    require({p.name for p in root.iterdir()} == {MANIFEST, "objects"}, "Unexpected backup contents")
    doc = read_sealed(root / MANIFEST, fingerprint, MAX_BYTES)
    receipts = {}
    embedded = doc.get("schema") == WITH_RECEIPTS
    if embedded:
        receipts = doc.pop("receipts", None)
        doc["schema"] = SCHEMA
    unique = _inventory(doc)
    if embedded:
        _validate_receipts(doc, receipts)
    _check_payloads(root, unique)
    return doc, unique, receipts


def check_backup(source, fingerprint):
    """Independently check a complete backup against an external digest."""
    doc, unique, receipts = _read(directory(source), fingerprint)
    return _summary(doc, unique, fingerprint, receipts)


def verified_inventory(source, fingerprint, replica):
    """Verify an entire rebuilt archive against a trusted backup before offload review."""
    doc, unique, receipts = _read(directory(source), fingerprint)
    require(replica.identity != doc["vault_id"], "Recovery requires a different vault identity")
    _audit(replica, len(unique))
    rebuilt, _ = _catalog(replica)
    require(
        rebuilt == dict(doc, vault_id=replica.identity), "Recovered catalog differs from the backup"
    )
    return dict(doc, schema=WITH_RECEIPTS, receipts=receipts) if receipts else doc


def _audit(client, expected):
    result = client.request("audit")
    require(
        result["ok"] is True and result["verified_objects"] == expected,
        "Archive audit failed. Preserve the source and inspect audit findings.",
    )


def _space(parent, unique, reserve, *, extra=0):
    require(type(reserve) is int and 0 <= reserve <= 2**62, "Invalid destination reserve")
    needed = sum(r["size"] for r in unique.values()) + extra
    require(
        shutil.disk_usage(parent).free >= needed + reserve + 4 * MIB,
        "Insufficient destination space for archive, reserve and margin",
    )


def backup(client, destination, *, reserve=1024 * MIB, receipts=()):
    """Back up a whole vault. Pass (path, trusted SHA-256) pairs to preserve run layouts."""
    dest = new_output(destination)
    client.outside(dest)
    doc, unique = _catalog(client)
    manifest = _manifest(doc, receipts)
    manifest_size = len(encode(manifest, MAX_BYTES))
    _space(dest.parent, unique, reserve, extra=manifest_size)
    _audit(client, len(unique))
    dest.mkdir(mode=0o700)
    objects = dest / "objects"
    objects.mkdir(mode=0o700)
    sync_dir(dest.parent)
    for key, row in unique.items():
        _space(objects, {key: row}, reserve, extra=manifest_size)
        restored = client.restore(row["id"], objects / key)
        require(
            restored == dict(id=row["id"], verified=True, size=row["size"], sha256=key),
            "Restore differs from the inventoried object",
        )
    _check_payloads(dest, unique)
    _audit(client, len(unique))
    final, _ = _catalog(client)
    require(
        doc == final, "Source changed during backup. Stop writers and retry in a new directory."
    )
    require({p.name for p in dest.iterdir()} == {"objects"}, "Unexpected files in backup")
    require(
        shutil.disk_usage(dest).free >= reserve + 4 * MIB + manifest_size,
        "Insufficient destination space for the manifest",
    )
    sync_dir(objects)
    fingerprint = write_new(dest / MANIFEST, manifest, MAX_BYTES)
    return _summary(doc, unique, fingerprint, manifest.get("receipts", {}))


def _receipt_destination(path, root, dest, receipts):
    require(receipts, "This backup contains no run receipts")
    target = new_output(path)
    require(
        target != dest and not target.is_relative_to(root),
        "Choose a new receipt directory outside the backup and all vaults",
    )
    return target


def recover(source, destination, fingerprint, *, mount=None, receipts_to=None):
    """Rebuild a new vault. Optionally export exact run receipts into a separate directory."""
    root, dest = directory(source), new_output(destination)
    require(not dest.is_relative_to(root), "Choose a destination outside the backup")
    if mount is not None:
        check_mount(dest.parent, mount)
    doc, unique, receipts = _read(root, fingerprint)
    handoff = None
    if receipts_to is not None:
        handoff = _receipt_destination(receipts_to, root, dest, receipts)
    if handoff is not None:
        size = sum(len(encode(r, MAX_DOCUMENT, pretty=True)) for r in receipts.values())
        if handoff.parent.stat().st_dev == dest.parent.stat().st_dev:
            _space(dest.parent, unique, doc["reserve_bytes"], extra=size)
        else:
            _space(dest.parent, unique, doc["reserve_bytes"])
            _space(handoff.parent, {}, 0, extra=size)
        handoff.mkdir(mode=0o700)
        sync_dir(handoff.parent)
        for pin, receipt in sorted(receipts.items()):
            saved = write_new(handoff / f"{pin}.json", receipt, MAX_DOCUMENT, pretty=True)
            require(saved == pin, "Recovered receipt digest mismatch")
    _space(dest.parent, unique, doc["reserve_bytes"])
    dest.mkdir(mode=0o700)
    sync_dir(dest.parent)
    stage = dest / ".building"
    identity = initialize(stage, reserve=doc["reserve_bytes"], mount=mount)["vault_id"]
    require(identity != doc["vault_id"], "Expected a new archive identity")
    target = Client(stage, expect=identity, mount=mount)
    for row in doc["records"]:
        item = root / "objects" / row["sha256"]
        unlinked(item)
        with item.open("rb") as f:
            saved = target.store.put(_metadata(row), f)
        check_receipt(saved["record"], row["id"])
    with target.store.session(write=True) as con:
        con.executemany(
            "UPDATE evidence SET created=?,pinned=? WHERE id=?",
            [(r["created"], int(r["pinned"]), r["id"]) for r in doc["records"]],
        )
        target.store.space(con, 0)
    _audit(target, len(unique))
    rebuilt, _ = _catalog(target)
    require(rebuilt == dict(doc, vault_id=identity), "Recovered catalog differs from the backup")
    require(
        {p.name for p in stage.iterdir()} == {"objects", "catalog.sqlite", "runkeep.id"},
        "Unexpected files in recovered vault",
    )
    # Use a new, private directory. Install the marker last so incomplete output cannot open.
    for name in ("objects", "catalog.sqlite", "runkeep.id"):
        if mount is not None:
            check_mount(dest, mount)
        target_path = unused(dest / name)
        os.rename(stage / name, target_path)
        sync_dir(dest)
    stage.rmdir()
    sync_dir(dest)
    fresh = Client(dest, expect=identity, mount=mount)
    _audit(fresh, len(unique))
    result = dict(
        _summary(doc, unique, fingerprint, receipts),
        vault_id=identity,
        source_vault_id=doc["vault_id"],
        rebuild_vectors=True,
    )
    if receipts:
        result["receipts_written"] = len(receipts) if handoff is not None else 0
    return result
