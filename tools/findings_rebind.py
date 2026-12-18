"""Move reviewed findings records to a newer acts release, or send them back to review (S03).

A record is carried over only when everything it rests on is unchanged between the
release it was checked against (OLD) and the target release (NEW):

- every unit it names (unit_id, unit_candidates, provisions[].unit_ids, quotes[].unit_ids)
  resolves in both releases to the same stable unit with byte-identical text;
- every act it names (eli, provisions[].eli, acts_checked[].eli) has the same text hash,
  the same ELI metadata (status, dates, scope) and the same actual-version category;
- (checked later by the public build, never switched off) every quote is found verbatim.

Carried records keep dates.analysed (the original analysis) and get dates.law_as_of = the
NEW release date and fragment_id of NEW; nothing else in the text changes. Any difference
or doubt withdraws the record with a reason code; it does not enter the public build.

    python -m tools.findings_rebind RECORDS.jsonl --old OLD --new NEW --out DIR

Writes DIR/carried.jsonl (internal records, rules of the input), DIR/withdrawn.json and
DIR/report.json. Releases are opened read-only; DIR must not exist.
"""

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

META_KEYS = (
    "status",
    "in_force",
    "entry",
    "promulgation",
    "change_date",
    "scope",
    "pdf",
    "text_kind",
)


class RebindError(Exception):
    pass


def ro(path):
    return sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)


class View:
    """Units, acts, versions and identity of one release, read-only and cached."""

    def __init__(self, root):
        self.root = Path(root)
        self.units = ro(self.root / "units.sqlite")
        self.acts = ro(self.root / "acts.sqlite")
        self.identity = ro(self.root / "identity.sqlite")
        vpath = self.root / "versions.sqlite"
        self.versions = ro(vpath) if vpath.is_file() else None
        meta = dict(self.identity.execute("SELECT key, value FROM meta"))
        self.release = meta["release"]
        sync = self.root / "sync.json"
        self.as_of = (
            json.loads(sync.read_text(encoding="utf-8")).get("as_of")
            if sync.is_file()
            else None
        )
        self._by_unit = dict(
            self.identity.execute(
                "SELECT ur.unit_id, ur.fragment_id FROM unit_revisions ur JOIN release_revisions rr"
                " ON rr.revision_id = ur.revision_id WHERE rr.release = ?",
                (self.release,),
            )
        )
        self._by_fragment = {f: u for u, f in self._by_unit.items()}

    def close(self):
        for db in (self.units, self.acts, self.identity, self.versions):
            if db is not None:
                db.close()

    def fragment(self, unit_id):
        return self._by_unit.get(unit_id)

    def unit_of(self, fragment):
        return self._by_fragment.get(fragment)

    def body(self, fragment):
        row = self.units.execute(
            "SELECT body FROM units WHERE id=?", (fragment,)
        ).fetchone()
        return row[0] if row else None

    def act(self, eli):
        row = self.acts.execute(
            "SELECT text_sha256, metadata FROM acts WHERE eli=?", (eli,)
        ).fetchone()
        if row is None:
            return None
        meta = json.loads(row[1] or "{}")
        return {"text_sha256": row[0], "meta": {k: meta.get(k) for k in META_KEYS}}

    def category(self, eli):
        if self.versions is None:
            return None
        row = self.versions.execute(
            "SELECT category FROM versions WHERE eli=?", (eli,)
        ).fetchone()
        return row[0] if row else None


def named_units(rec):
    out = []
    if rec.get("unit_id"):
        out.append(rec["unit_id"])
    out += rec.get("unit_candidates") or []
    for p in rec.get("provisions") or []:
        out += p.get("unit_ids") or []
    for q in rec.get("quotes") or []:
        out += q.get("unit_ids") or []
    return list(dict.fromkeys(out))


def named_acts(rec):
    out = [rec["eli"]] if rec.get("eli") else []
    out += [p["eli"] for p in rec.get("provisions") or [] if p.get("eli")]
    out += [a["eli"] for a in rec.get("acts_checked") or [] if a.get("eli")]
    return list(dict.fromkeys(out))


def assess(rec, old, new):
    """(reasons, notes): reasons withdraw the record; notes are kept for review only."""
    reasons, notes = [], []
    units = named_units(rec)
    if not units:
        notes.append("no_unit_link")  # act-level record: checked through its acts below
    for uid in units:
        fo, fn = old.fragment(uid), new.fragment(uid)
        if fo is None:
            reasons.append(f"unit_not_in_old:{uid}")
        elif fn is None:
            reasons.append(f"unit_missing:{uid}")
        elif old.body(fo) != new.body(fn):
            reasons.append(f"unit_text_changed:{uid}")
    if rec.get("fragment_id"):
        if old.unit_of(rec["fragment_id"]) is None:
            reasons.append("fragment_not_in_old")
        elif rec.get("unit_id") and old.unit_of(rec["fragment_id"]) != rec["unit_id"]:
            reasons.append("fragment_unit_mismatch")
    if len(rec.get("unit_candidates") or []) > 1:
        notes.append("ambiguous_candidates")
    for eli in named_acts(rec):
        ao, an = old.act(eli), new.act(eli)
        if ao is None and an is None:
            notes.append(f"act_outside_both:{eli}")
            continue
        if an is None:
            reasons.append(f"act_missing:{eli}")
            continue
        if ao is None:
            reasons.append(f"act_new_in_target:{eli}")
            continue
        if ao["text_sha256"] != an["text_sha256"]:
            reasons.append(f"act_text_changed:{eli}")
        if ao["meta"] != an["meta"]:
            reasons.append(f"act_metadata_changed:{eli}")
        if old.category(eli) != new.category(eli):
            reasons.append(f"version_category_changed:{eli}")
    for a in rec.get("acts_checked") or []:
        eli, want = a.get("eli"), a.get("version_category")
        if want is not None and eli and new.act(eli) and want != new.category(eli):
            reasons.append(f"acts_checked_category_differs:{eli}")
    return reasons, notes


def carry(rec, new):
    out = json.loads(json.dumps(rec))
    out["dates"]["law_as_of"] = new.as_of
    if out.get("unit_id"):
        out["fragment_id"] = new.fragment(out["unit_id"])
    return out


def rebind(records, old_root, new_root):
    old, new = View(old_root), View(new_root)
    try:
        if not new.as_of:
            raise RebindError(f"{new_root} has no as_of date (sync.json)")
        carried, withdrawn, notes = [], [], Counter()
        compared = Counter()
        for rec in records:
            compared["units"] += len(named_units(rec))
            compared["acts"] += len(named_acts(rec))
            reasons, n = assess(rec, old, new)
            notes.update(x.split(":")[0] for x in n)
            if rec["dates"].get("law_as_of") != old.as_of:
                reasons.append("law_as_of_not_old_release")
            if reasons:
                withdrawn.append(
                    {
                        "id": rec["id"],
                        "series": rec.get("series"),
                        "reasons": sorted(set(reasons)),
                    }
                )
            else:
                carried.append(carry(rec, new))
        report = {
            "old": {"release": old.release, "as_of": old.as_of},
            "new": {"release": new.release, "as_of": new.as_of},
            "records": len(records),
            "carried": len(carried),
            "withdrawn": len(withdrawn),
            "withdrawn_reasons": dict(
                Counter(r.split(":")[0] for w in withdrawn for r in w["reasons"])
            ),
            "notes": dict(notes),
            "compared": dict(compared),
        }
        return carried, withdrawn, report
    finally:
        old.close()
        new.close()


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="python -m tools.findings_rebind", description=__doc__.split("\n")[0]
    )
    p.add_argument("records", type=Path)
    p.add_argument("--old", type=Path, required=True)
    p.add_argument("--new", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    if a.out.exists():
        print(json.dumps({"ok": False, "error": f"{a.out} exists"}))
        return 1
    records = [
        json.loads(line)
        for line in a.records.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    try:
        carried, withdrawn, report = rebind(records, a.old, a.new)
    except (RebindError, OSError, sqlite3.Error, KeyError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    a.out.mkdir(parents=True)
    (a.out / "carried.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in carried),
        encoding="utf-8",
    )
    (a.out / "withdrawn.json").write_text(
        json.dumps(withdrawn, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    (a.out / "report.json").write_text(
        json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
