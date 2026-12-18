import json
import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.coverage_report import report
from tools.notice_index import build, read_notice, search_notices
from tools.viewer import Viewer


def viewer_for(root):
    """A Viewer over the release with just enough of an Explorer for notice routes."""
    from types import SimpleNamespace

    from tools import records

    app = SimpleNamespace(root=root, finder=SimpleNamespace(titles={"DU/2001/1", "DU/2002/2"}))  # fmt: skip
    app.notice = lambda eli, page=1: records.notice(app, eli, page)
    viewer = object.__new__(Viewer)
    viewer.root, viewer.app = root, app
    viewer.info = {"notices": report(root)["notices"]}
    return viewer


def pdf(text=None):
    """Minimal one-page PDF, with a text layer only when text is given."""
    stream = f"BT /F1 10 Tf 20 700 Td ({text}) Tj ET".encode() if text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return out


ACTS = {
    # act: (notice, notice date, relations warning, status we expect)
    "DU/2001/1": ("DU/2020/10", "2020-02-01", "verify_notice_content"),
    "DU/2002/2": ("DU/2021/20", "2021-03-01", "changes_after_publication"),
    "DU/2003/3": ("DU/2022/30", None, "incomplete_notice_dates"),
}
BODY = "Obwieszczenie Marszalka Sejmu w sprawie ogloszenia jednolitego tekstu ustawy o testowaniu wyszukiwarki prawa"


def release(work):
    root = Path(work)
    (root / "sync.json").write_text(
        json.dumps({"as_of": "2026-12-15", "selected": 3, "by_kind": {"Ustawa": 3}})
    )
    with closing(sqlite3.connect(root / "acts.sqlite")) as db:
        db.executescript(
            "CREATE TABLE acts(eli TEXT,kind TEXT,flags TEXT); CREATE TABLE versions(eli TEXT,tokens INTEGER);"
        )
        db.executemany(
            "INSERT INTO acts VALUES(?,'Ustawa','[\"original_with_amendments\"]')",
            [(e,) for e in ACTS],
        )
        db.executemany("INSERT INTO versions VALUES(?,10)", [(e,) for e in ACTS])
        db.commit()
    return root


def notices(root):
    with closing(sqlite3.connect(root / "relations.sqlite")) as db:
        db.executescript(
            "CREATE TABLE nodes(eli TEXT PRIMARY KEY,title TEXT);"
            "CREATE TABLE coverage(eli TEXT PRIMARY KEY,original_with_amendments INTEGER,latest_notice TEXT,"
            "notice_published TEXT,notice_signed TEXT,notice_in_force TEXT,notice_selection TEXT,warning TEXT);"
        )
        for eli, (notice, date, warning) in ACTS.items():
            db.execute("INSERT INTO nodes VALUES(?,?)", (eli, "Ustawa " + eli))
            db.execute(
                "INSERT INTO coverage VALUES(?,1,?,?,NULL,NULL,NULL,?)",
                (eli, notice, date, warning),
            )
        db.commit()
    folder = root / "notices/pdf"
    folder.mkdir(parents=True)
    (root / "notices/links.json").write_text(
        json.dumps({e: v[0] for e, v in ACTS.items()})
    )
    (folder / "DU-2020-10.pdf").write_bytes(pdf(BODY))
    (folder / "DU-2021-20.pdf").write_bytes(pdf())  # valid PDF, no text layer
    # DU/2022/30 was never downloaded
    return build(root, partial=True)


@unittest.skipUnless(shutil.which("pdftotext"), "pdftotext not installed")
class TestNotices(unittest.TestCase):
    def test_without_index(self):
        with TemporaryDirectory() as work:
            root = release(work)
            info = report(root)["notices"]
            self.assertFalse(info["available"])
            self.assertEqual(info["documents"], 0)
            viewer = viewer_for(root)
            # Same answer as CLI notice and MCP get_notice: not an HTTP error (N10).
            got = viewer.route("notice", {"eli": "DU/2001/1"})
            self.assertEqual((got["available"], got["reason"]), (False, "no_notice_index"))  # fmt: skip
            with self.assertRaises(ValueError):
                viewer.route("notice-search", {"q": "tekst"})

    def test_with_index(self):
        with TemporaryDirectory() as work:
            root = release(work)
            stats = notices(root)
            self.assertEqual(
                (stats["text"], stats["empty"], stats["missing"]), (1, 1, 1)
            )
            info = report(root)["notices"]
            self.assertTrue(info["available"])
            self.assertEqual(info["documents"], 3)
            self.assertEqual(info["readable"], 1)
            self.assertEqual(info["status"], {"text": 1, "empty": 1, "missing": 1})
            self.assertEqual(info["scope"]["linked_acts"], 3)
            self.assertEqual(info["scope"]["notices"], 3)
            self.assertEqual(info["scope"]["published"], ["2020-02-01", "2021-03-01"])
            self.assertEqual((info["pages"], info["indexed_pages"]), (1, 1))
            self.assertEqual(
                info["gaps"], {"missing": 1, "empty": 1, "sparse": 0, "not_indexed": 0}
            )
            self.assertFalse(info["complete"])
            n = read_notice(root, "DU/2001/1")
            self.assertTrue(n["available"])
            self.assertEqual(
                (n["notice"], n["published"], n["page"], n["pages"]),
                ("DU/2020/10", "2020-02-01", 1, 1),
            )
            self.assertEqual(n["title"], "Ustawa DU/2001/1")
            self.assertEqual(n["source"], "https://eli.gov.pl/eli/DU/2020/10/ogl")
            self.assertIn("testowaniu", n["body"])
            self.assertEqual(n["warnings"], ["verify_notice_content"])
            with self.assertRaises(ValueError):
                read_notice(root, "DU/2001/1", 1)
            with self.assertRaises(ValueError):
                read_notice(root, "DU/1999/9")
            hits = search_notices(root, "testowaniu")["results"]
            self.assertEqual([h["eli"] for h in hits], ["DU/2001/1"])
            missing = read_notice(root, "DU/2003/3")
            self.assertFalse(missing["available"])
            self.assertIsNone(missing["body"])
            self.assertEqual(
                missing["warnings"], ["incomplete_notice_dates", "missing"]
            )
            self.assertEqual(missing["source"], "https://eli.gov.pl/eli/DU/2022/30/ogl")

    def test_empty_pdf(self):
        with TemporaryDirectory() as work:
            root = release(work)
            notices(root)
            n = read_notice(root, "DU/2002/2")
            self.assertEqual(
                (n["status"], n["pages"], n["available"]), ("empty", 0, False)
            )
            self.assertIsNone(n["body"])
            self.assertEqual(n["warnings"], ["changes_after_publication", "empty"])
            self.assertEqual(n["published"], "2021-03-01")
            self.assertEqual((n["signed"], n["in_force"]), (None, None))
            self.assertEqual(n["fetched_basis"], "file_mtime")
            with self.assertRaises(ValueError):
                read_notice(root, "DU/2002/2", 1)
            got = viewer_for(root).route("notice", {"eli": "DU/2002/2"})
            self.assertEqual(
                (got["available"], got["reason"]), (False, "no_text_layer")
            )


if __name__ == "__main__":
    unittest.main()
