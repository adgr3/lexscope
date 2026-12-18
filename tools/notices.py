"""Resumable download of the newest ELI consolidation notice for amended originals.

The notice is chosen by tools.chronology.select_notice, shared with tools.relations.
Download times are recorded in notices/fetched.json (UTC)."""

import argparse
import json
import re
from pathlib import Path
from urllib.error import HTTPError

from tools.audit_acts import pdf_ok
from tools.chronology import NOTICE_ID, notice_key, now, read_log, select_notice
from tools.relations import NOTICE
from tools.sync import counted, download, save


def candidates(root):
    by_act = {}
    for line in (
        (root / "audit/acts/acts.jsonl").read_text(encoding="utf-8").splitlines()
    ):
        a = json.loads(line)
        if "original_only_with_amendments" not in a["flags"]:
            continue
        eli = a["eli"]
        if not re.fullmatch(r"DU/\d{4}/\d+", eli):
            raise ValueError(eli)
        refs = json.loads((root / "cache/eli/act" / (eli + ".json")).read_bytes())[
            "references"
        ]
        choice = select_notice(r["id"] for r in refs.get(NOTICE, []))
        if choice:
            if not NOTICE_ID.fullmatch(choice.notice):
                raise ValueError(f"Unsupported notice {choice.notice} for {eli}")
            by_act[eli] = choice.notice
    return by_act


def fetch(root):
    ids = candidates(root)
    dest = root / "notices"
    save(dest / "links.json", json.dumps(ids, indent=2).encode())
    targets = sorted(set(ids.values()), key=notice_key, reverse=True)
    log_path = dest / "fetched.json"
    log = read_log(log_path)
    missing = []
    downloaded = 0
    print(len(ids), len(targets), flush=True)
    for i, eli in enumerate(targets, 1):
        output = dest / "pdf" / (eli.replace("/", "-") + ".pdf")
        if pdf_ok(output):
            continue
        try:
            raw = counted(download, eli + "/text.pdf")  # budget, cost
        except HTTPError as exc:
            if exc.code not in (400, 404, 410):
                raise
            missing.append(eli)
            print("Unavailable", eli, exc.code, flush=True)
            continue
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
            raise ValueError(f"Bad PDF {eli}")
        save(output, raw)
        log[eli] = now()
        downloaded += 1
        if i % 50 == 0:
            save(log_path, json.dumps(log, indent=2, sort_keys=True).encode())
            print(i, eli, flush=True)
    if downloaded:
        save(log_path, json.dumps(log, indent=2, sort_keys=True).encode())
    save(dest / "missing.json", json.dumps(missing).encode())
    print("Downloaded", downloaded, "missing", len(missing), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    fetch(p.parse_args().root)
