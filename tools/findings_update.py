"""Findings after a change of the law and the public export of findings (N03).

check: for every finding of a findings.sqlite, find its provision in a newer release
(stable unit_id through identity.sqlite, then fragment ID, then label) and compare the
text with the baseline release the findings were linked against. States: unchanged,
provision_changed, provision_removed, ambiguous (e.g. two units labelled Art. 38a),
needs_review (no act, act not local or absent). Deterministic tests that run locally are
recomputed: quote location, numbering (how many units carry the label) and expenditure
limit sums (tools.limits). Everything else (formal date tests, court rulings, model
interpretations, metadata checks) is marked for review when the provision changed.
Recomputed results go to a separate SQLite file; the imported findings are only read.

export-public: a new SQLite with approved rows only. Court judgments are not published:
rows whose primary evidence is a ruling (D9) are omitted, and judgment material is removed
from descriptions, quotes, caveats, dates, evidence, sources and history of the others.
Every omission and redaction is counted with its reason; the source file is only read.

    python -m tools.findings check FINDINGS --release NEW [--baseline OLD] --out CHECKS.sqlite
    python -m tools.findings export-public FINDINGS --out PUBLIC.sqlite [--approved IDS]
"""

import json
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import findings, identity, limits

CHECK_SCHEMA = "findings-checks-v1"
PUBLIC_SCHEMA = "findings-public-v1"
FILTER = "judgments-v1"
NUMBERING_CLAIM = re.compile(
    r"tym samym numerze|dwa artyku|dwie jednostki|podw[óo]jn\w* (?:numer|art)|numeracj",
    re.IGNORECASE,
)
LIMIT_CLAIM = re.compile(r"limit\w*\s+wydatk|sum\w* limit", re.IGNORECASE)


# ---------------------------------------------------------------- release lookups


class Units:
    """Read-only units of one release, per act, with stable IDs when available."""

    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "units.sqlite"
        if not self.path.exists():
            raise ValueError(f"No units.sqlite in {self.root}")
        ident = self.root / "identity.sqlite"
        self.identity = ident if ident.exists() else None
        with closing(findings.ro(self.path)) as db:
            self.acts = {r[0] for r in db.execute("SELECT DISTINCT eli FROM units")}
        self._cache = {}

    def act(self, eli):
        if eli not in self._cache:
            with closing(findings.ro(self.path)) as db:
                self._cache[eli] = [
                    dict(r)
                    for r in db.execute(
                        "SELECT id,label,seq,body FROM units WHERE eli=? ORDER BY seq",
                        (eli,),
                    )
                ]
            if len(self._cache) > 32:
                self._cache.pop(next(iter(self._cache)))
        return self._cache[eli]

    def fragment(self, eli, fid):
        return next((u for u in self.act(eli) if u["id"] == fid), None)

    def labelled(self, eli, label):
        return [u for u in self.act(eli) if label and u["label"] == label]

    def resolve(self, uid):
        """identity.resolve in this release, or None (no identity or never issued)."""
        if not self.identity or not uid:
            return None
        return identity.resolve(self.identity, uid)

    def act_sha(self, eli):
        return findings.sha(
            "\n".join(identity.content(u["body"]) for u in self.act(eli))
        )


def same_text(a, b):
    return identity.content(a) == identity.content(b)


# ---------------------------------------------------------------- deterministic tests


def limit_summary(body):
    r = limits.parse(body)
    return {
        "outcome": r["outcome"],
        "sum": r["sum"],
        "checks": [
            {k: c.get(k) for k in ("kind", "stated", "computed", "difference", "match")}
            for c in r["checks"]
        ],
    }


def quote_test(f, release):
    """Quote location recomputed in the new release, like the import does."""
    quotes = [
        {"text": q["text"], "origin": q.get("origin")}
        for q in f["quotes"]
        if q.get("text")
    ]
    if not quotes or not f["eli"]:
        return None
    targets = [(f["eli"], f["label"])] + [
        (r.get("eli"), r.get("label"))
        for r in f.get("act_refs") or []
        if r.get("eli") and (r.get("eli"), r.get("label")) != (f["eli"], f["label"])
    ]
    outcome = findings.locate(release, *targets[0], quotes)[0]
    for eli, label in targets[1:]:
        if outcome not in ("not_found", "partial", "no_quote"):
            break
        alt = findings.locate(release, eli, label, quotes)[0]
        if alt in ("exact", "normalized", "letters"):
            outcome = alt
            break
    return {
        "test": "quote_location",
        "imported": f["quote_match"],
        "recomputed": outcome,
        "changed": outcome != f["quote_match"],
    }


def numbering_test(f, before, after):
    if not f["label"] or not f["eli"]:
        return None
    n0 = len(before.labelled(f["eli"], f["label"])) if f["eli"] in before.acts else 0
    n1 = len(after.labelled(f["eli"], f["label"])) if f["eli"] in after.acts else 0

    def kind(n):
        return "missing" if n == 0 else "unique" if n == 1 else "duplicate"

    out = {
        "test": "numbering",
        "label": f["label"],
        "baseline_units": n0,
        "recomputed_units": n1,
        "baseline": kind(n0),
        "recomputed": kind(n1),
        "changed": n0 != n1,
    }
    if NUMBERING_CLAIM.search(f"{f['title']} {f['claim']}"):
        # The finding is about a repeated number: the check reproduces or not.
        out["claim"] = "duplicate_number"
        out["claim_still_holds"] = n1 > 1
    return out


def limit_test(f, body_before, body_after):
    text = f"{f['title']} {f['claim']}"
    if not (
        LIMIT_CLAIM.search(text)
        or limits.detect(body_before or "")
        or limits.detect(body_after or "")
    ):
        return None
    a = limit_summary(body_before) if body_before is not None else None
    b = limit_summary(body_after) if body_after is not None else None
    return {
        "test": "limit_sum",
        "baseline": a,
        "recomputed": b,
        "changed": a != b,
        "note": limits.NOTE,
    }


# ---------------------------------------------------------------- check


def locate_unit(f, before, after):
    """(state, scope, reason, before_unit, after_unit) for one finding."""
    eli = f["eli"]
    if not eli:
        return "needs_review", "none", "no_act", None, None
    if eli not in before.acts:
        return "needs_review", "act", "act_not_in_baseline", None, None
    if eli not in after.acts:
        return "needs_review", "act", "act_absent", None, None
    corrected = f.get("corrected", {}).get("unit_id")
    uid = corrected or f["unit_id"]
    old = before.fragment(eli, f["fragment_id"]) if f["fragment_id"] else None
    if uid and old is None and before.identity:
        found = before.resolve(uid)
        if found and found.get("status") == "current":
            old = before.fragment(eli, found["fragment_id"])
    if uid or old:
        found = after.resolve(uid)
        if found and found["status"] == "removed":
            return "provision_removed", "unit", "identity_removed", old, None
        new = None
        if found and found["status"] == "current":
            new = after.fragment(eli, found["fragment_id"])
        if new is None and f["fragment_id"]:
            new = after.fragment(eli, f["fragment_id"])
        if new is None:
            label = old["label"] if old else f["label"]
            same = after.labelled(eli, label)
            if len(same) > 1:
                return "ambiguous", "unit", "duplicate_label_after", old, None
            if not same:
                return "provision_removed", "unit", "label_missing", old, None
            new = same[0]
        if old is None:
            return "needs_review", "unit", "no_baseline_text", None, new
        state = "unchanged" if same_text(old["body"], new["body"]) else None
        return state or "provision_changed", "unit", "text_compared", old, new
    if len(f["unit_candidates"] or []) > 1:
        return "ambiguous", "unit", "several_candidates", None, None
    if f["label"]:
        olds = before.labelled(eli, f["label"])
        news = after.labelled(eli, f["label"])
        if len(news) > 1 or len(olds) > 1:
            return "ambiguous", "unit", "duplicate_label", None, None
        if not news:
            reason = "label_missing" if olds else "label_never_local"
            state = "provision_removed" if olds else "needs_review"
            return state, "unit", reason, olds[0] if olds else None, None
        if not olds:
            return "needs_review", "unit", "label_new", None, news[0]
        state = "unchanged" if same_text(olds[0]["body"], news[0]["body"]) else None
        return state or "provision_changed", "unit", "label_text_compared", olds[0], news[0]  # fmt: skip
    # Act-level finding (e.g. a regulation without a named provision).
    state = "unchanged" if before.act_sha(eli) == after.act_sha(eli) else None
    return state or "provision_changed", "act", "act_text_compared", None, None


def check(path, release, baseline=None, out=None, report=None, now=None):
    """Post-change check of every finding in path against release; results to out."""
    path, release = Path(path), Path(release)
    if out is None:
        raise ValueError("Provide --out for the recomputed results")
    out = Path(out)
    baseline = Path(baseline) if baseline else path.parent
    for p in (path, release / "units.sqlite", baseline / "units.sqlite"):
        if not p.exists():
            raise ValueError(f"Missing {p}")
    if out.resolve() == path.resolve():
        raise ValueError("Recomputed results never go into the imported findings file")
    at = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with closing(findings.ro(path)) as db:
        meta = dict(db.execute("SELECT key,value FROM meta").fetchall())
        # A public findings file has no status column (S03): nothing is withdrawn there.
        has_status = any(
            r[1] == "status" for r in db.execute("PRAGMA table_info(findings)")
        )
        live = " WHERE status!='withdrawn'" if has_status else ""
        ids = [
            r[0] for r in db.execute(f"SELECT id FROM findings{live} ORDER BY rowid")
        ]
        withdrawn = (
            db.execute(
                "SELECT COUNT(*) FROM findings WHERE status='withdrawn'"
            ).fetchone()[0]
            if has_status
            else 0
        )
    before, after = Units(baseline), Units(release)
    new_release = findings.Release(release)
    base_sha = findings.units_sha(baseline)
    rows, states, reasons, tests = [], Counter(), Counter(), Counter()
    for fid in ids:
        f = findings.get_finding(path, fid)
        state, scope, reason, old, new = locate_unit(f, before, after)
        done = []
        q = quote_test(f, new_release)
        if q:
            done.append(q)
        n = numbering_test(f, before, after)
        if n:
            done.append(n)
        if scope == "unit" and (old or new):
            lim = limit_test(
                f, old["body"] if old else None, new["body"] if new else None
            )
            if lim:
                done.append(lim)
        for t in done:
            tests[(t["test"], "changed" if t["changed"] else "same")] += 1
        review = state != "unchanged" or any(t["changed"] for t in done)
        states[state] += 1
        reasons[reason] += 1
        rows.append(
            {
                "finding_id": fid,
                "state": state,
                "scope": scope,
                "reason": reason,
                "review": review,
                "fragment_before": old["id"] if old else None,
                "fragment_after": new["id"] if new else None,
                "label_after": new["label"] if new else None,
                "tests": done,
                # Imported values the recomputation is compared with, kept apart.
                "imported": {
                    k: f[k]
                    for k in (
                        "series",
                        "verification_type",
                        "status",
                        "unit_id",
                        "quote_match",
                    )
                },
                "not_recomputed": [
                    e
                    for e in sorted({x["type"] for x in f["evidence"]})
                    if e != "quote_check"
                ]
                if review
                else [],
            }
        )
    run_id = "check-" + at.replace(":", "").replace("-", "")
    counts = {
        "findings": len(ids),
        "withdrawn_skipped": withdrawn,
        "states": dict(states),
        "reasons": dict(reasons),
        "needs_review": sum(r["review"] for r in rows),
        "recomputed": {
            "findings_with_tests": sum(1 for r in rows if r["tests"]),
            "tests": {f"{t}:{o}": n for (t, o), n in sorted(tests.items())},
            "numbering_claims": dict(
                Counter(
                    "still_holds" if t["claim_still_holds"] else "no_longer_holds"
                    for r in rows
                    for t in r["tests"]
                    if t.get("claim") == "duplicate_number"
                )
            ),
        },
        "by_series": {
            s: dict(Counter(r["state"] for r in rows if r["imported"]["series"] == s))
            for s in sorted({r["imported"]["series"] for r in rows})
        },
    }
    run = {
        "run_id": run_id,
        "at": at,
        "findings_file": path.name,
        "findings_run": meta.get("last_run"),
        "import_release": meta.get("release"),
        "import_units_sha256": meta.get("units_sha256"),
        "baseline": baseline.name,
        "baseline_units_sha256": base_sha,
        "baseline_matches_import": bool(
            base_sha and base_sha == meta.get("units_sha256")
        ),
        "release": release.name,
        "release_units_sha256": findings.units_sha(release),
        "counts": counts,
    }
    write_checks(out, run, rows)
    if report:
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        detail = {
            **run,
            "output": str(out),
            "not_unchanged": [
                {k: r[k] for k in ("finding_id", "state", "reason", "review")}
                for r in rows
                if r["state"] != "unchanged"
            ],
            "changed_tests": [
                {"finding_id": r["finding_id"], "test": t["test"]}
                for r in rows
                for t in r["tests"]
                if t["changed"]
            ],
            "note": "Stan po aktualizacji dotyczy przepisu i testów deterministycznych. "
            "Nie potwierdza ani nie obala znaleziska. " + findings.FORMAL_NOTE,
        }
        Path(report).write_text(
            json.dumps(detail, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return run


CHECK_DDL = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS check_runs(run_id TEXT PRIMARY KEY, at TEXT NOT NULL, info TEXT);
CREATE TABLE IF NOT EXISTS checks(run_id TEXT NOT NULL, finding_id TEXT NOT NULL,
  state TEXT NOT NULL, scope TEXT, reason TEXT, review INTEGER NOT NULL,
  fragment_before TEXT, fragment_after TEXT, label_after TEXT, tests TEXT,
  imported TEXT, not_recomputed TEXT, PRIMARY KEY(run_id, finding_id));
"""


def write_checks(out, run, rows):
    out.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(out)) as db:
        db.executescript(CHECK_DDL)
        db.execute("INSERT OR REPLACE INTO meta VALUES('schema',?)", (CHECK_SCHEMA,))
        db.execute(
            "INSERT INTO check_runs VALUES(?,?,?)",
            (run["run_id"], run["at"], json.dumps(run, ensure_ascii=False)),
        )
        db.executemany(
            "INSERT INTO checks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    run["run_id"],
                    r["finding_id"],
                    r["state"],
                    r["scope"],
                    r["reason"],
                    int(r["review"]),
                    r["fragment_before"],
                    r["fragment_after"],
                    r["label_after"],
                    json.dumps(r["tests"], ensure_ascii=False),
                    json.dumps(r["imported"], ensure_ascii=False),
                    json.dumps(r["not_recomputed"]),
                )
                for r in rows
            ],
        )
        db.commit()


def latest(path, ids=None):
    """{finding_id: newest recomputed check} from a checks file, or {} without one."""
    path = Path(path)
    if not path.exists():
        return {}
    with closing(findings.ro(path)) as db:
        row = db.execute(
            "SELECT run_id,info FROM check_runs ORDER BY at DESC, run_id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return {}
        info = json.loads(row["info"])
        sql = "SELECT * FROM checks WHERE run_id=?"
        args = [row["run_id"]]
        if ids is not None:
            ids = list(ids)
            if not ids:
                return {}
            sql += f" AND finding_id IN ({','.join('?' * len(ids))})"
            args += ids
        out = {}
        for r in db.execute(sql, args):
            d = dict(r)
            for k in ("tests", "imported", "not_recomputed"):
                d[k] = json.loads(d[k]) if d[k] else None
            d["review"] = bool(d["review"])
            d["state_label"] = findings.UPDATE_STATES.get(d["state"])
            d["checked_at"] = info["at"]
            d["baseline"] = info["baseline"]
            d["release"] = info["release"]
            out[d.pop("finding_id")] = d
    return out


# ---------------------------------------------------------------- public export

# Markers of judgment material. Strong ones apply to every text (also provision quotes).
# General court words ("sąd", "orzeczenie") also appear in statutes, so they count only in
# the descriptions of rows linked to a ruling (judgments, D9, court_ruling evidence).
STRONG = (
    ("signature", findings.SIGNATURE),
    (
        "judgment_source",
        re.compile(r"\bSAOS\b|saos\.org\.pl|orzeczenia\.[a-z.]*gov\.pl", re.IGNORECASE),
    ),
    (
        "court_name",
        re.compile(
            r"(?<!\bo\s)\b(?:Sąd\w*\s+(?:Najwyższ|Apelacyjn|Okręgow|Rejonow|Administracyjn)\w*"
            r"|Naczeln\w+\s+Sąd\w*|Wojewódzk\w+\s+Sąd\w*|Trybunał\w*\s+Konstytucyjn\w*"
            r"|Krajow\w+\s+Izb\w+\s+Odwoławcz\w*|NSA|WSA|KIO|SN|TK)\b"
        ),
    ),
    (
        "judgment_word",
        re.compile(r"\b(?:wyrok\w*|uzasadnieni\w*|judykat\w*|sygn\.)", re.IGNORECASE),
    ),
)
DESCRIPTIVE = STRONG + (
    (
        "court_word",
        re.compile(
            r"\b(?:orzecze\w*|orzeczeni\w*|orzecznictw\w*|sąd\w*)\b", re.IGNORECASE
        ),
    ),
)
COURT_URL = re.compile(
    r"saos\.org\.pl|orzeczenia\.|\.sn\.pl|trybunal\.gov\.pl", re.IGNORECASE
)
OMIT_STATUS = ("withdrawn", "retracted", "superseded")
PLACEHOLDER = "[pominięto: materiał orzeczniczy]"


def markers(text, rules=DESCRIPTIVE):
    return [name for name, rx in rules if text and rx.search(text)]


class Redactor:
    def __init__(self):
        self.fields = Counter()  # (field, marker) -> count
        self.rows = {}

    def hit(self, fid, field, found):
        for m in found or ["source_field"]:
            self.fields[(field, m)] += 1
        self.rows.setdefault(fid, set()).add(field)

    def text(self, fid, field, value, rules=DESCRIPTIVE):
        found = markers(value, rules)
        if found:
            self.hit(fid, field, found)
            return None
        return value

    def items(self, fid, field, values, rules=DESCRIPTIVE, key=None):
        kept = []
        for v in values or []:
            found = markers(key(v) if key else v, rules)
            if found:
                self.hit(fid, field, found)
            else:
                kept.append(v)
        return kept


def linked(f):
    return bool(
        f["judgments"]
        or "D9" in f["also_in"]
        or any(e["type"] == "court_ruling" for e in f["evidence"])
    )


def redact(f, red):
    """Public form of one finding, or (None, reason) when the row cannot be published."""
    fid = f["id"]
    rules = DESCRIPTIVE if linked(f) else STRONG
    title = red.text(fid, "title", f["title"], rules)
    if title is None:
        return None, "title_judgment_derived"
    claim = red.text(fid, "claim", f["claim"], rules)
    detail = red.text(fid, "detail", f["detail"], rules)
    if f["judgments"]:
        red.hit(fid, "judgments", ["judgment_record"])
    evidence = []
    for e in f["evidence"]:
        if e["type"] == "court_ruling":
            red.hit(fid, "evidence", ["court_ruling_evidence"])
            continue
        if markers(e.get("detail"), rules):
            red.hit(fid, "evidence", markers(e.get("detail"), rules))
            continue
        evidence.append(e)
    sources = []
    for s in f["sources"]:
        if COURT_URL.search(s.get("url") or "") or markers(s.get("label"), STRONG):
            red.hit(fid, "sources", ["judgment_source"])
        else:
            sources.append(s)
    quotes = [
        {k: q.get(k) for k in ("text", "origin", "match", "unit_ids") if k in q}
        for q in red.items(fid, "quotes", f["quotes"], STRONG, key=lambda q: q["text"])
    ]
    dates = {
        "reported": f["dates"]["reported"],
        "about": red.items(
            fid, "dates", f["dates"]["about"], rules, key=lambda d: d.get("what") or ""
        ),
    }
    refs = [r for r in f["source_refs"] if not r.startswith("D9")]
    if len(refs) < len(f["source_refs"]):
        red.hit(fid, "source_refs", ["d9_reference"])
    also = [s for s in f["also_in"] if s != "D9"]
    if len(also) < len(f["also_in"]):
        red.hit(fid, "also_in", ["d9_reference"])
    caveats = red.items(fid, "caveats", f["caveats"], rules)
    if f["verification_type"] == "formal_date_test" and findings.FORMAL_NOTE not in caveats:  # fmt: skip
        caveats.insert(0, findings.FORMAL_NOTE)
    occurrences = []
    for o in f["occurrences"]:
        if o["origin"] == "D9" or str(o["file"] or "").startswith("d9_"):
            red.hit(fid, "occurrences", ["d9_reference"])
        else:
            occurrences.append(o)
    history = []
    for h in f["history"]:
        h = dict(h)
        for k in ("before", "after"):
            if markers(h[k], rules):
                red.hit(fid, "history", markers(h[k], rules))
                h[k] = PLACEHOLDER
        history.append(h)
    out = {
        "id": fid,
        "series": f["series"],
        "also_in": also,
        "source_ref": refs[0] if refs else None,
        "source_refs": refs,
        "title": title,
        "claim": claim if claim is not None else PLACEHOLDER,
        "detail": detail if detail is not None else PLACEHOLDER,
        "eli": f["eli"],
        "act_title": f["act_title"],
        "provision": f["provision"],
        "label": f["label"],
        "unit_id": f["unit_id"],
        "unit_candidates": f["unit_candidates"],
        "quotes": quotes,
        "quote_match": f["quote_match"],
        "version_category": f["version_category"],
        "sources": sources,
        "dates": dates,
        "verification_type": f["verification_type"],
        "evidence": evidence,
        "caveats": caveats,
        "qualifiers": f["qualifiers"],
        "status": f["status"],
        "redacted": sorted(red.rows.get(fid, ())),
        "_occurrences": occurrences,
        "_history": history,
    }
    return out, None


PUBLIC_DDL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE findings(id TEXT PRIMARY KEY, series TEXT, also_in TEXT, source_ref TEXT,
  source_refs TEXT, title TEXT, claim TEXT, detail TEXT, eli TEXT, act_title TEXT,
  provision TEXT, label TEXT, unit_id TEXT, unit_candidates TEXT, quotes TEXT,
  quote_match TEXT, version_category TEXT, sources TEXT, dates TEXT,
  verification_type TEXT, evidence TEXT, caveats TEXT, qualifiers TEXT, status TEXT,
  redacted TEXT);
CREATE TABLE occurrences(finding_id TEXT, origin TEXT, file TEXT, anchor TEXT,
  line_start INTEGER, line_end INTEGER, kind TEXT, source_ref TEXT);
CREATE TABLE history(finding_id TEXT, run_id TEXT, at TEXT, change TEXT, field TEXT,
  before TEXT, after TEXT);
CREATE TABLE related(a TEXT, b TEXT, score REAL, reason TEXT);
"""
PUBLIC_JSON = (
    "also_in",
    "source_refs",
    "unit_candidates",
    "quotes",
    "sources",
    "dates",
    "evidence",
    "caveats",
    "qualifiers",
    "redacted",
)


SCANNED = (
    (
        "findings",
        (
            "title",
            "claim",
            "detail",
            "caveats",
            "evidence",
            "sources",
            "dates",
            "source_refs",
            "quotes",
        ),
    ),
    ("history", ("before", "after")),
    ("occurrences", ("file", "anchor", "source_ref")),
    ("meta", ("value",)),
)


def leak_scan(path, rules=STRONG):
    """Judgment markers left in the public file: with STRONG it must be empty; with
    DESCRIPTIVE it counts general court words (statutory text) for the report."""
    hits = Counter()
    with closing(findings.ro(path)) as db:
        for table, cols in SCANNED:
            for row in db.execute(f"SELECT {','.join(cols)} FROM {table}"):
                for col, value in zip(cols, row, strict=True):
                    for m in markers(value, rules):
                        hits[f"{table}.{col}:{m}"] += 1
    return dict(hits)


def export_public(path, out, report=None, approved=None, now=None):
    """Public findings file built from approved rows only; path is opened read-only."""
    path, out = Path(path), Path(out)
    if out.exists():
        raise ValueError(f"{out} exists; the public export always goes to a new file")
    if out.resolve() == path.resolve():
        raise ValueError("The export never writes into its source")
    allow = None
    if approved is not None:
        allow = {
            line.strip()
            for line in Path(approved).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        }
    at = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with closing(findings.ro(path)) as db:
        meta = dict(db.execute("SELECT key,value FROM meta").fetchall())
        ids = [r[0] for r in db.execute("SELECT id FROM findings ORDER BY rowid")]
        related = [tuple(r) for r in db.execute("SELECT a,b,score,reason FROM related")]
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        reviews = (
            db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0]
            if "reviews" in tables
            else 0
        )
    red, kept, omitted = Redactor(), [], []
    for fid in ids:
        f = findings.get_finding(path, fid)
        reason = None
        if f["status"] in OMIT_STATUS:
            reason = f"status_{f['status']}"
        elif allow is not None and fid not in allow:
            reason = "not_approved"
        elif f["verification_type"] == "court_ruling":
            reason = "court_ruling_primary"
        row = None
        if reason is None:
            row, reason = redact(f, red)
        if row is None:
            omitted.append({"id": fid, "series": f["series"], "reason": reason})
        else:
            kept.append(row)
    keep = {r["id"] for r in kept}
    tmp = out.with_name(out.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    out.parent.mkdir(parents=True, exist_ok=True)
    pairs = [x for x in related if x[0] in keep and x[1] in keep]
    counts = {
        "source_rows": len(ids),
        "published": len(kept),
        "omitted": len(omitted),
        "omitted_by_reason": dict(Counter(o["reason"] for o in omitted)),
        "omitted_by_series": dict(Counter(o["series"] for o in omitted)),
        "rows_with_redactions": sum(1 for r in kept if r["redacted"]),
        "redactions": {
            f"{field}:{m}": n for (field, m), n in sorted(red.fields.items())
        },
        "redacted_fields": dict(
            Counter(field for r in kept for field in r["redacted"])
        ),
        "related_pairs_dropped": len(related) - len(pairs),
        "manual_reviews_not_exported": reviews,
    }
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript(PUBLIC_DDL)
        for r in kept:
            row = {
                k: (json.dumps(v, ensure_ascii=False) if k in PUBLIC_JSON else v)
                for k, v in r.items()
                if not k.startswith("_")
            }
            db.execute(
                f"INSERT INTO findings({','.join(row)}) VALUES({','.join('?' * len(row))})",
                list(row.values()),
            )
            db.executemany(
                "INSERT INTO occurrences VALUES(?,?,?,?,?,?,?,?)",
                [
                    (
                        r["id"],
                        o["origin"],
                        o["file"],
                        o["anchor"],
                        o["line_start"],
                        o["line_end"],
                        o["kind"],
                        o["source_ref"],
                    )
                    for o in r["_occurrences"]
                ],
            )
            db.executemany(
                "INSERT INTO history VALUES(?,?,?,?,?,?,?)",
                [
                    (
                        r["id"],
                        h["run_id"],
                        h["at"],
                        h["change"],
                        h["field"],
                        h["before"],
                        h["after"],
                    )
                    for h in r["_history"]
                ],
            )
        db.executemany("INSERT INTO related VALUES(?,?,?,?)", pairs)
        info = {
            "schema": PUBLIC_SCHEMA,
            "filter": FILTER,
            "built_at": at,
            "source_run": meta.get("last_run"),
            "source_pin": meta.get("source_pin"),
            "release": meta.get("release"),
            "counts": json.dumps(counts, ensure_ascii=False),
            "note": findings.NOTE,
        }
        db.executemany("INSERT INTO meta VALUES(?,?)", list(info.items()))
        db.commit()
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("public export failed quick_check")
    leaks = leak_scan(tmp)
    if leaks:
        tmp.unlink()
        raise ValueError(f"Judgment markers left in the public export: {leaks}")
    words = leak_scan(tmp, DESCRIPTIVE)
    os.replace(tmp, out)
    result = {
        "output": str(out),
        "built_at": at,
        "counts": counts,
        "leak_scan": {},
        # General court words kept in rows without any link to a ruling (statute text).
        "court_words_kept": words,
    }
    if report:
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        detail = {
            **result,
            "filter": FILTER,
            "rules": {
                "omitted_rows": "status withdrawn/retracted/superseded; not on the approved list; primary evidence a court ruling (D9); title with judgment material",
                "redacted_items": "judgment records, court_ruling evidence, court source links, D9 references and occurrences; titles, claims, details, caveats, dates, evidence details and history texts with judgment markers; provision quotes with strong markers",
                "markers_strong": [name for name, _ in STRONG],
                "markers_descriptive_for_linked_rows": [
                    name for name, _ in DESCRIPTIVE
                ],
            },
            "omitted": omitted,
            "redacted_rows": [
                {"id": fid, "fields": sorted(fields)}
                for fid, fields in sorted(red.rows.items())
                if fid in keep
            ],
        }
        Path(report).write_text(
            json.dumps(detail, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return result


# ---------------------------------------------------------------- CLI (tools.findings)


def add_commands(sub):
    c = sub.add_parser("check", help="post-change check against a newer release")
    c.add_argument("findings", type=Path, help="findings.sqlite (read-only)")
    c.add_argument("--release", type=Path, required=True, help="release to check")
    c.add_argument(
        "--baseline",
        type=Path,
        help="release the findings were linked against (default: findings' folder)",
    )
    c.add_argument("--out", type=Path, required=True, help="checks SQLite to append to")
    c.add_argument("--report", type=Path)
    x = sub.add_parser("export-public", help="public findings file without judgments")
    x.add_argument("findings", type=Path, help="findings.sqlite (read-only)")
    x.add_argument("--out", type=Path, required=True, help="new SQLite file")
    x.add_argument("--report", type=Path)
    x.add_argument("--approved", type=Path, help="file with approved finding IDs")


def run_command(a):
    if a.cmd == "check":
        return check(a.findings, a.release, a.baseline, a.out, a.report)
    return export_public(a.findings, a.out, a.report, a.approved)
