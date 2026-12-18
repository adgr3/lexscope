"""Corpus audit (Q04): extraction errors kept apart from legislative candidates.

Synthetic release only: three fictional acts, one with a damaged text layer.
"""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tools import corpus_audit

CLEAN = "Art. 1. Zob. art. 9.\nArt. 2. Tekst.\nArt. 2. Drugi raz.\n"
DIRTY = "Art. 1. Zob. art. 7.\nArt. 2. ~|{} ∏´˝ƒ ∏´˝ƒ ∏´˝ƒ tekst\n"
REG = "§ 1. Na podstawie art. 5 ustawy.\n"


def make(root):
    texts = root / "texts"
    texts.mkdir(parents=True)
    acts = [
        ("DU/2001/1", "statute", "Ustawa fikcyjna A", "obowiązujący", CLEAN, []),
        ("DU/2001/2", "statute", "Ustawa fikcyjna B", "obowiązujący", DIRTY, []),
        ("DU/2001/3", "regulation", "Rozporządzenie fikcyjne", "obowiązujący", REG, []),
        ("DU/1990/4", "statute", "Ustawa uchylona", "uchylony", "Art. 1. X.\n", []),
        (
            "DU/2001/5",
            "statute",
            "Ustawa o zmianie ustawy A",
            "obowiązujący",
            "Art. 1. W art. 8.\n",
            [],
        ),
    ]
    manifest = []
    with sqlite3.connect(root / "acts.sqlite") as db:
        db.execute("CREATE TABLE acts(eli, kind, title, metadata)")
        for eli, kind, title, status, text, flags in acts:
            name = eli.replace("/", "-") + ".txt"
            (texts / name).write_text(text, encoding="utf-8")
            manifest.append(
                {
                    "eli": eli,
                    "file": name,
                    "flags": flags,
                    "pages": 1,
                    "pdf_sha256": hashlib.sha256(eli.encode()).hexdigest(),
                    "sha256": hashlib.sha256(text.encode()).hexdigest(),
                }
            )
            meta = {"status": status, "scope": "current", "text_kind": "announced"}
            db.execute(
                "INSERT INTO acts VALUES (?,?,?,?)",
                (eli, kind, title, json.dumps(meta)),
            )
    (texts / "manifest.jsonl").write_text(
        "".join(json.dumps(m) + "\n" for m in manifest), encoding="utf-8"
    )
    with sqlite3.connect(root / "units.sqlite") as db:
        db.execute(
            "CREATE TABLE units(id, eli, label, seq, page_start, page_end, flags,"
            " source, revision, body)"
        )
        for eli, *_, text, _ in acts:
            parts = [p for p in text.splitlines(keepends=True)]
            for i, body in enumerate(parts, 1):
                label = " ".join(body.split()[:2]).rstrip(".")
                flags = (
                    ["duplicate_label"]
                    if label == "Art. 2" and eli.endswith("/1")
                    else []
                )
                db.execute(
                    "INSERT INTO units VALUES (?,?,?,?,1,1,?,'pdf','r',?)",
                    (f"{eli}:{i}", eli, label, i, json.dumps(flags), body),
                )
    cols = (
        "rule, status, reason, source_eli, source_label, cited, target_eli,"
        " target_label, cited_address, source_fragment, start, end"
    )
    rows = [
        ("internal", "act_only", "not_found_segmentation", "DU/2001/1", "Art. 1", "art. 9", "DU/2001/1", None, "art. 9", "DU/2001/1:1", 13, 19),
        ("internal", "act_only", "not_found_segmentation", "DU/2001/5", "Art. 1", "art. 8", "DU/2001/5", None, "art. 8", "DU/2001/5:1", 10, 16),
        ("internal", "act_only", "not_found_segmentation", "DU/2001/2", "Art. 1", "art. 7", "DU/2001/2", None, "art. 7", None, None, None),
        ("basis_statute", "act_only", "not_in_consolidated_text", "DU/2001/3", "§ 1", "art. 5", "DU/2001/1", None, "art. 5", None, None, None),
        ("basis_statute", "resolved", None, "DU/2001/3", "§ 1", "art. 1", "DU/1990/4", "Art. 1", "art. 1", None, None, None),
        ("act_name_unique", "resolved", None, "DU/2001/1", "Art. 2", "art. 1", "DU/1990/4", "Art. 1", "art. 1", None, None, None),
        ("amendment_instruction", "resolved", None, "DU/2001/1", "Art. 2", "art. 1", "DU/1990/4", "Art. 1", "art. 1", None, None, None),
        ("unparsed", "unparsed", "number_unreadable", "DU/2001/1", "Art. 1", "art. ?", None, None, "", None, None, None),
    ]  # fmt: skip
    with sqlite3.connect(root / "references.sqlite") as db:
        db.execute(f"CREATE TABLE links({cols})")
        db.executemany(f"INSERT INTO links({cols}) VALUES ({','.join('?' * 12)})", rows)


class CorpusAudit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "release"
        make(self.root)
        self.before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def tearDown(self):
        self.tmp.cleanup()

    def test_extraction_and_legislative_are_separate(self):
        report, cats, dirty = corpus_audit.audit(self.root)
        self.assertIn("DU/2001/2", dirty)
        self.assertNotIn("DU/2001/1", dirty)
        internal = cats["internal_reference_to_missing_unit"]
        # The damaged act's missing art. 7 is an extraction suspect, not a candidate.
        # So is the amending act's reference to an article of the amended act.
        self.assertEqual([r["source_eli"] for r in internal], ["DU/2001/1"])
        self.assertIn("art. 9", internal[0]["context"])
        refs = report["extraction"]["references"]
        self.assertEqual(refs["not_found_segmentation_in_flagged_act"], 1)
        self.assertEqual(refs["number_unreadable"], 1)
        self.assertEqual(len(cats["basis_provision_missing_in_statute"]), 1)
        self.assertEqual(
            cats["basis_in_repealed_statute"][0]["target_status"], "uchylony"
        )
        # Amendment instructions to a repealed act are not counted as references.
        self.assertEqual(len(cats["reference_to_repealed_act"]), 1)
        rep = cats["repeated_unit_number"]
        self.assertEqual((rep[0]["source_label"], rep[0]["occurrences"]), ("Art. 2", 2))
        self.assertEqual(
            report["extraction"]["concatenation"]["concatenation_matches"], 5
        )

    def test_writes_only_to_a_new_directory(self):
        report, cats, _ = corpus_audit.audit(self.root)
        out = Path(self.tmp.name) / "out"
        corpus_audit.write(out, report, cats)
        self.assertTrue((out / "summary.md").read_text().startswith("# Audyt"))
        self.assertTrue((out / "repeated_unit_number.tsv").is_file())
        with self.assertRaises(SystemExit):
            corpus_audit.write(out, report, cats)
        after = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(after, self.before)


class ParserLimits(unittest.TestCase):
    def test_footnote_and_other_act_are_ours(self):
        p = corpus_audit.parser_limit
        row = {"context": "ustawy zmienianej w art. 3220) ma", "cited": "art. 3220"}
        self.assertEqual(p(row), "footnote_number_glued")
        row = {"context": "w art. 194 unijnego kodeksu celnego", "cited": "art. 194"}
        self.assertEqual(p(row), "citation_of_other_act")
        row = {
            "context": "Przepis art. 27 ust. 6 stosuje się",
            "cited": "art. 27 ust. 6",
        }
        self.assertIsNone(p(row))


if __name__ == "__main__":
    unittest.main()
