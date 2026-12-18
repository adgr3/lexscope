"""Lite acts release lexscope-lite-1 (tools/lite.py, PACKAGES.md): one copy of the text,
identity of the current release only, FTS5 rebuilt locally on install."""

import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from test_interfaces import ACTS2, make_release
from tools import lite
from tools import packages as pk
from tools.explorer import Explorer


class Lite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.r1, cls.r2 = base / "r1", base / "r2"
        with contextlib.redirect_stdout(io.StringIO()):
            make_release(cls.r1)
            make_release(cls.r2, ACTS2, previous=cls.r1)
        cls.lite = base / "lite"
        cls.manifest = lite.build(cls.r2, cls.lite)
        key = ed25519.Ed25519PrivateKey.generate()  # TEST key, temp dir only
        cls.pem = base / "TEST-ONLY.pem"
        cls.pem.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        raw = pk.public_bytes(key)
        cls.trust = pk.Trust(
            {pk.key_id(raw): {"key": raw, "name": "t", "dev": True}}, dev=True
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_one_copy_of_text_and_same_content(self):
        report = lite.check(self.r2, self.lite)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["units"]["source"], report["units"]["lite"])
        self.assertEqual(report["acts"]["source"], report["acts"]["lite"])
        with closing(sqlite3.connect(self.lite / "acts.sqlite")) as db:
            tables = {
                n
                for (n,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            meta = dict(db.execute("SELECT key, value FROM meta"))
        self.assertEqual(tables, {"acts", "meta"})  # no second copy of the text
        self.assertEqual(meta["format"], lite.FORMAT)
        self.assertFalse((self.lite / "lookup.sqlite").exists())
        # units.sqlite is the release's file, byte for byte.
        self.assertEqual(
            lite.sha_file(self.lite / "units.sqlite"),
            lite.sha_file(self.r2 / "units.sqlite"),
        )

    def test_identity_keeps_current_ids_and_drops_earlier_releases(self):
        with (
            closing(sqlite3.connect(self.r2 / "identity.sqlite")) as a,
            closing(sqlite3.connect(self.lite / "identity.sqlite")) as b,
        ):
            rel = dict(b.execute("SELECT key, value FROM meta"))["release"]
            self.assertEqual(
                {
                    r
                    for (r,) in b.execute(
                        "SELECT DISTINCT release FROM release_revisions"
                    )
                },
                {rel},
            )
            self.assertLessEqual(
                b.execute("SELECT count(*) FROM unit_revisions").fetchone()[0],
                a.execute("SELECT count(*) FROM unit_revisions").fetchone()[0],
            )

    def test_changed_text_is_detected(self):
        with tempfile.TemporaryDirectory() as t:
            copy = Path(t) / "lite"
            copy.mkdir()
            for f in self.lite.iterdir():
                (copy / f.name).write_bytes(f.read_bytes())
            with closing(sqlite3.connect(copy / "units.sqlite")) as db:
                db.execute("UPDATE units SET body = body || ' ' WHERE rowid = 1")
                db.commit()
            report = lite.check(self.r2, copy)
            self.assertFalse(report["ok"])
            self.assertIn("units differ", report["problems"])

    def test_existing_output_is_refused(self):
        with self.assertRaises(lite.LiteError):
            lite.build(self.r2, self.lite)

    def test_install_builds_search_index_locally_and_reads_without_extras(self):
        with tempfile.TemporaryDirectory() as t:
            pkg = Path(t) / "acts.tar.xz"
            pk.build(self.lite, "acts", pkg, "1", sign_key=self.pem, fmt="tar.xz")
            p = pk.inspect(pkg, self.trust)
            try:
                shipped = {f["path"] for f in p.manifest["files"]}
            finally:
                p.close()
            self.assertNotIn("lookup.sqlite", shipped)
            self.assertNotIn("references.sqlite", shipped)
            self.assertIn("identity.sqlite", shipped)
            target = Path(t) / "user"
            pk.install(pkg, target, self.trust)
            from tools import pipeline

            active = pipeline.active(target / "releases" / "ACTIVE")
            self.assertTrue((active / "lookup.sqlite").is_file())
            app = Explorer(active)
            hits = app.find("trener kadry licencję", 5, "text")["results"]
            self.assertTrue(hits)
            self.assertTrue(
                all(h["unit_id"] for h in hits)
            )  # stable IDs without history
            unit = app.unit(hits[0]["unit_id"])
            self.assertTrue(unit["body"])
            self.assertTrue(unit["url"].startswith("https://eli.gov.pl/eli/"))
            with self.assertRaisesRegex(ValueError, "optional history package"):
                app.references(hits[0]["unit_id"])
            # A second composition (e.g. with findings) reuses the same local index.
            local = (
                target
                / json.loads((active / pk.COMPOSED).read_text())["components"]["acts"][
                    "dir"
                ]
            )
            self.assertTrue((local / pk.LOCAL / "lookup.sqlite").is_file())
            self.assertFalse(list((local / pk.LOCAL).glob(".build-*")))
            # MCP over stdio on the lite release: same answers, page tools unavailable.
            import asyncio

            from test_mcp import Session

            async def mcp():
                async with Session(self, ["--release", str(active), "mcp"]) as s:
                    found = await s.call(
                        "find_units", query="trener kadry licencję", mode="text"
                    )
                    self.assertTrue(found["results"])
                    uid = found["results"][0]["unit_id"]
                    got = await s.call("get_unit", unit_id=uid)
                    self.assertEqual(got["unit_id"], uid)
                    await s.error("search_law", "unavailable", query="sport")
                    await s.error("unit_references", unit_id=uid)

            asyncio.run(mcp())


if __name__ == "__main__":
    unittest.main()
