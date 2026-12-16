"""Local and SSH clients share one request format. No user-controlled shell commands."""

import io
import json
import os
import re
import subprocess
import threading
from contextlib import contextmanager
from copy import copy
from pathlib import Path

from .receipts import new_output
from .records import ID, canonical, digest, record_id, transfer, validate
from .staging import verified_output
from .store import Store, plain_file

VERSION = 1
NOTE_LIMIT = 32 * 1024
PUBLIC = {"find", "show", "stats", "plan", "audit"}


def send(stream, obj):
    stream.write(canonical(obj).encode("ascii") + b"\n")
    stream.flush()


def receive(stream, cap=65536):
    line = stream.readline(cap + 1)
    if len(line) > cap or not line.endswith(b"\n"):
        raise ValueError("Missing, truncated or oversized message")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ValueError("Expected an object")
    if "error" in obj:
        raise ValueError(str(obj["error"]))
    return obj


def serve(store, reader, writer, read_only=False):
    """Execute exactly one framed request. The caller never supplies a server path."""
    streaming = False
    try:
        req = receive(reader)
        if req["version"] != VERSION or req["vault_id"] != store.identity:
            raise ValueError("Protocol or archive identity mismatch")
        op, params = req["op"], req["params"]
        if not isinstance(params, dict):
            raise ValueError("Expected request parameters")
        if op == "put" and not read_only:
            result = store.put(params, reader, lambda: send(writer, {"ready": True}))
        elif op == "restore":
            r = store.request("show", params)["record"]
            path = store.path(r["sha256"])
            if not plain_file(path) or path.stat().st_size != r["size"]:
                raise ValueError("Stored object is missing or has changed")
            with path.open("rb") as f:
                streaming = True
                send(writer, {"record": r})
                if transfer(f, writer, r["size"]) != r["sha256"]:
                    raise ValueError("Stored object failed verification")
                writer.flush()
            return 0
        elif op in PUBLIC:
            result = store.request(op, params)
        else:
            raise ValueError("Operation denied by gateway")
        send(writer, result)
        return 0
    except Exception as exc:
        if not streaming:
            send(writer, {"error": str(exc)[:500]})
        return 1


@contextmanager
def channel(command, *, timeout=None):
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    expired = threading.Event()

    def expire():
        if proc.poll() is None:
            expired.set()
            proc.kill()

    timer = threading.Timer(timeout, expire) if timeout is not None else None
    try:
        if timer:
            timer.start()
        yield proc.stdin, proc.stdout
        proc.stdin.close()
        if proc.stdout.read(1) or proc.wait(timeout=15):
            raise ValueError("Unexpected response or gateway failure")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        if expired.is_set():
            raise TimeoutError("Archive request timed out") from exc
        raise
    finally:
        if timer:
            timer.cancel()
            timer.join()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        if not proc.stdin.closed:
            proc.stdin.close()


def check_receipt(r, key):
    meta = {k: v for k, v in r.items() if k not in ("id", "created", "pinned")}
    if r["id"] != key or record_id(validate(meta)) != key:
        raise ValueError("Returned record does not match requested evidence")


def _check_size(record, key, limit):
    check_receipt(record, key)
    if limit is not None and record["size"] > limit:
        raise ValueError("Evidence exceeds the read limit")


def _copy_payload(record, source, out):
    if transfer(source, out, record["size"]) != record["sha256"]:
        raise ValueError("Restore digest mismatch")
    return record


def _copy_local(store, record, key, out, limit):
    _check_size(record, key, limit)
    path = store.path(record["sha256"])
    if not plain_file(path) or path.stat().st_size != record["size"]:
        raise ValueError("Stored object is missing or has changed")
    with path.open("rb") as source:
        return _copy_payload(record, source, out)


class _LocalLookup:
    """Keep an observation and all of its links in one catalog snapshot."""

    def __init__(self, store, connection):
        self.store = store
        self.connection = connection

    def request(self, op, **params):
        if op == "find":
            return self.store.find(self.connection, **params)
        if op == "show":
            return self.store.show(self.connection, params["id"])
        raise ValueError("Expected a metadata lookup")

    def read_note(self, key):
        record = self.store.get(self.connection, key)
        with io.BytesIO() as out:
            _copy_local(self.store, record, key, out, NOTE_LIMIT)
            return out.getvalue()


class Client:
    request_timeout = None

    def __init__(
        self, root=None, *, ssh=None, ssh_config=None, expect=None, mount=None, model=None
    ):
        if bool(root) == bool(ssh):
            raise ValueError("Choose exactly one local vault or SSH host")
        if ssh_config is not None and not ssh:
            raise ValueError("A client configuration requires an SSH target")
        self.store = None
        if ssh:
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}", ssh) or not ID.fullmatch(
                expect or ""
            ):
                raise ValueError("Supply a safe SSH config alias and the expected vault ID")
            options = []
            # On Windows an unqualified executable can resolve in the current directory.
            program = (
                str(Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe")
                if os.name == "nt"
                else "ssh"
            )
            if ssh_config is not None:
                config = Path(ssh_config)
                if not plain_file(config):
                    raise ValueError("Supply a regular, trusted SSH configuration file")
                options = ["-F", str(config.resolve(strict=True))]
            self.command = [
                program,
                *options,
                "-T",
                "-oBatchMode=yes",
                "-oClearAllForwardings=yes",
                "-oForwardAgent=no",
                "-oForwardX11=no",
                "-oPermitLocalCommand=no",
                "-oControlPath=none",
                "-oStrictHostKeyChecking=yes",
                "-oConnectTimeout=10",
                "-oServerAliveInterval=15",
                "-oServerAliveCountMax=3",
                ssh,
                "runkeep-gateway",
            ]
            self.identity = expect
        else:
            self.store = Store(root, expect, mount, model)
            self.identity = self.store.identity

    @contextmanager
    def remote(self, op, params):
        with channel(self.command, timeout=self.request_timeout) as (writer, reader):
            send(
                writer, {"version": VERSION, "vault_id": self.identity, "op": op, "params": params}
            )
            # Only uploads can require a second frame. Signal EOF before waiting on a
            # read, including when the gateway refuses a locked archive immediately.
            if op != "put":
                writer.close()
            yield writer, reader

    def request(self, op, **params):
        if self.store:
            return self.store.request(op, params)
        if op not in PUBLIC:
            raise ValueError("Maintenance requires local archive access")
        with self.remote(op, params) as (_, reader):
            return receive(reader, 64 * 1024**2)

    def outside(self, path):
        if self.store and path.resolve().is_relative_to(self.store.root):
            raise ValueError("Choose a path outside the archive")

    def put(
        self,
        path,
        *,
        project,
        run,
        agent,
        note="",
        tags=(),
        parents=(),
        retention="standard",
        revision="",
        index_text=False,
        expected_sha256=None,
    ):
        path = Path(path)
        self.outside(path)
        if not plain_file(path):
            raise ValueError("Select a regular file, not a link")
        with path.open("rb") as source:
            before = os.fstat(source.fileno())
            sha = digest(source)
            if expected_sha256 is not None and sha != expected_sha256:
                raise ValueError("Source changed since review")
            source.seek(0)
            meta = validate(
                dict(
                    name=path.name,
                    project=project,
                    run=run,
                    agent=agent,
                    note=note,
                    tags=sorted(set(tags)),
                    parents=sorted(set(parents)),
                    retention=retention,
                    revision=revision,
                    index_text=index_text,
                    sha256=sha,
                    size=before.st_size,
                )
            )
            if self.store:
                result = self.store.put(meta, source)
            else:
                with self.remote("put", meta) as (writer, reader):
                    result = receive(reader)
                    if result.get("ready") is True:
                        if transfer(source, writer, before.st_size) != sha:
                            raise ValueError("Source changed during upload")
                        writer.flush()
                        result = receive(reader)
            after = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError(
                    "Source changed during capture. Check the catalog and retry a stable file"
                )
        check_receipt(result["record"], record_id(meta))
        return dict(result, vault_id=self.identity)

    @contextmanager
    def lookup(self):
        """Use one local read transaction or the existing stateless SSH requests."""
        if self.store is None:
            reader = copy(self)
            if reader.request_timeout is None:
                reader.request_timeout = 30
            yield reader
        else:
            with self.store.session() as con:
                yield _LocalLookup(self.store, con)

    def _copy_verified(self, key, out, *, max_bytes=None):
        """Check the receipt and bound the transfer before reading any payload bytes."""
        if self.store:
            record = self.request("show", id=key)["record"]
            return _copy_local(self.store, record, key, out, max_bytes)
        with self.remote("restore", {"id": key}) as (_, reader):
            record = receive(reader)["record"]
            _check_size(record, key, max_bytes)
            return _copy_payload(record, reader, out)

    def read_note(self, key):
        """Verify a small observation in memory. Never create a file or fetch its parents."""
        with io.BytesIO() as buf:
            self._copy_verified(key, buf, max_bytes=NOTE_LIMIT)
            return buf.getvalue()

    def verify(self, key):
        """Stream one whole object through the restore verifier without retaining a copy."""
        with open(os.devnull, "wb") as sink:
            row = self._copy_verified(key, sink)
        return {"id": key, "verified": True, "sha256": row["sha256"], "size": row["size"]}

    def restore(self, key, destination):
        return self._restore_file(key, new_output(destination))

    def _restore_file(self, key, dest, *, published=None, max_bytes=None):
        """Write to an unused path within a destination already checked by the caller."""
        self.outside(dest)
        with verified_output(dest, published=published) as out:
            if max_bytes is None:
                r = self._copy_verified(key, out)
            else:
                r = self._copy_verified(key, out, max_bytes=max_bytes)
            sha = r["sha256"]
            out.flush()
            os.fsync(out.fileno())
            out.seek(0)
            if digest(out) != sha:
                raise ValueError("Restore readback failed")
        return {"id": key, "sha256": sha, "size": r["size"], "verified": True}
