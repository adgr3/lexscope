"""Audit a local ELI cache, without asserting that any act is legally current."""

import argparse
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

TYPES = {"Ustawa": "statute", "Rozporządzenie": "regulation"}
STATUSES = ("obowiązujący", "akt posiada tekst jednolity")
CONSTITUTION = "DU/1997/483"


def lines(path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def pdf_ok(path):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        header = stream.read(1024)
        stream.seek(max(0, path.stat().st_size - 2048))
        return b"%PDF-" in header and b"%%EOF" in stream.read()


def inventory(cache, history=()):
    """Acts of the default scope (STATUSES); with history, every act of those kinds.

    history names kinds (statute, regulation) whose acts outside STATUSES are selected
    too, marked scope=history. Default-scope rows are unchanged (no scope key), so a
    release without history stays byte for byte as before (SYNC.md, N02)."""
    years = sorted((cache / "eli/list/DU").glob("[0-9][0-9][0-9][0-9].json"))
    if not years:
        raise ValueError("Missing ELI annual lists")
    acts = {}
    counts = {kind: Counter() for kind in TYPES.values()}
    for path in years:
        annual = json.loads(path.read_text(encoding="utf-8"))
        if annual["count"] != len(annual["items"]):
            raise ValueError(f"Incomplete annual list {path.stem}")
        for row in annual["items"]:
            if row["type"] not in TYPES:
                continue
            status = row.get("status", "unknown")
            kind = TYPES[row["type"]]
            counts[kind][status] += 1
            historic = status not in STATUSES
            if historic and kind not in history:
                continue
            eli = row["ELI"]
            if eli in acts or not re.fullmatch(rf"DU/{path.stem}/[0-9]+", eli):
                raise ValueError(f"Unexpected or duplicate ELI {eli}")
            acts[eli] = {
                "eli": eli,
                "kind": "constitution" if eli == CONSTITUTION else kind,
                "title": row["title"],
                "status": status,
                "promulgation": row.get("promulgation"),
                "change_date": row.get("changeDate"),
                "lex_rows": 0,
                "pdf_rows": 0,
                "lex_text_bytes": 0,
                "pdf_text_bytes": 0,
                "duplicate_addresses": {},
            }
            if historic:
                acts[eli].update(scope="history", text_pdf=row.get("textPDF"))
    if not acts:
        raise ValueError("No matching acts")
    return acts, {"years": [int(p.stem) for p in years], "all_statuses": counts}


def read_units(data, acts):
    for prefix, file in (("lex", "units.jsonl"), ("pdf", "units_pdf.jsonl")):
        seen = set()
        for row in lines(data / file):
            eli = row["eli"]
            if eli not in acts:
                continue
            act = acts[eli]
            addr = (eli, row["addr"])
            if addr in seen:
                act["duplicate_addresses"].setdefault(prefix, []).append(row["addr"])
            seen.add(addr)
            act[prefix + "_rows"] += 1
            act[prefix + "_text_bytes"] += len(row["text"].strip().encode())
    if (data / "acts.jsonl").exists():
        for row in lines(data / "acts.jsonl"):
            if row["eli"] in acts:
                acts[row["eli"]]["lex_tj_state"] = row.get("tj_state")


def describe(cache, act, as_of):
    eli = act["eli"]
    path = cache / "eli/act" / (eli + ".json")
    meta = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if meta and meta["ELI"] != eli:
        raise ValueError(f"Wrong detail ELI {eli}")
    entry = meta.get("entryIntoForce")
    base = eli.replace("/", "-")
    variants = [
        f"{base}-{suffix}.pdf"
        for suffix in ("U", "O")
        if pdf_ok(cache / "pdf" / f"{base}-{suffix}.pdf")
    ]
    pdf = variants[0] if variants else None
    amended = len((meta.get("references") or {}).get("Akty zmieniające") or [])
    act.update(
        pdf=pdf,
        pdf_variants=variants,
        pdf_size=(cache / "pdf" / pdf).stat().st_size if pdf else 0,
        entry=entry,
        in_force=meta.get("inForce"),
        amending_acts=amended,
    )
    return {
        "acts": True,
        "details_in_force": meta.get("inForce") == "IN_FORCE",
        "unknown_entry": not entry,
        "future_entry": bool(entry and date.fromisoformat(entry) > as_of),
        "amendment_title_hint": bool(
            re.search(r"\b(o zmianie|zmieniając[ae])\b", act["title"], re.IGNORECASE)
        ),
        "pdf_ok": bool(pdf),
        "missing_or_invalid_pdf": not pdf,
        "unified_pdf": bool(pdf and pdf.endswith("-U.pdf")),
        "original_only": bool(pdf and pdf.endswith("-O.pdf")),
        "original_only_with_amendments": bool(
            pdf and pdf.endswith("-O.pdf") and amended
        ),
        "lex_text": act["lex_text_bytes"] > 0,
        "lex_tj_state_known": bool(act.get("lex_tj_state")),
        "pdf_units_text": act["pdf_text_bytes"] > 0,
        "any_units_text": bool(act["pdf_text_bytes"] or act["lex_text_bytes"]),
        "missing_units_text": not (act["pdf_text_bytes"] or act["lex_text_bytes"]),
        "duplicate_unit_address": bool(act["duplicate_addresses"]),
    }


def audit(data, out, as_of):
    cache = data / "cache"
    acts, summary = inventory(cache)
    read_units(data, acts)
    counts = {}
    for act in acts.values():
        flags = describe(cache, act, as_of)
        act["flags"] = [key for key, yes in flags.items() if yes]
        for kind in (act["kind"], "total"):
            totals = counts.setdefault(kind, Counter())
            totals.update({k: int(v) for k, v in flags.items()})
            totals.update(
                {
                    k: act[k]
                    for k in (
                        "pdf_size",
                        "lex_rows",
                        "pdf_rows",
                        "lex_text_bytes",
                        "pdf_text_bytes",
                    )
                }
            )
    summary.update(
        counts=counts,
        selected_statuses=STATUSES,
        entry_comparison_date=as_of.isoformat(),
        last_promulgation=max(a["promulgation"] or "" for a in acts.values()),
        last_metadata_change=max(a["change_date"] or "" for a in acts.values()),
        caveats=[
            "Cached annual DU lists only. The comparison date is not a cache freshness guarantee.",
            "Status and entry date describe acts. They do not establish which individual provisions apply.",
            "PDF checks cover header and end markers only. Any nonblank unit counts as text.",
            "Duplicate addresses are counted within each parsed file. Prior parser losses cannot be detected from rows alone.",
        ],
    )
    out.mkdir(parents=True, exist_ok=True)
    with (out / "acts.jsonl").open("w", encoding="utf-8") as stream:
        for act in acts.values():
            stream.write(json.dumps(act, ensure_ascii=False) + "\n")
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=date(2026, 12, 15),
        help="Compare entry dates to YYYY-MM-DD. Default 2026-12-15.",
    )
    args = p.parse_args()
    print(json.dumps(audit(args.data, args.out, args.as_of)["counts"], indent=2))
