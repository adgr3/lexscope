"""Resumable incremental import of new judgments into a separate segment.

The existing catalogue, Parquet files and FTS shards are never written. Each source gets its
own segment directory with:

    state.json      cursor (atomic write), counters, stop reason
    raw/*.json      every fetched page exactly as received (originals are preserved)
    segment.sqlite  documents (same columns as the catalogue plus checksum and dedup status),
                    revisions (append-only), texts (plain text), uncertain, and an FTS5
                    index built from converted plain text, never from raw HTML

Live network access needs --live. Sources without a documented API or explicit permission
also need --owner-approved and refuse to run otherwise. Examples:

    python -m tools.judgments_update sources
    python -m tools.judgments_update --out data/candidates/c04/saos run --source saos \
        --since 2026-12-01T00:00:00.000 --page-size 50 --max-pages 4 --max-records 200 --live \
        --catalog data/audit/judgments/judgments.sqlite --data "$SRC"
    python -m tools.judgments_update --out data/candidates/c04/saos status
    python -m tools.judgments_update --out data/candidates/c04/saos search "zachowek"
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from tools.judgment_identity import (
        classify,
        court_key,
        minhash,
        minhash_similarity,
        plain_text,
        shingles,
        split_signatures,
        text_hash,
        text_tokens,
    )
    from tools.judgment_text import display_text
except ImportError:  # python tools/judgments_update.py
    from judgment_identity import (
        classify,
        court_key,
        minhash,
        minhash_similarity,
        plain_text,
        shingles,
        split_signatures,
        text_hash,
        text_tokens,
    )
    from judgment_text import display_text

USER_AGENT = "lexscope-pilot/0.1"
ID_BASE = 1_000_000_000  # segment ids never collide with catalogue rowids


class Stop(Exception):
    """The server refused (403/429) or the run must end; the cursor stays resumable."""


class NotApproved(Exception):
    """Live access to a source without documented permission was requested without approval."""


# --------------------------------------------------------------------------- network


def atomic_write(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


class RateLimiter:
    """At least `interval` seconds between request starts. Clock and sleep are injectable."""

    def __init__(self, interval, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.last = None

    def wait(self):
        now = self.clock()
        if self.last is not None and now - self.last < self.interval:
            self.sleep(self.interval - (now - self.last))
            now = self.clock()
        self.last = now


def urllib_get(url, timeout=60):
    """Plain GET, no cookies, no authentication. Returns (status, body bytes)."""
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as res:
            return res.status, res.read()
    except HTTPError as e:
        return e.code, e.read() if e.fp else b""


class Http:
    """Single connection, rate limited, retry with backoff on 5xx and network errors,
    immediate stop on 403 and 429."""

    def __init__(
        self,
        interval=2.0,
        get=urllib_get,
        limiter=None,
        backoff=(5, 20, 60),
        sleep=time.sleep,
    ):
        self.limiter = limiter or RateLimiter(interval)
        self.get_raw, self.backoff, self.sleep = get, backoff, sleep
        self.requests = 0

    def get(self, url):
        for attempt in range(len(self.backoff) + 1):
            self.limiter.wait()
            self.requests += 1
            try:
                status, body = self.get_raw(url)
            except (URLError, TimeoutError, OSError) as e:
                status, body = None, str(e).encode()
            if status in (403, 429):
                raise Stop(f"HTTP {status} for {url}")
            if status == 200:
                return body
            if status is not None and 400 <= status < 500:
                raise Stop(f"HTTP {status} for {url}: {body[:200]!r}")
            if attempt < len(self.backoff):
                self.sleep(self.backoff[attempt])
        raise Stop(f"Giving up after retries: {url} ({status})")


# --------------------------------------------------------------------------- adapters


class Adapter:
    name = ""
    permitted = False  # documented API or explicit permission for automated access
    policy = ""

    def pages(self, state, http):
        raise NotImplementedError

    def records(self, payload):
        raise NotImplementedError


class SaosAdapter(Adapter):
    """SAOS dump API: https://www.saos.org.pl/help/index.php/dokumentacja-api/api-pobierania-danych
    Cursor: fixed query (sinceModificationDate, optional judgment date range) + pageNumber."""

    name = "saos"
    permitted = True
    policy = (
        "Documented public API intended for bulk download and synchronisation "
        "(sinceModificationDate). No rate limit or terms published. robots.txt has "
        "'Disallow: /api/'. Owner decides on full runs."
    )
    base = "https://www.saos.org.pl/api/dump/judgments"

    def query(self, state):
        q = {"pageSize": state["page_size"], "pageNumber": state["page"]}
        for key, param in (
            ("since", "sinceModificationDate"),
            ("judgment_start", "judgmentStartDate"),
            ("judgment_end", "judgmentEndDate"),
        ):
            if state.get(key):
                q[param] = state[key]
        q["withGenerated"] = "false"
        return self.base + "?" + urlencode(q)

    def done(self, payload, state):
        items = payload.get("items") or []
        if len(items) < state["page_size"]:
            return True
        links = payload.get("links")
        if not links:
            return False
        return not any(isinstance(x, dict) and x.get("rel") == "next" for x in links)

    def records(self, payload, courts=None):
        for item in payload.get("items") or []:
            yield saos_record(item, courts or {})


def saos_record(item, courts):
    """Map one SAOS judgment (dump or /judgments/{id} shape) to the catalogue columns."""
    source = item.get("source") or {}
    sigs = "; ".join(
        c["caseNumber"] for c in item.get("courtCases") or [] if c.get("caseNumber")
    )
    division = item.get("division") or {}
    court = (division.get("court") or {}).get("name")
    original_id = source.get("judgmentId")
    if not court and item.get("courtType") == "COMMON" and original_id:
        court = courts.get(str(original_id)[:8])
    if not court:
        court = item.get("courtType")
    body = item.get("textContent") or ""
    text, fmt = display_text("saos", body)
    canonical = json.dumps(item, ensure_ascii=False, sort_keys=True).encode()
    kind = item.get("judgmentType")
    return {
        "source": "saos",
        "source_id": str(item.get("id")),
        "signature": sigs,
        "decision_date": item.get("judgmentDate"),
        "court": court,
        "kind": kind,
        "sentence_flag": int(kind == "SENTENCE"),
        "original_source": source.get("code"),
        "original_id": original_id,
        "checksum": hashlib.sha256(canonical).hexdigest(),
        "text": text,
        "format": fmt,
        "raw_bytes": len(body.encode()),
    }


class GuardedAdapter(Adapter):
    """Sources without a documented API or explicit permission. No live access without
    --owner-approved; no parser until real saved pages exist to test against."""

    def pages(self, state, http):
        raise NotImplementedError(
            f"{self.name}: no saved sample pages exist locally; implement the parser against "
            "saved pages after the owner's decision and a terms check"
        )


class CbosaAdapter(GuardedAdapter):
    name = "cbosa"
    policy = (
        "No API. NSA (letter V Inf/S 041/486/16, 6 Dec 2016): mass downloading limits equal "
        "access; the base is meant for individual searches; RTF export per judgment. "
        "robots.txt not readable (HTTP 500 / TLS reset on 15 Dec 2026)."
    )


class MsPortalAdapter(GuardedAdapter):
    name = "ms-portal"
    policy = (
        "Portal Orzeczeń Sądów Powszechnych: no published API or terms found; robots.txt "
        "answers with the HTML home page; per-court RSS feeds exist (/rss/courts). "
        "Not verified as permitted for automated import."
    )


ADAPTERS = {a.name: a for a in (SaosAdapter(), CbosaAdapter(), MsPortalAdapter())}


def require_permission(adapter, live, owner_approved):
    if not live:
        raise NotApproved("Live network access needs --live")
    if not adapter.permitted and not owner_approved:
        raise NotApproved(
            f"{adapter.name} has no documented permission for automated access. "
            "Run only after the owner's decision with --owner-approved. Policy: "
            + adapter.policy
        )


# --------------------------------------------------------------------------- segment

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, source TEXT, source_id TEXT,
  signature TEXT, decision_date TEXT, court TEXT, kind TEXT, sentence_flag INTEGER,
  text_bytes INTEGER, original_source TEXT, original_id TEXT, checksum TEXT, raw_path TEXT,
  raw_index INTEGER, format TEXT, fetched_at TEXT, dedup TEXT, dedup_target INTEGER,
  UNIQUE(source, source_id));
CREATE TABLE IF NOT EXISTS revisions(source TEXT, source_id TEXT, checksum TEXT,
  raw_path TEXT, raw_index INTEGER, fetched_at TEXT, action TEXT);
CREATE TABLE IF NOT EXISTS texts(id INTEGER PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS uncertain(id INTEGER, catalog_id INTEGER, reason TEXT,
  similarity REAL);
CREATE VIRTUAL TABLE IF NOT EXISTS idx USING fts5(body, content='', detail=none,
  columnsize=0, tokenize='unicode61 remove_diacritics 2');
"""


def normalize_fts(s):
    return s.replace("ł", "l").replace("Ł", "L")


class Segment:
    def __init__(self, out):
        self.out = Path(out)
        (self.out / "raw").mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.out / "segment.sqlite")
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def state(self, defaults=None):
        path = self.out / "state.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return dict(defaults or {})

    def save_state(self, state):
        atomic_write(
            self.out / "state.json",
            json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        )

    def upsert(self, rec, raw_path, raw_index, fetched_at, dedup=("new", None)):
        """Stage 1 of deduplication: same source + source ID. Returns the action."""
        row = self.db.execute(
            "SELECT id, checksum FROM documents WHERE source=? AND source_id=?",
            (rec["source"], rec["source_id"]),
        ).fetchone()
        if row and row[1] == rec["checksum"]:
            action = "unchanged"
        else:
            action = "updated" if row else "inserted"
        self.db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?,?,?)",
            (
                rec["source"],
                rec["source_id"],
                rec["checksum"],
                raw_path,
                raw_index,
                fetched_at,
                action,
            ),
        )
        if action == "unchanged":
            return action
        if row:
            rid = row[0]
            self.db.execute(
                "INSERT INTO idx(idx,rowid,body) VALUES('delete',?,?)",
                (rid, normalize_fts(self.text(rid))),
            )
        else:
            # max, not count: rows removed by a tombstone (tools/judgment_sources.py)
            # must never make a new id collide; identical while ids are contiguous
            rid = (
                1
                + self.db.execute(
                    "SELECT coalesce(max(id), ?) FROM documents", (ID_BASE,)
                ).fetchone()[0]
            )
        text = rec["text"]
        self.db.execute(
            "INSERT OR REPLACE INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                rec["source"],
                rec["source_id"],
                rec["signature"],
                rec["decision_date"],
                rec["court"],
                rec["kind"],
                rec["sentence_flag"],
                len(text.encode()),
                rec["original_source"],
                rec["original_id"],
                rec["checksum"],
                raw_path,
                raw_index,
                rec["format"],
                fetched_at,
                dedup[0],
                dedup[1],
            ),
        )
        self.db.execute("INSERT OR REPLACE INTO texts VALUES(?,?)", (rid, text))
        if text.strip():
            self.db.execute(
                "INSERT INTO idx(rowid,body) VALUES(?,?)", (rid, normalize_fts(text))
            )
        return action

    def text(self, rid):
        row = self.db.execute("SELECT body FROM texts WHERE id=?", (rid,)).fetchone()
        return row[0] if row else ""

    def original(self, rid):
        """The item exactly as fetched, from the stored raw page."""
        path, index = self.db.execute(
            "SELECT raw_path,raw_index FROM documents WHERE id=?", (rid,)
        ).fetchone()
        return json.loads((self.out / path).read_bytes())["items"][index]


# --------------------------------------------------------------------------- dedup against catalogue


class Catalogue:
    """Read-only checks of new records against the existing catalogue (stages 1-3)."""

    def __init__(self, cat, data=None):
        self.conn = sqlite3.connect(Path(cat).resolve().as_uri() + "?mode=ro", uri=True)
        self.data = data
        self._index = None

    def close(self):
        self.conn.close()

    def common_courts(self):
        """8-digit court code of JuDDGES/SAOS common-court IDs -> most frequent court name."""
        best = {}
        for code, court, n in self.conn.execute(
            """SELECT substr(source_id,1,8), court, count(*) FROM documents
            WHERE source='pl-court-enriched' AND court IS NOT NULL GROUP BY 1,2"""
        ):
            if n > best.get(code, (None, 0))[1]:
                best[code] = (court, n)
        return {k: v[0] for k, v in best.items()}

    def signature_index(self):
        """Normalised signature -> catalogue ids. Built once per run (about 30 s for 2.7M)."""
        if self._index is None:
            index = {}
            for rid, sig in self.conn.execute("SELECT rowid,signature FROM documents"):
                for key in split_signatures(sig):
                    index.setdefault(key, []).append(rid)
            self._index = index
        return self._index

    def check(self, rec, texts=None):
        """Return (status, catalogue id or None, list of uncertain (id, reason, sim))."""
        q = self.conn.execute
        hit = q(
            "SELECT rowid FROM documents WHERE source=? AND source_id=?",
            (rec["source"], rec["source_id"]),
        ).fetchone()
        if hit:
            return "present_same_id", hit[0], []
        if rec.get("original_id"):
            hit = q(
                """SELECT rowid FROM documents WHERE source_id=? OR
                (original_id=? AND original_source=?)""",
                (rec["original_id"], rec["original_id"], rec.get("original_source")),
            ).fetchone()
            if hit:
                return "present_original_id", hit[0], []
        keys = split_signatures(rec["signature"])
        if not keys:
            return "new", None, []
        new = {
            "source": rec["source"],
            "source_id": rec["source_id"],
            "original_id": rec.get("original_id"),
            "date": rec["decision_date"] or "",
            "court": court_key(rec["court"], rec["signature"]),
        }
        tokens = text_tokens(rec["text"])
        new["hash"] = text_hash(tokens)
        new_mh = minhash(shingles(tokens))
        uncertain, same = [], None
        index = self.signature_index()
        ids = sorted({r for k in keys for r in index.get(k, [])})
        candidates = [
            q(
                "SELECT rowid,source,source_id,original_id,signature,decision_date,court "
                "FROM documents WHERE rowid=?",
                (r,),
            ).fetchone()
            for r in ids
        ]
        for rid, src, sid, orig, sig, d, court in candidates:
            old = {
                "source": src,
                "source_id": sid,
                "original_id": orig,
                "date": d or "",
                "court": court_key(court, sig),
            }
            if texts is not None:
                other = texts(rid)
                if other is not None:
                    tok = text_tokens(plain_text(*other))
                    old["hash"] = text_hash(tok)
                    sim = minhash_similarity(new_mh, minhash(shingles(tok)))
                else:
                    sim = None
            else:
                sim = None
            label, reason = classify(dict(new, similarity=sim), old)
            if label == "same" and same is None:
                same = rid
            elif label == "uncertain":
                uncertain.append((rid, reason, sim))
        if same is not None:
            return "present_signature_match", same, uncertain
        return ("uncertain" if uncertain else "new"), None, uncertain


# --------------------------------------------------------------------------- run


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def run(
    out,
    adapter,
    http,
    *,
    page_size=50,
    max_pages=4,
    max_records=200,
    since=None,
    judgment_start=None,
    judgment_end=None,
    catalogue=None,
    texts=None,
):
    """Fetch pages from the cursor in state.json, store raw pages, upsert records.
    A page whose raw file exists is not fetched again. The cursor advances only after the
    page's records are committed. Returns the state."""
    seg = Segment(out)
    try:
        state = seg.state(
            {
                "source": adapter.name,
                "page_size": page_size,
                "page": 0,
                "since": since,
                "judgment_start": judgment_start,
                "judgment_end": judgment_end,
                "complete": False,
                "run_started": now(),
                "counts": {},
                "requests": 0,
                "pages_fetched": 0,
                "pages_reused": 0,
            }
        )
        if state["source"] != adapter.name:
            raise ValueError("Segment belongs to another source")
        query = {
            "since": since,
            "judgment_start": judgment_start,
            "judgment_end": judgment_end,
            "page_size": page_size,
        }
        if any(state[k] != v for k, v in query.items()):
            if not state.get("complete"):
                raise ValueError(
                    "An unfinished window with other parameters exists. Resume it with the "
                    "same parameters (see status) or use another --out."
                )
            # the previous window is complete: keep its summary and open the next one
            done = {
                k: state.get(k) for k in (*query, "run_started", "finished", "counts")
            }
            state = {
                **state,
                **query,
                "history": [*state.get("history", []), done],
                "page": 0,
                "complete": False,
                "run_started": now(),
                "counts": {},
                "counts_by_dedup": {},
                "pages_fetched": 0,
                "pages_reused": 0,
            }
            state.pop("finished", None)
        if state.get("complete"):
            return state
        courts = catalogue.common_courts() if catalogue else {}
        state.pop("stopped", None)
        done_records = 0  # cap per run
        for _ in range(max_pages):
            if done_records >= max_records:
                state["stopped"] = "max_records"
                break
            key = hashlib.sha1(
                json.dumps(
                    [
                        state[k]
                        for k in (
                            "since",
                            "judgment_start",
                            "judgment_end",
                            "page_size",
                        )
                    ]
                ).encode()
            ).hexdigest()[:10]
            rel = f"raw/{adapter.name}-{key}-p{state['page']:05d}.json"
            path = seg.out / rel
            if path.exists():
                body = path.read_bytes()
                state["pages_reused"] += 1
            else:
                before = http.requests
                try:
                    body = http.get(adapter.query(state))
                except Stop as e:
                    state["stopped"] = str(e)
                    break
                finally:
                    state["requests"] = (
                        state.get("requests", 0) + http.requests - before
                    )
                atomic_write(path, body)
                state["pages_fetched"] += 1
            payload = json.loads(body)
            fetched = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(
                timespec="seconds"
            )
            with seg.db:
                for i, rec in enumerate(adapter.records(payload, courts)):
                    status = ("new", None)
                    unsure = []
                    if catalogue is not None:
                        st, target, unsure = catalogue.check(rec, texts)
                        status = (st, target)
                    action = seg.upsert(rec, rel, i, fetched, status)
                    if unsure and action != "unchanged":
                        rid = seg.db.execute(
                            "SELECT id FROM documents WHERE source=? AND source_id=?",
                            (rec["source"], rec["source_id"]),
                        ).fetchone()[0]
                        seg.db.executemany(
                            "INSERT INTO uncertain VALUES(?,?,?,?)",
                            [(rid, c, r, s) for c, r, s in unsure],
                        )
                    state["counts"][action] = state["counts"].get(action, 0) + 1
                    state["counts_by_dedup"] = state.get("counts_by_dedup", {})
                    if action != "unchanged":
                        state["counts_by_dedup"][status[0]] = (
                            state["counts_by_dedup"].get(status[0], 0) + 1
                        )
                    done_records += 1
            if adapter.done(payload, state):
                state["complete"] = True
                state["finished"] = now()
                seg.save_state(state)
                break
            state["page"] += 1
            seg.save_state(state)
        else:
            state["stopped"] = "max_pages"
        seg.save_state(state)
        return state
    finally:
        seg.close()


def next_window(state):
    """After a complete run, the next incremental query starts from this run's start time
    (sinceModificationDate). Overlap is harmless: unchanged checksums are skipped."""
    started = datetime.fromisoformat(state["run_started"])
    return started.strftime("%Y-%m-%dT%H:%M:%S.000")


def search_segment(out, query, limit=10):
    """Same matching as tools.search_judgments.search, over one segment."""
    terms = re.findall(r"[^\W_]+", normalize_fts(query))
    if not terms or len(query) > 500 or not 1 <= limit <= 100:
        raise ValueError("Provide 1–500 characters and limit 1–100")
    match = " AND ".join('"' + s + '"' for s in terms)
    db = sqlite3.connect(
        Path(out, "segment.sqlite").resolve().as_uri() + "?mode=ro", uri=True
    )
    with closing(db):
        db.row_factory = sqlite3.Row
        return [
            dict(r)
            for r in db.execute(
                """SELECT d.id,d.source,d.source_id,d.signature,d.decision_date,d.court,d.kind,d.dedup
                FROM idx JOIN documents d ON d.id=idx.rowid WHERE idx MATCH ?
                ORDER BY d.id LIMIT ?""",
                (match, limit),
            )
        ]


def status(out):
    seg = Segment(out)
    try:
        q = seg.db.execute
        return {
            "state": seg.state(),
            "documents": q("SELECT count(*) FROM documents").fetchone()[0],
            "revisions": q("SELECT count(*) FROM revisions").fetchone()[0],
            "uncertain": q("SELECT count(*) FROM uncertain").fetchone()[0],
            "dates": q(
                "SELECT min(decision_date),max(decision_date) FROM documents"
            ).fetchone(),
            "by_dedup": dict(q("SELECT dedup,count(*) FROM documents GROUP BY 1")),
            "by_court_type": dict(
                q("SELECT original_source,count(*) FROM documents GROUP BY 1")
            ),
            "empty_text": q(
                "SELECT count(*) FROM documents WHERE text_bytes=0"
            ).fetchone()[0],
        }
    finally:
        seg.close()


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--out", type=Path, default=Path("data/candidates/c04/saos"))
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("sources")
    sub.add_parser("status")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=10)
    r = sub.add_parser("run")
    r.add_argument("--source", choices=sorted(ADAPTERS), required=True)
    r.add_argument("--since", help="sinceModificationDate, yyyy-MM-ddTHH:mm:ss.SSS")
    r.add_argument(
        "--next",
        action="store_true",
        help="open the next window: since = start of the last complete run",
    )
    r.add_argument("--judgment-start")
    r.add_argument("--judgment-end")
    r.add_argument("--page-size", type=int, default=50)
    r.add_argument("--max-pages", type=int, default=4)
    r.add_argument("--max-records", type=int, default=200)
    r.add_argument(
        "--interval", type=float, default=2.0, help="seconds between requests"
    )
    r.add_argument("--catalog", type=Path)
    r.add_argument(
        "--data", type=Path, help="source files, to compare texts with the catalogue"
    )
    r.add_argument("--live", action="store_true", help="allow network access")
    r.add_argument(
        "--owner-approved",
        action="store_true",
        help="only for sources without documented permission",
    )
    args = p.parse_args()
    if args.action == "sources":
        result = {
            n: {"permitted": a.permitted, "policy": a.policy}
            for n, a in ADAPTERS.items()
        }
    elif args.action == "status":
        result = status(args.out)
    elif args.action == "search":
        result = search_segment(args.out, args.query, args.limit)
    else:
        adapter = ADAPTERS[args.source]
        require_permission(adapter, args.live, args.owner_approved)
        if args.next:
            previous = status(args.out)["state"]
            if not previous.get("complete"):
                raise SystemExit(
                    "--next needs a complete window; resume the current one"
                )
            args.since = next_window(previous)
            args.judgment_start = args.judgment_start or previous.get("judgment_start")
            args.judgment_end = args.judgment_end or previous.get("judgment_end")
        if (
            not 10 <= args.page_size <= 100
            or args.interval < 1
            or args.max_records > 5000
        ):
            raise SystemExit(
                "page size 10-100, interval >= 1 s, at most 5000 records per run"
            )
        cat = Catalogue(args.catalog, args.data) if args.catalog else None
        texts = None
        if cat is not None and args.data is not None:
            try:
                from tools.search_judgments import get
            except ImportError:  # pragma: no cover
                from search_judgments import get

            def texts(rid):
                row = get(args.data, args.catalog, rid)
                return row["source"], row["body"]

        try:
            result = run(
                args.out,
                adapter,
                Http(args.interval),
                page_size=args.page_size,
                max_pages=args.max_pages,
                max_records=args.max_records,
                since=args.since,
                judgment_start=args.judgment_start,
                judgment_end=args.judgment_end,
                catalogue=cat,
                texts=texts,
            )
        finally:
            if cat:
                cat.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
