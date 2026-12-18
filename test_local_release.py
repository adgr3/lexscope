"""Opt-in checks of CLI, web API and MCP against a full local release.

LEXSCOPE_RELEASE=release dir enables the module. Optional: LEXSCOPE_MODEL (hybrid search),
LEXSCOPE_JUDGMENTS with LEXSCOPE_SOURCES and LEXSCOPE_SIGNATURE, a case number present in
those judgments (judgment search and reading). Read-only.
"""

import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
ENV = {
    k: Path(os.environ[f"LEXSCOPE_{k.upper()}"])
    for k in ("release", "model", "judgments", "sources")
    if os.environ.get(f"LEXSCOPE_{k.upper()}")
}
JUDGMENTS = "judgments" in ENV and "sources" in ENV
SIGNATURE = os.environ.get("LEXSCOPE_SIGNATURE")
CASE = JUDGMENTS and bool(SIGNATURE)  # judgment checks need a case number
UNKNOWN_ID = "0" * 64
UNKNOWN_ELI = "DU/1900/1"
TAGS = re.compile(r"</?(?:p|div|br|span|h[1-6]|table|tr|td|strong|b|i|a|em)\b[^<>]*>")
ARTICLES = [f"Art. {i}" for i in range(1, 244)]
SPORT_ART = "DU/2010/857:art-38a"
# Fragment IDs of the two Art. 38a in the 2026-12-15 release, as issued before B03.
OLD_FRAGMENTS = (
    "06c226c0a5620de89a96d9b4bcab5e83e31c4167d59b1a4a79e0feabc91fd821",
    "4e6c1b8a7a6b32a2a5743fb5a5fe56cc74514b1968f72012dff5b2956f17c390",
)


def cli(*args, model=False):
    pre = ["--release", str(ENV["release"])]
    if model and "model" in ENV:
        pre += ["--model", str(ENV["model"])]
    return subprocess.run(
        [sys.executable, CLI, *pre, *args],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )


def server_args():
    args = ["--release", str(ENV["release"])]
    if "model" in ENV:
        args += ["--model", str(ENV["model"])]
    return args


def judgment_args():
    if not JUDGMENTS:
        return []
    return ["--judgments", str(ENV["judgments"]), "--sources", str(ENV["sources"])]


@unittest.skipUnless("release" in ENV, "set LEXSCOPE_RELEASE to a local release")
class LocalCli(unittest.TestCase):
    def ok(self, *args, model=False):
        run = cli(*args, model=model)
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        return json.loads(run.stdout)

    def fails(self, *args):
        run = cli(*args)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("Traceback", run.stderr)
        return run.stderr

    def test_address(self):
        data = self.ok("find", "art. 52 kp")
        self.assertEqual(data["mode"], "address")
        hit = data["results"][0]
        self.assertEqual((hit["eli"], hit["label"]), ("DU/1974/141", "Art. 52"))

    def test_sport_duplicates(self):
        data = self.ok("units", "DU/2010/857", "--label", "Art. 38a")
        ids = [u["id"] for u in data["units"]]
        self.assertEqual((data["total"], len(set(ids))), (2, 2))
        self.assertIn("boiskach", self.ok("unit", ids[0])["body"])
        self.assertIn("Sędzia sportowy", self.ok("unit", ids[1])["body"])

    def test_stable_identity(self):
        """Both Art. 38a keep distinct stable IDs; the pre-B03 fragment IDs still resolve."""
        if not (ENV["release"] / "identity.sqlite").exists():
            self.skipTest("build identity.sqlite with python -m tools.identity")
        data = self.ok("units", "DU/2010/857", "--label", "Art. 38a")
        stable = [u["unit_id"] for u in data["units"]]
        self.assertEqual(stable, [SPORT_ART, SPORT_ART + ":2"])
        for fragment, uid, words in zip(OLD_FRAGMENTS, stable, ("boiskach", "Sędzia sportowy"), strict=True):  # fmt: skip
            page = self.ok("unit", fragment)
            self.assertEqual((page["unit_id"], page["status"]), (uid, "current"))
            self.assertIn(words, page["body"])
            again = self.ok("unit", uid)
            self.assertEqual((again["id"], again["body"]), (fragment, page["body"]))
        self.assertEqual(self.ok("find", "art. 52 kp")["results"][0]["unit_id"], "DU/1974/141:art-52")  # fmt: skip

    def test_constitution(self):
        pages = [self.ok("units", "DU/1997/483", "--offset", str(n)) for n in (0, 100, 200)]  # fmt: skip
        labels = [u["label"] for p in pages for u in p["units"]]
        self.assertEqual([x for x in labels if x.startswith("Art. ")], ARTICLES)

    def test_links(self):
        data = self.ok("links", "DU/2010/857")
        self.assertGreater(data["total"], 0)
        self.assertEqual(data["node"]["eli"], "DU/2010/857")

    @unittest.skipUnless("model" in ENV, "set LEXSCOPE_MODEL")
    def test_hybrid(self):
        data = self.ok(
            "find", "termin wniesienia odwołania", "--limit", "3", model=True
        )
        self.assertEqual(data["mode"], "hybrid")
        self.assertEqual(len(data["results"]), 3)
        self.assertTrue(any("semantic" in r["matches"] for r in data["results"]))

    def test_versions(self):
        """Stable facts only: the split follows relations.sqlite, nothing claims currency."""
        import sqlite3
        from contextlib import closing

        from tools.versions import CATEGORIES, summary

        root = ENV["release"]
        if not (root / "versions.sqlite").exists():
            self.skipTest("build versions.sqlite with python -m tools.versions")
        uri = (root / "relations.sqlite").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            amended, without = db.execute(
                "SELECT count(*),sum(latest_notice IS NULL) FROM coverage WHERE original_with_amendments=1"
            ).fetchone()
        info = summary(root)
        c = info["categories"]
        self.assertEqual(set(c), set(CATEGORIES))
        self.assertEqual(info["total"], amended)
        self.assertEqual(sum(c.values()), amended)
        self.assertEqual(c["no_notice"], without)
        self.assertEqual(info["parse"]["notices"], amended - without)
        self.assertIsNone(self.ok("version", "DU/2010/857")["category"])
        with closing(sqlite3.connect((root / "versions.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:  # fmt: skip
            eli = db.execute("SELECT eli FROM versions WHERE category='later_amendments' LIMIT 1").fetchone()[0]  # fmt: skip
        data = self.ok("version", eli)
        self.assertGreater(data["later"], 0)
        self.assertTrue(all(link["url"].startswith("https://eli.gov.pl/eli/DU/") for link in data["links"]))  # fmt: skip

    def test_references(self):
        """B05: stable facts of references.sqlite; no claim about legal defects."""
        from tools.references import STATUSES, summary

        if not (ENV["release"] / "references.sqlite").exists():
            self.skipTest("build references.sqlite with python -m tools.references")
        info = summary(ENV["release"])
        self.assertTrue(info["available"])
        self.assertEqual(sum(info["by_status"].values()), info["total"])
        self.assertLessEqual(set(info["by_status"]), set(STATUSES))
        out = self.ok("refs", "DU/2023/920:poczatek", "--direction", "out")["outgoing"]
        hit = [
            r
            for r in out["links"]
            if r["basis"] == "text" and r["target_unit_id"] == "DU/2010/523:art-24a"
        ]
        self.assertTrue(hit, out["links"][:3])
        self.assertEqual((hit[0]["rule"], hit[0]["cited_address"]), ("dzu_notice", "DU/2022/2470"))  # fmt: skip
        inc = self.ok(
            "refs", "DU/2010/523:art-24a", "--direction", "in", "--limit", "200"
        )
        self.assertIn(
            "DU/2023/920", {r["source_eli"] for r in inc["incoming"]["links"]}
        )
        later = self.ok("refs", "DU/2016/2110:poczatek", "--direction", "out")[
            "outgoing"
        ]
        added = [r for r in later["links"] if r["target_eli"] == "DU/2016/266"]
        self.assertTrue(added and all(r["status"] == "act_only" for r in added))
        self.assertIn("possibly_added_later", {r["reason"] for r in added})
        self.assertNotIn("błędn", json.dumps(later, ensure_ascii=False))

    def test_unknown(self):
        self.assertIn("Unknown segment ID", self.fails("unit", UNKNOWN_ID))
        self.assertIn("Unknown ELI", self.fails("units", UNKNOWN_ELI))
        self.assertIn("Unknown ELI", self.fails("links", UNKNOWN_ELI))

    @unittest.skipUnless(CASE, "set LEXSCOPE_JUDGMENTS, _SOURCES and _SIGNATURE")
    def test_judgment(self):
        base = [
            sys.executable,
            "-m",
            "tools.search_judgments",
            "--data",
            str(ENV["sources"]),
            "--catalog",
            str(ENV["judgments"] / "judgments.sqlite"),
            "--out",
            str(ENV["judgments"] / "fts"),
        ]

        def run(*args):
            return subprocess.run(
                [*base, *args], capture_output=True, text=True, cwd=ROOT, check=False
            )

        found = run("search", SIGNATURE, "--limit", "5")
        self.assertEqual(found.returncode, 0, found.stderr[-2000:])
        data = json.loads(found.stdout)
        self.assertEqual(data["match"], "signature")
        rid = data["results"][0]["id"]
        page = run("get", str(rid), "--length", "3000")
        self.assertEqual(page.returncode, 0, page.stderr[-2000:])
        text = json.loads(page.stdout)
        self.assertEqual(text["signature"], SIGNATURE)
        self.assertNotRegex(text["body"], TAGS)
        missing = run("get", "999999999")
        self.assertNotEqual(missing.returncode, 0)


@unittest.skipUnless("release" in ENV, "set LEXSCOPE_RELEASE to a local release")
class LocalWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            [sys.executable, CLI, *server_args(), "web", *judgment_args()]
            + ["--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        cls.addClassCleanup(cls.stop)
        cls.base = cls.proc.stdout.readline().strip()
        if not cls.base.startswith("http://127.0.0.1:"):
            raise RuntimeError(cls.proc.stderr.read()[-2000:])

    @classmethod
    def stop(cls):
        cls.proc.terminate()
        cls.proc.wait(30)
        cls.proc.stdout.close()
        errors = cls.proc.stderr.read()
        cls.proc.stderr.close()
        if "Traceback" in errors:
            raise AssertionError(errors[-2000:])

    def api(self, action, **params):
        url = f"{self.base}/api/{action}?{urlencode(params)}"
        try:
            with urlopen(url, timeout=600) as r:
                return r.status, json.loads(r.read())
        except HTTPError as err:
            return err.code, json.loads(err.read())

    def ok(self, action, **params):
        status, data = self.api(action, **params)
        self.assertEqual(status, 200, data)
        return data

    def bad(self, action, **params):
        self.assertEqual(self.api(action, **params), (400, {"error": "unavailable"}))

    def test_cases(self):
        info = self.ok("info")
        self.assertEqual(info["semantic"], "model" in ENV)
        hit = self.ok("find", q="art. 52 kp")["results"][0]
        self.assertEqual((hit["eli"], hit["label"]), ("DU/1974/141", "Art. 52"))
        ids = [
            u["id"]
            for u in self.ok("contents", eli="DU/2010/857", label="Art. 38a")["units"]
        ]
        self.assertEqual(len(set(ids)), 2)
        self.assertIn("Sędzia sportowy", self.ok("unit", id=ids[1])["body"])
        if (ENV["release"] / "identity.sqlite").exists():
            page = self.ok("unit", id=SPORT_ART + ":2")
            self.assertEqual(page["id"], ids[1])
            self.assertEqual(page["resolved_from"], SPORT_ART + ":2")
        labels = [
            u["label"]
            for n in (0, 100, 200)
            for u in self.ok("contents", eli="DU/1997/483", offset=n)["units"]
        ]
        self.assertEqual([x for x in labels if x.startswith("Art. ")], ARTICLES)
        self.assertGreater(self.ok("related", eli="DU/2010/857")["total"], 0)
        if info["versions"]["available"]:
            self.assertEqual(sum(info["versions"]["categories"].values()), info["versions"]["total"])  # fmt: skip
            state = self.ok("version", eli="DU/2023/920")
            # The notice is missing from the annual list: never classified as matching.
            self.assertEqual(state["category"], "notice_unverified")
            self.assertIn("notice_dates_incomplete", state["reasons"])
        if info["notices"]["available"]:
            notice = self.ok("notice", eli="DU/2023/920")
            self.assertEqual(notice["eli"], "DU/2023/920")
            # Absent from the annual list: unknown dates stay null, never borrowed.
            self.assertEqual(
                (notice["notice"], notice["published"], notice["signed"]),
                ("DU/2026/1677", None, None),
            )
            self.assertIn("undated_selection", notice["warnings"])
            self.assertEqual(
                set(info["notices"]["dates"]),
                {"published", "signed", "in_force", "fetched"},
            )
        self.bad("unit", id=UNKNOWN_ID)
        self.bad("contents", eli=UNKNOWN_ELI)
        self.bad("related", eli=UNKNOWN_ELI)
        self.bad("notice", eli=UNKNOWN_ELI)

    @unittest.skipUnless("model" in ENV, "set LEXSCOPE_MODEL")
    def test_hybrid(self):
        data = self.ok("find", q="termin wniesienia odwołania")
        self.assertEqual(data["mode"], "hybrid")
        self.assertTrue(data["results"])

    @unittest.skipUnless(CASE, "set LEXSCOPE_JUDGMENTS, _SOURCES and _SIGNATURE")
    def test_judgment(self):
        found = self.ok("judgments", q=SIGNATURE)
        self.assertEqual(found["match"], "signature")
        rid = found["results"][0]["id"]
        page = self.ok("judgment", id=rid)
        self.assertEqual(page["signature"], SIGNATURE)
        self.assertNotRegex(page["body"], TAGS)
        if page["total"] > 20000:
            nxt = self.ok("judgment", id=rid, offset=20000)
            self.assertEqual(nxt["offset"], 20000)
            self.assertNotRegex(nxt["body"], TAGS)
        self.bad("judgment", id=999999999)


@unittest.skipUnless("release" in ENV, "set LEXSCOPE_RELEASE to a local release")
class LocalMcp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.log = self.enterContext(open(os.devnull, "w"))  # server request log

    async def test_tools(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        config = StdioServerParameters(
            command=sys.executable,
            args=[CLI, *server_args(), "mcp", *judgment_args()],
        )
        async with stdio_client(config, self.log) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools))

            async def call(name, **args):
                result = await s.call_tool(name, args)
                self.assertFalse(result.isError, result.content)
                return result.structuredContent

            async def error(name, **args):
                result = await s.call_tool(name, args)
                self.assertTrue(result.isError, name)
                return result.content[0].text

            hit = (await call("find_units", query="art. 52 kp"))["results"][0]
            self.assertEqual((hit["eli"], hit["label"]), ("DU/1974/141", "Art. 52"))
            sport = await call("list_units", eli="DU/2010/857", label="Art. 38a")
            self.assertEqual(len({u["fragment_id"] for u in sport["units"]}), 2)
            if (ENV["release"] / "identity.sqlite").exists():
                stable = [u["unit_id"] for u in sport["units"]]
                self.assertEqual(stable, [SPORT_ART, SPORT_ART + ":2"])
                old = "fragment:" + OLD_FRAGMENTS[1]
                page = await call("get_unit", unit_id=old, max_chars=200)
                self.assertEqual(page["unit_id"], SPORT_ART + ":2")
                history = await call("unit_history", unit_id=SPORT_ART)
                self.assertEqual(history["revisions"][0]["release"], "2026-12-15")
                self.assertIsNone(history["validity"])
                act = await call("act_history", eli="DU/2010/857")
                self.assertEqual(act["revisions"][0]["source_kind"], "U")
                releases = await call("list_releases")
                self.assertEqual(releases["serving"], ENV["release"].name)
                bare = await error("get_unit", unit_id=OLD_FRAGMENTS[1])
                self.assertIn("wrong_kind", bare)
            whole = await call("list_units", eli="DU/1997/483", limit=100)
            labels = [u["label"] for u in whole["units"]]
            rest = await call("list_units", eli="DU/1997/483", limit=100, offset=100)
            last = await call("list_units", eli="DU/1997/483", limit=100, offset=200)
            self.assertFalse(last["has_more"])
            labels += [u["label"] for u in rest["units"] + last["units"]]
            self.assertEqual([x for x in labels if x.startswith("Art. ")], ARTICLES)
            self.assertGreater((await call("related_acts", eli="DU/2010/857"))["total"], 0)  # fmt: skip
            self.assertIn("unknown_id", await error("get_unit", unit_id="fragment:" + UNKNOWN_ID))  # fmt: skip
            self.assertIn("Unknown ELI", await error("list_units", eli=UNKNOWN_ELI))
            self.assertIn("Unknown ELI", await error("related_acts", eli=UNKNOWN_ELI))
            if (ENV["release"] / "versions.sqlite").exists():
                state = await call("act_version", eli="DU/2010/857")
                self.assertIsNone(state["category"])
            coverage = await call("get_coverage")
            self.assertEqual(coverage["acts"]["selected"], 14618)
            if (ENV["release"] / "notices.sqlite").exists():
                notice = await call("get_notice", eli="DU/2023/734")
                self.assertTrue(notice["available"])
                self.assertGreater(notice["total_pages"], 1)
                hits = await call("search_notices", query="tekstu jednolitego", limit=3)
                self.assertTrue(hits["has_more"])
                first = hits["results"][0]
                again = await call("get_notice", eli=first["eli"], page=first["page"])
                self.assertEqual(again["notice"], first["notice"])
            if (ENV["release"] / "findings.sqlite").exists():
                found = await call("list_findings", eli="DU/2010/857", limit=5)
                for item in found["results"]:
                    await call("get_finding", finding_id=item["finding_id"])
            if CASE:
                found = await call("search_judgments", query=SIGNATURE)
                self.assertEqual(found["match"], "signature")
                jid = found["results"][0]["judgment_id"]
                self.assertTrue(jid.startswith("judgment:"))
                page = await call("get_judgment", judgment_id=jid)
                self.assertEqual(page["signature"], SIGNATURE)
                self.assertNotRegex(page["body"], TAGS)
                await error("get_judgment", judgment_id=999999999)
                await error("get_judgment", judgment_id=SPORT_ART)


if __name__ == "__main__":
    unittest.main()
