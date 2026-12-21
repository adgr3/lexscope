"""B06: installer consents, progress and the stdout/stderr contract, MCP entries that name
the installation (merge with backup, no duplicates, update from a beta.1 layout), selftest
parts, uninstall of LexScope's own files only, and the source ZIP of a release.

Synthetic packages from test_installer (TEST key of this run), temporary HOME, APPDATA
and LOCALAPPDATA with spaces and Polish letters; the real HOME is checked untouched.
No network, no model.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import test_installer as ti
from test_mcp_config import REAL_HOME, real_home_backups
from test_setup_plan import FakeProbes, run
from tools import installer, lifecycle, pipeline, progress
from tools import mcp_config as mc
from tools import packages as pk
from tools import release_dist as rd
from tools import setup_plan as sp

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
FIX = ti.FIX


def setUpModule():
    ti.setUpModule()


def tearDownModule():
    ti.tearDownModule()


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.tmp / "Zażółć gęślą" / "LexScope"
        self.home = self.tmp / "dom użytkownika"
        self.home.mkdir()
        env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "APPDATA": str(self.tmp / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(self.tmp / "AppData" / "Local"),
        }
        self.enterContext(mock.patch.dict(os.environ, env))
        os.environ.pop("CODEX_HOME", None)
        self.assertNotEqual(Path.home().absolute(), REAL_HOME)
        self.backups_before = real_home_backups()
        self.target = self.base / "data"
        self.dev = ["--dev", "--dev-trust-key", FIX["key_hex"]]

    def tearDown(self):
        self.assertEqual(real_home_backups(), self.backups_before)

    def install(self, *extra, dirs=None):
        flags = ["--target", str(self.target), "--profile", "extended"]
        for d in dirs or [FIX["pkgs"]]:
            flags += ["--package-dir", str(d)]
        code, out, err = run(["setup", *flags, *self.dev, "--non-interactive", *extra, "--json"])  # fmt: skip
        r = json.loads(out)
        self.assertIn(code, (0, 4), r)
        return r, err

    def active(self, target=None):
        return pipeline.active(Path(target or self.target) / "releases" / "ACTIVE")

    def cli(self, *argv):
        env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
        return subprocess.run(
            [sys.executable, CLI, *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
            check=False,
            env=env,
        )

    def codex(self):
        return self.home / ".codex" / "config.toml"


class Consents(Env):
    """Simple text mode: the plan, one consent, then a separate one for the client."""

    OTHER = '[mcp_servers.other]\ncommand = "other"\nargs = []\n'

    def interactive(self, answers, *extra):
        a = installer.parse_setup(
            ["--target", str(self.target), "--profile", "extended"]
            + ["--package-dir", str(FIX["pkgs"]), *self.dev, *extra]
        )
        a.json = False
        asked, said = [], []

        def ask(prompt):
            asked.append(prompt)
            return answers[len(asked) - 1]

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sp.main(a, FakeProbes(), ask=ask, say=said.append, tty=True)
        return code, asked, "\n".join(said), err.getvalue()

    def test_one_consent_then_a_separate_client_consent(self):
        self.codex().parent.mkdir()
        self.codex().write_text(self.OTHER, encoding="utf-8")
        code, asked, said, err = self.interactive(["t", "t"], "--mcp", "codex")
        self.assertEqual(code, 0, said)
        self.assertEqual(len(asked), 2)
        self.assertTrue(asked[0].startswith("Wykonać ten plan?"), asked)
        self.assertIn("Dodać LexScope do Codex", asked[1])
        self.assertIn("ponownym uruchomieniu", said)
        self.assertIn("Etap 1/3: instaluję przepisy", err)
        doc = tomllib.loads(self.codex().read_text(encoding="utf-8"))
        entry = doc["mcp_servers"].pop("lexscope")
        self.assertEqual(doc, tomllib.loads(self.OTHER))
        self.assertEqual(entry["args"][-3:], ["--target", str(self.target), "mcp"])
        backups = [p for p in self.codex().parent.iterdir() if mc.BACKUP in p.name]
        self.assertEqual(len(backups), 1)

    def test_declined_client_consent_leaves_the_config(self):
        code, asked, said, _ = self.interactive(["t", "n"], "--mcp", "codex")
        self.assertEqual(code, 0, said)
        self.assertEqual(len(asked), 2)
        self.assertFalse(self.codex().exists())
        self.assertIsNotNone(self.active())

    def test_declined_plan_changes_nothing_and_asks_once(self):
        code, asked, _, _ = self.interactive(["n"], "--mcp", "codex")
        self.assertEqual(code, 7)
        self.assertEqual(len(asked), 1)
        self.assertFalse(self.base.exists())
        self.assertEqual(list(self.home.iterdir()), [])


class Contract(Env):
    """Machine result alone on stdout, short progress on stderr, a hint on failure."""

    def test_stdout_is_one_json_object_and_progress_is_on_stderr(self):
        p = self.cli(
            "setup", "--target", str(self.target), "--profile", "extended",
            "--package-dir", str(FIX["pkgs"]), *self.dev, "--non-interactive", "--json",
        )  # fmt: skip
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)  # the whole stdout
        self.assertEqual(r["schema"], "lexscope-setup-1")
        self.assertNotIn('"schema"', p.stderr)
        for line in (
            "Etap 1/3: instaluję przepisy",
            "Przygotowuję wyszukiwanie",
            "Gotowe.",
        ):
            self.assertIn(line, p.stderr)
        self.assertLess(len(p.stderr.splitlines()), 40)  # no flood
        self.assertEqual(r["execution"]["mcp"], {"client": "none", "status": "skipped", "writes_config": False})  # fmt: skip

    def test_errors_carry_a_concrete_hint(self):
        p = self.cli("setup", "--target", str(self.target), "--json")
        self.assertEqual(p.returncode, 2)
        err = json.loads(p.stdout)["error"]
        self.assertEqual(err["parameter"], "--profile")
        self.assertTrue(err["hint"])
        r = sp.envelope("setup", "error", error={"code": "download_interrupted", "message": "x"})  # fmt: skip
        self.assertIn("wznowi", r["error"]["hint"])
        r = sp.envelope("setup", "integrity", error={"code": "x", "message": "y"})
        self.assertIn("Zatrzymaj się", r["error"]["hint"])
        p = self.cli("setup", "--target", str(self.target))
        self.assertIn("Co dalej:", p.stderr)

    def test_meter_and_heartbeat_are_short(self):
        lines = []
        m = progress.Meter("acts.tar.xz", 10_000_000, log=lines.append, every=0)
        for _ in range(4):
            m.add(2_500_000)
        m.done()
        self.assertIn("pobrano 10,0 MB z 10,0 MB (100%) acts.tar.xz", lines[-2])
        self.assertTrue(lines[-1].startswith("  pobrano 10,0 MB acts.tar.xz w"))
        beats = []
        with progress.heartbeat("spis słów", beats.append, every=0.05):
            import time

            time.sleep(0.3)
        self.assertTrue(beats)
        self.assertIn("spis słów: nadal pracuję", beats[0])
        n = len(beats)
        time.sleep(0.15)
        self.assertEqual(len(beats), n)  # stopped with the block


class Entries(Env):
    """The entry names the installation; merge keeps others, never duplicates."""

    def test_entry_survives_an_update_and_a_second_write_changes_nothing(self):
        self.install()
        p = self.cli("mcp-config", "codex", "--target", str(self.target), "--write", "--json")  # fmt: skip
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        r = json.loads(p.stdout)
        self.assertEqual(r["write"]["status"], "written")
        self.assertFalse(r["client_app"]["visible_verified"])
        self.assertTrue(r["client_app"]["restart_needed"])
        entry = tomllib.loads(self.codex().read_text(encoding="utf-8"))["mcp_servers"]["lexscope"]  # fmt: skip
        self.assertNotIn("--release", entry["args"])
        first = self.active()
        before = self.session(entry)
        self.install(dirs=[FIX["pkgs"], FIX["newer"]])  # update: a new active release
        self.assertNotEqual(self.active(), first)
        after = self.session(entry)
        self.assertEqual(before[0], after[0])  # same tools
        self.assertTrue(after[1])
        p = self.cli("--target", str(self.target), "mcp-config", "codex", "--write", "--json")  # fmt: skip
        self.assertEqual(json.loads(p.stdout)["write"]["status"], "unchanged")
        self.assertEqual(len(list(self.codex().parent.iterdir())), 1)  # no backup

    def session(self, entry):
        import anyio
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=entry["command"], args=entry["args"], env=dict(os.environ)
        )

        async def go():
            with open(os.devnull, "w") as log:  # noqa: ASYNC230
                async with (
                    stdio_client(params, log) as (r, w),
                    ClientSession(r, w) as s,
                ):
                    await s.initialize()
                    tools = sorted(t.name for t in (await s.list_tools()).tools)
                    found = await s.call_tool("find_units", {"query": ti.QUERY})
                    rows = found.structuredContent["results"]
                    got = await s.call_tool("get_unit", {"unit_id": rows[0]["unit_id"]})
                    self.assertFalse(got.isError)
                    return tools, rows

        return anyio.run(go)

    def test_existing_entry_under_another_name_is_reused(self):
        cfg = self.codex()
        cfg.parent.mkdir()
        old = mc.server_entry("/stary py/python", release=self.tmp / "rel ż")
        cfg.write_text(
            mc.snippet("codex", old, "lexscope-beta1") + '\n[mcp_servers.inne]\ncommand = "x"\n',
            encoding="utf-8",
        )  # fmt: skip
        p = self.cli("mcp-config", "codex", "--target", str(self.target), "--write", "--json")  # fmt: skip
        self.assertEqual(p.returncode, 0, p.stdout)
        r = json.loads(p.stdout)
        self.assertEqual(r["mcp"]["name"], "lexscope-beta1")
        self.assertTrue(any("istniejący wpis" in w for w in r["warnings"]))
        doc = tomllib.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(sorted(doc["mcp_servers"]), ["inne", "lexscope-beta1"])
        args = doc["mcp_servers"]["lexscope-beta1"]["args"]
        self.assertEqual(args[1:3], ["--target", str(self.target)])
        self.assertTrue(r["write"]["backup"])

    def test_foreign_server_with_our_name_is_refused(self):
        cfg = self.home / ".gemini" / "config" / "mcp_config.json"
        cfg.parent.mkdir(parents=True)
        before = {"mcpServers": {"lexscope": {"command": "npx", "args": ["inny"]}}}
        cfg.write_text(json.dumps(before), encoding="utf-8")
        p = self.cli("mcp-config", "antigravity", "--target", str(self.target), "--write", "--json")  # fmt: skip
        self.assertEqual(p.returncode, 3, p.stdout)
        self.assertEqual(json.loads(p.stdout)["write"]["code"], "name_taken")
        self.assertEqual(json.loads(cfg.read_text(encoding="utf-8")), before)
        self.assertEqual(len(list(cfg.parent.iterdir())), 1)

    def test_two_lexscope_entries_are_reported(self):
        cfg = self.home / ".claude.json"
        e = mc.server_entry("py", target=self.tmp / "a")
        cfg.write_text(json.dumps({"mcpServers": {"lexscope": e, "lex2": e}}), encoding="utf-8")  # fmt: skip
        p = self.cli("mcp-config", "claude", "--target", str(self.target), "--json")
        r = json.loads(p.stdout)
        self.assertEqual(r["mcp"]["other_lexscope_entries"], ["lex2"])
        self.assertTrue(any("inne wpisy LexScope" in w for w in r["warnings"]))

    def test_remove_keeps_everything_else(self):
        text = '# moje\n[a]\nx = 1\n\n[mcp_servers.lexscope]\ncommand = "p"\nargs = ["lexscope.py", "mcp"]\n\n# dalej\n[mcp_servers.b]\ncommand = "b"\n'  # fmt: skip
        cfg = self.tmp / "c.toml"
        cfg.write_text(text, encoding="utf-8")
        r = mc.remove("codex", cfg, "lexscope")
        self.assertEqual(r["status"], "removed")
        doc = tomllib.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(doc, {"a": {"x": 1}, "mcp_servers": {"b": {"command": "b"}}})
        self.assertIn("# dalej", cfg.read_text(encoding="utf-8"))
        self.assertEqual(Path(r["backup"]).read_text(encoding="utf-8"), text)
        self.assertEqual(mc.remove("codex", cfg, "lexscope")["status"], "absent")


def fake_code(folder):
    """An unpacked code folder: lexscope.py, pyproject, .venv and the bootstrap."""
    folder.mkdir(parents=True)
    shutil.copy(ROOT / "lexscope.py", folder / "lexscope.py")
    shutil.copy(ROOT / "pyproject.toml", folder / "pyproject.toml")
    (folder / ".venv" / "bin").mkdir(parents=True)
    (folder / ".venv" / "bin" / "python").write_text("")
    (folder / "data" / "bootstrap" / "uv").mkdir(parents=True)
    (folder / "data" / "bootstrap" / "last.json").write_text("{}")
    return folder


class Beta1Layout(Env):
    """beta.1: code in ~/lexscope, data in ~/lexscope/data, entry with --release."""

    def test_update_converts_the_entry_and_uninstall_takes_the_old_folder(self):
        legacy = fake_code(self.home / "lexscope")
        self.target = legacy / "data"
        self.install()
        old = mc.server_entry(str(legacy / ".venv/bin/python"), release=self.active())
        old["args"][0] = str(legacy / "lexscope.py")
        self.codex().parent.mkdir()
        self.codex().write_text(mc.snippet("codex", old), encoding="utf-8")
        r = json.loads(
            self.cli("clients", "--target", str(self.target), "--json").stdout
        )
        codex = {c["client"]: c for c in r["clients"]}["codex"]
        self.assertIn("codex", r["detected"])
        found = codex["entries"]["lexscope"]
        self.assertIn("fixed_release", found["problems"])
        self.assertTrue(found["this_installation"])
        r, _ = self.install(dirs=[FIX["pkgs"], FIX["newer"]])  # beta.2 over beta.1
        self.assertEqual(r["execution"]["components"]["acts"], "updated")
        self.assertEqual(r["execution"]["components"]["findings"], "kept")
        p = self.cli("mcp-config", "codex", "--target", str(self.target), "--write", "--json")  # fmt: skip
        self.assertEqual(json.loads(p.stdout)["write"]["status"], "written")
        servers = tomllib.loads(self.codex().read_text(encoding="utf-8"))["mcp_servers"]
        self.assertEqual(list(servers), ["lexscope"])
        self.assertEqual(
            servers["lexscope"]["args"][1:3], ["--target", str(self.target)]
        )
        new_code = fake_code(self.base / "lexscope-0.1.0-beta.2")
        plan = lifecycle.uninstall_plan(self.target, new_code)
        code = {Path(c["path"]): c for c in plan["code"]}
        self.assertTrue(code[legacy]["remove"], code[legacy])
        self.assertTrue(code[new_code]["remove"])
        self.assertEqual([m["action"] for m in plan["mcp_entries"]], ["remove"])
        self.assertIn(str(legacy), plan["finish"]["paths"])  # also beside a whole base


class Uninstall(Env):
    def prepare(self):
        self.code = fake_code(self.base / "lexscope-0.1.0-beta.2")
        (self.base / "lexscope-0.1.0-beta.2-source.zip").write_bytes(b"zip")
        (self.base / "lexscope-0.1.0-beta.2-source.zip.sha256").write_text("x  y\n")
        self.install()
        mine = mc.server_entry(str(self.code / ".venv/bin/python"), target=self.target)
        other = mc.server_entry("py", target=self.tmp / "inna instalacja")
        self.codex().parent.mkdir()
        self.codex().write_text(
            mc.snippet("codex", mine) + '\n[mcp_servers.x]\ncommand = "x"\n',
            encoding="utf-8",
        )
        gem = self.home / ".gemini" / "config" / "mcp_config.json"
        gem.parent.mkdir(parents=True)
        gem.write_text(
            json.dumps({"mcpServers": {"lexscope": other}}), encoding="utf-8"
        )
        return gem

    def tree(self):
        return sorted(str(p) for p in self.tmp.rglob("*"))

    def test_dry_run_and_consent_change_nothing(self):
        self.prepare()
        before = self.tree()
        r = lifecycle.run_uninstall(self.target, True, False, code_root=self.code)
        self.assertEqual(r["exit_code"], 0)
        self.assertGreater(r["plan"]["bytes"], 0)
        r = lifecycle.run_uninstall(self.target, False, False, code_root=self.code)
        self.assertEqual((r["exit_code"], r["error"]["code"]), (3, "uninstall_consent"))
        self.assertEqual(self.tree(), before)

    def test_removes_only_own_files_and_entries(self):
        gem = self.prepare()
        notes = self.target / "moje notatki.txt"
        notes.write_text("zostaje", encoding="utf-8")
        gem_before = gem.read_text(encoding="utf-8")
        r = lifecycle.run_uninstall(self.target, False, True, code_root=self.code)
        self.assertEqual(r["exit_code"], 0, r)
        self.assertEqual(
            sorted(p.name for p in self.target.iterdir()), ["moje notatki.txt"]
        )
        servers = tomllib.loads(self.codex().read_text(encoding="utf-8"))["mcp_servers"]
        self.assertEqual(list(servers), ["x"])
        self.assertEqual(len([p for p in self.codex().parent.iterdir() if mc.BACKUP in p.name]), 1)  # fmt: skip
        self.assertEqual(gem.read_text(encoding="utf-8"), gem_before)  # other install
        finish = r["plan"]["finish"]
        self.assertEqual(finish["paths"], [str(self.code)])  # the base keeps the notes
        self.assertIn("Remove-Item -LiteralPath '", finish["powershell"])
        subprocess.run(["sh", "-c", finish["posix"]], check=True)
        self.assertFalse(self.code.exists())
        self.assertTrue(notes.is_file())

    def test_whole_installation_folder_when_nothing_else_is_there(self):
        self.prepare()
        (self.target / "sync" / "gen-0001").mkdir(parents=True)  # beta.3 sync overlay
        (self.target / "sync" / "state.json").write_text("{}", encoding="utf-8")
        r = lifecycle.run_uninstall(self.target, False, True, code_root=self.code)
        self.assertEqual(r["plan"]["finish"]["paths"], [str(self.base)])
        self.assertFalse(self.target.exists())
        subprocess.run(["sh", "-c", r["plan"]["finish"]["posix"]], check=True)
        self.assertFalse(self.base.exists())
        self.assertTrue(self.base.parent.is_dir())

    def test_old_code_folders_beside_go_too(self):
        self.prepare()
        old = fake_code(self.base / "lexscope-0.1.0-beta.1")  # kept by an update
        plan = lifecycle.uninstall_plan(self.target, self.code)
        code = {Path(c["path"]): c for c in plan["code"]}
        self.assertTrue(code[old]["remove"] and code[self.code]["remove"])
        self.assertEqual(plan["finish"]["paths"], [str(self.base)])
        (old / "data" / "moje").mkdir()
        plan = lifecycle.uninstall_plan(self.target, self.code)
        code = {Path(c["path"]): c for c in plan["code"]}
        self.assertEqual(code[old]["keep_reason"], "unknown_files")
        self.assertEqual(plan["finish"]["paths"], [str(self.code)])

    def test_git_checkout_and_unknown_files_are_kept(self):
        self.prepare()
        (self.code / ".git").mkdir()
        plan = lifecycle.uninstall_plan(self.target, self.code)
        self.assertEqual(plan["code"][0]["keep_reason"], "git_checkout")
        self.assertIsNone(plan["finish"])
        shutil.rmtree(self.code / ".git")
        (self.code / "data" / "orzeczenia").mkdir()
        plan = lifecycle.uninstall_plan(self.target, self.code)
        self.assertEqual(plan["code"][0]["keep_reason"], "unknown_files")
        self.assertIsNone(plan["finish"])
        self.assertTrue(plan["target"]["remove"])

    def test_cli_requires_target_and_a_mode(self):
        p = self.cli("uninstall", "--json")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)["error"]["parameter"], "--target")


class SourceZip(Env):
    def tree_folder(self):
        src = self.tmp / "eksport ż"
        (src / "tools").mkdir(parents=True)
        (src / "lexscope.py").write_text("print('ok')\n")
        (src / "tools" / "a.py").write_text("x = 1\n")
        (src / "bootstrap").mkdir()
        sh = src / "bootstrap" / "lexscope-bootstrap.sh"
        sh.write_text("#!/bin/sh\n")
        sh.chmod(0o755)
        (src / "tools" / "__pycache__").mkdir()
        (src / "tools" / "__pycache__" / "a.pyc").write_bytes(b"x")
        return src

    def test_zip_is_deterministic_and_matches_the_unpacked_tree(self):
        src = self.tree_folder()
        a = rd.build_source_zip(src, "0.1.0-beta.2", self.tmp / "a.zip")
        b = rd.build_source_zip(src, "0.1.0-beta.2", self.tmp / "b.zip")
        self.assertEqual(a["sha256"], b["sha256"])
        self.assertEqual(a["root"], "lexscope-0.1.0-beta.2")
        self.assertEqual(a["tree"]["files"], 3)  # no __pycache__
        side = (self.tmp / "a.zip.sha256").read_text(encoding="ascii")
        self.assertEqual(side, f"{a['sha256']}  a.zip\n")  # sha256sum -c format
        out = self.tmp / "rozpakowane"
        with zipfile.ZipFile(self.tmp / "a.zip") as z:
            z.extractall(out)
            mode = z.getinfo("lexscope-0.1.0-beta.2/bootstrap/lexscope-bootstrap.sh")
            self.assertEqual((mode.external_attr >> 16) & 0o777, 0o755)
        code = out / "lexscope-0.1.0-beta.2"
        (code / ".venv").mkdir()
        (code / ".venv" / "x").write_text("venv")
        (code / "data" / "bootstrap").mkdir(parents=True)
        self.assertEqual(rd.code_tree(code), a["tree"])
        with self.assertRaises(pk.PackageError):
            rd.build_source_zip(src, "0.1.0-beta.2", self.tmp / "a.zip")

    def test_signed_manifest_lists_the_zip_and_verify_tells_bytes_from_tree(self):
        src = self.tree_folder()
        folder = self.tmp / "wydanie"
        folder.mkdir()
        for p in FIX["pkgs"].iterdir():
            shutil.copy(p, folder / p.name)
        zpath = folder / "lexscope-0.1.0-beta.2-source.zip"
        rd.build_source_zip(src, "0.1.0-beta.2", zpath)
        key = FIX["base"] / "keys" / "TEST-ONLY-ed25519.pem"
        rd.build_manifest(folder, "0.1.0-beta.2", key, folder, source_zip=zpath)
        trust = pk.Trust.from_config(True, [FIX["key_hex"]])
        rel = rd.open_local(folder, trust)
        self.assertEqual(rel["manifest"]["source"]["file"], zpath.name)
        v = rd.verify_folder(folder, trust)
        self.assertTrue(v["source"]["same_bytes"])
        # GitHub's own ZIP of the same tree: other bytes, same tree
        github = self.tmp / "github.zip"
        with zipfile.ZipFile(github, "w", zipfile.ZIP_STORED) as z:
            for p in sorted(src.rglob("*")):
                rel_path = p.relative_to(src).as_posix()
                if p.is_file() and "__pycache__" not in rel_path:
                    z.write(p, "lexscope-0.1.0-beta.2/" + rel_path)
        out = rd.source_verify(rel, github)
        self.assertEqual(
            (out["zip"]["same_bytes"], out["zip"]["same_tree"]), (False, True)
        )
        self.assertTrue(out["ok"])
        (src / "tools" / "a.py").write_text("x = 2\n")  # a changed file
        self.assertFalse(rd.source_verify(rel, None, src)["ok"])
        data = bytearray(zpath.read_bytes())
        data[60] ^= 1
        zpath.write_bytes(bytes(data))
        with self.assertRaises(pk.Refused):
            rd.verify_folder(folder, trust)


class Selftest(Env):
    def test_not_installed_is_blocked_with_a_hint(self):
        r = lifecycle.selftest(self.target)
        self.assertEqual(r["exit_code"], 3)
        self.assertTrue(r["error"]["hint"])

    def test_parts_are_reported_separately(self):
        self.install()
        r = lifecycle.selftest(self.target)  # the synthetic release has art. 1
        self.assertEqual(r["exit_code"], 0, r)
        self.assertTrue(r["cli"]["article"]["ok"])
        self.assertTrue(r["mcp_stdio"]["ok"])
        self.assertIn("Rzeczpospolita Polska", r["answer"])
        self.assertIn("cli", r)
        self.assertIn("mcp_stdio", r)
        self.assertFalse(r["client"]["visible_verified"])
        self.assertTrue(r["cli"]["search"]["ok"] or "error" in r["cli"])
        self.assertTrue(r["mcp_stdio"]["has_tools"]["find_units"], r["mcp_stdio"])
        self.assertEqual(
            r["mcp_stdio"]["server"]["args"][1:3], ["--target", str(self.target)]
        )


if __name__ == "__main__":
    unittest.main()
