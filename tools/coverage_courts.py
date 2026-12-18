"""Read the local audit catalogue. Optionally compare to public UZP search counts."""

import argparse
import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


def uzp_counts():
    result = {}
    for kind in ("all", "KIO", "KIO_wyrok"):
        form = {"Pg": "1", "CountStats": "true", "Kind": "" if kind == "all" else "KIO"}
        if kind == "KIO_wyrok":
            form["KIO.DecT"] = "wyrok"
        with urlopen(
            "https://orzeczenia.uzp.gov.pl/Home/GetResults",
            data=urlencode(form).encode(),
            timeout=20,
        ) as res:
            html = res.read().decode()
        match = re.search(r"Liczba znalezionych dokumentów:\s*(\d+)", html)
        if not match:
            raise ValueError("Check UZP search form manually")
        result[kind] = int(match[1])
    return result


def compare(db, as_of):
    result = {}
    for source in ("pl-nsa-enriched", "pl-court-enriched", "uzp-kio"):
        sql = """SELECT count(*) AS records, sum(sentence_flag) AS sentence_flags,
        min(nullif(decision_date,'')) AS earliest,
        max(CASE WHEN decision_date<=? THEN decision_date END) AS latest_not_future,
        sum(decision_date>?) AS future, sum(nullif(decision_date,'') IS NULL) AS undated,
        sum(text_bytes=0) AS empty_text FROM documents WHERE source=?"""
        result[source] = dict(db.execute(sql, (as_of, as_of, source)).fetchone())
        if source == "pl-nsa-enriched":
            result["administrative"] = dict(
                db.execute(
                    sql
                    + """ AND (court LIKE 'NSA %' OR court LIKE 'Wojewódzki Sąd Administracyjny %'
            OR court='Naczelny Sąd Administracyjny')""",
                    (as_of, as_of, source),
                ).fetchone()
            )
    result["additional_common_saos"] = dict(
        db.execute(
            """
       SELECT count(DISTINCT original_id) AS extra_ids,
       max(CASE WHEN decision_date<=? THEN decision_date END) AS latest_not_future
       FROM documents s WHERE source='saos' AND original_source='COMMON_COURT'
       AND NOT EXISTS (SELECT 1 FROM documents d WHERE d.source='pl-court-enriched' AND d.source_id=s.original_id)
       """,
            (as_of,),
        ).fetchone()
    )
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path)
    p.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 15))
    p.add_argument(
        "--live-uzp",
        action="store_true",
        help="Fetch three public search counts from UZP",
    )
    args = p.parse_args()
    connection = sqlite3.connect(
        args.database.resolve().as_uri() + "?mode=ro", uri=True
    )
    connection.row_factory = sqlite3.Row
    output = compare(connection, args.as_of.isoformat())
    connection.close()
    if args.live_uzp:
        output["live_uzp"] = uzp_counts()
    print(json.dumps(output, indent=2))
