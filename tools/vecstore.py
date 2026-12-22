"""Content-addressed, incremental and crash-safe chunk vector indexes (C03, VECTORS.md).

Every chunk has a key computed only from what determines its vector: the model space
(model, revision, weights, chunk format, passage prefix) and the exact token sequence
fed to the encoder (prefix "passage: " + act title + label, cut to 88 tokens, then one
window of the whitespace-normalised body). Rowids, fragment IDs, file hashes and build
order never enter a key, so a build for a changed units.sqlite reuses every vector whose
key is already known and embeds only the rest.

Layout of a release:
  vectors/manifest.json, vectors/000000000.npz ...  legacy index (still readable)
  vectors/<space>/manifest.json                    index of one model space, written last
  vectors/<space>/g-<generation>/*.npz, keys.npy   its data (or ../NNN.npz when adopted)
  vectors/<space>/journal.bin                      append-only store of new embeddings

python -m tools.vecstore adopt RELEASE --model data/models/mmlw   # keys, no embedding
python -m tools.vecstore plan RELEASE --model M [--reuse OTHER]    # what a build embeds
python -m tools.vecstore check RELEASE --model M                   # file hashes
GPU build: data/embed-env/bin/python -m tools.vectors RELEASE --model M --device cuda
Needs numpy and tokenizers only (semantic extra), never torch.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import struct
import sys
import time
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

from tools import winfs

LAYOUT = "lexscope-vectors-2"
KEY_RECIPE = "chunk-key-v1"
KEY_BYTES = 16
BLOCK = 4096
# Chunk formats: body windows of `window` tokens every `stride` tokens, prefix of at most
# `prefix_tokens` tokens, pooled and normalised as named, stored as dtype.
FORMATS = {
    "cls-v1-416-32": {
        "window": 416,
        "stride": 384,
        "prefix_tokens": 88,
        "pooling": "cls",
        "normalize": True,
        "dtype": "float16",
    },
}
JOURNAL_MAGIC = b"LXVJ0001"
JOURNAL_HEAD = struct.Struct("<8s32sI")  # magic, space hash, dim
RECORD = struct.Struct("<4sI32s")  # magic, chunk count, SHA-256 of the payload
RECORD_MAGIC = b"LXVR"


def _never(*_):
    return None


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ro(file):
    return sqlite3.connect(Path(file).resolve().as_uri() + "?mode=ro", uri=True)


def weights_digest(manifest):
    files = manifest["files"]
    if "model.safetensors" in files:
        return files["model.safetensors"]["sha256"]
    shards = {
        name: spec["sha256"]
        for name, spec in files.items()
        if name.endswith(".safetensors")
    }
    if not shards:
        raise ValueError("Model manifest lists no weights")
    return hashlib.sha256(canonical(shards).encode()).hexdigest()


class Space:
    """One model space: identity, directory name and the key function."""

    def __init__(self, manifest):
        emb = manifest["embedding"]
        fmt = emb["vectors_format"]
        if fmt not in FORMATS:
            raise ValueError(f"Unknown vector format {fmt!r}")
        params = FORMATS[fmt]
        if emb.get("pooling", params["pooling"]) != params["pooling"] or bool(
            emb.get("normalize", True)
        ) != bool(params["normalize"]):
            raise ValueError(f"Model manifest disagrees with format {fmt!r}")
        self.manifest = manifest
        self.identity = {
            "recipe": KEY_RECIPE,
            "model": manifest["model"],
            "revision": manifest["revision"],
            "weights": weights_digest(manifest),
            "format": fmt,
            **params,
            "dim": emb["dim"],
            "passage_prefix": emb["passage_prefix"],
        }
        self.hash = hashlib.sha256(canonical(self.identity).encode()).hexdigest()
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", manifest["model"].replace("/", "--"))
        self.name = f"{safe}--{manifest['revision'][:12]}--{fmt}"
        self.dim = emb["dim"]
        self.params = params
        self.special = emb["special_ids"]
        self._base = hashlib.sha256(
            KEY_RECIPE.encode() + b"\n" + canonical(self.identity).encode() + b"\n"
        )

    def key(self, seq):
        """16-byte key of one token sequence (ids as little-endian uint32)."""
        import numpy as np

        h = self._base.copy()
        h.update(np.asarray(seq, dtype="<u4").tobytes())
        return h.digest()[:KEY_BYTES]

    def tag(self):
        """Fields that tools.verify_model.check_identity compares, plus the space."""
        files = self.manifest["files"]
        return {
            "model": self.identity["model"],
            "revision": self.identity["revision"],
            "format": self.identity["format"],
            "block": BLOCK,
            "dim": self.dim,
            "weights": self.identity["weights"],
            "tokenizer": files["tokenizer.json"]["sha256"],
            "layout": LAYOUT,
            "key_recipe": KEY_RECIPE,
            "space": self.hash,
            "space_name": self.name,
            "identity": self.identity,
        }


class Chunker:
    """Token sequences of the chunk format; same as tools.vectors.Encoder.chunks did."""

    def __init__(self, tokenizer, space):
        if isinstance(tokenizer, (str, Path)):
            from tokenizers import Tokenizer

            tokenizer = Tokenizer.from_file(str(tokenizer))
        tokenizer.no_truncation()
        tokenizer.no_padding()
        self.tok = tokenizer
        self.space = space
        p = space.params
        self.window, self.stride, self.cut = (
            p["window"],
            p["stride"],
            p["prefix_tokens"],
        )
        self.cls, self.sep = space.special["cls"], space.special["sep"]
        self.prefix = space.identity["passage_prefix"]

    def chunks(self, rows):
        """(rowid, token_offset, sequence) for rows of (rowid, title, label, body)."""
        rows = list(rows)
        heads = self.tok.encode_batch(
            [self.prefix + title + " " + label + " " for _, title, label, _ in rows],
            add_special_tokens=False,
        )
        bodies = self.tok.encode_batch(
            [" ".join(body.split()) for *_, body in rows], add_special_tokens=False
        )
        for (rid, *_), head, body in zip(rows, heads, bodies, strict=True):
            prefix, ids = head.ids[: self.cut], body.ids
            for start in range(0, max(1, len(ids)), self.stride):
                yield (
                    rid,
                    start,
                    [self.cls, *prefix, *ids[start : start + self.window], self.sep],
                )
                if start + self.window >= len(ids):
                    break


def release_blocks(root, chunker):
    """Per block of BLOCK rowids: (first, rows, offsets, keys, sequences) in index order
    (chunks sorted by sequence length, stable, as the legacy builder stored them)."""
    import numpy as np

    root = Path(root)
    with (
        closing(ro(root / "units.sqlite")) as db,
        closing(ro(root / "acts.sqlite")) as law,
    ):
        titles = dict(law.execute("SELECT eli,title FROM acts"))
        size = db.execute("SELECT max(rowid) FROM units").fetchone()[0] or 0
        for first in range(0, size, BLOCK):
            rows = [
                (rid, titles[eli], label, body)
                for rid, eli, label, body in db.execute(
                    "SELECT rowid,eli,label,body FROM units WHERE rowid>? AND rowid<=? ORDER BY rowid",
                    (first, first + BLOCK),
                )
            ]
            chunks = sorted(chunker.chunks(rows), key=lambda x: len(x[2]))
            yield (
                first,
                np.array([r for r, _, _ in chunks], dtype=np.int32),
                np.array([s for _, s, _ in chunks], dtype=np.int32),
                np.frombuffer(
                    b"".join(chunker.space.key(q) for _, _, q in chunks), dtype=np.uint8
                ).reshape(-1, KEY_BYTES),
                [q for _, _, q in chunks],
            )


# Reading indexes ---------------------------------------------------------------------


class Index:
    """A vector index of one release: manifest (tag) and block files in order."""

    def __init__(self, directory, tag, blocks, keys=None, layout="legacy"):
        self.dir, self.tag, self.blocks, self.keys, self.layout = (
            directory,
            tag,
            blocks,
            keys,
            layout,
        )


def _inside(base, path):
    path = path.resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError(f"Vector index refers outside its directory: {path}")
    return path


def space_dir(root, space):
    return Path(root) / "vectors" / space.name


def read_space(directory, space=None):
    """The committed index of one space directory, checked for consistency (cheap)."""
    directory = Path(directory)
    path = directory / "manifest.json"
    if not path.is_file():
        return None
    try:
        tag = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"Inconsistent vector index manifest {path}: {e}") from e
    if tag.get("layout") != LAYOUT:
        raise ValueError(f"Unknown vector index layout in {path}")
    if space is not None and tag.get("space") != space.hash:
        raise ValueError(
            f"Model does not match the vector index in {directory}: space "
            f"{tag.get('space', '')[:12]} is not {space.hash[:12]} (different model space)"
        )
    base = directory.parent
    blocks, total = [], 0
    for entry in tag["blocks"]:
        file = _inside(base, directory / entry["file"])
        if not file.is_file() or file.stat().st_size != entry["bytes"]:
            raise ValueError(f"Inconsistent vector index: {file} missing or resized")
        blocks.append((file, entry["first"], entry["chunks"]))
        total += entry["chunks"]
    keys = _inside(base, directory / tag["keys"]["file"])
    if not keys.is_file() or keys.stat().st_size != tag["keys"]["bytes"]:
        raise ValueError(f"Inconsistent vector index: {keys} missing or resized")
    if total != tag["chunks"]:
        raise ValueError("Inconsistent vector index: block counts differ from manifest")
    return Index(directory, tag, blocks, keys, LAYOUT)


def open_index(root, manifest):
    """Index of this model for a release: its own space directory, else the legacy one.

    Raises ValueError when there is none or it is inconsistent. Model identity of a
    legacy index is checked by the caller (tools.verify_model.require_compatible)."""
    root = Path(root)
    space = Space(manifest)
    index = read_space(space_dir(root, space), space)
    if index:
        return index
    legacy = root / "vectors" / "manifest.json"
    if not legacy.is_file():
        raise ValueError("This release has no vector index. Search without --model.")
    tag = json.loads(legacy.read_text(encoding="utf-8"))
    with closing(ro(root / "units.sqlite")) as db:
        size = db.execute("SELECT max(rowid) FROM units").fetchone()[0] or 0
    # Files are checked when loaded, after the caller has compared model identity.
    step = tag.get("block", BLOCK)
    blocks = [
        (root / "vectors" / f"{i:09d}.npz", i, None) for i in range(0, size, step)
    ]
    return Index(root / "vectors", tag, blocks)


def check_index(index):
    """Problems found by hashing every file of a space index against its manifest."""
    if index.layout != LAYOUT:
        return []
    problems = []
    for entry, (file, *_) in zip(index.tag["blocks"], index.blocks, strict=True):
        if digest(file) != entry["sha256"]:
            problems.append(f"SHA-256 mismatch: {file}")
    if digest(index.keys) != index.tag["keys"]["sha256"]:
        problems.append(f"SHA-256 mismatch: {index.keys}")
    return problems


def load_store(index):
    """(keys, vectors) of a space index, after checking every file hash."""
    import numpy as np

    if index.layout != LAYOUT:
        raise ValueError(
            f"{index.dir} has no chunk keys. Run python -m tools.vecstore adopt first."
        )
    problems = check_index(index)
    if problems:
        raise ValueError("Corrupt vector index: " + "; ".join(problems))
    keys = np.load(index.keys)
    parts = []
    for file, _, n in index.blocks:
        with np.load(file) as z:
            if len(z["v"]) != n:
                raise ValueError(f"Inconsistent vector index: {file}")
            parts.append(z["v"])
    vectors = (
        np.concatenate(parts)
        if parts
        else np.empty((0, index.tag["dim"]), dtype=np.float16)
    )
    if keys.shape != (len(vectors), KEY_BYTES):
        raise ValueError(f"Inconsistent vector index: keys of {index.dir}")
    return keys, vectors


def source_index(path, space):
    """Space index to reuse from a release folder, a vectors folder or a space folder."""
    path = Path(path)
    for candidate in (
        path / "vectors" / space.name,
        path / space.name,
        path,
    ):
        if (candidate / "manifest.json").is_file() and candidate.name == space.name:
            return read_space(candidate, space)
    others = [p.parent.name for p in path.glob("vectors/*/manifest.json")]
    if others:
        raise ValueError(
            f"{path} has vectors only for other model spaces ({', '.join(others)}); "
            "vectors of different models are never mixed"
        )
    raise ValueError(
        f"{path} has no keyed index for {space.name}. Run python -m tools.vecstore adopt."
    )


# Journal of new embeddings ------------------------------------------------------------


class Journal:
    """Append-only, checksummed batches of (key, vector) for one model space.

    A torn or corrupt tail (crash during a write) is detected and cut off on open."""

    def __init__(self, path, space, readonly=False):
        import numpy as np

        self.path, self.space, self.readonly = Path(path), space, readonly
        self.dim = space.dim
        self.index = {}
        self.parts = []
        self.discarded = 0
        self.vectors = np.empty((0, self.dim), dtype=np.float16)
        head = JOURNAL_HEAD.pack(JOURNAL_MAGIC, bytes.fromhex(space.hash), self.dim)
        if not self.path.exists():
            if readonly:
                return
            with self.path.open("wb") as f:
                f.write(head)
                f.flush()
                os.fsync(f.fileno())
            _sync_dir(self.path.parent)
        data = self.path.read_bytes()
        if len(data) < JOURNAL_HEAD.size and not readonly:
            data = head  # torn header of a new journal
            self._truncate(0, head)
        if data[: JOURNAL_HEAD.size] != head:
            raise ValueError(
                f"{self.path} belongs to a different model space; vectors are never mixed"
            )
        pos, size = JOURNAL_HEAD.size, len(data)
        while pos + RECORD.size <= size:
            magic, n, check = RECORD.unpack_from(data, pos)
            end = pos + RECORD.size + n * (KEY_BYTES + 2 * self.dim)
            payload = data[pos + RECORD.size : end]
            if magic != RECORD_MAGIC or end > size:
                break
            if hashlib.sha256(payload).digest() != check:
                break
            keys = np.frombuffer(payload[: n * KEY_BYTES], dtype=np.uint8).reshape(
                n, KEY_BYTES
            )
            vectors = np.frombuffer(payload[n * KEY_BYTES :], dtype="<f2").reshape(
                n, self.dim
            )
            self._add(keys, vectors)
            pos = end
        self.discarded = size - pos
        if self.discarded and not readonly:
            self._truncate(pos)

    def _truncate(self, pos, head=None):
        with self.path.open("r+b") as f:
            f.truncate(pos)
            if head:
                f.write(head)
            f.flush()
            os.fsync(f.fileno())

    def _add(self, keys, vectors):
        start = sum(len(p) for p in self.parts)
        self.parts.append(vectors)
        for j, k in enumerate(keys):
            self.index.setdefault(k.tobytes(), start + j)
        self.vectors = None

    def array(self):
        import numpy as np

        if self.vectors is None:
            self.vectors = np.concatenate(self.parts)
        return self.vectors

    def append(self, keys, vectors, fault=_never):
        import numpy as np

        keys = np.ascontiguousarray(keys, dtype=np.uint8)
        vectors = np.ascontiguousarray(vectors, dtype="<f2")
        payload = keys.tobytes() + vectors.tobytes()
        record = (
            RECORD.pack(RECORD_MAGIC, len(keys), hashlib.sha256(payload).digest())
            + payload
        )
        with self.path.open("ab") as f:
            f.write(record[: len(record) // 2])
            f.flush()
            fault("journal-write")
            f.write(record[len(record) // 2 :])
            f.flush()
            os.fsync(f.fileno())
        self._add(keys, vectors)


# Writing -------------------------------------------------------------------------------


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _replace(tmp, path):
    winfs.replace(tmp, path)
    _sync_dir(path.parent)


def write_npz(path, arrays):
    """Deterministic, uncompressed npz (fixed zip timestamps), atomically. -> (bytes, sha)"""
    import numpy as np

    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as f:
        with zipfile.ZipFile(f, "w", zipfile.ZIP_STORED) as z:
            for name, array in arrays.items():
                info = zipfile.ZipInfo(name + ".npy", date_time=(1980, 1, 1, 0, 0, 0))
                with z.open(info, "w", force_zip64=True) as out:
                    np.lib.format.write_array(
                        out, np.ascontiguousarray(array), allow_pickle=False
                    )
        f.flush()
        os.fsync(f.fileno())
    _replace(tmp, path)
    return path.stat().st_size, digest(path)


def write_npy(path, array):
    import numpy as np

    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("wb") as f:
        np.lib.format.write_array(f, np.ascontiguousarray(array), allow_pickle=False)
        f.flush()
        os.fsync(f.fileno())
    _replace(tmp, path)
    return path.stat().st_size, digest(path)


def generation(space, units, titles, blocks):
    h = hashlib.sha256(f"{space.hash}\n{units}\n{titles}\n".encode())
    for first, rows, offsets, keys in blocks:
        h.update(f"{first}:{len(rows)}\n".encode())
        h.update(rows.astype("<i4").tobytes())
        h.update(offsets.astype("<i4").tobytes())
        h.update(keys.tobytes())
    return h.hexdigest()[:20]


def commit(target, space, units, titles, gen, entries, keys, fault=_never):
    """Write keys, then the manifest last: tmp file, fsync, atomic rename."""
    folder = target / f"g-{gen}"
    folder.mkdir(exist_ok=True)
    size, sha = write_npy(folder / "keys.npy", keys)
    tag = {
        **space.tag(),
        "units": units,
        "titles": titles,
        "generation": gen,
        "chunks": sum(e["chunks"] for e in entries),
        "unique_keys": len({k.tobytes() for k in keys}),
        "blocks": entries,
        "keys": {"file": f"g-{gen}/keys.npy", "bytes": size, "sha256": sha},
    }
    fault("blocks")
    tmp = target / "manifest.json.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        f.write(json.dumps(tag, indent=1))
        f.flush()
        os.fsync(f.fileno())
    fault("manifest-tmp")
    _replace(tmp, target / "manifest.json")
    fault("committed")
    return tag


@contextmanager
def locked(folder):
    import fcntl

    with (folder / ".lock").open("a", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise ValueError(f"Another vector build is running in {folder}") from e
        yield


def _valid(vectors, n, dim):
    import numpy as np

    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.shape != (n, dim) or not np.isfinite(vectors).all():
        raise ValueError(f"Embedder returned {vectors.shape}, expected {(n, dim)}")
    norms = np.linalg.norm(vectors, axis=1)
    if n and np.abs(norms - 1).max() > 1e-2:
        raise ValueError("Embedder returned vectors that are not L2-normalised")
    return vectors.astype(np.float16)


def build(
    root,
    manifest,
    tokenizer,
    embed=None,
    reuse=(),
    batch=64,
    fault=_never,
    log=print,
):
    """Incremental build of vectors/<space> for a release; embed=None only plans.

    embed(list of token id lists) -> float32 array (n, dim), L2-normalised.
    Sources of known vectors: the release's own committed index of this space, every
    reuse path (same space only) and the journal of earlier, interrupted builds."""
    import numpy as np

    root = Path(root)
    space = Space(manifest)
    target = space_dir(root, space)
    stats = {"space": space.name}
    if embed is not None:
        target.mkdir(parents=True, exist_ok=True)
    with locked(target) if embed is not None else _nolock():
        current = read_space(target, space)
        stores = []
        for index in ([current] if current else []) + [
            source_index(p, space) for p in reuse
        ]:
            stores.append(load_store(index))
        known = {}
        for si, (keys, _) in enumerate(stores):
            for j, k in enumerate(keys):
                known.setdefault(k.tobytes(), (si, j))
        journal_path = target / "journal.bin"
        journal = Journal(journal_path, space, readonly=embed is None)
        stats["journal_discarded_bytes"] = journal.discarded
        units, titles = digest(root / "units.sqlite"), digest(root / "acts.sqlite")
        chunker = Chunker(tokenizer, space)
        blocks, pending = [], {}
        for first, rows, offsets, keys, seqs in release_blocks(root, chunker):
            blocks.append((first, rows, offsets, keys))
            for k, q in zip(keys, seqs, strict=True):
                k = k.tobytes()
                if k not in known and k not in pending:
                    pending[k] = np.asarray(q, dtype=np.int32)
        total = sum(len(b[1]) for b in blocks)
        order = sorted(pending, key=lambda k: (len(pending[k]), k))
        stats.update(
            chunks=total,
            unique_keys=len({k.tobytes() for b in blocks for k in b[3]}),
            reused_from_index=sum(k.tobytes() in known for b in blocks for k in b[3]),
            missing_keys=len(order),
            missing_in_journal=sum(k in journal.index for k in order),
        )
        if embed is None:
            return stats
        started, embedded, calls = time.monotonic(), 0, 0
        for b in range(0, len(order), batch):
            need = [k for k in order[b : b + batch] if k not in journal.index]
            if not need:
                continue
            vectors = _valid(
                embed([pending[k].tolist() for k in need]), len(need), space.dim
            )
            journal.append(
                np.frombuffer(b"".join(need), dtype=np.uint8).reshape(-1, KEY_BYTES),
                vectors,
                fault,
            )
            embedded += len(need)
            calls += 1
            fault("batch", b // batch)
            if calls % 50 == 0:
                log(f"embedded {embedded} of {len(order)} missing", flush=True)
        stats.update(
            embedded=embedded,
            embed_seconds=round(time.monotonic() - started, 2),
            from_journal=len(order) - embedded,
        )
        gen = generation(space, units, titles, blocks)
        stats["generation"] = gen
        if current and current.tag["generation"] == gen:
            stats["written"] = False
            log(f"up to date: {space.name} g-{gen}", flush=True)
            return stats
        folder = target / f"g-{gen}"
        folder.mkdir(exist_ok=True)
        jvec = journal.array() if journal.parts else None
        entries, all_keys = [], []
        for i, (first, rows, offsets, keys) in enumerate(blocks):
            out = np.empty((len(keys), space.dim), dtype=np.float16)
            for j, k in enumerate(keys):
                k = k.tobytes()
                if k in known:
                    si, row = known[k]
                    out[j] = stores[si][1][row]
                else:
                    out[j] = jvec[journal.index[k]]
            name = f"{first:09d}.npz"
            size, sha = write_npz(
                folder / name, {"row": rows, "offset": offsets, "v": out}
            )
            entries.append(
                {
                    "file": f"g-{gen}/{name}",
                    "first": first,
                    "chunks": len(rows),
                    "bytes": size,
                    "sha256": sha,
                }
            )
            all_keys.append(keys)
            fault("block", i)
        keys = (
            np.concatenate(all_keys)
            if all_keys
            else np.empty((0, KEY_BYTES), dtype=np.uint8)
        )
        commit(target, space, units, titles, gen, entries, keys, fault)
        stats["written"] = True
        log(f"committed {space.name} g-{gen}: {canonical(stats)}", flush=True)
        return stats


@contextmanager
def _nolock():
    yield


def adopt(root, manifest, tokenizer, fault=_never, log=print):
    """Keys for a legacy vectors/ index without embedding anything.

    Recomputes the chunking from units.sqlite and requires that every block has exactly
    the stored rows and token offsets in the stored order. Writes only vectors/<space>/
    (keys.npy and a manifest naming the existing ../NNN.npz files)."""
    from tools.verify_model import check_identity

    root = Path(root)
    space = Space(manifest)
    legacy = json.loads(
        (root / "vectors" / "manifest.json").read_text(encoding="utf-8")
    )
    problems = check_identity(legacy, manifest)
    if problems:
        raise ValueError("Legacy index is another model space: " + "; ".join(problems))
    units, titles = digest(root / "units.sqlite"), digest(root / "acts.sqlite")
    if (legacy["units"], legacy["titles"]) != (units, titles):
        raise ValueError("Legacy index was built for other units.sqlite or acts.sqlite")
    import numpy as np

    target = space_dir(root, space)
    target.mkdir(parents=True, exist_ok=True)
    with locked(target):
        blocks, entries = [], []
        for first, rows, offsets, keys, _ in release_blocks(
            root, Chunker(tokenizer, space)
        ):
            file = root / "vectors" / f"{first:09d}.npz"
            with np.load(file) as z:
                same = (
                    np.array_equal(z["row"], rows)
                    and np.array_equal(z["offset"], offsets)
                    and z["v"].shape == (len(rows), space.dim)
                )
            if not same:
                raise ValueError(
                    f"Chunking differs from the stored index in {file.name}"
                )
            blocks.append((first, rows, offsets, keys))
            entries.append(
                {
                    "file": f"../{file.name}",
                    "first": first,
                    "chunks": len(rows),
                    "bytes": file.stat().st_size,
                    "sha256": digest(file),
                }
            )
        gen = generation(space, units, titles, blocks)
        current = read_space(target, space)
        if current and current.tag["generation"] == gen:
            log(f"up to date: {space.name} g-{gen}")
            return current.tag
        keys = np.concatenate([b[3] for b in blocks])
        tag = commit(target, space, units, titles, gen, entries, keys, fault)
        log(
            f"adopted {tag['chunks']} chunks ({tag['unique_keys']} distinct keys) "
            f"into {target}/manifest.json"
        )
        return tag


def main(argv=None):
    os.environ.setdefault("RAYON_NUM_THREADS", "6")
    from tools.verify_model import manifest_for

    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("command", choices=("adopt", "plan", "check"))
    p.add_argument("root", type=Path)
    p.add_argument("--model", type=Path, default=Path("data/models/mmlw"))
    p.add_argument("--reuse", type=Path, action="append", default=[])
    a = p.parse_args(argv)
    manifest = manifest_for(a.model)
    tokenizer = a.model / "tokenizer.json"
    if a.command == "adopt":
        adopt(a.root, manifest, tokenizer)
    elif a.command == "plan":
        print(canonical(build(a.root, manifest, tokenizer, None, a.reuse)))
    else:
        index = open_index(a.root, manifest)
        problems = check_index(index) if index.layout == LAYOUT else ["legacy layout"]
        print(index.dir, index.tag.get("generation"), problems or "OK")
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
