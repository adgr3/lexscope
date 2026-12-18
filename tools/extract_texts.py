"""Extract searchable text layers using Poppler pdftotext. Does not perform OCR or consolidate amendments."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def selected(data):
    rows = {}
    paths = sorted((data / "cache/eli/list/DU").glob("*.json"))
    for path in paths:
        for r in json.loads(path.read_text(encoding="utf-8"))["items"]:
            if r.get("status") in {
                "obowiązujący",
                "akt posiada tekst jednolity",
            } and r.get("type") in {"Ustawa", "Rozporządzenie", "Konstytucja"}:
                eli = r["ELI"]
                if not re.fullmatch(r"DU/\d{4}/\d+", eli):
                    raise ValueError(f"Bad id {eli!r}")
                rows[eli] = r["type"]
    if not rows:
        raise ValueError("No matching acts")
    return rows


def extract(data, out, eli, typ, timeout):
    stem = eli.replace("/", "-")
    flags = []
    result = {
        "eli": eli,
        "type": typ,
        "src": None,
        "kind": None,
        "file": None,
        "sha256": None,
        "pdf_sha256": None,
        "bytes": 0,
        "chars": 0,
        "pages": 0,
        "flags": flags,
    }
    for k in ("U", "O"):
        p = data / "cache/pdf" / f"{stem}-{k}.pdf"
        if p.is_file():
            break
    else:
        flags.append("missing_pdf")
        return result
    with p.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    result.update(src=p.name, kind=k, pdf_sha256=digest)
    try:
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(p.resolve()), "-"],
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        flags.append("timeout")
        return result
    if proc.returncode:
        flags.append("conversion_error")
        return result
    if proc.stderr:
        flags.append("poppler_warning")
    raw = proc.stdout
    text = raw.decode("utf-8", errors="replace")
    pages = text.split("\f")
    if pages[-1] == "":
        pages.pop()
    result["pages"] = len(pages)
    if not text.strip():
        flags.append("empty")
        return result
    if len(text.strip()) < 200:
        flags.append("short")
    if any(len(s.strip()) < 80 for s in pages):
        flags.append("sparse_page")
    if "\ufffd" in text or "\x00" in text:
        flags.append("encoding")
    if not re.search(r"(?i)\bart\.\s*\d|§\s*\d", text):
        flags.append("no_unit_marker")
    dest = out / f"{stem}.txt"
    temp = dest.with_suffix(".tmp")
    temp.write_bytes(raw)
    temp.replace(dest)
    result.update(
        sha256=hashlib.sha256(raw).hexdigest(),
        file=dest.name,
        bytes=len(raw),
        chars=len(text),
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=min(12, os.cpu_count() or 1))
    parser.add_argument("--timeout", type=int, default=60)
    a = parser.parse_args()
    version = (
        subprocess.run(["pdftotext", "-v"], capture_output=True, check=True)
        .stderr.decode()
        .splitlines()[0]
    )
    rows = selected(a.data)
    a.out.mkdir(parents=True, exist_ok=True)
    tmp = a.out / "manifest.tmp"
    counts = Counter()
    flags = Counter()
    kinds = Counter()
    with ThreadPoolExecutor(a.workers) as pool, tmp.open("w", encoding="utf-8") as f:
        for i, row in enumerate(
            pool.map(
                lambda eli: extract(a.data, a.out, eli, rows[eli], a.timeout),
                sorted(rows),
            ),
            1,
        ):
            flags.update(row["flags"])
            kinds.update([row["kind"] or "missing"])
            counts.update(
                {
                    "acts": 1,
                    "texts": int(bool(row["file"])),
                    "pages": row["pages"],
                    "bytes": row["bytes"],
                    "chars": row["chars"],
                }
            )
            print(json.dumps(row, ensure_ascii=False), file=f)
            if i % 1000 == 0:
                print(i, flush=True)
    tmp.replace(a.out / "manifest.jsonl")
    info = json.dumps(
        {"counts": counts, "flags": flags, "kinds": kinds, "poppler": version}, indent=2
    )
    (a.out / "summary.json").write_text(info + "\n", encoding="utf-8")
    print(info)


if __name__ == "__main__":
    main()
