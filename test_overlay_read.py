"""Reading with the sync overlay (beta.3 U05) and the MCP sync tools (U06).

A tiny installation D is built with test_eli_changes.make_base (plus a Kodeks pracy act)
and synced once with the recorded ELI records of test_overlay (fake ELI, fake PDF text),
so the overlay holds: two new acts with text (DU/2026/1686 amending DU/2004/880,
DU/2026/1695), one new act without a text layer (DU/2026/1709, needs_ocr), a replaced
unified text (DU/1997/724, new Art. 2a) and a repealed base act (DU/2006/1496). Offline:
the ELI changes feed for check_law_changes is a fake transport.
"""

import asyncio
import hashlib
import importlib.util
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from test_eli_changes import (
    BASE_ACTS,
    RECORDED,
    FakeEli,
    client,
    fake_extract,
    fake_pdf,
    make_base,
)
from test_overlay import PDFS, TODAY, tree_hashes
from tools import eli_changes as ec
from tools import overlay as ov
from tools import qwen, qwen_blocks, retrieval, semantic, sync_read, sync_vectors
from tools.explorer import Explorer
from tools.mcp_tools import INSTRUCTIONS, build_server
from tools.relations import SCHEMA as RELATIONS_SCHEMA

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
TEXT_KP = (
    "USTAWA\nz dnia 26 czerwca 1974 r.\nKodeks pracy\f"
    "Art. 1. Kodeks pracy określa prawa i obowiązki pracowników i pracodawców.\n"
    "Art. 52. § 1. Pracodawca może rozwiązać umowę o pracę bez wypowiedzenia z winy "
    "pracownika w razie ciężkiego naruszenia podstawowych obowiązków pracowniczych.\f"
)
ACTS = {
    **BASE_ACTS,
    "DU/1974/141": (
        "Ustawa",
        "statute",
        "U",
        "akt posiada tekst jednolity",
        "2026-12-05T09:00:00",
        None,
        "Ustawa z dnia 26 czerwca 1974 r. - Kodeks pracy",
        TEXT_KP,
    ),
}
# A record ELI publishes after the sync: an act amending the Kodeks pracy.
LATER = {
    "ELI": "DU/2026/1800",
    "publisher": "DU",
    "type": "Ustawa",
    "title": "Ustawa z dnia 10 grudnia 2026 r. o zmianie ustawy - Kodeks pracy",
    "status": "obowiązujący",
    "inForce": "IN_FORCE",
    "promulgation": "2026-12-20",
    "announcementDate": "2026-12-10",
    "entryIntoForce": "2027-01-04",
    "changeDate": "2026-12-20T10:00:00",
    "textPDF": True,
    "texts": [{"fileName": "D20261800.pdf", "type": "O"}],
    "references": {"Akty zmienione": [{"id": "DU/1974/141", "date": "2027-01-04"}]},
}
FIX = {}


def coverage_table(release):
    """relations.sqlite with the coverage table of tools.relations (badges)."""
    with closing(sqlite3.connect(release / "relations.sqlite")) as db:
        create = [
            s.strip() for s in RELATIONS_SCHEMA.split(";") if "TABLE coverage" in s
        ]
        db.execute(create[0])
        db.commit()


def setUpModule():
    FIX["tmp"] = tempfile.TemporaryDirectory()
    target = Path(FIX["tmp"].name) / "D z ł"
    rel = make_base(target, ACTS)
    coverage_table(rel)
    (rel / "sync.json").write_text(
        json.dumps(
            {
                "as_of": "2026-12-16",
                "selected": len(ACTS),
                "by_kind": {"statute": 5, "regulation": 1},
                "years_present": [],
                "missing_years": [],
                "incomplete_years": [],
                "bad_files": [],
                "duplicate_eli": [],
            }
        )
    )
    with patch.object(ov, "EXTRACT", fake_extract):
        out = ov.sync(
            target,
            client(FakeEli(RECORDED["items"], PDFS)),
            log=lambda m: None,
            today=TODAY,
        )
    assert out["ok"] and out["retry"], out  # DU/2026/1709 waits (needs OCR)
    FIX["target"], FIX["release"] = target, rel


def tearDownModule():
    FIX["tmp"].cleanup()


def base_fragment(rel, eli, label):
    with closing(sqlite3.connect(rel / "units.sqlite")) as db:
        return db.execute(
            "SELECT id FROM units WHERE eli=? AND label=?", (eli, label)
        ).fetchone()[0]


def call(server, name, **args):
    result = asyncio.run(server.call_tool(name, args))
    return result


class FakeVectors:
    """Vector index returning fixed base rowids (all units of the base)."""

    def __init__(self, rowids):
        self.rowids = rowids

    def search(self, q, k):
        return {r: (0.9 - i / 1000, 0) for i, r in enumerate(self.rowids[:k])}

    def chunk_span(self, text, token_offset):
        return None


class Reading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Explorer(FIX["release"])

    def test_overlay_loaded(self):
        sync = self.app.sync
        self.assertIsNotNone(sync)
        self.assertIsNone(self.app.finder.sync_warning)
        self.assertEqual(sync.shadowed, {"DU/1997/724"})
        self.assertIn("DU/2026/1686", sync.new_titles)
        self.assertIn("DU/2006/1496", self.app.finder.history)
        self.assertIn("DU/2026/1686", self.app.finder.titles)

    def test_new_act_text_search_and_unit(self):
        found = self.app.find("krajobrazowych", 10, "text")
        hits = [(r["origin"], r["eli"]) for r in found["results"]]
        self.assertEqual(hits, [("sync", "DU/2026/1686")])
        hit = found["results"][0]
        self.assertEqual(hit["unit_id"], "DU/2026/1686:art-1")
        self.assertTrue(hit["sync"]["new_after_base"])
        self.assertEqual(found["sync"]["hits_from_sync"], 1)
        u = self.app.unit(hit["unit_id"])
        self.assertEqual((u["origin"], u["id"]), ("sync", hit["id"]))
        self.assertIn("parków krajobrazowych", u["body"])
        self.assertTrue(any("po wydaniu bazowym" in c for c in u["sync"]["caveats"]))
        units = self.app.contents("DU/2026/1686")
        self.assertEqual(units["origin"], "sync")
        self.assertEqual(units["units"][1]["unit_id"], "DU/2026/1686:art-1")
        # address of a new act, history and explore of a unit new in the overlay
        found = self.app.find("DU/2026/1686 art 2")
        self.assertEqual(found["mode"], "address")
        self.assertEqual(found["results"][0]["origin"], "sync")
        h = self.app.unit_history("DU/2026/1686:art-1")
        self.assertEqual(h["revisions"][0]["release"], "sync:gen-0001")
        ctx = self.app.explore("DU/2026/1686:art-1")
        self.assertEqual(ctx["unit"]["origin"], "sync")
        self.assertTrue(ctx["sync"]["caveats"])
        self.assertIsNone(self.app.version("DU/2026/1686")["category"])
        self.assertEqual(
            self.app.act_history("DU/2026/1686")["revisions"][0]["origin"], "sync"
        )

    def test_new_act_titles(self):
        acts = self.app.acts("zmianie ustawy o ochronie przyrody")["results"]
        top = acts[0]
        self.assertEqual(
            (top["eli"], top["origin"], top["status"]),
            ("DU/2026/1686", "sync", "obowiązujący"),
        )
        # an act known only from ELI metadata (no text layer): found, no units
        acts = self.app.acts("usprawnieniu procesu inwestycyjnego")["results"]
        self.assertEqual(acts[0]["eli"], "DU/2026/1709")
        self.assertIn("needs_ocr", acts[0]["sync"]["caveats"][0])
        self.assertEqual(self.app.contents("DU/2026/1709")["total"], 0)

    def test_replaced_text_one_copy_stable_id(self):
        found = self.app.find("istota żyjąca odczuwania cierpienia", 20, "text")
        rows = [(r["origin"], r["eli"], r["label"]) for r in found["results"]]
        self.assertEqual(rows, [("sync", "DU/1997/724", "Art. 1")])
        found = self.app.find("uwięzi", 20, "text")
        self.assertEqual(found["results"][0]["origin"], "sync")
        self.assertEqual(found["results"][0]["label"], "Art. 2a")
        # the base fragment ID of Art. 1 resolves to the overlay unit, same unit_id
        frag = base_fragment(FIX["release"], "DU/1997/724", "Art. 1")
        u = self.app.unit(frag)
        self.assertEqual(u["origin"], "sync")
        self.assertNotEqual(u["id"], frag)
        self.assertEqual(u["resolved_from"], frag)
        self.assertEqual(u["unit_id"], "DU/1997/724:art-1")
        self.assertEqual(self.app.unit("DU/1997/724:art-1")["id"], u["id"])
        found = self.app.find("DU/1997/724 art 1")
        self.assertEqual(
            [(r["origin"], r["id"]) for r in found["results"]], [("sync", u["id"])]
        )
        outline = self.app.outline("DU/1997/724")
        self.assertIn("Art. 2a", [r["label"] for r in outline["units"]])
        self.assertTrue(
            outline["sync"]["caveats"][0].startswith("Akt zsynchronizowany")
        )
        h = self.app.unit_history("DU/1997/724:art-1")
        self.assertEqual(
            [r["release"] for r in h["revisions"]], ["test-base", "sync:gen-0001"]
        )

    def test_repealed_hidden_by_default(self):
        q = "Czas służby funkcjonariusza"
        default = self.app.find(q, 20, "text")
        self.assertNotIn("DU/2006/1496", [r["eli"] for r in default["results"]])
        hist = self.app.find(q, 20, "text", history=True)
        rows = [r for r in hist["results"] if r["eli"] == "DU/2006/1496"]
        self.assertTrue(rows)
        self.assertEqual(rows[0]["scope"], "history")
        self.assertEqual(rows[0]["origin"], "base")
        self.assertIn("uchylony", rows[0]["sync"]["caveats"][0])
        # an explicit address still reaches it
        found = self.app.find("DU/2006/1496 § 1")
        self.assertEqual(found["results"][0]["eli"], "DU/2006/1496")

    def test_amended_act_caveat(self):
        u = self.app.unit("DU/2004/880:art-1")
        self.assertEqual(u["origin"], "base")
        self.assertEqual(u["sync"]["amended_after_base_by"][0]["eli"], "DU/2026/1686")
        self.assertTrue(
            any(
                "Zmieniony po wydaniu bazowym aktem DU/2026/1686" in c
                and "tekst w bazie sprzed zmiany" in c
                for c in u["sync"]["caveats"]
            ),
            u["sync"],
        )
        found = self.app.find("cele zasady formy ochrony przyrody", 5, "text")
        hit = next(r for r in found["results"] if r["eli"] == "DU/2004/880")
        self.assertIn("amended_after_base_by", hit["sync"])

    def test_semantic_never_returns_shadowed_base_vectors(self):
        with closing(sqlite3.connect(FIX["release"] / "units.sqlite")) as db:
            rows = db.execute("SELECT rowid,eli FROM units ORDER BY rowid").fetchall()
        app = Explorer(FIX["release"])
        app.finder.vectors = FakeVectors([r for r, _ in rows])
        shadowed = {r for r, e in rows if e == "DU/1997/724"}
        self.assertTrue(shadowed)
        for mode in ("semantic", "hybrid"):
            found = app.find("zwierzę ochrona", 50, mode)
            elis = [(r["origin"], r["eli"]) for r in found["results"]]
            self.assertNotIn(("base", "DU/1997/724"), elis, mode)
            self.assertFalse(
                {r["id"] for r in found["results"]}
                & {base_fragment(FIX["release"], "DU/1997/724", "Art. 1")}
            )
            self.assertIn("tylko wyszukiwanie tekstowe", found["sync"]["semantic_note"])
        found = app.find("zwierzę", 50, "semantic")
        self.assertTrue(all(r["origin"] == "base" for r in found["results"]))

    def test_coverage_and_status(self):
        cov = self.app.coverage()
        s = cov["sync"]
        self.assertEqual(s["read_check"], "ok")
        self.assertEqual(s["dates"]["base_as_of"], "2026-12-16")
        self.assertTrue(s["dates"]["last_successful_sync"])
        state = json.loads((FIX["target"] / "sync/state.json").read_text())
        self.assertEqual(s["dates"]["last_eli_check"], state["last_check"])
        self.assertEqual(s["dates"]["eli_cursor"], "2026-12-18T12:10:31")
        self.assertEqual(s["overlay"]["generation"], "gen-0001")
        self.assertEqual(s["retry_queue"]["by_reason"], {"needs_ocr": 1})
        summary = sync_read.summary(target=FIX["target"])
        self.assertEqual(summary["dates"], s["dates"])
        out = subprocess.run(
            [sys.executable, CLI, "status", "--target", str(FIX["target"]), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        inst = json.loads(out.stdout)["installation"]
        self.assertEqual(inst["sync"]["overlay"]["generation"], "gen-0001")


class Cli(unittest.TestCase):
    def run_cli(self, *args, target=None):
        return subprocess.run(
            [sys.executable, CLI, "--target", str(target or FIX["target"]), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_find_unit_acts(self):
        out = self.run_cli("find", "krajobrazowych", "--mode", "text")
        self.assertEqual(out.returncode, 0, out.stderr)
        found = json.loads(out.stdout)
        self.assertEqual(found["results"][0]["eli"], "DU/2026/1686")
        self.assertEqual(found["results"][0]["origin"], "sync")
        out = self.run_cli("unit", "DU/1997/724:art-2a")
        self.assertEqual(json.loads(out.stdout)["origin"], "sync")
        out = self.run_cli("acts", "zmianie ustawy o ochronie przyrody")
        self.assertEqual(json.loads(out.stdout)["results"][0]["eli"], "DU/2026/1686")
        out = self.run_cli("find", "art 52 kp", "--mode", "text")
        self.assertEqual(json.loads(out.stdout)["results"][0]["origin"], "base")


class Broken(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "D"
        shutil.copytree(FIX["target"], self.target)
        self.rel = self.target / "releases" / "r1"
        self.gen = self.target / "sync" / "gen-0001"

    def tearDown(self):
        self.tmp.cleanup()

    def check_ignored(self):
        app = Explorer(self.rel)
        self.assertIsNone(app.sync)
        warning = app.finder.sync_warning
        self.assertEqual(warning["code"], "sync_overlay_ignored")
        found = app.find("istota żyjąca odczuwania cierpienia", 10, "text")
        self.assertEqual(
            [(r["origin"], r["eli"]) for r in found["results"]],
            [("base", "DU/1997/724")],
        )
        self.assertFalse(found["sync"]["active"])
        self.assertNotIn("DU/2026/1686", app.finder.titles)
        return app

    def test_lookup_mismatch(self):
        with closing(sqlite3.connect(self.gen / "lookup.sqlite")) as db:
            db.execute("UPDATE metadata SET units='0'")
            db.commit()
        self.check_ignored()
        out = subprocess.run(
            [sys.executable, CLI, "--target", str(self.target), "find", "zwierzę"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("sync: Nakładka synchronizacji gen-0001", out.stderr)
        self.assertEqual(sync_read.summary(target=self.target)["read_check"], "ignored")

    def test_damaged_file_and_missing_generation(self):
        (self.gen / "units.sqlite").write_bytes(b"not a database" * 100)
        self.check_ignored()
        shutil.rmtree(self.gen)
        app = Explorer(self.rel)
        self.assertIsNone(app.sync)
        self.assertEqual(app.finder.sync_warning["code"], "sync_overlay_ignored")

    def test_rolled_back_to_base(self):
        (self.target / "sync" / "ACTIVE").write_text("\n")
        app = Explorer(self.rel)
        self.assertIsNone(app.sync)
        self.assertIsNone(app.finder.sync_warning)
        found = app.find("zwierzę", 5, "text")
        self.assertNotIn("sync", found)
        self.assertNotIn("origin", found["results"][0])


class McpSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Explorer(FIX["release"])

    def server(self, fake=None):
        factory = (lambda: client(fake)) if fake is not None else None
        return build_server(
            FIX["release"] / "acts.sqlite", app=self.app, changes_client=factory
        )

    def test_find_get_acts(self):
        s = self.server()
        found = call(s, "find_units", query="krajobrazowych", mode="text")
        self.assertFalse(found.isError, found.content)
        hit = found.structuredContent["results"][0]
        self.assertEqual(
            (hit["origin"], hit["unit_id"]), ("sync", "DU/2026/1686:art-1")
        )
        unit = call(s, "get_unit", unit_id=hit["fragment_id"]).structuredContent
        self.assertEqual(unit["unit_id"], "DU/2026/1686:art-1")
        self.assertIn("krajobrazowych", unit["body"])
        acts = call(s, "find_acts", query="ochronie przyrody zmianie").structuredContent
        self.assertEqual(acts["results"][0]["eli"], "DU/2026/1686")
        frag = "fragment:" + base_fragment(FIX["release"], "DU/1997/724", "Art. 3")
        unit = call(s, "get_unit", unit_id=frag).structuredContent
        self.assertEqual(
            (unit["origin"], unit["unit_id"]), ("sync", "DU/1997/724:art-3")
        )
        cov = call(s, "get_coverage").structuredContent
        self.assertTrue(cov["server"]["sync_overlay"]["active"])
        self.assertIn("get_sync_status", cov["server"]["tools"])

    def test_sync_status_and_update_info(self):
        s = self.server()
        st = call(s, "get_sync_status")
        self.assertFalse(st.isError, st.content)
        st = st.structuredContent
        self.assertEqual(st["kind"], "sync_status")
        self.assertEqual(
            set(st["dates"]),
            {
                "base_as_of",
                "overlay_generation_created",
                "last_successful_sync",
                "last_eli_check",
                "eli_cursor",
            },
        )
        self.assertEqual(st["overlay"]["new_acts"], 3)
        self.assertEqual(st["retry_queue"]["total"], 1)
        self.assertTrue(st["served"]["active"])
        self.assertIn("--yes", st["commands"]["sync_law"]["command"])
        info = call(s, "get_update_info").structuredContent
        self.assertEqual(info["schema"], "lexscope-update-info-1")
        self.assertIn("sync_law", info["commands"])
        self.assertIn("update_program", info["commands"])

    def test_check_law_changes_reads_only(self):
        before = tree_hashes(FIX["target"])
        fake = FakeEli([*RECORDED["items"], LATER])
        s = self.server(fake)
        out = call(s, "check_law_changes", act="Kodeks pracy")
        self.assertFalse(out.isError, out.content)
        r = out.structuredContent
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["act"]["eli"], "DU/1974/141")
        self.assertEqual([i["eli"] for i in r["items"]], ["DU/2026/1800"])
        item = r["items"][0]
        self.assertEqual(item["relation_to_act"], "amends")
        self.assertEqual(item["kind"], "new_amending_act")
        self.assertEqual(item["dates"]["entry_into_force"], "2027-01-04")
        self.assertEqual(item["dates"]["change_date"], "2026-12-20T10:00:00")
        self.assertEqual(item["link"], ec.link("DU/2026/1800"))
        self.assertEqual(item["local"]["in_base"], "absent")
        self.assertEqual(r["feed"]["not_yet_in_local_base"], 1)
        self.assertFalse(r["request"]["wrote_files"])
        self.assertIn("sync", r["next"]["sync_law"])
        # all changes since the last sync, and an explicit date window
        out = call(s, "check_law_changes").structuredContent
        self.assertEqual(out["total"], 1)
        out = call(
            s, "check_law_changes", since="2026-12-15", kinds=["repealed"]
        ).structuredContent
        self.assertIn("DU/2006/1496", [i["eli"] for i in out["items"]])
        self.assertTrue(out["items"][0]["local"]["already_synced"])
        # only the ELI feed was asked, with since/limit/offset only
        self.assertTrue(fake.calls)
        for url in fake.calls:
            self.assertTrue(url.startswith(ec.API + "changes/acts?"), url)
            query = url.split("?", 1)[1]
            self.assertEqual(
                {p.split("=")[0] for p in query.split("&")},
                {"since", "limit", "offset"},
            )
            for word in ("Kodeks", "pracy", "kodeks", "141"):
                self.assertNotIn(word, url)
        # nothing written: the whole installation, state.json included
        self.assertEqual(tree_hashes(FIX["target"]), before)

    def test_check_law_changes_errors(self):
        fake = FakeEli([])
        fake.offline = True
        s = self.server(fake)
        with patch("time.sleep"):
            out = call(s, "check_law_changes").structuredContent
        self.assertEqual(out["status"], "offline")
        bad = call(self.server(FakeEli([])), "check_law_changes", since="2026-13-40")
        self.assertTrue(bad.isError)
        gone = call(
            self.server(FakeEli([])), "check_law_changes", act="zupełnie nieistniejący"
        ).structuredContent
        self.assertIsNone(gone["act"]["eli"])
        self.assertEqual(gone["items"], [])

    def test_not_an_installation(self):
        # a release folder outside D/releases: sync tools say so, no crash
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rel = Path(tmp.name) / "plain"
        shutil.copytree(FIX["release"], rel)
        app = Explorer(rel)
        s = build_server(rel / "acts.sqlite", app=app)
        st = call(s, "get_sync_status").structuredContent
        self.assertFalse(st["installation"])
        err = call(s, "check_law_changes")
        self.assertTrue(err.isError)
        self.assertIn("unavailable", err.content[0].text)


PHRASES = {
    "Zaktualizuj mi LexScope": ("get_update_info", "update_program"),
    "Zrób synchronizację prawa": ("get_update_info", "sync_law"),
    "Pobierz najnowsze ustawy i rozporządzenia": ("get_update_info", "sync_law"),
    "Co się zmieniło w prawie": ("check_law_changes", "get_sync_status"),
    "Czy mam najnowsze": ("check_law_changes", "get_sync_status"),
    "Sprawdź, co nowego w Dzienniku Ustaw": ("check_law_changes",),
    "Czy coś się zmieniło w Kodeksie pracy": ("check_law_changes",),
}


class Instructions(unittest.TestCase):
    """A new conversation sees only the tools and these instructions: each of the
    owner's seven requests must lead to a named tool or command."""

    def test_routing_in_instructions(self):
        for phrase, tools in PHRASES.items():
            self.assertIn(phrase, INSTRUCTIONS)
            # the tool is named in the same sentence group as the phrase
            part = INSTRUCTIONS[INSTRUCTIONS.index(phrase) :]
            for name in tools:
                self.assertIn(name, part[:900], (phrase, name))
        for word in ("terminal", "Codex", "Claude Code", "consent", "never change"):
            self.assertIn(word, INSTRUCTIONS)

    def test_tool_descriptions(self):
        s = build_server(FIX["release"] / "acts.sqlite", app=Explorer(FIX["release"]))
        tools = {t.name: t for t in asyncio.run(s.list_tools())}
        d = tools["check_law_changes"].description
        for phrase in (
            "Co się zmieniło w prawie",
            "co nowego w Dzienniku Ustaw",
            "Czy mam najnowsze przepisy",
            "Kodeksie pracy",
        ):
            self.assertIn(phrase, d)
        self.assertTrue(tools["check_law_changes"].annotations.openWorldHint)
        self.assertTrue(tools["check_law_changes"].annotations.readOnlyHint)
        d = tools["get_update_info"].description
        for phrase in ("Zaktualizuj mi LexScope", "Zrób synchronizację prawa"):
            self.assertIn(phrase, d)
        self.assertIn("Pobierz najnowsze ustawy", d)
        self.assertFalse(tools["get_sync_status"].annotations.openWorldHint)
        self.assertFalse(tools["get_update_info"].annotations.openWorldHint)


class Stdio(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_over_stdio_with_target(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        config = StdioServerParameters(
            command=sys.executable,
            args=[CLI, "--target", str(FIX["target"]), "mcp"],
        )
        with tempfile.TemporaryFile("w+") as log:
            async with (
                stdio_client(config, log) as (r, w),
                ClientSession(r, w) as s,
            ):
                init = await s.initialize()
                self.assertIn("check_law_changes", init.instructions)
                names = {t.name for t in (await s.list_tools()).tools}
                self.assertLessEqual(
                    {"get_sync_status", "check_law_changes", "get_update_info"}, names
                )
                res = await s.call_tool(
                    "find_units", {"query": "uwięzi", "mode": "text"}
                )
                hit = res.structuredContent["results"][0]
                self.assertEqual(
                    (hit["origin"], hit["unit_id"]), ("sync", "DU/1997/724:art-2a")
                )


# --------------------------------------------------------------------------- U09 ranking

HAS_NUMPY = bool(importlib.util.find_spec("numpy"))
HAS_MORFEUSZ = bool(importlib.util.find_spec("morfeusz2"))
# Base acts competing with the new act DU/2026/1686 ("zmiany dotyczące parków
# krajobrazowych"): consolidated texts (prior 1.28) full of the same common words.
FILLERS = {
    f"DU/2015/{100 + i}": (
        "Ustawa",
        "statute",
        "U",
        "akt posiada tekst jednolity",
        f"2026-12-0{1 + i % 5}T09:00:00",
        None,
        f"Ustawa z dnia 1 lipca 2015 r. o parkach miejskich nr {i}",
        (
            "USTAWA\nz dnia 1 lipca 2015 r.\no parkach miejskich\f"
            "Art. 1. Zmiana dotycząca parku miejskiego wymaga zgody rady. Zmiana "
            f"dotycząca parku wiejskiego wymaga zgody wójta. Zmiany dotyczące parków "
            f"ogłasza się. Zmiany dotyczące parku {i} ogłasza starosta.\f"
            "Art. 2. Ustawa wchodzi w życie po upływie 14 dni.\f"
        ),
    )
    for i in range(8)
}


class Ranking(unittest.TestCase):
    """U09 task 1: base and overlay hits merged by BM25 on the statistics of the whole
    law (overlay_bm25), no future-entry prior for new acts, title-match boost."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        target = Path(cls.tmp.name) / "D"
        rel = make_base(target, {**ACTS, **FILLERS})
        coverage_table(rel)
        with patch.object(ov, "EXTRACT", fake_extract):
            out = ov.sync(
                target,
                client(FakeEli(RECORDED["items"], PDFS)),
                log=lambda m: None,
                today=TODAY,
                vectors=False,
            )
        assert out["ok"], out
        cls.rel = rel
        cls.app = Explorer(rel)
        cls.base = Explorer(rel)
        f = cls.base.finder
        f.sync, f.titles, f.history = None, dict(f.base_titles), set(f.base_history)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def ids(self, found):
        return [(r.get("origin"), r["eli"], r["label"]) for r in found["results"]]

    def test_weak_overlay_hit_no_longer_interleaved(self):
        # no unit has every word: relaxed OR; the overlay hit (only "prowadzenia")
        # used to enter at rank 2 as the head of its own RRF list
        q = "ograniczenia prowadzenia działalności gospodarczej posłów xyzzy"
        found = self.app.find(q, 10, "text")
        alone = self.base.find(q, 10, "text")
        self.assertTrue(found["relaxed"])
        base_hits = [h for h in self.ids(found) if h[0] == "base"]
        self.assertEqual(
            [h[1:] for h in base_hits[:3]], [h[1:] for h in self.ids(alone)[:3]]
        )
        self.assertEqual(self.ids(found)[:3], base_hits[:3])
        self.assertIn(("sync", "DU/2026/1695", "§ 1"), self.ids(found))

    def test_base_only_query_unchanged(self):
        for mode in ("text", "inflected") if HAS_MORFEUSZ else ("text",):
            q = "pracodawca może rozwiązać umowę o pracę bez wypowiedzenia"
            found = self.app.find(q, 10, mode)
            alone = self.base.find(q, 10, mode)
            self.assertEqual(
                [h[1:] for h in self.ids(found)], [h[1:] for h in self.ids(alone)]
            )

    @unittest.skipUnless(HAS_MORFEUSZ, "needs morfeusz2 (semantic extra)")
    def test_new_act_first_for_its_words_inflected(self):
        with closing(sqlite3.connect(self.app.sync.units)) as db:
            flags = db.execute(
                "SELECT flags FROM units WHERE eli='DU/2026/1686' AND label='Art. 1'"
            ).fetchone()[0]
        self.assertIn("future_entry", flags)  # enters into force in 2028
        # other forms than the text: no exact-word or phrase list, inflection only
        found = self.app.find("zmiana dotycząca parku krajobrazowego", 10, "inflected")
        self.assertEqual(self.ids(found)[0], ("sync", "DU/2026/1686", "Art. 1"))

    def test_overlay_bm25_uses_statistics_of_the_whole_law(self):
        """The same document scored in a small overlay full of the query word gets
        about its BM25 in the large index after overlay_bm25."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        doc = "ochrona danych osobowych pracownika w zakładzie pracy"

        def index(path, docs):
            with closing(sqlite3.connect(path)) as db:
                db.execute(
                    "CREATE VIRTUAL TABLE words_current USING fts5(title,body,"
                    f"content='', {retrieval.LOOKUP_TOKENIZER})"
                )
                db.executemany(
                    "INSERT INTO words_current(rowid,title,body) VALUES(?,?,?)",
                    [(i + 1, "", retrieval.fold(d)) for i, d in enumerate(docs)],
                )
                db.commit()
            return sqlite3.connect(path)

        base_docs = [f"przepis numer {i} o drogach i mostach" for i in range(300)] + [
            f"dane osobowe w rejestrze {i}" for i in range(5)
        ]
        over_docs = [f"danych osobowych w rejestrze numer {i}" for i in range(6)] + [
            doc
        ]
        whole = index(tmp / "w.sqlite", base_docs + over_docs)
        base = index(tmp / "b.sqlite", base_docs)
        over = index(tmp / "o.sqlite", over_docs)
        sql = (
            "SELECT bm25(words_current,0.3,1) FROM words_current WHERE "
            "words_current MATCH ? AND rowid=?"
        )
        query = '"danych" OR "osobowych" OR "pracownika"'
        want = whole.execute(sql, (query, len(base_docs) + 7)).fetchone()[0]
        raw = over.execute(sql, (query, 7)).fetchone()[0]
        got = retrieval.overlay_bm25(
            base,
            "words_current",
            over,
            "words_current",
            [["danych"], ["osobowych"], ["pracownika"]],
            0.3,
            [7],
        )[7]
        self.assertGreater(abs(raw - want) / abs(want), 0.25)
        self.assertLess(abs(got - want) / abs(want), 0.15)
        for db in (whole, base, over):
            db.close()

    def test_title_match(self):
        f = self.app.finder
        titled = f._title_match("ustawa o ochronie przyrody zmiany", HAS_MORFEUSZ)
        self.assertTrue(titled("DU/2026/1686"))
        self.assertFalse(titled("DU/1974/141"))
        self.assertIsNone(f._title_match("przyrody", False))  # one keyword: no boost


# --------------------------------------------------------------------------- U09 vectors

MODEL = "qwen3-embedding:0.6b"
DIGEST = "ab" * 32
DIM = 512
TEXT_1800 = (
    "USTAWA\nz dnia 10 grudnia 2026 r.\no zmianie ustawy - Kodeks pracy\f"
    "Art. 1. W ustawie Kodeks pracy dodaje się przepis o pracy zdalnej okazjonalnej "
    "wykonywanej na wniosek pracownika.\nArt. 2. Ustawa wchodzi w życie z dniem "
    "4 stycznia 2027 r.\f"
)


def bow(text):
    """Fake embedding: hashed bag of folded words, L2-normalised (similar words,
    similar vectors), so ranking by the fake model is predictable."""
    v = [0.0] * DIM
    for w in retrieval.WORD.findall(retrieval.fold(text)):
        if len(w) > 3:
            h = hashlib.sha256(w.encode()).digest()
            v[h[0] % DIM] += 1.0
    if not any(v):
        v[0] = 1.0
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v]


class FakeModel:
    """qwen.request stand-in: /api/tags and /api/embed of a local Ollama."""

    def __init__(self, digest=DIGEST, present=True, down=False, fail_after=None):
        self.digest, self.present, self.down = digest, present, down
        self.fail_after = fail_after
        self.embedded = []  # every document sent to /api/embed

    def __call__(self, endpoint, payload=None, timeout=None):
        if self.down:
            raise qwen.OllamaUnavailable("connection refused")
        if endpoint == "tags":
            models = [{"name": MODEL, "digest": self.digest}] if self.present else []
            return {"models": models}
        if self.fail_after is not None and len(self.embedded) >= self.fail_after:
            raise KeyboardInterrupt
        self.embedded.extend(payload["input"])
        return {"embeddings": [bow(t) for t in payload["input"]]}


def install_semantic(target, release):
    """qwen-small for the base release of target, built with the fake model."""
    work = Path(target) / "work"
    work.mkdir()
    with patch.object(qwen, "request", side_effect=FakeModel()):
        qwen.build(release, work / "index.sqlite", MODEL, None, 4)
    folder = semantic.set_dir(target, "qwen-small") / "k1"
    folder.parent.mkdir(parents=True)
    qwen_blocks.export(work / "index.sqlite", release, folder, "e" * 64, "Q8_0")
    (folder.parent / "ACTIVE").write_text("k1\n")
    semantic.write_config(target, semantic={"choice": "small", "set": "qwen-small"})
    shutil.rmtree(work)


@unittest.skipUnless(HAS_NUMPY, "semantic extra")
class OverlayVectors(unittest.TestCase):
    """U09: vectors of overlay units, built by sync through a (fake) local Ollama."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.tmp / "D z ł"
        shutil.copytree(FIX["target"], self.target)
        self.rel = self.target / "releases" / FIX["release"].name
        install_semantic(self.target, self.rel)
        self.gen = self.target / "sync" / "gen-0001"
        self.file = self.gen / "qwen-small.sqlite"

    def model(self, **kw):
        fake = FakeModel(**kw)
        self.enterContext(patch.object(qwen, "request", side_effect=fake))
        return fake

    def overlay_units(self, gen=None):
        with closing(sqlite3.connect(Path(gen or self.gen) / "units.sqlite")) as db:
            return db.execute("SELECT rowid,eli,label,body FROM units").fetchall()

    def app(self):
        app = Explorer(self.rel)
        status = semantic.attach(app, self.rel)
        self.assertTrue(status["ready"], status)
        return app

    def test_vectors_for_overlay_units_only(self):
        fake = self.model()
        out = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertEqual(out["state"], "complete", out)
        units = self.overlay_units()
        self.assertEqual(out["units"], len(units))
        # unchanged units of the replaced DU/1997/724 come from the base index
        self.assertGreaterEqual(out["from_base"], 3)
        self.assertEqual(out["embedded"] + out["from_base"], len(units))
        sent = "\n".join(fake.embedded)
        self.assertIn("Zakazuje się trzymania psów", sent)  # new Art. 2a
        self.assertIn("parków krajobrazowych", sent)  # new act
        self.assertNotIn("Kodeks pracy określa", sent)  # base only
        self.assertNotIn("Zwierzę, jako istota", sent)  # unchanged: copied
        with closing(sqlite3.connect(self.file)) as db:
            have = {r for (r,) in db.execute("SELECT rid FROM units")}
            low = db.execute("SELECT min(rid) FROM vectors").fetchone()[0]
        self.assertEqual(have, {r for r, *_ in units})
        self.assertGreaterEqual(low, ov.FIRST_ROWID)
        # the base files are untouched, a second run does nothing
        again = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertTrue(again["already_complete"])
        st = ov.status(self.target)["overlay"]["vectors"]
        self.assertEqual(st["state"], "complete")
        self.assertEqual(st["units_with_vectors"], len(units))

    def test_time_budget_leaves_a_partial_index_for_the_next_run(self):
        self.model()
        out = sync_vectors.ensure(self.target, log=lambda m: None, budget=-1)
        self.assertEqual(out["state"], "partial", out)
        self.assertLess(out["units_with_vectors"], out["units"])
        self.assertIn("kolejne sync --yes", out["message"])
        again = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertEqual(again["state"], "complete", again)

    def test_sync_without_changes_does_not_embed(self):
        # U11: on a CPU the first vectors take hours; "pobierz najnowsze" with nothing new
        # in ELI must answer at once and only report how far the vectors are
        fake = self.model()

        def again(**kw):
            with patch.object(ov, "EXTRACT", fake_extract):
                return ov.sync(
                    self.target,
                    client(FakeEli(RECORDED["items"], PDFS)),
                    log=lambda m: None,
                    today=TODAY,
                    **kw,
                )

        out = again()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["vectors"]["state"], "missing", out["vectors"])
        self.assertIn("--vectors-minutes 60", out["vectors"]["message"])
        self.assertEqual(fake.embedded, [])
        calls = []
        out = again(vectors=lambda tgt, log: calls.append(tgt) or {"state": "x"})
        self.assertEqual((calls, out["vectors"]), ([self.target], {"state": "x"}))

    def test_resume_after_interruption(self):
        info, _ = sync_vectors.base_index(self.target)
        first = self.model(fail_after=2)
        with self.assertRaises(KeyboardInterrupt):
            sync_vectors.build(self.gen, info, lambda m: None, batch=1)
        done, _ = sync_vectors.progress(self.gen, "qwen-small")
        self.assertEqual(done, 2)  # one-chunk units, one per call
        second = self.model()
        # readers use the finished units already
        app = self.app()
        found = app.find("parków krajobrazowych", 10, "semantic")
        self.assertEqual(found["sync"]["vectors"]["units_with_vectors"], 2)
        self.assertIn("dokończy je kolejne sync --yes", found["sync"]["semantic_note"])
        out = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertEqual(out["state"], "complete", out)
        self.assertEqual(out["embedded"], out["units"] - out["from_base"] - 2)
        both = [
            t for t in first.embedded + second.embedded if not t.startswith("Instruct")
        ]
        self.assertEqual(len(both), len(set(both)))  # nothing embedded twice

    def test_interrupted_step_reported(self):
        self.model(fail_after=0)
        out = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertEqual(out["state"], "interrupted")
        self.assertIn("kolejne sync --yes", out["message"])

    def test_skip_reasons_and_sync_succeeds(self):
        cases = [
            ({"down": True}, "unreachable"),
            ({"present": False}, "missing"),
            ({"digest": "cd" * 32}, "digest_mismatch"),
        ]
        for kw, reason in cases:
            with self.subTest(reason=reason):
                with patch.object(qwen, "request", side_effect=FakeModel(**kw)):
                    out = sync_vectors.ensure(self.target, log=lambda m: None)
                self.assertEqual((out["state"], out["reason"]), ("skipped", reason))
                self.assertIn("tylko wyszukiwanie tekstowe", out["message"])
                self.assertFalse(self.file.exists())
        semantic.write_config(self.target, semantic={"choice": "none"})
        out = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertEqual(out["reason"], "semantic_off")
        semantic.write_config(self.target, semantic={"choice": "small"})
        (semantic.set_dir(self.target, "qwen-small") / "ACTIVE").write_text("")
        out = sync_vectors.ensure(self.target, log=lambda m: None)
        self.assertEqual(out["reason"], "semantic_not_installed")
        # a whole sync with Ollama down: ok, the generation is active, vectors skipped
        (semantic.set_dir(self.target, "qwen-small") / "ACTIVE").write_text("k1\n")
        self.model(down=True)
        out = self.sync_later()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["vectors"]["reason"], "unreachable")
        self.assertIn("wektory: pominięte", ov.human(out))
        app = Explorer(self.rel)
        semantic.attach(app, self.rel)
        found = app.find("praca zdalna okazjonalna", 10, "hybrid")
        self.assertEqual(found["mode"], "inflected" if HAS_MORFEUSZ else "text")
        self.assertIn("tylko wyszukiwanie tekstowe", found["sync"]["semantic_note"])
        self.assertEqual(found["results"][0]["eli"], "DU/2026/1800")

    def sync_later(self):
        pdfs = {**PDFS, ("DU/2026/1800", "O"): fake_pdf(TEXT_1800)}
        with patch.object(ov, "EXTRACT", fake_extract):
            return ov.sync(
                self.target,
                client(FakeEli([*RECORDED["items"], LATER], pdfs)),
                log=lambda m: None,
                today=TODAY,
            )

    def test_merge_and_no_stale_base_vectors(self):
        self.model()
        sync_vectors.ensure(self.target, log=lambda m: None)
        app = self.app()
        found = app.find("zmiany dotyczące parków krajobrazowych", 10, "semantic")
        top = found["results"][0]
        self.assertEqual((top["origin"], top["eli"]), ("sync", "DU/2026/1686"))
        self.assertIn("semantic", top["matches"])
        self.assertIn("char_offset", top)
        note = found["sync"]["semantic_note"]
        self.assertIn("mają wektory", note)
        block = found["sync"]["vectors"]
        self.assertEqual(block["units_with_vectors"], block["units"])
        # shadowed act: only overlay vectors, never the base copy
        shadow = {
            base_fragment(self.rel, "DU/1997/724", label)
            for label in ("Art. 1", "Art. 2", "Art. 3")
        }
        for mode in ("semantic", "hybrid"):
            found = app.find("zwierzę istota żyjąca zdolna do cierpienia", 20, mode)
            hits = [(r["origin"], r["eli"]) for r in found["results"]]
            self.assertIn(("sync", "DU/1997/724"), hits, mode)
            self.assertNotIn(("base", "DU/1997/724"), hits, mode)
            self.assertFalse({r["id"] for r in found["results"]} & shadow, mode)
        # base hits keep their base vectors
        found = app.find(
            "pracodawca rozwiązanie umowy bez wypowiedzenia", 5, "semantic"
        )
        self.assertEqual(found["results"][0]["eli"], "DU/1974/141")
        # a vectors file of another model is not used
        with closing(sqlite3.connect(self.file)) as db:
            spec = json.loads(
                db.execute("SELECT value FROM meta WHERE key='spec'").fetchone()[0]
            )
            spec["ollama_digest"] = "ef" * 32
            db.execute("UPDATE meta SET value=? WHERE key='spec'", (json.dumps(spec),))
            db.commit()
        found = self.app().find("parków krajobrazowych", 10, "semantic")
        self.assertNotIn("DU/2026/1686", [r["eli"] for r in found["results"]])
        self.assertIn("tylko wyszukiwanie tekstowe", found["sync"]["semantic_note"])

    def test_next_generation_reuses_and_rollback_switches_vectors(self):
        fake = self.model()
        sync_vectors.ensure(self.target, log=lambda m: None)
        fake.embedded.clear()
        out = self.sync_later()
        self.assertTrue(out["ok"], out)
        vec = out["vectors"]
        self.assertEqual((vec["state"], vec["generation"]), ("complete", "gen-0002"))
        new = [
            u
            for u in self.overlay_units(self.target / "sync/gen-0002")
            if u[1] == "DU/2026/1800"
        ]
        self.assertEqual(vec["embedded"], len(new))  # only the new act
        self.assertEqual(vec["reused"], vec["units"] - len(new))
        self.assertTrue(
            all(
                "pracy zdalnej" in t or "1800" in t or "Kodeks pracy" in t
                for t in fake.embedded
            )
        )
        q = "pracy zdalnej okazjonalnej wykonywanej na wniosek"
        found = self.app().find(q, 5, "semantic")
        self.assertEqual(found["results"][0]["eli"], "DU/2026/1800")
        self.assertEqual(found["sync"]["generation"], "gen-0002")
        # rollback: gen-0001 with its own vectors, nothing of gen-0002
        self.assertTrue(ov.rollback(self.target)["ok"])
        found = self.app().find(q, 10, "semantic")
        self.assertEqual(found["sync"]["generation"], "gen-0001")
        self.assertNotIn("DU/2026/1800", [r["eli"] for r in found["results"]])
        units = self.overlay_units()
        self.assertEqual(found["sync"]["vectors"]["units_with_vectors"], len(units))
        # a file of another generation (other units.sqlite) is refused
        shutil.copy(self.target / "sync/gen-0002/qwen-small.sqlite", self.file)
        found = self.app().find("parków krajobrazowych", 10, "semantic")
        self.assertEqual(found["sync"]["vectors"]["units_with_vectors"], 0)


if __name__ == "__main__":
    unittest.main()
