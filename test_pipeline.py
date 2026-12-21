"""Repeatable release pipeline (B06, tools/pipeline.py, SYNC.md).

Offline: a fake ELI server stands in for downloads (tools.sync.download, tools.sync.refresh,
tools.notices.download), generated PDFs go through the real pdftotext, a word-level
tokenizer replaces the Qwen tokenizer and a fake embedder replaces the GPU model.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import quote

from tools import pipeline as pl

ROOT = Path(__file__).resolve().parent
HAS_PDFTOTEXT = bool(shutil.which("pdftotext"))
try:
    import numpy  # noqa: F401
    from tokenizers import Tokenizer, models, pre_tokenizers

    HAS_SEMANTIC = True
except ImportError:
    HAS_SEMANTIC = False
YEAR = 1920
NOTICE = "DU/1920/9"


def pdf(pages):
    """Multi-page PDF with one text line per list item (Latin-1 only, § allowed)."""

    def literal(text):
        out = []
        for ch in text:
            if ch in "\\()":
                out.append("\\" + ch)
            elif ord(ch) > 126:
                out.append(f"\\{ord(ch.encode('latin-1')):03o}")
            else:
                out.append(ch)
        return "(" + "".join(out) + ")"

    n = len(pages)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [%s] /Count %d >>"
        % (" ".join(f"{3 + 2 * i} 0 R" for i in range(n)).encode(), n),
    ]
    font = 3 + 2 * n
    for i, lines in enumerate(pages):
        stream = (
            "BT /F1 10 Tf 14 TL 40 760 Td "
            + " ".join(literal(line) + " Tj T*" for line in lines)
            + " ET"
        ).encode("latin-1")
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents %d 0 R"
            b" /Resources << /Font << /F1 %d 0 R >> >> >>" % (4 + 2 * i, font)
        )
        objects.append(
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
        )
    objects.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    out = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return out


SPORT = [
    ["Ustawa z dnia 1 marca 1919 r. o sporcie"],
    [
        "Art. 1. Sport jest dziedzina zycia spolecznego i obejmuje rywalizacje.",
        "Art. 2. Zawodnik korzysta z ochrony prawnej przewidzianej dla sedziow.",
    ],
    ["Art. 3. Ustawa wchodzi w zycie z dniem ogloszenia w dzienniku."],
]
SPORT2 = [
    SPORT[0],
    [
        SPORT[1][0],
        "Art. 2. Zawodnik i trener korzystaja z ochrony prawnej przewidzianej dla sedziow.",
    ],
    [SPORT[2][0], "Art. 4. Klub sportowy prowadzi rejestr zawodnikow i trenerow."],
]
ACTS = {
    "DU/1919/1": {
        "type": "Ustawa",
        "title": "Ustawa z dnia 1 marca 1919 r. o sporcie",
        "kind": "U",
        "change": "1920-01-01",
        "pages": SPORT,
        "refs": {},
    },
    "DU/1920/2": {
        "type": "Rozporządzenie",
        "title": "Rozporządzenie Ministra Sportu z dnia 2 lutego 1920 r. w sprawie licencji trenera",
        "kind": "O",
        "change": "1920-06-01",
        "pages": [
            [
                "Na podstawie art. 2 ustawy z dnia 1 marca 1919 r. o sporcie zarzadza sie:",
                "§ 1. Trener posiada licencje wydana przez zwiazek sportowy.",
                "§ 2. Rozporzadzenie wchodzi w zycie po uplywie 14 dni.",
            ]
        ],
        "refs": {
            "Akty zmieniające": [{"id": "DU/1920/7", "date": "1920-05-01"}],
            "Inf. o tekście jednolitym": [{"id": NOTICE}],
            "Podstawa prawna z art.": [{"id": "DU/1919/1", "art": "art. 2"}],
        },
    },
    "DU/1920/3": {
        "type": "Ustawa",
        "title": "Ustawa z dnia 3 marca 1920 r. o klubach",
        "kind": "U",
        "change": "1920-03-10",
        "pages": [
            [
                "Art. 1. Klub dziala zgodnie z art. 1 ustawy o sporcie.",
                "Art. 2. Statut klubu okresla zasady czlonkostwa.",
            ]
        ],
        "refs": {"Odesłania": [{"id": "DU/1919/1", "art": "art. 1"}]},
    },
}
NODES = {
    "DU/1920/7": {
        "type": "Rozporządzenie",
        "status": "uchylony",
        "title": "Rozporządzenie zmieniające rozporządzenie w sprawie licencji trenera",
        "promulgation": "1920-05-01",
    },
    NOTICE: {
        "type": "Obwieszczenie",
        "status": "akt jednorazowy",
        "title": "Obwieszczenie w sprawie jednolitego tekstu rozporządzenia o licencji trenera",
        "promulgation": "1920-08-01",
        "announcementDate": "1920-07-20",
    },
}
NOTICE_PAGES = [
    [
        "Obwieszczenie Ministra Sportu w sprawie jednolitego tekstu rozporzadzenia",
        "Zalacznik do obwieszczenia",
        "§ 1. Trener posiada licencje wydana przez zwiazek sportowy.",
    ]
]


def changed_acts():
    acts = json.loads(json.dumps(ACTS))
    acts["DU/1919/1"].update(change="1920-12-01", pages=SPORT2)
    return acts


class FakeEli:
    """ELI API double: annual lists, act details, act PDFs and notice PDFs."""

    def __init__(self, acts=ACTS, fail=None):
        self.acts, self.fail, self.calls = acts, fail, []

    def file_name(self, eli):
        return eli.replace("/", "-") + "-" + self.acts[eli]["kind"] + ".pdf"

    def payload(self, endpoint):
        if endpoint == NOTICE + "/text.pdf":
            return pdf(NOTICE_PAGES)
        for eli, act in self.acts.items():
            if endpoint == eli:
                return json.dumps(
                    {
                        "ELI": eli,
                        "texts": [
                            {"type": act["kind"], "fileName": self.file_name(eli)}
                        ],
                        "references": act["refs"],
                        "entryIntoForce": eli.split("/")[1] + "-03-15",
                        "inForce": "IN_FORCE",
                    }
                ).encode()
            if endpoint == f"{eli}/text/{act['kind']}/" + quote(
                self.file_name(eli), safe=""
            ):
                return pdf(act["pages"])
        raise HTTPError(endpoint, 404, "Not Found", {}, None)

    def download(self, endpoint):
        self.calls.append(endpoint)
        if self.fail:
            got = self.fail(endpoint)
            if isinstance(got, BaseException):
                raise got
            if got is not None:
                return got
        return self.payload(endpoint)

    def annual(self, year):
        items = []
        for eli, act in self.acts.items():
            if int(eli.split("/")[1]) == year:
                items.append(
                    {
                        "ELI": eli,
                        "year": year,
                        "pos": int(eli.split("/")[2]),
                        "type": act["type"],
                        "status": "obowiązujący",
                        "title": act["title"],
                        "promulgation": f"{year}-02-10",
                        "announcementDate": f"{year}-02-01",
                        "changeDate": act["change"],
                    }
                )
        for eli, node in NODES.items():
            if int(eli.split("/")[1]) == year:
                items.append({"ELI": eli, "year": year, **node})
        return {"count": len(items), "items": items}

    def refresh(self, output, year):
        output.mkdir(parents=True, exist_ok=True)
        for y in range(year, 1917, -1):
            path = output / f"{y}.json"
            if path.exists():
                continue
            self.calls.append(f"list/{y}")
            path.write_bytes(json.dumps(self.annual(y)).encode())

    @contextlib.contextmanager
    def serve(self):
        with (
            patch("tools.sync.download", side_effect=self.download),
            patch("tools.notices.download", side_effect=self.download),
            patch("tools.sync.refresh", side_effect=self.refresh),
        ):
            yield self


def write_tokenizer(path):
    vocab = {"[UNK]": 0}
    tok = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tok.save(str(path))
    return path


def snapshot(root):
    """(size, mtime, inode, SHA-256) of every file under root."""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(root))] = (
                st.st_size,
                st.st_mtime_ns,
                st.st_ino,
                hashlib.sha256(p.read_bytes()).hexdigest(),
            )
    return out


BOOKKEEPING = {f"{pl.STATE_DIR}/{n}" for n in ("state.json", "hashes.json", "lock")}


def artefacts(root):
    """Snapshot without the pipeline's own bookkeeping (state, hash cache, lock)."""
    return {k: v for k, v in snapshot(root).items() if k not in BOOKKEEPING}


FIX = {}


def setUpModule():
    if not (HAS_PDFTOTEXT and HAS_SEMANTIC):
        return
    tmp = tempfile.TemporaryDirectory()
    work = Path(tmp.name)
    FIX.update(tmp=tmp, work=work, tok=write_tokenizer(work / "tok.json"))
    FIX["releases"] = work / "releases"
    FIX["marker"] = FIX["releases"] / "ACTIVE"
    FIX["r1"] = FIX["releases"] / "r1"
    server = FakeEli()
    with quiet(), server.serve():
        FIX["state1"] = pl.build(config("r1", year=YEAR))
    FIX["r1_calls"] = list(server.calls)
    FIX["r1_files"] = artefacts(FIX["r1"])


def tearDownModule():
    if FIX:
        FIX["tmp"].cleanup()


@contextlib.contextmanager
def quiet():
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        yield


def config(name, **kw):
    kw.setdefault("tokenizer", FIX["tok"])
    kw.setdefault("marker", FIX["work"] / "unused" / "ACTIVE")
    kw.setdefault("as_of", pl.date(2026, 12, 15))
    return pl.Config(out=FIX["releases"] / name, **kw)


def ids(root):
    from tools.units import ro

    with contextlib.closing(ro(root / "identity.sqlite")) as db:
        release = db.execute("SELECT value FROM meta WHERE key='release'").fetchone()[0]
        return {
            (eli, label): uid
            for uid, eli, label in db.execute(
                """SELECT ur.unit_id,u.eli,ur.label FROM unit_revisions ur JOIN units u USING(unit_id)
                JOIN release_revisions rr ON rr.revision_id=ur.revision_id AND rr.release=?""",
                (release,),
            )
        }


@unittest.skipUnless(
    HAS_PDFTOTEXT and HAS_SEMANTIC, "needs pdftotext, numpy, tokenizers"
)
class PipelineTests(unittest.TestCase):
    def tearDown(self):
        # Every test builds next to r1 and must leave it byte for byte intact.
        self.assertEqual(artefacts(FIX["r1"]), FIX["r1_files"])

    def build(self, name, server=None, **kw):
        with quiet():
            if server is None:
                return pl.build(config(name, **kw))
            with server.serve():
                return pl.build(config(name, **kw))

    def test_full_build(self):
        state = FIX["state1"]
        self.assertEqual(state["status"], "verified")
        expected = [n for n in pl.NAMES if n != "vectors"]
        self.assertEqual(list(state["last_run"]["steps"]), expected)
        self.assertEqual(set(state["last_run"]["steps"].values()), {"ran"})
        r1 = FIX["r1"]
        for f in pl.DATABASES:
            self.assertTrue((r1 / f).is_file(), f)
        verify = json.loads((r1 / "pipeline/verify.json").read_text())
        self.assertTrue(verify["ok"], verify["problems"])
        self.assertIn("units:concatenation", verify["checks"])
        self.assertIn("smoke:explorer", verify["checks"])
        self.assertEqual(state["last_run"]["blocked_network_attempts"], [])
        # Only the ELI endpoints were requested: lists, details, PDFs, the notice.
        self.assertIn(NOTICE + "/text.pdf", FIX["r1_calls"])
        self.assertEqual(sum(c.startswith("list/") for c in FIX["r1_calls"]), 3)
        diff = json.loads((r1 / "pipeline/diff.json").read_text())
        self.assertTrue(diff["content_changes"])
        self.assertEqual(diff["acts"]["added"]["count"], 3)
        self.assertIn("Akty:", (r1 / "pipeline/diff.txt").read_text())

    def test_rerun_without_changes_is_a_no_op(self):
        server = FakeEli(fail=lambda e: AssertionError(f"unexpected download {e}"))
        state = self.build("r1", server, year=YEAR)
        self.assertEqual(set(state["last_run"]["steps"].values()), {"skipped"})
        self.assertEqual(server.calls, [])
        self.assertEqual(state["status"], "verified")
        # tearDown: no artefact rewritten (same size, mtime, inode, SHA-256)

    def test_second_release_without_changes(self):
        server = FakeEli()
        state = self.build("same", server, year=YEAR, previous=FIX["r1"])
        r1, r2 = FIX["r1"], FIX["releases"] / "same"
        self.assertEqual(state["status"], "verified")
        # New annual lists only; details and PDFs come from the previous release.
        self.assertTrue(all(c.startswith("list/") for c in server.calls), server.calls)
        runs = state["last_run"]["steps"]
        for step in ("snapshot", "units", "relations", "notice_index", "versions"):
            self.assertEqual(runs[step], "adopted", step)
        for rel in (
            "acts.sqlite",
            "units.sqlite",
            "lookup.sqlite",
            "cache/pdf/DU-1919-1-U.pdf",
            "texts/DU-1919-1.txt",
            "notices/pdf/DU-1920-9.pdf",
        ):
            self.assertTrue(os.path.samefile(r1 / rel, r2 / rel), rel)
        diff = json.loads((r2 / "pipeline/diff.json").read_text())
        self.assertFalse(diff["content_changes"], diff)
        self.assertEqual(diff["units"]["acts_same_revision"], 3)
        self.assertEqual(ids(r1), ids(r2))
        # diff command prints the same summary
        run = subprocess.run(
            [
                sys.executable,
                str(ROOT / "lexscope.py"),
                "release",
                "diff",
                str(r1),
                str(r2),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("Zmiany treści: brak", run.stdout)

    def test_changed_act(self):
        server = FakeEli(changed_acts())
        state = self.build("changed", server, year=YEAR, previous=FIX["r1"])
        r1, r3 = FIX["r1"], FIX["releases"] / "changed"
        self.assertEqual(state["status"], "verified")
        fetched = [c for c in server.calls if not c.startswith("list/")]
        self.assertEqual(fetched, ["DU/1919/1", "DU/1919/1/text/U/DU-1919-1-U.pdf"])
        for rel in (
            "cache/pdf/DU-1920-3-U.pdf",
            "texts/DU-1920-3.txt",
            "cache/eli/act/DU/1920/3.json",
        ):
            self.assertTrue(os.path.samefile(r1 / rel, r3 / rel), rel)
        self.assertFalse(
            os.path.samefile(r1 / "texts/DU-1919-1.txt", r3 / "texts/DU-1919-1.txt")
        )
        diff = json.loads((r3 / "pipeline/diff.json").read_text())
        self.assertTrue(diff["content_changes"])
        self.assertEqual(diff["acts"]["changed_text"]["sample"], ["DU/1919/1"])
        self.assertEqual(diff["acts"]["added"]["count"], 0)
        units = diff["units"]
        self.assertEqual(units["acts_same_revision"], 2)
        self.assertEqual(units["acts_changed_revision"]["sample"], ["DU/1919/1"])
        self.assertEqual(units["units_in_changed_acts_by_match"].get("new"), 1)
        self.assertEqual(units["units_in_changed_acts_by_match"].get("amended"), 1)
        self.assertEqual(units["units_retired"], 0)
        before, after = ids(r1), ids(r3)
        for key in (
            ("DU/1919/1", "Art. 1"),
            ("DU/1919/1", "Art. 2"),
            ("DU/1920/3", "Art. 1"),
        ):
            self.assertEqual(before[key], after[key], key)
        self.assertNotIn(("DU/1919/1", "Art. 4"), before)
        self.assertIn(("DU/1919/1", "Art. 4"), after)

    def test_download_failures_keep_active_release_and_resume(self):
        FIX["marker"].parent.mkdir(parents=True, exist_ok=True)
        with quiet():
            pl.promote(FIX["r1"], FIX["marker"])
        marker = FIX["marker"].read_bytes()
        pdf_url = "DU/1919/1/text/U/DU-1919-1-U.pdf"
        good = pdf(SPORT2)
        faults = [
            HTTPError(pdf_url, 500, "Internal Server Error", {}, None),
            TimeoutError("timed out"),
            good[: len(good) // 2],  # truncated: no %%EOF
        ]
        seen = []
        for fault in faults:
            server = FakeEli(
                changed_acts(), fail=lambda e, f=fault: f if e == pdf_url else None
            )
            with self.assertRaises(pl.PipelineError):
                self.build(
                    "broken",
                    server,
                    year=YEAR,
                    previous=FIX["r1"],
                    marker=FIX["marker"],
                )
            seen.append(list(server.calls))
            state = pl.load_state(FIX["releases"] / "broken")
            self.assertEqual(state["status"], "failed")
            self.assertEqual(state["steps"]["refresh"]["status"], "failed")
            self.assertNotIn("snapshot", state["steps"])
            self.assertEqual(FIX["marker"].read_bytes(), marker)
            self.assertEqual(pl.active(FIX["marker"]), FIX["r1"].resolve())
        # The detail record was saved before the first fault and is never fetched again.
        self.assertIn("DU/1919/1", seen[0])
        self.assertNotIn("DU/1919/1", seen[1] + seen[2])
        self.assertFalse(any(c.startswith("list/") for c in seen[1] + seen[2]))
        server = FakeEli(changed_acts())
        state = self.build(
            "broken", server, year=YEAR, previous=FIX["r1"], marker=FIX["marker"]
        )
        self.assertEqual(server.calls, [pdf_url])
        self.assertEqual(state["status"], "verified")
        self.assertEqual(FIX["marker"].read_bytes(), marker)

    def test_crash_between_steps_and_resume(self):
        out = FIX["releases"] / "crash"
        command = [
            sys.executable, "-m", "tools.pipeline", "build", "--out", str(out),
            "--previous", str(FIX["r1"]), "--offline", "--tokenizer", str(FIX["tok"]),
            "--as-of", "2026-12-15", "--marker", str(FIX["marker"]),
        ]  # fmt: skip
        env = {**os.environ, pl.KILL_AFTER: "units"}
        run = subprocess.run(
            command, cwd=ROOT, env=env, capture_output=True, text=True, check=False
        )
        self.assertEqual(run.returncode, -9, run.stderr[-2000:])
        state = pl.load_state(out)
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["steps"]["units"]["status"], "done")
        self.assertNotIn("relations", state["steps"])
        run = subprocess.run(
            command, cwd=ROOT, capture_output=True, text=True, check=False
        )
        self.assertEqual(run.returncode, 0, run.stderr[-2000:])
        state = pl.load_state(out)
        runs = state["last_run"]["steps"]
        for step in ("refresh", "prepare", "snapshot", "units"):
            self.assertEqual(runs[step], "skipped", step)
        self.assertEqual(runs["references"], "ran")
        self.assertEqual(state["status"], "verified")
        diff = json.loads((out / "pipeline/diff.json").read_text())
        self.assertFalse(diff["content_changes"])

    def test_concurrent_build_is_refused(self):
        out = FIX["releases"] / "locked"
        (out / pl.STATE_DIR).mkdir(parents=True)
        with (
            pl.Lock(out / pl.STATE_DIR / "lock", "test holder"),
            self.assertRaisesRegex(pl.PipelineError, "locked by a running process"),
        ):
            self.build("locked", previous=FIX["r1"], offline=True)
        # A lock file left behind by a dead process is stale and taken over.
        (out / pl.STATE_DIR / "lock").write_text('{"pid": 999999999}')
        state = self.build("locked", previous=FIX["r1"], offline=True)
        self.assertEqual(state["status"], "verified")

    def test_stale_lock_notice_goes_to_stderr(self):
        """sync, setup and package commands with --json keep one JSON object on stdout
        when they take over the lock of a killed run (U10)."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".lock"
            path.write_text('{"pid": 999999999}')
            out, err = io.StringIO(), io.StringIO()
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
                pl.Lock(path, "test"),
            ):
                pass
        self.assertEqual(out.getvalue(), "")
        self.assertIn("taking over stale lock", err.getvalue())

    def test_refuses_to_write_into_other_releases(self):
        with self.assertRaisesRegex(pl.PipelineError, "--previous"):
            self.build("r1", previous=FIX["r1"], offline=True)
        legacy = FIX["releases"] / "legacy"
        legacy.mkdir()
        (legacy / "acts.sqlite").write_bytes(b"")
        with self.assertRaisesRegex(pl.PipelineError, "not created by the pipeline"):
            self.build("legacy", previous=FIX["r1"], offline=True)
        self.assertEqual((legacy / "acts.sqlite").read_bytes(), b"")

    def test_verification_failure_blocks_promotion(self):
        out = FIX["releases"] / "tampered"
        self.build("tampered", previous=FIX["r1"], offline=True)
        marker = FIX["marker"]
        before = marker.read_bytes() if marker.exists() else None
        # Replace lookup.sqlite after verification with one built for other files.
        bad = out / "lookup.tmp"
        shutil.copy(out / "lookup.sqlite", bad)
        import sqlite3

        with contextlib.closing(sqlite3.connect(bad)) as db:
            db.execute("UPDATE metadata SET units='0'")
            db.commit()
        bad.replace(out / "lookup.sqlite")
        with self.assertRaisesRegex(pl.PipelineError, "changed after verification"):
            pl.promote(out, marker)
        with quiet(), self.assertRaisesRegex(pl.PipelineError, "lookup:units"):
            pl.build(
                config(
                    "tampered",
                    previous=FIX["r1"],
                    offline=True,
                    steps=("verify",),
                    force=("verify",),
                )
            )
        self.assertEqual(pl.load_state(out)["status"], "failed")
        with self.assertRaisesRegex(pl.PipelineError, "not verified"):
            pl.promote(out, marker)
        self.assertEqual(marker.read_bytes() if marker.exists() else None, before)

    def test_promote_and_rollback(self):
        marker = FIX["work"] / "m" / "ACTIVE"
        marker.parent.mkdir()
        self.build("next", previous=FIX["r1"], offline=True)
        with quiet():
            pl.promote(FIX["r1"], marker)
            pl.promote(FIX["releases"] / "next", marker)
        self.assertEqual(pl.active(marker), (FIX["releases"] / "next").resolve())
        self.assertEqual(marker.read_text().strip(), "../releases/next")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            pl.rollback(marker)
        # package rollback --json prints its JSON on stdout: notes go to stderr (U10)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("active release", err.getvalue())
        self.assertEqual(pl.active(marker), FIX["r1"].resolve())
        log = [
            json.loads(x)
            for x in (marker.parent / "ACTIVE.log").read_text().splitlines()
        ]
        self.assertEqual([e["action"] for e in log], ["promote", "promote", "rollback"])
        self.assertEqual(
            sorted(p.name for p in marker.parent.iterdir()),
            [".ACTIVE.lock", "ACTIVE", "ACTIVE.log"],
        )
        # The CLI takes the marker as default release; --release still wins.
        env = {**os.environ, "LEXSCOPE_ACTIVE": str(marker)}
        for extra in ([], ["--release", str(FIX["releases"] / "next")]):
            run = subprocess.run(
                [sys.executable, str(ROOT / "lexscope.py"), *extra, "units", "DU/1919/1"],
                capture_output=True, text=True, env=env, check=False,
            )  # fmt: skip
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(len(json.loads(run.stdout)["units"]), 4)
        run = subprocess.run(
            [sys.executable, str(ROOT / "lexscope.py"), "release", "active", "--marker", str(marker)],
            capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.assertEqual(json.loads(run.stdout)["active"], str(FIX["r1"].resolve()))

    def test_offline_makes_no_network_attempt_and_no_paid_calls(self):
        calls = []

        def record(*args, **kwargs):
            calls.append(args)
            raise AssertionError("network")

        env = {"SUBQ_AI_API_KEY": "test-key", "OPENROUTER_API_KEY": "test-key"}
        server = FakeEli(fail=lambda e: AssertionError(f"download {e}"))
        with (
            patch.dict(os.environ, env),
            patch("socket.getaddrinfo", side_effect=record),
            patch("socket.socket.connect", side_effect=record),
        ):
            state = self.build("offline", server, previous=FIX["r1"], offline=True)
        self.assertEqual(state["status"], "verified")
        self.assertEqual(calls, [])
        self.assertEqual(server.calls, [])
        self.assertEqual(state["params"]["network"], [])
        self.assertEqual(state["params"]["paid_services"], "none")
        self.assertNotIn("tools.eval_control_build", sys.modules)
        self.assertEqual(pl.PAID_STEPS, ())

    def test_network_guard(self):
        with pl.network_policy(frozenset()):
            with self.assertRaises(pl.NetworkBlocked):
                socket.getaddrinfo("eli.gov.pl", 443)
            with self.assertRaises(pl.NetworkBlocked):
                socket.create_connection(("127.0.0.2", 9))
        fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 443))]
        with (
            patch("socket.getaddrinfo", return_value=fake),
            pl.network_policy(pl.ELI_HOSTS),
        ):
            self.assertEqual(socket.getaddrinfo("eli.gov.pl", 443), fake)
            for host in (
                "api.subq.ai",
                "openrouter.ai",
                "api.openai.com",
                "huggingface.co",
            ):
                with self.assertRaises(pl.NetworkBlocked):
                    socket.getaddrinfo(host, 443)
            from urllib.request import urlopen

            with self.assertRaises(pl.NetworkBlocked):  # not URLError: no retries
                urlopen("https://api.subq.ai/v1/chat", timeout=1)
        self.assertIsNot(socket.getaddrinfo, None)

    def test_vectors_reuse_without_gpu(self):
        from test_vecstore import FakeEmbedder, fake_manifest
        from test_vecstore import write_tokenizer as vec_tokenizer

        tok = vec_tokenizer(FIX["work"] / "vec-tok.json")
        common = {
            "with_vectors": True,
            "vector_manifest": fake_manifest(),
            "vector_tokenizer": tok,
        }
        emb = FakeEmbedder()
        state = self.build("v1", previous=FIX["r1"], offline=True, embed=emb, **common)
        first = state["steps"]["vectors"]["result"]
        self.assertGreater(first["embedded"], 0)
        self.assertTrue(state["steps"]["verify"]["status"] == "done")
        # Same units and titles: the whole index is reused without any embedder.
        state = self.build(
            "v2", previous=FIX["releases"] / "v1", offline=True, **common
        )
        self.assertEqual(state["steps"]["vectors"]["result"]["embedded"], 0)
        self.assertEqual(state["status"], "verified")
        # A changed act needs new embeddings: a clear instruction instead of a GPU call.
        with self.assertRaisesRegex(pl.PipelineError, "need new embeddings"):
            self.build(
                "v3",
                FakeEli(changed_acts()),
                year=YEAR,
                previous=FIX["releases"] / "v2",
                **common,
            )
        state = self.build(
            "v3",
            FakeEli(changed_acts()),
            year=YEAR,
            previous=FIX["releases"] / "v2",
            embed=FakeEmbedder(),
            **common,
        )
        result = state["steps"]["vectors"]["result"]
        self.assertGreater(result["reused"], 0)
        self.assertGreater(result["embedded"], 0)
        self.assertLess(result["embedded"], first["embedded"])
        runs = state["last_run"]["steps"]
        self.assertEqual(runs["refresh"], "skipped")


if __name__ == "__main__":
    unittest.main()
