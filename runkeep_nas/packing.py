"""Plan immutable groups for new runs. No file access or archive mutation."""

import hashlib
from dataclasses import dataclass

from .receipts import require
from .records import MIB, SHA, string
from .retrieval import MAX_ARTIFACTS, MAX_SELECTION, Artifact
from .runs import MAX_FILES
from .selection import check_folders, paths


@dataclass(frozen=True, slots=True)
class Source:
    """Trusted identity of one logical file, before choosing a stored path."""

    path: str
    role: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class Part:
    """One planned group. The host owns encoding, storage and the independent map."""

    files: tuple[Source, ...]
    payload_bytes: int
    expanded_bytes: int

    def artifacts(self, stored_path):
        return tuple(Artifact(s.path, s.role, s.size, s.sha256, stored_path) for s in self.files)

    def collect(self, read):
        """Read every logical input, including aliases, before returning unique buffers."""
        blocks = {}
        for source in self.files:
            data = read(source)
            require(
                type(data) is bytes
                and len(data) == source.size
                and hashlib.sha256(data).hexdigest() == source.sha256,
                "Changed input for planned part",
            )
            require(blocks.setdefault(source.sha256, data) == data, "Conflicting aliases")
        require(sum(map(len, blocks.values())) == self.payload_bytes, "Part size changed")
        return blocks


def _components(requests, by_path, sizes):
    # Union by size with path compression. Demand order cannot affect bin order.
    parent = {h: h for h in sizes}
    weights = dict.fromkeys(sizes, 1)

    def find(h):
        while parent[h] != h:
            parent[h] = parent[parent[h]]
            h = parent[h]
        return h

    require(
        isinstance(requests, (list, tuple)) and 0 < len(requests) <= MAX_ARTIFACTS,
        "Invalid requests",
    )
    used = set()
    count = 0
    for request in requests:
        require(
            isinstance(request, (list, tuple)) and 0 < len(request) <= MAX_SELECTION,
            "Invalid request",
        )
        count += len(request)
        require(count <= 1_000_000, "Too many path references")
        seen = set()
        root = None
        for name in request:
            require(
                type(name) is str and name in by_path and name not in seen,
                "Unknown or repeated path",
            )
            seen.add(name)
            h = find(by_path[name].sha256)
            if root is None:
                root = h
            elif root != h:
                if weights[root] < weights[h]:
                    root, h = h, root
                parent[h] = root
                weights[root] += weights[h]
        used.update(seen)
    require(used == by_path.keys(), "Every path must be covered")
    groups = {}
    for h in sorted(sizes):
        groups.setdefault(find(h), []).append(h)
    return groups.values()


def plan_parts(files, requests, *, part_bytes, expanded_bytes=128 * MIB, max_parts=MAX_FILES):
    """First-fit decreasing by unique payload size. Never split a connected request."""
    require(type(max_parts) is int and 1 <= max_parts <= MAX_FILES, "Invalid part count")
    require(
        all(type(x) is int and 0 < x <= 512 * MIB for x in (part_bytes, expanded_bytes)),
        "Invalid byte budget",
    )
    require(
        isinstance(files, (list, tuple)) and 0 < len(files) <= MAX_ARTIFACTS, "Invalid file list"
    )
    aliases = {}
    sizes = {}
    names = []
    for s in files:
        require(
            type(s) is Source
            and type(s.path) is str
            and type(s.role) is str
            and type(s.size) is int
            and 0 < s.size <= part_bytes
            and type(s.sha256) is str
            and SHA.fullmatch(s.sha256),
            "Invalid source",
        )
        string(s.role)
        names.append(s.path)
        require(sizes.setdefault(s.sha256, s.size) == s.size, "Conflicting content size")
        aliases.setdefault(s.sha256, []).append(s)
    check_folders(paths(names))
    components = _components(requests, {s.path: s for s in files}, sizes)
    bins = []
    totals = []

    def size(group):
        return sum(sizes[h] for h in group)

    for group in sorted(components, key=lambda hashes: (-size(hashes), hashes)):
        unique = size(group)
        expanded = sum(sizes[h] * len(aliases[h]) for h in group)
        require(
            unique <= part_bytes and expanded <= expanded_bytes,
            "Connected selection exceeds part budget",
        )
        for i, (raw, logical) in enumerate(totals):
            if raw + unique <= part_bytes and logical + expanded <= expanded_bytes:
                bins[i].extend(group)
                totals[i] = raw + unique, logical + expanded
                break
        else:
            require(len(bins) < max_parts, "Layout exceeds part count")
            bins.append(group.copy())
            totals.append((unique, expanded))
    result = []
    for group, (raw, logical) in zip(bins, totals, strict=True):
        members = tuple(s for h in sorted(group) for s in sorted(aliases[h], key=lambda s: s.path))
        result.append(Part(members, raw, logical))
    return tuple(result)
