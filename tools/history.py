"""Gap plan and verified local copies for historical acts (N02, SYNC.md).

python -m tools.history --lists data/live/DU --active data/releases/ACTIVE \
    --lean LEAN_DATA [--vendor POLAND_LAW] --kinds statute --out data/candidates/night/n02/RUN

History means acts outside the default scope (statuses other than "obowiązujący" and
"akt posiada tekst jednolity"). For each such act missing from the release the plan
says what can fill it, in the order the pipeline uses them:

  reuse_verified      a local PDF passed every check below; sync copies it (never links
                      it: the owner may rewrite it) and records provenance and SHA-256
  needs_verification  a local candidate exists (PDF that failed a check, extracted text
                      in foreign JSONL, vendor Markdown) but nothing proves it is this act
  fetch_eli           no local candidate; the ELI list does not deny a PDF
  no_source           no local candidate and the ELI list says textPDF=false

Checks of a local PDF: name DU-YYYY-POS-V.pdf of this ELI, %PDF- header and %%EOF, bytes
not shared with another ELI (collective issue), a text layer on the first pages, the
position "poz. POS" and at least half of the title words on those pages. Passing them
identifies the document; it says nothing about the version on a date. The variant
letter in the file name is a claim until ELI details confirm it (tools.sync.text_kind).
Foreign JSONL and Markdown are never used as text, only counted as candidates.
Read-only: SQLite in mode=ro, JSONL streamed, PDF folders listed without recursion.
"""

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools.audit_acts import STATUSES
from tools.audit_coverage import (
    KINDS,
    collective,
    read_lists,
    read_units,
    read_vendor,
    resolve_marker,
    ro,
    scan_pdfs,
)
from tools.build_snapshot import fold

CATEGORIES = ("reuse_verified", "needs_verification", "fetch_eli", "no_source")
STOP = {"ustawa", "dnia", "sprawie", "zmianie", "niektorych", "oraz", "ustawy"}
INTERVAL = 0.58  # tools.sync.POLICY["interval"]: lower bound per request


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def first_pages(path, pages=2):
    try:
        proc = subprocess.run(
            ["pdftotext", "-f", "1", "-l", str(pages), "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.decode("utf-8", "replace") if proc.returncode == 0 else None


def title_words(title):
    return [w for w in re.findall(r"\w{5,}", fold(title)) if w not in STOP]


def verify_local(path, eli, title, shared=False):
    """Checks of one local PDF candidate. ok only when every check passes."""
    path = Path(path)
    _, year, pos = eli.split("/")
    checks = {}
    m = re.fullmatch(r"DU-([0-9]{4})-([0-9]+)-([A-Z]+)\.pdf", path.name)
    checks["name_matches_eli"] = bool(m and (m[1], m[2]) == (year, pos))
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(1024)
        f.seek(max(0, size - 2048))
        tail = f.read()
    checks["pdf_structure"] = head.startswith(b"%PDF-") and b"%%EOF" in tail
    checks["unique_bytes"] = not shared
    text = first_pages(path) if checks["pdf_structure"] else None
    flat = " ".join(fold(text or "").split())
    checks["text_layer"] = len(flat) >= 200
    checks["position"] = bool(re.search(rf"\bpoz\.?\s*{pos}\b", flat))
    words = title_words(title)
    found = sum(1 for w in words if w in flat)
    score = round(found / len(words), 2) if words else 0.0
    checks["title_words"] = score >= 0.5
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "title_score": score,
        "sha256": digest,
        "size": size,
        "variant": m[3] if m else None,
    }


def load_local(plan_path):
    """Verified candidates of a plan.jsonl: {eli: [candidate]} for tools.sync."""
    out = {}
    plan_path = Path(plan_path)
    with plan_path.open(encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            if row["category"] != "reuse_verified":
                continue
            out[row["eli"]] = [
                {**c, "plan": plan_path.parent.name}
                for c in row["candidates"]
                if c.get("verified")
            ]
    return out


def release_acts(release):
    if not release:
        return set()
    with closing(ro(Path(release) / "acts.sqlite")) as db:
        return {e for (e,) in db.execute("SELECT eli FROM acts")}


def detail_sizes(release, limit=3000):
    """Sizes of ELI detail records of a release (measured, for the transfer estimate)."""
    sizes = []
    base = Path(release) / "cache/eli/act/DU" if release else None
    if not base or not base.is_dir():
        return sizes
    for year in sorted(os.scandir(base), key=lambda e: e.name):
        if not year.is_dir():
            continue
        for e in os.scandir(year.path):
            if e.name.endswith(".json"):
                sizes.append(e.stat().st_size)
                if len(sizes) >= limit:
                    return sizes
    return sizes


def plan(
    lists,
    out,
    lean=None,
    release=None,
    vendor=None,
    kinds=("statute",),
    workers=4,
    verify=True,
    log=print,
):
    started = now()
    acts, list_info = read_lists(lists)
    in_release = release_acts(release)
    scope = {
        eli: row
        for eli, row in acts.items()
        if KINDS[row["type"]] in kinds and row.get("status") not in STATUSES
    }
    missing_default = sorted(
        e
        for e, row in acts.items()
        if KINDS[row["type"]] in kinds
        and row.get("status") in STATUSES
        and in_release
        and e not in in_release
    )
    targets = {e: r for e, r in scope.items() if e not in in_release}
    folders = []
    if lean:
        folders = [
            ("lean_pdf", Path(lean) / "cache/pdf"),
            ("lean_pdf_orig", Path(lean) / "cache/pdf_orig"),
        ]
    files, file_stats = scan_pdfs(folders, set(acts), None)
    shared = collective(files)
    log(
        f"history plan: {len(targets)} acts, scanning local candidates", file=sys.stderr
    )
    units, units_pdf, vendor_map = {}, {}, {}
    if lean:
        _, units, _ = read_units(Path(lean) / "units.jsonl", set(targets))
        _, units_pdf, _ = read_units(Path(lean) / "units_pdf.jsonl", set(targets))
    if vendor:
        vendor_map, _ = read_vendor(Path(vendor), set(targets))
    jobs = [
        (eli, f)
        for eli in targets
        for f in files.get(eli, [])
        if f["state"] == "ok" or verify is False
    ]
    results = {}

    def check(job):
        eli, f = job
        if not verify:
            return job, None
        return job, verify_local(
            f["path"], eli, targets[eli].get("title") or "", eli in shared
        )

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (eli, f), result in pool.map(check, jobs):
            results[(eli, f["path"])] = result
    rows, counts = [], {c: Counter() for c in CATEGORIES}
    failed_checks = Counter()
    by_decade = defaultdict(list)
    for eli, f in jobs:
        r = results[(eli, f["path"])]
        if r and r["ok"] and r["variant"] == "O":
            by_decade[int(eli.split("/")[1]) // 10 * 10].append(r["size"])
    for eli in sorted(targets, key=lambda e: tuple(int(x) for x in e.split("/")[1:])):
        row = targets[eli]
        cands = []
        for f in files.get(eli, []):
            r = results.get((eli, f["path"]))
            cand = {
                "source": f["dir"],
                "path": str(Path(f["path"]).resolve()),
                "variant": f["variant"],
                "size": f["size"],
                "state": f["state"],
                "verified": bool(r and r["ok"]),
            }
            if r:
                cand.update(
                    sha256=r["sha256"], checks=r["checks"], title_score=r["title_score"]
                )
                failed_checks.update(k for k, v in r["checks"].items() if not v)
            cands.append(cand)
        texts = [
            name
            for name, present in (
                ("lean_units", (units.get(eli) or {}).get("nonblank")),
                ("lean_units_pdf", (units_pdf.get(eli) or {}).get("nonblank")),
                ("vendor_markdown", vendor_map.get(eli)),
            )
            if present
        ]
        reasons = []
        if any(c["verified"] for c in cands):
            category = "reuse_verified"
        elif cands or texts:
            category = "needs_verification"
            for c in cands:
                bad = [k for k, v in (c.get("checks") or {}).items() if not v]
                reasons += bad or [f"pdf_{c['state']}"]
            reasons += [f"text_only:{t}" for t in texts if not cands]
        elif row.get("textPDF") is False:
            category = "no_source"
        else:
            category = "fetch_eli"
        kind = KINDS[row["type"]]
        counts[category][kind] += 1
        rows.append(
            {
                "eli": eli,
                "kind": kind,
                "year": int(eli.split("/")[1]),
                "status": row.get("status") or "bez statusu",
                "title": row.get("title"),
                "text_pdf": row.get("textPDF"),
                "category": category,
                "reasons": sorted(set(reasons)),
                "fetchable": row.get("textPDF") is not False,
                "text_candidates": texts,
                "candidates": cands,
            }
        )
    # Cost ------------------------------------------------------------------------------
    dsizes = detail_sizes(release)
    detail_median = statistics.median(dsizes) if dsizes else None
    all_sizes = [s for v in by_decade.values() for s in v]
    overall = statistics.median(all_sizes) if all_sizes else None

    def pdf_estimate(eli):
        sizes = by_decade.get(int(eli.split("/")[1]) // 10 * 10)
        return statistics.median(sizes) if sizes and len(sizes) >= 5 else overall

    n = Counter(r["category"] for r in rows)
    reuse_bytes = sum(
        min(
            (c for c in r["candidates"] if c["verified"]),
            key=lambda c: c["variant"] != "U",
        )["size"]
        for r in rows
        if r["category"] == "reuse_verified"
    )
    fetch_rows = [r for r in rows if r["category"] == "fetch_eli"]
    verify_rows = [
        r for r in rows if r["category"] == "needs_verification" and r["fetchable"]
    ]

    def est(rs):
        if overall is None:
            return None
        return int(sum(pdf_estimate(r["eli"]) for r in rs))

    requests = n["reuse_verified"] + 2 * len(fetch_rows)
    cost = {
        "requests_minimum": requests,
        "requests_if_needs_verification_fetched": requests + 2 * len(verify_rows),
        "requests_note": "1 ELI detail per reused act, detail + PDF per fetched act;"
        " notices of amended originals and retries are not included",
        "time_seconds_lower_bound": round(requests * INTERVAL),
        "detail_bytes_median_measured": detail_median,
        "detail_bytes_estimate": int(detail_median * requests)
        if detail_median
        else "unknown",
        "pdf_bytes_fetch_eli_estimate": est(fetch_rows) or "unknown",
        "pdf_bytes_needs_verification_estimate": est(verify_rows) or "unknown",
        "pdf_estimate_basis": "median size of verified local O PDFs per decade"
        " (overall median below 5 samples)",
        "disk_reuse_copy_bytes": reuse_bytes,
        "disk_reuse_hardlink_bytes": 0,
        "disk_texts_bytes": "unknown",
        "same_filesystem": bool(
            lean and Path(lean).stat().st_dev == Path(out).parent.stat().st_dev
        )
        if lean
        else None,
    }
    report = {
        "tool": "tools.history",
        "started": started,
        "finished": now(),
        "kinds": list(kinds),
        "inputs": {
            "lists": Path(lists).name,
            "release": Path(release).name if release else None,
            "lean": bool(lean),
            "vendor": bool(vendor),
            "verify_content": verify,
        },
        "default_scope": {
            "statuses": list(STATUSES),
            "in_release": sum(
                1
                for e, row in acts.items()
                if e in in_release and KINDS[row["type"]] in kinds
            ),
            "missing_from_release": len(missing_default),
        },
        "history": {
            "total": len(scope),
            "in_release": len(scope) - len(targets),
            "missing": len(targets),
            "by_status": dict(
                Counter(r.get("status") or "bez statusu" for r in targets.values())
            ),
        },
        "categories": {c: dict(counts[c]) for c in CATEGORIES},
        "category_totals": {c: n[c] for c in CATEGORIES},
        "needs_verification_split": dict(
            Counter(
                "local_pdf_failed_checks" if r["candidates"] else "text_only"
                for r in rows
                if r["category"] == "needs_verification"
            )
        ),
        "needs_verification_reasons": dict(
            Counter(x for r in rows for x in r["reasons"]).most_common()
        ),
        "failed_checks": dict(failed_checks.most_common()),
        "local_files": dict(file_stats),
        "collective_suspect": len(shared & set(targets)),
        "cost": cost,
        "unknowns": [
            (
                "Wording on any date: not determined; text kind stays unknown until ELI"
                " details confirm the variant."
            ),
            "Whether a PDF has all annexes: not checked.",
            "Exact PDF sizes at the source: estimated, ELI details carry no size.",
            "Text extraction size and units: unknown until prepare runs.",
        ],
        "list_problems": {
            k: list_info.get(k)
            for k in ("missing_years", "bad_files", "incomplete_years")
        },
    }
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    with (out / "plan.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (out / "gaps.tsv").open("w", encoding="utf-8") as f:
        f.write("eli\tkind\tyear\tstatus\tcategory\treasons\n")
        for r in rows:
            f.write(
                f"{r['eli']}\t{r['kind']}\t{r['year']}\t{r['status']}\t"
                f"{r['category']}\t{','.join(r['reasons'])}\n"
            )
    (out / "plan.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (out / "summary.md").write_text(summary(report), encoding="utf-8")
    return report


def summary(r):
    c = r["cost"]
    lines = [
        "# Plan braków historii (N02)",
        "",
        f"Start {r['started']}, rodzaje {', '.join(r['kinds'])}.",
        "",
        "| Miara | Liczba |",
        "|---|---:|",
        f"| Zakres domyślny w wydaniu | {r['default_scope']['in_release']} |",
        f"| Zakres domyślny, brak w wydaniu | {r['default_scope']['missing_from_release']} |",
        f"| Historia razem | {r['history']['total']} |",
        f"| Historia już w wydaniu | {r['history']['in_release']} |",
        f"| Historia brakująca | {r['history']['missing']} |",
    ]
    for k, v in r["category_totals"].items():
        lines.append(f"| {k} | {v} |")
    for k, v in r["needs_verification_split"].items():
        lines.append(f"| needs_verification: {k} | {v} |")
    lines += [
        "",
        "## Koszt (szacunek)",
        "",
        (
            f"- zapytania co najmniej {c['requests_minimum']}, z kandydatami do weryfikacji"
            f" {c['requests_if_needs_verification_fetched']}; czas co najmniej"
            f" {c['time_seconds_lower_bound']} s"
        ),
        (
            f"- szczegóły ELI: mediana {c['detail_bytes_median_measured']} B,"
            f" razem {c['detail_bytes_estimate']} B"
        ),
        (
            f"- PDF do pobrania: {c['pdf_bytes_fetch_eli_estimate']} B, przy weryfikacji"
            f" {c['pdf_bytes_needs_verification_estimate']} B ({c['pdf_estimate_basis']})"
        ),
        (
            f"- dysk: kopie lokalne {c['disk_reuse_copy_bytes']} B (dowiązania 0 B),"
            f" teksty {c['disk_texts_bytes']}"
        ),
        "",
        "## Powody weryfikacji",
        "",
    ]
    lines += [f"- {k}: {v}" for k, v in r["needs_verification_reasons"].items()]
    lines += ["", "## Nieznane", ""] + [f"- {u}" for u in r["unknowns"]]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--lists", type=Path, required=True, help="ELI annual lists dir")
    p.add_argument("--out", type=Path, required=True, help="new run directory")
    p.add_argument("--release", type=Path)
    p.add_argument("--active", type=Path, help="marker naming the release")
    p.add_argument("--lean", type=Path, help="Lean data directory (read-only)")
    p.add_argument("--vendor", type=Path, help="poland-law checkout (optional)")
    p.add_argument(
        "--kinds", default="statute", help="statute, regulation or statute,regulation"
    )
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--no-verify", action="store_true", help="skip content checks")
    a = p.parse_args(argv)
    release = a.release or (resolve_marker(a.active) if a.active else None)
    kinds = tuple(k for k in a.kinds.split(",") if k)
    if set(kinds) - set(KINDS.values()):
        p.error(f"unknown kinds {kinds}")
    report = plan(
        a.lists,
        a.out,
        a.lean,
        release,
        a.vendor,
        kinds,
        a.workers,
        not a.no_verify,
    )
    print(json.dumps(report["category_totals"], indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
