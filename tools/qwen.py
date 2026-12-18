"""Optional local Qwen3 embedding index for act units. No model downloads."""

import argparse
import hashlib
import http.client
import json
import sqlite3
from pathlib import Path

from tools.quality import unit_view

MODELS = ("qwen3-embedding:0.6b", "qwen3-embedding:8b")
WIDTH = 1200


def request(endpoint, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", 11434, timeout=300)
    try:
        connection.request(
            "POST" if payload else "GET",
            "/api/" + endpoint,
            json.dumps(payload) if payload else None,
            {"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(
                f"Ollama {endpoint} HTTP {response.status}. Check the model and context size."
            )
        return json.load(response)
    finally:
        connection.close()


def digest(name):
    if name not in MODELS:
        raise ValueError("Unsupported Qwen model")
    for item in request("tags")["models"]:
        if item["name"] == name and item.get("digest"):
            return item["digest"]
    raise ValueError(f"Run ollama pull {name}")


def embed(name, texts):
    import numpy as np

    result = request("embed", {"model": name, "input": texts, "truncate": False})
    vectors = np.asarray(result["embeddings"], dtype=np.float32)
    if vectors.ndim != 2 or len(vectors) != len(texts):
        raise ValueError("Invalid embedding batch")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise ValueError("Invalid embeddings")
    return vectors / norms


def fingerprint(root):
    with (root / "units.sqlite").open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def chunks(db, eli, start):
    rid, offset = start
    sql = "SELECT rowid,eli,label,body,flags FROM units WHERE rowid>=?"
    for key, act, label, body, flags in db.execute(
        sql + (" AND eli=?" if eli else "") + " ORDER BY rowid",
        (rid, eli) if eli else (rid,),
    ):
        text = " ".join(unit_view(body, json.loads(flags))[0].split())
        for pos in range(0, len(text), 1050):
            if key != rid or pos > offset:
                yield key, pos, f"{act} {label}\n{text[pos : pos + WIDTH]}"
            if pos + WIDTH >= len(text):
                break


def build(root, out, name, eli=None, batch=8):
    from contextlib import closing
    from itertools import islice

    if not 1 <= batch <= 128:
        raise ValueError("Batch size must be 1..128")
    spec = ["qwen-v1", fingerprint(root), name, digest(name), eli]
    uri = (root / "units.sqlite").resolve().as_uri() + "?mode=ro"
    with (
        closing(sqlite3.connect(uri, uri=True)) as src,
        closing(sqlite3.connect(out)) as db,
    ):
        if not db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
            with db:
                db.execute("CREATE TABLE meta(spec TEXT, done INTEGER)")
                db.execute(
                    "CREATE TABLE vectors(rid INTEGER,pos INTEGER,v BLOB,PRIMARY KEY(rid,pos)) WITHOUT ROWID"
                )
                db.execute("INSERT INTO meta VALUES (?,0)", (json.dumps(spec),))
        saved, done = db.execute("SELECT spec,done FROM meta").fetchone()
        if json.loads(saved) != spec:
            raise ValueError("Index mismatch. Choose a new path.")
        if done:
            return
        start = db.execute(
            "SELECT rid,pos FROM vectors ORDER BY rid DESC,pos DESC LIMIT 1"
        ).fetchone()
        parts = chunks(src, eli, start or (0, -1))
        count = 0
        while items := list(islice(parts, batch)):
            values = embed(name, [t for _, _, t in items])
            with db:
                db.executemany(
                    "INSERT INTO vectors VALUES (?,?,?)",
                    [
                        (key, pos, v.astype("<f2").tobytes())
                        for (key, pos, _), v in zip(items, values, strict=True)
                    ],
                )
            count += 1
            if count % 100 == 0:
                print(f"{count} batches saved", flush=True)
        if not db.execute("SELECT 1 FROM vectors LIMIT 1").fetchone():
            raise ValueError("No matching units")
        if digest(name) != spec[3]:
            raise ValueError("Model changed during indexing. Rebuild at a new path.")
        with db:
            db.execute("UPDATE meta SET done=1")


class QwenIndex:
    offset_field = "char_offset"

    def __init__(self, root, path):
        from contextlib import closing

        self.uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            saved, done = db.execute("SELECT spec,done FROM meta").fetchone()
        version, sha, self.name, self.hash, self.eli = json.loads(saved)
        if not done or version != "qwen-v1" or sha != fingerprint(root):
            raise ValueError("Incomplete or incompatible Qwen index")

    def search(self, q, k):
        from contextlib import closing

        import numpy as np

        if digest(self.name) != self.hash:
            raise ValueError("Model changed. Rebuild the index.")
        query = embed(
            self.name,
            [
                "Instruct: Given a legal query, retrieve relevant passages of Polish law.\nQuery: "
                + q
            ],
        )[0]
        best = {}
        with closing(sqlite3.connect(self.uri, uri=True)) as db:
            rows = db.execute("SELECT rid,pos,v FROM vectors")
            while batch := rows.fetchmany(2048):
                mat = np.frombuffer(
                    b"".join(v for _, _, v in batch), dtype="<f2"
                ).reshape(len(batch), len(query))
                scores = np.einsum("ij,j->i", mat.astype(np.float32), query)
                for (rid, pos, _), score in zip(batch, scores, strict=True):
                    if rid not in best or score > best[rid][0]:
                        best[rid] = (float(score), pos)
                best = dict(sorted(best.items(), key=lambda x: -x[1][0])[:k])
        return best

    def chunk_span(self, text, token_offset):
        return token_offset, min(len(text), token_offset + WIDTH)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--model", choices=MODELS, required=True)
    p.add_argument("--eli")
    p.add_argument("--batch-size", type=int, default=8)
    a = p.parse_args()
    build(a.release, a.out, a.model, a.eli, a.batch_size)
    print("Index complete:", a.out)
