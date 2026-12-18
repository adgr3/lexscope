"""Count Qwen input tokens for extracted pages, with no external inference."""

import argparse
import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from tokenizers import Tokenizer


def init(path):
    global tokenizer
    os.environ["TOKENIZERS_PARALLELISM"] = "false"
    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.no_truncation()
    tokenizer.no_padding()


def count(path):
    raw = path.read_bytes()
    pages = raw.decode(errors="replace").split("\f")
    lengths = [
        len(tokenizer.encode(p.strip(), add_special_tokens=False).ids)
        if p.strip()
        else 0
        for p in pages
    ]
    return {
        "eli": path.stem.replace("-", "/"),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "tokens": sum(lengths),
        "page_tokens": lengths,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("texts", type=Path)
    parser.add_argument("tokenizer", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=10)
    a = parser.parse_args()
    files = [
        a.texts / r["file"]
        for s in (a.texts / "manifest.jsonl").read_text().splitlines()
        if (r := json.loads(s))["file"]
    ]
    tmp = a.output.with_suffix(".tmp")
    total = 0
    with (
        ProcessPoolExecutor(
            a.workers, initializer=init, initargs=(a.tokenizer,)
        ) as pool,
        tmp.open("w") as out,
    ):
        for record in pool.map(count, files, chunksize=8):
            total += record["tokens"]
            print(json.dumps(record), file=out)
    tmp.replace(a.output)
    print(total)
