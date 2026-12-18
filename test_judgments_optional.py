"""P06: judgment sources stay a separate, optional feature on the user's computer.

- The default installation never contacts court portals and has no judgment step.
- An explicitly chosen source is only proposed as a `--plan` command, marked experimental.
- Packages carry no judgment kind and never pick up judgment stores from a release.
- Tracked tests and documentation use fictional case numbers and portal ids only.

Synthetic temporary directories, no packages, no network (a socket guard fails any
non-loopback connect), HOME points at a temporary folder.
"""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_judgment_sources import NoNetworkGuard
from test_setup_plan import run
from tools import installer
from tools import judgment_sources as js
from tools import setup_plan as sp

ROOT = Path(__file__).resolve().parent


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home)}))
        self.target = self.tmp / "dane użytkownika"

    def guarded(self):
        def forbidden(*_a, **_k):
            raise AssertionError("a judgment download was attempted")

        for name in ("sync", "sync_saos", "sync_deletions", "http_get", "remote_query"):
            self.enterContext(patch.object(js, name, forbidden))
        return self.enterContext(NoNetworkGuard())

    def setup(self, *flags):
        code, out, _err = run(["setup", "--target", str(self.target), *flags, "--json"])
        return code, json.loads(out)


class DefaultInstallTests(Base):
    def test_no_profile_installs_judgments_and_the_default_is_basic(self):
        for pid, prof in sp.load_catalogue()["profiles"].items():
            self.assertNotIn("judgments", prof["components"], pid)
        base = installer.parse_setup(["--target", str(self.target)])
        said = []
        answers = iter([""] * 7)  # every default answer
        flags = installer.wizard(base, lambda _p: next(answers), said.append)
        a = installer.parse_setup(flags)
        self.assertEqual(a.profile, "basic")
        self.assertEqual(a.judgments_source, [])
        self.assertNotIn("Źródła orzeczeń", "\n".join(said))
        self.assertFalse(self.target.exists())

    def test_default_install_has_no_judgment_step_and_opens_no_socket(self):
        guard = self.guarded()
        code, r = self.setup("--profile", "basic", "--non-interactive")
        # 4: no local packages here (partial); the judgments part is unaffected
        self.assertIn(code, (0, 4), r)
        ex = r["execution"]
        self.assertEqual(ex["components"]["judgments"], "not_selected")
        self.assertEqual(ex["network"]["attempts"], [])
        ids = [s["id"] for s in r["plan"]["steps"]] + [s["id"] for s in ex["steps"]]
        self.assertFalse([i for i in ids if "judgment" in i], ids)
        steps = json.dumps(r["plan"]["steps"]).lower()
        self.assertNotIn("sync judgments", steps)
        self.assertNotIn("saos", steps)
        self.assertFalse((self.target / "judgments").exists())
        self.assertEqual(guard.attempts, [])

    def test_explicit_source_is_only_proposed_as_an_experimental_plan(self):
        guard = self.guarded()
        code, r = self.setup(
            "--profile", "research", "--judgments-source", "saos", "--non-interactive"
        )
        self.assertIn(code, (0, 4), r)
        step = {s["id"]: s for s in r["plan"]["steps"]}["install_judgments"]
        self.assertEqual(step["status"], "experimental")
        self.assertFalse(step["network"])
        self.assertIn("--plan", step["command"])
        self.assertNotIn("accept-unverified", step["command"])
        src = step["sources"][0]
        self.assertTrue(src["experimental"])
        self.assertFalse(src["automatic_downloads"])
        self.assertEqual(src["opt_in"], "--accept-unverified-terms saos")
        done = {s["id"]: s for s in r["execution"]["steps"]}["install_judgments"]
        self.assertEqual(done["status"], "manual")  # printed for the user, never run
        self.assertEqual(r["execution"]["network"]["attempts"], [])
        self.assertFalse((self.target / "judgments").exists())
        self.assertEqual(guard.attempts, [])

    def test_wizard_marks_sources_experimental(self):
        base = installer.parse_setup(["--target", str(self.target)])
        said = []
        answers = iter(["", "research", "saos", "", "", "", "", ""])
        flags = installer.wizard(base, lambda _p: next(answers), said.append)
        text = "\n".join(said)
        self.assertIn("saos: SAOS", text)
        self.assertIn("EKSPERYMENTALNE", text)
        self.assertEqual(flags[flags.index("--judgments-source") + 1], "saos")
        self.assertFalse(self.target.exists())


class PackageTests(unittest.TestCase):
    """Read-only use of tools/packages.py: no judgment kind, judgment stores ignored."""

    STORES = (
        "judgments.sqlite",
        "judgments-index/meta.sqlite",
        "judgments-index/fts/saos-0.sqlite",
        "judgments-index/links.sqlite",
        "judgments/saos/segment.sqlite",
        "vectors-judgments/manifest.json",
    )

    def test_no_judgment_component(self):
        from tools import packages as pk

        self.assertFalse([c for c in pk.COMPONENTS if "judg" in c or "saos" in c])
        with tempfile.TemporaryDirectory() as t:
            for kind in ("judgments", "judgment", "judgments-index"):
                with self.assertRaises(pk.PackageError):
                    pk.build(Path(t) / "brak", kind, Path(t) / f"{kind}.tar", "1")
            self.assertEqual(sorted(p.name for p in Path(t).iterdir()), [])

    def test_judgment_stores_in_a_release_are_never_selected(self):
        from tools import packages as pk

        with tempfile.TemporaryDirectory() as t:
            rel = Path(t)
            names = ("acts.sqlite", "units.sqlite", "notices.sqlite", "versions.sqlite")
            for name in (*names, *self.STORES):
                (rel / name).parent.mkdir(parents=True, exist_ok=True)
                (rel / name).write_bytes(b"FIKCYJNE ORZECZENIE FIKC I C 7/24")
            for comp in ("acts", "history"):
                got = [p for p, _ in pk.release_files(rel, comp)]
                self.assertTrue(got, comp)
                self.assertFalse([p for p in got if "judg" in p or "saos" in p], got)


class FictionalCaseDataTests(unittest.TestCase):
    """Case numbers and portal ids in tracked files are invented (P06). STATUS.md and
    docs/TASKS.md are private work logs kept out of every export and edited elsewhere."""

    SKIP = frozenset({"STATUS.md", "docs/TASKS.md", "uv.lock"})

    def tracked(self):
        out = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z"],
            capture_output=True,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        if out.returncode != 0:
            self.skipTest("not a git checkout")
        for name in out.stdout.decode().split("\0"):
            path = ROOT / name
            if name and name not in self.SKIP and path.suffix in (
                ".md", ".py", ".js", ".json", ".jsonl", ".html", ".txt"
            ):  # fmt: skip
                try:
                    yield name, path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue

    def test_case_numbers_are_synthetic(self):
        from tools.public_export import SIGNATURE, norm

        rules = json.loads((ROOT / "tools/export_allowlist.json").read_text())
        synthetic = {norm(s) for s in rules["synthetic_signatures"]}
        prefix = re.compile(
            r"(?:" + "|".join(map(re.escape, rules["fictitious_prefixes"])) + r")\s+\Z"
        )
        bad = []
        for name, text in self.tracked():
            for m in SIGNATURE.finditer(text):
                before = text[max(0, m.start() - 12) : m.start()]
                if norm(m.group(0)) not in synthetic and not prefix.search(before):
                    bad.append(f"{name}: {m.group(0)}")
        self.assertEqual(bad, [])

    def test_portal_ids_are_fictional(self):
        # SAOS ids in examples: below 100 or 999900-999999 (beyond the real range).
        rx = re.compile(r"(?i)(?:saos[:/ ]|judgments/|rekord(?:zie)? )(\d{3,})")
        bad = []
        for name, text in self.tracked():
            for m in rx.finditer(text):
                if not 999900 <= int(m.group(1)) <= 999999:
                    bad.append(f"{name}: {m.group(0)}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
