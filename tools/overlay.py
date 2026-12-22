"""Sync overlay next to the signed base: incremental update from ELI (beta.3, U04).

Layout (docs/BETA3.md, "Nakładka synchronizacji"); the base under D/releases/ is never
written:

    D/sync/state.json     cursor, last check, last success, base binding, retry queue
    D/sync/ACTIVE         name of the active generation (empty or missing: base only)
    D/sync/ACTIVE.log     one JSON line per switch (sync, rollback)
    D/sync/cache/json/    ELI records by ELI and changeDate
    D/sync/cache/pdf/     PDFs: O by file name, U by changeDate (a U file keeps its name
                          across new unified texts); kept until the generation is active,
                          then only those on the retry queue
    D/sync/gen-NNNN/      acts.sqlite, units.sqlite, lookup.sqlite, report.json; after
                          activation optionally qwen-small.sqlite (vectors of the
                          units, U09, tools/sync_vectors.py)

A generation is built in D/sync/.tmp-gen-NNNN-PID from a copy of the previous one,
validated (quick_check, FTS row counts, unique (eli, seq), units of every act with text,
lossless segmentation) and only then renamed and named in ACTIVE (atomic rename of a
temporary file). Killing the process at any point leaves the previous generation active;
downloaded files stay in the cache and the same command resumes without fetching them
again. A run without new ELI records does no work and creates no generation.

READ API (for Finder, Explorer, MCP; tools/retrieval.py and explorer.py wire it in U05):

    ov = overlay.open_active(D)      # Overlay, or None without an active generation
    ov.generation, ov.path           # "gen-0003", D/sync/gen-0003
    ov.acts_db, ov.units_db, ov.lookup_db   # paths (lookup: FTS5 words, words_current)
    ov.acts                          # {eli: row}: base columns of acts.sqlite plus
                                     #   text_state, status, scope, change_date, in_base,
                                     #   variant, kinds, new, pending, record (ELI JSON)
    ov.with_text                     # ELIs with units in the overlay
    ov.shadowed                      # ELIs of the base whose base units must be hidden
                                     #   (the overlay text replaces them)
    ov.history                       # ELIs the overlay moves out of the default scope
                                     #   (status outside STATUSES, e.g. repealed)
    ov.current                       # ELIs in the default scope according to the overlay
    ov.titles                        # {eli: title} of acts absent from the base
    ov.amended                       # {local amended eli: [new amending eli, ...]}
                                     #   (text not consolidated: the local text keeps
                                     #   the wording from before the amendment)
    ov.state                         # state.json
    ov.base_matches                  # False when the active base differs from the one
                                     #   the generation was built on; entries the new
                                     #   base already has (same or newer changeDate)
                                     #   are then left out of every set above
    ov.unit_ids(fragment_ids)        # {fragment id: stable unit_id} of overlay units

text_state: text_new (act absent from the base, text from the overlay), text_replaced
(base act, new text in the overlay), metadata_only (no new text: the base or an earlier
overlay text stands), needs_ocr (document without a text layer), failed (download or
extraction failed). The last two keep the act on the retry queue (`pending`); an
earlier text, if any, stays in use. Units: same schema as base units.sqlite, rowids
from 100 000 000; stable unit_id per fragment in table unit_ids, carried from the base
identity.sqlite or the previous generation by tools.identity.match.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

from tools import eli_changes as ec
from tools import winfs
from tools.identity import content, content_sha, match, revision_id, slug, unit_id
from tools.units import SEGMENTER, split_text

# How texts are read from the PDFs; another value in the active generation: see Context.open
TEXT_RULES = "raised-1"
OUTDATED = (
    "Teksty z ELI pobrała starsza wersja programu, która spłaszczała indeksy górne "
    "(art. 21¹ jako 211). Najbliższa synchronizacja pobierze je jeszcze raz."
)
SCHEMA = "lexscope-sync-1"
STATE_SCHEMA = "lexscope-sync-state-1"
FIRST_ROWID = 100_000_000
KEEP = 3  # generations kept on disk for rollback (the active one always)
MARGIN_DAYS = 1.0
EXIT = {
    "ok": 0,
    "error": 1,
    "usage": 2,
    "blocked": 3,  # no installation, or another sync holds the lock
    "partial": 4,  # generation active, some documents wait on the retry queue
    "integrity": 5,  # the new generation failed validation; previous one stays
    "interrupted": 6,  # stopped (Ctrl+C, request budget); the same command resumes
    "offline": 8,  # eli.gov.pl unreachable or refusing; nothing changed
}
TEXT_STATES = ("text_new", "text_replaced", "metadata_only", "needs_ocr", "failed")
ACT_COLUMNS = (
    "eli",
    "kind",
    "title",
    "entry",
    "source",
    "pdf_sha256",
    "text_sha256",
    "pages",
    "tokens",
    "amendments",
    "flags",
    "metadata",
    "text_state",
    "status",
    "scope",
    "change_date",
    "in_base",
    "variant",
    "file_name",
    "engine",
    "kinds",
    "new",
    "first_generation",
    "generation",
    "pending",
    "record",
)
ACTS_SQL = """
CREATE TABLE acts(eli TEXT PRIMARY KEY,kind TEXT,title TEXT,entry TEXT,source TEXT,
  pdf_sha256 TEXT,text_sha256 TEXT,pages INTEGER,tokens INTEGER,amendments INTEGER,
  flags TEXT,metadata TEXT,
  text_state TEXT NOT NULL,status TEXT,scope TEXT NOT NULL,change_date TEXT,
  in_base TEXT NOT NULL,variant TEXT,file_name TEXT,engine TEXT,kinds TEXT NOT NULL,
  new INTEGER NOT NULL,first_generation TEXT NOT NULL,generation TEXT NOT NULL,
  pending TEXT,record TEXT NOT NULL);
CREATE TABLE amendments(amending TEXT NOT NULL,amended TEXT NOT NULL,date TEXT,
  local TEXT,PRIMARY KEY(amending,amended));
CREATE TABLE changes(generation TEXT NOT NULL,eli TEXT NOT NULL,change_date TEXT,
  kind TEXT NOT NULL,detail TEXT NOT NULL,PRIMARY KEY(generation,eli));
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
"""
UNITS_SQL = """
CREATE TABLE units(
    id TEXT PRIMARY KEY,eli TEXT NOT NULL,label TEXT NOT NULL,seq INTEGER NOT NULL,
    page_start INTEGER NOT NULL,page_end INTEGER NOT NULL,flags TEXT NOT NULL,
    source TEXT NOT NULL,revision TEXT NOT NULL,body TEXT NOT NULL,
    UNIQUE(eli,seq), CHECK(page_start>=1 AND page_end>=page_start));
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX by_label ON units(eli,label,seq);
CREATE TABLE unit_ids(id TEXT PRIMARY KEY,unit_id TEXT NOT NULL UNIQUE,eli TEXT NOT NULL,
  slug TEXT NOT NULL,ordinal INTEGER NOT NULL,match TEXT NOT NULL,
  confidence REAL NOT NULL,revision_id TEXT NOT NULL);
CREATE TABLE retired_units(unit_id TEXT PRIMARY KEY,eli TEXT NOT NULL,slug TEXT NOT NULL,
  ordinal INTEGER NOT NULL,successor TEXT,successor_similarity REAL,
  generation TEXT NOT NULL);
"""
UNIT_COLUMNS = "id,eli,label,seq,page_start,page_end,flags,source,revision,body"
GEN_RE = re.compile(r"gen-(\d{4,})")
EXTRACT = None  # tests replace the PDF text function; default tools.pdftext.extract
AVERAGE_PDF = 400_000  # bytes, estimate for a document of unknown size


class Problem(Exception):
    def __init__(self, exit_name, code, message):
        super().__init__(message)
        self.exit_name, self.code = exit_name, code


def now_iso():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stderr(message):
    print(message, file=sys.stderr, flush=True)


def ro(path):
    return ec.ro(path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fsync_path(path):
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_atomic(path, data):
    from tools.pipeline import write_atomic as write

    write(path, data)


def write_json(path, obj):
    write_atomic(path, (json.dumps(obj, ensure_ascii=False, indent=1) + "\n").encode())


def disk_usage(folder):
    total, seen = 0, set()
    for p in Path(folder).rglob("*"):
        with contextlib.suppress(OSError):
            st = p.lstat()
            if p.is_file() and (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_size
    return total


def pdf_ok(path):
    from tools.audit_acts import pdf_ok as ok

    return ok(Path(path))


# Store -------------------------------------------------------------------------------------


class Store:
    def __init__(self, target):
        self.target = Path(target).expanduser().absolute()
        self.dir = self.target / "sync"
        self.cache = self.dir / "cache"
        self.marker = self.dir / "ACTIVE"
        self.state_file = self.dir / "state.json"

    def base_dir(self):
        from tools.pipeline import active

        marker = self.target / "releases" / "ACTIVE"
        release = active(marker)
        if release is None or not (release / "acts.sqlite").is_file():
            raise Problem(
                "blocked",
                "no_installation",
                f"Brak aktywnego wydania w {self.target} (releases/ACTIVE). Najpierw "
                "zainstaluj bazę: lexscope.py setup --target ...",
            )
        return release

    def active_name(self):
        if not self.marker.is_file():
            return None
        name = self.marker.read_text(encoding="utf-8").strip()
        return name if GEN_RE.fullmatch(name) and (self.dir / name).is_dir() else None

    def generations(self):
        if not self.dir.is_dir():
            return []
        return sorted(
            p.name
            for p in self.dir.iterdir()
            if p.is_dir() and GEN_RE.fullmatch(p.name)
        )

    def next_name(self):
        numbers = [int(GEN_RE.fullmatch(n)[1]) for n in self.generations()]
        return f"gen-{max(numbers, default=0) + 1:04d}"

    def load_state(self):
        if self.state_file.is_file():
            try:
                state = json.loads(self.state_file.read_text(encoding="utf-8"))
                if state.get("schema") == STATE_SCHEMA:
                    return state
            except ValueError:
                pass
        return {"schema": STATE_SCHEMA}

    def save_state(self, state):
        state["schema"] = STATE_SCHEMA
        state["updated"] = now_iso()
        write_json(self.state_file, state)

    def lock(self):
        from tools.pipeline import Lock

        return Lock(self.dir / ".lock", f"Synchronizacja {self.dir}")

    def switch(self, name, action, previous):
        write_atomic(self.marker, ((name or "") + "\n").encode())
        entry = {"time": now_iso(), "action": action, "from": previous, "to": name}
        with (self.dir / "ACTIVE.log").open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return entry

    def clean_temporary(self):
        if self.dir.is_dir():
            for p in self.dir.glob(".tmp-gen-*"):
                shutil.rmtree(p, ignore_errors=True)

    def json_path(self, eli, change_date):
        return self.cache / "json" / eli / (change_date.replace(":", "-") + ".json")

    def pdf_path(self, eli, variant, file_name, change_date):
        if variant == "U":  # the unified text keeps its file name across versions
            name = f"U-{change_date.replace(':', '-')}-{file_name}"
        else:
            name = f"{variant}-{file_name}"
        return self.cache / "pdf" / eli / name


def gen_meta(path):
    with closing(ro(Path(path) / "acts.sqlite")) as db:
        return {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM meta")}


def reconcile(store, state, active):
    """state.json mirrors the active generation; after a crash between the switch and
    the state write, the generation's own meta wins."""
    if active and state.get("generation") != active:
        meta = gen_meta(store.dir / active)
        state.update(
            generation=active,
            cursor=meta.get("cursor"),
            seen=meta.get("seen") or {},
        )
    if not active and state.get("generation"):
        state.update(generation=None, cursor=None, seen={})
    return state


# Reading a generation ------------------------------------------------------------------


def read_rows(gen_dir):
    if gen_dir is None:
        return {}
    with closing(ro(Path(gen_dir) / "acts.sqlite")) as db:
        rows = {r["eli"]: dict(r) for r in db.execute("SELECT * FROM acts")}
        with_units = set()
        with closing(ro(Path(gen_dir) / "units.sqlite")) as u:
            with_units = {e for (e,) in u.execute("SELECT DISTINCT eli FROM units")}
    for eli, row in rows.items():
        row["has_units"] = eli in with_units
    return rows


def records_for_classify(rows):
    """Overlay state per act in the form eli_changes.reference expects."""
    out = {}
    for eli, row in rows.items():
        record = json.loads(row["record"])
        out[eli] = {
            "status": row["status"],
            "change_date": row["change_date"],
            "variant": row["variant"],
            "pdf_sha256": row["pdf_sha256"],
            "notices": [r["id"] for r in ec.refs(record, "Inf. o tekście jednolitym")],
            "has_text": bool(row["text_sha256"]) or row["in_base"] != "absent",
            "new": bool(row["new"]),
            "title": row["title"],
        }
    return out


class Overlay:
    """Read view of the active generation (see the module docstring)."""

    def __init__(self, store, name, base_root=None):
        self.store, self.generation = store, name
        self.path = store.dir / name
        self.acts_db = self.path / "acts.sqlite"
        self.units_db = self.path / "units.sqlite"
        self.lookup_db = self.path / "lookup.sqlite"
        self.state = store.load_state()
        self.meta = gen_meta(self.path)
        rows = read_rows(self.path)
        self.base_matches = True
        if base_root is not None:
            base = ec.Base(base_root)
            self.base_matches = base.binding() == self.meta.get("base")
            if not self.base_matches:  # a newer base already has these records
                rows = {
                    e: r
                    for e, r in rows.items()
                    if not (
                        base.acts.get(e)
                        and (base.acts[e]["change_date"] or "")
                        >= (r["change_date"] or "")
                    )
                }
        self.acts = rows
        self.with_text = {e for e, r in rows.items() if r["has_units"]}
        self.shadowed = {e for e in self.with_text if rows[e]["in_base"] != "absent"}
        self.history = {e for e, r in rows.items() if r["scope"] == "history"}
        self.current = {e for e, r in rows.items() if r["scope"] == "current"}
        self.titles = {
            e: r["title"]
            for e, r in rows.items()
            if r["in_base"] == "absent" and r["scope"] != "outside"
        }
        self.amended = {}
        with closing(ro(self.acts_db)) as db:
            for amending, amended in db.execute(
                "SELECT amending,amended FROM amendments WHERE local<>'absent'"
                " ORDER BY amended,amending"
            ):
                if amending in rows:
                    self.amended.setdefault(amended, []).append(amending)

    def act(self, eli):
        return self.acts.get(eli)

    def unit_ids(self, fragment_ids):
        ids = list(dict.fromkeys(fragment_ids))
        if not ids:
            return {}
        with closing(ro(self.units_db)) as db:
            marks = ",".join("?" * len(ids))
            return dict(
                db.execute(
                    f"SELECT id,unit_id FROM unit_ids WHERE id IN ({marks})", ids
                )
            )


def open_active(target, check_base=True):
    """The active overlay generation of installation D, or None (base only)."""
    store = Store(target)
    name = store.active_name()
    if name is None:
        return None
    base_root = None
    if check_base:
        with contextlib.suppress(Problem):
            base_root = store.base_dir()
    return Overlay(store, name, base_root)


# Text and units ------------------------------------------------------------------------


def extract_text(path):
    if EXTRACT is not None:
        return EXTRACT(path)
    from tools.pdftext import extract

    return extract(path)


def text_flags(record, variant, pdf_flags, today):
    common = ["tentative", *pdf_flags]
    if variant == "O" and ec.refs(record, "Akty zmieniające"):
        common.append("original_with_amendments")
    entry = record.get("entryIntoForce")
    if not entry:
        common.append("unknown_entry")
    elif entry > today:
        common.append("future_entry")
    common.append("synced")
    return common


def segment(eli, record, variant, text, pdf_sha, pdf_flags, today):
    """Units of one text, as tools/units.entries builds them for the base."""
    text_sha = sha(text.encode())
    source = eli.replace("/", "-") + f"-{variant}.pdf"
    common = text_flags(record, variant, pdf_flags, today)
    rows, check = [], hashlib.sha256()
    for label, seq, first, last, specific, body in split_text(
        text, record.get("type") == "Rozporządzenie", eli=eli
    ):
        check.update(body.encode())
        fid = sha(f"v1:{eli}:{pdf_sha}:{text_sha}:{seq}:{label}".encode())
        rows.append(
            {
                "id": fid,
                "eli": eli,
                "label": label,
                "seq": seq,
                "page_start": first,
                "page_end": last,
                "flags": json.dumps(common + specific),
                "source": source,
                "revision": pdf_sha,
                "body": body,
            }
        )
    if check.hexdigest() != text_sha:
        raise ValueError(f"Lossy segmentation of {eli}")
    return text_sha, common, rows


def previous_units(eli, prev_dir, base_root):
    """Units of the text this one replaces (overlay, else base) with stable IDs, and the
    highest ordinal per slug ever issued for the act (base identity and overlay)."""
    old, ordinals = [], Counter()
    ident = base_root / "identity.sqlite" if base_root else None
    if ident and ident.is_file():
        with closing(ro(ident)) as db:
            release = db.execute(
                "SELECT value FROM meta WHERE key='release'"
            ).fetchone()
            for name, top in db.execute(
                "SELECT slug,max(ordinal) FROM units WHERE eli=? GROUP BY slug", (eli,)
            ):
                ordinals[name] = max(ordinals[name], top)
            base_rows = []
            if release:
                base_rows = db.execute(
                    """SELECT ur.unit_id,ur.fragment_id,ur.label,ur.seq,ur.content_sha256
                    FROM release_revisions rr JOIN unit_revisions ur
                    ON ur.revision_id=rr.revision_id
                    WHERE rr.release=? AND rr.eli=? ORDER BY ur.seq""",
                    (release[0], eli),
                ).fetchall()
    else:
        base_rows = []
    if prev_dir is not None:
        with closing(ro(prev_dir / "units.sqlite")) as db:
            for name, top in db.execute(
                """SELECT slug,max(ordinal) FROM (SELECT slug,ordinal FROM unit_ids
                WHERE eli=? UNION ALL SELECT slug,ordinal FROM retired_units WHERE eli=?)
                GROUP BY slug""",
                (eli, eli),
            ):
                ordinals[name] = max(ordinals[name], top)
            rows = db.execute(
                """SELECT i.unit_id,u.id,u.label,u.seq,u.body FROM units u
                JOIN unit_ids i ON i.id=u.id WHERE u.eli=? ORDER BY u.seq""",
                (eli,),
            ).fetchall()
            if rows:
                old = [
                    {
                        "unit_id": r[0],
                        "fragment_id": r[1],
                        "label": r[2],
                        "seq": r[3],
                        "sha": content_sha(r[4]),
                        "body": r[4],
                    }
                    for r in rows
                ]
                return old, ordinals, "overlay"
    if base_rows:
        with closing(ro(base_root / "units.sqlite")) as db:
            for r in base_rows:
                body = db.execute(
                    "SELECT body FROM units WHERE id=?", (r["fragment_id"],)
                ).fetchone()
                old.append(
                    {
                        "unit_id": r["unit_id"],
                        "fragment_id": r["fragment_id"],
                        "label": r["label"],
                        "seq": r["seq"],
                        "sha": r["content_sha256"],
                        "body": body[0] if body else None,
                    }
                )
        return old, ordinals, "base"
    return old, ordinals, None


def assign_ids(eli, rows, pdf_sha, text_sha, prev_dir, base_root):
    """[(fragment id, unit_id, slug, ordinal, match, confidence)], retired, revision."""
    rev = revision_id(eli, pdf_sha, text_sha, SEGMENTER)
    old, ordinals, _ = previous_units(eli, prev_dir, base_root)
    new = [
        {
            "label": r["label"],
            "seq": r["seq"],
            "sha": content_sha(r["body"]),
            "chars": len(content(r["body"])),
            "body": r["body"],
        }
        for r in rows
    ]
    pairs, possible = match(old, new) if old else ({}, {})
    out, names = [], {}
    for u in old:
        m = re.fullmatch(re.escape(eli) + r":(.+?)(?::(\d+))?", u["unit_id"])
        if m:
            names[u["unit_id"]] = (m[1], int(m[2] or 1))
    assigned = {}
    for j, r in enumerate(new):
        if j in pairs:
            i, kind, conf = pairs[j]
            uid = old[i]["unit_id"]
            name, ordinal = names.get(uid, (slug(r["label"]), 1))
        else:
            name = slug(r["label"])
            ordinals[name] += 1
            ordinal = ordinals[name]
            uid = unit_id(eli, name, ordinal)
            kind, conf = "new", 1.0
        assigned[j] = uid
        out.append((rows[j]["id"], uid, name, ordinal, kind, conf))
    matched = {i for i, _, _ in pairs.values()}
    retired = []
    for i, u in enumerate(old):
        if i in matched:
            continue
        succ, similarity = possible.get(i, (None, None))
        name, ordinal = names.get(u["unit_id"], (slug(u["label"]), 1))
        retired.append(
            (u["unit_id"], eli, name, ordinal, assigned.get(succ), similarity)
        )
    return out, retired, rev


# Planning and fetching -------------------------------------------------------------------


def pending_items(items, seen, rows, base):
    """Newest DU record per act that is not known yet (seen, overlay, base)."""
    out = []
    for item in ec.latest(items):
        eli, stamp = item["ELI"], item.get("changeDate") or ""
        if seen.get(eli) == stamp:
            continue
        row = rows.get(eli)
        if row and (row["change_date"] or "") >= stamp:
            continue
        b = base.acts.get(eli)
        if not row and b and (b["change_date"] or "") >= stamp:
            continue
        out.append(item)
    return out


def tasks_for(changes, rows):
    """Documents to fetch: actions of this run's changes, then the retry queue."""
    tasks, planned = [], set()
    for c in changes:
        if c["text"]["action"]:
            tasks.append(
                {
                    "eli": c["eli"],
                    "action": c["text"]["action"],
                    "variant": c["text"]["variant"],
                    "file": c["text"]["file"],
                    "change_date": c["dates"]["change_date"],
                    "record": c["record"],
                    "retry": False,
                }
            )
            planned.add(c["eli"])
    by_eli = {c["eli"]: c for c in changes}
    for eli, row in sorted(rows.items()):
        if row["pending"] and eli not in planned:
            p = json.loads(row["pending"])
            change = by_eli.get(eli)
            tasks.append(
                {
                    "eli": eli,
                    "action": p["action"],
                    "variant": p["variant"],
                    "file": p["file"],
                    "change_date": row["change_date"],
                    "record": change["record"] if change else json.loads(row["record"]),
                    "retry": True,
                    "attempts": p.get("attempts", 0),
                    "reason": p.get("reason"),
                }
            )
    return tasks


def estimate(task, base, store):
    path = store.pdf_path(
        task["eli"], task["variant"], task["file"], task["change_date"]
    )
    if pdf_ok(path):
        return 0, True
    act = base.acts.get(task["eli"])
    if act and act.get("pdf_size") and task["variant"] == "U":
        return int(act["pdf_size"]), False
    return AVERAGE_PDF, False


def obtain(task, store, client, base, rows, prev_dir, today, stats):
    """Download (or take from the cache), compare, extract and segment one document."""
    eli, variant = task["eli"], task["variant"]
    path = store.pdf_path(eli, variant, task["file"], task["change_date"])
    if pdf_ok(path):
        stats["cached_documents"] += 1
    else:
        raw = client.pdf(eli, variant, task["file"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.part")
        tmp.write_bytes(raw)
        winfs.replace(tmp, path)
        stats["downloaded_documents"] += 1
        stats["downloaded_bytes"] += len(raw)
    pdf_sha = ec.sha_file(path)
    row = rows.get(eli)
    b = base.acts.get(eli)
    if row and row["has_units"]:
        known = row["pdf_sha256"]
    else:
        known = b["pdf_sha256"] if b else None
    if known and pdf_sha == known:
        return {"state": "unchanged", "pdf_sha256": pdf_sha, "path": path}
    try:
        pt = extract_text(path)
    except Exception as e:  # noqa: BLE001 engine missing, damaged file, timeout
        return {
            "state": "failed",
            "reason": "extract_failed",
            "error": f"{type(e).__name__}: {e}"[:300],
            "path": path,
        }
    if pt.needs_ocr:
        return {
            "state": "needs_ocr",
            "reason": "needs_ocr",
            "error": "dokument bez warstwy tekstowej (" + ",".join(pt.flags) + ")",
            "pdf_sha256": pdf_sha,
            "path": path,
        }
    try:
        text_sha, flags, units = segment(
            eli, task["record"], variant, pt.text, pdf_sha, pt.flags, today
        )
        ids, retired, rev = assign_ids(
            eli, units, pdf_sha, text_sha, prev_dir, base.root
        )
    except Exception as e:  # noqa: BLE001 one bad document must not end the run
        return {
            "state": "failed",
            "reason": "extract_failed",
            "error": f"{type(e).__name__}: {e}"[:300],
            "path": path,
        }
    return {
        "state": "text",
        "pdf_sha256": pdf_sha,
        "text_sha256": text_sha,
        "pages": pt.pages,
        "engine": pt.engine,
        "flags": flags,
        "units": units,
        "ids": ids,
        "retired": retired,
        "revision_id": rev,
        "path": path,
    }


# Building a generation -----------------------------------------------------------------


def base_row(base_root, eli):
    with closing(ro(base_root / "acts.sqlite")) as db:
        row = db.execute("SELECT * FROM acts WHERE eli=?", (eli,)).fetchone()
        return dict(row) if row else None


def act_row(record, change, outcome, prev, base, gen_name, task):
    """One overlay acts row: the newest ELI record, the text in use and its state."""
    eli = record["ELI"]
    b = base.acts.get(eli)
    in_base = base.local(eli)
    status = record.get("status")
    if change is not None:
        scope = change["scope"]
        kinds = change["kinds"]
    else:
        scope = prev["scope"] if prev else ec.scope_of(record, bool(b), base)
        kinds = json.loads(prev["kinds"]) if prev else ["metadata_only"]
    kind = ec.act_kind(record) or (b["kind"] if b else None) or "other"
    files = ec.pdf_files(record)
    text_cols = dict.fromkeys(
        ("source", "pdf_sha256", "text_sha256", "pages", "tokens", "flags")
    )
    variant = file_name = engine = None
    has_prev_text = bool(prev and prev["has_units"])
    if outcome and outcome["state"] == "text":
        variant = task["variant"]
        text_cols.update(
            source=eli.replace("/", "-") + f"-{variant}.pdf",
            pdf_sha256=outcome["pdf_sha256"],
            text_sha256=outcome["text_sha256"],
            pages=outcome["pages"],
            flags=json.dumps(outcome["flags"]),
        )
        file_name, engine = task["file"], outcome["engine"]
        state = "text_replaced" if b else "text_new"
    else:
        if has_prev_text:
            for k in text_cols:
                text_cols[k] = prev[k]
            variant, file_name, engine = (
                prev["variant"],
                prev["file_name"],
                prev["engine"],
            )
            state = prev["text_state"]
            if state not in ("text_new", "text_replaced"):
                state = "text_replaced" if b else "text_new"
        elif b:
            full = base_row(base.root, eli)
            for k in text_cols:
                text_cols[k] = full[k]
            src = full["source"] or ""
            variant = "U" if src.endswith("-U.pdf") else "O" if src else None
            state = "metadata_only"
        else:
            state = "metadata_only"
        if outcome and outcome["state"] in ("needs_ocr", "failed"):
            state = outcome["state"]
        elif outcome is None and prev and prev["pending"] and change is None:
            state = prev["text_state"]
    if outcome and outcome["state"] == "unchanged" and task["variant"] == "U":
        file_name = task["file"]
    pending = None
    if outcome and outcome["state"] in ("needs_ocr", "failed"):
        attempts = (task.get("attempts") or 0) + 1
        pending = json.dumps(
            {
                "action": task["action"],
                "variant": task["variant"],
                "file": task["file"],
                "reason": outcome["reason"],
                "error": outcome.get("error"),
                "attempts": attempts,
            },
            ensure_ascii=False,
        )
    elif outcome is None and prev and change is None:
        pending = prev["pending"]
    amending = len(ec.refs(record, "Akty zmieniające"))
    scope_key = {"scope": "history"} if scope == "history" else {}
    if scope == "outside":
        scope_key = {"scope": "outside"}
    metadata = {
        "eli": eli,
        "kind": kind,
        "title": record.get("title"),
        "type": record.get("type"),
        "status": status,
        "promulgation": record.get("promulgation"),
        "announcement_date": record.get("announcementDate"),
        "change_date": record.get("changeDate"),
        **scope_key,
        "pdf": text_cols["source"],
        "entry": record.get("entryIntoForce"),
        "valid_from": record.get("validFrom"),
        "repeal_date": record.get("repealDate"),
        "in_force": record.get("inForce"),
        "amending_acts": amending,
        "files": {k: v for k, v in files.items() if k in ("O", "U")},
        "synced": True,
    }
    new = bool(prev and prev["new"]) or any(k in ec.NEW_KINDS for k in kinds)
    return {
        "eli": eli,
        "kind": kind,
        "title": record.get("title"),
        "entry": record.get("entryIntoForce"),
        **text_cols,
        "amendments": amending,
        "metadata": json.dumps(metadata, ensure_ascii=False),
        "text_state": state,
        "status": status,
        "scope": scope,
        "change_date": record.get("changeDate"),
        "in_base": in_base,
        "variant": variant,
        "file_name": file_name,
        "engine": engine,
        "kinds": json.dumps(kinds),
        "new": int(new),
        "first_generation": prev["first_generation"] if prev else gen_name,
        "generation": gen_name,
        "pending": pending,
        "record": json.dumps(record, ensure_ascii=False, sort_keys=True),
    }


def create_empty(folder):
    with closing(sqlite3.connect(folder / "acts.sqlite")) as db:
        db.executescript(ACTS_SQL)
        db.commit()
    with closing(sqlite3.connect(folder / "units.sqlite")) as db:
        db.executescript(UNITS_SQL)
        db.execute("INSERT INTO meta VALUES('segmenter',?)", (SEGMENTER,))
        db.commit()


def build_lookup(folder):
    """lookup.sqlite of the overlay: the same FTS5 tables, tokenizer and title folding
    as tools.retrieval.index, with words_current always present (default scope)."""
    from tools.build_snapshot import fold
    from tools.retrieval import LOOKUP_TOKENIZER, fingerprint, indexed_body

    target = folder / "lookup.sqlite"
    target.unlink(missing_ok=True)
    with (
        closing(sqlite3.connect(target)) as idx,
        closing(ro(folder / "units.sqlite")) as db,
        closing(ro(folder / "acts.sqlite")) as law,
    ):
        idx.executescript(
            f"""CREATE TABLE metadata(units TEXT,titles TEXT);
            CREATE VIRTUAL TABLE words USING fts5(title,body,content='', {LOOKUP_TOKENIZER});
            CREATE VIRTUAL TABLE words_current USING fts5(title,body,content='',
              {LOOKUP_TOKENIZER});"""
        )
        titles = {
            e: fold(t or "") for e, t in law.execute("SELECT eli,title FROM acts")
        }
        history = {
            e for (e,) in law.execute("SELECT eli FROM acts WHERE scope<>'current'")
        }
        idx.execute(
            "INSERT INTO metadata VALUES(?,?)",
            (fingerprint(folder / "units.sqlite"), fingerprint(folder / "acts.sqlite")),
        )
        rows = db.execute("SELECT rowid,eli,body,flags FROM units ORDER BY rowid")
        for i, e, body, flags in rows:
            values = (i, titles[e], indexed_body(body, flags))
            idx.execute("INSERT INTO words(rowid,title,body) VALUES(?,?,?)", values)
            if e not in history:
                idx.execute(
                    "INSERT INTO words_current(rowid,title,body) VALUES(?,?,?)", values
                )
        idx.execute("INSERT INTO words(words) VALUES('integrity-check')")
        idx.execute(
            "INSERT INTO words_current(words_current) VALUES('integrity-check')"
        )
        idx.commit()


def validate(folder):
    """Problems of a staged generation (empty list: valid)."""
    problems = []
    for name in ("acts", "units", "lookup"):
        with closing(ro(folder / f"{name}.sqlite")) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                problems.append(f"{name}.sqlite: quick_check failed")
    with (
        closing(ro(folder / "acts.sqlite")) as law,
        closing(ro(folder / "units.sqlite")) as db,
        closing(ro(folder / "lookup.sqlite")) as idx,
    ):
        acts = {r["eli"]: dict(r) for r in law.execute("SELECT * FROM acts")}
        n, low, dup = db.execute(
            "SELECT count(*),min(rowid),count(*)-count(DISTINCT eli||'#'||seq) FROM units"
        ).fetchone()
        if n and low < FIRST_ROWID:
            problems.append(f"units rowid below {FIRST_ROWID}")
        if dup:
            problems.append("duplicate (eli, seq) in units")
        per_act = dict(db.execute("SELECT eli,count(*) FROM units GROUP BY eli"))
        for eli in per_act.keys() - acts.keys():
            problems.append(f"units of {eli} without an acts row")
        for eli, a in acts.items():
            if a["text_state"] not in TEXT_STATES:
                problems.append(f"{eli}: unknown text_state {a['text_state']}")
            if a["text_state"] in ("text_new", "text_replaced") and not per_act.get(
                eli
            ):
                problems.append(f"{eli}: {a['text_state']} without units")
            if per_act.get(eli):
                h = hashlib.sha256()
                for (body,) in db.execute(
                    "SELECT body FROM units WHERE eli=? ORDER BY seq", (eli,)
                ):
                    h.update(body.encode())
                if h.hexdigest() != a["text_sha256"]:
                    problems.append(f"{eli}: units do not concatenate to the text")
        ids = db.execute(
            "SELECT count(*) FROM units u JOIN unit_ids i ON i.id=u.id"
        ).fetchone()[0]
        if ids != n:
            problems.append("units without a stable unit_id")
        words = idx.execute("SELECT count(*) FROM words_docsize").fetchone()[0]
        current = idx.execute("SELECT count(*) FROM words_current_docsize").fetchone()[
            0
        ]
        expected_current = sum(
            c for e, c in per_act.items() if acts[e]["scope"] == "current"
        )
        if words != n or current != expected_current:
            problems.append(
                f"FTS rows {words}/{current} differ from units {n}/{expected_current}"
            )
    return problems


def build_generation(store, prev_name, name, apply, meta, report, log):
    """Stage, validate and return the folder of a new generation (not yet active)."""
    tmp = store.dir / f".tmp-{name}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    if prev_name:
        for f in ("acts.sqlite", "units.sqlite"):
            shutil.copyfile(store.dir / prev_name / f, tmp / f)
    else:
        create_empty(tmp)
    with (
        closing(sqlite3.connect(tmp / "acts.sqlite")) as law,
        closing(sqlite3.connect(tmp / "units.sqlite")) as db,
    ):
        for eli in apply["drop"]:
            law.execute("DELETE FROM acts WHERE eli=?", (eli,))
            law.execute("DELETE FROM amendments WHERE amending=?", (eli,))
            db.execute("DELETE FROM unit_ids WHERE eli=?", (eli,))
            db.execute("DELETE FROM retired_units WHERE eli=?", (eli,))
            db.execute("DELETE FROM units WHERE eli=?", (eli,))
        top = db.execute("SELECT max(rowid) FROM units").fetchone()[0]
        rowid = max(FIRST_ROWID, (top or 0) + 1)
        marks = ",".join("?" * len(ACT_COLUMNS))
        for up in apply["acts"]:
            row = up["row"]
            law.execute(
                f"INSERT OR REPLACE INTO acts({','.join(ACT_COLUMNS)}) VALUES({marks})",
                [row[c] for c in ACT_COLUMNS],
            )
            if up.get("amends") is not None:
                law.execute("DELETE FROM amendments WHERE amending=?", (row["eli"],))
                law.executemany(
                    "INSERT OR REPLACE INTO amendments VALUES(?,?,?,?)",
                    [
                        (row["eli"], a["eli"], a["date"], a["local"])
                        for a in up["amends"]
                    ],
                )
            if up.get("change"):
                law.execute(
                    "INSERT OR REPLACE INTO changes VALUES(?,?,?,?,?)",
                    (
                        name,
                        row["eli"],
                        row["change_date"],
                        up["change"]["kind"],
                        json.dumps(up["change"], ensure_ascii=False),
                    ),
                )
            out = up.get("outcome")
            if out and out["state"] == "text":
                eli = row["eli"]
                db.execute("DELETE FROM unit_ids WHERE eli=?", (eli,))
                db.execute("DELETE FROM units WHERE eli=?", (eli,))
                for u in out["units"]:
                    db.execute(
                        f"INSERT INTO units(rowid,{UNIT_COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (rowid, *[u[c] for c in UNIT_COLUMNS.split(",")]),
                    )
                    rowid += 1
                db.executemany(
                    "INSERT INTO unit_ids VALUES(?,?,?,?,?,?,?,?)",
                    [(*i[:2], eli, *i[2:], out["revision_id"]) for i in out["ids"]],
                )
                db.executemany(
                    "INSERT OR REPLACE INTO retired_units VALUES(?,?,?,?,?,?,?)",
                    [(*r, name) for r in out["retired"]],
                )
        law.execute("DELETE FROM meta")
        law.executemany(
            "INSERT INTO meta VALUES(?,?)",
            [(k, json.dumps(v, ensure_ascii=False)) for k, v in meta.items()],
        )
        law.commit()
        db.commit()
        law.execute("VACUUM")
        db.execute("VACUUM")
    log("Indeks pełnotekstowy nakładki…")
    build_lookup(tmp)
    problems = validate(tmp)
    if problems:
        raise Problem(
            "integrity",
            "generation_invalid",
            "Nowa generacja nie przeszła kontroli (poprzednia zostaje aktywna): "
            + "; ".join(problems[:10]),
        )
    write_json(tmp / "report.json", report)
    for f in tmp.iterdir():
        fsync_path(f)
    fsync_path(tmp)
    final = store.dir / name
    winfs.replace(tmp, final)
    fsync_path(store.dir)
    return final


def prune(store, keep=KEEP):
    active = store.active_name()
    gens = store.generations()
    for name in gens[: max(0, len(gens) - keep)]:
        if name != active:
            shutil.rmtree(store.dir / name, ignore_errors=True)


# Runs ----------------------------------------------------------------------------------------


class Context:
    def __init__(self, target, client=None, log=stderr, today=None, margin=MARGIN_DAYS):
        self.store = Store(target)
        self.client = client
        self.log = log
        self.today = today or date.today().isoformat()
        self.margin = margin
        self.started = time.monotonic()

    def open(self, reread=True):
        """reread: texts extracted by older rules (flattened superscripts) are not carried
        over: the overlay is built again from the date of the base. check only says so."""
        self.base_root = self.store.base_dir()
        self.base = ec.Base(self.base_root)
        self.binding = self.base.binding()
        self.active = self.store.active_name()
        self.state = reconcile(self.store, self.store.load_state(), self.active)
        self.prev_dir = self.store.dir / self.active if self.active else None
        self.rows = read_rows(self.prev_dir)
        self.prev_meta = gen_meta(self.prev_dir) if self.prev_dir else {}
        self.rebase = bool(self.active) and self.prev_meta.get("base") != self.binding
        self.outdated = bool(self.active) and self.prev_meta.get("text") != TEXT_RULES
        self.parent = self.active
        if self.outdated and reread:
            self.rebase, self.rows, self.prev_dir, self.parent = True, {}, None, None
            self.state.update(cursor=None, seen={}, retry=[])
        self.drop = []
        if self.rebase:  # the new base has these records in the same or a newer version
            for eli, row in list(self.rows.items()):
                b = self.base.acts.get(eli)
                if b and (b["change_date"] or "") >= (row["change_date"] or ""):
                    self.drop.append(eli)
                    del self.rows[eli]
        cursors = [c for c in (self.state.get("cursor"), self.base.cursor) if c]
        self.cursor = max(cursors) if cursors else None
        if self.cursor and self.cursor[:19] > ec.cursor_cap():
            self.cursor = (
                ec.cursor_cap()
            )  # a future changeDate kept before the cap (U11)
        if not self.cursor:
            raise Problem(
                "error", "no_cursor", "Baza nie podaje daty zmian (change_date)"
            )
        self.since = ec.since_from(self.cursor, self.margin)
        self.seen = dict(self.state.get("seen") or {})
        return self

    def base_info(self):
        return {
            "release": self.binding.get("release"),
            "folder": self.binding.get("folder"),
            "as_of": self.base.as_of,
            "cursor": self.base.cursor,
        }

    def fetch(self):
        self.log(f"Sprawdzam zmiany w ELI od {self.since}…")
        items, info = self.client.changes(self.since)
        self.items, self.feed = items, info
        self.pending = pending_items(items, self.seen, self.rows, self.base)
        self.changes = ec.classify(
            self.pending, self.base, records_for_classify(self.rows)
        )
        return self.changes

    def feed_info(self):
        du = [i for i in self.items if i.get("publisher") == "DU"]
        stamps = [i.get("changeDate") or "" for i in self.items]
        return {
            "since": self.since,
            "items": len(self.items),
            "du_items": len(du),
            "du_acts": len({i.get("ELI") for i in du}),
            "new_records": len(self.pending),
            "newest_change": max(stamps) if stamps else None,
        }

    def cost(self):
        c = self.client.cost if self.client else Counter()
        return {
            "requests": c["requests"],
            "bytes": c["bytes"],
            "errors": c["errors"],
            "retries": c["retries"],
        }


def task_reason(tasks, eli):
    for t in tasks:
        if t["eli"] == eli:
            return t.get("reason") if t["retry"] else "first_attempt"
    return None


def summarize(changes):
    """Lists for the report: new acts, status changes, unified texts, amended acts."""
    pub = [ec.public(c) for c in changes]
    short = [
        {
            k: c[k]
            for k in (
                "eli",
                "kind",
                "kinds",
                "title",
                "type",
                "status",
                "previous_status",
                "scope",
                "local",
                "dates",
                "link",
            )
        }
        | {
            "amends": [{"eli": a["eli"], "local": a["local"]} for a in c["amends"]],
            "text_action": c["text"]["action"],
        }
        for c in pub
    ]
    amended = {}
    for c in pub:  # only acts published after the base amend it after the base
        if c["kind"] not in ec.NEW_KINDS:
            continue
        for a in c["amends"]:
            if a["local"] in ("current", "history", "overlay"):
                amended.setdefault(
                    a["eli"], {"eli": a["eli"], "title": a["title"], "by": []}
                )
                amended[a["eli"]]["by"].append(c["eli"])
    return {
        "counts": ec.counts(changes),
        "counts_by_scope": {
            scope: ec.counts([c for c in changes if c["scope"] == scope])
            for scope in ("current", "history", "outside")
        },
        "new_acts": [
            {
                "eli": c["eli"],
                "title": c["title"],
                "type": c["type"],
                "kind": c["kind"],
                "scope": c["scope"],
                "link": c["link"],
                "promulgation": c["dates"]["promulgation"],
                "entry_into_force": c["dates"]["entry_into_force"],
                "amends": [a["eli"] for a in c["amends"]],
            }
            for c in pub
            if c["kind"] in ec.NEW_KINDS
        ],
        "status_changes": [
            {
                "eli": c["eli"],
                "title": c["title"],
                "from": c["previous_status"],
                "to": c["status"],
                "local": c["local"],
                "link": c["link"],
            }
            for c in pub
            if "status_changed" in c["kinds"] or "repealed" in c["kinds"]
        ],
        "unified_texts": [
            {
                "eli": c["eli"],
                "title": c["title"],
                "new_notices": c["new_notices"],
                "u_file": c["files"].get("U"),
                "link": c["link"],
            }
            for c in pub
            if "new_unified_text" in c["kinds"]
        ],
        "amended_local_acts": sorted(amended.values(), key=lambda a: a["eli"]),
        # in the base selection, but ELI has not published a PDF yet (textPDF false):
        # the text is fetched by a later sync, when the record changes again
        "awaiting_text": [
            {"eli": c["eli"], "title": c["title"], "link": c["link"]}
            for c in pub
            if c["scope"] != "outside"
            and not c["files"]
            and c["local"] not in ("base", "overlay")
        ],
        # every change except those of metadata alone (listed by ELI only)
        "changes": [c for c in short if c["kinds"] != ["metadata_only"]],
        "metadata_only": sorted(
            c["eli"] for c in short if c["kinds"] == ["metadata_only"]
        ),
    }


def check_message(body, ctx):
    c = body["counts"]
    if not c:
        return f"Brak nowych zmian w ELI od {ctx.since} (kursor z marginesem)."
    new = sum(c.get(k, 0) for k in ec.NEW_KINDS)
    in_base = sum(1 for a in body["new_acts"] if a["scope"] in ("current", "history"))
    status = c.get("repealed", 0) + c.get("status_changed", 0)
    return (
        f"Zmiany w ELI od ostatniej synchronizacji: {new} nowych aktów (w zakresie "
        f"bazy {in_base}), {status} zmian statusu (w tym {c.get('repealed', 0)} uchyleń"
        f" lub wygaśnięć), {c.get('new_unified_text', 0)} nowych tekstów jednolitych, "
        f"{c.get('metadata_only', 0)} zmian samych metadanych. Aby pobrać zmiany do "
        "lokalnej bazy: lexscope.py sync --yes --target D."
    )


def result(mode, exit_name, ctx=None, **body):
    out = {
        "schema": SCHEMA,
        "command": "sync",
        "mode": mode,
        "exit_code": EXIT[exit_name],
        "ok": exit_name in ("ok", "partial"),
        "status": exit_name,
    }
    if ctx is not None:
        out["target"] = str(ctx.store.target)
    out.update(body)
    return out


def failure(mode, ctx, problem):
    body = {"error": {"code": problem.code, "message": str(problem)}}
    if problem.exit_name == "offline":
        body["error"]["hint"] = (
            "Brak połączenia z eli.gov.pl lub odmowa serwera. Lokalna baza działa bez "
            "zmian; powtórz polecenie później."
        )
    elif problem.exit_name == "interrupted":
        body["error"]["hint"] = "Powtórz to samo polecenie, aby wznowić."
    elif problem.exit_name == "blocked":
        body["error"]["hint"] = "Nic nie zmieniono."
    if ctx is not None and ctx.client is not None:
        body["cost"] = ctx.cost()
    return result(mode, problem.exit_name, ctx, **body)


def source_problem(e):
    if isinstance(e, ec.BudgetExhausted):
        return Problem("interrupted", e.code, str(e))
    if isinstance(e, (ec.SourceUnavailable, ec.SourceRefused)):
        return Problem("offline", e.code, str(e))
    return Problem("offline", e.code, str(e))


def check(target, client, log=stderr, record=True, plan=False, today=None):
    """What changed in ELI since the last sync; no text is downloaded and the overlay
    is not written. record: store last_check in state.json (CLI only)."""
    mode = "dry-run" if plan else "check"
    ctx = Context(target, client, log, today)
    try:
        ctx.open(reread=plan)
        try:
            changes = ctx.fetch()
        except ec.SyncError as e:
            raise source_problem(e) from None
    except Problem as p:
        return failure(mode, ctx, p)
    body = {
        "base": ctx.base_info(),
        "overlay": {"generation": ctx.active, "cursor": ctx.state.get("cursor")},
        "checked_at": now_iso(),
        "feed": ctx.feed_info(),
        **summarize(changes),
        "notes": [ec.NOTE_CHANGE_DATE, ec.NOTE_AMENDING],
    }
    body["message"] = check_message(body, ctx)
    if ctx.outdated:
        body["text_outdated"] = True
        body["message"] += " " + OUTDATED
    if ctx.rebase:
        body["base_changed"] = {"dropped_overlay_entries": len(ctx.drop)}
    if plan:
        tasks = tasks_for(changes, ctx.rows)
        docs, total, cached = [], 0, 0
        for t in tasks:
            size, hit = estimate(t, ctx.base, ctx.store)
            total += size
            cached += hit
            docs.append(
                {
                    "eli": t["eli"],
                    "variant": t["variant"],
                    "file": t["file"],
                    "action": t["action"],
                    "retry": t["retry"],
                    "cached": hit,
                    "estimated_bytes": size,
                }
            )
        downloads = len(tasks) - cached
        interval = getattr(client, "interval", 0.35)
        seconds = downloads * (interval + 0.6) + total / 3e6 + len(tasks) * 0.5 + 5
        body["plan"] = {
            "documents": docs,
            "documents_to_fetch": downloads,
            "documents_cached": cached,
            "recheck_unified": sum(1 for t in tasks if t["action"] == "recheck_u"),
            "retry": sum(1 for t in tasks if t["retry"]),
            "estimated_bytes": total,
            "estimated_seconds": round(seconds),
            "estimate_basis": "rozmiar PDF z bazy dla ponownie sprawdzanych tekstów U, "
            f"{AVERAGE_PDF // 1000} kB dla pozostałych (ELI nie podaje rozmiaru)",
            "would_create_generation": bool(changes or tasks or ctx.rebase),
        }
        from tools import sync_vectors  # U09: local check only (config, Ollama tags)

        body["plan"]["vectors"] = sync_vectors.plan(ctx.store.target)
    body["cost"] = ctx.cost()
    if record:
        with contextlib.suppress(Exception):  # another sync may hold the lock
            ctx.store.dir.mkdir(parents=True, exist_ok=True)
            with ctx.store.lock():
                state = reconcile(
                    ctx.store, ctx.store.load_state(), ctx.store.active_name()
                )
                state["last_check"] = body["checked_at"]
                state["last_check_result"] = {
                    "new_records": len(changes),
                    "counts": body["counts"],
                }
                ctx.store.save_state(state)
    return result(mode, "ok", ctx, **body)


def idle_vectors(st):
    """Vectors state after a run without a new generation; a message only when unfinished."""
    if st.get("state") in ("partial", "missing"):
        st["message"] = (
            f"Wektory nowych tekstów: {st.get('units_with_vectors', 0)} z "
            f"{st.get('units', 0)} jednostek. Dokończy je kolejna synchronizacja ze "
            "zmianami albo: sync --yes --vectors-minutes 60."
        )
    return st


def sync(target, client, log=stderr, today=None, margin=MARGIN_DAYS, vectors=None):
    """Incremental sync into a new generation. Returns the result dict.

    vectors: the U09 step run after the ELI part while the lock is held (default
    tools.sync_vectors.ensure; False skips it): vectors of the active generation's
    units when semantic search and a matching local Ollama are present, else a
    reason. By default it runs only when this run built a new generation: on a CPU
    the first vectors take hours, and a sync with no changes in ELI must answer in
    seconds (U11). Then vectors only report their state (files, no model call); an
    explicit function (sync --yes --vectors-minutes N) also finishes them then."""
    ctx = Context(target, client, log, today, margin)
    try:
        ctx.store.dir.mkdir(parents=True, exist_ok=True)
        with ctx.store.lock():
            ctx.store.clean_temporary()
            before = ctx.store.active_name()
            try:
                out = _sync(ctx)
            except Problem as p:
                if p.exit_name != "offline":
                    raise
                out = failure("sync", ctx, p)
            active = ctx.store.active_name()
            if vectors is not False and active:
                from tools import sync_vectors

                if vectors is None and active == before:
                    out["vectors"] = idle_vectors(
                        sync_vectors.status(ctx.store.target, active)
                    )
                else:
                    out["vectors"] = (vectors or sync_vectors.ensure)(
                        ctx.store.target, ctx.log
                    )
            return out
    except Problem as p:
        return failure("sync", ctx, p)
    except KeyboardInterrupt:
        return failure(
            "sync",
            ctx,
            Problem(
                "interrupted",
                "interrupted",
                "Przerwano. Poprzednia generacja jest aktywna, pobrane pliki zostały "
                "w pamięci podręcznej.",
            ),
        )
    except Exception as e:
        from tools.pipeline import PipelineError

        if isinstance(e, PipelineError):  # the lock is held by another process
            return failure("sync", ctx, Problem("blocked", "locked", str(e)))
        raise


def _sync(ctx):
    ctx.open()
    started = now_iso()
    cursor_before = ctx.cursor
    try:
        changes = ctx.fetch()
    except ec.SyncError as e:
        raise source_problem(e) from None
    cap = ec.cursor_cap()
    stamps = [s for i in ctx.items if (s := i.get("changeDate")) and s[:19] <= cap]
    cursor_after = max([cursor_before, *stamps])
    tasks = tasks_for(changes, ctx.rows)
    store, state = ctx.store, ctx.state
    seen = {
        e: c
        for e, c in ctx.seen.items()
        if c >= ec.since_from(cursor_after, ctx.margin + 1)
    }
    for item in ec.latest(ctx.items):
        seen[item["ELI"]] = item.get("changeDate")
    if not changes and not tasks and not ctx.rebase:
        state.update(
            cursor=cursor_after,
            seen=seen,
            last_check=now_iso(),
            last_success=now_iso(),
            generation=ctx.active,
        )
        state["base"] = ctx.binding
        state["last_run"] = {
            "result": "no_changes",
            "finished": now_iso(),
            **ctx.cost(),
        }
        store.save_state(state)
        ctx.log("Brak nowych zmian w ELI od ostatniej synchronizacji.")
        return result(
            "sync",
            "ok",
            ctx,
            changed=False,
            message="Brak zmian w ELI od ostatniej synchronizacji. Nic nie pobrano.",
            base=ctx.base_info(),
            generation={"active": ctx.active, "created": False},
            cursor={"before": cursor_before, "after": cursor_after},
            feed=ctx.feed_info(),
            counts={},
            cost=ctx.cost(),
            duration_seconds=round(time.monotonic() - ctx.started, 1),
        )
    # Cache the ELI records of this run (audit trail, resume).
    for c in changes:
        p = store.json_path(c["eli"], c["dates"]["change_date"] or "none")
        if not p.is_file():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(c["record"], ensure_ascii=False), encoding="utf-8")
    # Documents: download or take from the cache, extract, segment.
    stats = Counter()
    outcomes = {}
    offline_streak, stop_reason = 0, None
    for n, task in enumerate(tasks, 1):
        eli = task["eli"]
        if stop_reason:
            outcomes[eli] = {
                "state": "failed",
                "reason": "download_failed",
                "error": stop_reason,
            }
            continue
        ctx.log(f"Dokument {n}/{len(tasks)}: {eli} ({task['variant']})")
        try:
            outcomes[eli] = obtain(
                task,
                store,
                ctx.client,
                ctx.base,
                ctx.rows,
                ctx.prev_dir,
                ctx.today,
                stats,
            )
            offline_streak = 0
        except ec.BudgetExhausted as e:
            raise Problem(
                "interrupted",
                e.code,
                f"{e}. Pobrane dokumenty są w pamięci podręcznej; powtórz polecenie.",
            ) from None
        except ec.SourceRefused as e:
            stop_reason = str(e)
            outcomes[eli] = {
                "state": "failed",
                "reason": "download_failed",
                "error": str(e),
            }
        except ec.SyncError as e:
            outcomes[eli] = {
                "state": "failed",
                "reason": "download_failed",
                "error": str(e),
            }
            if isinstance(e, ec.SourceUnavailable):
                offline_streak += 1
                if offline_streak >= 2:
                    stop_reason = "eli.gov.pl przestał odpowiadać"
    improved = any(
        o["state"] in ("text", "unchanged") or o.get("reason") != task_reason(tasks, e)
        for e, o in outcomes.items()
    )
    if not changes and not ctx.rebase and not improved:
        state.update(
            cursor=cursor_after,
            seen=seen,
            last_check=now_iso(),
            last_success=now_iso(),
            generation=ctx.active,
        )
        retry = state.get("retry") or []
        state["last_run"] = {
            "result": "retry_unchanged",
            "finished": now_iso(),
            **ctx.cost(),
        }
        store.save_state(state)
        return result(
            "sync",
            "partial" if any(r["reason"] != "needs_ocr" for r in retry) else "ok",
            ctx,
            changed=False,
            message="Brak nowych zmian w ELI. Dokumenty z kolejki ponowień nadal "
            "niedostępne; nie utworzono nowej generacji.",
            base=ctx.base_info(),
            generation={"active": ctx.active, "created": False},
            cursor={"before": cursor_before, "after": cursor_after},
            feed=ctx.feed_info(),
            counts={},
            retry=retry,
            cost=ctx.cost(),
            duration_seconds=round(time.monotonic() - ctx.started, 1),
        )
    # Rows of the new generation.
    name = store.next_name()
    by_eli = {c["eli"]: c for c in changes}
    task_by = {t["eli"]: t for t in tasks}
    apply = {"acts": [], "drop": list(ctx.drop)}
    for eli in sorted(by_eli.keys() | task_by.keys()):
        change = by_eli.get(eli)
        task = task_by.get(eli)
        prev = ctx.rows.get(eli)
        record = change["record"] if change else task["record"]
        outcome = outcomes.get(eli)
        skip = (
            change is not None
            and change["scope"] == "outside"
            and change["local"] not in ("base", "overlay")
            and change["kind"] not in ec.NEW_KINDS
        )
        if skip:
            continue  # an old act outside the base selection: reported, not stored
        row = act_row(record, change, outcome, prev, ctx.base, name, task)
        detail = None
        if change:
            detail = {
                k: v for k, v in ec.public(change).items() if k not in ("repeals",)
            }
        apply["acts"].append(
            {
                "row": row,
                "outcome": outcome,
                "amends": change["amends"] if change and row["new"] else None,
                "change": detail,
            }
        )
    summary = summarize(changes)
    text_new = [
        u["row"]["eli"]
        for u in apply["acts"]
        if (u["outcome"] or {}).get("state") == "text"
    ]
    replaced = [
        {
            "eli": u["row"]["eli"],
            "title": u["row"]["title"],
            "variant": u["row"]["variant"],
            "link": ec.link(u["row"]["eli"]),
            "units": len(u["outcome"]["units"]),
        }
        for u in apply["acts"]
        if (u["outcome"] or {}).get("state") == "text"
        and u["row"]["in_base"] != "absent"
    ]
    unchanged_u = sorted(e for e, o in outcomes.items() if o["state"] == "unchanged")
    retry = [
        {
            "eli": u["row"]["eli"],
            "title": u["row"]["title"],
            "reason": json.loads(u["row"]["pending"])["reason"],
            "error": json.loads(u["row"]["pending"]).get("error"),
            "attempts": json.loads(u["row"]["pending"]).get("attempts"),
            "link": ec.link(u["row"]["eli"]),
        }
        for u in apply["acts"]
        if u["row"]["pending"]
    ]
    retried_ok = sorted(
        t["eli"]
        for t in tasks
        if t["retry"]
        and outcomes.get(t["eli"], {}).get("state") in ("text", "unchanged")
    )
    meta = {
        "schema": SCHEMA,
        "generation": name,
        "parent": ctx.active,
        "created": now_iso(),
        "base": ctx.binding,
        "cursor": cursor_after,
        "seen": seen,
        "segmenter": SEGMENTER,
        "text": TEXT_RULES,
    }
    report = {
        "generation": name,
        "parent": ctx.active,
        "started": started,
        "base": ctx.base_info(),
        "cursor": {"before": cursor_before, "after": cursor_after},
        "feed": ctx.feed_info(),
        **{k: v for k, v in summary.items() if k != "changes"},
        "texts": {
            "new_or_replaced": len(text_new),
            "replaced_base_texts": replaced,
            "unified_rechecked_same": unchanged_u,
            "units_added": sum(
                len(u["outcome"]["units"])
                for u in apply["acts"]
                if (u["outcome"] or {}).get("state") == "text"
            ),
        },
        "retry": retry,
        "retried_ok": retried_ok,
        "documents": {
            "planned": len(tasks),
            "downloaded": stats["downloaded_documents"],
            "from_cache": stats["cached_documents"],
            "bytes_downloaded": stats["downloaded_bytes"],
        },
        "rebased": {"dropped": ctx.drop} if ctx.rebase else None,
        "notes": [ec.NOTE_AMENDING, ec.NOTE_CHANGE_DATE],
        "changes": summary["changes"],
    }
    ctx.log(f"Buduję generację {name}…")
    build_generation(store, ctx.parent, name, apply, meta, report, ctx.log)
    entry = store.switch(name, "sync", ctx.active)
    # The generation holds the texts now; only documents on the retry queue keep
    # their file (re-extraction without a new download).
    for out in outcomes.values():
        if out["state"] in ("text", "unchanged") and out.get("path"):
            with contextlib.suppress(OSError):
                out["path"].unlink()
    finished = now_iso()
    duration = round(time.monotonic() - ctx.started, 1)
    cost = ctx.cost()
    disk = disk_usage(store.dir)
    state.update(
        generation=name,
        cursor=cursor_after,
        seen=seen,
        last_check=finished,
        last_success=finished,
        base=ctx.binding,
        retry=retry,
    )
    state["last_run"] = {
        "result": "partial" if retry else "ok",
        "generation": name,
        "started": started,
        "finished": finished,
        "duration_seconds": duration,
        **cost,
    }
    store.save_state(state)
    prune(store)
    failed = [r for r in retry if r["reason"] != "needs_ocr"]
    exit_name = "partial" if failed else "ok"
    message = (
        f"Zsynchronizowano: {len(changes)} zmian w ELI, {len(summary['new_acts'])} nowych "
        f"aktów, {len(replaced)} tekstów zastąpionych, {len(summary['status_changes'])} "
        f"zmian statusu. Generacja {name}."
    )
    if retry:
        message += f" {len(retry)} dokumentów czeka na ponowienie."
    if summary["awaiting_text"]:
        message += (
            f" {len(summary['awaiting_text'])} nowych aktów nie ma jeszcze tekstu w ELI;"
            " zostaną pobrane przy kolejnej synchronizacji."
        )
    return result(
        "sync",
        exit_name,
        ctx,
        changed=True,
        message=message,
        generation={"active": name, "previous": ctx.active, "created": True, **entry},
        duration_seconds=duration,
        cost=cost,
        disk_bytes=disk,
        **{k: v for k, v in report.items() if k not in ("generation", "changes")},
    )


def status(target):
    store = Store(target)
    try:
        base_root = store.base_dir()
    except Problem as p:
        return failure("status", None, p)
    base = ec.Base(base_root)
    active = store.active_name()
    state = reconcile(store, store.load_state(), active)
    body = {
        "target": str(store.target),
        "base": {
            "release": base.meta.get("release"),
            "folder": base_root.name,
            "as_of": base.as_of,
            "cursor": base.cursor,
        },
        "overlay": None,
        "cursor": state.get("cursor") or base.cursor,
        "last_check": state.get("last_check"),
        "last_success": state.get("last_success"),
        "last_run": state.get("last_run"),
        "retry": state.get("retry") or [],
        "generations": store.generations(),
        "disk_bytes": disk_usage(store.dir) if store.dir.is_dir() else 0,
    }
    if active:
        ov = Overlay(store, active, base_root)
        states = Counter(r["text_state"] for r in ov.acts.values())
        with closing(ro(ov.units_db)) as db:
            units = db.execute("SELECT count(*) FROM units").fetchone()[0]
        body["overlay"] = {
            "generation": active,
            "created": ov.meta.get("created"),
            "cursor": ov.meta.get("cursor"),
            "acts": len(ov.acts),
            "text_states": dict(states),
            "units": units,
            "new_acts": len(ov.titles),
            "shadowed_base_acts": len(ov.shadowed),
            "moved_to_history": len(ov.history),
            "awaiting_text": sum(
                1
                for r in ov.acts.values()
                if r["in_base"] == "absent"
                and r["scope"] != "outside"
                and not r["text_sha256"]
                and not r["pending"]
            ),
            "base_matches": ov.base_matches,
        }
        from tools import sync_vectors  # U09: files only, no model call

        body["overlay"]["vectors"] = sync_vectors.status(store.target, active)
    body["message"] = f"Baza z {base.as_of}; " + (
        f"ostatnia synchronizacja {state.get('last_success')}, generacja {active}."
        if active
        else "synchronizacja z ELI jeszcze nie była uruchamiana."
    )
    return result("status", "ok", None, **body)


def rollback(target):
    store = Store(target)
    if not store.dir.is_dir():
        return failure(
            "rollback",
            None,
            Problem("blocked", "nothing", "Brak synchronizacji do wycofania."),
        )
    try:
        with store.lock():
            active = store.active_name()
            if not active:
                raise Problem(
                    "blocked", "nothing", "Brak aktywnej generacji do wycofania."
                )
            parent = gen_meta(store.dir / active).get("parent")
            if parent and not (store.dir / parent).is_dir():
                raise Problem(
                    "blocked",
                    "parent_missing",
                    f"Poprzednia generacja {parent} nie istnieje na dysku.",
                )
            entry = store.switch(parent, "rollback", active)
            state = store.load_state()
            state["generation"] = None  # reconcile from the generation now active
            state = reconcile(store, state, parent)
            if not parent:
                state.update(cursor=None, seen={}, retry=[])
            else:
                rows = read_rows(store.dir / parent)
                state["retry"] = [
                    {"eli": e, **json.loads(r["pending"])}
                    for e, r in rows.items()
                    if r["pending"]
                ]
            store.save_state(state)
    except Problem as p:
        return failure("rollback", None, p)
    except Exception as e:
        from tools.pipeline import PipelineError

        if isinstance(e, PipelineError):
            return failure("rollback", None, Problem("blocked", "locked", str(e)))
        raise
    message = (
        f"Wycofano {active}; aktywna jest {parent}."
        if parent
        else f"Wycofano {active}; wyszukiwanie korzysta tylko z bazy."
    )
    return result(
        "rollback",
        "ok",
        None,
        target=str(store.target),
        active=parent,
        previous=active,
        entry=entry,
        message=message,
    )


# CLI -----------------------------------------------------------------------------------------

USER_FLAGS = ("check", "dry_run", "yes", "status", "rollback", "json")
DEV_FLAGS = ("seed", "lists", "reuse", "ocr", "index", "notices", "alternate")


def options(p):
    """User-side flags of `lexscope.py sync` (the developer build keeps --out ...)."""
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="co się zmieniło w ELI, bez zapisu bazy"
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="plan: dokumenty, transfer, czas"
    )
    mode.add_argument("--status", action="store_true", help="stan synchronizacji")
    mode.add_argument(
        "--rollback", action="store_true", help="wróć do poprzedniej generacji"
    )
    p.add_argument(
        "--yes", action="store_true", help="wykonaj synchronizację (zapis nakładki)"
    )
    p.add_argument(
        "--target", type=Path, help="folder danych instalacji (setup --target)"
    )
    p.add_argument("--json", action="store_true", help="jeden obiekt JSON na stdout")
    p.add_argument(
        "--max-requests", type=int, help="najwyżej tyle zapytań do ELI w tym przebiegu"
    )
    p.add_argument(
        "--vectors-minutes",
        type=float,
        default=None,
        help="limit czasu liczenia wektorów nowych tekstów w tym przebiegu (domyślnie 4; "
        "0 pomija; resztę dokończy kolejne sync --yes)",
    )


def human(out):
    """Short Polish summary for a terminal (the JSON has everything)."""
    lines = []
    if out.get("error"):
        lines.append(f"Błąd ({out['error']['code']}): {out['error']['message']}")
        if out["error"].get("hint"):
            lines.append(out["error"]["hint"])
        if (out.get("vectors") or {}).get("message"):
            lines.append(out["vectors"]["message"])
        return "\n".join(lines)
    if out.get("message"):
        lines.append(out["message"])
    if out["mode"] in ("check", "dry-run", "sync") and "counts" in out:
        names = {
            "new_act": "nowe akty",
            "new_amending_act": "nowe akty zmieniające",
            "new_regulation": "nowe rozporządzenia",
            "repealed": "uchylone lub wygasłe",
            "status_changed": "zmiany statusu",
            "new_unified_text": "nowe teksty jednolite",
            "metadata_only": "tylko metadane",
        }
        if out["counts"]:
            lines.append(
                "Zmiany: "
                + ", ".join(f"{names[k]} {v}" for k, v in out["counts"].items())
            )
        for a in out.get("new_acts", [])[:40]:
            lines.append(f"  NOWY {a['eli']}: {a['title']} {a['link']}")
        for s in out.get("status_changes", [])[:40]:
            lines.append(f"  STATUS {s['eli']}: {s['from']} → {s['to']} {s['link']}")
        for t in (out.get("texts") or {}).get("replaced_base_texts", []):
            lines.append(f"  TEKST {t['eli']} ({t['variant']}): {t['title']}")
        for r in out.get("retry", []):
            lines.append(
                f"  PONOWIENIE {r['eli']}: {r['reason']} {r.get('error') or ''}"
            )
        if out.get("plan"):
            pl = out["plan"]
            lines.append(
                f"Plan: {pl['documents_to_fetch']} dokumentów do pobrania "
                f"(~{pl['estimated_bytes'] / 1e6:.1f} MB, ~{pl['estimated_seconds']} s), "
                f"{pl['documents_cached']} w pamięci podręcznej."
            )
            vec = pl.get("vectors") or {}
            if vec.get("state") == "ready":
                lines.append(
                    f"Wektory nowych tekstów: tak ({vec['model']} w lokalnej Ollamie)."
                )
            elif vec.get("reason") not in (None, "semantic_off"):
                lines.append(vec["message"])
        lines.extend(out.get("notes", []))
    if (out.get("vectors") or {}).get("message"):
        lines.append(out["vectors"]["message"])
    if out["mode"] == "status":
        lines.append(json.dumps(out.get("overlay"), ensure_ascii=False))
    return "\n".join(lines)


def cli(a, parser):
    """Exit code of user-side sync, or None when this is the developer build."""
    user = any(getattr(a, k, False) for k in USER_FLAGS) or getattr(a, "target", None)
    if not user:
        return None
    as_json = bool(getattr(a, "json", False))

    def finish(out):
        if as_json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(human(out))
        return out["exit_code"]

    def usage(message, parameter):
        out = result(
            "usage",
            "usage",
            None,
            error={"code": "usage", "parameter": parameter, "message": message},
        )
        if as_json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            print(f"error: {message}", file=sys.stderr)
        return EXIT["usage"]

    if getattr(a, "out", None) is not None:
        return usage(
            "--out to budowa deweloperska; nie łącz jej z --target, --check, --dry-run, "
            "--status, --rollback, --yes ani --json",
            "--out",
        )
    dev = [k for k in DEV_FLAGS if getattr(a, k, None)]
    if dev:
        return usage(
            f"opcje budowy deweloperskiej ({', '.join(dev)}) wymagają --out",
            "--" + dev[0].replace("_", "-"),
        )
    if getattr(a, "target", None) is None:
        return usage(
            "podaj --target D (folder danych instalacji), np. lexscope.py sync --check "
            "--target D; budowa deweloperska: sync --out DIR",
            "--target",
        )
    target = a.target
    if a.status:
        return finish(status(target))
    if a.rollback:
        return finish(rollback(target))
    client = ec.Client(max_requests=a.max_requests, log=stderr)
    if a.check:
        return finish(check(target, client))
    if a.dry_run or not a.yes:
        out = check(target, client, plan=True)
        if not a.dry_run and out["ok"]:
            out["message"] = (
                "Podgląd bez zapisu (brak --yes). Aby zsynchronizować, uruchom to samo "
                "polecenie z --yes."
            )
        return finish(out)
    minutes = a.vectors_minutes
    if minutes is not None and minutes <= 0:
        return finish(sync(target, client, vectors=False))
    if minutes is None:
        return finish(sync(target, client))
    from tools import sync_vectors

    def vectors(tgt, log):
        return sync_vectors.ensure(tgt, log, budget=minutes * 60)

    return finish(sync(target, client, vectors=vectors))
