"""N11: public export from an explicit allowlist, leak scan and a run outside the tree."""

import io
import json
import shutil
import sqlite3
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from tools import project
from tools import public_export as pe

ROOT = Path(__file__).resolve().parent
# Built at run time so that this file itself never contains the strings it plants.
MARKER = "FICTIVE-" + "LEAK-" + "MARKER-7f3a"
CASE = "IV " + "Ka 4321/19"

RULES = {
    "schema": "lexscope-export-allowlist-1",
    "licence_question": {"status": "resolved", "files": ["LICENSE"]},
    "components": {
        "code": {"licence": "MIT", "status": "verified"},
        "data": {"licence": "test data", "status": "verified"},
    },
    "never": [
        {"pattern": "STATUS.md", "reason": "private log"},
        {"pattern": "data/**", "reason": "local data"},
    ],
    "held": [{"pattern": "held/**", "reason": "on hold"}],
    "generated": [{"from": "public/AGENTS.md", "to": "AGENTS.md", "component": "code"}],
    "allow": [
        {"pattern": "*.py", "component": "code", "reason": "code"},
        {"pattern": "public/*.md", "component": "code", "reason": "templates"},
        {"pattern": "README.md", "component": "code", "reason": "docs"},
        {"pattern": "LICENSE", "component": "code", "reason": "licence"},
        {"pattern": "linked/**", "component": "code", "reason": "symlinked folder"},
        {"pattern": "fixtures/*", "component": "data", "reason": "fixtures"},
    ],
    "binary": [
        {"path": "fixtures/db.sqlite", "max_bytes": 1 << 20},
        {"path": "fixtures/bundle.zip", "max_bytes": 1 << 20},
        {"path": "fixtures/nested.tar.gz", "max_bytes": 1 << 20},
    ],
    "allowed_email_domains": ["example.org"],
    "synthetic_signatures": ["I C 1/24"],
    "fictitious_prefixes": ["FIKC"],
}


def make_source(base, rules=RULES):
    src = Path(base) / "src"
    (src / "public").mkdir(parents=True)
    (src / "fixtures").mkdir()
    (src / "allow.json").write_text(json.dumps(rules), encoding="utf-8")
    (src / "public/AGENTS.md").write_text("# Public instructions\n", encoding="utf-8")
    (src / "app.py").write_text("print('I C 1/24 a@example.org')\n", encoding="utf-8")
    (src / "README.md").write_text("# Sample\n", encoding="utf-8")
    (src / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (src / "STATUS.md").write_text(MARKER + "\n", encoding="utf-8")
    (src / "unlisted.txt").write_text(MARKER + "\n", encoding="utf-8")
    outside = Path(base) / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text(f"X = '{MARKER}'\n", encoding="utf-8")
    (src / "link.py").symlink_to(outside / "secret.py")
    (src / "linked").symlink_to(outside, target_is_directory=True)
    return src


def run(src, out, **kw):
    return pe.export(src, out, src / "allow.json", forbid=[MARKER], **kw)


def manifest(report):
    return (Path(report["tree"]) / pe.MANIFEST).read_bytes()


class SyntheticExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.src = make_source(self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_exports_have_identical_manifests(self):
        a = run(self.src, self.base / "o1")
        b = run(self.src, self.base / "o2")
        self.assertEqual(a["status"], "releasable", a["findings"])
        self.assertEqual(manifest(a), manifest(b))
        files = [e["path"] for e in json.loads(manifest(a))["files"]]
        self.assertEqual(
            files,
            ["AGENTS.md", "LICENSE", "PROVENANCE.json", "README.md", "app.py"]
            + ["public/AGENTS.md"],
        )
        tree = Path(a["tree"])
        self.assertEqual((tree / "AGENTS.md").read_text(), "# Public instructions\n")
        for e in json.loads(manifest(a))["files"]:
            data = (tree / e["path"]).read_bytes()
            self.assertEqual((len(data), pe.sha256(data)), (e["size"], e["sha256"]))

    def test_unlisted_private_and_symlinked_files_never_exported(self):
        r = run(self.src, self.base / "o")
        tree = Path(r["tree"])
        for name in ("unlisted.txt", "STATUS.md", "link.py", "linked"):
            self.assertFalse((tree / name).exists(), name)
        ex = r["excluded"]
        self.assertIn("unlisted.txt", ex["not on the allowlist"])
        self.assertIn("STATUS.md", ex["never: private log"])
        self.assertEqual(sorted(ex["symlink (not followed)"]), ["link.py", "linked"])
        self.assertEqual(r["findings"], [])

    def test_out_must_be_new(self):
        (self.base / "o").mkdir()
        (self.base / "o/x").write_text("x")
        with self.assertRaises(pe.ExportError):
            run(self.src, self.base / "o")

    def assert_blocked(self, kind="forbidden_marker", where=None):
        r = run(self.src, self.base / "blocked")
        self.assertEqual(r["status"], "blocked")
        self.assertFalse((self.base / "blocked/tree").exists())
        hits = [f for f in r["findings"] if f["kind"] == kind]
        self.assertTrue(hits, r["findings"])
        if where:
            self.assertTrue(any(where in f["path"] for f in hits), hits)
        saved = json.loads((self.base / "blocked/report.json").read_text())
        self.assertEqual(saved["status"], "blocked")
        return hits

    def test_marker_in_file_blocks(self):
        (self.src / "app.py").write_text(f"# {MARKER}\n", encoding="utf-8")
        self.assert_blocked(where="app.py")

    def sqlite(self, deleted):
        db = self.src / "fixtures/db.sqlite"
        with closing(sqlite3.connect(db)) as c:
            c.execute("PRAGMA secure_delete=OFF")
            c.execute("CREATE TABLE t(x TEXT)")
            c.executemany("INSERT INTO t VALUES (?)", [("filler " * 50,)] * 20)
            c.execute("INSERT INTO t VALUES (?)", (f"row {MARKER} end",))
            c.commit()
            if deleted:
                c.execute("DELETE FROM t WHERE x LIKE 'row %'")
                c.commit()
                left = c.execute(
                    "SELECT count(*) FROM t WHERE x LIKE ?", (f"%{MARKER}%",)
                )
                self.assertEqual(left.fetchone()[0], 0)
        return db

    def test_marker_in_sqlite_row_blocks(self):
        self.sqlite(deleted=False)
        self.assert_blocked(where="fixtures/db.sqlite")

    def test_marker_in_deleted_sqlite_row_blocks(self):
        db = self.sqlite(deleted=True)
        if MARKER.encode() not in db.read_bytes():
            self.skipTest("this SQLite build overwrites deleted rows")
        self.assert_blocked(where="fixtures/db.sqlite")

    def zip_bytes(self, name, data):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(name, data)
        return buf.getvalue()

    def test_marker_in_archive_blocks(self):
        payload = self.zip_bytes("inner/notes.txt", f"x {MARKER} y")
        (self.src / "fixtures/bundle.zip").write_bytes(payload)
        self.assertNotIn(
            MARKER.encode(), payload
        )  # compressed: raw bytes do not show it
        self.assert_blocked(where="fixtures/bundle.zip!inner/notes.txt")

    def test_marker_in_nested_archive_blocks(self):
        inner = self.zip_bytes("deep.txt", f"{MARKER}")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            info = tarfile.TarInfo("level1/inner.zip")
            info.size = len(inner)
            t.addfile(info, io.BytesIO(inner))
        (self.src / "fixtures/nested.tar.gz").write_bytes(buf.getvalue())
        hits = self.assert_blocked()
        self.assertIn("inner.zip!deep.txt", hits[0]["path"])

    def test_symlink_member_of_archive_blocks(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            info = tarfile.TarInfo("evil")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            t.addfile(info)
        (self.src / "fixtures/nested.tar.gz").write_bytes(buf.getvalue())
        self.assert_blocked(kind="symlink")

    def test_undeclared_binary_blocks(self):
        (self.src / "fixtures/blob.bin").write_bytes(b"\0\1\2")
        self.assert_blocked(kind="undeclared_binary")

    def test_case_numbers_need_the_synthetic_registry(self):
        (self.src / "app.py").write_text(f"A = 'I C 1/24 FIKC {CASE}'\nB = '{CASE}'\n")
        hits = self.assert_blocked(kind="case_number")
        self.assertEqual([h["match"] for h in hits], [CASE])

    def test_private_paths_emails_and_secrets_block(self):
        home = str(Path.home())
        mail = "someone" + "@" + "private-mail.test"
        token = "ghp_" + "A1b2C3d4" * 5
        (self.src / "app.py").write_text(
            f"P = '{home}/x'\nE = '{mail}'\nT = '{token}'\nS = '{self.src}/data'\n"
        )
        r = run(self.src, self.base / "o")
        kinds = {f["kind"] for f in r["findings"]}
        self.assertTrue({"email", "secret:github_token"} <= kinds, kinds)
        self.assertTrue(kinds & {"private_marker", "home_path"}, kinds)
        self.assertNotIn(token, json.dumps(r))  # secrets are masked in the report
        self.assertEqual(r["status"], "blocked")

    def test_unresolved_licence_blocks_unless_overridden(self):
        rules = json.loads(json.dumps(RULES))
        rules["licence_question"]["status"] = "unresolved"
        rules["components"]["code"]["status"] = "unknown"
        (self.src / "allow.json").write_text(json.dumps(rules))
        blocked = run(self.src, self.base / "o1")
        self.assertEqual(blocked["status"], "blocked")
        self.assertFalse((self.base / "o1/tree").exists())
        items = {i["item"] for i in blocked["unresolved"]}
        self.assertEqual(items, {"licence_question", "component:code"})
        ok = run(self.src, self.base / "o2", allow_unreleasable=True)
        self.assertTrue(ok["status"].startswith("NOT RELEASABLE"))
        note = (Path(ok["tree"]) / pe.UNRELEASABLE).read_text()
        self.assertIn("component:code", note)

    def test_missing_required_licence_file_blocks(self):
        rules = json.loads(json.dumps(RULES))
        rules["required_files"] = [
            {"path": "LICENSE", "reason": "code licence"},
            {"path": "NOTICE", "reason": "what the licence does not cover"},
        ]
        (self.src / "allow.json").write_text(json.dumps(rules))
        blocked = run(self.src, self.base / "o1", allow_unreleasable=True)
        self.assertEqual(blocked["status"], "blocked")
        missing = [
            f for f in blocked["findings"] if f["kind"] == "missing_licence_file"
        ]
        self.assertEqual([f["path"] for f in missing], ["NOTICE"])
        (self.src / "NOTICE").write_text("notice\n", encoding="utf-8")
        rules["allow"].append(
            {"pattern": "NOTICE", "component": "code", "reason": "notice"}
        )
        (self.src / "allow.json").write_text(json.dumps(rules))
        ok = run(self.src, self.base / "o2")
        self.assertEqual(ok["status"], "releasable", ok["blocked"])
        self.assertTrue((Path(ok["tree"]) / "NOTICE").is_file())

    def test_dependency_evidence_for_the_locked_version_only(self):
        lock = self.base / "uv.lock"
        lock.write_text(
            'version = 1\n[[package]]\nname = "app"\nversion = "0"\n'
            'source = { virtual = "." }\ndependencies = [{ name = "winonly-x" }]\n'
            '[[package]]\nname = "winonly-x"\nversion = "2.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n',
            encoding="utf-8",
        )
        evidence = [
            {
                "name": "winonly-x",
                "version": "2.0",
                "licence": "BSD-3-Clause",
                "evidence": [{"url": "https://example.org/x", "checked": "2026-12-16"}],
            }
        ]
        (dep,) = pe.dependency_inventory(lock, evidence)
        self.assertEqual(dep["licence"], "BSD-3-Clause")
        self.assertIn("https://example.org/x (2026-12-16)", dep["licence_source"])
        self.assertIn("not redistributed", dep["distribution"])
        evidence[0]["version"] = "1.0"  # evidence for another version does not count
        (dep,) = pe.dependency_inventory(lock, evidence)
        self.assertIsNone(dep["licence"])
        self.assertEqual(
            pe.open_items({"components": {}, "dependencies": [dep]})[-1]["item"],
            "dependency:winonly-x",
        )

    def test_cli_exit_codes(self):
        args = ["release", "export", "--out"]
        import subprocess
        import sys

        def cli(out, *extra):
            return subprocess.run(
                [sys.executable, str(ROOT / "lexscope.py"), *args, str(out)]
                + [
                    "--source",
                    str(self.src),
                    "--allowlist",
                    str(self.src / "allow.json"),
                ]
                + list(extra),
                capture_output=True,
                text=True,
                env=pe.clean_env(self.base),
                check=False,
            )

        good = cli(self.base / "c1")
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout)["status"], "releasable")
        (self.src / "README.md").write_text(MARKER)
        bad = cli(self.base / "c2", "--forbid", MARKER)
        self.assertEqual(bad.returncode, 1)
        self.assertEqual(json.loads(bad.stdout)["status"], "blocked")


class RepositoryExportTests(unittest.TestCase):
    """The real allowlist over this working copy (git or plain files)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.a = pe.export(ROOT, base / "a", allow_unreleasable=True, keep_blocked=True)
        cls.b = pe.export(ROOT, base / "b", allow_unreleasable=True, keep_blocked=True)
        cls.base = base

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_identical_manifests(self):
        self.assertEqual(manifest(self.a), manifest(self.b))

    def test_no_leaks_in_exported_files(self):
        self.assertEqual(self.a["findings"], [])
        self.assertNotEqual(self.a["status"], "blocked", self.a["blocked"])

    def test_private_files_stay_out(self):
        tree = Path(self.a["tree"])
        for name in ("STATUS.md", "HANDOFF.md", "docs", "data", ".git", ".venv"):
            self.assertFalse((tree / name).exists(), name)
        template = ROOT / "tools/export_public/AGENTS.md"
        self.assertEqual((tree / "AGENTS.md").read_bytes(), template.read_bytes())
        self.assertFalse(list(tree.rglob("*.sqlite*")))
        # P05: licences are settled for everything in the tree; what can still block
        # is the leak scan (and owner decisions about data packages, outside the tree).
        self.assertEqual(self.a["unresolved"], [])
        self.assertFalse((tree / pe.UNRELEASABLE).exists())
        for name in ("LICENSE", "NOTICE", "SOURCES.md", "sample/SOURCE-LICENSE",
                     "sample/README.md", "licenses/Apache-2.0.txt"):  # fmt: skip
            self.assertTrue((tree / name).is_file(), name)
        self.assertEqual(
            (tree / "sample/SOURCE-LICENSE").read_bytes(),
            (ROOT / "sample/SOURCE-LICENSE").read_bytes(),
        )
        for held in ("tools/eval_control.jsonl", "tools/eval_control_review.json"):
            self.assertFalse((tree / held).exists(), held)
        self.assertEqual(self.a["sample_database"]["status"], "ok")
        self.assertTrue(self.a["sample_database"]["identical"])

    def test_runs_outside_the_working_copy(self):
        with tempfile.TemporaryDirectory() as work:
            r = pe.run_outside(
                Path(self.a["tree"]), work, ROOT, tests=["test_lexscope"]
            )
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["forbidden_access"], [])
        self.assertGreater(r["tests"]["ran"], 0)
        self.assertGreater(r["sample_search"]["results"], 0)

    def test_interpreter_path_in_output_is_not_a_source_leak(self):
        # N12: with --run-outside current the interpreter can sit in the working copy
        # (.venv); MCP logs print its path. Only other source paths count.
        tree = self.base / "probe-exe"
        shutil.copytree(self.a["tree"], tree)
        (tree / "test_probe.py").write_text(
            "import sys, unittest\n"
            "class P(unittest.TestCase):\n"
            "    def test_print(self):\n"
            "        print(sys.executable, file=sys.stderr)\n",
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as work:
            r = pe.run_outside(tree, work, ROOT, tests=["test_probe"])
        self.assertEqual(r["source_paths_in_output"], [], r)
        self.assertTrue(r["ok"], r)
        (tree / "test_probe.py").write_text(
            "import sys, unittest\n"
            "class P(unittest.TestCase):\n"
            "    def test_print(self):\n"
            f"        print({str(ROOT / 'README.md')!r}, file=sys.stderr)\n",
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory() as work:
            r = pe.run_outside(tree, work, ROOT, tests=["test_probe"])
        self.assertIn(str(ROOT), r["source_paths_in_output"])
        self.assertFalse(r["ok"])

    def test_audit_hook_sees_access_to_the_working_copy(self):
        tree = self.base / "probe"
        shutil.copytree(self.a["tree"], tree)
        (tree / "test_probe.py").write_text(
            "import unittest\n"
            "class P(unittest.TestCase):\n"
            "    def test_read(self):\n"
            f"        open({str(ROOT / 'README.md')!r}).close()\n"
        )
        with tempfile.TemporaryDirectory() as work:
            r = pe.run_outside(tree, work, ROOT, tests=["test_probe"])
        self.assertFalse(r["ok"])
        self.assertTrue(any("README.md" in x for x in r["forbidden_access"]), r)


FICTIVE = {
    "name": "Projekt",
    "author": "Jan Przykładowy",
    "repository_url": "https://example.org/janprzyk/projekt",
}


class AttributionScanTests(unittest.TestCase):
    """P05: the configured attribution is public only where it is generated from config."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.src = self.base / "src"  # no sibling folders: they would become markers
        cfg = json.loads((ROOT / project.CONFIG).read_text(encoding="utf-8"))
        cfg.update(FICTIVE)
        self.cfg = cfg
        rules = json.loads(json.dumps(RULES))
        rules["generated"] = []
        rules["allow"] += [
            {"pattern": "NOTICE", "component": "code", "reason": "notice"},
            {"pattern": "SOURCES.md", "component": "code", "reason": "matrix"},
            {"pattern": "licenses/*.md", "component": "code", "reason": "notes"},
            {"pattern": "tools/project.json", "component": "code", "reason": "config"},
            {"pattern": "INSTALL.md", "component": "code", "reason": "docs"},
            {"pattern": "agents/*.md", "component": "code", "reason": "docs"},
        ]
        (self.src / "tools").mkdir(parents=True)
        (self.src / "licenses").mkdir()
        (self.src / "allow.json").write_text(json.dumps(rules), encoding="utf-8")
        (self.src / project.CONFIG).write_text(json.dumps(cfg), encoding="utf-8")
        (self.src / "LICENSE").write_text("MIT\n", encoding="utf-8")
        (self.src / "app.py").write_text("print('ok')\n", encoding="utf-8")
        for rel, blocks in project.GENERATED.items():
            body = "".join(
                f"# {rel}\n<!-- project:{b} -->\n<!-- /project:{b} -->\n"
                for b in blocks
            )
            (self.src / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.src / rel).write_text(project.render(body, cfg), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def export(self, name="o"):
        return pe.export(self.src, self.base / name, self.src / "allow.json")

    def kinds(self, report):
        return {(f["kind"], f["path"]) for f in report["findings"]}

    def test_a_configured_attribution_passes(self):
        r = self.export()
        self.assertEqual(r["status"], "releasable", r["findings"])
        notice = (Path(r["tree"]) / "NOTICE").read_text(encoding="utf-8")
        self.assertIn(project.attribution(self.cfg), notice)

    def test_b_home_path_with_the_same_first_name_still_blocks(self):
        first = FICTIVE["author"].split()[0].lower()
        path = f"/home/{first}/Projects/x"
        (self.src / "app.py").write_text(f"P = '{path}'\n", encoding="utf-8")
        readme = self.src / "README.md"  # also next to a valid block
        readme.write_text(readme.read_text(encoding="utf-8") + path + "\n")
        r = self.export()
        self.assertEqual(r["status"], "blocked")
        found = self.kinds(r)
        self.assertIn(("home_path", "app.py"), found)
        self.assertIn(("home_path", "README.md"), found)

    def test_b_path_inside_a_block_fails_the_block_and_the_scan(self):
        notice = self.src / "NOTICE"
        text = notice.read_text(encoding="utf-8")
        line = project.attribution(self.cfg)
        notice.write_text(
            text.replace(line, line + " /ho" + "me/jan/x"), encoding="utf-8"
        )
        r = self.export()
        found = self.kinds(r)
        self.assertIn(("generated_block_stale", "NOTICE"), found)
        self.assertIn(("home_path", "NOTICE"), found)
        self.assertIn(("attribution_outside_config", "NOTICE"), found)

    def test_c_e_mail_address_still_blocks(self):
        mail = "jan.przykladowy" + "@" + "poczta.test"
        readme = self.src / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + mail + "\n")
        r = self.export()
        self.assertEqual(r["status"], "blocked")
        self.assertIn(("email", "README.md"), self.kinds(r))

    def test_d_name_or_address_outside_generated_blocks_is_reported(self):
        readme = self.src / "README.md"
        readme.write_text(
            readme.read_text(encoding="utf-8") + "Autor: Jan\nPrzykładowy\n"
        )
        (self.src / "app.py").write_text(
            "URL = 'example.org/janprzyk/projekt'\n", encoding="utf-8"
        )
        r = self.export()
        self.assertEqual(r["status"], "blocked")
        hits = [f for f in r["findings"] if f["kind"] == "attribution_outside_config"]
        self.assertEqual({h["path"] for h in hits}, {"README.md", "app.py"})

    def test_d_rename_without_sync_blocks(self):
        cfg = dict(self.cfg, author="Anna Inna")
        (self.src / project.CONFIG).write_text(json.dumps(cfg), encoding="utf-8")
        r = self.export()
        self.assertEqual(r["status"], "blocked")
        stale = {
            f["path"] for f in r["findings"] if f["kind"] == "generated_block_stale"
        }
        by_author = {  # blocks that render the author (install has only the address)
            rel
            for rel, blocks in project.GENERATED.items()
            if any(
                "{author}" in project.TEMPLATES[b] or "{line}" in project.TEMPLATES[b]
                for b in blocks
            )
        }
        self.assertEqual(stale, by_author)
        # the old name is now outside any valid block
        self.assertIn(("attribution_outside_config", "NOTICE"), self.kinds(r))
        project.sync(self.src)
        self.assertEqual(self.export("o2")["status"], "releasable")

    def test_real_config(self):
        cfg = project.load()
        scanner = pe.Scanner(pe.load_allowlist(pe.ALLOWLIST), source=ROOT)
        notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
        self.assertEqual(scanner.text(notice, "NOTICE"), [])
        first, last = cfg["author"].split()[0], cfg["author"].split()[-1]

        def kinds(text, where):
            return {h["kind"] for h in scanner.text(text, where)}

        self.assertIn("home_path", kinds(f"/home/{first.lower()}/Projects/x", "NOTICE"))
        mail = f"{first}.{last}".lower() + "@" + "poczta.test"
        self.assertIn("email", kinds(mail, "README.md"))
        self.assertIn("attribution_outside_config", kinds(cfg["author"], "tools/x.py"))
        self.assertIn("attribution_outside_config", kinds(notice, "MCP.md"))
        self.assertIn(
            "attribution_outside_config",
            kinds(f"autor {cfg['author']}\n" + notice, "NOTICE"),
        )


class RuleTests(unittest.TestCase):
    def test_patterns(self):
        rx = pe.pattern_rx
        self.assertTrue(rx("tools/*.py").match("tools/a.py"))
        self.assertFalse(rx("tools/*.py").match("tools/sub/a.py"))
        self.assertTrue(rx("docs/**").match("docs/a/b.md"))
        self.assertTrue(rx("**.sqlite*").match("a/b.sqlite-wal"))

    def test_real_allowlist_is_consistent(self):
        rules = pe.load_allowlist(pe.ALLOWLIST)
        for path in ("AGENTS.md", "STATUS.md", "docs/NIGHT.md", "data/x.sqlite"):
            self.assertEqual(pe.classify(path, rules)[0], "never", path)
        self.assertEqual(pe.classify("tools/new_tool.py", rules)[0], "allow")
        self.assertEqual(pe.classify("NEW-NOTES.md", rules)[0], "unlisted")
        # S11: a wildcard never exports a hidden copy; named hidden files still pass
        for hidden in ("agents/.CLAUDE.md", "tools/.backup.py", "web/.old.js",
                       "tools/export_public/.AGENTS.md", ".github/workflows/.x.yml"):  # fmt: skip
            self.assertEqual(pe.classify(hidden, rules)[0], "unlisted", hidden)
        for named in (".gitignore", ".github/workflows/ci.yml"):
            self.assertEqual(pe.classify(named, rules)[0], "allow", named)
        self.assertEqual(rules["licence_question"]["status"], "resolved")
        for held in ("tools/eval_control.jsonl", "tools/eval_control_review.json"):
            self.assertEqual(pe.classify(held, rules)[0], "held", held)
        for doc in ("ORZECZENIA.md", "SAOS.md", "AUDIT.md", "QUALITY.md"):
            self.assertEqual(pe.classify(doc, rules)[0], "held", doc)
        for doc in ("JUDGMENTS.md", "test_judgments_update.py"):
            self.assertEqual(pe.classify(doc, rules)[0], "allow", doc)
        for r in rules["required_files"]:
            self.assertEqual(pe.classify(r["path"], rules)[0], "allow", r)
            self.assertTrue((ROOT / r["path"]).is_file(), r)


if __name__ == "__main__":
    unittest.main()
