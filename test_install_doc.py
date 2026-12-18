"""Release test of the install instruction (B06): agents/install.md is the text of
https://mkardas.com/prawo.md and must work downloaded on its own.

Rejects the draft paragraph, placeholder ellipses, old tags, placeholders and incomplete
commands; parses every lexscope.py call of its code blocks with the real CLI parser and
every bootstrap call against the options of the bootstrap scripts."""

import contextlib
import io
import re
import shlex
import unittest
from pathlib import Path

import lexscope
from tools import project

ROOT = Path(__file__).resolve().parent
DOC = ROOT / "agents" / "install.md"
SPEC = ROOT / "docs" / "BETA2_INSTALL.md"
TAG = "v0.1.0-beta.2"
KEY = "18aa47981b268659e156d13a1e7d4d16eca80fa1e1527be69d696835a5732ce5"
SENTENCE = (
    "Zainstaluj mi LexScope według https://mkardas.com/prawo.md i sprawdź, "
    "czy mogę pytać o przepisy."
)
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
VARS = {"P", "C", "D", "K", "L"}
# values with spaces and Polish letters, as on a real machine
SAMPLE = {
    "L": "/tmp/Zażółć Gęślą/.local/share/lexscope",
    "C": "/tmp/Zażółć Gęślą/.local/share/lexscope/lexscope-0.1.0-beta.2",
    "D": "/tmp/Zażółć Gęślą/.local/share/lexscope/data",
    "P": "/tmp/Zażółć Gęślą/.local/share/lexscope/lexscope-0.1.0-beta.2/.venv/bin/python",
    "K": KEY,
    "HOME": "/tmp/Zażółć Gęślą",
    "TMPDIR": "/tmp",
}


def blocks(text):
    return [(m[1], m[2]) for m in FENCE.finditer(text)]


def ps_tokens(line):
    """Tokens of a simple PowerShell command line: '...', "..." and bare words."""
    out = []
    for m in re.finditer(r"'((?:[^']|'')*)'|\"([^\"]*)\"|(\S+)", line):
        if m[1] is not None:
            out.append(m[1].replace("''", "'"))
        elif m[2] is not None:
            out.append(m[2])
        else:
            out.append(m[3])
    return out


def expand(token):
    def sub(m):
        return SAMPLE.get(m[1] or m[2], m[0])

    return re.sub(r"\$\{?(\w+)(?::-[^}]*)?\}?|\$env:(\w+)", sub, token)


def lexscope_calls(lang, code):
    """argv lists after lexscope.py for every call in a code block."""
    calls = []
    for line in code.splitlines():
        if "lexscope.py" not in line or line.lstrip().startswith("#"):
            continue
        for part in re.split(r";\s*", line):
            if "lexscope.py" not in part:
                continue
            words = ps_tokens(part) if lang == "powershell" else shlex.split(part)
            i = next(i for i, w in enumerate(words) if w.endswith("lexscope.py"))
            argv = []
            for w in words[i + 1 :]:
                if w in ("|", ">") or w.startswith(("|", ">")):
                    break
                argv.append(expand(w))
            calls.append(argv)
    return calls


def bootstrap_options():
    sh = (ROOT / "bootstrap" / "lexscope-bootstrap.sh").read_text(encoding="utf-8")
    ps = (ROOT / "bootstrap" / "lexscope-bootstrap.ps1").read_text(encoding="utf-8")
    sh_opts = set(re.findall(r"^\s*(--[a-z-]+)\)", sh, re.MULTILINE))
    params = ps[ps.index("param(") : ps.index(")\n", ps.index("param("))]
    ps_opts = {"-" + n for n in re.findall(r"\$(\w+)", params)}
    return sh_opts, ps_opts


class InstallDoc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = DOC.read_text(encoding="utf-8")
        cls.blocks = blocks(cls.text)
        cls.cfg = project.load()

    def test_no_draft_paragraph_and_no_placeholders(self):
        for path in (DOC, SPEC):  # docs/ stays private, absent from the public tree
            if not path.is_file():
                continue
            self.assertNotIn("Wersja robocza", path.read_text(encoding="utf-8"), path)
        for bad in (
            "…",
            "TODO",
            "KLUCZ",
            "KATALOG",
            "do uzupełnienia",
            "Nie publikować",
        ):
            self.assertNotIn(bad, self.text)
        self.assertNotRegex(self.text, r"\w\.\.\.(\s|$)")
        for lang, code in self.blocks:
            self.assertNotRegex(code, r"<[^<>\s]+>", code)  # <placeholder>
            for line in code.splitlines():
                self.assertFalse(line.rstrip().endswith(("\\", "`")), line)

    def test_only_the_current_tag(self):
        self.assertIn(TAG, self.text)
        self.assertNotRegex(self.text, r"v0\.1\.0-beta\.1\b")
        tags = set(re.findall(r"v\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?", self.text))
        self.assertEqual(tags, {TAG})

    def test_self_contained_links(self):
        for target in re.findall(r"\]\(([^)]+)\)", self.text):
            self.assertRegex(target, r"^https://", target)
        url = self.cfg["repository_url"]
        for needed in (
            f"{url}/releases/tag/{TAG}",
            f"{url}/archive/refs/tags/{TAG}.zip",
            f"{url}/releases/download/{TAG}/lexscope-0.1.0-beta.2-source.zip",
            f"{url}/releases/download/{TAG}/lexscope-0.1.0-beta.2-source.zip.sha256",
            f"{url}/releases/download/{TAG}/lexscope-release.json",
            f"{url}/releases/download/{TAG}/lexscope-release.sig",
        ):
            self.assertIn(needed, self.text)
        self.assertIn(SENTENCE, self.text)
        self.assertIn(KEY, self.text)
        self.assertIn("bfca09b0f9c4200c", self.text)

    def test_annex_covers_both_shells_and_every_step(self):
        langs = [lang for lang, _ in self.blocks]
        self.assertGreaterEqual(langs.count("powershell"), 7)
        self.assertGreaterEqual(langs.count("sh"), 7)
        self.assertEqual(set(langs), {"powershell", "sh", "text"})
        joined = "\n".join(code for _, code in self.blocks)
        for cmd in (
            "source-verify",
            "setup --dry-run",
            "--release-download",
            "selftest",
            "clients",
            "mcp-config",
            "--write --check",
            "--repair",
            "uninstall",
            "--semantic small",
            "--ollama-pull",
            "Get-FileHash",
            "sha256sum -c",
            "Expand-Archive",
        ):
            self.assertIn(cmd, joined, cmd)
        self.assertIn("ac6da0dfba84", self.text)  # exact Ollama model digest
        self.assertNotRegex(self.text, r"(?i)\b8b\b|large")  # beta.2: small only
        self.assertNotRegex(joined, r"\|\s*(sh|bash|iex|Invoke-Expression)\b")
        self.assertNotIn("irm ", joined)

    def test_every_block_defines_what_it_uses(self):
        for lang, code in self.blocks:
            if lang == "text":
                continue
            if lang == "powershell":
                used = set(re.findall(r"\$([A-Z])\b", code)) & VARS
                defined = set(re.findall(r"\$([A-Z]) = ", code))
            else:
                used = set(re.findall(r"\$\{?([A-Z])\b", code)) & VARS
                defined = set(re.findall(r"(?:^|[;\s)])([A-Z])=", code, re.MULTILINE))
            self.assertLessEqual(used, defined, code[:200])

    def test_every_lexscope_call_parses(self):
        parser = lexscope.build_parser()
        n = 0
        for lang, code in self.blocks:
            for argv in lexscope_calls(lang, code):
                n += 1
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    try:
                        parser.parse_args(argv)
                    except SystemExit as e:
                        self.fail(f"{argv}: exit {e.code}: {err.getvalue()[-300:]}")
                if "setup" in argv and "--release-tag" in argv:
                    self.assertIn("--dev-trust-key", argv)
                    self.assertEqual(argv[argv.index("--dev-trust-key") + 1], KEY)
                    self.assertIn("--non-interactive", argv)
                if argv[0] not in ("--target", "package"):
                    self.assertIn("--target", argv, argv)
                    self.assertEqual(argv[argv.index("--target") + 1], SAMPLE["D"])
        self.assertGreaterEqual(n, 30)
        self.assertEqual(
            [p for p in ("selftest", "clients", "uninstall") if p not in self.text], []
        )

    def test_bootstrap_calls_use_existing_options(self):
        sh_opts, ps_opts = bootstrap_options()
        seen = 0
        for lang, code in self.blocks:
            for line in code.splitlines():
                if "lexscope-bootstrap" not in line:
                    continue
                seen += 1
                if lang == "sh":
                    words = shlex.split(line)
                    opts = {w for w in words if w.startswith("--")}
                    self.assertLessEqual(opts, sh_opts, line)
                else:
                    words = ps_tokens(line)
                    i = words.index("-File")
                    opts = {w for w in words[i + 2 :] if w.startswith("-")}
                    self.assertLessEqual(
                        {o.lower() for o in opts}, {o.lower() for o in ps_opts}, line
                    )
                    self.assertIn("-ExecutionPolicy", words)
        self.assertGreaterEqual(seen, 6)

    def test_generated_blocks_are_current(self):
        self.assertEqual(
            [p for p in project.check() if p["path"] == "agents/install.md"], []
        )


if __name__ == "__main__":
    unittest.main()
