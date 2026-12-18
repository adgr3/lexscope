"""Build a separate, read-only search snapshot of PDF pages, retaining audit flags."""

import argparse
import hashlib
import json
import sqlite3
import tempfile
import unicodedata
from pathlib import Path


def lines(path):
    with path.open(encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def fold(text):
    return "".join(
        c
        for c in unicodedata.normalize("NFD", text.casefold().replace("ł", "l"))
        if not unicodedata.combining(c)
    )


def build(root, output):
    output.parent.mkdir(exist_ok=True, parents=True)
    records = {r["eli"]: r for r in lines(root / "audit/acts/acts.jsonl")}
    tokens = {r["eli"]: r for r in lines(root / "tokens.jsonl")}
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / "snapshot.sqlite"
        conn = sqlite3.connect(target)
        conn.executescript("""
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        PRAGMA cache_size=-262144;
        CREATE TABLE acts(eli TEXT PRIMARY KEY,kind TEXT,title TEXT,entry TEXT,source TEXT,pdf_sha256 TEXT,text_sha256 TEXT,pages INTEGER,tokens INTEGER,amendments INTEGER,flags TEXT,metadata TEXT);
        CREATE TABLE versions(rowid INTEGER PRIMARY KEY,id TEXT UNIQUE,unit_key TEXT,eli TEXT,label TEXT,title TEXT,body TEXT,revision TEXT,content_hash TEXT,valid_from TEXT,valid_until TEXT,tokens INTEGER);
        CREATE VIRTUAL TABLE idx USING fts5(title,label,body,content='');
        """)
        seen = set()
        for r in lines(root / "texts/manifest.jsonl"):
            eli = r["eli"]
            a = records[eli]
            seen.add(eli)
            flags = r["flags"] + [
                f for f in a["flags"] if f in ("future_entry", "unknown_entry")
            ]
            if r["kind"] == "O" and a["amending_acts"]:
                flags.append("original_with_amendments")
            t = tokens.get(eli, {})
            conn.execute(
                "INSERT INTO acts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    eli,
                    a["kind"],
                    a["title"],
                    a["entry"],
                    r["src"],
                    r["pdf_sha256"],
                    r["sha256"],
                    r["pages"],
                    t.get("tokens"),
                    a["amending_acts"],
                    json.dumps(flags),
                    json.dumps(a, ensure_ascii=False),
                ),
            )
            if not r["file"]:
                continue
            raw = (root / "texts" / r["file"]).read_bytes()
            if (
                hashlib.sha256(raw).hexdigest() != r["sha256"]
                or t["sha256"] != r["sha256"]
            ):
                raise ValueError(f"Snapshot mismatch {eli}")
            title = fold(a["title"])
            for i, (page, n) in enumerate(
                zip(
                    raw.decode(errors="replace").split("\f"),
                    t["page_tokens"],
                    strict=True,
                ),
                1,
            ):
                body = page.strip()
                if not body:
                    continue
                key = f"{eli}/p{i}"
                uid = hashlib.sha256(
                    f"{key}:{r['pdf_sha256']}:{r['sha256']}".encode()
                ).hexdigest()
                label = f"PDF {r['kind']} · s. {i}" + (
                    " · " + ", ".join(flags) if flags else ""
                )
                digest = hashlib.sha256(body.encode()).hexdigest()
                rid = conn.execute(
                    "INSERT INTO versions(id,unit_key,eli,label,title,body,revision,content_hash,tokens) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        uid,
                        key,
                        eli,
                        label,
                        a["title"],
                        body,
                        r["pdf_sha256"],
                        digest,
                        n,
                    ),
                ).lastrowid
                conn.execute(
                    "INSERT INTO idx(rowid,title,label,body) VALUES(?,?,?,?)",
                    (rid, title, eli, fold(body)),
                )
        if seen != records.keys() or not seen:
            raise ValueError("Missing or incomplete manifest")
        conn.execute("CREATE INDEX act_pages ON versions(eli)")
        conn.execute("INSERT INTO idx(idx) VALUES('integrity-check')")
        conn.commit()
        print(conn.execute("SELECT count(*),sum(tokens) FROM versions").fetchone())
        if conn.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("Database integrity failure")
        conn.close()
        target.replace(output)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    build(args.root, args.output)
