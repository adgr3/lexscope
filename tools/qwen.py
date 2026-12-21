"""Optional local Qwen3 embedding index for act units. No model downloads."""

import argparse
import hashlib
import http.client
import ipaddress
import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from tools.quality import unit_view

MODELS = ("qwen3-embedding:0.6b", "qwen3-embedding:8b")
WIDTH = 1200


DEFAULT_PORT = 11434


class OllamaUnavailable(ConnectionError):
    """No answer from the local Ollama server (not started, wrong port)."""


def ollama_address(environ=None):
    """(host, port) of the local Ollama from OLLAMA_HOST (default 127.0.0.1:11434).

    Only loopback is accepted: LexScope never sends text to another machine. A bind
    address (0.0.0.0, ::) means the server on this computer."""
    raw = (os.environ if environ is None else environ).get("OLLAMA_HOST", "").strip()
    if not raw:
        return "127.0.0.1", DEFAULT_PORT
    parts = urlsplit(raw if "://" in raw else "http://" + raw)
    try:
        port = parts.port or DEFAULT_PORT
    except ValueError as e:
        raise ValueError(f"OLLAMA_HOST={raw!r}: invalid port") from e
    host = parts.hostname or "127.0.0.1"
    host = {"0.0.0.0": "127.0.0.1", "::": "::1", "localhost": "127.0.0.1"}.get(
        host, host
    )
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if parts.scheme != "http" or not loopback or parts.path not in ("", "/"):
        raise ValueError(
            f"OLLAMA_HOST={raw!r} is not a loopback address: LexScope talks only to "
            "an Ollama on this computer (http://127.0.0.1:PORT)"
        )
    return host, port


def ollama_url(environ=None):
    host, port = ollama_address(environ)
    return f"http://{'[' + host + ']' if ':' in host else host}:{port}"


def request(endpoint, payload=None, timeout=300):
    host, port = ollama_address()
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        try:
            connection.request(
                "POST" if payload else "GET",
                "/api/" + endpoint,
                json.dumps(payload) if payload else None,
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as e:
            raise OllamaUnavailable(
                f"Ollama is not reachable at {ollama_url()} ({type(e).__name__}). "
                "Start Ollama (or set OLLAMA_HOST to its loopback address)."
            ) from e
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


def unit_chunks(act, label, body, flags):
    """[(character offset, document)] of one unit: the frozen preprocessing of every
    Qwen act index (qwen_blocks.PREPROCESSING), shared by the base index and the
    vectors of the sync overlay (tools/sync_vectors.py)."""
    text = " ".join(unit_view(body, json.loads(flags))[0].split())
    out = []
    for pos in range(0, len(text), 1050):
        out.append((pos, f"{act} {label}\n{text[pos : pos + WIDTH]}"))
        if pos + WIDTH >= len(text):
            break
    return out


def chunks(db, eli, start):
    rid, offset = start
    sql = "SELECT rowid,eli,label,body,flags FROM units WHERE rowid>=?"
    for key, act, label, body, flags in db.execute(
        sql + (" AND eli=?" if eli else "") + " ORDER BY rowid",
        (rid, eli) if eli else (rid,),
    ):
        for pos, document in unit_chunks(act, label, body, flags):
            if key != rid or pos > offset:
                yield key, pos, document


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class LlamaServer:
    """Corpus engine for builds only: a llama.cpp llama-server on loopback serving the exact
    GGUF that Ollama ships for the model. The index stays bound to the Ollama digest, so
    users query it through Ollama (agreement measured in B02: cosine >= 0.997)."""

    def __init__(self, url, name, manifest, gguf):
        from urllib.parse import urlsplit

        parts = urlsplit(url)
        if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError(
                "llama-server must listen on loopback (http://127.0.0.1:PORT)"
            )
        self.host, self.port = parts.hostname, parts.port or 80
        self.name, self.gguf = name, Path(gguf).resolve()
        raw = Path(manifest).read_bytes()
        self.digest = hashlib.sha256(
            raw
        ).hexdigest()  # what Ollama reports as the digest
        layers = [
            x["digest"].removeprefix("sha256:")
            for x in json.loads(raw)["layers"]
            if x.get("mediaType") == "application/vnd.ollama.image.model"
        ]
        if len(layers) != 1:
            raise ValueError("Manifest must have exactly one model layer")
        self.blob = layers[0]
        self.check()

    def call(self, method, path, payload=None):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=600)
        try:
            body = json.dumps(payload) if payload is not None else None
            connection.request(method, path, body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise ValueError(f"llama-server {path} HTTP {response.status}")
            return json.loads(data)
        finally:
            connection.close()

    def check(self):
        """The GGUF is the model layer of the manifest and the server serves that file."""
        if file_sha256(self.gguf) != self.blob:
            raise ValueError(
                "GGUF does not match the model layer of the Ollama manifest"
            )
        props = self.call("GET", "/props")
        if Path(props.get("model_path", "")).resolve() != self.gguf:
            raise ValueError("llama-server serves another model file")
        self.build_info = props.get("build_info")

    def embed(self, texts):
        import numpy as np

        data = self.call("POST", "/v1/embeddings", {"input": texts})["data"]
        rows = [e["embedding"] for e in sorted(data, key=lambda e: e["index"])]
        vectors = np.asarray(rows, dtype=np.float32)
        if vectors.ndim != 2 or len(vectors) != len(texts):
            raise ValueError("Invalid embedding batch")
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise ValueError("Invalid embeddings")
        return vectors / norms


def build(root, out, name, eli=None, batch=8, engine=None, workers=1):
    """Embed every chunk of units.sqlite into out (format qwen-v1, resumable). engine None
    uses the local Ollama; a LlamaServer computes the same vectors faster. Batches run
    concurrently with workers > 1 but are written strictly in order, so resume stays exact."""
    from collections import deque
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from itertools import islice

    if not 1 <= batch <= 128:
        raise ValueError("Batch size must be 1..128")
    if not 1 <= workers <= 64:
        raise ValueError("Workers must be 1..64")
    model_digest = engine.digest if engine else digest(name)
    run = (lambda texts: engine.embed(texts)) if engine else (lambda t: embed(name, t))
    spec = ["qwen-v1", fingerprint(root), name, model_digest, eli]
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
        with db:  # provenance of every session; the reader ignores this table
            db.execute("CREATE TABLE IF NOT EXISTS runs(started TEXT, engine TEXT)")
            db.execute(
                "INSERT INTO runs VALUES (datetime('now'),?)",
                (
                    json.dumps(
                        {
                            "engine": "llama-server",
                            "build": engine.build_info,
                            "gguf_sha256": engine.blob,
                        }
                        if engine
                        else {"engine": "ollama"}
                    ),
                ),
            )
        start = db.execute(
            "SELECT rid,pos FROM vectors ORDER BY rid DESC,pos DESC LIMIT 1"
        ).fetchone()
        parts = chunks(src, eli, start or (0, -1))

        def save(items, values):
            with db:
                db.executemany(
                    "INSERT INTO vectors VALUES (?,?,?)",
                    [
                        (key, pos, v.astype("<f2").tobytes())
                        for (key, pos, _), v in zip(items, values, strict=True)
                    ],
                )

        count = 0
        with ThreadPoolExecutor(workers) as pool:
            pending = deque()
            while True:
                items = list(islice(parts, batch))
                if items:
                    pending.append((items, pool.submit(run, [t for _, _, t in items])))
                if pending and (not items or len(pending) >= 2 * workers):
                    done_items, future = pending.popleft()
                    save(done_items, future.result())
                    count += 1
                    if count % 100 == 0:
                        print(f"{count} batches saved", flush=True)
                elif not items:
                    break
        if not db.execute("SELECT 1 FROM vectors LIMIT 1").fetchone():
            raise ValueError("No matching units")
        if engine:
            engine.check()
        if (engine.digest if engine else digest(name)) != spec[3]:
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
    p.add_argument(
        "--llama-server",
        help="build with a loopback llama-server (http://127.0.0.1:PORT) instead of Ollama",
    )
    p.add_argument(
        "--ollama-manifest", type=Path, help="registry manifest of the model"
    )
    p.add_argument("--gguf", type=Path, help="the model layer of that manifest")
    p.add_argument("--workers", type=int, default=1)
    a = p.parse_args()
    engine = None
    if a.llama_server:
        if not (a.ollama_manifest and a.gguf):
            p.error("--llama-server needs --ollama-manifest and --gguf")
        engine = LlamaServer(a.llama_server, a.model, a.ollama_manifest, a.gguf)
    build(a.release, a.out, a.model, a.eli, a.batch_size, engine, a.workers)
    print("Index complete:", a.out)
