"""History scope and incremental update (N02, tools/history.py, tools/sync.py, SYNC.md).

A small synthetic release in a temporary directory: a fake ELI server (test_pipeline),
a fake local source laid out like the Lean data directory, generated PDFs through the
real pdftotext. No network, no GPU, no real data; the active marker is a temporary file.
"""

import contextlib
import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from test_pipeline import (
    ACTS,
    HAS_PDFTOTEXT,
    HAS_SEMANTIC,
    YEAR,
    FakeEli,
    artefacts,
    pdf,
    quiet,
    snapshot,
    write_tokenizer,
)
from tools import history as hist
from tools import pipeline as pl
from tools import sync

AVIATION = [
    ["Dz. U. Nr 1 poz. 4", "Ustawa z dnia 4 marca 1919 r. o lotnictwie cywilnym"],
    [
        "Art. 1. Lotnictwo cywilne podlega nadzorowi ministra komunikacji.",
        "Art. 38a. Pilot posiada licencje wydana przez urzad lotnictwa cywilnego.",
        "Art. 38a. Przewoznik lotniczy prowadzi rejestr statkow powietrznych.",
        "Art. 39. Ustawa wchodzi w zycie z dniem ogloszenia.",
    ],
]
AVIATION2 = [
    AVIATION[0],
    [
        "Art. 1. Lotnictwo cywilne podlega nadzorowi ministra spraw wojskowych.",
        *AVIATION[1][1:],
    ],
]
FISHERY_LINES = [
    "Dziennik Ustaw Nr 1 poz. 5",
    "Ustawa z dnia 5 marca 1919 r. o rybolowstwie srodladowym",
    "Art. 1. Rybolowstwo srodladowe wymaga karty wedkarskiej wydanej przez starostwo.",
    "Art. 2. Uprawniony do rybactwa prowadzi gospodarke rybacka w obwodzie rybackim.",
    "Art. 3. Ustawa wchodzi w zycie z dniem ogloszenia w Dzienniku Ustaw.",
]
HISTORY = {
    "DU/1919/4": {  # served by ELI; a wrong local copy must not be used
        "type": "Ustawa",
        "status": "uchylony",
        "title": "Ustawa z dnia 4 marca 1919 r. o lotnictwie cywilnym",
        "kind": "U",
        "change": "1920-01-01",
        "pages": AVIATION,
        "refs": {},
    },
    "DU/1919/5": {  # PDF only in the verified local source
        "type": "Ustawa",
        "status": "uznany za uchylony",
        "title": "Ustawa z dnia 5 marca 1919 r. o rybołówstwie śródlądowym",
        "kind": "O",
        "change": "1920-01-01",
        "pages": [FISHERY_LINES],
        "refs": {},
        "served": False,
    },
    "DU/1920/6": {  # no PDF anywhere
        "type": "Ustawa",
        "status": None,
        "title": "Ustawa z dnia 6 marca 1920 r. o pomnikach",
        "kind": "O",
        "change": "1920-01-01",
        "pages": [["x"]],
        "refs": {},
        "text_pdf": False,
    },
    "DU/1920/8": {  # nothing local: fetched from ELI
        "type": "Ustawa",
        "status": "wygaśnięcie aktu",
        "title": "Ustawa z dnia 8 marca 1920 r. o kolejach dojazdowych",
        "kind": "O",
        "change": "1920-01-01",
        "pages": [
            [
                "Art. 1. Koleje dojazdowe buduje sie za zezwoleniem ministra kolei.",
                "Art. 2. Ustawa traci moc z dniem 31 grudnia 1925 roku kalendarzowego.",
            ]
        ],
        "refs": {},
    },
}


def all_acts(**changes):
    acts = json.loads(json.dumps({**ACTS, **HISTORY}))
    for eli, update in changes.items():
        acts[eli].update(update)
    return acts


class HistoryEli(FakeEli):
    """FakeEli with statuses, textPDF and acts whose PDF the server does not have."""

    def payload(self, endpoint):
        for eli, act in self.acts.items():
            if act.get("text_pdf") is False and endpoint == eli:
                return json.dumps({"ELI": eli, "texts": [], "references": {}}).encode()
            if act.get("served") is False and endpoint.startswith(eli + "/text"):
                raise HTTPError(endpoint, 404, "Not Found", {}, None)
        return super().payload(endpoint)

    def annual(self, year):
        data = super().annual(year)
        for item in data["items"]:
            act = self.acts.get(item["ELI"])
            if act is None:
                continue
            if "status" in act:
                if act["status"] is None:
                    item.pop("status")
                else:
                    item["status"] = act["status"]
            item["textPDF"] = act.get("text_pdf", True)
        return data


def unit_ids(root, eli):
    from tools.units import ro

    with contextlib.closing(ro(root / "identity.sqlite")) as db:
        name = db.execute("SELECT value FROM meta WHERE key='release'").fetchone()[0]
        return sorted(
            (label, uid)
            for uid, label in db.execute(
                """SELECT ur.unit_id,ur.label FROM unit_revisions ur JOIN units u USING(unit_id)
                JOIN release_revisions rr ON rr.revision_id=ur.revision_id AND rr.release=?
                WHERE u.eli=?""",
                (name, eli),
            )
        )


FIX = {}


def setUpModule():
    if not (HAS_PDFTOTEXT and HAS_SEMANTIC):
        return
    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    FIX.update(tmp=tmp, work=work, tok=write_tokenizer(work / "tok.json"))
    lean = work / "lean"
    (lean / "cache/pdf").mkdir(parents=True)
    (lean / "cache/pdf_orig").mkdir(parents=True)
    (lean / "cache/pdf/DU-1919-5-O.pdf").write_bytes(pdf([FISHERY_LINES]))
    # A copy whose content belongs to another act: never reused.
    (lean / "cache/pdf_orig/DU-1919-4-O.pdf").write_bytes(
        pdf([[*FISHERY_LINES, "Art. 4. Wydanie drugie."]])
    )
    FIX["lean"] = lean
    FIX["lean_files"] = snapshot(lean)
    lists = work / "lists"
    HistoryEli(all_acts()).refresh(lists, YEAR)
    FIX["lists"] = lists
    with quiet():
        FIX["plan"] = hist.plan(lists, work / "plan", lean=lean, workers=2)
    FIX["releases"] = work / "releases"
    server = HistoryEli(all_acts())
    with quiet(), server.serve():
        FIX["state1"] = pl.build(config("h1", year=YEAR))
    FIX["h1"] = FIX["releases"] / "h1"
    FIX["h1_calls"] = list(server.calls)
    FIX["h1_files"] = artefacts(FIX["h1"])


def tearDownModule():
    if FIX:
        FIX["tmp"].cleanup()


def config(name, **kw):
    kw.setdefault("tokenizer", FIX["tok"])
    kw.setdefault("marker", FIX["work"] / "unused" / "ACTIVE")
    kw.setdefault("as_of", pl.date(2026, 12, 15))
    kw.setdefault("history", ("statute",))
    kw.setdefault("local", FIX["work"] / "plan/plan.jsonl")
    return pl.Config(out=FIX["releases"] / name, **kw)


def rows(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines()]


@unittest.skipUnless(
    HAS_PDFTOTEXT and HAS_SEMANTIC, "needs pdftotext, numpy, tokenizers"
)
class HistoryTests(unittest.TestCase):
    def tearDown(self):
        self.assertEqual(artefacts(FIX["h1"]), FIX["h1_files"])
        self.assertEqual(snapshot(FIX["lean"]), FIX["lean_files"])  # source untouched

    def build(self, name, server=None, **kw):
        with quiet():
            if server is None:
                return pl.build(config(name, **kw))
            with server.serve():
                return pl.build(config(name, **kw))

    def test_gap_plan(self):
        report = FIX["plan"]
        by = {r["eli"]: r for r in rows(FIX["work"] / "plan/plan.jsonl")}
        self.assertEqual(by["DU/1919/5"]["category"], "reuse_verified")
        self.assertEqual(by["DU/1919/4"]["category"], "needs_verification")
        self.assertIn("position", by["DU/1919/4"]["reasons"])
        self.assertTrue(by["DU/1919/4"]["fetchable"])
        self.assertEqual(by["DU/1920/8"]["category"], "fetch_eli")
        self.assertEqual(by["DU/1920/6"]["category"], "no_source")
        self.assertEqual(
            report["category_totals"],
            {
                "reuse_verified": 1,
                "needs_verification": 1,
                "fetch_eli": 1,
                "no_source": 1,
            },
        )
        self.assertEqual(report["history"]["missing"], 4)
        cost = report["cost"]
        self.assertEqual(cost["requests_minimum"], 1 + 2)
        self.assertEqual(
            cost["disk_reuse_copy_bytes"],
            (FIX["lean"] / "cache/pdf/DU-1919-5-O.pdf").stat().st_size,
        )
        self.assertEqual(cost["disk_texts_bytes"], "unknown")
        self.assertIn("summary.md", os.listdir(FIX["work"] / "plan"))
        local = hist.load_local(FIX["work"] / "plan/plan.jsonl")
        self.assertEqual(list(local), ["DU/1919/5"])

    def test_history_build(self):
        state, h1 = FIX["state1"], FIX["h1"]
        self.assertEqual(state["status"], "verified")
        calls = FIX["h1_calls"]
        self.assertIn("DU/1919/5", calls)  # details confirm the variant
        self.assertFalse(any(c.startswith("DU/1919/5/text") for c in calls))
        self.assertIn("DU/1919/4/text/U/DU-1919-4-U.pdf", calls)
        report = json.loads((h1 / "sync.json").read_text())
        self.assertEqual(report["history_unavailable"], ["DU/1920/6"])
        self.assertEqual(report["by_scope"]["history"], {"statute": 3})
        self.assertEqual(report["stats"]["local_reused"], 1)
        acts = {a["eli"]: a for a in rows(h1 / "audit/acts/acts.jsonl")}
        self.assertNotIn("scope", acts["DU/1919/1"])  # default rows unchanged
        self.assertEqual(acts["DU/1919/5"]["scope"], "history")
        self.assertEqual(acts["DU/1919/5"]["text_kind"], "announced")
        self.assertEqual(acts["DU/1919/5"]["basis"], "eli_detail")
        self.assertEqual(acts["DU/1919/4"]["text_kind"], "unified")
        prov = acts["DU/1919/5"]["provenance"]
        local = FIX["lean"] / "cache/pdf/DU-1919-5-O.pdf"
        copy = h1 / "cache/pdf/DU-1919-5-O.pdf"
        self.assertEqual(prov["origin"], "local")
        self.assertEqual(prov["sha256"], pl.sha_file(local))
        self.assertEqual(pl.sha_file(copy), pl.sha_file(local))
        self.assertFalse(os.path.samefile(copy, local))  # a copy, never a link
        # Two Art. 38a keep separate stable IDs.
        ids = unit_ids(h1, "DU/1919/4")
        self.assertEqual(
            [u for label, u in ids if label == "Art. 38a"],
            ["DU/1919/4:art-38a", "DU/1919/4:art-38a:2"],
        )
        # Separate counters in coverage and status.
        from tools.coverage_report import report as coverage

        cov = coverage(h1)
        self.assertEqual(
            dict(cov["by_scope"]["current"]), {"statute": 2, "regulation": 1}
        )
        self.assertEqual(dict(cov["by_scope"]["history"]), {"statute": 3})
        self.assertEqual(cov["by_scope"]["text_kinds"]["history"]["announced"], 2)
        # Cost: every request counted (lists come from the fake refresh).
        cost = state["last_run"]["cost"]
        self.assertEqual(
            cost["requests"], sum(not c.startswith("list/") for c in calls)
        )
        self.assertGreater(cost["bytes"], 0)
        self.assertGreater(cost["disk"]["bytes_own"], 0)
        text = (h1 / "pipeline/diff.txt").read_text()
        for word in ("Zakres:", "Przebudowane:", "Koszt"):
            self.assertIn(word, text)

    def test_search_scope_is_opt_in(self):
        from tools.explorer import Explorer

        app = Explorer(FIX["h1"])
        query = "Przewoznik lotniczy rejestr"
        default = app.find(query, 10, "text")
        self.assertFalse([r for r in default["results"] if r["eli"] == "DU/1919/4"])
        self.assertFalse(default["history"]["included"])
        wide = app.find(query, 10, "text", history=True)
        self.assertTrue([r for r in wide["results"] if r["eli"] == "DU/1919/4"])
        current = app.find("Klub statut czlonkostwa", 10, "text")
        self.assertTrue([r for r in current["results"] if r["eli"] == "DU/1920/3"])
        # An explicit address still reaches a history act.
        hits = app.find("DU/1919/4 art 38a", 10, "text")["results"]
        self.assertEqual(len(hits), 2)

    def test_rerun_without_changes_does_nothing(self):
        server = HistoryEli(
            all_acts(), fail=lambda e: AssertionError(f"unexpected download {e}")
        )
        state = self.build("h1", server, year=YEAR)
        self.assertEqual(set(state["last_run"]["steps"].values()), {"skipped"})
        self.assertEqual(server.calls, [])
        self.assertEqual(state["last_run"]["cost"]["requests"], 0)
        self.assertEqual(state["last_run"]["reasons"], {})
        # tearDown: no artefact rewritten (size, mtime, inode, SHA-256)

    def test_second_release_without_changes(self):
        server = HistoryEli(all_acts())
        state = self.build("same", server, year=YEAR, previous=FIX["h1"])
        self.assertTrue(all(c.startswith("list/") for c in server.calls), server.calls)
        self.assertEqual(state["last_run"]["cost"]["requests"], 0)
        diff = json.loads((FIX["releases"] / "same/pipeline/diff.json").read_text())
        self.assertFalse(diff["content_changes"], diff)
        same = FIX["releases"] / "same"
        self.assertTrue(
            os.path.samefile(
                FIX["h1"] / "cache/pdf/DU-1919-5-O.pdf",
                same / "cache/pdf/DU-1919-5-O.pdf",
            )
        )
        acts = {a["eli"]: a for a in rows(same / "audit/acts/acts.jsonl")}
        self.assertEqual(acts["DU/1919/5"]["provenance"]["origin"], "local")

    def test_amendment_updates_only_that_act(self):
        acts = all_acts(**{"DU/1919/4": {"change": "1920-11-01", "pages": AVIATION2}})
        server = HistoryEli(acts)
        state = self.build("amended", server, year=YEAR, previous=FIX["h1"])
        out = FIX["releases"] / "amended"
        self.assertEqual(state["status"], "verified")
        fetched = [c for c in server.calls if not c.startswith("list/")]
        self.assertEqual(fetched, ["DU/1919/4", "DU/1919/4/text/U/DU-1919-4-U.pdf"])
        prepare = state["steps"]["prepare"]["result"]
        self.assertEqual(prepare["parsed"], 1)
        self.assertEqual(prepare["reused_text"], 5)
        diff = json.loads((out / "pipeline/diff.json").read_text())
        self.assertEqual(diff["acts"]["changed_text"]["sample"], ["DU/1919/4"])
        self.assertEqual(diff["units"]["acts_same_revision"], 5)
        self.assertEqual(diff["units"]["units_in_changed_acts_by_match"]["amended"], 1)
        self.assertEqual(unit_ids(out, "DU/1919/4"), unit_ids(FIX["h1"], "DU/1919/4"))
        self.assertEqual(diff["scope"]["status_changed"]["count"], 0)
        reasons = state["last_run"]["reasons"]
        self.assertIn("changed since --previous: manifest", reasons["units"])
        self.assertEqual(state["last_run"]["cost"]["requests"], 2)

    def test_status_change_moves_act_to_history(self):
        acts = all_acts(**{"DU/1920/3": {"change": "1920-11-02", "status": "uchylony"}})
        server = HistoryEli(acts)
        state = self.build("repealed", server, year=YEAR, previous=FIX["h1"])
        out = FIX["releases"] / "repealed"
        self.assertEqual(state["status"], "verified")
        fetched = [c for c in server.calls if not c.startswith("list/")]
        # ELI cannot tell whether a unified text changed: details and U are fetched,
        # the same bytes keep the previous file, nothing downstream is re-extracted.
        self.assertEqual(fetched, ["DU/1920/3", "DU/1920/3/text/U/DU-1920-3-U.pdf"])
        self.assertTrue(
            os.path.samefile(
                FIX["h1"] / "cache/pdf/DU-1920-3-U.pdf",
                out / "cache/pdf/DU-1920-3-U.pdf",
            )
        )
        self.assertEqual(state["steps"]["prepare"]["result"].get("parsed", 0), 0)
        diff = json.loads((out / "pipeline/diff.json").read_text())
        self.assertEqual(diff["scope"]["moved_to_history"]["sample"], ["DU/1920/3"])
        self.assertEqual(diff["scope"]["status_changed"]["sample"], ["DU/1920/3"])
        self.assertEqual(diff["scope"]["current"], [3, 2])
        self.assertEqual(diff["scope"]["history"], [3, 4])
        self.assertEqual(diff["acts"]["changed_text"]["count"], 0)
        self.assertEqual(diff["units"]["acts_same_revision"], 6)
        self.assertTrue(
            os.path.samefile(
                FIX["h1"] / "texts/DU-1920-3.txt", out / "texts/DU-1920-3.txt"
            )
        )
        from tools.explorer import Explorer

        app = Explorer(out)
        query = "Klub statut czlonkostwa"
        self.assertFalse(app.find(query, 10, "text")["results"])
        self.assertTrue(app.find(query, 10, "text", history=True)["results"])

    def test_failure_mid_run_and_resume(self):
        # Budget of three requests: stops inside refresh, files saved so far stay.
        server = HistoryEli(all_acts())
        with self.assertRaisesRegex(pl.PipelineError, "budget"):
            self.build("budget", server, year=YEAR, max_requests=3)
        first = [c for c in server.calls if not c.startswith("list/")]
        self.assertEqual(len(first), 3)
        state = pl.load_state(FIX["releases"] / "budget")
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["steps"]["refresh"]["status"], "failed")
        self.assertIn("--max-requests 3", state["last_run"]["resume"])
        self.assertIn("--history statutes", state["last_run"]["resume"])
        self.assertEqual(state["last_run"]["cost"]["requests"], 3)
        server = HistoryEli(all_acts())
        state = self.build("budget", server, year=YEAR)
        second = [c for c in server.calls if not c.startswith("list/")]
        self.assertFalse(set(first) & set(second))  # nothing fetched twice
        self.assertEqual(sorted(first + second), sorted(
            c for c in FIX["h1_calls"] if not c.startswith("list/")
        ))  # fmt: skip
        self.assertEqual(state["status"], "verified")
        self.assertEqual(
            state["last_run"]["reasons"]["refresh"], ["previous status failed"]
        )

    def test_refusal_stops_at_once_and_resumes(self):
        target = "DU/1920/8/text/O/DU-1920-8-O.pdf"
        refusal = HTTPError(
            target, 429, "Too Many Requests", {"Retry-After": "60"}, None
        )
        server = HistoryEli(all_acts(), fail=lambda e: refusal if e == target else None)
        with self.assertRaisesRegex(pl.PipelineError, "HTTP 429"):
            self.build("refused", server, year=YEAR, stop_on_refusal=True)
        self.assertEqual(server.calls[-1], target)
        self.assertEqual(server.calls.count(target), 1)  # no retry
        state = pl.load_state(FIX["releases"] / "refused")
        self.assertEqual(state["last_run"]["cost"]["refusals"], 1)
        server = HistoryEli(all_acts())
        state = self.build("refused", server, year=YEAR, stop_on_refusal=True)
        self.assertEqual(state["status"], "verified")
        self.assertIn(target, server.calls)
        self.assertEqual(sync.POLICY["stop_on"], ())  # policy restored after the build

    def test_promote_and_rollback_in_isolation(self):
        real = pl.MARKER.read_bytes() if pl.MARKER.is_file() else None
        marker = FIX["work"] / "isolated" / "ACTIVE"
        marker.parent.mkdir()
        self.build("next", previous=FIX["h1"], offline=True, lists=FIX["lists"])
        with quiet():
            pl.promote(FIX["h1"], marker)
            pl.promote(FIX["releases"] / "next", marker)
        self.assertEqual(pl.active(marker), (FIX["releases"] / "next").resolve())
        with quiet():
            pl.rollback(marker)
        self.assertEqual(pl.active(marker), FIX["h1"].resolve())
        self.assertEqual(pl.MARKER.read_bytes() if pl.MARKER.is_file() else None, real)

    def test_offline_history_without_details(self):
        """Offline, a verified local copy is used without ELI details: kind unknown."""
        only = FIX["work"] / "only.txt"
        only.write_text("DU/1919/4\nDU/1919/5\n")
        state = self.build(
            "offline", offline=True, lists=FIX["lists"], year=YEAR, only=only
        )
        out = FIX["releases"] / "offline"
        self.assertEqual(state["status"], "verified", state["last_run"].get("error"))
        report = json.loads((out / "sync.json").read_text())
        acts = {a["eli"]: a for a in rows(out / "audit/acts/acts.jsonl")}
        self.assertEqual(sorted(acts), ["DU/1919/5"])  # the only one without network
        self.assertEqual(acts["DU/1919/5"]["text_kind"], "unknown")
        self.assertEqual(acts["DU/1919/5"]["basis"], "no_eli_detail")
        self.assertEqual(acts["DU/1919/5"]["claimed_variant"], "O")
        self.assertIn("DU/1919/4", report["history_pending"])
        self.assertEqual(state["last_run"]["cost"]["requests"], 0)

    def test_dependencies(self):
        deps = pl.dependencies()
        self.assertEqual(deps["lookup"]["after"], ["snapshot", "units"])
        self.assertIn("identity", deps["references"]["after"])
        self.assertEqual(deps["identity"]["after"], ["prepare", "units"])
        self.assertIn("relations", deps["versions"]["after"])


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.saved = dict(sync.POLICY)

    def tearDown(self):
        sync.POLICY.clear()
        sync.POLICY.update(self.saved)

    def test_retry_after_is_honoured(self):
        calls, sleeps = [], []
        answers = [HTTPError("u", 429, "Too Many", {"Retry-After": "42"}, None)]

        def fake_urlopen(*a, **k):
            calls.append(a)
            if answers:
                raise answers.pop()
            return contextlib.nullcontext(BytesIO(b"{}"))

        with (
            patch("tools.sync.urlopen", side_effect=fake_urlopen),
            patch("tools.sync.time.sleep", side_effect=sleeps.append),
        ):
            self.assertEqual(sync.download("DU/1919/1"), b"{}")
        self.assertEqual(len(calls), 2)
        self.assertIn(42.0, sleeps)

    def test_long_retry_after_gives_up(self):
        error = HTTPError("u", 503, "Busy", {"Retry-After": "3600"}, None)
        with (
            patch("tools.sync.urlopen", side_effect=error),
            patch("tools.sync.time.sleep"),
            self.assertRaises(HTTPError),
        ):
            sync.download("DU/1919/1")

    def test_broken_history_pdf_is_skipped_not_fatal(self):
        from collections import Counter

        def fake_get(endpoint):
            if "/text/" in endpoint:
                return b"<html>error</html>"
            eli = endpoint
            texts = [{"fileName": "D.pdf", "type": "O"}]
            return json.dumps({"ELI": eli, "texts": texts}).encode()

        with tempfile.TemporaryDirectory() as tmp, patch("tools.sync.get", fake_get):
            cache, stats = Path(tmp), Counter()
            act = {"eli": "DU/1920/9", "scope": "history"}
            self.assertEqual(sync.fetch_one(cache, None, act, False, stats), "invalid")
            self.assertEqual(stats["history_invalid_pdf"], 1)
            self.assertFalse(list((cache / "pdf").glob("*")))
            with self.assertRaises(ValueError):  # default scope stays strict
                sync.fetch_one(cache, None, {"eli": "DU/1920/10"}, False, stats)

    def test_stop_on_refusal_and_budget(self):
        sync.POLICY["stop_on"] = (403, 429)
        attempts = []

        def refuse(endpoint):
            attempts.append(endpoint)
            raise HTTPError(endpoint, 403, "Forbidden", {}, None)

        with self.assertRaises(sync.SourceRefused):
            sync.counted(refuse, "DU/1919/1")
        self.assertEqual(attempts, ["DU/1919/1"])
        sync.POLICY["max_requests"] = sync.COST["requests"] + 1
        self.assertEqual(sync.counted(lambda e: b"ok", "a"), b"ok")
        with self.assertRaises(sync.BudgetExhausted):
            sync.counted(lambda e: b"ok", "b")


class InventoryTests(unittest.TestCase):
    def test_default_scope_rows_unchanged(self):
        from tools.audit_acts import inventory

        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            server = HistoryEli(all_acts())
            server.refresh(cache / "eli/list/DU", YEAR)
            default, _ = inventory(cache)
            wide, _ = inventory(cache, ("statute",))
        self.assertEqual(sorted(default), sorted(ACTS))
        self.assertTrue(all("scope" not in a for a in default.values()))
        self.assertEqual(sorted(wide), sorted({**ACTS, **HISTORY}))
        for eli in ACTS:
            self.assertEqual(default[eli], wide[eli])
        self.assertEqual(wide["DU/1920/6"]["status"], "unknown")
        self.assertIs(wide["DU/1920/6"]["text_pdf"], False)


if __name__ == "__main__":
    unittest.main()
