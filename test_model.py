"""Model manifest, verification and the Basic (no model) and offline query paths.

Default run needs no model. Opt in to the real model and release with
LEXSCOPE_MODEL (model folder) and LEXSCOPE_RELEASE (release folder). Read-only, no network.
"""

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from test_interfaces import make_release
from tools import verify_model as vm

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
MODEL = Path(os.environ["LEXSCOPE_MODEL"]) if os.environ.get("LEXSCOPE_MODEL") else None
RELEASE = (
    Path(os.environ["LEXSCOPE_RELEASE"]) if os.environ.get("LEXSCOPE_RELEASE") else None
)
SEMANTIC = "numpy,onnxruntime,tokenizers,torch,transformers"
# Runs lexscope.py with some modules unimportable and, optionally, every socket refused.
RUNNER = """
import runpy, socket, sys
for name in sys.argv[1].split(","):
    if name:
        sys.modules[name] = None
if sys.argv[2] == "offline":
    class Denied(socket.socket):
        def __init__(self, *a, **k):
            raise OSError("network disabled by test")
    def deny(*a, **k):
        raise OSError("network disabled by test")
    socket.socket = Denied
    socket.create_connection = deny
    socket.getaddrinfo = deny
if sys.argv[3] == "-c":
    exec(sys.argv[4])
else:
    sys.argv = [sys.argv[3], *sys.argv[4:]]
    runpy.run_path(sys.argv[0], run_name="__main__")
"""
OFFLINE_ENV = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
FIXTURE = {}


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    FIXTURE.update(tmp=tmp, release=Path(tmp.name) / "release")
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(FIXTURE["release"])


def tearDownModule():
    FIXTURE["tmp"].cleanup()


def run(args, block="", net="", env=None):
    return subprocess.run(
        [sys.executable, "-c", RUNNER, block, net, CLI, *map(str, args)],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=ROOT,
        env={**os.environ, **OFFLINE_ENV, **(env or {})},
        check=False,
    )


def fake_model(folder, manifest, profiles=("runtime", "build")):
    """Small files laid out as the manifest describes, with matching hashes and sizes."""
    manifest = copy.deepcopy(manifest)
    for name, spec in manifest["files"].items():
        data = name.encode() * 3
        if spec["profile"] in profiles:
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        spec["sha256"] = vm.hashlib.sha256(data).hexdigest()
        spec["size"] = len(data)
    return manifest


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.real = vm.load_manifest()
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifest = fake_model(self.tmp, self.real)

    def test_manifest_matches_pinned_revision(self):
        self.assertEqual(vm.check_source_revision(self.real), [])
        self.assertEqual(
            vm.check_source_revision(
                {**self.real, "revision": "0" * 40},
            )[0][:25],
            "tools/vectors.py REVISION",
        )

    def test_manifest_describes_origin_of_each_file(self):
        files = self.real["files"]
        self.assertEqual(files["encoder.onnx"]["origin"], "export")
        self.assertEqual(files["encoder.onnx"]["profile"], "runtime")
        self.assertEqual(files["tokenizer.json"]["origin"], "upstream")
        self.assertEqual(files["model.safetensors"]["profile"], "build")
        for spec in files.values():
            self.assertRegex(spec["sha256"], r"^[0-9a-f]{64}$")

    def test_consistent_files_pass(self):
        self.assertEqual(vm.check_files(self.tmp, self.manifest, full=True), [])

    def test_hash_mismatch_detected(self):
        # Same size, different bytes: only the SHA can tell.
        path = self.tmp / "tokenizer.json"
        path.write_bytes(b"x" * path.stat().st_size)
        problems = vm.check_files(self.tmp, self.manifest)
        self.assertEqual(len(problems), 1)
        self.assertIn("SHA-256 mismatch: tokenizer.json", problems[0])

    def test_size_mismatch_detected_without_hashing(self):
        (self.tmp / "tokenizer.json").write_bytes(b"short")
        problems = vm.check_files(self.tmp, self.manifest, hashes=False)
        self.assertIn("size mismatch: tokenizer.json", problems[0])

    def test_re_exported_onnx_skips_hash_but_must_exist(self):
        path = self.tmp / "encoder.onnx"
        path.write_bytes(b"another export")
        self.assertIn("encoder.onnx", vm.check_files(self.tmp, self.manifest)[0])
        self.assertEqual(vm.check_files(self.tmp, self.manifest, export=False), [])
        path.unlink()
        self.assertEqual(
            vm.check_files(self.tmp, self.manifest, export=False),
            ["missing file: encoder.onnx"],
        )

    def test_missing_file_detected(self):
        (self.tmp / "encoder.onnx").unlink()
        self.assertEqual(
            vm.check_files(self.tmp, self.manifest), ["missing file: encoder.onnx"]
        )

    def test_build_files_only_checked_with_full(self):
        (self.tmp / "model.safetensors").unlink()
        self.assertEqual(vm.check_files(self.tmp, self.manifest), [])
        self.assertEqual(
            vm.check_files(self.tmp, self.manifest, full=True),
            ["missing file: model.safetensors"],
        )

    def tag(self, **changes):
        emb, files = self.manifest["embedding"], self.manifest["files"]
        tag = {
            "model": self.manifest["model"],
            "revision": self.manifest["revision"],
            "format": emb["vectors_format"],
            "dim": emb["dim"],
            "weights": files["model.safetensors"]["sha256"],
            "tokenizer": files["tokenizer.json"]["sha256"],
        }
        return {**tag, **changes}

    def test_matching_vectors_identity_accepted(self):
        self.assertEqual(vm.check_identity(self.tag(), self.manifest), [])
        vm.require_compatible(self.tag(), self.tmp, self.manifest)

    def test_parameter_mismatch_refused(self):
        for key, value in (
            ("revision", "1" * 40),
            ("model", "other/model"),
            ("dim", 768),
            ("format", "cls-v2"),
            ("weights", "2" * 64),
            ("tokenizer", "3" * 64),
        ):
            with self.subTest(key):
                problems = vm.check_identity(self.tag(**{key: value}), self.manifest)
                self.assertEqual(len(problems), 1)
                self.assertIn(key, problems[0])
                with self.assertRaisesRegex(ValueError, "does not match"):
                    vm.require_compatible(
                        self.tag(**{key: value}), self.tmp, self.manifest
                    )

    def test_wrong_model_folder_refused_at_search_time(self):
        (self.tmp / "tokenizer.json").write_bytes(b"another model")
        with self.assertRaisesRegex(ValueError, "size mismatch: tokenizer.json"):
            vm.require_compatible(self.tag(), self.tmp, self.manifest)

    def test_cli_reports_mismatch_with_nonzero_status(self):
        (self.tmp / "tokenizer.json").write_bytes(b"x")
        out, err = io.StringIO(), io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            unittest.mock.patch.object(vm, "load_manifest", lambda: self.manifest),
        ):
            status = vm.main([str(self.tmp)])
        self.assertEqual(status, 1)
        self.assertIn("FAIL files and SHA-256", out.getvalue())
        self.assertIn("size mismatch: tokenizer.json", out.getvalue())
        self.assertIn("do not match the manifest", err.getvalue())


class BasicWithoutModelTests(unittest.TestCase):
    """The base install (mcp only) must work when semantic libraries cannot be imported."""

    def cli(self, *args, **kw):
        return run(
            ["--release", FIXTURE["release"], *args],
            block=SEMANTIC,
            net="offline",
            **kw,
        )

    def test_text_search_without_model_or_semantic_libs(self):
        proc = self.cli("find", "sędzia sportowy")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["mode"], "text")
        self.assertTrue(data["results"])

    def test_address_units_and_links_without_semantic_libs(self):
        self.assertEqual(self.cli("find", "art. 52 kp").returncode, 0)
        self.assertEqual(
            self.cli("units", "DU/1974/141", "--label", "Art. 52").returncode, 0
        )
        self.assertEqual(self.cli("links", "DU/1974/141").returncode, 0)

    def test_bundled_sample_indexes_and_searches(self):
        db = Path(FIXTURE["tmp"].name) / "sample.sqlite"
        for args in (["index"], ["search", "Rzeczpospolita"]):
            proc = run(["--db", db, *args], block=SEMANTIC, net="offline")
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_semantic_mode_without_model_is_a_clean_error(self):
        proc = self.cli("find", "sport", "--mode", "semantic")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("Semantic index not enabled", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)

    def test_model_given_but_libs_missing_is_actionable(self):
        proc = self.cli("--model", FIXTURE["tmp"].name, "find", "sport")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("--extra semantic", proc.stderr)

    def test_release_without_vectors_is_a_clean_error(self):
        proc = self.cli("--model", FIXTURE["tmp"].name, "find", "sport")
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)

    def test_model_given_but_files_missing_is_actionable(self):
        base = Path(FIXTURE["tmp"].name)
        release = base / "release-vectors"
        shutil.copytree(FIXTURE["release"], release, dirs_exist_ok=True)
        manifest = vm.load_manifest()
        files = manifest["files"]
        (release / "vectors").mkdir(exist_ok=True)
        (release / "vectors/manifest.json").write_text(
            json.dumps(
                {
                    "model": manifest["model"],
                    "revision": manifest["revision"],
                    "format": manifest["embedding"]["vectors_format"],
                    "dim": manifest["embedding"]["dim"],
                    "weights": files["model.safetensors"]["sha256"],
                    "tokenizer": files["tokenizer.json"]["sha256"],
                }
            )
        )
        empty = base / "empty-model"
        empty.mkdir(exist_ok=True)
        proc = run(
            ["--release", release, "--model", empty, "find", "sport"], net="offline"
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("missing file: encoder.onnx", proc.stderr)


class BasicMcpWithoutSemanticLibsTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_tools_work_without_semantic_libs(self):
        log = self.enterContext(tempfile.TemporaryFile("w"))
        config = StdioServerParameters(
            command=sys.executable,
            args=[
                "-c",
                RUNNER,
                SEMANTIC,
                "",
                CLI,
                "--release",
                str(FIXTURE["release"]),
                "mcp",
            ],
            cwd=str(ROOT),
        )
        async with stdio_client(config, log) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            self.assertIn("find_units", names)
            result = await s.call_tool("find_units", {"query": "sędzia sportowy"})
            self.assertFalse(result.isError, result.content)
            self.assertTrue(result.structuredContent["results"])


@unittest.skipUnless(MODEL and RELEASE, "set LEXSCOPE_MODEL and LEXSCOPE_RELEASE")
class RealModelTests(unittest.TestCase):
    def test_verify_command_passes_on_real_model_and_vectors(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = vm.main([str(MODEL), "--release", str(RELEASE), "--sample", "12"])
        self.assertEqual(status, 0, out.getvalue())
        self.assertIn("stored vectors vs ONNX CPU", out.getvalue())

    def test_real_files_match_manifest(self):
        self.assertEqual(vm.check_files(MODEL, vm.load_manifest()), [])

    def test_real_release_identity_matches_manifest(self):
        tag = json.loads((RELEASE / "vectors/manifest.json").read_text())
        self.assertEqual(vm.check_identity(tag, vm.load_manifest()), [])

    def test_vectors_of_another_model_are_refused(self):
        tag = json.loads((RELEASE / "vectors/manifest.json").read_text())
        tag["revision"] = "f" * 40
        with self.assertRaisesRegex(ValueError, "does not match"):
            vm.require_compatible(tag, MODEL)

    def test_other_model_folder_is_refused(self):
        other = Path(self.enterContext(tempfile.TemporaryDirectory()))
        shutil.copy(MODEL / "tokenizer.json", other)
        with self.assertRaisesRegex(ValueError, "missing file: encoder.onnx"):
            vm.require_compatible(
                json.loads((RELEASE / "vectors/manifest.json").read_text()), other
            )

    def test_hybrid_query_makes_no_network_attempt_and_needs_no_gpu_stack(self):
        script = (
            "import sys,json;from pathlib import Path;from tools.retrieval import Finder;"
            f"f=Finder(Path({str(RELEASE)!r}),Path({str(MODEL)!r}));"
            "d=f.find('termin wniesienia odwołania',5);"
            "print(json.dumps({'mode':d['mode'],'n':len(d['results']),"
            "'sem':sum('semantic' in r['matches'] for r in d['results']),"
            "'heavy':[m for m in ('torch','transformers') if m in sys.modules]}))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", RUNNER, "", "offline", "-c", script],
            capture_output=True,
            text=True,
            timeout=300,
            cwd=ROOT,
            env={**os.environ, **OFFLINE_ENV},
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(data["mode"], "hybrid")
        self.assertEqual(data["n"], 5)
        self.assertGreater(data["sem"], 0)
        self.assertEqual(data["heavy"], [])

    def test_cli_hybrid_find_offline(self):
        proc = run(
            ["--release", RELEASE, "--model", MODEL, "find", "art. 52 kp"],
            net="offline",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
