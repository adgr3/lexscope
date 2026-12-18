"""Stable unit identities across two (and three) synthetic releases. Offline, no model."""

import hashlib
import json
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools import identity, units

SPORT = "DU/2010/857"
RULE = "DU/2020/1"


def words(seed, n=60):
    rng = random.Random(seed)
    return " ".join(
        rng.choice(
            [
                "sport",
                "klub",
                "zawodnik",
                "trener",
                "organ",
                "minister",
                "obiekt",
                "rejestr",
                "licencja",
                "zawody",
                "sędzia",
                "związek",
                "dotacja",
                "boisko",
                "uczeń",
            ]
        )
        + str(rng.randrange(50))
        for _ in range(n)
    )


LONG5 = words(5)
LONG6 = words(6)
R1 = {
    SPORT: (
        "Ustawa",
        (
            "Ustawa o sporcie\n"
            "Art. 1. Ustawa określa zasady uprawiania i organizowania sportu.\n"
            "Art. 2. Organem właściwym w sprawach sportu jest minister do spraw sportu.\n"
            "Art. 3. Klub sportowy działa jako osoba prawna i prowadzi rejestr zawodników.\f"
            f"Art. 5. {LONG5}\n"
            f"Art. 6. {LONG6}\n"
            "Art. 38a. Pumptracki i boiska wielofunkcyjne są obiektami sportowymi.\f"
            "Art. 38a. Sędzia sportowy korzysta z ochrony prawnej funkcjonariusza.\n"
            "Art. 40. Stypendia olimpijskie przyznaje minister na wniosek związku.\n"
            "Art. 41. Ustawa wchodzi w życie po upływie 14 dni od dnia ogłoszenia.\n"
        ),
    ),
    RULE: (
        "Rozporządzenie",
        "Na podstawie art. 1\n§ 1. Wniosek składa się na piśmie.\n§ 2. Wchodzi w życie.\n",
    ),
}
# Release 2: Art. 1a added in the middle, Art. 3 renumbered to 3b (same text), Art. 5
# renumbered to 5a with one word changed (similar), Art. 6 renumbered to 6a and heavily
# rewritten (uncertain), a third Art. 38a between the two, Art. 40 removed.
LONG5B = LONG5.rsplit(" ", 1)[0] + " zmienione"
LONG6B = " ".join(LONG6.split()[:45]) + " " + words(99, 15)
R2 = {
    SPORT: (
        "Ustawa",
        (
            "Ustawa o sporcie\n"
            "Art. 1. Ustawa określa zasady uprawiania i organizowania sportu.\n"
            "Art. 1a. Rejestr klubów prowadzi się w systemie teleinformatycznym.\n"
            "Art. 2. Organem właściwym w sprawach sportu jest minister do spraw sportu.\n"
            "Art. 3b. Klub sportowy działa jako osoba prawna i prowadzi rejestr zawodników.\f"
            f"Art. 5a. {LONG5B}\n"
            f"Art. 6a. {LONG6B}\n"
            "Art. 38a. Pumptracki i boiska wielofunkcyjne są obiektami sportowymi.\f"
            "Art. 38a. Trener kadry narodowej posiada licencję związku sportowego.\n"
            "Art. 38a. Sędzia sportowy korzysta z ochrony prawnej funkcjonariusza.\n"
            "Art. 41. Ustawa wchodzi w życie po upływie 14 dni od dnia ogłoszenia.\n"
        ),
    ),
    RULE: R1[RULE],
}
# Release 3: the first Art. 38a disappears and another one appears.
R3 = {
    SPORT: (
        "Ustawa",
        R2[SPORT][1]
        .replace(
            "Art. 38a. Pumptracki i boiska wielofunkcyjne są obiektami sportowymi.\f",
            "",
        )
        .replace(
            "Art. 41.", "Art. 38a. Antydoping obejmuje zawodników kadry.\nArt. 41."
        ),
    ),
    RULE: R1[RULE],
}


def make(root, acts, order=None):
    """Release directory with texts, manifest, audit and units.sqlite (tools.units)."""
    (root / "texts").mkdir(parents=True)
    (root / "audit/acts").mkdir(parents=True)
    manifest, audit = [], []
    for eli in order or list(acts):
        typ, text = acts[eli]
        raw = text.encode()
        name = eli.replace("/", "-") + ".txt"
        (root / "texts" / name).write_bytes(raw)
        manifest.append(
            {
                "eli": eli,
                "type": typ,
                "src": name[:-4] + "-U.pdf",
                "kind": "U",
                "file": name,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "pdf_sha256": hashlib.sha256(b"pdf" + raw).hexdigest(),
                "flags": [],
            }
        )
        audit.append(
            {"eli": eli, "amending_acts": 0, "flags": [], "entry": "2000-01-01"}
        )
    for path, rows in (
        ("texts/manifest.jsonl", manifest),
        ("audit/acts/acts.jsonl", audit),
    ):
        (root / path).write_text("".join(json.dumps(r) + "\n" for r in rows))
    units.build(root, root / "units.sqlite")
    return root


def dump(path, skip_sha=True):
    with closing(sqlite3.connect(path)) as db:
        out = {}
        for table in identity.HISTORY:
            rows = db.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()
            if skip_sha and table == "releases":
                rows = [r[:3] for r in rows]
            out[table] = rows
        return out


def ids(root, eli=SPORT):
    """[(label, unit_id, match)] in source order for one release."""
    rows = units.list_units(root / "units.sqlite", eli, limit=500)
    found = identity.annotate(root / "identity.sqlite", [r["id"] for r in rows])
    return [(r["label"], found[r["id"]][0], found[r["id"]][2]) for r in rows]


def tree(root):
    return {
        p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


class IdentityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.r1 = make(self.tmp / "r1", R1)
        identity.build(self.r1)
        self.before = tree(self.r1)
        self.r2 = make(self.tmp / "r2", R2)
        self.stats = identity.build(self.r2, self.r1)

    def test_slugs(self):
        cases = {
            "Art. 38a": "art-38a",
            "§ 3": "par-3",
            "Art. 94[3]": "art-94^3",
            "Art. 2³a": "art-2^3a",
            "Art. 4–7": "art-4-7",
            "Początek": "poczatek",
            "Bez podziału": "bez-podzialu",
        }
        self.assertEqual({k: identity.slug(k) for k in cases}, cases)

    def test_from_scratch_ids_and_duplicates(self):
        first = ids(self.r1)
        self.assertEqual(
            [u for _, u, _ in first],
            [
                f"{SPORT}:{s}"
                for s in (
                    "poczatek",
                    "art-1",
                    "art-2",
                    "art-3",
                    "art-5",
                    "art-6",
                    "art-38a",
                    "art-38a:2",
                    "art-40",
                    "art-41",
                )
            ],
        )
        self.assertEqual({m for _, _, m in first}, {"new"})
        self.assertEqual(
            [u for _, u, _ in ids(self.r1, RULE)],
            [f"{RULE}:poczatek", f"{RULE}:par-1", f"{RULE}:par-2"],
        )

    def test_four_scenarios(self):
        second = {u: (label, m) for label, u, m in ids(self.r2)}
        # 1. Added in the middle: new ID, later units keep theirs.
        self.assertEqual(second[f"{SPORT}:art-1a"], ("Art. 1a", "new"))
        self.assertEqual(second[f"{SPORT}:art-2"], ("Art. 2", "unchanged"))
        self.assertEqual(second[f"{SPORT}:art-41"], ("Art. 41", "unchanged"))
        # 2. Renumbered: identical text or high similarity keeps the ID under a new label.
        self.assertEqual(second[f"{SPORT}:art-3"], ("Art. 3b", "renumbered"))
        self.assertEqual(second[f"{SPORT}:art-5"], ("Art. 5a", "renumbered"))
        #    Heavily rewritten under a new label: uncertain, so a new ID and a pointer.
        self.assertEqual(second[f"{SPORT}:art-6a"], ("Art. 6a", "new"))
        gone = identity.resolve(self.r2 / "identity.sqlite", f"{SPORT}:art-6")
        self.assertEqual(gone["status"], "removed")
        self.assertEqual(gone["possible_successor"], f"{SPORT}:art-6a")
        self.assertTrue(0.5 <= gone["successor_similarity"] < 0.85)
        # 3. Removed: tombstone naming release and revision; ID never reused.
        tomb = identity.resolve(self.r2 / "identity.sqlite", f"{SPORT}:art-40")
        self.assertEqual(tomb["status"], "removed")
        self.assertEqual(tomb["removed_in_release"], "r2")
        self.assertEqual(tomb["last_release"], "r1")
        self.assertEqual(tomb["last_label"], "Art. 40")
        rev = identity.revision(
            self.r2 / "identity.sqlite", tomb["removed_in_revision"]
        )
        self.assertEqual((rev["eli"], rev["first_release"]), (SPORT, "r2"))
        # 4. Repeated label: the two old ones keep IDs, the inserted third gets ordinal 3.
        dup = [(u, m) for label, u, m in ids(self.r2) if label == "Art. 38a"]
        self.assertEqual(
            dup,
            [
                (f"{SPORT}:art-38a", "unchanged"),
                (f"{SPORT}:art-38a:3", "new"),
                (f"{SPORT}:art-38a:2", "unchanged"),
            ],
        )
        self.assertEqual(self.stats["units_retired"], 2)
        # Third release: one duplicate disappears, a new one never reuses ordinal 1.
        r3 = make(self.tmp / "r3", R3)
        identity.build(r3, self.r2)
        dup = [u for label, u, _ in ids(r3) if label == "Art. 38a"]
        self.assertEqual(
            dup, [f"{SPORT}:art-38a:3", f"{SPORT}:art-38a:2", f"{SPORT}:art-38a:4"]
        )
        old = identity.resolve(r3 / "identity.sqlite", f"{SPORT}:art-38a")
        self.assertEqual((old["status"], old["removed_in_release"]), ("removed", "r3"))
        still = identity.resolve(r3 / "identity.sqlite", f"{SPORT}:art-40")
        self.assertEqual(still["removed_in_release"], "r2")

    def test_old_fragment_ids_resolve(self):
        db2 = self.r2 / "identity.sqlite"
        old = {
            r["label"] + str(r["seq"]): r
            for r in units.list_units(self.r1 / "units.sqlite", SPORT, limit=500)
        }
        hit = identity.resolve(db2, old["Art. 23"]["id"])
        self.assertEqual(hit["status"], "current")
        self.assertEqual(hit["unit_id"], f"{SPORT}:art-2")
        self.assertEqual(hit["requested"], old["Art. 23"]["id"])
        self.assertNotEqual(hit["fragment_id"], old["Art. 23"]["id"])
        body = units.get_unit(self.r2 / "units.sqlite", hit["fragment_id"])["body"]
        self.assertIn("minister do spraw sportu", body)
        self.assertEqual(
            identity.resolve(db2, old["Art. 409"]["id"])["status"], "removed"
        )
        # Every fragment of every release resolves to itself in its own release.
        for root in (self.r1, self.r2):
            with closing(units.ro(root / "units.sqlite")) as db:
                for (fid,) in db.execute("SELECT id FROM units"):
                    got = identity.resolve(root / "identity.sqlite", fid)
                    self.assertEqual(
                        (got["status"], got["fragment_id"]), ("current", fid)
                    )
        self.assertIsNone(identity.resolve(db2, "0" * 64))

    def test_rollback_previous_release_untouched(self):
        self.assertEqual(tree(self.r1), self.before)
        db1 = self.r1 / "identity.sqlite"
        self.assertEqual(identity.meta(db1)["release"], "r1")
        # Issued in r2 only: unknown to r1.
        self.assertIsNone(identity.resolve(db1, f"{SPORT}:art-1a"))
        new_fragment = ids(self.r2)[2]
        r2_fragment = units.list_units(self.r2 / "units.sqlite", SPORT, "Art. 1a")[0][
            "id"
        ]
        self.assertEqual(new_fragment[0], "Art. 1a")
        self.assertIsNone(identity.resolve(db1, r2_fragment))
        # Carried-over IDs resolve in both, each to its own text.
        a, b = (
            identity.resolve(r / "identity.sqlite", f"{SPORT}:art-3")
            for r in (self.r1, self.r2)
        )
        self.assertEqual((a["label"], b["label"]), ("Art. 3", "Art. 3b"))
        # Removed in r2 is still current in r1.
        self.assertEqual(identity.resolve(db1, f"{SPORT}:art-40")["status"], "current")

    def test_determinism_under_processing_order(self):
        again = make(self.tmp / "r1x", R1, order=[RULE, SPORT])
        identity.build(again, release="r1")
        self.assertEqual(
            dump(again / "identity.sqlite"), dump(self.r1 / "identity.sqlite")
        )
        again2 = make(self.tmp / "r2x", R2, order=[RULE, SPORT])
        identity.build(again2, again, release="r2")
        self.assertEqual(
            dump(again2 / "identity.sqlite"), dump(self.r2 / "identity.sqlite")
        )
        # Rebuilding the same release keeps a backup and yields identical content.
        identity.build(self.r2, self.r1)
        self.assertTrue((self.r2 / "identity.sqlite.bak").exists())
        self.assertEqual(
            dump(self.r2 / "identity.sqlite"), dump(again2 / "identity.sqlite")
        )

    def test_unknown_boundaries_stay_null(self):
        with closing(sqlite3.connect(self.r2 / "identity.sqlite")) as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM revisions WHERE fetched IS NOT NULL OR valid_from IS NOT NULL OR valid_until IS NOT NULL OR validity_basis IS NOT NULL"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM unit_revisions WHERE valid_from IS NOT NULL OR valid_until IS NOT NULL"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM revisions").fetchone()[0], 3
            )
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM revisions WHERE eli=?", (RULE,)
                ).fetchone()[0],
                1,
            )

    def test_guards(self):
        with self.assertRaises(ValueError):
            identity.build(self.r2, self.r2)  # r2 already in its own history
        bare = make(self.tmp / "bare", R1)
        with self.assertRaises(ValueError):
            identity.build(self.r2, bare)  # previous without identity.sqlite
        manifest = self.r2 / "texts/manifest.jsonl"
        manifest.write_text(
            manifest.read_text().replace(
                json.loads(manifest.read_text().splitlines()[1])["sha256"], "0" * 64
            )
        )
        before = (self.r2 / "identity.sqlite").read_bytes()
        with self.assertRaises(ValueError):
            identity.build(self.r2, self.r1)
        self.assertEqual((self.r2 / "identity.sqlite").read_bytes(), before)


class MatchTests(unittest.TestCase):
    def unit(self, label, seq, body):
        return {
            "label": label,
            "seq": seq,
            "sha": identity.content_sha(body),
            "chars": len(identity.content(body)),
            "body": body,
        }

    def test_trivial_text_never_carries_identity(self):
        old = [self.unit("Art. 2", 1, "Art. 2. (uchylony)")]
        new = [self.unit("Art. 7", 1, "Art. 7. (uchylony)")]
        self.assertEqual(identity.match(old, new), ({}, {}))

    def test_same_label_changed_text_is_amended(self):
        old = [self.unit("Art. 2", 1, "Art. 2. " + words(1))]
        new = [self.unit("Art. 2", 1, "Art. 2. (uchylony)")]
        self.assertEqual(identity.match(old, new)[0], {0: (0, "replaced", 0.6)})


if __name__ == "__main__":
    unittest.main()


class SegmenterBumpTests(unittest.TestCase):
    def test_new_segmenter_is_a_new_revision_and_keeps_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = make(Path(tmp) / "old", R1)
            with closing(sqlite3.connect(old / "units.sqlite")) as db:
                db.execute("DROP TABLE meta")  # a units-v1 file has no meta table
                db.commit()
            identity.build(old)
            new = make(Path(tmp) / "new", R1)
            stats = identity.build(new, old)
            self.assertEqual(stats["acts_changed_revision"], len(R1))
            self.assertEqual(stats.get("units_new", 0), 0)
            self.assertEqual(stats.get("units_retired", 0), 0)
            self.assertEqual(
                identity.meta(new / "identity.sqlite")["segmenter"], units.SEGMENTER
            )
            self.assertEqual([r[:2] for r in ids(new)], [r[:2] for r in ids(old)])
