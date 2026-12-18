"""Held-out control questions for ranking evaluation (C02). Load, validate and resolve targets.

Targets do not use unit IDs. A target is (eli, label, occurrence), where occurrence counts units with
the same display label in source order from 1, plus the SHA-256 of the normalised unit text and a short
verbatim quote. The quote is checked against the normalised text. Normalisation is Unicode NFC
followed by collapsing every run of whitespace (including form feeds) into one space.
"""

import argparse
import ast
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path

DATA = Path(__file__).with_name("eval_control.jsonl")
DEV = Path(__file__).with_name("evaluate.py")
STYLES = {"question", "keywords", "colloquial", "no_diacritics", "typo", "address"}
DIFFICULTIES = {"easy", "medium", "hard"}
MAX_DOMAIN_SHARE = 0.12
MAX_QUOTE = 200
ELI = re.compile(r"DU/\d{4}/\d+")
LABEL = re.compile(r"(Art\.|§) \S+")


def normalise(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def digest(text):
    return hashlib.sha256(normalise(text).encode()).hexdigest()


def dev_targets(path=DEV):
    """(eli, label) of the dev examples, read without importing the retrieval stack."""
    tree = ast.parse(path.read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets[0].id == "DEV":
            return [
                (d["unit_id"].split(":")[0], d["label"])
                for d in ast.literal_eval(node.value)
            ]
    raise ValueError("DEV not found in evaluate.py")


def load(path=DATA):
    if not Path(path).is_file():
        raise FileNotFoundError(
            f"{path}: the control set is not part of the public distribution "
            "(generated with a third-party service, SOURCES.md, EVAL.md)"
        )
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def problems(records, dev_targets=(), balance=True):
    """Return a list of schema and balance problems; an empty list means the set is valid."""
    out = []
    ids = Counter(r.get("id") for r in records)
    out += [f"duplicate id {i}" for i, n in ids.items() if n > 1]
    questions = Counter(normalise(r.get("question", "")).casefold() for r in records)
    out += [f"duplicate question {q!r}" for q, n in questions.items() if n > 1]
    dev = {(e, label) for e, label in dev_targets}
    for r in records:
        rid = r.get("id")
        for key in ("id", "question", "domain", "style", "difficulty", "provenance"):
            if not r.get(key):
                out.append(f"{rid}: missing {key}")
        if r.get("style") not in STYLES:
            out.append(f"{rid}: unknown style {r.get('style')}")
        if r.get("difficulty") not in DIFFICULTIES:
            out.append(f"{rid}: unknown difficulty {r.get('difficulty')}")
        if not 3 <= len(r.get("question", "")) <= 500:
            out.append(f"{rid}: question length")
        if not isinstance(r.get("answerable"), bool):
            out.append(f"{rid}: answerable must be a boolean")
            continue
        targets = r.get("targets")
        if not r["answerable"]:
            if targets or not r.get("reason"):
                out.append(f"{rid}: unanswerable needs a reason and no targets")
            continue
        if not targets:
            out.append(f"{rid}: no targets")
            continue
        for t in targets:
            if not ELI.fullmatch(t.get("eli", "")):
                out.append(f"{rid}: bad eli {t.get('eli')}")
            if not LABEL.fullmatch(t.get("label", "")):
                out.append(f"{rid}: bad label {t.get('label')}")
            if not isinstance(t.get("occurrence"), int) or t["occurrence"] < 1:
                out.append(f"{rid}: bad occurrence")
            if not re.fullmatch(r"[0-9a-f]{64}", t.get("sha256", "")):
                out.append(f"{rid}: bad sha256")
            quote = t.get("quote", "")
            if not 10 <= len(quote) <= MAX_QUOTE or quote != normalise(quote):
                out.append(f"{rid}: quote must be normalised and 10-{MAX_QUOTE} chars")
            if (t.get("eli"), t.get("label")) in dev:
                out.append(f"{rid}: target overlaps the dev set")
    domains = Counter(r.get("domain") for r in records) if balance else {}
    for d, n in domains.items():
        if n > MAX_DOMAIN_SHARE * len(records):
            out.append(f"domain {d} has {n} of {len(records)}")
    return out


def split(record):
    """Fixed, documented split for C02: about 25% of the control set may be used for
    tuning ("tune"), the rest is never looked at while tuning ("held_out")."""
    h = hashlib.sha256(("c02-split:" + record["id"]).encode()).digest()
    return "tune" if int.from_bytes(h[:4]) < 2**32 // 4 else "held_out"


def by_hash(db, eli, sha):
    """Fallback when labels change: find the unit of the act whose normalised text matches."""
    found = by_hash_id(db, eli, sha)
    return found[1] if found else None


def by_hash_id(db, eli, sha):
    for fid, body in db.execute("SELECT id,body FROM units WHERE eli=?", (eli,)):
        text = normalise(body)
        if hashlib.sha256(text.encode()).hexdigest() == sha:
            return fid, text
    return None


def locate(db, target):
    """(fragment id, normalised text, found only by hash) of a target, or None.

    Looks up (eli, label, occurrence) and checks the text hash, falling back to the hash
    alone within the act. The quote is not checked here."""
    rows = db.execute(
        "SELECT id,body FROM units WHERE eli=? AND label=? ORDER BY seq",
        (target["eli"], target["label"]),
    ).fetchall()
    if len(rows) >= target["occurrence"]:
        fid, body = rows[target["occurrence"] - 1]
        text = normalise(body)
        if hashlib.sha256(text.encode()).hexdigest() == target["sha256"]:
            return fid, text, False
    found = by_hash_id(db, target["eli"], target["sha256"])
    return (*found, True) if found else None


def resolve(root, records):
    """Check every target in a release by (eli, label, occurrence), falling back to the text hash.

    Returns (resolved, problems, resolved_only_by_hash)."""
    found, issues, relabelled = 0, [], 0
    with closing(
        sqlite3.connect(f"file:{Path(root) / 'units.sqlite'}?mode=ro", uri=True)
    ) as db:
        for r in records:
            for t in r.get("targets") or []:
                where = f"{r['id']} {t['eli']} {t['label']} #{t['occurrence']}"
                found_target = locate(db, t)
                if found_target is None:
                    issues.append(f"{where}: not found by label or text hash")
                    continue
                _, text, hashed = found_target
                relabelled += hashed
                if t["quote"] not in text:
                    issues.append(f"{where}: quote not in text")
                else:
                    found += 1
    return found, issues, relabelled


def summary(records):
    answerable = [r for r in records if r["answerable"]]
    return {
        "records": len(records),
        "answerable": len(answerable),
        "unanswerable": len(records) - len(answerable),
        "targets": sum(len(r["targets"]) for r in answerable),
        "domains": dict(Counter(r["domain"] for r in records).most_common()),
        "styles": dict(Counter(r["style"] for r in records).most_common()),
        "difficulty": dict(Counter(r["difficulty"] for r in records).most_common()),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--release", type=Path, help="also resolve targets in this release")
    p.add_argument("--file", type=Path, default=DATA)
    a = p.parse_args()
    rows = load(a.file)
    report = summary(rows)
    report["problems"] = problems(rows, dev_targets())
    if a.release:
        report["resolved"], report["resolve_problems"], report["by_hash_only"] = (
            resolve(a.release, rows)
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
