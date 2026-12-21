"""Opt-in, verified in-memory reads from one pinned run. See docs/retrieval.md."""

import hashlib
import io
from collections import OrderedDict
from dataclasses import dataclass

from .access import DEFAULT_LIMIT, Member
from .receipts import require
from .records import MIB, SHA, string
from .runs import _receipt
from .selection import check_folders, paths

MAX_ARTIFACTS = 50_000
MAX_SELECTION = 1024


@dataclass(frozen=True, slots=True)
class Artifact:
    """A logical file in an independently approved mapping to a receipt path."""

    path: str
    role: str
    size: int
    sha256: str
    stored_path: str


def _catalog(entries, artifacts):
    objects = {f["path"]: Member(f["path"], key, f["sha256"], f["size"]) for f, _, key in entries}
    if artifacts is None:
        artifacts = [
            Artifact(f["path"], f["role"], f["size"], f["sha256"], f["path"]) for f, _, _ in entries
        ]
    require(
        isinstance(artifacts, (list, tuple)) and 0 < len(artifacts) <= MAX_ARTIFACTS,
        "Expected a bounded list of artifacts",
    )
    groups = {}
    for a in artifacts:
        require(
            type(a) is Artifact
            and type(a.path) is str
            and type(a.role) is str
            and type(a.stored_path) is str
            and a.stored_path in objects
            and type(a.size) is int
            and 0 <= a.size < 2**63
            and type(a.sha256) is str
            and SHA.fullmatch(a.sha256),
            "Invalid artifact binding",
        )
        string(a.role)
        groups.setdefault(a.stored_path, {})[a.path] = a
    names = paths([a.path for a in artifacts])
    check_folders(names)
    return objects, groups, {a.path: a for a in artifacts}


def _verify(item, data):
    require(
        type(data) is bytes
        and len(data) == item.size
        and hashlib.sha256(data).hexdigest() == item.sha256,
        "Evidence length or SHA-256 mismatch",
    )


class VerifiedReader:
    """One synchronous operation. Close on any read error. Never inspect local originals.

    Use connect for an ordinary client or fetch for a private storage provider.
    For packed objects supply trusted artifacts and a bounded unpack callback together.
    """

    def __init__(
        self,
        receipt,
        receipt_sha256,
        *,
        project,
        run,
        vault_id,
        connect=None,
        fetch=None,
        artifacts=None,
        unpack=None,
        max_bytes=DEFAULT_LIMIT,
        cache_bytes=DEFAULT_LIMIT,
    ):
        require(
            type(max_bytes) is int
            and 0 <= max_bytes <= 512 * MIB
            and type(cache_bytes) is int
            and 0 <= cache_bytes <= 512 * MIB,
            "Invalid byte budget",
        )
        require(
            (callable(connect) and fetch is None) or (callable(fetch) and connect is None),
            "Choose one client factory or provider",
        )
        require(
            (artifacts is None and unpack is None) or (artifacts is not None and callable(unpack)),
            "Supply a mapping and decoder together",
        )
        plan, entries = _receipt(receipt, receipt_sha256)
        require(
            (project, run, vault_id) == (plan["project"], plan["run"], plan["vault_id"]),
            "Unexpected project, run or vault",
        )
        self._objects, self._groups, self._files = _catalog(entries, artifacts)
        # Count every logical alias, including on a cache hit. Catalogs are
        # immutable for this operation, so this work is independent of reads.
        self._expanded = {
            key: sum(a.size for a in group.values()) for key, group in self._groups.items()
        }
        self._connect, self._fetch, self._unpack = connect, fetch, unpack
        self._vault_id = vault_id
        self._client = None
        self._limit, self._budget = max_bytes, cache_bytes
        self._cache = OrderedDict()
        self._used = 0
        self._closed = self._busy = False
        self.loads = self.hits = self.peak_bytes = 0

    @property
    def cached_bytes(self):
        return self._used

    def _raw(self, obj):
        if self._fetch is not None:
            raw = self._fetch(obj)
        else:
            if self._client is None:
                self._client = self._connect()
            require(self._client.identity == self._vault_id, "Unexpected archive identity")
            with io.BytesIO() as output:
                info = self._client._copy_verified(obj.record_id, output, max_bytes=obj.size)
                require(info["id"] == obj.record_id, "Unexpected record")
                raw = output.getvalue()
        _verify(obj, raw)
        return raw

    def _load(self, path):
        if path in self._cache:
            self._cache.move_to_end(path)
            self.hits += 1
            return self._cache[path][0]
        group = self._groups[path]
        obj = self._objects[path]
        raw = self._raw(obj)
        if self._unpack is None:
            values = {path: raw}
            size = len(raw)
        else:
            values = {}
            buffers = {}
            size = 0
            # Run the decoder through its final checks, even after the last expected file.
            for key, data in self._unpack(obj, raw):
                require(
                    type(key) is str and key in group and key not in values,
                    "Unexpected or duplicate artifact",
                )
                # values keeps every exact bytes object alive until decoding
                # ends. Equal but separately allocated buffers never share proof.
                item = group[key]
                previous = buffers.get(id(data))
                if previous is None:
                    _verify(item, data)
                    buffers[id(data)] = item
                    size += len(data)
                else:
                    require(
                        item.size == previous.size and item.sha256 == previous.sha256,
                        "Evidence length or SHA-256 mismatch",
                    )
                values[key] = data
            require(values.keys() == group.keys(), "Incomplete object")
        require(not self._closed, "Reader closed during retrieval")
        if self._budget and size <= self._budget:
            while self._cache and self._used + size > self._budget:
                _, (_, released) = self._cache.popitem(last=False)
                self._used -= released
            self._cache[path] = (values, size)
            self._used += size
            self.peak_bytes = max(self.peak_bytes, self._used)
        self.loads += 1
        return values

    def read(self, path, *, sha256=None, role=None, record_id=None):
        """Resolve an exact logical path. Optional expectations apply even on cache hits."""
        require(not self._closed, "Reader closed")
        try:
            require(not self._busy, "Recursive read")
            self._busy = True
            # Every catalog path already passed portable name and alias checks.
            # Only an exact plain string may select one of those entries.
            require(type(path) is str and path in self._files, "Unknown artifact path")
            a = self._files[path]
            obj = self._objects[a.stored_path]
            require(
                (sha256 is None or sha256 == a.sha256)
                and (role is None or role == a.role)
                and (record_id is None or record_id == obj.record_id),
                "Artifact binding mismatch",
            )
            require(
                max(a.size, obj.size, self._expanded[obj.path]) <= self._limit,
                "Selection exceeds the read limit",
            )
            return self._load(obj.path)[path]
        except BaseException:
            self.close()
            raise
        finally:
            self._busy = False

    def read_many(self, names):
        """Preflight a selection and return all immutable payloads in request order."""
        require(not self._closed, "Reader closed")
        try:
            require(not self._busy, "Recursive read")
            self._busy = True
            require(
                isinstance(names, (list, tuple)) and 1 <= len(names) <= MAX_SELECTION,
                "Expected a bounded list of paths",
            )
            chosen = {}
            total = 0
            ordered = tuple(names)
            seen = set()
            for name in ordered:
                require(type(name) is str and name in self._files, "Unknown artifact path")
                require(name not in seen, "Repeated or ambiguous path")
                seen.add(name)
                a = self._files[name]
                obj = self._objects[a.stored_path]
                total += a.size
                chosen.setdefault(obj.path, []).append(name)
            require(
                total <= self._limit
                and sum(self._objects[p].size for p in chosen) <= self._limit
                and sum(self._expanded[p] for p in chosen) <= self._limit,
                "Selection exceeds the read limit",
            )
            result = {}
            for path, keys in chosen.items():
                values = self._load(path)
                result.update((k, values[k]) for k in keys)
                del values
            return tuple(result[n] for n in ordered)
        except BaseException:
            self.close()
            raise
        finally:
            self._busy = False

    def close(self):
        self._closed = True
        self._cache.clear()
        self._used = 0
        self._client = self._connect = self._fetch = self._unpack = None

    def __enter__(self):
        require(not self._closed, "Reader closed")
        return self

    def __exit__(self, *exc):
        self.close()
