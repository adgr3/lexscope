"""Optional local rescue of PDFs with no Poppler text. Cache each page by PDF hash."""

import argparse
import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def page_text(task):
    import pymupdf

    pdf, dest, page, tessdata = task
    if dest.exists():
        return
    with pymupdf.open(pdf) as doc:
        text = (
            doc[page]
            .get_textpage_ocr(
                language="pol", dpi=220, full=True, tessdata=str(tessdata)
            )
            .extractText()
        )
        dest.write_text(text.replace("\f", "\n"), encoding="utf-8")


def run(source, manifest, tessdata, out, workers):
    import pymupdf

    os.environ["OMP_THREAD_LIMIT"] = "1"
    tasks = []
    docs = []
    for line in manifest.read_text().splitlines():
        r = json.loads(line)
        if r["file"] or not r["src"]:
            continue
        pdf = source / r["src"]
        if hashlib.sha256(pdf.read_bytes()).hexdigest() != r["pdf_sha256"]:
            raise ValueError(pdf)
        folder = out / r["pdf_sha256"]
        folder.mkdir(parents=True, exist_ok=True)
        try:
            opened = pymupdf.open(pdf)
        except pymupdf.FileDataError:
            print("unreadable", pdf.name, flush=True)
            continue
        with opened as doc:
            if doc.needs_pass:
                print("encrypted", pdf.name, flush=True)
                continue
            docs.append((folder, len(doc)))
            tasks.extend(
                (pdf, folder / f"{i}.txt", i, tessdata) for i in range(len(doc))
            )
    with ProcessPoolExecutor(workers) as pool:
        for i, _ in enumerate(pool.map(page_text, tasks)):
            if i % 25 == 0:
                print(i, len(tasks), flush=True)
    for folder, n in docs:
        text = "".join((folder / f"{i}.txt").read_text() + "\f" for i in range(n))
        if text.strip():
            (folder / "ocr.txt").write_text(text)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ["source", "manifest", "tessdata", "out"]:
        p.add_argument(key, type=Path)
    p.add_argument("--workers", type=int, default=8)
    a = p.parse_args()
    run(a.source, a.manifest, a.tessdata, a.out, a.workers)
