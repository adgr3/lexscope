"""Optional judgment sources on the user's machine (N08, JUDGMENTS.md).

    python lexscope.py sources [--target DIR] [--duplicates]
    python lexscope.py sync judgments --source saos --target DIR --years 2024-2025 --plan
    python lexscope.py sync judgments --source saos --target DIR --years 2024-2025 \
        --limit 200 --accept-unverified-terms saos
    python lexscope.py sync judgments --source juddges-pl-nsa --target DIR \
        --parquet /path/to/file.parquet --plan

A separate, optional feature on the user's own computer. It is not part of any install
profile and has nothing to do with the published findings catalogue: no judgment, fragment,
summary, index or embedding is ever packaged (P06, docs/CLEANUP.md).

The registry is tools/judgment_sources.json: per source the address, version, terms of the
compilation and of the source data (recorded separately), attribution, coverage,
availability and whether the addresses were re-checked online. Before any run the same
disclosure (source, date the terms were checked, restrictions, year range, size; unknown
stays "unknown") is shown on stderr and returned in --plan. Each source writes only to
<target>/<source>/:

    state.json     cursor (atomic), window, counters, stop reason, 403 block, deletions cursor
    manifest.json  registry facts at sync time, acknowledgement, inputs, counts, last run
    raw/           fetched pages exactly as received (HTTP sources)
    segment.sqlite documents, revisions (append-only), texts, FTS5, tombstones
                   (schema and upsert from tools/judgments_update.py)

Offline by default: listing, planning and local Parquet never open a socket. A source
whose terms are not verified is experimental: nothing is downloaded automatically, and
`sync judgments` refuses (also without a terminal) unless the per-source opt-in
--accept-unverified-terms SOURCE names that same source. Remote on-the-fly queries need
the per-source opt-in in <target>/config.json (`sources --enable-online`), and no
registered source has a verified query endpoint yet. Everything here was tested on a local
fake HTTP server and synthetic Parquet only; integration with the real sources is not done
and a real-portal trial is deferred to a separate isolated run after the terms are checked.
"""

import hashlib
import ipaddress
import json
import math
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from tools.judgment_identity import (
    classify,
    court_key,
    minhash,
    minhash_similarity,
    shingles,
    split_signatures,
    text_hash,
    text_tokens,
)
from tools.judgments_update import (
    Http,
    SaosAdapter,
    Segment,
    Stop,
    atomic_write,
    next_window,
    normalize_fts,
    run,
)

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = Path(__file__).with_name("judgment_sources.json")
USER_AGENT = "lexscope/0.1 (judgment sync)"
# Shared stores and release data that a user sync must never write into (AGENTS.md).
PROTECTED = (
    "data/audit",
    "data/candidates/c04",
    "data/releases",
    "data/live",
    "data/models",
)
EXIT = {"ok": 0, "error": 1, "refused": 2, "stopped": 3}
UNKNOWN = "unknown"
TERMS_LABEL = {
    "verified": "terms verified",
    "partial": "terms partly verified (source data not verified)",
    "not_verified": "terms not verified",
}
EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS tombstones(source TEXT, source_id TEXT, local_id INTEGER,
  reason TEXT, detected_at TEXT, PRIMARY KEY(source, source_id));
CREATE TABLE IF NOT EXISTS snapshot_seen(snapshot TEXT, source_id TEXT,
  PRIMARY KEY(snapshot, source_id));
"""


class Refused(Exception):
    """The request was not executed; nothing was fetched or written."""


class Offline(Refused):
    """A remote query was requested while online queries are off (the default)."""


class Blocked(Stop):
    """HTTP 403: stop at once, record it, never retry automatically."""


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- registry


def load_registry(path=REGISTRY):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def terms_status(entry):
    parts = [entry["terms"]["compilation"]["status"]]
    parts.append(entry["terms"]["source_data"]["status"])
    ok = [p in ("verified", "not_applicable") for p in parts]
    if all(ok):
        return "verified"
    return "partial" if any(p == "verified" for p in parts) else "not_verified"


def needs_ack(entry):
    return terms_status(entry) != "verified"


def opt_in_flag(sid):
    return f"--accept-unverified-terms {sid}"


def describe(sid, entry):
    status = terms_status(entry)
    return {
        "id": sid,
        "title": entry["title"],
        "availability": entry["availability"],
        "availability_note": entry["availability_note"],
        "experimental": needs_ack(entry),
        "automatic_downloads": False,
        "terms_status": status,
        "terms_label": TERMS_LABEL[status],
        "terms": entry["terms"],
        "requires_acknowledgement": needs_ack(entry),
        "opt_in": opt_in_flag(sid) if needs_ack(entry) else None,
        "version": entry["version"],
        "version_note": entry["version_note"],
        "address": entry["address"],
        "address_check": entry["address_check"],
        "attribution": entry["attribution"],
        "coverage": entry["coverage"],
        "online_query": entry["online_query"]["status"],
        "directory": f"<target>/{sid}",
    }


# --------------------------------------------------------------------------- disclosure


def _unknown(v):
    return UNKNOWN if v is None else v


def terms_checked(entry):
    """Date each part of the terms was last checked; a missing date stays unknown."""
    out = {}
    for part in ("compilation", "source_data"):
        t = entry["terms"][part]
        out[part] = (
            "not_applicable"
            if t["status"] == "not_applicable"
            else _unknown(t.get("checked"))
        )
    return out


def restrictions(sid, entry):
    out = []
    for part, label in (("compilation", "opracowanie"), ("source_data", "dane")):
        t = entry["terms"][part]
        if t["status"] != "not_applicable" and t.get("summary"):
            out.append(f"Warunki ({label}, {t['status']}): {t['summary']}")
    pol = entry.get("polite")
    if pol:
        out.append(
            f"Limit uprzejmości: najwyżej {pol['max_records_per_run']} rekordów na "
            f"przebieg, co najmniej {pol['interval_s']} s między żądaniami, stop przy "
            "HTTP 403 i powtórzonym 429."
        )
    if entry["adapter"] == "parquet-local":
        out.append(
            "Tylko lokalny plik wskazany przez --parquet; nic nie jest pobierane."
        )
    if needs_ack(entry):
        out.append(
            "Źródło eksperymentalne: bez automatycznych pobrań. Uruchomienie wymaga "
            f"jawnego {opt_in_flag(sid)} (także w trybie bez pytań)."
        )
    out.append(
        "Dane zostają na tym komputerze. LexScope nie publikuje orzeczeń, fragmentów, "
        "streszczeń, indeksów ani embeddingów."
    )
    return out


def disclosure(
    sid, entry, *, years=None, limit=None, page_size=None, files=None, acknowledged=None
):
    """What the user must see before an optional download: source, date the terms were
    checked, restrictions, year range and size. Pure; unknown values stay "unknown"."""
    cov = entry["coverage"]
    span = cov.get("date_range")
    size = {
        "records_at_source": _unknown(cov.get("records")),
        "records_at_source_as_of": cov.get("as_of"),
        "records_note": cov.get("records_note"),
        "records_in_years": UNKNOWN,
        "transfer_bytes": UNKNOWN,
    }
    if entry["availability"] == "unavailable":
        pass
    elif entry["adapter"] == "saos-dump":
        pol, est = entry["polite"], entry["estimates"]
        lim = limit or pol["max_records_per_run"]
        size.update(
            records_this_run_max=lim,
            transfer_bytes_max=lim * est["json_bytes_per_record"],
            transfer_basis=est["source"],
            pages_max=math.ceil(lim / (page_size or pol["page_size"])),
        )
    elif entry["adapter"] == "parquet-local":
        size["transfer_bytes"] = 0
        if files is not None:
            size["input_bytes"] = sum(f["bytes"] for f in files)
            size["records_in_files"] = sum(f["rows"] for f in files)
        else:
            size["input_bytes"] = UNKNOWN
    experimental = needs_ack(entry)
    return {
        "source": sid,
        "title": entry["title"],
        "experimental": experimental,
        "automatic_downloads": False,
        "availability": entry["availability"],
        "terms_status": terms_status(entry),
        "terms_label": TERMS_LABEL[terms_status(entry)],
        "terms_checked": terms_checked(entry),
        "restrictions": restrictions(sid, entry),
        "years": {
            "requested": list(years) if years else "all",
            "available": [_unknown(x) for x in span] if span else UNKNOWN,
            "note": cov.get("date_note"),
        },
        "size": size,
        "address": entry["address"],
        "address_check": entry["address_check"],
        "opt_in": {
            "required": experimental,
            "flag": opt_in_flag(sid) if experimental else None,
            "given": bool(acknowledged) if experimental else None,
        },
        "integration": entry["availability_note"],
    }


def _years_text(y):
    req = y["requested"]
    req = "wszystkie (bez ograniczenia)" if req == "all" else f"{req[0]}–{req[1]}"
    av = y["available"]
    av = av if av == UNKNOWN else f"{av[0]} – {av[1]}"
    note = f" ({y['note']})" if y.get("note") else ""
    return f"Zakres lat: żądany {req}; u źródła {av}{note}"


def disclosure_text(d):
    """The disclosure as plain lines (stderr of `sync judgments`, wizard text)."""
    s = d["size"]
    lines = [f"Opcjonalne pobranie orzeczeń · źródło {d['source']}: {d['title']}"]
    if d["experimental"]:
        lines.append(
            f"EKSPERYMENTALNE: {d['terms_label']}. Brak automatycznych pobrań."
        )
    main = d["address"].get("dump") or d["address"].get("home")
    doc = d["address"].get("documentation")
    chk = d["address_check"]
    lines.append(
        f"Adres: {main or UNKNOWN}"
        + (f"; dokumentacja: {doc}" if doc else "")
        + f". {chk['note']} [{chk['status']}, {chk['date']}]"
    )
    tc = d["terms_checked"]
    lines.append(
        f"Warunki sprawdzono: opracowanie {tc['compilation']}, dane źródłowe "
        f"{tc['source_data']}"
    )
    lines.append("Ograniczenia:")
    lines += [f"  - {r}" for r in d["restrictions"]]
    lines.append(_years_text(d["years"]))
    size = (
        f"Rozmiar: rekordy u źródła {s['records_at_source']}"
        + (
            f" (stan {s['records_at_source_as_of']}, całe źródło)"
            if s["records_at_source"] != UNKNOWN
            else ""
        )
        + f"; w wybranych latach {s['records_in_years']}"
    )
    if "transfer_bytes_max" in s:
        size += (
            f"; ten przebieg najwyżej {s['records_this_run_max']} rekordów, "
            f"{s['pages_max']} stron, transfer najwyżej {s['transfer_bytes_max']} B "
            f"(szacunek: {s['transfer_basis']}); dokładny transfer {s['transfer_bytes']}"
        )
    else:
        size += f"; transfer {s['transfer_bytes']}"
        if "input_bytes" in s:
            size += f"; plik wejściowy {s['input_bytes']} B"
    lines.append(size)
    lines.append(f"Stan integracji: {d['integration']}")
    if d["opt_in"]["required"]:
        given = "podano" if d["opt_in"]["given"] else "NIE podano, przebieg odmówi"
        lines.append(f"Zgoda: {d['opt_in']['flag']} ({given})")
    return "\n".join(lines)


def setup_view(sources, target, registry=None):
    """Judgments step of the installer plan (tools/setup_plan.py). Pure: reads nothing
    under target and never downloads; it proposes the --plan command only."""
    reg = (registry or load_registry())["sources"]
    root = str(Path(target) / "judgments")
    out = []
    for sid in sources:
        entry = reg[sid]
        if entry["availability"] == "unavailable":
            status, command = "unavailable", None
        else:
            status = "experimental" if needs_ack(entry) else "planned"
            cmd = ["lexscope", "sync", "judgments", "--source", sid]
            cmd += ["--target", root, "--plan"]
            if entry["adapter"] == "parquet-local":
                cmd += ["--parquet", "PLIK.parquet"]
            command = " ".join(_quote(x) for x in cmd)
        out.append(
            {
                "id": sid,
                "status": status,
                "availability": entry["availability"],
                "experimental": needs_ack(entry),
                "automatic_downloads": False,
                "terms_label": TERMS_LABEL[terms_status(entry)],
                "terms_checked": terms_checked(entry),
                "opt_in": opt_in_flag(sid) if needs_ack(entry) else None,
                "command": command,
                "reason": entry["availability_note"],
            }
        )
    states = {s["status"] for s in out}
    if states == {"unavailable"}:
        overall = "unavailable"
    elif "experimental" in states:
        overall = "experimental"
    else:
        overall = "planned"
    return overall, out


def _quote(s):
    return (
        s if re.fullmatch(r"[\w./:=,@+-]+", s) else "'" + s.replace("'", "'\\''") + "'"
    )


# --------------------------------------------------------------------------- target


def check_target(target):
    """An explicit directory outside the shared stores. Uses abspath only, so nothing
    under the protected directories is ever stat-ed."""
    if target is None:
        raise Refused("Podaj jawny katalog --target dla orzeczeń użytkownika.")
    t = os.path.abspath(target)
    for rel in PROTECTED:
        p = os.path.abspath(os.path.join(ROOT, rel))
        if os.path.commonpath([t, p]) == p:
            raise Refused(f"Katalog {t} leży we współdzielonym magazynie {rel}.")
    return Path(t)


def load_config(target):
    path = Path(target) / "config.json"
    cfg = {"online_queries": False, "online_sources": []}
    if path.is_file():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    return cfg


def set_online(target, sid, accept, registry=None):
    """sid=None turns online queries off for all sources. accept: the source id given
    to --accept-unverified-terms (per-source opt-in), else None."""
    target = check_target(target)
    cfg = load_config(target)
    if sid is None:
        cfg.update(online_queries=False, online_sources=[])
    else:
        entry = (registry or load_registry())["sources"][sid]
        if needs_ack(entry) and accept != sid:
            raise Refused(
                f"{sid}: {TERMS_LABEL[terms_status(entry)]}. Włączenie zapytań w locie "
                f"wymaga {opt_in_flag(sid)}."
            )
        cfg["online_queries"] = True
        cfg["online_sources"] = sorted({*cfg["online_sources"], sid})
    target.mkdir(parents=True, exist_ok=True)
    atomic_write(target / "config.json", json.dumps(cfg, indent=2) + "\n")
    return cfg


# --------------------------------------------------------------------------- polite HTTP


def http_get(url, timeout=30):
    """Plain GET without cookies or credentials. Returns (status, body, Retry-After)."""
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as res:
            return res.status, res.read(), res.headers.get("Retry-After")
    except HTTPError as e:
        body = e.read() if e.fp else b""
        return e.code, body, e.headers.get("Retry-After") if e.headers else None


def retry_after(value, clock=None):
    """Seconds from a Retry-After header (delta-seconds or HTTP date), else None."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    current = clock() if clock else datetime.now(UTC)
    return max(0.0, (when - current).total_seconds())


class PoliteHttp(Http):
    """One connection, a fixed interval between requests, JSON validated before a page is
    stored (a body cut mid-transfer is retried, never saved), backoff on 5xx and network
    errors, Retry-After honoured on 429 up to max_wait, stop on a repeated 429 and at once
    on 403 (recorded in .blocked, not retried)."""

    def __init__(
        self,
        interval=2.0,
        get=http_get,
        limiter=None,
        backoff=(5, 20, 60),
        sleep=time.sleep,
        max_wait=300,
        max_429=1,
    ):
        super().__init__(interval, get, limiter, backoff, sleep)
        self.max_wait, self.max_429 = max_wait, max_429
        self.blocked, self.waited, self.throttled = None, 0.0, 0

    def get(self, url):
        failures = throttled = 0
        while True:
            self.limiter.wait()
            self.requests += 1
            try:
                status, body, after = self.get_raw(url)
            except (URLError, TimeoutError, OSError, HTTPException) as e:
                status, body, after = None, str(e).encode(), None
            if status == 200:
                try:
                    json.loads(body)
                    return body
                except ValueError:
                    status = None  # truncated or damaged page: retry like a 5xx
            if status == 403:
                self.blocked = {"status": 403, "url": url, "at": now()}
                raise Blocked(f"HTTP 403 for {url}")
            if status == 429:
                throttled += 1
                self.throttled += 1
                if throttled > self.max_429:
                    raise Stop(f"HTTP 429 repeated {throttled} times for {url}")
                wait = retry_after(after)
                if wait is None:
                    wait = self.backoff[min(throttled, len(self.backoff)) - 1]
                if wait > self.max_wait:
                    raise Stop(f"HTTP 429 Retry-After {wait:.0f} s > {self.max_wait} s")
                self.sleep(wait)
                self.waited += wait
                continue
            if status is not None and 400 <= status < 500:
                raise Stop(f"HTTP {status} for {url}: {body[:200]!r}")
            failures += 1
            if failures > len(self.backoff):
                raise Stop(f"Giving up after retries: {url} ({status})")
            self.sleep(self.backoff[failures - 1])
            self.waited += self.backoff[failures - 1]


class Malformed(ValueError):
    """A page that is valid JSON but not the documented shape."""


def _valid_id(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return v > 0
    return isinstance(v, str) and v.isdigit() and int(v) > 0


def _items(payload):
    if not isinstance(payload, dict):
        raise Malformed("the page is not a JSON object")
    items = payload.get("items")
    if items is None:
        items = []
    if not isinstance(items, list):
        raise Malformed("items is not a list")
    links = payload.get("links")
    if links is not None and not isinstance(links, list):
        raise Malformed("links is not a list")
    return items


def check_dump_page(payload):
    for x in _items(payload):
        if not isinstance(x, dict) or not _valid_id(x.get("id")):
            raise Malformed("an item has no valid id")


def check_deleted_page(payload):
    for x in _items(payload):
        v = x.get("id") if isinstance(x, dict) else x
        if not _valid_id(v):
            raise Malformed("a deleted entry has no valid id")


class ShapeChecked:
    """Wraps an Http: a page that parses but has the wrong shape stops the run before it
    is stored, so a later run fetches it again instead of reusing a damaged page."""

    def __init__(self, http, check):
        self.http, self.check = http, check

    def __getattr__(self, name):
        return getattr(self.http, name)

    def get(self, url):
        body = self.http.get(url)
        try:
            self.check(json.loads(body))
        except (Malformed, ValueError) as e:
            raise Stop(f"Malformed payload from {url}: {e}") from e
        return body


def _loopback(url):
    host = urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


# --------------------------------------------------------------------------- local state


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _segment(d):
    seg = Segment(d)
    seg.db.executescript(EXTRA_SCHEMA)
    return seg


def tombstone(db, source, source_id, reason, at):
    """Remove a record deleted at the source from documents, texts and the FTS index;
    keep an append-only revision and a tombstone. Returns tombstoned/already/unknown."""
    row = db.execute(
        "SELECT id FROM documents WHERE source=? AND source_id=?", (source, source_id)
    ).fetchone()
    if row is None:
        known = db.execute(
            "SELECT 1 FROM tombstones WHERE source=? AND source_id=?",
            (source, source_id),
        ).fetchone()
        return "already" if known else "unknown"
    rid = row[0]
    text = db.execute("SELECT body FROM texts WHERE id=?", (rid,)).fetchone()
    if text and text[0].strip():
        db.execute(
            "INSERT INTO idx(idx,rowid,body) VALUES('delete',?,?)",
            (rid, normalize_fts(text[0])),
        )
    for table in ("texts", "documents"):
        db.execute(f"DELETE FROM {table} WHERE id=?", (rid,))
    db.execute("DELETE FROM uncertain WHERE id=?", (rid,))
    db.execute(
        "INSERT INTO revisions VALUES(?,?,NULL,NULL,NULL,?,'deleted')",
        (source, source_id, at),
    )
    db.execute(
        "INSERT OR REPLACE INTO tombstones VALUES(?,?,?,?,?)",
        (source, source_id, rid, reason, at),
    )
    return "tombstoned"


def clear_revived(d):
    """A record that came back at the source after a tombstone (republished) is current
    again: drop its tombstone, keep the append-only revisions. Returns the count."""
    seg = _segment(d)
    try:
        with seg.db:
            return seg.db.execute(
                """DELETE FROM tombstones WHERE EXISTS (SELECT 1 FROM documents x
                WHERE x.source=tombstones.source AND x.source_id=tombstones.source_id)"""
            ).rowcount
    finally:
        seg.close()


def local_status(target, sid):
    """Read-only summary of one source directory (mode=ro, nothing created)."""
    d = Path(target) / sid
    state = _read_json(d / "state.json")
    out = {"directory": str(d), "exists": d.is_dir(), "state": None}
    if state:
        out["state"] = {
            k: state.get(k)
            for k in ("complete", "stopped", "blocked", "page", "row", "requests")
        }
    db_path = d / "segment.sqlite"
    if db_path.is_file():
        with closing(
            sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        ) as db:
            out["documents"] = db.execute("SELECT count(*) FROM documents").fetchone()[
                0
            ]
            has = db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='tombstones'"
            ).fetchone()
            out["tombstones"] = (
                db.execute("SELECT count(*) FROM tombstones").fetchone()[0]
                if has
                else 0
            )
    out["manifest"] = (d / "manifest.json").is_file()
    return out


def write_manifest(d, sid, entry, *, acknowledged, inputs, state, result):
    seg = _segment(d)
    with closing(seg.db) as db:
        q = db.execute
        counts = {
            "documents": q("SELECT count(*) FROM documents").fetchone()[0],
            "revisions": q("SELECT count(*) FROM revisions").fetchone()[0],
            "tombstones": q("SELECT count(*) FROM tombstones").fetchone()[0],
            "dates": list(
                q(
                    "SELECT min(decision_date),max(decision_date) FROM documents"
                ).fetchone()
            ),
        }
    old = _read_json(Path(d, "manifest.json")) or {}
    manifest = {
        "schema": "lexscope-judgments-source-1",
        "source": sid,
        "title": entry["title"],
        "version": entry["version"],
        "version_note": entry["version_note"],
        "address": entry["address"],
        "attribution": entry["attribution"],
        "terms_status": terms_status(entry),
        "terms": entry["terms"],
        "acknowledged_unverified_terms": acknowledged
        or old.get("acknowledged_unverified_terms"),
        "inputs": inputs,
        "window": {
            k: state.get(k)
            for k in ("since", "judgment_start", "judgment_end", "years", "snapshot")
            if k in state
        },
        "complete": state.get("complete", False),
        "counts": counts,
        "last_run": result,
        "integration": "mock_only: tested on a local fake HTTP server and synthetic Parquet",
    }
    atomic_write(
        Path(d, "manifest.json"),
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )
    return manifest


# --------------------------------------------------------------------------- years


def parse_years(value):
    if value is None:
        return None
    m = re.fullmatch(r"(\d{4})(?:-(\d{4}))?", value.strip())
    if not m:
        raise Refused("--years: RRRR albo RRRR-RRRR")
    a, b = int(m[1]), int(m[2] or m[1])
    if a > b:
        raise Refused("--years: początek po końcu")
    return a, b


# --------------------------------------------------------------------------- plan


def plan(
    sid, target, *, years=None, limit=None, page_size=None, parquet=(), registry=None
):
    """What a sync would do. Reads at most the source's own state and the Parquet
    metadata; writes nothing, creates nothing and opens no socket."""
    reg = registry or load_registry()
    entry = reg["sources"][sid]
    target = check_target(target)
    years_t = parse_years(years)
    out = {
        "source": sid,
        "action": "plan",
        "changes": False,
        "network_now": False,
        "experimental": needs_ack(entry),
        "automatic_downloads": False,
        "availability": entry["availability"],
        "terms_status": terms_status(entry),
        "terms_label": TERMS_LABEL[terms_status(entry)],
        "requires_acknowledgement": needs_ack(entry),
        "directory": str(target / sid),
        "local": local_status(target, sid),
        "years": list(years_t) if years_t else None,
        "runnable": entry["availability"] != "unavailable",
    }
    if entry["availability"] == "unavailable":
        out["reason"] = entry["availability_note"]
        out["disclosure"] = disclosure(sid, entry, years=years_t)
        return out
    if entry["adapter"] == "saos-dump":
        pol, est = entry["polite"], entry["estimates"]
        size = page_size or pol["page_size"]
        lim = limit or pol["max_records_per_run"]
        pages = math.ceil(lim / size)
        out.update(
            network_on_run=True,
            records={"estimate": None, "reason": entry["coverage"]["records_note"]},
            limit=lim,
            page_size=size,
            requests={
                "max_dump_pages": pages,
                "deletions_pages": None,
                "estimate": None,
                "reason": "Zrzut nie podaje liczby rekordów; podano górną granicę "
                "stron z --limit. Strony kanału usunięć: nieznane.",
            },
            bytes={
                "max_estimate": lim * est["json_bytes_per_record"],
                "basis": est["source"],
            },
            min_duration_s=pages * pol["interval_s"],
            disclosure=disclosure(
                sid, entry, years=years_t, limit=limit, page_size=page_size
            ),
        )
        return out
    infos = parquet_files(parquet, hashes=False)
    rows = sum(i["rows"] for i in infos)
    in_years = None
    if years_t:
        in_years = sum(_rows_in_years(i["path"], entry, years_t) for i in infos)
    out.update(
        network_on_run=False,
        files=[{k: i[k] for k in ("name", "bytes", "rows")} for i in infos],
        records={
            "rows": rows,
            "in_years": in_years,
            "to_process": min(rows, limit) if limit else rows,
        },
        requests={"estimate": 0, "reason": "Plik lokalny, bez pobierania."},
        bytes={"transfer": 0, "input": sum(i["bytes"] for i in infos)},
        disclosure=disclosure(sid, entry, years=years_t, files=infos),
    )
    return out


# --------------------------------------------------------------------------- Parquet


def parquet_files(paths, hashes=True):
    import pyarrow.parquet as pq

    files = []
    for p in paths:
        p = Path(p)
        if p.is_dir():
            files += sorted(p.glob("*.parquet"))
        elif p.is_file():
            files.append(p)
        else:
            raise Refused(f"Brak pliku Parquet: {p}")
    if not files:
        raise Refused("Podaj --parquet z lokalnym plikiem albo katalogiem (*.parquet).")
    out = []
    for f in files:
        info = {
            "name": f.name,
            "path": str(f.resolve()),
            "bytes": f.stat().st_size,
            "rows": pq.ParquetFile(f).metadata.num_rows,
        }
        if hashes:
            h = hashlib.sha256()
            with open(f, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            info["sha256"] = h.hexdigest()
        out.append(info)
    return out


def _rows_in_years(path, entry, years):
    import pyarrow.parquet as pq

    col = entry["columns"][2]
    n = 0
    for batch in pq.ParquetFile(path).iter_batches(batch_size=4096, columns=[col]):
        for v in batch.column(0).to_pylist():
            y = _year(v)
            n += y is not None and years[0] <= y <= years[1]
    return n


def _year(v):
    if v is None:
        return None
    m = re.match(r"(\d{4})", str(v))
    return int(m[1]) if m else None


def parquet_record(sid, row, columns):
    uid, sig, date, court, kind, body = (row.get(c) for c in columns)
    if isinstance(sig, list | tuple):
        sig = "; ".join(str(s) for s in sig if s)
    text = body or ""
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, default=str)
    return {
        "source": sid,
        "source_id": str(uid),
        "signature": sig or "",
        "decision_date": str(date)[:10] if date is not None else None,
        "court": court,
        "kind": kind,
        "sentence_flag": int((kind or "").startswith("Wyrok")),
        "original_source": None,
        "original_id": None,
        "checksum": hashlib.sha256(canonical.encode()).hexdigest(),
        "text": text,
        "format": "plain",
        "raw_bytes": len(text.encode()),
    }


def sync_parquet(
    sid,
    entry,
    d,
    *,
    parquet,
    years,
    limit,
    interrupt=None,
    infos=None,
    prepare=None,
    release=None,
):
    """Import user-provided Parquet files. Cursor = (file, row) committed per batch, so an
    interruption never duplicates a record. A complete pass without --years tombstones
    records missing from the new snapshot.

    infos/prepare/release (S09 download): the files are known by name and SHA-256 up
    front; prepare(info) fetches and verifies one part just before it is read (sets path
    and rows), release(info) runs after the part is fully imported (may delete it)."""
    import pyarrow.parquet as pq

    if infos is None:
        infos = parquet_files(parquet)
    snapshot = hashlib.sha256(
        json.dumps([(i["name"], i["sha256"]) for i in infos]).encode()
    ).hexdigest()
    state_path = d / "state.json"
    state = _read_json(state_path)
    window = {"snapshot": snapshot, "years": list(years) if years else None}
    if state and any(state.get(k) != v for k, v in window.items()):
        if not state.get("complete"):
            raise Refused(
                "Niedokończony przebieg z innymi plikami albo latami. Wznów go tymi "
                "samymi parametrami (sources --target) albo użyj innego --target."
            )
        done = {k: state.get(k) for k in ("snapshot", "years", "finished", "counts")}
        state = {**state, "history": [*state.get("history", []), done]}
        state.update(file=0, row=0, complete=False, counts={}, stopped=None)
        state.pop("finished", None)
    if state is None:
        state = {"source": sid, "file": 0, "row": 0, "complete": False, "counts": {}}
    state.update(
        window, files=[{k: i[k] for k in ("name", "sha256", "rows")} for i in infos]
    )
    if state.get("complete"):
        return state, infos
    state.pop("stopped", None)
    seg = _segment(d)
    columns = entry["columns"]
    counts = state["counts"]
    processed = 0
    try:
        while state["file"] < len(infos):
            if limit is not None and processed >= limit:
                state["stopped"] = "limit"
                break
            info = infos[state["file"]]
            if prepare is not None:
                prepare(info)
                state["files"][state["file"]]["rows"] = info["rows"]
            pf = pq.ParquetFile(info["path"])
            missing = [c for c in columns if c not in pf.schema_arrow.names]
            if missing:
                raise Refused(f"{info['name']}: brak kolumn {', '.join(missing)}")
            start, groups, first = state["row"], [], 0
            for g in range(pf.metadata.num_row_groups):
                n = pf.metadata.row_group(g).num_rows
                if first + n > start:
                    groups.append(g)
                elif not groups:
                    first += n
            row_no = first
            raw = f"parquet:{info['name']}#{info['sha256'][:12]}"
            fetched = now()
            stop = False
            if groups:
                for batch in pf.iter_batches(
                    batch_size=256, row_groups=groups, columns=columns
                ):
                    rows = batch.to_pylist()
                    with seg.db:
                        for row in rows:
                            r, row_no = row_no, row_no + 1
                            if r < state["row"]:
                                continue
                            if limit is not None and processed >= limit:
                                row_no, stop = r, True
                                break
                            if interrupt:
                                interrupt(r)
                            rec = parquet_record(sid, row, columns)
                            cur = seg.db.execute(
                                "INSERT OR IGNORE INTO snapshot_seen VALUES(?,?)",
                                (snapshot, rec["source_id"]),
                            )
                            if cur.rowcount == 0:
                                counts["duplicate_in_input"] = (
                                    counts.get("duplicate_in_input", 0) + 1
                                )
                            y = _year(rec["decision_date"])
                            if years and not (y and years[0] <= y <= years[1]):
                                counts["outside_years"] = (
                                    counts.get("outside_years", 0) + 1
                                )
                            else:
                                action = seg.upsert(rec, raw, r, fetched)
                                counts[action] = counts.get(action, 0) + 1
                            processed += 1
                    state["row"] = row_no
                    atomic_write(state_path, json.dumps(state, indent=2) + "\n")
                    if stop:
                        break
            if stop:
                state["stopped"] = "limit"
                break
            state["file"] += 1
            state["row"] = 0
            atomic_write(state_path, json.dumps(state, indent=2) + "\n")
            if release is not None:
                release(info)
        else:
            state["complete"] = True
            state["finished"] = now()
            deleted = {"tombstoned": 0}
            if years is None:
                with seg.db:
                    gone = seg.db.execute(
                        """SELECT source_id FROM documents WHERE source=? AND source_id
                        NOT IN (SELECT source_id FROM snapshot_seen WHERE snapshot=?)""",
                        (sid, snapshot),
                    ).fetchall()
                    for (gid,) in gone:
                        tombstone(seg.db, sid, gid, "missing_in_snapshot", now())
                    deleted["tombstoned"] = len(gone)
                    deleted["ids"] = [g for (g,) in gone][:100]
                    seg.db.execute(
                        "DELETE FROM snapshot_seen WHERE snapshot<>?", (snapshot,)
                    )
            else:
                deleted["skipped"] = (
                    "Wykrywanie usunięć wymaga pełnego przebiegu bez --years."
                )
            state["deletions"] = deleted
            atomic_write(state_path, json.dumps(state, indent=2) + "\n")
    finally:
        seg.close()
    return state, infos


# --------------------------------------------------------------------------- SAOS


def parse_deleted(payload):
    """Deleted ids from a deletions page. The real response shape is not documented in
    SAOS.md; this accepts items of ints or of objects with id (tested on a mock only)."""
    out = []
    for x in payload.get("items") or []:
        v = x.get("id") if isinstance(x, dict) else x
        if v is not None:
            out.append(str(v))
    return out


def sync_deletions(d, entry, http, *, base, page_size, max_pages):
    state = _read_json(d / "state.json")
    window = state["run_started"]
    dstate = state.get("deletions") or {}
    if dstate.get("window") != window:
        dstate = {"window": window, "page": 0, "complete": False, "counts": {}}
    if dstate["complete"]:
        return dstate
    dstate.pop("stopped", None)  # a resumed feed reports only this run's stop
    key = hashlib.sha1(window.encode()).hexdigest()[:10]
    seg = _segment(d)
    try:
        for _ in range(max_pages):
            rel = f"raw/deleted-{key}-p{dstate['page']:05d}.json"
            path = d / rel
            if path.exists():
                body = path.read_bytes()
            else:
                url = (
                    base
                    + "?"
                    + urlencode({"pageSize": page_size, "pageNumber": dstate["page"]})
                )
                try:
                    body = ShapeChecked(http, check_deleted_page).get(url)
                except Stop as e:
                    dstate["stopped"] = str(e)
                    break
                atomic_write(path, body)
            payload = json.loads(body)
            with seg.db:
                for sid in parse_deleted(payload):
                    res = tombstone(seg.db, "saos", sid, "deletions_feed", now())
                    dstate["counts"][res] = dstate["counts"].get(res, 0) + 1
            items = payload.get("items") or []
            links = payload.get("links") or []
            has_next = any(
                isinstance(x, dict) and x.get("rel") == "next" for x in links
            )
            dstate["page"] += 1
            if len(items) < page_size or not has_next:
                dstate["complete"] = True
                break
        else:
            dstate["stopped"] = "max_pages"
    finally:
        seg.close()
    state = _read_json(d / "state.json")
    state["deletions"] = dstate
    atomic_write(
        d / "state.json", json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    )
    return dstate


def sync_saos(sid, entry, d, *, years, limit, page_size, base_url, http, next_):
    pol = entry["polite"]
    page_size = page_size or pol["page_size"]
    remote = not (base_url and _loopback(base_url))
    if remote and not pol["page_size_min"] <= page_size <= pol["page_size_max"]:
        raise Refused(f"--page-size {pol['page_size_min']}-{pol['page_size_max']}")
    limit = limit or pol["max_records_per_run"]
    if limit > pol["max_records_per_run"]:
        raise Refused(
            f"--limit najwyżej {pol['max_records_per_run']} rekordów na przebieg"
        )
    prev = _read_json(d / "state.json")
    if prev and prev.get("blocked"):
        raise Refused(
            f"Źródło odmówiło dostępu (HTTP 403, {prev['blocked']['at']}). Sprawdź warunki "
            "i dopiero wtedy użyj --clear-block."
        )
    adapter = SaosAdapter()
    dump = entry["address"]["dump"]
    deletions = entry["address"]["deletions"]
    if base_url:
        dump = base_url.rstrip("/") + urlsplit(dump).path
        deletions = base_url.rstrip("/") + urlsplit(deletions).path
    adapter.base = dump
    start = f"{years[0]}-01-01" if years else None
    end = f"{years[1]}-12-31" if years else None
    since = None
    if prev:
        if next_:
            if not prev.get("complete"):
                raise Refused("--next wymaga ukończonego okna; najpierw je wznów.")
            since = next_window(prev)
        elif prev.get("judgment_start") == start and prev.get("judgment_end") == end:
            since = prev.get("since")
    try:
        state = run(
            d,
            adapter,
            ShapeChecked(http, check_dump_page),
            page_size=page_size,
            max_pages=math.ceil(limit / page_size),
            max_records=limit,
            since=since,
            judgment_start=start,
            judgment_end=end,
        )
    except ValueError as e:
        raise Refused(str(e)) from e
    if state.get("complete") and not http.blocked:
        dstate = sync_deletions(
            d,
            entry,
            http,
            base=deletions,
            page_size=page_size,
            max_pages=max(1, math.ceil(limit / page_size)),
        )
        state = _read_json(d / "state.json")
        state["deletions"] = dstate
    if http.blocked:
        state["blocked"] = http.blocked
        atomic_write(
            d / "state.json", json.dumps(state, ensure_ascii=False, indent=2) + "\n"
        )
    return state


# --------------------------------------------------------------------------- sync


def require_opt_in(sid, entry, accept_unverified_terms):
    """Per-source opt-in for an experimental source; raises Refused before anything is
    created or fetched. Returns whether this source was acknowledged."""
    acknowledged = accept_unverified_terms == sid
    if needs_ack(entry) and not acknowledged:
        other = (
            f" (--accept-unverified-terms {accept_unverified_terms} dotyczy innego "
            "źródła)"
            if isinstance(accept_unverified_terms, str)
            else ""
        )
        raise Refused(
            f"{sid}: źródło eksperymentalne, {TERMS_LABEL[terms_status(entry)]}{other}. "
            "Automatyczne pobieranie jest wyłączone. Przeczytaj ujawnienie "
            f"(`sync judgments --source {sid} --plan`) i uruchom ponownie z "
            f"{opt_in_flag(sid)}, jeśli akceptujesz to ryzyko."
        )
    return acknowledged


def sync(
    sid,
    target,
    *,
    years=None,
    limit=None,
    page_size=None,
    parquet=(),
    accept_unverified_terms=None,
    base_url=None,
    interval=None,
    http=None,
    next_=False,
    clear_block=False,
    registry=None,
    interrupt=None,
    notify=None,
    download=None,
):
    """Run one bounded sync for one explicitly chosen source. Returns (result, exit name).

    accept_unverified_terms: the source id named by the per-source opt-in; anything else
    (None, True, another id) refuses an experimental source before anything is created.
    notify(disclosure) is called after all checks and before any file or socket is
    opened, so the user sees the source, terms date, restrictions, years and size first.
    download: a tools.juddges_hf.Download (experimental, S09) that fetches and verifies
    the pinned Parquet parts one at a time instead of reading local --parquet files."""
    reg = registry or load_registry()
    if sid not in reg["sources"]:
        raise Refused(f"Nieznane źródło: {sid}")
    entry = reg["sources"][sid]
    target = check_target(target)
    years_t = parse_years(years)
    if entry["availability"] == "unavailable":
        raise Refused(f"{sid}: niedostępne. {entry['availability_note']}")
    acknowledged = require_opt_in(sid, entry, accept_unverified_terms)
    if limit is not None and limit < 1:
        raise Refused("--limit musi być dodatni")
    shown = disclosure(
        sid,
        entry,
        years=years_t,
        limit=limit,
        page_size=page_size,
        acknowledged=acknowledged,
    )
    if notify is not None:
        notify(shown)
    d = target / sid
    d.mkdir(parents=True, exist_ok=True)
    if clear_block:
        st = _read_json(d / "state.json")
        if st and st.pop("blocked", None):
            atomic_write(
                d / "state.json", json.dumps(st, ensure_ascii=False, indent=2) + "\n"
            )
    ack = {"flag": opt_in_flag(sid), "at": now()} if needs_ack(entry) else None
    started = now()
    if entry["adapter"] == "parquet-local":
        state, infos = sync_parquet(
            sid,
            entry,
            d,
            parquet=parquet,
            years=years_t,
            limit=limit,
            interrupt=interrupt,
            infos=download.infos() if download else None,
            prepare=download.prepare if download else None,
            release=download.release if download else None,
        )
        if download is not None:
            inputs = {"huggingface": download.inputs()}
            requests = download.requests
        else:
            inputs = {
                "parquet": [
                    {k: i[k] for k in ("name", "bytes", "rows", "sha256")}
                    for i in infos
                ]
            }
            requests = 0
    else:
        pol = entry["polite"]
        if interval is None:
            interval = pol["interval_s"]
        if interval < pol["interval_s"] and not (base_url and _loopback(base_url)):
            raise Refused(f"--interval co najmniej {pol['interval_s']} s")
        if http is None:
            http = PoliteHttp(
                interval, max_wait=pol["max_retry_after_s"], max_429=pol["max_429"]
            )
        state = sync_saos(
            sid,
            entry,
            d,
            years=years_t,
            limit=limit,
            page_size=page_size,
            base_url=base_url,
            http=http,
            next_=next_,
        )
        inputs = {"base": base_url or entry["address"]["home"]}
        requests = http.requests
    revived = clear_revived(d)
    stopped = state.get("stopped")
    blocked = state.get("blocked")
    dels = state.get("deletions") or {}
    by_source = str(stopped or "").startswith(("HTTP", "Giving up", "Malformed"))
    deletions_stopped = dels.get("stopped") not in (None, "max_pages")
    exit_name = "stopped" if blocked or by_source or deletions_stopped else "ok"
    result = {
        "started": started,
        "finished": now(),
        "complete": state.get("complete", False),
        "stopped": stopped,
        "blocked": blocked,
        "counts": state.get("counts"),
        "deletions": dels or None,
        "revived": revived,
        "requests": requests,
        "waited_s": getattr(http, "waited", 0.0) if http else 0.0,
        "resume": "powtórz to samo polecenie" if not state.get("complete") else None,
    }
    if state.get("complete") and entry["adapter"] == "saos-dump":
        result["next"] = "kolejne zmiany u źródła: to samo polecenie z --next"
    manifest = write_manifest(
        d, sid, entry, acknowledged=ack, inputs=inputs, state=state, result=result
    )
    return {
        "source": sid,
        "action": "sync",
        "directory": str(d),
        "terms_label": TERMS_LABEL[terms_status(entry)],
        "experimental": needs_ack(entry),
        "disclosure": shown,
        **result,
        "documents": manifest["counts"]["documents"],
        "tombstones": manifest["counts"]["tombstones"],
    }, exit_name


# --------------------------------------------------------------------------- remote query


def remote_query(target, sid, query, *, limit=10, http=None, registry=None):
    """On-the-fly query to a remote source. Off by default: without the opt-in in
    <target>/config.json this raises before any socket is opened."""
    reg = registry or load_registry()
    cfg = load_config(check_target(target))
    if not cfg["online_queries"] or sid not in cfg["online_sources"]:
        raise Offline(
            "Zapytania w locie są wyłączone (tryb offline). Włącz świadomie: "
            f"sources --target DIR --enable-online {sid}."
        )
    oq = reg["sources"][sid]["online_query"]
    if oq["status"] != "available" or not oq.get("query_param"):
        raise Refused(
            f"{sid}: zapytania w locie niezintegrowane. {oq.get('note') or ''}"
        )
    if not 1 <= limit <= 50 or not query.strip() or len(query) > 500:
        raise Refused("Zapytanie 1–500 znaków, limit 1–50")
    url = oq["url"] + "?" + urlencode({oq["query_param"]: query, "pageSize": limit})
    return json.loads((http or PoliteHttp(2.0)).get(url))


# --------------------------------------------------------------------------- duplicates


def duplicates(target, max_pairs=100):
    """Pairs with the same normalised signature across the user's source segments,
    labelled by tools.judgment_identity.classify. Nothing is merged or removed; the same
    signature in two different courts stays separate (distinct)."""
    target = check_target(target)
    rows = []
    for db_path in sorted(target.glob("*/segment.sqlite")):
        uri = db_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows += db.execute(
                """SELECT d.source,d.source_id,d.original_id,d.signature,d.decision_date,
                d.court,t.body FROM documents d LEFT JOIN texts t ON t.id=d.id"""
            ).fetchall()
    blocks = {}
    for r in rows:
        for key in split_signatures(r[3]):
            blocks.setdefault(key, []).append(r)
    counts, pairs = {}, []
    for key, group in sorted(blocks.items()):
        prepared = []
        for src, sid, orig, sig, date, court, body in group:
            tok = text_tokens(body or "")
            prepared.append(
                (
                    {
                        "source": src,
                        "source_id": sid,
                        "original_id": orig,
                        "date": date or "",
                        "court": court_key(court, sig),
                        "hash": text_hash(tok) if tok else None,
                    },
                    minhash(shingles(tok)) if tok else None,
                )
            )
        for i in range(len(prepared)):
            for j in range(i + 1, len(prepared)):
                (a, ma), (b, mb) = prepared[i], prepared[j]
                if (a["source"], a["source_id"]) == (b["source"], b["source_id"]):
                    continue
                sim = minhash_similarity(ma, mb) if ma and mb else None
                label, reason = classify(dict(a, similarity=sim), b)
                counts[label] = counts.get(label, 0) + 1
                if len(pairs) < max_pairs:
                    pairs.append(
                        {
                            "signature": key,
                            "a": f"judgment:{a['source']}:{a['source_id']}",
                            "b": f"judgment:{b['source']}:{b['source_id']}",
                            "label": label,
                            "reason": reason,
                        }
                    )
    return {"counts": counts, "pairs": pairs, "merged": 0}


# --------------------------------------------------------------------------- CLI


def sources_options(p):
    p.add_argument("--target", type=Path, help="katalog orzeczeń użytkownika")
    p.add_argument(
        "--duplicates",
        action="store_true",
        help="pary o tej samej sygnaturze między źródłami w --target (bez scalania)",
    )
    p.add_argument("--enable-online", metavar="SOURCE", help="włącz zapytania w locie")
    p.add_argument("--disable-online", action="store_true")
    p.add_argument(
        "--accept-unverified-terms",
        metavar="SOURCE",
        help="zgoda dla jednego źródła eksperymentalnego (to samo ID co --enable-online)",
    )


def sync_options(p):
    p.add_argument(
        "--source", required=True, choices=sorted(load_registry()["sources"])
    )
    p.add_argument("--target", type=Path, required=True)
    p.add_argument("--years", help="RRRR albo RRRR-RRRR (data orzeczenia)")
    p.add_argument("--limit", type=int, help="najwyżej tyle rekordów w tym przebiegu")
    p.add_argument("--plan", action="store_true", help="tylko plan, bez zmian i sieci")
    p.add_argument("--page-size", type=int)
    p.add_argument("--interval", type=float, help="sekundy między żądaniami")
    p.add_argument(
        "--parquet",
        action="append",
        default=[],
        type=Path,
        help="lokalny plik albo katalog Parquet (źródła plikowe; bez pobierania)",
    )
    p.add_argument(
        "--accept-unverified-terms",
        metavar="SOURCE",
        help="zgoda dla tego jednego źródła eksperymentalnego; musi być równe --source",
    )
    p.add_argument(
        "--download",
        action="store_true",
        help="EKSPERYMENTALNE (S09): pobierz przypiętą rewizję z Hugging Face "
        "(tylko juddges-pl-nsa; jawny wybór, nigdy w setup)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="pokaż wersję, warunki, części, rozmiar i miejsce; nic nie pobieraj",
    )
    p.add_argument(
        "--non-interactive",
        action="store_true",
        help="bez pytań; wybór wyłącznie przez flagi (--download i zgoda)",
    )
    p.add_argument(
        "--json", action="store_true", help="tylko JSON (bez tekstu na stderr)"
    )
    p.add_argument(
        "--keep-parts", action="store_true", help="zachowaj pobrane części Parquet"
    )
    p.add_argument(
        "--index",
        action="store_true",
        help="po pełnym imporcie zaktualizuj indeks <target>/_index",
    )
    p.add_argument(
        "--remove",
        action="store_true",
        help="usuń katalog <target>/<source> (segment, stan, pobrane części)",
    )
    p.add_argument("--next", action="store_true", help="kolejne okno zmian (SAOS)")
    p.add_argument("--clear-block", action="store_true", help="po 403, świadomie")
    p.add_argument("--base-url", help="lokalne lustro albo atrapa API (testy)")


def _emit(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def main_sources(a):
    reg = load_registry()
    try:
        cfg = None
        if a.enable_online or a.disable_online:
            if a.target is None:
                raise Refused("--enable-online/--disable-online wymaga --target")
            if a.enable_online and a.enable_online not in reg["sources"]:
                raise Refused(f"Nieznane źródło: {a.enable_online}")
            cfg = set_online(
                a.target,
                None if a.disable_online else a.enable_online,
                a.accept_unverified_terms,
                reg,
            )
        out = {
            "schema": reg["schema"],
            "as_of": reg["as_of"],
            "note": reg["note"],
            "offline_default": True,
            "sources": [describe(k, v) for k, v in reg["sources"].items()],
        }
        if a.target is not None:
            target = check_target(a.target)
            out["target"] = str(target)
            out["config"] = cfg or load_config(target)
            for s in out["sources"]:
                s["local"] = local_status(target, s["id"])
            if a.duplicates:
                out["duplicates"] = duplicates(target)
    except Refused as e:
        _emit({"error": str(e), "refused": True})
        return EXIT["refused"]
    _emit(out)
    return EXIT["ok"]


def _show(d):
    print(disclosure_text(d), file=sys.stderr, flush=True)


def remove_source(sid, target):
    """Remove one user source directory written by `sync judgments` (the module of that
    source). Refuses directories that this module did not create."""
    if sid not in load_registry()["sources"]:
        raise Refused(f"Nieznane źródło: {sid}")
    d = check_target(target) / sid
    if not d.exists():
        return {
            "source": sid,
            "action": "remove",
            "directory": str(d),
            "removed": False,
        }
    marks = ("state.json", "manifest.json", "segment.sqlite", "download")
    if not d.is_dir() or d.is_symlink() or not any((d / m).exists() for m in marks):
        raise Refused(f"{d} nie wygląda na katalog źródła orzeczeń; nic nie usunięto.")
    import shutil

    shutil.rmtree(d)
    return {
        "source": sid,
        "action": "remove",
        "directory": str(d),
        "removed": True,
        "note": "Indeks <target>/_index usuwa te rekordy przy następnym judgments index.",
    }


def main_sync(a):
    if getattr(a, "remove", False):
        try:
            _emit(remove_source(a.source, a.target))
            return EXIT["ok"]
        except (Refused, OSError) as e:
            _emit({"source": a.source, "error": str(e), "refused": True})
            return EXIT["refused"]
    if getattr(a, "download", False):
        from tools import juddges_hf

        return juddges_hf.main(a)
    if getattr(a, "dry_run", False):
        a.plan = True
    try:
        if a.plan:
            _emit(
                plan(
                    a.source,
                    a.target,
                    years=a.years,
                    limit=a.limit,
                    page_size=a.page_size,
                    parquet=a.parquet,
                )
            )
            return EXIT["ok"]
        result, exit_name = sync(
            a.source,
            a.target,
            years=a.years,
            limit=a.limit,
            page_size=a.page_size,
            parquet=a.parquet,
            accept_unverified_terms=a.accept_unverified_terms,
            base_url=a.base_url,
            interval=a.interval,
            next_=a.next,
            clear_block=a.clear_block,
            notify=None if getattr(a, "json", False) else _show,
        )
    except Refused as e:
        out = {"source": a.source, "error": str(e), "refused": True}
        entry = load_registry()["sources"].get(a.source)
        if entry is not None:  # what the opt-in would accept, also when refused
            try:
                years = parse_years(a.years)
            except Refused:
                years = None
            out["disclosure"] = disclosure(
                a.source,
                entry,
                years=years,
                limit=a.limit if a.limit and a.limit > 0 else None,
                page_size=a.page_size,
                acknowledged=a.accept_unverified_terms == a.source,
            )
            if not getattr(a, "json", False):
                _show(out["disclosure"])
        _emit(out)
        return EXIT["refused"]
    except (OSError, sqlite3.Error, ValueError) as e:
        _emit({"source": a.source, "error": str(e)})
        return EXIT["error"]
    except KeyboardInterrupt:
        print("przerwano; to samo polecenie wznawia", file=sys.stderr)
        return EXIT["stopped"]
    _emit(result)
    return EXIT[exit_name]


def options(sub, sync_parser):
    """Register `sources` and `sync judgments` on lexscope.py. The acts sync keeps its
    flags; its --out is checked in dispatch() so that `sync judgments` does not need it."""
    sources_options(sub.add_parser("sources", help="optional judgment sources (N08)"))
    for action in sync_parser._actions:
        if action.dest == "out":
            action.required = False
    targets = sync_parser.add_subparsers(dest="sync_target")
    sync_options(
        targets.add_parser(
            "judgments", help="plan or run a bounded sync of one judgment source"
        )
    )


def dispatch(a, parser):
    """Exit code for `sources` and `sync judgments`, else None (acts sync continues)."""
    if a.cmd == "sources":
        return main_sources(a)
    if a.cmd == "sync" and getattr(a, "sync_target", None) == "judgments":
        return main_sync(a)
    if a.cmd == "sync" and a.out is None:
        parser.error(
            "the following arguments are required: --out (developer build); to sync an"
            " installation with ELI use: sync --check --target D, then sync --yes"
            " --target D"
        )
    return None
