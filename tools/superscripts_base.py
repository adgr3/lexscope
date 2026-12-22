"""Developer tool: mark raised digits in an existing lite release (tools/superscripts.py).

The texts of the base release were extracted with pdftotext, which flattens "art. 21¹" to
"art. 211". This rewrites them from the geometry of the same PDFs: only digits (and the
bracket of a footnote mark) change, one character for one character, so units keep their
order, rowids, pages and lengths. Labels, quality flags, fragment IDs, revision IDs and, where
a label changed, stable unit_ids follow the corrected text. Scans read by OCR stay as they are.

    python -m tools.superscripts_base LITE --pdf PDF_DIR --out NEW_DIR --release NAME

The source is only read. Rebuild findings, lookup and vectors for the new units.sqlite after it.
"""

import argparse
import hashlib
import json
import shutil
import sqlite3
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

from tools.identity import content_sha, revision_id, slug, unit_id
from tools.lite import counts, ro, sha_file
from tools.units import QUALITY_FLAGS, split_text

VERSION = "raised-1"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def old_release(root):
    with closing(ro(root / "identity.sqlite")) as db:
        return db.execute("SELECT value FROM meta WHERE key='release'").fetchone()[0]


def convert(job):
    """(eli, new rows or None, stats) of one act; rows: (rowid, uid, label, flags, body)."""
    eli, regulation, pdf, pdf_sha, rows = job
    from tools import pdftext, superscripts

    stats = Counter()
    if any("ocr_unverified" in r[2] for r in rows):
        return eli, None, Counter(ocr=1)
    if not pdf.is_file() or sha_file(pdf) != pdf_sha:
        return eli, None, Counter(no_pdf=1)
    old = "".join(r[3] for r in rows)
    pages = old.split("\f")
    for i, (chars, runs) in enumerate(pdftext.raised(pdf)):
        if runs and i < len(pages):
            pages[i], lost = superscripts.mark_foreign(pages[i], chars, runs)
            stats["marks"] += len(runs)
            stats["not_placed"] += lost
    new = "\f".join(pages)
    if new == old:
        return eli, None, stats
    if len(new) != len(old):
        raise ValueError(f"{eli}: length changed")
    before = list(split_text(old, regulation, eli=eli))
    after = list(split_text(new, regulation, eli=eli))
    if [len(x[5]) for x in before] != [len(r[3]) for r in rows]:
        # units of a redacted or specially segmented act: keep its cuts, texts only
        raise ValueError(f"{eli}: stored units differ from the segmenter")
    if [len(x[5]) for x in after] != [len(x[5]) for x in before]:
        raise ValueError(f"{eli}: unit boundaries moved")
    text_sha, out = digest(new), []
    for row, a, b in zip(rows, before, after, strict=True):
        rowid, _, flags, _, seq = row
        have = list(flags)
        for f in a[4]:  # flags of the old split are replaced, all others stay
            have.remove(f)
        label = b[0]
        uid = digest(f"v1:{eli}:{pdf_sha}:{text_sha}:{seq}:{label}")
        out.append((rowid, uid, label, json.dumps(have + b[4]), b[5]))
        stats["labels"] += label != a[0]
    stats["changed"] = 1
    return eli, (text_sha, out), stats


def rebuild(src, pdf_dir, dst, release, workers=24):
    shutil.copytree(src, dst)
    total, relabelled = Counter(), 0
    with (
        closing(sqlite3.connect(dst / "units.sqlite")) as db,
        closing(ro(src / "units.sqlite")) as old,
        closing(ro(src / "acts.sqlite")) as acts,
    ):
        current = old_release(src)
        kinds = dict(acts.execute("SELECT eli,kind FROM acts"))
        for name, file in (("a", "acts"), ("i", "identity"), ("r", "relations")):
            db.execute(f"ATTACH ? AS {name}", (str(dst / f"{file}.sqlite"),))

        def jobs():
            for eli, source, pdf_sha in old.execute(
                "SELECT eli,source,revision FROM units WHERE seq=1 ORDER BY rowid"
            ).fetchall():
                rows = [
                    (rid, uid, json.loads(flags), body, seq)
                    for rid, uid, flags, body, seq in old.execute(
                        "SELECT rowid,id,flags,body,seq FROM units WHERE eli=? ORDER BY seq",
                        (eli,),
                    )
                ]
                yield (
                    eli,
                    kinds[eli] == "regulation",
                    pdf_dir / source,
                    pdf_sha,
                    rows,
                )

        with ProcessPoolExecutor(workers) as pool:
            for eli, new, stats in pool.map(convert, jobs(), chunksize=8):
                total.update(stats)
                if not new:
                    continue
                text_sha, rows = new
                pdf_sha, segmenter, revision = db.execute(
                    "SELECT pdf_sha256,segmenter,revision_id FROM i.revisions WHERE eli=?",
                    (eli,),
                ).fetchone()
                rev = revision_id(eli, pdf_sha, text_sha, segmenter)
                known = dict(
                    db.execute(
                        "SELECT seq,unit_id FROM i.unit_revisions WHERE revision_id=?",
                        (revision,),
                    )
                )
                labels = dict(
                    db.execute("SELECT seq,label FROM units WHERE eli=?", (eli,))
                )
                # addresses are given again only in acts whose labels changed
                fresh = any(labels[k] != r[2] for k, r in enumerate(rows, 1))
                relabelled += fresh
                db.execute(
                    "DELETE FROM i.unit_revisions WHERE revision_id=?", (revision,)
                )
                if fresh:
                    db.execute("DELETE FROM i.units WHERE eli=?", (eli,))
                else:
                    db.execute(
                        "UPDATE i.units SET first_revision=? WHERE eli=?", (rev, eli)
                    )
                ordinals = defaultdict(int)
                for seq, (rowid, uid, label, flags, body) in enumerate(rows, 1):
                    db.execute(
                        "UPDATE units SET id=?,label=?,flags=?,body=? WHERE rowid=?",
                        (uid, label, flags, body, rowid),
                    )
                    key = known[seq]
                    if fresh:
                        name = slug(label)
                        ordinals[name] += 1
                        key = unit_id(eli, name, ordinals[name])
                        db.execute(
                            "INSERT INTO i.units(unit_id,eli,slug,ordinal,first_release,"
                            "first_revision) VALUES(?,?,?,?,?,?)",
                            (key, eli, name, ordinals[name], release, rev),
                        )
                    db.execute(
                        "INSERT INTO i.unit_revisions(unit_id,revision_id,fragment_id,label,"
                        "seq,content_sha256,match,confidence) VALUES(?,?,?,?,?,?,'new',1.0)",
                        (key, rev, uid, label, seq, content_sha(body)),
                    )
                db.execute(
                    "UPDATE i.revisions SET revision_id=?,text_sha256=? WHERE eli=?",
                    (rev, text_sha, eli),
                )
                db.execute(
                    "UPDATE i.release_revisions SET revision_id=? WHERE eli=?",
                    (rev, eli),
                )
                db.execute(
                    "UPDATE a.acts SET text_sha256=? WHERE eli=?", (text_sha, eli)
                )
                db.execute(
                    "UPDATE r.coverage SET text_sha256=? WHERE eli=?", (text_sha, eli)
                )
        quality = json.loads(
            db.execute("SELECT value FROM meta WHERE key='quality'").fetchone()[0]
        )
        marks = ",".join("?" * len(QUALITY_FLAGS))
        for key, what in (("segments", "count(*)"), ("acts", "count(DISTINCT eli)")):
            quality[f"{key}_by_flag"] = dict(
                db.execute(
                    f"SELECT j.value,{what} FROM units, json_each(units.flags) j "
                    f"WHERE j.value IN ({marks}) GROUP BY j.value ORDER BY j.value",
                    QUALITY_FLAGS,
                )
            )
        db.execute(
            "UPDATE meta SET value=? WHERE key='quality'",
            (json.dumps(quality, ensure_ascii=False, sort_keys=True),),
        )
        db.execute("INSERT INTO meta VALUES('superscripts',?)", (VERSION,))
        db.execute("UPDATE a.meta SET value=? WHERE key='release'", (release,))
        for table, column in (
            ("releases", "release"),
            ("release_revisions", "release"),
            ("acts", "first_release"),
            ("acts", "last_release"),
            ("revisions", "first_release"),
            ("units", "first_release"),
        ):
            db.execute(
                f"UPDATE i.{table} SET {column}=? WHERE {column}=?", (release, current)
            )
        db.execute("UPDATE i.meta SET value=? WHERE key='release'", (release,))
        db.commit()
        for name in ("main", "a", "i", "r"):
            db.execute(f"VACUUM {name}")
            if db.execute(f"PRAGMA {name}.quick_check").fetchone()[0] != "ok":
                raise ValueError(f"{name}: integrity check failed")
    units_sha = sha_file(dst / "units.sqlite")
    with closing(sqlite3.connect(dst / "identity.sqlite")) as db:
        db.execute("UPDATE meta SET value=? WHERE key='units_sha256'", (units_sha,))
        db.execute(
            "UPDATE releases SET units_sha256=? WHERE release=?", (units_sha, release)
        )
        db.commit()
    manifest = json.loads((dst / "lite.json").read_text(encoding="utf-8"))
    manifest.update(release=release, counts=counts(dst), superscripts=VERSION)
    for name, entry in manifest["files"].items():
        entry.update(size=(dst / name).stat().st_size, sha256=sha_file(dst / name))
    (dst / "lite.json").write_text(
        json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return {**total, "acts_with_new_addresses": relabelled, "units_sha256": units_sha}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("lite", type=Path)
    p.add_argument("--pdf", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--release", required=True)
    p.add_argument("--workers", type=int, default=24)
    a = p.parse_args(argv)
    if a.out.exists():
        p.error(f"{a.out} exists")
    print(json.dumps(rebuild(a.lite, a.pdf, a.out, a.release, a.workers), indent=1))


if __name__ == "__main__":
    main()
