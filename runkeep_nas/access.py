"""Opt-in, exact-path reads for consumers of a sealed run receipt."""

import os
import secrets
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from shutil import disk_usage

from .receipts import directory, new_output, outside_archives, require, unlinked
from .records import ID, MIB, string
from .runs import MAX_FILES, _receipt
from .selection import check_folders, fingerprint, paths, relative_name
from .staging import RecoveryTree

DEFAULT_LIMIT = 64 * MIB
DEFAULT_RESERVE = 1024 * MIB


@dataclass(frozen=True)
class Member:
    """A path identifies a selection even if two files share a record."""

    path: str
    record_id: str
    sha256: str
    size: int


@dataclass(frozen=True)
class Reference(Member):
    """A discovery result. Opening it checks the original pin again."""

    project: str
    run: str
    vault_id: str
    receipt: Path
    receipt_sha256: str

    def open(self, **options):
        return open_evidence(
            self.receipt,
            self.receipt_sha256,
            self.path,
            record_id=self.record_id,
            **options,
        )

    def as_dict(self):
        return {**asdict(self), "receipt": str(self.receipt)}


class EvidenceIndex:
    """An in-memory lookup over operator-supplied (receipt path, trusted SHA-256) pairs."""

    def __init__(self, receipts):
        require(
            isinstance(receipts, (list, tuple)) and 1 <= len(receipts) <= 64,
            "Supply between 1 and 64 pinned receipts",
        )
        rows, seen = [], set()
        for pair in receipts:
            require(
                isinstance(pair, (list, tuple)) and len(pair) == 2, "Expected a receipt and SHA-256"
            )
            receipt, pin = pair
            receipt = Path(receipt).absolute()
            plan, entries = _receipt(receipt, pin)
            require(pin not in seen, "Repeated receipt")
            seen.add(pin)
            for item, _, key in entries:
                rows.append(
                    Reference(
                        item["path"],
                        key,
                        item["sha256"],
                        item["size"],
                        plan["project"],
                        plan["run"],
                        plan["vault_id"],
                        receipt,
                        pin,
                    )
                )
        self._rows = tuple(rows)

    def find(self, *, project=None, run=None, path=None):
        """Match exact fields, in input receipt and selection order. Never probe media."""
        require(any(x is not None for x in (project, run, path)), "Supply a project, run or path")
        if path is not None:
            relative_name(path)
        for value in (project, run):
            if value is not None:
                string(value)
        return [
            ref
            for ref in self._rows
            if (project is None or project == ref.project)
            and (run is None or run == ref.run)
            and (path is None or path == ref.path)
        ]

    def one(self, *, project, run, path):
        """Resolve a single binding. Do not guess between different receipts."""
        require(None not in (project, run, path), "Supply project, run and path")
        found = self.find(project=project, run=run, path=path)
        require(found, "No matching evidence")
        require(len(found) == 1, "Selection is ambiguous. Choose one trusted receipt")
        return found[0]


@dataclass(frozen=True)
class Evidence:
    """Verified paths for one consumer. Open these files read-only."""

    access: str
    root: Path
    temporary: bool
    project: str
    run: str
    vault_id: str
    original_vault_id: str
    receipt_sha256: str
    files: tuple[Member, ...]

    @property
    def path(self):
        """The requested primary file."""
        return self.root / self.files[0].path

    def file(self, name):
        """Return only a member of this verified selection."""
        require(any(item.path == name for item in self.files), "Path outside verified selection")
        return self.root / name

    def as_dict(self):
        return {
            **asdict(self),
            "root": str(self.root),
            "files": [asdict(item) for item in self.files],
            "verified_bytes": sum(item.size for item in self.files),
        }


def _select(entries, path, companions, record_id):
    require(
        isinstance(companions, (list, tuple)) and len(companions) <= MAX_FILES,
        "Supply a bounded list of companion paths",
    )
    names = paths([path, *companions])
    check_folders(names)
    index = {
        item["path"]: Member(item["path"], key, item["sha256"], item["size"])
        for item, _, key in entries
    }
    require(all(name in index for name in names), "Choose exact paths from the receipt")
    require(record_id is None or record_id == index[path].record_id, "Record ID mismatch")
    return tuple(index[name] for name in names)


def _local(root, files):
    """Only a missing component is a miss. Check every remaining member for drift."""
    present = {}
    for item in files:
        p = root / item.path
        try:
            parent = root
            for part in Path(item.path).parts[:-1]:
                parent /= part
                unlinked(parent, folder=True)
            info = unlinked(p)
        except FileNotFoundError:
            continue
        actual = fingerprint(root, item.path, expected_size=item.size)
        require(actual["sha256"] == item.sha256, "Local digest differs from receipt")
        present[p] = info
    for p, first in present.items():
        last = unlinked(p)
        require(
            os.path.samestat(first, last)
            and first.st_size == last.st_size
            and first.st_mtime_ns == last.st_mtime_ns,
            "Source changed during selection",
        )
    return len(present) == len(files)


def _space(folder, remaining, reserve):
    # Keep headroom for allocation rounding, directories and metadata.
    require(
        disk_usage(folder).free >= reserve + remaining + 4 * MIB,
        "Insufficient recovery space above reserve",
    )


@contextmanager
def open_evidence(
    receipt,
    receipt_sha256,
    path,
    *,
    companions=(),
    record_id=None,
    expected_vault=None,
    recovered_from=None,
    source=None,
    connect=None,
    scratch=None,
    destination=None,
    max_bytes=DEFAULT_LIMIT,
    reserve_bytes=DEFAULT_RESERVE,
):
    """Verify a local set or lazily recover the whole selection from one vault.

    Omit source to require archive bytes. connect is a zero-argument Client factory.
    For recovery choose an existing private scratch parent (automatic cleanup) or
    an unused destination (caller retains it). Close every reader before exiting.
    """
    for limit in (max_bytes, reserve_bytes):
        require(type(limit) is int and limit >= 0, "Expected a nonnegative byte count")
    require(scratch is None or destination is None, "Choose scratch or destination")
    plan, entries = _receipt(receipt, receipt_sha256)
    original = plan["vault_id"]
    if recovered_from is None:
        require(expected_vault is None or expected_vault == original, "Vault ID mismatch")
        vault_id = original
    else:
        require(
            source is None
            and recovered_from == original
            and isinstance(expected_vault, str)
            and ID.fullmatch(expected_vault)
            and expected_vault != original,
            "For a rebuilt vault require archive-only mode, the original ID and the new vault ID",
        )
        vault_id = expected_vault
    files = _select(entries, path, companions, record_id)
    remaining = sum(item.size for item in files)
    require(remaining <= max_bytes, "Selection exceeds the read limit")
    binding = (plan["project"], plan["run"], vault_id, original, receipt_sha256, files)
    if source is not None:
        source = directory(source)
        outside_archives(source)
        if _local(source, files):
            yield Evidence("local", source, False, *binding)
            return

    require(callable(connect), "Archive access requires a client factory")
    temporary = destination is None
    if temporary:
        require(scratch is not None, "Recovery requires a scratch directory or destination")
        destination = Path(scratch) / ("runkeep-" + secrets.token_hex(16))
    root = new_output(destination)
    require(source is None or not root.is_relative_to(source), "Recover outside the source tree")
    _space(root.parent, remaining, reserve_bytes)
    client = connect()
    require(client.identity == vault_id, "Unexpected archive identity")
    client.outside(root)
    tree = RecoveryTree(root)
    published = {}
    complete = False
    try:
        for item in files:
            _space(root, remaining, reserve_bytes)
            verified = client._restore_file(
                item.record_id, tree.target(item.path), published=published, max_bytes=item.size
            )
            require(
                verified
                == dict(id=item.record_id, verified=True, size=item.size, sha256=item.sha256),
                "Restored file differs from run receipt",
            )
            remaining -= item.size
        require(set(published) == {root / item.path for item in files}, "Incomplete recovery")
        tree.check(published)
        # Another producer may consume space during the final transfer.
        require(disk_usage(root).free >= reserve_bytes, "Recovery volume fell below reserve")
        complete = True
        yield Evidence("recovered", root, temporary, *binding)
    finally:
        if temporary or not complete:
            tree.discard(published)
