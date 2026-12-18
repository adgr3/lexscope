"""N09: index, vectors and search over the user's own judgment directories.

Everything is fictitious and generated here: invented courts (Zmyślonów, Bajków),
signatures marked FIKC, invented texts. Sources are written through N08 (synthetic Parquet
and a local fake SAOS server on 127.0.0.1). Vectors use a word-level tokenizer and the
deterministic fake embedder of test_vecstore; the real local model is only used by an
optional CPU test that skips when the model folder is absent.
"""

import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HAS_ARROW = importlib.util.find_spec("pyarrow") is not None
HAS_SEMANTIC = all(
    importlib.util.find_spec(m) for m in ("numpy", "tokenizers", "onnxruntime")
)
MODEL = ROOT / "data" / "models" / "mmlw"
SID = "juddges-pl-nsa"

SENTENCJA = "WYROK\nSąd Rejonowy w Zmyślonowie zasądza fikcyjnie kwotę zapłaty.\n"
UZASADNIENIE = (
    "UZASADNIENIE\nSąd zważył fikcyjnie, że pracodawca naruszył art. 52 § 1 pkt 1 k.p. "
    "oraz art. 39 ustawy z dnia 25 czerwca 2010 r. o sporcie "
    "(Dz. U. z 2023 r. poz. 2048)."
)


def rows(changed=False, without=()):
    """Fictitious Parquet rows; P1 and P2 share a signature in two different courts."""
    day = datetime.datetime(2024, 5, 2)
    out = [
        ("P1", "FIKC I C 7/24", "Sąd Rejonowy w Zmyślonowie", "Wyrok",
         SENTENCJA + (UZASADNIENIE + " Zmienione zdanie." if changed else UZASADNIENIE)),
        ("P2", "FIKC I C 7/24", "Sąd Rejonowy w Bajkowie", "Postanowienie",
         "POSTANOWIENIE\nSąd Rejonowy w Bajkowie odrzuca fikcyjny pozew o zapłatę."),
        ("P3", "II SA/Fk 3/24", "WSA w Zmyślonowie", "Uzasadnienie",
         "Fikcyjne uzasadnienie dotyczące podatku od nieruchomości w Zmyślonowie."),
        ("P4", "II SA/Fk 4/24", "WSA w Bajkowie", None,
         "Fikcyjny dokument bez rodzaju o opłacie targowej i art. 7 k.p.a."),
        ("P5", "II SA/Fk 5/24", "WSA w Bajkowie", "Wyrok",
         "Fikcyjny wyrok jednorazowy o kolejce linowej na Bajkowskim wzgórzu."),
        ("P6", "II SA/Fk 6/24", "WSA w Zmyślonowie", "Wyrok",
         "Fikcyjny wyrok o opłacie adiacenckiej w Zmyślonowie i art. 52 k.p."),
    ]  # fmt: skip
    return [
        {
            "judgment_id": i,
            "docket_number": sig,
            "judgment_date": day,
            "court_name": court,
            "judgment_type": kind,
            "full_text": text,
        }
        for i, sig, court, kind, text in out
        if i not in without
    ]


def write_parquet(path, data):
    import pyarrow as pa
    import pyarrow.parquet as pq

    pq.write_table(pa.Table.from_pylist(data), path)
    return path


def tokenizer_for(path, texts):
    """Word-level tokenizer whose vocabulary covers the fixture texts (no [UNK] clashes)."""
    from tokenizers import Tokenizer, models, pre_tokenizers

    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "[UNK]": 3}
    for t in texts:
        for w in t.split():
            vocab.setdefault(w, len(vocab))
    tok = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tok.save(str(path))
    return path


def tree_hash(root):
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode() + p.read_bytes())
    return h.hexdigest()


FIX = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    FIX.update(tmp=tmp, root=root)
    if HAS_ARROW:
        import test_judgment_links as tjl

        with contextlib.redirect_stdout(io.StringIO()):
            tjl.make_release(root / "release")
        FIX["release"] = root / "release"


def tearDownModule():
    FIX["tmp"].cleanup()


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class Base(unittest.TestCase):
    def setUp(self):
        from tools import judgment_sources as js

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.target = self.tmp / "moje orzeczenia ł"
        self.js = js
        self.sync(rows())

    def sync(self, data, name="a.parquet"):
        f = write_parquet(self.tmp / name, data)
        result, code = self.js.sync(
            SID, self.target, parquet=[f], accept_unverified_terms=SID
        )
        self.assertEqual(code, "ok")
        return result

    def build(self, **kw):
        from tools import user_judgments as uj

        return uj.build(self.target, **kw)

    def meta(self):
        return sqlite3.connect(self.target / "_index" / "meta.sqlite")

    def ids(self):
        with self.meta() as db:
            return dict(db.execute("SELECT source_id,id FROM entries"))


class IndexTests(Base):
    def test_identical_signatures_of_two_courts_stay_two_results(self):
        from tools import user_judgments as uj

        self.build()
        r = uj.search(self.target, "FIKC I C 7/24")
        self.assertEqual(r["match"], "signature")
        got = {(x["judgment_id"], x["court"]) for x in r["results"]}
        self.assertEqual(
            got,
            {
                ("judgment:juddges-pl-nsa:P1", "Sąd Rejonowy w Zmyślonowie"),
                ("judgment:juddges-pl-nsa:P2", "Sąd Rejonowy w Bajkowie"),
            },
        )
        words = uj.search(self.target, "fikcyjnie OR fikcyjny pozew")
        self.assertGreaterEqual(words["total"], 1)

    def test_document_and_section_kinds_never_guessed(self):
        from tools import user_judgments as uj

        self.build()
        kinds = {
            sid: uj.read(self.target, f"judgment:{SID}:{sid}")
            for sid in ("P1", "P2", "P3", "P4")
        }
        self.assertEqual(kinds["P1"]["kind_norm"], "wyrok")
        self.assertEqual(
            [s["kind"] for s in kinds["P1"]["sections"]], ["sentencja", "uzasadnienie"]
        )
        self.assertEqual(kinds["P1"]["section_rule"], "heading")
        self.assertEqual(kinds["P2"]["kind_norm"], "postanowienie")
        self.assertEqual([s["kind"] for s in kinds["P2"]["sections"]], ["unknown"])
        self.assertEqual(kinds["P3"]["kind_norm"], "uzasadnienie")
        self.assertEqual(kinds["P3"]["section_rule"], "document_kind")
        self.assertEqual(kinds["P4"]["kind_norm"], "unknown")
        self.assertEqual(kinds["P4"]["section_rule"], "none")
        body = kinds["P1"]["body"]
        start = kinds["P1"]["sections"][1]["start"]
        self.assertTrue(body[start:].startswith("UZASADNIENIE"))
        filt = uj.search(self.target, "fikcyjny", kind="postanowienie")
        self.assertEqual([x["source_id"] for x in filt["results"]], ["P2"])
        self.assertEqual(
            uj.search(self.target, "fikcyjny", source=SID)["total"],
            uj.search(self.target, "fikcyjny")["total"],
        )

    def test_update_of_one_document_touches_only_its_rows(self):
        from tools import user_judgments as uj

        first = self.build(release=FIX["release"])
        self.assertEqual(first["last_run"]["counts"]["added"], 6)
        ids = self.ids()
        with sqlite3.connect(self.target / "_index" / "links.sqlite") as db:
            before = db.execute(
                "SELECT id,judgment FROM links WHERE judgment<>? ORDER BY id",
                (ids["P1"],),
            ).fetchall()
        self.sync(rows(changed=True), "b.parquet")
        second = self.build()  # the release is remembered in the manifest
        c = second["last_run"]["counts"]
        self.assertEqual((c["updated"], c["unchanged"], c["added"]), (1, 5, 0))
        self.assertEqual((c["fts_rows_written"], c["fts_rows_deleted"]), (1, 1))
        self.assertEqual(c["links_for_unchanged"], 0)
        self.assertEqual(self.ids(), ids)  # stable numbers
        with sqlite3.connect(self.target / "_index" / "links.sqlite") as db:
            after = db.execute(
                "SELECT id,judgment FROM links WHERE judgment<>? ORDER BY id",
                (ids["P1"],),
            ).fetchall()
        self.assertEqual(before, after)
        self.assertEqual(uj.search(self.target, '"zmienione zdanie"')["total"], 1)
        third = self.build()
        self.assertEqual(third["last_run"]["counts"]["unchanged"], 6)
        self.assertEqual(third["last_run"]["counts"]["fts_rows_written"], 0)

    def test_resume_after_interruption(self):
        from tools import user_judgments as uj

        def boom(n):
            if n == 3:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.build(batch=2, fault=boom)
        manifest = json.loads((self.target / "_index/manifest.json").read_text())
        self.assertFalse(manifest["complete"])
        with self.assertRaisesRegex(uj.Refused, "niedokończony"):
            uj.search(self.target, "fikcyjny")
        self.assertEqual(len(self.ids()), 2)  # the first batch was committed
        done = self.build(batch=2)
        c = done["last_run"]["counts"]
        self.assertEqual((c["unchanged"], c["added"]), (2, 4))
        with self.meta() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM docs").fetchone()[0], 6)
        self.assertEqual(uj.search(self.target, "fikcyjny")["total"], 4)

    def test_deletion_leaves_fts_meta_and_links(self):
        from tools import user_judgments as uj

        self.build(release=FIX["release"])
        rid = self.ids()["P6"]
        self.assertEqual(uj.search(self.target, "adiacenckiej")["total"], 1)
        res = self.sync(rows(without=("P6",)), "c.parquet")  # N08 tombstones P6
        self.assertEqual(res["deletions"]["tombstoned"], 1)
        m = self.build()
        c = m["last_run"]["counts"]
        self.assertEqual((c["removed_tombstone"], c["fts_rows_deleted"]), (1, 1))
        self.assertGreater(c["links_deleted"], 0)
        self.assertEqual(uj.search(self.target, "adiacenckiej")["total"], 0)
        with self.meta() as db:
            for table in ("docs", "sigs"):
                self.assertEqual(
                    db.execute(
                        f"SELECT count(*) FROM {table} WHERE id=?", (rid,)
                    ).fetchone()[0],
                    0,
                )
            self.assertEqual(
                db.execute("SELECT reason FROM removals WHERE id=?", (rid,)).fetchone(),
                ("tombstone",),
            )
        with sqlite3.connect(self.target / "_index" / "links.sqlite") as db:
            for sql in (
                "SELECT count(*) FROM links WHERE judgment=?",
                "SELECT count(*) FROM judgments WHERE id=?",
            ):
                self.assertEqual(db.execute(sql, (rid,)).fetchone()[0], 0)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            uj.read(self.target, f"judgment:{SID}:P6")
        # a whole source directory removed by the user
        shutil.rmtree(self.target / SID)
        with self.assertRaises(uj.NotInstalled):
            self.build()

    def test_links_show_confidence_and_version_caveats(self):
        from tools import user_judgments as uj

        release = FIX["release"]
        before = tree_hash(release)
        self.build(release=release)
        self.assertEqual(tree_hash(release), before)  # the acts release is untouched
        got = uj.provisions(self.target, f"judgment:{SID}:P1")
        self.assertTrue(got["processed"])
        self.assertEqual(got["judgment"]["judgment_id"], f"judgment:{SID}:P1")
        art52 = next(x for x in got["links"] if x["target_eli"] == "DU/1974/141")
        self.assertEqual(art52["status"], "resolved")
        self.assertEqual(art52["target_unit_id"], "DU/1974/141:art-52")
        self.assertIsInstance(art52["confidence"], float)
        self.assertIn(art52["grade"], ("high", "medium", "low"))
        self.assertEqual(art52["version"]["judgment_date"], "2024-05-02")
        sport = next(x for x in got["links"] if x["target_eli"] == "DU/2010/857")
        self.assertIn("target_version_differs", sport["flags"])  # amended original
        self.assertLess(sport["confidence"], 1.0)
        self.assertIn("Sąd stosuje", got["note"])
        cited = uj.cited_by(self.target, "DU/1974/141:art-52")
        self.assertEqual(
            {r["judgment_id"] for r in cited["results"]},
            {f"judgment:{SID}:P1", f"judgment:{SID}:P6"},
        )
        page = uj.read(self.target, f"judgment:{SID}:P1")
        self.assertEqual(page["provisions"]["total"], got["total"])
        files = {p.name for p in (self.target / "_index").iterdir()}
        self.assertLessEqual(
            {"manifest.json", "meta.sqlite", "fts", "links.sqlite"}, files
        )

    def test_estimate_states_its_basis_and_writes_nothing(self):
        from tools import user_judgments as uj

        before = sorted(p.name for p in self.target.iterdir())
        est = uj.estimate(self.target, sample=2)
        self.assertEqual(sorted(p.name for p in self.target.iterdir()), before)
        basis = est["index"]["basis"]
        self.assertEqual(basis["documents"], 2)
        self.assertGreater(basis["text_bytes"], 0)
        self.assertGreater(
            basis["bytes_on_disk"], basis["empty_index"]["bytes_on_disk"]
        )
        self.assertIn("text_bytes_total", est["index"]["method"])
        self.assertEqual(est["totals"]["documents"], 6)
        self.assertIsNotNone(est["index"]["estimate"]["bytes_on_disk"])
        self.assertIsNone(est["embed"]["estimate"]["seconds"])  # no model: unknown
        self.assertIn("embed: no model, no measurement", est["unknown"])
        self.assertTrue(est["disk"]["incomplete"])

    def test_cli_and_alias(self):
        from tools.user_judgments import rewrite_alias

        self.assertEqual(
            rewrite_alias(["index", "judgments", "--target", "X"]),
            ["judgments", "index", "--target", "X"],
        )
        self.assertEqual(
            rewrite_alias(["--db", "index", "embed", "judgments"]),
            ["--db", "index", "judgments", "embed"],
        )
        self.assertEqual(rewrite_alias(["index"]), ["index"])
        self.assertEqual(
            rewrite_alias(["find", "index", "judgments"]),
            ["find", "index", "judgments"],
        )

        def run(*args):
            p = subprocess.run(
                [sys.executable, str(ROOT / "lexscope.py"), *args],
                check=False,
                capture_output=True,
                text=True,
                cwd=self.tmp,
                stdin=subprocess.DEVNULL,
                timeout=120,
            )
            return p.returncode, json.loads(p.stdout)

        code, out = run("index", "judgments", "--target", str(self.target))
        self.assertEqual((code, out["complete"]), (0, True))
        code, out = run(
            "judgments", "search", "--target", str(self.target), "FIKC I C 7/24"
        )
        self.assertEqual((code, len(out["results"])), (0, 2))
        code, out = run(
            "judgments", "get", "--target", str(self.target), f"judgment:{SID}:P2"
        )
        self.assertEqual((code, out["kind_norm"]), (0, "postanowienie"))
        code, out = run(
            "judgments",
            "index",
            "--target",
            str(self.target),
            "--estimate",
            "--sample",
            "1",
        )
        self.assertEqual((code, out["index"]["basis"]["documents"]), (0, 1))
        code, out = run("judgments", "status", "--target", str(self.tmp / "brak"))
        self.assertEqual((code, out["installed"]), (0, False))
        code, out = run("judgments", "search", "--target", str(self.tmp / "brak"), "x")
        self.assertEqual((code, out["installed"]), (2, False))
        self.assertIn("nie jest zainstalowany", out["error"])
        code, out = run("judgments", "index", "--target", str(ROOT / "data/audit/x"))
        self.assertEqual(code, 2)  # shared stores are refused before anything is read


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class TwoSourcesTests(Base):
    def test_saos_and_parquet_shards_and_filters(self):
        import test_judgment_sources as tjs
        from tools import user_judgments as uj

        server = tjs.FakeServer(
            tjs.Script(
                {
                    0: [
                        tjs.item(1, case="FIKC I C 7/24", court="Sąd Rejonowy w Zmyślonowie"),
                        tjs.item(2, case="FIKC I C 7/24", court="Sąd Rejonowy w Kraińcu"),
                    ]
                }
            )
        )  # fmt: skip
        self.addCleanup(server.stop)
        sleeps = []
        self.js.sync(
            "saos", self.target, base_url=server.url, http=tjs.polite(sleeps),
            page_size=2, limit=10, accept_unverified_terms="saos",
        )  # fmt: skip
        m = self.build()
        self.assertEqual(m["by_source"], {"saos": 2, SID: 6})
        r = uj.search(self.target, "FIKC I C 7/24")
        self.assertEqual(len(r["results"]), 4)  # 2 sources x different courts
        self.assertEqual(len({x["judgment_id"] for x in r["results"]}), 4)
        only = uj.search(self.target, "FIKC I C 7/24", source="saos")
        self.assertEqual({x["source"] for x in only["results"]}, {"saos"})
        saos = uj.read(self.target, "judgment:saos:1")
        self.assertEqual(saos["kind_norm"], "wyrok")  # SENTENCE
        self.assertNotIn("<p>", saos["body"])


@unittest.skipUnless(HAS_ARROW and HAS_SEMANTIC, "needs the audit and semantic extras")
class VectorTests(Base):
    def setUp(self):
        super().setUp()
        from test_vecstore import FakeEmbedder, fake_manifest

        texts = [r["full_text"] for r in rows(changed=True)]
        texts += [r["docket_number"] + " " + r["court_name"] for r in rows()]
        texts += [
            "passage: wyrok postanowienie uzasadnienie sentencja Zmienione zdanie."
        ]
        self.tok = tokenizer_for(self.tmp / "tokenizer.json", texts)
        self.manifest = fake_manifest()
        self.Fake = FakeEmbedder
        self.build()

    def embed(self, enc=None, **kw):
        from tools import user_judgments as uj

        enc = enc or self.Fake()
        return uj.embed(self.target, self.manifest, self.tok, enc, **kw), enc

    def test_incremental_vectors_update_and_delete(self):
        import numpy as np

        from tools import user_judgments as uj

        tag, enc = self.embed()
        c = tag["last_run"]["counts"]
        self.assertEqual(c["documents_embedded"], 6)
        self.assertEqual(tag["chunks"], 7)  # P1 has two sections
        self.assertEqual(c["chunks_embedded"], len(set(enc.seqs)))
        # one document changes in its justification only
        self.sync(rows(changed=True), "b.parquet")
        self.build()
        tag, enc = self.embed()
        c = tag["last_run"]["counts"]
        self.assertEqual((c["documents_embedded"], c["documents_unchanged"]), (1, 5))
        self.assertEqual((c["chunks_reused"], c["chunks_embedded"]), (1, 1))
        self.assertEqual(c["vectors_removed"], 1)  # the old justification vector
        self.assertEqual(len(enc.seqs), 1)
        # deletion: tombstone -> index -> vectors
        self.sync(rows(changed=True, without=("P5",)), "c.parquet")
        self.build()
        rid = 5
        stale = uj.vector_search(self.target, self.manifest, self.Fake()([[0]])[0], 10)
        self.assertEqual(len(stale["results"]), 5)  # vectors older than the index
        self.assertIn("judgments embed", stale["notes"][0])
        tag, enc = self.embed()
        c = tag["last_run"]["counts"]
        self.assertEqual((c["documents_removed"], c["chunks_deleted"]), (1, 1))
        self.assertEqual(c["vectors_removed"], 1)
        self.assertEqual(enc.calls, 0)
        self.assertEqual(tag["vectors"], tag["chunks"])
        folder = self.target / "_index" / "vectors" / tag["space_name"]
        with sqlite3.connect(folder / "chunks.sqlite") as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM chunks WHERE doc=?", (rid,)
                ).fetchone()[0],
                0,
            )
        # semantic search finds a document by its own chunk vector; P5 is gone
        q = self.Fake()([[0]])[0]
        hits = uj.vector_search(self.target, self.manifest, q, limit=10)
        self.assertNotIn(
            f"judgment:{SID}:P5", [h["judgment_id"] for h in hits["results"]]
        )
        self.assertEqual(len(hits["results"]), 5)
        self.assertTrue(all(h["section"] for h in hits["results"]))
        self.assertTrue(np.isfinite([h["score"] for h in hits["results"]]).all())

    def test_embedding_resumes_from_the_journal(self):
        broken = self.Fake(fail_at=1)
        with self.assertRaises(RuntimeError):
            self.embed(broken, batch=2)
        done = len(broken.seqs)
        self.assertGreater(done, 0)
        tag, enc = self.embed(batch=2)
        c = tag["last_run"]["counts"]
        self.assertEqual(c["documents_embedded"], 6)
        self.assertEqual(c["chunks_embedded"], 7 - done)
        self.assertEqual(c["chunks_reused"], done)
        self.assertFalse(set(enc.seqs) & set(broken.seqs))

    def test_estimate_with_an_embedder(self):
        from tools import user_judgments as uj

        enc = self.Fake()
        enc.tokenizer = self.tok
        est = uj.estimate(self.target, 3, None, enc, self.manifest)
        self.assertEqual(est["embed"]["basis"]["documents"], 3)
        self.assertIsNotNone(est["embed"]["estimate"]["chunks"])
        self.assertFalse(est["disk"]["incomplete"])
        self.assertFalse((self.target / "_index" / "vectors").exists())


@unittest.skipUnless(
    HAS_ARROW and HAS_SEMANTIC and (MODEL / "encoder.onnx").is_file(),
    "optional: local model folder data/models/mmlw is absent",
)
class RealModelTests(Base):
    """Tiny CPU run with the local model (read-only, 7 chunks), when it is installed."""

    def test_cpu_embedding_and_query(self):
        from tools import user_judgments as uj

        self.build()
        enc = uj.OnnxEmbedder(MODEL)
        tag = uj.embed(self.target, enc.manifest, enc.tokenizer, enc)
        self.assertLessEqual(tag["chunks"], 50)
        hits = uj.vector_search(
            self.target, enc.manifest, enc.query("kolejka linowa na wzgórzu"), 3
        )
        self.assertEqual(hits["results"][0]["source_id"], "P5")


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class DetachedTests(unittest.IsolatedAsyncioTestCase):
    """Acts, findings and MCP keep working without the module, or after it is removed."""

    async def test_mcp_web_and_cli_without_the_module(self):
        from tools.explorer import Explorer
        from tools.mcp_tools import build_server
        from tools.viewer import Viewer

        release = FIX["release"]
        app = Explorer(release)
        with tempfile.TemporaryDirectory() as tmp:
            absent = Path(tmp) / "nie ma"
            server = build_server(
                release / "acts.sqlite", app=app, judgments_root=absent
            )
            names = {t.name for t in await server.list_tools()}
            self.assertLessEqual(
                {"find_units", "get_unit", "search_judgments", "get_judgment"}, names
            )
            res = await server.call_tool("search_judgments", {"query": "zapłata"})
            self.assertTrue(res.isError)
            err = res.structuredContent["error"]
            self.assertEqual(err["code"], "unavailable")
            self.assertIn("nie jest zainstalowany", err["message"])
            self.assertNotIn(tmp, err["message"])
            ok = await server.call_tool(
                "find_units", {"query": "pracodawca", "mode": "text"}
            )
            self.assertFalse(ok.isError, ok.content)
            unit = ok.structuredContent["results"][0]["unit_id"]
            read = await server.call_tool("get_unit", {"unit_id": unit})
            self.assertFalse(read.isError, read.content)
            viewer = Viewer(app, judgments_root=absent)
            self.assertFalse(viewer.info["user_judgments"])
            self.assertEqual(
                viewer.route("judgments", {"q": "x"})["error"], "module_not_installed"
            )
            self.assertTrue(viewer.route("find", {"q": "pracodawca", "mode": "text"}))

    async def test_module_installed_then_removed(self):
        import test_user_judgments as me
        from tools.explorer import Explorer
        from tools.mcp_tools import build_server

        case = me.IndexTests("test_cli_and_alias")
        case.setUp()
        try:
            case.build(release=FIX["release"])
            target = case.target
            app = Explorer(FIX["release"])
            server = build_server(
                FIX["release"] / "acts.sqlite", app=app, judgments_root=target
            )

            async def call(name, **args):
                res = await server.call_tool(name, args)
                return res

            res = await call("search_judgments", query="FIKC I C 7/24")
            self.assertFalse(res.isError, res.content)
            found = res.structuredContent
            self.assertEqual(len(found["results"]), 2)
            self.assertEqual(found["total"], 2)
            page = await call(
                "get_judgment", judgment_id=f"judgment:{SID}:P1", max_chars=40
            )
            self.assertFalse(page.isError, page.content)
            self.assertTrue(page.structuredContent["has_more"])
            self.assertTrue(page.structuredContent["provisions"]["processed"])
            cited = await call("provision_judgments", target="DU/1974/141:art-52")
            self.assertEqual(len(cited.structuredContent["results"]), 2)
            shutil.rmtree(target)  # the user removes the module
            gone = await call("search_judgments", query="FIKC I C 7/24")
            self.assertTrue(gone.isError)
            self.assertEqual(gone.structuredContent["error"]["code"], "unavailable")
            acts = await call("find_units", query="pracodawca", mode="text")
            self.assertFalse(acts.isError)
        finally:
            case.doCleanups()


if __name__ == "__main__":
    unittest.main()
