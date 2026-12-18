"""S11: publication gate (layer 4) on synthetic sets: scan, audit record, refusal."""

import contextlib
import io
import json
import shutil
import sqlite3
import tarfile
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools import project
from tools import release_gate as rg

ROOT = Path(__file__).resolve().parent
# Built at run time so that this file itself never contains what it plants.
CASE = "III " + "KK 999/26"
SECRET = "sk-" + "ant-" + "FAKEFAKEFAKE" * 3
HELD = "HELD-" + "0000-test"


def tar_xz(path, members):
    with tarfile.open(path, "w:xz") as t:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))


def findings_db(path, text="opis", free_pages=False):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE findings (id TEXT, claim TEXT)")
        db.execute("INSERT INTO findings VALUES ('f1', ?)", (text,))
        if free_pages:
            db.execute("CREATE TABLE pad (x BLOB)")
            db.executemany("INSERT INTO pad VALUES (?)", [(b"x" * 4000,)] * 20)
            db.commit()
            db.execute("DROP TABLE pad")
        db.commit()
    return Path(path).read_bytes()


def quiet(argv):
    with contextlib.redirect_stdout(io.StringIO()):
        return rg.main(argv)


class Gate(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.code = self.tmp / "code"
        self.code.mkdir()
        (self.code / "README.md").write_text("# Public\n", encoding="utf-8")
        (self.code / ".gitignore").write_text("data/\n", encoding="utf-8")
        (self.code / ".gitattributes").write_text(
            "*.sh text eol=lf\n", encoding="utf-8"
        )
        self.dist = self.tmp / "dist"
        self.dist.mkdir()
        self.pkg = self.dist / "findings-1.tar.xz"
        tar_xz(
            self.pkg,
            {
                "lexscope-package.json": b'{"schema": "x"}',
                "payload/findings.sqlite": findings_db(self.tmp / "f.sqlite"),
            },
        )
        self.accept = []

    def sets(self):
        return [("code", self.code, False), ("dist", self.dist, True)]

    def run_audit(self, held=(), accept=None):
        return rg.audit(self.sets(), held, self.accept if accept is None else accept)

    def kinds(self, record):
        return {(r["leaf"], r["kind"]) for r in record["blocking"]}

    def accept_findings_db(self):
        record = self.run_audit()
        self.accept = [
            dict(r, leaf=r["leaf"], reason="the findings package carries it")
            for r in record["blocking"]
            if r["kind"] == "findings_database"
        ]
        for a in self.accept:
            a.pop("matches")
        return record

    def test_findings_database_blocks_until_accepted_exactly(self):
        record = self.accept_findings_db()
        self.assertIn(
            ("dist/findings-1.tar.xz!payload/findings.sqlite", "findings_database"),
            self.kinds(record),
        )
        self.assertEqual(self.run_audit()["status"], "clean")
        # a duplicate under another name is a new leaf: blocks again
        tar_xz(
            self.pkg,
            {
                "payload/findings.sqlite": findings_db(self.tmp / "g.sqlite"),
                "payload/cache.bin": (self.tmp / "g.sqlite").read_bytes(),
            },
        )
        record = self.run_audit()
        self.assertIn(
            ("dist/findings-1.tar.xz!payload/cache.bin", "findings_database"),
            self.kinds(record),
        )

    def test_case_secret_held_id_and_hidden_copy(self):
        self.accept_findings_db()
        (self.code / "DOC.md").write_text(f"zob. {CASE}\n", encoding="utf-8")
        (self.code / "conf.py").write_text(f"KEY = '{SECRET}'\n", encoding="utf-8")
        (self.code / ".CLAUDE.md").write_text("private\n", encoding="utf-8")
        (self.code / "ids.txt").write_text(f"{HELD}\n", encoding="utf-8")
        kinds = self.kinds(self.run_audit(held=[HELD]))
        self.assertIn(("code/DOC.md", "case_number"), kinds)
        self.assertIn(("code/conf.py", "secret:api_key"), kinds)
        self.assertIn(("code/.CLAUDE.md", "hidden_file"), kinds)
        self.assertIn(("code/ids.txt", "held_id"), kinds)
        self.assertNotIn(("code/.gitignore", "hidden_file"), kinds)
        self.assertNotIn(("code/.gitattributes", "hidden_file"), kinds)

    def test_case_number_inside_a_packaged_database(self):
        db = findings_db(self.tmp / "h.sqlite", text=f"wyrok {CASE}")
        tar_xz(self.pkg, {"payload/findings.sqlite": db})
        kinds = self.kinds(self.run_audit())
        self.assertIn(
            ("dist/findings-1.tar.xz!payload/findings.sqlite", "case_number"), kinds
        )

    def test_data_markers_only_in_data_sets(self):
        (self.code / "fields.json").write_text('["needs_review"]', encoding="utf-8")
        (self.dist / "meta.json").write_text('{"status": "needs_review"}', "utf-8")
        kinds = self.kinds(self.run_audit())
        self.assertIn(("dist/meta.json", "private_field_or_judgment_marker"), kinds)
        self.assertNotIn(
            ("code/fields.json", "private_field_or_judgment_marker"), kinds
        )

    def test_attribution_masked_in_data_reported_in_code(self):
        author = project.load(ROOT)["author"]
        (self.dist / "notice.json").write_text(json.dumps({"by": author}), "utf-8")
        (self.code / "NOTE.md").write_text(f"by {author}\n", encoding="utf-8")
        record = self.run_audit()
        leaves = {r["leaf"] for r in record["blocking"]}
        self.assertIn("code/NOTE.md", leaves)
        self.assertNotIn("dist/notice.json", leaves)

    def test_sqlite_free_pages_and_sidecars(self):
        findings_db(self.tmp / "free.sqlite", free_pages=True)
        shutil.copy(self.tmp / "free.sqlite", self.dist / "x.sqlite")
        (self.dist / "x.sqlite-wal").write_bytes(b"")
        kinds = self.kinds(self.run_audit())
        self.assertIn(("dist/x.sqlite", "sqlite_free_pages"), kinds)
        self.assertIn(("dist/x.sqlite", "sqlite_sidecar"), kinds)
        self.assertIn(("dist/x.sqlite-wal", "sqlite_sidecar"), kinds)


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "dist"
        self.root.mkdir()
        (self.root / "a.txt").write_text("public\n", encoding="utf-8")
        self.sets = [("dist", self.root, True)]
        self.audit = self.tmp / "audit.json"
        record = rg.audit(self.sets)
        self.assertEqual(record["status"], "clean")
        self.audit.write_text(json.dumps(record), encoding="utf-8")

    def test_clean_audit_allows(self):
        self.assertEqual(rg.check(self.audit, self.sets), [])
        self.assertEqual(
            quiet(
                ["check", "--audit", str(self.audit), "--set", f"dist={self.root}:data"]
            ),
            0,
        )

    def test_missing_audit_refuses(self):
        problems = rg.check(self.tmp / "none.json", self.sets)
        self.assertIn("audit missing", problems[0])
        self.assertEqual(
            quiet(
                [
                    "check",
                    "--audit",
                    str(self.tmp / "none.json"),
                    "--set",
                    f"dist={self.root}:data",
                ]
            ),
            1,
        )

    def test_unknown_artefact_refuses(self):
        (self.root / "new.tar.xz").write_bytes(b"later")
        self.assertIn(
            "unknown artefact (not audited): dist/new.tar.xz",
            rg.check(self.audit, self.sets),
        )

    def test_changed_hash_refuses(self):
        (self.root / "a.txt").write_text("public!\n", encoding="utf-8")
        self.assertIn(
            "changed after the audit: dist/a.txt", rg.check(self.audit, self.sets)
        )

    def test_skipped_scan_refuses(self):
        record = json.loads(self.audit.read_text(encoding="utf-8"))
        del record["files"]["dist/a.txt"]["scan"]
        self.audit.write_text(json.dumps(record), encoding="utf-8")
        self.assertIn(
            "scan skipped or not clean: dist/a.txt", rg.check(self.audit, self.sets)
        )

    def test_blocked_audit_and_other_rules_refuse(self):
        self.assertTrue(
            any(
                "rules changed" in p
                for p in rg.check(self.audit, self.sets, held=["X-1"])
            )
        )
        record = json.loads(self.audit.read_text(encoding="utf-8"))
        record["status"] = "blocked"
        self.audit.write_text(json.dumps(record), encoding="utf-8")
        self.assertTrue(any("not clean" in p for p in rg.check(self.audit, self.sets)))

    def test_missing_file_and_other_sets_refuse(self):
        (self.root / "a.txt").unlink()
        self.assertIn(
            "audited file missing: dist/a.txt", rg.check(self.audit, self.sets)
        )
        self.assertIn(
            "sets differ from the audit",
            rg.check(self.audit, [("dist", self.root, False)]),
        )


if __name__ == "__main__":
    unittest.main()
