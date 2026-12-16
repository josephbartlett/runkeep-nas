"""Opt in to a reviewed, clone-local copy of the repository guard."""

import os
import shlex
import subprocess
import sys
from pathlib import Path

HOOKS = {
    "pre-commit": "staged",
    "commit-msg": 'message "$1"',
    "pre-push": "pre-push",
    "reference-transaction": "refs",
}
GUARD = "runkeep-guard.py"


def install():
    configured = subprocess.run(
        ["git", "config", "--get", "core.hooksPath"], check=False, capture_output=True
    )
    if configured.returncode != 1:
        sys.exit("Check your Git hook configuration. No hook path will be overridden.")
    root = subprocess.check_output(["git", "rev-parse", "--git-common-dir"]).rstrip(b"\n")
    hooks = Path(os.fsdecode(root)).resolve(strict=True) / "hooks"
    if hooks.resolve() != hooks:
        sys.exit("Refusing a linked hooks directory.")
    python = shlex.quote(Path(sys.executable).as_posix())
    files = {GUARD: Path(__file__).with_name("repo_guard.py").read_bytes()}
    for name, command in HOOKS.items():
        body = "#!/bin/sh\n"
        if name == "reference-transaction":
            body += 'test "$1" = prepared || exit 0\n'
        body += f'exec {python} -I -B "$(dirname "$0")/{GUARD}" {command}\n'
        files[name] = body.encode()

    # Reject conflicts before writing anything. Never replace another hook manager.
    hooks.mkdir(exist_ok=True)
    for name, data in files.items():
        target = hooks / name
        if target.is_symlink() or (target.exists() and target.read_bytes() != data):
            sys.exit(f"Existing {name} differs. Review it before installing. Nothing replaced.")
    for name, data in files.items():
        target = hooks / name
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(data)
        if name != GUARD:
            target.chmod(0o755)
    print("Runkeep hooks installed for this clone. Other clones are unchanged.")


if __name__ == "__main__":
    install()
