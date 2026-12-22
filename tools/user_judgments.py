"""Search index and vectors over the user's own judgment directories (N09, JUDGMENTS.md).

    python lexscope.py judgments index  --target DIR [--release R] [--estimate]
    python lexscope.py judgments embed  --target DIR --model M [--estimate]
    python lexscope.py judgments search --target DIR "query" [--court SA --kind wyrok]
    python lexscope.py judgments get    --target DIR judgment:<source>:<source_id>
    python lexscope.py judgments status --target DIR

`index judgments` and `embed judgments` are accepted as aliases. The top-level `index`
(law sample snapshot) is a different command and is never called from here.

Input: the per-source directories written by `sync judgments` (tools/judgment_sources.py),
read with mode=ro. Output: only DIR/_index/, outside any acts release or package:

    manifest.json        scheme, complete flag, inputs per source, counts of the last run
    meta.sqlite          the docs/sigs/shards/info tables of tools/judgments_index.py, so
                         its Index class (ranking, filters, signatures) reads this index,
                         plus entries (stable numbers, checksums, sections) and removals
    fts/<source>.sqlite  one FTS5 shard per source (detail=full, contentless_delete=1, so a
                         single record can be replaced or removed)
    links.sqlite         judgment -> provision links (tools/judgment_links.py schema) for
                         the release given with --release, with confidence and version flags
    vectors/<space>/     journal.bin (content-addressed vectors, tools/vecstore.Journal),
                         chunks.sqlite (document -> chunk keys) and manifest.json

Incremental: a record whose checksum is unchanged is skipped; a changed one is replaced in
FTS, metadata, signatures and links; a tombstoned or vanished one is removed from all of
them. Batches are transactions over the attached files, so an interruption loses at most
the current batch and the same command resumes. Vectors are keyed by the exact token
sequence (tools/vecstore.Space.key): unchanged chunks are reused, removed documents drop
their keys and vectors no document uses any more are compacted out of the journal.

Measured on fictitious, generated data only; says nothing about real corpora.
"""

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

from tools import winfs
from tools.ids import PATTERNS, judgment_id
from tools.judgment_identity import split_signatures
from tools.judgment_sources import Refused, check_target, load_registry
from tools.judgment_text import public_url
from tools.judgments_index import (
    KIND_LABEL,
    META_INDEXES,
    META_SCHEMA,
    court_key,
    court_name,
    court_type,
    date_check,
    fts_text,
    kind_norm,
)

SCHEME = "lexscope-user-judgments-index-1"
INDEX_DIR = "_index"
EXIT = {"ok": 0, "error": 1, "refused": 2}
BATCH = 200
HINT = (
    "Moduł orzeczeń nie jest zainstalowany w {root}. Orzeczenia są opcjonalne: "
    "python lexscope.py sync judgments --source <źródło> --target <katalog> --plan, "
    "potem sync bez --plan i python lexscope.py judgments index --target <katalog> "
    "(JUDGMENTS.md). Akty, znaleziska i pozostałe narzędzia działają bez tego modułu."
)
EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL, source_id TEXT NOT NULL, checksum TEXT, text_sha256 TEXT,
  text_bytes INTEGER, indexed INTEGER, sections TEXT, section_rule TEXT, indexed_at TEXT,
  UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS removals(source TEXT, source_id TEXT, id INTEGER,
  reason TEXT, at TEXT);
"""
SHARD_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS idx USING fts5(head, body, content='',
  contentless_delete=1, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY, date TEXT, court_type TEXT,
  court_key TEXT, kind TEXT, source TEXT, cluster INTEGER);
CREATE TABLE IF NOT EXISTS progress(first_id INTEGER, last_id INTEGER, indexed INTEGER,
  bytes INTEGER);
"""
CHUNKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(doc INTEGER PRIMARY KEY, text_sha256 TEXT, head TEXT,
  chunks INTEGER);
CREATE TABLE IF NOT EXISTS chunks(doc INTEGER NOT NULL, n INTEGER NOT NULL,
  section TEXT NOT NULL, token_offset INTEGER NOT NULL, key BLOB NOT NULL,
  PRIMARY KEY(doc, n));
CREATE INDEX IF NOT EXISTS chunks_key ON chunks(key);
"""


class NotInstalled(Refused):
    """No usable index under the given root: the optional module is not installed."""

    def __init__(self, root, why=None):
        super().__init__(HINT.format(root=root) + (f" ({why})" if why else ""))
        self.root = root


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def _write_json(path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    winfs.replace(tmp, path)


def _read_json(path):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _dir_bytes(path):
    return sum(p.stat().st_size for p in Path(path).rglob("*") if p.is_file())


# --------------------------------------------------------------------------- kinds


SECTION_HEADING = re.compile(
    r"(?im)^[^\S\n]*u[^\S\n]*z[^\S\n]*a[^\S\n]*s[^\S\n]*a[^\S\n]*d[^\S\n]*n[^\S\n]*"
    r"i[^\S\n]*e[^\S\n]*n[^\S\n]*i[^\S\n]*e[^\S\n]*$"
)


def document_kind(source, kind):
    """wyrok, postanowienie, uzasadnienie, ... from the stored kind; else 'unknown'."""
    found = kind_norm(source, kind)
    if found == "unknown" and (kind or "").strip().lower().startswith("uzasadnienie"):
        return "uzasadnienie"
    return found


def sections(text, kind):
    """([{kind, start, end}], rule). Only an explicit heading line UZASADNIENIE splits the
    operative part (sentencja) from the justification; a document stored as an
    uzasadnienie is one section; anything else is one 'unknown' section. No guessing."""
    m = SECTION_HEADING.search(text)
    if m:
        p = m.start()
        if text[:p].strip():
            return [
                {"kind": "sentencja", "start": 0, "end": p},
                {"kind": "uzasadnienie", "start": p, "end": len(text)},
            ], "heading"
        return [{"kind": "uzasadnienie", "start": 0, "end": len(text)}], "heading"
    if kind == "uzasadnienie":
        return [{"kind": "uzasadnienie", "start": 0, "end": len(text)}], "document_kind"
    return [{"kind": "unknown", "start": 0, "end": len(text)}], "none"


# --------------------------------------------------------------------------- inputs


def index_dir(target):
    return Path(target) / INDEX_DIR


def source_dirs(target):
    """[(source id, directory)] of registered sources with a segment, sorted."""
    out = []
    for sid in sorted(load_registry()["sources"]):
        d = Path(target) / sid
        if (d / "segment.sqlite").is_file():
            out.append((sid, d))
    return out


def _segment_docs(d, only=None):
    with closing(ro(d / "segment.sqlite")) as db:
        rows = db.execute(
            """SELECT id,source,source_id,signature,decision_date,court,kind,checksum,
            text_bytes FROM documents ORDER BY id"""
        ).fetchall()
        has = db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='tombstones'"
        ).fetchone()
        tomb = (
            {r[0] for r in db.execute("SELECT source_id FROM tombstones")}
            if has
            else set()
        )
    if only is not None:
        rows = [r for r in rows if (r[1], r[2]) in only]
    return rows, tomb


def _segment_text(db, seg_id):
    row = db.execute("SELECT body FROM texts WHERE id=?", (seg_id,)).fetchone()
    return row[0] if row and row[0] else ""


def inputs(target):
    """Per source: segment SHA-256, documents, text bytes, tombstones (read-only)."""
    found = {}
    for sid, d in source_dirs(target):
        path = d / "segment.sqlite"
        with open(path, "rb") as f:
            sha = hashlib.file_digest(f, "sha256").hexdigest()
        with closing(ro(path)) as db:
            n, size = db.execute(
                "SELECT count(*), coalesce(sum(text_bytes),0) FROM documents"
            ).fetchone()
            has = db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='tombstones'"
            ).fetchone()
            tomb = (
                db.execute("SELECT count(*) FROM tombstones").fetchone()[0]
                if has
                else 0
            )
        found[sid] = {
            "segment_sha256": sha,
            "documents": n,
            "text_bytes": size,
            "tombstones": tomb,
        }
    return found


# --------------------------------------------------------------------------- index


def _open_meta(out):
    path = out / "meta.sqlite"
    new = not path.exists()
    db = sqlite3.connect(path)
    if new:
        db.executescript(META_SCHEMA + META_INDEXES)
        db.execute("INSERT INTO info VALUES('scheme',?)", (SCHEME,))
        db.commit()
    db.executescript(EXTRA_SCHEMA)
    return db


def _attach_shard(db, out, sid, alias):
    path = out / "fts" / f"{sid}.sqlite"
    new = not path.exists()
    db.execute("ATTACH DATABASE ? AS " + alias, (str(path),))
    if new:
        for stmt in SHARD_SCHEMA.split(";"):
            if stmt.strip():
                db.execute(stmt.replace("EXISTS ", f"EXISTS {alias}.", 1))
        db.execute(f"INSERT INTO {alias}.progress VALUES(NULL,NULL,0,0)")
        db.commit()


class Links:
    """links.sqlite of one release, attached as 'l' (tools/judgment_links.py schema).
    release=None: the release is unknown now, so links are only deleted (removed or
    changed records) and counted as stale; nothing is recomputed."""

    def __init__(self, db, out, release):
        from tools import judgment_links as JL
        from tools import references as R

        self.JL = JL
        self.ctx = self.release = self.units_sha = None
        self.rebuilt = False
        if release is None:
            db.execute("ATTACH DATABASE ? AS l", (str(out / "links.sqlite"),))
            self.linked = {r[0] for r in db.execute("SELECT id FROM l.judgments")}
            return
        release = Path(release)
        with closing(ro(release / "identity.sqlite")) as ident:
            units_sha = dict(ident.execute("SELECT key,value FROM meta")).get(
                "units_sha256"
            )
        path = out / "links.sqlite"
        if path.exists():
            with closing(ro(path)) as old:
                built = dict(old.execute("SELECT key,value FROM meta")).get(
                    "units_sha256"
                )
            if built != units_sha:
                path.unlink()  # another release: every link is recomputed
                self.rebuilt = True
        new = not path.exists()
        db.execute("ATTACH DATABASE ? AS l", (str(path),))
        if new:
            for stmt in (JL.SCHEMA + JL.INDEXES).split(";"):
                if stmt.strip():
                    db.execute(
                        re.sub(
                            r"CREATE (TABLE|INDEX) (\w+)",
                            lambda m: f"CREATE {m[1]} l.{m[2]}",
                            stmt.strip(),
                        )
                    )
            meta = {
                "scheme": JL.SCHEME,
                "release": release.name,
                "release_path": str(release.resolve()),
                "units_sha256": units_sha,
                "plan": json.dumps({"scope": "full", "index": SCHEME}),
                "judgments": "0",
            }
            db.executemany("INSERT INTO l.meta VALUES(?,?)", meta.items())
            db.commit()
        self.ctx = R.Context(release)
        self.targets = JL.Targets(release, self.ctx)
        self.linked = {r[0] for r in db.execute("SELECT id FROM l.judgments")}
        self.release = release
        self.units_sha = units_sha


def _doc_row(rid, sid, seg, as_of):
    _id, src, source_id, sig, day, court, kind, _sum, size = seg
    key = court_key(court, sig)
    iso, status = date_check(day, sig, as_of)
    return (
        rid, src, source_id, "user:" + sid, sig, day, iso, status, 0,
        court_name(court), key, court_type(key), 0, kind, document_kind(src, kind),
        None, size, sid,
    )  # fmt: skip


class _Writer:
    """Changes of one index run inside the open transaction (meta, shard alias, links)."""

    def __init__(self, db, links, as_of):
        self.db, self.links, self.as_of = db, links, as_of
        self.counts = dict.fromkeys(
            (
                "added", "updated", "unchanged", "removed_tombstone", "removed_missing",
                "fts_rows_written", "fts_rows_deleted", "links_written", "links_deleted",
                "links_for_unchanged", "links_stale", "empty_text",
            ),
            0,
        )  # fmt: skip
        self.statuses = Counter()

    def remove(self, rid, alias):
        db, links = self.db, self.links
        self.counts["fts_rows_deleted"] += db.execute(
            f"DELETE FROM {alias}.idx WHERE rowid=?", (rid,)
        ).rowcount
        db.execute(f"DELETE FROM {alias}.docs WHERE id=?", (rid,))
        db.execute("DELETE FROM docs WHERE id=?", (rid,))
        db.execute("DELETE FROM sigs WHERE id=?", (rid,))
        if links is not None:
            self.counts["links_deleted"] += links.JL.delete_judgment(db, rid, "l")
            links.linked.discard(rid)

    def drop(self, sid, source_id, rid, alias, reason, counter):
        """Remove a record that is gone from the source directory, with a log row."""
        self.remove(rid, alias)
        self.db.execute("DELETE FROM entries WHERE id=?", (rid,))
        self.db.execute(
            "INSERT INTO removals VALUES(?,?,?,?,?)",
            (sid, source_id, rid, reason, now()),
        )
        self.counts[counter] += 1

    def link(self, meta, text):
        links = self.links
        if links is None:
            return
        if links.ctx is None:  # release unknown now: links of this record are stale
            self.counts["links_stale"] += 1
            return
        got = links.JL.links_of(text, meta[6], links.ctx, links.targets)
        c, _ = links.JL.insert_judgment(
            self.db, links.ctx, meta, len(text), got, None, "l"
        )
        self.statuses.update(c)
        links.linked.add(meta[0])
        self.counts["links_written"] += sum(c.values())

    def unchanged(self, rid, seg, seg_id):
        """Nothing to rewrite; only links missing for this release are added."""
        self.counts["unchanged"] += 1
        links = self.links
        if links is None or links.ctx is None or rid in links.linked:
            return
        meta = self.db.execute(
            """SELECT id,source,signature,court,court_type,kind_norm,date,cluster
            FROM docs WHERE id=?""",
            (rid,),
        ).fetchone()
        self.link(meta, _segment_text(seg, seg_id))
        self.counts["links_for_unchanged"] += 1

    def write(self, sid, alias, row, text, have):
        """Insert a new record or replace a changed one under its stable number."""
        db = self.db
        if have:
            rid = have[0]
            self.remove(rid, alias)
            self.counts["updated"] += 1
        else:
            rid = db.execute(
                "INSERT INTO entries(source,source_id) VALUES(?,?)", (sid, row[2])
            ).lastrowid
            self.counts["added"] += 1
        doc = _doc_row(rid, sid, row, self.as_of)
        secs, rule = sections(text, doc[14])
        db.execute(f"INSERT INTO docs VALUES({','.join('?' * 18)})", doc)
        db.executemany(
            "INSERT INTO sigs VALUES(?,?)", [(k, rid) for k in split_signatures(doc[4])]
        )
        db.execute(
            f"INSERT INTO {alias}.docs VALUES(?,?,?,?,?,?,?)",
            (rid, doc[6], doc[11], doc[10], doc[14], sid, None),
        )
        indexed = int(bool(text.strip()))
        if indexed:
            head = " ".join(x for x in (doc[4], doc[9], KIND_LABEL.get(doc[14])) if x)
            db.execute(
                f"INSERT INTO {alias}.idx(rowid,head,body) VALUES(?,?,?)",
                (rid, fts_text(head), fts_text(text)),
            )
            self.counts["fts_rows_written"] += 1
        else:
            self.counts["empty_text"] += 1
        db.execute(
            """UPDATE entries SET checksum=?,text_sha256=?,text_bytes=?,indexed=?,
            sections=?,section_rule=?,indexed_at=? WHERE id=?""",
            (
                row[7],
                hashlib.sha256(text.encode()).hexdigest(),
                len(text.encode()),
                indexed,
                json.dumps(secs),
                rule,
                now(),
                rid,
            ),
        )
        self.link((rid, sid, doc[4], doc[9], doc[11], doc[14], doc[6], None), text)


def _refresh_shard(db, sid, alias):
    q = db.execute
    n, first, last, lo, hi = q(
        "SELECT count(*),min(id),max(id),min(date),max(date) FROM docs WHERE shard=?",
        (sid,),
    ).fetchone()
    indexed, size = q(
        """SELECT count(*), coalesce(sum(text_bytes),0) FROM entries
        WHERE source=? AND indexed=1""",
        (sid,),
    ).fetchone()
    q(
        f"UPDATE {alias}.progress SET first_id=?,last_id=?,indexed=?,bytes=?",
        (first, last, indexed, size),
    )
    if not n:
        q("DELETE FROM shards WHERE name=?", (sid,))
        return

    def distinct(col):
        return json.dumps(
            [
                r[0]
                for r in q(
                    f"SELECT DISTINCT {col} FROM docs WHERE shard=? ORDER BY 1", (sid,)
                )
            ]
        )

    q(
        "INSERT OR REPLACE INTO shards VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            sid, sid, first, last, n, lo, hi, distinct("court_type"),
            distinct("court_key"), distinct("kind_norm"),
        ),
    )  # fmt: skip


def build(
    target,
    release=None,
    batch=BATCH,
    as_of=None,
    fault=None,
    out=None,
    only=None,
    log=None,
):
    """Create or update DIR/_index from the source directories. Returns the manifest.

    fault(n) is called before the n-th processed record (tests: interruption). out and
    only (a set of (source, source_id)) are used by estimate() for a sample build."""
    t0 = time.monotonic()
    target = check_target(target)
    out = Path(out) if out else index_dir(target)
    as_of = as_of or date.today()
    sources = source_dirs(target)
    if not sources:
        raise NotInstalled(target, "brak katalogów źródeł z segment.sqlite")
    (out / "fts").mkdir(parents=True, exist_ok=True)
    old = _read_json(out / "manifest.json") or {}
    if release is None and (old.get("links") or {}).get("release_path"):
        stored = Path(old["links"]["release_path"])
        release = stored if (stored / "identity.sqlite").is_file() else None
    found = inputs(target) if only is None else None
    manifest = {
        **old,
        "scheme": SCHEME,
        "complete": False,
        "started": now(),
        "target": str(target),
    }
    _write_json(out / "manifest.json", manifest)
    db = _open_meta(out)
    db.execute("INSERT OR REPLACE INTO info VALUES('as_of',?)", (as_of.isoformat(),))
    db.commit()
    links = None
    processed = 0
    try:
        if release is not None or (out / "links.sqlite").exists():
            links = Links(db, out, release)
        w = _Writer(db, links, as_of)
        for n, (sid, d) in enumerate(sources):
            alias = f"s{n}"
            _attach_shard(db, out, sid, alias)
            seg_rows, tomb = _segment_docs(d, only)
            known = {
                r[0]: (r[1], r[2])
                for r in db.execute(
                    "SELECT source_id,id,checksum FROM entries WHERE source=?", (sid,)
                )
            }
            present = {r[2] for r in seg_rows}
            with db:
                for source_id in [] if only is not None else known:
                    if source_id not in present:
                        reason = "tombstone" if source_id in tomb else "missing"
                        rid = known[source_id][0]
                        w.drop(sid, source_id, rid, alias, reason, "removed_" + reason)
            with closing(ro(d / "segment.sqlite")) as seg:
                for start in range(0, len(seg_rows), batch):
                    with db:  # one transaction per batch: resumable
                        for row in seg_rows[start : start + batch]:
                            if fault:
                                fault(processed)
                            processed += 1
                            have = known.get(row[2])
                            if have and have[1] == row[7]:
                                w.unchanged(have[0], seg, row[0])
                            else:
                                text = _segment_text(seg, row[0])
                                w.write(sid, alias, row, text, have)
                    if log:
                        log(f"{sid}: {min(start + batch, len(seg_rows))} rekordów")
            with db:
                _refresh_shard(db, sid, alias)
            db.execute(f"DETACH DATABASE {alias}")
        # a source directory removed by the user: its records go too
        names = {sid for sid, _ in sources}
        for (sid,) in db.execute("SELECT DISTINCT source FROM entries").fetchall():
            if sid in names or only is not None:
                continue
            _attach_shard(db, out, sid, "sx")
            with db:
                for rid, source_id in db.execute(
                    "SELECT id,source_id FROM entries WHERE source=?", (sid,)
                ).fetchall():
                    w.drop(
                        sid, source_id, rid, "sx", "source_removed", "removed_missing"
                    )
                _refresh_shard(db, sid, "sx")
            db.execute("DETACH DATABASE sx")
        if links is not None and links.ctx is not None:
            with db:
                db.execute(
                    "UPDATE l.meta SET value=? WHERE key='judgments'",
                    (str(len(links.linked)),),
                )
        db.execute("ANALYZE")
    finally:
        db.close()
    counts, statuses = w.counts, w.statuses
    from tools.judgments_index import status as index_status

    summary = index_status(out)
    summary["layout"] = summary.pop("scheme")
    manifest.update(summary)
    manifest.update(
        scheme=SCHEME,
        complete=True,
        finished=now(),
        as_of=as_of.isoformat(),
        last_run={
            "counts": counts,
            "link_statuses": dict(statuses),
            "seconds": round(time.monotonic() - t0, 3),
        },
        bytes_on_disk=_dir_bytes(out) - _dir_bytes(out / "vectors")
        if (out / "vectors").exists()
        else _dir_bytes(out),
    )
    if found is not None:
        manifest["inputs"] = found
    if links is not None and links.ctx is None:
        manifest.setdefault("links", {})["stale_records"] = counts["links_stale"]
    elif links is not None:
        manifest["links"] = {
            "release": links.release.name,
            "release_path": str(links.release.resolve()),
            "units_sha256": links.units_sha,
            "judgments": len(links.linked),
            "rebuilt_for_new_release": links.rebuilt,
        }
    _write_json(out / "manifest.json", manifest)
    return manifest


# --------------------------------------------------------------------------- read


def require(target):
    """The index directory of a usable user module, else NotInstalled with the hint."""
    if target is None:
        raise NotInstalled("(brak --target)")
    out = index_dir(target)
    manifest = _read_json(out / "manifest.json")
    if manifest is None:
        raise NotInstalled(target, "brak indeksu")
    if not manifest.get("complete"):
        raise Refused(
            "Indeks orzeczeń jest niedokończony; powtórz python lexscope.py judgments "
            f"index --target {target}, aby wznowić."
        )
    return out


def status(target):
    """Installed or not, index counts, links and vector spaces; never raises for a
    missing module."""
    out = index_dir(target) if target else None
    result = {"target": str(target) if target else None, "installed": False}
    manifest = _read_json(out / "manifest.json") if out else None
    if manifest is None:
        result["hint"] = HINT.format(root=target)
        return result
    result.update(installed=bool(manifest.get("complete")), index=manifest)
    spaces = {}
    for path in sorted((out / "vectors").glob("*/manifest.json")):
        tag = _read_json(path)
        spaces[path.parent.name] = {
            k: tag.get(k)
            for k in ("model", "revision", "dim", "documents", "chunks", "vectors")
        }
    result["vectors"] = spaces
    return result


def _entry(db, value):
    """(meta docs row as dict) for judgment:<source>:<id> or the index number."""
    db.row_factory = sqlite3.Row
    if isinstance(value, int) or (isinstance(value, str) and value.isdigit()):
        row = db.execute("SELECT * FROM docs WHERE id=?", (int(value),)).fetchone()
    else:
        m = PATTERNS["judgment"].fullmatch(str(value))
        if not m:
            raise ValueError("Expected judgment:<source>:<source_id>")
        row = db.execute(
            "SELECT * FROM docs WHERE source=? AND source_id=?", (m["source"], m["sid"])
        ).fetchone()
    if row is None:
        raise ValueError("Unknown judgment ID")
    return dict(row)


def _typed(row):
    """Typed judgment record as in MCP: the stored kind becomes document_type."""
    row = dict(row)
    out = {
        "kind": "judgment",
        "judgment_id": judgment_id(row["source"], row["source_id"]),
    }
    if "kind" in row:
        out["document_type"] = row.pop("kind")
    out.update(row)
    return out


def search(
    target,
    query="",
    *,
    court=None,
    kind=None,
    date_from=None,
    date_to=None,
    source=None,
    sort="relevance",
    limit=10,
    offset=0,
):
    """The shared ranked search (tools.search_judgments.find over this index)."""
    from tools.search_judgments import find

    out = require(target)
    result = find(
        None,
        query,
        index=out,
        court=court,
        kind=kind,
        date_from=date_from,
        date_to=date_to,
        source=source,
        sort=sort,
        limit=limit,
        offset=offset,
        collapse=False,
    )
    result["results"] = [_typed(r) for r in result["results"]]
    result["index"] = "user"
    result["notes"].append(
        "Lokalny indeks użytkownika. Ta sama sygnatura w różnych sądach to osobne wyniki."
    )
    return result


_EMBEDDERS = {}
MODES = ("text", "hybrid", "semantic")
HYBRID_WINDOW = 100


def embedder(model):
    """One CPU query encoder per model folder and process (loaded on first use)."""
    key = str(Path(model).resolve())
    if key not in _EMBEDDERS:
        _EMBEDDERS[key] = OnnxEmbedder(model)
    return _EMBEDDERS[key]


def search_mode(target, query="", mode="text", model=None, limit=10, offset=0, **kw):
    """CLI, web and MCP entry point (N10). text: BM25 (search). hybrid: BM25 and the
    document vectors fused by reciprocal rank with the weights of the acts search
    (tools.retrieval.fuse, Finder.WEIGHTS, Finder.RRF_K); it falls back to text with
    the reason when no model or no vectors are available, for a signature, an empty
    query, filters or a date sort. semantic: vectors only (needs a model)."""
    if mode not in MODES:
        raise ValueError("mode: text, hybrid or semantic")
    if mode == "semantic":
        if model is None:
            raise Refused("Wyszukiwanie semantyczne wymaga --model")
        require(target)
        enc = embedder(model)
        return vector_search(target, enc.manifest, enc.query(query), limit)
    filters = any(v not in (None, "") for k, v in kw.items() if k != "sort")
    reason = None
    if mode == "hybrid":
        if model is None:
            reason = "brak modelu (--model)"
        elif not (query or "").strip():
            reason = "puste zapytanie"
        elif filters or kw.get("sort", "relevance") != "relevance":
            reason = "filtry i sortowanie po dacie działają tylko po słowach"
    if mode == "text" or reason:
        out = search(target, query, limit=limit, offset=offset, **kw)
        out["mode"] = "text"
        if reason:
            out["fallback"] = reason
            out["notes"].append(
                f"Ranking hybrydowy niedostępny: {reason}. Pokazano BM25."
            )
        return out
    from tools.retrieval import Finder, fuse

    if offset + limit > HYBRID_WINDOW:
        raise ValueError(f"Hybrid paging within the top {HYBRID_WINDOW} hits")
    text = search(target, query, limit=HYBRID_WINDOW, offset=0)
    if text.get("match") == "signature":
        out = search(target, query, limit=limit, offset=offset)
        out.update(mode="text", fallback="dokładna sygnatura")
        return out
    enc = embedder(model)
    try:
        sem = vector_search(target, enc.manifest, enc.query(query), HYBRID_WINDOW)
    except ValueError as e:  # no vectors for this model space yet
        out = search(target, query, limit=limit, offset=offset)
        out.update(mode="text", fallback=str(e))
        out["notes"].append(f"Ranking hybrydowy niedostępny: {e}. Pokazano BM25.")
        return out
    w = Finder.WEIGHTS
    lex = [r["id"] for r in text["results"]]
    vec = [r["id"] for r in sem["results"]]
    scores = fuse([(lex, w["text"]), (vec, w["semantic"])], Finder.RRF_K)
    rows = {r["id"]: r for r in sem["results"]}
    rows.update({r["id"]: r for r in text["results"]})
    order = sorted(scores, key=lambda i: (-scores[i], i))
    page = []
    for i in order[offset : offset + limit]:
        r = dict(rows[i])
        r.pop("score", None)
        r["fused_score"] = round(scores[i], 6)
        r["ranks"] = {
            "text": lex.index(i) + 1 if i in lex else None,
            "semantic": vec.index(i) + 1 if i in vec else None,
        }
        page.append(r)
    return {
        "mode": "hybrid",
        "query": query,
        "space": sem.get("space"),
        "total": len(order),
        "window": HYBRID_WINDOW,
        "window_full": len(lex) >= HYBRID_WINDOW or len(vec) >= HYBRID_WINDOW,
        "offset": offset,
        "limit": limit,
        "results": page,
        "index": "user",
        "notes": text["notes"]
        + sem.get("notes", [])
        + [
            "Hybryda: BM25 i wektory sekcji połączone rangami (RRF jak w wyszukiwaniu aktów)."
        ],
    }


def read(target, value, offset=0, length=8000):
    """One page of a judgment text with document kind, sections and provision links."""
    if offset < 0 or not 1 <= length <= 50000:
        raise ValueError("Invalid page")
    out = require(target)
    with closing(ro(out / "meta.sqlite")) as db:
        row = _entry(db, value)
        entry = db.execute(
            "SELECT sections,section_rule FROM entries WHERE id=?", (row["id"],)
        ).fetchone()
    seg = Path(target) / row["source"] / "segment.sqlite"
    with closing(ro(seg)) as s:
        found = s.execute(
            """SELECT t.body FROM documents d JOIN texts t ON t.id=d.id
            WHERE d.source=? AND d.source_id=?""",
            (row["source"], row["source_id"]),
        ).fetchone()
    if found is None:
        raise ValueError("Record no longer in the source directory; rerun index")
    text = found[0] or ""
    secs = json.loads(entry[0] or "[]")
    result = _typed(
        {
            "id": row["id"],
            "source": row["source"],
            "source_id": row["source_id"],
            "signature": row["signature"],
            "court": row["court"],
            "court_type": row["court_type"],
            "document_type": row["kind"],
            "kind_norm": row["kind_norm"],
            "decision_date": row["raw_date"],
            "date_status": row["date_status"],
        }
    )
    result.update(
        url=public_url(row["source"], row["source_id"]),
        format="text",
        sections=secs,
        section_rule=entry[1],
        section_at_offset=next(
            (s["kind"] for s in secs if s["start"] <= offset < max(s["end"], 1)), None
        ),
        offset=offset,
        total=len(text),
        body=text[offset : offset + length],
    )
    links = out / "links.sqlite"
    if links.exists():
        from tools.judgment_links import judgment_provisions

        result["provisions"] = judgment_provisions(links, row["id"], 100, 0)
    return result


def provisions(target, value, limit=100, offset=0):
    from tools.judgment_links import judgment_provisions

    out = require(target)
    if not (out / "links.sqlite").exists():
        raise ValueError("No links: run judgments index with --release")
    with closing(ro(out / "meta.sqlite")) as db:
        row = _entry(db, value)
    result = judgment_provisions(out / "links.sqlite", row["id"], limit, offset)
    if result.get("processed"):
        result["judgment"]["judgment_id"] = judgment_id(row["source"], row["source_id"])
    return result


def cited_by(target, unit, limit=20, offset=0):
    from tools.judgment_links import provision_judgments

    out = require(target)
    if not (out / "links.sqlite").exists():
        raise ValueError("No links: run judgments index with --release")
    result = provision_judgments(out / "links.sqlite", unit, limit, offset, False)
    with closing(ro(out / "meta.sqlite")) as db:
        for r in result["results"]:
            got = db.execute(
                "SELECT source,source_id,kind_norm FROM docs WHERE id=?", (r["id"],)
            ).fetchone()
            r["judgment_id"] = judgment_id(*got[:2]) if got else None
            r["kind_norm"] = got[2] if got else None
    return result


# --------------------------------------------------------------------------- vectors


class OnnxEmbedder:
    """CPU passage/query encoder of a local model folder (ONNX, no torch, no network)."""

    def __init__(self, model):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        from tools.verify_model import check_files, manifest_for

        self.np = np
        self.model = Path(model)
        self.manifest = manifest_for(model)
        problems = check_files(model, self.manifest, hashes=False, export=False)
        if problems:
            raise ValueError("model incomplete: " + "; ".join(problems))
        self.tokenizer = self.model / "tokenizer.json"
        self.query_tok = Tokenizer.from_file(str(self.tokenizer))
        self.query_tok.enable_truncation(max_length=512)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 3
        self.session = ort.InferenceSession(
            str(self.model / "encoder.onnx"), opts, providers=["CPUExecutionProvider"]
        )

    def _run(self, seqs):
        """One sequence per call: the exported encoder has a fixed batch of 1."""
        np = self.np
        out = []
        for seq in seqs:
            x = np.array([seq], dtype=np.int64)
            y = self.session.run(
                None, {"input_ids": x, "attention_mask": np.ones_like(x)}
            )
            out.append(np.asarray(y[0][0], dtype=np.float32))
        y = np.stack(out)
        return y / np.linalg.norm(y, axis=1, keepdims=True)

    def __call__(self, seqs):
        return self._run(seqs)

    def query(self, text):
        prefix = self.manifest["embedding"]["query_prefix"]
        return self._run([self.query_tok.encode(prefix + text).ids])[0]


def _space_folder(out, space):
    return out / "vectors" / space.name


def _compact(journal_path, space, keep):
    """Rewrite the journal with only the keys in keep. Returns vectors removed."""
    import numpy as np

    from tools.vecstore import KEY_BYTES, Journal

    old = Journal(journal_path, space)
    if not old.index:
        return 0
    drop = [k for k in old.index if k not in keep]
    if not drop:
        return 0
    tmp = journal_path.with_name("journal.bin.tmp")
    tmp.unlink(missing_ok=True)
    new = Journal(tmp, space)
    kept = [k for k in old.index if k in keep]
    if kept:
        vec = old.array()
        new.append(
            np.frombuffer(b"".join(kept), dtype=np.uint8).reshape(-1, KEY_BYTES),
            vec[[old.index[k] for k in kept]],
        )
    winfs.replace(tmp, journal_path)
    return len(drop)


def embed(
    target, manifest, tokenizer, encoder, batch=32, fault=None, out=None, log=None
):
    """Create or update DIR/_index/vectors/<space> for every indexed record.

    encoder(list of token id lists) -> (n, dim) L2-normalised float array. Only chunks
    whose key is not yet in the journal are embedded; documents whose text and head are
    unchanged are skipped; documents gone from the index lose their chunks and every vector
    no remaining chunk uses is removed from the journal. fault(stage) is for tests."""
    import numpy as np

    from tools.vecstore import KEY_BYTES, Chunker, Journal, Space, _valid, locked

    t0 = time.monotonic()
    out = Path(out) if out else require(target)
    space = Space(manifest)
    folder = _space_folder(out, space)
    folder.mkdir(parents=True, exist_ok=True)
    chunker = Chunker(tokenizer, space)
    counts = dict.fromkeys(
        (
            "documents_embedded", "documents_unchanged", "documents_removed",
            "chunks_reused", "chunks_embedded", "chunks_deleted", "vectors_removed",
            "encoder_calls",
        ),
        0,
    )  # fmt: skip
    with locked(folder):
        journal = Journal(folder / "journal.bin", space)
        counts["journal_discarded_bytes"] = journal.discarded
        db = sqlite3.connect(folder / "chunks.sqlite")
        db.executescript(CHUNKS_SCHEMA)
        try:
            with closing(ro(out / "meta.sqlite")) as meta:
                entries = meta.execute(
                    """SELECT e.id,e.source,e.source_id,e.text_sha256,e.sections,
                    d.signature,d.court,d.kind_norm FROM entries e JOIN docs d
                    ON d.id=e.id WHERE e.indexed=1 ORDER BY e.id"""
                ).fetchall()
            have = {
                r[0]: (r[1], r[2])
                for r in db.execute("SELECT doc,text_sha256,head FROM docs")
            }
            wanted = {r[0] for r in entries}
            with db:
                for doc in [d for d in have if d not in wanted]:
                    counts["chunks_deleted"] += db.execute(
                        "DELETE FROM chunks WHERE doc=?", (doc,)
                    ).rowcount
                    db.execute("DELETE FROM docs WHERE doc=?", (doc,))
                    counts["documents_removed"] += 1
            todo = []
            for rid, src, sid, sha, secs, sig, court, kind in entries:
                head = " ".join(x for x in (sig, court, KIND_LABEL.get(kind)) if x)
                if have.get(rid) == (sha, head):
                    counts["documents_unchanged"] += 1
                    continue
                todo.append((rid, src, sid, sha, json.loads(secs or "[]"), head))
            segs = {}
            for i in range(0, len(todo), batch):
                part = todo[i : i + batch]
                rows = []
                for rid, src, sid, sha, secs, head in part:
                    if src not in segs:
                        segs[src] = ro(Path(target) / src / "segment.sqlite")
                    text = (
                        segs[src]
                        .execute(
                            """SELECT t.body FROM documents d JOIN texts t ON t.id=d.id
                        WHERE d.source=? AND d.source_id=?""",
                            (src, sid),
                        )
                        .fetchone()
                    )
                    text = (text[0] if text else "") or ""
                    for j, s in enumerate(secs):
                        body = text[s["start"] : s["end"]]
                        label = "" if s["kind"] == "unknown" else s["kind"]
                        rows.append(((rid, j, s["kind"]), head, label, body))
                chunks = list(chunker.chunks(rows))
                keyed = [(r, off, seq, space.key(seq)) for r, off, seq in chunks]
                need, seen = [], set()
                for _r, _o, seq, k in keyed:
                    if k in journal.index or k in seen:
                        continue
                    seen.add(k)
                    need.append((k, seq))
                counts["chunks_reused"] += len(keyed) - len(need)
                for b in range(0, len(need), batch):
                    sub = need[b : b + batch]
                    vectors = _valid(
                        encoder([list(s) for _, s in sub]), len(sub), space.dim
                    )
                    journal.append(
                        np.frombuffer(b"".join(k for k, _ in sub), dtype=np.uint8)
                        .reshape(-1, KEY_BYTES),
                        vectors,
                    )  # fmt: skip
                    counts["chunks_embedded"] += len(sub)
                    counts["encoder_calls"] += 1
                if fault:
                    fault("batch")
                with db:
                    by_doc = {}
                    for (rid, _j, sec), off, _seq, k in keyed:
                        by_doc.setdefault(rid, []).append((sec, off, k))
                    for rid, _src, _sid, sha, _secs, head in part:
                        db.execute("DELETE FROM chunks WHERE doc=?", (rid,))
                        items = by_doc.get(rid, [])
                        db.executemany(
                            "INSERT INTO chunks VALUES(?,?,?,?,?)",
                            [
                                (rid, n, sec, off, k)
                                for n, (sec, off, k) in enumerate(items)
                            ],
                        )
                        db.execute(
                            "INSERT OR REPLACE INTO docs VALUES(?,?,?,?)",
                            (rid, sha, head, len(items)),
                        )
                        counts["documents_embedded"] += 1
                if log:
                    log(f"embedded documents {min(i + batch, len(todo))}/{len(todo)}")
            for s in segs.values():
                s.close()
            keep = {r[0] for r in db.execute("SELECT DISTINCT key FROM chunks")}
            del journal
            counts["vectors_removed"] = _compact(folder / "journal.bin", space, keep)
            n_docs, n_chunks = db.execute(
                "SELECT count(*), (SELECT count(*) FROM chunks) FROM docs"
            ).fetchone()
        finally:
            db.close()
        journal = Journal(folder / "journal.bin", space, readonly=True)
        tag = {
            **space.tag(),
            "scheme": SCHEME,
            "documents": n_docs,
            "chunks": n_chunks,
            "vectors": len(journal.index),
            "journal_bytes": (folder / "journal.bin").stat().st_size,
            "updated": now(),
            "last_run": {
                "counts": counts,
                "seconds": round(time.monotonic() - t0, 3),
            },
        }
        _write_json(folder / "manifest.json", tag)
    return tag


def vector_search(target, manifest, query_vector, limit=10, out=None):
    """Documents ranked by their best chunk (cosine), with the section of that chunk."""
    import numpy as np

    from tools.vecstore import Journal, Space

    out = Path(out) if out else require(target)
    space = Space(manifest)
    folder = _space_folder(out, space)
    if not (folder / "manifest.json").is_file():
        raise ValueError(
            f"No judgment vectors for {space.name}: run judgments embed --model first"
        )
    journal = Journal(folder / "journal.bin", space, readonly=True)
    with closing(ro(folder / "chunks.sqlite")) as db:
        rows = db.execute("SELECT doc,section,token_offset,key FROM chunks").fetchall()
    if not rows or not journal.index:
        return {"results": [], "mode": "semantic", "space": space.name}
    matrix = journal.array().astype(np.float32)
    idx = np.array([journal.index[bytes(r[3])] for r in rows])
    scores = matrix[idx] @ np.asarray(query_vector, dtype=np.float32)
    best = {}
    for i in np.argsort(-scores):
        doc, sec, off, _ = rows[i]
        if doc not in best:
            best[doc] = (float(scores[i]), sec, off)
        if len(best) >= limit:
            break
    with closing(ro(out / "meta.sqlite")) as meta:
        meta.row_factory = sqlite3.Row
        results = []
        stale = 0
        for doc, (score, sec, off) in best.items():
            row = meta.execute("SELECT * FROM docs WHERE id=?", (doc,)).fetchone()
            if row is None:  # removed from the index after the last embed
                stale += 1
                continue
            row = dict(row)
            results.append(
                _typed(
                    {
                        "id": doc,
                        "source": row["source"],
                        "source_id": row["source_id"],
                        "signature": row["signature"],
                        "court": row["court"],
                        "decision_date": row["raw_date"],
                        "kind_norm": row["kind_norm"],
                        "section": sec,
                        "token_offset": off,
                        "score": round(score, 4),
                    }
                )
            )
    out = {"results": results, "mode": "semantic", "space": space.name}
    if stale:
        out["notes"] = [
            f"{stale} trafień dotyczy rekordów usuniętych z indeksu; "
            + "uruchom judgments embed, aby usunąć ich wektory."
        ]
    return out


# --------------------------------------------------------------------------- estimate


def _sample(target, size):
    """Deterministic sample: round robin over sources, records in stored order."""
    per = {}
    for sid, d in source_dirs(target):
        rows, _ = _segment_docs(d)
        per[sid] = [(r[1], r[2]) for r in rows]
    chosen, i = [], 0
    while len(chosen) < size and any(i < len(v) for v in per.values()):
        for v in per.values():
            if i < len(v) and len(chosen) < size:
                chosen.append(v[i])
        i += 1
    return set(chosen)


def _linear(fixed, sample_value, sample_bytes, total_bytes):
    """fixed + (sample - fixed) * total / sample, or None without a basis."""
    if not sample_bytes or sample_value is None:
        return None
    return fixed + max(0.0, sample_value - fixed) * total_bytes / sample_bytes


def estimate(target, sample=50, release=None, embedder=None, manifest=None):
    """Index (and with an embedder, embed) a sample in a temporary directory inside DIR
    (same disk, so fsync costs count), measure seconds and bytes, extrapolate linearly in
    text bytes above the measured fixed cost of an empty index. The temporary directory
    is removed; DIR/_index is not touched. Unknown values stay null."""
    target = check_target(target)
    found = inputs(target)
    if not found:
        raise NotInstalled(target, "brak katalogów źródeł z segment.sqlite")
    total_docs = sum(v["documents"] for v in found.values())
    total_bytes = sum(v["text_bytes"] for v in found.values())
    only = _sample(target, sample)
    result = {
        "target": str(target),
        "measured_on": "this machine, now; a sample of the local records",
        "totals": {"documents": total_docs, "text_bytes": total_bytes},
        "unknown": [],
    }
    with tempfile.TemporaryDirectory(prefix=".estimate-", dir=target) as tmp:
        empty = Path(tmp) / "empty" / INDEX_DIR
        t = time.monotonic()
        build(target, release, out=empty, only=set())
        fixed_secs, fixed_size = time.monotonic() - t, _dir_bytes(empty)
        out = Path(tmp) / "sample" / INDEX_DIR
        t = time.monotonic()
        m = build(target, release, out=out, only=only)
        secs, size = time.monotonic() - t, _dir_bytes(out)
        with closing(ro(out / "meta.sqlite")) as db:
            n, b = db.execute(
                "SELECT count(*), coalesce(sum(text_bytes),0) FROM entries"
            ).fetchone()
        if not b:
            result["unknown"].append("index: the sample has no text, no basis")
        elif secs <= fixed_secs:
            result["unknown"].append(
                "index seconds: the sample took no longer than an empty index (below "
                "timer resolution); the time estimate is the fixed cost only"
            )
        sec_est = _linear(fixed_secs, secs, b, total_bytes)
        size_est = _linear(fixed_size, size, b, total_bytes)
        result["index"] = {
            "basis": {
                "documents": n,
                "text_bytes": b,
                "seconds": round(secs, 3),
                "bytes_on_disk": size,
                "empty_index": {
                    "seconds": round(fixed_secs, 3),
                    "bytes_on_disk": fixed_size,
                },
                "links": bool(release),
            },
            "estimate": {
                "seconds": None if sec_est is None else round(sec_est, 3),
                "bytes_on_disk": None if size_est is None else round(size_est),
            },
            "method": "empty index + (sample - empty index) * text_bytes_total / "
            "text_bytes_sample",
            "links_in_sample": (m.get("last_run") or {}).get("link_statuses"),
        }
        if embedder is None:
            result["embed"] = {
                "basis": None,
                "estimate": {"seconds": None, "bytes_on_disk": None, "chunks": None},
                "reason": "no model given (--model): unknown",
            }
            result["unknown"].append("embed: no model, no measurement")
        else:
            from tools.vecstore import Space

            t = time.monotonic()
            tag = embed(target, manifest, embedder.tokenizer, embedder, out=out)
            esecs = time.monotonic() - t
            vsize = _dir_bytes(out / "vectors" / Space(manifest).name)
            e_secs = _linear(0.0, esecs, b, total_bytes)
            e_size = _linear(0.0, vsize, b, total_bytes)
            result["embed"] = {
                "basis": {
                    "documents": tag["documents"],
                    "chunks": tag["chunks"],
                    "seconds": round(esecs, 3),
                    "bytes_on_disk": vsize,
                    "device": "cpu",
                    "space": tag["space_name"],
                },
                "estimate": {
                    "seconds": None if e_secs is None else round(e_secs, 3),
                    "bytes_on_disk": None if e_size is None else round(e_size),
                    "chunks": round(tag["chunks"] * total_bytes / b) if b else None,
                },
                "method": "sample * text_bytes_total / text_bytes_sample "
                "(model loading not included)",
            }
    free = shutil.disk_usage(target if target.exists() else target.parent).free
    parts = [
        (result.get(k) or {}).get("estimate", {}).get("bytes_on_disk")
        for k in ("index", "embed")
    ]
    known = [v for v in parts if v is not None]
    need = sum(known) if known else None
    result["disk"] = {
        "free_bytes": free,
        "needed_bytes_estimate": need,
        "fits": (need < free) if need is not None else None,
        "incomplete": len(known) < len(parts),
    }
    result["note"] = (
        "Szacunek z próbki. Rozmiar FTS rośnie z liczbą różnych słów wolniej niż liniowo, "
        "a czas zależy od dysku i procesora. Wynik na danych fikcyjnych nie mówi nic "
        "o prawdziwym korpusie."
    )
    return result


# --------------------------------------------------------------------------- CLI


def options(sub):
    """Register `judgments` on lexscope.py (N09)."""
    p = sub.add_parser("judgments", help="index, embed and search your judgments (N09)")
    acts = p.add_subparsers(dest="judgments_action", required=True)

    def target(q):
        q.add_argument("--target", type=Path, required=True, help="katalog orzeczeń")
        return q

    target(acts.add_parser("status", help="module installed?, counts"))
    ix = target(acts.add_parser("index", help="create or update DIR/_index"))
    ix.add_argument("--release", type=Path, help="release for provision links")
    ix.add_argument("--batch", type=int, default=BATCH)
    ix.add_argument("--as-of", type=date.fromisoformat)
    ix.add_argument("--estimate", action="store_true", help="measure a sample only")
    ix.add_argument("--sample", type=int, default=50)
    em = target(acts.add_parser("embed", help="vectors with a local model (CPU)"))
    em.add_argument("--model", type=Path, required=True)
    em.add_argument("--batch", type=int, default=32)
    em.add_argument("--estimate", action="store_true", help="measure a sample only")
    em.add_argument("--sample", type=int, default=20)
    se = target(acts.add_parser("search", help="ranked search in your index"))
    se.add_argument("query", nargs="?", default="")
    se.add_argument("--court")
    se.add_argument("--kind")
    se.add_argument("--from", dest="date_from")
    se.add_argument("--to", dest="date_to")
    se.add_argument("--source")
    se.add_argument(
        "--sort", default="relevance", choices=("relevance", "date_desc", "date_asc")
    )
    se.add_argument("--limit", type=int, default=10)
    se.add_argument("--offset", type=int, default=0)
    se.add_argument("--semantic", action="store_true", help="vectors (needs --model)")
    se.add_argument(
        "--mode",
        choices=MODES,
        default="text",
        help="text (BM25), hybrid (BM25 + vectors, needs --model), semantic",
    )
    se.add_argument("--model", type=Path)
    ge = target(acts.add_parser("get", help="text, sections and provision links"))
    ge.add_argument("id")
    ge.add_argument("--offset", type=int, default=0)
    ge.add_argument("--length", type=int, default=8000)
    cb = target(acts.add_parser("cited-by", help="judgments citing a unit or act"))
    cb.add_argument("unit")
    cb.add_argument("--limit", type=int, default=20)
    cb.add_argument("--offset", type=int, default=0)


ALIASES = ("index", "embed")
GLOBAL_WITH_VALUE = ("--db", "--release", "--model", "--embeddings")


def rewrite_alias(argv):
    """`index judgments ...` -> `judgments index ...` (and embed), only when index/embed
    is the command word. Anything else is returned unchanged."""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in GLOBAL_WITH_VALUE:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        break
    if i + 1 < len(argv) and argv[i] in ALIASES and argv[i + 1] == "judgments":
        return [*argv[:i], "judgments", argv[i], *argv[i + 2 :]]
    return argv


def _emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(a):
    act = a.judgments_action
    try:
        if act == "status":
            _emit(status(check_target(a.target)))
            return EXIT["ok"]
        if act == "index":
            if a.estimate:
                _emit(estimate(a.target, a.sample, a.release))
            else:
                _emit(
                    build(
                        a.target,
                        a.release,
                        a.batch,
                        a.as_of,
                        log=lambda m: print(m, file=sys.stderr, flush=True),
                    )
                )
            return EXIT["ok"]
        if act == "embed":
            enc = OnnxEmbedder(a.model)
            if a.estimate:
                _emit(estimate(a.target, a.sample, None, enc, enc.manifest))
            else:
                _emit(
                    embed(
                        check_target(a.target),
                        enc.manifest,
                        enc.tokenizer,
                        enc,
                        a.batch,
                        log=lambda m: print(m, file=sys.stderr, flush=True),
                    )
                )
            return EXIT["ok"]
        if act == "search":
            if a.semantic or a.mode == "semantic":
                if not a.model:
                    raise Refused("--semantic wymaga --model")
                require(a.target)
                enc = OnnxEmbedder(a.model)
                _emit(
                    vector_search(a.target, enc.manifest, enc.query(a.query), a.limit)
                )
            else:
                _emit(
                    search_mode(
                        a.target,
                        a.query,
                        a.mode,
                        a.model,
                        court=a.court,
                        kind=a.kind,
                        date_from=a.date_from,
                        date_to=a.date_to,
                        source=a.source,
                        sort=a.sort,
                        limit=a.limit,
                        offset=a.offset,
                    )
                )
            return EXIT["ok"]
        if act == "get":
            _emit(read(a.target, a.id, a.offset, a.length))
            return EXIT["ok"]
        if act == "cited-by":
            _emit(cited_by(a.target, a.unit, a.limit, a.offset))
            return EXIT["ok"]
    except NotInstalled as e:
        _emit({"error": str(e), "installed": False, "refused": True})
        return EXIT["refused"]
    except Refused as e:
        _emit({"error": str(e), "refused": True})
        return EXIT["refused"]
    except (OSError, sqlite3.Error, ValueError, ImportError) as e:
        _emit({"error": f"{type(e).__name__}: {e}"})
        return EXIT["error"]
    except KeyboardInterrupt:
        print("przerwano; to samo polecenie wznawia", file=sys.stderr)
        return EXIT["error"]
    raise AssertionError(act)


if __name__ == "__main__":  # pragma: no cover
    parser = argparse.ArgumentParser()
    options(parser.add_subparsers(dest="cmd", required=True))
    raise SystemExit(main(parser.parse_args()))
