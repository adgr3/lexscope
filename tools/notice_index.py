"""Non-destructive FTS index of complete official notices, including annexes."""

import argparse
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from tools.build_snapshot import fold
from tools.chronology import count_dates, fetched_at, read_log
from tools.sync import save
from tools.units import ro


def pdf_path(root, notice):
    return root / "notices/pdf" / (notice.replace("/", "-") + ".pdf")


def extract_notice(item):
    root, eli, notice = item
    if not re.fullmatch(r"DU/\d{4}/\d+", notice):
        raise ValueError(notice)
    pdf = pdf_path(root, notice)
    if not pdf.exists():
        return eli, notice, None, [], "missing"
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    text = root / "notices/text" / (digest + ".txt")
    if not text.exists():
        result = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(pdf), "-"],
            timeout=120,
            capture_output=True,
            check=False,
        )
        if result.returncode or not result.stdout.strip():
            return eli, notice, digest, [], "empty"
        save(text, result.stdout)
    pages = text.read_text(encoding="utf-8").split("\f")
    if not pages[-1]:
        pages.pop()
    return (
        eli,
        notice,
        digest,
        pages,
        "sparse" if any(len(p.strip()) < 80 for p in pages) else "text",
    )


def build(root, partial=False):
    # Empty links are valid when no act needs a notice (e.g. a small history
    # release, N02); a missing selection is caught by the comparison below.
    links = json.loads((root / "notices/links.json").read_bytes())
    with closing(ro(root / "relations.sqlite")) as db:
        data = {
            r[0]: r[1:]
            for r in db.execute(
                """SELECT eli,latest_notice,notice_published,notice_signed,notice_in_force,notice_selection,warning,title FROM coverage JOIN nodes USING(eli) WHERE original_with_amendments AND latest_notice IS NOT NULL"""
            )
        }
    # Both sides use tools.chronology.select_notice, so a mismatch means stale files.
    if {k: v[0] for k, v in data.items()} != links:
        raise ValueError("Notice selection inconsistent with ELI graph")
    log = read_log(root / "notices/fetched.json")
    stats = Counter()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        target = Path(tmp) / "notices.sqlite"
        with closing(sqlite3.connect(target)) as idx:
            idx.executescript("""
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=OFF;
            CREATE TABLE notices(eli TEXT PRIMARY KEY,notice TEXT,published TEXT,signed TEXT,in_force TEXT,fetched TEXT,fetched_basis TEXT,selection TEXT,warning TEXT,title TEXT,digest TEXT,pages INTEGER,status TEXT);
            CREATE TABLE pages(eli TEXT,page INTEGER,body TEXT,PRIMARY KEY(eli,page));
            CREATE VIRTUAL TABLE words USING fts5(body,content='');
            """)
            with ThreadPoolExecutor(5) as pool:
                for e, n, sha, pages, status in pool.map(
                    extract_notice, ((root, e, n) for e, n in links.items())
                ):
                    _, published, signed, in_force, selection, warning, title = data[e]
                    fetched = fetched_at(n, pdf_path(root, n), log)
                    idx.execute(
                        "INSERT INTO notices VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (e, n, published, signed, in_force, *fetched, selection)
                        + (warning, title, sha, len(pages), status),
                    )
                    stats[status] += 1
                    for i, text in enumerate(pages, 1):
                        rid = idx.execute(
                            "INSERT INTO pages VALUES(?,?,?)", (e, i, text)
                        ).lastrowid
                        if text.strip():
                            stats["indexed_pages"] += 1
                            idx.execute(
                                "INSERT INTO words(rowid,body) VALUES(?,?)",
                                (rid, text.replace("ł", "l").replace("Ł", "L")),
                            )
            if stats["missing"] and not partial:
                raise ValueError("Incomplete download")
            idx.execute("INSERT INTO words(words) VALUES ('integrity-check')")
            idx.commit()
            if idx.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Bad SQLite index")
        target.replace(root / "notices.sqlite")
    save(root / "notices/summary.json", json.dumps(stats, indent=2).encode())
    return stats


def summary(root):
    """Notice coverage counted from notices.sqlite; gaps are reported, never dropped."""
    links = root / "notices/links.json"
    linked = len(json.loads(links.read_bytes())) if links.exists() else None
    if not (root / "notices.sqlite").exists():
        return {
            "available": False,
            "documents": 0,
            "readable": 0,
            "scope": {"linked_acts": linked},
            "note": "Brak lokalnego indeksu obwieszczeń.",
        }
    with closing(ro(root / "notices.sqlite")) as db:
        status = dict(
            db.execute("SELECT status,count(*) FROM notices GROUP BY status").fetchall()
        )
        documents, distinct, pages, first, last = db.execute(
            "SELECT count(*),count(DISTINCT notice),coalesce(sum(pages),0),min(published),max(published) FROM notices"
        ).fetchone()
        # One row per distinct notice; several acts may share one notice.
        dates = count_dates(
            dict(r)
            for r in db.execute(
                "SELECT DISTINCT notice,published,signed,in_force,fetched,fetched_basis FROM notices"
            )
        )
        selection = Counter(
            flag
            for (value,) in db.execute(
                "SELECT selection FROM notices WHERE selection IS NOT NULL"
            )
            for flag in value.split(",")
        )
        indexed = db.execute(
            "SELECT count(*) FROM pages WHERE trim(body)<>''"
        ).fetchone()[0]
    gaps = {k: status.get(k, 0) for k in ("missing", "empty", "sparse")}
    gaps["not_indexed"] = max(0, (linked or 0) - documents)
    return {
        "available": True,
        "documents": documents,
        "readable": status.get("text", 0) + status.get("sparse", 0),
        "status": status,
        "scope": {
            "description": "Najnowsze obwieszczenie o tekście jednolitym dla aktów z pierwotną publikacją i późniejszymi zmianami",
            "linked_acts": linked,
            "notices": distinct,
            "published": [first, last],
        },
        "dates": dates,
        "dates_note": "Liczone dla odrębnych obwieszczeń. published: ogłoszenie w Dz.U. (ELI promulgation), signed: data wydania (ELI announcementDate), in_force: wejście w życie (ELI entryIntoForce, tylko z lokalnego rekordu szczegółowego), fetched: pobranie PDF (recorded: zapis tools.notices, file_mtime: czas modyfikacji pliku).",
        "selection": dict(selection),
        "pages": pages,
        "indexed_pages": indexed,
        "gaps": gaps,
        "complete": not (gaps["missing"] or gaps["empty"] or gaps["not_indexed"]),
        "note": "Odrębny zbiór. Obwieszczenie nie zastępuje tekstu aktu i może nie obejmować późniejszych zmian.",
    }


def read_notice(root, eli, start=0):
    with closing(ro(root / "notices.sqlite")) as db:
        row = db.execute("SELECT * FROM notices WHERE eli=?", (eli,)).fetchone()
        if not row:
            raise ValueError("Unknown notice")
        result = dict(row, page=None, body=None, available=bool(row["pages"]))
        result["warnings"] = [
            w
            for w in (
                row["warning"],
                *(row["selection"] or "").split(","),
                row["status"] if row["status"] != "text" else None,
            )
            if w
        ]
        result["source"] = (
            f"https://eli.gov.pl/eli/{row['notice']}/ogl"
            if re.fullmatch(r"DU/\d{4}/\d+", row["notice"] or "")
            else None
        )
        if result["available"]:
            page = db.execute(
                "SELECT page,body FROM pages WHERE eli=? AND page=?", (eli, start + 1)
            ).fetchone()
            if not page:
                raise ValueError("No indexed notice page")
            result.update(page=page["page"], body=page["body"])
        elif start:
            raise ValueError("No indexed notice page")
        return result


def search_notices(root, query, limit=30, offset=0):
    """Notice pages with all words, best first; ties in page order. total counts all."""
    terms = re.findall(r"[^\W_]+", fold(query))
    if not terms or len(query) > 500:
        raise ValueError("Invalid query")
    if not 1 <= limit <= 50 or offset < 0:
        raise ValueError("Invalid page: limit 1–50, offset >= 0")
    expr = " AND ".join('"' + term + '"' for term in terms)
    with closing(ro(root / "notices.sqlite")) as db:
        total = db.execute(
            "SELECT count(*) FROM words WHERE words MATCH ?", (expr,)
        ).fetchone()[0]
        return {
            "total": total,
            "offset": offset,
            "results": [
                dict(r)
                for r in db.execute(
                    """SELECT p.eli,n.notice,n.title,p.page,n.published,n.warning,substr(p.body,1,320) preview FROM words JOIN pages p ON p.rowid=words.rowid JOIN notices n ON n.eli=p.eli WHERE words MATCH ? ORDER BY bm25(words),p.eli,p.page LIMIT ? OFFSET ?""",
                    (expr, limit, offset),
                )
            ],
        }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("--partial", action="store_true")
    args = p.parse_args()
    print(build(args.root, args.partial))
