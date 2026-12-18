"""S09, experimental JuDDGES download, on mocks only.

Synthetic Parquet parts with invented courts, signatures and texts, served by a local
HTTP server on 127.0.0.1 (ephemeral port, stopped in tearDown) that mimics the Hugging
Face resolve endpoint (redirect hop, Range, X-Repo-Commit, X-Linked-Etag). The pinned
manifest is built from these files; the real one (tools/juddges_hf.json) is only read for
its shape. No request leaves the machine: a guard fails any non-loopback socket.
"""

import errno
import hashlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from unittest import mock

from test_judgment_sources import NoNetworkGuard
from tools import juddges_hf as hf
from tools import judgment_sources as js
from tools.judgments_update import search_segment

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:  # pragma: no cover - the audit extra is missing
    pa = pq = None

ROOT = Path(__file__).resolve().parent
SID = "juddges-pl-nsa"
REV = "f" * 40
REPO = "Fikcja/pl-nsa"


def rows(ids):
    """The real pl-nsa column names and types (datasets-server /info), invented values."""
    import datetime
    from zoneinfo import ZoneInfo

    waw = ZoneInfo("Europe/Warsaw")
    return [
        {
            "country": "Poland",
            "court_type": "administrative court",
            "source": "nsa",
            "judgment_id": f"/doc/FIKC{i:04d}",
            "docket_number": f"II SA/Zm {i}/24",
            "judgment_type": "Wyrok WSA w Zmyślonowie",
            "judgment_date": datetime.datetime(2020 + i % 5, 3, 1, tzinfo=waw),
            "court_name": "Wojewódzki Sąd Administracyjny w Zmyślonowie",
            "sentence": f"Fikcyjna sentencja {i}",
            "reasons_for_judgment": f"Fikcyjne uzasadnienie {i}",
            "full_text": f"Fikcyjny wyrok numer {i} o podatku od nieruchomości",
        }
        for i in ids
    ]


def write_part(path, data):
    table = pa.Table.from_pylist(data)
    table = table.cast(
        table.schema.set(
            table.schema.get_field_index("judgment_date"),
            pa.field("judgment_date", pa.timestamp("ms", tz="Europe/Warsaw")),
        )
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, row_group_size=4)
    return path


class FakeHub:
    """resolve/<rev>/<path> -> 302 to /cdn/<path> -> bytes, with Range and faults."""

    def __init__(self, files):
        self.files = files  # path -> bytes
        self.log = []  # (url path, Range header)
        self.cut = {}  # path -> bytes to send before closing (once per entry)
        self.corrupt = set()
        self.wrong_etag = set()
        self.redirect_to = None
        hub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                hub.log.append((self.path, self.headers.get("Range")))
                ua = self.headers.get("User-Agent", "")
                assert ua == hf.USER_AGENT, ua
                assert (
                    "Cookie" not in self.headers and "Authorization" not in self.headers
                )
                prefix = f"/datasets/{REPO}/resolve/{REV}/"
                if self.path.startswith(prefix):
                    rel = self.path[len(prefix) :]
                    body = hub.files.get(rel)
                    if body is None:
                        return self.reply(404, b"")
                    sha = hashlib.sha256(body).hexdigest()
                    if rel in hub.wrong_etag:
                        sha = "0" * 64
                    self.send_response(302)
                    self.send_header("Location", hub.redirect_to or f"/cdn/{rel}")
                    self.send_header("X-Repo-Commit", REV)
                    self.send_header("X-Linked-Etag", f'"{sha}"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                if self.path.startswith("/cdn/"):
                    rel = self.path[len("/cdn/") :]
                    body = hub.files[rel]
                    if rel in hub.corrupt:
                        body = body[:-1] + bytes([body[-1] ^ 0xFF])
                    start = 0
                    rng = self.headers.get("Range")
                    if rng:
                        start = int(rng.split("=")[1].split("-")[0])
                    chunk = body[start:]
                    self.send_response(206 if rng else 200)
                    if rng:
                        self.send_header(
                            "Content-Range",
                            f"bytes {start}-{len(body) - 1}/{len(body)}",
                        )
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    if rel in hub.cut:
                        n = hub.cut.pop(rel)
                        self.wfile.write(chunk[:n])
                        self.wfile.flush()
                        self.close_connection = True
                        return None
                    self.wfile.write(chunk)
                    return None
                return self.reply(404, b"")

            def reply(self, code, body):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def cdn(self):
        return [(p, r) for p, r in self.log if p.startswith("/cdn/")]


class Disk:
    def __init__(self, free):
        self.free = free

    def __call__(self, _path):
        return shutil._ntuple_diskusage(10**12, 10**12 - self.free, self.free)


@unittest.skipIf(pq is None, "pyarrow (extra audit) is not installed")
class Base(unittest.TestCase):
    PARTS: ClassVar = {
        "data/data_0.parquet": range(1, 6),
        "data/data_1.parquet": range(6, 11),
    }

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.target = self.tmp / "orzeczenia użytkownika"
        src = self.tmp / "serwer"
        files, entries = {}, []
        for rel, ids in self.PARTS.items():
            body = write_part(src / rel, rows(ids)).read_bytes()
            files[rel] = body
            entries.append(
                {
                    "path": rel,
                    "size": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                }
            )
        real = hf.load_manifest()["datasets"][SID]
        self.manifest = {
            "datasets": {SID: {**real, "repo": REPO, "revision": REV, "files": entries}}
        }
        self.hub = FakeHub(files)
        self.addCleanup(self.hub.stop)
        self.sleeps = []
        self.guard = self.enterContext(NoNetworkGuard())

    def run_dl(self, **kw):
        kw.setdefault("accept_unverified_terms", SID)
        kw.setdefault("interactive", False)
        kw.setdefault("disk_usage", Disk(10**12))
        return hf.run(
            SID,
            self.target,
            base_url=self.hub.url,
            manifest=self.manifest,
            sleep=self.sleeps.append,
            **kw,
        )

    def ids(self):
        with sqlite3.connect(self.target / SID / "segment.sqlite") as db:
            return sorted(r[0] for r in db.execute("SELECT source_id FROM documents"))

    def parts_dir(self):
        return self.target / SID / "download" / REV


class ManifestTests(unittest.TestCase):
    def test_real_manifest_is_pinned_with_checksums_and_metadata_record(self):
        ds = hf.load_manifest()["datasets"][SID]
        self.assertEqual(ds["repo"], "JuDDGES/pl-nsa")
        self.assertRegex(ds["revision"], r"^[0-9a-f]{40}$")
        self.assertEqual(len(ds["files"]), 46)
        for f in ds["files"]:
            self.assertRegex(f["sha256"], r"^[0-9a-f]{64}$")
            self.assertGreater(f["size"], 0)
            self.assertRegex(f["path"], r"^data/data_\d+\.parquet$")
        self.assertEqual(len({f["path"] for f in ds["files"]}), 46)
        self.assertEqual(ds["licence"], "CC BY 4.0")
        self.assertEqual(ds["verified"]["date"], "2026-12-17")
        reg = js.load_registry()["sources"][SID]
        self.assertTrue(set(reg["columns"]) <= set(ds["columns_seen"]))
        self.assertEqual(reg["columns"], ds["columns_required"])
        self.assertFalse(reg["download"]["automatic"])
        self.assertTrue(hf.load_manifest()["experimental"])

    def test_only_loopback_may_replace_the_hub_and_redirects_stay_on_hf(self):
        with self.assertRaises(js.Refused):
            hf.Download(SID, "/nonexistent", base_url="https://example.org")
        ok = hf._allowed
        self.assertTrue(ok("https://huggingface.co/x", False))
        self.assertTrue(ok("https://us.aws.cdn.hf.co/xet-bridge-us/x", False))
        self.assertFalse(ok("http://huggingface.co/x", False))
        self.assertFalse(ok("https://huggingface.co.evil.example/x", False))
        self.assertFalse(ok("http://127.0.0.1:9/x", False))
        self.assertTrue(ok("http://127.0.0.1:9/x", True))

    def test_setup_never_downloads(self):
        status, items = js.setup_view([SID], "/nonexistent-target")
        self.assertEqual(status, "experimental")
        self.assertNotIn("--download", items[0]["command"])
        self.assertIn("--plan", items[0]["command"])


class DryRunTests(Base):
    def test_dry_run_discloses_everything_and_changes_nothing(self):
        res, code = self.run_dl(dry_run=True, accept_unverified_terms=None)
        self.assertEqual(code, "ok")
        self.assertFalse(res["changes"])
        dl = res["disclosure"]["download"]
        self.assertEqual(dl["revision"], REV)
        self.assertEqual(dl["licence"], "CC BY 4.0")
        self.assertTrue(dl["terms"] and dl["limitations"])
        self.assertEqual(dl["parts"], 2)
        self.assertEqual(dl["bytes"], sum(len(b) for b in self.hub.files.values()))
        disk = dl["disk"]
        self.assertEqual(
            disk["expected_bytes"],
            disk["parts_peak_bytes"] + disk["segment_estimate_bytes"],
        )
        self.assertTrue(res["disclosure"]["experimental"])
        self.assertFalse(res["disclosure"]["opt_in"]["given"])
        text = hf.disclosure_text(res["disclosure"])
        for needle in ("rewizja " + REV, "Licencja", "Warunki", "Ograniczenia źródła",
                       "Części Parquet: 2", "Miejsce", "EKSPERYMENTALNE"):  # fmt: skip
            self.assertIn(needle, text)
        self.assertFalse(self.target.exists())
        self.assertEqual(self.hub.log, [])

    def test_refusals_before_any_request(self):
        with self.assertRaisesRegex(js.Refused, "eksperymentalne"):
            self.run_dl(accept_unverified_terms=None)
        with self.assertRaisesRegex(js.Refused, "Za mało miejsca"):
            self.run_dl(disk_usage=Disk(1000))
        with self.assertRaisesRegex(js.Refused, "anulowane"):
            self.run_dl(interactive=True, ask=lambda _p: "nie")
        self.assertFalse(self.target.exists())
        self.assertEqual(self.hub.log, [])

    def test_closed_stdin_is_not_a_terminal(self):
        # S12: `exec 0<&-` leaves sys.stdin None; the default must not crash
        with mock.patch.object(sys, "stdin", None):
            res, code = self.run_dl(interactive=None, limit=1)
        self.assertEqual(code, "ok", res)

    def test_interactive_confirmation_and_non_interactive(self):
        asked = []
        res, code = self.run_dl(
            interactive=True, ask=lambda p: asked.append(p) or "tak", limit=1
        )
        self.assertEqual(code, "ok")
        self.assertIn("2 części", asked[0])
        res, code = self.run_dl(
            interactive=True, non_interactive=True, ask=lambda _p: 1 / 0
        )
        self.assertTrue(res["complete"])


class DownloadTests(Base):
    def test_streams_parts_verifies_imports_and_deletes_them(self):
        seen = []
        res, code = self.run_dl(progress=seen.append)
        self.assertEqual(code, "ok", res)
        self.assertTrue(res["complete"])
        self.assertEqual(res["documents"], 10)
        self.assertEqual(len(self.ids()), 10)
        self.assertEqual(res["download"]["verified_this_run"], list(self.PARTS))
        self.assertEqual(list(self.parts_dir().rglob("*.parquet*")), [])
        manifest = json.loads((self.target / SID / "manifest.json").read_text())
        self.assertEqual(manifest["inputs"]["huggingface"]["revision"], REV)
        self.assertEqual(manifest["inputs"]["huggingface"]["parts"], 2)
        with sqlite3.connect(self.target / SID / "segment.sqlite") as db:
            dates = {r[0] for r in db.execute("SELECT decision_date FROM documents")}
        self.assertIn("2021-03-01", dates)  # Warsaw-local date of a tz timestamp
        self.assertTrue(search_segment(self.target / SID, "wyrok numer 7"))
        self.assertEqual(len(self.hub.cdn()), 2)
        self.assertTrue(any("sprawdzone (SHA-256)" in m for m in seen))
        self.assertEqual(self.guard.attempts, [])

    def test_installing_twice_is_idempotent_and_fetches_nothing(self):
        self.run_dl()
        before = len(self.hub.log)
        res, code = self.run_dl()
        self.assertEqual(code, "ok")
        self.assertTrue(res["complete"])
        self.assertEqual(len(self.hub.log), before)
        self.assertEqual(res["download"]["requests"], 0)
        self.assertEqual(len(self.ids()), 10)
        with sqlite3.connect(self.target / SID / "segment.sqlite") as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM revisions").fetchone()[0], 10
            )
        d = hf.disclosure(SID, self.target, manifest=self.manifest)
        self.assertTrue(d["download"]["already_complete"])
        self.assertEqual(d["download"]["parts_to_fetch"], 0)

    def test_interrupted_transfer_retries_with_range(self):
        rel = "data/data_1.parquet"
        self.hub.cut[rel] = 300
        res, code = self.run_dl()
        self.assertEqual(code, "ok", res)
        cdn = [r for p, r in self.hub.cdn() if p.endswith(rel)]
        self.assertEqual(cdn, [None, "bytes=300-"])
        self.assertEqual(self.sleeps, [hf.BACKOFF[0]])
        self.assertEqual(len(self.ids()), 10)

    def test_interrupted_run_resumes_next_time_without_duplicates(self):
        rel = "data/data_1.parquet"
        self.hub.cut[rel] = 200
        with mock.patch.object(
            hf.Download, "__init__", _no_retry(hf.Download.__init__)
        ):
            res, code = self.run_dl()
        self.assertEqual(code, "stopped")
        self.assertFalse(res["complete"])
        part = self.parts_dir() / (rel + ".part")
        self.assertEqual(part.stat().st_size, 200)
        self.assertEqual(len(self.ids()), 5)  # the first part is already imported
        res, code = self.run_dl()
        self.assertEqual(code, "ok", res)
        self.assertEqual(
            [r for p, r in self.hub.cdn() if p.endswith(rel)], [None, "bytes=200-"]
        )
        self.assertEqual(len(self.ids()), 10)
        with sqlite3.connect(self.target / SID / "segment.sqlite") as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM revisions").fetchone()[0], 10
            )
        self.assertFalse(part.exists())

    def test_corrupted_part_is_deleted_never_imported_and_refetched(self):
        rel = "data/data_1.parquet"
        self.hub.corrupt.add(rel)
        res, code = self.run_dl()
        self.assertEqual((code, res["reason"]), ("stopped", "Corrupt"))
        self.assertIn("SHA-256", res["stopped"])
        self.assertEqual(list(self.parts_dir().rglob("data_1*")), [])
        self.assertEqual(len(self.ids()), 5)
        self.hub.corrupt.clear()
        res, code = self.run_dl()
        self.assertEqual(code, "ok")
        self.assertEqual(len(self.ids()), 10)

    def test_checksum_announced_by_the_hub_differs(self):
        self.hub.wrong_etag.add("data/data_0.parquet")
        res, code = self.run_dl()
        self.assertEqual((code, res["reason"]), ("stopped", "Corrupt"))
        self.assertEqual(self.hub.cdn(), [])  # stopped at the redirect, no body

    def test_redirect_off_the_hub_is_refused(self):
        self.hub.redirect_to = "https://example.invalid/steal"
        res, code = self.run_dl()
        self.assertEqual(code, "stopped")
        self.assertIn("Przekierowanie", res["stopped"])
        self.assertEqual(self.guard.attempts, [])

    def test_disk_full_mid_transfer_keeps_the_part_and_resumes(self):
        calls = []
        real = hf.Download._write

        def full(dl, out, block):
            calls.append(len(block))
            if len(calls) == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
            real(dl, out, block)

        with (
            mock.patch.object(hf, "CHUNK", 256),
            mock.patch.object(hf.Download, "_write", full),
        ):
            res, code = self.run_dl()
        self.assertEqual((code, res["reason"]), ("stopped", "NoSpace"))
        part = self.parts_dir() / "data/data_0.parquet.part"
        self.assertEqual(part.stat().st_size, 256)
        self.assertFalse((self.target / SID / "segment.sqlite").exists() and self.ids())
        res, code = self.run_dl()
        self.assertEqual(code, "ok", res)
        self.assertEqual(len(self.ids()), 10)

    def test_disk_too_small_for_the_next_part(self):
        sizes = [len(b) for b in self.hub.files.values()]
        # enough for the whole-run check only when it is skipped: shrink after start
        disk = Disk(10**12)
        orig = hf.Download.prepare

        def shrink(dl, info):
            if info["name"].endswith("data_1.parquet"):
                disk.free = sizes[1]  # less than part + import + reserve
            return orig(dl, info)

        with mock.patch.object(hf.Download, "prepare", shrink):
            res, code = self.run_dl(disk_usage=disk)
        self.assertEqual((code, res["reason"]), ("stopped", "NoSpace"))
        self.assertEqual(len(self.ids()), 5)

    def test_keep_parts_and_limit(self):
        res, code = self.run_dl(limit=3, keep_parts=True)
        self.assertEqual((code, res["stopped"]), ("ok", "limit"))
        self.assertEqual(len(self.hub.cdn()), 1)  # the second part is not fetched yet
        res, code = self.run_dl(keep_parts=True)
        self.assertTrue(res["complete"])
        names = sorted(p.name for p in self.parts_dir().rglob("*.parquet"))
        self.assertEqual(names, ["data_0.parquet", "data_1.parquet"])
        self.assertEqual(len(self.hub.cdn()), 2)  # kept part 0 was re-verified locally


class ModuleTests(Base):
    def test_index_then_remove_the_module(self):
        from tools import user_judgments as uj

        res, code = self.run_dl(index=True)
        self.assertEqual(code, "ok")
        self.assertTrue(res["index"]["complete"])
        hits = uj.search(self.target, "podatku", limit=20)
        self.assertEqual(len(hits["results"]), 10)
        out = js.remove_source(SID, self.target)
        self.assertTrue(out["removed"])
        self.assertFalse((self.target / SID).exists())
        with self.assertRaises(uj.NotInstalled):
            uj.build(self.target)
        # removing again is a no-op; a foreign directory is refused
        self.assertFalse(js.remove_source(SID, self.target)["removed"])
        (self.target / "kio").mkdir(parents=True)
        (self.target / "kio" / "cudzy.txt").write_text("x")
        with self.assertRaises(js.Refused):
            js.remove_source("kio", self.target)
        self.assertTrue((self.target / "kio" / "cudzy.txt").exists())
        # and it installs again from scratch
        res, code = self.run_dl()
        self.assertEqual((code, len(self.ids())), ("ok", 10))

    def test_local_parquet_import_is_unchanged(self):
        f = write_part(self.tmp / "lokalny.parquet", rows(range(1, 4)))
        res, code = js.sync(SID, self.target, parquet=[f], accept_unverified_terms=SID)
        self.assertEqual((code, res["documents"]), ("ok", 3))
        self.assertIn("parquet", json.loads(
            (self.target / SID / "manifest.json").read_text())["inputs"])  # fmt: skip


def _no_retry(init):
    def wrapped(self, *a, **kw):
        kw["retries"] = 0
        init(self, *a, **kw)

    return wrapped


class CliTests(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "lexscope.py"), *args],
            check=False,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
            cwd=ROOT,
        )

    def test_dry_run_json_refusal_and_remove(self):
        with tempfile.TemporaryDirectory() as t:
            target = Path(t) / "J"
            base = ["sync", "judgments", "--source", SID, "--target", str(target)]
            r = self.cli(*base, "--download", "--dry-run", "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            out = json.loads(r.stdout)
            self.assertEqual(out["disclosure"]["download"]["parts"], 46)
            self.assertFalse(target.exists())
            r = self.cli(*base, "--download", "--dry-run")
            self.assertIn("Części Parquet: 46", r.stderr)
            r = self.cli(*base, "--download", "--non-interactive")
            self.assertEqual(r.returncode, 2)
            self.assertTrue(json.loads(r.stdout)["refused"])
            self.assertIn("Licencja", r.stderr)
            self.assertFalse(target.exists())
            r = self.cli(*base, "--remove", "--json")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(json.loads(r.stdout)["removed"])

    def test_main_reports_download_and_parquet_conflict(self):
        parser = __import__("argparse").ArgumentParser()
        js.sync_options(parser)
        a = parser.parse_args(
            [
                "--source",
                SID,
                "--target",
                "/nonexistent-x",
                "--download",
                "--parquet",
                "a.parquet",
                "--json",
            ]
        )
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(io.StringIO()):
            self.assertEqual(js.main_sync(a), 2)
        self.assertIn("wykluczają", json.loads(buf.getvalue())["error"])


if __name__ == "__main__":
    unittest.main()
