"""Segmentation parity of tools/pdftext engines against a developer release (U02).

Reads a release folder (cache/pdf, texts/manifest.jsonl, texts/*.txt) read-only and compares,
act by act, tools/units.split_text on the stored pdftotext text with split_text on the text of
another engine (default pypdfium2). Rerun after bumping pypdfium2 or changing normalise_pdfium:

    .venv/bin/python -m tools.pdftext_parity --release data/releases/2026-12-15 \\
        --out OUT_DIR [--all | --sample 150] [--pdftotext-time]

Writes rows.jsonl (one line per act) and summary.json into --out, never into the release.
"""

import argparse
import difflib
import hashlib
import json
import os
import random
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tools import pdftext
from tools.units import _number, amendment_quotes, headings, split_text

CODES = {  # long codes, always in the sample when present
    "DU/1974/141": "Kodeks pracy",
    "DU/1964/93": "Kodeks cywilny",
    "DU/1964/296": "Kodeks postępowania cywilnego",
    "DU/1997/553": "Kodeks karny",
    "DU/1997/555": "Kodeks postępowania karnego",
    "DU/2000/1037": "Kodeks spółek handlowych",
    "DU/1960/168": "Kodeks postępowania administracyjnego",
    "DU/1964/59": "Kodeks rodzinny i opiekuńczy",
    "DU/1997/483": "Konstytucja",
    "DU/1997/926": "Ordynacja podatkowa",
}
QUOTAS = {  # stratum -> acts drawn for --sample (codes are added on top)
    "new_2025_2026": 30,
    "statute": 25,
    "regulation": 25,
    "shared_pdf": 15,
    "flagged": 25,
    "ocr": 10,
    "tables": 15,
}


def strata(rows):
    """stratum names for every manifest row with a text (several may apply)."""
    shared = Counter(r["pdf_sha256"] for r in rows if r["pdf_sha256"])
    out = {}
    for r in rows:
        year = int(r["eli"].split("/")[1])
        s = []
        if r["eli"] in CODES:
            s.append("code")
        if year >= 2025:
            s.append("new_2025_2026")
        if shared[r["pdf_sha256"]] > 1:
            s.append("shared_pdf")
        if "ocr_unverified" in r["flags"] or "alternate_source" in r["flags"]:
            s.append("ocr")
        elif set(r["flags"]) & {
            "sparse_page",
            "encoding",
            "no_unit_marker",
            "poppler_warning",
        }:
            s.append("flagged")
        if r.get("digits", 0) > 0.12 and r["pages"] >= 5:
            s.append("tables")
        s.append("regulation" if r["type"] == "Rozporządzenie" else "statute")
        s.append(
            "years_before_2000"
            if year < 2000
            else "years_2000_2011"
            if year < 2012
            else "years_2012_2024"
            if year < 2025
            else "years_2025_2026"
        )
        out[r["eli"]] = s
    return out


def squash(s):
    return re.sub(r"\s+", "", s)


def similarity(a, b):
    if squash(a) == squash(b):
        return 1.0
    a, b = a.split(), b.split()
    if len(a) + len(b) > 40000:  # quadratic worst case: bag of words instead
        ca, cb = Counter(a), Counter(b)
        return 2 * sum((ca & cb).values()) / max(1, len(a) + len(b))
    return difflib.SequenceMatcher(None, a, b).ratio()


def units(text, row):
    regulation = row["type"] == "Rozporządzenie"
    return [
        (label, first, last, body)
        for label, _, first, last, _, body in split_text(
            text, regulation, eli=row["eli"]
        )
    ]


def quoted_labels(text, regulation):
    """Labels of headings that split_text drops because they sit in a quoted amendment."""
    spans = amendment_quotes(text)
    return Counter(
        label
        for start, label, _ in headings(text, regulation)
        if any(a < start < b for a, b in spans)
    )


def inversions(labels):
    """Headings numbered lower than the one before (same kind, not a reset to 1)."""
    n, prev = 0, None
    for label in labels:
        if label.startswith("Poz."):
            prev = None
            continue
        cur = _number(label)
        if cur and prev and label[:2] == prev[0] and cur < prev[1] and cur[0] != 1:
            n += 1
        prev = (label[:2], cur) if cur else None
    return n


def classify(ref, got, la, lb, regulation, needs_ocr):
    """Why the label sequences differ: no_text_layer, order, quoted, front_matter, other."""
    if needs_ocr:
        return "no_text_layer"
    core_a = Counter(x for x in la if x not in ("Początek", "Bez podziału"))
    core_b = Counter(x for x in lb if x not in ("Początek", "Bez podziału"))
    if core_a == core_b:
        return (
            "order"
            if [x for x in la if x in core_a] != [x for x in lb if x in core_b]
            else "front_matter"
        )
    only_a, only_b = core_a - core_b, core_b - core_a
    if not (only_a - quoted_labels(got, regulation)) and not (
        only_b - quoted_labels(ref, regulation)
    ):
        return "quoted"
    return "other"


def compare(task):
    release, row, engine, time_pdftotext = task
    pdf = Path(release) / "cache/pdf" / row["src"]
    out = {"eli": row["eli"], "type": row["type"], "flags": row["flags"]}
    t = time.perf_counter()
    try:
        got = pdftext.extract(pdf, engine)
    except (
        RuntimeError,
        OSError,
    ) as e:  # report and go on: one damaged PDF must not stop the study
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    out["seconds"] = time.perf_counter() - t
    out.update(pages=got.pages, ref_pages=row["pages"], needs_ocr=got.needs_ocr)
    out["engine_flags"] = got.flags
    if time_pdftotext:
        t = time.perf_counter()
        ref = pdftext.extract(pdf, "pdftotext").text
        out["pdftotext_seconds"] = time.perf_counter() - t
        if row["file"]:
            out["pdftotext_reproduces_release"] = (
                hashlib.sha256(ref.encode()).hexdigest() == row["sha256"]
            )
    if not row["file"]:
        out["ref_missing"] = True
        return out
    ref = (Path(release) / "texts" / row["file"]).read_text(encoding="utf-8")
    a, b = units(ref, row), units(got.text, row)
    la, lb = [u[0] for u in a], [u[0] for u in b]
    out.update(ref_units=len(a), units=len(b), labels_equal=la == lb)
    sm = difflib.SequenceMatcher(None, la, lb, autojunk=False)
    out["label_ratio"] = sm.ratio()
    out["inversions"], out["ref_inversions"] = inversions(lb), inversions(la)
    if la != lb:
        regulation = row["type"] == "Rozporządzenie"
        out["cause"] = classify(ref, got.text, la, lb, regulation, got.needs_ocr)
    out["label_diff"] = [
        [op, la[i1:i2][:5], lb[j1:j2][:5]]
        for op, i1, i2, j1, j2 in sm.get_opcodes()
        if op != "equal"
    ][:8]
    sims, pages_equal, body_equal = [], 0, 0
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            ua, ub = a[block.a + k], b[block.b + k]
            sims.append(similarity(ua[3], ub[3]))
            body_equal += squash(ua[3]) == squash(ub[3])
            pages_equal += ua[1:3] == ub[1:3]
    out.update(
        aligned=len(sims),
        body_equal=body_equal,
        pages_equal=pages_equal,
        body_similarity=sum(sims) / len(sims) if sims else 0.0,
        min_body_similarity=min(sims) if sims else 0.0,
        text_similarity=similarity(ref, got.text),
    )
    return out


def summarise(results, strata_of):
    groups = defaultdict(list)
    for r in results:
        groups["all"].append(r)
        for s in strata_of[r["eli"]]:
            groups[s].append(r)
    summary = {}
    for name, rs in sorted(groups.items()):
        ok = [r for r in rs if "labels_equal" in r]
        aligned = sum(r["aligned"] for r in ok)
        pages = sum(r.get("pages", 0) for r in rs)
        seconds = sum(r.get("seconds", 0) for r in rs)
        p_seconds = sum(r.get("pdftotext_seconds", 0) for r in rs)
        summary[name] = {
            "acts": len(rs),
            "errors": sum("error" in r for r in rs),
            "needs_ocr": sum(bool(r.get("needs_ocr")) for r in rs),
            "compared": len(ok),
            "labels_equal": sum(r["labels_equal"] for r in ok),
            "unit_count_equal": sum(r["ref_units"] == r["units"] for r in ok),
            "ref_units": sum(r["ref_units"] for r in ok),
            "units": sum(r["units"] for r in ok),
            "aligned_units": aligned,
            "body_equal_ignoring_whitespace": sum(r["body_equal"] for r in ok),
            "pages_equal": sum(r["pages_equal"] for r in ok),
            "mean_body_similarity": (
                sum(r["body_similarity"] * r["aligned"] for r in ok) / aligned
                if aligned
                else None
            ),
            "mean_label_ratio": sum(r["label_ratio"] for r in ok) / len(ok)
            if ok
            else None,
            "label_mismatch_causes": dict(
                Counter(r["cause"] for r in ok if "cause" in r)
            ),
            "inversions": sum(r["inversions"] for r in ok),
            "ref_inversions": sum(r["ref_inversions"] for r in ok),
            "ms_per_page": 1000 * seconds / pages if pages else None,
            "pdftotext_ms_per_page": 1000 * p_seconds / pages
            if pages and p_seconds
            else None,
        }
    return summary


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--engine", default="pypdfium2")
    p.add_argument("--sample", type=int, default=150, help="stratified sample size")
    p.add_argument("--all", action="store_true", help="every act of the release")
    p.add_argument("--pdftotext-time", action="store_true", help="also time pdftotext")
    p.add_argument("--workers", type=int, default=min(16, os.cpu_count() or 1))
    p.add_argument("--seed", type=int, default=20261221)
    a = p.parse_args()
    if a.out.resolve().is_relative_to(a.release.resolve()):
        raise SystemExit("--out must be outside the release folder")
    rows = [
        json.loads(line)
        for line in (a.release / "texts/manifest.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    rows = [r for r in rows if r["src"]]
    for r in rows:  # share of digits, for the "tables" stratum
        if r["file"]:
            t = (a.release / "texts" / r["file"]).read_text(encoding="utf-8")
            r["digits"] = sum(c.isdigit() for c in t) / max(1, len(t) - t.count(" "))
    strata_of = strata(rows)
    if a.all:
        chosen = rows
    else:
        rng = random.Random(a.seed)
        picked = {r["eli"] for r in rows if "code" in strata_of[r["eli"]]}
        scale = a.sample / sum(QUOTAS.values())
        for name, quota in QUOTAS.items():
            pool = sorted(
                r["eli"]
                for r in rows
                if name in strata_of[r["eli"]] and r["eli"] not in picked
            )
            picked.update(rng.sample(pool, min(len(pool), round(quota * scale))))
        chosen = [r for r in rows if r["eli"] in picked]
    a.out.mkdir(parents=True, exist_ok=True)
    tasks = [(str(a.release), r, a.engine, a.pdftotext_time) for r in chosen]
    results = []
    with (
        ProcessPoolExecutor(a.workers) as pool,
        (a.out / "rows.jsonl").open("w", encoding="utf-8") as f,
    ):
        for i, r in enumerate(pool.map(compare, tasks, chunksize=4), 1):
            r["strata"] = strata_of[r["eli"]]
            results.append(r)
            print(json.dumps(r, ensure_ascii=False), file=f)
            if i % 500 == 0:
                print(i, len(tasks), flush=True)
    summary = {
        "engine": pdftext.engine_version(a.engine),
        "pdftotext": pdftext.engine_version("pdftotext")
        if "pdftotext" in pdftext.engines()
        else None,
        "release": a.release.name,
        "mode": "all" if a.all else f"sample {a.sample} seed {a.seed}",
        "strata": summarise(results, strata_of),
    }
    (a.out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary["strata"]["all"], indent=2))


if __name__ == "__main__":
    main()
