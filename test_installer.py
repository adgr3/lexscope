"""Installer: wizard and flags, execution from local packages, resume, verify, repair
(N05, tools/installer.py, SETUP.md).

Synthetic releases and packages built in temporary directories with a TEST key generated
for this run only. No network, no model, no real data; HOME points at a temporary folder.
"""

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ed25519

from test_interfaces import ACTS2, make_release
from test_packages import pem
from test_public_findings import make_public
from test_setup_plan import FakeProbes, run
from tools import installer, pipeline
from tools import packages as pk
from tools import setup_plan as sp

ROOT = Path(__file__).resolve().parent
CLI = str(ROOT / "lexscope.py")
FIX = {}
QUERY = "rozwiązać umowę bez wypowiedzenia"


def setUpModule():
    tmp = tempfile.TemporaryDirectory()
    base = Path(tmp.name)
    FIX.update(tmp=tmp, base=base)
    r1, r2 = base / "src" / "r1", base / "src" / "r2"
    with contextlib.redirect_stdout(io.StringIO()):
        make_release(r1)
        make_release(r2, ACTS2, previous=r1)
    # Findings travel only as a public findings file with its approval list (P01).
    public, approvals, _ = make_public(base / "public", r1)
    key = ed25519.Ed25519PrivateKey.generate()  # TEST key, lives only in this temp dir
    pem_path = base / "keys" / "TEST-ONLY-ed25519.pem"
    pem_path.parent.mkdir()
    pem_path.write_bytes(pem(key))
    FIX["key_hex"] = pk.public_bytes(key).hex()
    pkgs = base / "paczki z ł"
    pkgs.mkdir()
    for comp in ("acts", "findings", "history"):
        pk.build(
            r1,
            comp,
            pkgs / f"{comp}-1.tar",
            "1",
            sign_key=pem_path,
            findings=public,
            approvals=approvals,
        )
    newer = base / "newer"
    newer.mkdir()
    pk.build(
        r2,
        "acts",
        newer / "acts-2.tar",
        "2",
        sign_key=pem_path,
        created="2099-01-01T00:00:00Z",
    )
    FIX.update(pkgs=pkgs, newer=newer, r1=r1)


def tearDownModule():
    FIX["tmp"].cleanup()


def tree(folder, skip=()):
    out = {}
    for p in sorted(Path(folder).rglob("*")):
        rel = str(p.relative_to(folder))
        if any(rel.startswith(s) for s in skip):
            continue
        st = p.lstat()
        out[rel] = (st.st_size, st.st_mtime_ns, p.read_bytes() if p.is_file() else None)
    return out


def plan_for(a, probes=None):
    """The plan exactly as the installer builds it from parsed flags."""
    target = Path(a.target).absolute()
    chosen, _ = sp.resolve_packages(a.package, a.package_dir)
    cat = sp.load_catalogue(packages=chosen)
    choices = sp.choices_from_args(a, target, chosen)
    inst = sp.inspect_installation(target, cat, None, None)
    env = sp.detect_environment(target, probes or FakeProbes())
    return choices, sp.build_plan(env, inst, choices, cat)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.target = self.tmp / "dane użytkownika" / "Zażółć gęślą jaźń"
        self.dev = ["--dev", "--dev-trust-key", FIX["key_hex"]]

    def flags(self, *extra, profile="extended", pkgs=True):
        f = ["--target", str(self.target)]
        if profile:
            f += ["--profile", profile]
        if pkgs:
            f += ["--package-dir", str(FIX["pkgs"])]
        return [*f, *self.dev, "--non-interactive", *extra]

    def setup(self, *flags):
        code, out, err = run(["setup", *flags, "--json"])
        return code, json.loads(out), err  # the whole stdout is one JSON object

    def active(self):
        return pipeline.active(self.target / "releases" / "ACTIVE")

    def tearDown(self):
        self.assertEqual(list(self.home.iterdir()), [])  # no client config written


class TestWizard(Base):
    ANSWERS = ("", "2", "auto", "", "codex", "", "t")

    def wizard_flags(self, answers, base):
        asked, said = [], []

        def ask(prompt):
            asked.append(prompt)
            return answers[len(asked) - 1]

        flags = installer.wizard(base, ask, said.append)
        return flags, asked, said

    def test_wizard_plan_equals_flags_plan(self):
        base = installer.parse_setup(
            ["--target", str(self.target), "--package-dir", str(FIX["pkgs"]), *self.dev]
        )
        flags, asked, _said = self.wizard_flags(self.ANSWERS, base)
        self.assertEqual(len(asked), len(self.ANSWERS))
        self.assertIn("--non-interactive", flags)
        wizard_args = installer.parse_setup(flags)
        command = installer.command_of(wizard_args)
        self.assertTrue(command.startswith("lexscope setup "))
        typed = installer.parse_setup(
            [
                "--profile",
                "extended",
                "--embeddings",
                "auto",
                "--device",
                "auto",
                "--mcp",
                "codex",
                "--non-interactive",
                "--target",
                str(self.target),
                "--package-dir",
                str(FIX["pkgs"]),
                "--offline",
                *self.dev,
            ]
        )
        printed = installer.parse_setup(shlex.split(command)[2:])
        c1, p1 = plan_for(wizard_args)
        c2, p2 = plan_for(typed)
        c3, p3 = plan_for(printed)
        self.assertEqual(c1, c2)
        self.assertEqual(c1, c3)
        self.assertEqual(p1, p2)
        self.assertEqual(p1, p3)
        self.assertEqual(c1.defaults, ())
        self.assertEqual(c1.profile, "extended")
        self.assertTrue(c1.offline)
        self.assertEqual(len(c1.packages), 3)
        self.assertFalse(self.target.exists())  # the wizard changes nothing

    def test_wizard_rejects_bad_answers_and_ends_on_eof(self):
        base = installer.parse_setup(["--target", str(self.target)])
        answers = ["", "zły", "manual", "", "acts", "-", "off", "", "", "-", "n"]
        flags, _asked, said = self.wizard_flags(answers, base)
        self.assertIn(
            "  Wybierz jedną z wartości: basic, extended, research, manual", said
        )
        self.assertIn("  Podaj co najmniej jedną wartość.", said)
        a = installer.parse_setup(flags)
        self.assertEqual((a.profile, a.component), ("manual", ["acts"]))

        def eof(_prompt):
            raise EOFError

        with self.assertRaises(installer.Cancelled):
            installer.wizard(base, eof, lambda *_: None)

    def test_interactive_run_shows_plan_then_executes(self):
        a = installer.parse_setup(["--package-dir", str(FIX["pkgs"]), *self.dev])
        a.json = False
        # the plan's consent, then the separate one for the client config: declined
        answers = iter([str(self.target), *self.ANSWERS[1:], "t", "n"])
        said = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = sp.main(
                a, FakeProbes(), ask=lambda _p: next(answers), say=said.append, tty=True
            )
        self.assertEqual(code, 0, out.getvalue())
        text = "\n".join(said)
        self.assertIn("Polecenie bez pytań: lexscope setup", text)
        self.assertIn("licencja", text)
        self.assertIn("transfer", text)
        self.assertIn("[mcp_servers.lexscope]", text)
        self.assertIn("Nie zmieniono ustawień aplikacji.", text)
        self.assertIsNotNone(self.active())

    def test_declined_wizard_changes_nothing(self):
        a = installer.parse_setup(["--package-dir", str(FIX["pkgs"]), *self.dev])
        a.json = False
        answers = iter([str(self.target), *self.ANSWERS[1:], "n"])
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = sp.main(
                a,
                FakeProbes(),
                ask=lambda _p: next(answers),
                say=lambda *_: None,
                tty=True,
            )
        self.assertEqual(code, 7)
        self.assertFalse(self.target.exists())


class TestAutomation(Base):
    def cli(self, *argv, timeout=120):
        return subprocess.run(
            [sys.executable, CLI, *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "HOME": str(self.home)},
        )

    def test_closed_stdin_target_example_and_search(self):
        p = self.cli(
            "setup",
            "--profile",
            "extended",
            "--embeddings",
            "auto",
            "--device",
            "auto",
            "--mcp",
            "codex",
            "--non-interactive",
            "--json",
            "--target",
            str(self.target),
            "--package-dir",
            str(FIX["pkgs"]),
            *self.dev,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        r = json.loads(p.stdout)  # exactly one JSON object
        self.assertNotIn("\x1b", p.stdout + p.stderr)  # no terminal control
        self.assertIn("Etap 1/3: instaluję przepisy", p.stderr)  # progress on stderr
        ex = r["execution"]
        self.assertEqual(
            ex["components"],
            {
                "acts": "installed",
                "lookup": "not_selected",  # B03: built locally by default
                "findings": "installed",
                "history": "installed",
                "model": "not_selected",
                "vectors": "not_selected",
                "judgments": "not_selected",
            },
        )
        self.assertEqual(ex["network"]["attempts"], [])
        self.assertEqual(r["plan"]["embeddings"]["resolved"], "off")  # no model
        mcp = ex["mcp"]
        self.assertFalse(mcp["writes_config"])
        self.assertIn(str(self.target), mcp["preview"])  # B06: not a release folder
        self.assertNotIn(ex["active_release"], mcp["preview"])
        step = {x["id"]: x for x in ex["steps"]}
        self.assertEqual(step["configure_mcp"]["status"], "preview")
        self.assertEqual(step["verify"]["status"], "done")
        # Setup's own verify step must not warn about the setup still running (S06).
        codes = [w["code"] for w in ex["verify"]["warnings"]]
        self.assertNotIn("setup_unfinished", codes)
        p = self.cli("--release", ex["active_release"], "find", QUERY)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["results"])

    def test_no_tty_never_hangs(self):
        # Neither --non-interactive nor --json: without a terminal it fails fast.
        p = self.cli("setup", "--target", str(self.target), timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn("--profile", p.stderr)
        p = self.cli("setup", "--profile", "basic", "--json", timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertEqual(json.loads(p.stdout)["error"]["parameter"], "--target")
        # argparse errors come as the same JSON object with --json
        p = self.cli("setup", "--profile", "huge", "--json", timeout=60)
        self.assertEqual(p.returncode, 2)
        err = json.loads(p.stdout)["error"]
        self.assertEqual((err["code"], err["parameter"]), ("usage", "--profile"))
        p = self.cli("setup", "--bogus", "--json", timeout=60)
        self.assertEqual(json.loads(p.stdout)["error"]["parameter"], "--bogus")
        self.assertFalse(self.target.exists())

    def test_automation_mode_closes_stdin_for_children(self):
        seen = {}

        def child(*_a, **_k):
            seen["stdin"] = sys.stdin.read()
            seen["env"] = {k: os.environ.get(k) for k in installer.CHILD_ENV}
            raise KeyboardInterrupt

        pager = os.environ.get("PAGER")
        with patch.object(pk, "install", child):
            code, _r, _ = self.setup(*self.flags())
        self.assertEqual(code, 6)
        self.assertEqual(seen["stdin"], "")  # /dev/null, never a terminal
        self.assertEqual(seen["env"], installer.CHILD_ENV)
        self.assertEqual(os.environ.get("PAGER"), pager)  # restored afterwards


class TestInstall(Base):
    def test_interrupt_then_resume(self):
        real = pk.stream_copy
        calls = []

        def interrupted(*a, **k):
            calls.append(a[4])
            # acts (6 files) and findings (1) are done, each with 3 LICENSES/ notices
            if len(calls) == (6 + 3) + (1 + 3) + 1:
                raise KeyboardInterrupt
            return real(*a, **k)

        with patch.object(pk, "stream_copy", interrupted):
            code, r, _ = self.setup(*self.flags())
        self.assertEqual(code, 6)
        steps = {x["id"]: x["status"] for x in r["execution"]["steps"]}
        self.assertEqual(steps["install_acts"], "done")
        self.assertEqual(steps["install_history"], "interrupted")
        self.assertEqual(steps["verify"], "not_run")
        state = json.loads((self.target / installer.STATE_FILE).read_text())
        self.assertEqual(state["status"], "interrupted")
        # A killed process leaves its staging behind: the next run clears it.
        leftover = self.target / "packages" / ".staging-history-x-999"
        leftover.mkdir()
        calls.clear()
        with patch.object(pk, "stream_copy", interrupted):
            code, r, _ = self.setup(*self.flags())
        self.assertEqual(code, 0, r)
        ex = r["execution"]
        self.assertEqual(ex["resumed"]["previous_status"], "interrupted")
        self.assertIn("install_history", ex["resumed"]["half_done"])
        self.assertEqual(ex["components"]["acts"], "kept")  # not unpacked again
        self.assertEqual(ex["components"]["history"], "installed")
        data = [c for c in calls if not c.startswith("LICENSES/")]
        self.assertTrue(all("sqlite" in c and "acts" not in c for c in data), calls)
        self.assertNotIn("LICENSES/acts.md", calls)  # acts not unpacked again
        self.assertFalse(leftover.exists())
        self.assertEqual(
            json.loads((self.target / installer.STATE_FILE).read_text())["status"],
            "done",
        )

    def test_second_install_does_no_work_and_user_files_survive(self):
        self.target.mkdir(parents=True)
        (self.target / "notatki ąę.txt").write_bytes(b"moje dane\n")
        (self.target / "releases").mkdir()
        (self.target / "releases" / "moje.bin").write_bytes(os.urandom(64))
        user = tree(self.target)
        code, r, _ = self.setup(*self.flags())
        self.assertEqual(code, 0, r)
        from tools import semantic, version  # U07: the code version is recorded

        prog = semantic.read_config(self.target)["program"]
        self.assertEqual(
            (prog["version"], prog["recorded_by"]), (version.VERSION, "setup")
        )
        self.assertEqual(r["execution"]["program"]["code"], str(ROOT))
        before = tree(self.target, skip=("packages/.lock", "releases/.ACTIVE.lock"))
        with patch.object(pk, "stream_copy", side_effect=AssertionError("unpacked")):
            code, r, _ = self.setup(*self.flags())
        self.assertEqual(code, 0, r)
        self.assertEqual(
            set(r["execution"]["components"].values()) - {"not_selected"}, {"kept"}
        )
        self.assertEqual(r["plan"]["executable_steps"], [])
        after = tree(self.target, skip=("packages/.lock", "releases/.ACTIVE.lock"))
        self.assertEqual(after, before)  # no transfer, unpacking or marker change
        for name, value in user.items():
            if value[2] is not None:  # files; their folders gain package entries
                self.assertEqual(after[name], value, name)

    def test_unavailable_component_is_partial(self):
        code, r, _ = self.setup(
            "--target",
            str(self.target),
            "--profile",
            "basic",
            "--package",
            str(FIX["pkgs"] / "acts-1.tar"),
            *self.dev,
            "--non-interactive",
        )
        self.assertEqual(code, 4)
        ex = r["execution"]
        self.assertEqual(ex["components"]["acts"], "installed")
        self.assertEqual(ex["components"]["findings"], "unavailable")
        step = {x["id"]: x for x in ex["steps"]}["install_findings"]
        self.assertEqual(step["status"], "unavailable")
        self.assertIn("Brak lokalnej paczki", step["reason"])

    def test_untrusted_package_is_refused(self):
        code, r, _ = self.setup(
            "--target",
            str(self.target),
            "--profile",
            "basic",
            "--package-dir",
            str(FIX["pkgs"]),
            "--non-interactive",
        )
        self.assertEqual(code, 5)
        step = {x["id"]: x for x in r["execution"]["steps"]}
        self.assertIn("untrusted key", step["install_acts"]["error"])
        self.assertEqual(step["install_findings"]["status"], "not_run")
        self.assertIsNone(self.active())

    def test_update_from_newer_package_keeps_the_previous(self):
        self.setup(*self.flags(profile="basic"))
        first = self.active()
        code, r, _ = self.setup(
            *self.flags(profile="basic"), "--package-dir", str(FIX["newer"])
        )
        self.assertEqual(code, 0, r)
        acts = {c["id"]: c for c in r["plan"]["components"]}["acts"]
        self.assertEqual(acts["action"], "update")
        self.assertEqual(r["execution"]["components"]["acts"], "updated")
        self.assertEqual(
            [x["path"] for x in r["packages_ignored"]],
            [str(FIX["pkgs"] / "acts-1.tar")],
        )
        self.assertNotEqual(self.active(), first)
        self.assertTrue(first.is_dir())


class TestVerifyRepair(Base):
    def test_verify_and_repair_a_damaged_install(self):
        self.target.mkdir(parents=True)
        (self.target / "moje.txt").write_text("nie ruszać")
        code, r, _ = self.setup(*self.flags())
        self.assertEqual(code, 0, r)
        code, v, _ = self.setup("--verify", "--target", str(self.target))
        self.assertEqual(code, 0, v)
        self.assertEqual(v["verify"]["state"], "ok")
        release = self.active()
        # In-place damage of a hard-linked file (store and release) and a lost file.
        units = release / "units.sqlite"
        with units.open("r+b") as f:
            f.seek(units.stat().st_size - 10)
            f.write(b"\xff" * 10)
        (release / "findings.sqlite").unlink()
        code, v, _ = self.setup("--verify", "--target", str(self.target))
        self.assertEqual(code, 5)
        comps = v["verify"]["components"]
        self.assertTrue(comps["acts"]["store_damaged"])
        self.assertFalse(comps["findings"]["store_damaged"])
        self.assertTrue(comps["findings"]["release_damaged"])
        self.assertEqual(comps["history"]["state"], "ok")
        # Without a package acts cannot be repaired; findings only need relinking.
        code, r, _ = self.setup("--repair", "--target", str(self.target), *self.dev)
        self.assertEqual(code, 4, r)
        self.assertEqual(r["repair"]["actions"]["acts"]["action"], "unavailable")
        # damaged acts would not open in a fresh composition either: nothing switched
        self.assertFalse(r["repair"]["release"]["switched"])
        self.assertEqual(self.active(), release)
        # With the same package: re-installed, damaged copies kept, never deleted.
        code, r, _ = self.setup(
            "--repair",
            "--target",
            str(self.target),
            "--package-dir",
            str(FIX["pkgs"]),
            *self.dev,
        )
        self.assertEqual(code, 0, r)
        acts = r["repair"]["actions"]["acts"]
        self.assertEqual(acts["action"], "reinstall")
        self.assertEqual(acts["stored"], "new")
        self.assertTrue(all(Path(p).is_dir() for p in acts["moved_aside"]))
        self.assertTrue(Path(r["repair"]["release"]["previous_kept"]).is_dir())
        self.assertEqual(r["verify"]["state"], "ok")
        code, v, _ = self.setup("--verify", "--target", str(self.target))
        self.assertEqual(code, 0, v)
        from tools.explorer import Explorer

        self.assertTrue(Explorer(self.active()).find(QUERY, 5, "text")["results"])
        self.assertEqual((self.target / "moje.txt").read_text(), "nie ruszać")
        # A plain setup afterwards sees a complete installation and does nothing.
        with patch.object(pk, "stream_copy", side_effect=AssertionError("unpacked")):
            code, r, _ = self.setup(*self.flags())
        self.assertEqual(code, 0, r)

    def test_verify_without_installation(self):
        code, v, _ = self.setup("--verify", "--target", str(self.target))
        self.assertEqual(code, 3)
        self.assertEqual(v["verify"]["state"], "not_installed")
        self.assertFalse(self.target.exists())


class TestExitCodes(Base):
    def test_table(self):
        table = {
            "ok": 0,
            "error": 1,
            "usage": 2,
            "blocked": 3,
            "partial": 4,
            "integrity": 5,
            "interrupted": 6,
            "cancelled": 7,
        }
        self.assertEqual(sp.EXIT, table)
        doc = (ROOT / "SETUP.md").read_text(encoding="utf-8")
        for name, code in table.items():
            self.assertIn(f"| {code} | `{name}` |", doc)
        cases = [
            ((), 0),
            (("--profile", "x"), 2),  # argparse
            (("--device", "gpu"), 3),  # no GPU: blocked before any change
        ]
        for extra, want in cases:
            argv = self.flags(profile=None if extra[:1] == ("--profile",) else "basic")
            code, r, _ = self.setup(*argv, *extra)
            self.assertEqual(code, want, (extra, r))
            self.assertEqual(r["exit_code"], want)
        code, r, _ = self.setup(*self.flags(profile=None))
        self.assertEqual((code, r["error"]["parameter"]), (2, "--profile"))
        code, r, _ = self.setup(
            "--target", str(self.target), "--profile", "basic", "--dev-trust-key", "ab"
        )
        self.assertEqual((code, r["error"]["parameter"]), (2, "--dev"))

    def test_text_mode_is_polish(self):
        code, out, _ = run(["setup", *self.flags()])
        self.assertEqual(code, 0)
        self.assertIn("Wykonanie:", out)
        self.assertIn("wykonano", out)


if __name__ == "__main__":
    unittest.main()


class TestMcpWrite(Base):
    """N07: --mcp-write merges the entry after installing; preview by default."""

    OTHER = '[mcp_servers.other]\ncommand = "other"\nargs = []\n'

    def test_plan_resolves_the_path_from_home_and_validates(self):
        code, r, _ = self.setup("--dry-run", "--mcp", "codex")
        self.assertEqual(code, 0)
        mcp = r["plan"]["mcp"]
        self.assertFalse(mcp["writes_config"])
        self.assertEqual(mcp["config_path"], str(self.home / ".codex" / "config.toml"))
        code, r, _ = self.setup("--dry-run", "--mcp-write")
        self.assertEqual((code, r["error"]["parameter"]), (2, "--mcp"))
        code, r, _ = self.setup("--dry-run", "--mcp", "generic", "--mcp-write")
        self.assertEqual((code, r["error"]["parameter"]), (2, "--mcp-config"))

    def test_install_writes_entry_once_and_keeps_other_servers(self):
        import tomllib

        cfg = self.tmp / "klient" / "config.toml"
        cfg.parent.mkdir()
        cfg.write_text(self.OTHER, encoding="utf-8")
        mcp = ["--mcp", "codex", "--mcp-config", str(cfg), "--mcp-write"]
        code, r, _ = self.setup(*self.flags(*mcp))
        self.assertEqual(code, 0, r)
        ex = r["execution"]
        step = {x["id"]: x for x in ex["steps"]}["configure_mcp"]
        self.assertEqual(step["status"], "done")
        self.assertEqual(ex["mcp"]["write"]["status"], "written")
        self.assertIn("--mcp-write", r["equivalent_command"])
        doc = tomllib.loads(cfg.read_text(encoding="utf-8"))
        entry = doc["mcp_servers"].pop("lexscope")
        self.assertEqual(doc, tomllib.loads(self.OTHER))
        # B06: the installation, not a release folder: the entry survives updates
        self.assertEqual(entry["args"][-3:], ["--target", str(self.target), "mcp"])
        backups = [p for p in cfg.parent.iterdir() if p.name != "config.toml"]
        self.assertEqual(len(backups), 1)
        code, r, _ = self.setup(*self.flags(*mcp))
        self.assertEqual(code, 0, r)
        self.assertEqual(r["execution"]["mcp"]["write"]["status"], "unchanged")
        self.assertEqual(len(list(cfg.parent.iterdir())), 2)
        # the standalone command finds the same release through --target
        code, out, _ = run(
            ["mcp-config", "codex", "--target", str(self.target), "--config", str(cfg)]
            + ["--json"]
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["mcp"]["server"]["args"], entry["args"])
        self.assertEqual(len(list(cfg.parent.iterdir())), 2)  # preview wrote nothing

    def test_unparsable_client_config_is_a_manual_step(self):
        cfg = self.tmp / "klient.json"
        cfg.write_text("{broken", encoding="utf-8")
        flags = ["--mcp", "claude", "--mcp-config", str(cfg), "--mcp-write"]
        code, r, _ = self.setup(*self.flags(*flags))
        self.assertEqual(code, 4, r)
        step = {x["id"]: x for x in r["execution"]["steps"]}["configure_mcp"]
        self.assertEqual((step["status"], step["code"]), ("manual", "unparsable"))
        self.assertEqual(cfg.read_text(encoding="utf-8"), "{broken")
        self.assertEqual(list(self.tmp.glob("klient.json*")), [cfg])
