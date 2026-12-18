"""Compare yearly ELI lists with a frozen audit by identifier and change timestamp."""

import argparse
import json
from collections import Counter
from pathlib import Path


def compare(audit, lists, year, data=None):
    original = {
        r["eli"]: r
        for line in audit.read_text().splitlines()
        if (r := json.loads(line))
    }
    latest = {}
    for y in range(1918, year + 1):
        obj = json.loads((lists / f"{y}.json").read_bytes())
        if len(obj["items"]) != obj["count"]:
            raise ValueError(f"Bad count {y}")
        for r in obj["items"]:
            if r.get("type") in ("Ustawa", "Rozporządzenie") and r.get("status") in (
                "obowiązujący",
                "akt posiada tekst jednolity",
            ):
                latest[r["ELI"]] = r
    shared = original.keys() & latest.keys()
    changes = {
        "added": sorted(latest.keys() - original.keys()),
        "removed": sorted(original.keys() - latest.keys()),
        "changed_metadata": sorted(
            k
            for k in shared
            if latest[k].get("changeDate") != original[k]["change_date"]
        ),
    }
    if data:
        local = {
            "/".join(path.stem.split("-")[:3])
            for folder in ("pdf", "pdf_orig")
            for path in (data / "cache" / folder).glob("DU-*.pdf")
            if path.stat().st_size
        }
        changes["missing_pdf"] = sorted(latest.keys() - local)
    return {
        "selected": Counter(r["type"] for r in latest.values()),
        "counts": {
            k: Counter(
                latest[i]["type"] if i in latest else original[i]["kind"] for i in v
            )
            for k, v in changes.items()
        },
        **changes,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("audit", type=Path)
    p.add_argument("lists", type=Path)
    p.add_argument("year", type=int)
    p.add_argument("--data", type=Path)
    args = p.parse_args()
    print(
        json.dumps(
            compare(args.audit, args.lists, args.year, args.data),
            ensure_ascii=False,
            indent=2,
        )
    )
