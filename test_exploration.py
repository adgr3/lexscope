"""N10: one exploration path with the same IDs and sources in CLI, web API and MCP.

A synthetic release (the bundled Constitution sample, the sport act with two Art. 38a,
Kodeks pracy, findings) is checked once without the judgments module and once with a
fictitious module (invented courts and texts, signatures registered as synthetic in
tools/export_allowlist.json). Offline; the hybrid test uses a fake embedder.
"""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
HAS_ARROW = importlib.util.find_spec("pyarrow") is not None
HAS_SEMANTIC = all(importlib.util.find_spec(m) for m in ("numpy", "tokenizers"))
SID = "juddges-pl-nsa"
KP52 = "DU/1974/141:art-52"
SPORT2 = "DU/2010/857:art-38a:2"
FX = {}


def setUpModule():
    import test_interfaces as ti
    import test_judgment_links as tjl

    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    FX.update(tmp=tmp, work=work, release=work / "release")
    FX["log"] = open(os.devnull, "w")  # noqa: SIM115 - MCP server stderr, closed below
    with contextlib.redirect_stdout(io.StringIO()):
        tjl.make_release(FX["release"])
        ti.make_findings(FX["release"], work)
    if HAS_ARROW:
        import test_user_judgments as tuj
        from tools import judgment_sources as js
        from tools import user_judgments as uj

        target = work / "moje orzeczenia"
        parquet = tuj.write_parquet(work / "a.parquet", tuj.rows())
        _, code = js.sync(SID, target, parquet=[parquet], accept_unverified_terms=SID)
        assert code == "ok"
        uj.build(target, FX["release"])
        FX["module"] = target


def tearDownModule():
    FX["log"].close()
    FX["tmp"].cleanup()


def cli(*args, code=0):
    run = subprocess.run(
        [sys.executable, CLI, *args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode == code, (run.returncode, run.stderr, run.stdout[-500:])
    return json.loads(run.stdout)


def rel(*args, code=0):
    return cli("--release", str(FX["release"]), *args, code=code)


class Web:
    def __init__(self, case, *extra):
        self.proc = subprocess.Popen(
            [sys.executable, CLI, "--release", str(FX["release"]), "web", *extra]
            + ["--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        case.addClassCleanup(self.stop)
        self.base = self.proc.stdout.readline().strip()
        if not self.base.startswith("http://127.0.0.1:"):
            raise RuntimeError(self.proc.stderr.read())

    def stop(self):
        self.proc.terminate()
        self.proc.wait(10)
        self.proc.stdout.close()
        err = self.proc.stderr.read()
        self.proc.stderr.close()
        if "Traceback" in err:
            raise AssertionError(err)

    def api(self, action, **params):
        with urlopen(f"{self.base}/api/{action}?{urlencode(params)}", timeout=60) as r:
            assert r.status == 200
            return json.loads(r.read())


@contextlib.asynccontextmanager
async def mcp(*extra):
    config = StdioServerParameters(
        command=sys.executable,
        args=[CLI, "--release", str(FX["release"]), "mcp", *extra],
    )
    async with stdio_client(config, FX["log"]) as (r, w), ClientSession(r, w) as s:
        await s.initialize()

        async def call(name, **args):
            result = await s.call_tool(name, args)
            return result.isError, result.structuredContent

        yield call


def plain(result):
    """An MCP answer without the fields every MCP result carries."""
    return {k: v for k, v in result.items() if k not in ("content_notice", "kind")}


def unit_ids(rows):
    return [(r["unit_id"], r["eli"], r["label"]) for r in rows]


class WithoutJudgments(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.web = Web(cls)

    async def test_same_ids_and_sources_in_cli_web_and_mcp(self):
        queries = (("art. 52 kp", "hybrid"), ("sędzia sportowy", "text"))
        explored = rel("explore", SPORT2)
        async with mcp() as call:
            for q, mode in queries:
                c = rel("find", q, "--mode", mode, "--limit", "25")["results"]
                w = self.web.api("find", q=q, mode=mode)["results"]
                err, m = await call("find_units", query=q, mode=mode, limit=25)
                self.assertFalse(err, m)
                self.assertTrue(c, q)
                self.assertEqual(unit_ids(c), unit_ids(w), q)
                self.assertEqual(unit_ids(c), unit_ids(m["results"]), q)
                self.assertEqual(
                    ["fragment:" + r["id"] for r in c],
                    [r["fragment_id"] for r in m["results"]],
                )
            err, m = await call("explore_unit", unit_id=SPORT2)
            self.assertFalse(err, m)
            self.assertEqual(plain(m), plain(explored))
            self.assertEqual(self.web.api("explore", id=SPORT2), explored)
            # follow-ups name the same objects the other tools read
            unit = explored["unit"]
            self.assertEqual(unit["unit_id"], SPORT2)
            self.assertEqual(unit["url"], "https://eli.gov.pl/eli/DU/2010/857/ogl")
            self.assertEqual(unit["source"], "DU-2010-857-O.pdf")
            self.assertEqual(explored["compare"]["same_label"], ["DU/2010/857:art-38a"])
            err, got = await call("get_unit", unit_id=unit["fragment_id"])
            self.assertEqual(got["unit_id"], SPORT2)
            self.assertEqual(explored["version"]["category"], "later_amendments")
            self.assertTrue(any("ELI wymienia" in c or "pierwotna" in c for c in explored["caveats"]))  # fmt: skip
            graph = rel("graph", "DU/2010/857")
            self.assertEqual(explored["graph"]["total"], graph["total"])
            self.assertEqual(explored["graph"]["counts"], graph["counts"])
            history = rel("history", SPORT2)
            self.assertEqual(explored["history"]["releases"], history["total"])
            found = rel("findings", "--unit", SPORT2)
            self.assertEqual(
                [f["finding_id"] for f in explored["findings"]["results"]],
                [f["id"] for f in found["results"]][:10],
            )
            self.assertTrue(explored["findings"]["total"])
            for f in explored["findings"]["results"]:
                err, got = await call("get_finding", finding_id=f["finding_id"])
                self.assertFalse(err, got)
                self.assertIn(SPORT2, [p["unit_id"] for p in got["release_units"]])

    async def test_module_absent_instruction_everywhere(self):
        explored = rel("explore", KP52)
        hint = explored["judgments"]["hint"]
        self.assertFalse(explored["judgments"]["installed"])
        for words in ("sync judgments", "judgments index", "JUDGMENTS.md"):
            self.assertIn(words, hint)
        absent = FX["work"] / "nie ma"
        status = cli("judgments", "status", "--target", str(absent))
        self.assertFalse(status["installed"])
        self.assertIn("judgments index", status["hint"])
        refused = cli("judgments", "search", "--target", str(absent), "x", code=2)
        self.assertIn("nie jest zainstalowany", refused["error"])
        for action in ("judgments", "unit-judgments"):
            got = self.web.api(action, q="x", id=KP52)
            self.assertEqual(got["error"], "module_not_installed")
            self.assertEqual(got["hint"], hint)
        info = self.web.api("info")
        self.assertFalse(info["judgments_module"]["installed"])
        self.assertEqual(info["judgments_module"]["hint"], hint)
        async with mcp() as call:
            err, cov = await call("get_coverage")
            self.assertFalse(err, cov)
            self.assertEqual(cov["judgments_module"]["hint"], hint)
            err, m = await call("explore_unit", unit_id=KP52)
            self.assertEqual(m["judgments"], explored["judgments"])
        async with mcp("--judgments-root", str(absent)) as call:
            err, m = await call("search_judgments", query="x")
            self.assertTrue(err)
            self.assertEqual(m["error"]["code"], "unavailable")
            self.assertEqual(m["error"]["message"], hint)
            err, m = await call("explore_unit", unit_id=KP52)
            self.assertFalse(m["judgments"]["installed"])

    async def test_coverage_measures_agree(self):
        c = rel("coverage", str(FX["release"]), "--compact")
        info = self.web.api("info")
        async with mcp() as call:
            err, m = await call("get_coverage", sections=["measures"])
        self.assertFalse(err, m)
        self.assertEqual(m["measures"], info["measures"])
        self.assertEqual(c["measures"]["items"], info["measures"]["items"])
        items = {i["id"]: i for i in c["measures"]["items"]}
        scope = items["acts_default_scope"]
        self.assertEqual((scope["numerator"], scope["denominator"]), (5, 5))
        self.assertEqual(scope["percent"], 100.0)
        self.assertEqual(scope["missing"]["count"], 0)
        self.assertIn("listy ELI", scope["denominator_source"])
        self.assertEqual(items["acts_with_text"]["denominator"], 5)
        self.assertEqual(items["uncertain_versions"]["numerator"], 1)  # sport act (O)
        self.assertEqual(items["duplicate_labels"]["numerator"], 2)  # two Art. 38a
        self.assertEqual(items["history"]["denominator"], 0)
        self.assertIsNone(items["history"]["percent"])
        for item in items.values():
            for key in ("filter", "numerator", "denominator", "percent"):
                self.assertIn(key, item)
        self.assertEqual(c["measures"]["duplicates"]["findings"]["distinct"], c["findings"]["distinct_findings"])  # fmt: skip
        self.assertIsNone(c["judgments_module"]["all_cases_poland"]["denominator"])


class Denominators(unittest.TestCase):
    def test_lists_give_missing_acts_and_none_without_lists(self):
        from tools.coverage_report import report

        lists = FX["work"] / "lists"
        shutil.copytree(FX["release"] / "cache/eli/list/DU", lists)
        year = json.loads((lists / "2010.json").read_text())
        year["items"].append(
            {"ELI": "DU/2010/999", "type": "Ustawa", "status": "obowiązujący"}
        )
        year["items"].append({"ELI": "DU/2010/998", "type": "Ustawa", "status": "uchylony"})  # fmt: skip
        (lists / "2010.json").write_text(json.dumps(year))
        items = {i["id"]: i for i in report(FX["release"], lists=lists)["measures"]["items"]}  # fmt: skip
        scope = items["acts_default_scope"]
        self.assertEqual((scope["numerator"], scope["denominator"]), (5, 6))
        self.assertEqual(scope["missing"]["items"], ["DU/2010/999"])
        self.assertEqual(scope["denominator_source"].split(",")[0], "podany katalog list ELI")  # fmt: skip
        every = items["acts_all_statuses"]
        self.assertEqual((every["numerator"], every["denominator"]), (5, 7))
        self.assertEqual((items["history"]["numerator"], items["history"]["denominator"]), (0, 1))  # fmt: skip
        empty = FX["work"] / "no-lists"
        empty.mkdir()
        items = {i["id"]: i for i in report(FX["release"], lists=empty)["measures"]["items"]}  # fmt: skip
        scope = items["acts_default_scope"]
        self.assertEqual(scope["numerator"], 5)
        self.assertIsNone(scope["denominator"])
        self.assertIsNone(scope["percent"])
        self.assertEqual(scope["unknown"], "denominator")
        self.assertNotIn("acts_all_statuses", items)

    def test_notice_without_local_notice_is_not_an_error(self):
        from tools.explorer import Explorer
        from tools.viewer import Viewer

        viewer = Viewer(Explorer(FX["release"]))
        got = viewer.route("notice", {"eli": "DU/1974/141"})
        self.assertFalse(got["available"])
        self.assertIn(got["reason"], ("no_local_notice", "no_notice_index"))
        self.assertTrue(viewer.route("find", {"q": "sport", "mode": "text", "history": "1"}))  # fmt: skip


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class WithFictitiousModule(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = ["--judgments-root", str(FX["module"])]
        cls.web = Web(cls, *cls.root)

    async def test_same_judgments_in_cli_web_and_mcp(self):
        explored = rel("explore", KP52, *self.root)
        j = explored["judgments"]
        self.assertTrue(j["installed"] and j["linked"])
        ids = [r["judgment_id"] for r in j["results"]]
        self.assertEqual(sorted(ids), [f"judgment:{SID}:P1", f"judgment:{SID}:P6"])
        self.assertEqual({r["source"] for r in j["results"]}, {SID})
        self.assertEqual(self.web.api("explore", id=KP52), explored)
        cited = cli("judgments", "cited-by", "--target", str(FX["module"]), KP52)
        web_cited = self.web.api("unit-judgments", id=KP52)
        search = cli(
            "judgments", "search", "--target", str(FX["module"]), "FIKC I C 7/24"
        )
        web_search = self.web.api("judgments", q="FIKC I C 7/24")
        page = cli(
            "judgments",
            "get",
            "--target",
            str(FX["module"]),
            ids[0],
            "--length",
            "20000",
        )
        web_page = self.web.api("judgment", id=ids[0])
        async with mcp(*self.root) as call:
            err, m = await call("explore_unit", unit_id=KP52)
            self.assertFalse(err, m)
            self.assertEqual(plain(m), plain(explored))
            err, m_cited = await call("provision_judgments", target=KP52)
            err, m_search = await call("search_judgments", query="FIKC I C 7/24")
            err, m_page = await call(
                "get_judgment", judgment_id=ids[0], max_chars=20000
            )
            err, cov = await call("get_coverage")
        for got in (cited, web_cited, m_cited):
            self.assertEqual([r["judgment_id"] for r in got["results"]], ids)
        hits = [(r["judgment_id"], r["court"], r["source"]) for r in search["results"]]
        self.assertEqual(len(hits), 2)
        self.assertEqual(len({h[1] for h in hits}), 2)  # same signature, two courts
        for got in (web_search, m_search):
            self.assertEqual([(r["judgment_id"], r["court"], r["source"]) for r in got["results"]], hits)  # fmt: skip
        for got in (web_page, m_page):
            for key in ("judgment_id", "source", "source_id", "signature", "court", "body", "sections"):  # fmt: skip
                self.assertEqual(got[key], page[key], key)
        links = page["provisions"]["links"]
        self.assertIn(KP52, [t["unit_id"] for link in links for t in link["targets"]])
        module = cov["judgments_module"]
        self.assertEqual(module, self.web.api("info")["judgments_module"])
        self.assertEqual(module, rel("coverage", str(FX["release"]), "--compact", *self.root)["judgments_module"])  # fmt: skip

    def test_coverage_counts_per_source_and_no_unique_total(self):
        from tools.coverage_report import judgments_coverage

        got = judgments_coverage(FX["module"])
        self.assertTrue(got["installed"])
        [source] = got["sources"]
        self.assertEqual(source["source"], SID)
        self.assertEqual(source["records"], 6)
        self.assertEqual(source["date_range"], ["2024-05-02", "2024-05-02"])
        self.assertEqual(source["undated"], 0)
        self.assertIsNone(source["portal"]["denominator"])  # pl-nsa: count unknown
        self.assertIsNone(source["portal"]["percent"])
        self.assertIsNone(got["deduplicated"])
        self.assertIn("Nie obliczono", got["deduplicated_note"])
        self.assertIsNone(got["all_cases_poland"]["denominator"])
        self.assertNotIn("total", got)

    async def test_hybrid_without_model_falls_back_to_text_everywhere(self):
        q = "fikcyjny"
        text = cli("judgments", "search", "--target", str(FX["module"]), q)
        hybrid = cli("judgments", "search", "--target", str(FX["module"]), q, "--mode", "hybrid")  # fmt: skip
        web = self.web.api("judgments", q=q, mode="hybrid")
        async with mcp(*self.root) as call:
            _, m = await call("search_judgments", query=q, mode="hybrid")
        want = [r["judgment_id"] for r in text["results"]]
        self.assertTrue(want)
        for got in (hybrid, web, m):
            self.assertEqual(got["mode"], "text")
            self.assertIn("modelu", got["fallback"])
            self.assertEqual([r["judgment_id"] for r in got["results"]], want)


@unittest.skipUnless(HAS_ARROW and HAS_SEMANTIC, "needs the audit and semantic extras")
class HybridFusion(unittest.TestCase):
    def test_reuses_the_acts_reciprocal_rank_merge(self):
        import test_user_judgments as tuj
        from test_vecstore import FakeEmbedder, fake_manifest
        from tools import user_judgments as uj
        from tools.retrieval import Finder

        target = FX["work"] / "hybryda"
        shutil.copytree(FX["module"], target)
        texts = [r["full_text"] for r in tuj.rows()]
        texts += [r["docket_number"] + " " + r["court_name"] for r in tuj.rows()]
        texts.append("passage: wyrok postanowienie uzasadnienie sentencja zapłata")
        tok = tuj.tokenizer_for(FX["work"] / "tokenizer.json", texts)
        manifest = fake_manifest()
        fake = FakeEmbedder()
        uj.embed(target, manifest, tok, fake)

        class Encoder:
            def __init__(self):
                self.manifest = manifest

            def query(self, text):
                return fake([[0]])[0]

        real = uj.embedder
        uj.embedder = lambda model: Encoder()
        try:
            got = uj.search_mode(target, "fikcyjny", "hybrid", model="fake", limit=6)
        finally:
            uj.embedder = real
        self.assertEqual(got["mode"], "hybrid")
        text = [r["judgment_id"] for r in uj.search(target, "fikcyjny", limit=100)["results"]]  # fmt: skip
        self.assertTrue(text)
        w, k = Finder.WEIGHTS, Finder.RRF_K
        for r in got["results"]:
            ranks = r["ranks"]
            want = (w["text"] / (k + ranks["text"] - 1) if ranks["text"] else 0) + (
                w["semantic"] / (k + ranks["semantic"] - 1) if ranks["semantic"] else 0
            )
            self.assertAlmostEqual(r["fused_score"], want, places=5)
            if ranks["text"]:
                self.assertEqual(text[ranks["text"] - 1], r["judgment_id"])
        scores = [r["fused_score"] for r in got["results"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(any(r["ranks"]["text"] is None for r in got["results"]))


if __name__ == "__main__":
    unittest.main()
