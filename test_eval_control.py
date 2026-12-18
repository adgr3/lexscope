import os
import unittest
from collections import Counter
from pathlib import Path

from tools.eval_control import (
    DATA,
    MAX_DOMAIN_SHARE,
    STYLES,
    dev_targets,
    digest,
    load,
    normalise,
    problems,
    resolve,
)


@unittest.skipUnless(
    DATA.is_file(),
    "control set not present: it stays out of the public tree (SOURCES.md, EVAL.md)",
)
class ControlSet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = load()
        cls.dev = dev_targets()

    def test_schema_and_balance(self):
        self.assertEqual(problems(self.rows, self.dev), [])

    def test_counts(self):
        answerable = [r for r in self.rows if r["answerable"]]
        self.assertGreaterEqual(len(answerable), 100)
        self.assertGreaterEqual(len(self.rows) - len(answerable), 15)

    def test_domains(self):
        domains = Counter(r["domain"] for r in self.rows)
        self.assertGreaterEqual(len(domains), 12)
        self.assertLessEqual(max(domains.values()), MAX_DOMAIN_SHARE * len(self.rows))

    def test_styles_mixed_and_address_minority(self):
        styles = Counter(r["style"] for r in self.rows)
        self.assertLessEqual(set(styles), STYLES)
        self.assertGreaterEqual(len(styles), 5)
        self.assertLessEqual(styles["address"], 0.1 * len(self.rows))

    def test_held_out_from_dev(self):
        self.assertEqual(len(self.dev), 24)
        dev = set(self.dev)
        for r in self.rows:
            for t in r["targets"]:
                self.assertNotIn((t["eli"], t["label"]), dev, r["id"])

    def test_provenance(self):
        for r in self.rows:
            p = r["provenance"]
            self.assertTrue(p.get("generator") and p.get("verifier"), r["id"])

    @unittest.skipUnless(os.environ.get("LEXSCOPE_RELEASE"), "needs LEXSCOPE_RELEASE")
    def test_targets_resolve_in_release(self):
        found, issues, _ = resolve(Path(os.environ["LEXSCOPE_RELEASE"]), self.rows)
        self.assertEqual(issues, [])
        self.assertEqual(found, sum(len(r["targets"]) for r in self.rows))


class Validator(unittest.TestCase):
    def record(self, **kw):
        base = {
            "id": "x1",
            "question": "ile dni urlopu",
            "domain": "prawo pracy",
            "style": "keywords",
            "difficulty": "easy",
            "answerable": True,
            "targets": [
                {
                    "eli": "DU/1974/141",
                    "label": "Art. 152",
                    "occurrence": 1,
                    "sha256": "0" * 64,
                    "quote": "Pracownikowi przysługuje prawo do corocznego urlopu",
                }
            ],
            "provenance": {"generator": "g", "verifier": "v"},
        }
        base.update(kw)
        return base

    def test_normalise_and_digest(self):
        self.assertEqual(normalise(" Art. 1.\n\f§ 1. Tekst "), "Art. 1. § 1. Tekst")
        self.assertEqual(digest("a\n b"), digest("a b"))

    def test_missing_set_explains_why(self):
        with self.assertRaisesRegex(FileNotFoundError, "public distribution"):
            load(Path("no-such-control-set.jsonl"))

    def test_detects_problems(self):
        good = self.record()
        self.assertEqual(problems([good], balance=False), [])
        self.assertTrue(problems([good]))
        self.assertTrue(problems([good, self.record()], balance=False))
        long = self.record()
        long["targets"][0]["quote"] = "x" * 201
        self.assertTrue(problems([long], balance=False))
        self.assertTrue(problems([self.record(answerable=False)], balance=False))
        self.assertTrue(problems([good], [("DU/1974/141", "Art. 152")], False))
        self.assertTrue(problems([self.record(style="poem")], balance=False))


if __name__ == "__main__":
    unittest.main()
