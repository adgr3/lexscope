"""Optional model in setup (S08, tools/model_fetch.py, MODEL.md, SETUP.md).

No real network and no real model: a tiny fake model (word-level tokenizer, placeholder
weights) is served by a local HTTP server on 127.0.0.1 that imitates the Hugging Face
resolve URLs (pinned revision, X-Repo-Commit, Range, cut transfers, redirects). The pinned
manifest and revision are replaced by a fake manifest for these files. The ONNX export is a
fake interpreter script that writes a placeholder encoder.onnx and records its
environment. Releases and packages are synthetic and signed with a TEST key made here.

The real model (data/models/mmlw) is only read, and only in the opt-in test with
LEXSCOPE_MODEL set.
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_setup_plan import FakeProbes, run
from tools import model_fetch, pipeline, verify_model
from tools import packages as pk

try:
    import numpy  # noqa: F401
    import tokenizers  # noqa: F401
except ImportError:  # pragma: no cover - the semantic extra is part of the test setup
    SEMANTIC = False
else:
    SEMANTIC = True

FIX = {}
REV = "a" * 40
OTHER = "b" * 40
NAME = "test/mini-mmlw"


def setUpModule():
    if not SEMANTIC:
        return
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from test_interfaces import make_release
    from test_packages import pem
    from test_vecstore import FakeEmbedder
    from tools import vecstore

    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    release = base / "src" / "r1"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(release)
    upstream = base / "upstream"  # what the fake producer serves
    upstream.mkdir()
    _tokenizer(release, upstream / "tokenizer.json")
    (upstream / "model.safetensors").write_bytes(b"weights-a" * 1000)
    (upstream / "config.json").write_text('{"model_type": "bert"}')
    onnx = b"placeholder onnx, replaced by a stub session"
    manifest = {
        "model": NAME,
        "revision": REV,
        "licence": "test fixture licence.",
        "embedding": {
            "dim": 8,
            "pooling": "cls",
            "normalize": True,
            "query_prefix": "query: ",
            "passage_prefix": "passage: ",
            "max_length": 512,
            "vectors_format": "cls-v1-416-32",
            "special_ids": {"cls": 0, "pad": 1, "sep": 2},
        },
        "files": {
            "encoder.onnx": {
                "sha256": hashlib.sha256(onnx).hexdigest(),
                "size": len(onnx),
                "origin": "export",
                "profile": "runtime",
            },
            **{
                n: {
                    "sha256": pk.sha_file(upstream / n),
                    "size": (upstream / n).stat().st_size,
                    "origin": "upstream",
                    "profile": "runtime" if n == "tokenizer.json" else "build",
                }
                for n in ("tokenizer.json", "model.safetensors", "config.json")
            },
        },
    }
    # The vectors package is built with a model folder carrying this manifest.
    builder = base / "builder-model"
    builder.mkdir()
    for n in ("tokenizer.json", "model.safetensors", "config.json"):
        shutil.copyfile(upstream / n, builder / n)
    (builder / "encoder.onnx").write_bytes(onnx)
    (builder / "lexscope-model.json").write_text(json.dumps(manifest))
    with contextlib.redirect_stdout(io.StringIO()):
        vecstore.build(
            release,
            manifest,
            builder / "tokenizer.json",
            FakeEmbedder(),
            log=lambda *a, **k: None,
        )
    key = ed25519.Ed25519PrivateKey.generate()  # TEST key, only in this temp dir
    key_pem = base / "keys" / "TEST-ONLY-ed25519.pem"
    key_pem.parent.mkdir()
    key_pem.write_bytes(pem(key))
    pkgs = base / "pkgs"
    pkgs.mkdir()
    for comp in ("acts", "history", "vectors"):
        pk.build(
            release,
            comp,
            pkgs / f"{comp}-1.tar",
            "1",
            sign_key=key_pem,
            model=builder if comp == "vectors" else None,
        )
    script = base / "fake-python"  # stands in for an interpreter with torch
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s|%s|%s" "$CUDA_VISIBLE_DEVICES" "$HF_HUB_OFFLINE" "$*" > "{base}/export-env"\n'
        f'printf "{onnx.decode()}" > "$3/encoder.onnx"\n'
    )
    script.chmod(0o755)
    FIX.update(
        release=release,
        upstream=upstream,
        manifest=manifest,
        builder=builder,
        pkgs=pkgs,
        key_hex=pk.public_bytes(key).hex(),
        python=script,
        onnx=onnx,
    )


def tearDownModule():
    if "tmp" in FIX:
        FIX["tmp"].cleanup()


def _tokenizer(release, path):
    from tokenizers import Tokenizer, models, pre_tokenizers

    from tools import units

    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "[UNK]": 3}
    words = set()
    with closing(units.ro(release / "units.sqlite")) as db:
        words |= {w for (b,) in db.execute("SELECT body FROM units") for w in b.split()}
    with closing(units.ro(release / "acts.sqlite")) as db:
        words |= {w for (t,) in db.execute("SELECT title FROM acts") for w in t.split()}
    for w in ["passage:", "query:", *sorted(words)]:
        vocab.setdefault(w, len(vocab))
    tok = Tokenizer(models.WordLevel(vocab, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.WhitespaceSplit()
    tok.save(str(path))


class Producer:
    """Local stand-in for huggingface.co/<model>/resolve/<revision>/<file>."""

    def __init__(self, root):
        self.root = root
        self.commit = REV  # X-Repo-Commit sent with every answer
        self.cut = {}  # file -> bytes sent before the connection is dropped (once)
        self.tamper = set()  # files served with one byte changed
        self.redirect = None  # absolute URL prefix for a 302 (other host test)
        self.requests = []
        producer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                producer.requests.append((self.path, self.headers.get("Range")))
                prefix = f"/{NAME}/resolve/"
                if not self.path.startswith(prefix):
                    self.send_error(404)
                    return
                rev, _, name = self.path[len(prefix) :].partition("/")
                if producer.redirect:
                    self.send_response(302)
                    self.send_header("X-Repo-Commit", producer.commit)
                    self.send_header("Location", producer.redirect + name)
                    self.end_headers()
                    return
                path = producer.root / name
                if rev != REV or not path.is_file():
                    self.send_error(404)
                    return
                data = path.read_bytes()
                if name in producer.tamper:
                    data = data[:-1] + bytes([data[-1] ^ 1])
                start = 0
                rng = self.headers.get("Range")
                if rng:
                    start = int(rng.removeprefix("bytes=").split("-")[0])
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
                    )
                else:
                    self.send_response(200)
                self.send_header("X-Repo-Commit", producer.commit)
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                body = data[start:]
                if name in producer.cut:
                    body = body[: producer.cut.pop(name)]
                    self.wfile.write(body)
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(SEMANTIC, "needs the semantic extra (numpy, tokenizers)")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.tmp / "dane użytkownika"
        self.producer = Producer(FIX["upstream"])
        self.addCleanup(self.producer.close)
        fake = FIX["manifest"]
        self.enterContext(
            patch.object(verify_model, "load_manifest", lambda path=None: fake)
        )
        self.enterContext(patch.object(model_fetch, "pinned_revision", lambda: REV))
        self.enterContext(patch.object(model_fetch, "HF", self.producer.base))
        self.enterContext(patch.object(model_fetch, "TIMEOUT", 5))
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.tmp)}))

    def setup_json(self, *flags, probes=None):
        code, out, err = run(
            [
                "setup",
                "--target",
                str(self.target),
                "--dev",
                "--dev-trust-key",
                FIX["key_hex"],
                "--non-interactive",
                "--json",
                *flags,
            ],
            probes or FakeProbes(gpu=False),
        )
        return code, json.loads(out), err

    def packages(self, *comps):
        out = []
        for c in comps:
            out += ["--package", str(FIX["pkgs"] / f"{c}-1.tar")]
        return out

    def full(self, *extra):
        return (
            "--profile",
            "manual",
            "--component",
            "acts",
            "--component",
            "history",
            "--component",
            "vectors",
            "--embeddings",
            "on",
            *self.packages("acts", "history", "vectors"),
            *extra,
        )

    def model(self):
        return self.target / "models" / "mmlw"

    def active(self):
        return pipeline.active(self.target / "releases" / "ACTIVE")

    def find(self, *args):
        return run(["--release", str(self.active()), *args])


class TestPlan(Base):
    def test_plan_shows_source_licence_and_sizes_before_anything(self):
        code, r, _ = self.setup_json(
            "--dry-run", "--profile", "extended", "--embeddings", "on"
        )
        self.assertEqual(code, 0, r)
        self.assertFalse(self.target.exists())  # nothing written
        self.assertEqual(self.producer.requests, [])  # nothing downloaded
        model = {c["id"]: c for c in r["plan"]["components"]}["model"]
        src = model["source"]
        self.assertEqual(src["status"], "producer_download")
        self.assertEqual((src["model"], src["revision"]), (NAME, REV))
        self.assertIn(f"/{NAME}/tree/{REV}", src["url"])
        self.assertEqual(model["licence"], "test fixture licence.")
        files = FIX["manifest"]["files"]
        upstream = sum(f["size"] for f in files.values() if f["origin"] == "upstream")
        self.assertEqual(model["sizes"]["transfer"]["bytes"], upstream)
        self.assertEqual(
            model["sizes"]["peak_update"]["bytes"],
            upstream + files["encoder.onnx"]["size"],
        )
        step = {x["id"]: x for x in r["plan"]["steps"]}["install_model"]
        self.assertEqual(step["status"], "needs_consent")
        self.assertFalse(step["network"])
        self.assertEqual(r["plan"]["optional_missing"], ["model", "vectors"])
        self.assertEqual(r["plan"]["unavailable"], ["acts", "findings", "history"])
        codes = [w["code"] for w in r["plan"]["warnings"]]
        self.assertIn("model_not_installed", codes)
        # The text plan names source, revision, transfer and disk space, too.
        code, out, _ = run(
            [
                "setup",
                "--dry-run",
                "--target",
                str(self.target),
                "--profile",
                "extended",
            ]
            + ["--embeddings", "on", "--model-download"],
            FakeProbes(gpu=False),
        )
        self.assertEqual(code, 0)
        self.assertIn(f"Model (opcjonalny): {NAME} @ {REV}", out)
        self.assertIn("transfer", out)
        self.assertIn("pobranie po zgodzie", out)
        self.assertEqual(self.producer.requests, [])

    def test_basic_profile_never_plans_a_download(self):
        code, r, _ = self.setup_json("--dry-run", "--profile", "basic")
        self.assertEqual(code, 0)
        self.assertNotIn("install_model", [x["id"] for x in r["plan"]["steps"]])

    def test_usage_errors(self):
        for flags, param in (
            (
                ("--profile", "basic", "--embeddings", "on", "--model-download"),
                "--model-download",
            ),
            (("--profile", "extended", "--model-download"), "--model-download"),
            (
                (
                    "--profile",
                    "extended",
                    "--embeddings",
                    "on",
                    "--model-download",
                    "--offline",
                ),
                "--model-download",
            ),
            (("--profile", "extended", "--model-dir", str(self.tmp)), "--model-dir"),
        ):
            code, r, _ = self.setup_json(*flags)
            self.assertEqual(code, 2, flags)
            self.assertEqual(r["error"]["parameter"], param, flags)
        self.assertEqual(self.producer.requests, [])


class TestWithoutModel(Base):
    def test_offline_install_succeeds_with_visible_warning_and_fts(self):
        """The command of the S08 report: exit 0 now, the missing model is a warning."""
        code, r, err = self.setup_json(*self.full("--offline"))
        self.assertEqual(code, 0, r)
        ex = r["execution"]
        self.assertEqual(ex["components"]["acts"], "installed")
        self.assertEqual(ex["components"]["history"], "installed")
        self.assertEqual(ex["components"]["vectors"], "installed")
        self.assertEqual(ex["components"]["model"], "skipped")
        step = {x["id"]: x for x in ex["steps"]}["install_model"]
        self.assertEqual(step["status"], "skipped")
        self.assertIn("--offline", step["reason"])
        self.assertIn("model_not_installed", [w["code"] for w in ex["warnings"]])
        self.assertIn("UWAGA [model_not_installed]", err)  # visible on stderr
        # Vectors were checked against the model manifest without the model.
        self.assertEqual(ex["embeddings_check"]["state"], "ok", ex["embeddings_check"])
        self.assertIsNone(ex["embeddings_check"]["model"])
        self.assertEqual(self.producer.requests, [])
        self.assertFalse(self.model().exists())
        # FTS works; hybrid says it fell back; semantic is a clear error.
        code, out, err = self.find("find", "rozwiązać umowę bez wypowiedzenia")
        self.assertEqual(code, 0, err)
        found = json.loads(out)
        self.assertEqual(found["mode"], "text")
        self.assertTrue(found["results"])
        self.assertIn("no local model", found["fallback"])
        self.assertIn("note: hybrid requested", err)
        code, out, err = self.find("find", "umowa", "--mode", "semantic")
        self.assertEqual(code, 1)
        self.assertIn("--model-download", err)
        self.assertNotIn("Traceback", err)
        code, out, err = self.find("--embeddings", "on", "find", "umowa")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["embeddings"]["resolved"], "off")
        self.assertIn("embeddings:", err)

    def test_required_embeddings_make_it_partial(self):
        code, r, _ = self.setup_json(*self.full("--offline", "--require-embeddings"))
        self.assertEqual(code, 4)
        self.assertEqual(r["execution"]["components"]["model"], "unavailable")
        self.assertEqual(r["execution"]["components"]["acts"], "installed")

    def test_vectors_against_other_model_space_are_reported(self):
        other = {**FIX["manifest"], "revision": OTHER}
        with patch.object(verify_model, "load_manifest", lambda path=None: other):
            code, r, _ = self.setup_json(*self.full("--offline"))
        self.assertEqual(code, 4, r)
        check = r["execution"]["embeddings_check"]
        self.assertEqual(check["state"], "failed")
        self.assertIn(
            "embeddings_check_failed", [w["code"] for w in r["execution"]["warnings"]]
        )
        self.assertEqual(r["execution"]["components"]["acts"], "installed")


class TestDownload(Base):
    def download(self, *extra):
        return self.setup_json(
            *self.full("--model-download", "--model-python", str(FIX["python"]), *extra)
        )

    def test_interrupted_download_resumes_then_works_offline_on_cpu(self):
        size = FIX["manifest"]["files"]["model.safetensors"]["size"]
        self.producer.cut["model.safetensors"] = size // 3
        code, r, err = self.download()
        self.assertEqual(code, 4, r)  # the rest is installed, the model is not yet
        self.assertIn("UWAGA [model_not_installed]", err)
        ex = r["execution"]
        self.assertEqual(ex["components"]["acts"], "installed")
        step = {x["id"]: x for x in ex["steps"]}["install_model"]
        self.assertEqual(step["status"], "failed")
        self.assertIn("wznowi", step["error"])
        self.assertIn("model_not_installed", [w["code"] for w in ex["warnings"]])
        part = self.target / "models/.mmlw-download/model.safetensors.part"
        self.assertEqual(part.stat().st_size, size // 3)
        self.assertFalse(self.model().exists())
        # FTS already works after the partial installation.
        code, out, _ = self.find("find", "rozwiązać umowę bez wypowiedzenia")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["results"])
        # The same command resumes with a Range request.
        self.producer.requests.clear()
        code, r, _ = self.download()
        self.assertEqual(code, 0, r)
        ranges = dict(self.producer.requests)
        self.assertEqual(
            ranges[f"/{NAME}/resolve/{REV}/model.safetensors"], f"bytes={size // 3}-"
        )
        files = {
            f["name"]: f["status"] for f in r["execution"]["model"]["download"]["files"]
        }
        self.assertEqual(files["model.safetensors"], "resumed")
        self.assertEqual(files["tokenizer.json"], "present")
        self.assertEqual(r["execution"]["components"]["model"], "installed")
        self.assertTrue(r["execution"]["network"]["model_download"])
        # Export ran on the CPU, offline, as python -m tools.convert_model.
        env = (FIX["base"] / "export-env").read_text().split("|")
        self.assertEqual(env[:2], ["", "1"])
        self.assertIn("tools.convert_model", env[2])
        source = json.loads((self.model() / model_fetch.SOURCE_FILE).read_text())
        self.assertEqual(source["revision"], REV)
        self.assertFalse((self.target / "models/.mmlw-download").exists())
        check = r["execution"]["embeddings_check"]
        self.assertEqual(
            (check["state"], check["model"]), ("ok", str(self.model())), check
        )
        # A second run keeps everything and downloads nothing.
        self.producer.requests.clear()
        code, r, _ = self.download()
        self.assertEqual(code, 0, r)
        self.assertEqual(self.producer.requests, [])
        self.assertEqual(r["execution"]["components"]["model"], "kept")
        # After disconnecting the network: hybrid search with the installed model.
        self.offline_hybrid()

    def offline_hybrid(self):
        import numpy as np

        from tools import embeddings, vecstore
        from tools.explorer import Explorer

        release = self.active()
        blocked = []

        def deny(*a, **k):
            blocked.append(a)
            raise OSError("network disconnected in test")

        index = vecstore.open_index(release, FIX["manifest"])
        file, *_ = index.blocks[0]
        with np.load(file) as z:
            vector = z["v"][0].astype(np.float32)

        class Out:
            shape = (None, 8)

        class Session:
            def __init__(self, *a, **k):
                pass

            def get_outputs(self):
                return [Out()]

            def run(self, _names, feeds):
                return [vector[None, :]]

        with (
            patch.object(socket.socket, "connect", deny),
            patch.object(socket, "create_connection", deny),
            patch.object(socket, "getaddrinfo", deny),
            patch.dict(os.environ, {"CUDA_VISIBLE_DEVICES": ""}),
            patch("onnxruntime.InferenceSession", Session),
        ):
            info = embeddings.resolve("auto", release)
            self.assertEqual(info["resolved"], "hybrid", info)
            self.assertEqual(Path(info["model"]), self.model())
            self.assertEqual(info["device"]["query"], "cpu")
            result = Explorer(release, self.model()).find("umowa", 5, "semantic")
        self.assertEqual(result["mode"], "semantic")
        self.assertTrue(result["results"])
        self.assertNotIn("fallback", result)
        self.assertEqual(blocked, [])

    def test_ctrl_c_is_exit_6_and_the_same_command_finishes(self):
        with patch.object(model_fetch, "export", side_effect=KeyboardInterrupt):
            code, r, _ = self.download()
        self.assertEqual(code, 6, r)
        step = {x["id"]: x for x in r["execution"]["steps"]}["install_model"]
        self.assertEqual(step["status"], "interrupted")
        self.assertEqual(r["execution"]["components"]["acts"], "installed")
        self.assertFalse(self.model().exists())
        self.producer.requests.clear()
        code, r, _ = self.download()
        self.assertEqual(code, 0, r)
        self.assertEqual(self.producer.requests, [])  # verified files were kept
        files = r["execution"]["model"]["download"]["files"]
        self.assertEqual({f["status"] for f in files}, {"present"})
        self.assertEqual(r["execution"]["components"]["model"], "installed")

    def test_other_revision_is_refused(self):
        self.producer.commit = OTHER  # the server answers with another commit
        code, r, _ = self.download()
        self.assertEqual(code, 5, r)
        step = {x["id"]: x for x in r["execution"]["steps"]}["install_model"]
        self.assertEqual(step["status"], "refused")
        self.assertIn(OTHER, step["error"])
        self.assertFalse(self.model().exists())
        self.assertEqual(r["execution"]["components"]["acts"], "installed")
        # A manifest that is not the pinned revision is refused before any request.
        self.producer.requests.clear()
        for rev in (OTHER, "main"):
            with self.assertRaises(model_fetch.ModelRefused):
                model_fetch.install(
                    self.tmp / "t2", {**FIX["manifest"], "revision": rev}, log=str
                )
        self.assertEqual(self.producer.requests, [])

    def test_hash_mismatch_is_refused_and_removed(self):
        self.producer.tamper.add("model.safetensors")
        code, r, _ = self.download()
        self.assertEqual(code, 5, r)
        step = {x["id"]: x for x in r["execution"]["steps"]}["install_model"]
        self.assertIn("SHA-256", step["error"])
        staging = self.target / "models/.mmlw-download"
        self.assertFalse((staging / "model.safetensors.part").exists())
        self.assertFalse((staging / "model.safetensors").exists())
        self.assertFalse(self.model().exists())

    def test_redirect_to_another_host_is_refused(self):
        self.producer.redirect = "http://example.invalid/"
        with self.assertRaisesRegex(model_fetch.ModelRefused, "Przekierowanie"):
            model_fetch.download(self.tmp / "s", FIX["manifest"], log=str)

    def test_missing_export_environment_is_a_manual_step(self):
        with patch.object(model_fetch, "export_python", lambda given=None: None):
            code, r, _ = self.setup_json(*self.full("--model-download"))
        self.assertEqual(code, 4, r)
        step = {x["id"]: x for x in r["execution"]["steps"]}["install_model"]
        self.assertEqual(step["status"], "manual")
        self.assertIn("tools.convert_model", " ".join(step["command"]))
        staging = self.target / "models/.mmlw-download"
        self.assertTrue((staging / "model.safetensors").is_file())  # kept, verified


class TestLocalDir(Base):
    def local(self, name="local"):
        folder = self.tmp / name
        shutil.copytree(FIX["builder"], folder)
        (folder / "lexscope-model.json").unlink()  # a plain model folder
        return folder

    def test_local_folder_is_verified_not_downloaded(self):
        folder = self.local()
        before = {p.name: p.stat().st_mtime_ns for p in folder.iterdir()}
        code, r, _ = self.setup_json(
            *self.full("--offline", "--model-dir", str(folder))
        )
        self.assertEqual(code, 0, r)
        self.assertEqual(self.producer.requests, [])
        self.assertEqual(r["execution"]["components"]["model"], "installed")
        self.assertEqual(r["execution"]["model"]["source"], "local_dir")
        self.assertEqual(
            set(r["execution"]["model"]["files"]), {"tokenizer.json", "encoder.onnx"}
        )
        self.assertEqual(r["execution"]["embeddings_check"]["state"], "ok")
        self.assertEqual(
            before, {p.name: p.stat().st_mtime_ns for p in folder.iterdir()}
        )

    def test_damaged_local_folder_is_refused(self):
        folder = self.local("bad")
        tok = folder / "tokenizer.json"
        data = bytearray(tok.read_bytes())
        data[-2] ^= 1
        tok.write_bytes(bytes(data))
        code, r, _ = self.setup_json(
            *self.full("--offline", "--model-dir", str(folder))
        )
        self.assertEqual(code, 5, r)
        self.assertFalse(self.model().exists())
        self.assertEqual(r["execution"]["components"]["acts"], "installed")


@unittest.skipUnless(
    SEMANTIC and os.environ.get("LEXSCOPE_MODEL"), "set LEXSCOPE_MODEL=data/models/mmlw"
)
class TestRealLocalModel(unittest.TestCase):
    """The real MMLW folder is only read: hashes, revision, tokenizer and ONNX probe."""

    def test_real_model_dir(self):
        real = Path(os.environ["LEXSCOPE_MODEL"])
        manifest = model_fetch.pinned_manifest()
        problems, checks = model_fetch.verify_folder(real, manifest)
        self.assertEqual(problems, [])
        self.assertEqual(checks["behaviour"], "ok")
        with tempfile.TemporaryDirectory() as tmp:
            report = model_fetch.install(tmp, model_dir=real, log=str)
            self.assertEqual(report["placed"], "installed")
            placed = Path(tmp) / "models/mmlw"
            self.assertEqual(
                sorted(p.name for p in placed.iterdir()),
                ["encoder.onnx", model_fetch.SOURCE_FILE, "tokenizer.json"],
            )


if __name__ == "__main__":
    unittest.main()


class TestOwnerDocs(unittest.TestCase):
    """S12: the owner's Windows model test in MODEL.md must be runnable as written."""

    def test_owner_windows_steps_keep_extras_and_one_target(self):
        text = (Path(__file__).resolve().parent / "MODEL.md").read_text(
            encoding="utf-8"
        )
        start = text.index("### Test właściciela na Windows")
        section = text[start : text.index("\n## ", start)]
        # plain `uv run` re-syncs without --extra semantic and drops onnxruntime
        self.assertNotIn("uv run python", section)
        self.assertIn("uv sync --locked --extra semantic", section)
        # find without --release reads data/releases/ACTIVE: setup must target data
        targets = {
            line.split("--target ", 1)[1].split()[0]
            for line in section.splitlines()
            if "--target " in line
        }
        self.assertEqual(targets, {"data"})
        self.assertIn("--profile manual", section)
