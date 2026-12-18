"""Check the local MMLW model against tools/model_manifest.json and a release's vectors. No network.

python -m tools.verify_model data/models/mmlw [--release data/releases/R] [--full] [--sample 24]
Needs the semantic extra (numpy, onnxruntime, tokenizers) for the ONNX and vector checks.
"""

import argparse
import hashlib
import json
import re
import sys
from contextlib import closing
from pathlib import Path

MANIFEST = Path(__file__).with_name("model_manifest.json")
# Stored vectors come from a GPU run saved as float16; the CPU ONNX path is float32.
# Measured on 200 chunks of the reference release: min 0.99997, mean 0.99998. A wrong prefix,
# chunking or tokenizer typically gives well below 0.99, so 0.999 leaves a wide margin.
MIN_COSINE = 0.999
MEAN_COSINE = 0.9995


def load_manifest(path=MANIFEST):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def manifest_for(model):
    """Manifest of a model folder: its own lexscope-model.json (another model, same schema
    as tools/model_manifest.json), else the pinned MMLW manifest (the default model)."""
    own = Path(model) / "lexscope-model.json"
    return load_manifest(own) if own.is_file() else load_manifest()


def sha256(file):
    with Path(file).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_files(model, manifest, full=False, hashes=True, export=True):
    """Problems with files present in the model folder. Runtime files only unless full."""
    model = Path(model)
    problems = []
    for name, want in manifest["files"].items():
        if want["profile"] != "runtime" and not full:
            continue
        path = model / name
        if not path.is_file():
            problems.append(f"missing file: {name}")
        elif want["origin"] == "export" and not export:
            continue  # a fresh ONNX export may differ byte for byte; checked by behaviour
        elif path.stat().st_size != want["size"]:
            problems.append(
                f"size mismatch: {name} is {path.stat().st_size}, expected {want['size']}"
            )
        elif hashes and sha256(path) != want["sha256"]:
            problems.append(f"SHA-256 mismatch: {name} ({want['origin']} file)")
    return problems


def check_identity(tag, manifest):
    """Compare a release's vectors/manifest.json with the model manifest."""
    emb, files = manifest["embedding"], manifest["files"]
    want = {
        "model": manifest["model"],
        "revision": manifest["revision"],
        "format": emb["vectors_format"],
        "dim": emb["dim"],
        "weights": files["model.safetensors"]["sha256"],
        "tokenizer": files["tokenizer.json"]["sha256"],
    }
    return [
        f"vectors were built with {k}={tag.get(k)!r}, this model has {v!r}"
        for k, v in want.items()
        if tag.get(k) != v
    ]


def require_compatible(tag, model, manifest=None):
    """Cheap guard for search time (no hashing of large files): refuse a mixed model space."""
    manifest = manifest or manifest_for(model)
    problems = check_identity(tag, manifest) + check_files(
        model, manifest, hashes=False, export=False
    )
    if problems:
        raise ValueError(
            "Model does not match the vector index: "
            + "; ".join(problems)
            + ". Run python -m tools.verify_model <model_dir> --release <release>."
        )


def check_source_revision(manifest, source=None):
    """The manifest revision must equal REVISION pinned in tools/vectors.py."""
    source = source or Path(__file__).with_name("vectors.py")
    found = re.search(
        r'^REVISION = "([0-9a-f]{40})"',
        source.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if not found or found[1] != manifest["revision"]:
        return [
            f"tools/vectors.py REVISION is {found and found[1]}, manifest has {manifest['revision']}"
        ]
    return []


def _load_semantic():
    try:
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as e:
        raise SystemExit(
            f"Missing {e.name}. Install the semantic extra: uv sync --locked --extra audit --extra semantic"
        ) from e
    return np, ort, Tokenizer


def open_model(model):
    np, ort, Tokenizer = _load_semantic()
    tok = Tokenizer.from_file(str(Path(model) / "tokenizer.json"))
    tok.enable_truncation(max_length=512)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 3
    session = ort.InferenceSession(
        str(Path(model) / "encoder.onnx"), opts, providers=["CPUExecutionProvider"]
    )
    return np, tok, session


def encode(np, session, ids):
    x = np.array([ids], dtype=np.int64)
    return session.run(None, {"input_ids": x, "attention_mask": np.ones_like(x)})[0][0]


def check_tokenizer(tok, manifest):
    probe, emb = manifest["probe"], manifest["embedding"]["special_ids"]
    problems = []
    ids = tok.encode(probe["text"]).ids
    if ids != probe["ids"]:
        problems.append(f"tokenizer ids differ for the probe sentence: {ids}")
    got = {
        k: tok.token_to_id(t)
        for k, t in (("cls", "<s>"), ("pad", "<pad>"), ("sep", "</s>"))
    }
    if got != emb:
        problems.append(f"special token ids {got}, expected {emb}")
    return problems


def check_onnx(np, session, tok, manifest):
    spec, emb, probe = manifest["onnx"], manifest["embedding"], manifest["probe"]
    problems = []
    names = [i.name for i in session.get_inputs()]
    outs = session.get_outputs()
    if names != spec["inputs"]:
        problems.append(f"ONNX inputs {names}, expected {spec['inputs']}")
    if [o.name for o in outs] != spec["outputs"]:
        problems.append(
            f"ONNX outputs {[o.name for o in outs]}, expected {spec['outputs']}"
        )
    if outs and outs[0].shape[-1] != emb["dim"]:
        problems.append(
            f"ONNX embedding dimension {outs[0].shape[-1]}, expected {emb['dim']}"
        )
    if problems:
        return problems
    v = encode(np, session, tok.encode(probe["text"]).ids)
    if v.shape != (emb["dim"],):
        problems.append(f"probe vector shape {v.shape}")
    elif abs(float(np.linalg.norm(v)) - 1.0) > 1e-3:
        problems.append("probe vector is not L2-normalised")
    elif not np.allclose(v[:8], probe["vector_head"], atol=probe["vector_atol"]):
        problems.append(
            "probe vector differs from the recorded one (wrong weights or export)"
        )
    return problems


def passage_chunks(tok, title, label, body, cls, sep):
    """Same chunking as tools.vectors.Encoder.chunks (cls-v1-416-32), without torch."""
    tok.enable_truncation(max_length=88)
    prefix = tok.encode(f"passage: {title} {label} ", add_special_tokens=False).ids
    tok.no_truncation()
    ids = tok.encode(" ".join(body.split()), add_special_tokens=False).ids
    tok.enable_truncation(max_length=512)
    for start in range(0, max(1, len(ids)), 384):
        yield start, [cls] + prefix + ids[start : start + 416] + [sep]
        if start + 416 >= len(ids):
            break


def check_vectors(np, tok, session, root, manifest, sample):
    """Re-embed stored chunks on CPU and compare. Returns (problems, cosines)."""
    import sqlite3

    from tools.vecstore import open_index

    root = Path(root)
    index = open_index(root, manifest)
    tag = index.tag
    ids = manifest["embedding"]["special_ids"]
    parts = [file for file, *_ in index.blocks]
    rng = np.random.default_rng(0)
    picks = []
    per = max(1, sample // 4)
    for part in [
        parts[0],
        parts[len(parts) // 3],
        parts[2 * len(parts) // 3],
        parts[-1],
    ]:
        with np.load(part) as z:
            rows, offs = z["row"], z["offset"]
            multi = np.flatnonzero(offs > 0)
            first = np.flatnonzero(offs == 0)
            chosen = list(rng.choice(first, size=min(per, len(first)), replace=False))
            if len(multi):
                chosen[-1:] = [rng.choice(multi)]
            for i in chosen:
                picks.append((int(rows[i]), int(offs[i]), part, int(i)))
    cos = []
    uri = lambda f: (root / f).resolve().as_uri() + "?mode=ro"
    with (
        closing(sqlite3.connect(uri("units.sqlite"), uri=True)) as db,
        closing(sqlite3.connect(uri("acts.sqlite"), uri=True)) as law,
    ):
        for rid, off, part, i in picks:
            eli, label, body = db.execute(
                "SELECT eli,label,body FROM units WHERE rowid=?", (rid,)
            ).fetchone()
            (title,) = law.execute(
                "SELECT title FROM acts WHERE eli=?", (eli,)
            ).fetchone()
            chunk = dict(
                passage_chunks(tok, title, label, body, ids["cls"], ids["sep"])
            )
            with np.load(part) as z:
                stored = z["v"][i].astype(np.float32)
            v = encode(np, session, chunk[off])
            cos.append(float(v @ stored / np.linalg.norm(stored)))
    problems = []
    if min(cos) < MIN_COSINE:
        problems.append(f"vector cosine min {min(cos):.4f} < {MIN_COSINE}")
    if sum(cos) / len(cos) < MEAN_COSINE:
        problems.append(f"vector cosine mean {sum(cos) / len(cos):.4f} < {MEAN_COSINE}")
    return tag, problems, cos


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("model", type=Path)
    p.add_argument("--release", type=Path)
    p.add_argument("--full", action="store_true", help="also hash build-only files")
    p.add_argument(
        "--re-exported",
        action="store_true",
        help="encoder.onnx was exported again here: skip its hash, keep the behaviour checks",
    )
    p.add_argument("--sample", type=int, default=24, help="stored chunks to re-embed")
    a = p.parse_args(argv)
    manifest = manifest_for(a.model)
    failures = []

    def step(name, problems, detail=""):
        print(
            ("OK   " if not problems else "FAIL ")
            + name
            + (f"  {detail}" if detail else "")
        )
        for line in problems:
            print("     - " + line)
        failures.extend(problems)

    step("revision pinned in tools/vectors.py", check_source_revision(manifest))
    files = check_files(a.model, manifest, a.full, export=not a.re_exported)
    step(
        "files and SHA-256",
        files,
        f"({manifest['model']} @ {manifest['revision'][:12]})",
    )
    if files:
        print("Model files do not match the manifest. Stopping.", file=sys.stderr)
        return 1
    np, tok, session = open_model(a.model)
    step("tokenizer", check_tokenizer(tok, manifest))
    step(
        "ONNX inputs, outputs, dimension, probe vector",
        check_onnx(np, session, tok, manifest),
    )
    if a.release:
        from tools.vecstore import check_index, open_index

        index = open_index(a.release, manifest)
        step(
            "release vectors identity",
            check_identity(index.tag, manifest),
            f"({index.layout}: {index.dir})",
        )
        if index.layout != "legacy":
            step("vector index files SHA-256", check_index(index))
        if not failures:
            _, problems, cos = check_vectors(
                np, tok, session, a.release, manifest, a.sample
            )
            step(
                "stored vectors vs ONNX CPU",
                problems,
                f"n={len(cos)} min={min(cos):.6f} mean={sum(cos) / len(cos):.6f}",
            )
    if failures:
        print(
            f"MISMATCH: {len(failures)} problem(s). Do not search with this model.",
            file=sys.stderr,
        )
        return 1
    print("Model is consistent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
