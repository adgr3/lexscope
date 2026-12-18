"""Prebuilt text index as a separately signed package (B03, PACKAGES.md).

Synthetic releases and TEST keys in temporary directories only."""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_interfaces import ACTS2, make_release
from test_release_dist import _key
from test_setup_plan import run
from tools import packages as pk
from tools import pipeline, retrieval
from tools import release_dist as rd

FIX = {}
V = "0.1.0-beta.2"


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    r1, r2 = base / "src" / "r1", base / "src" / "r2"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(r1)
        make_release(r2, ACTS2, previous=r1)
    keys = base / "keys"
    keys.mkdir()
    key, key_path = _key(keys, "release")
    _other, other_path = _key(keys, "other")
    FIX.update(r1=r1, r2=r2, key_path=key_path, other_path=other_path)
    FIX["hex"] = pk.public_bytes(key).hex()
    rel = base / "rel"
    rel.mkdir()
    for comp in ("acts", "lookup"):
        pk.build(r1, comp, rel / f"lexscope-{comp}-{V}.tar", V, sign_key=key_path)
    rd.build_manifest(rel, V, key_path, rel)
    old = base / "old"  # beta.1 layout: acts only
    old.mkdir()
    shutil.copy(rel / f"lexscope-acts-{V}.tar", old / "lexscope-acts-0.1.0-beta.1.tar")
    rd.build_manifest(old, "0.1.0-beta.1", key_path, old)
    FIX.update(rel=rel, old=old)


def tearDownModule():
    FIX["tmp"].cleanup()


class Lookup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.tmp / "dane użytkownika"
        self.trust = pk.Trust.from_config(True, [FIX["hex"]])

    def setup(self, *flags, folder=None):
        argv = ["setup", "--target", str(self.target), "--profile", "manual"]
        argv += ["--component", "acts", "--package-dir", str(folder or FIX["rel"])]
        argv += [*flags, "--dev", "--dev-trust-key", FIX["hex"]]
        code, out, err = run([*argv, "--non-interactive", "--json"])
        return code, json.loads(out), err

    def active(self):
        return pipeline.active(self.target / "releases" / "ACTIVE")

    def test_manifest_binds_both_databases_and_the_format(self):
        pkg = pk.inspect(FIX["rel"] / f"lexscope-lookup-{V}.tar", self.trust)
        pkg.close()
        compat = pkg.manifest["compat"]
        self.assertEqual(
            compat["requires"]["acts"],
            {
                "units.sqlite": pk.sha_file(FIX["r1"] / "units.sqlite"),
                "acts.sqlite": pk.sha_file(FIX["r1"] / "acts.sqlite"),
            },
        )
        self.assertEqual(compat["lookup"]["format"], retrieval.LOOKUP_FORMAT)
        # a lookup.sqlite of other acts is never packaged
        mixed = self.tmp / "mixed"
        shutil.copytree(FIX["r1"], mixed)
        shutil.copy(FIX["r2"] / "lookup.sqlite", mixed / "lookup.sqlite")
        with self.assertRaisesRegex(pk.PackageError, "other units.sqlite"):
            pk.build(mixed, "lookup", self.tmp / "x.tar", V, sign_key=FIX["key_path"])

    def test_prebuilt_is_linked_and_answers_like_a_local_index(self):
        with patch.object(retrieval, "index", side_effect=AssertionError("built")):
            code, r, err = self.setup("--text-index", "prebuilt")
        self.assertEqual(code, 0, err)
        ids = [s["id"] for s in r["plan"]["steps"]]
        self.assertLess(ids.index("install_lookup"), ids.index("install_acts"))
        self.assertEqual(r["plan"]["text_index"]["resolved"], "prebuilt")
        active = self.active()
        self.assertIn("lookup", pk.composition(active))
        from tools.explorer import Explorer

        here, there = Explorer(active), Explorer(FIX["r1"])
        for q in ("sędzia sportowy", "sedzia", "wypowiedzenia umowy", "Rzeczpospolita"):
            for mode in ("text", "inflected"):
                a, b = here.find(q, 10, mode), there.find(q, 10, mode)
                self.assertEqual(
                    [x["id"] for x in a["results"]], [x["id"] for x in b["results"]]
                )
        self.assertEqual(
            [x["id"] for x in here.find("sędzia", 5, "text")["results"]],
            [x["id"] for x in here.find("sedzia", 5, "text")["results"]],
        )
        self.assertEqual(
            pk.lookup_problems(active / "lookup.sqlite", *self.digests()), []
        )

    def test_free_pages_are_refused(self):
        """B07: a lookup with free pages (stale bytes) never becomes a package."""
        import sqlite3

        copy = self.tmp / "lookup.sqlite"
        shutil.copy(FIX["r1"] / "lookup.sqlite", copy)
        with contextlib.closing(sqlite3.connect(copy)) as db:
            db.execute("CREATE TABLE pad(x)")
            db.executemany("INSERT INTO pad VALUES (?)", [("x" * 4000,)] * 50)
            db.commit()
            db.execute("DROP TABLE pad")
            db.commit()
        problems = pk.lookup_problems(copy, *self.digests())
        self.assertTrue(any("free pages" in p for p in problems), problems)

    def digests(self):
        return (
            pk.sha_file(FIX["r1"] / "units.sqlite"),
            pk.sha_file(FIX["r1"] / "acts.sqlite"),
        )

    def test_economy_default_builds_locally_without_embeddings(self):
        from tools import qwen

        with patch.object(qwen, "request", side_effect=AssertionError("model call")):
            code, r, err = self.setup()
        self.assertEqual(code, 0, err)
        self.assertEqual(r["plan"]["text_index"]["resolved"], "local")
        self.assertTrue(r["plan"]["text_index"]["available"])
        self.assertNotIn("install_lookup", [s["id"] for s in r["plan"]["steps"]])
        self.assertNotIn("lookup", pk.composition(self.active()))
        self.assertTrue((self.active() / "lookup.sqlite").is_file())

    def test_old_release_without_lookup_still_installs(self):
        code, r, err = self.setup("--text-index", "prebuilt", folder=FIX["old"])
        self.assertEqual(code, 0, err)
        self.assertIn("text_index_local", [w["code"] for w in r["plan"]["warnings"]])
        self.assertTrue((self.active() / "lookup.sqlite").is_file())

    def test_damaged_or_foreign_lookup_activates_nothing(self):
        bad = self.tmp / "bad"
        shutil.copytree(FIX["rel"], bad)
        tar = bad / f"lexscope-lookup-{V}.tar"
        data = bytearray(tar.read_bytes())
        data[len(data) // 2] ^= 0xFF
        tar.write_bytes(bytes(data))
        code, r, _ = self.setup("--text-index", "prebuilt", folder=bad)
        self.assertEqual(code, 5)
        self.assertIn("SHA-256", r["error"]["message"])
        self.assertIsNone(self.active())
        # signed by an unknown key: refused before staging, the active set stays
        self.assertEqual(self.setup()[0], 0)
        before = self.active()
        other = self.tmp / "other.tar"
        pk.build(FIX["r1"], "lookup", other, V, sign_key=FIX["other_path"])
        with self.assertRaisesRegex(pk.Refused, "untrusted key"):
            pk.install(other, self.target, self.trust)
        self.assertEqual(self.active(), before)
        # a lookup of other acts is only stored; the local index stays active
        foreign = self.tmp / "foreign.tar"
        pk.build(FIX["r2"], "lookup", foreign, V, sign_key=FIX["key_path"])
        rep = pk.install(foreign, self.target, self.trust)
        self.assertFalse(rep["activated"])
        self.assertEqual(self.active(), before)
        self.assertNotIn("lookup", pk.composition(before))

    def test_stored_prebuilt_is_picked_when_its_acts_arrive(self):
        pk.install(FIX["rel"] / f"lexscope-lookup-{V}.tar", self.target, self.trust)
        self.assertIsNone(self.active())  # no acts yet: stored only
        with patch.object(retrieval, "index", side_effect=AssertionError("built")):
            pk.install(FIX["rel"] / f"lexscope-acts-{V}.tar", self.target, self.trust)
        self.assertIn("lookup", pk.composition(self.active()))


if __name__ == "__main__":
    unittest.main()
