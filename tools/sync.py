"""Resumable ELI download into an isolated release. Source files are never modified.

Every request goes through counted(): it enforces POLICY (request budget, stop at the
first refusal) and adds to COST (requests, bytes, seconds). download() keeps at least
POLICY["interval"] seconds between requests, honours Retry-After and backs off on
429/5xx. History acts (N02, --history) may take a PDF from verified local copies
(tools.history plan) before anything is downloaded."""

import hashlib
import json
import shutil
import time
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from tools.audit_acts import describe, inventory, pdf_ok
from tools.refresh_lists import refresh

BASE = "https://eli.gov.pl/api/acts/"
last = 0.0
# max_requests: None or a budget per process; stop_on: HTTP codes that end the run at
# once (no retry); interval: minimum seconds between requests; max_wait: longest
# Retry-After honoured before giving up.
POLICY = {"max_requests": None, "stop_on": (), "interval": 0.58, "max_wait": 120}
COST = Counter()
KIND_NAMES = {"U": "unified", "O": "announced"}


class BudgetExhausted(RuntimeError):
    """The request budget is spent. Saved files stay; the same command resumes."""


class SourceRefused(RuntimeError):
    """The source answered with a code from POLICY['stop_on'] (e.g. 429, 403)."""


def retry_after(error):
    value = (error.headers or {}).get("Retry-After") if error.headers else None
    try:
        return max(0.0, float(value)) if value is not None else None
    except ValueError:
        return None  # HTTP-date form: fall back to the backoff


def download(endpoint):
    global last
    for attempt in range(4):
        time.sleep(max(0, last + POLICY["interval"] - time.monotonic()))
        last = time.monotonic()
        COST["attempts"] += 1
        try:
            with urlopen(
                Request(
                    BASE + endpoint,
                    headers={"User-Agent": "Lexscope research snapshot"},
                ),
                timeout=90,
            ) as response:
                return response.read()
        except (URLError, TimeoutError) as e:
            code = e.code if isinstance(e, HTTPError) else None
            if code in POLICY["stop_on"]:
                raise
            if (
                attempt == 3
                or isinstance(e, HTTPError)
                and code not in (429, 500, 502, 503, 504)
            ):
                raise
            wait = retry_after(e) if isinstance(e, HTTPError) else None
            if wait is not None and wait > POLICY["max_wait"]:
                raise
            time.sleep(max(wait or 0, 10 * (attempt + 1)))
    raise RuntimeError(endpoint)


def counted(fetch, endpoint):
    """One logical request through fetch (download or a test double), within POLICY."""
    budget = POLICY["max_requests"]
    if budget is not None and COST["requests"] >= budget:
        COST["budget_stops"] += 1
        raise BudgetExhausted(
            f"request budget of {budget} spent before {endpoint}; saved files are kept,"
            " repeat the command (with a new budget) to resume"
        )
    COST["requests"] += 1
    started = time.monotonic()
    try:
        data = fetch(endpoint)
    except HTTPError as e:
        COST["errors"] += 1
        if e.code in POLICY["stop_on"]:
            COST["refusals"] += 1
            raise SourceRefused(
                f"HTTP {e.code} for {endpoint} (Retry-After: {retry_after(e)}); stopped"
                " at the first refusal, nothing else was requested"
            ) from e
        raise
    except Exception:
        COST["errors"] += 1
        raise
    finally:
        COST["seconds"] += time.monotonic() - started
    COST["bytes"] += len(data)
    return data


def get(endpoint):
    return counted(download, endpoint)


def cost():
    out = {k: COST[k] for k in ("requests", "bytes", "errors", "refusals")}
    out["seconds"] = round(COST["seconds"], 2)
    return out


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def reuse(src, dest):
    # Link or copy under a temporary name, then rename: an existing dest may be a
    # hardlink shared with another release and must never be written in place.
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.samefile(src):
        return
    tmp = dest.with_name(dest.name + ".link")
    tmp.unlink(missing_ok=True)
    try:
        tmp.hardlink_to(src)
    except OSError:
        shutil.copy2(src, tmp)
    tmp.replace(dest)


def copy_verified(src, dest, size, sha256):
    """Copy a foreign file (never a link: its owner may rewrite it) and check it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".copy")
    tmp.unlink(missing_ok=True)
    shutil.copyfile(src, tmp)
    with tmp.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if tmp.stat().st_size != size or digest != sha256:
        tmp.unlink()
        return False
    tmp.replace(dest)
    return True


def provenance_path(cache, eli):
    return cache / "provenance" / (eli + ".json")


def from_local(cache, eli, candidates, kind, stats):
    """Take a verified local copy (tools.history plan) of variant kind (None: any)."""
    order = sorted(candidates, key=lambda c: c["variant"] != "U")
    for cand in order:
        if kind and cand["variant"] != kind:
            continue
        src = Path(cand["path"])
        if not src.is_file() or src.stat().st_size != cand["size"]:
            stats["local_rejected"] += 1
            continue
        name = eli.replace("/", "-") + f"-{cand['variant']}.pdf"
        if not copy_verified(src, cache / "pdf" / name, cand["size"], cand["sha256"]):
            stats["local_rejected"] += 1
            continue
        record = {
            "origin": "local",
            "source": cand["source"],
            "file": src.name,
            "variant": cand["variant"],
            "size": cand["size"],
            "sha256": cand["sha256"],
            "checks": cand["checks"],
            "plan": cand.get("plan"),
        }
        save(provenance_path(cache, eli), json.dumps(record, indent=1).encode())
        stats["local_reused"] += 1
        stats["local_bytes"] += cand["size"]
        return name
    return None


def fetch_one(cache, seed, act, changed, stats, local=None, offline=False):
    """Details and one PDF of an act. Returns ok, pending (history act whose files are
    not available offline), unavailable (history act without a PDF at the source) or
    invalid (history act whose source file is not a PDF; nothing is stored)."""
    eli = act["eli"]
    history = act.get("scope") == "history"
    rel = Path("eli/act") / (eli + ".json")
    meta = cache / rel
    if not meta.exists():
        if seed and not changed and (seed / rel).is_file():
            reuse(seed / rel, meta)
        elif history and offline:
            meta = None  # offline: a history act may go on without ELI details
        else:
            data = get(eli)
            if json.loads(data).get("ELI") != eli:
                raise ValueError(f"Bad metadata {eli}")
            save(meta, data)
            stats["details_downloaded"] += 1
    files = None
    if meta is not None:
        obj = json.loads(meta.read_bytes())
        if obj["ELI"] != eli:
            raise ValueError(f"Mismatched detail {eli}")
        files = {
            t["type"]: t["fileName"]
            for t in obj["texts"]
            if t["fileName"].lower().endswith(".pdf")
        }
        if history and not files:
            stats["history_unavailable"] += 1
            return "unavailable"
    candidates = (local or {}).get(eli, [])
    if files is not None:
        kind = "U" if "U" in files else "O"
    else:
        variants = {c["variant"] for c in candidates}
        variants |= {
            s
            for s in ("U", "O")
            if pdf_ok(cache / "pdf" / f"{eli.replace('/', '-')}-{s}.pdf")
        }
        kind = "U" if "U" in variants else "O"
    name = eli.replace("/", "-") + f"-{kind}.pdf"
    dest = cache / "pdf" / name
    if pdf_ok(dest):
        stats["cached"] += 1
        return "ok"
    if seed and not (changed and kind == "U"):
        for sub in ("pdf", "pdf_orig"):
            if pdf_ok(seed / sub / name):
                reuse(seed / sub / name, dest)
                if provenance_path(seed, eli).is_file():
                    reuse(provenance_path(seed, eli), provenance_path(cache, eli))
                stats["reused"] += 1
                return "ok"
    if candidates and from_local(
        cache, eli, candidates, kind if files else None, stats
    ):
        return "ok"
    if files is None or (history and offline):
        stats["history_pending"] += 1
        return "pending"
    raw = get(f"{eli}/text/{kind}/" + quote(files[kind], safe=""))
    if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
        if history:
            # One broken source file must not end a bulk history run.
            stats["history_invalid_pdf"] += 1
            print("INVALID", name, len(raw), flush=True)
            return "invalid"
        raise ValueError(f"Invalid PDF {eli}")
    old = seed / "pdf" / name if seed else None
    # A re-downloaded U text with the same bytes keeps the previous (linked) file.
    if (
        old
        and old.is_file()
        and old.stat().st_size == len(raw)
        and old.read_bytes() == raw
    ):
        reuse(old, dest)
        stats["pdf_unchanged"] += 1
        return "ok"
    save(dest, raw)
    stats["pdf_downloaded"] += 1
    print("PDF", name, flush=True)
    return "ok"


def text_kind(cache, act):
    """Kind of the selected text of a history act and its basis; unknown without ELI
    details confirming the variant. Never a statement about wording on a date."""
    eli, pdf = act["eli"], act.get("pdf") or ""
    variant = pdf[-5:-4] if pdf.endswith(".pdf") else None
    path = cache / "eli/act" / (eli + ".json")
    out = {"claimed_variant": variant}
    if path.is_file():
        types = {
            t["type"]
            for t in json.loads(path.read_bytes())["texts"]
            if t["fileName"].lower().endswith(".pdf")
        }
        if variant in types and variant in KIND_NAMES:
            return {**out, "text_kind": KIND_NAMES[variant], "basis": "eli_detail"}
        return {**out, "text_kind": "unknown", "basis": "variant_not_in_eli_detail"}
    return {**out, "text_kind": "unknown", "basis": "no_eli_detail"}


def sync(a):
    release = a.out.resolve()
    cache = release / "cache"
    seed = a.seed.resolve() / "cache" if a.seed else None
    if seed and (seed == cache or not seed.is_dir()):
        raise ValueError("Invalid seed")
    history = tuple(getattr(a, "history", None) or ())
    offline = bool(getattr(a, "offline", False))
    local = {}
    if getattr(a, "local", None):
        from tools.history import load_local

        local = load_local(a.local)
    lists = cache / "eli/list/DU"
    if a.lists:
        for y in range(1918, a.year + 1):
            file = a.lists / f"{y}.json"
            dst = lists / file.name
            if dst.exists() and dst.read_bytes() != file.read_bytes():
                raise ValueError("Use a new --out for a new snapshot")
            if not dst.exists():
                save(dst, file.read_bytes())
    else:
        refresh(lists, a.year)
    acts, info = inventory(cache, history)
    if info["years"] != list(range(1918, a.year + 1)):
        raise ValueError("Invalid year range")
    only = getattr(a, "only", None)
    if only:
        wanted = {
            x.strip()
            for x in Path(only).read_text(encoding="utf-8").split()
            if x.strip()
        }
        acts = {k: v for k, v in acts.items() if k in wanted}
        if not acts:
            raise ValueError(f"No selected act is listed in {only}")
    previous = inventory(seed, history)[0] if seed else {}
    stats = Counter()
    before = Counter(COST)
    removed = sorted(previous.keys() - acts.keys())
    added = sorted(acts.keys() - previous.keys())
    changed = {
        k
        for k in previous.keys() & acts.keys()
        if previous[k]["change_date"] != acts[k]["change_date"]
        or previous[k]["status"] != acts[k]["status"]
    }
    print(
        f"{len(acts)} selected, {len(added)} added, {len(removed)} removed, {len(changed)} changed",
        flush=True,
    )
    outcome = {}
    for eli in sorted(acts, key=lambda k: (k in previous, k not in changed, k)):
        outcome[eli] = fetch_one(
            cache, seed, acts[eli], eli in changed, stats, local, offline
        )
    out = release / "audit/acts"
    rows = []
    for act in acts.values():
        if outcome[act["eli"]] != "ok":
            continue
        flags = describe(cache, act, a.as_of)
        if not flags["pdf_ok"]:
            raise ValueError(act["eli"])
        act["flags"] = [
            k for k, v in flags.items() if v and k not in ("missing_units_text",)
        ]
        if act.get("scope") == "history":
            act.update(text_kind(cache, act))
            prov = provenance_path(cache, act["eli"])
            if prov.is_file():
                act["provenance"] = json.loads(prov.read_bytes())
        rows.append(json.dumps(act, ensure_ascii=False))
    save(out / "acts.jsonl", ("\n".join(rows) + "\n").encode())
    kept = [a for a in acts.values() if outcome[a["eli"]] == "ok"]
    summary = {
        "as_of": str(a.as_of),
        "selected": len(kept),
        "by_kind": Counter(r["kind"] for r in kept),
        "added": added,
        "removed": removed,
        "changed": sorted(changed),
        "stats": stats,
    }
    if history:
        summary.update(
            history_kinds=list(history),
            by_scope={
                scope: Counter(
                    r["kind"] for r in kept if r.get("scope", "current") == scope
                )
                for scope in ("current", "history")
            },
            text_kinds=Counter(r.get("text_kind", "default_scope") for r in kept),
            history_pending=sorted(e for e, s in outcome.items() if s == "pending"),
            history_unavailable=sorted(
                e for e, s in outcome.items() if s == "unavailable"
            ),
            history_invalid_pdf=sorted(e for e, s in outcome.items() if s == "invalid"),
        )
    if only:
        summary["restricted_to"] = str(only)
    summary["cost"] = {k: COST[k] - before[k] for k in ("requests", "bytes", "errors")}
    save(release / "sync.json", json.dumps(summary, indent=2).encode())
    print(dict(stats), flush=True)


def options(p):
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--seed", type=Path)
    p.add_argument("--lists", type=Path)
    p.add_argument("--year", type=int, default=date.today().year)
    p.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    p.add_argument("--index", action="store_true")
    p.add_argument("--notices", action="store_true")
    p.add_argument("--reuse", type=Path)
    p.add_argument("--ocr", type=Path)
    p.add_argument("--alternate", action="store_true")
    p.add_argument("--tokenizer", type=Path, default=Path("data/tokenizer/qwen.json"))
