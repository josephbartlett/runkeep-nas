"""One local filesystem, one SQLite writer, no background cleanup."""

import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .receipts import directory, new_output, sync_dir, unlinked
from .records import (
    ID,
    MIB,
    SHA,
    canonical,
    digest,
    record_id,
    retention,
    string,
    transfer,
    validate,
)

SCHEMA = """
CREATE TABLE config (identity TEXT, reserve INTEGER);
CREATE TABLE evidence (
 id TEXT NOT NULL UNIQUE, sha TEXT NOT NULL, size INTEGER NOT NULL,
 created INTEGER NOT NULL, meta TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX content ON evidence(sha);
CREATE INDEX runs ON evidence(json_extract(meta,'$.project'),json_extract(meta,'$.run'));
CREATE TABLE links (child TEXT REFERENCES evidence(id), parent TEXT REFERENCES evidence(id),
 PRIMARY KEY(child,parent));
CREATE INDEX ancestors ON links(parent);
CREATE VIRTUAL TABLE words USING fts5(labels, excerpt, tokenize='unicode61');
CREATE TABLE vectors (id TEXT PRIMARY KEY REFERENCES evidence(id), vector BLOB NOT NULL);
"""


def initialize(root, reserve=1024 * MIB, mount=None):
    """Only a brand new directory can become an archive."""
    root = new_output(root)
    if type(reserve) is not int or reserve < 0 or reserve > 2**62:
        raise ValueError("Invalid free space reserve")
    if mount is not None:
        check_mount(root.parent, mount)
    if shutil.disk_usage(root.parent).free < reserve + 4 * MIB:
        raise ValueError("Insufficient free space for reserve")
    root.mkdir(mode=0o700)
    (root / "objects").mkdir(mode=0o700)
    identity = secrets.token_hex(16)
    con = sqlite3.connect(root / "catalog.sqlite")
    try:
        con.executescript(SCHEMA)
        con.execute("INSERT INTO config VALUES (?,?)", (identity, reserve))
        con.commit()
    finally:
        con.close()
    with (root / "runkeep.id").open("x", encoding="ascii") as marker:
        marker.write(identity + "\n")
        marker.flush()
        os.fsync(marker.fileno())
    sync_dir(root)
    sync_dir(root.parent)
    return {"vault_id": identity, "reserve_bytes": reserve}


def check_mount(path, mount):
    base = Path(mount).resolve(strict=True)
    # Path.is_mount() only gained Windows support in Python 3.12.
    if (
        not os.path.ismount(base)
        or not path.is_relative_to(base)
        or path.stat().st_dev != base.stat().st_dev
    ):
        raise ValueError("Required archive mount is absent or on the wrong device")


def record(row):
    if type(row["created"]) is not int or row["created"] < 0 or row["pinned"] not in (0, 1):
        raise ValueError("Invalid archive time or hold in catalog")
    meta = validate(json.loads(row["meta"]))
    if record_id(meta) != row["id"] or meta["sha256"] != row["sha"] or meta["size"] != row["size"]:
        raise ValueError("Record failed identity check")
    return dict(meta, id=row["id"], created=row["created"], pinned=bool(row["pinned"]))


def plain_file(path):
    try:
        unlinked(path)
    except (OSError, ValueError):
        return False
    return True


class Store:
    def __init__(self, root, expect=None, mount=None, model=None):
        self.root = directory(root)
        self.objects = self.root / "objects"
        self.catalog = self.root / "catalog.sqlite"
        self.marker = self.root / "runkeep.id"
        self.mount, self.model = mount, model
        self.identity = expect
        self.device = self.root.stat().st_dev
        self.check()
        self.identity = self.marker.read_text("ascii").strip()

    def check(self):
        if self.mount is not None:
            check_mount(self.root, self.mount)
        if not self.objects.is_dir() or not all(map(plain_file, (self.marker, self.catalog))):
            raise ValueError("Archive is missing or incomplete")
        for path in (self.root, self.objects, self.marker, self.catalog):
            if (
                path.is_symlink()
                or path.resolve(strict=True) != path
                or path.stat().st_dev != self.device
            ):
                raise ValueError("Archive paths crossed a link or device")
        value = self.marker.read_text("ascii").strip()
        if not ID.fullmatch(value) or (self.identity is not None and value != self.identity):
            raise ValueError("Archive identity mismatch")

    @contextmanager
    def session(self, write=False):
        self.check()
        con = sqlite3.connect(self.catalog.as_uri() + "?mode=rw", uri=True, timeout=30)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("PRAGMA synchronous=FULL")
            con.execute("PRAGMA temp_store=MEMORY")
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self.check()
            rows = con.execute("SELECT * FROM config LIMIT 2").fetchall()
            if len(rows) != 1 or rows[0]["identity"] != self.identity:
                raise ValueError("Catalog does not match archive marker")
            reserve = rows[0]["reserve"]
            if type(reserve) is not int or not 0 <= reserve <= 2**62:
                raise ValueError("Invalid archive reserve")
            yield con
            self.check()
            con.commit()
        finally:
            con.close()

    def path(self, sha):
        if not SHA.fullmatch(sha):
            raise ValueError("Invalid content address")
        return self.objects / sha

    def verify_blob(self, sha, size):
        path = self.path(sha)
        if not plain_file(path) or path.stat().st_size != size:
            raise ValueError(f"Missing or wrong length object {sha}")
        with path.open("rb") as f:
            if digest(f) != sha:
                raise ValueError(f"Corrupt object {sha}")

    def space(self, con, needed):
        reserve = con.execute("SELECT reserve FROM config").fetchone()[0]
        if shutil.disk_usage(self.objects).free < reserve + needed + 4 * MIB:
            raise ValueError("Write would breach the free space reserve")

    def install(self, meta, source, ready):
        target = self.path(meta["sha256"])
        if ready:
            ready()
        with tempfile.NamedTemporaryFile(dir=self.objects, prefix=".part-", delete=False) as f:
            stage = Path(f.name)
        try:
            with stage.open("wb") as f:
                if transfer(source, f, meta["size"]) != meta["sha256"]:
                    raise ValueError("Upload digest mismatch")
                f.flush()
                os.fsync(f.fileno())
            self.check()
            os.link(stage, target)
        finally:
            stage.unlink(missing_ok=True)
        sync_dir(self.objects)

    def put(self, meta, source, ready=None):
        validate(meta)
        key = record_id(meta)
        sha = meta["sha256"]
        with self.session(write=True) as con:
            for parent in meta["parents"]:
                self.get(con, parent)
            previous = con.execute("SELECT * FROM evidence WHERE id=?", (key,)).fetchone()
            path = self.path(sha)
            reused = path.exists()
            if reused:
                self.verify_blob(sha, meta["size"])
            elif previous or con.execute("SELECT 1 FROM evidence WHERE sha=?", (sha,)).fetchone():
                raise ValueError("Catalogued object is missing. Recover it from a trusted backup")
            if previous:
                if previous["meta"] != canonical(meta):
                    raise ValueError("Evidence ID collision")
                return {"record": record(previous), "deduplicated": True, "replayed": True}
            self.space(con, 0 if reused else meta["size"])
            if not reused:
                self.install(meta, source, ready)
                self.verify_blob(sha, meta["size"])
            self.space(con, 0)
            excerpt = ""
            if meta["index_text"]:
                with path.open("rb") as f:
                    excerpt = f.read(32768).decode("utf-8", "replace").replace("\x00", " ")
            row = con.execute(
                "INSERT INTO evidence(id,sha,size,created,meta) VALUES(?,?,?,?,?)",
                (key, sha, meta["size"], int(time.time()), canonical(meta)),
            ).lastrowid
            labels = " ".join(
                [meta[k] for k in ("name", "project", "run", "agent", "revision", "note")]
                + meta["tags"]
                + [key, sha]
            )
            con.execute(
                "INSERT INTO words(rowid,labels,excerpt) VALUES(?,?,?)", (row, labels, excerpt)
            )
            con.executemany("INSERT INTO links VALUES(?,?)", [(key, p) for p in meta["parents"]])
            result = self.get(con, key)
        return {"record": result, "deduplicated": reused, "replayed": False}

    def get(self, con, key):
        if not ID.fullmatch(key):
            raise ValueError("Expected a full 32-character evidence ID")
        row = con.execute("SELECT * FROM evidence WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError(f"Unknown evidence ID {key}")
        return record(row)

    def find(self, con, query="", project=None, run=None, limit=25, semantic=False, offset=0):
        string(query, 500, optional=True)
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
            raise ValueError("Invalid paging parameters")
        predicates = []
        args = []
        for field, value in (("project", project), ("run", run)):
            if value is not None:
                predicates.append(f"json_extract(e.meta,'$.{field}')=?")
                args.append(string(value))
        if semantic:
            from .semantic import rank

            return rank(self.model, con, query, predicates, args, limit, offset)
        join = ""
        order = "e.rowid DESC"
        if query.strip():
            tokens = re.findall(r"\w+", query.replace("_", " "), flags=re.UNICODE)
            if not tokens or len(tokens) > 64:
                raise ValueError("Use between 1 and 64 search terms")
            join = "JOIN words ON words.rowid=e.rowid"
            predicates.append("words MATCH ?")
            args.append(" AND ".join('"' + t + '"*' for t in tokens))
            order = "bm25(words,4,1),e.rowid DESC"
        where = " AND ".join(predicates) or "1"
        sql = f"SELECT e.* FROM evidence e {join} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?"
        return {
            "records": [record(r) for r in con.execute(sql, [*args, limit, offset])],
            "mode": "keywords",
        }

    def audit(self, con):
        errors = []
        for row in con.execute("PRAGMA integrity_check"):
            if row[0] != "ok":
                errors.append(row[0])
        if con.execute("PRAGMA foreign_key_check").fetchone():
            errors.append("Broken catalog relationships")
        expected = {}
        for row in con.execute("SELECT * FROM evidence"):
            try:
                r = self.get(con, row["id"])
                parents = sorted(
                    x[0] for x in con.execute("SELECT parent FROM links WHERE child=?", (r["id"],))
                )
                if r["parents"] != parents:
                    errors.append(f"Broken parents for {r['id']}")
                expected[r["sha256"]] = r["size"]
            except (ValueError, TypeError, KeyError) as e:
                errors.append(str(e))
        verified = 0
        for sha, size in expected.items():
            try:
                self.verify_blob(sha, size)
                verified += 1
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
        extras = sorted(p.name for p in self.objects.iterdir() if p.name not in expected)
        return {
            "ok": not errors and not extras,
            "verified_objects": verified,
            "errors": errors,
            "unreferenced": [x for x in extras if not x.startswith(".part-")],
            "staging": [x for x in extras if x.startswith(".part-")],
        }

    def stats(self, con):
        count, total = con.execute("SELECT count(*),coalesce(sum(size),0) FROM evidence").fetchone()
        blobs, stored = con.execute(
            "SELECT count(*),coalesce(sum(size),0) FROM (SELECT sha,size FROM evidence GROUP BY sha)"
        ).fetchone()
        return {
            "vault_id": self.identity,
            "records": count,
            "objects": blobs,
            "logical_bytes": total,
            "stored_bytes": stored,
            "deduplicated_bytes": total - stored,
            "free_bytes": shutil.disk_usage(self.objects).free,
            "reserve_bytes": con.execute("SELECT reserve FROM config").fetchone()[0],
        }

    def show(self, con, key):
        entry = self.get(con, key)
        rows = con.execute("SELECT child FROM links WHERE parent=? ORDER BY child", (key,))
        return {"record": entry, "children": [row[0] for row in rows]}

    def request(self, op, params):
        with self.session(write=op in ("pin", "index")) as con:
            if op == "find":
                return self.find(con, **params)
            if op in ("show", "pin"):
                key = params["id"]
                result = self.show(con, key)
                if op == "pin":
                    self.space(con, 0)
                    con.execute("UPDATE evidence SET pinned=1 WHERE id=?", (key,))
                    result["record"]["pinned"] = True
                return result
            if op == "stats":
                return self.stats(con)
            if op == "audit":
                return self.audit(con)
            if op == "plan":
                days = params.get("in_days", 0)
                if type(days) is not int or not 0 <= days <= 36500:
                    raise ValueError("Invalid plan horizon")
                records = [record(r) for r in con.execute("SELECT * FROM evidence")]
                return retention(records, int(time.time()) + days * 86400)
            if op == "index":
                from .semantic import index

                self.space(con, 0)
                result = index(self.model, con)
                self.space(con, 0)
                return result
            raise ValueError("Unknown operation")
