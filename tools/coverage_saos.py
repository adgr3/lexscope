"""Measure SAOS inventory with aggregate search counts and small ID checks."""

import argparse
import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://www.saos.org.pl/api"
COURTS = {
    "COMMON": "COMMON_COURT",
    "CONSTITUTIONAL_TRIBUNAL": "CONSTITUTIONAL_TRIBUNAL",
    "SUPREME": "SUPREME_COURT",
    "NATIONAL_APPEAL_CHAMBER": "NATIONAL_APPEAL_CHAMBER",
    "ADMINISTRATIVE": None,
}


def request(url):
    for delay in (0.75, 3, 8):
        time.sleep(delay)
        try:
            with urlopen(
                Request(
                    url,
                    headers={
                        "Accept": "application/json",
                        "User-Agent": "Lexscope public inventory",
                    },
                ),
                timeout=30,
            ) as resp:
                return json.load(resp)
        except OSError:
            if delay == 8:
                raise


def counts(court, sentences):
    filters = {
        "pageSize": 10,
        "sortingField": "DATABASE_ID",
        "sortingDirection": "DESC",
    }
    if court != "ALL":
        filters["courtType"] = court
    if sentences:
        filters["judgmentTypes"] = "SENTENCE"
    url = API + "/search/judgments?" + urlencode(filters)
    data = request(url)
    q = data["queryTemplate"]
    if q["courtType"]["value"] != filters.get("courtType") or (
        q["judgmentTypes"]["value"] or []
    ) != (["SENTENCE"] if sentences else []):
        raise ValueError(f"Filters ignored for {url}")
    n = data["info"]["totalResults"]
    if n < 0 or len(data["items"]) != min(n, 10):
        raise ValueError(f"Inconsistent total for {url}")
    return {"count": n, "url": url, "top_id": data["items"][0]["id"] if n else None}


def local(db, code):
    stmt = """SELECT count(distinct source_id),count(distinct CASE WHEN sentence_flag=1 THEN source_id END),
            count(distinct CASE WHEN text_bytes>0 THEN source_id END)
            FROM documents WHERE source='saos'"""
    if code is None:
        return (0, 0, 0)
    if code == "ALL":
        return db.execute(stmt).fetchone()
    return db.execute(stmt + " AND original_source=?", (code,)).fetchone()


def audit_one(db, court, code):
    docs = counts(court, False)
    sentences = counts(court, True)
    local_docs, local_sentences, nonempty = local(db, code)
    if docs["count"] < sentences["count"]:
        raise ValueError("Inconsistent sentence count")
    return {
        "records": docs,
        "sentences": sentences,
        "local_ids": local_docs,
        "local_sentences": local_sentences,
        "local_nonempty": nonempty,
        "min_missing_ids": max(0, docs["count"] - local_docs),
    }


def common_match(db):
    n = db.execute(
        "SELECT count(distinct source_id) FROM documents WHERE source='pl-court-enriched'"
    ).fetchone()[0]
    shared = db.execute("""SELECT count(distinct original_id) FROM documents s
        WHERE source='saos' AND original_source='COMMON_COURT'
        AND EXISTS(SELECT 1 FROM documents d WHERE d.source='pl-court-enriched' AND d.source_id=s.original_id)""").fetchone()[
        0
    ]
    return {"juddges_ids": n, "matched_original_ids": shared}


def inspect_id(db, uid):
    url = API + "/judgments/" + str(int(uid))
    data = request(url)["data"]
    if int(data["id"]) != int(uid):
        raise ValueError("Returned different ID")
    orig = data.get("source") or {}
    cached = db.execute(
        "SELECT original_id FROM documents WHERE source='saos' AND source_id=?",
        (str(uid),),
    ).fetchone()
    check = {
        "url": url,
        "court": data["courtType"],
        "cached": bool(cached),
        "original_id": orig.get("judgmentId"),
    }
    if cached:
        check["same_original_id"] = (
            bool(cached[0]) and cached[0] == check["original_id"]
        )
    if data["courtType"] == "COMMON":
        check["juddges_match"] = bool(
            db.execute(
                "SELECT 1 FROM documents WHERE source='pl-court-enriched' AND source_id=?",
                (check["original_id"],),
            ).fetchone()
        )
    return check


def run(db):
    start = datetime.now(UTC).isoformat()
    totals = audit_one(db, "ALL", "ALL")
    courts = {c: audit_one(db, c, s) for c, s in COURTS.items()}
    for key in ("records", "sentences"):
        if sum(item[key]["count"] for item in courts.values()) != totals[key]["count"]:
            raise ValueError(
                "SAOS counts changed during scan or court types are incomplete"
            )
    if sum(item["local_ids"] for item in courts.values()) != totals["local_ids"]:
        raise ValueError("Unknown source in local cache")
    ids = [
        item["records"]["top_id"]
        for item in courts.values()
        if item["records"]["top_id"]
    ]
    cached = db.execute("""SELECT max(cast(source_id as integer)) FROM documents
        WHERE source='saos' GROUP BY original_source""")
    ids.extend(row[0] for row in cached)
    checks = [inspect_id(db, x) for x in dict.fromkeys(ids)]
    common = common_match(db)
    common["local_union_upper_bound"] = (
        common["juddges_ids"]
        + courts["COMMON"]["local_ids"]
        - common["matched_original_ids"]
    )
    return {
        "started_utc": start,
        "finished_utc": datetime.now(UTC).isoformat(),
        "total": totals,
        "courts": courts,
        "common": common,
        "id_checks": checks,
        "notes": [
            "Minimum missing counts refer only to SAOS IDs in the SAOS cache.",
            "JuDDGES uses separate IDs. Only common-court records have been joined by original ID.",
            "ID checks use maximum database IDs by court type, not a random sample.",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    with closing(
        sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        result = run(conn)
    args.out.mkdir(exist_ok=True, parents=True)
    (args.out / "summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
