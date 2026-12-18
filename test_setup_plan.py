"""Diagnostics and the installation plan (N04, tools/setup_plan.py, SETUP.md).

Synthetic releases in temporary directories; environment probes are replaced, so the
tests behave the same on any machine (no GPU, small disk, missing packages).
"""

import contextlib
import copy
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import lexscope
from tools import setup_plan as sp

ROOT = Path(__file__).resolve().parent
TABLES = {
    "acts.sqlite": ("acts", "versions"),
    "units.sqlite": ("units",),
    "lookup.sqlite": ("metadata", "words"),
    "relations.sqlite": ("nodes", "edges"),
    "references.sqlite": ("links", "targets"),
    "notices.sqlite": ("notices", "pages"),
    "versions.sqlite": ("versions",),
    "identity.sqlite": ("releases", "units", "unit_revisions"),
    "findings.sqlite": ("findings",),
}


class FakeProbes(sp.Probes):
    def __init__(self, free=10**12, gpu=False, missing=(), writable=True):
        self.free, self.has_gpu, self.missing, self.can_write = (
            free,
            gpu,
            set(missing),
            writable,
        )

    def system(self):
        return {
            "system": "Linux",
            "release": "test",
            "machine": "x86_64",
            "platform": "t",
        }

    def python(self):
        return {
            "version": "3.12.0",
            "implementation": "CPython",
            "executable": "python",
        }

    def distribution(self, name):
        return None if name in self.missing else "1.0"

    def which(self, name):
        return None

    def disk_usage(self, path):
        return {"total_bytes": 2 * self.free + 1, "free_bytes": self.free}

    def writable(self, path):
        return self.can_write

    def memory(self):
        return {
            "total_bytes": 8 * 2**30,
            "available_bytes": 4 * 2**30,
            "method": "test",
        }

    def gpu(self):
        if self.has_gpu:
            return {"detected": True, "devices": [{"name": "Test GPU"}], "method": "t"}
        return {"detected": False, "devices": [], "method": "test"}


def make_db(path, tables):
    with contextlib.closing(sqlite3.connect(path)) as db:
        for t in tables:
            db.execute(f"CREATE TABLE {t} (x)")
        db.execute(f"INSERT INTO {tables[0]} VALUES ('x')")
        db.commit()


def make_release(target, name="R1", active=True, skip=()):
    rel = Path(target) / "releases" / name
    rel.mkdir(parents=True)
    for file, tables in TABLES.items():
        if file not in skip:
            make_db(rel / file, tables)
    (rel / "sync.json").write_text(
        json.dumps({"as_of": "2026-01-01", "selected": 2, "by_kind": {"statute": 2}})
    )
    if "vectors" not in skip:
        space = rel / "vectors" / "test-space"
        space.mkdir(parents=True)
        (rel / "vectors" / "000000000.npz").write_bytes(b"abc")
        (space / "keys.npy").write_bytes(b"k" * 16)
        (space / "manifest.json").write_text(
            json.dumps(
                {
                    "layout": "lexscope-vectors-2",
                    "model": "test/model",
                    "format": "cls-v1-416-32",
                    "chunks": 1,
                    "blocks": [
                        {
                            "file": "../000000000.npz",
                            "first": 0,
                            "chunks": 1,
                            "bytes": 3,
                        }
                    ],
                    "keys": {"file": "keys.npy", "bytes": 16},
                }
            )
        )
    if active:
        (Path(target) / "releases" / "ACTIVE").write_text(name + "\n")
    return rel


def make_model(target):
    """A tiny model folder described by its own lexscope-model.json (verify_model)."""
    model = Path(target) / "models" / "mmlw"
    model.mkdir(parents=True)
    (model / "tokenizer.json").write_bytes(b"12345")
    (model / "encoder.onnx").write_bytes(b"onnx")
    (model / "lexscope-model.json").write_text(
        json.dumps(
            {
                "model": "test/model",
                "revision": "r1",
                "files": {
                    "tokenizer.json": {
                        "size": 5,
                        "sha256": "0",
                        "origin": "upstream",
                        "profile": "runtime",
                    },
                    "encoder.onnx": {
                        "size": 999,
                        "sha256": "0",
                        "origin": "export",
                        "profile": "runtime",
                    },
                },
            }
        )
    )
    return model


def snapshot(folder):
    """Every path below folder with type, bytes and mtime: detects any write."""
    out = {}
    for base, dirs, files in os.walk(folder):
        for name in dirs + files:
            p = Path(base, name)
            st = p.lstat()
            data = p.read_bytes() if p.is_file() else None
            out[str(p.relative_to(folder))] = (
                st.st_mode,
                st.st_size,
                st.st_mtime_ns,
                data,
            )
    return out


def run(argv, probes=None):
    """lexscope.py in process; returns (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(sys, "argv", ["lexscope.py", *argv]),
        patch.object(sp, "PROBES", probes or FakeProbes()),
        contextlib.redirect_stdout(out),
        contextlib.redirect_stderr(err),
    ):
        try:
            lexscope.main()
            code = 0
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


def run_json(argv, probes=None):
    code, out, _ = run([*argv, "--json"], probes)
    return code, json.loads(out)  # the whole stdout is exactly one JSON object


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "dane użytkownika"
        self.target.mkdir()
        self.db = ["--db", str(self.target / "law.sqlite")]

    def setup_cmd(self, *flags, probes=None):
        return run_json(
            [*self.db, "setup", "--dry-run", "--target", str(self.target), *flags],
            probes,
        )


class TestCatalogue(unittest.TestCase):
    def test_unknown_sizes_are_explicit(self):
        cat = sp.load_catalogue()
        for cid, comp in cat["components"].items():
            self.assertTrue(comp.get("licence"), cid)
            self.assertTrue(comp.get("provenance"), cid)
            if cid == "model":  # S08: the producer's pinned revision, never repackaged
                src = comp["source"]
                self.assertEqual(src["status"], "producer_download")
                self.assertIn(src["revision"], src["url"])
                self.assertFalse(src["redistributed_by_lexscope"])
                self.assertGreater(comp["sizes"]["transfer"]["bytes"], 0)
                continue
            self.assertIsNone(comp["source"]["url"], cid)  # nothing is published yet
            self.assertIn(
                comp["source"]["status"], ("github_release", "not_implemented")
            )
            if comp["source"]["status"] == "github_release":  # S10: from project.json
                repo = json.loads(
                    (ROOT / "tools" / "project.json").read_text(encoding="utf-8")
                )["repository_url"]
                self.assertEqual(
                    comp["source"]["url_template"],
                    repo + "/releases/download/{tag}/{file}",
                )
            for kind in ("transfer", "unpacked", "peak_update"):
                size = comp["sizes"][kind]
                if size["bytes"] is None:
                    self.assertTrue(size["reason"], (cid, kind))
        # The only known size comes from the tracked model manifest, not this machine.
        model = cat["components"]["model"]["sizes"]["unpacked"]
        self.assertEqual(model["source"], "tools/model_manifest.json (pliki runtime)")
        self.assertGreater(model["bytes"], 0)
        for p in cat["profiles"].values():
            self.assertTrue(set(p["components"]) <= set(cat["components"]))

    def test_exit_codes_are_stable(self):
        self.assertEqual(
            sp.EXIT,
            {
                "ok": 0,
                "error": 1,
                "usage": 2,
                "blocked": 3,
                "partial": 4,
                "integrity": 5,
                "interrupted": 6,
                "cancelled": 7,
            },
        )


class TestDoctor(Base):
    def test_no_gpu_is_normal(self):
        make_release(self.target)
        code, r = run_json([*self.db, "doctor", "--target", str(self.target)])
        self.assertEqual(code, 0, r["problems"])
        self.assertTrue(r["ok"])
        self.assertFalse(r["environment"]["gpu"]["detected"])
        self.assertIn("gpu_absent", [i["code"] for i in r["info"]])
        self.assertEqual(r["installation"]["components"]["acts"]["state"], "complete")
        # A plan with --device auto stays on CPU; asking for a GPU that is absent blocks.
        code, s = self.setup_cmd("--device", "auto")
        self.assertEqual(s["plan"]["device"]["query"], "cpu")
        self.assertIsNone(s["plan"]["device"]["vector_build"])
        code, s = self.setup_cmd("--device", "gpu")
        self.assertEqual(code, 3)
        self.assertIn("gpu_not_found", [p["code"] for p in s["plan"]["problems"]])
        code, s = self.setup_cmd("--device", "gpu", probes=FakeProbes(gpu=True))
        self.assertEqual(code, 0)
        self.assertEqual(s["plan"]["device"]["vector_build"], "gpu")

    def test_missing_dependencies_and_unwritable_target(self):
        probes = FakeProbes(missing={"mcp", "onnxruntime"}, writable=False)
        code, r = run_json([*self.db, "doctor", "--target", str(self.target)], probes)
        self.assertEqual(code, 3)
        codes = [p["code"] for p in r["problems"]]
        self.assertIn("dependency_missing", codes)
        self.assertIn("target_not_writable", codes)
        self.assertFalse(
            r["environment"]["dependencies"]["extras"]["semantic"]["installed"]
        )
        self.assertIn("no_release", [w["code"] for w in r["warnings"]])
        code, s = self.setup_cmd("--offline", probes=probes)
        self.assertEqual(code, 3)
        codes = [p["code"] for p in s["plan"]["problems"]]
        self.assertIn("offline_missing_dependencies", codes)
        self.assertIn("target_not_writable", codes)

    def test_incomplete_installation(self):
        rel = make_release(self.target, skip=("units.sqlite",))
        lookup = rel / "lookup.sqlite"
        lookup.write_bytes(lookup.read_bytes()[:-512])  # half-copied file
        (rel / "relations.sqlite-journal").write_bytes(b"j")  # interrupted write
        (rel / "findings.sqlite.tmp").write_bytes(b"t")
        (rel / "versions.sqlite").write_bytes(b"")
        (rel / "notices.sqlite").write_bytes(b"not a database at all" * 10)
        make_db(rel / "references.sqlite.new", ("x",))
        (rel / "references.sqlite").unlink()
        make_db(rel / "references.sqlite", ("links",))  # table targets missing
        (rel / "vectors" / "test-space" / "manifest.json").unlink()
        code, st = run_json([*self.db, "status", "--target", str(self.target)])
        self.assertEqual(code, 0)  # status reports, it does not judge
        idx = st["installation"]["indexes"]
        self.assertEqual(idx["acts"]["state"], "ok")
        self.assertEqual(idx["units"]["state"], "missing")
        self.assertEqual(idx["lookup"]["state"], "incomplete")
        self.assertIn("obcięty", idx["lookup"]["reason"])
        self.assertEqual(idx["relations"]["state"], "incomplete")
        self.assertIn("-journal", idx["relations"]["reason"])
        self.assertEqual(idx["findings"]["state"], "incomplete")
        self.assertEqual(idx["versions"]["state"], "incomplete")
        self.assertEqual(idx["notices"]["state"], "incomplete")
        self.assertIn("targets", idx["references"]["reason"])
        self.assertEqual(idx["vectors"]["state"], "incomplete")
        comps = st["installation"]["components"]
        self.assertEqual(comps["acts"]["state"], "partial")
        code, r = run_json([*self.db, "doctor", "--target", str(self.target)])
        self.assertEqual(code, 3)
        self.assertIn("index_incomplete", [p["code"] for p in r["problems"]])
        code, s = self.setup_cmd("--profile", "extended")
        actions = {c["id"]: c["action"] for c in s["plan"]["components"]}
        self.assertEqual(actions["acts"], "repair")
        self.assertEqual(actions["history"], "repair")
        self.assertEqual(actions["vectors"], "leave")  # never removed

    def test_old_release_is_listed(self):
        make_release(self.target, "R0", active=False)
        make_release(self.target, "R1")
        code, st = run_json([*self.db, "status", "--target", str(self.target)])
        rels = {r["name"]: r for r in st["installation"]["releases"]}
        self.assertFalse(rels["R0"]["active"])
        self.assertTrue(rels["R1"]["active"])
        self.assertEqual(rels["R1"]["as_of"], "2026-01-01")
        self.assertEqual(st["installation"]["release_source"], "ACTIVE")
        code, st = run_json(
            [
                *self.db,
                "--release",
                str(self.target / "releases/R0"),
                "status",
                "--target",
                str(self.target),
            ]
        )
        self.assertEqual(st["installation"]["release_source"], "--release")
        code, st = run_json(
            [*self.db, "--release", str(self.target / "nope"), "status"]
        )
        self.assertEqual(code, 1)
        self.assertEqual(st["error"]["code"], "error")


class TestPlan(Base):
    def test_not_enough_disk(self):
        # The model size is known from tools/model_manifest.json; 1 MB cannot hold it.
        code, s = self.setup_cmd("--embeddings", "on", probes=FakeProbes(free=10**6))
        self.assertEqual(code, 3)
        self.assertFalse(s["ok"])
        disk = s["plan"]["disk"]
        self.assertEqual(disk["verdict"], "insufficient")
        self.assertGreater(disk["required_known_bytes"], disk["free_bytes"])
        self.assertIn("disk_insufficient", [p["code"] for p in s["plan"]["problems"]])
        # Only unknown sizes: the verdict is unknown, never guessed as enough.
        code, s = self.setup_cmd(probes=FakeProbes(free=10**6))
        self.assertEqual(code, 0)
        self.assertEqual(s["plan"]["disk"]["verdict"], "unknown")
        self.assertEqual(
            s["plan"]["totals"]["transfer"]["unknown_components"], ["acts", "findings"]
        )
        self.assertIsNone(s["plan"]["totals"]["transfer"]["bytes"])

    def test_profiles(self):
        def selected(*flags):
            code, s = self.setup_cmd(*flags)
            self.assertEqual(code, 0, s)
            return [c["id"] for c in s["plan"]["components"] if c["selected"]]

        self.assertEqual(selected(), ["acts", "findings"])  # default basic
        self.assertEqual(
            selected("--profile", "extended"), ["acts", "findings", "history"]
        )
        self.assertEqual(
            selected("--profile", "research"), ["acts", "findings", "history"]
        )
        self.assertEqual(
            selected("--profile", "manual", "--component", "findings"),
            ["acts", "findings"],  # findings require acts
        )
        _code, s = self.setup_cmd()
        self.assertEqual(
            s["plan"]["choices"]["defaults"], ["profile", "embeddings", "device", "mcp"]
        )

    def test_judgments_need_an_explicit_source(self):
        code, s = self.setup_cmd("--profile", "research")
        self.assertNotIn(
            "judgments", [c["id"] for c in s["plan"]["components"] if c["selected"]]
        )
        self.assertIn(
            "judgments_not_selected", [w["code"] for w in s["plan"]["warnings"]]
        )
        code, s = self.setup_cmd("--profile", "research", "--judgments-source", "saos")
        comp = {c["id"]: c for c in s["plan"]["components"]}["judgments"]
        self.assertTrue(comp["selected"])
        self.assertEqual(comp["judgment_sources"][0]["id"], "saos")
        step = next(x for x in s["plan"]["steps"] if x["id"] == "install_judgments")
        # N08: the real state of the chosen source, a --plan command, no download
        self.assertEqual(step["status"], "experimental")
        self.assertTrue(step["sources"][0]["experimental"])
        self.assertFalse(step["sources"][0]["automatic_downloads"])
        self.assertNotIn("accept-unverified", step["command"])
        self.assertFalse(step["network"])
        self.assertIn("sync judgments --source saos", step["command"])
        self.assertIn("--plan", step["command"])
        self.assertEqual(step["sources"][0]["availability"], "mock_tested")
        self.assertFalse((self.target / "judgments").exists())
        code, s = self.setup_cmd("--profile", "research", "--judgments-source", "kio")
        step = next(x for x in s["plan"]["steps"] if x["id"] == "install_judgments")
        self.assertEqual((step["status"], step["command"]), ("unavailable", None))
        self.assertIn("judgments", s["plan"]["unavailable"])
        for flags, param in (
            (
                ("--profile", "basic", "--judgments-source", "saos"),
                "--judgments-source",
            ),
            (
                ("--profile", "extended", "--judgments-source", "kio"),
                "--judgments-source",
            ),
            (("--profile", "manual", "--component", "judgments"), "--judgments-source"),
            (
                (
                    "--profile",
                    "manual",
                ),
                "--component",
            ),
            (
                (
                    "--component",
                    "acts",
                ),
                "--component",
            ),
            (("--profile", "manual", "--component", "model"), "--embeddings"),
        ):
            code, s = self.setup_cmd(*flags)
            self.assertEqual(code, 2, flags)
            self.assertEqual(s["error"]["parameter"], param, flags)

    def test_embeddings_auto_and_measured_sizes(self):
        make_release(self.target)
        code, s = self.setup_cmd("--embeddings", "auto")
        self.assertEqual(s["plan"]["embeddings"]["resolved"], "off")  # no model
        make_model(self.target)
        code, s = self.setup_cmd("--embeddings", "auto", "--profile", "extended")
        self.assertEqual(code, 0, s)
        plan = s["plan"]
        self.assertEqual(plan["embeddings"]["resolved"], "on")
        comps = {c["id"]: c for c in plan["components"]}
        self.assertEqual(comps["model"]["action"], "keep")
        self.assertEqual(comps["vectors"]["action"], "keep")
        self.assertEqual(comps["model"]["selected_by"], "--embeddings")
        acts = comps["acts"]
        self.assertEqual(acts["action"], "keep")
        self.assertIsNone(acts["sizes"]["transfer"]["bytes"])
        self.assertEqual(acts["sizes"]["transfer"]["status"], "unknown")
        measured = acts["measured_locally"]
        self.assertEqual(measured["basis"], "measured_locally")
        rel = self.target / "releases/R1"
        want = sum(
            (rel / f).stat().st_size
            for f in ("acts.sqlite", "units.sqlite", "lookup.sqlite")
            + ("identity.sqlite", "versions.sqlite", "relations.sqlite")
            if (rel / f).exists()
        )
        self.assertEqual(measured["bytes"], want)
        self.assertEqual(plan["disk"]["verdict"], "ok")  # nothing to install
        # Without the semantic extra auto stays off and says why.
        _code, s = self.setup_cmd(
            "--embeddings", "auto", probes=FakeProbes(missing={"onnxruntime"})
        )
        self.assertEqual(s["plan"]["embeddings"]["resolved"], "off")
        self.assertIn("semantic", " ".join(s["plan"]["embeddings"]["reasons"]))

    def test_n05_target_flags(self):
        code, s = self.setup_cmd(
            "--profile",
            "extended",
            "--embeddings",
            "auto",
            "--device",
            "auto",
            "--mcp",
            "codex",
            "--non-interactive",
        )
        self.assertEqual(code, 0)
        plan = s["plan"]
        self.assertTrue(plan["can_execute"])
        self.assertEqual(plan["executable_steps"], [])  # no local package given
        self.assertIn("sources_not_published", plan["blocked_by"])
        self.assertFalse(plan["mcp"]["writes_config"])
        self.assertIn("[mcp_servers.lexscope]", plan["mcp"]["preview"])
        self.assertIn("configure_mcp", [x["id"] for x in plan["steps"]])
        self.assertNotIn("non_interactive", plan["choices"])  # how, not what

    def test_build_plan_is_pure(self):
        make_release(self.target)
        cat = sp.load_catalogue()
        env = sp.detect_environment(self.target, FakeProbes())
        inst = sp.inspect_installation(self.target, cat, sample_db=self.target / "x")
        choices = sp.Choices(profile="extended", embeddings="auto", mcp="codex")
        frozen = copy.deepcopy((env, inst, cat))
        first = sp.build_plan(env, inst, choices, cat)
        self.assertEqual(frozen, (env, inst, cat))
        self.assertEqual(first, sp.build_plan(env, inst, choices, cat))
        json.dumps(first)  # JSON-ready

    def test_execution_without_packages_changes_nothing(self):
        code, out, _ = run(["setup", "--profile", "basic", "--json"])
        self.assertEqual(code, 2)  # an installation never guesses its target
        self.assertEqual(json.loads(out)["error"]["parameter"], "--target")
        code, out, _ = run(
            ["setup", "--profile", "basic", "--target", str(self.target), "--json"]
        )
        self.assertEqual(code, 4)  # partial: nothing published, no local package
        r = json.loads(out)
        self.assertEqual(r["execution"]["components"]["acts"], "unavailable")
        self.assertIsNone(r["execution"]["state_file"])
        self.assertEqual(list(self.target.iterdir()), [])

    def test_text_output_is_polish(self):
        code, out, _ = run(
            [*self.db, "setup", "--dry-run", "--target", str(self.target)]
        )
        self.assertEqual(code, 0)
        self.assertIn("Plan (bez zmian w systemie)", out)
        self.assertIn("nieznany", out)


class TestNoSideEffects(Base):
    def test_nothing_written_and_no_network(self):
        make_release(self.target, "R0", active=False)
        rel = make_release(self.target)
        (rel / "relations.sqlite-journal").write_bytes(b"j")
        make_model(self.target)
        make_db(self.target / "law.sqlite", ("versions", "idx"))
        before = snapshot(self.target)
        calls = []

        def blocked(*args, **kw):
            calls.append(args)
            raise OSError("network blocked in test")

        class Real(sp.Probes):  # real probes, except the GPU query
            def gpu(self):
                return {"detected": False, "devices": [], "method": "test"}

        with (
            patch.object(socket.socket, "connect", blocked),
            patch.object(socket, "create_connection", blocked),
            patch.object(socket, "getaddrinfo", blocked),
        ):
            for argv in (
                ["doctor"],
                ["status"],
                ["setup", "--dry-run", "--profile", "research"],
                ["setup", "--dry-run", "--profile", "extended", "--embeddings", "on"],
                [
                    "setup",
                    "--dry-run",
                    "--profile",
                    "research",
                    "--judgments-source",
                    "saos",
                ],
                ["setup", "--dry-run", "--embeddings", "auto", "--mcp", "codex"],
                ["setup", "--profile", "basic"],
            ):
                code, out, _ = run(
                    [*self.db, *argv, "--target", str(self.target), "--json"], Real()
                )
                json.loads(out)
                self.assertIn(code, (0, 3, 4), argv)
        self.assertEqual(calls, [])
        self.assertEqual(snapshot(self.target), before)

    def test_missing_target_is_not_created(self):
        target = self.target / "nowy katalog"
        code, s = run_json(["setup", "--dry-run", "--target", str(target)])
        self.assertEqual(code, 0)
        self.assertTrue(s["environment"]["target"]["will_create"])
        self.assertFalse(target.exists())

    def test_cli_subprocess_closed_stdin(self):
        """Real process, stdin closed: one JSON object, stable exit codes, no prompt."""
        for argv, want in (
            (["setup", "--profile", "basic", "--json"], 4),
            (
                [
                    "setup",
                    "--dry-run",
                    "--profile",
                    "basic",
                    "--judgments-source",
                    "saos",
                    "--json",
                ],
                2,
            ),
        ):
            p = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "lexscope.py"),
                    *argv,
                    "--target",
                    str(self.target),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(p.returncode, want, p.stderr)
            self.assertIn("exit_code", json.loads(p.stdout))
        self.assertEqual(list(self.target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
