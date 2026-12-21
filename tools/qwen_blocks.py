"""Distribution format of a Qwen3 act index (B02, B04): lexscope-qwen-blocks-1.

A folder with three files:

- vectors.f16: N x dim float16 little-endian, row-major, L2-normalised, rows in (rowid, offset)
  order of tools.qwen.chunks over the whole units.sqlite;
- keys.i32: N x 2 int32 little-endian, (units rowid, character offset of the chunk);
- index.json: format, model (Ollama name and digest, GGUF SHA-256, quantisation), the frozen
  preprocessing, counts, SHA-256 of both files and of units.sqlite.

Search memory-maps the matrix and scores it in blocks, so RAM stays bounded. The index is
bound to units.sqlite (SHA-256) and to the Ollama model digest that embeds the queries.

    python -m tools.qwen_blocks export SQLITE --release R --out DIR [--gguf-sha S --quant Q]
    python -m tools.qwen_blocks verify DIR --release R
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from tools import qwen

FORMAT = "lexscope-qwen-blocks-1"
FILES = ("vectors.f16", "keys.i32")
QUERY_PREFIX = (
    "Instruct: Given a legal query, retrieve relevant passages of Polish law.\nQuery: "
)
PREPROCESSING = {
    "source": "units.sqlite, all rows in rowid order (current and historical acts)",
    "text": "tools.quality.unit_view(body, flags)[0], whitespace runs collapsed to one space",
    "chunk": {
        "width_chars": qwen.WIDTH,
        "step_chars": 1050,
        "last_chunk_ends_text": True,
    },
    "document": "'{eli} {label}\\n' + chunk text",
    "query": QUERY_PREFIX + "{query}",
    "pooling": "last token (GGUF qwen3.pooling_type 3)",
    "normalisation": "L2, then float16 little-endian",
    "dtype": "<f2",
}
BLOCK_ELEMENTS = 1 << 24  # float32 elements scored at once (64 MB)


def sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def expected_keys(root):
    """(count, SHA-256 of 'rid,pos;' keys) of the full chunk iterator for this units.sqlite."""
    uri = (Path(root) / "units.sqlite").resolve().as_uri() + "?mode=ro"
    digest = hashlib.sha256()
    count = 0
    with closing(sqlite3.connect(uri, uri=True)) as db:
        for rid, pos, _ in qwen.chunks(db, None, (0, -1)):
            digest.update(f"{rid},{pos};".encode())
            count += 1
    return count, digest.hexdigest()


def export(index, root, out, gguf_sha=None, quant=None, extra=None):
    """Convert a finished full qwen-v1 SQLite index into a blocks folder (new path only)."""
    import numpy as np

    out = Path(out)
    if out.exists():
        raise ValueError(f"{out} exists. Choose a new path.")
    uri = Path(index).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        saved, done = db.execute("SELECT spec,done FROM meta").fetchone()
        version, units_sha, name, model_digest, eli = json.loads(saved)
        if version != "qwen-v1" or not done:
            raise ValueError("Index is not a finished qwen-v1 build")
        if eli is not None:
            raise ValueError("Sample index (--eli): only full indexes are distributed")
        if units_sha != qwen.fingerprint(Path(root)):
            raise ValueError("Index belongs to another units.sqlite")
        runs = (
            [json.loads(r[0]) for r in db.execute("SELECT engine FROM runs")]
            if (db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone())
            else []
        )
        tmp = out.with_name(out.name + ".partial")
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        digest = hashlib.sha256()
        count = dim = 0
        bad = 0
        with (
            (tmp / "vectors.f16").open("wb") as vf,
            (tmp / "keys.i32").open("wb") as kf,
        ):
            rows = db.execute("SELECT rid,pos,v FROM vectors ORDER BY rid,pos")
            while batch := rows.fetchmany(8192):
                mat = np.frombuffer(b"".join(v for _, _, v in batch), dtype="<f2")
                if not dim:
                    dim = len(batch[0][2]) // 2
                if mat.size != dim * len(batch):
                    raise ValueError("Vectors of different widths")
                mat = mat.reshape(len(batch), dim)
                norms = np.linalg.norm(mat.astype(np.float32), axis=1)
                bad += int((~np.isfinite(norms) | (np.abs(norms - 1) > 0.01)).sum())
                vf.write(mat.astype("<f2").tobytes())
                kf.write(
                    np.asarray([(r, p) for r, p, _ in batch], dtype="<i4").tobytes()
                )
                for r, p, _ in batch:
                    digest.update(f"{r},{p};".encode())
                count += len(batch)
    if bad:
        shutil.rmtree(tmp)
        raise ValueError(f"{bad} vectors are not finite or not unit length")
    want_count, want_keys = expected_keys(root)
    if (count, digest.hexdigest()) != (want_count, want_keys):
        shutil.rmtree(tmp)
        raise ValueError(
            f"Keys differ from the full chunk iterator ({count} vs {want_count} chunks)"
        )
    meta = {
        "format": FORMAT,
        "model": {
            "name": name,
            "ollama_digest": model_digest,
            "gguf_sha256": gguf_sha,
            "quantization": quant,
            "dim": dim,
        },
        "preprocessing": PREPROCESSING,
        "units_sha256": units_sha,
        "count": count,
        "keys_sha256": want_keys,
        "files": {
            f: {"bytes": (tmp / f).stat().st_size, "sha256": sha256(tmp / f)}
            for f in FILES
        },
        "build": {"runs": runs, **(extra or {})},
    }
    (tmp / "index.json").write_text(
        json.dumps(meta, indent=1, ensure_ascii=False) + "\n"
    )
    os.replace(tmp, out)
    return meta


def load_meta(folder):
    meta = json.loads((Path(folder) / "index.json").read_text(encoding="utf-8"))
    if meta.get("format") != FORMAT:
        raise ValueError(f"Not a {FORMAT} folder")
    return meta


def verify(folder, root=None, hashes=True, keys=True):
    """Problems of a blocks folder (empty list: ok). root: also bind to that units.sqlite."""
    import numpy as np

    folder = Path(folder)
    problems = []
    try:
        meta = load_meta(folder)
    except (OSError, ValueError) as e:
        return [str(e)]
    dim, count = meta["model"]["dim"], meta["count"]
    for f, want in meta["files"].items():
        path = folder / f
        if not path.is_file():
            problems.append(f"{f}: missing")
            continue
        if path.stat().st_size != want["bytes"]:
            problems.append(f"{f}: size {path.stat().st_size} != {want['bytes']}")
        elif hashes and sha256(path) != want["sha256"]:
            problems.append(f"{f}: SHA-256 differs")
    if problems:
        return problems
    if meta["files"]["vectors.f16"]["bytes"] != count * dim * 2:
        problems.append("vectors.f16: size does not match count x dim")
    if meta["files"]["keys.i32"]["bytes"] != count * 8:
        problems.append("keys.i32: size does not match count")
    if root is not None:
        if meta["units_sha256"] != qwen.fingerprint(Path(root)):
            problems.append("index belongs to another units.sqlite")
        elif keys:
            k = np.fromfile(folder / "keys.i32", dtype="<i4").reshape(-1, 2)
            got = hashlib.sha256(b"".join(f"{r},{p};".encode() for r, p in k.tolist()))
            if got.hexdigest() != meta["keys_sha256"]:
                problems.append("keys differ from index.json")
            want_count, want_keys = expected_keys(root)
            if (want_count, want_keys) != (count, meta["keys_sha256"]):
                problems.append("keys differ from the full chunk iterator")
    return problems


class BlockIndex:
    """Same interface as tools.qwen.QwenIndex, over a memory-mapped blocks folder."""

    offset_field = "char_offset"

    def __init__(self, root, folder, units_sha=None):
        """units_sha: SHA-256 of root/units.sqlite when already known (e.g. from the
        acts package manifest), so the file is not hashed again at every start."""
        import numpy as np

        self.folder = Path(folder)
        meta = load_meta(self.folder)
        self.meta = meta
        if meta["units_sha256"] != (units_sha or qwen.fingerprint(Path(root))):
            raise ValueError("Incomplete or incompatible Qwen index")
        self.name = meta["model"]["name"]
        self.hash = meta["model"]["ollama_digest"]
        self.dim = meta["model"]["dim"]
        self.count = meta["count"]
        self.keys = np.memmap(self.folder / "keys.i32", dtype="<i4", mode="r").reshape(
            -1, 2
        )
        self.matrix = np.memmap(
            self.folder / "vectors.f16", dtype="<f2", mode="r"
        ).reshape(-1, self.dim)
        if len(self.keys) != self.count or len(self.matrix) != self.count:
            raise ValueError("Incomplete or incompatible Qwen index")

    def scores(self, query):
        import numpy as np

        out = np.empty(self.count, dtype=np.float32)
        step = max(1024, BLOCK_ELEMENTS // self.dim)
        for start in range(0, self.count, step):
            block = np.asarray(self.matrix[start : start + step], dtype=np.float32)
            out[start : start + len(block)] = block @ query
        return out

    def check_model(self):
        """One /api/tags call: the local model must have the digest of the index."""
        if qwen.digest(self.name) != self.hash:
            raise ValueError("Model changed. Rebuild the index.")

    def search(self, q, k, check=True, extra=()):
        if check:
            self.check_model()
        return self.query(q, k, extra)

    def query(self, q, k, extra=()):
        """One /api/embed call, then a blockwise scan of the memory-mapped matrix.

        extra: further indexes of the same model and preprocessing (the vectors of the
        sync overlay, tools/sync_vectors.OverlayVectors) scored with the same query
        vector; cosine similarities of one model compare directly, so the k best units
        of all of them are returned, best first."""
        import numpy as np

        query = qwen.embed(self.name, [QUERY_PREFIX + q])[0].astype(np.float32)
        if len(query) != self.dim:
            raise ValueError("Model dimension differs from the index")
        scores = self.scores(query)
        best = {}
        for i in np.argsort(-scores, kind="stable"):
            rid = int(self.keys[i, 0])
            if rid not in best:
                best[rid] = (float(scores[i]), int(self.keys[i, 1]))
                if len(best) == k:
                    break
        if extra:
            for index in extra:
                best.update(index.top(query, k))
            best = dict(sorted(best.items(), key=lambda x: -x[1][0])[:k])
        return best

    def chunk_span(self, text, token_offset):
        return token_offset, min(len(text), token_offset + qwen.WIDTH)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("index", type=Path)
    e.add_argument("--release", type=Path, required=True)
    e.add_argument("--out", type=Path, required=True)
    e.add_argument("--gguf-sha")
    e.add_argument("--quant")
    v = sub.add_parser("verify")
    v.add_argument("folder", type=Path)
    v.add_argument("--release", type=Path)
    a = p.parse_args(argv)
    if a.cmd == "export":
        meta = export(a.index, a.release, a.out, a.gguf_sha, a.quant)
        print(json.dumps({k: meta[k] for k in ("count", "files", "model")}, indent=1))
        return 0
    problems = verify(a.folder, a.release)
    print(json.dumps({"ok": not problems, "problems": problems}, indent=1))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
