"""Offline tests of the incremental importer: fake HTTP layer, fake clock, no network."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tools.judgments_update import (
    ADAPTERS,
    ID_BASE,
    Catalogue,
    Http,
    NotApproved,
    RateLimiter,
    SaosAdapter,
    Segment,
    Stop,
    require_permission,
    run,
    search_segment,
    status,
)


def item(
    i, text=None, date="2024-05-02", court="Sąd Rejonowy w Zmyślonowie", case=None
):
    return {
        "id": i,
        "courtType": "COMMON",
        "courtCases": [{"caseNumber": case or f"I C {i}/24"}],
        "judgmentType": "SENTENCE",
        "judgmentDate": date,
        "textContent": text
        or f"<div><p>Wyrok w sprawie {i} o zachowek</p><span>uzasadnienie</span></div>",
        "source": {"code": "COMMON_COURT", "judgmentId": f"9999000000{i:05d}_I_C"},
        "division": {"court": {"name": court}} if court else {"id": 1},
    }


class FakeServer:
    """Serves pages of the SAOS dump shape and records every URL."""

    def __init__(self, pages, fail=None):
        self.pages, self.fail, self.calls = pages, fail or {}, []

    def __call__(self, url):
        self.calls.append(url)
        page = int(url.split("pageNumber=")[1].split("&")[0])
        if page in self.fail:
            status = self.fail[page].pop(0) if self.fail[page] else 200
            if status != 200:
                return status, b"error"
        links = [{"rel": "self", "href": url}, {"rel": "next", "href": url}]
        body = {"links": links, "items": self.pages.get(page, [])}
        return 200, json.dumps(body, ensure_ascii=False).encode()


def http(server, sleeps=None):
    return Http(
        get=server,
        limiter=RateLimiter(0),
        backoff=(1, 2),
        sleep=(sleeps.append if sleeps is not None else lambda s: None),
    )


class RateAndStopTests(unittest.TestCase):
    def test_rate_limiter_spaces_requests(self):
        t = [100.0]
        slept = []

        def sleep(s):
            slept.append(s)
            t[0] += s

        limiter = RateLimiter(2.0, clock=lambda: t[0], sleep=sleep)
        limiter.wait()
        t[0] += 0.5
        limiter.wait()
        limiter.wait()
        self.assertEqual(slept, [1.5, 2.0])

    def test_stop_on_429_and_403_without_retry(self):
        for code in (429, 403):
            server = FakeServer({0: [item(1)]}, fail={0: [code]})
            with self.assertRaisesRegex(Stop, str(code)):
                http(server).get("https://x/?pageNumber=0&")
            self.assertEqual(len(server.calls), 1)

    def test_retry_with_backoff_on_server_error(self):
        sleeps = []
        server = FakeServer({0: [item(1)]}, fail={0: [503, 500]})
        h = http(server, sleeps)
        self.assertIn(b"items", h.get("https://x/?pageNumber=0&"))
        self.assertEqual(sleeps, [1, 2])
        self.assertEqual(h.requests, 3)

    def test_run_stops_and_keeps_cursor_on_429(self):
        server = FakeServer({0: [item(1), item(2)], 1: [item(3)]}, fail={1: [429]})
        with tempfile.TemporaryDirectory() as out:
            state = run(out, SaosAdapter(), http(server), page_size=2, max_pages=5)
            self.assertIn("429", state["stopped"])
            self.assertEqual(state["page"], 1)
            self.assertFalse(state["complete"])
            state = run(out, SaosAdapter(), http(server), page_size=2, max_pages=5)
            self.assertTrue(state["complete"])
            self.assertEqual(status(out)["documents"], 3)


class GuardTests(unittest.TestCase):
    def test_live_flag_and_owner_approval(self):
        with self.assertRaises(NotApproved):
            require_permission(ADAPTERS["saos"], live=False, owner_approved=False)
        require_permission(ADAPTERS["saos"], live=True, owner_approved=False)
        for name in ("cbosa", "ms-portal"):
            with self.assertRaisesRegex(NotApproved, "owner"):
                require_permission(ADAPTERS[name], live=True, owner_approved=False)
            require_permission(ADAPTERS[name], live=True, owner_approved=True)
            with self.assertRaises(NotImplementedError):
                ADAPTERS[name].pages({}, None)


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.pages = {0: [item(1), item(2)], 1: [item(3), item(4)], 2: [item(5)]}

    def test_resume_after_interruption_without_refetch(self):
        server = FakeServer(self.pages)
        with tempfile.TemporaryDirectory() as out:
            first = run(out, SaosAdapter(), http(server), page_size=2, max_pages=1)
            self.assertEqual((first["page"], first["complete"]), (1, False))
            second = run(out, SaosAdapter(), http(server), page_size=2, max_pages=9)
            self.assertTrue(second["complete"])
            pages = [int(u.split("pageNumber=")[1].split("&")[0]) for u in server.calls]
            self.assertEqual(pages, [0, 1, 2])
            self.assertEqual(status(out)["documents"], 5)
            self.assertEqual(second["requests"], 3)
            # completed segment: a further run does nothing
            run(out, SaosAdapter(), http(server), page_size=2, max_pages=9)
            self.assertEqual(len(server.calls), 3)

    def test_crash_after_raw_page_reuses_it(self):
        server = FakeServer(self.pages)
        with tempfile.TemporaryDirectory() as out:
            run(out, SaosAdapter(), http(server), page_size=2, max_pages=1)
            state_file = Path(out, "state.json")
            saved = state_file.read_text()
            run(out, SaosAdapter(), http(server), page_size=2, max_pages=1)
            # simulate a crash after page 1 was stored but before the cursor moved
            state_file.write_text(saved)
            with sqlite3.connect(Path(out, "segment.sqlite")) as db:
                n = db.execute("SELECT count(*) FROM documents").fetchone()[0]
            self.assertEqual(n, 4)
            state = run(out, SaosAdapter(), http(server), page_size=2, max_pages=9)
            self.assertEqual(state["pages_reused"], 1)
            self.assertEqual(len(server.calls), 3)
            self.assertEqual(status(out)["documents"], 5)
            self.assertEqual(state["counts"]["unchanged"], 2)

    def test_max_records_stops_before_fetch(self):
        server = FakeServer(self.pages)
        with tempfile.TemporaryDirectory() as out:
            state = run(out, SaosAdapter(), http(server), page_size=2, max_records=2)
            self.assertEqual(state["stopped"], "max_records")
            self.assertEqual(len(server.calls), 1)

    def test_idempotent_rerun_updates_changed_records(self):
        with tempfile.TemporaryDirectory() as out:
            run(
                out,
                SaosAdapter(),
                http(FakeServer({0: [item(1), item(2)]})),
                page_size=5,
                since="A",
            )
            changed = item(2, text="<p>Nowa treść orzeczenia o rentę</p>")
            state = run(
                out, SaosAdapter(), http(FakeServer({0: [item(1), changed]})),
                page_size=5, since="B",
            )  # fmt: skip
            self.assertEqual(state["counts"], {"unchanged": 1, "updated": 1})
            self.assertEqual(state["history"][0]["since"], "A")
            self.assertEqual(state["history"][0]["counts"], {"inserted": 2})
            self.assertEqual(status(out)["documents"], 2)
            self.assertEqual(status(out)["revisions"], 4)
            with sqlite3.connect(Path(out, "segment.sqlite")) as db:
                actions = [r[0] for r in db.execute("SELECT action FROM revisions")]
            self.assertEqual(actions, ["inserted", "inserted", "unchanged", "updated"])
            self.assertEqual(
                [r["source_id"] for r in search_segment(out, "rentę")], ["2"]
            )
            self.assertEqual(search_segment(out, "zachowek 2"), [])

    def test_unfinished_window_with_other_parameters_is_refused(self):
        server = FakeServer({0: [item(1), item(2)], 1: [item(3), item(4)]})
        with tempfile.TemporaryDirectory() as out:
            run(out, SaosAdapter(), http(server), page_size=2, max_pages=1, since="A")
            with self.assertRaisesRegex(ValueError, "unfinished window"):
                run(out, SaosAdapter(), http(server), page_size=2, since="B")


class SegmentTests(unittest.TestCase):
    def test_originals_preserved_and_html_converted(self):
        server = FakeServer({0: [item(7)]})
        with tempfile.TemporaryDirectory() as out:
            run(out, SaosAdapter(), http(server), page_size=5)
            raw = sorted(Path(out, "raw").glob("*.json"))
            self.assertEqual(len(raw), 1)
            served = server(server.calls[0])[1]
            self.assertEqual(raw[0].read_bytes(), served)
            seg = Segment(out)
            try:
                self.assertEqual(seg.original(ID_BASE + 1), item(7))
                self.assertEqual(
                    seg.text(ID_BASE + 1),
                    "Wyrok w sprawie 7 o zachowek\n\nuzasadnienie",
                )
            finally:
                seg.close()
            self.assertEqual(len(search_segment(out, "zachowek")), 1)
            self.assertEqual(search_segment(out, "span"), [])
            self.assertEqual(search_segment(out, "div"), [])


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cat = Path(self.tmp.name, "cat.sqlite")
        db = sqlite3.connect(self.cat)
        db.executescript("""CREATE TABLE documents(source,path,source_id,signature,
        decision_date,court,kind,sentence_flag,text_bytes,row_index,original_source,original_id);""")
        rows = [
            ("saos", "", "5", "I C 5/24", "2024-05-02", "Sąd Rejonowy w Zmyślonowie"),
            ("pl-court-enriched", "", "999900000006_I_C", "I C 6/24", "2024-05-02", "x"),
            ("pl-court-enriched", "", "K1", "II AKa 777/23", "2024-05-02", "Sąd Apelacyjnyw Zmyślonowie"),
            ("pl-court-enriched", "", "K2", "II AKa 777/22", "2024-05-02", "Sąd Apelacyjny w Bajkowie"),
        ]  # fmt: skip
        db.executemany(
            "INSERT INTO documents VALUES(?,?,?,?,?,?,NULL,0,1,0,NULL,NULL)", rows
        )
        db.commit()
        db.close()
        self.texts = {
            3: (
                "pl-court-enriched",
                "Wyrok sądu apelacyjnego " + "w sprawie karnej " * 40,
            ),
            4: ("pl-court-enriched", "Zupełnie inny tekst " * 40),
        }

    def check(self, rec):
        from tools.judgments_update import saos_record

        cat = Catalogue(self.cat)
        try:
            return cat.check(saos_record(rec, {}), self.texts.get)
        finally:
            cat.close()

    def test_dedup_order(self):
        self.assertEqual(self.check(item(5))[:2], ("present_same_id", 1))
        by_original = item(9)
        by_original["source"]["judgmentId"] = "999900000006_I_C"
        self.assertEqual(self.check(by_original)[:2], ("present_original_id", 2))
        body = "<p>Wyrok sądu apelacyjnego " + "w sprawie karnej " * 40 + "</p>"
        variant = item(
            11, text=body, court="Sąd Apelacyjny w Zmyślonowie", case="II  AKA 777 / 23"
        )
        self.assertEqual(self.check(variant)[:2], ("present_signature_match", 3))

    def test_same_signature_other_court_is_new(self):
        body = "<p>Wyrok sądu apelacyjnego " + "w sprawie karnej " * 40 + "</p>"
        other = item(
            12, text=body, court="Sąd Apelacyjny w Kraińcu", case="II AKa 777/23"
        )
        status_, target, unsure = self.check(other)
        self.assertEqual((status_, target), ("uncertain", None))
        self.assertEqual(unsure[0][1], "court_differs_text_same")
        different = item(13, text="<p>" + "Odmienna treść " * 50 + "</p>",
                         court="Sąd Apelacyjny w Kraińcu", case="II AKa 777/23")  # fmt: skip
        self.assertEqual(self.check(different)[:2], ("new", None))


if __name__ == "__main__":
    unittest.main()
