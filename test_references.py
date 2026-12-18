"""Unit-level references (tools/references.py, REFERENCES.md) on a tiny synthetic release.

The release is built with the project's own tools (snapshot, units, relations, identity),
offline. Cases: no match for several reasons, duplicate labels, full and partial ranges,
internal and external citations, a Dz.U. address of a consolidation notice, change over
time, confidence order, spans, quoted amendments and the real-text regression sample in
test_references_cases.json.
"""

import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tools import references as R

ROOT = Path(__file__).resolve().parent
SPORT, KP, REG, AMEND = "DU/2010/857", "DU/1974/141", "DU/2023/920", "DU/2024/5"
NOTICE, OTHER, LATER = "DU/2023/1465", "DU/2005/99", "DU/2023/2000"
ACTS = {
    # eli: (type, text kind, amending acts, title, published, signed, text)
    KP: (
        "Ustawa",
        "U",
        0,
        "Ustawa z dnia 26 czerwca 1974 r. Kodeks pracy.",
        "1974-07-05",
        "1974-06-26",
        (
            "Kodeks pracy\nArt. 51. Wypowiedzenie umowy.\n"
            "Art. 52. § 1. Pracodawca może rozwiązać umowę bez wypowiedzenia.\n"
            "Art. 53. Bez winy pracownika.\n"
        ),
    ),
    SPORT: (
        "Ustawa",
        "O",
        1,
        "Ustawa z dnia 25 czerwca 2010 r. o sporcie",
        "2010-07-15",
        "2010-06-25",
        (
            "Ustawa o sporcie\n"
            "Art. 1. Przepis ogólny.\n"
            "Art. 2. Stosuje się art. 1 ust. 2 pkt 3 lit. a.\n"
            "Art. 3. Przepisy art. 1–2 stosuje się odpowiednio.\n"
            "Art. 4. Przepisy art. 2–9 stosuje się.\n"
            "Art. 38a. Pumptracki i boiska wielofunkcyjne.\n"
            "Art. 38a. Sędzia sportowy korzysta z ochrony prawnej.\n"
            "Art. 39. Do sędziów stosuje się art. 38a oraz art. 77.\n"
            "Art. 40. Pracodawca stosuje art. 52 § 1 ustawy z dnia 26 czerwca 1974 r. – Kodeks\n"
            "pracy (Dz. U. z 2023 r. poz. 1465).\n"
            "Art. 41. Stosuje się art. 5 rozporządzenia Parlamentu Europejskiego i Rady (UE) 2016/679.\n"
            "Art. 42. Stosuje się art. 3 ustawy z dnia 5 maja 2005 r. o innych sprawach (Dz. U. Nr 10, poz. 99).\n"
            "Art. 43. Stosuje się art. 53 ustawy, o której mowa w art. 40, oraz art. 51 Kodeksu pracy.\n"
            "Art. 44. Stosuje się art. 51 ustawy z dnia 26 czerwca 1974 r.\n"
        ),
    ),
    REG: (
        "Rozporządzenie",
        "O",
        0,
        "Rozporządzenie Ministra Sportu z dnia 26 kwietnia 2023 r. w sprawie wniosku",
        "2023-05-16",
        "2023-04-26",
        (
            "ROZPORZĄDZENIE\nNa podstawie art. 39 ustawy z dnia 25 czerwca 2010 r. o sporcie\n"
            "(Dz. U. z 2010 r. poz. 857) zarządza się, co następuje:\n"
            "§ 1. Wniosek, o którym mowa w art. 39 ustawy, składa się na piśmie.\n"
            "§ 2. Stosuje się § 1 oraz art. 44 ustawy.\n"
            "§ 3. Stosuje się § 15 ust. 1 załącznika nr 1 oraz art. 52 K.p.\n"
        ),
    ),
    AMEND: (
        "Ustawa",
        "O",
        0,
        "Ustawa z dnia 5 stycznia 2024 r. o zmianie ustawy o sporcie",
        "2024-01-10",
        "2024-01-05",
        (
            "Ustawa o zmianie\n"
            "Art. 1. W ustawie z dnia 25 czerwca 2010 r. o sporcie (Dz. U. z 2010 r. poz. 857)\n"
            "wprowadza się następujące zmiany:\n"
            "1) w art. 39 wyrazy „sędziów” zastępuje się wyrazami „arbitrów”;\n"
            "2) po art. 39 dodaje się art. 39a w brzmieniu:\n"
            "„Art. 39a. Arbiter stosuje art. 38a i art. 1.”.\n"
            "Art. 2. Ustawa wchodzi w życie po upływie 14 dni od dnia ogłoszenia.\n"
        ),
    ),
}
REFERENCES = {
    KP: {
        "Inf. o tekście jednolitym": [{"id": NOTICE}],
        "Akty zmieniające": [{"id": LATER, "date": "2024-01-01"}],
    },
    SPORT: {"Akty zmieniające": [{"id": AMEND, "date": "2024-01-25"}]},
    REG: {
        "Podstawa prawna": [{"id": SPORT}],
        "Podstawa prawna z art.": [
            {"id": SPORT, "art": "art. 39"},
            {"id": SPORT, "art": "art. 38a"},
        ],
    },
    AMEND: {"Akty zmienione": [{"id": SPORT, "date": "2024-01-25"}]},
}
EXTRA_NODES = [
    (NOTICE, "Obwieszczenie", "Obwieszczenie w sprawie tekstu jednolitego ustawy – Kodeks pracy", "2023-07-20", "2023-06-30"),
    (OTHER, "Ustawa", "Ustawa z dnia 5 maja 2005 r. o innych sprawach", "2005-05-20", "2005-05-05"),
    (LATER, "Ustawa", "Ustawa z dnia 1 grudnia 2023 r. o zmianie ustawy – Kodeks pracy", "2023-12-01", "2023-12-01"),
]  # fmt: skip


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def make_release(root):
    from tools import build_snapshot, identity, relations, units

    manifest, audit, tokens, kinds, lists = [], [], [], {}, {}
    for eli, (typ, kind, amending, title, published, signed, text) in ACTS.items():
        name = eli.replace("/", "-") + ".txt"
        raw = text.encode()
        (root / "texts").mkdir(parents=True, exist_ok=True)
        (root / "texts" / name).write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        manifest.append(
            {
                "eli": eli,
                "src": eli.replace("/", "-") + f"-{kind}.pdf",
                "file": name,
                "pdf_sha256": hashlib.sha256(b"pdf" + raw).hexdigest(),
                "sha256": sha,
                "flags": [],
                "kind": kind,
                "type": typ,
                "pages": 1,
            }
        )
        audit.append(
            {
                "eli": eli,
                "flags": [],
                "kind": typ,
                "title": title,
                "entry": "2000-01-01",
                "amending_acts": amending,
            }
        )
        tokens.append(
            {
                "eli": eli,
                "tokens": len(text.split()),
                "sha256": sha,
                "page_tokens": [len(text.split())],
            }
        )
        kinds[typ] = kinds.get(typ, 0) + 1
        lists.setdefault(eli.split("/")[1], []).append(
            {
                "ELI": eli,
                "title": title,
                "status": "obowiązujący",
                "type": typ,
                "promulgation": published,
                "announcementDate": signed,
            }
        )
        detail = root / "cache/eli/act" / (eli + ".json")
        detail.parent.mkdir(parents=True, exist_ok=True)
        detail.write_text(json.dumps({"ELI": eli, "references": REFERENCES[eli]}))
    for eli, typ, title, published, signed in EXTRA_NODES:
        lists.setdefault(eli.split("/")[1], []).append(
            {
                "ELI": eli,
                "title": title,
                "type": typ,
                "promulgation": published,
                "announcementDate": signed,
            }
        )
    for year, items in lists.items():
        path = root / f"cache/eli/list/DU/{year}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"items": items}))
    write_jsonl(root / "texts/manifest.jsonl", manifest)
    write_jsonl(root / "audit/acts/acts.jsonl", audit)
    write_jsonl(root / "tokens.jsonl", tokens)
    (root / "sync.json").write_text(
        json.dumps({"as_of": "2026-12-15", "selected": len(ACTS), "by_kind": kinds})
    )
    build_snapshot.build(root, root / "acts.sqlite")
    units.build(root, root / "units.sqlite")
    relations.build(root)
    identity.build(root)


FIXTURE = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name) / "release"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(root)
    before = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.glob("*.sqlite")
    }
    FIXTURE.update(tmp=tmp, root=root, summary=R.build(root), before=before)


def tearDownModule():
    FIXTURE["tmp"].cleanup()


def links(where="1", args=()):
    db = sqlite3.connect(FIXTURE["root"] / "references.sqlite")
    db.row_factory = sqlite3.Row
    with contextlib.closing(db):
        rows = [dict(r) for r in db.execute(f"SELECT * FROM links WHERE {where} ORDER BY id", args)]  # fmt: skip
        for r in rows:
            r["flags"] = json.loads(r["flags"])
            r["address"] = json.loads(r["address"])
            r["targets"] = [
                dict(t)
                for t in db.execute(
                    "SELECT * FROM targets WHERE link=? ORDER BY rowid", (r["id"],)
                )
            ]
    return rows


def one(source, label, n, rule=None):
    """The text link for article/paragraph number n cited in the given unit."""
    found = [
        r
        for r in links(
            "source_eli=? AND source_label=? AND basis='text'", (source, label)
        )
        if r["address"].get("n") == n and (rule is None or r["rule"] == rule)
    ]
    if len(found) != 1:
        raise AssertionError(f"{len(found)} links {source} {label} {n}: {found}")
    return found[0]


def body(fragment):
    db = sqlite3.connect(FIXTURE["root"] / "units.sqlite")
    with contextlib.closing(db):
        return db.execute("SELECT body FROM units WHERE id=?", (fragment,)).fetchone()[
            0
        ]


class Grammar(unittest.TestCase):
    def items(self, text, kind="art"):
        got, _ = R.parse_items(text, 0, kind)
        return [{k: v for k, v in i.items() if k not in ("start", "end")} for i in got]

    def test_address_components_and_lists(self):
        self.assertEqual(
            self.items("5 ust. 2 pkt 3 lit. a ustawy"),
            [{"kind": "art", "n": "5", "ust": "2", "pkt": "3", "lit": "a"}],
        )
        self.assertEqual(
            [i["n"] for i in self.items("5, 7 i 9 stosuje się")], ["5", "7", "9"]
        )
        # After a sub-level the list belongs to it; a new article needs "art."
        self.assertEqual(
            self.items("5 ust. 1 i 2, art. 6"),
            [{"kind": "art", "n": "5", "ust": "1 i 2"}, {"kind": "art", "n": "6"}],
        )
        self.assertEqual(
            self.items("7 ust. 1 i ust. 3a ustawy"),
            [{"kind": "art", "n": "7", "ust": "1 i 3a"}],
        )
        self.assertEqual(self.items("12–15")[0]["to"], "15")
        self.assertEqual(self.items("52 § 1 pkt 2")[0]["par"], "1")
        self.assertEqual(self.items("4[1] ust. 2")[0]["n"], "4^1")
        self.assertEqual(self.items("9h² i 10")[0]["n"], "9h^2")
        # "art. 5, 2024 r." – a year after a comma is not another article
        self.assertEqual(len(self.items("5, 2024 r.")), 1)
        # a level word is not a letter value; "i w § 45" continues the list
        self.assertEqual(
            self.items("105a ust. 3 pkt 3 lit. c i pkt 4 lit. d ustawy")[0]["lit"],
            "c i d",
        )
        self.assertEqual(
            [i["n"] for i in self.items("9 ust. 1 pkt 2 i w § 45 ust. 2", "par")],
            ["9", "45"],
        )
        # a short title that starts longer titles is not unique
        table = {"o podatku dochodowym": [1], "o podatku dochodowym od osób": [2]}
        self.assertTrue(R.longer_title(table, "o podatku dochodowym"))
        self.assertFalse(R.longer_title(table, "o podatku dochodowym od osób"))

    def test_labels_and_order(self):
        self.assertEqual(R.label_key("Art. 4[1]"), ("art", "4^1", None))
        self.assertEqual(R.label_key("Art. 12–15"), ("art", "12", "15"))
        self.assertEqual(R.label_key("§ 3"), ("par", "3", None))
        self.assertIsNone(R.label_key("Początek"))
        self.assertLess(R.order("38"), R.order("38a"))
        self.assertLess(R.order("38a"), R.order("38aa"))
        self.assertLess(R.order("38aa"), R.order("38b"))
        self.assertLess(R.order("21"), R.order("21^1"))

    def test_mask_keeps_offsets(self):
        text = "art. 5\n2025-12-12\n\n\f©Kancelaria Sejmu\n\ns. 4/9\n\nust. 2 i si´ ∏àczy ˝e ∏àcznie"
        view = R.mask(text)
        self.assertEqual(len(view), len(text))
        self.assertNotIn("Kancelaria", view)
        self.assertIn("się łączy", view)
        got, _end = R.parse_items(view, 5, "art")
        self.assertEqual(got[0].get("ust"), "2")

    def test_quotes_and_sequence(self):
        view = 'art. 5 otrzymuje brzmienie: "Art. 5. Nowe."; Art. 6. Dalej.'
        [(a, b)] = R.quote_spans(view)
        self.assertEqual(view[a], '"')
        self.assertIn("Nowe", view[a:b])
        labels = [
            "Art. 1",
            "Art. 2",
            "Art. 141c",
            "Art. 3",
            "Art. 4",
            "Art. 75b",
            "Art. 5",
        ]
        self.assertEqual(R.outside_sequence(labels), [2, 5])

    def test_confidence_and_grades(self):
        self.assertEqual(R.confidence("internal", [], "resolved"), 0.95)
        self.assertEqual(R.confidence("internal", ["finer_address"], "resolved"), 0.9)
        self.assertLess(R.confidence("internal", [], "ambiguous"), 0.8)
        self.assertEqual(R.confidence("unresolved", [], "act_unidentified"), 0.0)
        self.assertEqual(R.confidence("anaphora_unit", [], "resolved", 0.6), 0.6)
        self.assertEqual(R.grade(0.85), "high")
        self.assertEqual(R.grade(0.6), "medium")
        self.assertEqual(R.grade(0.2), "low")


class Release(unittest.TestCase):
    def test_inputs_unchanged_and_vocabulary(self):
        root = FIXTURE["root"]
        for name, sha in FIXTURE["before"].items():
            self.assertEqual(
                hashlib.sha256((root / name).read_bytes()).hexdigest(), sha
            )
        statuses = {r["status"] for r in links()}
        self.assertLessEqual(statuses, set(R.STATUSES))
        for r in links():
            self.assertTrue(r["reason"] is None or r["reason"] in R.REASONS, r)
            self.assertLessEqual(set(r["flags"]), set(R.FLAGS), r)
            self.assertIn(r["rule"], R.RULES)
            self.assertIn(r["basis"], ("text", "metadata"))
        summary = FIXTURE["summary"]
        self.assertEqual(sum(summary["by_status"].values()), summary["total"])

    def test_internal_resolved_with_finer_address_and_span(self):
        r = one(SPORT, "Art. 2", "1")
        self.assertEqual((r["status"], r["rule"]), ("resolved", "internal"))
        self.assertEqual(r["target_unit_id"], SPORT + ":art-1")
        self.assertEqual(
            r["address"], {"kind": "art", "n": "1", "ust": "2", "pkt": "3", "lit": "a"}
        )
        self.assertIn("finer_address", r["flags"])
        text = body(r["source_fragment"])
        self.assertEqual(text[r["start"] : r["end"]], "art. 1 ust. 2 pkt 3 lit. a")
        self.assertEqual(r["source_unit_id"], SPORT + ":art-2")
        self.assertFalse([f for f in r["flags"] if f.startswith("target_")])

    def test_duplicate_label_is_ambiguous_with_both_candidates(self):
        r = one(SPORT, "Art. 39", "38a")
        self.assertEqual((r["status"], r["reason"]), ("ambiguous", "duplicate_label"))
        self.assertIsNone(r["target_unit_id"])
        self.assertEqual(
            [t["unit_id"] for t in r["targets"]],
            [SPORT + ":art-38a", SPORT + ":art-38a:2"],
        )
        self.assertEqual({t["role"] for t in r["targets"]}, {"candidate"})

    def test_ranges_full_and_partial(self):
        full = one(SPORT, "Art. 3", "1")
        self.assertEqual((full["status"], full["reason"]), ("range", None))
        self.assertEqual(
            [(t["label"], t["role"]) for t in full["targets"]],
            [("Art. 1", "range_start"), ("Art. 2", "range_end")],
        )
        partial = one(SPORT, "Art. 4", "2")
        self.assertEqual((partial["status"], partial["reason"]), ("range", "range_partial"))  # fmt: skip
        self.assertEqual(
            [t["label"] for t in partial["targets"]], ["Art. 2", "Art. 3", "Art. 4"]
        )

    def test_no_match_reasons(self):
        missing = one(SPORT, "Art. 39", "77")
        self.assertEqual(
            (missing["status"], missing["reason"]),
            ("act_only", "not_found_segmentation"),
        )
        eu = one(SPORT, "Art. 41", "5")
        self.assertEqual((eu["status"], eu["reason"]), ("act_not_local", "not_dz_u"))
        self.assertIsNone(eu["target_eli"])
        other = one(SPORT, "Art. 42", "3")
        self.assertEqual(
            (other["status"], other["reason"], other["target_eli"]),
            ("act_not_local", "not_in_release", OTHER),
        )
        self.assertEqual(other["cited_address"], OTHER)
        self.assertIn("year_inferred", other["flags"])
        for r in (missing, eu, other):
            self.assertEqual(r["targets"], [])
        annex = one(REG, "§ 3", "15")
        self.assertEqual(
            (annex["status"], annex["reason"]), ("act_unidentified", "annex_reference")
        )
        # abbreviation in capitals: "art. 52 K.p." is the Labour Code
        kp = one(REG, "§ 3", "52")
        self.assertEqual(
            (kp["status"], kp["target_unit_id"]), ("resolved", f"{KP}:art-52")
        )

    def test_external_through_notice_address(self):
        r = one(SPORT, "Art. 40", "52")
        self.assertEqual((r["status"], r["rule"]), ("resolved", "dzu_notice"))
        self.assertEqual((r["cited_address"], r["address_mapping"]), (NOTICE, "notice"))
        self.assertEqual((r["target_eli"], r["target_label"]), (KP, "Art. 52"))
        self.assertIn("cited_consolidated_text", r["flags"])
        self.assertEqual(r["address"]["par"], "1")
        # KP was amended after the citing original was published (2010-07-15).
        self.assertIn("target_amended_after_citation", r["flags"])
        self.assertIn("target_version_differs", r["flags"])
        text = body(r["source_fragment"])
        self.assertTrue(text[r["cite_start"] : r["cite_end"]].endswith("poz. 1465)"))

    def test_anaphora_name_and_date_memory(self):
        a = one(SPORT, "Art. 43", "53")
        self.assertEqual((a["rule"], a["target_eli"], a["status"]), ("anaphora_unit", KP, "resolved"))  # fmt: skip
        name = one(SPORT, "Art. 43", "51")
        self.assertEqual((name["rule"], name["target_label"]), ("act_name_unique", "Art. 51"))  # fmt: skip
        dated = one(SPORT, "Art. 44", "51")
        self.assertEqual((dated["rule"], dated["target_eli"]), ("date_unique", KP))
        # The internal reference "art. 40" inside the anaphora stays a link of its own.
        self.assertEqual(one(SPORT, "Art. 43", "40")["target_label"], "Art. 40")

    def test_regulation_basis_statute_and_change_over_time(self):
        r = one(REG, "§ 1", "39")
        self.assertEqual((r["rule"], r["status"], r["target_eli"]), ("basis_statute", "resolved", SPORT))  # fmt: skip
        self.assertIn("target_original_amended", r["flags"])
        self.assertIn("target_version_differs", r["flags"])
        later = one(REG, "§ 2", "44")
        self.assertEqual(later["status"], "resolved")
        internal = one(REG, "§ 2", "1")
        self.assertEqual(
            (internal["rule"], internal["target_label"]), ("internal", "§ 1")
        )
        pre = one(REG, "Początek", "39")
        self.assertEqual((pre["rule"], pre["target_label"]), ("dzu_address", "Art. 39"))

    def test_amendment_adds_provision_not_in_original(self):
        # "w art. 39 wyrazy …" and "po art. 39 dodaje się …" name the amended act's Art. 39
        both = links("source_eli=? AND rule='amendment_instruction'", (AMEND,))
        both = [r for r in both if r["address"]["n"] == "39"]
        self.assertEqual(len(both), 2)
        for instr in both:
            self.assertEqual((instr["status"], instr["target_unit_id"]), ("resolved", SPORT + ":art-39"))  # fmt: skip
            self.assertIn("target_version_differs", instr["flags"])
        added = one(AMEND, "Art. 1", "39a")
        self.assertEqual(
            (added["status"], added["reason"], added["target_eli"]),
            ("act_only", "added_by_this_amendment", SPORT),
        )

    def test_quoted_amendment_points_at_amended_act(self):
        quoted = [r for r in links("source_eli=? AND rule='quoted_text'", (AMEND,))]
        self.assertEqual(len(quoted), 2)
        for r in quoted:
            self.assertEqual(
                r["target_eli"], SPORT
            )  # never the amending act's own Art. 1
            self.assertIn("in_quoted_amendment", r["flags"])
        by_n = {r["address"]["n"]: r for r in quoted}
        self.assertEqual(by_n["38a"]["status"], "ambiguous")
        self.assertEqual(by_n["1"]["target_unit_id"], SPORT + ":art-1")

    def test_quoted_unit_split_as_own_article(self):
        """units-v1 split a quoted 'Art. 39a.' into its own unit: still the amended act."""
        ctx = R.Context(FIXTURE["root"])
        text = ACTS[AMEND][-1]
        cut = text.index("Art. 39a.")
        tail = text.index("Art. 2.")
        rows = [
            ("f0", "Początek", 1, "[]", text[: text.index("Art. 1.")]),
            ("f1", "Art. 1", 2, "[]", text[text.index("Art. 1.") : cut]),
            ("f2", "Art. 39a", 3, "[]", text[cut:tail]),
            ("f3", "Art. 2", 4, "[]", text[tail:]),
        ]
        index, pending = R.process_act(AMEND, rows, ctx, {})
        self.assertEqual(index.quoted[("art", "39a")], [2])
        inside = [p for p in pending if p.unit == 2]
        self.assertEqual({p.rule for p in inside}, {"quoted_text"})
        self.assertEqual({p.mention.eli for p in inside}, {SPORT})

    def test_metadata_links(self):
        meta = links("basis='metadata'")
        self.assertEqual(
            sorted((r["cited"], r["status"]) for r in meta),
            [("art. 38a", "ambiguous"), ("art. 39", "resolved")],
        )
        for r in meta:
            self.assertEqual((r["rule"], r["source_label"]), ("eli_hint", "Początek"))
        resolved = next(r for r in meta if r["status"] == "resolved")
        text = body(resolved["source_fragment"])
        self.assertEqual(text[resolved["start"] : resolved["end"]], "art. 39")

    def test_confidence_order(self):
        internal = one(SPORT, "Art. 3", "1")["confidence"]
        address = one(REG, "Początek", "39")["confidence"]
        basis = one(REG, "§ 1", "39")["confidence"]
        ambiguous = one(SPORT, "Art. 39", "38a")["confidence"]
        unknown = [r["confidence"] for r in links("status='act_unidentified'")]
        dated = one(SPORT, "Art. 44", "51")["confidence"]
        title = one(SPORT, "Art. 43", "51")["confidence"]
        # exact Dz.U. address > date > act name > bare "ustawy" in a regulation
        self.assertGreater(address, dated)
        self.assertGreater(dated, title)
        self.assertGreater(title, basis)
        self.assertGreater(internal, ambiguous)
        self.assertTrue(all(c == 0 for c in unknown))

    def test_reading_both_directions(self):
        db = FIXTURE["root"] / "references.sqlite"
        target = SPORT + ":art-39"
        data = R.unit_links(db, target, None)
        sources = {r["source_eli"] for r in data["incoming"]["links"]}
        self.assertEqual(sources, {REG, AMEND})
        self.assertEqual(
            data["incoming"]["total"], sum(data["incoming"]["counts"].values())
        )
        out = R.unit_links(db, SPORT + ":art-39", None, "out")
        self.assertNotIn("incoming", out)
        self.assertEqual(
            [
                (r["status"], r["reason_label"] is not None)
                for r in out["outgoing"]["links"]
            ],
            [("ambiguous", True), ("act_only", True)],
        )
        page = R.unit_links(db, target, None, "in", limit=1, offset=1)
        self.assertEqual(len(page["incoming"]["links"]), 1)
        self.assertNotIn("błędn", json.dumps(data, ensure_ascii=False).lower())
        with self.assertRaises(ValueError):
            R.unit_links(db, target, None, limit=0)
        with self.assertRaises(ValueError):
            R.unit_links(db, target, None, status="broken")
        self.assertTrue(R.summary(FIXTURE["root"])["available"])


class RealTextCases(unittest.TestCase):
    """Short real excerpts verified by hand (test_references_cases.json)."""

    def test_cases(self):
        path = ROOT / "test_references_cases.json"
        if not path.exists():
            self.skipTest("no cases file")
        cases = json.loads(path.read_text(encoding="utf-8"))["regression"]
        for case in cases:
            with self.subTest(case["name"]):
                view = R.mask(case["text"])
                at = view.index(case["cited"])
                head = R.HEAD.match(view, at)
                items, end = R.parse_items(
                    view,
                    head.end(),
                    "art" if case["cited"].startswith(("art", "Art")) else "par",
                )
                got = [
                    {
                        k: v
                        for k, v in i.items()
                        if k not in ("start", "end") and k[0] != "_"
                    }
                    for i in items
                ]
                self.assertEqual(got, case["items"])
                if "designator" in case:
                    rest = view[end:].lstrip()
                    self.assertTrue(rest.startswith(case["designator"]), rest[:60])


if __name__ == "__main__":
    unittest.main()
