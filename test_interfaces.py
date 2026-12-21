"""CLI, web API and MCP over one tiny synthetic release built with the project's own tools.

Runs offline without a model. Judgment parts need the audit extra, notice parts pdftotext.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
HAS_ARROW = bool(importlib.util.find_spec("pyarrow"))
HAS_PDFTOTEXT = bool(shutil.which("pdftotext"))
SIGNATURE = "II AKa 777/23"
UNKNOWN_ID = "0" * 64
UNKNOWN_ELI = "DU/1900/1"


def constitution():
    """Bundled sample as one plain text, markdown headings removed."""
    rows = (ROOT / "sample/constitution.jsonl").read_text(encoding="utf-8")
    texts = [json.loads(line)["text"] for line in rows.splitlines()]
    return "\n".join(re.sub(r"(?m)^#+ ", "", t) for t in texts) + "\n"


ACTS = {
    # eli: (type, manifest kind, amending acts, title, text)
    "DU/1974/141": (
        "Ustawa",
        "U",
        0,
        "Ustawa z dnia 26 czerwca 1974 r. Kodeks pracy.",
        (
            "Kodeks pracy\fArt. 51. Wypowiedzenie umowy.\n"
            "Art. 52. § 1. Pracodawca może rozwiązać umowę o pracę bez wypowiedzenia"
            " z winy pracownika.\fArt. 53. Bez winy pracownika.\f"
        ),
    ),
    "DU/2010/857": (
        "Ustawa",
        "O",
        1,
        "Ustawa z dnia 25 czerwca 2010 r. o sporcie.",
        (
            "Ustawa o sporcie\nArt. 38a. Pumptracki i boiska wielofunkcyjne.\f"
            "Art. 38a. Sędzia sportowy korzysta z ochrony prawnej.\fArt. 39. Koniec.\f"
        ),
    ),
    "DU/1997/483": (
        "Ustawa",
        "U",
        0,
        "Konstytucja Rzeczypospolitej Polskiej z dnia 2 kwietnia 1997 r.",
        constitution(),
    ),
    "DU/2023/920": (
        "Rozporządzenie",
        "U",
        0,
        "Rozporządzenie Ministra Sprawiedliwości z dnia 26 kwietnia 2023 r. w sprawie wniosku",
        "Na podstawie art. 1\n§ 1. Wniosek składa się na piśmie.\n§ 2. Wchodzi w życie.\n",
    ),
}
NOTICE = "DU/2023/2048"
NOTICE_BODY = "Obwieszczenie Marszalka Sejmu w sprawie ogloszenia jednolitego tekstu ustawy o sporcie"
REFERENCES = {
    "DU/1974/141": {"Odesłania": [{"id": "DU/1997/483", "art": "art. 24"}]},
    "DU/2010/857": {
        "Inf. o tekście jednolitym": [{"id": NOTICE}],
        "Akty zmieniające": [{"id": "DU/2024/5", "date": "2024-01-10"}],
    },
    "DU/2023/920": {
        "Podstawa prawna": [{"id": "DU/1997/483"}],
        "Podstawa prawna z art.": [{"id": "DU/1997/483", "art": "art. 1"}],
    },
    "DU/1997/483": {},
}


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


# Second release: Art. 38b added after the two Art. 38a (which keep their IDs), Art. 39 removed.
ACTS2 = {
    **ACTS,
    "DU/2010/857": ACTS["DU/2010/857"][:4]
    + (
        ACTS["DU/2010/857"][4].replace(
            "Art. 39. Koniec.", "Art. 38b. Trener kadry posiada licencję."
        ),
    ),
}


def make_release(root, acts=ACTS, previous=None):
    """Same pipeline as a real release: snapshot, units, lookup, relations, notices, identity."""
    from tools import build_snapshot, identity, relations, retrieval, units

    manifest, audit, tokens, kinds = [], [], [], {}
    for eli, (typ, kind, amending, title, text) in acts.items():
        name = eli.replace("/", "-") + ".txt"
        raw = text.encode()
        (root / "texts").mkdir(parents=True, exist_ok=True)
        (root / "texts" / name).write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        parts = text.split("\f")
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
                "pages": len(parts),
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
                "page_tokens": [len(p.split()) for p in parts],
            }
        )
        kinds[typ] = kinds.get(typ, 0) + 1
    write_jsonl(root / "texts/manifest.jsonl", manifest)
    write_jsonl(root / "audit/acts/acts.jsonl", audit)
    write_jsonl(root / "tokens.jsonl", tokens)
    (root / "sync.json").write_text(
        json.dumps({"as_of": "2026-12-15", "selected": len(acts), "by_kind": kinds})
    )
    build_snapshot.build(root, root / "acts.sqlite")
    units.build(root, root / "units.sqlite")
    retrieval.index(root)
    lists = {}
    for eli, (typ, _, _, title, _) in acts.items():
        lists.setdefault(eli.split("/")[1], []).append(
            {
                "ELI": eli,
                "title": title,
                "status": "obowiązujący",
                "type": typ,
                "promulgation": "2000-01-01",
            }
        )
        detail = root / "cache/eli/act" / (eli + ".json")
        detail.parent.mkdir(parents=True, exist_ok=True)
        detail.write_text(json.dumps({"ELI": eli, "references": REFERENCES[eli]}))
    lists.setdefault("2023", []).append(
        {
            "ELI": NOTICE,
            "title": "Obwieszczenie w sprawie tekstu jednolitego ustawy o sporcie",
            "promulgation": "2023-10-01",
            "announcementDate": "2023-09-20",
        }
    )
    for year, items in lists.items():
        path = root / f"cache/eli/list/DU/{year}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"items": items}))
    relations.build(root)
    if HAS_PDFTOTEXT:
        from test_notices import pdf
        from tools.notice_index import build

        folder = root / "notices/pdf"
        folder.mkdir(parents=True)
        (root / "notices/links.json").write_text(json.dumps({"DU/2010/857": NOTICE}))
        (folder / (NOTICE.replace("/", "-") + ".pdf")).write_bytes(pdf(NOTICE_BODY))
        build(root)
    from tools import versions

    versions.build(root)
    identity.build(root, previous)
    from tools import references

    references.build(root)


def make_judgments(data, out):
    """SAOS-like HTML record long enough for two web pages, plus a second record."""
    from tools.audit_judgments import run
    from tools.search_judgments import build

    folder = data / "cache/saos/j"
    folder.mkdir(parents=True)
    paragraphs = "".join(
        f"<p>Akapit {i} uzasadnienia apelacji oskarżonego.</p>" for i in range(600)
    )
    for uid, signature, html in (
        (999901, SIGNATURE, "<h2>WYROK</h2>" + paragraphs),
        (999902, "I C 1/24", "<p>Powództwo o zapłatę oddalono.</p>"),
    ):
        (folder / f"{uid}.json").write_text(
            json.dumps(
                {
                    "id": uid,
                    "courtCases": [{"caseNumber": signature}],
                    "judgmentDate": "2023-01-02",
                    "judgmentType": "SENTENCE",
                    "division": {"court": {"name": "Sąd Apelacyjny we Wrocławiu"}},
                    "source": {"code": "COMMON_COURT", "judgmentId": str(uid)},
                    "textContent": html,
                }
            )
        )
    run(data, out)
    build(data, out / "judgments.sqlite", out / "fts", 1)


def make_findings(release, work):
    """Findings from the synthetic results directory of test_findings (FINDINGS.md)."""
    from datetime import UTC, datetime

    from test_findings import write_results
    from tools.findings import import_results

    results = write_results(work / "results")
    now = datetime(2026, 12, 15, tzinfo=UTC)
    import_results(results, release, report=work / "findings-report.json", now=now)


FIXTURE = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    release = work / "release"
    FIXTURE.update(tmp=tmp, release=release, release2=work / "release2", extra=[])
    with contextlib.redirect_stdout(io.StringIO()):  # build progress lines
        make_release(release)
        make_findings(release, work)
        FIXTURE["release1_files"] = files(release)
        make_release(FIXTURE["release2"], ACTS2, release)
        if HAS_ARROW:
            sources, judgments = work / "sources", work / "judgments"
            make_judgments(sources, judgments)
    if HAS_ARROW:
        FIXTURE.update(sources=sources, judgments=judgments)
        FIXTURE["extra"] = ["--judgments", str(judgments), "--sources", str(sources)]


def tearDownModule():
    FIXTURE["tmp"].cleanup()


def files(root):
    return {
        p: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def cli(*args, release="release"):
    return subprocess.run(
        [sys.executable, CLI, "--release", str(FIXTURE[release]), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


class CliTests(unittest.TestCase):
    def ok(self, *args, release="release"):
        run = cli(*args, release=release)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def fails(self, *args, release="release"):
        run = cli(*args, release=release)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(run.stdout, "")
        return run.stderr

    def test_find_address(self):
        data = self.ok("find", "art. 52 kp")
        self.assertEqual(data["mode"], "address")
        [hit] = data["results"]
        self.assertEqual((hit["eli"], hit["label"]), ("DU/1974/141", "Art. 52"))
        self.assertEqual(hit["matches"], ["address"])
        self.assertIn("Pracodawca", hit["preview"])
        self.assertEqual(self.ok("find", "art. 52 kp", "--mode", "text"), data)

    def test_find_text_without_model(self):
        data = self.ok("find", "sędzia sportowy")
        self.assertEqual(data["mode"], "text")
        self.assertEqual([r["eli"] for r in data["results"]], ["DU/2010/857"])
        self.assertIn("invalid choice", self.fails("find", "x", "--mode", "nope"))
        self.assertIn("Semantic", self.fails("find", "sport", "--mode", "semantic"))

    def test_duplicate_labels(self):
        data = self.ok("units", "DU/2010/857", "--label", "Art. 38a")
        self.assertEqual(data["total"], 2)
        first, second = data["units"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual((first["label"], second["label"]), ("Art. 38a", "Art. 38a"))
        self.assertLess(first["seq"], second["seq"])
        for row in data["units"]:
            self.assertIn("duplicate_label", row["flags"])
            self.assertIn("original_with_amendments", row["flags"])
        self.assertIn("Pumptracki", self.ok("unit", first["id"])["body"])
        text = self.ok("unit", second["id"])
        self.assertIn("Sędzia sportowy", text["body"])
        self.assertEqual(text["url"], "https://eli.gov.pl/eli/DU/2010/857/ogl")
        self.assertEqual(self.ok("unit", second["id"], "--offset", "5")["offset"], 5)
        # Stable identities: a rebuild of the same sources yields the same IDs.
        again = self.ok("units", "DU/2010/857", "--label", "Art. 38a")
        self.assertEqual(again, data)

    def test_stable_ids_aliases_tombstones_and_rollback(self):
        from tools.explorer import Explorer

        sport = "DU/2010/857"
        old = self.ok("units", sport)["units"]
        self.assertEqual(
            [u["unit_id"] for u in old],
            [
                f"{sport}:poczatek",
                f"{sport}:art-38a",
                f"{sport}:art-38a:2",
                f"{sport}:art-39",
            ],
        )
        by_fragment = self.ok("unit", old[2]["id"])
        by_stable = self.ok("unit", old[2]["unit_id"])
        self.assertEqual(by_fragment["resolved_from"], None)
        self.assertEqual(by_stable["resolved_from"], old[2]["unit_id"])
        by_stable["resolved_from"] = None
        self.assertEqual(by_stable, by_fragment)
        self.assertEqual(by_fragment["status"], "current")
        hit = self.ok("find", "sędzia sportowy")["results"][0]
        self.assertEqual(hit["unit_id"], f"{sport}:art-38a:2")
        # Release 2: duplicates keep IDs, Art. 38b is new, Art. 39 has a tombstone.
        new = self.ok("units", sport, release="release2")["units"]
        self.assertEqual(
            [u["unit_id"] for u in new],
            [
                f"{sport}:poczatek",
                f"{sport}:art-38a",
                f"{sport}:art-38a:2",
                f"{sport}:art-38b",
            ],
        )
        self.assertNotEqual(
            new[2]["id"], old[2]["id"]
        )  # fragment IDs follow the source
        alias = self.ok("unit", old[2]["id"], release="release2")
        self.assertEqual(
            (alias["id"], alias["unit_id"]), (new[2]["id"], old[2]["unit_id"])
        )
        self.assertEqual(alias["resolved_from"], old[2]["id"])
        self.assertEqual(alias["body"], by_fragment["body"])
        tomb = self.ok("unit", old[3]["id"], release="release2")
        self.assertEqual(tomb["status"], "removed")
        self.assertEqual(tomb["removed_in_release"], "release2")
        self.assertEqual(
            (tomb["last_release"], tomb["last_label"]), ("release", "Art. 39")
        )
        self.assertNotIn("body", tomb)
        self.assertEqual(tomb, Explorer(FIXTURE["release2"]).unit(old[3]["id"]))
        # Rollback: release 1 untouched, still serves Art. 39; release-2-only IDs are unknown.
        self.assertEqual(files(FIXTURE["release"]), FIXTURE["release1_files"])
        self.assertEqual(self.ok("unit", f"{sport}:art-39")["label"], "Art. 39")
        self.assertIn("Unknown segment ID", self.fails("unit", f"{sport}:art-38b"))
        self.assertIn("Unknown segment ID", self.fails("unit", new[3]["id"]))

    def test_constitution_from_bundled_sample(self):
        pages = [self.ok("units", "DU/1997/483", "--offset", str(n)) for n in (0, 100, 200)]  # fmt: skip
        self.assertEqual({p["total"] for p in pages}, {244})
        labels = [u["label"] for p in pages for u in p["units"]]
        self.assertEqual(labels[0], "Początek")
        self.assertEqual(labels[1:], [f"Art. {i}" for i in range(1, 244)])
        hit = self.ok("find", "art. 243 konstytucji")["results"]
        self.assertEqual([h["label"] for h in hit], ["Art. 243"])

    def test_links(self):
        data = self.ok("links", "DU/2010/857")
        self.assertEqual(data["coverage"]["latest_notice"], NOTICE)
        self.assertEqual(
            data["counts"], {"Akty zmieniające": 1, "Inf. o tekście jednolitym": 1}
        )
        inbound = self.ok("links", "DU/1997/483", "--relation", "Odesłania")
        self.assertEqual(inbound["total"], 1)
        self.assertEqual(inbound["links"][0]["direction"], "in")
        self.assertEqual(inbound["links"][0]["src"], "DU/1974/141")

    def test_version(self):
        from tools.explorer import Explorer

        data = self.ok("version", "DU/2010/857")
        # The amending act DU/2024/5 follows the notice DU/2023/2048 in Dz.U. order.
        self.assertEqual(data["category"], "later_amendments")
        self.assertEqual(data["later"], 1)
        self.assertEqual(data["notice"], NOTICE)
        self.assertEqual(data, Explorer(FIXTURE["release"]).version("DU/2010/857"))
        other = self.ok("version", "DU/1974/141")
        self.assertIsNone(other["category"])
        self.assertIn("Unknown ELI", self.fails("version", UNKNOWN_ELI))

    def test_unknown_ids(self):
        self.assertIn("Unknown segment ID", self.fails("unit", UNKNOWN_ID))
        self.assertIn("Unknown ELI", self.fails("units", UNKNOWN_ELI))
        self.assertIn("Unknown ELI", self.fails("links", UNKNOWN_ELI))
        self.assertIn("Unknown version ID", self.fails("get", UNKNOWN_ID))
        self.assertEqual(self.ok("find", "art. 999 kp")["results"], [])
        known = self.ok("units", "DU/2010/857", "--label", "Art. 999")
        self.assertEqual((known["total"], known["units"]), (0, []))

    def test_cli_matches_shared_functions(self):
        from tools.explorer import Explorer

        app = Explorer(FIXTURE["release"])
        self.assertEqual(self.ok("find", "art. 52 kp"), app.find("art. 52 kp"))
        self.assertEqual(self.ok("links", "DU/2010/857"), app.related("DU/2010/857"))

    def test_references(self):
        from tools.explorer import Explorer

        app = Explorer(FIXTURE["release"])
        out = self.ok("refs", "DU/2023/920:poczatek", "--direction", "out")
        self.assertEqual(out, app.references("DU/2023/920:poczatek", "out"))
        by_basis = {r["basis"]: r for r in out["outgoing"]["links"]}
        # "Na podstawie art. 1" names no act: not matched locally, not an error.
        self.assertEqual(by_basis["text"]["status"], "act_unidentified")
        link = by_basis["metadata"]
        self.assertEqual((link["basis"], link["status"]), ("metadata", "resolved"))
        self.assertEqual(link["target_unit_id"], "DU/1997/483:art-1")
        self.assertEqual(out["unit"]["unit_id"], "DU/2023/920:poczatek")
        inbound = self.ok("refs", "DU/1997/483:art-1")
        self.assertEqual(inbound, app.references("DU/1997/483:art-1"))
        self.assertEqual(inbound["incoming"]["total"], 1)
        self.assertEqual(inbound["incoming"]["links"][0]["source_eli"], "DU/2023/920")
        fragment = inbound["unit"]["id"]
        self.assertEqual(self.ok("refs", fragment)["incoming"], inbound["incoming"])
        self.assertIn("Unknown segment ID", self.fails("refs", UNKNOWN_ID))
        self.assertIn("Unknown status", self.fails("refs", fragment, "--status", "x"))

    def test_findings(self):
        from tools.explorer import Explorer

        app = Explorer(FIXTURE["release"])
        court = self.ok("findings", "--type", "court_ruling")
        self.assertEqual(court, app.findings(vtype="court_ruling"))
        self.assertEqual({r["series"] for r in court["results"]}, {"D9"})
        fid = court["results"][0]["id"]
        self.assertEqual(self.ok("finding", fid), app.finding(fid))
        unit = self.ok("findings", "--unit", "DU/2010/857:art-38a:2")
        self.assertIn("D6 #1", [r["source_ref"] for r in unit["results"]])
        # S04: no series filter in the CLI (a public record has no series).
        self.assertIn(
            "unrecognized arguments", self.fails("findings", "--series", "D3")
        )
        self.assertIn("Unknown finding", self.fails("finding", "fd-0"))


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            [
                sys.executable,
                CLI,
                "--release",
                str(FIXTURE["release"]),
                "web",
                *FIXTURE["extra"],
                "--port",
                "0",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        cls.addClassCleanup(cls.stop)
        cls.base = cls.proc.stdout.readline().strip()
        if not cls.base.startswith("http://127.0.0.1:"):
            raise RuntimeError(cls.proc.stderr.read())

    @classmethod
    def stop(cls):
        cls.proc.terminate()
        cls.proc.wait(10)
        cls.proc.stdout.close()
        cls.stderr = cls.proc.stderr.read()
        cls.proc.stderr.close()
        if "Traceback" in cls.stderr:
            raise AssertionError(cls.stderr)

    def get(self, path, **headers):
        try:
            with urlopen(Request(self.base + path, headers=headers), timeout=30) as r:
                return r.status, r.headers, r.read()
        except HTTPError as err:
            return err.code, err.headers, err.read()

    def api(self, action, **params):
        from urllib.parse import urlencode

        status, _, body = self.get(f"/api/{action}?{urlencode(params)}")
        return status, json.loads(body)

    def ok(self, action, **params):
        status, data = self.api(action, **params)
        self.assertEqual(status, 200, data)
        return data

    def bad(self, action, **params):
        self.assertEqual(self.api(action, **params), (400, {"error": "unavailable"}))

    def test_static_and_headers(self):
        for path, kind in (
            ("/", "text/html"),
            ("/app.js", "text/javascript"),
            ("/style.css", "text/css"),
        ):
            status, headers, body = self.get(path)
            self.assertEqual(status, 200)
            self.assertTrue(headers["Content-Type"].startswith(kind))
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
            self.assertTrue(body)
        self.assertEqual(self.get("/missing")[0], 404)
        self.assertEqual(self.get("/api/../web/app.js")[0], 404)
        self.assertEqual(self.get("/api/info", Host="example.com")[0], 403)
        self.assertEqual(self.get("/", **{"Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_info(self):
        info = self.ok("info")
        self.assertEqual(info["selected"], 4)
        self.assertFalse(info["semantic"])
        self.assertEqual(info["read_judgments"], HAS_ARROW)
        self.assertEqual(info["notices"]["available"], HAS_PDFTOTEXT)
        self.assertGreater(info["edges"], 0)
        self.assertEqual(info["versions"]["total"], 1)
        self.assertEqual(info["versions"]["categories"]["later_amendments"], 1)
        self.assertEqual(
            self.ok("version", eli="DU/2010/857")["category"], "later_amendments"
        )
        self.bad("version", eli=UNKNOWN_ELI)

    def test_find_contents_unit_related(self):
        found = self.ok("find", q="art. 52 kp")
        self.assertEqual(found["mode"], "address")
        self.assertEqual(found["results"][0]["label"], "Art. 52")
        self.assertIn("acts", found)
        data = self.ok("contents", eli="DU/2010/857", label="Art. 38a")
        ids = [u["id"] for u in data["units"]]
        self.assertEqual(len(set(ids)), 2)
        self.assertIn("Sędzia", self.ok("unit", id=ids[1])["body"])
        self.assertEqual(self.ok("contents", eli="DU/1997/483")["total"], 244)
        self.assertEqual(self.ok("contents", eli="DU/1997/483", offset=200)["units"][-1]["label"], "Art. 243")  # fmt: skip
        related = self.ok("related", eli="DU/2010/857", relation="Akty zmieniające")
        self.assertEqual(related["total"], 1)
        from tools.explorer import Explorer

        refs = self.ok("references", id="DU/1997/483:art-1")
        app = Explorer(FIXTURE["release"])
        self.assertEqual(refs, app.references("DU/1997/483:art-1", "both", 20))
        self.assertEqual(refs["incoming"]["total"], 1)
        self.assertTrue(self.ok("info")["references"]["available"])
        acts = self.ok("acts", q="konstytucja")
        self.assertEqual(acts["results"][0]["eli"], "DU/1997/483")
        self.assertEqual(acts, app.acts("konstytucja", 30))

    def test_d02_views(self):
        """Outline, compare, limits, timeline, find extras: web equals CLI (WEB.md)."""
        found = self.ok("find", q="ustawa o sporcie")
        self.assertEqual(found["acts"][0]["eli"], "DU/2010/857")
        self.assertIn("version", found["results"][0])
        sport = self.ok("acts", q="sport")["results"][0]
        self.assertEqual(sport["version"]["category"], "later_amendments")
        self.assertEqual(self.ok("acts", q="ksh")["total"], 0)
        a, b = "DU/2010/857:art-38a", "DU/2010/857:art-38a:2"
        for action, params, args in (
            ("outline", {"eli": "DU/2010/857"}, ("outline", "DU/2010/857")),
            ("compare", {"a": a, "b": b}, ("compare", a, b)),
            ("limits", {"id": b}, ("limits", b)),
            ("timeline", {"eli": "DU/2010/857"}, ("timeline", "DU/2010/857")),
            ("graph", {"eli": "DU/2010/857"}, ("graph", "DU/2010/857")),
            ("acts", {"q": "kodeks pracy"}, ("acts", "kodeks pracy", "--limit", "30")),
        ):
            with self.subTest(action=action):
                self.assertEqual(self.ok(action, **params), self.ok_cli(*args))
        outline = self.ok("outline", eli="DU/2010/857")
        self.assertEqual(
            [u["duplicate"] for u in outline["units"] if u["label"] == "Art. 38a"],
            [True, True],
        )
        diff = self.ok("compare", a=a, b=b)
        self.assertEqual((diff["a"]["unit_id"], diff["b"]["unit_id"]), (a, b))
        self.assertIn("Pumptracki", "".join(o["a"] for o in diff["ops"]))
        self.assertEqual(self.ok("limits", id=a)["outcome"], "no_pattern")
        timeline = self.ok("timeline", eli="DU/2010/857")
        self.assertEqual(timeline["counts"]["amendment"], 1)
        self.bad("compare", a=a, b=UNKNOWN_ID)
        self.bad("timeline", eli=UNKNOWN_ELI)
        self.bad("graph", eli=UNKNOWN_ELI)
        self.bad("outline", eli=UNKNOWN_ELI)
        self.assertEqual(self.get("/route.js")[0], 200)

    def test_matches_cli(self):
        self.assertEqual(
            self.ok("contents", eli="DU/2010/857", label="Art. 38a"),
            json.loads(
                cli("units", "DU/2010/857", "--label", "Art. 38a").stdout,
            ),
        )

    def test_stable_ids_match_cli(self):
        from tools.explorer import Explorer
        from tools.viewer import Viewer

        units = self.ok("contents", eli="DU/2010/857")["units"]
        stable = units[2]["unit_id"]
        self.assertEqual(stable, "DU/2010/857:art-38a:2")
        page = self.ok("unit", id=stable)
        self.assertEqual(page, self.ok_cli("unit", stable))
        self.assertEqual(page["id"], units[2]["id"])
        self.assertEqual(self.ok("unit", id=units[2]["id"])["resolved_from"], None)
        self.bad("unit", id="DU/2010/857:art-38b")  # issued by release 2 only
        # Release 2 over the same route function: alias and tombstone agree with the CLI.
        viewer = Viewer(Explorer(FIXTURE["release2"]))
        for old in (units[2]["id"], units[3]["id"]):
            self.assertEqual(
                viewer.route("unit", {"id": old}),
                self.ok_cli("unit", old, release="release2"),
            )
        self.assertEqual(
            viewer.route("unit", {"id": units[3]["id"]})["status"], "removed"
        )

    def ok_cli(self, *args, release="release"):
        run = cli(*args, release=release)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_findings(self):
        from tools.explorer import Explorer

        app = Explorer(FIXTURE["release"])
        info = self.ok("info")["findings"]
        self.assertTrue(info["available"])
        self.assertFalse(info["stale"])
        self.assertGreater(info["raw_occurrences"], info["distinct_findings"])
        listed = self.ok("findings", series="D3")
        self.assertEqual(
            listed["results"], app.findings(series="D3", limit=50)["results"]
        )
        hostile = next(r for r in listed["results"] if "<img" in r["title"])
        status, headers, body = self.get(f"/api/finding?id={hostile['id']}")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertEqual(json.loads(body), app.finding(hostile["id"]))
        # The page renders imported texts only through the escaping helper.
        script = (ROOT / "web/app.js").read_text(encoding="utf-8")
        for needle in ("<h3>${e(f.title)}</h3>", "${e(f.claim)}", "${e(q.text)}"):
            self.assertIn(needle, script)
        self.assertIn("pagehead(e(f.source_refs", script)
        self.bad("finding", id="fd-0")
        self.bad("findings", type="x")
        # Free-text filter and facet counts (filters of the Znaleziska view).
        some = self.ok("findings", q=listed["results"][0]["title"].split()[0])
        self.assertGreaterEqual(some["total"], 1)
        self.assertEqual(sum(some["facets"]["series"].values()), some["total"])
        self.assertEqual(
            some, app.findings(query=listed["results"][0]["title"].split()[0], limit=50)
        )
        self.assertEqual(self.ok("findings", q="zzzz-nic")["total"], 0)

    def test_unknown_and_invalid(self):
        self.bad("unit", id=UNKNOWN_ID)
        self.bad("unit")
        self.bad("contents", eli=UNKNOWN_ELI)
        self.bad("related", eli=UNKNOWN_ELI)
        self.bad("find", q="")
        self.bad("find", q="sport", mode="semantic")
        self.bad("find", q="x" * 501)
        self.bad("contents", eli="DU/1997/483", offset="abc")
        self.bad("contents", eli="DU/1997/483", offset="-1")
        self.bad("nope")
        self.bad("judgment", id="abc")
        self.bad("notice", eli=UNKNOWN_ELI)

    @unittest.skipUnless(HAS_ARROW, "install the audit extra")
    def test_judgments(self):
        found = self.ok("judgments", q=SIGNATURE)
        self.assertEqual(found["match"], "signature")
        [hit] = found["results"]
        page = self.ok("judgment", id=hit["id"])
        self.assertEqual(page["signature"], SIGNATURE)
        self.assertEqual(page["format"], "html")
        self.assertNotRegex(page["body"], r"<[a-z/]")
        self.assertTrue(page["body"].startswith("WYROK\n\nAkapit 0"))
        self.assertEqual(page["url"], "https://www.saos.org.pl/judgments/999901")
        self.assertGreater(page["total"], 20000)
        self.assertEqual(len(page["body"]), 20000)
        rest = self.ok("judgment", id=hit["id"], offset=20000)
        self.assertEqual(len(rest["body"]), page["total"] - 20000)
        self.assertIn("<p>", self.ok("judgment", id=hit["id"], raw="1")["body"])
        self.assertEqual(self.ok("judgments", q="powództwo zapłatę")["match"], "terms")
        self.bad("judgment", id="999999")
        self.bad("judgments", q="")
        # without the C05 side index (JUDGMENTS.md): legacy order, no links routes
        self.assertFalse(self.ok("info")["judgments_index"])
        self.bad("judgment-links", id=hit["id"])

    @unittest.skipUnless(HAS_PDFTOTEXT, "pdftotext not installed")
    def test_notices(self):
        notice = self.ok("notice", eli="DU/2010/857")
        self.assertEqual(notice["notice"], NOTICE)
        self.assertIn("sporcie", notice["body"])
        hits = self.ok("notice-search", q="jednolitego sporcie")["results"]
        self.assertEqual([h["eli"] for h in hits], ["DU/2010/857"])
        self.bad("notice", eli="DU/2010/857", offset=5)


class McpTests(unittest.IsolatedAsyncioTestCase):
    """Basic MCP reads; conventions, typed IDs and read-only proofs are in test_mcp."""

    def setUp(self):
        self.log = self.enterContext(open(os.devnull, "w"))  # server request log

    async def test_tools(self):
        from tools.mcp_tools import finish, text_window, unit_row

        config = StdioServerParameters(
            command=sys.executable,
            args=[CLI, "--release", str(FIXTURE["release"]), "mcp", *FIXTURE["extra"]],
        )
        async with stdio_client(config, self.log) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            names = {"search_law", "get_article", "find_units", "list_units"}
            names |= {"get_unit", "related_acts", "act_version", "unit_references"}
            names |= {"list_findings", "get_finding", "unit_history", "act_history"}
            names |= {"get_notice", "search_notices", "list_releases", "get_coverage"}
            if HAS_ARROW:
                names |= {"search_judgments", "get_judgment"}
            self.assertLessEqual(names, {t.name for t in tools})
            for tool in tools:
                self.assertTrue(tool.annotations.readOnlyHint, tool.name)
                # only check_law_changes asks a network source (ELI feed, U06)
                self.assertEqual(
                    tool.annotations.openWorldHint,
                    tool.name == "check_law_changes",
                    tool.name,
                )

            async def call(name, **args):
                result = await s.call_tool(name, args)
                self.assertFalse(result.isError, result.content)
                return result.structuredContent

            async def error(name, **args):
                result = await s.call_tool(name, args)
                self.assertTrue(result.isError, name)
                text = result.content[0].text
                self.assertNotIn("Traceback", text)
                return text

            from tools.explorer import Explorer

            app = Explorer(FIXTURE["release"])
            found = await call("find_units", query="art. 52 kp")
            self.assertEqual(found["mode"], "address")
            [hit] = found["results"]
            self.assertEqual((hit["eli"], hit["label"]), ("DU/1974/141", "Art. 52"))
            self.assertEqual(hit["unit_id"], "DU/1974/141:art-52")
            listed = await call("list_units", eli="DU/2010/857", label="Art. 38a")
            want = app.contents("DU/2010/857", "Art. 38a")["units"]
            self.assertEqual(listed["units"], [unit_row(u) for u in want])
            stable = [u["unit_id"] for u in listed["units"]]
            self.assertEqual(stable, ["DU/2010/857:art-38a", "DU/2010/857:art-38a:2"])
            first = await call("get_unit", unit_id=stable[0], max_chars=10)
            self.assertEqual((first["body"], first["offset"]), ("Art. 38a. ", 0))
            page = await call("get_unit", unit_id=stable[1])
            want = text_window(unit_row(app.unit(stable[1], 0, 8000)), "body", 0, 8000)
            self.assertEqual(page, finish(want))
            whole = await call("list_units", eli="DU/1997/483", limit=100, offset=100)
            labels = [u["label"] for u in whole["units"]]
            self.assertEqual(labels, [f"Art. {i}" for i in range(100, 200)])
            links = await call("related_acts", eli="DU/2010/857")
            self.assertEqual(links["coverage"]["latest_notice"], NOTICE)
            state = await call("act_version", eli="DU/2010/857")
            self.assertEqual(state["category"], "later_amendments")
            refs = await call("unit_references", unit_id="DU/1997/483:art-1")
            self.assertEqual(refs["incoming"]["total"], 1)
            self.assertEqual(refs["incoming"]["links"][0]["status"], "resolved")
            await error("unit_references", unit_id="fragment:" + UNKNOWN_ID)
            court = await call("list_findings", verification_type="court_ruling")
            want = app.findings(vtype="court_ruling")["results"]
            self.assertEqual([r["finding_id"] for r in court["results"]], [r["id"] for r in want])  # fmt: skip
            fid = court["results"][0]["finding_id"]
            self.assertEqual((await call("get_finding", finding_id=fid))["claim"], app.finding(fid)["claim"])  # fmt: skip
            self.assertIn("unknown_id", await error("get_finding", finding_id="fd-" + "0" * 16))  # fmt: skip
            self.assertIn("unknown_id", await error("get_unit", unit_id="fragment:" + UNKNOWN_ID))  # fmt: skip
            self.assertIn("Unknown ELI", await error("list_units", eli=UNKNOWN_ELI))
            self.assertIn("Unknown ELI", await error("related_acts", eli=UNKNOWN_ELI))
            graph = await call("act_graph", eli="DU/2010/857", direction="out")
            graph.pop("content_notice", None)
            self.assertEqual(graph, app.graph("DU/2010/857", direction="out"))
            self.assertIn("Unknown ELI", await error("act_graph", eli=UNKNOWN_ELI))
            self.assertIn("Unknown ELI", await error("act_version", eli=UNKNOWN_ELI))
            await error("get_article", id=UNKNOWN_ID)
            await error("find_units", query="sport", mode="semantic")
            await error("get_unit", unit_id=stable[0], offset=-1)
            if HAS_ARROW:
                found = await call("search_judgments", query=SIGNATURE)
                self.assertEqual(found["match"], "signature")
                jid = found["results"][0]["judgment_id"]
                self.assertEqual(jid, "judgment:saos:999901")
                page = await call("get_judgment", judgment_id=jid, max_chars=100)
                self.assertEqual(page["signature"], SIGNATURE)
                self.assertNotRegex(page["body"], r"<[a-z/]")
                nxt = await call("get_judgment", judgment_id=jid, offset=100, max_chars=100)  # fmt: skip
                self.assertEqual(nxt["offset"], 100)
                self.assertNotEqual(nxt["body"], page["body"])
                legacy = found["results"][0]["catalog_rowid"]
                self.assertEqual((await call("get_judgment", judgment_id=legacy, max_chars=100))["body"], page["body"])  # fmt: skip
                await error("get_judgment", judgment_id=999999)
                await error("get_judgment", judgment_id=jid, max_chars=0)

    async def test_release2_alias_and_tombstone(self):
        from tools.explorer import Explorer

        old = Explorer(FIXTURE["release"]).contents("DU/2010/857")["units"]
        app = Explorer(FIXTURE["release2"])
        config = StdioServerParameters(
            command=sys.executable,
            args=[CLI, "--release", str(FIXTURE["release2"]), "mcp"],
        )
        async with stdio_client(config, self.log) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            for row in old:
                result = await s.call_tool("get_unit", {"unit_id": "fragment:" + row["id"]})  # fmt: skip
                self.assertFalse(result.isError, result.content)
                want = app.unit(row["id"], 0, 8000)
                self.assertEqual(result.structuredContent["unit_id"], want["unit_id"])
                self.assertEqual(result.structuredContent.get("body"), want.get("body"))
            tomb = await s.call_tool("get_unit", {"unit_id": old[3]["unit_id"]})
            self.assertEqual(tomb.structuredContent["status"], "removed")
            self.assertEqual(tomb.structuredContent["removed_in_release"], "release2")


if __name__ == "__main__":
    unittest.main()
