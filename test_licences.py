"""P05: licence and provenance notices travel with every package and every public tree.

Synthetic releases and a TEST signing key in temporary folders, as in test_packages.py.
A package is unpacked the way a user would after downloading it anywhere (plain tar
extraction), then checked for LICENSES/ and installed from the unpacked folder.
"""

import hashlib
import importlib.util
import json
import shutil
import tarfile
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519

import test_packages as tp
from test_interfaces import make_release
from tools import packages as pk
from tools import project
from tools import public_export as pe

ROOT = Path(__file__).resolve().parent
SEMANTIC = all(
    importlib.util.find_spec(m) for m in ("numpy", "onnxruntime", "tokenizers")
)
FIX = {}
COMMON = {"LICENSES/NOTICE": "NOTICE", "LICENSES/SOURCES.md": "SOURCES.md"}
EXTRA = {
    "code": {"LICENSES/LICENSE": "LICENSE"},
    "model": {"LICENSES/Apache-2.0.txt": "licenses/Apache-2.0.txt"},
}
STATUS = {
    "code": "verified",
    "acts": "cc_by_4_0",
    "lookup": "cc_by_4_0",
    "history": "cc_by_4_0",
    "vectors": "cc_by_4_0",
    "findings": "cc_by_4_0",
    "model": "local_only",
}
CC_BY = {"acts", "lookup", "history", "vectors", "findings"}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    FIX["tmp"] = tmp
    base = Path(tmp.name)
    FIX["release"] = base / "src" / "r1"
    make_release(FIX["release"])
    FIX["key"] = ed25519.Ed25519PrivateKey.generate()  # TEST key, this run only
    FIX["key_pem"] = base / "TEST-ONLY.pem"
    FIX["key_pem"].write_bytes(tp.pem(FIX["key"]))
    FIX["trust"] = tp.trust_for(FIX["key"])


def tearDownModule():
    FIX["tmp"].cleanup()


class Notices(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def build(self, component, release=None, fmt="tar", **kw):
        out = self.tmp / f"{component}.{fmt}"
        pk.build(
            release or FIX["release"],
            component,
            out,
            "v1",
            sign_key=FIX["key_pem"],
            fmt=fmt,
            created="2026-12-16T00:00:00Z",
            **kw,
        )
        return out

    def unpack(self, archive):
        """What a user gets after downloading the archive and running tar -x."""
        folder = self.tmp / (archive.name + "-unpacked")
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
        return folder

    def assert_notices(self, folder, component):
        manifest = json.loads((folder / pk.MANIFEST).read_text(encoding="utf-8"))
        want = (
            {f"LICENSES/{component}.md"} | set(COMMON) | set(EXTRA.get(component, {}))
        )
        self.assertEqual({n["path"] for n in manifest["notices"]}, want)
        self.assertEqual(manifest["licence_status"], STATUS[component])
        self.assertTrue(manifest["licence"])
        self.assertTrue(manifest["provenance"])
        cfg = project.load()
        if component in CC_BY:  # P05: attribution comes from tools/project.json only
            self.assertEqual(manifest["attribution"], project.attribution(cfg))
            self.assertEqual(manifest["licence_id"], "CC-BY-4.0")
            self.assertEqual(
                manifest["licence_url"], "https://creativecommons.org/licenses/by/4.0/"
            )
            self.assertIn("teksty aktów normatywnych", manifest["licence_scope"])
            self.assertIn("CC BY 4.0", manifest["licence"])
        else:
            self.assertNotIn("attribution", manifest)
        for n in manifest["notices"]:
            data = (folder / n["path"]).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), n["sha256"], n["path"])
        for inside, repo in {**COMMON, **EXTRA.get(component, {})}.items():
            self.assertEqual(
                (folder / inside).read_bytes(), (ROOT / repo).read_bytes(), inside
            )
        own = (folder / f"LICENSES/{component}.md").read_text(encoding="utf-8")
        head = own.split("\n\n\n", 1)[0]
        self.assertIn("wersja (version): v1", head)
        self.assertIn("zbudowano (built): 2026-12-16T00:00:00Z", head)
        self.assertIn(f"licence_status: {STATUS[component]}", head)
        template = (ROOT / "licenses" / f"{component}.md").read_text(encoding="utf-8")
        self.assertTrue(own.endswith(template))
        if component in CC_BY:
            self.assertIn(f"oznaczenie (attribution): {project.attribution(cfg)}", head)
            for need in (
                "Creative Commons Uznanie autorstwa 4.0",
                "https://creativecommons.org/licenses/by/4.0/",
                "https://creativecommons.org/licenses/by/4.0/deed.pl",
                project.attribution(cfg),
                "Zmiany",
                "Bez dodatkowych ograniczeń",
                "teksty aktów normatywnych nie są przedmiotem prawa autorskiego",
            ):
                self.assertIn(need, own, need)
        self.assertFalse(
            any(p.name in ("LICENSES",) for p in (folder / pk.PAYLOAD).rglob("*")),
            "notices never sit inside the payload",
        )
        return manifest

    def test_acts_and_history_after_unpacking_and_install(self):
        for component in ("acts", "history"):
            with self.subTest(component):
                archive = self.build(component)
                folder = self.unpack(archive)
                manifest = self.assert_notices(folder, component)
                self.assertIn("art. 4", manifest["licence"])
        target = self.tmp / "dane"
        report = pk.install(self.unpack(self.build("acts", fmt="tar.gz")), target,
                            FIX["trust"])  # fmt: skip
        stored = Path(report["dir"])
        self.assert_notices(stored, "acts")
        composed = Path(report["active"])  # the release CLI, web and MCP open
        for name in ("acts.md", "NOTICE", "SOURCES.md"):
            self.assertTrue((composed / "LICENSES/acts" / name).is_file(), name)

    def test_code_package_carries_mit_and_the_sample_licence(self):
        if not (ROOT / ".git").exists():
            self.skipTest("the code package is built from a git checkout (ZIP install)")
        folder = self.unpack(self.build("code", release=ROOT))
        self.assert_notices(folder, "code")
        payload = folder / pk.PAYLOAD
        self.assertEqual(
            (payload / "sample/SOURCE-LICENSE").read_bytes(),
            (ROOT / "sample/SOURCE-LICENSE").read_bytes(),
        )
        self.assertTrue((payload / "sample/README.md").is_file())

    def test_tampered_missing_or_extra_notice_is_refused(self):
        folder = self.tmp / "dir"
        pk.build(FIX["release"], "acts", folder, "v1", sign_key=FIX["key_pem"],
                 fmt="dir")  # fmt: skip
        trust = FIX["trust"]
        for name, change in (
            (
                "edited",
                lambda d: (d / "LICENSES/NOTICE").write_text("MIT covers all\n"),
            ),
            ("missing", lambda d: (d / "LICENSES/SOURCES.md").unlink()),
            ("extra", lambda d: (d / "LICENSES/EXTRA.txt").write_text("x")),
        ):
            with self.subTest(name):
                copy = self.tmp / f"dir-{name}"
                shutil.copytree(folder, copy)
                change(copy)
                with self.assertRaises(pk.Refused):
                    pk.install(copy, self.tmp / f"t-{name}", trust)
        # A manifest without notices is refused even when properly signed.
        m = json.loads((folder / pk.MANIFEST).read_text(encoding="utf-8"))
        m.pop("notices")
        raw = json.dumps(m).encode()
        (folder / pk.MANIFEST).write_bytes(raw)
        (folder / pk.SIGNATURE).write_bytes(pk.sign(raw, FIX["key"]))
        with self.assertRaisesRegex(pk.Refused, "licence notices"):
            pk.install(folder, self.tmp / "t-none", trust)

    def test_every_component_has_a_template_and_a_status(self):
        cat = json.loads(pk.CATALOGUE.read_text(encoding="utf-8"))["components"]
        for component in pk.COMPONENTS:
            self.assertTrue((ROOT / "licenses" / f"{component}.md").is_file())
            for rel in pk.NOTICE_FILES[component]:
                self.assertTrue((ROOT / rel).is_file(), rel)
            if component != "code":
                self.assertEqual(cat[component]["licence_status"], STATUS[component])

    def test_notices_render_from_the_config_at_build_time(self):
        # A stale block in the working copy never reaches a package.
        cfg = project.load()
        files = dict(pk.notice_files("findings", "v1", "t", {}, "cc_by_4_0"))
        stale = (ROOT / "NOTICE").read_text(encoding="utf-8")
        self.assertEqual(files["LICENSES/NOTICE"].decode(), project.render(stale, cfg))
        self.assertIn(project.attribution(cfg), files["LICENSES/NOTICE"].decode())
        self.assertIn(project.attribution(cfg), files["LICENSES/findings.md"].decode())
        model = dict(pk.notice_files("model", "v1", "t", {}, "local_only"))
        self.assertNotIn(
            "oznaczenie (attribution)", model["LICENSES/model.md"].decode()
        )
        self.assertEqual(
            model["LICENSES/Apache-2.0.txt"],
            (ROOT / "licenses/Apache-2.0.txt").read_bytes(),
        )

    @unittest.skipUnless(SEMANTIC, "needs the semantic extra (numpy, tokenizers)")
    def test_model_and_vectors_packages(self):
        from test_vecstore import FakeEmbedder
        from tools import vecstore, verify_model

        self.release = self.tmp / "with-vectors"
        shutil.copytree(FIX["release"], self.release)
        model = tp.TestEmbeddings.make_model(self, "a", b"weights-a")
        vecstore.build(
            self.release,
            verify_model.manifest_for(model),
            model / "tokenizer.json",
            FakeEmbedder(),
            log=lambda *a, **k: None,
        )
        for component in ("model", "vectors"):
            with self.subTest(component):
                folder = self.unpack(
                    self.build(component, release=self.release, model=model)
                )
                self.assert_notices(folder, component)
        apache = (self.tmp / "model.tar-unpacked/LICENSES/Apache-2.0.txt").read_text()
        self.assertIn("Apache License", apache)
        self.assertIn("Version 2.0, January 2004", apache)


class ProjectConfig(unittest.TestCase):
    """tools/project.json is the one place for the name, author and attribution address."""

    def test_repository_blocks_match_the_config(self):
        self.assertEqual(project.check(), [])
        cfg = project.load()
        for rel in ("NOTICE", "README.md", "SOURCES.md", "licenses/findings.md"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn(project.attribution(cfg), text, rel)

    def test_catalogue_uses_the_decision_and_holds_no_attribution(self):
        cfg = project.load()
        cat = json.loads(pk.CATALOGUE.read_text(encoding="utf-8"))["components"]
        for component in CC_BY:
            self.assertEqual(
                cat[component]["licence_status"], cfg["data_licence"]["status"]
            )
            self.assertIn(cfg["data_licence"]["scope"], cat[component]["licence"])
        raw = pk.CATALOGUE.read_text(encoding="utf-8")
        self.assertNotIn(cfg["author"], raw)  # only via the manifest field
        self.assertNotIn(cfg["repository_url"], raw)

    def test_every_occurrence_of_the_attribution_sits_in_a_generated_block(self):
        cfg = project.load()
        rules = project.scanner_rules(cfg)
        allow = pe.load_allowlist(pe.ALLOWLIST)
        files, _ = pe.candidates(ROOT)
        for rel in files:  # every file the public tree would carry
            p = ROOT / rel
            if rel == project.CONFIG or pe.classify(rel, allow)[0] != "allow":
                continue
            if not p.is_file() or p.is_symlink():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            for start, end in reversed(project.valid_blocks(text, cfg)):
                text = text[:start] + text[end:]
            for marker in rules["markers"]:
                self.assertNotIn(marker.casefold(), text.casefold(), rel)

    def test_rename_is_one_edit_and_sync(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for rel in [project.CONFIG, *project.GENERATED]:
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, tmp / rel)
        old = project.load(tmp)
        cfg = json.loads((tmp / project.CONFIG).read_text(encoding="utf-8"))
        cfg.update(name="NowaNazwa", repository_url="https://example.org/nowa/nazwa")
        (tmp / project.CONFIG).write_text(json.dumps(cfg), encoding="utf-8")
        stale = project.check(tmp)
        self.assertEqual({p["path"] for p in stale}, set(project.GENERATED))
        self.assertEqual({p["problem"] for p in stale}, {"stale"})
        result = project.sync(tmp)
        self.assertEqual(result["problems"], [])
        self.assertEqual(sorted(result["changed"]), sorted(project.GENERATED))
        for rel in project.GENERATED:
            text = (tmp / rel).read_text(encoding="utf-8")
            self.assertNotIn(old["repository_url"], text, rel)
            self.assertIn("NowaNazwa, ", text, rel)
            self.assertIn("https://example.org/nowa/nazwa", text, rel)

    def test_config_refuses_paths_and_e_mail_addresses(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "tools").mkdir()
        good = json.loads((ROOT / project.CONFIG).read_text(encoding="utf-8"))
        for key, value in (
            ("author", "x" + "@" + "example.org"),
            ("repository_url", "https://example.org/ho" + "me/x\nb"),
            ("repository_url", "http://example.org/a/b"),
            ("author", "/home/" + "someone"),
            ("name", ""),
        ):
            with self.subTest(key=key, value=value):
                bad = dict(good, **{key: value})
                (tmp / project.CONFIG).write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(project.ProjectError):
                    project.load(tmp)


if __name__ == "__main__":
    unittest.main()
