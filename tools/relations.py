"""Build the directed ELI reference graph for one immutable local release."""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.chronology import (
    CONFLICTS,
    count_dates,
    iso_date,
    notice_dates,
    select_notice,
)

NOTICE = "Inf. o tekście jednolitym"
CHANGE = "Akty zmieniające"
SCHEMA = """
CREATE TABLE nodes(eli TEXT PRIMARY KEY,title TEXT,status TEXT,kind TEXT,published TEXT,signed TEXT);
CREATE TABLE coverage(
 eli TEXT PRIMARY KEY REFERENCES nodes,source TEXT,pdf_sha256 TEXT,text_sha256 TEXT,metadata_sha256 TEXT,
 amendment_count INTEGER,original_with_amendments INTEGER,notice_count INTEGER,latest_notice TEXT REFERENCES nodes,
 notice_published TEXT,notice_signed TEXT,notice_in_force TEXT,notice_selection TEXT,warning TEXT,undated_changes INTEGER,
 changes_after_announcement INTEGER,changes_after_publication INTEGER);
CREATE TABLE edges(
 src TEXT REFERENCES coverage,rel TEXT,dst TEXT REFERENCES nodes,art TEXT,event_date TEXT,ordinal INTEGER,
 PRIMARY KEY(src,rel,ordinal));
CREATE INDEX inbound ON edges(dst,rel);
CREATE INDEX notices ON coverage(latest_notice);
"""


def reader(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def chronology(refs, nodes, original, detail=None):
    """Coverage values for one act. The notice is chosen by tools.chronology, the
    same function tools.notices uses. ``detail`` maps a notice ELI to its cached
    detail record or None. Dates are kept per kind and never substituted."""
    notices = [r["id"] for r in refs.get(NOTICE, [])]
    dates = [r.get("date") for r in refs.get(CHANGE, [])]
    choice = select_notice(
        notices, {n: nodes.get(n, {}).get("promulgation") for n in notices}
    )
    latest = choice.notice if choice else None
    kinds = notice_dates(
        nodes.get(latest), detail(latest) if detail and latest else None
    )
    published, signed = kinds["published"], kinds["signed"]
    flags = choice.flags if choice else ()

    def after(day):
        return sum(1 for d in dates if d and d > day) if day else None

    if not original:
        warning = None
    elif not latest:
        warning = "no_notice"
    elif CONFLICTS.intersection(flags):
        warning = "notice_order_conflict"
    elif (
        any(not iso_date(nodes.get(n, {}).get("promulgation")) for n in notices)
        or not signed
    ):
        warning = "incomplete_notice_dates"
    elif after(published):
        warning = "changes_after_publication"
    elif not all(dates):
        warning = "undated_changes"
    elif after(signed):
        warning = "changes_after_announcement"
    else:
        warning = "verify_notice_content"
    return (
        len(dates),
        int(original),
        len(notices),
        latest,
        published,
        signed,
        kinds["in_force"],
        ",".join(flags) or None,
        warning,
        sum(not d for d in dates),
        after(signed),
        after(published),
    )


def populate(db, release):
    cache = release / "cache/eli"
    nodes = {}
    for path in sorted((cache / "list/DU").glob("*.json")):
        for record in json.loads(path.read_bytes())["items"]:
            nodes[record["ELI"]] = record
    if not nodes:
        raise ValueError("Missing annual lists")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    db.executemany(
        "INSERT INTO nodes VALUES (?,?,?,?,?,?)",
        (
            (
                eli,
                n.get("title"),
                n.get("status"),
                n.get("type"),
                n.get("promulgation"),
                n.get("announcementDate"),
            )
            for eli, n in nodes.items()
        ),
    )

    def detail(eli):
        path = cache / "act" / (eli + ".json")
        meta = json.loads(path.read_bytes()) if path.is_file() else None
        return meta if meta and meta.get("ELI") == eli else None

    acts = reader(release / "acts.sqlite")
    try:
        for eli, src, pdf, text, flags in acts.execute(
            "SELECT eli,source,pdf_sha256,text_sha256,flags FROM acts ORDER BY eli"
        ):
            if eli not in nodes:
                raise ValueError(f"Unknown source {eli}")
            path = cache / "act" / (eli + ".json")
            # A history act built offline from a verified local copy may have no ELI
            # details yet (N02): no edges, detail digest NULL. Default-scope acts
            # always have details (tools.sync).
            raw = path.read_bytes() if path.is_file() else None
            meta = json.loads(raw) if raw is not None else {"ELI": eli}
            if meta["ELI"] != eli:
                raise ValueError(f"Metadata mismatch {eli}")
            refs = meta.get("references") or {}
            edges = [
                (eli, rel, r["id"], r.get("art"), r.get("date"), offset)
                for rel, rows in refs.items()
                for offset, r in enumerate(rows)
            ]
            db.executemany(
                "INSERT OR IGNORE INTO nodes(eli) VALUES (?)",
                ((e[2],) for e in edges if e[2] not in nodes),
            )
            values = chronology(
                refs, nodes, "original_with_amendments" in json.loads(flags), detail
            )
            db.execute(
                "INSERT INTO coverage VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eli,
                    src,
                    pdf,
                    text,
                    hashlib.sha256(raw).hexdigest() if raw is not None else None,
                    *values,
                ),
            )
            db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?)", edges)
    finally:
        acts.close()
    if not db.execute("SELECT count(*) FROM coverage").fetchone()[0]:
        raise ValueError("No source records")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise RuntimeError("Graph integrity check failed")


def build(release):
    dest = release / "relations.sqlite"
    with TemporaryDirectory(dir=release) as tmp:
        path = Path(tmp) / dest.name
        db = sqlite3.connect(path)
        try:
            with db:
                populate(db, release)
            result = {
                "sources": db.execute("SELECT count(*) FROM coverage").fetchone()[0],
                "links": db.execute("SELECT count(*) FROM edges").fetchone()[0],
                "warnings": dict(
                    db.execute(
                        "SELECT warning,count(*) FROM coverage WHERE original_with_amendments=1 GROUP BY warning"
                    )
                ),
                "selection": dict(
                    Counter(
                        flag
                        for (value,) in db.execute(
                            "SELECT notice_selection FROM coverage WHERE notice_selection IS NOT NULL"
                        )
                        for flag in value.split(",")
                    )
                ),
                # Per distinct selected notice; download time is not known here.
                "notice_dates": {
                    k: v
                    for k, v in count_dates(
                        {"published": p, "signed": s, "in_force": f}
                        for p, s, f, _ in db.execute(
                            "SELECT DISTINCT notice_published,notice_signed,notice_in_force,latest_notice"
                            " FROM coverage WHERE latest_notice IS NOT NULL"
                        )
                    ).items()
                    if k != "fetched"
                },
            }
        finally:
            db.close()
        path.replace(dest)
    return result


def related(
    db: Path, eli: str, limit: int = 20, offset: int = 0, relation: str | None = None
) -> dict:
    """Get both directions for one ELI. Every event date is raw ELI metadata."""
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Expected limit 1–100 and offset >= 0")
    conn = reader(db)
    conn.row_factory = sqlite3.Row
    try:
        node = conn.execute("SELECT * FROM nodes WHERE eli=?", (eli,)).fetchone()
        if not node:
            raise ValueError(f"Unknown ELI {eli}")
        coverage = conn.execute("SELECT * FROM coverage WHERE eli=?", (eli,)).fetchone()
        predicate = "(e.src=? OR e.dst=?)"
        args = [eli, eli]
        if relation:
            predicate += " AND e.rel=?"
            args.append(relation)
        query = (
            """SELECT e.*,CASE WHEN e.src=? THEN 'out' ELSE 'in' END AS direction,
          n.title AS other_title, n.status AS other_status, c.pdf_sha256 AS source_revision
          FROM edges e JOIN nodes n ON n.eli=CASE WHEN e.src=? THEN e.dst ELSE e.src END
          JOIN coverage c ON c.eli=e.src WHERE """
            + predicate
            + """
          ORDER BY e.rel,e.src,e.ordinal LIMIT ? OFFSET ?"""
        )
        rows = conn.execute(query, (eli, eli, *args, limit, offset))
        counts = dict(
            conn.execute(
                "SELECT e.rel,count(*) FROM edges e WHERE "
                + predicate
                + " GROUP BY e.rel",
                args,
            )
        )
        return {
            "node": dict(node),
            "coverage": dict(coverage) if coverage else None,
            "counts": counts,
            "total": sum(counts.values()),
            "offset": offset,
            "links": [dict(r) for r in rows],
        }
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    print(json.dumps(build(parser.parse_args().release), indent=2))
