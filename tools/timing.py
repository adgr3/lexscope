"""Measure cold starts and per-query latency of CLI, web and MCP on a local release. Read-only."""

import argparse
import asyncio
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
CLI = str(ROOT / "lexscope.py")
HYBRID = "termin wniesienia odwołania"
SIGNATURE = None  # --signature: a case number present in the local judgments


def stats(samples):
    return {
        "median_s": round(statistics.median(samples), 4),
        "max_s": round(max(samples), 4),
        "n": len(samples),
    }


def clock(fn, repeat):
    samples = []
    for _ in range(repeat):
        start = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - start)
    return samples


def options(a, model=True, judgments=True):
    out = ["--release", str(a.release)]
    if model and a.model:
        out += ["--model", str(a.model)]
    return out, (
        ["--judgments", str(a.judgments), "--sources", str(a.sources)]
        if judgments and a.judgments and a.sources
        else []
    )


def cli_run(a, model, *args):
    pre, _ = options(a, model)
    subprocess.run([sys.executable, CLI, *pre, *args], capture_output=True, check=True)


def start_web(a):
    pre, extra = options(a)
    proc = subprocess.Popen(
        [sys.executable, CLI, *pre, "web", *extra, "--port", "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    base = proc.stdout.readline().strip()
    with urlopen(base + "/api/info", timeout=600) as r:
        r.read()
    return proc, base


def mcp_session(a, calls=None):
    with open(os.devnull, "w") as log:
        return asyncio.run(mcp_start(a, log, calls))


async def mcp_start(a, log, calls=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    pre, extra = options(a)
    config = StdioServerParameters(
        command=sys.executable, args=[CLI, *pre, "mcp", *extra]
    )
    start = time.perf_counter()
    async with stdio_client(config, log) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        ready = time.perf_counter() - start
        timings = {}
        for name, tool, args in calls or []:
            samples = []
            for _ in range(a.repeat + 1):  # first call is a warm-up
                t = time.perf_counter()
                result = await s.call_tool(tool, args)
                samples.append(time.perf_counter() - t)
                if result.isError:
                    raise RuntimeError(f"{tool}: {result.content}")
            timings[name] = {**stats(samples[1:]), "first_s": round(samples[0], 4)}
    return ready, timings


def measure(a):
    out = {
        "machine": {
            "python": platform.python_version(),
            "cpus": os.cpu_count(),
            "system": platform.system(),
        },
        "repeat": a.repeat,
        "model": bool(a.model),
        "judgments": bool(a.judgments and a.sources),
        "cold_start": {},
        "query": {},
    }
    cold = out["cold_start"]
    cold["cli_find_address_no_model"] = stats(
        clock(lambda: cli_run(a, False, "find", "art. 52 kp"), a.starts)
    )
    if a.model:
        cold["cli_find_hybrid_with_model"] = stats(
            clock(lambda: cli_run(a, True, "find", HYBRID, "--limit", "10"), a.starts)
        )
    samples = []
    for _ in range(a.starts):
        start = time.perf_counter()
        proc, base = start_web(a)
        samples.append(time.perf_counter() - start)
        proc.terminate()
        proc.wait(30)
    cold["web_first_api_info"] = stats(samples)
    cold["mcp_initialize"] = stats([mcp_session(a)[0] for _ in range(a.starts)])

    # Per-query, in-process through the shared Explorer (what CLI and MCP call).
    from tools.explorer import Explorer

    app = Explorer(a.release, a.model)
    sport = app.contents("DU/2010/857", "Art. 38a")["units"][1]["id"]
    queries = {
        "find_address": lambda: app.find("art. 52 kp"),
        "list_units_38a": lambda: app.contents("DU/2010/857", "Art. 38a"),
        "list_units_constitution_500": lambda: app.contents("DU/1997/483", limit=500),
        "get_unit": lambda: app.unit(sport),
        "related": lambda: app.related("DU/2010/857"),
    }
    if a.model:
        queries["find_hybrid"] = lambda: app.find(HYBRID)
        queries["find_text_only"] = lambda: app.find(HYBRID, mode="text")
    if a.judgments and a.sources:
        from tools import search_judgments as sj

        catalog = a.judgments / "judgments.sqlite"
        shards = sorted((a.judgments / "fts").glob("*.sqlite"))
        rid = sj.lookup(catalog, shards, SIGNATURE, 10)["results"][0]["id"]
        queries["judgment_signature"] = lambda: sj.lookup(
            catalog, shards, SIGNATURE, 10
        )
        queries["judgment_terms"] = lambda: sj.lookup(
            catalog, shards, "rozwiązanie umowy bez wypowiedzenia", 30
        )
        queries["judgment_read_page"] = lambda: sj.read(
            a.sources, catalog, rid, 0, 20000
        )
    inproc = {}
    for name, fn in queries.items():
        first = clock(fn, 1)[0]
        inproc[name] = {**stats(clock(fn, a.repeat)), "first_s": round(first, 4)}
    out["query"]["in_process"] = inproc

    proc, base = start_web(a)
    try:

        def get(action, **params):
            with urlopen(f"{base}/api/{action}?{urlencode(params)}", timeout=600) as r:
                return r.read()

        web = {
            "find_address": lambda: get("find", q="art. 52 kp"),
            "contents_38a": lambda: get(
                "contents", eli="DU/2010/857", label="Art. 38a"
            ),
            "unit": lambda: get("unit", id=sport),
            "related": lambda: get("related", eli="DU/2010/857"),
        }
        if a.model:
            web["find_hybrid"] = lambda: get("find", q=HYBRID)
        if a.judgments and a.sources:
            web["judgments_signature"] = lambda: get("judgments", q=SIGNATURE)
            web["judgment_page"] = lambda: get("judgment", id=rid)
        out["query"]["web_http"] = {}
        for name, fn in web.items():
            first = clock(fn, 1)[0]
            out["query"]["web_http"][name] = {
                **stats(clock(fn, a.repeat)),
                "first_s": round(first, 4),
            }
    finally:
        proc.terminate()
        proc.wait(30)

    calls = [
        ("find_address", "find_units", {"query": "art. 52 kp"}),
        ("list_units_38a", "list_units", {"eli": "DU/2010/857", "label": "Art. 38a"}),
        ("related", "related_acts", {"eli": "DU/2010/857"}),
    ]
    if a.model:
        calls.append(("find_hybrid", "find_units", {"query": HYBRID}))
    if a.judgments and a.sources:
        calls.append(("search_judgments", "search_judgments", {"query": SIGNATURE}))
        calls.append(("get_judgment", "get_judgment", {"id": rid}))
    out["query"]["mcp"] = mcp_session(a, calls)[1]
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("--model", type=Path)
    p.add_argument("--judgments", type=Path)
    p.add_argument("--sources", type=Path)
    p.add_argument(
        "--signature",
        help="case number in the local judgments (needed with --judgments)",
    )
    p.add_argument("--repeat", type=int, default=5)
    p.add_argument("--starts", type=int, default=3)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    if a.judgments and a.sources and not a.signature:
        p.error("--judgments needs --signature")
    global SIGNATURE
    SIGNATURE = a.signature
    result = json.dumps(measure(a), indent=2)
    if a.out:
        a.out.write_text(result + "\n")
    print(result)


if __name__ == "__main__":
    main()
