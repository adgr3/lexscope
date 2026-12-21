"""Vectors of the sync overlay (beta.3 U09): semantic search over texts fetched by sync.

When the installation has semantic search chosen (setup --semantic small, the choice in
<target>/lexscope-config.json) and the local Ollama (loopback only, OLLAMA_HOST) serves
the model with the exact digest the installed base index expects, `sync --yes` embeds
the units of the active overlay generation into D/sync/gen-NNNN/<set>.sqlite, e.g.
qwen-small.sqlite, with the frozen preprocessing of the base index (qwen.unit_chunks:
1200-character windows every 1050 characters, '{eli} {label}' line, L2 norm, float16).
Nothing is downloaded: no model pull, no change to the user's Ollama, the base index is
only read.

The file is a step after the generation is active, so text search never waits for it.
It is resumable: every finished unit is committed with its chunks (table units), an
interrupted run leaves the finished units usable and the next `sync --yes` (also when
ELI has no changes) continues. Units whose embedded document is unchanged since an
earlier generation (same SHA-256 of '{eli} {label}' + normalised text) are copied from
that generation's file, so a new generation embeds only new or re-fetched texts. Every
generation keeps its own file, so rollback switches vectors and texts together and
pruning a generation removes its vectors.

Without semantic search, without Ollama, with another model digest or another
preprocessing the step is skipped with a reason (`vectors.state = skipped`) and sync
succeeds; readers then say that new texts are found by text search only.

Read side: OverlayVectors (tools/sync_read.SyncView.vector_index) scores the vectors of
finished units with the query vector of the base index (qwen_blocks.BlockIndex.query
extra=...), so one /api/embed per query serves both.
"""

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

FORMAT = "lexscope-sync-vectors-1"
BATCH = 8  # chunks per /api/embed call (tools.qwen.build default)
LOG_EVERY = 30.0  # seconds between progress lines

SKIP_PL = {
    "semantic_off": "wyszukiwanie semantyczne nie jest wybrane w tej instalacji "
    "(setup --semantic none)",
    "semantic_not_installed": "indeks semantyczny wydania bazowego nie jest "
    "zainstalowany (setup --semantic small)",
    "index_unreadable": "nie można odczytać indeksu semantycznego wydania bazowego",
    "preprocessing_differs": "indeks bazowy ma inny podział tekstu niż ta wersja "
    "programu",
    "unreachable": "lokalna Ollama nie odpowiada",
    "invalid_host": "OLLAMA_HOST nie wskazuje tego komputera (tylko 127.0.0.1)",
    "missing": "w lokalnej Ollamie nie ma modelu indeksu (LexScope go nie pobiera "
    "podczas sync)",
    "digest_mismatch": "model w lokalnej Ollamie ma inny digest niż indeks bazowy "
    "(LexScope nie podmienia Twojego modelu)",
    "ollama_error": "Ollama przerwała liczenie wektorów",
    "digest_changed": "model w Ollamie zmienił się w trakcie liczenia",
}


def now_iso():
    from tools.overlay import now_iso as stamp

    return stamp()


def file_for(gen_dir, set_name):
    return Path(gen_dir) / f"{set_name}.sqlite"


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def doc_sha(chunks):
    """SHA-256 of the documents one unit sends to the model (reuse key)."""
    h = hashlib.sha256()
    for pos, document in chunks:
        h.update(f"{pos}\x00{document}\x01".encode())
    return h.hexdigest()


def base_index(target):
    """(info, None) of the configured semantic set of installation target, or
    (None, reason). info: set name, folder, model {name, ollama_digest, dim}."""
    from tools import qwen_blocks, semantic

    choice = semantic.configured(target)
    if choice == "none":
        return None, "semantic_off"
    name = semantic.SETS[choice]
    folder = semantic.active_folder(target, name)
    if folder is None:
        return None, "semantic_not_installed"
    try:
        meta = qwen_blocks.load_meta(folder)
        model = {k: meta["model"][k] for k in ("name", "ollama_digest", "dim")}
    except (OSError, ValueError, KeyError, TypeError):
        return None, "index_unreadable"
    if meta.get("preprocessing") != qwen_blocks.PREPROCESSING:
        return None, "preprocessing_differs"
    return {"set": name, "folder": str(folder), "model": model}, None


def spec_of(units_sha, model):
    from tools import qwen_blocks

    return {
        "format": FORMAT,
        "units_sha256": units_sha,
        "model": model["name"],
        "ollama_digest": model["ollama_digest"],
        "dim": model["dim"],
        "preprocessing": qwen_blocks.PREPROCESSING,
    }


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS units(rid INTEGER PRIMARY KEY, sha TEXT NOT NULL,
  chunks INTEGER NOT NULL, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS units_sha ON units(sha);
CREATE TABLE IF NOT EXISTS vectors(rid INTEGER NOT NULL, pos INTEGER NOT NULL,
  v BLOB NOT NULL, PRIMARY KEY(rid, pos)) WITHOUT ROWID;
"""


def read_meta(db):
    try:
        return {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}
    except sqlite3.Error:
        return {}


def same_model(a, b):
    keys = ("format", "model", "ollama_digest", "dim", "preprocessing")
    return all(a.get(k) == b.get(k) for k in keys)


def donors(gen_dir, set_name, spec):
    """Earlier generation files of the same model and preprocessing, newest first."""
    from tools.overlay import GEN_RE

    out = []
    for other in sorted(Path(gen_dir).parent.iterdir(), reverse=True):
        path = file_for(other, set_name)
        if other == Path(gen_dir) or not GEN_RE.fullmatch(other.name):
            continue
        if not path.is_file():
            continue
        try:
            with closing(
                sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as db:
                if same_model(read_meta(db).get("spec") or {}, spec):
                    out.append(path)
        except sqlite3.Error:
            continue
    return out


class BaseDonor:
    """Vectors of the installed base index for overlay units whose embedded document
    equals a base unit of the same act and label (a re-fetched text keeps most of
    its units): copied instead of embedded. Only when the index is bound to the
    release read (units.sqlite SHA-256)."""

    def __init__(self, release, folder):
        import numpy as np

        self.db = sqlite3.connect(
            (Path(release) / "units.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
        meta = json.loads((Path(folder) / "index.json").read_text(encoding="utf-8"))
        dim = meta["model"]["dim"]
        self.keys = np.memmap(Path(folder) / "keys.i32", dtype="<i4", mode="r").reshape(
            -1, 2
        )
        self.first = np.asarray(self.keys[:, 0])
        self.matrix = np.memmap(
            Path(folder) / "vectors.f16", dtype="<f2", mode="r"
        ).reshape(-1, dim)

    def rows(self, rid, eli, label, sha, chunks):
        from tools import qwen

        for brid, body, flags in self.db.execute(
            "SELECT rowid,body,flags FROM units WHERE eli=? AND label=?", (eli, label)
        ):
            if doc_sha(qwen.unit_chunks(eli, label, body, flags)) != sha:
                continue
            lo = int(self.first.searchsorted(brid, "left"))
            hi = int(self.first.searchsorted(brid, "right"))
            if [int(p) for p in self.keys[lo:hi, 1]] == [p for p, _ in chunks]:
                return [
                    (rid, int(self.keys[i, 1]), self.matrix[i].astype("<f2").tobytes())
                    for i in range(lo, hi)
                ]
        return None

    def close(self):
        self.db.close()


def base_donor(target, info):
    """BaseDonor of the active release when its index belongs to it, else None."""
    from tools import overlay, semantic

    try:
        release = overlay.Store(target).base_dir()
        meta = json.loads(
            (Path(info["folder"]) / "index.json").read_text(encoding="utf-8")
        )
        if meta["units_sha256"] != semantic.units_sha_of(release):
            return None
        return BaseDonor(release, info["folder"])
    except (overlay.Problem, OSError, ValueError, KeyError, sqlite3.Error):
        return None


def build(
    gen_dir,
    info,
    log=print,
    embed=None,
    batch=BATCH,
    check=None,
    base=None,
    deadline=None,
):
    """Embed the units of one generation into <gen_dir>/<set>.sqlite (resumable).

    embed(texts) -> L2-normalised float32 rows (default: tools.qwen.embed through the
    local Ollama); check() -> model state dict (default: semantic.model_state). Returns
    counts; raises ValueError/OSError on model problems (the finished units stay).
    base: BaseDonor (vectors of unchanged base units are copied)."""
    import numpy as np

    from tools import qwen, semantic

    gen_dir = Path(gen_dir)
    model = info["model"]
    if embed is None:

        def embed(texts):
            return qwen.embed(model["name"], texts)

    if check is None:

        def check():
            return semantic.model_state(model)

    started = time.monotonic()
    units_db = gen_dir / "units.sqlite"
    path = file_for(gen_dir, info["set"])
    spec = spec_of(sha_file(units_db), model)
    if path.is_file():
        with closing(sqlite3.connect(path)) as db:
            if read_meta(db).get("spec") != spec:  # another model or another text
                db.close()
                path.unlink()
    with (
        closing(sqlite3.connect(path)) as db,
        closing(
            sqlite3.connect(units_db.resolve().as_uri() + "?mode=ro", uri=True)
        ) as src,
    ):
        # 2 kB rows stay in the leaf pages (smaller file than with 4 kB pages)
        db.execute("PRAGMA page_size=16384")
        db.executescript(SCHEMA_SQL)
        meta = read_meta(db)
        if not meta:
            with db:
                db.executemany(
                    "INSERT INTO meta VALUES(?,?)",
                    [
                        ("spec", json.dumps(spec)),
                        ("done", "false"),
                        ("created", json.dumps(now_iso())),
                    ],
                )
        total = src.execute("SELECT count(*) FROM units").fetchone()[0]
        if meta.get("done"):
            return {
                "units": total,
                "embedded": 0,
                "reused": 0,
                "from_base": 0,
                "chunks": 0,
                "seconds": 0.0,
                "already_complete": True,
            }
        with db:  # chunks of units interrupted half-way
            db.execute("DELETE FROM vectors WHERE rid NOT IN (SELECT rid FROM units)")
        finished = {r for (r,) in db.execute("SELECT rid FROM units")}
        donor_dbs = []
        for p in donors(gen_dir, info["set"], spec):
            donor_dbs.append(
                sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
            )
        counts = {"embedded": 0, "reused": 0, "from_base": 0, "chunks": 0}
        pending = []  # (rid, sha, [(pos, document)]) waiting for vectors
        queue = []  # (rid, pos, document) not yet sent
        got = {}  # rid -> {pos: vector bytes}
        last_log = time.monotonic()

        def save_unit(rid, sha, n, source, rows):
            db.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?,?)", rows)
            db.execute("INSERT INTO units VALUES(?,?,?,?)", (rid, sha, n, source))

        def save_reused(items):
            with db:
                for r, sha, n, source, rows in items:
                    save_unit(r, sha, n, source, rows)
            for *_, source, _ in items:
                counts["from_base" if source == "base" else "reused"] += 1

        def flush(force=False):
            nonlocal last_log
            while queue and (force or len(queue) >= batch):
                if deadline is not None and time.monotonic() > deadline:
                    raise OutOfTime()  # finished units are saved, the rest waits
                part, queue[:] = queue[:batch], queue[batch:]
                values = np.asarray(embed([d for _, _, d in part]), dtype=np.float32)
                if values.ndim != 2 or len(values) != len(part):
                    raise ValueError("Invalid embedding batch")
                if values.shape[1] != model["dim"]:
                    raise ValueError("Model dimension differs from the base index")
                for (rid, pos, _), v in zip(part, values, strict=True):
                    got.setdefault(rid, {})[pos] = v.astype("<f2").tobytes()
                counts["chunks"] += len(part)
                done = [p for p in pending if len(got.get(p[0], {})) == len(p[2])]
                if done:
                    with db:
                        for rid, sha, chunks in done:
                            rows = [(rid, pos, got[rid][pos]) for pos, _ in chunks]
                            save_unit(rid, sha, len(chunks), "embedded", rows)
                            del got[rid]
                            counts["embedded"] += 1
                    saved = {rid for rid, _, _ in done}
                    pending[:] = [p for p in pending if p[0] not in saved]
                if time.monotonic() - last_log > LOG_EVERY:
                    last_log = time.monotonic()
                    log(
                        f"Wektory nakładki: {len(finished) + counts['embedded'] + counts['reused'] + counts['from_base']}"
                        f"/{total} jednostek…"
                    )

        try:
            reuse_rows = []
            for rid, eli, label, body, flags in src.execute(
                "SELECT rowid,eli,label,body,flags FROM units ORDER BY rowid"
            ):
                if rid in finished:
                    continue
                chunks = qwen.unit_chunks(eli, label, body, flags)
                sha = doc_sha(chunks)
                copied = None
                for d in donor_dbs:
                    row = d.execute(
                        "SELECT rid,chunks FROM units WHERE sha=? LIMIT 1", (sha,)
                    ).fetchone()
                    if row and row[1] == len(chunks):
                        rows = d.execute(
                            "SELECT pos,v FROM vectors WHERE rid=? ORDER BY pos",
                            (row[0],),
                        ).fetchall()
                        if [p for p, _ in rows] == [p for p, _ in chunks]:
                            copied = [(rid, p, v) for p, v in rows]
                            break
                source = "copied"
                if copied is None and chunks and base is not None:
                    copied, source = base.rows(rid, eli, label, sha, chunks), "base"
                if copied is not None or not chunks:
                    reuse_rows.append(
                        (
                            rid,
                            sha,
                            len(chunks),
                            source if chunks else "empty",
                            copied or [],
                        )
                    )
                    if len(reuse_rows) >= 500:
                        save_reused(reuse_rows)
                        reuse_rows = []
                    continue
                pending.append((rid, sha, chunks))
                queue.extend((rid, pos, document) for pos, document in chunks)
                flush()
            if reuse_rows:
                save_reused(reuse_rows)
            flush(force=True)
        finally:
            for d in donor_dbs:
                d.close()
        have = db.execute("SELECT count(*) FROM units").fetchone()[0]
        if have != total:
            raise ValueError(f"Vectors for {have} of {total} units")
        state = check()
        if state.get("state") == "digest_mismatch":
            raise ModelChanged(state)  # vectors of two models: not kept
        if state.get("state") != "ok":
            raise OSError(f"model state {state.get('state')} after the last batch")
        with db:
            db.execute("UPDATE meta SET value='true' WHERE key='done'")
            db.execute(
                "INSERT OR REPLACE INTO meta VALUES('finished',?)",
                (json.dumps(now_iso()),),
            )
    counts.update(units=total, seconds=round(time.monotonic() - started, 1))
    return counts


class OutOfTime(Exception):
    """The time budget of this sync run is spent; finished units are saved."""


# Default time budget of the vectors step in one `sync --yes` (CPU-only machines need
# about 20-30 min for a first sync of a few weeks; the agent should not wait that long).
BUDGET_SECONDS = 240


class ModelChanged(ValueError):
    def __init__(self, state):
        super().__init__(f"model state {state.get('state')}")
        self.state = state


def plan(target):
    """What `sync --yes` will do about vectors (no embedding): state ready|skipped."""
    from tools import semantic

    info, reason = base_index(target)
    if info is None:
        return {"state": "skipped", "reason": reason, "message": skip_message(reason)}
    state = semantic.model_state(info["model"])
    if state["state"] != "ok":
        return {
            "state": "skipped",
            "reason": state["state"],
            "message": skip_message(state["state"], state),
        }
    return {
        "state": "ready",
        "set": info["set"],
        "model": info["model"]["name"],
        "server": state.get("server"),
    }


def skip_message(reason, state=None):
    why = SKIP_PL.get(reason, reason)
    if reason == "unreachable" and state and state.get("server"):
        why += f" ({state['server']})"
    return (
        f"wektory: pominięte, {why}. Nowe teksty z synchronizacji znajduje tylko "
        "wyszukiwanie tekstowe; po usunięciu przyczyny wystarczy ponownie uruchomić "
        "sync --yes (wektory policzy bez pobierania z ELI)."
    )


def ensure(target, log=print, embed=None, check=None, budget=BUDGET_SECONDS):
    """The vectors step of `sync --yes` for the active generation of target. Never
    raises for model problems: returns {state: complete|skipped|interrupted, ...}."""
    from tools import overlay, semantic

    store = overlay.Store(target)
    name = store.active_name()
    if name is None:
        return {
            "state": "none",
            "message": "Brak aktywnej generacji: nie ma czego indeksować.",
        }
    info, reason = base_index(target)
    if info is None:
        return {
            "state": "skipped",
            "reason": reason,
            "generation": name,
            "message": skip_message(reason),
        }
    state = check() if check else semantic.model_state(info["model"])
    if state["state"] != "ok":
        return {
            "state": "skipped",
            "reason": state["state"],
            "generation": name,
            "message": skip_message(state["state"], state),
        }
    gen_dir = store.dir / name
    log(f"Wektory nakładki {name} ({info['model']['name']} w lokalnej Ollamie)…")
    started = time.monotonic()
    donor = base_donor(target, info)
    try:
        deadline = None if budget is None else started + budget
        counts = build(
            gen_dir, info, log, embed, check=check, base=donor, deadline=deadline
        )
    except OutOfTime:
        done, total = progress(gen_dir, info["set"])
        return {
            "state": "partial",
            "generation": name,
            "units_with_vectors": done,
            "units": total,
            "seconds": round(time.monotonic() - started, 1),
            "budget_seconds": budget,
            "message": f"wektory: w limicie {round(budget / 60, 1)} min policzono {done} z "
            f"{total} jednostek; gotowe są używane, resztę policzy kolejne sync --yes "
            "ze zmianami albo sync --yes --vectors-minutes 60. Wyszukiwanie tekstowe obejmuje wszystkie nowe "
            "teksty już teraz.",
        }
    except KeyboardInterrupt:
        done, total = progress(gen_dir, info["set"])
        return {
            "state": "interrupted",
            "generation": name,
            "units_with_vectors": done,
            "units": total,
            "seconds": round(time.monotonic() - started, 1),
            "message": f"wektory: przerwano po {done} z {total} jednostek; gotowe są "
            "używane, resztę policzy kolejne sync --yes ze zmianami albo z --vectors-minutes 60.",
        }
    except ModelChanged as e:
        file_for(gen_dir, info["set"]).unlink(missing_ok=True)
        return {
            "state": "skipped",
            "reason": "digest_changed",
            "generation": name,
            "model_state": e.state.get("state"),
            "message": skip_message("digest_changed"),
        }
    except (OSError, ValueError, sqlite3.Error) as e:
        done, total = progress(gen_dir, info["set"])
        return {
            "state": "skipped",
            "reason": "ollama_error",
            "generation": name,
            "units_with_vectors": done,
            "units": total,
            "error": str(e)[:300],
            "message": skip_message("ollama_error")
            + f" Gotowe: {done} z {total} jednostek.",
        }
    finally:
        if donor is not None:
            donor.close()
    out = {
        "state": "complete",
        "generation": name,
        "set": info["set"],
        "model": info["model"]["name"],
        "file": str(file_for(gen_dir, info["set"])),
        **counts,
    }
    if counts.get("already_complete"):
        out["message"] = f"wektory: generacja {name} ma już komplet wektorów."
    else:
        out["message"] = (
            f"wektory: {counts['units']} jednostek nakładki ({counts['embedded']} "
            f"policzonych, {counts['reused']} z poprzedniej generacji, "
            f"{counts['from_base']} z indeksu bazowego (ten sam tekst), "
            f"{counts['chunks']} fragmentów) w {counts['seconds']} s."
        )
    return out


def status(target, generation):
    """Vectors of one generation for sync --status (files only, no model call)."""
    from tools import overlay

    gen_dir = overlay.Store(target).dir / generation
    info, reason = base_index(target)
    if info is None:
        return {
            "state": "off" if reason == "semantic_off" else "skipped",
            "reason": reason,
        }
    path = file_for(gen_dir, info["set"])
    done, total = progress(gen_dir, info["set"])
    complete = False
    if path.is_file():
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            complete = bool(read_meta(db).get("done"))
    return {
        "state": "complete" if complete else "partial" if done else "missing",
        "set": info["set"],
        "units": total,
        "units_with_vectors": done,
    }


def progress(gen_dir, set_name):
    """(units with vectors, units) of a generation."""
    path = file_for(gen_dir, set_name)
    with closing(
        sqlite3.connect(
            (Path(gen_dir) / "units.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
    ) as src:
        total = src.execute("SELECT count(*) FROM units").fetchone()[0]
    if not path.is_file():
        return 0, total
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        try:
            done = db.execute("SELECT count(*) FROM units").fetchone()[0]
        except sqlite3.Error:
            done = 0
    return done, total


# Read side -----------------------------------------------------------------------------


class OverlayVectors:
    """Vectors of finished units of one generation file, for BlockIndex.query extra.

    Bound to the generation's units.sqlite (SHA-256 in the spec). Reloaded when the
    file changes (a run finishing more units while a server is up)."""

    def __init__(self, path, units_sha):
        self.path = Path(path)
        self.units_sha = units_sha
        self.spec, self.done = self._meta()
        if (
            self.spec.get("format") != FORMAT
            or self.spec.get("units_sha256") != units_sha
        ):
            raise ValueError("overlay vectors belong to another text")
        self.name = self.spec["model"]
        self.hash = self.spec["ollama_digest"]
        self.dim = self.spec["dim"]
        self._stamp = None
        self.rids = self.offsets = self.matrix = None
        self.units = set()

    def _connect(self):
        return closing(
            sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
        )

    def _meta(self):
        with self._connect() as db:
            meta = read_meta(db)
        return meta.get("spec") or {}, bool(meta.get("done"))

    def _load(self):
        import numpy as np

        stat = self.path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        if stamp == self._stamp:
            return
        with self._connect() as db:
            self.done = bool(read_meta(db).get("done"))
            self.units = {r for (r,) in db.execute("SELECT rid FROM units")}
            rows = db.execute(
                "SELECT v.rid,v.pos,v.v FROM vectors v JOIN units u ON u.rid=v.rid"
                " ORDER BY v.rid,v.pos"
            ).fetchall()
        self.rids = np.asarray([r for r, _, _ in rows], dtype=np.int64)
        self.offsets = np.asarray([p for _, p, _ in rows], dtype=np.int64)
        self.matrix = (
            np.frombuffer(b"".join(v for _, _, v in rows), dtype="<f2").reshape(
                len(rows), self.dim
            )
            if rows
            else np.zeros((0, self.dim), dtype="<f2")
        )
        self._stamp = stamp

    def unit_rids(self):
        self._load()
        return set(self.units)

    def top(self, vector, k):
        """{rowid: (best chunk score, char offset)} of the k best units."""
        import numpy as np

        self._load()
        if not len(self.rids):
            return {}
        scores = self.matrix.astype(np.float32) @ np.asarray(vector, dtype=np.float32)
        best = {}
        for i in np.argsort(-scores, kind="stable"):
            rid = int(self.rids[i])
            if rid not in best:
                best[rid] = (float(scores[i]), int(self.offsets[i]))
                if len(best) == k:
                    break
        return best
