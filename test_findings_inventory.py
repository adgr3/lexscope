"""P02 findings inventory on two tiny synthetic results trees.

Every fixture is invented: acts use the fictional years 2091-2099, courts and case numbers
are made up and match no real case. The fixtures imitate the old series layout (D1, D6, D9
with numbered headings, verdict tables and unnumbered lists) and the D10/D11 layout
(regulation read against its statute, grouped items, declared duplicates).
"""

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from tools import findings_inventory as inv

D1 = """# D1: triage (fikcja)

Wejście: zarzuty fikcyjne.

## A. Rozporządzenia, które utraciły moc

### A1. DU/2091/11: rozporządzenie bez podstawy od 2095 r.

- Ustawa z 2095 r. uchyliła upoważnienie, przepis przejściowy go nie wymienia.

### A2. Uchylona jednostka podstawy

| Rozporządzenie | Podstawa | Od |
|---|---|---|
| DU/2092/22 (wzór wniosku) | art. 5 ust. 3 | 2096-01-01 |

## B. Fałszywe zarzuty D1: rozporządzenie utrzymane przepisem przejściowym

- Ustawa fikcyjna (DU/2093/1), art. 40: przepisy wydane na podstawie art. 3 zachowują moc. Dotyczy DU/2093/5.
- Narzędzie: `tools/fikcja.py` pokazuje akt zmieniający.
"""

D6_PUBLIC = """# D6: semantyka (fikcja)

## Kodeks fikcyjny (DU/2094/7), 2096-01-01

| # | Wskazanie | Werdykt |
|---|-----------|---------|
| 0 | art. 10 → art. 9 § 2 | **Trafienie znane:** D6 #1. |
| 1 | art. 20 vs art. 21 | Odrzucone: przepis szczególny. |
| 2 | art. 30 vs art. 31 | **Drobne, terminologia:** dwa słowa na jedno. |

### D6 #1. Kodeks fikcyjny art. 10: odesłanie do art. 9 § 2, którego nie ma

- **Przepis:** „§ 1. Stosuje się art. 9 § 2.”
- Skutek: odesłanie puste od 2095 r.

### D6 #2. (drobne) Kodeks fikcyjny art. 44: termin „dni” i „dni robocze”

- Opis fikcyjny.

### D6 #3. Kodeks fikcyjny art. 50: usterka, którą później wycofano

- Opis fikcyjny.

### Odrzucone (fala testowa)

- Kodeks fikcyjny art. 60 vs art. 61: lex specialis, nie wada.
- Kodeks fikcyjny art. 70 ust. 2: przepis przejściowy wygasły. Odrzucone.

### Drobne, niezaliczone

- Kodeks fikcyjny art. 80: niezręczne sformułowanie, nie liczę.
"""

D6_PRIVATE = D6_PUBLIC.replace(
    "- Skutek: odesłanie puste od 2095 r.",
    "- Skutek: odesłanie puste od 2095 r.\n- Orzecznictwo (fikcja): Sąd Rejonowy w Przykładowie, sygn. FIKCJA 1/00, cytuje art. 10.",
).replace(
    "### D6 #3. Kodeks fikcyjny art. 50: usterka, którą później wycofano\n\n- Opis fikcyjny.\n\n",
    "",
)

D9_PUBLIC = """# D9: wady opisane w orzeczeniach (fikcja)

## Metoda

Opis metody.

## Pozycje

### D9 #1. Ustawa fikcyjna (DU/2095/3) art. 7: odesłanie do ustawy uchylonej w 2096 r.

Sąd Rejonowy w Przykładowie, 1.02.2097, sygn. FIKCJA 2/00: „nieaktualne odesłanie”. Brzmienie bez zmian.

## Słabsze i odrzucone

- **Odrzucone:** ustawa fikcyjna art. 9 (sąd fikcyjny): przepis zmieniono.
"""

D9_PRIVATE = D9_PUBLIC.replace(
    "## Słabsze i odrzucone",
    """## Partia 9 (fikcja)

### D9 #2. (drobne) Ustawa fikcyjna (DU/2095/4) art. 12: dwa pojęcia na jedno

Sąd Okręgowy w Przykładowie, sygn. FIKCJA 3/00: „niekonsekwencja”.

## Luki wskazywane przez wiele sądów

- **ustawa fikcyjna art. 14** (3 orzeczenia): brak terminu.

## Słabsze i odrzucone""",
)

D10 = """# D10: rozporządzenia czytane z ustawą (fikcja)

Metoda: lektura ręczna.

## Potwierdzone

### D10 #1. Rozporządzenie bez podstawy od 2097 r., w ELI „obowiązujący”

- Rozporządzenie z 2093 r. (DU/2093/50) wydane na podstawie art. 8 ust. 2 ustawy (DU/2090/1).
- Ustawa z 2097 r. (DU/2097/9) uchyliła art. 8 ust. 2 bez przepisu przejściowego.

### D10 #2 (drobne). Trzy kolejne odesłania do niewłaściwej jednostki

- Wzór wniosku (DU/2094/31) § 3 ust. 2: „o którym mowa w § 5 ust. 1”, a § 5 nie ma ustępów.
- Opłaty fikcyjne (DU/2094/32) § 4 ust. 3: „o którym mowa w ust. 1”, a chodzi o ust. 2.
- Komisja fikcyjna (DU/2094/33) § 2 pkt 1: brak lit. d.
- ELI: wszystkie „obowiązujący”, bez zmian.

## Sprawdzone, nie wady

- Rozporządzenie DU/2094/40 § 2: przepis przejściowy utrzymuje je w mocy. Nie wada.
- DU/2094/41 § 6: niejednoznaczne, niezaliczone.

Wniosek dla metody: trzeba czytać przepisy przejściowe.

## Coś zupełnie innego

- DU/2094/42 § 1: element sekcji, której narzędzie nie zna.
"""

D11 = """# D11: rozporządzenia spoza korpusu (fikcja)

## Potwierdzone

### 1. DU/2091/11: rozporządzenie bez podstawy od 2095 r.

_Duplikat: to samo znalezisko jest już w D1 (`results/d1_triage.md`)._

- Ustawa z 2095 r. uchyliła upoważnienie.

### 2. DU/2096/70 § 4 ust. 2: termin 30 dni, ustawa daje 7 dni (drobne)

- Rozporządzenie (DU/2096/70) § 4 ust. 2: „w terminie 30 dni”; ustawa art. 9: „w terminie 7 dni”.

### Obserwacja (nie liczę jako znaleziska): rozporządzenia oświatowe

Kilkanaście aktów (DU/2096/80, DU/2096/81) utrzymuje przepis przejściowy.

### Sprawdzone, nie wady (D11)

- DU/2096/90 § 1: literówka bez znaczenia; nie liczę.
- Paczki 1–2: DU/2092/22 (wzór wniosku): już w D1 (results/d1_triage.md).
"""

REPORT = """# Raport (fikcja)

## W skrócie

Opis.

## Lista znalezisk

### D6: wady widoczne z tekstu (3)

1. Kodeks fikcyjny art. 10: odesłanie puste.
"""


def write(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
        },
    )


class InventoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.public = base / "public" / "results"
        cls.private = base / "private" / "results"
        write(
            cls.public,
            {
                "d1_triage.md": D1,
                "d6_findings.md": D6_PUBLIC,
                "d9_findings.md": D9_PUBLIC,
                "REPORT.md": REPORT,
                "d9_claims.jsonl": '{"raw": "model output"}\n',
            },
        )
        write(
            cls.private,
            {
                "d1_triage.md": D1,
                "d6_findings.md": D6_PRIVATE,
                "d9_findings.md": D9_PRIVATE,
                "d10_findings.md": D10,
                "d11_findings.md": D11,
                "REPORT.md": REPORT,
                "d10_bundles/000.json": "{}",
                "d7_worklist.md": "# lista robocza\n",
            },
        )
        # Raw model output must never be opened: make it unreadable.
        raw = cls.private / "d10.jsonl"
        raw.write_text("secret raw request\n", encoding="utf-8")
        raw.chmod(0)
        cls.has_git = shutil.which("git") is not None
        if cls.has_git:
            git(cls.public.parent, "init", "-q")
            git(cls.public.parent, "add", ".")
            git(cls.public.parent, "commit", "-q", "-m", "fixture")
        cls.prior = base / "prior.sqlite"
        with sqlite3.connect(cls.prior) as con:
            con.execute(
                "CREATE TABLE findings (id TEXT, series TEXT, source_refs TEXT, status TEXT, eli TEXT, provision TEXT, label TEXT)"
            )
            con.executemany(
                "INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        "fd-a",
                        "D6",
                        '["D6 #1"]',
                        "confirmed",
                        "DU/2094/7",
                        "art. 10",
                        "Art. 10",
                    ),
                    (
                        "fd-b",
                        "D9",
                        '["D9 #1"]',
                        "confirmed",
                        "DU/2095/3",
                        "art. 7",
                        "Art. 7",
                    ),
                    ("fd-c", "D6", '["D6 #2"]', "confirmed", None, None, None),
                ],
            )
        cls.export = base / "export.json"
        cls.export.write_text(
            json.dumps(
                {
                    "omitted": [
                        {"id": "fd-b", "series": "D9", "reason": "court_ruling_primary"}
                    ],
                    "redacted_rows": [{"id": "fd-a", "fields": ["detail"]}],
                }
            ),
            encoding="utf-8",
        )
        cls.out_root = base / "out"
        cls.out, cls.cands, cls.stats = inv.run(
            cls.public,
            cls.private,
            "t1",
            cls.out_root,
            cls.prior,
            cls.export,
            now="2096-06-01T00:00:00+00:00",
        )
        cls.by_ref = {}
        for c in cls.cands:
            cls.by_ref.setdefault((c["series"], c["ref"]), c)

    @classmethod
    def tearDownClass(cls):
        (cls.private / "d10.jsonl").chmod(stat.S_IRUSR | stat.S_IWUSR)
        cls.tmp.cleanup()

    def get(self, series, ref):
        return self.by_ref[(series, ref)]

    def test_selection_checksums_and_pins(self):
        files = json.loads((self.out / "files.json").read_text(encoding="utf-8"))
        priv = {f["file"]: f for f in files["private"]}
        self.assertFalse(priv["d10.jsonl"]["selected"])
        self.assertIn("JSONL", priv["d10.jsonl"]["reason"])
        self.assertNotIn("sha256", priv["d10.jsonl"])
        self.assertIn("bundles", priv["d10_bundles/000.json"]["reason"])
        self.assertIn("robocza", priv["d7_worklist.md"]["reason"])
        expected = hashlib.sha256(
            (self.private / "d10_findings.md").read_bytes()
        ).hexdigest()
        self.assertEqual(priv["d10_findings.md"]["sha256"], expected)
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["tool"], inv.VERSION)
        self.assertEqual(manifest["built_at"], "2096-06-01T00:00:00+00:00")
        pins = {s["label"]: s for s in manifest["sources"]}
        self.assertIn("d10_findings.md", pins["public"]["missing_selected"])
        self.assertEqual(
            pins["private"]["selected_files"]["d10_findings.md"]["git"], "no_git"
        )
        if self.has_git:
            self.assertEqual(pins["public"]["pin"]["kind"], "git")
            self.assertFalse(pins["public"]["pin"]["dirty"])
            self.assertEqual(
                pins["public"]["selected_files"]["d6_findings.md"]["git"],
                "tracked_clean",
            )

    def test_new_format_counts_grouped_and_rejected(self):
        one = self.get("D10", "D10 #1")
        self.assertEqual(one["kind"], "finding")
        self.assertEqual(one["evidence_type"], "regulation_vs_statute")
        two = self.get("D10", "D10 #2")
        self.assertIn("minor", two["qualifiers"])
        subs = [c for c in self.cands if c["parent_key"] == two["candidate_key"]]
        self.assertEqual(len(subs), 3)  # the closing ELI-less bullet is commentary
        self.assertEqual(
            {s["provisions"][0]["eli"] for s in subs},
            {"DU/2094/31", "DU/2094/32", "DU/2094/33"},
        )
        d10 = [c for c in self.cands if c["series"] == "D10"]
        kinds = sorted(c["kind"] for c in d10)
        self.assertEqual(kinds.count("rejected"), 1)
        self.assertEqual(
            kinds.count("weaker"), 1
        )  # "niezaliczone" overrides the section
        self.assertNotIn(
            "finding", [c["kind"] for c in d10 if "metody" in c["title_private"]]
        )
        d11 = {c["ref"]: c for c in self.cands if c["series"] == "D11"}
        self.assertEqual(d11["D11 #2"]["qualifiers"], ["minor"])
        self.assertEqual(sum(1 for c in d11.values() if c["kind"] == "observation"), 1)
        self.assertEqual(sum(1 for c in d11.values() if c["kind"] == "finding"), 2)

    def test_old_format_verdicts_and_lists(self):
        d6 = [c for c in self.cands if c["series"] == "D6"]
        kinds = sorted(c["kind"] for c in d6)
        self.assertEqual(kinds.count("finding"), 3)
        self.assertEqual(
            kinds.count("rejected"), 3
        )  # two list items and one table verdict
        self.assertEqual(kinds.count("weaker"), 2)
        one = self.get("D6", "D6 #1")
        self.assertTrue(
            any(o["kind"] == "verdict_confirmation" for o in one["occurrences"])
        )
        self.assertTrue(any(o["file"] == "REPORT.md" for o in one["occurrences"]))
        d1 = [c for c in self.cands if c["series"] == "D1"]
        self.assertEqual(sum(1 for c in d1 if c["kind"] == "finding"), 2)
        self.assertEqual(
            sum(1 for c in d1 if c["kind"] == "rejected"), 1
        )  # the tool note is skipped

    def test_unrecognised_section_is_reported(self):
        unrec = self.stats["unrecognised_sections"]
        self.assertEqual(
            [(u["tree"], u["file"]) for u in unrec], [("private", "d10_findings.md")]
        )
        self.assertTrue(
            any(
                c["kind"] == "unrecognised" and c["series"] == "D10" for c in self.cands
            )
        )
        summary = (self.out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("Nierozpoznane nagłówki: 1", summary)

    def test_public_private_diff(self):
        self.assertEqual(self.get("D6", "D6 #1")["change"], "changed")
        self.assertEqual(self.get("D6", "D6 #1")["changed_files"], ["d6_findings.md"])
        self.assertEqual(self.get("D6", "D6 #2")["change"], "unchanged")
        gone = self.get("D6", "D6 #3")
        self.assertEqual(gone["change"], "missing_in_private")
        self.assertIn("brak w nowszym drzewie", gone["state_reason"])
        self.assertEqual(self.get("D9", "D9 #2")["change"], "new_in_private")
        self.assertEqual(self.get("D10", "D10 #1")["change"], "new_in_private")

    def test_duplicates_keep_all_sources(self):
        a = self.get("D1", "D1 A1")
        b = self.get("D11", "D11 #1")
        self.assertIsNotNone(a["duplicate_group"])
        self.assertEqual(a["duplicate_group"], b["duplicate_group"])
        self.assertEqual(a["duplicate_role"], "primary")
        self.assertEqual(b["duplicate_role"], "member")
        self.assertEqual(b["state"], "pending")
        # "already in D1" in a rejected list becomes a second source of the D1 row
        row = self.get("D1", "D1 A2")
        self.assertTrue(any(o["file"] == "d11_findings.md" for o in row["occurrences"]))

    def test_court_material(self):
        self.assertEqual(self.get("D9", "D9 #1")["court_material"], "primary")
        self.assertTrue(self.get("D9", "D9 #1")["depends_on_court"])
        self.assertEqual(self.get("D6", "D6 #1")["court_material"], "in_body")
        self.assertFalse(self.get("D6", "D6 #1")["depends_on_court"])
        self.assertEqual(self.get("D10", "D10 #1")["court_material"], "none")
        gap = [c for c in self.cands if c["kind"] == "gap"]
        self.assertEqual(len(gap), 1)
        self.assertEqual(gap[0]["state"], "excluded_by_source")

    def test_prior_accounting(self):
        self.assertEqual(
            self.get("D9", "D9 #1")["prior"]["public_export"],
            "omitted:court_ruling_primary",
        )
        self.assertEqual(
            self.get("D6", "D6 #1")["prior"]["public_export"],
            "exported_redacted:detail",
        )
        self.assertEqual(self.get("D6", "D6 #2")["prior"]["public_export"], "exported")
        self.assertEqual(
            self.get("D10", "D10 #1")["prior"]["public_export"], "not_in_prior"
        )
        self.assertEqual(self.stats["prior_unmapped"], [])
        self.assertFalse(self.get("D10", "D10 #1")["importer"]["imported"])
        self.assertTrue(self.get("D6", "D6 #1")["importer"]["imported"])

    def test_register_rows_complete_and_keys_stable(self):
        rows = [
            json.loads(x)
            for x in (self.out / "register.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        self.assertEqual(len(rows), len(self.cands))
        for r in rows:
            self.assertEqual(set(r), set(inv.REGISTER_FIELDS))
            self.assertTrue(r["state"])
            self.assertTrue(r["state_reason"])
            self.assertEqual(r["candidate_key"], inv.candidate_key(r["local_key"]))
        self.assertEqual(len({r["candidate_key"] for r in rows}), len(rows))
        _out2, cands2, _ = inv.run(
            self.public,
            self.private,
            "t2",
            self.out_root,
            now="2096-06-02T00:00:00+00:00",
        )
        self.assertEqual(
            {c["candidate_key"] for c in cands2}, {r["candidate_key"] for r in rows}
        )

    def test_refuses_nonempty_output(self):
        with self.assertRaises(FileExistsError):
            inv.run(self.public, self.private, "t1", self.out_root)
        foreign = self.out_root / "t3" / "inventory"
        foreign.mkdir(parents=True)
        (foreign / "x.txt").write_text("someone else's file", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            inv.run(self.public, self.private, "t3", self.out_root, overwrite=True)
        with self.assertRaises(ValueError):
            inv.run(self.public, self.private, "../escape", self.out_root)


if __name__ == "__main__":
    unittest.main()
