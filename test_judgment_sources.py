"""N08 on mocks only: a local fake HTTP server on 127.0.0.1 (ephemeral port, stopped in
tearDown) and synthetic Parquet. Invented courts, signatures and texts. No real source is
contacted; a guard fails any socket to a non-loopback address."""

import io
import json
import socket
import sqlite3
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from tools import judgment_sources as js
from tools.judgments_update import RateLimiter, search_segment

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:  # pragma: no cover - the audit extra is missing
    pa = pq = None


# --------------------------------------------------------------------------- fixtures


def item(
    i, case=None, court="Sąd Rejonowy w Zmyślonowie", text=None, date="2024-05-02"
):
    return {
        "id": i,
        "courtType": "COMMON",
        "courtCases": [{"caseNumber": case or f"I C {i}/24"}],
        "judgmentType": "SENTENCE",
        "judgmentDate": date,
        "textContent": text or f"<p>Fikcyjny wyrok numer {i} w sprawie o zapłatę</p>",
        "source": {"code": "COMMON_COURT", "judgmentId": f"9999000000{i:05d}_I_C"},
        "division": {"court": {"name": court}},
    }


class Script:
    """What the fake server answers. failures[(path, page)] is a list of (status,
    Retry-After or None) answered before the real page; truncate[(path, page)] counts
    responses cut mid-body; bodies[(path, page)] is a list of raw 200 bodies (malformed
    payloads) answered before the real page."""

    def __init__(self, pages, deleted=None):
        self.pages = pages
        self.deleted = deleted or {}
        self.failures, self.truncate, self.log = {}, {}, []
        self.bodies = {}
        self.lock = threading.Lock()

    def answer(self, path, query):
        page = int(query.get("pageNumber", ["0"])[0])
        size = int(query.get("pageSize", ["50"])[0])
        with self.lock:
            self.log.append((path, page))
            queue = self.failures.get((path, page))
            if queue:
                return (*queue.pop(0), None)
            raw = self.bodies.get((path, page))
            if raw:
                return 200, None, (raw.pop(0), False)
            cut = self.truncate.get((path, page), 0)
            if cut:
                self.truncate[(path, page)] = cut - 1
        source = self.deleted if path.endswith("deletedJudgments") else self.pages
        items = source.get(page, [])
        links = [{"rel": "self", "href": path}]
        if page + 1 in source and len(items) >= size:
            links.append({"rel": "next", "href": path})
        body = json.dumps({"links": links, "items": items, "info": {}}).encode()
        return 200, None, (body, bool(cut))


class FakeServer:
    def __init__(self, script):
        self.script = script
        script_ref = script

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                status, after, payload = script_ref.answer(
                    url.path, parse_qs(url.query)
                )
                if status != 200:
                    self.send_response(status)
                    if after is not None:
                        self.send_header("Retry-After", after)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body, cut = payload
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[: len(body) // 2] if cut else body)
                if cut:
                    self.close_connection = True

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, args=(0.05,), daemon=True
        )
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


def polite(sleeps):
    return js.PoliteHttp(
        0,
        limiter=RateLimiter(0),
        backoff=(1, 2),
        sleep=sleeps.append,
        max_wait=300,
        max_429=1,
    )


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "orzeczenia użytkownika"
        self.tmp = Path(tmp.name)

    def db(self, sid):
        return sqlite3.connect(self.target / sid / "segment.sqlite")

    def ids(self, sid):
        with self.db(sid) as db:
            return sorted(r[0] for r in db.execute("SELECT source_id FROM documents"))


class SaosBase(Base):
    def serve(self, pages, deleted=None):
        self.script = Script(pages, deleted)
        self.server = FakeServer(self.script)
        self.addCleanup(self.server.stop)

    def sync(self, sleeps=None, **kw):
        sleeps = [] if sleeps is None else sleeps
        kw.setdefault("page_size", 2)
        kw.setdefault("limit", 100)
        kw.setdefault("accept_unverified_terms", "saos")
        self.http = polite(sleeps)
        return js.sync(
            "saos", self.target, base_url=self.server.url, http=self.http, **kw
        )

    def dump_pages(self):
        return [p for path, p in self.script.log if path.endswith("dump/judgments")]


# --------------------------------------------------------------------------- registry


class RegistryTests(unittest.TestCase):
    def test_registry_records_terms_separately_and_unknowns_explicitly(self):
        reg = js.load_registry()["sources"]
        self.assertEqual(list(reg), ["saos", "juddges-pl-nsa", "common-courts", "kio"])
        for sid, e in reg.items():
            for key in (
                "version",
                "address",
                "attribution",
                "coverage",
                "availability",
            ):
                self.assertIn(key, e, sid)
            self.assertIn("compilation", e["terms"])
            self.assertIn("source_data", e["terms"])
            if e["version"] is None:
                self.assertTrue(e["version_note"] or e["availability"] == "unavailable")
            if e["coverage"]["records"] is None:
                self.assertTrue(e["coverage"]["records_note"], sid)
        # a compilation licence does not settle the source data
        nsa = reg["juddges-pl-nsa"]
        self.assertEqual(nsa["terms"]["compilation"]["licence"], "CC BY 4.0")
        self.assertEqual(nsa["terms"]["source_data"]["status"], "not_verified")
        self.assertEqual(js.terms_status(nsa), "partial")
        for sid in reg:
            self.assertTrue(js.needs_ack(reg[sid]), sid)
        self.assertEqual(
            js.describe("saos", reg["saos"])["terms_label"], "terms not verified"
        )
        self.assertEqual(reg["common-courts"]["availability"], "unavailable")
        self.assertEqual(reg["kio"]["availability"], "unavailable")

    def test_catalogue_ids_match_the_registry(self):
        from tools import setup_plan as sp

        self.assertEqual(
            set(sp.load_catalogue()["judgment_sources"]),
            set(js.load_registry()["sources"]),
        )
        self.assertEqual(set(sp.JUDGMENT_SOURCES), set(js.load_registry()["sources"]))

    def test_shared_stores_are_refused_without_touching_them(self):
        for rel in js.PROTECTED:
            with self.assertRaises(js.Refused):
                js.check_target(js.ROOT / rel / "x")
        with self.assertRaises(js.Refused):
            js.check_target(None)

    def test_setup_view_is_pure(self):
        with tempfile.TemporaryDirectory() as t:
            status, items = js.setup_view(["saos"], t)
            self.assertEqual(status, "experimental")
            self.assertIn("--plan", items[0]["command"])
            self.assertEqual(
                js.setup_view(["kio", "common-courts"], t)[0], "unavailable"
            )
            self.assertEqual(list(Path(t).iterdir()), [])


# --------------------------------------------------------------------------- SAOS on mock


class SaosMockTests(SaosBase):
    def test_plan_changes_nothing_and_needs_no_network(self):
        p = js.plan("saos", self.target, years="2024-2025", limit=200)
        self.assertFalse(self.target.exists())
        self.assertEqual(p["requests"]["max_dump_pages"], 4)
        self.assertIsNone(p["requests"]["estimate"])
        self.assertEqual(p["bytes"]["max_estimate"], 200 * 60000)
        self.assertTrue(p["requires_acknowledgement"])
        self.assertEqual(p["years"], [2024, 2025])

    def test_unverified_terms_need_acknowledgement(self):
        self.serve({0: [item(1)]})
        with self.assertRaisesRegex(js.Refused, "terms not verified"):
            self.sync(accept_unverified_terms=None)
        self.assertEqual(self.script.log, [])
        self.assertFalse(self.target.exists())

    def test_pagination_dedup_within_and_across_pages_and_manifest(self):
        pages = {
            0: [item(1), item(2)],
            1: [item(2), item(3)],  # same source id again on the next page
            2: [item(4, case="I C 1/24", court="Sąd Rejonowy w Bajkowie")],
        }
        self.serve(pages)
        result, code = self.sync(years="2024")
        self.assertEqual(code, "ok")
        self.assertTrue(result["complete"])
        self.assertEqual(self.dump_pages(), [0, 1, 2])
        self.assertEqual(self.ids("saos"), ["1", "2", "3", "4"])
        self.assertEqual(result["counts"], {"inserted": 4, "unchanged": 1})
        # same signature I C 1/24 in two different courts stays two records
        with self.db("saos") as db:
            courts = db.execute(
                "SELECT court FROM documents WHERE signature='I C 1/24' ORDER BY id"
            ).fetchall()
        self.assertEqual(len(courts), 2)
        manifest = json.loads((self.target / "saos/manifest.json").read_text())
        self.assertEqual(manifest["counts"]["documents"], 4)
        self.assertEqual(manifest["terms_status"], "not_verified")
        self.assertEqual(manifest["window"]["judgment_start"], "2024-01-01")
        self.assertTrue(manifest["acknowledged_unverified_terms"])
        self.assertIn("mock_only", manifest["integration"])

    def test_limit_and_resume_from_cursor_without_refetch(self):
        self.serve({0: [item(1), item(2)], 1: [item(3), item(4)], 2: [item(5)]})
        first, code = self.sync(limit=2)
        self.assertEqual((code, first["complete"]), ("ok", False))
        self.assertEqual(self.ids("saos"), ["1", "2"])
        self.assertIsNotNone(first["resume"])
        second, _ = self.sync(limit=100)
        self.assertTrue(second["complete"])
        self.assertEqual(self.dump_pages(), [0, 1, 2])
        self.assertEqual(self.ids("saos"), ["1", "2", "3", "4", "5"])

    def test_429_with_retry_after_waits_and_retries(self):
        self.serve({0: [item(1)]})
        self.script.failures[("/api/dump/judgments", 0)] = [(429, "7")]
        sleeps = []
        _result, code = self.sync(sleeps)
        self.assertEqual(code, "ok")
        self.assertIn(7.0, sleeps)
        self.assertEqual(self.dump_pages(), [0, 0])
        self.assertEqual(self.ids("saos"), ["1"])

    def test_429_without_retry_after_uses_backoff(self):
        self.serve({0: [item(1)]})
        self.script.failures[("/api/dump/judgments", 0)] = [(429, None)]
        sleeps = []
        _result, code = self.sync(sleeps)
        self.assertEqual(code, "ok")
        self.assertEqual(sleeps[0], 1)

    def test_repeated_429_stops_and_keeps_cursor(self):
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        self.script.failures[("/api/dump/judgments", 1)] = [(429, "1"), (429, "1")]
        result, code = self.sync()
        self.assertEqual(code, "stopped")
        self.assertIn("429 repeated", result["stopped"])
        self.assertEqual(self.ids("saos"), ["1", "2"])
        state = json.loads((self.target / "saos/state.json").read_text())
        self.assertEqual(state["page"], 1)
        result, code = self.sync()  # retry after the failure resumes at page 1
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(self.ids("saos"), ["1", "2", "3"])

    def test_retry_after_above_cap_stops(self):
        self.serve({0: [item(1)]})
        self.script.failures[("/api/dump/judgments", 0)] = [(429, "3600")]
        result, code = self.sync()
        self.assertEqual(code, "stopped")
        self.assertIn("Retry-After", result["stopped"])

    def test_403_stops_records_and_is_not_retried(self):
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        self.script.failures[("/api/dump/judgments", 1)] = [(403, None)]
        result, code = self.sync()
        self.assertEqual(code, "stopped")
        self.assertEqual(result["blocked"]["status"], 403)
        self.assertEqual(self.dump_pages(), [0, 1])
        calls = len(self.script.log)
        with self.assertRaisesRegex(js.Refused, "403"):
            self.sync()
        self.assertEqual(len(self.script.log), calls)  # refused before any request
        result, code = self.sync(clear_block=True)
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(self.ids("saos"), ["1", "2", "3"])

    def test_server_error_and_truncated_page_are_retried_not_stored(self):
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        self.script.failures[("/api/dump/judgments", 0)] = [(503, None)]
        self.script.truncate[("/api/dump/judgments", 1)] = 1  # cut mid-body once
        sleeps = []
        result, code = self.sync(sleeps)
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(sleeps[:2], [1, 1])
        for raw in (self.target / "saos/raw").glob("*.json"):
            json.loads(raw.read_bytes())  # no damaged page was kept
        self.assertEqual(self.ids("saos"), ["1", "2", "3"])

    def test_interruption_mid_page_resumes_without_duplicates(self):
        self.serve({0: [item(1), item(2)], 1: [item(3), item(4)], 2: [item(5)]})
        real = js.Segment.upsert
        calls = []

        def crash(seg, rec, *a, **k):
            calls.append(rec["source_id"])
            if rec["source_id"] == "4":
                raise KeyboardInterrupt
            return real(seg, rec, *a, **k)

        with (
            mock.patch.object(js.Segment, "upsert", crash),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.sync()
        self.assertEqual(self.ids("saos"), ["1", "2"])  # page 1 rolled back
        result, code = self.sync()
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(self.ids("saos"), ["1", "2", "3", "4", "5"])
        self.assertEqual(self.dump_pages(), [0, 1, 2])  # stored page 1 reused
        with self.db("saos") as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM revisions").fetchone()[0], 5
            )

    def test_deletions_feed_tombstones_and_reports(self):
        self.serve(
            {0: [item(1), item(2)], 1: [item(3)]},
            deleted={0: [{"id": 2}, 77]},
        )
        result, code = self.sync()
        self.assertEqual(code, "ok")
        self.assertEqual(result["deletions"]["counts"], {"tombstoned": 1, "unknown": 1})
        self.assertEqual(result["tombstones"], 1)
        self.assertEqual(self.ids("saos"), ["1", "3"])
        self.assertEqual(
            search_segment(self.target / "saos", "zapłatę", 10)[0]["source_id"], "1"
        )
        self.assertEqual(
            sorted(
                r["source_id"] for r in search_segment(self.target / "saos", "zapłatę")
            ),
            ["1", "3"],
        )
        with self.db("saos") as db:
            self.assertEqual(
                db.execute("SELECT reason FROM tombstones").fetchall(),
                [("deletions_feed",)],
            )
            actions = [r[0] for r in db.execute("SELECT action FROM revisions")]
        self.assertEqual(actions.count("deleted"), 1)
        # next window: a new record gets a fresh id, no collision after the tombstone
        self.script.pages = {0: [item(1), item(9)]}
        result, code = self.sync(next_=True)
        self.assertEqual(code, "ok")
        with self.db("saos") as db:
            rows = db.execute("SELECT id FROM documents").fetchall()
        self.assertEqual(len(rows), len({r[0] for r in rows}))
        self.assertEqual(self.ids("saos"), ["1", "3", "9"])

    def test_unfinished_window_with_other_years_is_refused(self):
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        self.sync(years="2024", limit=2)
        with self.assertRaisesRegex(js.Refused, "unfinished"):
            self.sync(years="2023")

    def test_cli_plan_and_sync_on_mock(self):
        import argparse

        from tools.judgment_sources import main_sync

        self.serve({0: [item(1)]})
        p = argparse.ArgumentParser()
        js.sync_options(p)
        a = p.parse_args(
            [
                "--source",
                "saos",
                "--target",
                str(self.target),
                "--plan",
                "--years",
                "2024",
            ]
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main_sync(a), 0)
        self.assertEqual(json.loads(buf.getvalue())["action"], "plan")
        self.assertFalse(self.target.exists())
        a = p.parse_args(["--source", "saos", "--target", str(self.target)])
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            self.assertEqual(main_sync(a), 2)
        self.assertIn("terms not verified", json.loads(buf.getvalue())["error"])
        a = p.parse_args(
            ["--source", "saos", "--target", str(self.target), "--base-url",
             self.server.url, "--interval", "0", "--page-size", "5",
             "--accept-unverified-terms", "saos"]
        )  # fmt: skip
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            self.assertEqual(main_sync(a), 0)
        self.assertEqual(json.loads(buf.getvalue())["documents"], 1)
        for src in ("kio", "common-courts"):
            a = p.parse_args(
                [
                    "--source",
                    src,
                    "--target",
                    str(self.target),
                    "--accept-unverified-terms",
                    src,
                ]
            )
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main_sync(a), 2)


# --------------------------------------------------------------------------- P06


class DisclosureTests(SaosBase):
    """P06: before any optional download the user sees the source, the date the terms
    were checked, restrictions, the year range and the size; unknown stays unknown.
    Sources with unverified terms are experimental and need a per-source opt-in."""

    def test_registry_marks_addresses_as_not_rechecked_and_all_sources_experimental(
        self,
    ):
        reg = js.load_registry()["sources"]
        for sid, e in reg.items():
            self.assertTrue(e["address"].get("home"), sid)
            chk = e["address_check"]
            # S09 re-checked only the Hugging Face metadata of JuDDGES pl-nsa
            pinned = sid == "juddges-pl-nsa"
            expected = "rechecked_online" if pinned else "not_rechecked_online"
            self.assertEqual(chk["status"], expected, sid)
            self.assertTrue(chk["documented_in"] and chk["note"], sid)
            # no source data terms were verified: nothing is promoted on a guess
            self.assertEqual(e["terms"]["source_data"]["status"], "not_verified", sid)
            d = js.describe(sid, e)
            self.assertTrue(d["experimental"], sid)
            self.assertFalse(d["automatic_downloads"], sid)
            self.assertEqual(d["opt_in"], f"--accept-unverified-terms {sid}")
        self.assertIn("api-pobierania-danych", reg["saos"]["address"]["documentation"])

    def test_plan_discloses_terms_date_restrictions_years_and_size(self):
        p = js.plan("saos", self.target, years="2024-2025", limit=200)
        d = p["disclosure"]
        self.assertFalse(self.target.exists())
        self.assertTrue(d["experimental"])
        self.assertFalse(d["automatic_downloads"])
        self.assertEqual(
            d["terms_checked"], {"compilation": "2026-12-15", "source_data": "unknown"}
        )
        self.assertTrue(any("robots.txt" in r for r in d["restrictions"]))
        self.assertTrue(any("--accept-unverified-terms saos" in r for r in d["restrictions"]))  # fmt: skip
        self.assertEqual(d["years"]["requested"], [2024, 2025])
        self.assertEqual(d["years"]["available"], "unknown")
        self.assertEqual(d["size"]["records_in_years"], "unknown")
        self.assertEqual(d["size"]["transfer_bytes"], "unknown")
        self.assertEqual(d["size"]["transfer_bytes_max"], 200 * 60000)
        self.assertEqual(d["size"]["records_at_source"], 546669)
        self.assertEqual(d["address_check"]["status"], "not_rechecked_online")
        self.assertEqual(d["opt_in"]["flag"], "--accept-unverified-terms saos")
        # no years: the whole source, said in words
        whole = js.plan("saos", self.target)["disclosure"]
        self.assertEqual(whole["years"]["requested"], "all")
        self.assertIn("wszystkie", js.disclosure_text(whole))
        # a source without any measured size: everything unknown, nothing invented
        cc = js.plan("common-courts", self.target)["disclosure"]
        self.assertEqual(cc["size"]["records_at_source"], "unknown")
        self.assertEqual(cc["size"]["transfer_bytes"], "unknown")
        self.assertEqual(cc["terms_checked"]["source_data"], "unknown")
        self.assertFalse(self.target.exists())

    def test_text_shows_every_required_item(self):
        d = js.plan("saos", self.target, years="2024", limit=100)["disclosure"]
        text = js.disclosure_text(d)
        for needle in (
            "źródło saos",
            "EKSPERYMENTALNE",
            "Warunki sprawdzono: opracowanie 2026-12-15, dane źródłowe unknown",
            "Ograniczenia:",
            "Zakres lat: żądany 2024–2024; u źródła unknown",
            "w wybranych latach unknown",
            "transfer najwyżej 6000000 B",
            "nie sprawdzono ich ponownie online",
            "Zgoda: --accept-unverified-terms saos",
        ):
            self.assertIn(needle, text)

    def test_disclosure_is_shown_before_the_first_request(self):
        import argparse

        self.serve({0: [item(1)]})
        seen = []
        real = js._show

        def show(d):
            seen.append(len(self.script.log))  # requests already made
            real(d)

        p = argparse.ArgumentParser()
        js.sync_options(p)
        a = p.parse_args(
            ["--source", "saos", "--target", str(self.target), "--base-url",
             self.server.url, "--interval", "0", "--page-size", "5",
             "--accept-unverified-terms", "saos"]
        )  # fmt: skip
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(js, "_show", show),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            self.assertEqual(js.main_sync(a), 0)
        self.assertEqual(seen, [0])
        self.assertIn("Zakres lat", err.getvalue())
        self.assertIn("(podano)", err.getvalue())
        result = json.loads(out.getvalue())
        self.assertTrue(result["disclosure"]["opt_in"]["given"])
        manifest = json.loads((self.target / "saos/manifest.json").read_text())
        self.assertEqual(
            manifest["acknowledged_unverified_terms"]["flag"],
            "--accept-unverified-terms saos",
        )

    def test_opt_in_is_per_source(self):
        self.serve({0: [item(1)]})
        for wrong in (None, True, "juddges-pl-nsa", "SAOS"):
            with self.assertRaisesRegex(js.Refused, "eksperymentalne"):
                self.sync(accept_unverified_terms=wrong)
        with self.assertRaisesRegex(js.Refused, "innego"):
            self.sync(accept_unverified_terms="juddges-pl-nsa")
        self.assertEqual(self.script.log, [])
        self.assertFalse(self.target.exists())
        import argparse

        p = argparse.ArgumentParser()
        js.sync_options(p)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(  # the flag needs a source id, a bare flag is a usage error
                ["--source", "saos", "--target", str(self.target),
                 "--accept-unverified-terms"]
            )  # fmt: skip
        a = p.parse_args(
            ["--source", "saos", "--target", str(self.target), "--base-url",
             self.server.url, "--accept-unverified-terms", "juddges-pl-nsa"]
        )  # fmt: skip
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(js.main_sync(a), 2)
        refused = json.loads(out.getvalue())
        self.assertTrue(refused["refused"])
        self.assertFalse(refused["disclosure"]["opt_in"]["given"])
        self.assertIn("NIE podano", err.getvalue())
        self.assertEqual(self.script.log, [])
        self.assertFalse(self.target.exists())


class AdapterErrorTests(SaosBase):
    """P06: errors, refusals, malformed payloads, deletions and resume, on the mock."""

    DUMP = "/api/dump/judgments"
    DELETED = "/api/dump/deletedJudgments"

    def test_client_error_stops_without_retry_and_resumes(self):
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        self.script.failures[(self.DUMP, 1)] = [(404, None)]
        sleeps = []
        result, code = self.sync(sleeps)
        self.assertEqual(code, "stopped")
        self.assertIn("HTTP 404", result["stopped"])
        self.assertEqual(self.dump_pages(), [0, 1])  # one attempt, no retry loop
        self.assertEqual(sleeps, [])
        self.assertEqual(self.ids("saos"), ["1", "2"])
        self.assertIsNotNone(result["resume"])
        result, code = self.sync()
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(self.dump_pages(), [0, 1, 1])  # page 0 not fetched again
        self.assertEqual(self.ids("saos"), ["1", "2", "3"])

    def test_persistent_server_errors_give_up_and_keep_the_cursor(self):
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        self.script.failures[(self.DUMP, 1)] = [(500, None)] * 3
        result, code = self.sync()
        self.assertEqual(code, "stopped")
        self.assertIn("Giving up", result["stopped"])
        self.assertEqual(self.ids("saos"), ["1", "2"])
        self.assertEqual(list((self.target / "saos/raw").glob("*p00001.json")), [])
        result, code = self.sync()
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(self.ids("saos"), ["1", "2", "3"])

    def test_malformed_payloads_stop_are_not_stored_and_are_refetched(self):
        bad = [
            b"[]",  # not an object
            b'{"items": "x"}',  # items not a list
            b'{"items": [{"courtType": "COMMON"}]}',  # an item without id
            b'{"items": [{"id": "abc"}]}',  # id not a number
            b'{"items": [], "links": "next"}',  # links not a list
        ]
        self.serve({0: [item(1), item(2)], 1: [item(3)]})
        for body in bad:
            self.script.bodies[(self.DUMP, 1)] = [body]
            result, code = self.sync()
            self.assertEqual(code, "stopped", body)
            self.assertIn("Malformed payload", result["stopped"])
            self.assertFalse(result["complete"])
            self.assertEqual(self.ids("saos"), ["1", "2"])
            for raw in (self.target / "saos/raw").glob("*.json"):
                self.assertNotEqual(raw.read_bytes(), body)  # never kept
        result, code = self.sync()
        self.assertEqual((code, result["complete"]), ("ok", True))
        self.assertEqual(self.ids("saos"), ["1", "2", "3"])
        with self.db("saos") as db:
            self.assertNotIn(
                ("None",), db.execute("SELECT source_id FROM documents").fetchall()
            )

    def test_deletions_feed_error_is_reported_and_resumed_without_refetch(self):
        self.serve(
            {0: [item(1), item(2)], 1: [item(3), item(4)], 2: [item(5)]},
            deleted={0: [{"id": 2}, {"id": 4}], 1: [5]},
        )
        self.script.failures[(self.DELETED, 1)] = [(500, None)] * 3
        result, code = self.sync()
        self.assertEqual(code, "stopped")  # dump complete, deletions not
        self.assertTrue(result["complete"])
        self.assertIn("Giving up", result["deletions"]["stopped"])
        self.assertFalse(result["deletions"]["complete"])
        self.assertEqual(self.ids("saos"), ["1", "3", "5"])  # page 0 applied
        calls = list(self.script.log)
        result, code = self.sync()  # same command: the deletions feed resumes
        self.assertEqual(code, "ok")
        self.assertTrue(result["deletions"]["complete"])
        new = self.script.log[len(calls) :]
        self.assertEqual(new, [(self.DELETED, 1)])  # no dump page, no page 0 again
        self.assertEqual(self.ids("saos"), ["1", "3"])
        self.assertEqual(result["tombstones"], 3)

    def test_deletions_feed_403_blocks_and_malformed_feed_stops(self):
        self.serve({0: [item(1)]}, deleted={0: [1]})
        self.script.failures[(self.DELETED, 0)] = [(403, None)]
        result, code = self.sync()
        self.assertEqual(code, "stopped")
        self.assertEqual(result["blocked"]["status"], 403)
        self.assertEqual(self.ids("saos"), ["1"])  # nothing removed on a refusal
        with self.assertRaisesRegex(js.Refused, "403"):
            self.sync()
        self.script.bodies[(self.DELETED, 0)] = [b'{"items": [{"x": 1}]}']
        result, code = self.sync(clear_block=True)
        self.assertEqual(code, "stopped")
        self.assertIn("Malformed payload", result["deletions"]["stopped"])
        self.assertEqual(self.ids("saos"), ["1"])
        result, code = self.sync()
        self.assertEqual((code, result["tombstones"]), ("ok", 1))
        self.assertEqual(self.ids("saos"), [])

    def test_withdrawn_record_republished_later_is_current_again(self):
        self.serve({0: [item(1), item(2)]}, deleted={0: [2]})
        result, _ = self.sync()
        self.assertEqual((result["tombstones"], self.ids("saos")), (1, ["1"]))
        self.script.pages = {0: [item(2, text="<p>Fikcyjny wyrok ponownie</p>")]}
        self.script.deleted = {}
        state = json.loads((self.target / "saos/state.json").read_text())
        state["run_started"] = "2026-01-01T00:00:00+00:00"  # a distinct next window
        (self.target / "saos/state.json").write_text(json.dumps(state))
        result, code = self.sync(next_=True)
        self.assertEqual(code, "ok")
        self.assertEqual(result["revived"], 1)
        self.assertEqual((result["tombstones"], self.ids("saos")), (0, ["1", "2"]))
        hits = search_segment(self.target / "saos", "ponownie")
        self.assertEqual([h["source_id"] for h in hits], ["2"])
        with self.db("saos") as db:
            actions = [
                r[0]
                for r in db.execute(
                    "SELECT action FROM revisions WHERE source_id='2' ORDER BY rowid"
                )
            ]
        self.assertEqual(actions, ["inserted", "deleted", "inserted"])  # history kept


# --------------------------------------------------------------------------- Parquet


def nsa_rows(ids, sig="II SA/Zm 1/24", court="WSA w Zmyślonowie"):
    import datetime

    return [
        {
            "judgment_id": f"NSA{i}",
            "docket_number": sig if i == ids[0] else f"II SA/Zm {i}/24",
            "judgment_date": datetime.datetime(2020 + i % 5, 3, 1),
            "court_name": court,
            "judgment_type": "Wyrok",
            "full_text": f"Fikcyjne uzasadnienie numer {i} o podatku od nieruchomości",
        }
        for i in ids
    ]


def write_parquet(path, rows, row_group_size=3):
    table = pa.Table.from_pylist(rows)
    pq.write_table(table, path, row_group_size=row_group_size)
    return path


@unittest.skipIf(pq is None, "pyarrow (extra audit) is not installed")
class ParquetTests(Base):
    SID = "juddges-pl-nsa"

    def sync(self, files, **kw):
        kw.setdefault("accept_unverified_terms", self.SID)
        return js.sync(self.SID, self.target, parquet=files, **kw)

    def test_plan_reads_metadata_only(self):
        f = write_parquet(self.tmp / "a.parquet", nsa_rows(range(1, 8)))
        p = js.plan(self.SID, self.target, parquet=[f], years="2021-2022")
        self.assertEqual(p["records"]["rows"], 7)
        self.assertEqual(p["records"]["in_years"], 4)  # 2021: 1,6; 2022: 2,7
        self.assertEqual(p["requests"]["estimate"], 0)
        self.assertFalse(self.target.exists())

    def test_requires_ack_and_existing_file(self):
        f = write_parquet(self.tmp / "a.parquet", nsa_rows([1]))
        with self.assertRaisesRegex(js.Refused, "partly verified"):
            self.sync([f], accept_unverified_terms=None)
        with self.assertRaisesRegex(js.Refused, "Brak pliku"):
            self.sync([self.tmp / "missing.parquet"])

    def test_limit_resume_duplicates_and_years(self):
        rows = nsa_rows(range(1, 9))
        rows.insert(4, dict(rows[1]))  # the same source id twice in the input
        f = write_parquet(self.tmp / "a.parquet", rows)
        r1, code = self.sync([f], limit=4)
        self.assertEqual((code, r1["complete"], r1["stopped"]), ("ok", False, "limit"))
        self.assertEqual(len(self.ids(self.SID)), 4)
        r2, _ = self.sync([f])
        self.assertTrue(r2["complete"])
        self.assertEqual(len(self.ids(self.SID)), 8)
        self.assertEqual(r2["counts"]["duplicate_in_input"], 1)
        self.assertEqual(r2["counts"]["unchanged"], 1)
        manifest = json.loads((self.target / self.SID / "manifest.json").read_text())
        self.assertEqual(manifest["inputs"]["parquet"][0]["rows"], 9)
        self.assertEqual(manifest["terms"]["compilation"]["licence"], "CC BY 4.0")
        # --years on a new target filters by decision year
        other = self.tmp / "inny"
        res, _ = js.sync(
            self.SID, other, parquet=[f], years="2021", accept_unverified_terms=self.SID
        )
        self.assertEqual(res["documents"], 2)

    def test_interruption_mid_batch_resumes_without_duplicates(self):
        f = write_parquet(self.tmp / "a.parquet", nsa_rows(range(1, 8)))

        def boom(r):
            if r == 5:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.sync([f], interrupt=boom)
        res, _ = self.sync([f])
        self.assertTrue(res["complete"])
        self.assertEqual(len(self.ids(self.SID)), 7)
        with self.db(self.SID) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM revisions").fetchone()[0], 7
            )

    def test_record_missing_from_new_snapshot_is_tombstoned(self):
        f = write_parquet(self.tmp / "a.parquet", nsa_rows(range(1, 6)))
        self.sync([f])
        g = write_parquet(self.tmp / "b.parquet", nsa_rows([1, 2, 4, 5, 6]))
        res, _ = self.sync([g])
        self.assertEqual(res["deletions"]["tombstoned"], 1)
        self.assertEqual(res["deletions"]["ids"], ["NSA3"])
        self.assertEqual(self.ids(self.SID), ["NSA1", "NSA2", "NSA4", "NSA5", "NSA6"])
        self.assertEqual(res["tombstones"], 1)
        hits = search_segment(self.target / self.SID, "uzasadnienie numer 3")
        self.assertEqual(hits, [])

    def test_unfinished_snapshot_change_is_refused(self):
        f = write_parquet(self.tmp / "a.parquet", nsa_rows(range(1, 6)))
        self.sync([f], limit=2)
        g = write_parquet(self.tmp / "b.parquet", nsa_rows([1]))
        with self.assertRaisesRegex(js.Refused, "Niedokończony"):
            self.sync([g])

    def test_missing_columns_are_reported(self):
        f = self.tmp / "zly.parquet"
        pq.write_table(pa.Table.from_pylist([{"id": 1, "text": "x"}]), f)
        with self.assertRaisesRegex(js.Refused, "brak kolumn"):
            self.sync([f])


@unittest.skipIf(pq is None, "pyarrow (extra audit) is not installed")
class CrossSourceTests(SaosBase):
    def test_same_signature_across_sources_and_courts(self):
        text = (
            "<p>Fikcyjny wyrok w sprawie o zapłatę "
            + "z tytułu najmu lokalu " * 30
            + "</p>"
        )
        self.serve(
            {
                0: [
                    item(1, case="I C 5/24", court="Sąd Rejonowy w Zmyślonowie", text=text),
                    item(2, case="I C 5/24", court="Sąd Rejonowy w Bajkowie",
                         text="<p>" + "Inna fikcyjna treść " * 40 + "</p>"),
                ]
            }
        )  # fmt: skip
        self.sync()
        import datetime

        row = {
            "judgment_id": "X1",
            "docket_number": "I C 5/24",
            "judgment_date": datetime.datetime(2024, 5, 2),
            "court_name": "Sąd Rejonowy w Zmyślonowie",
            "judgment_type": "Wyrok",
            "full_text": "Fikcyjny wyrok w sprawie o zapłatę "
            + "z tytułu najmu lokalu " * 30,
        }
        f = write_parquet(self.tmp / "x.parquet", [row])
        js.sync(
            "juddges-pl-nsa",
            self.target,
            parquet=[f],
            accept_unverified_terms="juddges-pl-nsa",
        )
        report = js.duplicates(self.target)
        self.assertEqual(report["merged"], 0)
        labels = {(p["a"], p["b"]): p["label"] for p in report["pairs"]}
        self.assertEqual(
            labels[("judgment:juddges-pl-nsa:X1", "judgment:saos:1")], "same"
        )
        self.assertEqual(labels[("judgment:saos:1", "judgment:saos:2")], "distinct")
        self.assertEqual(self.ids("saos"), ["1", "2"])  # both courts kept


# --------------------------------------------------------------------------- offline guard


class NoNetworkGuard:
    """Fails any connect to a non-loopback address; records the attempts."""

    def __init__(self):
        self.attempts = []
        self.real = socket.socket.connect

    def __enter__(self):
        guard = self

        def connect(sock, address):
            host = address[0] if isinstance(address, tuple) else str(address)
            if host not in ("127.0.0.1", "::1", "localhost"):
                guard.attempts.append(address)
                raise OSError(f"network blocked by test: {address}")
            return guard.real(sock, address)

        real_resolve = socket.getaddrinfo

        def resolve(host, *args, **kw):  # a DNS lookup would already leave the machine
            if host not in ("127.0.0.1", "::1", "localhost"):
                guard.attempts.append((host, "dns"))
                raise OSError(f"name resolution blocked by test: {host}")
            return real_resolve(host, *args, **kw)

        self.patches = [
            mock.patch.object(socket.socket, "connect", connect),
            mock.patch.object(socket, "getaddrinfo", resolve),
        ]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


class OfflineDefaultTests(Base):
    def test_guard_detects_a_non_loopback_connect(self):
        with NoNetworkGuard() as g:
            s = socket.socket()
            try:
                with self.assertRaises(OSError):
                    s.connect(("192.0.2.1", 80))  # TEST-NET, never sent
            finally:
                s.close()
            with self.assertRaises(OSError):
                socket.getaddrinfo("example.invalid", 80)
        self.assertEqual(g.attempts, [("192.0.2.1", 80), ("example.invalid", "dns")])

    def test_default_settings_open_no_socket(self):
        import argparse

        with NoNetworkGuard() as g:
            p = argparse.ArgumentParser()
            js.sources_options(p)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(js.main_sources(p.parse_args([])), 0)
                self.assertEqual(
                    js.main_sources(p.parse_args(["--target", str(self.target)])), 0
                )
            for sid in js.load_registry()["sources"]:
                if sid != "juddges-pl-nsa":
                    js.plan(sid, self.target, years="2024")
            for sid in ("saos", "kio", "common-courts"):  # no acknowledgement
                with self.assertRaises(js.Refused):
                    js.sync(sid, self.target)
            with self.assertRaises(js.Offline):
                js.remote_query(self.target, "saos", "najem")
            if pq is not None:
                f = write_parquet(self.tmp / "a.parquet", nsa_rows([1, 2]))
                js.sync("juddges-pl-nsa", self.target, parquet=[f],
                        accept_unverified_terms="juddges-pl-nsa")  # fmt: skip
            js.setup_view(list(js.load_registry()["sources"]), self.target)
        self.assertEqual(g.attempts, [])

    def test_online_queries_need_opt_in(self):
        script = Script({})
        server = FakeServer(script)
        self.addCleanup(server.stop)
        reg = js.load_registry()
        reg["sources"]["saos"]["online_query"] = {
            "status": "available",
            "url": server.url + "/api/search/judgments",
            "query_param": "q",
        }
        with self.assertRaises(js.Offline):
            js.remote_query(self.target, "saos", "najem", registry=reg)
        self.assertEqual(script.log, [])
        with self.assertRaisesRegex(js.Refused, "accept-unverified"):
            js.set_online(self.target, "saos", None, reg)
        js.set_online(self.target, "saos", "saos", reg)
        http = polite([])
        out = js.remote_query(self.target, "saos", "najem", registry=reg, http=http)
        self.assertEqual(out["items"], [])
        self.assertEqual(len(script.log), 1)
        # the real registry has no verified endpoint: still refused after the opt-in
        with self.assertRaisesRegex(js.Refused, "niezintegrowane"):
            js.remote_query(self.target, "saos", "najem")
        js.set_online(self.target, None, None, reg)
        with self.assertRaises(js.Offline):
            js.remote_query(self.target, "saos", "najem", registry=reg)


class LexscopeCliTests(Base):
    """Registration in lexscope.py: same functions, one JSON object on stdout."""

    def cli(self, *args):
        import subprocess
        import sys

        root = Path(__file__).resolve().parent
        return subprocess.run(
            [sys.executable, str(root / "lexscope.py"), *args],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
            cwd=root,
        )

    def test_sources_and_plan_and_acts_sync_still_needs_out(self):
        r = self.cli("sources")
        self.assertEqual(r.returncode, 0, r.stderr)
        ids = [s["id"] for s in json.loads(r.stdout)["sources"]]
        self.assertEqual(ids, ["saos", "juddges-pl-nsa", "common-courts", "kio"])
        r = self.cli(
            "sync", "judgments", "--source", "saos", "--target", str(self.target),
            "--years", "2024", "--plan",
        )  # fmt: skip
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(json.loads(r.stdout)["changes"])
        self.assertFalse(self.target.exists())
        r = self.cli(
            "sync", "judgments", "--source", "saos", "--target", str(self.target)
        )
        self.assertEqual(r.returncode, 2)  # no terminal, no opt-in: refused (P06)
        self.assertTrue(json.loads(r.stdout)["refused"])
        self.assertFalse((self.target / "saos").exists())
        for needle in (
            "EKSPERYMENTALNE",
            "Warunki sprawdzono",
            "Zakres lat",
            "Rozmiar",
            "Zgoda: --accept-unverified-terms saos (NIE podano",
        ):
            self.assertIn(needle, r.stderr)  # fmt: skip
        r = self.cli("sync")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--out", r.stderr)


if __name__ == "__main__":
    unittest.main()
