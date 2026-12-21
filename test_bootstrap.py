"""B06: bootstrap/lexscope-bootstrap.sh and .ps1 (static checks, offline end-to-end run).

The end-to-end tests run the POSIX script without network: an existing uv (--uv),
the interpreter of this checkout's .venv (--python) and the local uv cache with
--offline (UV_OFFLINE=1). They skip when those are missing.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SH = ROOT / "bootstrap" / "lexscope-bootstrap.sh"
PS1 = ROOT / "bootstrap" / "lexscope-bootstrap.ps1"
SCRIPTS = (SH, PS1)
POLISH = "Zażółć Gęślą"
SYSTEM_PATH = "/usr/bin:/bin"


def call(cmd):
    return subprocess.run(cmd, check=False, capture_output=True, text=True)


def text(p):
    return p.read_text(encoding="utf-8")


def code_lines(p):
    """Script lines without comments (help text may name forbidden patterns)."""
    out = []
    in_block = False
    for line in text(p).splitlines():
        s = line.strip()
        if p.suffix == ".ps1":
            if s.startswith("<#"):
                in_block = True
            if in_block:
                if s.endswith("#>"):
                    in_block = False
                continue
        if s.startswith("#"):
            continue
        out.append(line)
    return "\n".join(out)


def find_uv():
    for c in (shutil.which("uv"), Path.home() / ".local/bin/uv"):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def venv_base_python():
    cfg = ROOT / ".venv" / "pyvenv.cfg"
    if not cfg.is_file():
        return None
    for line in cfg.read_text().splitlines():
        if line.startswith("home = "):
            for name in ("python3", "python"):
                p = Path(line[7:].strip()) / name
                if p.exists():
                    return str(p)
    return None


def pinned_sh():
    t = text(SH)
    shas = dict(re.findall(r'^SHA_([A-Z0-9_]+)="([^"]*)"$', t, re.MULTILINE))
    sizes = dict(re.findall(r"^SIZE_([A-Z0-9_]+)=(\d+)$", t, re.MULTILINE))
    version = re.search(r'^UV_VERSION="([^"]+)"$', t, re.MULTILINE).group(1)
    return version, shas, sizes


def pinned_ps1():
    t = text(PS1)
    pins = re.findall(
        r"'([a-z0-9_]+-pc-windows-msvc)'\s*=\s*@\{ Sha = '([^']*)'; Size = (\d+) \}", t
    )
    version = re.search(r"^\$UV_VERSION = '([^']+)'$", t, re.MULTILINE).group(1)
    return version, pins


class StaticTests(unittest.TestCase):
    def test_posix_syntax(self):
        r = call(["sh", "-n", str(SH)])
        self.assertEqual(r.returncode, 0, r.stderr)
        for shell in ("dash", "bash", "busybox"):
            exe = shutil.which(shell)
            if not exe:
                continue
            cmd = [exe, "-n", str(SH)]
            if shell == "bash":
                cmd = [exe, "--posix", "-n", str(SH)]
            if shell == "busybox":
                cmd = [exe, "sh", "-n", str(SH)]
            r = call(cmd)
            self.assertEqual(r.returncode, 0, (shell, r.stderr))

    def test_shellcheck_if_available(self):
        exe = shutil.which("shellcheck")
        if not exe:
            self.skipTest("shellcheck not installed")
        r = call([exe, "-s", "sh", "-S", "warning", str(SH)])
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_no_bashisms(self):
        code = code_lines(SH)
        for pat in (r"\[\[", r"(?m)^\s*local\s", r"\bfunction\s", r"<<<", r"\bsource\s",
                    r"\$\{[A-Za-z_]+//", r"\becho\s+-[ne]\b", r"\bdeclare\b", r"\$'"):  # fmt: skip
            self.assertIsNone(re.search(pat, code), pat)
        self.assertTrue(text(SH).startswith("#!/bin/sh\n"))

    def test_powershell_parses_if_available(self):
        exe = shutil.which("pwsh") or shutil.which("powershell")
        if not exe:
            self.skipTest("pwsh not installed")
        cmd = (
            "$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
            f"'{PS1}', [ref]$null, [ref]$e); $e | ForEach-Object {{ $_.ToString() }}; "
            "exit $e.Count"
        )
        r = call([exe, "-NoProfile", "-Command", cmd])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_powershell_balanced(self):
        # Coarse check without pwsh: braces and parentheses balance outside strings.
        code = re.sub(r"'[^'\n]*'", "''", code_lines(PS1))
        code = re.sub(r'"(?:`.|[^"`\n])*"', '""', code)
        for o, c in ("{}", "()", "[]"):
            self.assertEqual(code.count(o), code.count(c), o + c)

    def test_ascii_only(self):
        # PowerShell 5.1 reads a BOM-less .ps1 in the ANSI code page.
        for p in SCRIPTS:
            data = p.read_bytes()
            self.assertTrue(all(b < 128 for b in data), p.name)
            self.assertNotIn(b"\r", data, p.name)

    def test_pinned_hashes(self):
        version, shas, sizes = pinned_sh()
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        expected = {"X86_64_LINUX_GNU", "AARCH64_LINUX_GNU", "X86_64_LINUX_MUSL",
                    "AARCH64_LINUX_MUSL", "X86_64_APPLE_DARWIN", "AARCH64_APPLE_DARWIN"}  # fmt: skip
        self.assertEqual(set(shas), expected)
        self.assertEqual(set(sizes), expected)
        ps_version, pins = pinned_ps1()
        self.assertEqual(ps_version, version)
        self.assertEqual({t for t, _, _ in pins},
                         {"x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc"})  # fmt: skip
        hashes = list(shas.values()) + [h for _, h, _ in pins]
        for h in hashes:
            self.assertRegex(h, r"^[0-9a-f]{64}$")
        self.assertEqual(len(set(hashes)), len(hashes))
        for n in list(sizes.values()) + [s for _, _, s in pins]:
            self.assertTrue(5_000_000 < int(n) < 60_000_000, n)
        for p in SCRIPTS:
            self.assertIn(f"releases/download/{version}/sha256.sum", text(p))

    def test_local_archive_matches_pin(self):
        archive = (
            ROOT
            / "data/candidates/beta2/b06/download/uv-x86_64-unknown-linux-gnu.tar.gz"
        )
        if not archive.is_file():
            self.skipTest("downloaded uv archive not present")
        import hashlib

        _, shas, sizes = pinned_sh()
        data = archive.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), shas["X86_64_LINUX_GNU"])
        self.assertEqual(len(data), int(sizes["X86_64_LINUX_GNU"]))

    def test_no_piped_scripts_or_global_changes(self):
        forbidden = [
            r"(curl|wget)[^\n|]*\|\s*(ba|z|da)?sh\b", r"\|\s*(sudo\s+)?(ba|z|da)?sh\b",
            r"\biex\b", r"Invoke-Expression", r"\birm\b", r"\biwr\b", r"Invoke-RestMethod",
            r"Invoke-WebRequest", r"Set-ExecutionPolicy", r"\bsetx\b",
            r"SetEnvironmentVariable", r"\$PROFILE", r"HK(CU|LM):", r"New-ItemProperty",
            r"\.bashrc", r"\.zshrc", r"\.bash_profile", r"\.profile\b", r"\bexport\s+PATH\b",
            r"\bPATH=", r"\$env:Path\s*=", r"\bsudo\b", r"\brunas\b", r"--insecure",
            r"\bcurl\b[^\n]*\s-k\b", r"SkipCertificateCheck", r"ServerCertificateValidation",
            r"--no-check-certificate", r"\bchmod\s+[0-7]*7[0-7]{0,2}\s+/", r"uv python install(?![^\n]*--no-bin)",
            r"--extra\b(?!['\"]?,?\s*['\"]?qwen\b)", r"--all-extras", r"--system-site",
            r"pip install",
        ]  # fmt: skip
        for p in SCRIPTS:
            code = code_lines(p)
            for pat in forbidden:
                self.assertIsNone(re.search(pat, code), (p.name, pat))
        # the managed Python never registers itself or links executables
        self.assertIn("--no-registry", text(PS1))
        self.assertIn("--no-registry", text(SH))

    def test_only_github_urls(self):
        for p in SCRIPTS:
            hosts = set(re.findall(r"https?://([^/\s\"']+)", code_lines(p)))
            self.assertEqual(hosts, {"github.com"}, p.name)

    def test_basic_sync_without_extras_or_dev(self):
        for p in SCRIPTS:
            t = code_lines(p)
            line = next(x for x in t.splitlines() if "sync" in x and "--locked" in x)
            for flag in ("--locked", "--no-dev", "--no-build"):
                self.assertIn(flag, line, p.name)
        # semantic and audit stay optional extras of pyproject.toml
        import tomllib

        meta = tomllib.loads(text(ROOT / "pyproject.toml"))["project"]
        base = " ".join(meta["dependencies"])
        for heavy in ("torch", "onnxruntime", "numpy", "pyarrow", "morfeusz2"):
            self.assertNotIn(heavy, base)

    def test_release_tag_and_semantic_config_in_sync(self):
        # U07: both scripts default to this code's tag and keep semantic small of an
        # existing installation (lexscope-config.json) for a new code folder
        from tools import version

        self.assertIn(f'RELEASE_TAG="{version.TAG}"', text(SH))
        self.assertIn(f"[string]$ReleaseTag = '{version.TAG}',", text(PS1))
        for p in SCRIPTS:
            code = code_lines(p)
            self.assertIn("lexscope-config.json", code, p.name)
            self.assertIn("semantic_source", code, p.name)
        self.assertIn("$Cfg.semantic.choice -eq 'small'", text(PS1))

    def test_export_allowlist(self):
        from tools import public_export as pe

        rules = pe.load_allowlist(pe.ALLOWLIST)
        for p in SCRIPTS:
            rel = p.relative_to(ROOT).as_posix()
            self.assertEqual(pe.classify(rel, rules)[0], "allow", rel)
        self.assertEqual(pe.classify("bootstrap/notes.md", rules)[0], "unlisted")


def make_tree(base):
    """A minimal unpacked LexScope folder (no .git) under a path with spaces and Polish letters."""
    root = Path(base) / POLISH / "lex scope"
    (root / "bootstrap").mkdir(parents=True)
    for name in ("lexscope.py", "pyproject.toml", "uv.lock"):
        shutil.copy2(ROOT / name, root / name)
    shutil.copytree(
        ROOT / "tools", root / "tools", ignore=shutil.ignore_patterns("__pycache__")
    )
    for p in SCRIPTS:
        shutil.copy2(p, root / "bootstrap" / p.name)
    return root


class Run:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        lines = [x for x in proc.stdout.splitlines() if x.strip()]
        self.lines = lines
        self.json = json.loads(lines[-1]) if lines else None


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.uv = find_uv()
        cls.python = venv_base_python()
        if not cls.uv or not cls.python:
            raise unittest.SkipTest("needs uv and this checkout's .venv")
        out = call([cls.uv, "cache", "dir"])
        cls.cache = out.stdout.strip()
        if out.returncode != 0 or not Path(cls.cache).is_dir():
            raise unittest.SkipTest("no local uv cache")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.home = cls.base / "home"
        cls.home.mkdir()
        cls.root = make_tree(cls.base)
        cls.first = cls.run_sh(
            cls.root, "--offline", "--uv", cls.uv, "--python", cls.python
        )
        cls.second = cls.run_sh(
            cls.root, "--offline", "--uv", cls.uv, "--python", cls.python
        )

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def env(cls):
        env = {
            "PATH": SYSTEM_PATH,
            "HOME": str(cls.home),
            "LANG": "C.UTF-8",
            "UV_CACHE_DIR": cls.cache,
            "TMPDIR": str(cls.base),
        }
        return env

    @classmethod
    def run_sh(cls, root, *args):
        p = subprocess.run(
            ["sh", str(root / "bootstrap" / SH.name), *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=cls.env(),
            timeout=600,
        )
        return Run(p)

    def check_contract(self, r, status, code):
        self.assertEqual(r.code, code, r.stderr)
        self.assertEqual(len(r.lines), 1, r.stdout)  # exactly one JSON object
        j = r.json
        self.assertEqual(j["schema"], "lexscope-bootstrap-1")
        self.assertEqual((j["status"], j["exit_code"]), (status, code))
        for k in ("os", "arch", "uv", "python", "sizes", "actions", "next_command",
                  "next_argv", "error", "created_paths", "log"):  # fmt: skip
            self.assertIn(k, j)
        self.assertTrue(
            all(x.startswith("lexscope-bootstrap: ") for x in r.stderr.splitlines())
        )
        return j

    def test_first_run_contract(self):
        j = self.check_contract(self.first, "ok", 0)
        self.assertEqual(j["root"], str(self.root))
        self.assertIn(POLISH, j["root"])
        self.assertEqual(j["os"], "linux")
        self.assertEqual(j["uv"]["source"], "given")
        self.assertEqual(j["python"]["source"], "given")
        self.assertTrue(j["python"]["fts5"])
        venv = self.root / ".venv" / "bin" / "python"
        self.assertEqual(j["python"]["venv_python"], str(venv))
        self.assertEqual(j["next_argv"][0], str(venv))
        self.assertEqual(j["next_cwd"], str(self.root))
        for part in (
            "setup",
            "--dry-run",
            "--profile basic",
            "--non-interactive",
            "--json",
        ):
            self.assertIn(part, j["next_command"])
        self.assertFalse(j["next_command_complete"])
        self.assertEqual(j["sizes"]["downloaded_bytes"], 0)
        self.assertIn("stage 4/5", self.first.stderr)
        last = json.loads((self.root / "data/bootstrap/last.json").read_text("utf-8"))
        self.assertEqual(
            (last["status"], last["root"]), ("ok", j["root"])
        )  # latest run
        self.assertIsNone(j["error"])

    def test_basic_environment_without_extras(self):
        venv = self.root / ".venv" / "bin" / "python"
        code = (
            "import importlib.util as u, sqlite3, mcp, cryptography\n"
            "sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)')\n"
            "print([m for m in ('onnxruntime', 'numpy', 'torch', 'pyarrow', 'ruff') if u.find_spec(m)])"
        )
        r = call([str(venv), "-I", "-c", code])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "[]")

    def test_rerun_is_idempotent(self):
        j = self.check_contract(self.second, "ok", 0)
        self.assertEqual(j["actions"], ["sync_environment"])
        self.assertEqual(j["sizes"]["downloaded_bytes"], 0)
        self.assertEqual(
            j["python"]["venv_python"], self.first.json["python"]["venv_python"]
        )

    def test_only_own_folders(self):
        created = {p.name for p in self.root.iterdir()}
        self.assertEqual(created - {"lexscope.py", "pyproject.toml", "uv.lock", "tools",
                                    "bootstrap"}, {".venv", "data"})  # fmt: skip
        self.assertEqual(
            {p.name for p in (self.root / "data").iterdir()}, {"bootstrap"}
        )
        self.assertEqual(list(self.home.iterdir()), [])  # nothing written to HOME

    def fresh(self, name):
        tmp = tempfile.mkdtemp(dir=self.base, prefix=name)
        return make_tree(tmp)

    def test_check_mode_changes_nothing(self):
        root = self.fresh("check")
        r = self.run_sh(root, "--check")
        j = self.check_contract(r, "check", 0)
        self.assertEqual(j["mode"], "check")
        self.assertIn(
            "download_uv", j["actions"]
        )  # no uv on the minimal PATH or in HOME
        self.assertGreater(j["sizes"]["uv_archive_bytes"], 5_000_000)
        self.assertIsNone(j["next_command"])
        self.assertFalse((root / "data").exists())
        self.assertFalse((root / ".venv").exists())

    def test_semantic_choice_from_installation_config(self):
        root = self.fresh("sem")
        target = self.base / "sem target"
        target.mkdir()
        cfg = {"schema": "lexscope-config-1",
               "semantic": {"choice": "small", "set": "qwen-small"}}  # fmt: skip
        (target / "lexscope-config.json").write_text(json.dumps(cfg, indent=1))
        j = self.check_contract(
            self.run_sh(root, "--check", "--target", str(target)), "check", 0
        )
        self.assertEqual((j["semantic"], j["semantic_source"]), (True, "config"))
        j = self.check_contract(
            self.run_sh(root, "--check", "--target", str(target), "--semantic"),
            "check",
            0,
        )
        self.assertEqual((j["semantic"], j["semantic_source"]), (True, "flag"))
        cfg["semantic"]["choice"] = "none"
        (target / "lexscope-config.json").write_text(json.dumps(cfg, indent=1))
        j = self.check_contract(
            self.run_sh(root, "--check", "--target", str(target)), "check", 0
        )
        self.assertEqual((j["semantic"], j["semantic_source"]), (False, None))

    def test_offline_without_uv_is_blocked(self):
        root = self.fresh("nouv")
        r = self.run_sh(root, "--offline")
        j = self.check_contract(r, "error", 3)
        self.assertEqual(j["error"]["code"], "uv_missing_offline")
        self.assertTrue(j["error"]["hint"])

    def test_usage_error(self):
        root = self.fresh("usage")
        j = self.check_contract(self.run_sh(root, "--bogus"), "error", 2)
        self.assertEqual(j["error"]["code"], "usage")
        j = self.check_contract(self.run_sh(root, "--dev-trust-key", "xyz"), "error", 2)
        self.assertFalse((root / "data").exists())

    def test_dev_key_completes_the_next_command(self):
        key = "ab" * 32
        r = self.run_sh(self.root, "--offline", "--uv", self.uv, "--python", self.python,
                        "--dev-trust-key", key)  # fmt: skip
        j = self.check_contract(r, "ok", 0)
        self.assertTrue(j["next_command_complete"])
        self.assertIn(key, j["next_command"])
        self.assertNotIn("KLUCZ", j["next_argv"])

    def test_corrupt_archive_is_rejected(self):
        root = self.fresh("bad")
        bad = self.base / "uv-bad.tar.gz"
        bad.write_bytes(b"not the pinned archive")
        r = self.run_sh(root, "--offline", "--uv-archive", str(bad))
        j = self.check_contract(r, "error", 5)
        self.assertEqual(j["error"]["code"], "sha256_mismatch")
        self.assertEqual(list((root / "data/bootstrap/downloads").iterdir()), [])
        self.assertFalse((root / "data/bootstrap/uv").exists())

    def test_pinned_archive_unpacks(self):
        archive = (
            ROOT
            / "data/candidates/beta2/b06/download/uv-x86_64-unknown-linux-gnu.tar.gz"
        )
        if not archive.is_file() or os.uname().machine != "x86_64":
            self.skipTest("downloaded uv archive not present")
        root = self.fresh("archive")
        r = self.run_sh(
            root, "--offline", "--uv-archive", str(archive), "--python", self.python
        )
        j = self.check_contract(r, "ok", 0)
        own = root / "data/bootstrap/uv" / pinned_sh()[0] / "uv"
        self.assertEqual((j["uv"]["source"], j["uv"]["path"]), ("archive", str(own)))
        self.assertEqual(j["actions"], ["unpack_uv", "sync_environment"])
        self.assertEqual(list((root / "data/bootstrap/downloads").iterdir()), [])
        again = self.check_contract(
            self.run_sh(root, "--offline", "--python", self.python), "ok", 0
        )
        self.assertEqual(again["uv"]["source"], "bootstrap")

    def test_python_without_fts5_is_refused(self):
        root = self.fresh("nofts")
        fake = self.base / "fake-python"
        fake.write_text("#!/bin/sh\nexit 1\n")
        fake.chmod(0o755)
        r = self.run_sh(root, "--offline", "--uv", self.uv, "--python", str(fake))
        j = self.check_contract(r, "error", 3)
        self.assertEqual(j["error"]["code"], "python_unusable")

    def test_heartbeat_and_interrupt(self):
        root = self.fresh("int")
        fake = self.base / "fake-uv"
        fake.write_text(
            '#!/bin/sh\ncase "$1" in\n --version) echo "uv 0.13.7 (fake)";;\n'
            " sync) exec sleep 60;;\n *) exit 1;;\nesac\n"
        )
        fake.chmod(0o755)
        p = subprocess.Popen(
            [
                "sh",
                str(root / "bootstrap" / SH.name),
                "--uv",
                str(fake),
                "--python",
                self.python,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=self.env(),
        )
        seen = []
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            line = p.stderr.readline()
            seen.append(line)
            if "still running (15 s)" in line:
                break
        self.assertTrue(any("still running" in x for x in seen), seen)
        p.send_signal(signal.SIGINT)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 6, err)
        j = json.loads(out.strip().splitlines()[-1])
        self.assertEqual((j["status"], j["stage"]), ("interrupted", "sync"))
        self.assertIn("same command", j["error"]["hint"])


if __name__ == "__main__":
    unittest.main()
