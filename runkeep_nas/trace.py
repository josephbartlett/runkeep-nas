"""Bounded provenance lookup over the existing read-only show operation."""

from collections import deque

from .client import check_receipt
from .receipts import require
from .records import ID


def trace(client, key, *, limit=32):
    """Follow only declared parents. Verify metadata IDs and both sides of each link."""
    require(isinstance(key, str) and ID.fullmatch(key), "Use a full evidence ID")
    require(type(limit) is int and 1 <= limit <= 64, "Trace limit must be between 1 and 64")
    todo = deque([key])
    seen = {key}
    records, reverse, issues = [], {}, []
    with client.lookup() as reader:
        for _ in range(limit):
            if not todo:
                break
            current = todo.popleft()
            try:
                result = reader.request("show", id=current)
            except ValueError as exc:
                if str(exc) != f"Unknown evidence ID {current}":
                    raise
                issues.append({"id": current, "reason": "missing_record"})
                continue
            row = result["record"]
            check_receipt(row, current)
            records.append(row)
            reverse[current] = set(result["children"])
            for parent in row["parents"]:
                if parent not in seen:
                    seen.add(parent)
                    todo.append(parent)
    issues.extend({"id": k, "reason": "limit"} for k in todo)
    for row in records:
        for parent in row["parents"]:
            if parent in reverse and row["id"] not in reverse[parent]:
                issues.append({"id": parent, "child": row["id"], "reason": "missing_link"})
    return dict(
        status="incomplete" if issues else "complete",
        root=key,
        records=records,
        sources=[r["id"] for r in records if not r["parents"]],
        issues=issues,
        payloads_verified=False,
    )
