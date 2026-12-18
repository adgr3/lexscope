"""Re-use verified PDF extractions, preserve provenance and replace the SQLite index atomically."""

import hashlib
import json
import re
import subprocess
import time
from collections import Counter
from urllib.request import urlopen

from tools.build_snapshot import build, lines
from tools.extract_texts import extract
from tools.sync import reuse, save


def alternate(eli, folder):
    _, year, pos = eli.split("/")
    url = f"https://dziennikustaw.gov.pl/DU/{year}/{pos}"
    path = folder / (eli.replace("/", "-") + ".pdf")
    if not path.exists():
        time.sleep(1)
        with urlopen(url, timeout=30) as resp:
            html = resp.read().decode("utf-8")
        match = re.search(
            r'href="/DU/' + year + "/" + pos + r'/([A-Za-z0-9]+\.pdf)"',
            html,
            re.IGNORECASE,
        )
        if not match:
            return None
        with urlopen(url + "/" + match[1], timeout=45) as resp:
            raw = resp.read()
        if not raw.startswith(b"%PDF"):
            return None
        save(path, raw)
    proc = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(path), "-"],
        capture_output=True,
        check=False,
        timeout=60,
    )
    if proc.returncode or not proc.stdout.strip():
        return None
    return proc.stdout, path, url


def prepare(a, snapshot=True):
    """snapshot=False leaves acts.sqlite to a separate step (tools.pipeline)."""
    from tools.count_tokens import count, init

    root = a.out
    prev = a.reuse or root
    old = prev / "texts/manifest.jsonl"
    docs = {d["eli"]: d for d in lines(old)} if old.exists() else {}
    old_tokens = prev / "tokens.jsonl"
    tokens = {d["eli"]: d for d in lines(old_tokens)} if old_tokens.exists() else {}
    dest = root / "texts"
    dest.mkdir(exist_ok=True)
    stats = Counter()
    records = []
    token_rows = []
    init(a.tokenizer)
    for act in lines(root / "audit/acts/acts.jsonl"):
        eli = act["eli"]
        pdf = root / "cache/pdf" / act["pdf"]
        prior = docs.get(eli)
        with pdf.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        if (
            prior
            and prior["pdf_sha256"] == digest
            and prior["src"] == pdf.name
            and prior["file"]
            and not prior.get("alternate_url")
        ):
            rec = prior
            data = (prev / "texts" / rec["file"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != rec["sha256"]:
                raise ValueError(f"Bad cached text {eli}")
            if prev != root:  # verified above; hardlinked, never written in place
                reuse(prev / "texts" / rec["file"], dest / rec["file"])
            stats["reused_text"] += 1
        else:
            rec = extract(
                root,
                dest,
                eli,
                "Rozporządzenie" if act["kind"] == "regulation" else "Ustawa",
                60,
            )
            stats["parsed"] += 1
        if not rec["file"]:
            ocr = a.ocr / digest / "ocr.txt" if a.ocr else None
            raw = None
            if ocr and ocr.is_file():
                raw = ocr.read_bytes()
                rec["flags"].append("ocr_unverified")
            elif (
                a.alternate
                or (root / "alternate" / (eli.replace("/", "-") + ".pdf")).exists()
            ) and rec["kind"] == "O":
                result = alternate(eli, root / "alternate")
                if result:
                    raw, path, url = result
                    rec["alternate_url"] = url
                    rec["original_sha256"] = digest
                    rec["pdf_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                    rec["src"] = "alternate/" + path.name
                    rec["flags"].append("alternate_source")
            if raw and raw.strip():
                text = raw.decode()
                rec.update(
                    file=eli.replace("/", "-") + ".txt",
                    sha256=hashlib.sha256(raw).hexdigest(),
                    bytes=len(raw),
                    chars=len(text),
                    pages=len(text.rstrip("\f").split("\f")),
                )
                rec["flags"] = [
                    x for x in rec["flags"] if x not in ("empty", "conversion_error")
                ]
                save(dest / rec["file"], raw)
        if rec["file"]:
            t = tokens.get(eli)
            if not t or t["sha256"] != rec["sha256"]:
                t = count(dest / rec["file"])
            token_rows.append(t)
            stats["tokens"] += t["tokens"]
            stats["texts"] += 1
        stats.update(rec["flags"])
        records.append(rec)
    for path, rows in (
        (dest / "manifest.jsonl", records),
        (root / "tokens.jsonl", token_rows),
    ):
        save(
            path,
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode(),
        )
    save(dest / "summary.json", json.dumps(stats, indent=2).encode())
    print(stats, flush=True)
    if snapshot:
        build(root, root / "acts.sqlite")
