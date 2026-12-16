"""Optional local MiniLM search. No network, downloads or automatic model discovery."""

import hashlib
import heapq
from functools import lru_cache
from pathlib import Path

from .store import record

FILES = {
    "model_qint8_arm64.onnx": "4278337fd0ff3c68bfb6291042cad8ab363e1d9fbc43dcb499fe91c871902474",
    "tokenizer.json": "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037",
}


@lru_cache(maxsize=1)
def encoder(folder):
    if not folder:
        raise ValueError("Configure a local model directory first. See docs/semantic.md")
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    data = {}
    for name, expected in FILES.items():
        raw = (Path(folder) / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError(f"Unexpected model file {name}")
        data[name] = raw
    tokenizer = Tokenizer.from_buffer(data["tokenizer.json"])
    tokenizer.enable_truncation(max_length=256)
    tokenizer.no_padding()
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    session = ort.InferenceSession(
        data["model_qint8_arm64.onnx"], opts, providers=["CPUExecutionProvider"]
    )

    def encode(text):
        tokens = tokenizer.encode(text)
        ids = np.array([tokens.ids], dtype=np.int64)
        values = session.run(
            None,
            {
                "input_ids": ids,
                "attention_mask": np.ones_like(ids),
                "token_type_ids": np.zeros_like(ids),
            },
        )[0][0].mean(axis=0)
        return (values / max(float(np.linalg.norm(values)), 1e-12)).astype("<f4")

    return encode


def index(folder, con):
    encode = encoder(folder)
    count = 0
    for row in con.execute("""SELECT e.*,w.excerpt FROM evidence e JOIN words w ON w.rowid=e.rowid
              WHERE NOT EXISTS(SELECT 1 FROM vectors v WHERE v.id=e.id)"""):
        r = record(row)
        text = " ".join([r["note"], *r["tags"], r["name"], r["project"], r["run"], row["excerpt"]])
        con.execute("INSERT INTO vectors VALUES(?,?)", (r["id"], encode(text).tobytes()))
        count += 1
    return {
        "new_vectors": count,
        "indexed": con.execute("SELECT count(*) FROM vectors").fetchone()[0],
    }


def rank(folder, con, query, predicates, args, limit, offset):
    if not query.strip():
        raise ValueError("Semantic search needs a query")
    vector = encoder(folder)(query)
    import numpy as np

    where = " AND ".join(predicates) or "1"
    sql = f"SELECT e.id,v.vector FROM evidence e LEFT JOIN vectors v ON v.id=e.id WHERE {where}"
    missing = 0

    def scores():
        nonlocal missing
        for key, raw in con.execute(sql, args):
            if raw is None:
                missing += 1
                continue
            yield float(vector @ np.frombuffer(raw, dtype="<f4")), key

    best = heapq.nlargest(offset + limit, scores())[offset:]
    hits = [
        dict(
            record(con.execute("SELECT * FROM evidence WHERE id=?", (key,)).fetchone()),
            similarity=round(score, 5),
        )
        for score, key in best
    ]
    return {"records": hits, "mode": "semantic", "unindexed": missing}
