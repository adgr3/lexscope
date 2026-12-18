"""Catalogue local JuDDGES Parquet and SAOS files. Paths and row numbers locate source rows."""

import argparse
import json
import re
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow.compute as pc
import pyarrow.parquet as pq

FIELDS = {
    "pl-court-enriched": ["_id", "signature", "date", "court_name", "type", "text"],
    "pl-nsa-enriched": [
        "judgment_id",
        "docket_number",
        "judgment_date",
        "court_name",
        "judgment_type",
        "full_text",
    ],
    "uzp-kio": ["id", "created", "text"],
}


def kio_header(text):
    header = text[:600].upper()
    match = re.search(r"\b(W\s*Y\s*R\s*O\s*K|POSTANOWIENIE|UCHWAŁA)\b", header)
    kind = "".join(match[1].split()) if match else "UNKNOWN"
    sig = re.search(r"\bKIO[ /]+\d+\s*/\s*\d+", header)
    return sig[0] if sig else None, kind


def parquet_rows(source, path):
    offset = 0
    fields = FIELDS[source]
    for batch in pq.ParquetFile(path).iter_batches(batch_size=2048, columns=fields):
        columns = {name: batch.column(name) for name in fields}
        text = columns.pop(fields[-1])
        sizes = pc.fill_null(pc.binary_length(text), 0).to_pylist()
        if source == "uzp-kio":
            for (uid, date, body), size in zip(
                zip(*[c.to_pylist() for c in batch.columns]), sizes, strict=True
            ):
                signature, kind = kio_header(body or "")
                yield (
                    uid,
                    signature,
                    date,
                    "KIO",
                    kind,
                    int(kind == "WYROK"),
                    size,
                    offset,
                    None,
                    None,
                )
                offset += 1
            continue
        if source == "pl-nsa-enriched":
            columns["judgment_date"] = pc.strftime(
                columns["judgment_date"], format="%Y-%m-%d"
            )
        for (uid, sig, date, court, kind), size in zip(
            zip(*[c.to_pylist() for c in columns.values()]), sizes, strict=True
        ):
            is_sentence = (kind or "").startswith("Wyrok") or "SENTENCE" in (
                kind or ""
            ).split(", ")
            yield (
                uid,
                sig,
                date[:10] if date else None,
                court,
                kind,
                int(is_sentence),
                size,
                offset,
                None,
                None,
            )
            offset += 1


def saos_row(path):
    item = json.loads(path.read_bytes())
    original = item.get("source") or {}
    kind = item.get("judgmentType")
    sigs = "; ".join(
        c["caseNumber"] for c in item.get("courtCases") or [] if c.get("caseNumber")
    )
    court = ((item.get("division") or {}).get("court") or {}).get("name") or item.get(
        "courtType"
    )
    return (
        item.get("id"),
        sigs,
        item.get("judgmentDate"),
        court,
        kind,
        int(kind == "SENTENCE"),
        len((item.get("textContent") or "").encode()),
        0,
        original.get("code"),
        original.get("judgmentId"),
    )


def catalog(db, data):
    db.execute("""CREATE TABLE documents(
    source TEXT, path TEXT, source_id TEXT, signature TEXT, decision_date TEXT, court TEXT,
    kind TEXT, sentence_flag INTEGER, text_bytes INTEGER, row_index INTEGER,
    original_source TEXT, original_id TEXT)""")
    insert = "INSERT INTO documents VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
    for src in FIELDS:
        print(src, flush=True)
        for path in sorted((data / "juddges" / src / "data").glob("*.parquet")):
            name = path.relative_to(data).as_posix()
            db.executemany(insert, ((src, name, *r) for r in parquet_rows(src, path)))
    print("saos", flush=True)
    for path in sorted((data / "cache/saos/j").glob("*.json")):
        db.execute(insert, ("saos", path.relative_to(data).as_posix(), *saos_row(path)))
    db.execute("CREATE INDEX by_source ON documents(source,source_id)")
    db.execute("CREATE INDEX by_signature ON documents(signature,decision_date)")


def summarize(db):
    summary = {}
    for source in [*FIELDS, "saos"]:
        row = db.execute(
            """SELECT count(*) AS records, count(distinct nullif(trim(source_id),'')) AS distinct_ids,
         count(*) - count(nullif(trim(source_id),'')) AS missing_ids,
         count(nullif(trim(source_id),'')) - count(distinct nullif(trim(source_id),'')) AS duplicate_excess,
         sum(sentence_flag) AS sentence_flagged, sum(text_bytes) AS text_bytes, sum(text_bytes=0) AS empty_text,
         min(decision_date) AS earliest_date,max(decision_date) AS latest_date
         FROM documents WHERE source=?""",
            (source,),
        ).fetchone()
        summary[source] = dict(row)
        summary[source]["types"] = dict(
            db.execute(
                "SELECT coalesce(kind,'unknown'),count(*) FROM documents WHERE source=? GROUP BY kind",
                (source,),
            )
        )
    summary["saos"]["original_sources"] = dict(
        db.execute(
            "SELECT coalesce(original_source,'unknown'),count(*) FROM documents WHERE source='saos' GROUP BY original_source"
        )
    )
    summary["saos"]["common_overlap_by_original_id"] = dict(
        db.execute("""SELECT count(*) AS records, sum(sentence_flag) AS sentence_flagged FROM documents s
        WHERE source='saos' AND original_source='COMMON_COURT' AND EXISTS(
          SELECT 1 FROM documents d WHERE d.source='pl-court-enriched' AND d.source_id=s.original_id)""").fetchone()
    )
    summary["notes"] = [
        "row_index is zero-based in the file at path relative to --data.",
        "sentence_flag: Wyrok prefix in NSA metadata, SENTENCE token for common courts/SAOS. KIO uses a heuristic on the first 600 characters.",
        "Counts represent records. Different identifiers can describe the same decision. Only SAOS common courts are matched by original id.",
        "text_bytes counts UTF-8 bytes before normalization. Empty means null or zero bytes.",
    ]
    return summary


def run(data, out):
    out.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=out) as tmp:
        path = Path(tmp) / "judgments.sqlite"
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA cache_size=-128000")
            with db:
                catalog(db, data)
            report = summarize(db)
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("SQLite integrity check failed")
        finally:
            db.close()
        result = Path(tmp) / "summary.json"
        result.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        path.replace(out / path.name)
        result.replace(out / result.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run(args.data, args.out)
