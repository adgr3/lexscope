"""After setup: selftest, clients and uninstall (B06, INSTALL.md, agents/install.md).

lexscope.py selftest --target DIR [--no-mcp] [--json]
    The first-result test of an installation, in two separate parts. cli: the commands
    a user runs (art. 1 of the Constitution by its address and by unit_id, a plain search
    "czas pracy", the findings catalogue), each in its own process. mcp_stdio: the server
    started exactly as a client config starts it (--target, never a release folder),
    one real stdio session: list_tools, find_units "czas pracy", get_unit
    DU/1997/483:art-1. Whether the tool is visible in the AI app is a third thing that
    no terminal can check; the result says so (client.visible_verified false).

lexscope.py clients [--target DIR] [--json]
    Known MCP clients of this user (Codex, Claude Desktop, Antigravity, Claude Code):
    config file, signs of installation, LexScope entries and where they point. Reads only.

lexscope.py uninstall --target DIR (--dry-run | --yes) [--json]
    Removes only LexScope's own files: its entries in client configs (backup next to each
    file), the known items of the data directory (releases, packages, downloads, semantic,
    models, lexscope-config.json, setup state) and, through one printed shell command run
    after this process ends, the unpacked code folder with .venv and data/bootstrap. A
    folder with anything unknown is kept and listed; a Git checkout is never removed. The
    Ollama program and its models belong to Ollama and stay (the result says how to remove
    the model). --dry-run changes nothing.
"""

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from tools import mcp_config
from tools import setup_plan as sp

ROOT = Path(__file__).resolve().parent.parent
COMMANDS = ("selftest", "clients", "uninstall")
ARTICLE = "DU/1997/483:art-1"
ARTICLE_TEXT = "Rzeczpospolita Polska jest dobrem wspólnym wszystkich obywateli."
ARTICLE_URL = "https://eli.gov.pl/eli/DU/1997/483/ogl"
SEARCH = "czas pracy"
# Items of a data directory created by lexscope setup (SETUP.md, PACKAGES.md, B04/B05).
OWN_TARGET = (
    "releases",
    "packages",
    "downloads",
    "semantic",
    "models",
    "sync",  # beta.3 user sync overlay from ELI (tools/overlay.py)
    "lexscope-config.json",
    "lexscope-setup-state.json",
)
# data/ of an unpacked code folder: the bootstrap (uv, Python, cache) and the sample index
OWN_CODE_DATA = ("bootstrap", "law.sqlite")
# Files an agent leaves in the installation folder (agents/install.md): the source ZIP
# and the release manifest it checked the ZIP against.
OWN_BASE_PATTERNS = (
    "lexscope-*.zip",
    "lexscope-*.zip.sha256",
    "lexscope-release.json",
    "lexscope-release.sig",
)


def options(sub):
    p = sub.add_parser("selftest", help="first-result test: CLI and MCP stdio (B06)")
    p.add_argument("--target", type=Path, help="data directory of lexscope setup")
    p.add_argument("--no-mcp", action="store_true", help="skip the MCP stdio session")
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")
    p = sub.add_parser("clients", help="MCP clients of this user and LexScope entries")
    p.add_argument("--target", type=Path, help="mark entries of this installation")
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")
    p = sub.add_parser(
        "uninstall", help="remove LexScope's own files and its MCP entries (B06)"
    )
    p.add_argument("--target", type=Path, help="data directory of lexscope setup")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="show, change nothing")
    mode.add_argument("--yes", action="store_true", help="consent: remove now")
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")


def main(a):
    as_json = a.json
    try:
        if a.cmd == "clients":
            result = run_clients(a.target)
        elif a.target is None:
            raise sp.ChoiceError(
                "--target", "Podaj katalog danych instalacji --target."
            )
        elif a.cmd == "selftest":
            result = selftest(Path(a.target), mcp=not a.no_mcp)
        else:
            result = run_uninstall(Path(a.target), a.dry_run, a.yes, as_json)
    except sp.ChoiceError as e:
        err = {"code": "usage", "parameter": e.parameter, "message": str(e)}
        result = sp.envelope(a.cmd, "usage", error=err)
    except OSError as e:
        result = sp.envelope(a.cmd, "error", error={"code": "error", "message": str(e)})
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        stream = sys.stdout if result["exit_code"] in (0, 3) else sys.stderr
        print(render(result), file=stream)
    return result["exit_code"]


# selftest ---------------------------------------------------------------------------------


def _cli(python, target, *argv, timeout=180):
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env = {k: v for k, v in env.items() if not k.startswith("LEXSCOPE_")}
    p = subprocess.run(
        [python, str(ROOT / "lexscope.py"), "--target", str(target), *argv],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        env=env,
    )
    if p.returncode != 0:
        raise RuntimeError(
            f"lexscope.py {argv[0]}: kod {p.returncode}: {p.stderr.strip()[-400:]}"
        )
    return json.loads(p.stdout)


def _first_line(text, n=160):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def check_cli(target, python=None):
    python = python or sys.executable
    out = {"ok": False}
    try:
        found = _cli(python, target, "find", "art. 1 Konstytucji", "--limit", "1")
        hit = (found.get("results") or [{}])[0]
        unit = _cli(python, target, "unit", ARTICLE)
        body = unit.get("body") or unit.get("text") or ""
        out["article"] = {
            "query": "art. 1 Konstytucji",
            "mode": found.get("mode"),
            "unit_id": hit.get("unit_id"),
            "text": _first_line(body),
            "url": unit.get("url"),
            "ok": hit.get("unit_id") == ARTICLE
            and ARTICLE_TEXT in " ".join(body.split()),
        }
        found = _cli(python, target, "find", SEARCH, "--limit", "3")
        rows = found.get("results") or []
        out["search"] = {
            "query": SEARCH,
            "mode": found.get("mode"),
            "hits": len(rows),
            "first": [
                {k: r.get(k) for k in ("unit_id", "label", "title")} for r in rows[:3]
            ],
            "ok": bool(rows),
        }
        fnd = _cli(python, target, "findings", "--limit", "1")
        total = fnd.get("total", len(fnd.get("results") or []))
        out["findings"] = {
            "total": total,
            "label": ((fnd.get("results") or [{}])[0]).get("public_label"),
            "ok": bool(total),
        }
        out["ok"] = all(out[k]["ok"] for k in ("article", "search", "findings"))
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        out["error"] = str(e)[:600]
    return out


def check_mcp(target, python=None, timeout=120):
    """One stdio session with the server started as a client config would start it."""
    entry = mcp_config.server_entry(python, target=target)
    out = {"ok": False, "server": entry}
    try:
        import anyio
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as e:
        out["error"] = f"Brak zależności ({e.name})"
        return out
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    params = StdioServerParameters(
        command=entry["command"], args=entry["args"], env=env
    )

    async def session(log):
        with anyio.fail_after(timeout):
            async with (
                stdio_client(params, log) as (r, w),
                ClientSession(r, w) as s,
            ):
                await s.initialize()
                tools = sorted(t.name for t in (await s.list_tools()).tools)
                found = await s.call_tool("find_units", {"query": SEARCH, "limit": 3})
                got = await s.call_tool("get_unit", {"unit_id": ARTICLE})
                return tools, found, got

    try:
        with open(os.devnull, "w", encoding="utf-8") as log:
            tools, found, got = anyio.run(session, log)
    except Exception as e:  # noqa: BLE001 (reported, not raised)
        out["error"] = f"{type(e).__name__}: {e}"[:600]
        return out
    rows = (found.structuredContent or {}).get("results") or []
    unit = got.structuredContent or {}
    body = " ".join((unit.get("body") or "").split())
    out.update(
        tools=len(tools),
        has_tools={t: t in tools for t in ("find_units", "get_unit", "list_findings")},
        find_units={
            "query": SEARCH,
            "error": bool(found.isError),
            "hits": len(rows),
            "first": rows[0].get("unit_id") if rows else None,
        },
        get_unit={
            "unit_id": unit.get("unit_id"),
            "error": bool(got.isError),
            "text": _first_line(body),
        },
    )
    out["ok"] = (
        not found.isError
        and bool(rows)
        and not got.isError
        and ARTICLE_TEXT in body
        and all(out["has_tools"].values())
    )
    return out


def selftest(target, python=None, mcp=True):
    from tools import pipeline, semantic

    target = target.expanduser().absolute()
    release = pipeline.active(target / "releases" / "ACTIVE")
    if release is None:
        return sp.envelope(
            "selftest",
            "blocked",
            target=str(target),
            error={
                "code": "not_installed",
                "message": f"W {target} nie ma zainstalowanego wydania.",
                "hint": "Najpierw lexscope.py setup --target ... (agents/install.md).",
            },
        )
    cli = check_cli(target, python)
    stdio = check_mcp(target, python) if mcp else {"ok": None, "skipped": True}
    ok = cli["ok"] and stdio["ok"] is not False
    body = {
        "target": str(target),
        "active_release": str(release),
        "cli": cli,
        "mcp_stdio": stdio,
        "semantic": {"choice": semantic.configured(target)},
        "client": {
            "visible_verified": False,
            "note": "Serwer MCP sprawdzono z terminala. Widoczność narzędzia w aplikacji "
            "(Codex, Claude Desktop, Antigravity) potwierdza dopiero pytanie w nowej "
            "rozmowie po ponownym uruchomieniu aplikacji.",
        },
        "answer": (
            f"Wyszukiwanie działa. Art. 1 Konstytucji mówi „{ARTICLE_TEXT}” "
            f"[Oryginał w ELI]({ARTICLE_URL})"
            if cli.get("article", {}).get("ok")
            else None
        ),
    }
    if not ok:
        body["error"] = {
            "code": "selftest_failed",
            "message": "; ".join(x for x in (cli.get("error"), stdio.get("error")) if x)
            or "Wynik testu różni się od oczekiwanego.",
            "hint": "Uruchom lexscope.py setup --verify --target ... --json, a przy "
            "uszkodzeniu setup --repair z tym samym źródłem wydania.",
        }
    return sp.envelope("selftest", "ok" if ok else "error", **body)


# clients -------------------------------------------------------------------------------


def _points_at(desc, target=None, code_dirs=()):
    """Does an existing LexScope entry belong to this installation?"""
    paths = [Path(p).absolute() for p in code_dirs]
    if desc.get("code") and Path(desc["code"]).absolute() in paths:
        return True
    if target is None:
        return False
    t = Path(target).absolute()
    if desc.get("target") and Path(desc["target"]).absolute() == t:
        return True
    rel = desc.get("release")
    return bool(rel and Path(rel).absolute().is_relative_to(t))


def run_clients(target=None):
    found = mcp_config.scan()
    for rec in found:
        for d in rec["entries"].values():
            d["this_installation"] = _points_at(d, target, [ROOT])
    detected = [r["client"] for r in found if r["detected"]]
    return sp.envelope(
        "clients",
        "ok",
        clients=found,
        detected=detected,
        note="Konfigurację zmienia dopiero lexscope.py mcp-config KLIENT --target DANE "
        "--write, po zgodzie użytkownika. Claude Desktop nie ma wersji na Linuksa.",
    )


# uninstall ------------------------------------------------------------------------------


def _is_code_tree(folder):
    folder = Path(folder)
    try:
        project = (folder / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return False
    return (folder / "lexscope.py").is_file() and 'name = "lexscope"' in project


def _own_target_item(p):
    return p.name in OWN_TARGET or p.name.startswith(".lexscope")


def _looks_like_target(t):
    return any((t / n).exists() for n in ("releases", "lexscope-setup-state.json"))


def _bytes(path, seen=None):
    """Bytes on disk; a file linked twice (packages and releases) counts once."""
    seen = set() if seen is None else seen
    path = Path(path)
    paths = [path] if path.is_symlink() or path.is_file() else []
    if not paths:
        for root, _dirs, files in os.walk(path):
            paths += [Path(root) / f for f in files]
    total = 0
    for p in paths:
        with contextlib.suppress(OSError):
            st = p.lstat()
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_size
    return total


def _ps_quote(path):
    return "'" + str(path).replace("'", "''") + "'"


def uninstall_plan(target, code_root=ROOT):
    target = Path(target).expanduser().absolute()
    code_root = Path(code_root).absolute()
    data = {"path": str(target), "remove": [], "keep": [], "is_installation": False}
    if target.is_dir() and _looks_like_target(target):
        data["is_installation"] = True
        for p in sorted(target.iterdir()):
            (data["remove"] if _own_target_item(p) else data["keep"]).append(str(p))
    code_dirs = [code_root]
    legacy = target.parent  # beta.1: the data directory inside the code folder
    if target.name == "data" and legacy != code_root and _is_code_tree(legacy):
        code_dirs.append(legacy)
    if code_root.name.startswith("lexscope-"):  # U07: folders an update kept beside
        for p in sorted(code_root.parent.glob("lexscope-*")):
            if p.is_dir() and p not in code_dirs and _is_code_tree(p):
                code_dirs.append(p)
    code = []
    for c in code_dirs:
        rec = {"path": str(c), "remove": False, "keep_reason": None, "unknown": []}
        if (c / ".git").exists():
            rec["keep_reason"] = "git_checkout"
        elif not _is_code_tree(c):
            rec["keep_reason"] = "not_lexscope_code"
        else:
            d = c / "data"
            if d.is_dir():
                for p in d.iterdir():
                    inside = d == target and _own_target_item(p)
                    if p.name not in OWN_CODE_DATA and not inside:
                        rec["unknown"].append(str(p))
            if rec["unknown"]:
                rec["keep_reason"] = "unknown_files"
            else:
                rec["remove"] = True
        code.append(rec)
    removable = [Path(c["path"]) for c in code if c["remove"]]
    # the installation folder itself (agents/install.md): only when nothing else is in it
    base = code_root.parent
    whole_base = False
    if code_root in removable and code_root.name.startswith("lexscope-"):
        rest = []
        for p in base.iterdir():
            if p in removable or (p == target and not data["keep"]):
                continue
            if any(p.match(pat) for pat in OWN_BASE_PATTERNS) and p.is_file():
                continue
            rest.append(str(p))
        whole_base = not rest
    finish_paths = (
        [base, *(r for r in removable if not r.is_relative_to(base))]
        if whole_base
        else removable
    )
    mcp = []
    for rec in mcp_config.scan():
        for name, d in rec["entries"].items():
            mine = _points_at(d, target, code_dirs)
            mcp.append(
                {
                    "client": rec["client"],
                    "config_path": rec["config_path"],
                    "name": name,
                    "action": "remove" if mine else "keep_other_installation",
                    "points_at": d.get("target") or d.get("release") or d.get("code"),
                }
            )
    finish = None
    if finish_paths:
        finish = {
            "paths": [str(p) for p in finish_paths],
            "posix": "rm -rf -- " + " ".join(shlex.quote(str(p)) for p in finish_paths),
            "powershell": "Remove-Item -LiteralPath "
            + ",".join(_ps_quote(p) for p in finish_paths)
            + " -Recurse -Force",
            "note": "Uruchom po zakończeniu tego polecenia (proces Pythona z .venv "
            "nie może usunąć sam siebie, w Windows plik python.exe jest zablokowany).",
        }
    seen = set()
    size = sum(_bytes(p, seen) for p in [*data["remove"], *removable])
    from tools import semantic

    left = []
    if semantic.configured(target) != "none" or (target / "semantic").exists():
        left.append(
            "Model qwen3-embedding:0.6b w Ollama należy do Ollama. Usunięcie: "
            "ollama rm qwen3-embedding:0.6b (tylko jeśli nie używa go nic innego)."
        )
    return {
        "target": data,
        "code": code,
        "mcp_entries": mcp,
        "finish": finish,
        "bytes": size,
        "left_alone": left,
    }


def run_uninstall(target, dry_run, yes, as_json=True, code_root=ROOT):
    plan = uninstall_plan(target, code_root)
    nothing = (
        not plan["target"]["remove"]
        and not any(m["action"] == "remove" for m in plan["mcp_entries"])
        and not plan["finish"]
    )
    if dry_run or nothing:
        return sp.envelope("uninstall", "ok", dry_run=dry_run, plan=plan, done=None)
    if not yes:
        return sp.envelope(
            "uninstall",
            "blocked",
            plan=plan,
            error={
                "code": "uninstall_consent",
                "parameter": "--yes",
                "message": "Nic nie usunięto. Pokaż plan (--dry-run) użytkownikowi i "
                "po zgodzie powtórz z --yes.",
            },
        )
    done = {"mcp_entries": [], "removed": [], "failed": []}
    for m in plan["mcp_entries"]:
        if m["action"] != "remove":
            continue
        try:
            done["mcp_entries"].append(
                mcp_config.remove(m["client"], m["config_path"], m["name"])
            )
        except (mcp_config.ConfigRefused, OSError) as e:
            done["failed"].append({"path": m["config_path"], "error": str(e)})
    for item in plan["target"]["remove"]:
        p = Path(item)
        try:
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p)
            else:
                p.unlink()
            done["removed"].append(item)
        except OSError as e:
            done["failed"].append({"path": item, "error": str(e)})
    t = Path(plan["target"]["path"])
    with contextlib.suppress(OSError):
        if t.is_dir() and not any(t.iterdir()):
            t.rmdir()
            done["removed"].append(str(t))
    body = {"dry_run": False, "plan": plan, "done": done}
    if done["failed"]:
        body["error"] = {
            "code": "uninstall_locked",
            "message": "Części plików nie usunięto: "
            + "; ".join(f"{f['path']}: {f['error']}" for f in done["failed"])[:600],
            "hint": "Zamknij aplikacje AI, które mogą używać LexScope (Codex, Claude "
            "Desktop, Antigravity), i powtórz to samo polecenie.",
        }
        return sp.envelope("uninstall", "partial", **body)
    return sp.envelope("uninstall", "ok", **body)


# Text -----------------------------------------------------------------------------------


def render(r):
    if "error" in r and r["command"] != "uninstall":
        e = r["error"]
        hint = f"\nCo dalej: {e['hint']}" if e.get("hint") else ""
        return f"błąd: {e['message']}{hint}"
    if r["command"] == "selftest":
        c, m = r["cli"], r["mcp_stdio"]
        lines = [r["answer"] or "Nie udało się potwierdzić art. 1 Konstytucji."]
        if c.get("search"):
            lines.append(f"Wyszukiwanie „{SEARCH}”: {c['search']['hits']} wyników.")
        if c.get("findings"):
            lines.append(f"Znaleziska: {c['findings']['total']}.")
        lines.append(
            "Serwer MCP (stdio): "
            + (
                f"działa, {m.get('tools')} narzędzi."
                if m.get("ok")
                else "pominięty."
                if m.get("skipped")
                else f"BŁĄD {m.get('error')}"
            )
        )
        lines.append(r["client"]["note"])
        return "\n".join(lines)
    if r["command"] == "clients":
        lines = []
        for c in r["clients"]:
            mark = "wykryty" if c["detected"] else "nie wykryto"
            lines.append(f"{c['client']}: {mark}, plik {c['config_path'] or '-'}")
            for n, d in c["entries"].items():
                lines.append(f"    wpis {n}: {d.get('target') or d.get('release')}")
        return "\n".join(lines)
    p = r["plan"]
    lines = [f"Dane: {p['target']['path']}"]
    lines += [f"  usuń {x}" for x in p["target"]["remove"]]
    lines += [f"  zostaw (nieznane) {x}" for x in p["target"]["keep"]]
    lines += [
        f"Wpis MCP {m['name']} w {m['config_path']}: "
        + (
            "usuń (kopia obok)"
            if m["action"] == "remove"
            else "zostaw (inna instalacja)"
        )
        for m in p["mcp_entries"]
    ]
    for c in p["code"]:
        lines.append(
            f"Kod {c['path']}: "
            + (
                "usuń poleceniem końcowym"
                if c["remove"]
                else f"zostaw ({c['keep_reason']})"
            )
        )
    if p["finish"]:
        lines.append("Polecenie końcowe (POSIX): " + p["finish"]["posix"])
        lines.append("Polecenie końcowe (PowerShell): " + p["finish"]["powershell"])
    lines += p["left_alone"]
    if "error" in r:
        lines.append("błąd: " + r["error"]["message"])
    return "\n".join(lines)
