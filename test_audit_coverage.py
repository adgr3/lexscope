"""Synthetic tests of the N01 coverage audit (tools/audit_coverage.py)."""

import hashlib
import io
import json
import os
import sqlite3
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.audit_coverage import audit, main

PDF = b"%PDF-1.6\nbody\n%%EOF\n"


def item(eli, kind, status, title=None, **extra):
    return {
        "ELI": eli,
        "type": kind,
        "status": status,
        "title": title or f"{kind} {eli}",
        "changeDate": "2026-01-01T00:00:00",
        "textPDF": True,
        **extra,
    }


def write_list(folder, year, items, count=None):
    folder.mkdir(parents=True, exist_ok=True)
    body = {"count": len(items) if count is None else count, "items": items}
    (folder / f"{year}.json").write_text(json.dumps(body, ensure_ascii=False))


def jsonl(path, rows, extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(text + extra, encoding="utf-8")


def fixture(root):
    live = root / "live/DU"
    write_list(
        live,
        2000,
        [
            item("DU/2000/1", "Ustawa", "obowiązujący", "Konstytucja Testowa"),
            item("DU/2000/2", "Ustawa", "akt posiada tekst jednolity"),
            item("DU/2000/3", "Ustawa", "akt objęty tekstem jednolitym"),
            item("DU/2000/4", "Ustawa", "uchylony", textPDF=False),
            item("DU/2000/5", "Rozporządzenie", "obowiązujący"),
            item("DU/2000/6", "Rozporządzenie", "uchylony"),
            item("DU/2000/7", "Obwieszczenie", "obowiązujący"),
        ],
    )
    write_list(
        live,
        2001,
        [
            item("DU/2001/1", "Ustawa", "obowiązujący"),
            item("DU/2001/2", "Rozporządzenie", "akt posiada tekst jednolity"),
            item("DU/2001/3", "Ustawa", "uchylony"),
            item("DU/2000/2", "Ustawa", "akt posiada tekst jednolity"),  # repeated
        ],
    )
    write_list(live, 2003, [item("DU/2003/9", "Ustawa", "uchylony")])
    (live / "2004.json").write_text("{not json")  # corrupt annual list
    write_list(live, 2005, [item("DU/2005/1", "Ustawa", "uchylony")], count=2)

    lean = root / "lean"
    write_list(
        lean / "cache/eli/list/DU",
        2000,
        [
            item("DU/2000/1", "Ustawa", "obowiązujący"),
            item("DU/2000/2", "Ustawa", "obowiązujący"),  # status changed since
            item("DU/2000/3", "Ustawa", "akt objęty tekstem jednolitym"),
        ],
    )
    jsonl(
        lean / "acts.jsonl",
        [
            {"eli": "DU/2000/3", "kind": "ustawa", "n_art": 2},
            {"eli": "DU/2000/3", "kind": "ustawa", "n_art": 2},
        ],
    )
    jsonl(
        lean / "units.jsonl",
        [
            {"eli": "DU/2000/3", "addr": "art:1", "text": "Tekst"},
            {"eli": "DU/2000/3", "addr": "art:1", "text": "Tekst"},
            {"eli": "DU/2000/3", "addr": "art:2", "text": " "},
            {"eli": "DU/2003/9", "addr": "art:1", "text": ""},
        ],
        extra="{broken\n",
    )
    jsonl(
        lean / "units_pdf.jsonl",
        [{"eli": "DU/2001/3", "addr": "art:1", "text": "x", "src": "DU-2001-3-U.pdf"}],
    )
    pdf = lean / "cache/pdf"
    orig = lean / "cache/pdf_orig"
    pdf.mkdir(parents=True)
    orig.mkdir(parents=True)
    (pdf / "DU-2001-3-U.pdf").write_bytes(PDF)
    (pdf / "DU-2000-6-O.pdf").write_bytes(b"")  # empty
    (orig / "DU-2003-9-O.pdf").write_bytes(b"%PDF-1.4 truncated")  # no %%EOF
    shared = PDF + b"whole issue\n%%EOF\n"
    (orig / "DU-2001-2-O.pdf").write_bytes(shared)  # same bytes for two acts
    (orig / "DU-2000-5-O.pdf").write_bytes(shared)
    (orig / "MP-2000-1-O.pdf").write_bytes(PDF)  # other journal, ignored
    late = orig / "DU-2000-4-O.pdf"
    late.write_bytes(PDF)
    stamp = datetime(2030, 1, 1).timestamp()
    os.utime(late, (stamp, stamp))

    releases = root / "releases"
    rel = releases / "r1"
    rel.mkdir(parents=True)
    (releases / "ACTIVE").write_text("r1\n")
    with closing(sqlite3.connect(rel / "acts.sqlite")) as db:
        db.executescript(
            "CREATE TABLE acts(eli TEXT PRIMARY KEY,kind TEXT,title TEXT,entry TEXT,"
            "source TEXT,pdf_sha256 TEXT,text_sha256 TEXT,pages INTEGER,tokens INTEGER,"
            "amendments INTEGER,flags TEXT,metadata TEXT);"
            "CREATE TABLE versions(rowid INTEGER PRIMARY KEY,eli TEXT,body TEXT);"
        )
        rows = [
            ("DU/2000/1", "constitution", "DU-2000-1-O.pdf", "a", '["sparse_page"]'),
            ("DU/2000/2", "statute", "DU-2000-2-U.pdf", "b", "[]"),
            ("DU/2001/1", "statute", "DU-2001-1-O.pdf", "c", '["ocr_unverified"]'),
            ("DU/2000/5", "regulation", "DU-2000-5-O.pdf", "d", "[]"),
            ("DU/2001/2", "regulation", "DU-2001-2-O.pdf", "d", "[]"),
        ]
        db.executemany(
            "INSERT INTO acts(eli,kind,source,pdf_sha256,flags) VALUES (?,?,?,?,?)",
            rows,
        )
        db.executemany(
            "INSERT INTO versions(eli,body) VALUES (?,?)",
            [("DU/2000/1", "a"), ("DU/2000/2", "b"), ("DU/2001/1", "")],
        )
        db.commit()
    with closing(sqlite3.connect(rel / "units.sqlite")) as db:
        db.execute("CREATE TABLE units(id TEXT PRIMARY KEY,eli TEXT,flags TEXT)")
        db.executemany(
            "INSERT INTO units VALUES (?,?,?)",
            [("u1", "DU/2000/1", "[]"), ("u2", "DU/2000/5", '["shared_pdf"]')],
        )
        db.commit()
    cache = rel / "cache/pdf"
    cache.mkdir(parents=True)
    (cache / "DU-2000-1-O.pdf").write_bytes(PDF)
    details = rel / "cache/eli/act/DU/2000"
    details.mkdir(parents=True)
    (details / "1.json").write_text("{}")
    space = rel / "vectors/space"
    space.mkdir(parents=True)
    units, titles = (
        hashlib.sha256((rel / name).read_bytes()).hexdigest()
        for name in ("units.sqlite", "acts.sqlite")
    )
    (space / "manifest.json").write_text(
        json.dumps({"units": units, "titles": titles, "chunks": 2})
    )

    vendor = root / "vendor"
    act = vendor / "ustawa/2001/1"
    act.mkdir(parents=True)
    (act / "README.md").write_text("# U\n\n<https://example.test/eli/acts/DU/2001/1>\n")
    (act / "art-001.md").write_text("Art. 1.")
    meta = vendor / "ustawa/2000/4"
    meta.mkdir(parents=True)
    (meta / "metadata.json").write_text('{"source": "x/acts/DU/2000/4"}')
    return live, lean, releases, vendor


def snapshot(root):
    return {
        str(p): (p.stat().st_mtime_ns, p.read_bytes())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class AuditCoverageTest(unittest.TestCase):
    def run_audit(self, root, **kw):
        live, lean, releases, vendor = fixture(root)
        before = snapshot(root)
        out = root / "out/run"
        report = audit(
            live=live,
            lean=lean,
            release=None,
            marker=releases / "ACTIVE",
            vendor=vendor,
            out=out,
            first_year=None,
            last_year=None,
            files_before=kw.get("files_before"),
            hash_vectors=True,
        )
        after = snapshot(root)
        for key in before:
            self.assertEqual(before[key], after[key], key)  # inputs unchanged
        return report, out

    def test_reference_measures_and_checks(self):
        with TemporaryDirectory() as work:
            report, out = self.run_audit(Path(work))
            lists = report["lists"]
            self.assertEqual(lists["years_present"], [2000, 2001, 2003, 2005])
            self.assertEqual(lists["missing_years"], [2002, 2004])
            self.assertEqual([b["file"] for b in lists["bad_files"]], ["2004.json"])
            self.assertEqual(lists["incomplete_years"], [2005])
            self.assertEqual(lists["duplicate_eli"], ["DU/2000/2"])
            self.assertEqual(lists["by_type"]["Ustawa"], 9)
            self.assertEqual(lists["by_type"]["Obwieszczenie"], 1)

            ref = report["reference"]
            self.assertEqual(ref["statutes"], 8)
            self.assertEqual(ref["regulations"], 3)
            self.assertEqual(ref["constitution"], ["DU/2000/1"])
            self.assertEqual(ref["release_statutes"], 3)
            self.assertEqual(ref["release_regulations"], 2)
            self.assertEqual(ref["lean_list_statutes"], 3)
            self.assertEqual(ref["lean_units_statutes"], 1)
            self.assertEqual(ref["lean_pdf_header_statutes"], 3)  # +2003/9 corrupt
            self.assertEqual(ref["union_statutes"], 7)
            self.assertEqual(ref["statutes_without_candidate"], 1)

            st = report["kinds"]["statute"]
            self.assertEqual(st["status_groups"]["old_filter"], 3)
            self.assertEqual(st["status_groups"]["covered_by_consolidated_text"], 1)
            self.assertEqual(st["statuses"]["akt objęty tekstem jednolitym"], 1)
            self.assertEqual(report["lean_list_diff"]["status_changed"], 1)
            self.assertEqual(
                report["lean_list_diff"]["only_live"]["statute"],
                ["DU/2000/4", "DU/2001/1", "DU/2001/3", "DU/2003/9", "DU/2005/1"],
            )
            self.assertEqual(report["files"]["newer_than_cutoff"], 0)
            self.assertEqual(report["lean"]["units.jsonl"]["bad_lines"], 1)
            self.assertEqual(report["lean"]["acts.jsonl"]["duplicate_eli"], 1)
            self.assertTrue(report["release"]["vectors"][0]["units_match"])
            self.assertTrue(report["release"]["vectors"][0]["titles_match"])

            acts = {
                r["eli"]: r
                for r in map(json.loads, (out / "acts.jsonl").read_text().splitlines())
            }
            self.assertEqual(len(acts), 11)
            flags = {eli: set(r["flags"]) for eli, r in acts.items()}
            self.assertIn("file:empty", flags["DU/2000/6"])
            self.assertIn("file:corrupt", flags["DU/2003/9"])
            self.assertIn("file:collective_suspect", flags["DU/2000/5"])
            self.assertIn("file:collective_suspect", flags["DU/2001/2"])
            self.assertIn("complete:shared_pdf_units", flags["DU/2000/5"])
            self.assertIn("complete:scan_ocr", flags["DU/2001/1"])
            self.assertIn("complete:sparse_page", flags["DU/2000/1"])
            self.assertIn("complete:duplicate_unit_address", flags["DU/2000/3"])
            self.assertIn("meta:no_pdf_at_source", flags["DU/2000/4"])
            self.assertIn("meta:status_changed_since_lean", flags["DU/2000/2"])
            self.assertIn("meta:release_details", flags["DU/2000/1"])
            self.assertIn("version:release_unified", flags["DU/2000/2"])
            self.assertIn("search:fts", flags["DU/2000/2"])
            self.assertNotIn("search:fts", flags["DU/2001/1"])  # only empty pages
            self.assertIn("vectors:inferred", flags["DU/2000/1"])
            self.assertIn("text:vendor", flags["DU/2001/1"])
            self.assertIn("meta:vendor_metadata", flags["DU/2000/4"])
            self.assertIn("file:lean_pdf_orig", flags["DU/2000/4"])
            self.assertIn("candidate:none", flags["DU/2005/1"])
            self.assertIn("candidate:none_any", flags["DU/2005/1"])
            self.assertNotIn("candidate:none", flags["DU/2003/9"])  # header only
            self.assertEqual(acts["DU/2000/1"]["kind"], "constitution")

            gaps = (out / "gaps-statute.tsv").read_text().splitlines()
            self.assertEqual(gaps[0].split("\t")[0], "eli")
            self.assertEqual(
                sorted(line.split("\t")[0] for line in gaps[1:]),
                ["DU/2003/9", "DU/2005/1"],
            )
            regs = (out / "gaps-regulation.tsv").read_text().splitlines()
            self.assertEqual([line.split("\t")[0] for line in regs[1:]], ["DU/2000/6"])
            self.assertIn("missing_years", (out / "summary.md").read_text())
            self.assertEqual(json.loads((out / "report.json").read_text()), report)

    def test_cutoff_excludes_newer_files(self):
        with TemporaryDirectory() as work:
            report, out = self.run_audit(Path(work), files_before=datetime(2029, 1, 1))
            self.assertEqual(report["files"]["newer_than_cutoff"], 1)
            acts = {
                r["eli"]: r
                for r in map(json.loads, (out / "acts.jsonl").read_text().splitlines())
            }
            self.assertNotIn("file:lean_pdf_orig", acts["DU/2000/4"]["flags"])
            self.assertIn("candidate:none_any", acts["DU/2000/4"]["flags"])
            self.assertEqual(report["reference"]["statutes_without_candidate"], 2)
            gaps = (out / "gaps-statute.tsv").read_text().splitlines()[1:]
            self.assertEqual(
                [g.split("\t")[0] for g in gaps],
                ["DU/2000/4", "DU/2003/9", "DU/2005/1"],
            )

    def test_cli_refuses_nonempty_out_and_needs_no_optional_sources(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            live, *_ = fixture(root)
            out = root / "out"
            quiet = io.StringIO()
            with redirect_stdout(quiet), redirect_stderr(quiet):
                self.assertEqual(main(["--live", str(live), "--out", str(out)]), 0)
            report = json.loads((out / "report.json").read_text())
            self.assertIsNone(report["release"])
            self.assertEqual(report["reference"]["union_statutes"], 0)
            for target in (out, live / "x"):
                with redirect_stderr(quiet), self.assertRaises(SystemExit):
                    main(["--live", str(live), "--out", str(target)])


if __name__ == "__main__":
    unittest.main()
