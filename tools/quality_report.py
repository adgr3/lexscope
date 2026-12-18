"""Extraction and segmentation quality of a release, optionally against a candidate units.sqlite.

python -m tools.quality_report RELEASE [--candidate units.sqlite] [--out report.json]

Read-only: opens the release and the candidate with mode=ro. See QUALITY.md.
"""

import argparse
import hashlib
import json
import random
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from tools.quality import (
    font_mojibake,
    foreign_positions,
    noise_ratio,
    position_headings,
    readable,
    text_flags,
    unsplit_reason,
)
from tools.units import segmenter

MANIFEST_FLAGS = (
    "sparse_page",
    "encoding",
    "ocr_unverified",
    "no_unit_marker",
    "poppler_warning",
    "alternate_source",
    "short",
)


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def read_manifest(root):
    with (root / "texts/manifest.jsonl").open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def sparse_kind(text):
    pages = text.split("\f")
    if pages and pages[-1] == "":
        pages.pop()
    sparse = [i for i, p in enumerate(pages) if len(p.strip()) < 80]
    if not sparse:
        return None
    annex = readable(text).find("Załącznik")
    annex_page = text[:annex].count("\f") if annex >= 0 else None
    if sparse in ([len(pages) - 1], [0]):
        return "edge_page_only"
    if annex_page is not None and all(i >= annex_page for i in sparse):
        return "annex_pages_only"
    if len(sparse) > len(pages) / 2:
        return "mostly_without_text"
    return "body_pages"


def replacement_kind(text):
    if "�" not in text:
        return None
    inside = sum(
        1
        for m in re.finditer("�", text)
        if (m.start() and text[m.start() - 1].isalpha())
        or (m.end() < len(text) and text[m.end()].isalpha())
    )
    return "inside_words" if inside > 5 else "standalone_symbols"


def extraction(root, records):
    out = Counter()
    shared = Counter(r["pdf_sha256"] for r in records)
    lists = defaultdict(list)
    ocr = []
    for r in records:
        for flag in r["flags"]:
            if flag in MANIFEST_FLAGS:
                out["manifest:" + flag] += 1
        text = (root / "texts" / r["file"]).read_text(encoding="utf-8")
        for flag in text_flags(text):
            out["text:" + flag] += 1
            if len(lists[flag]) < 2000:
                lists[flag].append(r["eli"])
        kind = sparse_kind(text) if "sparse_page" in r["flags"] else None
        if kind:
            out["sparse:" + kind] += 1
        kind = replacement_kind(text)
        if kind:
            out["replacement_char:" + kind] += 1
            lists["replacement_char:" + kind].append(r["eli"])
        if text.count("ﬁ") + text.count("ﬂ"):
            out["text:ligature_chars"] += 1
        if re.search("[-]", text):
            out["text:private_use_chars"] += 1
        if position_headings(text, r["eli"]):
            out["multi:other_positions_attributed"] += 1
        elif foreign_positions(text, r["eli"]):
            out["multi:other_positions_unattributed"] += 1
            lists["other_positions_unattributed"].append(r["eli"])
        if shared[r["pdf_sha256"]] > 1:
            out["multi:shared_pdf_acts"] += 1
        if "ocr_unverified" in r["flags"]:
            ocr.append(
                {
                    "eli": r["eli"],
                    "pages": r["pages"],
                    "noise": round(noise_ratio(text), 3),
                    "mojibake": font_mojibake(text),
                }
            )
    out["multi:shared_pdf_groups"] = sum(1 for v in shared.values() if v > 1)
    return dict(sorted(out.items())), {k: v for k, v in lists.items()}, ocr


def act_units(db):
    """{eli: [(offset, label, flags)]} with offsets recomputed from body lengths."""
    acts = defaultdict(list)
    with closing(ro(db)) as conn:
        offset, current = 0, None
        for eli, label, flags, size in conn.execute(
            "SELECT eli,label,flags,length(CAST(body AS BLOB)) FROM units ORDER BY eli,seq"
        ):
            if eli != current:
                offset, current = 0, eli
            acts[eli].append((offset, label, json.loads(flags)))
            offset += size
    return acts


def concat_check(db, records):
    want = {r["eli"]: r["sha256"] for r in records}
    digests = defaultdict(hashlib.sha256)
    with closing(ro(db)) as conn:
        for eli, body in conn.execute("SELECT eli,body FROM units ORDER BY eli,seq"):
            digests[eli].update(body.encode())
    ok = sum(1 for eli, d in digests.items() if want.get(eli) == d.hexdigest())
    return {"acts": len(want), "concatenation_matches": ok}


def summarize(acts, root, by_eli):
    flags = Counter()
    reasons = Counter()
    unsplit = []
    for eli, rows in acts.items():
        for _, label, fl in rows:
            flags.update(fl)
        if rows[0][1] == "Bez podziału":
            unsplit.append(eli)
            reason = next((f for f in rows[0][2] if f.startswith("unsplit:")), None)
            if reason is None:  # units-v1 files carry no reason
                text = (root / "texts" / by_eli[eli]["file"]).read_text(
                    encoding="utf-8"
                )
                reason = "unsplit:" + unsplit_reason(text, by_eli[eli]["flags"])
            reasons[reason] += 1
    return {
        "acts": len(acts),
        "segments": sum(len(r) for r in acts.values()),
        "unsplit": len(unsplit),
        "unsplit_reasons": dict(reasons.most_common()),
        "unsplit_acts": sorted(unsplit),
        "flags": dict(flags.most_common()),
    }


def diff(active, candidate, root, by_eli, sample, seed):
    out = Counter()
    changes = []
    for eli in sorted(active):
        a = {o: lab for o, lab, _ in active[eli]}
        b = {o: lab for o, lab, _ in candidate[eli]}
        if a == b:
            continue
        out["acts_changed"] += 1
        removed = sorted(set(a) - set(b))
        added = sorted(set(b) - set(a))
        relabelled = sorted(o for o in set(a) & set(b) if a[o] != b[o])
        out["cuts_removed"] += len(removed)
        out["cuts_added"] += len(added)
        out["units_relabelled"] += len(relabelled)
        kinds = Counter()
        cflags = {o: f for o, _, f in candidate[eli]}
        for o in added:
            f = cflags[o]
            kind = next(
                (
                    k
                    for k in (
                        "other_position",
                        "position_heading",
                        "ocr_marker",
                        "marker_fallback",
                        "suspected_superscript",
                    )
                    if k in f
                ),
                "other",
            )
            kinds["added:" + kind] += 1
        for o in removed:
            kinds[
                "removed:" + ("front_matter" if a[o] == "Początek" else "heading")
            ] += 1
        for o in relabelled:
            kinds["relabelled"] += 1
        out.update(kinds)
        changes.append(
            {
                "eli": eli,
                "removed": [(o, a[o]) for o in removed],
                "added": [(o, b[o]) for o in added],
                "relabelled": [(o, a[o], b[o]) for o in relabelled],
                "kinds": dict(kinds),
            }
        )
    rng = random.Random(seed)
    picked = rng.sample(changes, min(sample, len(changes)))
    for item in picked:
        text = (root / "texts" / by_eli[item["eli"]]["file"]).read_text(
            encoding="utf-8"
        )
        raw = text.encode()
        events = item["removed"][:1] or item["added"][:1] or item["relabelled"][:1]
        offset = events[0][0]
        start = len(raw[:offset].decode("utf-8", errors="ignore"))
        item["context"] = text[max(0, start - 300) : start + 160]
    return dict(sorted(out.items())), picked, changes


def report(root, candidate=None, sample=40, seed=4):
    root = Path(root)
    records = read_manifest(root)
    by_eli = {r["eli"]: r for r in records}
    counts, lists, ocr = extraction(root, records)
    active_acts = act_units(root / "units.sqlite")
    out = {
        "release": root.name,
        "extraction": counts,
        "lists": lists,
        "active": {
            "segmenter": segmenter(root / "units.sqlite"),
            **summarize(active_acts, root, by_eli),
        },
    }
    if candidate:
        cand_acts = act_units(candidate)
        out["candidate"] = {
            "path": str(candidate),
            "segmenter": segmenter(candidate),
            **summarize(cand_acts, root, by_eli),
            **concat_check(candidate, records),
        }
        totals, picked, changes = diff(
            active_acts, cand_acts, root, by_eli, sample, seed
        )
        before = set(out["active"]["unsplit_acts"])
        after = set(out["candidate"]["unsplit_acts"])
        totals["unsplit_now_split"] = len(before - after)
        totals["newly_unsplit"] = len(after - before)
        out["diff"] = totals
        out["sample"] = picked
        out["changed_acts"] = [c["eli"] for c in changes]
        for item in ocr:
            item["segments_active"] = len(active_acts[item["eli"]])
            item["segments_candidate"] = len(cand_acts[item["eli"]])
    out["ocr"] = ocr
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument(
        "--candidate", type=Path, help="units.sqlite built by a newer splitter"
    )
    p.add_argument(
        "--out", type=Path, help="full JSON report (e.g. data/b04-report.json)"
    )
    p.add_argument("--sample", type=int, default=40)
    p.add_argument("--seed", type=int, default=4)
    a = p.parse_args()
    result = report(a.release, a.candidate, a.sample, a.seed)
    if a.out:
        a.out.write_text(
            json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    brief = {
        k: v
        for k, v in result.items()
        if k not in {"lists", "sample", "changed_acts", "ocr"}
    }
    for key in ("active", "candidate"):
        if key in brief:
            brief[key] = {k: v for k, v in brief[key].items() if k != "unsplit_acts"}
    print(json.dumps(brief, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
