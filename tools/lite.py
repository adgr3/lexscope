"""Lightweight acts release, format lexscope-lite-1 (PACKAGES.md, "Format lite-1").

A lite release keeps one copy of every text and the identifiers needed to read and cite:

- units.sqlite: the release's file, unchanged (text, ELI, order, pages, quality flags,
  source PDF name). Byte-identical, so every SHA-256 binding to it stays valid.
- acts.sqlite: only the acts table (ELI, kind, title, entry date, status, scope, source
  revision hashes, flags) plus meta. The legacy full-text copy (versions, idx) is dropped.
- identity.sqlite: stable unit_id and revision_id of this release only. Rows of earlier
  internal releases that were never distributed are left out; unit_ids are unchanged.
- versions.sqlite, relations.sqlite, sync.json: copied when present (small).
- lite.json: format, source release, file digests and counts.

lookup.sqlite (FTS5) is never shipped: setup rebuilds it locally (tools.packages.compose).
Heavier structures (references, notices, vectors) stay optional packages. The source
release is only read (mode=ro); everything is written to a new directory.

    python -m tools.lite build SOURCE --out NEW
    python -m tools.lite check SOURCE NEW
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

FORMAT = "lexscope-lite-1"
COPIED = ("units.sqlite", "versions.sqlite", "relations.sqlite", "sync.json")
IDENTITY_TABLES = (
    "meta",
    "releases",
    "acts",
    "revisions",
    "release_revisions",
    "units",
    "unit_revisions",
)


class LiteError(Exception):
    pass


def ro(path):
    return sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _copy(src, dst):
    """Hard link when possible (the source is never written), else copy."""
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def _schema(db, names):
    return [
        sql
        for (sql,) in db.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND type IN ('table','index')"
            " AND tbl_name IN ({}) ORDER BY type='index', rowid".format(
                ",".join("?" * len(names))
            ),
            names,
        )
    ]


def slim_acts(src, dst, meta):
    """acts.sqlite with the acts table only, rows in source order, plus a meta table."""
    with closing(sqlite3.connect(f"file:{Path(dst).resolve()}", uri=True)) as out:
        out.execute("ATTACH DATABASE ? AS s", (f"file:{Path(src).resolve()}?mode=ro",))
        (sql,) = out.execute(
            "SELECT sql FROM s.sqlite_master WHERE type='table' AND name='acts'"
        ).fetchone()
        out.execute(sql)
        out.execute("INSERT INTO main.acts SELECT * FROM s.acts ORDER BY rowid")
        out.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
        out.executemany("INSERT INTO meta VALUES (?,?)", sorted(meta.items()))
        out.commit()
        out.execute("DETACH DATABASE s")
        out.execute("VACUUM")


def prune_identity(src, dst, release):
    """identity.sqlite restricted to one release; unit_id, revision_id and units_sha256
    are copied, never recomputed."""
    with closing(ro(src)) as db:
        meta = dict(db.execute("SELECT key, value FROM meta"))
        if meta.get("release") != release:
            raise LiteError(
                f"identity.sqlite belongs to {meta.get('release')}, not {release}"
            )
        tables = {
            n
            for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if set(IDENTITY_TABLES) - tables:
            raise LiteError(
                f"identity.sqlite lacks {sorted(set(IDENTITY_TABLES) - tables)}"
            )
        schema = _schema(db, IDENTITY_TABLES)
    with closing(sqlite3.connect(f"file:{Path(dst).resolve()}", uri=True)) as out:
        for sql in schema:
            out.execute(sql)
        out.execute("ATTACH DATABASE ? AS s", (f"file:{Path(src).resolve()}?mode=ro",))
        out.executescript(
            """
            INSERT INTO main.meta SELECT * FROM s.meta;
            INSERT INTO main.releases SELECT * FROM s.releases ORDER BY ordinal;
            INSERT INTO main.release_revisions
              SELECT * FROM s.release_revisions WHERE release=(SELECT value FROM s.meta WHERE key='release');
            INSERT INTO main.revisions
              SELECT * FROM s.revisions WHERE revision_id IN (SELECT revision_id FROM main.release_revisions);
            INSERT INTO main.unit_revisions
              SELECT * FROM s.unit_revisions WHERE revision_id IN (SELECT revision_id FROM main.release_revisions)
              ORDER BY revision_id, seq;
            INSERT INTO main.units
              SELECT * FROM s.units WHERE unit_id IN (SELECT unit_id FROM main.unit_revisions);
            INSERT INTO main.acts
              SELECT * FROM s.acts WHERE eli IN (SELECT eli FROM main.release_revisions);
            """
        )
        out.commit()
        out.execute("DETACH DATABASE s")
        out.execute("VACUUM")


def counts(root):
    root = Path(root)
    with (
        closing(ro(root / "units.sqlite")) as u,
        closing(ro(root / "acts.sqlite")) as a,
    ):
        kinds = dict(a.execute("SELECT kind, count(*) FROM acts GROUP BY kind"))
        scope = dict(
            a.execute(
                "SELECT coalesce(json_extract(metadata,'$.scope'),'current'), count(*)"
                " FROM acts GROUP BY 1"
            )
        )
        return {
            "acts": sum(kinds.values()),
            "acts_by_kind": kinds,
            "acts_by_scope": scope,
            "units": u.execute("SELECT count(*) FROM units").fetchone()[0],
            "duplicate_label_units": u.execute(
                "SELECT count(*) FROM units WHERE flags LIKE '%\"duplicate_label\"%'"
            ).fetchone()[0],
        }


def build(source, out):
    source, out = Path(source).resolve(), Path(out)
    if out.exists():
        raise LiteError(f"{out} exists; a lite release is written to a new directory")
    for name in ("units.sqlite", "acts.sqlite", "identity.sqlite"):
        if not (source / name).is_file():
            raise LiteError(f"{source} has no {name}")
    with closing(ro(source / "identity.sqlite")) as db:
        ident = dict(db.execute("SELECT key, value FROM meta"))
    if ident.get("units_sha256") != sha_file(source / "units.sqlite"):
        raise LiteError(
            "identity.sqlite does not belong to units.sqlite of this release"
        )
    release = ident["release"]
    sync = {}
    if (source / "sync.json").is_file():
        sync = json.loads((source / "sync.json").read_text(encoding="utf-8"))
    tmp = out.with_name(out.name + ".partial")
    if tmp.exists():
        shutil.rmtree(tmp)  # an interrupted earlier build; nothing in it is reused
    tmp.mkdir(parents=True)
    for name in COPIED:
        if (source / name).is_file():
            _copy(source / name, tmp / name)
    meta = {"format": FORMAT, "release": release, "as_of": sync.get("as_of") or ""}
    slim_acts(source / "acts.sqlite", tmp / "acts.sqlite", meta)
    prune_identity(source / "identity.sqlite", tmp / "identity.sqlite", release)
    files = {
        p.name: {"size": p.stat().st_size, "sha256": sha_file(p)}
        for p in sorted(tmp.iterdir())
    }
    manifest = {
        "format": FORMAT,
        "release": release,
        "as_of": meta["as_of"],
        "source_files": {
            n: sha_file(source / n)
            for n in ("units.sqlite", "acts.sqlite", "identity.sqlite")
        },
        "files": files,
        "counts": counts(tmp),
        "local": ["lookup.sqlite (FTS5, rebuilt by setup)"],
    }
    (tmp / "lite.json").write_text(
        json.dumps(manifest, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, out)
    return manifest


def _rows_digest(db, sql):
    h = hashlib.sha256()
    n = 0
    for row in db.execute(sql):
        h.update(json.dumps(row, ensure_ascii=False).encode())
        h.update(b"\n")
        n += 1
    return n, h.hexdigest()


def check(source, lite):
    """Every act and unit of the source, with the same content, in the lite release; the
    stable identifiers of every current unit unchanged. Returns a report (ok bool)."""
    source, lite = Path(source), Path(lite)
    problems, report = [], {}
    queries = {
        ("units.sqlite", "units"): "SELECT * FROM units ORDER BY rowid",
        ("acts.sqlite", "acts"): "SELECT * FROM acts ORDER BY eli",
    }
    for (name, table), sql in queries.items():
        with closing(ro(source / name)) as a, closing(ro(lite / name)) as b:
            got = _rows_digest(a, sql), _rows_digest(b, sql)
        report[table] = {
            "source": got[0][0],
            "lite": got[1][0],
            "same": got[0] == got[1],
        }
        if got[0] != got[1]:
            problems.append(f"{table} differ")
    current = (
        "SELECT ur.fragment_id, ur.unit_id, ur.revision_id, ur.label, ur.seq, ur.content_sha256,"
        " u.slug, u.ordinal FROM unit_revisions ur JOIN units u USING(unit_id)"
        " WHERE ur.revision_id IN (SELECT revision_id FROM release_revisions"
        " WHERE release=(SELECT value FROM meta WHERE key='release'))"
        " ORDER BY ur.fragment_id"
    )
    with (
        closing(ro(source / "identity.sqlite")) as a,
        closing(ro(lite / "identity.sqlite")) as b,
    ):
        got = _rows_digest(a, current), _rows_digest(b, current)
        same_meta = dict(a.execute("SELECT * FROM meta")) == dict(
            b.execute("SELECT * FROM meta")
        )
    report["identity"] = {
        "source": got[0][0],
        "lite": got[1][0],
        "same": got[0] == got[1],
        "meta_same": same_meta,
    }
    if got[0] != got[1] or not same_meta:
        problems.append("identity of current units differs")
    with closing(ro(lite / "units.sqlite")) as u:
        n_units = u.execute("SELECT count(*) FROM units").fetchone()[0]
    if report["identity"]["lite"] != n_units:
        problems.append("not every unit has a stable identity")
    labels = {}
    for root in (source, lite):
        with closing(ro(root / "units.sqlite")) as u:
            labels[root] = u.execute(
                "SELECT count(*) FROM (SELECT eli, label FROM units GROUP BY eli, label HAVING count(*) > 1)"
            ).fetchone()[0]
    report["repeated_labels"] = {"source": labels[source], "lite": labels[lite]}
    if labels[source] != labels[lite]:
        problems.append("repeated labels differ")
    report["ok"] = not problems
    report["problems"] = problems
    return report


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="python -m tools.lite", description=__doc__.split("\n")[0]
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write a lite release to a new directory")
    b.add_argument("source", type=Path)
    b.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("check", help="compare a lite release with its source")
    c.add_argument("source", type=Path)
    c.add_argument("lite", type=Path)
    a = p.parse_args(argv)
    try:
        result = build(a.source, a.out) if a.cmd == "build" else check(a.source, a.lite)
    except (LiteError, OSError, sqlite3.Error) as e:
        print(json.dumps({"ok": False, "error": str(e)}), file=sys.stdout)
        return 1
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
