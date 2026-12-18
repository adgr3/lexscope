"""C05: judgment -> provision links, abbreviations, version flags, both directions."""

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

HAS_ARROW = importlib.util.find_spec("pyarrow") is not None

KPA = "Kodeks postępowania administracyjnego\fArt. 7. Organy stoją na straży praworządności.\f"
KPA += "Art. 77. § 1. Organ jest obowiązany zebrać materiał dowodowy.\fArt. 80. Organ ocenia.\f"
EXTRA_ACTS = {
    "DU/1960/168": (
        "Ustawa",
        "U",
        0,
        "Ustawa z dnia 14 czerwca 1960 r. Kodeks postępowania administracyjnego.",
        KPA,
    ),
}
TEXT = (
    "Sąd zważył, że naruszono art. 52 § 1 pkt 1 k.p., a nie § 2 k.p. Organ naruszył art. 7 "
    "w zw. z art. 77 § 1 i art. 80 k.p.a. Zob. art. 38a ustawy z dnia 25 czerwca 2010 r. "
    "o sporcie (t.j. Dz. U. z 2023 r., poz. 2048; dalej: u.s.), a także art. 39 u.s. oraz "
    "art. 40 tej ustawy. Zgodnie z art. 2 Konstytucji RP i art. 6 ust. 1 rozporządzenia "
    "Parlamentu Europejskiego i Rady (UE) 2016/679, art. 415 kc. W trybieart. 53 k.p. "
    "Wreszcie art. 39 ustawy oraz art. 12."
)


def make_release(root):
    import test_interfaces as ti

    for eli in EXTRA_ACTS:
        ti.REFERENCES.setdefault(eli, {})
    ti.make_release(root, {**ti.ACTS, **EXTRA_ACTS})
    return root


FIX = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(root / "release")
    from tools import references as R

    ctx = R.Context(root / "release")
    FIX.update(tmp=tmp, root=root, release=root / "release", ctx=ctx)


def tearDownModule():
    FIX["tmp"].cleanup()


class AbbreviationTests(unittest.TestCase):
    def test_table_is_well_formed(self):
        import re

        from tools.judgment_links import ABBREVIATIONS, UNDOTTED

        for key, options in ABBREVIATIONS.items():
            self.assertRegex(key, r"^[a-ząćęłńóśźż]+$")
            prev_end = None
            for eli, start, end in options:
                self.assertRegex(eli, r"^DU/\d{4}/\d+$")
                for d in (start, end):
                    if d:
                        date.fromisoformat(d)
                if start and end:
                    self.assertLess(start, end)
                if prev_end:
                    self.assertLess(prev_end, start)
                prev_end = end
        self.assertLessEqual(UNDOTTED, set(ABBREVIATIONS))
        self.assertTrue(re.fullmatch(r"DU/\d+/\d+", ABBREVIATIONS["kpa"][0][0]))

    def test_codes_by_judgment_date(self):
        from tools.judgment_links import abbreviation

        self.assertEqual(
            abbreviation("kpa", "2019-01-01"), ("DU/1960/168", "abbreviation", [])
        )
        self.assertEqual(abbreviation("pzp", "2020-06-01")[0], "DU/2004/177")
        eli, rule, flags = abbreviation("pzp", "2021-03-01")
        self.assertEqual((eli, rule), ("DU/2019/2019", "abbreviation_by_date"))
        self.assertIn("abbreviation_transition", flags)
        self.assertNotIn(
            "abbreviation_transition", abbreviation("pzp", "2025-03-01")[2]
        )
        self.assertEqual(abbreviation("kk", "1990-01-01")[0], "DU/1969/94")
        self.assertEqual(abbreviation("kk", "2005-01-01")[0], "DU/1997/553")
        self.assertEqual(
            abbreviation("ksh", "1999-01-01")[:2], (None, "abbreviation_out_of_range")
        )
        self.assertIn("judgment_date_unknown", abbreviation("kk", None)[2])
        self.assertIsNone(abbreviation("xyz", "2020-01-01"))

    def test_abbreviation_tokens(self):
        from tools.judgment_links import abbreviation_at

        cases = {
            "k.p.a. w": ("kpa", 6, True),
            "k. p. a.)": ("kpa", 8, True),
            "p.p.s.a oraz": ("ppsa", 7, True),
            "kpa ": ("kpa", 3, False),
            "Pzp.": ("pzp", 4, False),
            "u.p.t.u., a": ("uptu", 8, True),
            "k.p. Sąd": ("kp", 4, True),
            "k.p.c.": ("kpc", 6, True),
            "k.k. w zw. z": ("kk", 4, True),
            "k.k.w zb. z": ("kk", 4, True),
            "k.k.w. Sąd": ("kkw", 6, True),
            "k.k. W przekonaniu": ("kk", 4, True),
            "kkw zb. z": ("kk", 2, False),
            "pr. bank.": ("prbank", 9, True),
        }
        for text, expected in cases.items():
            self.assertEqual(abbreviation_at(text, {}), expected, text)
        self.assertIsNone(abbreviation_at("xyz abc", {}))
        self.assertEqual(
            abbreviation_at("u.s.)", {"us": ("DU/2010/857", "u.s.")})[0], "us"
        )


class ExtractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.judgment_links import Targets, extract

        ctx = FIX["ctx"]
        cls.targets = Targets(FIX["release"], ctx)
        cls.links = extract(TEXT, "2024-05-01", ctx, cls.targets)
        cls.by_text = {}
        for link in cls.links:
            cls.by_text.setdefault(TEXT[link["start"] : link["end"]], []).append(link)

    def one(self, span, n=0):
        return self.by_text[span][n]

    def test_spans_and_abbreviations(self):
        link = self.one("52 § 1 pkt 1")
        self.assertEqual(
            (link["status"], link["rule"], link["target_eli"]),
            ("resolved", "abbreviation", "DU/1974/141"),
        )
        self.assertEqual(
            self.targets.rows["DU/1974/141"][link["members"][0][1]][1], "Art. 52"
        )
        self.assertEqual(
            json.loads(link["address"]),
            {"kind": "art", "n": "52", "par": "1", "pkt": "1"},
        )
        self.assertIn("finer_address", link["flags"])
        self.assertTrue(link["cited"].startswith("art. 52 § 1 pkt 1 k.p."))

    def test_paragraph_of_previous_article(self):
        link = self.one("2")
        self.assertEqual(
            (link["status"], link["target_eli"]), ("resolved", "DU/1974/141")
        )
        self.assertIn("paragraph_of_previous_article", link["flags"])
        self.assertEqual(json.loads(link["address"])["n"], "52")

    def test_chain_takes_act_of_next_citation(self):
        link = self.one("7")
        self.assertEqual(
            (link["status"], link["target_eli"]), ("resolved", "DU/1960/168")
        )
        self.assertIn("chain", link["flags"])
        self.assertEqual(self.one("80")["target_eli"], "DU/1960/168")

    def test_dated_act_with_consolidated_text_alias_and_anaphora(self):
        link = self.one("38a")
        self.assertEqual(link["status"], "ambiguous")  # two Art. 38a, both kept
        self.assertEqual(len(link["members"]), 2)
        self.assertEqual(link["rule"], "dzu_notice")
        self.assertEqual(link["cited_address"], "DU/2023/2048")
        self.assertIn("cited_consolidated_text", link["flags"])
        self.assertIn("target_original_amended", link["flags"])
        self.assertIn("target_version_differs", link["flags"])
        alias = self.one("39")
        self.assertEqual(
            (alias["rule"], alias["status"]), ("document_alias", "resolved")
        )
        later = self.one("40")
        self.assertEqual(
            (later["rule"], later["status"], later["reason"]),
            ("anaphora_last", "act_only", "possibly_added_later"),
        )
        self.assertIn("provision_not_in_original", later["flags"])

    def test_constitution_eu_unknown_act_glued_and_bare(self):
        self.assertEqual(self.one("2", 1)["rule"], "constitution")
        eu = self.one("6 ust. 1")
        self.assertEqual((eu["status"], eu["reason"]), ("act_not_local", "not_dz_u"))
        kc = self.one("415")
        self.assertEqual(
            (kc["status"], kc["reason"], kc["target_eli"]),
            ("act_not_local", "not_in_release", "DU/1964/93"),
        )
        glued = self.one("53")
        self.assertEqual(
            (glued["status"], glued["target_eli"]), ("resolved", "DU/1974/141")
        )
        bare = self.one("39", 1)
        self.assertEqual(bare["rule"], "bare_noun_last")
        self.assertLess(bare["confidence"], 0.55)
        none = self.one("12")
        self.assertEqual(
            (none["status"], none["reason"]), ("act_unidentified", "no_act_designator")
        )

    def test_weak_fallbacks_do_not_guess(self):
        from tools.judgment_links import extract

        text = (
            "Zgodnie z art. 2 Konstytucji RP oraz art. 41 u.s. Dalej art. 5 ustawy. Por. "
            "art. 69 ustawy o samorządzie gminnym i art. 1 pkt 2 ustawy zmieniającej. "
            "Wreszcie art. 3 tej Konstytucji. Art. 6 ustawy z 13 stycznia 2012 r. i art. 50e ustawy "
            "emerytalnej. Zob. art. 38 ustawy z dnia 25 czerwca 2010 r. o sporcie (t.j. Dz. U. z 2023 r., "
            "poz. 2048; dalej: ustawa sportowa) i art. 39 ustawy "
            "sportowej. Por. § 6 rozporządzenia Rady Ministrów z dnia 11 sierpnia 2004 r. (Dz.U. nr 187, poz. 1929)."
        )
        links = extract(text, "2024-05-01", FIX["ctx"], self.targets)
        got = {}
        for x in links:
            got.setdefault(text[x["start"] : x["end"]], x)
        self.assertEqual(
            got["5"]["rule"], "unresolved"
        )  # bare "ustawy" never means the Constitution
        self.assertEqual(got["69"]["reason"], "title_unresolved")
        self.assertEqual(got["1 pkt 2"]["reason"], "amending_act_unresolved")
        self.assertEqual(got["3"]["target_eli"], "DU/1997/483")
        self.assertEqual(got["6"]["reason"], "title_unresolved")
        self.assertEqual(got["50e"]["reason"], "title_unresolved")
        self.assertEqual(
            (got["39"]["rule"], got["39"]["target_eli"]),
            ("document_alias", "DU/2010/857"),
        )
        self.assertNotEqual(
            links[-1]["reason"], "not_dz_u"
        )  # "rozporządzenia Rady Ministrów" is Polish

    def test_superscripts_unknown_abbreviations_and_unreadable_numbers(self):
        from tools.judgment_links import extract

        text = (
            "Zob. art. 52 1 § 2 k.p. oraz art. 53 (1) k.p. Dalej art. 47945 § 2 k.p.c. Por. art. 107 "
            "§ 1 u.s.p. i art. 109 § 5 tej ustawy."
        )
        links = extract(text, "2024-05-01", FIX["ctx"], self.targets)
        cited = [
            (x["cited"], json.loads(x["address"] or "{}").get("n"), x["reason"])
            for x in links
        ]
        self.assertEqual(cited[0][1], "52^1")
        self.assertEqual(cited[1][1], "53^1")
        self.assertEqual(cited[2][2], "number_unreadable")
        self.assertEqual(
            len(links), 5
        )  # the "§ 2" of the unreadable number is not a citation
        self.assertEqual(links[3]["target_eli"], "DU/2001/1070")
        self.assertEqual(links[1]["target_eli"], "DU/1974/141")
        self.assertEqual(
            links[4]["target_eli"], "DU/2001/1070"
        )  # "tej ustawy" after u.s.p.
        unknown = extract(
            "Art. 10 u.o.x.y. i art. 11 tej ustawy, art. 52 k.p.",
            None,
            FIX["ctx"],
            self.targets,
        )
        self.assertEqual(
            [x["reason"] for x in unknown[:2]],
            ["unknown_abbreviation", "anaphora_without_antecedent"],
        )
        from tools.judgment_links import BY_DATE_KEY

        self.assertEqual(BY_DATE_KEY["DU/2004/177"], "pzp")
        from tools.judgment_links import mention, previous_code

        old = previous_code(
            mention(
                "DU/2019/2019",
                "abbreviation_by_date",
                flags=["abbreviation_by_date", "abbreviation_transition"],
            )
        )
        self.assertEqual(
            (old["eli"], old["flags"]),
            ("DU/2004/177", ["abbreviation_by_date", "previous_code_by_article"]),
        )
        chained = extract(
            "Art. 2, art. 10 w związku z art. 31 oraz z art. 92 Konstytucji.",
            None,
            FIX["ctx"],
            self.targets,
        )
        self.assertEqual({x["target_eli"] for x in chained}, {"DU/1997/483"})

    def test_hostile_text_does_not_raise(self):
        from tools.judgment_links import Targets, extract

        ctx = FIX["ctx"]
        for text in (
            "art.",
            "§",
            "art. 5 ustawy z dnia 99 marca 2010 r. (Dz. U. poz. )",
            "art. 1–",
            "Art. 9999999 k.p.a.",
        ):
            extract(text, None, ctx, Targets(FIX["release"], ctx))


class VersionFlagTests(unittest.TestCase):
    def test_unified_text_amended_after_judgment(self):
        from tools.judgment_links import version_flags

        ctx = FIX["ctx"]
        ctx.amendments["DU/1974/141"] = ["2025-01-10"]
        try:
            self.assertEqual(
                version_flags(ctx, "DU/1974/141", "2024-05-01"),
                ["target_amended_after_judgment", "target_version_differs"],
            )
            self.assertEqual(version_flags(ctx, "DU/1974/141", "2025-06-01"), [])
        finally:
            ctx.amendments.pop("DU/1974/141")
        self.assertEqual(
            version_flags(ctx, "DU/2010/857", "2024-05-01"),
            ["target_original_amended", "target_version_differs"],
        )
        self.assertEqual(
            version_flags(ctx, "DU/1964/93", "2024-05-01"), []
        )  # not local


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_judgments_index as tji
        from tools.judgment_links import build
        from tools.judgments_dedup import run as dedup
        from tools.judgments_index import build as build_index

        root = FIX["root"] / "j"
        root.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            judgments = tji.write_sources(root)
            dedup(root, judgments / "judgments.sqlite", root / "dedup", workers=1)
            build_index(
                judgments,
                root,
                root / "index",
                root / "dedup",
                [],
                1,
                date(2026, 12, 15),
            )
            cls.summary = build(
                FIX["release"],
                root / "index",
                judgments,
                root,
                root / "index" / "links.sqlite",
                None,
                1,
            )
        with sqlite3.connect(judgments / "judgments.sqlite") as db:
            cls.ids = dict(db.execute("SELECT source_id,rowid FROM documents"))
        cls.db = root / "index" / "links.sqlite"
        cls.judgments, cls.root = judgments, root

    def test_summary(self):
        self.assertEqual(self.summary["plan"]["scope"], "full")
        self.assertGreater(self.summary["by_status"]["resolved"], 0)
        meta = (
            sqlite3.connect(self.db)
            .execute("SELECT value FROM meta WHERE key='release'")
            .fetchone()
        )
        self.assertEqual(meta[0], "release")

    def test_judgment_to_provisions(self):
        from tools.judgment_links import judgment_provisions

        r = judgment_provisions(self.db, self.ids["C8"])
        self.assertTrue(r["processed"])
        [link] = [x for x in r["links"] if x["target_eli"] == "DU/1964/93"]
        self.assertEqual(
            link["status"], "act_not_local"
        )  # k.c. not in the test release
        self.assertIn("Sąd stosuje", r["note"])
        r = judgment_provisions(self.db, self.ids["C1"])
        unit = next(x for x in r["links"] if x["status"] == "resolved")
        self.assertEqual(unit["target_unit_id"], "DU/1974/141:art-52")
        self.assertEqual(unit["version"]["judgment_date"], "2023-05-10")
        self.assertEqual(unit["version"]["target_text"], "tekst ujednolicony ELI")
        self.assertFalse(judgment_provisions(self.db, 999999)["processed"])
        with self.assertRaises(ValueError):
            judgment_provisions(self.db, self.ids["C1"], status="nope")

    def test_provision_to_judgments_collapsed(self):
        from tools.judgment_links import provision_judgments

        ids = self.ids
        r = provision_judgments(self.db, "DU/1974/141:art-52")
        shown = {x["id"] for x in r["results"]}
        # C1, C3 and SAOS 1 are one cluster; C2 (uncertain) stays separate
        self.assertEqual(len(shown), 2)
        self.assertIn(ids["C2"], shown)
        rep = next(x for x in r["results"] if x.get("also_in"))
        self.assertEqual(
            {rep["id"]} | {m["id"] for m in rep["also_in"]},
            {ids["C1"], ids["C3"], ids["1"]},
        )
        flat = provision_judgments(self.db, "DU/1974/141:art-52", collapse=False)
        self.assertEqual(flat["total"], 4)
        act = provision_judgments(self.db, "DU/1960/168")
        self.assertEqual(act["level"], "act")
        self.assertEqual(act["total"], 2)
        page = provision_judgments(self.db, "DU/1974/141:art-52", limit=1, offset=1)
        self.assertEqual(len(page["results"]), 1)
        with self.assertRaises(ValueError):
            provision_judgments(self.db, "DU/1974/141", limit=0)

    def test_release_check(self):
        from tools.judgment_links import check

        check(self.db, FIX["release"])
        other = FIX["root"] / "other"
        other.mkdir()
        with sqlite3.connect(other / "identity.sqlite") as db:
            db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO meta VALUES('units_sha256','x')")
        with self.assertRaises(ValueError):
            check(self.db, other)


@unittest.skipUnless(HAS_ARROW, "install the audit extra")
class InterfaceTests(unittest.IsolatedAsyncioTestCase):
    """CLI, MCP and web read the same shared functions (find, read, judgment_links)."""

    @classmethod
    def setUpClass(cls):
        from tools.search_judgments import build as build_fts

        cls.build = BuildTests
        if not hasattr(BuildTests, "db"):
            BuildTests.setUpClass()
        b = BuildTests
        if not (b.judgments / "fts" / "catalog.sha256").exists():
            quiet = contextlib.redirect_stdout(io.StringIO())
            with quiet, contextlib.redirect_stderr(io.StringIO()):  # legacy shards
                build_fts(
                    b.root, b.judgments / "judgments.sqlite", b.judgments / "fts", 1
                )

    def env(self):
        from unittest import mock

        index = str(self.build.root / "index")
        return mock.patch.dict(os.environ, {"LEXSCOPE_JUDGMENTS_INDEX": index})

    def test_locate_index_guards_the_catalogue(self):
        from tools.search_judgments import locate_index

        with self.env():
            self.assertEqual(
                locate_index(self.build.judgments), self.build.root / "index"
            )
        other = FIX["root"] / "elsewhere"
        (other / "judgments").mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(other / "judgments" / "judgments.sqlite") as db:
            db.execute("CREATE TABLE IF NOT EXISTS documents(x)")
        with self.env():  # an index of another catalogue is not used silently
            self.assertIsNone(locate_index(other / "judgments"))
            with self.assertRaises(ValueError):
                locate_index(other / "judgments", self.build.root / "index")

    async def test_mcp_and_web_agree(self):
        from tools.explorer import Explorer
        from tools.judgment_links import judgment_provisions, provision_judgments
        from tools.mcp_tools import build_server
        from tools.search_judgments import find
        from tools.viewer import Viewer

        b, app = self.build, Explorer(FIX["release"])
        with self.env():
            server = build_server(
                FIX["release"] / "acts.sqlite", b.judgments, b.root, app
            )
            viewer = Viewer(app, b.judgments, b.root)
        names = {t.name for t in await server.list_tools()}
        self.assertLessEqual(
            {"search_judgments", "judgment_provisions", "provision_judgments"}, names
        )

        async def call(name, **args):
            result = await server.call_tool(name, args)
            self.assertFalse(result.isError, result.content)
            return result.structuredContent

        index = b.root / "index"
        shared = find(b.judgments, "zachowek", index=index, court="powszechne", limit=5)
        mcp = await call(
            "search_judgments", query="zachowek", court="powszechne", limit=5
        )
        web = viewer.route("judgments", {"q": "zachowek", "court": "powszechne"})
        ids = [r["id"] for r in shared["results"]]
        self.assertEqual([r["catalog_rowid"] for r in mcp["results"]], ids)
        self.assertEqual([r["id"] for r in web["results"]][:5], ids)
        self.assertTrue(mcp["results"][0]["judgment_id"].startswith("judgment:"))
        filters_only = await call("search_judgments", document_type="uchwała")
        self.assertEqual(filters_only["total"], 1)
        bad = await server.call_tool(
            "search_judgments", {"query": "x", "date_from": "2020-13"}
        )
        self.assertTrue(bad.isError)

        rid = b.ids["C1"]
        jid = "judgment:pl-court-enriched:C1"
        mine = await call("judgment_provisions", judgment_id=jid)
        want = judgment_provisions(b.db, rid)
        self.assertEqual(
            [x["id"] for x in mine["links"]], [x["id"] for x in want["links"]]
        )
        self.assertEqual(mine["judgment"]["judgment_id"], jid)
        self.assertEqual(
            viewer.route("judgment-links", {"id": str(rid)})["links"], want["links"]
        )
        cited = await call("provision_judgments", target="DU/1974/141:art-52")
        want = provision_judgments(b.db, "DU/1974/141:art-52")
        self.assertEqual(
            [x["id"] for x in cited["results"]], [x["id"] for x in want["results"]]
        )
        self.assertTrue(all(x["kind"] == "judgment" for x in cited["results"]))
        web = viewer.route("unit-judgments", {"id": "DU/1974/141:art-52"})
        self.assertEqual(
            [x["id"] for x in web["results"]], [x["id"] for x in want["results"]]
        )
        self.assertTrue(viewer.info["judgment_links"])


if __name__ == "__main__":
    unittest.main()
