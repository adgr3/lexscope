"""Program update (U07, tools/update.py, tools/version.py).

No real network: the GitHub API is a fake function, release assets come from a local HTTP
server on 127.0.0.1 with the URL layout of GitHub Releases (release_dist.TEST_ORIGIN), the
release is a tiny fake code tree signed by a TEST key generated for this run, and the
steps that run the new folder (bootstrap, source-verify, setup, mcp-config, selftest) are
a stub runner that records its argv.
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ed25519

from tools import packages as pk
from tools import release_dist as rd
from tools import update as up
from tools import version as ver

ROOT = Path(__file__).resolve().parent
OLD, NEW = "0.1.0-beta.2", "0.1.0-beta.9"
OLD_TAG, NEW_TAG = f"v{OLD}", f"v{NEW}"


# Fixtures ------------------------------------------------------------------------------------


def fake_tree(folder, version):
    """A minimal unpacked code folder: enough for is_code_tree and of_folder."""
    folder.mkdir(parents=True)
    (folder / "lexscope.py").write_text("print('fake lexscope')\n", encoding="utf-8")
    (folder / "pyproject.toml").write_text(
        '[project]\nname = "lexscope"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (folder / "tools").mkdir()
    (folder / "tools" / "version.py").write_text(
        f'VERSION = "{version}"\n', encoding="utf-8"
    )
    (folder / "bootstrap").mkdir()
    sh = folder / "bootstrap" / "lexscope-bootstrap.sh"
    sh.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    sh.chmod(0o755)
    return folder


def sign(key, data):
    raw = pk.public_bytes(key)
    sig = key.sign(rd.SIGN_CONTEXT + data)
    return json.dumps(
        {
            "schema": rd.SIG_SCHEMA,
            "algorithm": "ed25519",
            "key_id": pk.key_id(raw),
            "signature": base64.b64encode(sig).decode(),
        }
    ).encode()


def build_release(base, version, key, tag=None):
    """{asset name: bytes} of a release with a source ZIP of a fake tree."""
    tag = tag or f"v{version}"
    src = fake_tree(base / f"src-{version}", version)
    out = base / f"out-{version}"
    out.mkdir()
    zname = f"lexscope-{version}-source.zip"
    entry = rd.build_source_zip(src, version, out / zname)
    entry.pop("sha256_file")
    manifest = json.dumps(
        {
            "schema": rd.SCHEMA,
            "format": 1,
            "tag": tag,
            "version": version,
            "signing": "dev",
            "key_id": pk.key_id(pk.public_bytes(key)),
            "project": {"repository_url": rd.repository()[2]},
            "components": {},
            "source": entry,
        },
        indent=1,
    ).encode()
    return {
        zname: (out / zname).read_bytes(),
        zname + ".sha256": (out / (zname + ".sha256")).read_bytes(),
        rd.MANIFEST: manifest,
        rd.SIGNATURE: sign(key, manifest),
    }, entry


def api_release(tag, assets, prerelease=True, draft=False, digest=None):
    out = []
    for name, data in assets.items():
        a = {"name": name, "size": len(data), "state": "uploaded"}
        if name.endswith("-source.zip"):
            a["digest"] = digest or "sha256:" + hashlib.sha256(data).hexdigest()
        out.append(a)
    return {
        "tag_name": tag,
        "name": f"LexScope {tag}",
        "draft": draft,
        "prerelease": prerelease,
        "published_at": "2026-12-20T10:00:00Z",
        "html_url": f"{rd.repository()[2]}/releases/tag/{tag}",
        "assets": out,
    }


class FakeGitHub:
    """The releases endpoint of api.github.com: (status, headers, body) or an error."""

    def __init__(self, releases=None, status=200, headers=None, body=None, error=None):
        self.releases, self.status = releases or [], status
        self.headers, self.body, self.error = headers or {}, body, error
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        if self.error:
            raise self.error
        body = self.body if self.body is not None else json.dumps(self.releases)
        return (
            self.status,
            self.headers,
            body.encode() if isinstance(body, str) else body,
        )


class Server:
    """GitHub Releases downloads on 127.0.0.1 (redirect to /objects/, Range)."""

    def __init__(self):
        owner, repo, _ = rd.repository()
        self.prefix = f"/{owner}/{repo}/releases/download/"
        self.assets, self.requests = {}, []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                server.requests.append(self.path)
                if self.path.startswith(server.prefix):
                    tag, _, name = self.path[len(server.prefix) :].partition("/")
                    if (tag, name) not in server.assets:
                        return self.send_error(404)
                    self.send_response(302)
                    self.send_header("Location", f"/objects/{tag}/{name}")
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                tag, _, name = self.path[len("/objects/") :].partition("/")
                data = server.assets.get((tag, name))
                if data is None:
                    return self.send_error(404)
                start = 0
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    start = int(rng[6:-1])
                    self.send_response(206)
                    self.send_header(
                        "Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}"
                    )
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                self.wfile.write(data[start:])
                return None

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.origin = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def publish(self, tag, assets):
        for name, data in assets.items():
            self.assets[(tag, name)] = data

    def objects(self):
        return [p for p in self.requests if p.startswith("/objects/")]

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def codex_entry(home, code, target):
    cfg = home / ".codex" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    py = code / ".venv" / "bin" / "python"
    cfg.write_text(
        "[mcp_servers.lexscope]\n"
        f"command = {json.dumps(str(py))}\n"
        f'args = [{json.dumps(str(code / "lexscope.py"))}, "--target", '
        f'{json.dumps(str(target))}, "mcp"]\n',
        encoding="utf-8",
    )
    return cfg


class StubRunner:
    """The new folder's steps: canned JSON per step, argv recorded."""

    def __init__(self, home, target, fail=None):
        self.home, self.target, self.fail = home, target, fail
        self.calls = []

    def kind(self, argv):
        s = " ".join(map(str, argv))
        for k in ("lexscope-bootstrap", "source-verify", "setup", "mcp-config",
                  "selftest"):  # fmt: skip
            if k in s:
                return k
        return "?"

    def __call__(self, argv):
        k = self.kind(argv)
        self.calls.append((k, [str(x) for x in argv]))
        if self.fail == k:
            return 6, json.dumps({"ok": False, "error": {"code": "interrupted",
                                                         "message": "przerwano"}})  # fmt: skip
        new = Path(argv[1]).parent if k != "lexscope-bootstrap" else None
        if k == "lexscope-bootstrap":
            root = Path(argv[1]).parent.parent
            return 0, json.dumps(
                {
                    "schema": "lexscope-bootstrap-1",
                    "status": "ok",
                    "python": {"venv_python": str(root / ".venv" / "bin" / "python")},
                    "sizes": {"downloaded_bytes": 1000},
                    "actions": ["sync_environment"],
                    "semantic": "--semantic" in argv,
                }
            )
        if k == "source-verify":
            return 0, json.dumps({"ok": True, "zip": {"same_bytes": True},
                                  "code": {"ok": True}, "signing": "dev"})  # fmt: skip
        if k == "setup":
            comps = [
                {"id": c, "action": "keep"} for c in ("acts", "lookup", "findings")
            ]
            return 0, json.dumps({"ok": True, "plan": {"components": comps,
                                                       "warnings": []}})  # fmt: skip
        if k == "mcp-config":
            codex_entry(self.home, new, self.target)  # as the real --write would
            cfg = argv[argv.index("--config") + 1]
            return 0, json.dumps({"ok": True, "write": {"status": "written",
                                  "config_path": cfg, "backup": cfg + ".bak"},
                                  "check": {"ok": True, "tools": 23}})  # fmt: skip
        return 0, json.dumps(
            {"ok": True, "answer": "Wyszukiwanie działa.", "mcp_stdio": {"ok": True}}
        )


def quiet():
    return contextlib.redirect_stderr(io.StringIO())


# Versions ------------------------------------------------------------------------------------


class VersionTests(unittest.TestCase):
    def test_order(self):
        order = ["0.1.0-beta.1", "0.1.0-beta.2", "0.1.0-beta.10", "0.1.0-rc.1",
                 "0.1.0", "0.1.1", "0.2.0-alpha", "0.2.0", "1.0.0"]  # fmt: skip
        keys = [ver.parse(v) for v in order]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))
        self.assertIsNone(ver.parse("nightly"))
        self.assertTrue(ver.newer("0.1.0-beta.3", "0.1.0-beta.2"))
        self.assertFalse(ver.newer("0.1.0-beta.2", "0.1.0-beta.2"))
        self.assertTrue(ver.newer("0.1.0-beta.3", None))
        self.assertFalse(ver.newer(None, "0.1.0"))

    def test_tags(self):
        self.assertEqual(ver.of_tag("v0.1.0-beta.3"), "0.1.0-beta.3")
        for bad in ("0.1.0", "v0.1", "vX", "", None, "v0.1.0-beta.3/../x"):
            self.assertIsNone(ver.of_tag(bad))

    def test_single_source_matches_pyproject_and_bootstrap(self):
        meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(ver.numeric(ver.VERSION), meta["project"]["version"])
        self.assertEqual(ver.TAG, f"v{ver.VERSION}")
        self.assertEqual(ver.of_folder(ROOT), ver.VERSION)
        sh = (ROOT / "bootstrap" / "lexscope-bootstrap.sh").read_text(encoding="utf-8")
        ps = (ROOT / "bootstrap" / "lexscope-bootstrap.ps1").read_text(encoding="utf-8")
        self.assertIn(f'RELEASE_TAG="{ver.TAG}"', sh)
        self.assertIn(f"[string]$ReleaseTag = '{ver.TAG}',", ps)
        self.assertRegex(ver.UPDATE_DEV_KEY, r"^[0-9a-f]{64}$")
        self.assertIn(ver.UPDATE_DEV_KEY,
                      (ROOT / "agents" / "install.md").read_text(encoding="utf-8"))  # fmt: skip

    def test_of_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ver.of_folder(Path(tmp) / "lexscope-0.1.0-beta.2"),
                             "0.1.0-beta.2")  # fmt: skip
            self.assertIsNone(ver.of_folder(Path(tmp) / "lexscope"))
            t = fake_tree(Path(tmp) / "x", "0.1.0-beta.7")
            self.assertEqual(ver.of_folder(t), "0.1.0-beta.7")


# GitHub ----------------------------------------------------------------------------------------


class GitHubTests(unittest.TestCase):
    def assets(self, version):
        z = f"lexscope-{version}-source.zip"
        return {z: b"z", z + ".sha256": b"s", rd.MANIFEST: b"m", rd.SIGNATURE: b"g"}

    def test_pick_highest_usable(self):
        rels = [
            api_release("v0.2.0", self.assets("0.2.0"), draft=True),
            api_release("v0.1.0-beta.10", {rd.MANIFEST: b"m", rd.SIGNATURE: b"s"}),
            api_release("nightly", self.assets("nightly")),
            api_release(NEW_TAG, self.assets(NEW)),
            api_release(OLD_TAG, self.assets(OLD), prerelease=False),
            "garbage",
        ]
        best, skipped = up.pick(rels)
        self.assertEqual((best["tag"], best["version"]), (NEW_TAG, NEW))
        self.assertTrue(best["prerelease"])
        self.assertTrue(best["notes_url"].endswith(f"/releases/tag/{NEW_TAG}"))
        reasons = {s["tag"]: s["reason"] for s in skipped}
        self.assertEqual(reasons["v0.1.0-beta.10"], "missing_assets")
        self.assertEqual(reasons["nightly"], "not_a_version_tag")
        self.assertEqual(reasons[None], "malformed")
        self.assertNotIn("v0.2.0", reasons)  # drafts are ignored, not reported

    def test_request(self):
        gh = FakeGitHub([])
        self.assertEqual(up.fetch_releases(gh), [])
        url, headers = gh.calls[0]
        owner, repo, _ = rd.repository()
        self.assertEqual(
            url, f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=20"
        )
        self.assertNotIn("Authorization", headers)
        self.assertEqual(headers["User-Agent"], "lexscope-update")

    def code_of(self, gh):
        with self.assertRaises(up.UpdateError) as cm:
            up.fetch_releases(gh)
        return cm.exception.code, cm.exception.exit_name

    def test_errors(self):
        self.assertEqual(self.code_of(FakeGitHub(error=OSError("offline"))),
                         ("network_unavailable", "error"))  # fmt: skip
        import urllib.error

        self.assertEqual(
            self.code_of(FakeGitHub(error=urllib.error.URLError("dns")))[0],
            "network_unavailable",
        )
        limited = FakeGitHub(status=403, body="{}", headers={
            "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1797846329"})  # fmt: skip
        self.assertEqual(self.code_of(limited), ("rate_limited", "error"))
        self.assertEqual(self.code_of(FakeGitHub(status=429, body="{}"))[0],
                         "rate_limited")  # fmt: skip
        self.assertEqual(self.code_of(FakeGitHub(status=403, body="{}"))[0],
                         "github_http_error")  # fmt: skip
        self.assertEqual(self.code_of(FakeGitHub(status=500, body=""))[0],
                         "github_http_error")  # fmt: skip
        self.assertEqual(self.code_of(FakeGitHub(status=404, body="{}"))[0],
                         "repository_not_found")  # fmt: skip
        self.assertEqual(self.code_of(FakeGitHub(body="<html>"))[0], "github_malformed")
        self.assertEqual(self.code_of(FakeGitHub(body='{"a": 1}'))[0],
                         "github_malformed")  # fmt: skip


# Installation layout ----------------------------------------------------------------------------


class Layout(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {"HOME": str(self.home)}
        self.base = self.home / ".local" / "share" / "lexscope"
        self.old = fake_tree(self.base / f"lexscope-{OLD}", OLD)
        self.target = self.base / "data"
        (self.target / "releases").mkdir(parents=True)
        (self.target / "releases" / "ACTIVE").write_text("r1\n", encoding="utf-8")

    def installed(self, code_root=None, scan=True):
        return up.installed(self.target, code_root or self.old, scan, self.env, "linux")


class LayoutTests(Layout):
    def test_platform_base(self):
        e = {"HOME": "/h", "LOCALAPPDATA": r"D:\Dane\Lokalne"}
        self.assertEqual(up.platform_base(e, "linux"), Path("/h/.local/share/lexscope"))
        self.assertEqual(
            up.platform_base({**e, "XDG_DATA_HOME": "/x"}, "linux"), Path("/x/lexscope")
        )
        self.assertEqual(up.platform_base(e, "darwin"),
                         Path("/h/Library/Application Support/LexScope"))  # fmt: skip
        self.assertEqual(up.platform_base(e, "win32"),
                         Path(r"D:\Dane\Lokalne") / "LexScope")  # fmt: skip

    def test_running_code_without_config(self):
        inst = self.installed(scan=False)
        self.assertEqual((inst["version"], inst["source"]), (OLD, "running"))
        self.assertEqual((inst["layout"], inst["base"]), ("standard", str(self.base)))
        self.assertEqual(inst["code"], str(self.old))

    def test_mcp_entry_names_the_installed_code(self):
        other = fake_tree(self.base / "lexscope-0.1.0-beta.1x", "0.1.0-beta.1")
        codex_entry(self.home, self.old, self.target)
        inst = self.installed(code_root=other)
        self.assertEqual((inst["version"], inst["source"]), (OLD, "mcp_entry"))
        self.assertEqual(inst["running"]["version"], ver.VERSION)

    def test_config_wins_and_records(self):
        prog = up.record(self.target, "setup", self.old, "/py/old")
        self.assertEqual((prog["version"], prog["tag"]), (OLD, OLD_TAG))
        new = fake_tree(self.base / f"lexscope-{NEW}", NEW)
        prog = up.record(self.target, "setup", new, "/py/new")
        self.assertEqual(
            prog["previous"]["code"], str(self.old)
        )  # kept on a new folder
        prog = up.record(self.target, "setup", new, "/py/new")
        self.assertEqual(prog["previous"]["version"], OLD)  # and on a rerun
        cfg = up.read_config(self.target)
        self.assertEqual(cfg["program"]["code"], str(new))
        inst = self.installed()
        self.assertEqual((inst["version"], inst["source"]), (NEW, "config"))

    def test_beta1_layout(self):
        code = fake_tree(self.home / "lexscope", "x")
        (code / "tools" / "version.py").unlink()  # beta.1 had no tools/version.py
        target = code / "data"
        (target / "releases").mkdir(parents=True)
        inst = up.installed(target, code, True, self.env, "linux")
        self.assertEqual((inst["version"], inst["source"]), ("0.1.0-beta.1",
                                                             "beta1_layout"))  # fmt: skip
        self.assertEqual(inst["layout"], "beta1")
        self.assertEqual(inst["base"], str(self.base))  # new code goes to L, data stays
        self.assertEqual(up.default_target(ROOT, self.env, "linux"), self.target)
        (self.target / "releases" / "ACTIVE").unlink()
        (target / "releases" / "ACTIVE").write_text("r1\n", encoding="utf-8")
        self.assertEqual(up.default_target(ROOT, self.env, "linux"), target)
        self.assertEqual(up.default_target(self.old, self.env, "linux"), self.target)

    def test_beta1_data_with_beta2_code(self):
        code = fake_tree(self.home / "lexscope", "x")
        (code / "tools" / "version.py").unlink()
        target = code / "data"
        (target / "releases").mkdir(parents=True)
        codex_entry(self.home, self.old, target)
        inst = up.installed(target, ROOT, True, self.env, "linux")
        self.assertEqual((inst["version"], inst["source"]), (OLD, "mcp_entry"))
        self.assertEqual((inst["layout"], inst["base"]), ("beta1", str(self.base)))

    def test_inferred_from_downloads_and_semantic(self):
        anon = fake_tree(self.tmp / "code", "x")
        (anon / "tools" / "version.py").unlink()
        (self.target / "downloads" / "releases" / OLD_TAG).mkdir(parents=True)
        (self.target / "downloads" / "releases" / "v0.1.0-beta.1").mkdir()
        inst = up.installed(self.target, anon, False, self.env, "linux")
        self.assertEqual((inst["version"], inst["source"]), (OLD, "downloads"))
        self.assertEqual(
            inst["evidence"]["downloaded_tags"], ["v0.1.0-beta.1", OLD_TAG]
        )
        sem = self.tmp / "t2"
        f = sem / "semantic" / "qwen-small" / "k1" / "installed.json"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"source": {"kind": "remote", "tag": OLD_TAG}}))
        inst = up.installed(sem, anon, False, self.env, "linux")
        self.assertEqual((inst["version"], inst["source"]), (OLD, "semantic"))

    def test_checkout(self):
        inst = up.installed(self.target, ROOT, False, self.env, "linux")
        self.assertEqual(inst["layout"], "checkout" if (ROOT / ".git").exists() else
                         "other")  # fmt: skip

    def test_setup_args_from_state(self):
        self.assertEqual(up.setup_args(self.target), ["--profile", "basic"])
        state = self.target / up.STATE_FILE
        state.write_text(json.dumps({"choices": {"profile": "extended"}}))
        self.assertEqual(up.setup_args(self.target), ["--profile", "extended"])
        state.write_text(json.dumps({"choices": {
            "profile": "manual", "components": ["acts", "model"],
            "text_index": "prebuilt"}}))  # fmt: skip
        self.assertEqual(up.setup_args(self.target),
                         ["--profile", "manual", "--component", "acts",
                          "--text-index", "prebuilt"])  # fmt: skip

    def test_info(self):
        py = self.old / ".venv" / "bin" / "python"
        py.parent.mkdir(parents=True)
        py.write_text("")
        up.record(self.target, "setup", self.old, str(py))
        (self.target / "sync").mkdir()
        (self.target / "sync" / "state.json").write_text('{"cursor": "2026-12-20"}')
        r = up.info(self.target, self.old, "linux", self.env)
        self.assertEqual(r["schema"], up.INFO_SCHEMA)
        self.assertEqual((r["program"]["version"], r["installed"]), (OLD, True))
        self.assertEqual(r["sync"]["state"], {"cursor": "2026-12-20"})
        c = r["commands"]
        for k in ("check_program_update", "update_program", "check_law_changes",
                  "sync_law", "sync_status", "sync_rollback"):  # fmt: skip
            self.assertEqual(c[k]["argv"][:2], [str(self.old / ".venv/bin/python"),
                                                str(self.old / "lexscope.py")])  # fmt: skip
            self.assertIn(str(self.target), c[k]["argv"])
        self.assertEqual(c["check_law_changes"]["argv"][2:5],
                         ["sync", "--check", "--target"])  # fmt: skip
        self.assertIn("--yes", c["update_program"]["argv"])
        self.assertFalse(c["check_program_update"]["changes_files"])
        win = up.info(self.target, self.old, "win32", self.env)["commands"]
        cmd = win["sync_law"]["command"]
        self.assertTrue(cmd.startswith(up.PS_UTF8 + "& "))  # UTF-8 pipe output (U11)
        self.assertEqual(cmd, win["sync_law"]["powershell"])
        self.assertNotIn("PYTHONUTF8", c["sync_law"]["command"])  # posix on linux
        json.dumps(r)


# Check, plan, update -----------------------------------------------------------------------------


class UpdateBase(Layout):
    def setUp(self):
        super().setUp()
        self.key = ed25519.Ed25519PrivateKey.generate()  # TEST key, this run only
        self.enterContext(
            patch.object(ver, "UPDATE_DEV_KEY", pk.public_bytes(self.key).hex())
        )
        self.server = self.enterContext(Server())
        self.enterContext(patch.object(rd, "TEST_ORIGIN", self.server.origin))
        self.assets, self.entry = build_release(self.tmp, NEW, self.key)
        self.server.publish(NEW_TAG, self.assets)
        self.gh = FakeGitHub([api_release(NEW_TAG, self.assets),
                              api_release(OLD_TAG, self.assets)])  # fmt: skip
        uv = self.old / "data" / "bootstrap" / "uv" / "0.13.7" / "uv"
        uv.parent.mkdir(parents=True)
        uv.write_text("#!/bin/sh\n")
        self.uv = uv
        self.cfg = codex_entry(self.home, self.old, self.target)
        self.runner = StubRunner(self.home, self.target)
        self.new = self.base / f"lexscope-{NEW}"

    def run_update(self, yes=True, runner=None, gh=None):
        with quiet():
            return up.run(self.target, yes, gh or self.gh, runner or self.runner,
                          self.old, self.env, "linux")  # fmt: skip

    def update_error(self, **kw):
        with self.assertRaises((up.UpdateError, pk.PackageError)) as cm:
            self.run_update(**kw)
        e = cm.exception
        return getattr(e, "code", None), getattr(e, "exit_name", None)


class CheckTests(UpdateBase):
    def test_update_available(self):
        body, name = up.check(self.target, self.gh, self.old, self.env, "linux")
        self.assertEqual((name, body["status"], body["update_available"]),
                         ("ok", "update_available", True))  # fmt: skip
        self.assertEqual(body["installed"]["version"], OLD)
        self.assertEqual(body["latest"]["version"], NEW)
        self.assertIn(NEW, body["summary"])
        self.assertIn(NEW, body["ask_user"])
        nxt = body["next_command"]["argv"]
        self.assertEqual(nxt[1:], [str(self.old / "lexscope.py"), "update", "--target",
                                   str(self.target), "--yes", "--json"])  # fmt: skip
        est = body["download_estimate"]
        self.assertEqual(est["source_zip_bytes"], len(self.assets[self.entry["file"]]))
        self.assertEqual(est["environment_bytes"], up.EST_ENVIRONMENT)  # uv reused

    def test_up_to_date_and_no_release(self):
        gh = FakeGitHub([api_release(OLD_TAG, build_release(self.tmp / "o", OLD,
                                                            self.key)[0])])  # fmt: skip
        body, name = up.check(self.target, gh, self.old, self.env, "linux")
        self.assertEqual((name, body["status"]), ("ok", "up_to_date"))
        self.assertNotIn("next_command", body)
        body, name = up.check(self.target, FakeGitHub([]), self.old, self.env, "linux")
        self.assertEqual((name, body["status"]), ("blocked", "no_release"))
        older = fake_tree(self.base / "lexscope-0.9.0", "0.9.0")
        body, _ = up.check(self.target, self.gh, older, self.env, "linux")
        self.assertEqual(body["status"], "update_available")  # MCP entry: beta.2...
        self.cfg.unlink()
        body, _ = up.check(self.target, self.gh, older, self.env, "linux")
        self.assertEqual(body["status"], "newer_installed")  # ...the running code 0.9.0

    def test_cli(self):
        import lexscope

        out = io.StringIO()
        argv = ["lexscope.py", "update", "--check", "--target", str(self.target),
                "--json"]  # fmt: skip
        with (
            patch.object(sys, "argv", argv),
            patch.object(up, "http_get", self.gh),
            patch.dict(os.environ, self.env),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as cm,
        ):
            lexscope.main()
        self.assertEqual(cm.exception.code, 0)
        r = json.loads(out.getvalue())
        self.assertEqual((r["command"], r["status"]), ("update", "update_available"))
        out = io.StringIO()
        with (
            patch.object(sys, "argv", argv),
            patch.object(up, "http_get", FakeGitHub(error=OSError("down"))),
            contextlib.redirect_stdout(out),
            self.assertRaises(SystemExit) as cm,
        ):
            lexscope.main()
        self.assertEqual(cm.exception.code, 1)
        self.assertEqual(json.loads(out.getvalue())["error"]["code"],
                         "network_unavailable")  # fmt: skip


class UpdateTests(UpdateBase):
    def test_plan_changes_nothing(self):
        body, name = self.run_update(yes=False)
        self.assertEqual((name, body["mode"], body["status"]),
                         ("ok", "plan", "update_available"))  # fmt: skip
        plan = body["plan"]
        self.assertEqual(plan["new_code"], str(self.new))
        steps = {s["id"]: s for s in plan["steps"]}
        boot = steps["bootstrap"]["argv"]
        self.assertEqual(boot[:2], ["sh", str(self.new / "bootstrap" /
                                              "lexscope-bootstrap.sh")])  # fmt: skip
        self.assertIn("--uv", boot)
        self.assertNotIn("--semantic", boot)
        setup = steps["setup"]["argv"]
        self.assertIn("--release-tag", setup)
        self.assertEqual(setup[setup.index("--release-tag") + 1], NEW_TAG)
        self.assertEqual(steps["mcp"]["argv"][0][2:4], ["mcp-config", "codex"])
        self.assertFalse(self.new.exists())
        self.assertEqual(self.server.objects(), [])
        self.assertEqual(self.runner.calls, [])
        self.assertNotIn("update", up.read_config(self.target))

    def test_success_and_idempotent_rerun(self):
        (self.target / "lexscope-config.json").write_text(json.dumps(
            {"schema": "lexscope-config-1", "semantic": {"choice": "small"}}))  # fmt: skip
        body, name = self.run_update()
        self.assertEqual((name, body["status"]), ("ok", "updated"), body)
        self.assertEqual((body["old_version"], body["new_version"]), (OLD, NEW))
        zname = self.entry["file"]
        self.assertTrue((self.base / zname).is_file())
        self.assertTrue((self.base / f"{zname}.sha256").is_file())
        self.assertEqual(rd.code_tree(self.new), self.entry["tree"])
        self.assertTrue(self.old.is_dir())  # the old folder stays
        steps = body["steps"]
        self.assertEqual(steps["download"]["status"], "downloaded")
        self.assertEqual(steps["download"]["bytes"], self.entry["size"])
        self.assertEqual(steps["unpack"]["status"], "unpacked")
        self.assertEqual(steps["setup"]["kept"], ["acts", "lookup", "findings"])
        self.assertEqual(body["kept"]["data_packages"], ["acts", "lookup", "findings"])
        self.assertEqual([m["client"] for m in steps["mcp"]], ["codex"])
        self.assertEqual(steps["mcp"][0]["status"], "written")
        self.assertIn("Codex", body["restart"])
        self.assertEqual(body["cleanup"]["path"], str(self.old))
        self.assertIn("rm -rf -- ", body["cleanup"]["posix"])
        kinds = [k for k, _ in self.runner.calls]
        self.assertEqual(kinds, ["lexscope-bootstrap", "source-verify", "setup",
                                 "mcp-config", "selftest"])  # fmt: skip
        boot = self.runner.calls[0][1]
        self.assertIn("--semantic", boot)  # the installation uses semantic small
        self.assertEqual(boot[boot.index("--uv") + 1], str(self.uv))
        py = str(self.new / ".venv" / "bin" / "python")
        for _k, argv in self.runner.calls[1:]:
            self.assertEqual(argv[:2], [py, str(self.new / "lexscope.py")])
        sv = self.runner.calls[1][1]
        reldir = Path(sv[sv.index("--release-dir") + 1])
        self.assertTrue((reldir / rd.MANIFEST).is_file())
        self.assertEqual(reldir, self.target / "downloads" / "update" / NEW_TAG)
        cfg = up.read_config(self.target)
        self.assertEqual((cfg["program"]["version"], cfg["program"]["code"]),
                         (NEW, str(self.new)))  # fmt: skip
        self.assertEqual(cfg["program"]["previous"]["code"], str(self.old))
        self.assertEqual(cfg["update"]["state"], "done")
        self.assertEqual(cfg["semantic"], {"choice": "small"})  # kept
        # rerun: nothing downloaded, nothing run
        fetched = list(self.server.objects())
        calls = len(self.runner.calls)
        body, name = self.run_update()
        self.assertEqual((name, body["status"]), ("ok", "up_to_date"))
        self.assertEqual(self.server.objects(), fetched)
        self.assertEqual(len(self.runner.calls), calls)
        self.assertNotIn("warnings", body)  # the MCP entry names the new folder
        info = up.info(self.target, self.new, "linux", self.env)
        self.assertEqual(info["program"]["version"], NEW)
        self.assertIn("program_rollback", info["commands"])

    def test_failed_setup_step_shows_its_error(self):
        """setup reports a failed step in execution.steps, not in a top-level error."""
        report = {"ok": False, "execution": {
            "steps": [{"id": "update_acts", "status": "failed",
                       "error": "[WinError 5] Odmowa dostępu"},
                      {"id": "verify", "status": "not_run"}],
            "network": {"allowed": False}, "note": "x" * 900}}  # fmt: skip
        with quiet(), self.assertRaises(up.UpdateError) as e:
            up._step(lambda argv: (1, json.dumps(report, indent=1)), "setup", ["py"])
        self.assertIn("update_acts: [WinError 5] Odmowa dostępu", str(e.exception))

    def test_interrupted_then_resumed(self):
        runner = StubRunner(self.home, self.target, fail="mcp-config")
        self.assertEqual(self.update_error(runner=runner)[1], "interrupted")
        cfg = up.read_config(self.target)
        self.assertEqual((cfg["update"]["state"], cfg["update"]["step"]),
                         ("failed", "mcp"))  # fmt: skip
        # the new setup has already recorded its code (as the real one does)
        up.record(self.target, "setup", self.new, str(self.new / ".venv/bin/python"))
        body, _ = up.check(self.target, self.gh, self.old, self.env, "linux")
        self.assertEqual(body["status"], "update_incomplete")
        zips = [p for p in self.server.objects() if p.endswith(".zip")]
        body, name = self.run_update()
        self.assertEqual((name, body["status"]), ("ok", "updated"))
        self.assertEqual(body["steps"]["download"]["status"], "present")
        self.assertEqual(body["steps"]["unpack"]["status"], "present")
        self.assertEqual([p for p in self.server.objects() if p.endswith(".zip")], zips)
        self.assertEqual(body["old_version"], OLD)
        self.assertEqual(body["cleanup"]["path"], str(self.old))
        boot = self.runner.calls[0][1]
        self.assertEqual(boot[boot.index("--uv") + 1], str(self.uv))

    def test_sha_sidecar_mismatch_refused_before_download(self):
        z = self.entry["file"]
        self.server.publish(NEW_TAG, {z + ".sha256": b"0" * 64 + b"  x\n"})
        self.assertEqual(self.update_error(), ("sha256_mismatch", "integrity"))
        self.assertFalse(self.new.exists())
        self.assertFalse((self.base / z).exists())
        self.assertEqual(self.runner.calls, [])

    def test_zip_bytes_mismatch_refused_before_unpack(self):
        z = self.entry["file"]
        bad = bytearray(self.assets[z])
        bad[-30] ^= 0xFF  # same size, other bytes
        self.server.publish(NEW_TAG, {z: bytes(bad)})
        _code, name = self.update_error()
        self.assertEqual(name, "integrity")
        self.assertFalse(self.new.exists())
        self.assertFalse((self.base / z).exists())
        self.assertEqual(self.runner.calls, [])

    def test_github_digest_mismatch(self):
        gh = FakeGitHub(
            [api_release(NEW_TAG, self.assets, digest="sha256:" + "1" * 64)]
        )
        self.assertEqual(self.update_error(gh=gh), ("sha256_mismatch", "integrity"))

    def test_other_key_refused(self):
        other = ed25519.Ed25519PrivateKey.generate()
        self.server.publish(
            NEW_TAG, {rd.SIGNATURE: sign(other, self.assets[rd.MANIFEST])}
        )
        self.assertEqual(self.update_error(), ("untrusted_release", "integrity"))
        self.assertFalse((self.base / self.entry["file"]).exists())

    def test_existing_folder_differs(self):
        fake_tree(self.new, "something else")
        self.assertEqual(self.update_error(), ("folder_differs", "blocked"))
        self.assertEqual(self.runner.calls, [])

    def test_existing_verified_folder_reused(self):
        import zipfile

        with zipfile.ZipFile(io.BytesIO(self.assets[self.entry["file"]])) as z:
            z.extractall(self.base)
        (self.new / ".venv").mkdir()  # an earlier bootstrap; not part of the tree
        body, name = self.run_update()
        self.assertEqual((name, body["steps"]["unpack"]["status"]), ("ok", "present"))

    def test_beta1_installation(self):
        legacy = fake_tree(self.home / "lexscope", "x")
        (legacy / "tools" / "version.py").unlink()
        target = legacy / "data"
        release = target / "releases" / "r1"
        release.mkdir(parents=True)
        (target / "releases" / "ACTIVE").write_text("r1\n")
        self.cfg.write_text(  # the beta.1 entry: a fixed --release
            "[mcp_servers.lexscope]\n"
            f"command = {json.dumps(str(legacy / '.venv/bin/python'))}\n"
            f'args = [{json.dumps(str(legacy / "lexscope.py"))}, "--release", '
            f'{json.dumps(str(release))}, "mcp"]\n',
            encoding="utf-8",
        )
        runner = StubRunner(self.home, target)
        with quiet():
            body, name = up.run(target, True, self.gh, runner, ROOT, self.env, "linux")
        self.assertEqual((name, body["status"]), ("ok", "updated"))
        self.assertEqual(body["installed"]["layout"], "beta1")
        self.assertEqual(body["old_version"], "0.1.0-beta.1")
        self.assertTrue(self.new.is_dir())  # new code in L, data stays in ~/lexscope
        setup = runner.calls[2][1]
        self.assertEqual(setup[setup.index("--target") + 1], str(target))
        self.assertNotIn("--uv", runner.calls[0][1])  # beta.1 had no bootstrap
        self.assertEqual([k for k, _ in runner.calls].count("mcp-config"), 1)
        self.assertIsNone(body["cleanup"])  # ~/lexscope holds the data: uninstall
        self.assertEqual(up.read_config(target)["program"]["code"], str(self.new))

    def test_git_checkout_refused(self):
        (self.old / ".git").mkdir()
        self.assertEqual(self.update_error(), ("git_checkout", "blocked"))


if __name__ == "__main__":
    unittest.main()
