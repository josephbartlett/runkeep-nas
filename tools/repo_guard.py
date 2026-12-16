"""Check source, Git metadata and proposed review text without echoing private data."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import unicodedata
from pathlib import Path, PurePosixPath

# This repository carries small, reviewable text sources. Evidence lives elsewhere.
LIMIT = 1024 * 1024
SOURCE_TYPES = {
    ".md",
    ".py",
    ".toml",
    ".yml",
    ".yaml",
    ".sh",
    ".ps1",
    ".txt",
    ".sql",
    ".css",
    ".js",
}
SPECIAL = {".gitignore", ".gitattributes", "LICENSE", "MANIFEST.in", "runkeep_nas/explorer.html"}
PRIVATE_DIRS = {
    ".ssh",
    "artifacts",
    "backups",
    "captures",
    "objects",
    "private",
    "reports",
    "rootfs",
    "vault",
}
# Match the release marker on its own, including common separators and numeric versions.
# Never maintain a catalog of restricted product names or real credentials here.
RESTRICTED = re.compile(r"(?<![a-z0-9])a[l1]pha(?![a-z])")
CREDENTIAL = re.compile(
    r"(?m)-----begin [a-z0-9 ]*private key-----[ \t]*\r?$"
    r"|\b(?:gh[pousr]_[a-z0-9]{30,}|github_pat_[a-z0-9_]{40,}|akia[a-z0-9]{16})\b"
    r"|\bsk-(?:proj-|svcacct-)?[a-z0-9_-]{32,}\b"
)
GIT = ["git", "--no-replace-objects"]


class Rejected(Exception):
    """Only fixed reason strings and generated locators are safe to display."""


def git(*args, data=None):
    return subprocess.check_output([*GIT, *args], input=data, stderr=subprocess.PIPE)


def normalize(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def private_terms():
    setting = os.environ.get("RUNKEEP_PRIVATE_TERMS_FILE")
    if setting is None:
        return ()
    path = Path(setting).resolve(strict=True)
    if path.is_relative_to(Path.cwd().resolve()) or not path.is_file():
        raise Rejected("Use a private terms file outside the repository.")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    terms = tuple(normalize(line.strip()) for line in lines if line.strip())
    if not terms:
        raise Rejected("The configured private terms file is empty.")
    return terms


def contains_term(text, terms):
    if any(term in text for term in terms):
        return True
    # Joining common separators catches variations in paths and import names.
    # Keep short or punctuation-only terms literal to limit accidental matches.
    joined = None
    for term in terms:
        key = re.sub(r"[\s._/\\-]+", "", term)
        if sum(ch.isalnum() for ch in key) < 6:
            continue
        if joined is None:
            joined = re.sub(r"[\s._/\\-]+", "", text)
        if key in joined:
            return True
    return False


def check_text(data, location, terms):
    if len(data) > LIMIT or b"\0" in data:
        raise Rejected(f"{location} exceeds the text-only size or encoding policy.")
    try:
        text = normalize(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise Rejected(f"{location} is not UTF-8 text.") from None
    if RESTRICTED.search(text) or contains_term(text, terms):
        raise Rejected(f"{location} contains a restricted term.")
    if CREDENTIAL.search(text):
        raise Rejected(f"{location} contains a possible credential.")


def check_path(raw, terms):
    location = "path " + hashlib.sha256(raw).hexdigest()[:12]
    check_text(raw, location, terms)
    name = raw.decode("utf-8")
    path = PurePosixPath(normalize(name))
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or any(ord(c) < 32 for c in name)
        or PRIVATE_DIRS.intersection(path.parts)
        or any(part.startswith(".env") for part in path.parts)
        or path.name.startswith(("id_rsa", "id_ed25519", "recovery.", "inventory."))
        or (name not in SPECIAL and path.suffix not in SOURCE_TYPES)
    ):
        raise Rejected(f"{location} is outside the source file policy.")
    return location


def read_file(path):
    # Resolving a Windows short name can change its spelling without crossing a link.
    # Inspect each component before descending, including parent directory junctions.
    for component in (*reversed(path.parents), path):
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise Rejected("Expected a regular file without links.")
    if not stat.S_ISREG(info.st_mode):
        raise Rejected("Expected a regular file without links.")
    with path.open("rb") as stream:
        return stream.read(LIMIT + 1)


def worktree(terms):
    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    for raw in filter(None, names.split(b"\0")):
        path = Path(raw.decode("utf-8"))
        if not path.exists() and not path.is_symlink():  # Tracked deletion
            continue
        location = check_path(raw, terms)
        check_text(read_file(path), location, terms)


def check_entry(mode, raw, terms):
    location = check_path(raw, terms)
    if mode not in {b"100644", b"100755"}:
        raise Rejected(f"{location} is not a regular source file.")


def objects(oids):
    """Read actual Git bytes, bounded per object, with one Git process."""
    with subprocess.Popen(
        [*GIT, "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        for oid in oids:
            proc.stdin.write(oid + b"\n")
            proc.stdin.flush()
            actual, kind, size = proc.stdout.readline().split()
            if actual != oid or int(size) > LIMIT:
                raise Rejected("Missing, substituted or oversized Git object.")
            data = proc.stdout.read(int(size))
            if len(data) != int(size) or proc.stdout.read(1) != b"\n":
                raise Rejected("Incomplete Git object.")
            yield oid, kind, data
        proc.stdin.close()
        if proc.wait():
            raise Rejected("Git could not read all requested objects.")


def staged(terms):
    for role in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        check_text(git("var", role), "commit identity", terms)
    oids = set()
    for line in filter(None, git("ls-files", "--stage", "-z").split(b"\0")):
        header, raw = line.split(b"\t", 1)
        mode, oid, stage = header.split()
        if stage != b"0":
            raise Rejected("Resolve the unmerged index first.")
        check_entry(mode, raw, terms)
        oids.add(oid)
    for oid, kind, data in objects(oids):
        if kind != b"blob":
            raise Rejected("Expected a regular staged file.")
        check_text(data, "staged object " + oid[:12].decode(), terms)


def changed_paths(commits, terms):
    # Ask Git about every root and parent, including merge resolutions. Disabling
    # rename detection exposes every destination even if its bytes are unchanged.
    changes = git(
        "diff-tree",
        "--stdin",
        "--root",
        "-m",
        "-r",
        "--no-commit-id",
        "--no-renames",
        "--ignore-submodules=none",
        "--raw",
        "-z",
        data=b"".join(oid + b"\n" for oid in commits),
    )
    fields = iter(changes.removesuffix(b"\0").split(b"\0") if changes else ())
    for header, path in zip(fields, fields, strict=True):
        _, mode, _, _, _ = header.split()
        if mode != b"000000":  # Deletions were checked when the path was added.
            check_entry(mode, path, terms)


def history(terms, tips=()):
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        raise Rejected("Full history is required. Fetch the missing history first.")
    refs = git("for-each-ref", "--format=%(objecttype) %(objectname) %(refname)")
    check_text(refs, "Git refs", terms)
    trees = {ref.split()[1] for ref in refs.splitlines() if ref.startswith(b"tree ")}
    oids = git("rev-list", "--objects", "--no-object-names", "--all", *tips).splitlines()
    commits = []
    for oid, kind, data in objects(oids):
        if kind == b"tree":
            if oid.decode() in tips:
                trees.add(oid)
            continue
        check_text(data, f"{kind.decode()} {oid[:12].decode()}", terms)
        if kind == b"commit":
            commits.append(oid)
        elif kind == b"tag" and data.splitlines()[1] == b"type tree":
            trees.add(data.splitlines()[0].removeprefix(b"object "))
    changed_paths(commits, terms)
    # Refs can point straight to a tree without a containing commit.
    for tree in trees:
        for line in filter(None, git("ls-tree", "-rz", tree.decode()).split(b"\0")):
            header, path = line.split(b"\t", 1)
            check_entry(header.split()[0], path, terms)


def outgoing(terms):
    tips = []
    for line in sys.stdin.buffer:
        source, oid, destination, _ = line.split()
        if not oid.strip(b"0"):  # Ref deletion sends no objects.
            continue
        if not re.fullmatch(rb"[0-9a-f]{40}|[0-9a-f]{64}", oid):
            raise Rejected("Invalid outgoing object ID.")
        check_text(source + b"\n" + destination, "outgoing refs", terms)
        tips.append(oid.decode("ascii"))
    if tips:
        history(terms, tips)


def local_refs(terms):
    for line in sys.stdin.buffer:
        _, new, ref = line.split()
        if new.strip(b"0") and ref.startswith((b"refs/heads/", b"refs/tags/")):
            check_text(ref, "new local ref", terms)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("worktree", "staged", "history", "pre-push", "refs", "review"):
        commands.add_parser(name)
    commands.add_parser("message").add_argument("path", type=Path)
    args = parser.parse_args()
    if git("rev-parse", "--show-prefix").strip():
        raise Rejected("Run from the root of the checkout.")
    terms = private_terms()
    if args.command == "refs":
        return local_refs(terms)
    check_text(git("branch", "--show-current"), "branch name", terms)
    if args.command == "message":
        check_text(read_file(args.path), "message", terms)
    elif args.command == "review":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        pr = event["pull_request"]
        for field in (pr["title"], pr["body"] or "", pr["head"]["ref"]):
            check_text(field.encode(), "pull request metadata", terms)
    else:
        checks = {"worktree": worktree, "staged": staged, "history": history, "pre-push": outgoing}
        checks[args.command](terms)


if __name__ == "__main__":
    try:
        main()
    except Rejected as exc:
        sys.exit(f"Repository check stopped. {exc}")
    except (OSError, ValueError, KeyError, IndexError, RuntimeError, subprocess.SubprocessError):
        sys.exit("Repository check incomplete. Check Git, file access and local configuration.")
