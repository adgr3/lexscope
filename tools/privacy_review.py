"""Privacy review, layer 2 (S04): batches for independent readers and a ledger of answers.

The reader is a Claude Code subagent (lexscope-privacy, model sonnet, instructions in
.claude/agents/lexscope-privacy.md). This module never calls a model: it prepares disjoint
batches, checks each answer and keeps the ledger; the main agent hands a batch to a reader.

- batches: records after layer 1 (tools.privacy_scan), public fields only, renamed to
  neutral batch-local IDs (r01, r02 ...); the map to record IDs and the SHA-256 of each
  canonical record stay in a private file beside the batches. 8-12 records per batch,
  fewer when the text is long.
- check: the reader's JSON must name the batch, answer every input ID exactly once and in
  order, use only the allowed decisions and risk codes, and repeat no text of the batch.
- ledger: one line per record and read: record ID, SHA-256, batch, read number, model,
  rules, decision, risks, fields, date. No record text is stored.
- status: a record is cleared only when every required read exists for its current
  SHA-256 and says pass; any other answer, a missing or invalid read, or two reads that
  disagree hold it. Changing a record changes its SHA-256 and requires new reads.

    python -m tools.privacy_review batches RECORDS.jsonl --out DIR [--double IDS.json]
    python -m tools.privacy_review status RECORDS.jsonl --ledger LEDGER.jsonl [--double IDS.json]
"""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

DECISIONS = ("pass", "redact", "hold")
RISKS = (
    "direct_id",
    "indirect_id",
    "sensitive",
    "case_link",
    "searchable_quote",
    "provenance",
    "combination",
    "incomplete",
)
AGENT = (
    Path(__file__).resolve().parent.parent
    / ".claude"
    / "agents"
    / "lexscope-privacy.md"
)
MAX_CHARS = 60000
QUOTE_LEN = 40  # an answer repeating this many characters of a record quotes it


class ReviewError(Exception):
    pass


def canonical(record):
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def record_sha(record):
    return hashlib.sha256(canonical(record).encode()).hexdigest()


def rules_id():
    """The reader's instructions as reviewed: lexscope-privacy@<sha256[:12]>."""
    return "lexscope-privacy@" + hashlib.sha256(AGENT.read_bytes()).hexdigest()[:12]


def make_batches(records, prefix="s04", lo=8, hi=12, max_chars=MAX_CHARS):
    """[(batch, private map)]: batch = {batch_id, records: [{id: r01, ...}]}."""
    out, cur, size = [], [], 0
    for rec in records:
        n = len(canonical(rec))
        if cur and (
            len(cur) >= hi
            or (len(cur) >= lo and size + n > max_chars)
            or size + n > max_chars * 1.5
        ):
            out.append(cur)
            cur, size = [], 0
        cur.append(rec)
        size += n
    if cur:
        out.append(cur)
    batches = []
    for i, group in enumerate(out, 1):
        bid = f"{prefix}-b{i:03d}"
        items, mapping = [], []
        for j, rec in enumerate(group, 1):
            nid = f"r{j:02d}"
            items.append({**{k: v for k, v in rec.items() if k != "id"}, "id": nid})
            mapping.append(
                {"id": nid, "record_id": rec["id"], "sha256": record_sha(rec)}
            )
        batches.append(
            ({"batch_id": bid, "records": items}, {"batch_id": bid, "map": mapping})
        )
    return batches


def parse_answer(text):
    """The JSON object of a reader's answer (code fences tolerated)."""
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        raise ReviewError("no JSON object in the answer")
    try:
        return json.loads(m.group(0))
    except ValueError as e:
        raise ReviewError(f"answer is not valid JSON: {e}") from e


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def check(batch, answer):
    """Problems of one answer (empty list = valid)."""
    problems = []
    if not isinstance(answer, dict) or answer.get("batch_id") != batch["batch_id"]:
        return ["batch_id missing or different"]
    results = answer.get("results")
    want = [r["id"] for r in batch["records"]]
    if (
        not isinstance(results, list)
        or [r.get("id") if isinstance(r, dict) else None for r in results] != want
    ):
        return ["results do not answer every input ID exactly once and in order"]
    texts = [s for s in _strings(batch["records"]) if len(s) >= QUOTE_LEN]
    for r in results:
        rid = r["id"]
        if r.get("decision") not in DECISIONS:
            problems.append(f"{rid}: decision not in {DECISIONS}")
        risks = r.get("risks")
        if not isinstance(risks, list) or set(risks) - set(RISKS):
            problems.append(f"{rid}: risks must be a list of known codes")
        if not isinstance(r.get("fields"), list) or not all(
            isinstance(f, str) for f in r["fields"]
        ):
            problems.append(f"{rid}: fields must be a list of names")
        if not isinstance(r.get("action"), str):
            problems.append(f"{rid}: action must be text")
        if r.get("decision") != "pass" and not risks:
            problems.append(f"{rid}: a non-pass decision needs risk codes")
        said = " ".join(s for s in _strings({k: v for k, v in r.items() if k != "id"}))
        for t in texts:
            for k in range(0, len(t) - QUOTE_LEN + 1, QUOTE_LEN // 2):
                if t[k : k + QUOTE_LEN] in said:
                    problems.append(f"{rid}: the answer repeats record text")
                    break
            else:
                continue
            break
    return problems


def ledger_lines(batch, private, answer, read, model, rules, at=None):
    at = at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    by = {m["id"]: m for m in private["map"]}
    for r in answer["results"]:
        m = by[r["id"]]
        yield {
            "record_id": m["record_id"],
            "sha256": m["sha256"],
            "batch_id": batch["batch_id"],
            "read": read,
            "model": model,
            "rules": rules,
            "decision": r["decision"],
            "risks": sorted(set(r["risks"])),
            "fields": r["fields"],
            "action": r["action"][:300],
            "at": at,
        }


def status(records, ledger, double=()):
    """Per record: cleared, held (with reason) or missing reads; plus counters."""
    reads = {}
    for e in ledger:
        reads.setdefault((e["record_id"], e["sha256"]), {})[e["read"]] = e
    out, why = {}, Counter()
    for rec in records:
        sha = record_sha(rec)
        need = (1, 2) if rec["id"] in set(double) else (1,)
        got = reads.get((rec["id"], sha), {})
        missing = [n for n in need if n not in got]
        if missing:
            out[rec["id"]] = {
                "state": "missing",
                "reads": sorted(got),
                "need": list(need),
            }
            why["missing"] += 1
            continue
        decisions = {got[n]["decision"] for n in need}
        if decisions == {"pass"}:
            out[rec["id"]] = {"state": "cleared", "reads": list(need)}
        else:
            reason = "disagreement" if len(decisions) > 1 else next(iter(decisions))
            out[rec["id"]] = {
                "state": "held",
                "reason": reason,
                "risks": sorted({r for n in need for r in got[n]["risks"]}),
                "fields": sorted({f for n in need for f in got[n]["fields"]}),
            }
            why[reason] += 1
    states = Counter(v["state"] for v in out.values())
    current = {r["id"]: record_sha(r) for r in records}
    stale = sum(
        1
        for e in ledger
        if e["record_id"] in current and e["sha256"] != current[e["record_id"]]
    )
    return {
        "records": len(records),
        "states": dict(states),
        "held_reasons": dict(why),
        "ledger_entries": len(ledger),
        "stale_entries": stale,
        "per_record": out,
    }


def _read_jsonl(path):
    return [
        json.loads(x)
        for x in Path(path).read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="python -m tools.privacy_review", description=__doc__.split("\n")[0]
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("batches")
    b.add_argument("records", type=Path)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--prefix", default="s04")
    s = sub.add_parser("status")
    s.add_argument("records", type=Path)
    s.add_argument("--ledger", type=Path, required=True)
    s.add_argument("--double", type=Path)
    a = p.parse_args(argv)
    records = _read_jsonl(a.records)
    if a.cmd == "batches":
        if a.out.exists():
            print(json.dumps({"ok": False, "error": f"{a.out} exists"}))
            return 1
        (a.out / "batches").mkdir(parents=True)
        (a.out / "private").mkdir()
        made = make_batches(records, a.prefix)
        for batch, private in made:
            (a.out / "batches" / f"{batch['batch_id']}.json").write_text(
                json.dumps(batch, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            (a.out / "private" / f"{batch['batch_id']}.map.json").write_text(
                json.dumps(private, indent=1), encoding="utf-8"
            )
        print(
            json.dumps(
                {
                    "ok": True,
                    "batches": len(made),
                    "records": len(records),
                    "rules": rules_id(),
                }
            )
        )
        return 0
    double = json.loads(a.double.read_text()) if a.double else ()
    ledger = _read_jsonl(a.ledger) if a.ledger.is_file() else []
    out = status(records, ledger, double)
    out.pop("per_record")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
