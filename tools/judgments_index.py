"""Derived judgment search index: filters, phrases and BM25 ranking (task C05, JUDGMENTS.md).

The catalogue and FTS shards under data/audit/judgments are never written. This module
builds a separate, rebuildable side artefact (default data/audit/judgments-index):

    manifest.json   inputs (catalogue SHA-256, dedup mapping, segments), counts, timings
    meta.sqlite     one row per record: normalised court (key and type), judgment type,
                    checked date, dedup cluster, signature keys; per-shard statistics
    fts/*.sqlite    FTS5 shards with positions (detail=full) over plain text (SAOS HTML
                    converted, the C04 segment included) plus a small filter table

    python -m tools.judgments_index build data/audit/judgments --data "$SRC" \
        --out data/audit/judgments-index --dedup data/candidates/c04/dedup \
        --segment data/candidates/c04/pilot-saos --workers 12
    python -m tools.judgments_index status data/audit/judgments-index
    python -m tools.judgments_index search data/audit/judgments-index "\"rażące naruszenie prawa\"" --court NSA

Every file is written to a temporary name, checked with PRAGMA quick_check and renamed.
A rerun skips finished shards (resumable). Inputs that differ from the manifest of an
existing directory are refused: build a new directory instead.

Ranking. Each shard has its own BM25 statistics, so raw scores of different shards are not
comparable. Every positive query phrase is rescored with a corpus-wide IDF: the per-phrase
BM25 component of a candidate is multiplied by IDF_global / IDF_shard. Shards return their
local top-k; k grows until no unseen document of a shard can beat the last requested
result (threshold rule, exact for this score) or a cap is hit (``exact: false``). Document
length normalisation stays per shard (avgdl of the shard). Ties: newer date, higher id.
"""

import argparse
import hashlib
import json
import math
import multiprocessing
import os
import re
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path

from tools import winfs

try:
    from tools.judgment_identity import (
        court_key,
        header_date,
        header_signature,
        normalize_signature,
        split_signatures,
    )
    from tools.judgment_text import display_text
    from tools.judgments_quality import date_problem
except ImportError:  # python tools/judgments_index.py
    from judgment_identity import (
        court_key,
        header_date,
        header_signature,
        normalize_signature,
        split_signatures,
    )
    from judgment_text import display_text
    from judgments_quality import date_problem

SCHEME = "lexscope-judgments-index-v1"
ID_BASE = 1_000_000_000  # segment ids start above this (tools.judgments_update)
SOURCES = ("pl-court-enriched", "pl-nsa-enriched", "saos", "uzp-kio")
TEXT_COLUMN = {"pl-court-enriched": "text", "pl-nsa-enriched": "full_text"}
TEXT_COLUMN["uzp-kio"] = "text"
SAOS_CHUNK = 6000
W_HEAD, W_BODY = 3.0, 1.0
K_START, K_CAP = 30, 2000
MAX_ATOMS = 16

# ---------------------------------------------------------------- normalisation

COURT_TYPES = {
    "NSA": "Naczelny Sąd Administracyjny",
    "NSA-OZ": "NSA, ośrodek zamiejscowy (przed 2004 r.)",
    "WSA": "wojewódzki sąd administracyjny",
    "SN": "Sąd Najwyższy",
    "TK": "Trybunał Konstytucyjny",
    "SA": "sąd apelacyjny",
    "SO": "sąd okręgowy",
    "SR": "sąd rejonowy",
    "KIO": "Krajowa Izba Odwoławcza",
    "unknown": "sąd nieustalony",
}
COURT_GROUPS = {
    "powszechne": ("SA", "SO", "SR"),
    "common": ("SA", "SO", "SR"),
    "administracyjne": ("NSA", "NSA-OZ", "WSA"),
    "admin": ("NSA", "NSA-OZ", "WSA"),
}
COURT_NAMES = {
    "SUPREME": "Sąd Najwyższy",
    "SUPREME_COURT": "Sąd Najwyższy",
    "CONSTITUTIONAL_TRIBUNAL": "Trybunał Konstytucyjny",
    "NATIONAL_APPEAL_CHAMBER": "Krajowa Izba Odwoławcza",
    "KIO": "Krajowa Izba Odwoławcza",
}
KINDS = {
    "wyrok": "wyrok",
    "postanowienie": "postanowienie",
    "uchwała": "uchwała",
    "zarządzenie": "zarządzenie",
    "uzasadnienie": "uzasadnienie",
    "orzeczenie": "orzeczenie",
    "protokół": "protokół",
    "inne": "inny dokument",
    "unknown": "rodzaj nieustalony",
}
KIND_ALIASES = {
    "sentence": "wyrok",
    "decision": "postanowienie",
    "resolution": "uchwała",
    "uchwala": "uchwała",
    "regulation": "zarządzenie",
    "zarzadzenie": "zarządzenie",
    "reason": "uzasadnienie",
    "reasons": "uzasadnienie",
    "record": "protokół",
    "protokol": "protokół",
    "other": "inne",
}
# pl-court-enriched lists the parts of a document ("SENTENCE, REASON"); the operative part
# decides the type, the reasons alone make an uzasadnienie
PRECEDENCE = ("SENTENCE", "DECISION", "RESOLUTION", "REGULATION", "REASON", "REASONS")
PRECEDENCE += ("RECORD", "OTHER")
CODE_KIND = {
    "SENTENCE": "wyrok",
    "DECISION": "postanowienie",
    "RESOLUTION": "uchwała",
    "REGULATION": "zarządzenie",
    "REASON": "uzasadnienie",
    "REASONS": "uzasadnienie",
    "RECORD": "protokół",
    "OTHER": "inne",
}
WORD_KIND = {
    "wyrok": "wyrok",
    "postanowienie": "postanowienie",
    "uchwała": "uchwała",
    "uchwala": "uchwała",
    "orzeczenie": "orzeczenie",
    "zarządzenie": "zarządzenie",
}


def court_type(key):
    """'wsa:warszawie' -> 'WSA', 'nsa-oz:lodzi' -> 'NSA-OZ', 'unknown' -> 'unknown'."""
    head = (key or "unknown").split(":")[0]
    return "unknown" if head == "unknown" else head.upper()


def court_name(court):
    """Display name: SAOS type codes become Polish names, others stay as stored."""
    if not court:
        return None
    return COURT_NAMES.get(court, court)


def kind_norm(source, kind):
    """Normalised judgment type from what the sources carry. Unknown stays 'unknown'."""
    raw = (kind or "").strip()
    if not raw:
        return "unknown"
    codes = [c.strip().upper() for c in raw.split(",")]
    if all(c in CODE_KIND for c in codes):
        return CODE_KIND[min(codes, key=PRECEDENCE.index)]
    first = raw.split()[0].lower()
    if first in WORD_KIND:
        return WORD_KIND[first]
    return "unknown"


def date_check(value, signature, as_of):
    """(ISO date or None, status). Status is 'ok' or a judgments_quality problem."""
    problem = date_problem(value, signature, as_of)
    return (value, "ok") if problem is None else (None, problem)


def fts_text(s):
    """Same folding as the existing shards: unicode61 removes diacritics except ł."""
    return s.replace("ł", "l").replace("Ł", "L")


# ---------------------------------------------------------------- query language

WORDS = re.compile(r"[^\W_]+")
TOKENS = re.compile(r'(-?)"([^"]*)"?|(\S+)')
SIG_LIKE = re.compile(r"\d+\s*/\s*\d{2,4}\s*$")


def parse_query(text):
    """Parse user input into clauses (AND of OR-groups) and exclusions.

    Syntax: words are ANDed; "exact phrase"; OR (or |) between two items; -word, -"phrase"
    or NOT word excludes; word* is a prefix (at least 3 letters). A bare token with inner
    punctuation ('k.p.c.', '777/12') is a phrase of its words. Everything else is
    punctuation and dropped, so no input reaches FTS5 unescaped. Returns
    {"clauses": [[atom, ...], ...], "exclude": [atom, ...]} with atom = (kind, words);
    kind is 'term', 'phrase' or 'prefix'. Raises ValueError for empty or oversized input."""
    if not isinstance(text, str) or len(text) > 500:
        raise ValueError("Provide at most 500 characters")
    clauses, exclude = [], []
    pending_or = negate = False
    for m in TOKENS.finditer(text):
        neg, quoted, bare = m.group(1), m.group(2), m.group(3)
        if bare is not None and bare in ("OR", "|"):
            pending_or = bool(clauses)
            continue
        if bare is not None and bare in ("AND", "&"):
            continue
        if bare is not None and bare == "NOT":
            negate = True
            continue
        atom = None
        if quoted is not None:
            words = tuple(w.lower() for w in WORDS.findall(fts_text(quoted)))
            if words:
                atom = ("phrase" if len(words) > 1 else "term", words)
            is_neg = bool(neg)
        else:
            is_neg = bare.startswith("-") and len(bare) > 1
            body = bare[1:] if is_neg else bare
            prefix = body.endswith("*")
            words = tuple(w.lower() for w in WORDS.findall(fts_text(body)))
            if words:
                if prefix and len(words) == 1 and len(words[0]) >= 3:
                    atom = ("prefix", words)
                else:
                    atom = ("phrase" if len(words) > 1 else "term", words)
        if atom is None:
            continue
        if any(len(w) > 64 for w in atom[1]):
            raise ValueError("Word too long")
        if negate or is_neg:
            exclude.append(atom)
            negate = pending_or = False
            continue
        if pending_or and clauses:
            clauses[-1].append(atom)
        else:
            clauses.append([atom])
        pending_or = False
    atoms = sum(len(c) for c in clauses) + len(exclude)
    if not clauses:
        raise ValueError(
            "Provide at least one word to find (exclusions alone are not enough)"
        )
    if atoms > MAX_ATOMS:
        raise ValueError(f"At most {MAX_ATOMS} words or phrases")
    return {"clauses": clauses, "exclude": exclude}


def render_atom(atom, phrases=True):
    """FTS5 syntax for one atom. Words are [^\\W_]+ only, so quoting is safe."""
    kind, words = atom
    if kind == "prefix":
        return f'"{words[0]}"*'
    if kind == "phrase" and not phrases:
        return "(" + " AND ".join(f'"{w}"' for w in words) + ")"
    return '"' + " ".join(words) + '"'


def to_match(parsed, phrases=True):
    """FTS5 MATCH expression. phrases=False (old detail=none shards) degrades a phrase to
    all of its words."""
    parts = []
    for clause in parsed["clauses"]:
        rendered = [render_atom(a, phrases) for a in clause]
        parts.append(
            rendered[0] if len(rendered) == 1 else "(" + " OR ".join(rendered) + ")"
        )
    expr = " AND ".join(parts)
    for atom in parsed["exclude"]:
        expr = f"({expr}) NOT {render_atom(atom, phrases)}"
    return expr


def positive_atoms(parsed):
    seen = []
    for clause in parsed["clauses"]:
        for atom in clause:
            if atom not in seen:
                seen.append(atom)
    return seen


def has_phrase(parsed):
    return any(a[0] == "phrase" for c in parsed["clauses"] for a in c) or any(
        a[0] == "phrase" for a in parsed["exclude"]
    )


def looks_like_signature(text):
    text = (text or "").strip()
    return 4 <= len(text) <= 60 and bool(SIG_LIKE.search(text))


# ---------------------------------------------------------------- filters


def _split(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = value
    else:
        items = str(value).split(",")
    return [s.strip() for s in items if s and s.strip()]


def parse_filters(
    court=None, kind=None, date_from=None, date_to=None, source=None, sources=SOURCES
):
    """Validated filters. court accepts types (NSA, WSA, SN, TK, SA, SO, SR, KIO, NSA-OZ,
    unknown), groups (powszechne, administracyjne), keys ('sa:szczecinie') or names
    ('Sąd Apelacyjny w Szczecinie'). kind accepts Polish names or SAOS codes. Dates are
    YYYY, YYYY-MM or YYYY-MM-DD, inclusive."""
    out = {"court_type": [], "court_key": [], "kind": [], "source": []}
    for value in _split(court):
        upper = value.upper()
        if upper in COURT_TYPES or value == "unknown":
            out["court_type"].append("unknown" if value == "unknown" else upper)
        elif value.lower() in COURT_GROUPS:
            out["court_type"].extend(COURT_GROUPS[value.lower()])
        elif ":" in value and len(value) <= 80:
            out["court_key"].append(value.lower())
        else:
            key = court_key(value)
            if key == "unknown":
                raise ValueError(f"Unknown court {value!r}")
            if ":" in key:
                out["court_key"].append(key)
            else:
                out["court_type"].append(court_type(key))
    for value in _split(kind):
        low = value.lower()
        low = KIND_ALIASES.get(low, low)
        if low not in KINDS:
            raise ValueError(f"Unknown judgment type {value!r}")
        out["kind"].append(low)
    for value in _split(source):
        if value not in sources:
            raise ValueError(f"Unknown source {value!r}")
        out["source"].append(value)
    out["date_from"] = _bound(date_from, False)
    out["date_to"] = _bound(date_to, True)
    if out["date_from"] and out["date_to"] and out["date_from"] > out["date_to"]:
        raise ValueError("date_from is after date_to")
    for k in ("court_type", "court_key", "kind", "source"):
        out[k] = sorted(set(out[k]))
    return out


def _bound(value, upper):
    if value in (None, ""):
        return None
    value = str(value).strip()
    m = re.fullmatch(r"(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?", value)
    if not m:
        raise ValueError(
            f"Invalid date {value!r}, expected YYYY, YYYY-MM or YYYY-MM-DD"
        )
    y, mo, d = int(m[1]), m[2], m[3]
    try:
        if d:
            return date(y, int(mo), int(d)).isoformat()
        if mo:
            if upper:
                nxt = date(y + (mo == "12"), int(mo) % 12 + 1, 1)
                return date.fromordinal(nxt.toordinal() - 1).isoformat()
            return date(y, int(mo), 1).isoformat()
        return f"{y:04d}-12-31" if upper else f"{y:04d}-01-01"
    except ValueError:
        raise ValueError(f"Invalid date {value!r}") from None


def dated(filters):
    return bool(filters["date_from"] or filters["date_to"])


def where_sql(filters, alias="d", with_date=True, meta=False):
    """SQL fragment (starting with ' AND ') and parameters for the filter table of a shard
    or, with meta=True, for meta.sqlite (where the normalised type is kind_norm)."""
    sql, params = [], []
    for col in ("court_type", "court_key", "kind", "source"):
        vals = filters[col]
        if vals:
            name = "kind_norm" if meta and col == "kind" else col
            sql.append(f"{alias}.{name} IN ({','.join('?' * len(vals))})")
            params += vals
    if with_date and dated(filters):
        sql.append(f"{alias}.date BETWEEN ? AND ?")
        params += [
            filters["date_from"] or "0000-00-00",
            filters["date_to"] or "9999-99-99",
        ]
    return "".join(" AND " + s for s in sql), params


def shard_possible(stats, filters):
    """False when a shard cannot hold a matching record (per-shard statistics)."""
    for col in ("court_type", "court_key", "kind", "source"):
        if filters[col] and not set(filters[col]) & set(stats[col]):
            return False
    if dated(filters):
        lo, hi = stats["min_date"], stats["max_date"]
        if lo is None:
            return False
        if filters["date_from"] and hi < filters["date_from"]:
            return False
        if filters["date_to"] and lo > filters["date_to"]:
            return False
    return True


# ---------------------------------------------------------------- build

META_SCHEMA = """
CREATE TABLE docs(id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_id TEXT,
  origin TEXT NOT NULL, signature TEXT, raw_date TEXT, date TEXT, date_status TEXT NOT NULL,
  date_from_header INTEGER NOT NULL DEFAULT 0, court TEXT, court_key TEXT NOT NULL,
  court_type TEXT NOT NULL, court_inferred INTEGER NOT NULL DEFAULT 0, kind TEXT,
  kind_norm TEXT NOT NULL, cluster INTEGER, text_bytes INTEGER, shard TEXT);
CREATE TABLE sigs(key TEXT NOT NULL, id INTEGER NOT NULL);
CREATE TABLE shards(name TEXT PRIMARY KEY, source TEXT, first_id INTEGER, last_id INTEGER,
  records INTEGER, min_date TEXT, max_date TEXT, court_types TEXT, court_keys TEXT,
  kinds TEXT);
CREATE TABLE segments(name TEXT PRIMARY KEY, path TEXT, sha256 TEXT, records INTEGER);
CREATE TABLE info(key TEXT PRIMARY KEY, value TEXT);
"""
META_INDEXES = """
CREATE INDEX docs_date ON docs(date);
CREATE INDEX docs_type_date ON docs(court_type, date);
CREATE INDEX docs_key_date ON docs(court_key, date);
CREATE INDEX docs_kind_date ON docs(kind_norm, date);
CREATE INDEX docs_source_date ON docs(source, date);
CREATE INDEX docs_type_kind_date ON docs(court_type, kind_norm, date);
CREATE INDEX docs_cluster ON docs(cluster) WHERE cluster IS NOT NULL;
CREATE INDEX docs_shard ON docs(shard, id);
CREATE INDEX sigs_key ON sigs(key, id);
CREATE INDEX sigs_id ON sigs(id);
"""
SHARD_SCHEMA = """
PRAGMA journal_mode=OFF;
PRAGMA synchronous=OFF;
PRAGMA cache_size=-64000;
CREATE VIRTUAL TABLE idx USING fts5(head, body, content='',
  tokenize='unicode61 remove_diacritics 2');
CREATE TABLE docs(id INTEGER PRIMARY KEY, date TEXT, court_type TEXT, court_key TEXT,
  kind TEXT, source TEXT, cluster INTEGER);
CREATE TABLE progress(first_id INTEGER, last_id INTEGER, indexed INTEGER, bytes INTEGER);
"""


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _publish(tmp, dest):
    with closing(sqlite3.connect(tmp)) as db:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError(f"quick_check failed for {tmp}")
    winfs.replace(tmp, dest)


def segment_name(path):
    return Path(path).resolve().name


def inputs(judgments, dedup, segments, as_of):
    """Fingerprint of everything the index is derived from (manifest 'inputs')."""
    cat = Path(judgments) / "judgments.sqlite"
    found = {
        "scheme": SCHEME,
        "catalog_sha256": sha256(cat),
        "as_of": as_of.isoformat(),
    }
    if dedup:
        found["dedup_mapping_sha256"] = sha256(Path(dedup) / "mapping.sqlite")
    found["segments"] = {
        segment_name(s): sha256(Path(s) / "segment.sqlite") for s in segments or ()
    }
    return found


def _common_courts(conn):
    best = {}
    for code, court, n in conn.execute(
        """SELECT substr(source_id,1,8), court, count(*) FROM documents
        WHERE source='pl-court-enriched' AND court IS NOT NULL GROUP BY 1,2"""
    ):
        if n > best.get(code, (None, 0))[1]:
            best[code] = (court, n)
    return {k: v[0] for k, v in best.items()}


def _uzp_headers(data, conn):
    """uzp-kio: organ from the 'author' column; signature and date from the text header
    when the catalogue has none (as in tools.judgments_dedup). Read-only."""
    import pyarrow.parquet as pq

    out = {}
    paths = [r[0] for r in conn.execute(
        "SELECT DISTINCT path FROM documents WHERE source='uzp-kio' ORDER BY path"
    )]  # fmt: skip
    for path in paths:
        rows = conn.execute(
            """SELECT rowid,row_index,signature,decision_date FROM documents
            WHERE source='uzp-kio' AND path=? ORDER BY row_index""",
            (path,),
        ).fetchall()
        table = pq.read_table(Path(data) / path, columns=["author", "text"])
        authors, texts = table.column("author"), table.column("text")
        for rid, idx, sig, day in rows:
            author = authors[idx].as_py()
            hsig = hdate = None
            if not sig or not day:
                text = texts[idx].as_py() or ""
                hsig = None if sig else header_signature(text)
                hdate = None if day else header_date(text)
            out[rid] = (author, hsig, hdate)
    return out


def build_meta(judgments, data, out, dedup=None, segments=(), as_of=None):
    """meta.sqlite: one row per catalogue and segment record. Returns shard jobs."""
    as_of = as_of or date.today()
    cat = Path(judgments) / "judgments.sqlite"
    dest = Path(out) / "meta.sqlite"
    tmp = dest.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    cluster = {}
    if dedup:
        with closing(ro(Path(dedup) / "mapping.sqlite")) as m:
            cluster = dict(
                m.execute(
                    """SELECT m.rid,m.canonical FROM members m JOIN clusters c
                    USING(canonical) WHERE c.consistent=1"""
                )
            )
    seg_rows = []
    for seg in segments or ():
        with closing(ro(Path(seg) / "segment.sqlite")) as s:
            rows = s.execute(
                """SELECT id,source,source_id,signature,decision_date,court,kind,text_bytes,
                dedup,dedup_target FROM documents ORDER BY id"""
            ).fetchall()
        seg_rows.append((segment_name(seg), Path(seg), rows))
        for row in rows:
            rid, dedup_status, target = row[0], row[8], row[9]
            if dedup_status and dedup_status.startswith("present") and target:
                root = cluster.get(target, target)
                cluster[target] = root
                cluster[rid] = root
    with closing(ro(cat)) as conn, closing(sqlite3.connect(tmp)) as db:
        db.executescript(
            "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + META_SCHEMA
        )
        courts = _common_courts(conn)
        uzp = _uzp_headers(data, conn) if data else {}
        jobs = []

        def rows():
            for (
                rid,
                src,
                sid,
                sig,
                day,
                court,
                kind,
                size,
                path,
                _idx,
                _orig,
            ) in conn.execute(
                """SELECT rowid,source,source_id,signature,decision_date,court,kind,
                text_bytes,path,row_index,original_id FROM documents ORDER BY rowid"""
            ):
                inferred = from_header = 0
                if src == "uzp-kio":
                    author, hsig, hdate = uzp.get(rid, (None, None, None))
                    if hsig and not sig:
                        sig = hsig
                    if hdate and not day:
                        day, from_header = hdate, 1
                    key = court_key(author, sig) if author else court_key(None, sig)
                    court = author or court
                else:
                    if src == "pl-court-enriched" and not court and sid:
                        court = courts.get(sid[:8])
                        inferred = int(court is not None)
                    key = court_key(court, sig)
                iso, status = date_check(day, sig, as_of)
                yield (
                    rid, src, sid, "catalog", sig, day, iso, status, from_header,
                    court_name(court), key, court_type(key), inferred, kind,
                    kind_norm(src, kind), cluster.get(rid), size,
                    _shard_of(src, path, rid),
                )  # fmt: skip
            for name, _path, srows in seg_rows:
                for rid, src, sid, sig, day, court, kind, size, *_ in srows:
                    key = court_key(court, sig)
                    iso, status = date_check(day, sig, as_of)
                    yield (
                        rid, src, sid, "segment:" + name, sig, day, iso, status, 0,
                        court_name(court), key, court_type(key), 0, kind,
                        kind_norm(src, kind), cluster.get(rid), size, "seg-" + name,
                    )  # fmt: skip

        with db:
            db.executemany(f"INSERT INTO docs VALUES({','.join('?' * 18)})", rows())
            db.executemany(
                "INSERT INTO sigs VALUES(?,?)",
                (
                    (k, rid)
                    for rid, sig in db.execute(
                        "SELECT id,signature FROM docs"
                    ).fetchall()
                    for k in split_signatures(sig)
                ),
            )
            for name, path, srows in seg_rows:
                db.execute(
                    "INSERT INTO segments VALUES(?,?,?,?)",
                    (name, str(path), sha256(path / "segment.sqlite"), len(srows)),
                )
        db.executescript(META_INDEXES)
        with db:
            for (name,) in db.execute(
                "SELECT DISTINCT shard FROM docs ORDER BY shard"
            ).fetchall():
                q = db.execute
                first, last, n, lo, hi = q(
                    "SELECT min(id),max(id),count(*),min(date),max(date) FROM docs WHERE shard=?",
                    (name,),
                ).fetchone()
                src = q(
                    "SELECT source FROM docs WHERE shard=? LIMIT 1", (name,)
                ).fetchone()[0]

                def distinct(col, name=name):
                    return json.dumps(
                        [
                            r[0]
                            for r in db.execute(
                                f"SELECT DISTINCT {col} FROM docs WHERE shard=? ORDER BY 1",
                                (name,),
                            )
                        ]
                    )

                db.execute(
                    "INSERT INTO shards VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        name, src, first, last, n, lo, hi, distinct("court_type"),
                        distinct("court_key"), distinct("kind_norm"),
                    ),
                )  # fmt: skip
                jobs.append(name)
            db.execute("INSERT INTO info VALUES('as_of',?)", (as_of.isoformat(),))
            db.execute("INSERT INTO info VALUES('scheme',?)", (SCHEME,))
        db.execute("ANALYZE")
    _publish(tmp, dest)
    return jobs


def _shard_of(src, path, rid):
    """Shard name for a catalogue record: one per Parquet file, SAOS in fixed id blocks."""
    if src == "saos":
        return f"saos-{rid // SAOS_CHUNK:05d}"
    stem = Path(path).stem
    return f"{src}-{stem}"


def _texts(data, src, rows, segment=None):
    """Yield (id, text) in id order for rows (id, path, row_index, text_bytes)."""
    if segment is not None:
        with closing(ro(Path(segment) / "segment.sqlite")) as s:
            for rid, *_ in rows:
                body = s.execute("SELECT body FROM texts WHERE id=?", (rid,)).fetchone()
                yield rid, (body[0] if body else "")
        return
    if src == "saos":
        for rid, path, _idx, expected in rows:
            body = json.loads((Path(data) / path).read_bytes()).get("textContent") or ""
            if len(body.encode()) != expected:
                raise ValueError(f"Data mismatch at {rid}")
            yield rid, display_text("saos", body)[0]
        return
    import pyarrow.parquet as pq

    path = rows[0][1]
    parquet = pq.ParquetFile(Path(data) / path)
    expected = iter(rows)
    index = 0
    for batch in parquet.iter_batches(
        batch_size=256, columns=[TEXT_COLUMN[src]], use_threads=False
    ):
        for body in batch.column(0).to_pylist():
            rid, rpath, ridx, size = next(expected)
            if rpath != path or ridx != index:
                raise ValueError(f"Incorrect source locator at {rid}")
            body = body or ""
            if len(body.encode()) != size:
                raise ValueError(f"Data mismatch at {rid}")
            index += 1
            yield rid, body
    if next(expected, None) is not None:
        raise ValueError("Missing source rows")


KIND_LABEL = {k: k for k in KINDS if k not in ("unknown", "inne")}


def build_shard(task):
    judgments, data, out, name, segment = task
    dest = Path(out) / "fts" / f"{name}.sqlite"
    if dest.exists():
        return name, None
    tmp = dest.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    t0 = time.monotonic()
    with closing(ro(Path(out) / "meta.sqlite")) as meta:
        docs = meta.execute(
            """SELECT id,source,signature,court,kind_norm,date,court_type,court_key,cluster
            FROM docs WHERE shard=? ORDER BY id""",
            (name,),
        ).fetchall()
    info = {d[0]: d for d in docs}
    if segment is None:
        with closing(ro(Path(judgments) / "judgments.sqlite")) as cat:
            rows = cat.execute(
                "SELECT rowid,path,row_index,text_bytes FROM documents WHERE rowid BETWEEN ? AND ? ORDER BY rowid",
                (docs[0][0], docs[-1][0]),
            ).fetchall()
        if [r[0] for r in rows] != [d[0] for d in docs]:
            raise ValueError(f"Shard {name} is not a contiguous catalogue range")
    else:
        rows = [(d[0], None, None, None) for d in docs]
    src = docs[0][1]
    count = size = 0
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript(SHARD_SCHEMA)

        def emit():
            nonlocal count, size
            for rid, body in _texts(data, src, rows, segment):
                if not body.strip():
                    continue
                d = info[rid]
                head = " ".join(x for x in (d[2], d[3], KIND_LABEL.get(d[4])) if x)
                count += 1
                size += len(body.encode())
                yield rid, fts_text(head), fts_text(body)

        with db:
            db.executemany("INSERT INTO idx(rowid,head,body) VALUES(?,?,?)", emit())
            db.execute("INSERT INTO idx(idx) VALUES('optimize')")
            db.executemany(
                "INSERT INTO docs VALUES(?,?,?,?,?,?,?)",
                ((d[0], d[5], d[6], d[7], d[4], d[1], d[8]) for d in docs),
            )
            db.execute(
                "INSERT INTO progress VALUES(?,?,?,?)",
                (docs[0][0], docs[-1][0], count, size),
            )
    _publish(tmp, dest)
    return name, (count, size, round(time.monotonic() - t0, 1))


def build(judgments, data, out, dedup=None, segments=(), workers=8, as_of=None):
    """Build or resume the side index. Returns the manifest."""
    t0 = time.monotonic()
    judgments, out = Path(judgments), Path(out)
    as_of = as_of or date.today()
    segments = [Path(s) for s in segments or ()]
    if len({segment_name(s) for s in segments}) != len(segments):
        raise ValueError("Segment directory names must differ")
    found = inputs(judgments, dedup, segments, as_of)
    manifest_path = out / "manifest.json"
    (out / "fts").mkdir(parents=True, exist_ok=True)
    if manifest_path.exists():
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if old.get("inputs") != found:
            raise ValueError(
                "Inputs changed since this index was started, build into a new --out"
            )
    else:
        _write_json(manifest_path, {"inputs": found, "complete": False})
    meta_seconds = 0.0
    if not (out / "meta.sqlite").exists():
        t = time.monotonic()
        build_meta(judgments, data, out, dedup, segments, as_of)
        meta_seconds = round(time.monotonic() - t, 1)
    with closing(ro(out / "meta.sqlite")) as meta:
        names = [
            r[0] for r in meta.execute("SELECT name FROM shards ORDER BY records DESC")
        ]
        seg_paths = dict(meta.execute("SELECT name,path FROM segments"))
    _check_segment_ids(out)
    tasks = [
        (
            str(judgments),
            str(data) if data else None,
            str(out),
            n,
            seg_paths.get(n[4:]) if n.startswith("seg-") else None,
        )
        for n in names
        if not (out / "fts" / f"{n}.sqlite").exists()
    ]
    built = {}
    if workers <= 1:
        done = map(build_shard, tasks)
    else:
        pool = ProcessPoolExecutor(
            workers, mp_context=multiprocessing.get_context("spawn")
        )
        done = pool.map(build_shard, tasks)
    try:
        for name, stats in done:
            built[name] = stats
            print(name, stats, flush=True)
    finally:
        if workers > 1:
            pool.shutdown()
    manifest = status(out, found)
    manifest.update(
        inputs=found,
        complete=manifest["shards_built"] == manifest["shards_expected"],
        built_now=len(built),
        meta_seconds=meta_seconds,
        seconds=round(time.monotonic() - t0, 1),
    )
    _write_json(manifest_path, manifest)
    return manifest


def _check_segment_ids(out):
    with closing(ro(Path(out) / "meta.sqlite")) as meta:
        clash = meta.execute(
            "SELECT count(*) FROM (SELECT id FROM docs GROUP BY id HAVING count(*)>1)"
        ).fetchone()[0]
    if clash:
        raise ValueError("Record ids of segments collide")


def _write_json(path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    winfs.replace(tmp, path)


def status(out, found=None):
    out = Path(out)
    fts = sorted((out / "fts").glob("*.sqlite"))
    result = {"scheme": SCHEME, "shards_built": len(fts)}
    if (out / "meta.sqlite").exists():
        with closing(ro(out / "meta.sqlite")) as meta:
            q = meta.execute
            result["shards_expected"] = q("SELECT count(*) FROM shards").fetchone()[0]
            result["records"] = q("SELECT count(*) FROM docs").fetchone()[0]
            result["by_source"] = dict(q("SELECT source,count(*) FROM docs GROUP BY 1"))
            result["by_origin"] = dict(q("SELECT origin,count(*) FROM docs GROUP BY 1"))
            result["by_court_type"] = dict(
                q("SELECT court_type,count(*) FROM docs GROUP BY 1")
            )
            result["by_kind"] = dict(
                q("SELECT kind_norm,count(*) FROM docs GROUP BY 1")
            )
            result["by_date_status"] = dict(
                q("SELECT date_status,count(*) FROM docs GROUP BY 1")
            )
            result["clustered_records"] = q(
                "SELECT count(*) FROM docs WHERE cluster IS NOT NULL"
            ).fetchone()[0]
    else:
        result["shards_expected"] = None
    indexed = size = 0
    for p in fts:
        with closing(ro(p)) as db:
            _a, _b, n, b = db.execute("SELECT * FROM progress").fetchone()
        indexed, size = indexed + n, size + b
    result.update(
        indexed=indexed,
        text_bytes=size,
        bytes_on_disk=sum(p.stat().st_size for p in fts)
        + (
            (out / "meta.sqlite").stat().st_size
            if (out / "meta.sqlite").exists()
            else 0
        ),
    )
    return result


# ---------------------------------------------------------------- search


def idf(n_docs, n_hits):
    """FTS5's BM25 IDF, including its floor for terms in more than half of the rows."""
    value = math.log((n_docs - n_hits + 0.5) / (n_hits + 0.5))
    return max(1e-6, value)


class Index:
    """Read-only query engine over a built side index. Thread-safe for reads."""

    def __init__(self, out):
        self.out = Path(out)
        manifest = self.out / "manifest.json"
        if not manifest.exists():
            raise ValueError(f"No judgments index in {self.out}")
        self.manifest = json.loads(manifest.read_text(encoding="utf-8"))
        if not self.manifest.get("complete"):
            raise ValueError("Judgments index is incomplete, rerun the build command")
        self.meta = self.out / "meta.sqlite"
        with closing(ro(self.meta)) as db:
            self.shards = {}
            for row in db.execute("SELECT * FROM shards"):
                name, src, _f, _l, n, lo, hi, types, keys, kinds = row
                self.shards[name] = {
                    "path": self.out / "fts" / f"{name}.sqlite",
                    "source": [src],
                    "records": n,
                    "min_date": lo,
                    "max_date": hi,
                    "court_type": json.loads(types),
                    "court_key": json.loads(keys),
                    "kind": json.loads(kinds),
                }
            self.segments = {
                n: Path(p) for n, p in db.execute("SELECT name,path FROM segments")
            }
            self.as_of = dict(db.execute("SELECT key,value FROM info")).get("as_of")
        # source names a source filter accepts: the catalogue's, plus those of user
        # indexes (tools/user_judgments.py), whose shards are named per source
        self.sources = tuple(
            sorted(
                {*SOURCES, *(s for sh in self.shards.values() for s in sh["source"])}
            )
        )
        self.sizes = {}
        for name, s in self.shards.items():
            with closing(ro(s["path"])) as db:
                self.sizes[name] = db.execute(
                    "SELECT indexed FROM progress"
                ).fetchone()[0]
        self.total_rows = sum(self.sizes.values())
        self._df = {}
        self.pool = ThreadPoolExecutor(min(16, (os.cpu_count() or 4)))

    def close(self):
        self.pool.shutdown()

    # -- helpers
    def _conn(self, name):
        return ro(self.shards[name]["path"])

    def _df_shard(self, name, atom):
        """Documents of one shard that contain an atom (cached)."""
        key = (name, atom)
        if key not in self._df:
            with closing(self._conn(name)) as db:
                self._df[key] = db.execute(
                    "SELECT count(*) FROM idx WHERE idx MATCH ?", (render_atom(atom),)
                ).fetchone()[0]
        return self._df[key]

    def global_df(self, atom):
        return sum(self.pool.map(lambda n: self._df_shard(n, atom), list(self.shards)))

    def rows(self, ids):
        """Metadata rows for ids, as dicts, in the given order."""
        if not ids:
            return []
        with closing(ro(self.meta)) as db:
            db.row_factory = sqlite3.Row
            found = {}
            for chunk in range(0, len(ids), 500):
                part = ids[chunk : chunk + 500]
                for r in db.execute(
                    f"SELECT * FROM docs WHERE id IN ({','.join('?' * len(part))})",
                    part,
                ):
                    found[r["id"]] = dict(r)
        return [found[i] for i in ids if i in found]

    def members(self, cluster_ids):
        if not cluster_ids:
            return {}
        with closing(ro(self.meta)) as db:
            out = {}
            for c, rid, src, sid in db.execute(
                f"""SELECT cluster,id,source,source_id FROM docs WHERE cluster IN
                ({",".join("?" * len(cluster_ids))}) ORDER BY id""",
                list(cluster_ids),
            ):
                out.setdefault(c, []).append(
                    {"id": rid, "source": src, "source_id": sid}
                )
        return out

    def by_signature(self, text, filters, limit=500):
        key = normalize_signature(text)
        if not key:
            return []
        where, params = where_sql(filters, meta=True)
        with closing(ro(self.meta)) as db:
            return [
                (rid, day)
                for rid, day in db.execute(
                    f"""SELECT d.id,d.date FROM sigs s JOIN docs d ON d.id=s.id
                    WHERE s.key=?{where} ORDER BY d.date IS NULL, d.date DESC, d.id DESC LIMIT ?""",
                    (key, *params, limit),
                )
            ]

    # -- filters only
    def _filtered(self, filters, sort, n):
        where, params = where_sql(filters, meta=True)
        desc = sort != "date_asc"
        order = "d.date DESC, d.id DESC" if desc else "d.date ASC, d.id ASC"
        with closing(ro(self.meta)) as db:
            ids = [
                r[0]
                for r in db.execute(
                    f"SELECT d.id FROM docs d WHERE d.date IS NOT NULL{where} ORDER BY {order} LIMIT ?",
                    (*params, n),
                )
            ]
            if len(ids) < n and not dated(filters):
                ids += [
                    r[0]
                    for r in db.execute(
                        f"SELECT d.id FROM docs d WHERE d.date IS NULL{where} ORDER BY d.id {'DESC' if desc else 'ASC'} LIMIT ?",
                        (*params, n - len(ids)),
                    )
                ]
        return ids, len(ids) < n, True

    def _count_filtered(self, filters):
        where, params = where_sql(filters, meta=True)
        undated_where, undated_params = where_sql(filters, with_date=False, meta=True)
        with closing(ro(self.meta)) as db:
            total = db.execute(
                f"SELECT count(*) FROM docs d WHERE 1{where}", params
            ).fetchone()[0]
            excluded = (
                db.execute(
                    f"SELECT count(*) FROM docs d WHERE d.date IS NULL{undated_where}",
                    undated_params,
                ).fetchone()[0]
                if dated(filters)
                else None
            )
        return total, excluded

    # -- text
    def _shard_count(self, name, match, filters):
        where, params = where_sql(filters)
        with closing(self._conn(name)) as db:
            total = db.execute(
                f"SELECT count(*) FROM idx i JOIN docs d ON d.id=i.rowid WHERE idx MATCH ?{where}",
                (match, *params),
            ).fetchone()[0]
            excluded = None
            if dated(filters):
                uw, up = where_sql(filters, with_date=False)
                excluded = db.execute(
                    f"""SELECT count(*) FROM idx i JOIN docs d ON d.id=i.rowid
                    WHERE idx MATCH ? AND d.date IS NULL{uw}""",
                    (match, *up),
                ).fetchone()[0]
        return total, excluded

    def _also_terms(self, ids, match):
        """How many of ids (signature hits) also match the text query."""
        by_shard = {}
        for row in self.rows(ids):
            if row.get("shard") in self.shards:
                by_shard.setdefault(row["shard"], []).append(row["id"])
        found = 0
        for name, part in by_shard.items():
            with closing(self._conn(name)) as db:
                found += db.execute(
                    f"SELECT count(*) FROM idx WHERE idx MATCH ? AND rowid IN ({','.join('?' * len(part))})",
                    (match, *part),
                ).fetchone()[0]
        return found

    def _shard_page(self, name, match, filters, sort, k, offset):
        where, params = where_sql(filters)
        if sort == "relevance":
            order = "s, d.date DESC, i.rowid DESC"
        elif sort == "date_desc":
            order = "d.date IS NULL, d.date DESC, i.rowid DESC"
        else:
            order = "d.date IS NULL, d.date ASC, i.rowid ASC"
        score = f"bm25(idx,{W_HEAD},{W_BODY})" if sort == "relevance" else "0"
        with closing(self._conn(name)) as db:
            return db.execute(
                f"""SELECT i.rowid, {score} AS s, d.date FROM idx i JOIN docs d ON d.id=i.rowid
                WHERE idx MATCH ?{where} ORDER BY {order} LIMIT ? OFFSET ?""",
                (match, *params, k, offset),
            ).fetchall()

    def _components(self, name, atom, ids):
        with closing(self._conn(name)) as db:
            return dict(
                db.execute(
                    f"""SELECT rowid, bm25(idx,{W_HEAD},{W_BODY}) FROM idx WHERE idx MATCH ?
                    AND rowid IN ({",".join("?" * len(ids))})""",
                    (render_atom(atom), *ids),
                )
            )

    def _ranked(self, parsed, filters, sort, n):
        """Exact top-n (id, key, date) for a text query, plus (exhausted, exact)."""
        match = to_match(parsed)
        names = [s for s in self.shards if shard_possible(self.shards[s], filters)]
        if sort != "relevance":
            pages = self.pool.map(
                lambda s: self._shard_page(s, match, filters, sort, n, 0), names
            )
            merged = [(rid, day) for page in pages for rid, _s, day in page]
            desc = sort == "date_desc"
            merged.sort(
                key=lambda r: (
                    r[1] is None,
                    _neg_date(r[1]) if desc else (r[1] or ""),
                    -r[0] if desc else r[0],
                )
            )
            return [(rid, None, day) for rid, day in merged[:n]], len(merged) <= n, True
        atoms = positive_atoms(parsed)
        g_idf = {a: idf(self.total_rows, self.global_df(a)) for a in atoms}
        ratio = {}
        for s in names:
            ratio[s] = {
                a: g_idf[a] / idf(self.sizes[s], self._df_shard(s, a)) for a in atoms
            }
        state = {s: {"k": 0, "done": False, "last": 0.0} for s in names}
        scores = {}
        exact = True
        k = min(K_CAP, max(K_START, n + 10))
        while True:
            todo = [s for s in names if not state[s]["done"]]
            if not todo:
                break

            def fetch(s, k=k):
                got = self._shard_page(
                    s, match, filters, "relevance", k - state[s]["k"], state[s]["k"]
                )
                new = {}
                if got:
                    ids = [r[0] for r in got]
                    if len(atoms) == 1:
                        comps = {atoms[0]: {r[0]: r[1] for r in got}}
                    else:
                        comps = {a: self._components(s, a, ids) for a in atoms}
                    for rid, _local, day in got:
                        g = sum(ratio[s][a] * comps[a].get(rid, 0.0) for a in atoms)
                        new[rid] = (g, day)
                return s, got, new

            for s, got, new in self.pool.map(fetch, todo):
                scores.update(new)
                st = state[s]
                st["k"] += len(got)
                if got:
                    st["last"] = got[-1][1]
                if len(got) < k - (st["k"] - len(got)):
                    st["done"] = True  # shard exhausted
            ordered = sorted(scores.items(), key=lambda x: _rank_key(x[0], *x[1]))
            if len(ordered) >= n:
                threshold = -ordered[n - 1][1][0]
                for s in names:
                    st = state[s]
                    if st["done"]:
                        continue
                    bound = max(ratio[s].values()) * -st["last"]
                    if bound < threshold * (1 - 1e-9) - 1e-12:
                        st["done"] = True
            if k >= K_CAP:
                for s in names:
                    if not state[s]["done"]:
                        state[s]["done"] = True
                        exact = False
            k = min(K_CAP, k * 2)
        ordered = sorted(scores.items(), key=lambda x: _rank_key(x[0], *x[1]))
        top = [(rid, g, day) for rid, (g, day) in ordered[:n]]
        return top, len(ordered) <= n, exact

    def search(
        self,
        query="",
        court=None,
        kind=None,
        date_from=None,
        date_to=None,
        source=None,
        sort="relevance",
        limit=10,
        offset=0,
        collapse=True,
    ):
        """Filtered, ranked search. See module docstring for the score."""
        if sort not in ("relevance", "date_desc", "date_asc"):
            raise ValueError("sort: relevance, date_desc or date_asc")
        if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
            raise ValueError("Expected limit 1–100 and offset 0–10000")
        filters = parse_filters(court, kind, date_from, date_to, source, self.sources)
        text = (query or "").strip()
        if len(text) > 500:
            raise ValueError("Provide at most 500 characters")
        notes = []
        sig = self.by_signature(text, filters) if looks_like_signature(text) else []
        sig_ids = [rid for rid, _ in sig]
        parsed = None
        if text:
            try:
                parsed = parse_query(text)
            except ValueError:
                if not sig:
                    raise
        if (
            not text
            and not any(
                filters[k] for k in ("court_type", "court_key", "kind", "source")
            )
            and not dated(filters)
        ):
            raise ValueError("Provide a query or at least one filter")
        mode = (
            "filters"
            if parsed is None and not sig
            else ("signature" if sig else "terms")
        )
        effective = sort
        if parsed is not None and sort == "relevance":
            atoms = positive_atoms(parsed)
            if all(idf(self.total_rows, self.global_df(a)) <= 1e-6 for a in atoms):
                effective = "date_desc"
                notes.append(
                    "Wszystkie słowa występują w ponad połowie dokumentów, więc BM25 ich nie różnicuje; kolejność według daty."
                )
        if parsed is None and sort == "relevance":
            effective = "date_desc"
        need = offset + limit
        n = need + 10
        exact = True
        while True:
            if parsed is not None:
                text_top, exhausted, exact = self._ranked(parsed, filters, effective, n)
            elif not sig:
                ids, exhausted, exact = self._filtered(filters, effective, n)
                text_top = [(i, None, None) for i in ids]
            else:
                text_top, exhausted = [], True
            seen = set(sig_ids)
            combined = [(rid, None, "signature") for rid in sig_ids]
            combined += [
                (rid, g, "terms" if parsed else "filters")
                for rid, g, _d in text_top
                if rid not in seen
            ]
            rows = self.rows([c[0] for c in combined])
            by_id = {r["id"]: r for r in rows}
            pages = _collapse(combined, by_id) if collapse else [[c] for c in combined]
            if len(pages) >= need or exhausted or n > 40000:
                break
            n *= 2
        clusters = {by_id[g[0][0]]["cluster"] for g in pages[offset:need]} - {None}
        members = self.members(clusters) if collapse else {}
        results = []
        for group in pages[offset:need]:
            rid, g, how = group[0]
            row = dict(by_id[rid])
            item = {
                "id": rid,
                "source": row["source"],
                "source_id": row["source_id"],
                "signature": row["signature"],
                "decision_date": row["raw_date"],
                "date_status": row["date_status"],
                "court": row["court"],
                "court_key": row["court_key"],
                "court_type": row["court_type"],
                "kind": row["kind"],
                "kind_norm": row["kind_norm"],
                "origin": row["origin"],
                "match": how,
                "score": None if g is None else round(-g, 4),
            }
            if row["cluster"] is not None and collapse:
                others = [m for m in members.get(row["cluster"], []) if m["id"] != rid]
                item["also_in"] = others
            results.append(item)
        if parsed is not None:
            names = [s for s in self.shards if shard_possible(self.shards[s], filters)]
            counts = list(
                self.pool.map(
                    lambda s: self._shard_count(s, to_match(parsed), filters), names
                )
            )
            total = sum(c[0] for c in counts)
            total -= self._also_terms(sig_ids, to_match(parsed))  # counted once
            excluded = sum(c[1] for c in counts) if dated(filters) else None
        elif not sig:
            total, excluded = self._count_filtered(filters)
        else:
            total, excluded = 0, None
        result = {
            "match": mode,
            "query": text,
            "parsed": to_match(parsed) if parsed else None,
            "filters": {k: v for k, v in filters.items() if v},
            "sort": sort,
            "effective_sort": effective,
            "ranking": "bm25-global-idf" if effective == "relevance" else "date",
            "exact": exact,
            "collapse": collapse,
            "offset": offset,
            "limit": limit,
            "signature_matches": len(sig_ids),
            "total": total + len(sig_ids),
            "results": results,
            "notes": notes,
        }
        if dated(filters):
            result["excluded_defective_dates"] = excluded
            result["notes"].append(
                "Rekordy bez daty lub z wadliwą datą nie spełniają filtra dat; ich liczbę podaje excluded_defective_dates."
            )
        if collapse:
            result["notes"].append(
                "Duplikaty z klastrów same (C04) są zwinięte do jednego wyniku z listą also_in; total liczy rekordy przed zwinięciem."
            )
        return result

    def get(self, rid):
        rows = self.rows([rid])
        return rows[0] if rows else None

    def segment_text(self, rid):
        """(row, plain text) of a segment record, or None for catalogue ids."""
        row = self.get(rid)
        if row is None or not row["origin"].startswith("segment:"):
            return None
        path = self.segments[row["origin"].split(":", 1)[1]] / "segment.sqlite"
        with closing(ro(path)) as db:
            body = db.execute("SELECT body FROM texts WHERE id=?", (rid,)).fetchone()
        return row, (body[0] if body else "")


def _neg_date(day):
    """Sort key making later ISO dates come first."""
    return tuple(-ord(c) for c in day) if day else ()


def _rank_key(rid, g, day):
    return (g, _neg_date(day) if day else (1,), -rid)


def _collapse(combined, by_id):
    """Group entries by duplicate cluster; the first (best) member represents it."""
    groups, index = [], {}
    for entry in combined:
        row = by_id.get(entry[0])
        if row is None:
            continue
        c = row["cluster"]
        if c is not None and c in index:
            groups[index[c]].append(entry)
            continue
        if c is not None:
            index[c] = len(groups)
        groups.append([entry])
    return groups


# ---------------------------------------------------------------- CLI


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="action", required=True)
    b = sub.add_parser("build", help="build or resume the side index")
    b.add_argument("judgments", type=Path, help="catalogue directory ($J), read-only")
    b.add_argument(
        "--data", type=Path, required=True, help="source files ($SRC), read-only"
    )
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--dedup", type=Path, help="C04 dedup directory with mapping.sqlite")
    b.add_argument("--segment", type=Path, action="append", default=[])
    b.add_argument("--workers", type=int, default=8)
    b.add_argument(
        "--as-of", type=date.fromisoformat, help="date check reference (default today)"
    )
    st = sub.add_parser("status")
    st.add_argument("out", type=Path)
    s = sub.add_parser("search")
    s.add_argument("out", type=Path)
    s.add_argument("query", nargs="?", default="")
    s.add_argument("--court")
    s.add_argument("--kind")
    s.add_argument("--from", dest="date_from")
    s.add_argument("--to", dest="date_to")
    s.add_argument("--source")
    s.add_argument(
        "--sort", default="relevance", choices=("relevance", "date_desc", "date_asc")
    )
    s.add_argument("--limit", type=int, default=10)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--no-collapse", action="store_true")
    a = p.parse_args()
    if a.action == "build":
        result = build(
            a.judgments, a.data, a.out, a.dedup, a.segment, a.workers, a.as_of
        )
    elif a.action == "status":
        result = status(a.out)
        manifest = a.out / "manifest.json"
        if manifest.exists():
            result["manifest"] = json.loads(manifest.read_text(encoding="utf-8"))
    else:
        from tools.search_judgments import find  # the function MCP and web use

        try:
            result = find(
                None,
                a.query,
                index=a.out,
                court=a.court,
                kind=a.kind,
                date_from=a.date_from,
                date_to=a.date_to,
                source=a.source,
                sort=a.sort,
                limit=a.limit,
                offset=a.offset,
                collapse=not a.no_collapse,
            )
        except ValueError as err:
            p.exit(1, f"error: {err}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
