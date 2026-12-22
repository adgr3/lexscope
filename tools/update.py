"""Program update (U07, docs/BETA3.md): find a newer LexScope release and install its code.

lexscope.py update --check --target D [--json]
    Asks GitHub Releases of tools/project.json (GET api.github.com/repos/O/R/releases,
    no login, prereleases included, drafts ignored) for the highest v<semver> tag that
    carries the program assets: lexscope-<version>-source.zip, its .sha256 and the signed
    lexscope-release.json/.sig. Compares it with the installed version. Changes nothing.

lexscope.py update --target D [--yes] [--json]
    Without --yes: the plan (what would be downloaded and run). With --yes:
    1. the release manifest and its signature (key pinned in tools/version.py), saved in
       D/downloads/update/<tag>/;
    2. the source ZIP into L (the parent of the installed code folder; beta.1 and other
       layouts: the platform folder of agents/install.md), SHA-256 of the ZIP compared
       with the signed manifest and the .sha256 file BEFORE anything is unpacked;
    3. unpacked into a temporary folder, its tree digest compared with the manifest, then
       renamed to L/lexscope-<version> (an existing folder is reused only when its tree
       matches, otherwise refused);
    4. the NEW folder's bootstrap (--semantic when the installation uses semantic small);
    5. the NEW code's package source-verify, setup (--release-tag of the new release:
       unchanged data packages are kept), mcp-config --write --check for every client
       entry of this installation, selftest. Every step runs as a subprocess of the new
       folder, so an old version's update logic always drives the new version's tools.
    The old code folder stays; the result names the command that removes it later.
    Progress is kept in D/lexscope-config.json ("update"); an interrupted run resumes
    with the same command. An up-to-date installation downloads nothing.

info(target) describes the installation without network (used by the MCP tool
get_update_info): version, code folder, private Python, data target, sync state and the
exact commands for this installation.
"""

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path

from tools import version as ver
from tools import winfs

ROOT = Path(__file__).resolve().parent.parent
COMMANDS = ("update",)
INFO_SCHEMA = "lexscope-update-info-1"
API = "https://api.github.com"
API_TIMEOUT = 20
PER_PAGE = 20
MAX_API_BYTES = 8 << 20
MAX_SHA_FILE = 4096
UPDATE_DOWNLOADS = Path("downloads") / "update"  # D/downloads/update/<tag>/
STATE_FILE = "lexscope-setup-state.json"
PROFILES = ("basic", "extended", "research", "manual")
KEEP_COMPONENTS = ("acts", "lookup", "findings", "history")
STEP_TIMEOUT = 6 * 3600
# Rough sizes for the plan: a fresh code folder gets its own Python and packages
# (bootstrap estimates); uv is reused from the old folder when it has one.
EST_ENVIRONMENT = 45_000_000
EST_UV = 17_000_000
EST_QWEN_EXTRA = 17_000_000
CLIENT_APPS = {
    "codex": "Codex",
    "claude-desktop": "Claude Desktop",
    "antigravity": "Antigravity",
    "claude": "Claude Code",
}


class UpdateError(Exception):
    """The update could not run now; exit_name is a setup exit name (sp.EXIT)."""

    def __init__(self, message, code="update_error", exit_name="error", hint=None):
        super().__init__(message)
        self.code, self.exit_name, self.hint = code, exit_name, hint


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message):
    print(message, file=sys.stderr, flush=True)


# Layout -------------------------------------------------------------------------------------


def is_windows(system=None):
    return (system or sys.platform).startswith("win")


def platform_base(environ=None, system=None):
    """L of agents/install.md: %LOCALAPPDATA%\\LexScope, ~/Library/Application
    Support/LexScope, $XDG_DATA_HOME/lexscope (default ~/.local/share/lexscope)."""
    environ = os.environ if environ is None else environ
    system = system or sys.platform
    home = Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())
    if is_windows(system):
        local = environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(local) / "LexScope"
    if system == "darwin":
        return home / "Library" / "Application Support" / "LexScope"
    xdg = environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(xdg) / "lexscope"


def default_target(code_root=ROOT, environ=None, system=None):
    """D when --target is not given: data beside an unpacked lexscope-<version>
    folder, else L/data, else the beta.1 ~/lexscope/data that has a release."""
    environ = os.environ if environ is None else environ
    code_root = Path(code_root)
    if code_root.name.startswith("lexscope-") and not (code_root / ".git").exists():
        return code_root.parent / "data"
    d = platform_base(environ, system) / "data"
    home = Path(environ.get("HOME") or environ.get("USERPROFILE") or Path.home())
    legacy = home / "lexscope" / "data"
    if (
        not (d / "releases" / "ACTIVE").is_file()
        and (legacy / "releases" / "ACTIVE").is_file()
    ):
        return legacy
    return d


def code_python(code, system=None):
    code = Path(code)
    if is_windows(system):
        return code / ".venv" / "Scripts" / "python.exe"
    return code / ".venv" / "bin" / "python"


def is_code_tree(folder):
    folder = Path(folder)
    return (folder / "lexscope.py").is_file() and (folder / "pyproject.toml").is_file()


def read_config(target):
    from tools import semantic

    return semantic.read_config(target)


def write_config(target, **changes):
    from tools import semantic

    return semantic.write_config(target, **changes)


def record(target, by, code_root=ROOT, python=None, previous=None):
    """Store the code version that serves this installation in lexscope-config.json."""
    prog = {
        "version": ver.of_folder(code_root) or ver.VERSION,
        "tag": None,
        "code": str(Path(code_root).absolute()),
        "python": str(python or sys.executable),
        "recorded_by": by,
        "recorded": now(),
    }
    prog["tag"] = f"v{prog['version']}"
    old = read_config(target).get("program")
    old = old if isinstance(old, dict) else {}
    if previous is None:  # a new code folder keeps the one it replaced
        if old.get("code") and old["code"] != prog["code"]:
            previous = {k: old.get(k) for k in ("version", "code", "python")}
        else:
            previous = old.get("previous")
    if previous:
        prog["previous"] = previous
    same = ("version", "code", "python", "previous")
    if old and all(old.get(k) == prog.get(k) for k in same):
        return old  # unchanged: the config file is not rewritten
    write_config(target, program=prog)
    return prog


def _downloaded_tags(target):
    d = Path(target) / "downloads" / "releases"
    with contextlib.suppress(OSError):
        return sorted(
            (p.name for p in d.iterdir() if p.is_dir() and ver.of_tag(p.name)),
            key=lambda t: ver.parse(ver.of_tag(t)),
        )
    return []


def _semantic_tags(target):
    out = set()
    for p in sorted((Path(target) / "semantic").glob("*/*/installed.json")):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            tag = json.loads(p.read_text(encoding="utf-8"))["source"].get("tag")
            if ver.of_tag(tag):
                out.add(tag)
    return sorted(out, key=lambda t: ver.parse(ver.of_tag(t)))


def _beta1_layout(target, code):
    """beta.1 kept data in ~/lexscope/data, inside its code folder."""
    target, code = Path(target), Path(code) if code else None
    parent = target.parent
    return (
        target.name == "data"
        and is_code_tree(parent)
        and not parent.name.startswith("lexscope-")
        and not (parent / ".git").exists()
        and (code is None or code == parent)
    )


def mcp_entries(target, codes=(), environ=None):
    """LexScope entries in the known client configs that serve this installation."""
    from tools import lifecycle, mcp_config

    out = []
    for rec in mcp_config.scan(environ):
        for name, d in rec["entries"].items():
            if lifecycle._points_at(d, target, codes):
                out.append(
                    {
                        "client": rec["client"],
                        "config_path": rec["config_path"],
                        "name": name,
                        "code": d.get("code"),
                        "command": d.get("command"),
                        "problems": d.get("problems", []),
                    }
                )
    return out


def installed(target, code_root=ROOT, scan=True, environ=None, system=None):
    """Which code serves the installation in target, and its version.

    Order: lexscope-config.json "program" (written by setup and update since beta.3),
    the code folder of an MCP entry of this target (scan), else the running code. The
    version comes from that folder (tools/version.py, else its name lexscope-<version>),
    the beta.1 layout (data in ~/lexscope/data), the data release tags in
    D/downloads/releases/ or the tag in semantic installed.json."""
    target = Path(target).expanduser().absolute()
    code_root = Path(code_root).absolute()
    cfg = read_config(target)
    prog = cfg.get("program") if isinstance(cfg.get("program"), dict) else {}
    evidence = {
        "config_version": prog.get("version"),
        "downloaded_tags": _downloaded_tags(target),
        "semantic_tags": _semantic_tags(target),
    }
    code = version = source = None
    if prog.get("code") and is_code_tree(prog["code"]):
        code, source = Path(prog["code"]), "config"
        version = prog.get("version") if ver.parse(prog.get("version")) else None
    entries = []
    if code is None and scan:
        entries = mcp_entries(target, [], environ)
        found = [
            Path(e["code"]) for e in entries if e["code"] and is_code_tree(e["code"])
        ]
        if found:
            code = max(found, key=lambda c: ver.parse(ver.of_folder(c)) or ())
            source = "mcp_entry"
    if code is None:
        code, source = code_root, "running"
    if version is None:
        version = ver.of_folder(code)
    if version is None and _beta1_layout(target, code):
        version, source = "0.1.0-beta.1", "beta1_layout"
    if version is None and evidence["downloaded_tags"]:
        version, source = ver.of_tag(evidence["downloaded_tags"][-1]), "downloads"
    if version is None and evidence["semantic_tags"]:
        version, source = ver.of_tag(evidence["semantic_tags"][-1]), "semantic"
    checkout = (code / ".git").exists()
    layout = (
        "checkout"
        if checkout
        else "beta1"
        if _beta1_layout(target, None)
        else "standard"
        if code.name.startswith("lexscope-")
        else "other"
    )
    unpacked = code.name.startswith("lexscope-") and not checkout
    base = code.parent if unpacked else platform_base(environ, system)
    python = prog.get("python") if source == "config" else None
    if not python or not Path(python).exists():
        p = code_python(code, system)
        python = str(p) if p.exists() or code != code_root else sys.executable
    return {
        "version": version,
        "tag": f"v{version}" if version else None,
        "code": str(code),
        "python": str(python),
        "source": source,
        "layout": layout,
        "base": str(base),
        "target": str(target),
        "evidence": evidence,
        "running": {"version": ver.VERSION, "code": str(code_root)},
    }


# Commands for this installation -------------------------------------------------------------


def _ps_arg(x):
    x = str(x)
    if x and all(c.isalnum() or c in "-_.=" for c in x):
        return x
    return "'" + x.replace("'", "''") + "'"


# Without these, Python on Windows writes its pipe output in the ANSI code page and an agent
# reading UTF-8 sees Polish letters as U+FFFD (U11, Codex on Windows 11); agents/install.md
# sets the same two in every PowerShell block.
PS_UTF8 = "$env:PYTHONUTF8 = '1'; [Console]::OutputEncoding = [Text.Encoding]::UTF8; "


def command(python, code, *args, system=None):
    """argv and the shell text (POSIX sh and PowerShell) of lexscope.py ARGS."""
    script = str(Path(code) / "lexscope.py")
    argv = [str(python), script, *map(str, args)]
    posix = " ".join(shlex.quote(x) for x in argv)
    ps = PS_UTF8 + "& " + " ".join(_ps_arg(x) for x in argv)
    return {
        "argv": argv,
        "command": ps if is_windows(system) else posix,
        "posix": posix,
        "powershell": ps,
    }


def commands(inst, system=None):
    p, c, d = inst["python"], inst["code"], inst["target"]

    def cmd(*args, **extra):
        return {**command(p, c, *args, system=system), **extra}

    return {
        "check_program_update": cmd(
            "update", "--check", "--target", d, "--json", network=True,
            changes_files=False, what="czy jest nowsza wersja programu (GitHub)",
        ),
        "update_program_plan": cmd(
            "update", "--target", d, "--json", network=True, changes_files=False,
            what="plan aktualizacji programu, bez zmian",
        ),
        "update_program": cmd(
            "update", "--target", d, "--yes", "--json", network=True,
            changes_files=True, what="aktualizacja programu (po zgodzie użytkownika)",
        ),
        "check_law_changes": cmd(
            "sync", "--check", "--target", d, "--json", network=True,
            changes_files=False,
            what="co się zmieniło w prawie od ostatniej synchronizacji (ELI)",
        ),
        "sync_law": cmd(
            "sync", "--target", d, "--yes", "--json", network=True,
            changes_files=True,
            what="synchronizacja lokalnej bazy z ELI (po zgodzie użytkownika)",
        ),
        "sync_status": cmd(
            "sync", "--status", "--target", d, "--json", network=False,
            changes_files=False,
            what="daty: wydanie bazowe, ostatnia synchronizacja i sprawdzenie",
        ),
        "sync_rollback": cmd(
            "sync", "--rollback", "--target", d, "--json", network=False,
            changes_files=True,
            what="powrót do poprzedniej generacji synchronizacji",
        ),
        "data_rollback": cmd(
            "package", "rollback", "--target", d, "--json", network=False,
            changes_files=True, what="powrót do poprzedniego wydania danych",
        ),
        "selftest": cmd(
            "selftest", "--target", d, "--json", network=False, changes_files=False,
            what="test wyszukiwania i serwera MCP",
        ),
    }  # fmt: skip


def info(target, code_root=ROOT, system=None, environ=None):
    """The installation and its update commands. Read-only, no network, no MCP scan."""
    target = Path(target).expanduser().absolute()
    inst = installed(target, code_root, scan=False, environ=environ, system=system)
    cfg = read_config(target)
    marker = target / "releases" / "ACTIVE"
    active = None
    with contextlib.suppress(OSError):
        active = marker.read_text(encoding="utf-8").strip() or None
    sync_path = target / "sync" / "state.json"
    sync = {"state_path": str(sync_path), "exists": sync_path.is_file(), "state": None}
    if sync["exists"]:
        try:
            if sync_path.stat().st_size > 1 << 20:
                raise ValueError("larger than 1 MB")
            sync["state"] = json.loads(sync_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            sync["error"] = str(e)
    upd = cfg.get("update") if isinstance(cfg.get("update"), dict) else None
    cmds = commands(inst, system)
    prev = (cfg.get("program") or {}).get("previous") if cfg else None
    if isinstance(prev, dict) and prev.get("code") and is_code_tree(prev["code"]):
        cmds["program_rollback"] = {
            **command(
                prev.get("python") or code_python(prev["code"], system),
                prev["code"], "mcp-config", "KLIENT", "--target", str(target),
                "--write", "--check", "--json", system=system,
            ),
            "network": False,
            "changes_files": True,
            "what": f"wpis MCP z powrotem na poprzednią wersję {prev.get('version')} "
            "(KLIENT: codex, claude-desktop, antigravity, claude)",
        }  # fmt: skip
    return {
        "schema": INFO_SCHEMA,
        "program": {
            k: inst[k]
            for k in ("version", "tag", "code", "python", "source", "layout", "base")
        },
        "running": inst["running"],
        "target": str(target),
        "installed": active is not None,
        "data_release": {"active": active},
        "config": {
            "path": str(target / "lexscope-config.json"),
            "exists": (target / "lexscope-config.json").is_file(),
        },
        "semantic": ((cfg.get("semantic") or {}).get("choice")) or "none",
        "sync": sync,
        "last_update": upd,
        "commands": cmds,
        "notes": [
            (
                "Aktualizacja programu i synchronizacja prawa to polecenia CLI: wykonuje je "
                "agent z dostępem do terminala, po zgodzie użytkownika. Narzędzia MCP "
                "niczego nie zmieniają."
            ),
            (
                "Najpierw check_program_update albo check_law_changes (bez zmian na dysku), "
                "potem update_program albo sync_law."
            ),
            (
                "Po aktualizacji programu uruchom ponownie aplikację AI, żeby wczytała nową "
                "wersję serwera MCP."
            ),
        ],
    }


# GitHub Releases ---------------------------------------------------------------------------


def http_get(url, headers, timeout=API_TIMEOUT):
    """(status, lower-case headers, body) of one GET; HTTP errors are returned."""
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            hdrs = {k.lower(): v for k, v in r.headers.items()}
            return r.status, hdrs, r.read(MAX_API_BYTES + 1)
    except urllib.error.HTTPError as e:
        hdrs = {k.lower(): v for k, v in (e.headers or {}).items()}
        body = b""
        with contextlib.suppress(OSError, AttributeError):
            body = e.read(65536)
        return e.code, hdrs, body


def releases_url():
    from tools import release_dist as rd

    owner, repo, _ = rd.repository()
    mirror = rd.override()  # release candidate mirror (U10/U11): same paths under /api
    api = f"{mirror}/api" if mirror else API
    return f"{api}/repos/{owner}/{repo}/releases?per_page={PER_PAGE}"


def fetch_releases(get=None):
    """The list of releases from the GitHub API (prereleases included)."""
    url = releases_url()
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "lexscope-update",
    }
    try:
        status, hdrs, body = (get or http_get)(url, headers)
    except (urllib.error.URLError, HTTPException, OSError) as e:
        raise UpdateError(
            f"Brak połączenia z GitHub ({type(e).__name__}: {e}).",
            "network_unavailable",
            "error",
            "Sprawdź połączenie z internetem i powtórz to samo polecenie. Lokalna "
            "wyszukiwarka działa dalej.",
        ) from e
    hdrs = {str(k).lower(): v for k, v in (hdrs or {}).items()}
    if status in (403, 429) and (
        status == 429 or str(hdrs.get("x-ratelimit-remaining")) == "0"
    ):
        reset = None
        with contextlib.suppress(
            KeyError, TypeError, ValueError, OverflowError, OSError
        ):
            reset = datetime.fromtimestamp(int(hdrs["x-ratelimit-reset"]), UTC)
        when = (
            f" Limit odnowi się o {reset.astimezone().strftime('%H:%M')}."
            if reset
            else ""
        )
        raise UpdateError(
            "GitHub chwilowo ogranicza zapytania bez logowania (60 na godzinę z jednego "
            "adresu)." + when,
            "rate_limited",
            "error",
            "Spróbuj ponownie później tym samym poleceniem. Nic nie zmieniono.",
        )
    if status == 404:
        raise UpdateError(
            f"GitHub nie zna repozytorium {url} (HTTP 404).",
            "repository_not_found",
            "blocked",
            "Sprawdź repository_url w tools/project.json.",
        )
    if status != 200:
        raise UpdateError(
            f"GitHub odpowiedział HTTP {status}.",
            "github_http_error",
            "error",
            "Spróbuj ponownie za kilka minut tym samym poleceniem.",
        )
    if body is None or len(body) > MAX_API_BYTES:
        raise UpdateError("Odpowiedź GitHub jest za duża.", "github_malformed")
    try:
        data = json.loads(body)
    except ValueError as e:
        raise UpdateError(
            f"Odpowiedź GitHub nie jest JSON-em: {e}", "github_malformed"
        ) from e
    if not isinstance(data, list):
        raise UpdateError("Odpowiedź GitHub nie jest listą wydań.", "github_malformed")
    return data


def source_names(version):
    z = f"lexscope-{version}-source.zip"
    return z, z + ".sha256"


def pick(releases):
    """(latest usable release or None, skipped [{tag, reason}])."""
    from tools import release_dist as rd

    best, skipped = None, []
    for r in releases:
        if not isinstance(r, dict):
            skipped.append({"tag": None, "reason": "malformed"})
            continue
        tag = r.get("tag_name")
        if r.get("draft"):
            continue
        v = ver.of_tag(tag)
        if not isinstance(tag, str) or not v or not rd.TAG.fullmatch(tag):
            skipped.append({"tag": tag, "reason": "not_a_version_tag"})
            continue
        assets = {}
        for a in r.get("assets") or ():
            if (
                isinstance(a, dict)
                and isinstance(a.get("name"), str)
                and a.get("state", "uploaded") == "uploaded"
            ):
                assets[a["name"]] = a
        zname, sname = source_names(v)
        missing = [
            n for n in (zname, sname, rd.MANIFEST, rd.SIGNATURE) if n not in assets
        ]
        if missing:
            skipped.append({"tag": tag, "reason": "missing_assets", "missing": missing})
            continue
        size = assets[zname].get("size")
        rec = {
            "tag": tag,
            "version": v,
            "prerelease": bool(r.get("prerelease")),
            "name": r.get("name"),
            "published_at": r.get("published_at"),
            "notes_url": r.get("html_url")
            or f"{rd.repository()[2]}/releases/tag/{tag}",
            "source_zip": {
                "name": zname,
                "bytes": size if isinstance(size, int) else None,
                "digest": assets[zname].get("digest"),
                "url": rd.asset_url(tag, zname),
            },
        }
        if best is None or ver.parse(v) > ver.parse(best["version"]):
            best = rec
    return best, skipped


# Check and plan -----------------------------------------------------------------------------


def _human(n):
    return f"{n / 1e6:.1f} MB" if n is not None else "nieznany rozmiar"


def _pending(cfg, latest):
    upd = cfg.get("update") if isinstance(cfg.get("update"), dict) else {}
    return bool(
        latest
        and upd.get("state") in ("in_progress", "failed")
        and upd.get("tag") == latest["tag"]
    )


def _old_uv(code, system=None):
    name = "uv.exe" if is_windows(system) else "uv"
    for p in sorted((Path(code) / "data" / "bootstrap" / "uv").glob(f"*/{name}")):
        if p.is_file():
            return p
    return None


def check(target, get=None, code_root=ROOT, environ=None, system=None):
    """Installed and latest version; the body of update --check (no changes)."""
    inst = installed(target, code_root, environ=environ, system=system)
    latest, skipped = pick(fetch_releases(get))
    cfg = read_config(inst["target"])
    body = {
        "mode": "check",
        "target": inst["target"],
        "installed": inst,
        "latest": latest,
        "skipped_releases": skipped,
        "checked_at": now(),
    }
    old = inst["version"] or "nieznana"
    if latest is None:
        body.update(
            status="no_release",
            update_available=False,
            summary="Na GitHubie nie ma wydania LexScope z plikami programu.",
        )
        return body, "blocked"
    pending = _pending(cfg, latest)
    available = pending or ver.newer(latest["version"], inst["version"])
    cmds = commands(inst, system)
    if available:
        size = latest["source_zip"]["bytes"]
        extra = EST_ENVIRONMENT + (0 if _old_uv(inst["code"], system) else EST_UV)
        sem = (cfg.get("semantic") or {}).get("choice") == "small"
        extra += EST_QWEN_EXTRA if sem else 0
        total = (size or 0) + extra
        kind = " (wersja testowa)" if latest["prerelease"] else ""
        body.update(
            status="update_incomplete" if pending else "update_available",
            update_available=True,
            download_estimate={
                "source_zip_bytes": size,
                "environment_bytes": extra,
                "total_bytes": total,
            },
            summary=(
                f"Poprzednia aktualizacja do {latest['version']} nie została dokończona. "
                "To samo polecenie ją wznowi."
                if pending
                else f"Jest nowsza wersja LexScope {latest['version']}{kind}, "
                f"zainstalowana to {old}."
            ),
            ask_user=f"Zaktualizować LexScope do {latest['version']}? Pobiorę ok. "
            f"{_human(total)} (kod i środowisko Pythona), a jeśli wydanie "
            "zmienia bazę przepisów, także ją (ok. 190 MB). Ustawienia i "
            "wpisy w aplikacjach zostaną, stary folder programu też (do usunięcia "
            "później).",
            next_command=cmds["update_program"],
            plan_command=cmds["update_program_plan"],
        )
    elif ver.newer(inst["version"], latest["version"]):
        body.update(
            status="newer_installed",
            update_available=False,
            summary=f"Zainstalowana wersja {old} jest nowsza niż najnowsze wydanie "
            f"na GitHubie ({latest['version']}).",
        )
    else:
        body.update(
            status="up_to_date",
            update_available=False,
            summary=f"Masz najnowszą wersję LexScope ({old}).",
        )
    body["notes_url"] = latest["notes_url"]
    if inst["layout"] == "checkout":
        body["warnings"] = [
            (
                "Kod to checkout Git: aktualizuj przez git pull --ff-only i bootstrap tego "
                "folderu, nie przez update."
            )
        ]
    return body, "ok"


def setup_args(target):
    """--profile (and components) of the last setup of this installation."""
    choices = {}
    with contextlib.suppress(OSError, ValueError, AttributeError):
        state = json.loads((Path(target) / STATE_FILE).read_text(encoding="utf-8"))
        choices = state.get("choices") or {}
    profile = choices.get("profile") if choices.get("profile") in PROFILES else "basic"
    args = ["--profile", profile]
    if profile == "manual":
        comps = [c for c in choices.get("components") or () if c in KEEP_COMPONENTS]
        if not comps:
            args = ["--profile", "basic"]
        for c in comps:
            args += ["--component", c]
    if choices.get("text_index") == "prebuilt":
        args += ["--text-index", "prebuilt"]
    return args


def bootstrap_argv(new_code, target, key, semantic, old_uv=None, system=None):
    new_code = Path(new_code)
    if is_windows(system):
        argv = [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(new_code / "bootstrap" / "lexscope-bootstrap.ps1"),
            "-Target", str(target), "-DevTrustKey", key,
        ]  # fmt: skip
        if old_uv:
            argv += ["-Uv", str(old_uv)]
        return argv + (["-Semantic"] if semantic else [])
    argv = [
        "sh", str(new_code / "bootstrap" / "lexscope-bootstrap.sh"),
        "--target", str(target), "--dev-trust-key", key,
    ]  # fmt: skip
    if old_uv:
        argv += ["--uv", str(old_uv)]
    return argv + (["--semantic"] if semantic else [])


def steps_of(inst, latest, target, system=None, old_code=None):
    """The subprocess steps of an update to latest, as argv lists (new folder).

    old_code: the folder being replaced; its bootstrap uv is reused (no download)."""
    key = ver.UPDATE_DEV_KEY
    base = Path(inst["base"])
    new_code = base / f"lexscope-{latest['version']}"
    py = code_python(new_code, system)
    zpath = base / latest["source_zip"]["name"]
    reldir = Path(target) / UPDATE_DOWNLOADS / latest["tag"]
    cfg = read_config(target)
    semantic = (cfg.get("semantic") or {}).get("choice") == "small"
    dev = ["--dev", "--dev-trust-key", key]
    return {
        "new_code": new_code,
        "python": py,
        "zip": zpath,
        "release_dir": reldir,
        "semantic": semantic,
        "bootstrap": bootstrap_argv(
            new_code, target, key, semantic,
            _old_uv(old_code or inst["code"], system), system,
        ),
        "source_verify": command(
            py, new_code, "package", "source-verify", "--release-dir", reldir,
            "--zip", zpath, *dev, "--json", system=system,
        )["argv"],
        "setup": command(
            py, new_code, "setup", "--target", target, *setup_args(target),
            "--release-tag", latest["tag"], "--release-download", *dev,
            "--non-interactive", "--json", system=system,
        )["argv"],
        "selftest": command(
            py, new_code, "selftest", "--target", target, "--json", system=system
        )["argv"],
    }  # fmt: skip


def mcp_argv(py, new_code, target, entry, system=None):
    args = ["mcp-config", entry["client"], "--target", str(target)]
    if entry.get("config_path"):
        args += ["--config", entry["config_path"]]
    return command(py, new_code, *args, "--write", "--check", "--json", system=system)[
        "argv"
    ]


def cleanup_of(old_code, new_code, target, layout):
    """The command that removes the old code folder later (never the active one)."""
    old, new = Path(old_code), Path(new_code)
    if (
        old == new
        or layout == "checkout"
        or not old.name.startswith("lexscope-")
        or (old / ".git").exists()
        or Path(target).absolute().is_relative_to(old)
    ):
        return None
    q = "'" + str(old).replace("'", "''") + "'"
    return {
        "path": str(old),
        "posix": "rm -rf -- " + shlex.quote(str(old)),
        "powershell": f"Remove-Item -LiteralPath {q} -Recurse -Force",
        "note": "Stary folder programu zostaje do czasu, aż nowa wersja zadziała w "
        "aplikacji. Usuń go tym poleceniem dopiero po ponownym uruchomieniu aplikacji "
        "AI i udanym pytaniu (w Windows aplikacja musi być zamknięta). Nie używaj do "
        "tego uninstall: usuwa całą instalację.",
    }


# Running the update -------------------------------------------------------------------------


def run_child(argv, timeout=STEP_TIMEOUT):
    """A step of the new code: stdout captured (JSON), stderr passed through."""
    from tools import release_dist as rd

    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    # the release candidate mirror stays (U10: without it the new code's setup asked
    # github.com for an unpublished tag); other LEXSCOPE_* settings do not leak
    env = {
        k: v
        for k, v in env.items()
        if not k.startswith("LEXSCOPE_") or k == rd.ORIGIN_ENV
    }
    for k in ("VIRTUAL_ENV", "PYTHONPATH", "PYTHONHOME"):
        env.pop(k, None)
    p = subprocess.run(
        [str(x) for x in argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=None,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=env,
    )
    return p.returncode, p.stdout


def parse_json(stdout):
    text = (stdout or "").strip()
    if not text:
        return None
    with contextlib.suppress(ValueError):
        return json.loads(text)
    for line in reversed(text.splitlines()):
        with contextlib.suppress(ValueError):
            data = json.loads(line)
            if isinstance(data, dict):
                return data
    return None


def failed_steps(data):
    """The errors of the steps setup reports as failed: setup has no top-level error."""
    return "; ".join(
        f"{s.get('id')}: {s['error']}"
        for s in ((data or {}).get("execution") or {}).get("steps") or []
        if isinstance(s, dict) and s.get("status") == "failed" and s.get("error")
    )


def _step(runner, name, argv, ok_codes=(0,)):
    log(f"lexscope update: {name}")
    try:
        code, out = runner(argv)
    except FileNotFoundError as e:
        raise UpdateError(
            f"{name}: nie da się uruchomić {argv[0]} ({e}).",
            "step_failed",
            "blocked",
            "Na Windows potrzebny jest PowerShell, na Linuksie i macOS sh.",
        ) from e
    except subprocess.TimeoutExpired as e:
        raise UpdateError(
            f"{name}: przekroczono czas.", "interrupted", "interrupted"
        ) from e
    data = parse_json(out)
    if code not in ok_codes:
        err = (data or {}).get("error") or {}
        exit_name = {5: "integrity", 6: "interrupted", 3: "blocked"}.get(code, "error")
        raise UpdateError(
            f"{name} zakończył się kodem {code}: "
            + (
                err.get("message")
                or failed_steps(data)
                or (out or "").strip()[-400:]
                or "brak wyniku"
            ),
            f"{name}_failed",
            exit_name,
            err.get("hint")
            or "Powtórz to samo polecenie lexscope.py update; gotowe kroki zostaną "
            "pominięte.",
        )
    return code, data or {}


def fetch_manifest(tag, trust, reldir):
    """The signed release manifest (verified with the pinned key) and its source entry;
    the manifest and signature are kept in reldir for source-verify of the new code."""
    from tools import packages as pk
    from tools import pipeline
    from tools import release_dist as rd

    data = rd.fetch_small(tag, rd.MANIFEST, rd.MAX_MANIFEST)
    sig = rd.fetch_small(tag, rd.SIGNATURE, rd.MAX_SIG)
    try:
        signature = trust.verify(
            data, sig, rd.SIG_SCHEMA, rd.SIGN_CONTEXT, "release manifest", rd.SIGNATURE
        )
    except pk.Refused as e:
        raise UpdateError(
            f"Podpis wydania {tag} nie zgadza się z kluczem zapisanym w programie: {e}",
            "untrusted_release",
            "integrity",
            "Zatrzymaj się i zgłoś to. Nic nie pobrano ani nie zmieniono.",
        ) from e
    try:
        m = json.loads(data)
    except ValueError as e:
        raise UpdateError(
            f"manifest {tag} nie jest JSON-em", "release_refused", "integrity"
        ) from e
    problems = []
    if not isinstance(m, dict) or m.get("schema") != rd.SCHEMA:
        problems.append("schema")
        m = m if isinstance(m, dict) else {}
    if m.get("tag") != tag:
        problems.append(f"tag {m.get('tag')!r}")
    if (m.get("project") or {}).get("repository_url", "").rstrip("/") != (
        rd.repository()[2]
    ):
        problems.append("repository")
    if signature.get("key_id") not in (None, m.get("key_id")):
        problems.append("key_id")
    src = m.get("source")
    v = ver.of_tag(tag)
    if not isinstance(src, dict):
        problems.append("no source entry")
    else:
        if src.get("file") != source_names(v)[0]:
            problems.append(f"source file {src.get('file')!r}")
        if src.get("root") != f"lexscope-{v}":
            problems.append(f"source root {src.get('root')!r}")
        if not (
            isinstance(src.get("size"), int) and isinstance(src.get("sha256"), str)
        ):
            problems.append("source size/sha256")
    if problems:
        raise UpdateError(
            f"Manifest wydania {tag} nie pasuje: " + ", ".join(problems),
            "release_refused",
            "integrity",
            "Zatrzymaj się i zgłoś to. Nic nie zmieniono.",
        )
    pipeline.write_atomic(Path(reldir) / rd.MANIFEST, data)
    pipeline.write_atomic(Path(reldir) / rd.SIGNATURE, sig)
    return m, signature


def unpack(zip_path, dest, src):
    """The verified ZIP into dest via a temporary folder and one rename.

    Returns "unpacked" or "present" (dest exists with the same tree)."""
    from tools import release_dist as rd

    dest = Path(dest)
    if dest.exists():
        if rd.code_tree(dest) == src["tree"]:
            return "present"
        raise UpdateError(
            f"Folder {dest} już istnieje i ma inną zawartość niż wydanie.",
            "folder_differs",
            "blocked",
            "Nic nie zmieniono. Przenieś albo usuń ten folder (po sprawdzeniu, że nie ma "
            "w nim Twoich plików) i powtórz polecenie.",
        )
    top, tree = rd.zip_tree(zip_path)  # refuses unsafe member names
    if top != dest.name or tree != src["tree"]:
        raise UpdateError(
            f"ZIP {Path(zip_path).name} ma inną zawartość niż podpisany manifest.",
            "release_refused",
            "integrity",
            "Zatrzymaj się i zgłoś to.",
        )
    for old in dest.parent.glob(f".{dest.name}.unpack-*"):
        shutil.rmtree(old, ignore_errors=True)
    tmp = dest.parent / f".{dest.name}.unpack-{os.getpid()}"
    tmp.mkdir(parents=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            for info in z.infolist():
                out = tmp.joinpath(*info.filename.split("/"))
                if not out.resolve().is_relative_to(tmp.resolve()):
                    raise UpdateError(
                        f"unsafe ZIP member {info.filename}", "release_refused",
                        "integrity",
                    )  # fmt: skip
                if info.is_dir():
                    out.mkdir(parents=True, exist_ok=True)
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as s, out.open("wb") as d:
                    shutil.copyfileobj(s, d, 1 << 20)
                if (info.external_attr >> 16) & 0o100 and os.name != "nt":
                    out.chmod(0o755)
        if rd.code_tree(tmp / top) != src["tree"]:
            raise UpdateError(
                "Rozpakowany kod różni się od manifestu.", "release_refused",
                "integrity",
            )  # fmt: skip
        winfs.replace(tmp / top, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return "unpacked"


def _set_state(target, **changes):
    cfg = read_config(target)
    upd = cfg.get("update") if isinstance(cfg.get("update"), dict) else {}
    upd = {**upd, **changes, "updated": now()}
    write_config(target, update=upd)
    return upd


def _stale_entries(entries, code):
    code = str(Path(code))
    return [e for e in entries if e["code"] and str(Path(e["code"])) != code]


def run(target, yes=False, get=None, runner=None, code_root=ROOT, environ=None,
        system=None):  # fmt: skip
    """update without --check: the plan, or with yes the update. (body, exit name)."""
    from tools import packages as pk
    from tools import release_dist as rd

    runner = runner or run_child
    target = Path(target).expanduser().absolute()
    body, exit_name = check(target, get, code_root, environ, system)
    body["mode"] = "update" if yes else "plan"
    inst = body["installed"]
    if exit_name != "ok":
        return body, exit_name
    entries = mcp_entries(target, [inst["code"]], environ)
    body["mcp_entries"] = entries
    if not body["update_available"]:
        stale = _stale_entries(entries, inst["code"])
        if stale:
            body["warnings"] = [
                *body.get("warnings", []),
                "Wpisy MCP wskazują inny folder programu: "
                + ", ".join(f"{e['client']} ({e['code']})" for e in stale),
            ]
            body["mcp_fix"] = [
                command(
                    inst["python"],
                    inst["code"],
                    *mcp_argv("", "", target, e)[2:],
                    system=system,
                )
                for e in stale
            ]
        return body, "ok"
    if inst["layout"] == "checkout":
        raise UpdateError(
            f"Zainstalowany kod {inst['code']} to checkout Git.",
            "git_checkout",
            "blocked",
            "Aktualizuj przez git pull --ff-only i bootstrap tego folderu.",
        )
    latest = body["latest"]
    previous = {
        "version": inst["version"],
        "code": inst["code"],
        "python": inst["python"],
    }
    cfg = read_config(target)
    if _pending(cfg, latest):  # resume: the folder being replaced is the first one
        previous = (cfg.get("update") or {}).get("previous") or previous
    plan = steps_of(inst, latest, target, system, previous["code"])
    new_code = plan["new_code"]
    body["plan"] = {
        "new_code": str(new_code),
        "python": str(plan["python"]),
        "zip": str(plan["zip"]),
        "zip_present": plan["zip"].is_file(),
        "folder_present": new_code.exists(),
        "semantic": plan["semantic"],
        "steps": [
            {"id": "download", "bytes": latest["source_zip"]["bytes"],
             "url": latest["source_zip"]["url"], "path": str(plan["zip"])},
            {"id": "unpack", "path": str(new_code)},
            {"id": "bootstrap", "argv": plan["bootstrap"]},
            {"id": "source_verify", "argv": plan["source_verify"]},
            {"id": "setup", "argv": plan["setup"]},
            {"id": "mcp", "argv": [mcp_argv(plan["python"], new_code, target, e,
                                            system) for e in entries]},
            {"id": "selftest", "argv": plan["selftest"]},
        ],
        "trust": {"dev_key": ver.UPDATE_DEV_KEY, "pinned_in": "tools/version.py"},
    }  # fmt: skip
    if not yes:
        return body, "ok"

    # --yes ------------------------------------------------------------------------------
    _set_state(
        target, tag=latest["tag"], version=latest["version"], state="in_progress",
        step="download", started=now(), previous=previous,
    )  # fmt: skip
    done = {}
    try:
        base = Path(inst["base"])
        base.mkdir(parents=True, exist_ok=True)
        trust = pk.Trust.from_config(True, [ver.UPDATE_DEV_KEY])
        m, _signature = fetch_manifest(latest["tag"], trust, plan["release_dir"])
        src = m["source"]
        digest = latest["source_zip"].get("digest")
        if (
            isinstance(digest, str)
            and digest.startswith("sha256:")
            and (digest[7:] != src["sha256"])
        ):
            raise UpdateError(
                "SHA-256 ZIP-a według GitHub różni się od podpisanego manifestu.",
                "sha256_mismatch", "integrity", "Zatrzymaj się i zgłoś to.",
            )  # fmt: skip
        zname, sname = source_names(latest["version"])
        side = rd.fetch_small(latest["tag"], sname, MAX_SHA_FILE) or b""
        want = (side.decode("ascii", "replace").split() or [""])[0].lower()
        if want != src["sha256"]:
            raise UpdateError(
                f"{sname} ({want[:16]}…) różni się od podpisanego manifestu "
                f"({src['sha256'][:16]}…). Nic nie rozpakowano.",
                "sha256_mismatch", "integrity", "Zatrzymaj się i zgłoś to.",
            )  # fmt: skip
        zpath = plan["zip"]
        how = rd.download_file(
            rd.asset_url(latest["tag"], zname), zpath, src["size"], src["sha256"], log
        )
        pipeline_write(zpath.with_name(sname), side)
        done["download"] = {
            "status": how,
            "path": str(zpath),
            "bytes": src["size"] if how in ("downloaded", "resumed") else 0,
            "sha256": src["sha256"],
        }
        _set_state(target, step="unpack")
        done["unpack"] = {"status": unpack(zpath, new_code, src), "path": str(new_code)}
        _set_state(target, step="bootstrap")
        _c, boot = _step(runner, "bootstrap", plan["bootstrap"])
        if boot.get("status") != "ok":
            raise UpdateError(
                "bootstrap: " + str((boot.get("error") or {}).get("message")),
                "bootstrap_failed", "error", (boot.get("error") or {}).get("hint"),
            )  # fmt: skip
        py = Path((boot.get("python") or {}).get("venv_python") or plan["python"])
        done["bootstrap"] = {
            "status": "ok",
            "downloaded_bytes": (boot.get("sizes") or {}).get("downloaded_bytes"),
            "actions": boot.get("actions"),
            "semantic": boot.get("semantic"),
        }
        _set_state(target, step="source_verify")
        _c, sv = _step(runner, "source_verify", plan["source_verify"])
        if not sv.get("ok"):
            raise UpdateError(
                "source-verify: kod różni się od podpisanego wydania.",
                "source_verify_failed", "integrity", "Zatrzymaj się i zgłoś to.",
            )  # fmt: skip
        done["source_verify"] = {
            "ok": True,
            "same_bytes": (sv.get("zip") or {}).get("same_bytes"),
            "code_ok": (sv.get("code") or {}).get("ok"),
            "signing": sv.get("signing"),
        }
        _set_state(target, step="setup")
        code, st = _step(runner, "setup", plan["setup"], ok_codes=(0, 4))
        comps = (st.get("plan") or {}).get("components") or []
        done["setup"] = {
            "exit_code": code,
            "kept": [c["id"] for c in comps if c.get("action") == "keep"],
            "changed": [
                c["id"] for c in comps if c.get("action") in ("install", "update", "repair")
            ],
            "downloaded_bytes": sum(
                d.get("bytes") or 0
                for d in st.get("download") or ()
                if d.get("status") in ("downloaded", "resumed")
            ),
            "warnings": [
                w.get("code") for w in (st.get("plan") or {}).get("warnings") or ()
                if isinstance(w, dict)
            ],
        }  # fmt: skip
        _set_state(target, step="mcp")
        changed = []
        for e in entries:
            _c, mc = _step(runner, f"mcp-config {e['client']}",
                           mcp_argv(py, new_code, target, e, system))  # fmt: skip
            w = mc.get("write") or {}
            changed.append(
                {
                    "client": e["client"],
                    "app": CLIENT_APPS.get(e["client"], e["client"]),
                    "config_path": w.get("config_path") or e["config_path"],
                    "status": w.get("status"),
                    "backup": w.get("backup"),
                    "check_ok": (mc.get("check") or {}).get("ok"),
                }
            )
        done["mcp"] = changed
        _set_state(target, step="selftest")
        _c, stt = _step(runner, "selftest", plan["selftest"])
        done["selftest"] = {
            "ok": stt.get("ok", False),
            "answer": stt.get("answer"),
            "mcp_stdio_ok": (stt.get("mcp_stdio") or {}).get("ok"),
        }
        prog = record(target, "update", new_code, py, previous)
        _set_state(target, state="done", step="done", finished=now())
    except UpdateError as e:
        _set_state(target, state="failed", error=e.code)
        e.done = done
        raise
    except KeyboardInterrupt:
        _set_state(target, state="failed", error="interrupted")
        raise
    except pk.PackageError as e:
        _set_state(target, state="failed", error=getattr(e, "code", "error"))
        e.done = done
        raise
    apps = sorted({c["app"] for c in done["mcp"]}) or ["aplikację AI"]
    downloaded = done["download"]["bytes"] + (
        done["bootstrap"]["downloaded_bytes"] or 0
    )
    body.update(
        status="updated",
        old_version=previous["version"],
        new_version=latest["version"],
        program=prog,
        steps=done,
        downloaded_bytes=downloaded + done["setup"]["downloaded_bytes"],
        kept={
            "data_target": str(target),
            "data_packages": done["setup"]["kept"],
            "config": str(target / "lexscope-config.json"),
            "semantic": plan["semantic"],
            "old_code": previous["code"],
        },
        cleanup=cleanup_of(previous["code"], new_code, target, inst["layout"]),
        restart=f"Uruchom ponownie {', '.join(apps)}, żeby wczytać nową wersję "
        "serwera LexScope.",
        summary=f"Zaktualizowano LexScope z {previous['version']} do "
        f"{latest['version']}. Dane i ustawienia zostały.",
    )
    body.pop("next_command", None)
    body.pop("plan_command", None)
    body.pop("ask_user", None)
    return body, "ok" if done["selftest"]["ok"] else "error"


def pipeline_write(path, data):
    from tools import pipeline

    pipeline.write_atomic(path, data)


# CLI ------------------------------------------------------------------------------------------


def options(sub):
    p = sub.add_parser(
        "update", help="check for and install a newer program version (U07)"
    )
    p.add_argument("--target", type=Path, help="data directory of lexscope setup")
    p.add_argument(
        "--check", action="store_true", help="only compare with GitHub Releases"
    )
    p.add_argument(
        "--yes", action="store_true", help="consent: download and install the update"
    )
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")


def main(a, get=None, runner=None, code_root=ROOT):
    from tools import packages as pk
    from tools import setup_plan as sp

    target = a.target or default_target(code_root)
    try:
        if a.check and a.yes:
            raise sp.ChoiceError("--yes", "--check nie łączy się z --yes.")
        if a.check:
            body, exit_name = check(target, get, code_root)
        else:
            body, exit_name = run(target, a.yes, get, runner, code_root)
        if a.target is None:
            body["target_source"] = "default"
        result = sp.envelope("update", exit_name, **body)
    except sp.ChoiceError as e:
        err = {"code": "usage", "parameter": e.parameter, "message": str(e)}
        result = sp.envelope("update", "usage", error=err)
    except UpdateError as e:
        err = {"code": e.code, "message": str(e)}
        if e.hint:
            err["hint"] = e.hint
        result = sp.envelope(
            "update", e.exit_name, status="failed", error=err,
            steps=getattr(e, "done", None), target=str(target),
        )  # fmt: skip
    except pk.PackageError as e:
        name, err = sp.package_error(e)
        result = sp.envelope(
            "update", name, status="failed", error=err,
            steps=getattr(e, "done", None), target=str(target),
        )  # fmt: skip
    except KeyboardInterrupt:
        err = {
            "code": "interrupted",
            "message": "Przerwano. To samo polecenie wznowi aktualizację.",
        }
        result = sp.envelope("update", "interrupted", status="failed", error=err)
    except OSError as e:
        result = sp.envelope(
            "update", "error", status="failed",
            error={"code": "error", "message": str(e)}, target=str(target),
        )  # fmt: skip
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        stream = sys.stdout if result["exit_code"] in (0, 3) else sys.stderr
        print(render(result), file=stream)
    return result["exit_code"]


def render(r):
    lines = []
    if r.get("summary"):
        lines.append(r["summary"])
    err = r.get("error")
    if err:
        lines.append(f"Błąd [{err.get('code')}]: {err.get('message')}")
        if err.get("hint"):
            lines.append(f"Wskazówka: {err['hint']}")
    latest = r.get("latest")
    if latest:
        lines.append(f"Notatki wydania: {latest['notes_url']}")
    if r.get("ask_user"):
        lines.append(r["ask_user"])
    nxt = r.get("next_command")
    if nxt:
        lines.append("Po zgodzie: " + nxt["command"])
    if r.get("restart"):
        lines.append(r["restart"])
    if r.get("cleanup"):
        c = r["cleanup"]
        lines.append(
            "Stary folder programu: "
            + c["path"]
            + ". Usunięcie później: "
            + (c["powershell"] if is_windows() else c["posix"])
        )
    for w in r.get("warnings") or ():
        lines.append(f"Uwaga: {w}")
    return "\n".join(lines)
