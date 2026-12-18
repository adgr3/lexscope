"""P03: editorial work on every findings candidate, from the private register to public
records. Editors write internal records (rules 2 of tools.public_findings, INTERNAL_RULES:
with the internal status, without dates.source_checked); assemble converts them into
public records (rules 3, public_findings.to_public) and keeps the statuses and the source
provenance (series, also_in, source_ref(s), source_revision, discovery_method) private.

    python -m tools.findings_editorial packets  --run RUN --release R [--batch-size 38]
                                                [--series S ...] [--only KEY ...] [--batch NAME]
    python -m tools.findings_editorial unit     --release R --eli ELI [--label L] [--grep TEXT]
    python -m tools.findings_editorial quote    --release R --eli ELI [--eli ELI2] TEXT
    python -m tools.findings_editorial validate --run RUN --release R --batch NAME
    python -m tools.findings_editorial assemble --run RUN --release R
    python -m tools.findings_editorial draft-approvals --run RUN --release R --by NAME [--at D]

RUN is the cleanup run directory (RUN/inventory from tools.findings_inventory, RUN/review
written here). Everything under RUN is private and outside Git: packets carry the report
text of each candidate, the ID map binds candidates to public IDs, the decision register
and the private review list name the sources. The acts release is opened read-only.

- packets: per batch, one Markdown packet per candidate (report section text checked
  against the inventory checksums, register row, current unit texts of every referenced
  provision with duplicate labels, version category, consolidation notices and amending
  acts) plus candidates.json and index.json. Batches follow the series, about 38
  candidates each; duplicate groups and aggregate items with their sub-items stay
  together. Keys already in a packet batch or finally decided are skipped. Every
  candidate gets a random public ID once (review/id_map.json); the map is never read by
  the public builder or the package paths.
- validate: an editor's records.jsonl (rules 2) and decisions.jsonl for one batch. Every
  candidate of the batch needs exactly one decision; records are checked by the public
  rules, every quote verbatim against the release, and against the private material of
  the packet (copied report prose, case dates and amounts, names).
- assemble: all validated batches into review/records.jsonl (public schema, rules 3:
  no status, dates.source_checked = the day of the assembly, when every record was
  re-checked against the release), review/records.private.jsonl (internal status and
  source provenance per record: series, series numbers, revision of the private reports,
  discovery method), the private decision register, the private review list (class 3)
  and counts per series.
- draft-approvals: candidate approval list for review/records.jsonl with review type
  agent_editorial only. An agent's pass is never recorded as a human review.

The editor guide is RUN/review/EDITOR_GUIDE.md (private, written with the pilot).
"""

import argparse
import hashlib
import json
import math
import re
import secrets
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import findings as F
from tools import public_findings as pf

VERSION = "findings-editorial-1"
MAP_SCHEMA = "lexscope-editorial-idmap-1"
BATCH_SIZE = 38
DECISIONS = ("public", "merged", "private_review", "rejected", "pending")
FINAL = ("public", "merged", "private_review", "rejected")
REASONS = {
    "public": (),
    "merged": ("duplicate", "same_defect", "aggregate_split"),
    "private_review": (
        "needs_case_facts",
        "unverifiable_without_case",
        "identification_risk",
    ),
    "rejected": (
        "fixed_in_current_wording",
        "factual_error",
        "not_a_defect",
        "superseded_by_other_item",
    ),
    "pending": (
        "act_not_in_release",
        "wording_uncertain",
        "needs_legal_review",
        "needs_more_sources",
    ),
}
WORDING = (
    "defect_present",
    "defect_fixed",
    "wording_unverifiable",
    "act_not_in_release",
    "not_applicable",
)
DECISION_FIELDS = {
    "candidate_key",
    "decision",
    "editorial_class",
    "record_id",
    "merged_into",
    "reason_code",
    "reason",
    "current_wording",
    "amending_eli",
    "note",
}
CLASS_OF = {1: "law_reproducible", 2: "interpretation_hypothesis"}
COURT_TOUCHED = ("primary", "in_title", "in_body")
RELATIONS = (
    "Inf. o tekście jednolitym",
    "Akty zmieniające",
    "Akty uchylające",
    "Uchylenia wynikające z",
    "Orzeczenie TK",
    "Sprostowanie",
    "Podstawa prawna",
    "Podstawa prawna z art.",
    "Akty wykonawcze",
    "Akty uznane za uchylone",
    "Akty uchylone",
)
FULL_TEXT_LIMIT = (
    40000  # characters: whole act in the packet when no provision is named
)
MONTHS = "stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|października|listopada|grudnia"
CASE_NUMBERS = re.compile(
    rf"\b\d{{1,2}}\s+(?:{MONTHS})\s+\d{{4}}\b|\b\d{{1,2}}[./-]\d{{1,2}}[./-]\d{{2,4}}\b"
    r"|\b\d[\d  ]*(?:,\d+)?\s?(?:zł|złotych|PLN|EUR|euro)\b",
    re.IGNORECASE,
)


# Copy check against the report text of the candidate (words after folding): shared
# phrases of this length are errors (shorter for items touching a case), from COPY_WARN on
# warnings.
COPY_FATAL, COPY_FATAL_COURT, COPY_WARN = 8, 6, 5
CITATION = {
    "ustawy", "ustawa", "ustawie", "ustawę", "ustawe", "rozporzadzenia", "rozporzadzenie",
    "rozporzadzeniu", "dnia", "zmianie", "niektorych", "innych", "tekst", "jednolity",
    "przepis", "przepisu", "przepisy", "przepisow", "brzmienie", "ministrow", "rady",
}  # fmt: skip


class EditorialError(ValueError):
    """Input to the editorial tooling is inconsistent; nothing was written."""


def now_day():
    return datetime.now(UTC).strftime("%Y-%m-%d")


def read_jsonl(path):
    out = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError as e:
                raise EditorialError(f"{Path(path).name}:{n}: not JSON ({e})") from e
    return out


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


# ------------------------------------------------------------------ run directory


class Run:
    """The private run directory: inventory (read) and review (written)."""

    def __init__(self, run):
        self.root = Path(run)
        self.inventory = self.root / "inventory"
        self.review = self.root / "review"
        self.packets = self.review / "packets"
        self.batches = self.review / "batches"
        self.map_path = self.review / "id_map.json"
        if not (self.inventory / "register.jsonl").is_file():
            raise EditorialError(
                f"{self.inventory} has no register.jsonl (run P02 first)"
            )
        self.manifest = json.loads((self.inventory / "manifest.json").read_text())
        self.register = {
            r["candidate_key"]: r for r in read_jsonl(self.inventory / "register.jsonl")
        }

    def scope(self):
        """Editorial scope: pending findings and sub-findings, in register order."""
        return [
            r
            for r in self.register.values()
            if r["kind"] in ("finding", "sub_finding") and r["state"] == "pending"
        ]

    def tree_root(self, label):
        for s in self.manifest["sources"]:
            if s["label"] == label:
                return Path(s["pin"]["path"])
        raise EditorialError(f"inventory manifest has no tree {label!r}")

    def source_revision(self):
        parts = [
            f"{s['label']}@{s['pin']['commit'][:12]}"
            for s in self.manifest["sources"]
            if s["pin"].get("commit")
        ]
        return "+".join(parts)

    def id_map(self):
        if not self.map_path.is_file():
            return {}
        data = json.loads(self.map_path.read_text(encoding="utf-8"))
        if data.get("schema") != MAP_SCHEMA:
            raise EditorialError("id_map.json: unknown schema")
        return data["ids"]

    def assign_ids(self, keys):
        """Random public IDs, assigned once per candidate and never recomputed."""
        ids = self.id_map()
        used = set(ids.values())
        for k in keys:
            if k in ids:
                continue
            while True:
                new = "fd-" + secrets.token_hex(8)
                if new not in used and new not in pf.derived_ids():
                    break
            ids[k] = new
            used.add(new)
        write_json(self.map_path, {"schema": MAP_SCHEMA, "ids": ids})
        return ids

    def packet_batches(self):
        out = {}
        if self.packets.is_dir():
            for idx in sorted(self.packets.glob("*/index.json")):
                data = json.loads(idx.read_text(encoding="utf-8"))
                out[data["batch"]] = data
        return out

    def decisions(self):
        """{candidate_key: (batch, decision)} over every batch directory."""
        out = {}
        if self.batches.is_dir():
            for path in sorted(self.batches.glob("*/decisions.jsonl")):
                for d in read_jsonl(path):
                    if isinstance(d, dict) and "candidate_key" in d:
                        out.setdefault(d["candidate_key"], []).append(
                            (path.parent.name, d)
                        )
        return out


def court_touched(row):
    return row["court_material"] in COURT_TOUCHED or bool(row.get("depends_on_court"))


# ------------------------------------------------------------------ acts release


class ReleaseView:
    """Read-only lookups in an acts release for packets and checks."""

    def __init__(self, release):
        self.root = Path(release)
        self.texts = pf.ActTexts(self.root)
        self.as_of = None
        sync = self.root / "sync.json"
        if sync.is_file():
            self.as_of = json.loads(sync.read_text()).get("as_of")
        self._acts = {}

    def act(self, eli):
        if eli not in self._acts:
            with closing(ro(self.root / "acts.sqlite")) as db:
                row = db.execute(
                    "SELECT eli, kind, title, entry, metadata FROM acts WHERE eli=?",
                    (eli,),
                ).fetchone()
            info = None
            if row:
                meta = json.loads(row["metadata"] or "{}")
                info = {
                    "eli": eli,
                    "kind": row["kind"],
                    "title": row["title"],
                    "entry": row["entry"],
                    "status": meta.get("status"),
                    "in_force": meta.get("in_force"),
                    "change_date": meta.get("change_date"),
                    "version": self.version(eli),
                    "relations": self.relations(eli),
                    "basis_of": self.basis_of(eli),
                }
            self._acts[eli] = info
        return self._acts[eli]

    def version(self, eli):
        path = self.root / "versions.sqlite"
        if not path.is_file():
            return None
        with closing(ro(path)) as db:
            row = db.execute(
                "SELECT category, explanation, notice, notice_published FROM versions WHERE eli=?",
                (eli,),
            ).fetchone()
        return dict(row) if row else None

    def relations(self, eli, per_kind=25):
        path = self.root / "relations.sqlite"
        if not path.is_file():
            return []
        marks = ",".join("?" * len(RELATIONS))
        with closing(ro(path)) as db:
            rows = db.execute(
                f"""SELECT e.rel, e.dst, e.art, e.event_date, n.title, n.published
                FROM edges e LEFT JOIN nodes n ON n.eli = e.dst
                WHERE e.src=? AND e.rel IN ({marks})
                ORDER BY e.rel, coalesce(e.event_date, n.published) DESC""",
                (eli, *RELATIONS),
            ).fetchall()
        seen, out = Counter(), []
        for r in rows:
            seen[r["rel"]] += 1
            if seen[r["rel"]] <= per_kind:
                out.append(dict(r))
        return out

    def basis_of(self, eli, limit=80):
        """Acts that name this act as their legal basis, with the article (inbound
        "Podstawa prawna z art." edges): who implements which provision."""
        path = self.root / "relations.sqlite"
        if not path.is_file():
            return []
        with closing(ro(path)) as db:
            rows = db.execute(
                """SELECT e.src, e.art, n.title, n.status FROM edges e
                LEFT JOIN nodes n ON n.eli = e.src
                WHERE e.dst=? AND e.rel='Podstawa prawna z art.'
                ORDER BY e.src DESC LIMIT ?""",
                (eli, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def units(self, eli, label=None):
        units = self.texts.units(eli)
        stable = self.texts.stable(eli)
        rows = [
            {
                "fragment_id": u["id"],
                "unit_id": stable.get(u["id"]),
                "label": u["label"],
                "flags": [f for f in u["flags"] if f not in ("tentative",)],
                "text": u["norm"],
            }
            for u in units
        ]
        if label is None:
            return rows
        exact = [r for r in rows if r["label"] == label]
        if exact:
            return exact
        want = F.letters(label)
        return [r for r in rows if F.letters(r["label"]) == want]


# ------------------------------------------------------------------ packets


def section_text(run, occ, cache):
    """Lines of one occurrence from its report file, checked against the inventory."""
    if not occ.get("lines"):
        return {**occ, "text": None, "check": "structured record (no line range)"}
    key = (occ["tree"], occ["file"])
    if key not in cache:
        path = run.tree_root(occ["tree"]) / occ["file"]
        if not path.is_file():
            cache[key] = (None, "file missing")
        else:
            data = path.read_bytes()
            got = hashlib.sha256(data).hexdigest()
            cache[key] = (data.decode("utf-8").splitlines(), got)
    lines, got = cache[key]
    if lines is None:
        return {**occ, "text": None, "check": got}
    if got != occ["sha256"]:
        return {**occ, "text": None, "check": "checksum differs from the inventory"}
    a, b = occ["lines"]
    out = {**occ, "text": "\n".join(lines[a - 1 : b]), "check": "ok"}
    if lines[a - 1].lstrip().startswith("|"):
        out["context"] = table_context(lines, a)
    return out


def table_context(lines, a, limit=30):
    """For a table row: the nearest heading above, its introduction and the table header
    (column names), so a single row can be read without opening the report."""
    start = a - 1
    while start > 0 and lines[start - 1].lstrip().startswith("|"):
        start -= 1
    header = lines[start : min(start + 2, a - 1)]
    head = start - 1
    while head >= 0 and not lines[head].startswith("#"):
        head -= 1
    intro = (
        lines[max(head, start - limit) : start]
        if head >= 0
        else lines[max(0, start - limit) : start]
    )
    return "\n".join([*intro, *header]).strip()


def sections_of(run, row, cache):
    """Occurrence texts of a candidate, the private tree first, identical texts once."""
    order = sorted(
        row["occurrences"], key=lambda o: (o["tree"] != "private", o["file"])
    )
    out, seen = [], set()
    for occ in order:
        got = section_text(run, occ, cache)
        if got["text"] is not None:
            sig = (occ["file"], got["text"])
            if sig in seen:  # same text in both trees (file checksums may differ)
                continue
            seen.add(sig)
        elif any(o["file"] == occ["file"] and o["text"] is not None for o in out):
            continue
        out.append(got)
    return out


def act_block(view, eli, provisions):
    info = view.act(eli)
    if info is None:
        return {"eli": eli, "in_release": False, "note": "act not in release"}
    block = {**info, "in_release": True, "provisions": []}
    labels = [p for p in provisions if p.get("label")]
    for p in labels:
        units = view.units(eli, p["label"])
        block["provisions"].append({**p, "units": units, "found": bool(units)})
    if not labels:
        units = view.units(eli)
        size = sum(len(u["text"]) for u in units)
        if size <= FULL_TEXT_LIMIT:
            block["full_text"] = units
        else:
            block["opening"] = units[:1]
            block["labels"] = [u["label"] for u in units]
    return block


def units_of_family(scope, register):
    """Units of work: duplicate groups and aggregates with their sub-items together."""
    keys = [r["candidate_key"] for r in scope]
    inscope = set(keys)
    parent = {k: k for k in keys}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def union(a, b):
        if a in inscope and b in inscope:
            parent[find(a)] = find(b)

    groups = defaultdict(list)
    for r in scope:
        if r.get("duplicate_group"):
            groups[r["duplicate_group"]].append(r["candidate_key"])
        if r.get("parent_key"):
            union(r["candidate_key"], r["parent_key"])
    for members in groups.values():
        for m in members[1:]:
            union(m, members[0])
    fams = defaultdict(list)
    for k in keys:
        fams[find(k)].append(k)
    rank = {s: i for i, s in enumerate((*F.ORDER, "D10", "D11"))}
    out = []
    for members in fams.values():
        home = min(members, key=lambda k: rank.get(register[k]["series"], 99))
        out.append((register[home]["series"], members))
    return out


def plan_batches(scope, register, size=BATCH_SIZE, existing=()):
    """[(batch name, [keys])], per series, about `size` candidates, families unsplit."""
    by_series = defaultdict(list)
    for series, members in units_of_family(scope, register):
        by_series[series].append(members)
    taken = Counter()
    for name in existing:
        m = re.fullmatch(r"(.+)-(\d+)", name)
        if m:
            taken[m[1]] = max(taken[m[1]], int(m[2]))
    out = []
    for series in sorted(by_series, key=lambda s: (s not in F.ORDER, s)):
        fams = sorted(
            by_series[series],
            key=lambda m: F.natural(register[m[0]]["local_key"]),
        )
        total = sum(len(m) for m in fams)
        k = max(1, math.ceil(total / size))
        target = total / k
        batch, count, n = [], 0, taken[series]
        for members in fams:
            if batch and count + len(members) > target + 2:
                n += 1
                out.append((f"{series}-{n:02d}", batch))
                batch, count = [], 0
            batch += members
            count += len(members)
        if batch:
            n += 1
            out.append((f"{series}-{n:02d}", batch))
    return out


def packet_markdown(c):
    """Human-readable packet of one candidate (private)."""
    row = c["register"]
    out = [
        f"# {c['ref']} · {c['candidate_key']}",
        "",
        "PRYWATNE. Materiał roboczy redakcji P03; nie kopiuj go do rekordu ani raportu.",
        "",
        f"- publiczny ID (losowy): `{c['public_id']}`",
        f"- seria / rodzaj: {row['series']} / {row['kind']}"
        + (f" (podpozycja {row['parent_key']})" if row.get("parent_key") else ""),
        f"- materiał orzeczniczy: {row['court_material']}"
        + (
            " · REKORD WYŁĄCZNIE W SERII editorial, bez source_ref"
            if c["court_touched"]
            else ""
        ),
        f"- dowód w źródle: {row['evidence_type']} · status źródła: {row['source_status']}"
        + (
            f" · kwalifikatory: {', '.join(row['qualifiers'])}"
            if row["qualifiers"]
            else ""
        ),
        (
            "- AKT NIEUSTALONY w rejestrze: ustal go z tekstu źródłowego (polecenie unit)"
            if c.get("act_unresolved")
            else "- akt ustalony w rejestrze"
        ),
        f"- grupa duplikatów: {row.get('duplicate_group') or 'brak'}"
        + (f" ({', '.join(c['family_refs'])})" if c["family_refs"] else ""),
        f"- source_revision: `{c['source_revision']}` · law_as_of: {c['law_as_of']}",
        "",
        "## Tekst źródłowy (raport)",
        "",
    ]
    for s in c["sections"]:
        lines = "-".join(str(x) for x in s["lines"]) if s.get("lines") else "—"
        out.append(
            f"### {s['tree']} · {s['file']}:{lines} · {s['kind']} · {s['check']}"
        )
        out.append("")
        if s.get("context"):
            out += [
                "Kontekst tabeli (nagłówek sekcji i kolumny):",
                "",
                "```text",
                s["context"],
                "```",
                "",
            ]
        if s["text"] is not None:
            out += ["```text", s["text"], "```", ""]
    for s in c.get("parent_sections", []):
        lines = "-".join(str(x) for x in s["lines"]) if s.get("lines") else "—"
        out.append(f"### pozycja nadrzędna · {s['file']}:{lines} · {s['check']}")
        if s["text"] is not None:
            out += ["", "```text", s["text"], "```", ""]
    out += ["## Akty w wydaniu", ""]
    for a in c["acts"]:
        if not a["in_release"]:
            out += [f"### {a['eli']} · BRAK W WYDANIU", ""]
            continue
        v = a.get("version") or {}
        out += [
            f"### {a['eli']} · {a['title']}",
            "",
            f"- rodzaj {a['kind']}, wejście w życie {a['entry']}, {a.get('in_force')}, status ELI: {a.get('status')}",
            f"- kategoria wersji: {v.get('category')} · {v.get('explanation') or ''}",
        ]
        for r in a["relations"]:
            when = r.get("event_date") or r.get("published") or ""
            out.append(
                f"  - {r['rel']}: {r['dst']} {when} {r.get('art') or ''} {r.get('title') or ''}".rstrip()
            )
        if a.get("basis_of"):
            out.append("- akty wykonawcze wskazujące ten akt jako podstawę (art.):")
            for r in a["basis_of"]:
                out.append(
                    f"  - {r['src']} {r.get('art') or ''} [{r.get('status') or ''}] {(r.get('title') or '')[:120]}"
                )
        out.append("")
        for p in a["provisions"]:
            out.append(
                f"#### {p.get('provision') or p['label']} ({len(p['units'])} jedn.)"
            )
            if not p["units"]:
                out.append(
                    "Nie znaleziono jednostki o tej etykiecie; użyj polecenia unit."
                )
            for u in p["units"]:
                out += [
                    "",
                    f"`{u['label']}` · unit_id `{u['unit_id']}` · fragment `{u['fragment_id']}`"
                    + (f" · FLAGI: {', '.join(u['flags'])}" if u["flags"] else ""),
                    "",
                    "```text",
                    u["text"],
                    "```",
                ]
            out.append("")
        if a.get("full_text"):
            out.append("#### Pełny tekst (akt bez wskazanego przepisu)")
            for u in a["full_text"]:
                out += [
                    "",
                    f"`{u['label']}` · unit_id `{u['unit_id']}`"
                    + (f" · FLAGI: {', '.join(u['flags'])}" if u["flags"] else ""),
                    "",
                    "```text",
                    u["text"],
                    "```",
                ]
            out.append("")
        if a.get("labels"):
            out += ["#### Początek aktu", ""]
            for u in a["opening"]:
                out += ["```text", u["text"], "```", ""]
            out.append("Etykiety jednostek: " + ", ".join(a["labels"][:400]))
            out.append("")
    out += [
        "## Szablon (wypełnij od podstaw)",
        "",
        "```json",
        json.dumps(c["template"], ensure_ascii=False, indent=1),
        "```",
        "",
    ]
    return "\n".join(out)


def template(c, view):
    """Skeleton record with the fields the editor must write from scratch left empty."""
    row = c["register"]
    acts = [a for a in c["acts"] if a["in_release"]]
    main = acts[0] if acts else None
    prov = [
        {
            "eli": a["eli"],
            "provision": p.get("provision"),
            "label": p.get("label"),
            "unit_ids": [u["unit_id"] for u in p["units"] if u["unit_id"]][:1],
        }
        for a in acts
        for p in a["provisions"]
    ] or [
        {"eli": a["eli"], "provision": None, "label": None, "unit_ids": []}
        for a in acts[:1]
    ]
    editorial = c["court_touched"]
    ref = None if editorial else row["ref"]
    return {
        "id": c["public_id"],
        "series": pf.EDITORIAL if editorial else row["series"],
        "also_in": [],
        "source_ref": ref,
        "source_refs": [ref] if ref else [],
        "editorial_class": "law_reproducible | interpretation_hypothesis",
        "discovery_method": "case_law_analysis" if editorial else "…",
        "title": "",
        "claim": "",
        "detail": "",
        "consequence": "",
        "counter_argument": "",
        "alternative_readings": [],
        "how_to_verify": "",
        "eli": main["eli"] if main else None,
        "act_title": main["title"] if main else None,
        "provision": prov[0]["provision"] if prov else None,
        "label": prov[0]["label"] if prov else None,
        "unit_id": (prov[0]["unit_ids"] or [None])[0] if prov else None,
        "fragment_id": None,
        "unit_candidates": [],
        "provisions": prov,
        "acts_checked": [
            {
                "eli": a["eli"],
                "wording": wording_note(a, view.as_of),
                "version_category": (a.get("version") or {}).get("category"),
            }
            for a in acts
        ],
        "quotes": [],
        "quote_match": "no_quote",
        "version_category": ((main or {}).get("version") or {}).get("category"),
        "sources": [
            {
                "label": f"ELI {a['eli']}",
                "url": f"https://eli.gov.pl/eli/{a['eli']}/ogl",
            }
            for a in acts
        ],
        "dates": {
            "reported": [],
            "analysed": now_day(),
            "law_as_of": view.as_of,
            "about": [],
        },
        "verification_type": "…",
        "evidence": [],
        "caveats": [],
        "qualifiers": [],
        "status": "…",
        "source_revision": c["source_revision"],
    }


def wording_note(act, as_of):
    """Neutral description of the wording an editor checks (consolidated text, category)."""
    notices = [r for r in act["relations"] if r["rel"] == "Inf. o tekście jednolitym"]
    v = act.get("version") or {}
    parts = []
    if notices:
        n = notices[0]
        parts.append(
            f"tekst jednolity {n['dst']}"
            + (
                f" ({n.get('event_date') or n.get('published')})"
                if (n.get("event_date") or n.get("published"))
                else ""
            )
        )
    else:
        parts.append("tekst w wydaniu (bez obwieszczenia o tekście jednolitym)")
    if v.get("category"):
        parts.append(f"kategoria wersji {v['category']}")
    parts.append(f"stan wydania aktów {as_of}")
    return "; ".join(parts)


def make_packets(run, release, size=BATCH_SIZE, series=None, only=None, batch=None):
    run = run if isinstance(run, Run) else Run(run)
    view = ReleaseView(release)
    existing = run.packet_batches()
    in_packets = {k for b in existing.values() for k in b["keys"]}
    decided = {
        k
        for k, ds in run.decisions().items()
        if any(d["decision"] in FINAL for _, d in ds)
    }
    scope = run.scope()
    if series:
        scope = [r for r in scope if r["series"] in series]
    if only:
        unknown = sorted(set(only) - {r["candidate_key"] for r in run.scope()})
        if unknown:
            raise EditorialError(f"not in the editorial scope: {unknown[:5]}")
        scope = [r for r in scope if r["candidate_key"] in set(only)]
    skipped = {
        "in_packets": sum(1 for r in scope if r["candidate_key"] in in_packets),
        "decided": sum(1 for r in scope if r["candidate_key"] in decided),
    }
    scope = [
        r
        for r in scope
        if r["candidate_key"] not in in_packets and r["candidate_key"] not in decided
    ]
    if batch:
        if batch in existing:
            raise EditorialError(f"packet batch {batch} exists")
        plan = [(batch, [r["candidate_key"] for r in scope])] if scope else []
    else:
        plan = plan_batches(scope, run.register, size, existing)
    ids = run.assign_ids([k for _, keys in plan for k in keys])
    revision = run.source_revision()
    cache, written = {}, []
    for name, keys in plan:
        folder = run.packets / name
        if folder.exists():
            raise EditorialError(f"{folder} exists")
        folder.mkdir(parents=True)
        cands = []
        for i, key in enumerate(keys, 1):
            row = run.register[key]
            fam = [
                run.register[k]["ref"]
                for k in keys
                if k != key
                and (
                    (
                        row.get("duplicate_group")
                        and run.register[k].get("duplicate_group")
                        == row["duplicate_group"]
                    )
                    or run.register[k].get("parent_key") == key
                    or row.get("parent_key") == k
                )
            ]
            by_eli = defaultdict(list)
            for p in row["provisions"]:
                if p.get("eli"):
                    by_eli[p["eli"]].append(p)
            for e in row.get("elis") or []:
                if e:
                    by_eli.setdefault(e, [])
            c = {
                "n": i,
                "candidate_key": key,
                "public_id": ids[key],
                "ref": row["ref"],
                "court_touched": court_touched(row),
                "family_refs": fam,
                "source_revision": revision,
                "law_as_of": view.as_of,
                "register": row,
                "sections": sections_of(run, row, cache),
                "acts": [act_block(view, e, ps) for e, ps in by_eli.items()],
                "act_unresolved": not by_eli,
            }
            if row.get("parent_key") and row["parent_key"] in run.register:
                c["parent_sections"] = [
                    s
                    for s in sections_of(run, run.register[row["parent_key"]], cache)
                    if s["kind"] == "item"
                ][:1]
            c["template"] = template(c, view)
            cands.append(c)
            slug = re.sub(r"[^A-Za-z0-9]+", "-", row["ref"]).strip("-")
            (folder / f"{i:02d}-{slug}.md").write_text(
                packet_markdown(c), encoding="utf-8"
            )
        write_json(folder / "candidates.json", cands)
        index = {
            "batch": name,
            "tool": VERSION,
            "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "release": view.root.name,
            "law_as_of": view.as_of,
            "keys": keys,
            "refs": [run.register[k]["ref"] for k in keys],
            "court_touched": [k for k in keys if court_touched(run.register[k])],
            "acts_missing": sorted(
                {a["eli"] for c in cands for a in c["acts"] if not a["in_release"]}
            ),
            "act_unresolved": [
                c["candidate_key"] for c in cands if c["act_unresolved"]
            ],
        }
        write_json(folder / "index.json", index)
        written.append(index)
    all_batches = run.packet_batches()
    write_batch_index(run, all_batches)
    return {
        "written": [
            {
                "batch": b["batch"],
                "candidates": len(b["keys"]),
                "court_touched": len(b["court_touched"]),
                "acts_missing": len(b["acts_missing"]),
            }
            for b in written
        ],
        "skipped": skipped,
        "batches_total": len(all_batches),
    }


def write_batch_index(run, batches):
    decided = run.decisions()
    lines = [
        "# Partie redakcyjne P03 (prywatne)",
        "",
        "| partia | kandydaci | z materiałem sądowym | brak aktu w wydaniu | decyzje |",
        "|---|---|---|---|---|",
    ]
    for name, b in sorted(batches.items()):
        done = sum(1 for k in b["keys"] if k in decided)
        lines.append(
            f"| {name} | {len(b['keys'])} | {len(b['court_touched'])} | {len(b['acts_missing'])} | {done} |"
        )
    lines.append("")
    (run.packets / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(
        run.packets / "index.json",
        {
            n: {"candidates": len(b["keys"]), "keys": b["keys"]}
            for n, b in sorted(batches.items())
        },
    )


# ------------------------------------------------------------------ validation


def words(text):
    return re.findall(r"\w+", F.fold(F.normalize(text or "")))


def shingles(tokens, n):
    return {" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


class Material:
    """Private comparison material of a batch: report sections and act texts."""

    def __init__(self, view):
        self.view = view
        self._act = {}

    def act_text(self, eli):
        if eli not in self._act:
            if eli in self.view.texts.titles:
                body = " ".join(u["norm"] for u in self.view.texts.units(eli))
                body += " " + (self.view.texts.titles.get(eli) or "")
            else:
                body = ""
            self._act[eli] = (F.fold(body), words(body))
        return self._act[eli]


def leak_problems(rec, cand, material):
    """Copied report prose, case dates, amounts and names in a record: (errors, warnings)."""
    errors, warnings = [], []
    rid = rec["id"]
    section = " ".join(
        s["text"]
        for s in cand["sections"] + cand.get("parent_sections", [])
        if s.get("text")
    )
    if not section:
        return errors, warnings
    sec_words = words(section)
    act_folded = ""
    act_words = []
    for e in pf.record_elis(rec):
        f, w = material.act_text(e)
        act_folded += " " + f
        act_words += w + ["\x00"]
    prose = " ".join(t for _, t in pf._prose(rec))
    # Quoted spans are verified against the acts separately; a separator keeps phrases
    # from running across a quote boundary.
    tokens = []
    for part in pf.SPANS.split(prose):
        if part:
            tokens += words(part) + ["\x00"]
    touched = cand["court_touched"]
    titles = set()
    for e in pf.record_elis(rec):
        titles |= set(words(material.view.texts.titles.get(e) or ""))
    # Citations and act names repeat by necessity ("art. 18 ust. 1 ustawy o ..."): a
    # shared phrase counts only with three content words outside them.
    fatal_n = COPY_FATAL_COURT if touched else COPY_FATAL
    for n, fatal in ((fatal_n, True), (COPY_WARN, False)):
        copied = shingles(tokens, n) & shingles(sec_words, n)
        copied -= shingles(act_words, n)
        copied = {
            c
            for c in copied
            if sum(
                1
                for t in c.split()
                if len(t) > 3
                and not t.isdigit()
                and t not in CITATION
                and t not in titles
            )
            >= 3
        }
        if copied:
            sample = "; ".join(f"«{c}»" for c in sorted(copied)[:3])
            msg = (
                f"{rid}: {len(copied)} phrase(s) of {n} words as in the report ({sample}): "
                "write from scratch; statutory wording only as a verified quote"
            )
            (errors if fatal else warnings).append(msg)
            break
    sec_folded = F.fold(F.normalize(section))
    for m in CASE_NUMBERS.finditer(prose):
        tok = F.fold(F.normalize(m.group()))
        if tok in sec_folded and tok not in act_folded:
            msg = f"{rid}: date or amount from the report, not from the act text («{m.group()}»)"
            (errors if touched else warnings).append(msg)
    if touched:
        names = set(
            re.findall(r"(?<![.!?]\s)(?<!^)\b([A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{3,})", prose)
        )
        for name in sorted(names):
            low = F.fold(name)
            if re.search(rf"\b{re.escape(low)}", sec_folded) and not re.search(
                rf"\b{re.escape(low)}", act_folded
            ):
                warnings.append(
                    f"{rid}: capitalised word from the report not in the act text («{name}»): "
                    "check it is not a name, place or institution of the case"
                )
    return errors, warnings


def check_decision(d, keys, ids, register):
    out = []
    key = d.get("candidate_key") if isinstance(d, dict) else None
    where = key or "?"
    if not isinstance(d, dict):
        return ["decision: expected an object"]
    extra = sorted(set(d) - DECISION_FIELDS)
    missing = sorted(DECISION_FIELDS - set(d))
    if extra or missing:
        out.append(
            f"{where}: decision fields outside the set {extra} or missing {missing}"
        )
        return out
    if key not in keys:
        out.append(f"{where}: not a candidate of this batch")
    kind = d["decision"]
    if kind not in DECISIONS:
        return out + [f"{where}: decision {kind!r} unknown"]
    if d["current_wording"] not in WORDING:
        out.append(f"{where}: current_wording must be one of {', '.join(WORDING)}")
    if d["amending_eli"] is not None and not pf.ELI.fullmatch(str(d["amending_eli"])):
        out.append(f"{where}: amending_eli must be an ELI address or null")
    if kind == "public":
        if d["editorial_class"] not in (1, 2):
            out.append(f"{where}: public needs editorial_class 1 or 2")
        if d["record_id"] != ids.get(key):
            out.append(f"{where}: record_id must be the packet's public ID")
        if d["reason_code"] is not None or d["merged_into"] is not None:
            out.append(f"{where}: public takes no reason_code or merged_into")
        if d["current_wording"] in ("defect_fixed", "act_not_in_release"):
            out.append(
                f"{where}: public record with current_wording {d['current_wording']}"
            )
    else:
        if d["record_id"] is not None:
            out.append(f"{where}: only public decisions carry a record_id")
        if d["reason_code"] not in REASONS[kind]:
            out.append(
                f"{where}: {kind} needs reason_code from {', '.join(REASONS[kind])}"
            )
        if not isinstance(d["reason"], str) or len(d["reason"].strip()) < 10:
            out.append(f"{where}: {kind} needs a reason (private, a sentence)")
        want = 3 if kind == "private_review" else None
        if d["editorial_class"] != want:
            out.append(f"{where}: {kind} takes editorial_class {want}")
        if kind == "merged":
            if d["merged_into"] not in register or d["merged_into"] == key:
                out.append(f"{where}: merged_into must name another candidate key")
        elif d["merged_into"] is not None:
            out.append(f"{where}: only merged decisions carry merged_into")
        if (
            kind == "rejected"
            and d["reason_code"] == "fixed_in_current_wording"
            and d["current_wording"] != "defect_fixed"
        ):
            out.append(
                f"{where}: fixed_in_current_wording needs current_wording defect_fixed"
            )
    return out


def validate(run, release, batch, view=None, write=True):
    """Check one batch of editor output. Returns the report; writes validation.json
    unless write is False (the publish path reads the review directory only)."""
    run = run if isinstance(run, Run) else Run(run)
    view = view or ReleaseView(release)
    packet = run.packets / batch
    folder = run.batches / batch
    index = json.loads((packet / "index.json").read_text(encoding="utf-8"))
    cands = {
        c["candidate_key"]: c
        for c in json.loads((packet / "candidates.json").read_text(encoding="utf-8"))
    }
    keys = list(index["keys"])
    ids = run.id_map()
    errors, warnings = [], []
    rec_path, dec_path = folder / "records.jsonl", folder / "decisions.jsonl"
    if not dec_path.is_file():
        raise EditorialError(f"{dec_path} missing")
    decisions = read_jsonl(dec_path)
    records = read_jsonl(rec_path) if rec_path.is_file() else []
    by_key = defaultdict(list)
    for d in decisions:
        errors += check_decision(d, set(keys), ids, run.register)
        if isinstance(d, dict) and d.get("candidate_key"):
            by_key[d["candidate_key"]].append(d)
    for k in keys:
        if len(by_key.get(k, [])) != 1:
            errors.append(
                f"{k} ({run.register[k]['ref']}): {len(by_key.get(k, []))} decisions, exactly one required"
            )
    public = {
        d["record_id"]: d
        for d in decisions
        if isinstance(d, dict) and d.get("decision") == "public" and d.get("record_id")
    }
    seen = set()
    material = Material(view)
    other = run.decisions()
    for rec in records:
        rid = rec.get("id") if isinstance(rec, dict) else None
        problems = pf.check_internal(rec)
        if problems:
            errors += problems
            continue
        if rid in seen:
            errors.append(f"{rid}: record twice")
            continue
        seen.add(rid)
        d = public.get(rid)
        if d is None:
            errors.append(f"{rid}: record without a public decision in this batch")
            continue
        cand = cands[d["candidate_key"]]
        row = run.register[d["candidate_key"]]
        if CLASS_OF.get(d["editorial_class"]) != rec["editorial_class"]:
            errors.append(f"{rid}: editorial_class differs from the decision")
        if cand["court_touched"] and rec["series"] != pf.EDITORIAL:
            errors.append(
                f"{rid}: candidate touches case material: series editorial, no source reference"
            )
        if not cand["court_touched"]:
            if rec["series"] not in (row["series"], pf.EDITORIAL):
                errors.append(f"{rid}: series must be {row['series']} or editorial")
            allowed = {row["ref"], *row.get("refs", [])}
            for ref in [rec["source_ref"], *rec["source_refs"]]:
                if ref is not None and ref not in allowed:
                    errors.append(
                        f"{rid}: source reference {ref!r} is not this candidate's"
                    )
        if rec["source_revision"] != cand["source_revision"]:
            errors.append(f"{rid}: source_revision must be {cand['source_revision']}")
        if rec["dates"]["law_as_of"] != view.as_of:
            errors.append(
                f"{rid}: dates.law_as_of must be the release date {view.as_of}"
            )
        for a in rec["acts_checked"]:
            v = view.version(a["eli"]) if a["eli"] in view.texts.titles else None
            if v and a["version_category"] != v["category"]:
                errors.append(
                    f"{rid}: acts_checked {a['eli']} version_category is {v['category']}"
                )
        e2, w2 = leak_problems(rec, cand, material)
        errors += e2
        warnings += w2
    errors += pf.verify_text(
        [r for r in records if not pf.check_internal(r)], view.texts
    )
    for rid, d in public.items():
        if rid not in seen:
            errors.append(f"{d['candidate_key']}: public decision without its record")
    for d in decisions:
        if not isinstance(d, dict) or d.get("decision") != "merged":
            continue
        target = d.get("merged_into")
        here = by_key.get(target)
        there = [x for b, x in other.get(target, []) if b != batch]
        if here:
            if here[0].get("decision") != "public":
                errors.append(f"{d['candidate_key']}: merge target is not public")
        elif there:
            if not any(x.get("decision") == "public" for x in there):
                errors.append(f"{d['candidate_key']}: merge target is not public")
        else:
            warnings.append(f"{d['candidate_key']}: merge target not decided yet")
    counts = Counter(d.get("decision") for d in decisions if isinstance(d, dict))
    classes = Counter(
        d.get("editorial_class")
        for d in decisions
        if isinstance(d, dict) and d.get("decision") in ("public", "private_review")
    )
    report = {
        "batch": batch,
        "tool": VERSION,
        "rules_version": pf.INTERNAL_RULES,
        "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "ok" if not errors else "failed",
        "candidates": len(keys),
        "decisions": dict(counts),
        "classes": {str(k): v for k, v in sorted(classes.items(), key=str)},
        "records": len(records),
        "errors": errors,
        "warnings": warnings,
        "files": {
            "records.jsonl": sha_file(rec_path) if rec_path.is_file() else None,
            "decisions.jsonl": sha_file(dec_path),
        },
    }
    if write:
        write_json(folder / "validation.json", report)
    return report


# ------------------------------------------------------------------ assemble


def collect(run, release, batches=None, write=False):
    """Validated batches merged in memory: records (internal rules 2, series order), the
    private register rows, validation reports and failed batches. batches limits the
    work to named batch directories (others may still be drafted); nothing is written
    under the run unless write is True (validation.json of each batch)."""
    run = run if isinstance(run, Run) else Run(run)
    view = ReleaseView(release)
    folders = sorted(
        p for p in run.batches.glob("*") if (p / "decisions.jsonl").is_file()
    )
    if batches is not None:
        missing = sorted(set(batches) - {p.name for p in folders})
        if missing:
            raise EditorialError(f"no such batch with decisions: {', '.join(missing)}")
        folders = [p for p in folders if p.name in set(batches)]
    reports, records, decisions = [], [], []
    for folder in folders:
        rep = validate(run, release, folder.name, view, write=write)
        reports.append(rep)
        if rep["status"] != "ok":
            continue
        records += (
            read_jsonl(folder / "records.jsonl")
            if (folder / "records.jsonl").is_file()
            else []
        )
        for d in read_jsonl(folder / "decisions.jsonl"):
            decisions.append({**d, "batch": folder.name})
    failed = [r["batch"] for r in reports if r["status"] != "ok"]
    dup = [
        k for k, n in Counter(d["candidate_key"] for d in decisions).items() if n > 1
    ]
    if dup:
        raise EditorialError(f"candidates decided in more than one batch: {dup[:5]}")
    problems = [p for r in records for p in pf.check_internal(r)] + pf.verify_text(
        records, view.texts
    )
    if problems:
        raise EditorialError("assembled records: " + "; ".join(problems[:10]))
    order = {s: i for i, s in enumerate(pf.SERIES)}
    records.sort(key=lambda r: (order[r["series"]], r["id"]))
    register = []
    for d in decisions:
        row = run.register[d["candidate_key"]]
        register.append(
            {
                **d,
                "series": row["series"],
                "ref": row["ref"],
                "court_touched": court_touched(row),
                "duplicate_group": row.get("duplicate_group"),
            }
        )
    return {
        "records": records,
        "register": register,
        "reports": reports,
        "failed": failed,
        "counts": series_counts(run, register),
    }


def to_public(records, source_checked=None):
    """(public records, private fields) of internal records (pf.to_public each); every
    result is checked under the public rules. source_checked defaults to today: collect
    has just re-checked every record against the acts release."""
    source_checked = source_checked or now_day()
    public, private = [], []
    for rec in records:
        pub, priv = pf.to_public(rec, source_checked)
        public.append(pub)
        private.append(priv)
    problems = [p for r in public for p in pf.check_record(r)]
    if problems:
        raise EditorialError("public records: " + "; ".join(problems[:10]))
    return public, private


def assemble(run, release, source_checked=None):
    run = run if isinstance(run, Run) else Run(run)
    got = collect(run, release, write=True)
    internal, register, failed = got["records"], got["register"], got["failed"]
    records, private_fields = to_public(internal, source_checked)
    private = [r for r in register if r["decision"] == "private_review"]
    out = run.review
    write_jsonl(out / "records.jsonl", records)
    write_jsonl(out / "records.private.jsonl", private_fields)
    write_jsonl(out / "decisions.jsonl", register)
    write_jsonl(out / "private_review.jsonl", private)
    counts = got["counts"]
    write_json(out / "counts.json", {"batches_failed": failed, "series": counts})
    (out / "counts.md").write_text(counts_markdown(counts, failed), encoding="utf-8")
    return {
        "records": len(records),
        "decisions": len(register),
        "private_review": len(private),
        "batches_ok": len(got["reports"]) - len(failed),
        "batches_failed": failed,
        "series": counts,
    }


def series_counts(run, register):
    decided = {d["candidate_key"]: d for d in register}
    out = {}
    for row in run.scope():
        s = out.setdefault(
            row["series"],
            {
                "scope": 0,
                "accepted": 0,
                "re_authored": 0,
                "merged": 0,
                "private_review": 0,
                "rejected": 0,
                "pending": 0,
                "undecided": 0,
            },
        )
        s["scope"] += 1
        d = decided.get(row["candidate_key"])
        if d is None:
            s["undecided"] += 1
        elif d["decision"] == "public":
            s["re_authored" if court_touched(row) else "accepted"] += 1
        else:
            s[d["decision"]] += 1
    return out


def counts_markdown(counts, failed):
    cols = (
        "scope",
        "accepted",
        "re_authored",
        "merged",
        "private_review",
        "rejected",
        "pending",
        "undecided",
    )
    lines = [
        "# Redakcja P03: liczniki per seria (prywatne)",
        "",
        (
            "accepted = rekord publiczny pozycji bez materiału sprawy; re_authored = "
            "rekord publiczny napisany od nowa dla pozycji z materiałem sprawy (seria "
            "editorial)."
        ),
        "",
        "| seria | " + " | ".join(cols) + " |",
        "|---|" + "---|" * len(cols),
    ]
    total = Counter()
    for s, c in counts.items():
        lines.append(f"| {s} | " + " | ".join(str(c[k]) for k in cols) + " |")
        total.update(c)
    lines.append("| razem | " + " | ".join(str(total[k]) for k in cols) + " |")
    if failed:
        lines += ["", "Partie z błędami walidacji (pominięte): " + ", ".join(failed)]
    return "\n".join(lines) + "\n"


def draft_approvals(run, release, by, at=None):
    """Approval draft for the assembled records: agent_editorial, never a human type."""
    run = run if isinstance(run, Run) else Run(run)
    out = run.review / "approvals.draft.json"
    if out.exists():
        raise EditorialError(f"{out} exists")
    data = pf.draft_approvals(
        run.review / "records.jsonl", release, "agent_editorial", by, at
    )
    write_json(out, data)
    return {
        "output": str(out),
        "approved": len(data["approved"]),
        "review_type": "agent_editorial",
    }


# ------------------------------------------------------------------ lookups for editors


def show_units(release, eli, label=None, grep=None):
    view = ReleaseView(release)
    info = view.act(eli)
    if info is None:
        return {"eli": eli, "in_release": False}
    units = view.units(eli, label)
    if grep:
        needle = F.fold(F.normalize(grep))
        units = [u for u in units if needle in F.fold(u["text"])]
    return {"act": info, "units": units}


def units_text(result):
    """Plain text of show_units for reading in a terminal."""
    if not result.get("act"):
        return f"{result['eli']}: act not in release"
    a = result["act"]
    v = a.get("version") or {}
    lines = [
        (
            f"{a['eli']} · {a['title']} · {a['kind']} · {a.get('in_force')} · "
            f"kategoria wersji {v.get('category')}"
        ),
    ]
    for r in a["relations"]:
        if r["rel"] in ("Inf. o tekście jednolitym", "Orzeczenie TK"):
            when = r.get("event_date") or r.get("published") or ""
            lines.append(f"  {r['rel']}: {r['dst']} {when}")
    lines.append(f"  jednostek: {len(result['units'])}")
    for u in result["units"]:
        lines += [
            "",
            f"[{u['label']}] unit_id {u['unit_id']} · fragment {u['fragment_id']}"
            + (f" · FLAGI: {', '.join(u['flags'])}" if u["flags"] else ""),
            u["text"],
        ]
    return "\n".join(lines)


def check_quote(release, elis, text):
    texts = pf.ActTexts(release)
    level, hits = texts.find(text, [e for e in elis if e in texts.titles])
    stable = {}
    for e in elis:
        if e in texts.titles:
            stable.update(texts.stable(e))
    return {
        "match": level,
        "missing_acts": [e for e in elis if e not in texts.titles],
        "units": [{"fragment_id": h, "unit_id": stable.get(h)} for h in hits],
    }


# ------------------------------------------------------------------ CLI


def main(argv=None):
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("packets", help="write work packets for undecided candidates")
    k.add_argument("--run", type=Path, required=True)
    k.add_argument("--release", type=Path, required=True)
    k.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    k.add_argument("--series", nargs="*")
    k.add_argument("--only", nargs="*", help="candidate keys")
    k.add_argument("--batch", help="one named batch for --only keys (e.g. pilot)")
    u = sub.add_parser("unit", help="current units of an act (read-only)")
    u.add_argument("--release", type=Path, required=True)
    u.add_argument("--eli", required=True)
    u.add_argument("--label")
    u.add_argument("--grep")
    u.add_argument("--json", action="store_true")
    q = sub.add_parser("quote", help="is TEXT verbatim in these acts?")
    q.add_argument("--release", type=Path, required=True)
    q.add_argument("--eli", action="append", required=True)
    q.add_argument("text")
    v = sub.add_parser("validate", help="check one batch of editor output")
    v.add_argument("--run", type=Path, required=True)
    v.add_argument("--release", type=Path, required=True)
    v.add_argument("--batch", required=True)
    a = sub.add_parser("assemble", help="merge validated batches")
    a.add_argument("--run", type=Path, required=True)
    a.add_argument("--release", type=Path, required=True)
    d = sub.add_parser("draft-approvals", help="approval draft, agent_editorial only")
    d.add_argument("--run", type=Path, required=True)
    d.add_argument("--release", type=Path, required=True)
    d.add_argument("--by", required=True)
    d.add_argument("--at")
    args = p.parse_args(argv)
    code = 0
    try:
        if args.cmd == "packets":
            if args.batch and not args.only:
                raise EditorialError("--batch needs --only")
            result = make_packets(
                args.run,
                args.release,
                args.batch_size,
                args.series,
                args.only,
                args.batch,
            )
        elif args.cmd == "unit":
            result = show_units(args.release, args.eli, args.label, args.grep)
            if not args.json:
                print(units_text(result))
                return 0 if result.get("act") else 1
        elif args.cmd == "quote":
            result = check_quote(args.release, args.eli, args.text)
            code = 0 if result["match"] else 1
        elif args.cmd == "validate":
            result = validate(args.run, args.release, args.batch)
            code = 0 if result["status"] == "ok" else 1
        elif args.cmd == "assemble":
            result = assemble(args.run, args.release)
            code = 0 if not result["batches_failed"] else 1
        else:
            result = draft_approvals(args.run, args.release, args.by, args.at)
    except (EditorialError, pf.PublicFindingsError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
