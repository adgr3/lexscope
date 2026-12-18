"""Which search a release gets: FTS5 only, or hybrid with a local model (N06, MODEL.md).

Modes (lexscope.py --embeddings, the same words as setup --embeddings):
  off   FTS5 only (the default; needs no model, numpy or onnxruntime)
  auto  hybrid when a complete local model and a compatible vector index are present,
        otherwise FTS5 with the reasons
  on    as auto, but the reasons are reported as a requested feature that is missing
An explicit --model DIR selects the model folder; without it the candidates are
<release>/model (installed from a model package) and <target>/models/mmlw.

Before hybrid search is enabled the model and the vectors must agree on model, revision,
weights, chunk format, dimension and tokenizer (file hash and, when the manifest has a
probe, the token ids of the probe sentence), and the vectors must belong to this
units.sqlite and acts.sqlite. Any mismatch falls back to FTS5 with the reason: vectors
of different model spaces are never mixed. Queries always run on the CPU (ONNX); a GPU
is only used to build vectors (VECTORS.md). No remote or paid embedding service is used.
Nothing here writes; the model is not loaded (tools.retrieval.LocalVectors does that).
"""

import importlib.util
from contextlib import closing
from pathlib import Path

MODES = ("off", "auto", "on")
SEMANTIC_MODULES = ("numpy", "onnxruntime", "tokenizers")


def missing_modules():
    return [m for m in SEMANTIC_MODULES if importlib.util.find_spec(m) is None]


def candidates(release, model=None, target=None):
    if model is not None:
        return [Path(model)]
    out = [Path(release) / "model"]
    base = Path(target) if target else Path(release).resolve().parent.parent
    out.append(base / "models" / "mmlw")
    return out


def compatibility(release, model):
    """Problems that forbid hybrid search with this model on this release (read-only)."""
    from tools import verify_model
    from tools.retrieval import fingerprint
    from tools.units import ro
    from tools.vecstore import FORMATS, open_index

    release, model = Path(release), Path(model)
    manifest = verify_model.manifest_for(model)
    problems = verify_model.check_files(model, manifest, hashes=False, export=False)
    if problems:
        return ["model incomplete: " + "; ".join(problems)]
    try:
        index = open_index(release, manifest)
    except (ValueError, KeyError, OSError) as e:
        return [f"vectors: {e}"]
    tag = index.tag
    problems = verify_model.check_identity(tag, manifest)
    if tag.get("format") not in FORMATS:
        problems.append(f"unknown vector format {tag.get('format')!r}")
    if tag.get("dim") != manifest["embedding"]["dim"]:
        problems.append(
            f"dimension: vectors {tag.get('dim')}, model {manifest['embedding']['dim']}"
        )
    if fingerprint(model / "tokenizer.json") != tag.get("tokenizer"):
        problems.append(
            "tokenizer.json differs from the one the vectors were built with"
        )
    probe = manifest.get("probe")
    if probe and importlib.util.find_spec("tokenizers"):
        from tokenizers import Tokenizer

        tok = Tokenizer.from_file(str(model / "tokenizer.json"))
        if tok.encode(probe["text"]).ids != probe["ids"]:
            problems.append("tokenization of the probe sentence differs")
    try:
        with closing(ro(release / "lookup.sqlite")) as db:
            meta = tuple(db.execute("SELECT units,titles FROM metadata").fetchone())
    except Exception as e:  # noqa: BLE001 - any unreadable lookup disables vectors
        problems.append(f"lookup.sqlite: {e}")
    else:
        if (tag.get("units"), tag.get("titles")) != meta:
            problems.append(
                "vectors were built for another units.sqlite or acts.sqlite"
            )
    return problems


def resolve(mode, release, model=None, target=None, device="auto"):
    """{requested, resolved: hybrid|off, model, space, reasons, device}. Never raises
    for a missing or incompatible model: the answer is FTS5 with the reasons."""
    if mode not in MODES:
        raise ValueError(f"--embeddings must be one of {', '.join(MODES)}")
    out = {
        "requested": mode,
        "resolved": "off",
        "model": None,
        "reasons": [],
        "device": {
            "requested": device,
            "query": "cpu",
            "note": "Queries run on the CPU (ONNX). A GPU only builds vectors.",
        },
    }
    if mode == "off":
        out["reasons"].append("--embeddings off: FTS5 only")
        return out
    if release is None:
        out["reasons"].append("no release")
        return out
    missing = missing_modules()
    if missing:
        out["reasons"].append(
            "semantic extra missing (" + ", ".join(missing) + "): "
            "uv sync --locked --extra audit --extra semantic"
        )
        return out
    tried = []
    for path in candidates(release, model, target):
        if not path.is_dir():
            tried.append(f"{path}: no model folder")
            continue
        problems = compatibility(release, path)
        if not problems:
            from tools import verify_model
            from tools.vecstore import Space

            out.update(
                resolved="hybrid",
                model=str(path),
                space=Space(verify_model.manifest_for(path)).name,
            )
            out["reasons"].append(f"model {path} matches the vectors")
            return out
        tried.append(f"{path}: " + "; ".join(problems))
    out["reasons"] += tried or ["no local model"]
    out["reasons"].append("falling back to FTS5 (text search)")
    return out


def open_explorer(release, model, mode, target=None):
    """Explorer for CLI, web and MCP with the resolved mode: (explorer, resolution).

    A model that passes the checks but cannot be loaded (e.g. a damaged encoder.onnx)
    also falls back to FTS5 with the reason."""
    from tools.explorer import Explorer

    info = resolve(mode, release, model, target)
    if info["model"] is None:
        return Explorer(release), info
    try:
        return Explorer(release, Path(info["model"])), info
    except Exception as e:  # noqa: BLE001 - onnxruntime raises its own error types
        info.update(resolved="off", model=None)
        info["reasons"] += [
            f"model failed to load: {type(e).__name__}: {e}"[:500],
            "falling back to FTS5 (text search)",
        ]
        return Explorer(release), info
