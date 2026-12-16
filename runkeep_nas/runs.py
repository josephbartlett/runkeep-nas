"""Review, archive and recover a selected set of finished files. No directory crawl."""

import hashlib
from pathlib import Path

from .client import check_receipt
from .receipts import (
    directory,
    encode,
    new_output,
    outside_archives,
    read_sealed,
    require,
    write_new,
)
from .records import ID, MIB, record_id, validate
from .selection import check_folders, fingerprint, paths, source_file
from .staging import RecoveryTree

PLAN = "runkeep/plan/1"
RECEIPT = "runkeep/run/1"
MAX_FILES = 32
MAX_DOCUMENT = MIB
ROLES = ("keep", "offload", "scratch", "report")
FIELDS = ("project", "run", "revision", "agent", "note")


def _root(client, path):
    root = directory(path)
    client.outside(root)
    require(
        client.store is None or not client.store.root.is_relative_to(root),
        "Choose a source directory separate from the archive",
    )
    return root


def _external(client, root, path):
    dest = new_output(path)
    client.outside(dest)
    require(not dest.is_relative_to(root), "Keep handoff files outside the source directory")
    return dest


def _entries(plan):
    """Derive the exact wire metadata and IDs without trusting declarations in a receipt."""
    require(
        set(plan) == {"schema", "vault_id", "files", *FIELDS}
        and plan["schema"] == PLAN
        and isinstance(plan["vault_id"], str)
        and ID.fullmatch(plan["vault_id"]),
        "Invalid run plan",
    )
    files = plan["files"]
    require(
        isinstance(files, list) and 0 < len(files) <= MAX_FILES + 1,
        "Select up to 32 files and one optional report",
    )
    for item in files:
        require(
            isinstance(item, dict)
            and set(item) == {"path", "role", "sha256", "size", "index_text"}
            and item["role"] in ROLES,
            "Invalid selection",
        )
    names = paths([item["path"] for item in files])
    reports = [i for i, f in enumerate(files) if f["role"] == "report"]
    require(
        (not reports or reports == [len(files) - 1]) and 0 < len(files) - len(reports) <= MAX_FILES,
        "Select source files first and at most one final report",
    )
    common = {field: plan[field] for field in FIELDS}
    parents, entries = set(), []
    for name, item in zip(names, files, strict=True):
        role = item["role"]
        report = role == "report"
        require(not report or parents, "A report requires retained evidence")
        meta = validate(
            dict(
                **common,
                name=Path(name).name,
                tags=[role if role in ("report", "scratch") else "source"],
                parents=sorted(parents) if report else [],
                retention="scratch" if role == "scratch" else "keep",
                sha256=item["sha256"],
                size=item["size"],
                index_text=item["index_text"],
            )
        )
        key = record_id(meta)
        if role in ("keep", "offload"):
            parents.add(key)
        entries.append((item, meta, key))
    return entries


def _plan_pin(plan):
    return hashlib.sha256(encode(plan, MAX_DOCUMENT, pretty=True)).hexdigest()


def _summary(plan):
    files = plan["files"]
    unique = {row["sha256"]: row["size"] for row in files}
    return dict(
        vault_id=plan["vault_id"],
        project=plan["project"],
        run=plan["run"],
        revision=plan["revision"],
        selected_files=len(files),
        logical_bytes=sum(row["size"] for row in files),
        unique_bytes=sum(unique.values()),
        offload_files=sum(row["role"] == "offload" for row in files),
    )


def plan_run(
    client,
    source,
    destination,
    *,
    project,
    run,
    agent,
    revision="",
    note="",
    keep=(),
    offload=(),
    scratch=(),
    report=None,
    index_text=(),
):
    """Freeze an explicit selection, without uploading anything or reading unlisted files."""
    root = _root(client, source)
    dest = _external(client, root, destination)
    picked = []
    for role, values in (("keep", keep), ("offload", offload), ("scratch", scratch)):
        picked.extend((name, role) for name in paths(values))
    require(0 < len(picked) <= MAX_FILES, "Select between 1 and 32 source files")
    if report is not None:
        picked.append((report, "report"))
    names = paths([name for name, _ in picked])
    check_folders(names)
    indexed = set(paths(index_text))
    require(indexed.issubset(names), "Index text only for selected files")
    files = [
        dict(path=name, role=role, index_text=name in indexed, **fingerprint(root, name))
        for name, role in picked
    ]
    plan = dict(
        schema=PLAN,
        vault_id=client.identity,
        project=project,
        run=run,
        revision=revision,
        agent=agent,
        note=note,
        files=files,
    )
    entries = _entries(plan)
    stats = client.request("stats")
    require(stats["vault_id"] == client.identity, "Unexpected archive")
    summary = _summary(plan)
    available = max(0, stats["free_bytes"] - stats["reserve_bytes"] - 4 * MIB)
    pin = write_new(dest, plan, MAX_DOCUMENT, pretty=True)
    return dict(
        **summary,
        plan_sha256=pin,
        preview_only=True,
        available_payload_bytes=available,
        fits_before_deduplication=summary["unique_bytes"] <= available,
        items=[dict(row, id=key) for row, _, key in entries],
    )


def _match(root, items):
    for row, _, _ in items:
        require(
            fingerprint(root, row["path"]) == {"size": row["size"], "sha256": row["sha256"]},
            "Source changed since review",
        )


def _inspect(client, key):
    row = client.request("show", id=key)["record"]
    check_receipt(row, key)
    return row


def _verified_run(client, entries):
    """Match both directions of the planned links, allowing unrelated later descendants."""
    records = {}
    expected = {key: set() for _, _, key in entries}
    for _, meta, key in entries:
        for parent in meta["parents"]:
            expected[parent].add(key)
    with client.lookup() as reader:
        for key, children in expected.items():
            result = reader.request("show", id=key)
            check_receipt(result["record"], key)
            require(
                children == set(result["children"]).intersection(expected),
                "Catalog links differ from the run plan. Audit the archive before retrying.",
            )
            records[key] = result["record"]
    return records


def archive_run(client, source, plan_path, destination, fingerprint):
    """Retry partial uploads by submitting the same plan. Publish one complete receipt last."""
    root = _root(client, source)
    dest = _external(client, root, destination)
    plan = read_sealed(plan_path, fingerprint, MAX_DOCUMENT)
    entries = _entries(plan)
    require(plan["vault_id"] == client.identity, "Plan belongs to a different archive")
    require(fingerprint == _plan_pin(plan), "Run plan has been reformatted")
    _match(root, entries)
    added = objects = payload = 0
    for item, meta, key in entries:
        options = {k: v for k, v in meta.items() if k not in ("name", "size", "sha256")}
        result = client.put(
            source_file(root, item["path"]), expected_sha256=item["sha256"], **options
        )
        require(result["vault_id"] == client.identity, "Unexpected archive")
        check_receipt(result["record"], key)
        added += not result["replayed"]
        if not result["deduplicated"]:
            objects += 1
            payload += item["size"]
    _verified_run(client, entries)
    doc = dict(
        schema=RECEIPT,
        plan_sha256=fingerprint,
        plan=plan,
        record_ids=[key for _, _, key in entries],
    )
    pin = write_new(dest, doc, MAX_DOCUMENT, pretty=True)
    return dict(
        **_summary(plan),
        receipt_sha256=pin,
        plan_sha256=fingerprint,
        new_records=added,
        new_objects=objects,
        new_payload_bytes=payload,
        replayed=len(entries) - added,
        record_ids=doc["record_ids"],
    )


def validate_receipt(doc):
    """Recompute the producer's plan digest, ordered IDs and links from a parsed receipt."""
    require(
        isinstance(doc, dict)
        and set(doc) == {"schema", "plan_sha256", "plan", "record_ids"}
        and doc["schema"] == RECEIPT
        and isinstance(doc["plan"], dict),
        "Invalid run receipt",
    )
    entries = _entries(doc["plan"])
    require(
        doc["plan_sha256"] == _plan_pin(doc["plan"])
        and doc["record_ids"] == [key for _, _, key in entries],
        "Inconsistent run receipt",
    )
    return doc["plan"], entries


def _receipt(path, fingerprint):
    return validate_receipt(read_sealed(path, fingerprint, MAX_DOCUMENT))


def restore_run(client, receipt, destination, fingerprint, *, only=None, recovered_from=None):
    """Restore a whole run or exact relative names under a new directory."""
    plan, entries = _receipt(receipt, fingerprint)
    if recovered_from is None:
        require(plan["vault_id"] == client.identity, "Receipt belongs to a different archive")
    else:
        require(
            recovered_from == plan["vault_id"] != client.identity,
            "Expected the original archive ID and a different recovered vault",
        )
    if only is not None:
        targets = set(paths(only))
        entries = [entry for entry in entries if entry[0]["path"] in targets]
        require(entries and len(entries) == len(targets), "Choose exact paths from the receipt")
    check_folders(item["path"] for item, _, _ in entries)
    dest = new_output(destination)
    client.outside(dest)
    for _, _, key in entries:
        _inspect(client, key)
    tree = RecoveryTree(dest)
    total = 0
    for item, _, key in entries:
        # The new root passed the storage check before the first write. A producer
        # may itself have files called runkeep.id or manifest.json in this run.
        verified = client._restore_file(key, tree.target(item["path"]))
        require(
            verified == dict(id=key, verified=True, size=item["size"], sha256=item["sha256"]),
            "Restored file differs from run receipt",
        )
        total += item["size"]
    return dict(
        vault_id=client.identity,
        verified_files=len(entries),
        verified_bytes=total,
        receipt_sha256=fingerprint,
        record_ids=[key for _, _, key in entries],
    )


def review_offload(
    client, source, receipt, fingerprint, *, backup_path, backup_sha256, recovered, hold=()
):
    """Require a current source, a complete backup and a second, audited vault. Never delete."""
    from .backup import verified_inventory
    from .client import Client

    root = _root(client, source)
    plan, entries = _receipt(receipt, fingerprint)
    require(plan["vault_id"] == client.identity, "Receipt belongs to a different archive")
    holds = set(paths(hold))
    require(holds.issubset({item["path"] for item, _, _ in entries}), "Unknown source hold")
    copy, vault = directory(backup_path), directory(recovered)
    for path in (copy, vault):
        outside_archives(path.parent)
        require(
            not path.is_relative_to(root) and not root.is_relative_to(path),
            "Keep recovery material outside the selected directory",
        )
    replica = Client(vault)
    require(replica.identity != client.identity, "Recovery requires a different vault identity")
    manifest = verified_inventory(copy, backup_sha256, replica)
    require(manifest["vault_id"] == client.identity, "Backup belongs to a different archive")
    embedded = fingerprint in manifest.get("receipts", {})
    saved = {r["id"]: r for r in manifest["records"]}
    current = _verified_run(client, entries)
    for key, row in current.items():
        require(
            row == saved.get(key), "Record or hold differs across the archive, backup and recovery"
        )
        require(client.verify(key) == replica.verify(key), "Restore verification differs")
    _match(root, entries)
    protected = {
        item["sha256"]
        for item, _, key in entries
        if item["role"] != "offload" or item["path"] in holds or current[key]["pinned"]
    }
    candidates = [
        item
        for item, _, _ in entries
        if item["role"] == "offload" and item["sha256"] not in protected
    ]
    return dict(
        preview_only=True,
        deletion_authorized=False,
        bytes_removed=0,
        receipt_sha256=fingerprint,
        backup_sha256=backup_sha256,
        receipt_in_backup=embedded,
        verified_files=len(entries),
        candidates=[r["path"] for r in candidates],
        held=[
            r["path"] for r, _, _ in entries if r["role"] == "offload" and r["sha256"] in protected
        ],
        candidate_logical_bytes=sum(r["size"] for r in candidates),
        candidate_unique_bytes=sum({r["sha256"]: r["size"] for r in candidates}.values()),
        operator_checks=[
            "independent-media",
            *([] if embedded else ["separate-receipt"]),
            "source-ownership",
            "external-holds",
            "explicit-approval",
        ],
    )
