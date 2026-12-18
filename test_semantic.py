"""Optional Qwen semantic index: parts in a release, setup --semantic, search (B04, B05).

Synthetic releases, TEST keys, a local stand-in for GitHub Releases (test_release_dist)
and a fake Ollama on 127.0.0.1 reached through OLLAMA_HOST. No real network, no model.
"""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_interfaces import ACTS2, make_release
from test_release_dist import Server, _key
from test_setup_plan import run
from tools import packages as pk
from tools import pipeline, qwen, qwen_blocks, semantic
from tools import release_dist as rd

FIX = {}
V = "0.1.0-beta.2"
TAG = f"v{V}"
MODEL = "qwen3-embedding:0.6b"
DIGEST = "ab" * 32
OTHER = "cd" * 32
PART = 300  # bytes: several parts per file


def vector(text):
    import numpy as np

    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "little")
    return np.random.default_rng(seed).normal(size=8).tolist()


class FakeOllama:
    """/api/tags, /api/embed and /api/pull of a local Ollama, with call counters."""

    def __init__(self, models=None):
        self.models = dict(models if models is not None else {MODEL: DIGEST})
        self.calls = {"tags": 0, "embed": 0, "pull": 0}
        self.pull_digest = DIGEST
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/tags":
                    server.calls["tags"] += 1
                    return self.reply(
                        {
                            "models": [
                                {"name": n, "digest": d}
                                for n, d in server.models.items()
                            ]
                        }
                    )
                return self.send_error(404)

            def do_POST(self):
                payload = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                if self.path == "/api/embed":
                    server.calls["embed"] += 1
                    if payload["model"] not in server.models:
                        return self.send_error(404)
                    return self.reply(
                        {"embeddings": [vector(t) for t in payload["input"]]}
                    )
                if self.path == "/api/pull":
                    server.calls["pull"] += 1
                    server.models[payload["model"]] = server.pull_digest
                    lines = [
                        {"status": "pulling manifest"},
                        {"status": "downloading", "total": 100, "completed": 100},
                        {"status": "success"},
                    ]
                    body = b"".join(json.dumps(x).encode() + b"\n" for x in lines)
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                return self.send_error(404)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def fake_request(endpoint, payload=None, timeout=None):
    if endpoint == "tags":
        return {"models": [{"name": MODEL, "digest": DIGEST}]}
    return {"embeddings": [vector(t) for t in payload["input"]]}


def blocks_for(release, out):
    index = out.with_suffix(".sqlite")
    with patch.object(qwen, "request", side_effect=fake_request):
        qwen.build(release, index, MODEL, None, 4)
    qwen_blocks.export(index, release, out, "e" * 64, "Q8_0")
    return out


def release_folder(folder, source, key_path, blocks, part=PART):
    folder.mkdir(parents=True)
    pk.build(source, "acts", folder / f"lexscope-acts-{V}.tar", V, sign_key=key_path)
    semantic.build_parts(blocks, source, folder, V, part_size=part)
    rd.build_manifest(folder, V, key_path, folder)
    return folder


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    r1, r2 = base / "src" / "r1", base / "src" / "r2"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(r1)
        make_release(r2, ACTS2, previous=r1)
    keys = base / "keys"
    keys.mkdir()
    key, key_path = _key(keys, "release")
    FIX.update(r1=r1, r2=r2, key_path=key_path, hex=pk.public_bytes(key).hex())
    if not importlib.util.find_spec("numpy"):
        return
    with contextlib.redirect_stdout(io.StringIO()):
        b1 = blocks_for(r1, base / "blocks1")
        b2 = blocks_for(r2, base / "blocks2")
        FIX["rel"] = release_folder(base / "rel", r1, key_path, b1)
        # semantic set of other acts, published with the acts of r1: a foreign database
        foreign = base / "foreign"
        foreign.mkdir()
        shutil.copy(FIX["rel"] / f"lexscope-acts-{V}.tar", foreign)
        semantic.build_parts(b2, r2, foreign, V, part_size=PART)
        rd.build_manifest(foreign, V, key_path, foreign)
        FIX["foreign"] = foreign
    FIX["blocks"] = b1


def tearDownModule():
    FIX["tmp"].cleanup()


@unittest.skipUnless(importlib.util.find_spec("numpy"), "semantic extra")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.tmp / "dane użytkownika"
        home = self.tmp / "home"
        home.mkdir()
        self.ollama = self.enterContext(FakeOllama())
        self.enterContext(
            patch.dict(os.environ, {"HOME": str(home), "OLLAMA_HOST": self.ollama.host})
        )
        self.dev = ["--dev", "--dev-trust-key", FIX["hex"]]

    def setup(self, *flags, folder=None, acts=True):
        argv = ["setup", "--target", str(self.target)]
        if acts:
            argv += ["--profile", "manual", "--component", "acts"]
        if folder is not False:
            argv += ["--package-dir", str(folder or FIX["rel"])]
        code, out, err = run([*argv, *flags, *self.dev, "--non-interactive", "--json"])
        return code, json.loads(out), err

    def install(self):
        code, r, err = self.setup()
        self.assertEqual(code, 0, err)
        return r

    def active(self):
        return pipeline.active(self.target / "releases" / "ACTIVE")

    def find(self, *flags):
        code, out, err = run(["--release", str(self.active()), "find", *flags])
        return code, (json.loads(out) if code == 0 else None), err

    def semantic_folder(self):
        return semantic.active_folder(self.target, "qwen-small")


class Manifest(Base):
    def test_release_lists_parts_files_and_compatibility(self):
        m = json.loads((FIX["rel"] / rd.MANIFEST).read_text())
        entry = m["semantic"]["qwen-small"]
        self.assertEqual([f["name"] for f in entry["files"]], list(semantic.FILE_ORDER))
        meta = qwen_blocks.load_meta(FIX["blocks"])
        for f in entry["files"]:
            self.assertEqual(f["sha256"], pk.sha_file(FIX["blocks"] / f["name"]))
            self.assertEqual(sum(p["size"] for p in f["parts"]), f["bytes"])
            self.assertTrue(all(p["size"] <= PART for p in f["parts"]))
        self.assertGreater(len(semantic.parts_of(entry)), 3)
        self.assertEqual(
            entry["model"]["ollama_digest"], meta["model"]["ollama_digest"]
        )
        self.assertEqual(
            entry["requires"]["units.sqlite"], pk.sha_file(FIX["r1"] / "units.sqlite")
        )
        self.assertEqual(entry["requires"]["min_code_version"], pk._version())
        trust = pk.Trust.from_config(True, [FIX["hex"]])
        report = rd.verify_folder(FIX["rel"], trust)
        self.assertEqual(report["not_in_release"], [])
        self.assertEqual(
            report["semantic"]["qwen-small"]["present"], len(semantic.parts_of(entry))
        )
        bad = json.loads(json.dumps(entry))
        bad["files"][2]["parts"][0]["size"] = semantic.MAX_PART + 1
        with self.assertRaisesRegex(semantic.SemanticRefused, "1..1073741824"):
            semantic.validate_set("qwen-small", bad)
        bad = json.loads(json.dumps(entry))
        bad["files"].reverse()
        with self.assertRaisesRegex(semantic.SemanticRefused, "in this order"):
            semantic.validate_set("qwen-small", bad)

    def test_ollama_host_is_loopback_only(self):
        ok = {
            "": ("127.0.0.1", 11434),
            "127.0.0.1:11435": ("127.0.0.1", 11435),
            "http://localhost:11435": ("127.0.0.1", 11435),
            "0.0.0.0": ("127.0.0.1", 11434),
            "[::1]:9": ("::1", 9),
        }
        for raw, want in ok.items():
            self.assertEqual(qwen.ollama_address({"OLLAMA_HOST": raw}), want, raw)
        for raw in ("192.168.1.5:11434", "example.com", "https://127.0.0.1:1"):
            with self.assertRaisesRegex(ValueError, "loopback"):
                qwen.ollama_address({"OLLAMA_HOST": raw})


class Choice(Base):
    def test_basic_never_plans_semantic(self):
        code, r, err = self.setup()
        self.assertEqual(code, 0, err)
        self.assertNotIn("qwen-small", [c["id"] for c in r["plan"]["components"]])
        self.assertIsNone(self.semantic_folder())
        self.assertEqual(self.ollama.calls, {"tags": 0, "embed": 0, "pull": 0})

    def test_select_after_install_search_restart_switch(self):
        self.install()
        self.assertEqual(
            self.ollama.calls["tags"], 0
        )  # no model check before the choice
        code, r, err = self.setup("--semantic", "small", acts=False)
        self.assertEqual(code, 0, err)
        step = {s["id"]: s for s in r["execution"]["steps"]}["semantic_qwen-small"]
        self.assertEqual((step["status"], step["model_state"]), ("done", "ok"))
        self.assertEqual(r["plan"]["semantic"]["requested"], "small")
        self.assertEqual(semantic.configured(self.target), "small")
        before = dict(self.ollama.calls)
        # a fresh process (restart): files only at start, one embed per query
        code, out, err = self.find("sędzia sportowy", "--mode", "semantic")
        self.assertEqual(code, 0, err)
        self.assertTrue(all("semantic" in x["matches"] for x in out["results"]))
        code, out, _ = self.find("umowa o pracę")
        self.assertEqual(out["mode"], "hybrid")
        self.assertNotIn("fallback", out)
        self.assertEqual(self.ollama.calls["embed"] - before["embed"], 2)
        self.assertLessEqual(self.ollama.calls["tags"] - before["tags"], 2)
        # MCP builds the same Explorer: no model call at startup
        calls = dict(self.ollama.calls)
        seen = {}
        with patch("lexscope.serve", side_effect=lambda *a, **k: seen.update(app=a[3])):
            run(["--release", str(self.active()), "mcp"])
        self.assertIsInstance(seen["app"].finder.vectors, semantic.Semantic)
        self.assertEqual(self.ollama.calls, calls)
        self.assertEqual(len(seen["app"].find("sędzia", 3, "semantic")["results"]), 3)
        self.assertEqual(self.ollama.calls["embed"], calls["embed"] + 1)
        # the entry from mcp-config names no index, digest or model
        code, out, _ = run(
            ["--release", str(self.active()), "mcp-config", "generic", "--json"]
        )
        entry = json.dumps(json.loads(out))
        self.assertNotIn("qwen", entry)
        # switch off and on again: no download, files stay
        folder = self.semantic_folder()
        code, r, err = self.setup("--semantic", "none", acts=False, folder=False)
        self.assertEqual(code, 0, err)
        self.assertEqual(semantic.configured(self.target), "none")
        self.assertTrue(folder.is_dir())
        self.assertNotIn(
            "semantic",
            self.find("sędzia", "--mode", "hybrid")[1]["results"][0]["matches"],
        )
        code, r, err = self.setup("--semantic", "small", acts=False, folder=False)
        self.assertEqual(code, 0, err)
        comp = {c["id"]: c for c in r["plan"]["components"]}["qwen-small"]
        self.assertEqual(comp["action"], "keep")
        self.assertEqual(semantic.configured(self.target), "small")
        # a later setup without --semantic keeps the stored choice
        code, r, err = self.setup()
        self.assertEqual(r["plan"]["semantic"]["selected_by"], "config")

    def test_wizard_offers_semantic_only_with_a_release(self):
        from tools import installer

        base = installer.parse_setup(["--target", str(self.target)])
        answers = iter([""] * 8)
        said = []
        flags = installer.wizard(base, lambda _p: next(answers), said.append)
        self.assertNotIn("--semantic", flags)
        base = installer.parse_setup(
            ["--target", str(self.target), "--package-dir", str(FIX["rel"])]
        )
        answers = iter(["", "", "", "", "", "", "", "small", "t"])
        flags = installer.wizard(base, lambda _p: next(answers), said.append)
        self.assertEqual(flags[flags.index("--semantic") + 1], "small")
        self.assertIn("--ollama-pull", flags)
        self.assertNotIn("large", "".join(said))

    def test_offline_after_restart_keeps_full_text(self):
        self.install()
        self.assertEqual(self.setup("--semantic", "small", acts=False)[0], 0)
        with patch.dict(os.environ, {"OLLAMA_HOST": "127.0.0.1:9"}):
            code, out, err = self.find("sędzia sportowy")
            self.assertEqual(code, 0, err)
            self.assertEqual(out["mode"], "inflected")
            self.assertIn("Ollama", out["fallback"])
            self.assertTrue(out["results"])
            code, _, err = self.find("sędzia", "--mode", "semantic")
            self.assertEqual(code, 1)
            self.assertIn("Text search works", err)
        # a missing index (files moved away) is a message, not a crash
        shutil.move(self.semantic_folder(), self.tmp / "moved")
        code, out, err = self.find("sędzia")
        self.assertEqual(code, 0)
        self.assertIn("not installed", err)

    def test_model_with_another_digest_is_never_replaced(self):
        self.ollama.models[MODEL] = OTHER
        self.install()
        code, r, err = self.setup("--semantic", "small", "--ollama-pull", acts=False)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            r["execution"]["semantic"]["model"]["state"], "digest_mismatch"
        )
        self.assertIn(
            "semantic_model_not_ready", [w["code"] for w in r["execution"]["warnings"]]
        )
        self.assertEqual(self.ollama.calls["pull"], 0)
        self.assertEqual(self.ollama.models[MODEL], OTHER)
        code, out, _ = self.find("sędzia")
        self.assertIn("does not replace", out["fallback"])

    def test_pull_only_with_consent_and_moved_tag_refused(self):
        self.ollama.models.clear()
        self.install()
        code, r, _ = self.setup("--semantic", "small", acts=False)
        self.assertEqual(r["execution"]["semantic"]["model"]["state"], "missing")
        self.assertEqual(self.ollama.calls["pull"], 0)
        self.ollama.pull_digest = OTHER  # the tag moved upstream
        code, r, _ = self.setup("--semantic", "small", "--ollama-pull", acts=False)
        state = r["execution"]["semantic"]["model"]
        self.assertEqual(state["state"], "pull_failed")
        self.assertIn("tag has moved", state["message"])
        self.ollama.models.clear()
        self.ollama.pull_digest = DIGEST
        code, r, err = self.setup("--semantic", "small", "--ollama-pull", acts=False)
        self.assertEqual(code, 0, err)
        self.assertEqual(r["execution"]["semantic"]["model"]["state"], "ok")
        self.assertTrue(r["execution"]["semantic"]["model"]["pulled"])

    def test_foreign_database_is_refused_before_any_part(self):
        code, r, _ = self.setup("--semantic", "small", folder=FIX["foreign"])
        self.assertEqual(code, 5)
        step = {s["id"]: s for s in r["execution"]["steps"]}["semantic_qwen-small"]
        self.assertIn("foreign database", step["error"])
        self.assertIsNone(self.semantic_folder())
        self.assertEqual(semantic.configured(self.target), "none")


class Distribution(Base):
    def setUp(self):
        super().setUp()
        self.server = self.enterContext(Server())
        self.enterContext(patch.object(rd, "TEST_ORIGIN", self.server.origin))
        self.server.publish(TAG, FIX["rel"])

    def remote(self, *flags):
        return self.setup("--release-tag", TAG, *flags, folder=False)

    def parts(self):
        return semantic.parts_of(
            json.loads((FIX["rel"] / rd.MANIFEST).read_text())["semantic"]["qwen-small"]
        )

    def test_plan_sizes_consent_resume_and_only_missing_parts(self):
        code, r, _ = self.remote("--semantic", "small", "--dry-run")
        comp = {c["id"]: c for c in r["plan"]["components"]}["qwen-small"]
        parts = self.parts()
        total = sum(p["size"] for _, _, p in parts)
        self.assertEqual(comp["sizes"]["transfer"]["bytes"], total)
        self.assertEqual(comp["sizes"]["unpacked"]["bytes"], total)
        self.assertEqual(
            comp["sizes"]["peak_update"]["bytes"],
            total + max(p["size"] for _, _, p in parts),
        )
        self.assertEqual(self.ollama.calls["tags"], 0)
        code, r, _ = self.remote("--semantic", "small")
        self.assertEqual((code, r["error"]["code"]), (3, "download_consent"))
        victim = parts[len(parts) // 2][2]["file"]
        self.server.cut[victim] = 50  # the connection drops after 50 bytes
        code, r, err = self.remote("--semantic", "small", "--release-download")
        self.assertEqual(code, 6, err)
        self.assertIsNone(self.semantic_folder())
        first = [p for p in self.server.downloads() if "qwen" in p]
        self.server.requests.clear()
        code, r, err = self.remote("--semantic", "small", "--release-download")
        self.assertEqual(code, 0, err)
        again = [p for p in self.server.downloads() if "qwen" in p]
        done = {p.rsplit("/", 1)[1] for p in first} - {victim}
        self.assertFalse(done & {p.rsplit("/", 1)[1] for p in again})  # not re-fetched
        self.assertIn(
            ("Range", "bytes=50-"), [("Range", h) for _, h in self.server.requests if h]
        )
        self.assertEqual(qwen_blocks.verify(self.semantic_folder(), self.active()), [])
        self.assertFalse(
            any((self.target / semantic.DOWNLOADS / "qwen-small").iterdir())
        )

    def test_remote_repair_fetches_only_the_damaged_part(self):
        code, _r, err = self.remote("--semantic", "small", "--release-download")
        self.assertEqual(code, 0, err)
        vec = self.semantic_folder() / "vectors.f16"
        data = bytearray(vec.read_bytes())
        data[-1] ^= 1
        vec.write_bytes(bytes(data))
        argv = ["setup", "--repair", "--target", str(self.target), "--release-tag", TAG]
        code, out, _ = run([*argv, *self.dev, "--json"])
        self.assertEqual(
            (code, json.loads(out)["error"]["parameter"]), (2, "--release-download")
        )
        self.server.requests.clear()
        code, out, err = run([*argv, "--release-download", *self.dev, "--json"])
        self.assertEqual(code, 0, err)
        last = [n for n, _, p in self.parts()][-1]
        fetched = [p for p in self.server.downloads() if "qwen" in p]
        self.assertEqual(len(fetched), 1)
        self.assertTrue(fetched[0].endswith(self.parts()[-1][2]["file"]), last)

    def test_swapped_parts_are_refused_and_nothing_activated(self):
        vec = [p for n, _, p in self.parts() if n == "vectors.f16"]
        a, b = vec[0]["file"], vec[1]["file"]  # same size, other bytes
        self.server.assets[(TAG, a)], self.server.assets[(TAG, b)] = (
            self.server.assets[(TAG, b)],
            self.server.assets[(TAG, a)],
        )
        code, _r, _ = self.remote("--semantic", "small", "--release-download")
        self.assertEqual(code, 5)
        self.assertIsNone(self.semantic_folder())
        self.assertEqual(semantic.configured(self.target), "none")
        self.assertIsNotNone(self.active())  # the acts still work

    def test_no_internet_is_a_clear_resumable_error(self):
        code, r, err = self.remote("--release-download")
        self.assertEqual(code, 0, err)
        self.server.httpd.shutdown()
        self.server.httpd.server_close()
        code, r, _ = self.setup(
            "--semantic", "small", "--release-tag", TAG, folder=False
        )
        self.assertIn(r["error"]["code"], ("network_unavailable", "release_error"))
        # offline without a release folder: optional, FTS keeps working, visible reason
        code, r, _ = self.setup("--semantic", "small", "--offline", folder=False)
        self.assertEqual(code, 0)
        self.assertIn(
            "semantic_unavailable", [w["code"] for w in r["plan"]["warnings"]]
        )
        self.assertEqual(semantic.configured(self.target), "none")


class VerifyRepair(Base):
    def test_damaged_part_found_and_repaired_from_the_release_folder(self):
        self.install()
        self.assertEqual(self.setup("--semantic", "small", acts=False)[0], 0)
        old = self.semantic_folder()
        vec = old / "vectors.f16"
        data = bytearray(vec.read_bytes())
        data[PART + 5] ^= 1  # inside the second part of vectors.f16
        vec.write_bytes(bytes(data))
        code, out, _ = run(
            ["setup", "--verify", "--target", str(self.target), "--json"]
        )
        v = json.loads(out)["verify"]
        self.assertEqual(code, 5)
        info = v["semantic"]["sets"]["qwen-small"]
        self.assertEqual(info["state"], "damaged")
        self.assertEqual(len(info["damaged_parts"]), 1)
        self.assertTrue(info["damaged_parts"][0].endswith("vectors.f16.002"))
        code, out, err = run(
            [
                "setup",
                "--repair",
                "--target",
                str(self.target),
                "--package-dir",
                str(FIX["rel"]),
                *self.dev,
                "--json",
            ]
        )
        r = json.loads(out)
        self.assertEqual(code, 0, err)
        act = r["repair"]["actions"]["qwen-small"]
        self.assertEqual(
            act["reused_parts"],
            len(semantic.parts_of(semantic.installed_entry(old)["entry"])) - 1,
        )
        self.assertNotEqual(self.semantic_folder(), old)
        self.assertTrue(old.is_dir())  # the damaged version is kept, never deleted

    def test_windows_file_lock_is_retried(self):
        self.install()
        real = os.replace
        failures = []

        def flaky(src, dst):
            if Path(dst).name == semantic.ACTIVE and len(failures) < 2:
                failures.append(dst)
                raise PermissionError("in use")
            return real(src, dst)

        with patch.object(semantic.os, "replace", side_effect=flaky):
            code, _, err = self.setup("--semantic", "small", acts=False)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(failures), 2)
        self.assertIsNotNone(self.semantic_folder())

    def test_not_enough_space_activates_nothing(self):
        self.install()
        usage = shutil.disk_usage(self.tmp)._replace(free=10)
        with patch.object(semantic.shutil, "disk_usage", return_value=usage):
            code, r, _ = self.setup("--semantic", "small", acts=False)
        self.assertEqual(code, 4)
        step = {s["id"]: s for s in r["execution"]["steps"]}["semantic_qwen-small"]
        self.assertIn("not enough space", step["error"])
        self.assertIsNone(self.semantic_folder())


if __name__ == "__main__":
    unittest.main()
