"""Coverage audit of DU statutes and regulations across local sources (N01).

Read-only. Inputs are given by flags; nothing is scanned recursively:
  --live DIR      ELI annual lists, one YYYY.json per year (e.g. data/live/DU)
  --release DIR   a release with acts.sqlite (or --active MARKER naming one)
  --lean DIR      data directory of the Lean project; only acts.jsonl, units.jsonl,
                  units_pdf.jsonl, cache/eli/list/DU, cache/pdf and cache/pdf_orig
  --vendor DIR    optional statute texts laid out as ustawa/YYYY/POS (poland-law)
Writes report.json, summary.md, acts.jsonl and gaps-<kind>.tsv to a new --out directory.
Presence of a file or text never establishes that an act or provision is in force.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

KINDS = {"Ustawa": "statute", "Rozporządzenie": "regulation"}
STATUS_GROUPS = {
    "obowiązujący": "old_filter",
    "akt posiada tekst jednolity": "old_filter",
    "akt objęty tekstem jednolitym": "covered_by_consolidated_text",
}
PDF_NAME = re.compile(r"(DU)-([0-9]{4})-([0-9]+)-([A-Z]+)\.pdf")
ELI_IN_TEXT = re.compile(r"acts/(DU/[0-9]{4}/[0-9]+)")
# acts.sqlite act flags (tools/build_snapshot.py) mapped to completeness / version flags
RELEASE_FLAGS = {
    "sparse_page": "complete:sparse_page",
    "ocr_unverified": "complete:scan_ocr",
    "no_unit_marker": "complete:no_unit_marker",
    "poppler_warning": "complete:poppler_warning",
    "encoding": "complete:encoding",
    "original_with_amendments": "version:original_with_amendments",
    "alternate_source": "version:release_alternate",
}
NOT_DETERMINED = {
    "missing_attachments": "ELI details list text files (O, I, U, H, T, W) but not "
    "annexes, and units do not model annexes; detecting a missing annex needs a page "
    "level comparison with the source.",
    "scan_outside_release": "Scans are known only from the release flag ocr_unverified "
    "(whole document without text layer). PDFs outside the release are not parsed.",
    "partial_scan": "sparse_page marks pages under 80 characters; it does not prove "
    "a scanned page.",
    "legal_validity": "No source here establishes which provisions apply on a date; "
    "status is the ELI catalogue label.",
    "vectors_per_act": "Vector keys are per chunk; per act presence is inferred from a "
    "vector index whose manifest matches units.sqlite and acts.sqlite.",
}


def eli_key(eli):
    _, year, pos = eli.split("/")
    return int(year), int(pos)


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def jsonl(path, stats):
    """Rows of a JSONL file, streamed; malformed lines are counted, not fatal."""
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            stats["lines"] += 1
            try:
                row = json.loads(line)
            except ValueError:
                stats["bad_lines"] += 1
                continue
            if not isinstance(row, dict) or not isinstance(row.get("eli"), str):
                stats["bad_lines"] += 1
                continue
            yield row


# Annual lists --------------------------------------------------------------------------


def read_lists(folder, first=None, last=None):
    """Acts of the selected kinds, type counts and list problems of one annual dir."""
    acts, seen = {}, Counter()
    by_type, by_year = Counter(), defaultdict(Counter)
    info = {"bad_files": [], "incomplete_years": [], "year_mismatch": [], "other": []}
    years = []
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        if not re.fullmatch(r"[0-9]{4}\.json", entry.name):
            info["other"].append(entry.name)
            continue
        try:
            with open(entry.path, encoding="utf-8") as stream:
                annual = json.load(stream)
            items = annual["items"]
            if not isinstance(items, list):
                raise TypeError("items is not a list")
        except (ValueError, KeyError, TypeError) as e:
            info["bad_files"].append({"file": entry.name, "error": str(e)[:200]})
            continue
        year = int(entry.name[:4])
        years.append(year)
        if annual.get("count") != len(items) or (
            annual.get("totalCount") not in (None, len(items))
        ):
            info["incomplete_years"].append(year)
        for row in items:
            kind, eli = row.get("type"), row.get("ELI") or ""
            by_type[kind] += 1
            by_year[year][kind] += 1
            if not re.fullmatch(rf"DU/{year}/[0-9]+", eli):
                info["year_mismatch"].append(eli)
            seen[eli] += 1
            if kind in KINDS and eli not in acts:
                acts[eli] = row
    present = sorted(years)
    lo = first if first is not None else (present[0] if present else None)
    hi = last if last is not None else (present[-1] if present else None)
    expected = range(lo, hi + 1) if lo is not None and hi is not None else []
    info.update(
        years_present=present,
        missing_years=[y for y in expected if y not in years],
        duplicate_eli=sorted((e for e, n in seen.items() if n > 1), key=eli_key),
        by_type=dict(by_type.most_common()),
        by_year={y: dict(c) for y, c in sorted(by_year.items())},
    )
    return acts, info


# Lean data -----------------------------------------------------------------------------


def read_units(path, wanted):
    """Per act: rows, nonblank rows, bytes, duplicate addresses and source variant."""
    stats, per = Counter(), defaultdict(Counter)
    variants = defaultdict(set)
    seen = set()
    if not path.is_file():
        return None, per, variants
    for row in jsonl(path, stats):
        eli = row["eli"]
        if eli not in wanted:
            stats["rows_other_acts"] += 1
            continue
        text = row.get("text") or ""
        act = per[eli]
        act["rows"] += 1
        if text.strip():
            act["nonblank"] += 1
            act["bytes"] += len(text.encode())
        else:
            act["blank"] += 1
        key = (eli, row.get("addr"))
        if key in seen:
            act["duplicate_addr"] += 1
            stats["duplicate_addr"] += 1
        seen.add(key)
        m = re.search(r"-([A-Z]+)\.pdf$", row.get("src") or "")
        if m:
            variants[eli].add(m[1])
    stats["acts"] = len(per)
    return dict(stats), per, variants


def read_lean_acts(path):
    stats, kinds = Counter(), {}
    if not path.is_file():
        return None, kinds
    for row in jsonl(path, stats):
        if row["eli"] in kinds:
            stats["duplicate_eli"] += 1
        kinds[row["eli"]] = row.get("kind")
    stats["acts"] = len(kinds)
    return dict(stats), kinds


def check_pdf(path, size):
    if size == 0:
        return "empty"
    with open(path, "rb") as stream:
        head = stream.read(1024)
        stream.seek(max(0, size - 2048))
        tail = stream.read()
    if not head.startswith(b"%PDF-"):
        return "no_header"
    return "ok" if b"%%EOF" in tail else "no_eof"


def scan_pdfs(folders, wanted, before):
    """PDF files named DU-YYYY-POS-V.pdf in the given directories (not recursive)."""
    files, stats = defaultdict(list), Counter()
    cutoff = before.timestamp() if before else None
    for label, folder in folders:
        if not folder.is_dir():
            continue
        for entry in os.scandir(folder):
            m = PDF_NAME.fullmatch(entry.name)
            if not m:
                stats[f"{label}:other_names"] += 1
                continue
            st = entry.stat()
            if cutoff is not None and st.st_mtime > cutoff:
                stats["newer_than_cutoff"] += 1
                continue
            eli = f"DU/{m[2]}/{m[3]}"
            if eli not in wanted:
                stats[f"{label}:other_acts"] += 1
                continue
            state = check_pdf(entry.path, st.st_size)
            stats[f"{label}:{state}"] += 1
            files[eli].append(
                {
                    "dir": label,
                    "variant": m[4],
                    "state": state,
                    "size": st.st_size,
                    "path": entry.path,
                    "inode": (st.st_dev, st.st_ino),
                }
            )
    return files, stats


def collective(files):
    """ELIs whose valid PDF has the same bytes as a PDF of another ELI."""
    by_size = defaultdict(list)
    for eli, rows in files.items():
        for row in rows:
            if row["state"] == "ok":
                by_size[row["size"]].append((eli, row))
    by_hash, digests = defaultdict(set), {}
    for group in by_size.values():
        if len({eli for eli, _ in group}) < 2:
            continue
        for eli, row in group:
            if row["inode"] not in digests:
                with open(row["path"], "rb") as f:
                    digests[row["inode"]] = hashlib.file_digest(f, "sha256").hexdigest()
            by_hash[digests[row["inode"]]].add(eli)
    return {eli for elis in by_hash.values() if len(elis) > 1 for eli in elis}


def read_vendor(root, wanted):
    """Statute folders (YYYY/POS) of a poland-law checkout: ELI and whether text exists."""
    out, stats = {}, Counter()
    for kind in ("konstytucja", "ustawa", "rozporzadzenie"):
        base = root / kind
        if not base.is_dir():
            continue
        for year in os.scandir(base):
            if not year.is_dir():
                continue
            for act in os.scandir(year.path):
                if not act.is_dir():
                    continue
                stats["folders"] += 1
                names = [e for e in os.scandir(act.path) if e.is_file()]
                eli = None
                for e in names:
                    if e.name in ("README.md", "metadata.json"):
                        with open(e.path, encoding="utf-8", errors="replace") as f:
                            m = ELI_IN_TEXT.search(f.read(4096))
                        if m:
                            eli = m[1]
                            break
                if eli is None or eli not in wanted:
                    stats["unmapped" if eli is None else "other_acts"] += 1
                    continue
                text = any(
                    e.name.endswith(".md")
                    and e.name != "README.md"
                    and e.stat().st_size
                    for e in names
                )
                out[eli] = out.get(eli, False) or text
                stats["text" if text else "metadata_only"] += 1
    return out, dict(stats)


# Release -------------------------------------------------------------------------------


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_release(root, hash_vectors):
    db = root / "acts.sqlite"
    acts = {}
    with closing(ro(db)) as conn:
        for eli, kind, source, pdf_sha, flags in conn.execute(
            "SELECT eli,kind,source,pdf_sha256,flags FROM acts"
        ):
            acts[eli] = {
                "kind": kind,
                "source": source or "",
                "pdf_sha256": pdf_sha,
                "flags": json.loads(flags or "[]"),
                "pages": 0,
            }
        for eli, pages in conn.execute(
            "SELECT eli,count(*) FROM versions WHERE length(body)>0 GROUP BY eli"
        ):
            if eli in acts:
                acts[eli]["pages"] = pages
    shared = Counter(a["pdf_sha256"] for a in acts.values() if a["pdf_sha256"])
    units, shared_units = Counter(), set()
    if (root / "units.sqlite").is_file():
        with closing(ro(root / "units.sqlite")) as conn:
            for eli, n, flagged in conn.execute(
                "SELECT eli,count(*),sum(flags LIKE '%\"shared_pdf\"%') "
                "FROM units GROUP BY eli"
            ):
                units[eli] = n
                if flagged:
                    shared_units.add(eli)
    details = set()
    base = root / "cache/eli/act/DU"
    if base.is_dir():
        for year in os.scandir(base):
            if year.is_dir():
                for e in os.scandir(year.path):
                    if e.name.endswith(".json"):
                        details.add(f"DU/{year.name}/{e.name[:-5]}")
    vectors = []
    folder = root / "vectors"
    manifests = [folder / "manifest.json"] if folder.is_dir() else []
    if folder.is_dir():
        manifests += [Path(e.path) / "manifest.json" for e in os.scandir(folder)]
    digests = None
    for path in manifests:
        if not path.is_file():
            continue
        try:
            tag = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            vectors.append({"manifest": path.parent.name, "error": "invalid JSON"})
            continue
        entry = {
            "manifest": path.parent.name if path.parent != folder else "vectors",
            "model": tag.get("model"),
            "chunks": tag.get("chunks"),
        }
        if hash_vectors and (root / "units.sqlite").is_file():
            digests = digests or (sha256(root / "units.sqlite"), sha256(db))
            entry["units_match"] = tag.get("units") == digests[0]
            entry["titles_match"] = tag.get("titles") == digests[1]
        vectors.append(entry)
    info = {
        "path_name": root.name,
        "acts": len(acts),
        "by_kind": dict(Counter(a["kind"] for a in acts.values())),
        "acts_with_pages": sum(1 for a in acts.values() if a["pages"]),
        "acts_with_units": len(units),
        "details": len(details),
        "shared_pdf_groups": sum(1 for n in shared.values() if n > 1),
        "vectors": vectors,
        "vectors_hashed": bool(hash_vectors),
    }
    sync = root / "sync.json"
    if sync.is_file():
        meta = json.loads(sync.read_text(encoding="utf-8"))
        info["as_of"] = meta.get("as_of")
        info["sync_by_kind"] = meta.get("by_kind")
    matched = any(v.get("units_match") and v.get("titles_match") for v in vectors)
    return {
        "acts": acts,
        "units": units,
        "shared_units": shared_units,
        "shared_sha": {h for h, n in shared.items() if n > 1},
        "details": details,
        "vectors": matched,
        "info": info,
    }


def resolve_marker(marker):
    name = marker.read_text(encoding="utf-8").strip()
    if not name:
        raise ValueError(f"Empty marker {marker}")
    return (marker.parent / name).resolve()


# Audit ---------------------------------------------------------------------------------


def classify(eli, row, ctx):
    """Flags of one act across all sources, grouped by dimension prefix."""
    flags = []
    lean_row = ctx["lean_list"].get(eli)
    if ctx["lean_list_info"] is not None:
        if lean_row is None:
            flags.append("meta:not_in_lean_list")
        else:
            if lean_row.get("status") != row.get("status"):
                flags.append("meta:status_changed_since_lean")
            if lean_row.get("changeDate") != row.get("changeDate"):
                flags.append("meta:change_date_changed_since_lean")
    if row.get("textPDF") is False:
        flags.append("meta:no_pdf_at_source")
    if eli in ctx["lean_kinds"]:
        flags.append("meta:lean_acts")
    rel = ctx["release"]
    ract = rel["acts"].get(eli) if rel else None
    if rel and eli in rel["details"]:
        flags.append("meta:release_details")

    files = ctx["files"].get(eli, [])
    for f in files:
        flags.append(f"file:{f['dir']}")
        if f["state"] == "empty":
            flags.append("file:empty")
        elif f["state"] != "ok":
            flags.append("file:corrupt")
    if eli in ctx["collective"] or (ract and ract["pdf_sha256"] in rel["shared_sha"]):
        flags.append("file:collective_suspect")
    valid_pdf = any(f["state"] == "ok" for f in files)
    header_lean = any(
        f["state"] != "empty"
        and f["state"] != "no_header"
        and f["dir"].startswith("lean")
        for f in files
    )

    units = ctx["units"].get(eli)
    units_pdf = ctx["units_pdf"].get(eli)
    if units and units["nonblank"]:
        flags.append("text:lean_units")
    if units_pdf and units_pdf["nonblank"]:
        flags.append("text:lean_units_pdf")
    if (units and units["duplicate_addr"]) or (
        units_pdf and units_pdf["duplicate_addr"]
    ):
        flags.append("complete:duplicate_unit_address")
    if units and units["blank"]:
        flags.append("complete:lean_units_blank_rows")
    vendor = ctx["vendor"].get(eli)
    if vendor:
        flags.append("text:vendor")
    elif vendor is False:
        flags.append("meta:vendor_metadata")
    if ract:
        flags.append("search:release_act")
        if ract["pages"]:
            flags.append("text:release_pages")
            flags.append("search:fts")
        for flag in ract["flags"]:
            flags.append(RELEASE_FLAGS.get(flag, f"release:{flag}"))
        source = ract["source"]
        if source.endswith("-U.pdf"):
            flags.append("version:release_unified")
        elif source.endswith("-O.pdf"):
            flags.append("version:release_original")
        else:
            flags.append("version:release_other_source")
    if any(f["variant"] == "U" for f in files if f["state"] == "ok"):
        flags.append("version:unified_pdf_available")
    if rel and rel["units"].get(eli):
        flags.append("search:units")
        if rel["vectors"]:
            flags.append("vectors:inferred")
    if rel and eli in rel["shared_units"]:
        flags.append("complete:shared_pdf_units")

    reference = bool(ract) or bool(units and units["nonblank"]) or header_lean
    usable = (
        (ract and ract["pages"])
        or bool(units and units["nonblank"])
        or bool(units_pdf and units_pdf["nonblank"])
        or valid_pdf
        or bool(vendor)
    )
    if not files:
        flags.append("file:none")
    if not any(f.startswith("text:") for f in flags):
        flags.append("text:none")
    if not reference:
        flags.append("candidate:none")
    if not usable:
        flags.append("candidate:none_any")
    return sorted(set(flags)), reference, header_lean


def audit(
    live,
    out,
    lean=None,
    release=None,
    marker=None,
    vendor=None,
    first_year=None,
    last_year=None,
    files_before=None,
    hash_vectors=True,
):
    started = datetime.now(UTC)
    acts, lists = read_lists(live, first_year, last_year)
    wanted = set(acts)
    lean_list, lean_list_info = {}, None
    lean_kinds, lean_acts_info = {}, None
    units_info = units_pdf_info = None
    units, units_pdf = {}, {}
    folders = []
    if lean:
        if (lean / "cache/eli/list/DU").is_dir():
            lean_list, lean_list_info = read_lists(lean / "cache/eli/list/DU")
        lean_acts_info, lean_kinds = read_lean_acts(lean / "acts.jsonl")
        units_info, units, _ = read_units(lean / "units.jsonl", wanted)
        units_pdf_info, units_pdf, _ = read_units(lean / "units_pdf.jsonl", wanted)
        folders += [
            ("lean_pdf", lean / "cache/pdf"),
            ("lean_pdf_orig", lean / "cache/pdf_orig"),
        ]
    if marker and not release:
        release = resolve_marker(marker)
    rel = read_release(release, hash_vectors) if release else None
    if release:
        folders.append(("release_pdf", release / "cache/pdf"))
    files, file_stats = scan_pdfs(folders, wanted, files_before)
    shared = collective(files)
    vendor_map, vendor_info = read_vendor(vendor, wanted) if vendor else ({}, None)
    ctx = {
        "lean_list": lean_list,
        "lean_list_info": lean_list_info,
        "lean_kinds": lean_kinds,
        "release": rel,
        "files": files,
        "collective": shared,
        "units": units,
        "units_pdf": units_pdf,
        "vendor": vendor_map,
    }

    kinds = {k: defaultdict(Counter) for k in KINDS.values()}
    by_year = defaultdict(lambda: defaultdict(Counter))
    gaps = {k: [] for k in KINDS.values()}
    sets = defaultdict(set)
    records = []
    constitution = []
    for eli in sorted(acts, key=eli_key):
        row = acts[eli]
        kind = KINDS[row["type"]]
        status = row.get("status") or "unknown"
        group = STATUS_GROUPS.get(status, "other")
        title = row.get("title") or ""
        label = kind
        if kind == "statute" and title.startswith("Konstytucja"):
            label = "constitution"
            constitution.append(eli)
        flags, reference, header_lean = classify(eli, row, ctx)
        k = kinds[kind]
        k["totals"]["acts"] += 1
        k["statuses"][status] += 1
        k["status_groups"][group] += 1
        k["flags"].update(flags)
        if group == "old_filter":
            k["old_filter_flags"].update(flags)
        year = eli_key(eli)[0]
        by_year[kind][year]["acts"] += 1
        by_year[kind][year]["old_filter"] += group == "old_filter"
        by_year[kind][year]["no_candidate"] += "candidate:none_any" in flags
        if kind == "statute":
            if rel and eli in rel["acts"]:
                sets["release"].add(eli)
            if "text:lean_units" in flags:
                sets["units"].add(eli)
            if header_lean:
                sets["pdf"].add(eli)
            if reference:
                sets["union"].add(eli)
        if "candidate:none_any" in flags:
            gaps[kind].append((eli, year, status, title))
        records.append(
            {
                "eli": eli,
                "kind": label,
                "year": year,
                "status": status,
                "status_group": group,
                "flags": flags,
            }
        )

    rel_kinds = Counter()
    outside = []
    if rel:
        for eli, a in rel["acts"].items():
            rel_kinds[a["kind"]] += 1
            if eli not in acts:
                outside.append(eli)
    old_filter = {
        eli
        for eli, r in acts.items()
        if STATUS_GROUPS.get(r.get("status")) == "old_filter"
    }
    rel_set = set(rel["acts"]) if rel else set()
    statutes = sum(1 for r in acts.values() if r["type"] == "Ustawa")
    lean_statutes = sum(1 for r in lean_list.values() if r["type"] == "Ustawa")
    report = {
        "tool": "tools/audit_coverage.py",
        "started": started.isoformat(timespec="seconds"),
        "inputs": {
            "live": live.name,
            "lean": bool(lean),
            "release": release.name if release else None,
            "vendor": bool(vendor),
            "files_before": files_before.isoformat() if files_before else None,
        },
        "reference": {
            "years": len(lists["years_present"]),
            "first_year": (lists["years_present"] or [None])[0],
            "last_year": (lists["years_present"] or [None])[-1],
            "statutes": statutes,
            "regulations": len(acts) - statutes,
            "constitution": constitution,
            "release_statutes": rel_kinds["statute"] + rel_kinds["constitution"],
            "release_regulations": rel_kinds["regulation"],
            "lean_list_statutes": lean_statutes,
            "lean_units_statutes": len(sets["units"]),
            "lean_pdf_header_statutes": len(sets["pdf"]),
            "union_statutes": len(sets["union"]),
            "statutes_without_candidate": statutes - len(sets["union"]),
            "definitions": {
                "union": "ELI of type Ustawa in the release acts table, with a nonblank "
                "row in units.jsonl, or with a Lean PDF (cache/pdf, cache/pdf_orig) "
                "starting with %PDF- (truncated files included)",
                "gaps": "no usable candidate: no release page text, no nonblank row in "
                "units.jsonl or units_pdf.jsonl, no PDF with header and %%EOF in any "
                "scanned directory, no vendor text",
            },
        },
        "lists": lists,
        "lean_list": lean_list_info
        and {
            k: lean_list_info[k]
            for k in ("years_present", "missing_years", "bad_files", "duplicate_eli")
        },
        "lean_list_diff": lean_list_info
        and {
            "only_live": {
                kind: sorted(
                    (
                        e
                        for e, r in acts.items()
                        if KINDS[r["type"]] == kind and e not in lean_list
                    ),
                    key=eli_key,
                )
                for kind in KINDS.values()
            },
            "only_lean": sorted(
                (
                    e
                    for e, r in lean_list.items()
                    if r["type"] in KINDS and e not in acts
                ),
                key=eli_key,
            ),
            "type_changed": sorted(
                (
                    e
                    for e, r in lean_list.items()
                    if e in acts and r["type"] in KINDS and r["type"] != acts[e]["type"]
                ),
                key=eli_key,
            ),
            "status_changed": sum(
                1
                for e, r in acts.items()
                if e in lean_list and lean_list[e].get("status") != r.get("status")
            ),
            "status_transitions": Counter(
                f"{lean_list[e].get('status')} -> {r.get('status')}"
                for e, r in acts.items()
                if e in lean_list and lean_list[e].get("status") != r.get("status")
            ).most_common(),
        },
        "lean": {
            "acts.jsonl": lean_acts_info,
            "units.jsonl": units_info,
            "units_pdf.jsonl": units_pdf_info,
        },
        "release": rel
        and {
            **rel["info"],
            "outside_live_lists": sorted(outside, key=eli_key),
            "old_filter_not_in_release": sorted(old_filter - rel_set, key=eli_key),
            "release_not_old_filter": sorted(
                (e for e in rel_set - old_filter if e in acts), key=eli_key
            ),
        },
        "files": dict(sorted(file_stats.items()))
        | {
            "newer_than_cutoff": file_stats.get("newer_than_cutoff", 0),
            "collective_suspect_acts": len(shared),
        },
        "vendor": vendor_info,
        "kinds": {
            kind: {name: dict(sorted(c.items())) for name, c in sorted(k.items())}
            | {"gaps": len(gaps[kind])}
            for kind, k in kinds.items()
        },
        "by_year": {
            kind: {y: dict(c) for y, c in sorted(years.items())}
            for kind, years in by_year.items()
        },
        "not_determined": NOT_DETERMINED,
    }
    report = json.loads(json.dumps(report, ensure_ascii=False))  # str keys, as on disk
    write(out, report, records, gaps)
    return report


def write(out, report, records, gaps):
    out.mkdir(parents=True, exist_ok=True)
    with (out / "acts.jsonl").open("w", encoding="utf-8") as stream:
        for row in records:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    for kind, rows in gaps.items():
        with (out / f"gaps-{kind}.tsv").open("w", encoding="utf-8") as stream:
            stream.write("eli\tyear\tstatus\ttitle\n")
            for eli, year, status, title in rows:
                clean = " ".join(title.split())
                stream.write(f"{eli}\t{year}\t{status}\t{clean}\n")
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    (out / "summary.md").write_text(summary(report), encoding="utf-8")


def summary(r):
    ref, lists = r["reference"], r["lists"]

    def n(v):
        return f"{v:,}".replace(",", " ") if isinstance(v, int) else str(v)

    lines = [
        "# Audyt pokrycia aktów (N01)",
        "",
        f"Start {r['started']}. Wejścia: {json.dumps(r['inputs'], ensure_ascii=False)}.",
        "",
        "| Miara | Liczba |",
        "|---|---:|",
        f"| Roczniki DU {ref['first_year']}–{ref['last_year']} | {n(ref['years'])} |",
        f"| Ustawy (z Konstytucją {', '.join(ref['constitution'])}) | {n(ref['statutes'])} |",
        f"| Rozporządzenia | {n(ref['regulations'])} |",
        (
            f"| W wydaniu: ustawy / rozporządzenia | {n(ref['release_statutes'])} / "
            f"{n(ref['release_regulations'])} |"
        ),
        f"| Starszy katalog ELI Lean, ustawy | {n(ref['lean_list_statutes'])} |",
        f"| Ustawy z treścią w units.jsonl | {n(ref['lean_units_statutes'])} |",
        f"| Ustawy z plikiem z nagłówkiem PDF | {n(ref['lean_pdf_header_statutes'])} |",
        f"| Suma (wydanie, units.jsonl, PDF) | {n(ref['union_statutes'])} |",
        f"| Bez kandydata w tych trzech źródłach | {n(ref['statutes_without_candidate'])} |",
        "",
        "## Roczniki",
        "",
        f"- missing_years: {lists['missing_years']}",
        f"- bad_files: {[b['file'] for b in lists['bad_files']]}",
        f"- incomplete_years: {lists['incomplete_years']}",
        f"- duplicate_eli: {len(lists['duplicate_eli'])}",
        f"- year_mismatch: {len(lists['year_mismatch'])}",
        "",
    ]
    for kind, k in r["kinds"].items():
        lines += [f"## {kind}", "", "| Status | Liczba |", "|---|---:|"]
        lines += [f"| {s} | {n(c)} |" for s, c in k["statuses"].items()]
        lines += ["", "| Grupa statusu | Liczba |", "|---|---:|"]
        lines += [f"| {s} | {n(c)} |" for s, c in k["status_groups"].items()]
        lines += ["", "| Flaga | Wszystkie | Stary filtr |", "|---|---:|---:|"]
        old = k.get("old_filter_flags", {})
        lines += [
            f"| {f} | {n(c)} | {n(old.get(f, 0))} |" for f, c in k["flags"].items()
        ]
        lines += ["", f"Braki (gaps-{kind}.tsv): {n(k['gaps'])}", ""]
    lines += ["## Nieustalone", ""]
    lines += [f"- {k}: {v}" for k, v in r["not_determined"].items()]
    return "\n".join(lines) + "\n"


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="python -m tools.audit_coverage",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--live", type=Path, required=True, help="annual ELI lists dir")
    p.add_argument("--out", type=Path, required=True, help="new run directory")
    p.add_argument("--lean", type=Path, help="Lean data directory (read-only)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--release", type=Path, help="release directory")
    group.add_argument("--active", type=Path, help="marker file naming the release")
    p.add_argument("--vendor", type=Path, help="poland-law checkout (optional)")
    p.add_argument("--first-year", type=int, help="expected first year")
    p.add_argument("--last-year", type=int, help="expected last year")
    p.add_argument(
        "--files-before",
        type=datetime.fromisoformat,
        help="ignore PDF files modified after this local time (snapshot replay)",
    )
    p.add_argument(
        "--no-vector-hash",
        action="store_true",
        help="skip SHA-256 of units.sqlite and acts.sqlite against vector manifests",
    )
    a = p.parse_args(argv)
    out = a.out.resolve()
    if out.exists() and any(out.iterdir()):
        p.error(f"--out must be a new or empty directory: {a.out}")
    for src in (a.live, a.lean, a.release, a.vendor, a.active and a.active.parent):
        if src and out.is_relative_to(src.resolve()):
            p.error(f"--out must not be inside an input directory: {src}")
    report = audit(
        live=a.live,
        out=a.out,
        lean=a.lean,
        release=a.release,
        marker=a.active,
        vendor=a.vendor,
        first_year=a.first_year,
        last_year=a.last_year,
        files_before=a.files_before,
        hash_vectors=not a.no_vector_hash,
    )
    json.dump(report["reference"], sys.stdout, ensure_ascii=False, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
