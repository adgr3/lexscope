"""Sync overlay D/sync/ (beta.3 U04, tools/overlay.py): generations, units, identity,
FTS, retry queue, resume, rollback and the CLI, offline with a fake ELI.

The base is built by test_eli_changes.make_base; PDFs are fake bytes read by a fake
text extractor, so no PDF engine and no network are needed.
"""

import contextlib
import hashlib
import io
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
    ITEMS,
    RECORDED,
    SCAN,
    TEXT_679,
    TEXT_724_NEW,
    TEXT_1686,
    TEXT_1695,
    FakeEli,
    client,
    fake_extract,
    fake_pdf,
    make_base,
)
from tools import eli_changes as ec
from tools import overlay as ov
from tools import sync_read

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
TODAY = "2026-12-21"
PDFS = {
    ("DU/2026/1686", "O"): fake_pdf(TEXT_1686),
    ("DU/2026/1709", "O"): fake_pdf(SCAN),
    ("DU/2026/1695", "O"): fake_pdf(TEXT_1695),
    ("DU/1997/724", "U"): fake_pdf(TEXT_724_NEW),
    ("DU/1997/679", "U"): fake_pdf(TEXT_679),  # same bytes as the base
}
TEMPLATE = {}


def setUpModule():
    TEMPLATE["tmp"] = tempfile.TemporaryDirectory()
    TEMPLATE["base"] = Path(TEMPLATE["tmp"].name) / "D"
    make_base(TEMPLATE["base"])


def tearDownModule():
    TEMPLATE["tmp"].cleanup()


def tree_hashes(folder):
    return {
        str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(folder).rglob("*"))
        if p.is_file()
    }


def q(path, sql, args=()):
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(sql, args).fetchall()


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "D z ł"
        shutil.copytree(TEMPLATE["base"], self.target)
        self.fake = FakeEli(RECORDED["items"], PDFS)
        self.logs = []
        self.patch = patch.object(ov, "EXTRACT", fake_extract)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def sync(self, **kw):
        return ov.sync(
            self.target, client(self.fake, **kw), log=self.logs.append, today=TODAY
        )

    def store(self):
        return ov.Store(self.target)

    def gen(self, name=None):
        return self.target / "sync" / (name or self.store().active_name())


class OutdatedTexts(Env):
    def test_texts_of_older_rules_are_read_again_once(self):
        self.sync()
        first = q(self.gen() / "units.sqlite", "SELECT eli,label,body FROM units")
        with sqlite3.connect(self.gen() / "acts.sqlite") as db:
            db.execute("DELETE FROM meta WHERE key='text'")
        db.close()
        problem = sync_read.check(ov.Overlay(self.store(), "gen-0001", self.store().base_dir()))  # fmt: skip
        self.assertEqual(problem, [sync_read.OUTDATED])
        self.assertIn("jeszcze raz", sync_read._warning("gen-0001", problem)["message"])
        seen = ov.check(self.target, client(self.fake), log=self.logs.append, today=TODAY)  # fmt: skip
        self.assertTrue(seen["text_outdated"])
        self.assertIn("jeszcze raz", seen["message"])
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        self.assertTrue(out["changed"])
        self.assertEqual(out["generation"]["active"], "gen-0002")
        again = q(self.gen() / "units.sqlite", "SELECT eli,label,body FROM units")
        self.assertEqual(sorted(first), sorted(again))
        self.assertFalse(self.sync()["changed"])


class FirstSync(Env):
    def test_full_run(self):
        before = tree_hashes(self.target / "releases")
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        self.assertTrue(out["changed"])
        self.assertEqual(out["generation"]["active"], "gen-0001")
        self.assertEqual(
            out["counts"],
            {
                "new_act": 1,
                "new_amending_act": 2,
                "new_regulation": 1,
                "repealed": 1,
                "status_changed": 1,
                "new_unified_text": 1,
                "metadata_only": 1,
            },
        )
        # feed + 5 PDFs: three new acts, two unified texts rechecked
        self.assertEqual(out["cost"]["requests"], 6)
        self.assertEqual(len(self.fake.pdf_calls()), 5)
        self.assertEqual(out["documents"]["downloaded"], 5)
        self.assertEqual(out["cursor"]["before"], "2026-12-15T11:51:01")
        self.assertEqual(out["cursor"]["after"], "2026-12-18T12:10:31")
        self.assertIn(ec.NOTE_AMENDING, out["notes"])
        self.assertEqual(out["texts"]["unified_rechecked_same"], ["DU/1997/679"])
        self.assertEqual(
            [t["eli"] for t in out["texts"]["replaced_base_texts"]], ["DU/1997/724"]
        )
        self.assertEqual(
            [(r["eli"], r["reason"]) for r in out["retry"]],
            [("DU/2026/1709", "needs_ocr")],
        )
        new = {a["eli"]: a for a in out["new_acts"]}
        self.assertEqual(
            set(new), {"DU/2026/1686", "DU/2026/1709", "DU/2026/1695", "DU/2026/1705"}
        )
        self.assertEqual(new["DU/2026/1686"]["link"], ec.link("DU/2026/1686"))
        status = {s["eli"]: (s["from"], s["to"]) for s in out["status_changes"]}
        self.assertEqual(status["DU/2006/1496"], ("obowiązujący", "uchylony"))
        amended = {a["eli"]: a["by"] for a in out["amended_local_acts"]}
        self.assertEqual(amended, {"DU/2004/880": ["DU/2026/1686"]})
        # the base is never written
        self.assertEqual(tree_hashes(self.target / "releases"), before)
        # the generation
        g = self.gen()
        rows = {
            r[0]: r[1:]
            for r in q(
                g / "acts.sqlite",
                "SELECT eli,text_state,scope,in_base,status,pending IS NOT NULL FROM acts",
            )
        }
        self.assertEqual(rows["DU/2026/1686"][:3], ("text_new", "current", "absent"))
        self.assertEqual(rows["DU/2026/1695"][0], "text_new")
        self.assertEqual(rows["DU/2026/1709"][0], "needs_ocr")
        self.assertTrue(rows["DU/2026/1709"][4])
        self.assertEqual(rows["DU/2026/1705"][:2], ("metadata_only", "outside"))
        self.assertEqual(
            rows["DU/2006/1496"][:3], ("metadata_only", "history", "current")
        )
        self.assertEqual(rows["DU/1997/724"][0], "text_replaced")
        self.assertEqual(rows["DU/1997/679"][0], "metadata_only")
        self.assertNotIn("DU/2018/2255", rows)  # old act outside the base selection
        self.assertNotIn("MP/2026/1225", rows)
        units = q(g / "units.sqlite", "SELECT min(rowid),count(*) FROM units")[0]
        self.assertGreaterEqual(units[0], ov.FIRST_ROWID)
        self.assertEqual(
            q(g / "lookup.sqlite", "SELECT count(*) FROM words_docsize")[0][0], units[1]
        )
        hits = q(
            g / "lookup.sqlite",
            "SELECT rowid FROM words WHERE words MATCH 'krajobrazowych'",
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(
            q(g / "units.sqlite", "SELECT eli FROM units WHERE rowid=?", hits[0])[0][0],
            "DU/2026/1686",
        )
        self.assertEqual(
            json.loads((g / "report.json").read_text())["generation"], g.name
        )
        # stable unit IDs carried from the base identity
        ids = dict(
            q(
                g / "units.sqlite",
                "SELECT u.label,i.unit_id FROM units u JOIN unit_ids i ON i.id=u.id "
                "WHERE u.eli='DU/1997/724'",
            )
        )
        base_ids = dict(
            q(
                self.target / "releases/r1/identity.sqlite",
                "SELECT label,unit_id FROM unit_revisions ur JOIN units USING(unit_id) "
                "WHERE units.eli='DU/1997/724'",
            )
        )
        self.assertEqual(ids["Art. 1"], base_ids["Art. 1"])
        self.assertEqual(ids["Art. 3"], base_ids["Art. 3"])
        self.assertEqual(ids["Art. 2a"], "DU/1997/724:art-2a")
        matches = dict(
            q(
                g / "units.sqlite",
                "SELECT unit_id,match FROM unit_ids WHERE eli='DU/1997/724'",
            )
        )
        self.assertEqual(matches[base_ids["Art. 1"]], "unchanged")
        self.assertEqual(matches["DU/1997/724:art-2a"], "new")
        # read API
        o = ov.open_active(self.target)
        self.assertTrue(o.base_matches)
        self.assertEqual(o.shadowed, {"DU/1997/724"})
        self.assertEqual(o.with_text, {"DU/1997/724", "DU/2026/1686", "DU/2026/1695"})
        self.assertIn("DU/2006/1496", o.history)
        self.assertEqual(
            set(o.titles), {"DU/2026/1686", "DU/2026/1695", "DU/2026/1709"}
        )
        self.assertEqual(o.amended, {"DU/2004/880": ["DU/2026/1686"]})
        self.assertEqual(o.act("DU/2026/1709")["text_state"], "needs_ocr")
        frag = q(g / "units.sqlite", "SELECT id FROM units WHERE eli='DU/2026/1686'")[
            0
        ][0]
        self.assertTrue(o.unit_ids([frag])[frag].startswith("DU/2026/1686:"))
        state = json.loads((self.target / "sync/state.json").read_text())
        self.assertEqual(state["generation"], "gen-0001")
        self.assertEqual(state["cursor"], "2026-12-18T12:10:31")
        self.assertEqual([r["eli"] for r in state["retry"]], ["DU/2026/1709"])
        # after activation the cache keeps only documents on the retry queue
        pdfs = {p.name for p in (self.target / "sync/cache/pdf").rglob("*.pdf")}
        self.assertEqual(pdfs, {"O-D20261709.pdf"})

        # Rerun without ELI changes: no work, no generation, no PDF request.
        calls = len(self.fake.calls)
        again = self.sync()
        self.assertEqual(again["exit_code"], 0, again)
        self.assertFalse(again["changed"])
        self.assertEqual(self.store().generations(), ["gen-0001"])
        self.assertEqual(len(self.fake.calls), calls + 1)  # the feed only
        self.assertEqual(tree_hashes(self.target / "releases"), before)

        # A new unified text of an act whose text is already in the overlay.
        item = dict(ITEMS["DU/1997/724"], changeDate="2026-12-19T08:00:00")
        self.fake.items.append(item)
        newer = TEXT_724_NEW.replace("bezdomnych", "bezdomnych i wolno żyjących")
        self.fake.pdfs[("DU/1997/724", "U")] = fake_pdf(newer)
        third = self.sync()
        self.assertEqual(third["generation"]["active"], "gen-0002", third)
        g2 = self.gen()
        ids2 = dict(
            q(
                g2 / "units.sqlite",
                "SELECT u.label,i.unit_id FROM units u JOIN unit_ids i ON i.id=u.id "
                "WHERE u.eli='DU/1997/724'",
            )
        )
        self.assertEqual(ids2, ids)  # IDs carried from the previous generation
        self.assertEqual(
            q(
                g2 / "acts.sqlite",
                "SELECT text_state FROM acts WHERE eli='DU/1997/724'",
            ),
            [("text_replaced",)],
        )
        # untouched acts keep their rowids
        self.assertEqual(
            q(g2 / "units.sqlite", "SELECT rowid FROM units WHERE eli='DU/2026/1686'"),
            q(g / "units.sqlite", "SELECT rowid FROM units WHERE eli='DU/2026/1686'"),
        )

        # Rollback: gen-0001 again, then the base alone.
        back = ov.rollback(self.target)
        self.assertEqual((back["active"], back["previous"]), ("gen-0001", "gen-0002"))
        self.assertEqual(self.store().active_name(), "gen-0001")
        state = json.loads((self.target / "sync/state.json").read_text())
        self.assertEqual(state["cursor"], "2026-12-18T12:10:31")
        back = ov.rollback(self.target)
        self.assertIsNone(back["active"])
        self.assertIsNone(ov.open_active(self.target))
        self.assertEqual(ov.rollback(self.target)["exit_code"], ov.EXIT["blocked"])
        self.assertEqual(tree_hashes(self.target / "releases"), before)

    def test_future_change_date_does_not_move_the_cursor(self):
        # The ELI feed carried DU/2016/64 with changeDate 2027-12-18 on 21.12.2026 (U11).
        items = sorted(self.fake.items, key=lambda i: i["changeDate"])
        newest = items[-1]["changeDate"]
        items[0]["changeDate"] = "2099-01-01T00:00:00"
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        self.assertEqual(out["cursor"]["after"], newest)
        self.assertEqual(out["feed"]["newest_change"], "2099-01-01T00:00:00")
        again = self.sync()
        self.assertEqual(again["exit_code"], 0, again)
        self.assertFalse(again["changed"])
        # a cursor written in the future before the cap is pulled back to tomorrow
        path = self.target / "sync/state.json"
        state = json.loads(path.read_text())
        state["cursor"] = "2099-01-01T00:00:00"
        path.write_text(json.dumps(state))
        third = self.sync()
        self.assertEqual(third["exit_code"], 0, third)
        self.assertLess(third["cursor"]["before"], "2099")
        self.assertLessEqual(third["cursor"]["after"], ec.cursor_cap())

    def test_unit_ids_are_deterministic(self):
        self.sync()
        other = Path(self.tmp.name) / "D2"
        shutil.copytree(TEMPLATE["base"], other)
        ov.sync(
            other,
            client(FakeEli(RECORDED["items"], PDFS)),
            log=self.logs.append,
            today=TODAY,
        )
        sql = "SELECT id,unit_id,match,confidence,revision_id FROM unit_ids ORDER BY id"
        self.assertEqual(
            q(self.gen() / "units.sqlite", sql),
            q(other / "sync/gen-0001/units.sqlite", sql),
        )
        sql = "SELECT rowid,id,eli,seq FROM units ORDER BY rowid"
        self.assertEqual(
            q(self.gen() / "units.sqlite", sql),
            q(other / "sync/gen-0001/units.sqlite", sql),
        )


class Failures(Env):
    def test_download_failure_retry_queue(self):
        self.fake.fail["/DU/2026/1695/text/"] = ec.HttpStatus(503)
        out = self.sync()
        self.assertEqual(out["exit_code"], ov.EXIT["partial"], out)
        self.assertTrue(out["ok"])
        retry = {r["eli"]: r["reason"] for r in out["retry"]}
        self.assertEqual(retry["DU/2026/1695"], "download_failed")
        o = ov.open_active(self.target)
        self.assertEqual(o.act("DU/2026/1695")["text_state"], "failed")
        self.assertNotIn("DU/2026/1695", o.with_text)
        # The source fails again: no new generation, the queue stays.
        again = self.sync()
        self.assertFalse(again["changed"])
        self.assertEqual(again["exit_code"], ov.EXIT["partial"])
        self.assertEqual(self.store().generations(), ["gen-0001"])
        # The source is back: the queued document is fetched, nothing else.
        del self.fake.fail["/DU/2026/1695/text/"]
        calls = len(self.fake.pdf_calls())
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        self.assertEqual(out["retried_ok"], ["DU/2026/1695"])
        self.assertEqual(self.fake.pdf_calls()[calls:], [self.fake.pdf_calls()[-1]])
        self.assertIn("DU/2026/1695", self.fake.pdf_calls()[-1])
        o = ov.open_active(self.target)
        self.assertEqual(o.generation, "gen-0002")
        self.assertEqual(o.act("DU/2026/1695")["text_state"], "text_new")
        self.assertIsNone(o.act("DU/2026/1695")["pending"])
        # the needs_ocr document stays queued, its metadata visible
        self.assertEqual(o.act("DU/2026/1709")["text_state"], "needs_ocr")

    def test_extraction_failure(self):
        self.fake.pdfs[("DU/2026/1695", "O")] = fake_pdf("ZEPSUTY plik")
        out = self.sync()
        retry = {r["eli"]: r["reason"] for r in out["retry"]}
        self.assertEqual(retry["DU/2026/1695"], "extract_failed")
        self.assertEqual(out["exit_code"], ov.EXIT["partial"])

    def test_interrupt_then_resume(self):
        seen = []

        def stop(url_part):
            def boom():
                seen.append(url_part)
                raise KeyboardInterrupt

            return boom

        order = [t for t in self.fake.items if t["ELI"] == "DU/1997/724"]
        self.assertTrue(order)
        self.fake.fail["/DU/2026/1695/text/"] = stop("1695")
        out = self.sync()
        self.assertEqual(out["exit_code"], ov.EXIT["interrupted"], out)
        self.assertEqual(seen, ["1695"])
        self.assertEqual(self.store().generations(), [])
        self.assertIsNone(self.store().active_name())
        self.assertFalse(list((self.target / "sync").glob(".tmp-*")))
        done_before = [u for u in self.fake.pdf_calls() if "1695" not in u]
        self.assertTrue(done_before)
        del self.fake.fail["/DU/2026/1695/text/"]
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        for url in done_before:  # no duplicate download
            self.assertEqual(self.fake.calls.count(url), 1, url)
        self.assertGreaterEqual(out["documents"]["from_cache"], len(done_before))
        self.assertEqual(self.store().generations(), ["gen-0001"])

    def test_kill_before_switch_keeps_previous(self):
        self.sync()
        self.fake.items.append(
            dict(ITEMS["DU/2026/1686"], changeDate="2026-12-20T08:00:00")
        )
        with patch.object(ov.Store, "switch", side_effect=KeyboardInterrupt):
            out = self.sync()
        self.assertEqual(out["exit_code"], ov.EXIT["interrupted"])
        self.assertEqual(self.store().active_name(), "gen-0001")
        # the staged generation exists but is not active; the next run continues
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        self.assertEqual(self.store().active_name(), "gen-0003")

    def test_offline(self):
        self.sync()
        before = tree_hashes(self.target / "sync")
        self.fake.offline = True
        out = self.sync()
        self.assertEqual(out["exit_code"], ov.EXIT["offline"])
        self.assertEqual(out["error"]["code"], "eli_unreachable")
        self.assertIn("hint", out["error"])
        out = ov.check(self.target, client(self.fake), log=self.logs.append)
        self.assertEqual(out["exit_code"], ov.EXIT["offline"])
        after = tree_hashes(self.target / "sync")
        self.assertEqual(
            {k: v for k, v in after.items() if k != "state.json"},
            {k: v for k, v in before.items() if k != "state.json"},
        )
        self.assertEqual(self.store().active_name(), "gen-0001")

    def test_lock(self):
        store = self.store()
        store.dir.mkdir(parents=True)
        with store.lock():
            out = self.sync()
        self.assertEqual(out["exit_code"], ov.EXIT["blocked"])
        self.assertEqual(out["error"]["code"], "locked")

    def test_no_installation(self):
        out = ov.sync(
            Path(self.tmp.name) / "empty", client(self.fake), log=self.logs.append
        )
        self.assertEqual(out["exit_code"], ov.EXIT["blocked"])
        self.assertEqual(out["error"]["code"], "no_installation")


class AwaitingText(Env):
    def test_new_act_without_pdf_is_fetched_later(self):
        bare = dict(
            ITEMS["DU/2026/1686"],
            texts=[],
            textPDF=False,
            changeDate="2026-12-19T08:00:00",
        )
        self.fake.items = [bare]
        out = self.sync()
        self.assertEqual([a["eli"] for a in out["awaiting_text"]], ["DU/2026/1686"])
        self.assertIn("nie ma jeszcze tekstu", out["message"])
        self.assertEqual(self.fake.pdf_calls(), [])
        o = ov.open_active(self.target)
        self.assertEqual(o.act("DU/2026/1686")["text_state"], "metadata_only")
        self.assertEqual(ov.status(self.target)["overlay"]["awaiting_text"], 1)
        self.fake.items = [
            dict(ITEMS["DU/2026/1686"], changeDate="2026-12-20T08:00:00")
        ]
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        o = ov.open_active(self.target)
        self.assertEqual(o.act("DU/2026/1686")["text_state"], "text_new")
        self.assertEqual(o.act("DU/2026/1686")["kinds"], '["metadata_only"]')
        self.assertTrue(o.act("DU/2026/1686")["new"])


class RealPdf(Env):
    """The real text engine of tools/pdftext.py on tiny generated PDFs."""

    def setUp(self):
        super().setUp()
        self.patch.stop()  # no fake extractor: ov.EXTRACT stays None
        self.patch = patch.object(ov, "EXTRACT", None)
        self.patch.start()

    def test_text_layer_and_scan(self):
        from test_notices import pdf
        from tools import pdftext

        if not pdftext.engines():
            self.skipTest("no PDF text engine")
        body = (
            "Art. 1. Ustawa okresla zasady prowadzenia rejestru testowego oraz "
            "obowiazki podmiotow wpisanych do rejestru. Art. 2. Ustawa wchodzi w zycie."
        )
        self.fake.items = [ITEMS["DU/2026/1686"], ITEMS["DU/2026/1709"]]
        self.fake.pdfs = {
            ("DU/2026/1686", "O"): pdf(body),
            ("DU/2026/1709", "O"): pdf(),  # no text layer
        }
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        o = ov.open_active(self.target)
        self.assertEqual(o.act("DU/2026/1686")["text_state"], "text_new")
        self.assertIn(o.act("DU/2026/1686")["engine"], pdftext.engines())
        labels = [
            r[0]
            for r in q(
                o.units_db,
                "SELECT label FROM units WHERE eli='DU/2026/1686' ORDER BY seq",
            )
        ]
        self.assertIn("Art. 1", labels)
        self.assertEqual(o.act("DU/2026/1709")["text_state"], "needs_ocr")


class NewBase(Env):
    def test_newer_base_supersedes_overlay_entries(self):
        self.sync()
        # A newer base release that already has the new text of DU/1997/724.
        r2 = self.target / "releases/r2"
        shutil.copytree(self.target / "releases/r1", r2)
        with closing(sqlite3.connect(r2 / "acts.sqlite")) as db:
            meta = json.loads(
                db.execute(
                    "SELECT metadata FROM acts WHERE eli='DU/1997/724'"
                ).fetchone()[0]
            )
            meta["change_date"] = "2026-12-20T00:00:00"
            db.execute(
                "UPDATE acts SET metadata=? WHERE eli='DU/1997/724'",
                (json.dumps(meta, ensure_ascii=False),),
            )
            db.commit()
        (self.target / "releases/ACTIVE").write_text("r2\n")
        o = ov.open_active(self.target)
        self.assertFalse(o.base_matches)
        self.assertNotIn("DU/1997/724", o.acts)
        self.assertNotIn("DU/1997/724", o.shadowed)
        self.assertIn("DU/2026/1686", o.with_text)
        out = self.sync()
        self.assertEqual(out["exit_code"], 0, out)
        self.assertEqual(out["rebased"], {"dropped": ["DU/1997/724"]})
        o = ov.open_active(self.target)
        self.assertTrue(o.base_matches)
        self.assertEqual(o.generation, "gen-0002")
        self.assertNotIn("DU/1997/724", o.acts)
        self.assertEqual(
            q(o.units_db, "SELECT count(*) FROM units WHERE eli='DU/1997/724'"), [(0,)]
        )


class CheckAndPlan(Env):
    def test_check_writes_no_overlay(self):
        out = ov.check(self.target, client(self.fake), log=self.logs.append)
        self.assertEqual(out["exit_code"], 0, out)
        self.assertEqual(out["counts"]["new_amending_act"], 2)
        self.assertEqual(len(self.fake.calls), 1)  # the feed, no text
        files = {p.name for p in (self.target / "sync").iterdir()}
        self.assertEqual(files, {"state.json", ".lock"})
        state = json.loads((self.target / "sync/state.json").read_text())
        self.assertIn("last_check", state)
        out = ov.check(self.target, client(self.fake), log=self.logs.append, plan=True)
        plan = out["plan"]
        self.assertEqual(plan["documents_to_fetch"], 5)
        self.assertEqual(plan["recheck_unified"], 2)
        self.assertTrue(plan["would_create_generation"])
        self.assertGreater(plan["estimated_bytes"], 0)
        self.assertEqual(len(self.fake.calls), 2)
        self.assertNotIn("record", json.dumps(out["changes"]))
        self.assertEqual(out["metadata_only"], ["DU/1997/724"])
        self.assertIn("nowych aktów", out["message"])

    def test_status(self):
        out = ov.status(self.target)
        self.assertEqual(out["exit_code"], 0)
        self.assertIsNone(out["overlay"])
        self.sync()
        out = ov.status(self.target)
        self.assertEqual(out["overlay"]["generation"], "gen-0001")
        self.assertEqual(out["overlay"]["shadowed_base_acts"], 1)
        self.assertEqual(out["base"]["as_of"], "2026-12-16")
        self.assertTrue(out["last_success"])


class Cli(Env):
    def run_cli(self, *args):
        import lexscope

        parser = lexscope.build_parser()
        a = parser.parse_args(list(args))
        if a.install_target is not None and getattr(a, "target", None) is None:
            a.target = a.install_target
        buf = io.StringIO()
        real = ec.Client

        def fake_client(**kw):
            return real(transport=self.fake, interval=0, sleep=lambda s: None, **kw)

        with (
            patch.object(ec, "Client", fake_client),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = ov.cli(a, parser)
        return code, buf.getvalue()

    def test_modes(self):
        t = str(self.target)
        code, out = self.run_cli("sync", "--check", "--target", t, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["mode"], "check")
        code, out = self.run_cli("sync", "--target", t, "--json")  # no --yes: preview
        self.assertEqual(code, 0)
        res = json.loads(out)
        self.assertEqual(res["mode"], "dry-run")
        self.assertIn("--yes", res["message"])
        self.assertIsNone(self.store().active_name())
        code, out = self.run_cli("--target", t, "sync", "--yes", "--json")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["generation"]["active"], "gen-0001")
        code, out = self.run_cli("sync", "--status", "--target", t)
        self.assertEqual(code, 0)
        self.assertIn("gen-0001", out)
        code, out = self.run_cli("sync", "--rollback", "--target", t, "--json")
        self.assertEqual(code, 0)
        self.assertIsNone(json.loads(out)["active"])
        self.assertIsNone(ov.cli(_ns(), None))  # developer build: not handled here

    def test_usage_errors_in_subprocess(self):
        def run(*args):
            return subprocess.run(
                [sys.executable, CLI, *args],
                capture_output=True,
                text=True,
                check=False,
            )

        r = run("sync")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--out", r.stderr)
        r = run("sync", "--check", "--out", str(self.target), "--json")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["error"]["parameter"], "--out")
        r = run("sync", "--check")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--target", r.stderr)
        r = run("sync", "--yes", "--index", "--target", str(self.target))
        self.assertEqual(r.returncode, 2)
        r = run("sync", "--status", "--target", str(self.target), "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["mode"], "status")


def _ns():
    import argparse

    return argparse.Namespace(
        check=False,
        dry_run=False,
        yes=False,
        status=False,
        rollback=False,
        json=False,
        target=None,
    )


if __name__ == "__main__":
    unittest.main()
