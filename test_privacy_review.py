"""Privacy review layer 2 (S04): batching, answer checks and the ledger, without a model."""

import json
import unittest

from tools import privacy_review as pr


def recs(n, text="Opis problemu w brzmieniu ustawy bez danych osób."):
    return [
        {"id": f"fd-{i:016x}", "title": f"Tytuł {i}", "claim": text} for i in range(n)
    ]


def answer(batch, decision="pass", **over):
    res = [
        {
            "id": r["id"],
            "decision": decision,
            "fields": [],
            "risks": [] if decision == "pass" else ["indirect_id"],
            "action": "brak",
        }
        for r in batch["records"]
    ]
    out = {"batch_id": batch["batch_id"], "results": res}
    out.update(over)
    return out


class Batches(unittest.TestCase):
    def test_disjoint_batches_with_neutral_ids_cover_all(self):
        made = pr.make_batches(recs(25))
        ids = [m["record_id"] for _, p in made for m in p["map"]]
        self.assertEqual(sorted(ids), sorted(r["id"] for r in recs(25)))
        self.assertTrue(all(8 <= len(b["records"]) <= 12 for b, _ in made[:-1]))
        for b, _ in made:
            self.assertEqual(
                [r["id"] for r in b["records"]],
                [f"r{i:02d}" for i in range(1, len(b["records"]) + 1)],
            )
            self.assertNotIn("fd-", json.dumps(b))

    def test_long_records_make_smaller_batches(self):
        made = pr.make_batches(recs(12, "x" * 20000), max_chars=60000)
        self.assertGreater(len(made), 1)


class Check(unittest.TestCase):
    def setUp(self):
        self.batch, self.private = pr.make_batches(recs(3))[0]

    def test_valid_answer(self):
        self.assertEqual(pr.check(self.batch, answer(self.batch)), [])

    def test_missing_or_reordered_ids_are_refused(self):
        a = answer(self.batch)
        a["results"] = a["results"][::-1]
        self.assertTrue(pr.check(self.batch, a))
        a = answer(self.batch)
        a["results"].pop()
        self.assertTrue(pr.check(self.batch, a))
        self.assertTrue(pr.check(self.batch, answer(self.batch, batch_id="other")))

    def test_unknown_codes_and_quotes_are_refused(self):
        a = answer(self.batch, "hold")
        a["results"][0]["risks"] = ["made_up"]
        self.assertTrue(pr.check(self.batch, a))
        a = answer(self.batch)
        a["results"][1]["action"] = (
            "Usuń: Opis problemu w brzmieniu ustawy bez danych osób."
        )
        self.assertIn("r02: the answer repeats record text", pr.check(self.batch, a))
        a = answer(self.batch, "redact")
        a["results"][0]["risks"] = []
        self.assertTrue(pr.check(self.batch, a))

    def test_parse_answer_tolerates_fences(self):
        self.assertEqual(pr.parse_answer('```json\n{"a": 1}\n```'), {"a": 1})
        with self.assertRaises(pr.ReviewError):
            pr.parse_answer("no json")


class Status(unittest.TestCase):
    def test_reads_decide_and_changes_need_new_reads(self):
        rs = recs(3)
        batch, private = pr.make_batches(rs)[0]
        led = list(
            pr.ledger_lines(
                batch, private, answer(batch), 1, "sonnet", "r", "2026-12-17T00:00:00Z"
            )
        )
        st = pr.status(rs, led, double=[rs[0]["id"]])
        self.assertEqual(st["states"], {"missing": 1, "cleared": 2})
        second = answer(batch)
        second["results"][0].update(decision="hold", risks=["case_link"])
        led += list(pr.ledger_lines(batch, private, second, 2, "sonnet", "r"))
        st = pr.status(rs, led, double=[rs[0]["id"]])
        self.assertEqual(st["per_record"][rs[0]["id"]]["reason"], "disagreement")
        rs[1]["claim"] += " Zmiana."
        st = pr.status(rs, led)
        self.assertEqual(st["per_record"][rs[1]["id"]]["state"], "missing")
        self.assertGreater(st["stale_entries"], 0)
        self.assertNotIn("Opis problemu", json.dumps(led))


if __name__ == "__main__":
    unittest.main()
