"""Verify tracked source bytes in a freshly built distribution without extracting it."""

import hashlib
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path, PurePosixPath


def check_archive(archive, prefix, expected):
    seen = set()
    found = set()
    with tarfile.open(archive, "r:gz") as source:
        for item in source:
            name = item.name
            path = PurePosixPath(name)
            if (
                not path.parts
                or path.parts[0] != prefix
                or name != path.as_posix()
                or ".." in path.parts
                or "\\" in name
                or ":" in name
                or name.casefold() in seen
                or not (item.isfile() or item.isdir())
            ):
                raise ValueError("Unsafe or duplicate source archive member")
            seen.add(name.casefold())
            if item.isdir():
                continue
            key = path.relative_to(prefix).as_posix()
            if key not in expected:
                if key in {"PKG-INFO", "setup.cfg"} or key.startswith("runkeep_nas.egg-info/"):
                    continue
                raise ValueError("Unexpected file in source archive")
            with source.extractfile(item) as stream:
                if hashlib.file_digest(stream, "sha256").digest() != expected[key]:
                    raise ValueError(f"Changed source file: {key}")
            found.add(key)
    missing = sorted(expected.keys() - found)
    if missing:
        raise ValueError("Missing source files: " + ", ".join(missing))


def main():
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    version = version.replace("-rc.", "rc").replace("-dev.", ".dev")
    prefix = "runkeep_nas-" + version
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\0")
    expected = {p: hashlib.sha256((root / p).read_bytes()).digest() for p in paths if p}
    if "pyproject.toml" not in expected:
        raise ValueError("Run this check from a tracked source checkout")
    archive = Path(sys.argv[1]) if len(sys.argv) == 2 else root / "dist" / (prefix + ".tar.gz")
    check_archive(archive, prefix, expected)
    print(f"Verified {len(expected)} tracked source files in {archive.name}")


if __name__ == "__main__":
    main()
