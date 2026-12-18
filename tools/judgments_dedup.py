"""Read-only duplicate analysis of the judgment catalogue. Writes a mapping, never deletes.

Evidence order: (1) same source + source ID, or a shared source-system ID (SAOS
source.judgmentId = JuDDGES _id), (2) normalised signature + date + court, (3) text hash and
near-duplicate MinHash. Pairs are labelled same, distinct or uncertain. Only 'same' edges form
clusters. Uncertain pairs are written to a separate table and file and are never merged.

    python -m tools.judgments_dedup --data "$SRC" --catalog "$J/judgments.sqlite" \
        --out data/candidates/c04/dedup --workers 12
"""

import argparse
import collections
import json
import multiprocessing
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

try:
    from tools.judgment_identity import (
        classify,
        court_key,
        header_date,
        header_signature,
        minhash,
        minhash_similarity,
        plain_text,
        shingles,
        split_signatures,
        text_hash,
        text_tokens,
    )
except ImportError:  # python tools/judgments_dedup.py
    from judgment_identity import (
        classify,
        court_key,
        header_date,
        header_signature,
        minhash,
        minhash_similarity,
        plain_text,
        shingles,
        split_signatures,
        text_hash,
        text_tokens,
    )

TEXT = {"pl-court-enriched": "text", "pl-nsa-enriched": "full_text", "uzp-kio": "text"}
MAX_BLOCK = 500


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def recover_headers(data, conn):
    """uzp-kio rows without a catalogue signature or date: read them from the text header.
    The catalogue heuristic misses the pre-2010 form 'KIO/UZP 777/08' and the 'created'
    field is empty in 1 886 rows. Returns {rowid: (signature, date)}. Read-only."""
    import pyarrow.parquet as pq

    found = {}
    rows = conn.execute(
        """SELECT rowid,path,row_index,signature,decision_date FROM documents
        WHERE source='uzp-kio' AND (signature IS NULL OR signature='' OR decision_date='')
        ORDER BY path,row_index"""
    ).fetchall()
    by_path = collections.defaultdict(list)
    for rid, path, idx, sig, date in rows:
        by_path[path].append((idx, rid, sig, date))
    for path, items in by_path.items():
        col = pq.read_table(Path(data) / path, columns=["text"]).column(0)
        for idx, rid, sig, date in items:
            text = col[idx].as_py()
            found[rid] = (sig or header_signature(text), date or header_date(text))
    return found


def load(cat, data=None):
    """Metadata of every record, grouped into blocks by normalised signature."""
    meta, blocks, unsigned = {}, collections.defaultdict(list), collections.Counter()
    with closing(ro(cat)) as conn:
        recovered = recover_headers(data, conn) if data else {}
        for row in conn.execute(
            """SELECT rowid,source,source_id,original_id,signature,decision_date,court,
            path,row_index,text_bytes,kind FROM documents"""
        ):
            rid, src, sid, orig, sig, date, court, path, idx, size, kind = row
            if rid in recovered:
                if not sig and recovered[rid][0]:
                    unsigned["uzp-kio signature from header"] += 1
                if not date and recovered[rid][1]:
                    unsigned["uzp-kio date from header"] += 1
                sig, date = recovered[rid]
            keys = split_signatures(sig)
            if not keys:
                unsigned[src] += 1
                continue
            meta[rid] = (src, sid, orig, sig, date or "", court, path, idx, size, kind)
            for key in keys:
                blocks[key].append(rid)
        original = conn.execute(
            """SELECT s.rowid,d.rowid FROM documents s JOIN documents d
            ON d.source='pl-court-enriched' AND d.source_id=s.original_id
            WHERE s.source='saos' AND s.original_source='COMMON_COURT'"""
        ).fetchall()
    blocks = {k: v for k, v in blocks.items() if len(v) > 1}
    return meta, blocks, unsigned, original


def _fingerprint(source, body):
    tokens = text_tokens(plain_text(source, body))
    mh = minhash(shingles(tokens))
    return (
        text_hash(tokens),
        None if mh is None else json.dumps(mh),
        len(tokens),
    )


def fingerprint_job(job):
    """job = (data, source, path, [(rid,row_index),...]). Returns rows for the fp table."""
    data, source, path, wanted = job
    out = []
    if source == "saos":
        for rid, rel in wanted:
            body = json.loads((Path(data) / rel).read_bytes()).get("textContent")
            out.append((rid, *_fingerprint(source, body or ""), None))
        return path, out
    import pyarrow.parquet as pq

    by_index = {idx: rid for rid, idx in wanted}
    cols = [TEXT[source]] + (["author"] if source == "uzp-kio" else [])
    offset = 0
    for batch in pq.ParquetFile(Path(data) / path).iter_batches(
        batch_size=512, columns=cols, use_threads=False
    ):
        n = batch.num_rows
        local = [i - offset for i in range(offset, offset + n) if i in by_index]
        if local:
            texts = batch.column(0).take(local).to_pylist()
            authors = (
                batch.column(1).take(local).to_pylist()
                if source == "uzp-kio"
                else [None] * len(local)
            )
            for i, body, author in zip(local, texts, authors, strict=True):
                out.append(
                    (by_index[i + offset], *_fingerprint(source, body or ""), author)
                )
        offset += n
    return path, out


def fingerprints(data, meta, rids, db, workers):
    """Resumable per record: rows that already have a fingerprint are skipped."""
    db.executescript("""CREATE TABLE IF NOT EXISTS fp(rid INTEGER PRIMARY KEY, hash TEXT,
        minhash TEXT, tokens INTEGER, author TEXT);
        CREATE TABLE IF NOT EXISTS done(path TEXT PRIMARY KEY);""")
    have = {r[0] for r in db.execute("SELECT rid FROM fp")}
    groups = collections.defaultdict(list)
    for rid in rids:
        if rid in have:
            continue
        src, _, _, _, _, _, path, idx, _, _ = meta[rid]
        if src == "saos":
            groups[(src, f"saos/{rid % 64:03d}")].append((rid, path))
        else:
            groups[(src, path)].append((rid, idx))
    jobs = [
        (str(data), src, path, sorted(items, key=lambda x: str(x[1])))
        for (src, path), items in sorted(groups.items())
    ]
    print(f"fingerprint jobs {len(jobs)} of {len(groups)}", flush=True)
    with ProcessPoolExecutor(
        workers, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        for path, rows in pool.map(fingerprint_job, jobs):
            with db:
                db.executemany("INSERT OR REPLACE INTO fp VALUES(?,?,?,?,?)", rows)
                db.execute("INSERT OR IGNORE INTO done VALUES(?)", (path,))
            print(path, len(rows), flush=True)


def record(rid, m, fp):
    src, sid, orig, sig, date, court, *_ = m
    h, mh, _, author = fp.get(rid, (None, None, 0, None))
    if src == "uzp-kio":
        key = court_key(author, sig) if author else court_key(None, sig)
    else:
        key = court_key(court, sig)
    return {
        "rid": rid,
        "source": src,
        "source_id": sid,
        "original_id": orig,
        "date": date,
        "court": key,
        "hash": h,
        "minhash": mh,
    }


def compare(a, b):
    sim = (
        minhash_similarity(a["minhash"], b["minhash"])
        if a["minhash"] and b["minhash"]
        else None
    )
    label, reason = classify(dict(a, similarity=sim), b)
    return label, reason, sim


class Union:
    def __init__(self):
        self.parent = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[max(a, b)] = min(a, b)


def analyse(meta, blocks, original, fp):
    """Yield (a, b, label, reason, similarity, signature_key) for candidate pairs."""
    seen = set()
    for a, b in original:
        if a in meta and b in meta:
            seen.add((min(a, b), max(a, b)))
        yield min(a, b), max(a, b), "same", "original_id", None, None
    for key, rids in blocks.items():
        rids = sorted(set(rids))
        if len(rids) > MAX_BLOCK:
            # only pairs within the same date; report the block as oversized
            by_date = collections.defaultdict(list)
            for r in rids:
                by_date[meta[r][4]].append(r)
            groups = list(by_date.values())
        else:
            groups = [rids]
        for group in groups:
            recs = [record(r, meta[r], fp) for r in group]
            for i in range(len(recs)):
                for j in range(i + 1, len(recs)):
                    pair = (recs[i]["rid"], recs[j]["rid"])
                    if pair in seen:
                        continue
                    seen.add(pair)
                    label, reason, sim = compare(recs[i], recs[j])
                    yield *pair, label, reason, sim, key


def run(data, cat, out, workers=8, limit=None):
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    meta, blocks, unsigned, original = load(cat, data)
    if limit:
        blocks = dict(sorted(blocks.items())[:limit])
    rids = sorted({r for v in blocks.values() for r in v})
    print(f"blocks {len(blocks)} rows {len(rids)} {time.time() - t0:.0f}s", flush=True)
    fpdb = sqlite3.connect(out / "fingerprints.sqlite")
    fingerprints(data, meta, rids, fpdb, workers)
    fp = {
        r: (h, json.loads(m) if m else None, n, a)
        for r, h, m, n, a in fpdb.execute("SELECT * FROM fp")
    }
    fpdb.close()
    tmp = out / "mapping.sqlite.tmp"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("""
    CREATE TABLE pairs(a INTEGER, b INTEGER, label TEXT, reason TEXT, similarity REAL,
        signature_key TEXT, source_a TEXT, source_b TEXT, court_a TEXT, court_b TEXT,
        date_a TEXT, date_b TEXT);
    CREATE TABLE uncertain(a INTEGER, b INTEGER, reason TEXT, similarity REAL,
        signature_key TEXT, source_a TEXT, source_b TEXT);
    CREATE TABLE members(rid INTEGER PRIMARY KEY, canonical INTEGER, source TEXT,
        source_id TEXT, cluster_size INTEGER);
    CREATE TABLE clusters(canonical INTEGER PRIMARY KEY, size INTEGER, sources TEXT,
        consistent INTEGER);
    """)
    union = Union()
    labels = collections.Counter()
    by_pair = collections.Counter()
    reasons = collections.Counter()

    def rows():
        for a, b, label, reason, sim, key in analyse(meta, blocks, original, fp):
            ma, mb = meta.get(a), meta.get(b)
            sa = ma[0] if ma else "saos"
            sb = mb[0] if mb else "pl-court-enriched"
            ra = record(a, ma, fp) if ma else {"court": None, "date": None}
            rb = record(b, mb, fp) if mb else {"court": None, "date": None}
            sp = " / ".join(sorted((sa, sb)))
            labels[label] += 1
            by_pair[(sp, label)] += 1
            reasons[(label, reason)] += 1
            if label == "same":
                union.join(a, b)
            yield (
                a,
                b,
                label,
                reason,
                sim,
                key,
                sa,
                sb,
                ra["court"],
                rb["court"],
                ra["date"],
                rb["date"],
            )

    with db:
        db.executemany("INSERT INTO pairs VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows())
        db.execute("""INSERT INTO uncertain SELECT a,b,reason,similarity,signature_key,
            source_a,source_b FROM pairs WHERE label='uncertain'""")
    comps = collections.defaultdict(list)
    for x in list(union.parent):
        comps[union.find(x)].append(x)
    sources_of = {}
    with closing(ro(cat)) as conn:
        for root, members in comps.items():
            for m in members:
                if m not in meta:
                    sources_of[m] = conn.execute(
                        "SELECT source,source_id FROM documents WHERE rowid=?", (m,)
                    ).fetchone()
    with db:
        for root, members in comps.items():
            srcs = sorted(
                {(meta[m][0] if m in meta else sources_of[m][0]) for m in members}
            )
            db.executemany(
                "INSERT INTO members VALUES(?,?,?,?,?)",
                (
                    (
                        m,
                        root,
                        meta[m][0] if m in meta else sources_of[m][0],
                        meta[m][1] if m in meta else sources_of[m][1],
                        len(members),
                    )
                    for m in members
                ),
            )
            db.execute(
                "INSERT INTO clusters VALUES(?,?,?,1)",
                (root, len(members), " + ".join(srcs)),
            )
        db.execute("CREATE INDEX pairs_a ON pairs(a)")
        db.execute("CREATE INDEX pairs_b ON pairs(b)")
        db.execute("CREATE INDEX members_canonical ON members(canonical)")
        # a cluster is inconsistent if any pair inside it is not labelled same
        db.execute("""UPDATE clusters SET consistent=0 WHERE canonical IN (
            SELECT ma.canonical FROM pairs p JOIN members ma ON ma.rid=p.a
            JOIN members mb ON mb.rid=p.b WHERE ma.canonical=mb.canonical AND p.label!='same')""")
    summary = {
        "catalog": str(cat),
        "seconds": round(time.time() - t0),
        "records_with_signature": len(meta),
        "records_without_signature_and_header_recovery": dict(unsigned),
        "signature_blocks_with_2plus": len(blocks),
        "oversized_blocks_date_only": sum(len(v) > MAX_BLOCK for v in blocks.values()),
        "records_in_blocks": len(rids),
        "fingerprinted": len(fp),
        "pairs": dict(labels),
        "pairs_by_source_pair": {
            f"{k[0]} | {k[1]}": v for k, v in sorted(by_pair.items())
        },
        "reasons": {f"{k[0]}: {k[1]}": v for k, v in sorted(reasons.items())},
        "clusters": db.execute(
            "SELECT count(*), sum(size), max(size) FROM clusters"
        ).fetchone(),
        "clusters_by_sources": dict(
            db.execute(
                "SELECT sources,count(*) FROM clusters GROUP BY sources ORDER BY 2 DESC"
            )
        ),
        "inconsistent_clusters": db.execute(
            "SELECT count(*) FROM clusters WHERE consistent=0"
        ).fetchone()[0],
        "duplicate_records_collapsible": db.execute(
            "SELECT coalesce(sum(size-1),0) FROM clusters WHERE consistent=1"
        ).fetchone()[0],
        "notes": [
            "Read-only over the catalogue and source files. Nothing was merged or deleted.",
            "members maps every clustered record to its canonical (lowest catalogue id).",
            "Uncertain pairs are listed in table uncertain and uncertain.jsonl, never collapsed.",
            "Clusters joined transitively across an uncertain pair have consistent=0 and are not collapsed.",
            "Similarity is a 64-value MinHash estimate of Jaccard over 4-word shingles.",
        ],
    }
    db.close()
    tmp.replace(out / "mapping.sqlite")
    with (
        closing(ro(out / "mapping.sqlite")) as conn,
        (out / "uncertain.jsonl").open("w", encoding="utf-8") as f,
    ):
        conn.row_factory = sqlite3.Row
        for row in conn.execute("SELECT * FROM uncertain ORDER BY a,b"):
            f.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def collapse(results, mapping):
    """Group search results by duplicate cluster. Every member stays reachable under
    'duplicates'; nothing is dropped from the mapping or the catalogue. Clusters that contain
    an uncertain or distinct pair (consistent=0) are not collapsed."""
    if not results:
        return results
    with closing(ro(mapping)) as conn:
        canon = dict(
            conn.execute(
                "SELECT m.rid,m.canonical FROM members m JOIN clusters c USING(canonical) "
                "WHERE c.consistent=1 AND m.rid IN ({})".format(
                    ",".join("?" * len(results))
                ),
                [r["id"] for r in results],
            )
        )
    out, index = [], {}
    for r in results:
        c = canon.get(r["id"], r["id"])
        if c in index:
            out[index[c]].setdefault("duplicates", []).append(r["id"])
        else:
            index[c] = len(out)
            out.append(dict(r))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument(
        "--catalog", type=Path, default=Path("data/audit/judgments/judgments.sqlite")
    )
    p.add_argument("--out", type=Path, default=Path("data/candidates/c04/dedup"))
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--limit", type=int, help="first N signature blocks only (test)")
    args = p.parse_args()
    summary = run(args.data, args.catalog, args.out, args.workers, args.limit)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
