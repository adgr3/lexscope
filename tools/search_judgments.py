"""Resumable contentless SQLite FTS5 shards over the local judgment catalogue."""

import argparse
import hashlib
import json
import multiprocessing
import os
import re
import sqlite3
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pyarrow.parquet as pq

try:
    from tools.judgment_text import display_text, public_url
    from tools.judgments_index import ID_BASE, Index, parse_query, to_match
except ImportError:  # run as python tools/search_judgments.py
    from judgment_text import display_text, public_url
    from judgments_index import ID_BASE, Index, parse_query, to_match


def ro(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def body_rows(data, src, path, start=0):
    if Path(path).is_absolute() or ".." in Path(path).parts:
        raise ValueError("Invalid source path")
    if src == "saos":
        yield json.loads((data / path).read_bytes()).get("textContent") or ""
        return
    col = "full_text" if src == "pl-nsa-enriched" else "text"
    parquet = pq.ParquetFile(data / path)
    first = 0
    while first < parquet.num_row_groups:
        n = parquet.metadata.row_group(first).num_rows
        if start < n:
            break
        first += 1
        start -= n
    for batch in parquet.iter_batches(
        batch_size=256,
        columns=[col],
        use_threads=False,
        row_groups=list(range(first, parquet.num_row_groups)),
    ):
        if start >= batch.num_rows:
            start -= batch.num_rows
            continue
        column = batch.column(0).slice(start)
        start = 0
        for text in column.to_pylist():
            yield text or ""


def jobs(cat, out):
    with closing(ro(cat)) as conn:
        for i, (src, path, start, end, n) in enumerate(
            conn.execute("""SELECT source,CASE WHEN source='saos' THEN 'saos' ELSE path END AS part,
        min(rowid),max(rowid),count(*) FROM documents GROUP BY source,part ORDER BY count(*),part""")
        ):
            if end - start + 1 != n:
                raise ValueError("Non-contiguous catalogue range")
            yield out / f"{i:04d}-{src}.sqlite", src, path, start, end


def normalize(s):
    return s.replace("ł", "l").replace("Ł", "L")


def build_shard(task):
    data, cat, job = task
    dest, src, path, start, end = job
    if dest.exists():
        return
    tmp = dest.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(ro(cat)) as metadata, closing(sqlite3.connect(tmp)) as db:
        records = metadata.execute(
            "SELECT rowid,path,row_index,text_bytes FROM documents WHERE rowid BETWEEN ? AND ? ORDER BY rowid",
            (start, end),
        )
        db.executescript("""
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        PRAGMA cache_size=-32000;
        CREATE VIRTUAL TABLE idx USING fts5(body,content='',detail=none,columnsize=0,tokenize='unicode61 remove_diacritics 2');
        CREATE TABLE progress(first_id INTEGER,last_id INTEGER,indexed INTEGER,bytes INTEGER);
        """)
        count = size = 0

        def emit():
            nonlocal count, size
            for rid, locator, index, expected in records:
                if src == "saos":
                    body = next(body_rows(data, src, locator))
                else:
                    if locator != path or index != rid - start:
                        raise ValueError("Incorrect source locator")
                    body = next(texts, None)
                if body is None or len(body.encode()) != expected:
                    raise ValueError(f"Data mismatch at {rid}")
                if body.strip():
                    count += 1
                    size += expected
                    yield rid, normalize(body)

        texts = iter(()) if src == "saos" else body_rows(data, src, path)
        with db:
            db.executemany("INSERT INTO idx(rowid,body) VALUES(?,?)", emit())
            if next(texts, None) is not None:
                raise ValueError("Additional source rows")
            db.execute(
                "INSERT INTO progress VALUES(?,?,?,?)", (start, end, count, size)
            )
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError(tmp)
    tmp.replace(dest)
    print(dest.name, count, flush=True)


def check(cat, out, create):
    with cat.open("rb") as f:
        h = hashlib.file_digest(f, "sha256")
    marker = out / "catalog.sha256"
    if create:
        out.mkdir(parents=True, exist_ok=True)
        if not marker.exists() and not list(out.glob("*.sqlite")):
            marker.write_text(h.hexdigest(), encoding="ascii")
    if marker.read_text(encoding="ascii") != h.hexdigest():
        raise ValueError("Catalogue changed, build in a new directory")


def build(data, cat, out, workers):
    check(cat, out, True)
    items = [(data, cat, j) for j in jobs(cat, out) if not j[0].exists()]
    with ProcessPoolExecutor(
        workers, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        list(pool.map(build_shard, items))


def progress(paths):
    total = rows = size = 0
    for p in paths:
        with closing(ro(p)) as conn:
            first, last, n, b = conn.execute("SELECT * FROM progress").fetchone()
        total += last - first + 1
        rows += n
        size += b
    return {"shards": len(paths), "scanned": total, "indexed": rows, "text_bytes": size}


def search(cat, paths, query, limit):
    terms = re.findall(r"[^\W_]+", normalize(query))
    if not terms or len(query) > 500 or not 1 <= limit <= 100:
        raise ValueError("Provide 1–500 characters and limit 1–100")
    match = " AND ".join('"' + s + '"' for s in terms)

    def hits(path):
        with closing(ro(path)) as conn:
            return [
                r[0]
                for r in conn.execute(
                    "SELECT rowid FROM idx WHERE idx MATCH ? ORDER BY rowid LIMIT ?",
                    (match, limit),
                )
            ]

    with ThreadPoolExecutor(8) as pool:
        ids = sorted(i for page in pool.map(hits, paths) for i in page)[:limit]
    with closing(ro(cat)) as conn:
        conn.row_factory = sqlite3.Row
        return [
            dict(
                conn.execute(
                    "SELECT rowid AS id,source,source_id,signature,decision_date,court,kind FROM documents WHERE rowid=?",
                    (i,),
                ).fetchone()
            )
            for i in ids
        ]


def get(data, cat, rid):
    with closing(ro(cat)) as conn:
        conn.row_factory = sqlite3.Row
        doc = conn.execute(
            "SELECT rowid AS id,* FROM documents WHERE rowid=?", (rid,)
        ).fetchone()
    if doc is None:
        raise ValueError("Unknown ID")
    row = dict(doc)
    body = next(body_rows(data, row["source"], row["path"], row["row_index"]), None)
    if body is None or len(body.encode()) != row["text_bytes"]:
        raise ValueError("Mismatched source")
    row["body"] = body
    return row


def read(data, cat, rid, offset=0, length=8000, raw=False, index=None):
    """One page of display text, shared by CLI, MCP and web. Offsets count characters of
    the converted text. raw=True pages the stored original instead. Texts are data.
    With the side index (tools.judgments_index) also segment records (ids above
    1 000 000 000) are readable and normalised metadata and duplicates are added."""
    if offset < 0 or not 1 <= length <= 50000:
        raise ValueError("Invalid page")
    idx = open_index(index) if index else None
    if rid > ID_BASE:
        found = idx.segment_text(rid) if idx else None
        if found is None:
            raise ValueError("Unknown ID")
        meta, body = found
        row = {
            "id": rid,
            "signature": meta["signature"],
            "court": meta["court"],
            "kind": meta["kind"],
            "decision_date": meta["raw_date"],
            "source": meta["source"],
            "source_id": meta["source_id"],
            "body": body,
        }
        # the segment keeps converted text; the fetched original stays in its raw/ page
        text, kind = body, "text"
    else:
        row = get(data, cat, rid)
        text, kind = (
            (row["body"], "original")
            if raw
            else display_text(row["source"], row["body"])
        )
    result = {
        k: row[k]
        for k in (
            "id",
            "signature",
            "court",
            "kind",
            "decision_date",
            "source",
            "source_id",
        )
    }
    result.update(
        url=public_url(row["source"], row["source_id"]),
        format=kind,
        offset=offset,
        total=len(text),
        body=text[offset : offset + length],
    )
    if idx:
        meta = idx.get(rid) or {}
        result.update(
            {
                k: meta.get(k)
                for k in (
                    "court_key",
                    "court_type",
                    "kind_norm",
                    "date_status",
                    "origin",
                )
            }
        )
        if meta.get("cluster") is not None:
            result["also_in"] = [
                m
                for m in idx.members({meta["cluster"]})[meta["cluster"]]
                if m["id"] != rid
            ]
    return result


_INDEXES = {}


def open_index(path):
    """One cached read-only Index per side-index directory (web and MCP reuse it). A
    rewritten manifest (an update of a user index, tools/user_judgments.py) reopens it."""
    key = Path(path).resolve()
    manifest = key / "manifest.json"
    stamp = manifest.stat().st_mtime_ns if manifest.exists() else None
    cached = _INDEXES.get(key)
    if cached is None or cached[0] != stamp:
        _INDEXES[key] = (stamp, Index(key))
    return _INDEXES[key][1]


def locate_index(judgments, explicit=None):
    """Side index for a catalogue directory: explicit path, else the environment variable
    LEXSCOPE_JUDGMENTS_INDEX, else <directory>-index beside the catalogue. None when absent
    or built from another catalogue (record count differs); an explicit mismatch raises."""
    if not judgments:
        return None
    judgments = Path(judgments)
    found = None
    for cand in (
        explicit,
        os.environ.get("LEXSCOPE_JUDGMENTS_INDEX"),
        judgments.parent / (judgments.name + "-index"),
    ):
        if cand and (Path(cand) / "manifest.json").exists():
            found = Path(cand)
            break
        if cand is explicit and explicit:
            raise ValueError("No judgments index at the given path")
    if found is None:
        return None
    manifest = json.loads((found / "manifest.json").read_text(encoding="utf-8"))
    with closing(ro(judgments / "judgments.sqlite")) as conn:
        count = conn.execute("SELECT count(*) FROM documents").fetchone()[0]
    if count != manifest.get("by_origin", {}).get("catalog") or not manifest.get(
        "complete"
    ):
        if found == (Path(explicit) if explicit else None):
            raise ValueError(
                "Mismatched judgments index: rebuild it for this catalogue"
            )
        return None
    return found


NO_INDEX = (
    "Bez indeksu pochodnego (python -m tools.judgments_index build, JUDGMENTS.md) wyniki "
    "są w kolejności numerów rekordów, frazy są szukane jako wszystkie słowa, a filtry, "
    "sortowanie i zwijanie duplikatów są niedostępne."
)


def find(
    judgments,
    query="",
    *,
    index=None,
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
    """Shared judgment search for CLI, MCP and web. With ``index`` (side index directory):
    filters, phrases, BM25 ranking with corpus-wide IDF, sort options and collapsed
    duplicates. Without it: the old behaviour (exact stored signature first, then all
    words in record order) and a note; filters and sorting raise ValueError."""
    if index:
        return open_index(index).search(
            query,
            court,
            kind,
            date_from,
            date_to,
            source,
            sort,
            limit,
            offset,
            collapse,
        )
    if any(
        v not in (None, "") for v in (court, kind, date_from, date_to, source)
    ) or sort not in (
        "relevance",
        None,
    ):
        raise ValueError(
            "Filters and sorting need the judgments index: python -m tools.judgments_index build"
        )
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise ValueError("Expected limit 1–100 and offset 0–10000")
    judgments = Path(judgments)
    cat = judgments / "judgments.sqlite"
    paths = sorted((judgments / "fts").glob("*.sqlite"))
    text = (query or "").strip()
    exact = by_signature(cat, text, offset + limit) if 0 < len(text) <= 160 else []
    if exact:
        results, match = exact[offset:], "signature"
    else:
        expr = to_match(parse_query(text), phrases=False)
        results, match = search_expr(cat, paths, expr, offset + limit)[offset:], "terms"
    return {
        "match": match,
        "query": text,
        "ranking": "rowid",
        "offset": offset,
        "limit": limit,
        "results": results,
        "notes": [NO_INDEX],
    }


def search_expr(cat, paths, match, limit):
    """Old shards (detail=none): records matching an FTS5 expression in rowid order."""

    def hits(path):
        with closing(ro(path)) as conn:
            try:
                return [
                    r[0]
                    for r in conn.execute(
                        "SELECT rowid FROM idx WHERE idx MATCH ? ORDER BY rowid LIMIT ?",
                        (match, limit),
                    )
                ]
            except sqlite3.OperationalError as err:
                raise ValueError(f"Unsupported query: {err}") from None

    with ThreadPoolExecutor(8) as pool:
        ids = sorted(i for page in pool.map(hits, paths) for i in page)[:limit]
    with closing(ro(cat)) as conn:
        conn.row_factory = sqlite3.Row
        return [
            dict(
                conn.execute(
                    "SELECT rowid AS id,source,source_id,signature,decision_date,court,kind FROM documents WHERE rowid=?",
                    (i,),
                ).fetchone()
            )
            for i in ids
        ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument(
        "--catalog", type=Path, default=Path("data/audit/judgments/judgments.sqlite")
    )
    parser.add_argument("--out", type=Path, default=Path("data/audit/judgments/fts"))
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("build").add_argument("--workers", type=int, default=4)
    sub.add_parser("status")
    query = sub.add_parser("search")
    query.add_argument("query")
    query.add_argument("--limit", type=int, default=10)
    page = sub.add_parser("get")
    page.add_argument("id", type=int)
    page.add_argument("--offset", type=int, default=0)
    page.add_argument("--length", type=int, default=8000)
    page.add_argument("--raw", action="store_true", help="stored original text")
    args = parser.parse_args()
    if args.action == "get":
        result = read(
            args.data, args.catalog, args.id, args.offset, args.length, args.raw
        )
    else:
        if args.action == "build":
            build(args.data, args.catalog, args.out, args.workers)
        else:
            check(args.catalog, args.out, False)
        paths = sorted(args.out.glob("*.sqlite"))
        result = progress(paths)
        with closing(ro(args.catalog)) as conn:
            result["catalog_records"] = conn.execute(
                "SELECT count(*) FROM documents"
            ).fetchone()[0]
        result["complete"] = result["catalog_records"] == result["scanned"]
        if args.action == "search":
            result.update(lookup(args.catalog, paths, args.query, args.limit))
    print(json.dumps(result, ensure_ascii=False, indent=2))


def by_signature(cat, signature, limit=20):
    if not signature.strip() or len(signature) > 160 or not 1 <= limit <= 100:
        raise ValueError("Invalid signature or limit")
    with closing(ro(cat)) as conn:
        conn.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in conn.execute(
                """SELECT rowid AS id,source,source_id,signature,decision_date,court,kind
            FROM documents WHERE signature=? ORDER BY decision_date DESC LIMIT ?""",
                (signature.strip(), limit),
            )
        ]


def lookup(cat, paths, query, limit):
    exact = by_signature(cat, query, limit) if len(query) <= 160 else []
    if exact:
        return {"match": "signature", "results": exact}
    return {"match": "terms", "results": search(cat, paths, query, limit)}


if __name__ == "__main__":
    main()
