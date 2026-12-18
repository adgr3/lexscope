"""Portable smoke test of an installed copy (N12): doctor, sample index, search, get,
one MCP stdio session and a setup dry run, all in a temporary folder.

    python tools/smoke.py [--json]

Uses only the interpreter that runs it (sys.executable), no shell, no network, no model,
no client config: the sample index goes to a temporary --db, HOME is not touched, the
dry run plans into a temporary --target. Exit 0 when every step passed, 1 otherwise.
Written for the prepared CI matrix (Linux, macOS, Windows); executed so far on Linux only.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = str(ROOT / "lexscope.py")
QUESTION = "dobrem wspolnym wszystkich obywateli"  # Art. 1 of the Constitution
EXPECTED = "Rzeczpospolita Polska jest dobrem wspólnym"


def child_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}


def cli(*args, timeout=180):
    t = time.monotonic()
    p = subprocess.run(
        [sys.executable, CLI, *args],
        cwd=ROOT,
        env=child_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    try:
        data = json.loads(p.stdout)
    except ValueError:
        data = None
    return p.returncode, data, p.stderr, round(time.monotonic() - t, 2)


def mcp_session(db):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable, args=[CLI, "--db", str(db), "mcp"], env=child_env()
    )

    async def run():
        with (
            anyio.fail_after(120),
            open(os.devnull, "w", encoding="utf-8") as log,  # noqa: ASYNC230
        ):
            async with (
                stdio_client(params, log) as (r, w),
                ClientSession(r, w) as s,
            ):
                await s.initialize()
                tools = (await s.list_tools()).tools
                found = await s.call_tool("search_law", {"query": QUESTION})
                hit = found.structuredContent["results"][0]
                got = await s.call_tool("get_article", {"id": hit["id"]})
                return tools, got.structuredContent

    tools, art = anyio.run(run)
    names = sorted(t.name for t in tools)
    ok = (
        names == ["get_article", "search_law"]
        and all(t.annotations.readOnlyHint for t in tools)
        and EXPECTED in art.get("body", "")
        and art.get("eli") == "DU/1997/483"
    )
    return ok, {"tools": names, "label": art.get("label"), "url": art.get("url")}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="one JSON object on stdout")
    a = ap.parse_args(argv)
    steps = []

    def step(name, ok, **info):
        steps.append({"step": name, "ok": bool(ok), **info})
        if not a.json:
            print(
                f"{'ok  ' if ok else 'FAIL'} {name} {json.dumps(info, ensure_ascii=True)}"
            )

    with tempfile.TemporaryDirectory(prefix="lexscope-smoke-") as tmp:
        db = Path(tmp) / "próbka z ł" / "law.sqlite"
        code, d, err, dt = cli("doctor", "--json")
        env = (d or {}).get("environment", {})
        step(
            "doctor",
            code in (0, 3)
            and env.get("python", {}).get("ok")
            and env.get("sqlite", {}).get("fts5"),
            exit=code,
            seconds=dt,
            problems=[p["code"] for p in (d or {}).get("problems", [])],
        )
        code, d, err, dt = cli("--db", str(db), "index")
        step("index", code == 0, exit=code, seconds=dt, stderr=err[-200:])
        code, d, err, dt = cli("--db", str(db), "search", QUESTION)
        hit = d[0] if isinstance(d, list) and d else {}
        step(
            "search", code == 0 and hit.get("label") == "Art. 1", exit=code, seconds=dt
        )
        if hit:
            code, d, err, dt = cli("--db", str(db), "get", hit["id"])
            step(
                "get",
                code == 0 and d and EXPECTED in json.dumps(d, ensure_ascii=False),
                exit=code,
                seconds=dt,
                url=(d or {}).get("url"),
            )
        t = time.monotonic()
        try:
            ok, info = mcp_session(db)
        except Exception as e:  # noqa: BLE001 (report any start-up failure)
            ok, info = False, {"error": f"{type(e).__name__}: {e}"[:300]}
        step("mcp", ok, seconds=round(time.monotonic() - t, 2), **info)
        target = Path(tmp) / "dane"
        code, d, err, dt = cli(
            "setup", "--dry-run", "--target", str(target), "--non-interactive", "--json"
        )
        step(
            "setup_dry_run",
            code == 0 and d is not None and not target.exists(),
            exit=code,
            seconds=dt,
        )
    ok = all(s["ok"] for s in steps)
    if a.json:
        print(json.dumps({"ok": ok, "python": sys.version.split()[0], "steps": steps}))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
