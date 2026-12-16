"""New recovery outputs only. Never repair permissions on existing user paths."""

import os
import secrets
from contextlib import contextmanager
from pathlib import Path

from .receipts import directory, require, sync_dir, unlinked, unused


def make_directory(path):
    """Create an exclusive directory with a private, inheritable access policy."""
    path = unused(path)
    if os.name == "nt":
        from . import _windows

        _windows.directory(path)
    else:
        path.mkdir(mode=0o700)
    info = unlinked(path, folder=True)
    sync_dir(path.parent)
    return info


def check_directory(path, original):
    current = unlinked(path, folder=True)
    require(os.path.samestat(original, current), "Recovery directory was replaced")
    if os.name == "nt":
        from . import _windows

        _windows.check_directory(path)
    elif current.st_uid != os.geteuid() or current.st_mode & 0o077:
        raise PermissionError("Recovery directory is not private")


class RecoveryTree:
    """Remember the directories we created, including shared path prefixes."""

    def __init__(self, root):
        self.root = root
        self.created = {root: make_directory(root)}

    def target(self, relative):
        name = Path(relative)
        require(name.name and not name.anchor and ".." not in name.parts, "Unexpected restore path")
        parent = self.root
        check_directory(parent, self.created[parent])
        for part in name.parts[:-1]:
            parent /= part
            if parent not in self.created:
                self.created[parent] = make_directory(parent)
            check_directory(parent, self.created[parent])
        require(directory(parent).is_relative_to(self.root), "Unexpected restore path")
        return unused(parent / name.name)

    def check(self, published):
        """Recheck the full set before handoff and before cleanup."""
        directory(self.root.parent)
        for folder, identity in self.created.items():
            check_directory(folder, identity)
        for path, expected in published.items():
            require(path.parent in self.created, "Unexpected output path")
            actual = unlinked(path)
            require(
                os.path.samestat(actual, expected)
                and actual.st_size == expected.st_size
                and actual.st_mtime_ns == expected.st_mtime_ns,
                "Recovery output changed",
            )

    def discard(self, published):
        """Remove only our unchanged outputs. Never walk an untrusted tree."""
        try:
            self.check(published)
            for path in published:
                path.unlink()
            for folder in reversed(self.created):
                folder.rmdir()
        except (OSError, ValueError) as error:
            raise RuntimeError(f"Recovery cleanup incomplete. Inspect {self.root}") from error


def _open_new(path):
    if os.name == "nt":
        from . import _windows

        return _windows.open_new(path)
    return open(
        path,
        "x+b",
        opener=lambda name, flags: os.open(name, flags, 0o600),
    )


@contextmanager
def verified_output(destination, *, published=None):
    """Publish only on success. The caller must verify the content on this handle."""
    stage = destination.with_name(".restore-" + secrets.token_hex(16))
    original = None
    try:
        with _open_new(stage) as stream:
            original = os.fstat(stream.fileno())
            require(os.path.samestat(original, unlinked(stage)), "Restore file changed")
            if os.name == "nt":
                from . import _windows

                _windows.check_file(stage)
            yield stream
            if os.name == "nt":
                _windows.check_file(stage)
        ready = unlinked(stage)
        require(os.path.samestat(original, ready), "Restore file changed")
        os.link(stage, destination)
        if published is not None:
            published[destination] = ready
        sync_dir(destination.parent)
    finally:
        # Never unlink a replacement entry, even when the transfer fails.
        if original is not None:
            try:
                current = stage.lstat()
            except FileNotFoundError:
                current = None
            if current is not None and os.path.samestat(original, current):
                stage.unlink()
