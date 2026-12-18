"""Read-only data-quality report for the judgment catalogue and sample checks of SAOS and UZP.

    python -m tools.judgments_quality --data "$SRC" --catalog "$J/judgments.sqlite" \
        --out data/candidates/c04/quality.json --as-of 2026-12-15

Counts empty and near-empty texts, defective dates (missing, future, before 1900, before the
year in the signature, far after it), coverage by year and per-source maxima. The samples read
at most a few hundred source records. Nothing is written next to the sources.
"""

import argparse
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

try:
    from tools.judgment_identity import (
        court_key,
        header_date,
        normalize_signature,
        split_signatures,
    )
    from tools.judgment_text import display_text, is_html
except ImportError:  # python tools/judgments_quality.py
    from judgment_identity import (
        court_key,
        header_date,
        normalize_signature,
        split_signatures,
    )
    from judgment_text import display_text, is_html

NEAR_EMPTY = 200
_SIG_YEAR = re.compile(r"/(\d{2}|\d{4})$")
KIO_SIG = re.compile(r"^KIO(?:/UZP)? \d{1,5}/\d{2}$")
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# administrative gap and common-court gap as stated in ORZECZENIA.md
GAPS = {"pl-nsa-enriched": "2025-03-05", "pl-court-enriched": "2024-02-29"}


def signature_year(sig, as_of):
    """Year of registration encoded in the case number ('777/23' -> 2023), or None."""
    keys = split_signatures(sig)
    if not keys:
        return None
    m = _SIG_YEAR.search(keys[0])
    if not m:
        return None
    y = int(m[1])
    if y >= 100:
        return y
    return 2000 + y if 2000 + y <= as_of.year else 1900 + y


def date_problem(value, sig, as_of, lag=15):
    """None if plausible; otherwise one of missing, malformed, future, before_1900,
    before_signature_year, long_after_signature_year."""
    if not value:
        return "missing"
    if not ISO.match(value):
        return "malformed"
    try:
        d = date.fromisoformat(value)
    except ValueError:
        return "malformed"
    if d > as_of:
        return "future"
    if d.year < 1900:
        return "before_1900"
    year = signature_year(sig, as_of)
    if year is not None:
        if d.year < year:
            return "before_signature_year"
        if d.year > year + lag:
            return "long_after_signature_year"
    return None


def catalogue_checks(conn, as_of):
    out = {}
    for (source,) in conn.execute("SELECT DISTINCT source FROM documents ORDER BY 1"):
        problems, examples = {}, {}
        for rid, sig, d in conn.execute(
            "SELECT rowid,signature,decision_date FROM documents WHERE source=?",
            (source,),
        ):
            p = date_problem(d, sig, as_of)
            if p:
                problems[p] = problems.get(p, 0) + 1
                ex = examples.setdefault(p, [])
                if len(ex) < 3:
                    ex.append({"id": rid, "signature": sig, "date": d})
        row = conn.execute(
            """SELECT count(*), sum(text_bytes=0), sum(text_bytes>0 AND text_bytes<?),
            min(nullif(decision_date,'')),
            max(CASE WHEN decision_date<=? THEN decision_date END)
            FROM documents WHERE source=?""",
            (NEAR_EMPTY, as_of.isoformat(), source),
        ).fetchone()
        years = dict(
            conn.execute(
                """SELECT substr(decision_date,1,4),count(*) FROM documents
            WHERE source=? AND decision_date BETWEEN '2018' AND ? GROUP BY 1""",
                (source, as_of.isoformat()),
            )
        )
        out[source] = {
            "records": row[0],
            "empty_text": row[1],
            f"near_empty_text_under_{NEAR_EMPTY}_bytes": row[2],
            "earliest_date": row[3],
            "latest_plausible_date": row[4],
            "date_problems": problems,
            "date_problem_examples": examples,
            "records_by_year_since_2018": years,
        }
        if source in GAPS:
            out[source]["records_after_gap_start"] = conn.execute(
                "SELECT count(*) FROM documents WHERE source=? AND decision_date>? AND decision_date<=?",
                (source, GAPS[source], as_of.isoformat()),
            ).fetchone()[0]
    out["saos_by_court_type"] = {
        k: dict(zip(("records", "latest_plausible_date", "empty_text"), v))
        for k, *v in conn.execute(
            """SELECT original_source, count(*),
            max(CASE WHEN decision_date<=? THEN decision_date END), sum(text_bytes=0)
            FROM documents WHERE source='saos' GROUP BY 1""",
            (as_of.isoformat(),),
        )
    }
    return out


def sample_ids(conn, where, n, salt="c04"):
    """Deterministic pseudo-random sample: order by SHA-1 of salt+rowid."""
    rows = [r[0] for r in conn.execute(f"SELECT rowid FROM documents WHERE {where}")]
    rows.sort(key=lambda r: hashlib.sha1(f"{salt}:{r}".encode()).digest())
    return rows[:n]


TAG = re.compile(r"</?[a-zA-Z][^<>]{0,200}>")


def check_saos(data, conn, n, as_of):
    """HTML conversion and metadata plausibility of a stratified SAOS sample."""
    per = max(1, n // 4)
    ids = []
    for code in (
        "COMMON_COURT",
        "SUPREME_COURT",
        "CONSTITUTIONAL_TRIBUNAL",
        "NATIONAL_APPEAL_CHAMBER",
    ):
        ids += sample_ids(conn, f"source='saos' AND original_source='{code}'", per)
    results = []
    for rid in ids:
        path, sig, d, court, kind, orig = conn.execute(
            "SELECT path,signature,decision_date,court,kind,original_source FROM documents WHERE rowid=?",
            (rid,),
        ).fetchone()
        item = json.loads((data / path).read_bytes())
        body = item.get("textContent") or ""
        text, fmt = display_text("saos", body)
        issues = []
        if not body.strip():
            issues.append("empty_text")
        if fmt == "html" and TAG.search(text):
            issues.append("tags_left_after_conversion")
        if fmt == "html" and len(text) < 0.3 * len(re.sub(r"<[^>]*>", "", body)):
            issues.append("conversion_lost_text")
        if "&nbsp;" in text or "&amp;" in text:
            issues.append("entities_left")
        p = date_problem(d, sig, as_of)
        if p:
            issues.append("date_" + p)
        if not sig:
            issues.append("no_signature")
        if court_key(court, sig) == "unknown":
            issues.append("court_unknown")
        if kind not in ("SENTENCE", "DECISION", "RESOLUTION", "REASONS", "REGULATION"):
            issues.append("judgment_type_" + str(kind))
        head = text[:1500].upper()
        keys = split_signatures(sig)
        if keys and not any(
            k.split(" ")[-1] in (normalize_signature(head) or "") for k in keys
        ):
            issues.append("signature_not_in_header")
        results.append(
            {
                "id": rid,
                "saos_id": item.get("id"),
                "court_type": item.get("courtType"),
                "source_code": orig,
                "signature": sig,
                "date": d,
                "court": court,
                "format": fmt,
                "html_markup": is_html(body),
                "chars_plain": len(text),
                "issues": issues,
            }
        )
    return summarize_sample(results)


def check_uzp(data, conn, n, as_of):
    """Text present, KIO signature format, date versus the date written in the header."""
    import pyarrow.parquet as pq

    ids = sample_ids(conn, "source='uzp-kio'", n)
    rows = {}
    for rid in ids:
        rows[rid] = conn.execute(
            "SELECT path,row_index,signature,decision_date,kind,text_bytes FROM documents WHERE rowid=?",
            (rid,),
        ).fetchone()
    by_file = {}
    for rid, (path, idx, *_rest) in rows.items():
        by_file.setdefault(path, []).append((idx, rid))
    texts = {}
    for path, items in by_file.items():
        table = pq.read_table(data / path, columns=["text", "author", "created"])
        for idx, rid in items:
            texts[rid] = (
                table.column("text")[idx].as_py() or "",
                table.column("author")[idx].as_py(),
                table.column("created")[idx].as_py(),
            )
    results = []
    for rid in ids:
        path, idx, sig, d, kind, _size = rows[rid]
        text, author, _created = texts[rid]
        issues = []
        if len(text.strip()) < NEAR_EMPTY:
            issues.append("text_missing_or_short")
        norm = normalize_signature(sig)
        is_kio = (author or "").startswith("Krajowa Izba")
        if is_kio and not (norm and KIO_SIG.match(norm)):
            issues.append("kio_signature_not_parsed")
        if sig and not KIO_SIG.match(normalize_signature(sig) or ""):
            issues.append("signature_format")
        p = date_problem(d, sig, as_of)
        if p:
            issues.append("date_" + p)
        hd = header_date(text)
        if d and hd and hd != d:
            issues.append("date_differs_from_header")
        if kind == "UNKNOWN":
            issues.append("kind_unknown")
        results.append(
            {
                "id": rid,
                "signature": sig,
                "normalized": norm,
                "date": d,
                "header_date": hd,
                "author": author,
                "kind": kind,
                "chars": len(text),
                "issues": issues,
            }
        )
    out = summarize_sample(results)
    out["authors"] = {}
    for r in results:
        out["authors"][r["author"]] = out["authors"].get(r["author"], 0) + 1
    return out


def summarize_sample(results):
    counts = {}
    for r in results:
        for issue in r["issues"]:
            counts[issue] = counts.get(issue, 0) + 1
    return {
        "checked": len(results),
        "without_issues": sum(not r["issues"] for r in results),
        "issues": counts,
        "records": results,
    }


def uzp_author_mismatch(data, conn):
    """Rows of uzp-kio whose deciding organ is not the KIO (the catalogue labels all as KIO)."""
    import pyarrow.parquet as pq

    counts = {}
    for (path,) in conn.execute(
        "SELECT DISTINCT path FROM documents WHERE source='uzp-kio' ORDER BY 1"
    ):
        for a in pq.read_table(data / path, columns=["author"]).column(0).to_pylist():
            counts[a] = counts.get(a, 0) + 1
    return dict(sorted(counts.items(), key=lambda x: -x[1]))


def run(data, cat, as_of, n_saos=40, n_uzp=40):
    with closing(
        sqlite3.connect(Path(cat).resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        return {
            "as_of": as_of.isoformat(),
            "catalog": str(cat),
            "sources": catalogue_checks(conn, as_of),
            "uzp_authors": uzp_author_mismatch(data, conn),
            "saos_sample": check_saos(data, conn, n_saos, as_of),
            "uzp_sample": check_uzp(data, conn, n_uzp, as_of),
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument(
        "--catalog", type=Path, default=Path("data/audit/judgments/judgments.sqlite")
    )
    p.add_argument("--out", type=Path, default=Path("data/candidates/c04/quality.json"))
    p.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 15))
    p.add_argument("--saos", type=int, default=40)
    p.add_argument("--uzp", type=int, default=40)
    args = p.parse_args()
    report = run(args.data, args.catalog, args.as_of, args.saos, args.uzp)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    brief = {k: v for k, v in report.items() if k not in ("saos_sample", "uzp_sample")}
    for k in ("saos_sample", "uzp_sample"):
        brief[k] = {x: y for x, y in report[k].items() if x != "records"}
    print(json.dumps(brief, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
