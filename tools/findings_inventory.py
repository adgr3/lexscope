"""P02: inventory of every findings candidate in two results trees (public snapshot and
newer private elaborations).

    python -m tools.findings_inventory --public PUBLIC_RESULTS \\
        --private PRIVATE_RESULTS --run 20261216 \\
        [--out-root data/candidates/cleanup] [--prior-findings F] [--prior-export-report R]

Only the prepared report files named in SELECTED are opened. Raw model requests and
responses (JSONL), bundles, worklists and the rest of a results tree are listed by name and
classified at file level, never read. Both trees are read-only. The register goes to
<out-root>/<run>/inventory/ (outside Git; it holds private material from the reports):

- manifest.json   tool version, run date, parameters, source pins and per-file SHA-256
- files.json      every file of both trees: selected (with reason and checksum) or not, why
- sections.jsonl  every heading of every selected file with its class and item counts
- register.jsonl  one row per candidate (schema in REGISTER_FIELDS and FINDINGS.md-style
                  notes in summary.md)
- summary.md      counters per series, public vs private changes, duplicates, omissions

Texts from the reports are data. Nothing here decides what is published; every candidate
gets a state (``pending`` with reason, or the source's own exclusion) for P03.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import findings as F

VERSION = "findings-inventory-1"
KEY_SALT = "p02-candidate-v1"

# Prepared report files, selected explicitly by name: (file, series, role).
SELECTED = (
    ("REPORT.md", "REPORT", "summary"),
    ("quote_check.md", "quote_check", "quote_check"),
    ("d1_triage.md", "D1", "report"),
    ("d2_stale_refs.md", "D2", "candidate_table"),
    ("d3_findings.md", "D3", "report"),
    ("d3_findings.json", "D3", "structured"),
    ("d3_date_audit.md", "D3", "corrections"),
    ("d4_findings.md", "D4", "report"),
    ("d5_findings.md", "D5", "report"),
    ("d5_findings.json", "D5", "structured"),
    ("d5_origin.md", "D5", "detector_hints"),
    ("d6_findings.md", "D6", "report"),
    ("d6_wave5_top.md", "D6", "model_hints"),
    ("d8_findings.md", "D8", "report"),
    ("d9_findings.md", "D9", "report"),
    ("d9_batch5_notes.md", "D9", "notes"),
    ("d10_findings.md", "D10", "report"),
    ("d11_findings.md", "D11", "report"),
    ("m1_isap_metadata.md", "M1", "report"),
)
SELECTED_NAMES = {name for name, _, _ in SELECTED}
SERIES_ORDER = (
    "D1",
    "D2",
    "D3",
    "D4",
    "D5",
    "D6",
    "D8",
    "D9",
    "D10",
    "D11",
    "M1",
    "quote_check",
    "REPORT",
)

# Files never opened, classified by name only.
NOT_SELECTED = (
    (
        r"\.jsonl(\.gz)?$",
        "surowe zlecenia lub odpowiedzi modeli albo detektorów (JSONL)",
    ),
    (r"_bundles(_v\d+)?/", "paczki zleceń do modelu (bundles)"),
    (r"^d6/", "surowe odpowiedzi modelu D6"),
    (r"^snap_vs_jev/", "badanie porównawcze modeli (skrypty i surowe wyniki)"),
    (r"worklist", "lista robocza"),
    (r"_unmatched\.json$", "pozostałości weryfikacji modelu (niedopasowane)"),
    (r"_seen\.json$|_missing\.txt$", "ewidencja przebiegu modelu"),
    (r"^d4_flags\.json$", "surowe flagi detektora D4"),
    (r"_stats\.md$", "statystyki fraz, bez pozycji"),
)

KINDS = {
    "finding": "pozycja liczona przez źródło jako usterka",
    "sub_finding": "osobna usterka w pozycji zbiorczej (D10/D11)",
    "observation": "obserwacja, źródło nie liczy jako wady",
    "weaker": "słabsze lub niezaliczone, bez numeru",
    "rejected": "odrzucone przez źródło",
    "gap": "luka lub postulat (brak regulacji), źródło nie liczy jako błędu tekstu",
    "text_source_error": "błąd tekstu ujednoliconego lub korpusu, nie prawa",
    "verdict_unclassified": "wiersz tabeli werdyktów bez rozpoznanego werdyktu",
    "lead": "wskazanie detektora lub modelu albo wiersz listy kandydatów, bez rozstrzygnięcia",
    "note_unmatched": "notatka z lektury bez dopasowanej pozycji",
    "summary_only": "pozycja znana tylko z zestawienia lub kontroli cytatów",
    "unrecognised": "element nierozpoznanej sekcji",
}
EVIDENCE = {
    "formal_date_test": "formalny test dat (Lean/ELI)",
    "metadata_check": "kontrola metadanych ELI/ISAP",
    "interpretation": "ocena analityczna po wskazaniu modelu",
    "court_derived": "wada opisana w orzeczeniu",
    "regulation_vs_statute": "porównanie rozporządzenia z ustawą",
    "quote_check": "tylko kontrola cytatu",
    "stale_reference_scan": "skan odesłań do uchylonych jednostek",
    "eu_reference_check": "odesłanie do aktu UE wobec CELLAR",
    "detector_hint": "wskazanie detektora bez lektury",
    "model_hint": "wskazanie modelu bez lektury",
}
SERIES_EVIDENCE = {
    "D1": "formal_date_test",
    "D2": "stale_reference_scan",
    "D3": "formal_date_test",
    "D4": "formal_date_test",
    "D4:status": "metadata_check",
    "D4:observation": "metadata_check",
    "D5": "formal_date_test",
    "D5:metadata": "metadata_check",
    "D6": "interpretation",
    "D8": "formal_date_test",
    "D9": "court_derived",
    "D10": "regulation_vs_statute",
    "D11": "regulation_vs_statute",
    "M1": "metadata_check",
    "quote_check": "quote_check",
}

# Heading classes, matched on the folded title in this order.
CLASS_RULES = (
    (
        "rejected",
        r"odrzucon|sprawdzone, nie wady|nie wady|falszywe zarzuty|weak / rejected|bez nowych wad|domkniecie",
    ),
    ("weaker", r"slabsz|niezaliczon|watpliw|nie numerujemy"),
    ("observation", r"^obserwac"),
    ("gap", r"^luki"),
    ("text_source_error", r"^blad (tekstu ujednoliconego|urzedowego tekstu)"),
    ("confirmation", r"^potwierdzenia"),
    ("verdict_table", r"^pozostale pozycje"),
    ("cross_reference", r"^nowe odeslania d\d"),
    ("lead_table", r"^odeslania z rozdzialow przejsciowych"),
    (
        "descriptive",
        (
            r"^(podsumowanie|metoda|skala|do zrobienia|dlaczego|wynik|wnioski|uwagi|w skrocie|jak to dziala"
            r"|co sprawdza lean|odtwarzanie|porownanie|zastrzezenia|najciekawsze|drugie zgloszenie|audyt dat"
            r"|fale \d|pierwsza fala \()"
        ),
    ),
    (
        "container",
        (
            r"^(potwierdzone|pozycje|lista znalezisk|accept|przeczytane:|zestawienie|partia \d|d4-a|d4-b"
            r"|bledy metadanych|[abd]\. |kodeks|kc, kk|druga fala|trzecia fala|czwarta fala|piata fala"
            r"|fala \d|d\d+(/d\d+)?: |m1: )"
        ),
    ),
)
# Classes whose own body lists unnumbered items.
ITEM_CLASSES = ("rejected", "weaker", "observation", "gap", "text_source_error")
# "D6 #12. (drobne) claim", "D10 #3 (drobne). claim", "7. claim"
NUMBERED = re.compile(
    r"^(?:(D\d+|M\d+)\s+#)?(\d+)(?:\s*\(([^)]*)\))?\.\s*(?:\(([^)]*)\)\s*)?(.*)$",
    re.DOTALL,
)
D1_TABLE_HEAD = re.compile(r"^A(\d+)\.")
D1_SECTION_D = re.compile(r"^D(\d+)\s*(?:\(([^)]*)\))?\.\s*(.*)$")
QUOTE_HEAD = re.compile(r"^(D\d+|M\d+)\s+#(\d+)")
ORIGIN_HEAD = re.compile(r"^(DU/\d{4}/\d+)\s+(\S+)\s+\[(\w+)\]")
GROUPED = re.compile(
    r"^(dwie|dwa|trzy|cztery|piec|szesc)\b|kolejne|^odeslania|^plany|^rejestry|^tabele|^drobne:"
    r"|omylki|pomylki|literowki| i du/\d"
)
# Per-item overrides inside rejected/weaker sections (folded text).
ITEM_OVERRIDE = (
    ("rejected", r"(?<!por\. )odrzucon|nie wada|nie wady|nie defekt"),
    ("weaker", r"slabsz|niezaliczon|nie zaliczamy|nie licze|watpliw|historyczne"),
)
LABEL_SWITCH = re.compile(
    r"^(odrzucone|slabsze|niezaliczone|luki, na ktore ustawodawca juz odpowiedzial|sprawdzone, nie wady)"
)
# Bullets that are working notes, not items (folded text).
NOTE_LABEL = re.compile(
    r"^(\*\*)?(narzedzie|dalsza praca|do zrobienia|koszt|wniosek dla metody|uwaga o metodzie)"
)

# Court material markers. Strong ones identify an individual case (signature, SAOS, portal,
# a named common court, "sygn."); weak ones are general references that also occur in
# statutes (Constitutional Tribunal rulings published as acts, SN or NSA as institutions,
# "uzasadnienie" of a draft act). court_material is decided by strong markers only.
COURT_MARKERS = (
    ("signature", True, F.SIGNATURE),
    ("saos", True, re.compile(r"\bSAOS\b|saos\.org\.pl")),
    (
        "portal",
        True,
        re.compile(
            r"JuDDGES|Portal Orzeczeń|orzeczenia\.\w+\.gov\.pl|CBOSA", re.IGNORECASE
        ),
    ),
    (
        "case_court",
        True,
        re.compile(
            r"\bSąd(?:u|em|zie)?\s+(?:Rejonow|Okręgow|Apelacyjn)\w*|\bS[ARO] w\b|\bsygn\."
        ),
    ),
    (
        "court_institution",
        False,
        re.compile(
            r"\b(?:NSA|WSA|KIO|SN|TK)\b|Trybunał|Sąd\w* Najwyższ\w*|Krajowa Izba Odwoławcza"
        ),
    ),
    (
        "judgment_word",
        False,
        re.compile(
            r"\b(?:wyrok\w*|uzasadnieni\w*|orzeczeni\w* sąd\w*)\b", re.IGNORECASE
        ),
    ),
)
STRONG_MARKERS = {name for name, strong, _ in COURT_MARKERS if strong}

REGISTER_FIELDS = (
    "candidate_key",
    "local_key",
    "series",
    "ref",
    "refs",
    "kind",
    "parent_key",
    "title_private",
    "source_status",
    "qualifiers",
    "evidence_type",
    "provisions",
    "elis",
    "court_material",
    "court_markers",
    "depends_on_court",
    "occurrences",
    "trees",
    "change",
    "changed_files",
    "corrections",
    "source_duplicate_of",
    "duplicate_group",
    "duplicate_role",
    "duplicate_basis",
    "related",
    "importer",
    "prior",
    "state",
    "state_reason",
    "aggregate",
    "secondary_evidence",
)


# ---------------------------------------------------------------- helpers


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha_file(path):
    return sha_bytes(Path(path).read_bytes())


def norm(text):
    return " ".join(F.fold(F.normalize(F.strip_md(text or ""))).split())


def candidate_key(local_key):
    return "cand-" + F.sha(KEY_SALT + "\0" + local_key)[:16]


def classify_heading(title):
    t = F.fold(F.strip_md(title)).strip()
    for cls, pattern in CLASS_RULES:
        if re.search(pattern, t):
            return cls
    return None


def court_markers(text):
    return sorted({name for name, _, rx in COURT_MARKERS if rx.search(text or "")})


def strong(markers):
    return bool(set(markers) & STRONG_MARKERS)


def provisions_in(text, limit=6):
    """ELI-bound provisions: [{'eli', 'provision', 'label'}] from a text, best effort."""
    out, seen = [], set()
    text = text or ""
    elis = F.elis(text)
    for m in F.PROVISION.finditer(text):
        shown, label = F.provision(m[0])
        before = F.elis(text[: m.start()])
        eli = before[-1] if before else (elis[0] if elis else None)
        key = (eli, shown)
        if key in seen:
            continue
        seen.add(key)
        out.append({"eli": eli, "provision": shown, "label": label})
        if len(out) >= limit:
            break
    if not out and elis:
        out.append({"eli": elis[0], "provision": None, "label": None})
    return out


def bullets(lines, start, end):
    """Bullets in lines[start..end] (1-based): [(line, end_line, depth, text)]."""
    out, cur = [], None
    for n in range(start, end + 1):
        line = lines[n - 1]
        m = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if (
            m
            and not re.match(r"^\s*\*\*[^*]+\*\*\s*$", line)
            and not line.startswith("**")
        ):
            if cur:
                out.append(cur)
            depth = 0 if len(m[1]) < 2 else 1
            cur = [n, n, depth, m[2]]
        elif cur and line.strip() and line.startswith((" ", "\t")):
            cur[1] = n
            cur[3] += " " + line.strip()
        elif cur:
            out.append(cur)
            cur = None
    if cur:
        out.append(cur)
    return [tuple(c) for c in out]


def item_units(lines, start, end):
    """Countable items: a top bullet ending with ':' that has nested bullets yields its
    children; otherwise the top bullet (with children folded in) is one item."""
    bs = bullets(lines, start, end)
    items, i = [], 0
    while i < len(bs):
        top = bs[i]
        children = []
        j = i + 1
        while j < len(bs) and bs[j][2] == 1:
            children.append(bs[j])
            j += 1
        if top[2] == 1:  # orphan nested bullet
            items.append(top)
        elif (
            children
            and top[3].rstrip().endswith(":")
            and len(F.strip_md(top[3])) <= 130
            and not re.match(r"^(pkt|ust\.|lit\.|§)", F.strip_md(children[0][3]))
        ):
            items.extend((c[0], c[1], 1, c[3]) for c in children)
        else:
            last = children[-1][1] if children else top[1]
            text = " ".join([top[3]] + [c[3] for c in children])
            items.append((top[0], last, 0, text))
        i = j
    return items


def table_rows(doc, start, end):
    out = []
    for header, rows, bad in doc.tables(start, end):
        out.append((header, rows, bad))
    return out


def own_body(doc, idx):
    """Line range of a heading's own text (up to the next heading of any level)."""
    line = doc.heads[idx][0]
    nxt = doc.heads[idx + 1][0] - 1 if idx + 1 < len(doc.heads) else len(doc.lines)
    return line + 1, nxt


def full_body(doc, idx):
    line, level, _ = doc.heads[idx]
    return doc.section(line, level)


# ---------------------------------------------------------------- trees and files


def git(root, *args):
    try:
        run = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return run.stdout if run.returncode == 0 else None


def file_git_state(root, name):
    if git(root, "rev-parse", "--show-toplevel") is None:
        return "no_git"
    tracked = (git(root, "ls-files", "--", name) or "").strip()
    if not tracked:
        return "untracked"
    status = (git(root, "status", "--porcelain", "--", name) or "").strip()
    return "tracked_modified" if status else "tracked_clean"


def classify_file(rel):
    if rel in SELECTED_NAMES:
        return None
    for pattern, reason in NOT_SELECTED:
        if re.search(pattern, rel):
            return reason
    return "niewybrany, nierozpoznany plik (zgłoszony)"


def importer_reason(rel, used):
    if rel in used:
        return None
    return next(
        (r for pat, r in F.NOT_IMPORTED if re.search(pat, rel)),
        "nieznany plik, nie importowany",
    )


def scan_tree(root, label):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"{label}: not a directory: {root}")
    importer_used = {n for names in F.FILES.values() for n in names}
    files = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        reason = classify_file(rel)
        entry = {
            "file": rel,
            "selected": reason is None,
            "reason": reason,
            "importer_d01": importer_reason(rel, importer_used),
            "bytes": path.stat().st_size,
        }
        if reason is None:
            entry["sha256"] = sha_file(path)
            entry["git"] = file_git_state(root, rel)
        files.append(entry)
    selected = {f["file"]: f["sha256"] for f in files if f["selected"]}
    pin = F.source_pin(root, selected)
    pin["path"] = str(root)
    pin["selected_dirty"] = sorted(
        f["file"]
        for f in files
        if f["selected"] and f.get("git") not in ("tracked_clean", "no_git")
    )
    missing = sorted(SELECTED_NAMES - set(selected))
    return {
        "label": label,
        "root": root,
        "pin": pin,
        "files": files,
        "missing": missing,
    }


# ---------------------------------------------------------------- collection


class Collector:
    """Occurrences, section records and problems for one tree."""

    def __init__(self, tree):
        self.tree = tree
        self.root = tree["root"]
        self.label = tree["label"]
        self.sha = {f["file"]: f.get("sha256") for f in tree["files"]}
        self.occ = []  # dicts with local_key and fields
        self.sections = []
        self.problems = []
        self.corrections = []
        self.docs = {}

    def doc(self, name):
        if name not in self.docs:
            path = self.root / name
            self.docs[name] = F.Doc(path, name) if path.exists() else None
        return self.docs[name]

    def add(self, local_key, series, kind, file, lines, text, **extra):
        occ = {
            "local_key": local_key,
            "series": series,
            "kind": kind,
            "tree": self.label,
            "file": file,
            "sha256": self.sha.get(file),
            "lines": list(lines) if lines else None,
            "text": text or "",
        }
        occ.update(extra)
        self.occ.append(occ)
        return occ


def importer_occurrences(col):
    """Findings the D01 importer reads from this tree, as inventory occurrences."""
    parse, _ = F.read_results(col.root)
    for p in parse.problems:
        col.problems.append({"source": "importer", **p})
    imported_lines = defaultdict(set)
    for o in parse.occ:
        key = F.group_key(o)
        series = o["key"][0]
        if o["line_start"]:
            doc = col.doc(o["file"])
            text = doc.text(o["line_start"], o["line_end"]) if doc else o["claim"]
        else:
            text = o["claim"]
        if o["line_start"]:
            imported_lines[o["file"]].update(range(o["line_start"], o["line_end"] + 1))
        subtype = o.get("subtype")
        kind = {
            "summary": "summary",
            "quote_check": "quote_check",
            "court_confirmation": "confirmation",
        }.get(o["kind"], "item")
        status = o.get("status") or "confirmed"
        col.add(
            key,
            series,
            kind,
            o["file"],
            (o["line_start"], o["line_end"]) if o["line_start"] else None,
            text,
            ref=o.get("source_ref"),
            title=o.get("title") or o.get("claim") or "",
            eli=o.get("eli") or o.get("section_eli"),
            provision=o.get("provision"),
            label=o.get("label"),
            qualifiers=o.get("qualifiers", []),
            source_status=status,
            subtype=subtype,
            judgments=len(o.get("judgments") or []),
            importer=True,
            importer_kind=o["kind"],
            aliased=bool(o.get("aliased")),
            origin=o.get("origin"),
        )
    return parse, imported_lines


def walk_sections(col, name, series, role):
    """Classify every heading; extract unnumbered items, leads and the new-format items."""
    doc = col.doc(name)
    if doc is None:
        return
    classes = []
    d1_section_d = False
    for idx, (line, level, title) in enumerate(doc.heads):
        parent_cls = None
        for j in range(idx - 1, -1, -1):
            if doc.heads[j][1] < level:
                parent_cls = classes[j]
                break
        t = F.strip_md(title)
        numbered = None
        cls = None
        if level == 1:
            cls = "document"
        elif role == "quote_check" and level == 2 and QUOTE_HEAD.match(t):
            cls = "quote_check_entry"
        elif role == "detector_hints" and level == 2 and ORIGIN_HEAD.match(t):
            cls = "lead_entry"
        elif series == "D1" and level == 2 and t.startswith("D."):
            d1_section_d = True
            cls = "container"
        elif series == "D1" and level == 2:
            d1_section_d = False
        if cls is None and series == "D1" and level == 3:
            if D1_TABLE_HEAD.match(t):
                cls, numbered = "numbered", ("importer", t)
            elif d1_section_d and (m := D1_SECTION_D.match(t)):
                cls = "numbered" if F.elis(m[3].split(":")[0]) else "rejected"
                numbered = ("D1D", m) if cls == "numbered" else None
        m = NUMBERED.match(t) if cls is None and level >= 2 else None
        if m and m[1] in (None, series) and series not in ("REPORT", "quote_check"):
            cls, numbered = "numbered", ("num", m)
        if cls is None:
            cls = classify_heading(t)
            if cls == "container" and parent_cls == "descriptive":
                cls = "descriptive"
            if cls is None and parent_cls == "descriptive":
                cls = "descriptive"
        if cls is None:
            cls = "unrecognised"
        classes.append(cls)
        start, end = own_body(doc, idx)
        rec = {
            "tree": col.label,
            "file": name,
            "series": series,
            "line": line,
            "level": level,
            "class": cls,
            "items": Counter(),
        }
        col.sections.append(rec)
        handle_section(col, doc, idx, series, role, cls, numbered, start, end, rec)
        rec["items"] = dict(rec["items"])
    if role == "corrections":
        parse_corrections(col, doc)


def handle_section(col, doc, idx, series, role, cls, numbered, start, end, rec):
    line, _level, title = doc.heads[idx]
    t = F.strip_md(title)
    lines = doc.lines
    # tables in the own body
    for header, rows, bad in table_rows(doc, start, end):
        hdr = " ".join(header)
        for bn, text in bad:
            col.problems.append(
                {"file": doc.name, "line": bn, "reason": "table_row_columns"}
            )
        if "werdykt" in hdr and role == "report":
            for rn, row in rows:
                verdict_row(col, doc, series, t, header, rn, row, rec)
        elif role == "candidate_table" and "uchylona jednostka" in hdr:
            for rn, row in rows:
                d2_row(col, doc, header, rn, row, cls == "lead_table", rec)
        elif role == "model_hints" and "jednostki" in hdr:
            for rn, row in rows:
                d6_top_row(col, doc, header, rn, row, rec)
        elif cls in ITEM_CLASSES:
            for rn, row in rows:
                item(col, doc, series, cls, rn, rn, " | ".join(row), rec, t)
        else:
            rec["items"]["table_rows_other"] += len(rows)
    if cls == "numbered":
        kind, m = numbered
        if kind == "importer" or (
            kind == "num" and series in ("D3", "D5", "D6", "D8", "D9")
        ):
            rec["items"]["numbered_heading"] += 1
            return
        if kind == "D1D":
            d1_section_d_item(col, doc, idx, m, rec)
        else:
            new_format_item(col, doc, idx, series, m, rec)
        return
    if cls == "quote_check_entry":
        rec["items"]["quote_check_entry"] += 1
        return
    if cls == "lead_entry":
        d5_origin_entry(col, doc, idx, rec)
        return
    if cls in ITEM_CLASSES:
        section_items(col, doc, series, cls, start, end, rec, t)
        return
    if cls == "confirmation":
        rec["items"]["confirmation"] += len(item_units(lines, start, end))
        return
    if cls == "verdict_table":
        for n, e, _, text in item_units(lines, start, end):
            verdict_bullet(col, doc, series, t, n, e, text, rec)
        return
    if cls == "container" and role == "notes":
        for n, e, _, text in item_units(lines, start, end):
            notes_accept(col, doc, series, n, e, text, rec)
        return
    if cls == "unrecognised":
        units = item_units(lines, start, end)
        for n, e, _, text in units:
            item(col, doc, series, "unrecognised", n, e, text, rec, t)
        if not units and doc.text(start, end).strip():
            item(
                col,
                doc,
                series,
                "unrecognised",
                line,
                end,
                t + "\n" + doc.text(start, end),
                rec,
                t,
            )
        return
    units = item_units(lines, start, end)
    if units:
        rec["items"]["bullets_not_items"] += len(units)


CROSS_REF = re.compile(r"(?:\bto|już\s+w|są już\s+w|=)\s+(?:(D\d+)\s+)?#(\d+)")


def item(col, doc, series, kind, start, end, text, rec, section_title):
    plain = F.strip_md(text)
    cross = CROSS_REF.search(plain)
    already = re.search(r"już w (D1)\b", plain)
    if already and F.elis(plain[:120]) and len(F.elis(plain)) <= 2:
        # "X: już w D1" — the source points at an existing ELI-keyed D1 item
        eli = F.elis(plain[:120])[0]
        rec["items"]["cross_reference"] += 1
        col.add(
            f"D1|{eli}",
            "D1",
            "verdict_confirmation",
            doc.name,
            (start, end),
            text,
            ref=f"{series} odsyłacz ({doc.name}:{start})",
            title=plain[:200],
            importer=False,
            source_status="confirmation",
        )
        return
    if re.match(r"^#\d+", plain) and cross:
        # a worklist row that the source maps onto an existing numbered item
        rec["items"]["cross_reference"] += 1
        col.add(
            f"{cross[1] or series}|{cross[2]}",
            cross[1] or series,
            "verdict_confirmation",
            doc.name,
            (start, end),
            text,
            ref=f"{series} odsyłacz ({doc.name}:{start})",
            title=plain[:200],
            importer=False,
            source_status="confirmation",
        )
        return
    if kind in ("rejected", "weaker"):
        folded = F.fold(plain)
        edge = folded[:80] + " … " + folded[-80:]
        for cls, pattern in ITEM_OVERRIDE:
            if re.search(pattern, edge):
                kind = cls
                break
    if kind in (
        "rejected",
        "weaker",
        "observation",
        "verdict_unclassified",
    ) and re.match(r"^(obserwacja|tekst ujednolicony)", F.fold(plain)):
        kind = "observation"
    if kind != "unrecognised" and NOTE_LABEL.match(
        F.fold(F.strip_md(text)).lstrip("*")
    ):
        rec["items"]["working_note"] += 1
        return
    rec["items"][kind] += 1
    digest = F.sha(norm(text)[:200])[:12]
    local = f"{series}|{kind}|{digest}"
    col.add(
        local,
        series,
        kind,
        doc.name,
        (start, end),
        text,
        ref=f"{series} {kind} ({doc.name}:{start})",
        title=F.strip_md(text)[:200],
        eli=(F.elis(text) or [None])[0],
        section=F.strip_md(section_title)[:80],
        source_status=kind,
        importer=False,
        aggregate=len(plain) > 500
        or plain.count(";") >= 3
        or len(F.PROVISION.findall(plain)) >= 4,
    )


def section_items(col, doc, series, cls, start, end, rec, title):
    lines = doc.lines
    if re.match(r"^(obserwacja|blad )", F.fold(title)):
        # one item: the heading names it, the body argues it
        item(
            col,
            doc,
            series,
            cls,
            start - 1,
            end,
            title + "\n" + doc.text(start, end),
            rec,
            title,
        )
        return
    current = cls
    bullet_lines = {b[0] for b in bullets(lines, start, end)}
    units = {u[0]: u for u in item_units(lines, start, end)}
    n = start
    found = False
    while n <= end:
        line = lines[n - 1]
        if n in units:
            u = units[n]
            item(col, doc, series, current, u[0], u[1], u[3], rec, title)
            found = True
            n = u[1] + 1
            continue
        if (
            line.strip()
            and not line.startswith((" ", "\t", "|"))
            and n not in bullet_lines
        ):
            folded = F.fold(F.strip_md(line))
            m = LABEL_SWITCH.match(folded)
            if m:
                label_cls = (
                    "rejected"
                    if re.match(r"odrzucone|luki, na|sprawdzone", m[1])
                    else "weaker"
                )
                _head, _, rest = line.partition(":")
                para_end = n
                while (
                    para_end + 1 <= end
                    and lines[para_end].strip()
                    and not re.match(r"^\s*[-*]\s", lines[para_end])
                ):
                    para_end += 1
                if len(rest.strip()) > 40:
                    item(
                        col,
                        doc,
                        series,
                        label_cls,
                        n,
                        para_end,
                        doc.text(n, para_end),
                        rec,
                        title,
                    )
                    found = True
                current = label_cls
                n = para_end + 1
                continue
        n += 1
    if not found and doc.text(start, end).strip():
        rec["items"]["prose_without_items"] += 1


def verdict_row(col, doc, series, section, header, rn, row, rec):
    cell = dict(zip(header, row, strict=True))
    verdict = F.strip_md(cell.get("werdykt", ""))
    hint = F.strip_md(cell.get("wskazanie", ""))
    folded = F.fold(verdict)
    target = re.search(r"\b(D\d+)\s+#(\d+)", verdict)
    if target and re.search(r"trafienie|potwierdzone|znane|zob\.|duplikat|=", folded):
        rec["items"]["verdict_confirmation"] += 1
        col.add(
            f"{target[1]}|{target[2]}",
            target[1],
            "verdict_confirmation",
            doc.name,
            (rn, rn),
            f"{hint} | {verdict}",
            ref=f"{series} werdykt ({doc.name}:{rn})",
            title=hint[:200],
            importer=False,
            source_status="confirmation",
        )
        return
    if re.search(r"odrzucon|nie wada|falszyw", folded):
        kind = "rejected"
    elif (
        re.search(
            r"drobne|nie zaliczamy|niezaliczon|watpliw|slabsz|nie licze|graniczne",
            folded,
        )
        or target
    ):
        kind = "weaker"
    else:
        kind = "verdict_unclassified"
    rec["items"][kind] += 1
    digest = F.sha(norm(hint + "|" + section)[:200])[:12]
    col.add(
        f"{series}|verdict|{digest}",
        series,
        kind,
        doc.name,
        (rn, rn),
        f"{hint} | {verdict}",
        ref=f"{series} werdykt ({doc.name}:{rn})",
        title=hint[:200],
        eli=(F.elis(section) or [None])[0],
        section=section[:80],
        source_status=kind,
        importer=False,
        verdict=True,
    )


VERDICT_BULLET = (
    ("text_source_error", r"tekst ujednolicony|nie ustawa|blad tekstu"),
    ("rejected", r"odrzucon"),
    ("observation", r"^obserwac"),
    ("weaker", r"drobne|nie zaliczamy|niezaliczon|slabsz|watpliw"),
)


def verdict_bullet(col, doc, series, section, n, e, text, rec):
    """A bullet of a 'remaining items' list: the bold label carries the verdict."""
    plain = F.strip_md(text)
    bold = re.match(r"^\*\*([^*]+)\*\*", text.strip())
    label = F.fold(bold[1] if bold else plain[:80])
    target = re.search(r"\b(D\d+)\s+#(\d+)", plain)
    if target and re.search(r"trafienie|potwierdzone", label):
        rec["items"]["verdict_confirmation"] += 1
        col.add(
            f"{target[1]}|{target[2]}",
            target[1],
            "verdict_confirmation",
            doc.name,
            (n, e),
            text,
            ref=f"{series} werdykt ({doc.name}:{n})",
            title=plain[:200],
            importer=False,
            source_status="confirmation",
        )
        return
    kind = next(
        (k for k, pattern in VERDICT_BULLET if re.search(pattern, label)),
        "verdict_unclassified",
    )
    item(col, doc, series, kind, n, e, text, rec, section)


def d2_row(col, doc, header, rn, row, transitional, rec):
    cell = dict(zip(header, row, strict=True))
    unit = F.strip_md(cell.get("uchylona jednostka", ""))
    target = (F.elis(cell.get("akt", "")) or [None])[0]
    citing_raw = cell.get("odsyla do niej (przepis)", "")
    citing_unit = re.search(r"`([^`]+)`", citing_raw)
    citing_unit = citing_unit[1] if citing_unit else ""
    citing = (
        target
        if "ta sama ustawa" in F.fold(citing_raw)
        else (F.elis(citing_raw) or [None])[0]
    )
    kind = "lead"
    rec["items"]["lead_transitional" if transitional else "lead"] += 1
    shown, label = F.address_label(citing_unit) if citing_unit else (None, None)
    col.add(
        f"D2|{citing}|{citing_unit}|{target}|{unit}",
        "D2",
        kind,
        doc.name,
        (rn, rn),
        " | ".join(row),
        ref=f"D2 {citing} {citing_unit} → {target} {unit}",
        title=f"{citing} {shown or ''} → {target} {unit}"[:200],
        eli=citing,
        provision=shown,
        label=label,
        address=f"{citing} {citing_unit}",
        source_status="lead_transitional" if transitional else "lead",
        importer=False,
    )


def d6_top_row(col, doc, header, rn, row, rec):
    cell = dict(zip(header, row, strict=True))
    eli = (F.elis(cell.get("ustawa", "")) or [None])[0]
    units = F.strip_md(cell.get("jednostki", ""))
    first = units.split(";")[0].strip()
    shown, label = F.provision(first)
    rec["items"]["lead"] += 1
    col.add(
        f"D6top|{eli}|{F.provision_key(units)}",
        "D6",
        "lead",
        doc.name,
        (rn, rn),
        " | ".join(row),
        ref=f"D6 fala 5 #{cell.get('#', '?')}",
        title=f"{eli} {units}: {F.strip_md(cell.get('dlaczego', ''))}"[:200],
        eli=eli,
        provision=shown,
        label=label,
        source_status="model_hint",
        evidence="model_hint",
        importer=False,
    )


def d5_origin_entry(col, doc, idx, rec):
    line, _level, title = doc.heads[idx]
    m = ORIGIN_HEAD.match(F.strip_md(title))
    start, end = own_body(doc, idx)
    shown, label = F.address_label(m[2])
    rec["items"]["lead"] += 1
    col.add(
        f"D5origin|{m[1]}|{m[2]}",
        "D5",
        "lead",
        doc.name,
        (line, end),
        title + "\n" + doc.text(start, end),
        ref=f"D5 pochodzenie {m[1]} {m[2]}",
        title=f"{m[1]} {shown} [{m[3]}]",
        eli=m[1],
        provision=shown,
        label=label,
        address=f"{m[1]} {m[2]}",
        source_status="detector_hint",
        evidence="detector_hint",
        importer=False,
    )


def notes_accept(col, doc, series, n, e, text, rec):
    rec["items"]["note"] += 1
    shown, label = F.provision(text)
    col.add(
        f"{series}|note|{F.sha(norm(text)[:200])[:12]}",
        series,
        "note",
        doc.name,
        (n, e),
        text,
        ref=f"{series} notatka ({doc.name}:{n})",
        title=F.strip_md(text)[:200],
        eli=(F.elis(text) or [None])[0],
        provision=shown,
        label=label,
        source_status="note_accept",
        importer=False,
    )


def head_fields(text):
    shown, label = F.provision(text)
    return {
        "eli": (F.elis(text) or [None])[0],
        "provision": shown,
        "label": label,
    }


def new_format_item(col, doc, idx, series, m, rec):
    """D10/D11 style numbered item, possibly grouping several defects."""
    line, _level, title = doc.heads[idx]
    start, end = full_body(doc, idx)
    number, qual, claim = m[2], " ".join(x for x in (m[3], m[4]) if x), F.strip_md(m[5])
    body = doc.text(start, end)
    rec["items"]["numbered_heading"] += 1
    dup = re.search(r"_Duplikat:([^_]*)_", body)
    dup_series = None
    if dup:
        found = re.search(r"\b(D\d+|M\d+)\b", dup[1])
        dup_series = found[1] if found else None
    dup_inline = re.search(r"(?:duplikat|połączone z)\s*#(\d+)", qual)
    local = f"{series}|{dup_inline[1] if dup_inline else number}"
    fields = head_fields(claim)
    if not fields["eli"]:
        first = bullets(doc.lines, start, end)
        if first:
            fields["eli"] = (F.elis(first[0][3]) or [None])[0]
    trailing = re.search(r"\(([^)]*)\)\s*$", claim)
    quals = F.qualifiers(qual + " " + (trailing[1] if trailing else ""))
    col.add(
        local,
        series,
        "item",
        doc.name,
        (line, end),
        title + "\n" + body,
        ref=f"{series} #{number}",
        title=claim[:200],
        qualifiers=quals,
        source_status="minor" if "minor" in quals else "confirmed",
        dup_series=dup_series,
        aliased=bool(dup_inline),
        importer=False,
        **fields,
    )
    folded = F.fold(claim)
    if not (GROUPED.search(folded) or "; „" in claim):
        return
    subs = [
        b for b in bullets(doc.lines, start, end) if b[2] == 0 and F.elis(b[3][:200])
    ]
    if len(subs) < 2:
        return
    rec["items"]["sub_finding"] += len(subs)
    for k, (n, e, _, text) in enumerate(subs, 1):
        sf = head_fields(text[:400])
        col.add(
            f"{local}/{k}",
            series,
            "sub_finding",
            doc.name,
            (n, e),
            text,
            ref=f"{series} #{number}/{k}",
            title=F.strip_md(text)[:200],
            parent=local,
            multi_act=len(set(F.elis(text[:300]))) > 1,
            qualifiers=quals,
            source_status="minor" if "minor" in quals else "confirmed",
            importer=False,
            **sf,
        )


def d1_section_d_item(col, doc, idx, m, rec):
    line, _level, title = doc.heads[idx]
    start, end = full_body(doc, idx)
    claim = F.strip_md(m[3])
    eli = F.elis(claim.split(":")[0])[0]
    qual = m[2] or ""
    rec["items"]["numbered_heading"] += 1
    status = "borderline" if "granicz" in F.fold(qual) else "confirmed"
    body = doc.text(start, end)
    ref_other = re.search(r"\b(d\d+)_findings\.md`?\s*#(\d+)", body)
    col.add(
        f"D1|{eli}",
        "D1",
        "item",
        doc.name,
        (line, end),
        title + "\n" + body,
        ref=f"D1 D{m[1]}",
        title=claim[:200],
        eli=eli,
        provision=None,
        label=None,
        qualifiers=["borderline"] if status == "borderline" else [],
        source_status=status,
        dup_series=ref_other[1].upper() if ref_other else None,
        dup_ref=f"{ref_other[1].upper()} #{ref_other[2]}" if ref_other else None,
        importer=False,
        evidence="regulation_vs_statute",
    )


def parse_corrections(col, doc):
    """Bullets under a 'Poprawione' line: series #number references corrected by the audit."""
    inside = False
    for n, line in enumerate(doc.lines, 1):
        if re.search(r"Poprawion", line):
            inside = True
        if inside and not line.strip():
            continue
        if inside and not re.match(r"^\s*[-*]\s|^\s{2,}\S", line):
            inside = False
        if inside:
            for sm in re.finditer(r"\b(D[35])\s+#(\d+)((?:,\s*#\d+)*)", line):
                nums = [sm[2]] + re.findall(r"#(\d+)", sm[3])
                for num in nums:
                    col.corrections.append(
                        {"series": sm[1], "number": num, "file": doc.name, "line": n}
                    )


# ---------------------------------------------------------------- building candidates


def evidence_for(series, subtype=None, explicit=None):
    if explicit:
        return explicit
    return SERIES_EVIDENCE.get(f"{series}:{subtype}") or SERIES_EVIDENCE.get(series)


def build(cols, prior=None, export=None):
    """Merge occurrences of both trees into candidates keyed by local_key."""
    groups = defaultdict(list)
    for col in cols:
        for o in col.occ:
            groups[o["local_key"]].append(o)
    cands = {}
    for local, occs in groups.items():
        cands[local] = candidate(local, occs)
    attach_corrections(cands, cols)
    attach_notes(cands)
    prior_accounting(cands, prior, export)
    duplicates(cands)
    trace_leads(cands)
    for c in cands.values():
        decide_state(c)
    return cands


def candidate(local, occs):
    main = [
        o for o in occs if o["kind"] in ("item", "sub_finding", "lead", "note")
    ] or [
        o
        for o in occs
        if o["kind"]
        not in ("summary", "quote_check", "confirmation", "verdict_confirmation")
    ]
    # headings first, then table rows and JSON records (titles come from the heading)
    order = {"finding": 0, "table_row": 1, "structured": 2}
    main.sort(key=lambda o: order.get(o.get("importer_kind"), 0))
    first = (main or occs)[0]
    series = first["series"]
    kinds = {o["kind"] for o in occs}
    if "sub_finding" in kinds:
        kind = "sub_finding"
    elif kinds & {"item"}:
        status = first.get("source_status")
        kind = "observation" if status == "observation" else "finding"
    elif main and main[0]["kind"] in KINDS:
        kind = main[0]["kind"]
    elif "note" in kinds:
        kind = "note_unmatched"
    else:
        kind = "summary_only"
    trees = {}
    for label in ("public", "private"):
        mine = [o for o in occs if o["tree"] == label]
        texts = sorted(norm(o["text"]) for o in mine)
        trees[label] = {
            "present": bool(mine),
            "content_hash": F.sha("\n".join(texts))[:16] if mine else None,
            "files": sorted({o["file"] for o in mine}),
        }
    pub, priv = trees["public"], trees["private"]
    if pub["present"] and priv["present"]:
        change = (
            "unchanged" if pub["content_hash"] == priv["content_hash"] else "changed"
        )
    elif priv["present"]:
        change = "new_in_private"
    else:
        change = "missing_in_private"
    changed_files = []
    if change == "changed":
        for f in sorted(set(pub["files"]) | set(priv["files"])):
            a = sorted(
                norm(o["text"])
                for o in occs
                if o["tree"] == "public" and o["file"] == f
            )
            b = sorted(
                norm(o["text"])
                for o in occs
                if o["tree"] == "private" and o["file"] == f
            )
            if a != b:
                changed_files.append(f)
    text = " ".join(o["text"] for o in occs)
    title_text = " ".join(o.get("title", "") for o in main or occs)
    markers = court_markers(text)
    judgments = sum(o.get("judgments", 0) for o in occs)
    if judgments and "signature" not in markers:
        markers = sorted(set(markers) | {"signature"})
    evidence = evidence_for(series, first.get("subtype"), first.get("evidence"))
    if series == "D9" and kind in ("finding", "sub_finding"):
        court = "primary"
    elif strong(court_markers(title_text)):
        court = "in_title"
    elif strong(markers):
        court = "in_body"
    elif markers:
        court = "general_reference"
    else:
        court = "none"
    secondary = sorted(
        {
            "court_derived"
            for o in occs
            if o["kind"] == "confirmation"
            and (o.get("origin") == "D9" or strong(court_markers(o["text"])))
        }
    )
    provisions = []
    for o in main or occs:
        p = {
            "eli": o.get("eli"),
            "provision": o.get("provision"),
            "label": o.get("label"),
        }
        if any(p.values()) and p not in provisions:
            provisions.append(p)
    if not provisions:
        provisions = provisions_in(first.get("title") or first["text"][:400], 3)
    # An ELI from another occurrence (JSON record, table row) completes a heading's label.
    with_eli = [p for p in provisions if p.get("eli")]
    labels = {p.get("label") for p in with_eli}
    provisions = with_eli + [
        p for p in provisions if not p.get("eli") and p.get("label") not in labels
    ]
    elis = []
    for o in occs:
        for e in F.elis(o["text"]):
            if e not in elis:
                elis.append(e)
    refs = []
    for o in occs:
        if o.get("ref") and o["ref"] not in refs:
            refs.append(o["ref"])
    quals = sorted({q for o in occs for q in (o.get("qualifiers") or [])})
    statuses = [o.get("source_status") for o in main if o.get("source_status")]
    return {
        "candidate_key": candidate_key(local),
        "local_key": local,
        "series": series,
        "ref": first.get("ref"),
        "refs": refs,
        "kind": kind,
        "parent_key": candidate_key(first["parent"]) if first.get("parent") else None,
        "title_private": (first.get("title") or F.strip_md(first["text"]))[:200],
        "source_status": statuses[0] if statuses else first.get("source_status"),
        "qualifiers": quals,
        "evidence_type": evidence,
        "secondary_evidence": secondary,
        "provisions": provisions,
        "elis": elis[:12],
        "court_material": court,
        "court_markers": markers,
        "depends_on_court": court in ("primary", "in_title"),
        "occurrences": [
            {
                "tree": o["tree"],
                "file": o["file"],
                "sha256": o["sha256"],
                "lines": o["lines"],
                "kind": o["kind"],
                "ref": o.get("ref"),
            }
            for o in occs
        ],
        "trees": trees,
        "change": change,
        "changed_files": changed_files,
        "corrections": [],
        "source_duplicate_of": None,
        "duplicate_group": None,
        "duplicate_role": None,
        "duplicate_basis": [],
        "related": [],
        "importer": {
            "imported": any(o.get("importer") for o in occs),
            "aliased": any(o.get("aliased") for o in occs),
        },
        "prior": {},
        "state": None,
        "state_reason": None,
        "_dup_series": next(
            (o.get("dup_series") for o in occs if o.get("dup_series")), None
        ),
        "_dup_ref": next((o.get("dup_ref") for o in occs if o.get("dup_ref")), None),
        "_multi_act": any(o.get("multi_act") for o in occs),
        "aggregate": any(o.get("aggregate") or o.get("multi_act") for o in occs),
        "_address": next((o.get("address") for o in occs if o.get("address")), None),
        "_text": text,
        "_occ": occs,
    }


def attach_corrections(cands, cols):
    by_ref = {}
    for c in cands.values():
        by_ref.setdefault(c["local_key"], c)
    for col in cols:
        for corr in col.corrections:
            c = by_ref.get(f"{corr['series']}|{corr['number']}")
            entry = {**corr, "tree": col.label}
            if c is None:
                continue
            if not any(
                x["series"] == entry["series"]
                and x["number"] == entry["number"]
                and x["tree"] == entry["tree"]
                for x in c["corrections"]
            ):
                c["corrections"].append(entry)
    for c in cands.values():
        if "corrected" in c["qualifiers"] and not c["corrections"]:
            c["corrections"].append({"source": "qualifier"})


def attach_notes(cands):
    """D9 reading notes ('Accept') are occurrences of numbered D9 items with the same provision."""
    numbered = [
        c for c in cands.values() if c["series"] == "D9" and c["kind"] == "finding"
    ]
    for c in list(cands.values()):
        if c["kind"] != "note_unmatched":
            continue
        p = c["provisions"][0] if c["provisions"] else {}
        label = p.get("label")
        prov = F.provision_key(p.get("provision") or "")
        hits = [
            n
            for n in numbered
            if label
            and any(
                q.get("label") == label
                and F.provision_key(q.get("provision") or "").startswith(prov[:12])
                for q in n["provisions"]
            )
        ]
        if len(hits) == 1:
            target = hits[0]
            target["occurrences"] += c["occurrences"]
            target["refs"] += [r for r in c["refs"] if r not in target["refs"]]
            c["kind"] = "note_matched"
            c["source_duplicate_of"] = target["candidate_key"]


DEFECT_RULES = (
    (
        "lost_basis",
        r"bez podstawy|utracil\w* moc|stracil\w* moc|nie ma (upowaznienia|podstawy)|zombie|bez upowaznienia",
    ),
    ("reference", r"odsyl|odeslani|o ktor\w+ mowa"),
)


def defect_class(c):
    s = c["series"]
    sub = next((o.get("subtype") for o in c["_occ"] if o.get("subtype")), None)
    if s in ("M1",) or (s == "D5" and sub == "metadata"):
        return "metadata_basis"
    if s == "D4":
        return "status_meta" if sub in ("status", "observation") else "entry_date"
    if s == "D1":
        return "lost_basis"
    if s == "D5":
        return "missing_regulation"
    if s == "D8":
        return "eu_reference"
    if s in ("D2", "D3"):
        return "reference"
    folded = F.fold(c["title_private"])
    for name, pattern in DEFECT_RULES:
        if re.search(pattern, folded):
            return name
    return "other"


def duplicates(cands):
    """Cross-series duplicate groups: same act and same defect (and same provision label for
    provision-level defects), or a duplicate declared by the source. Every member stays."""
    pool = [
        c
        for c in cands.values()
        if c["kind"] in ("finding", "sub_finding", "observation")
        and c["series"] not in ("quote_check", "REPORT")
    ]
    parent = {c["candidate_key"]: c["candidate_key"] for c in pool}
    basis = defaultdict(set)

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def union(a, b, why):
        ra, rb = find(a["candidate_key"]), find(b["candidate_key"])
        basis[a["candidate_key"]].add(why)
        basis[b["candidate_key"]].add(why)
        if ra != rb:
            parent[rb] = ra

    by_eli = defaultdict(list)
    for c in pool:
        c["_defect"] = defect_class(c)
        eli = c["provisions"][0]["eli"] if c["provisions"] else None
        if eli:
            by_eli[eli].append(c)
    act_level = {
        "lost_basis",
        "metadata_basis",
        "status_meta",
        "entry_date",
        "missing_regulation",
    }
    for cs in by_eli.values():
        for i, a in enumerate(cs):
            for b in cs[i + 1 :]:
                if a["series"] == b["series"]:
                    continue
                la = {p.get("label") for p in a["provisions"] if p.get("label")}
                lb = {p.get("label") for p in b["provisions"] if p.get("label")}
                declared = (a["_dup_series"] == b["series"]) or (
                    b["_dup_series"] == a["series"]
                )
                if declared:
                    union(a, b, "zadeklarowany duplikat w źródle")
                elif a["_defect"] == b["_defect"] and (
                    (a["_defect"] in act_level) or (la & lb)
                ):
                    union(
                        a,
                        b,
                        f"ten sam akt i klasa usterki ({a['_defect']})"
                        + (", ten sam przepis" if la & lb else ""),
                    )
                elif la & lb:
                    a["related"].append(b["candidate_key"])
                    b["related"].append(a["candidate_key"])
    # Declared duplicates whose target has no matching ELI in the provisions.
    for c in pool:
        if c["_dup_series"] and not basis.get(c["candidate_key"]):
            eli_set = set(c["elis"][:2])
            hits = [
                o
                for o in pool
                if o["series"] == c["_dup_series"]
                and o["provisions"]
                and o["provisions"][0]["eli"] in eli_set
            ]
            for h in hits[:1]:
                union(c, h, "zadeklarowany duplikat w źródle")
    groups = defaultdict(list)
    for c in pool:
        groups[find(c["candidate_key"])].append(c)
    rank = {s: i for i, s in enumerate(SERIES_ORDER)}
    for members in groups.values():
        if len(members) < 2:
            continue
        members.sort(
            key=lambda c: (rank.get(c["series"], 99), F.natural(c["local_key"]))
        )
        gid = "dg-" + F.sha("|".join(sorted(m["candidate_key"] for m in members)))[:12]
        for i, m in enumerate(members):
            m["duplicate_group"] = gid
            m["duplicate_role"] = "primary" if i == 0 else "member"
            m["duplicate_basis"] = sorted(basis[m["candidate_key"]])
            if i:
                m["source_duplicate_of"] = (
                    m["source_duplicate_of"] or members[0]["candidate_key"]
                )
    for c in pool:
        c["related"] = sorted(set(c["related"]))


def trace_leads(cands):
    """Leads covered by a finding: D2 row = D3 reference with the same citing address, D5
    origin = D5 delegation with the same unit, D6 wave-5 hint = D6 item with the same act
    and first provision label."""
    d3_addr, d5_addr, d6_label = {}, {}, defaultdict(list)
    for c in cands.values():
        if c["kind"] not in ("finding", "observation"):
            continue
        for o in c["_occ"]:
            if c["series"] == "D3" and o["file"] == "d3_findings.json":
                m = re.search(r"(DU/\d{4}/\d+) (.+?) → ", o["text"])
                if m:
                    d3_addr[f"{m[1]} {F.provision_key(m[2])}"] = c
            if c["series"] == "D5" and o["file"] == "d5_findings.json":
                m = re.search(r": (DU/\d{4}/\d+) ([^;]+);", o["text"])
                if m:
                    d5_addr.setdefault(m[1], []).append((m[2], c))
        if c["series"] == "D6":
            for p in c["provisions"]:
                if p.get("eli") and p.get("label"):
                    d6_label[(p["eli"], p["label"])].append(c)
    for c in cands.values():
        if c["kind"] != "lead":
            continue
        hit = None
        if c["series"] == "D2" and c["_address"]:
            eli, _, unit = c["_address"].partition(" ")
            shown = F.address_label(unit)[0] if unit else ""
            hit = d3_addr.get(f"{eli} {F.provision_key(shown)}")
        elif c["local_key"].startswith("D5origin|") and c["_address"]:
            eli, _, unit = c["_address"].partition(" ")
            shown = F.address_label(unit)[0]
            hit = next(
                (
                    x
                    for s, x in d5_addr.get(eli, [])
                    if F.provision_key(s) == F.provision_key(shown)
                ),
                None,
            )
        elif c["local_key"].startswith("D6top|"):
            p = c["provisions"][0] if c["provisions"] else {}
            hits = d6_label.get((p.get("eli"), p.get("label")), [])
            hit = hits[0] if hits else None
        if hit:
            c["source_duplicate_of"] = hit["candidate_key"]
            c["duplicate_basis"] = [
                "wskazanie pokryte pozycją " + (hit["ref"] or hit["local_key"])
            ]


def prior_accounting(cands, prior, export):
    """Link to the earlier D01 store (by source reference) and the trial public export."""
    if not prior:
        return
    by_ref = defaultdict(set)
    for c in cands.values():
        for r in c["refs"]:
            by_ref[r].add(c["local_key"])
    omitted = {o["id"]: o["reason"] for o in (export or {}).get("omitted", [])}
    redacted = {
        r["id"]: r.get("fields", []) for r in (export or {}).get("redacted_rows", [])
    }
    by_id = {}
    for c in cands.values():
        if c["importer"]["imported"]:
            by_id[F.finding_id(c["local_key"].split("|")[0], c["local_key"])] = c[
                "local_key"
            ]
    unmapped = []
    for rec in prior["records"]:
        keys = {by_id[rec["id"]]} if rec["id"] in by_id else set()
        if not keys:
            # merged records keep the root id; match the remaining ones by reference
            for r in rec["source_refs"]:
                keys |= by_ref.get(r, set())
        if not keys:
            unmapped.append(rec["id"])
            continue
        if rec["id"] in omitted:
            pub = "omitted:" + omitted[rec["id"]]
        elif rec["id"] in redacted:
            pub = "exported_redacted:" + ",".join(redacted[rec["id"]])
        elif export:
            pub = "exported"
        else:
            pub = "unknown"
        for k in keys:
            c = cands[k]
            if c["prior"].get("d01_id") == rec["id"] or (
                c["prior"] and rec["id"] not in by_id
            ):
                continue
            c["prior"] = {
                "d01_id": rec["id"],
                "d01_series": rec["series"],
                "d01_status": rec["status"],
                "public_export": pub,
            }
            if rec["eli"] and not any(p.get("eli") for p in c["provisions"]):
                # act resolved by the D01 import against a release (act name -> ELI)
                first = c["provisions"][0] if c["provisions"] else {}
                c["provisions"].insert(
                    0,
                    {
                        "eli": rec["eli"],
                        "provision": first.get("provision") or rec["provision"],
                        "label": first.get("label") or rec["label"],
                        "via": "d01_release_resolution",
                    },
                )
                if c["provisions"][1:2] and not c["provisions"][1].get("eli"):
                    del c["provisions"][1]
    prior["unmapped"] = unmapped
    for c in cands.values():
        if not c["prior"]:
            c["prior"] = {"d01_id": None, "public_export": "not_in_prior"}


def decide_state(c):
    k = c["kind"]
    if k in ("rejected",):
        c["state"], c["state_reason"] = (
            "excluded_by_source",
            "odrzucone w raporcie źródłowym",
        )
    elif k in ("weaker", "observation", "gap", "text_source_error"):
        c["state"] = "excluded_by_source"
        c["state_reason"] = {
            "weaker": "słabsze lub niezaliczone w źródle, bez numeru",
            "observation": "obserwacja, źródło nie liczy jako wady",
            "gap": "luka lub postulat, źródło nie liczy jako błędu tekstu",
            "text_source_error": "błąd tekstu ujednoliconego lub korpusu, nie prawa",
        }[k]
    elif k == "note_matched":
        c["state"], c["state_reason"] = (
            "covered_by_other",
            "notatka z lektury opisana w pozycji D9",
        )
    elif k == "lead" and c["source_duplicate_of"]:
        c["state"], c["state_reason"] = "covered_by_other", c["duplicate_basis"][0]
    elif k == "lead":
        c["state"] = "pending"
        c["state_reason"] = {
            "D2": "kandydat z listy odesłań (przeczytany, historia niesprawdzona w źródle); wymaga oceny",
            "D5": "wskazanie detektora D5 bez pozycji w raporcie; wymaga oceny",
            "D6": "wskazanie modelu (fala 5) bez dopasowanej pozycji D6; wymaga lektury",
        }.get(c["series"], "wskazanie bez rozstrzygnięcia")
    elif k in (
        "unrecognised",
        "verdict_unclassified",
        "note_unmatched",
        "summary_only",
    ):
        c["state"], c["state_reason"] = (
            "pending",
            "nierozpoznany element źródła; wymaga ręcznej klasyfikacji",
        )
    else:
        reason = "czeka na redakcję P03"
        if c["court_material"] == "primary":
            reason += "; dowodem jest orzeczenie (osobne opracowanie bez danych sprawy)"
        elif c["court_material"] == "in_title":
            reason += "; materiał orzeczniczy w nagłówku"
        elif c["court_material"] == "in_body":
            reason += "; materiał orzeczniczy w opisie"
        if c["duplicate_role"] == "member":
            reason += "; duplikat innej serii (zachowane osobne źródło)"
        if c["change"] == "missing_in_private":
            reason += "; brak w nowszym drzewie"
        c["state"], c["state_reason"] = "pending", reason


# ---------------------------------------------------------------- prior store


def read_prior(path):
    if not path:
        return None
    uri = "file:" + str(Path(path).resolve()) + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as con:
        rows = con.execute(
            "SELECT id, series, source_refs, status, eli, provision, label FROM findings"
        ).fetchall()
    return {
        "path": str(path),
        "sha256": sha_file(path),
        "records": [
            {
                "id": r[0],
                "series": r[1],
                "source_refs": json.loads(r[2] or "[]"),
                "status": r[3],
                "eli": r[4],
                "provision": r[5],
                "label": r[6],
            }
            for r in rows
        ],
    }


# ---------------------------------------------------------------- run


def collect(tree):
    col = Collector(tree)
    present = {f["file"] for f in tree["files"]}
    parse, _imported = importer_occurrences(col)
    col.importer_skipped = parse.skipped
    for name, series, role in SELECTED:
        if name not in present or name.endswith(".json"):
            continue
        walk_sections(col, name, series, role)
    return col


def unrecognised_sections(cols):
    return [
        {k: s[k] for k in ("tree", "file", "line", "level")}
        for col in cols
        for s in col.sections
        if s["class"] == "unrecognised"
    ]


def counters(cands, cols):
    """Per series: headings, numbered headings and candidates per kind, per tree."""
    out = {}
    for col in cols:
        for s in col.sections:
            row = out.setdefault(s["series"], {}).setdefault(col.label, Counter())
            row["headings"] += 1
            row[f"heading_class:{s['class']}"] += 1
            for k, v in s["items"].items():
                row[f"section_items:{k}"] += v
    for c in cands.values():
        series = c["series"]
        for label in ("public", "private"):
            if c["trees"][label]["present"]:
                row = out.setdefault(series, {}).setdefault(label, Counter())
                row[f"kind:{c['kind']}"] += 1
                row["occurrences"] += sum(
                    1 for o in c["occurrences"] if o["tree"] == label
                )
    return {s: {t: dict(v) for t, v in d.items()} for s, d in out.items()}


def public_view(c):
    return {k: v for k, v in c.items() if not k.startswith("_")}


def run(
    public,
    private,
    run_name,
    out_root,
    prior_findings=None,
    prior_export=None,
    now=None,
    overwrite=False,
):
    if not re.fullmatch(r"\w[\w.-]*", run_name):
        raise ValueError("run name: letters, digits, '.', '_' and '-' only")
    out = Path(out_root) / run_name / "inventory"
    own = overwrite and (out / "manifest.json").exists()
    if out.exists() and any(out.iterdir()) and not own:
        raise FileExistsError(
            f"{out} is not empty (use --overwrite for an earlier inventory output)"
        )
    now = now or datetime.now(UTC).replace(microsecond=0).isoformat()
    trees = [scan_tree(public, "public"), scan_tree(private, "private")]
    cols = [collect(t) for t in trees]
    prior = read_prior(prior_findings)
    export = (
        json.loads(Path(prior_export).read_text(encoding="utf-8"))
        if prior_export
        else None
    )
    cands = build(cols, prior, export)
    out.mkdir(parents=True, exist_ok=True)
    manifest = {
        "tool": VERSION,
        "run": run_name,
        "built_at": now,
        "selection": [{"file": n, "series": s, "role": r} for n, s, r in SELECTED],
        "not_selected_rules": [{"pattern": p, "reason": r} for p, r in NOT_SELECTED],
        "sources": [
            {
                "label": t["label"],
                "pin": t["pin"],
                "missing_selected": t["missing"],
                "selected_files": {
                    f["file"]: {"sha256": f["sha256"], "git": f["git"]}
                    for f in t["files"]
                    if f["selected"]
                },
            }
            for t in trees
        ],
        "prior_findings": {k: v for k, v in (prior or {}).items() if k != "records"}
        or None,
        "prior_export_report": {
            "path": str(prior_export),
            "sha256": sha_file(prior_export),
        }
        if prior_export
        else None,
    }
    for t in trees:
        t["root"] = str(t["root"])
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1, default=str),
        encoding="utf-8",
    )
    (out / "files.json").write_text(
        json.dumps(
            {t["label"]: t["files"] for t in trees}, ensure_ascii=False, indent=1
        ),
        encoding="utf-8",
    )
    with (out / "sections.jsonl").open("w", encoding="utf-8") as fh:
        for col in cols:
            for s in col.sections:
                fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    rank = {s: i for i, s in enumerate(SERIES_ORDER)}
    ordered = sorted(
        cands.values(),
        key=lambda c: (rank.get(c["series"], 99), c["kind"], F.natural(c["local_key"])),
    )
    with (out / "register.jsonl").open("w", encoding="utf-8") as fh:
        for c in ordered:
            fh.write(json.dumps(public_view(c), ensure_ascii=False) + "\n")
    problems = [{"tree": col.label, **p} for col in cols for p in col.problems]
    stats = {
        "counters": counters(cands, cols),
        "unrecognised_sections": unrecognised_sections(cols),
        "problems": problems,
        "importer_skipped": {col.label: col.importer_skipped for col in cols},
        "prior_unmapped": (prior or {}).get("unmapped", []),
    }
    (out / "stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    (out / "summary.md").write_text(
        summary(ordered, trees, cols, stats, manifest, prior, export), encoding="utf-8"
    )
    return out, ordered, stats


# ---------------------------------------------------------------- summary


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(x) for x in r) + " |" for r in rows]
    return "\n".join(lines)


def summary(cands, trees, cols, stats, manifest, prior, export):
    L = []
    L.append(f"# Inwentaryzacja znalezisk P02 · run {manifest['run']}\n")
    L.append(
        f"Narzędzie {VERSION}, zbudowano {manifest['built_at']}. Plik prywatny: zawiera odniesienia do materiału źródłowego.\n"
    )
    L.append("## Źródła\n")
    rows = []
    for t in trees:
        p = t["pin"]
        sel = [f for f in t["files"] if f["selected"]]
        rows.append(
            [
                t["label"],
                (p.get("commit") or "-")[:12],
                p.get("commit_date") or "-",
                "tak" if p.get("dirty") else "nie",
                ", ".join(p["selected_dirty"]) or "brak",
                len(t["files"]),
                len(sel),
                ", ".join(t["missing"]) or "brak",
            ]
        )
    L.append(
        table(
            [
                "drzewo",
                "commit",
                "data commita",
                "brudne drzewo",
                "wybrane pliki zmienione/nieśledzone",
                "plików",
                "wybranych",
                "brak wybranych",
            ],
            rows,
        )
    )
    L.append(
        "\nSumy SHA-256 wybranych plików: manifest.json. Klasyfikacja wszystkich plików: files.json.\n"
    )
    L.append("## Pliki niewybrane (tylko nazwy, nie otwierane)\n")
    rows = []
    for t in trees:
        c = Counter(f["reason"] for f in t["files"] if not f["selected"])
        for reason, n in sorted(c.items(), key=lambda x: -x[1]):
            rows.append([t["label"], reason, n])
    L.append(table(["drzewo", "powód", "plików"], rows))
    L.append("\n### Pliki pominięte przez importer D01 (publiczny snapshot)\n")
    pub = trees[0]
    c = Counter(f["importer_d01"] for f in pub["files"] if f["importer_d01"])
    now_sel = sorted(
        f["file"] for f in pub["files"] if f["importer_d01"] and f["selected"]
    )
    L.append(
        table(["powód importera", "plików"], sorted(c.items(), key=lambda x: -x[1]))
    )
    L.append(
        f"\nRazem pominiętych przez importer: {sum(c.values())}. Z nich teraz wybrane do inwentaryzacji: {', '.join(now_sel) or 'brak'}.\n"
    )

    L.append("## Liczniki per seria\n")
    L.append(
        "Wystąpienie = jedno miejsce w pliku (nagłówek pozycji, wiersz tabeli, rekord JSON, wpis w REPORT, kontrola cytatu, "
        "potwierdzenie). Kandydat = jedna pozycja serii po złączeniu wystąpień z wielu plików i obu drzew (wiersz rejestru). "
        "Unikalne znalezisko = kandydaci rodzaju finding/sub_finding po scaleniu duplikatów między seriami (grupa liczy się raz). "
        "Rekord publiczny = wiersz próbnego eksportu N03 (373 z 402 rekordów D01); nie jest celem liczbowym. "
        "Liczba nagłówków nie jest liczbą usterek: nagłówki obejmują też sekcje opisowe, a pozycje zbiorcze D10/D11 mają kilka usterek.\n"
    )
    kinds = list(KINDS) + ["note_matched"]
    header = (
        ["seria", "drzewo", "nagłówki", "numerowane nagł."] + kinds + ["wystąpienia"]
    )
    rows = []
    cnt = stats["counters"]
    for s in SERIES_ORDER:
        for label in ("public", "private"):
            row = cnt.get(s, {}).get(label)
            if not row:
                continue
            rows.append(
                [
                    s,
                    label,
                    row.get("headings", 0),
                    row.get("section_items:numbered_heading", 0),
                ]
                + [row.get(f"kind:{k}", 0) for k in kinds]
                + [row.get("occurrences", 0)]
            )
    L.append(table(header, rows))
    L.append("\n### Unikalne znaleziska\n")
    rows = []
    for label in ("public", "private"):
        fs = [
            c
            for c in cands
            if c["kind"] in ("finding", "sub_finding") and c["trees"][label]["present"]
        ]
        # a grouped item counts through its sub-findings
        parents = {c["parent_key"] for c in fs if c["parent_key"]}
        fs_units = [c for c in fs if c["candidate_key"] not in parents]
        groups = {c["duplicate_group"] or c["candidate_key"] for c in fs_units}
        rows.append(
            [
                label,
                len([c for c in fs if c["kind"] == "finding"]),
                len(fs_units),
                len(groups),
            ]
        )
    L.append(
        table(
            [
                "drzewo",
                "pozycje numerowane (finding)",
                "usterki (pozycje + podpozycje zamiast zbiorczych)",
                "unikalne po duplikatach",
            ],
            rows,
        )
    )

    L.append(
        "\n### Pozycje numerowane, zbiorcze i usterki (drzewo prywatne, a publiczne w nawiasie)\n"
    )
    rows = []
    for s in SERIES_ORDER:
        vals = []
        for label in ("private", "public"):
            fs = [c for c in cands if c["series"] == s and c["trees"][label]["present"]]
            num = [c for c in fs if c["kind"] == "finding"]
            subs = [c for c in fs if c["kind"] == "sub_finding"]
            grouped = {c["parent_key"] for c in subs}
            dup = [c for c in num if c["duplicate_role"] == "member"]
            units = len(num) - len(grouped) + len(subs)
            multi = sum(1 for c in subs if c["aggregate"])
            vals.append((len(num), len(grouped), len(subs), units, len(dup), multi))
        if not any(v[0] for v in vals):
            continue
        rows.append([s] + [f"{a} ({b})" for a, b in zip(vals[0], vals[1], strict=True)])
    L.append(
        table(
            [
                "seria",
                "pozycje (finding)",
                "w tym zbiorcze",
                "podpozycje",
                "usterki",
                "duplikaty innej serii",
                "podpozycje wieloaktowe",
            ],
            rows,
        )
    )
    cross = Counter(
        c["series"]
        for c in cands
        if c["kind"] in ("finding", "sub_finding")
        and any(
            o["kind"] in ("verdict_confirmation", "confirmation")
            and o["file"] != c["occurrences"][0]["file"]
            for o in c["occurrences"]
        )
    )
    related = sum(len(c["related"]) for c in cands) // 2
    agg = Counter(
        c["series"] for c in cands if c["aggregate"] and c["kind"] not in ("finding",)
    )
    L.append(
        f"\nKandydaci z potwierdzeniem lub odsyłaczem z innego pliku (wiele źródeł w jednym wierszu): {dict(cross)}. "
        f"Pary „możliwe, że powiązane” (ten sam akt i przepis, inna klasa usterki): {related}. "
        f"Elementy zbiorcze (jeden punkt listy obejmuje kilka przepisów lub aktów; do rozbicia w P03): {dict(agg)}.\n"
    )

    L.append("\n## Zmiany: publiczny snapshot → prywatne drzewo\n")
    rows = []
    for s in SERIES_ORDER:
        sc = [c for c in cands if c["series"] == s]
        if not sc:
            continue
        ch = Counter(c["change"] for c in sc)
        fch = Counter(
            c["change"] for c in sc if c["kind"] in ("finding", "sub_finding")
        )
        corr = sum(1 for c in sc if c["corrections"])
        rows.append(
            [
                s,
                ch.get("unchanged", 0),
                ch.get("changed", 0),
                ch.get("new_in_private", 0),
                ch.get("missing_in_private", 0),
                f"{fch.get('new_in_private', 0)}/{fch.get('changed', 0)}/{fch.get('missing_in_private', 0)}",
                corr,
            ]
        )
    L.append(
        table(
            [
                "seria",
                "bez zmian",
                "zmienione",
                "nowe",
                "usunięte (wycofane)",
                "w tym finding nowe/zm./usun.",
                "z korektą",
            ],
            rows,
        )
    )
    changed = [c for c in cands if c["change"] == "changed"]
    if changed:
        L.append("\nZmienione kandydaty (klucz, seria, ref, zmienione pliki):\n")
        for c in changed:
            L.append(
                f"- {c['candidate_key']} {c['series']} {c['ref']} ({', '.join(c['changed_files'])})"
            )
    L.append(
        "\nWycofania: kandydat obecny w publicznym, a nieobecny w prywatnym drzewie liczy się jako usunięty (wycofany). "
        "Źródła nie używają oznaczeń „odwołane”; korekty dat i podstaw wynikają z d3_date_audit.md i kwalifikatora „poprawione”.\n"
    )

    L.append("## Duplikaty między seriami\n")
    groups = defaultdict(list)
    for c in cands:
        if c["duplicate_group"]:
            groups[c["duplicate_group"]].append(c)
    rows = []
    for gid, ms in sorted(groups.items()):
        rows.append(
            [
                gid,
                " + ".join(f"{m['series']} {m['ref']}" for m in ms),
                "; ".join(sorted({b for m in ms for b in m["duplicate_basis"]})),
            ]
        )
    L.append(table(["grupa", "członkowie", "podstawa"], rows) if rows else "Brak.")
    covered = Counter(
        c["series"] for c in cands if c["kind"] == "lead" and c["source_duplicate_of"]
    )
    L.append(f"\nWskazania (lead) pokryte pozycjami: {dict(covered)}.\n")

    L.append("## Materiał orzeczniczy\n")
    rows = []
    for s in SERIES_ORDER:
        sc = [c for c in cands if c["series"] == s]
        if not sc:
            continue
        cm = Counter(c["court_material"] for c in sc)
        rows.append(
            [
                s,
                cm.get("primary", 0),
                cm.get("in_title", 0),
                cm.get("in_body", 0),
                cm.get("general_reference", 0),
                cm.get("none", 0),
            ]
        )
    L.append(
        table(
            ["seria", "dowód główny", "w nagłówku", "w treści", "tylko ogólne", "brak"],
            rows,
        )
    )
    L.append(
        "\nDowód główny: pozycja D9 (wada opisana w orzeczeniu). W nagłówku lub w treści: silne "
        "znaczniki sprawy (sygnatura, SAOS, portal, nazwany sąd powszechny, „sygn.”). Tylko ogólne: "
        "TK, SN lub NSA jako instytucje, wyroki TK ogłaszane jako akty, słowo „uzasadnienie”; bez "
        "danych jednostkowej sprawy, do sprawdzenia w P03.\n"
    )

    L.append("\n## Rozliczenie wcześniejszych pominięć\n")
    if prior:
        pe = Counter(
            c["prior"].get("public_export", "?").split(":")[0]
            for c in cands
            if c["prior"].get("d01_id")
        )
        d01 = {c["prior"]["d01_id"] for c in cands if c["prior"].get("d01_id")}
        L.append(
            f"- Rekordy D01 w poprzednim magazynie: {len(prior['records'])}; zmapowane na kandydatów: {len(d01)}; niezmapowane: {len(prior.get('unmapped', []))}."
        )
        L.append(f"- Kandydaci według stanu w próbnym eksporcie: {dict(pe)}.")
        for c in cands:
            p = c["prior"].get("public_export", "")
            if p.startswith(("omitted", "exported_redacted")) and c["series"] != "D9":
                L.append(f"  - {c['candidate_key']} {c['series']} {c['ref']}: {p}")
        d9 = [
            c
            for c in cands
            if c["series"] == "D9"
            and c["prior"].get("public_export", "").startswith("omitted")
        ]
        L.append(
            f"- D9 pominięte w eksporcie: {len(d9)} kandydatów (wszystkie obecne w rejestrze ze stanem pending)."
        )
    else:
        L.append("- Brak --prior-findings: rozliczenie D01 pominięte.")
    nonimp = Counter(
        (c["series"], c["kind"])
        for c in cands
        if not c["importer"]["imported"] and c["kind"] not in ("note_matched",)
    )
    L.append(
        "\nKandydaci, których importer D01 nie wczytuje (seria, rodzaj: liczba):\n"
    )
    for (s, k), n in sorted(nonimp.items()):
        L.append(f"- {s}, {k}: {n}")
    L.append("\n## Nierozpoznane sekcje i problemy parsera\n")
    un = stats["unrecognised_sections"]
    L.append(f"Nierozpoznane nagłówki: {len(un)}.")
    for u in un:
        L.append(f"- {u['tree']} {u['file']}:{u['line']} (poziom {u['level']})")
    pc = Counter((p["tree"], p.get("file"), p.get("reason")) for p in stats["problems"])
    L.append(f"\nProblemy parsera: {sum(pc.values())}.")
    for (t, f, r), n in sorted(pc.items(), key=str):
        L.append(f"- {t} {f}: {r} × {n}")
    L.append("\n## Stany\n")
    st = Counter((c["state"], c["kind"]) for c in cands)
    L.append(
        table(
            ["stan", "rodzaj", "kandydaci"],
            [[s, k, n] for (s, k), n in sorted(st.items())],
        )
    )
    L.append("\n## Schemat rejestru (register.jsonl)\n")
    L.append(", ".join(REGISTER_FIELDS) + ".\n")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument(
        "--public", required=True, help="public results snapshot (read-only)"
    )
    ap.add_argument(
        "--private", required=True, help="newer private results tree (read-only)"
    )
    ap.add_argument(
        "--run", required=True, help="run name, output in <out-root>/<run>/inventory"
    )
    ap.add_argument("--out-root", default="data/candidates/cleanup")
    ap.add_argument("--prior-findings", help="earlier findings.sqlite (opened mode=ro)")
    ap.add_argument(
        "--prior-export-report", help="report JSON of the trial public export"
    )
    ap.add_argument(
        "--overwrite", action="store_true", help="replace an earlier inventory output"
    )
    args = ap.parse_args(argv)
    out, cands, stats = run(
        args.public,
        args.private,
        args.run,
        args.out_root,
        args.prior_findings,
        args.prior_export_report,
        overwrite=args.overwrite,
    )
    kinds = Counter(c["kind"] for c in cands)
    print(f"inventory: {out}")
    print(f"candidates: {len(cands)} {dict(sorted(kinds.items()))}")
    print(
        f"unrecognised sections: {len(stats['unrecognised_sections'])}, parser problems: {len(stats['problems'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
