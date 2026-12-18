"""Public findings: the only path from reviewed records to a packageable findings file (P01).

The working findings.sqlite of a release (tools.findings import) holds private material:
correction history, court quotes, source paths, judgment records, manual reviews. It is
never packaged. A public findings file is built here from scratch out of two inputs:

1. public records, JSONL, one object per line with exactly the fields of RULES_VERSION
   (FINDINGS.md, "Publiczne znaleziska");
2. an approval list binding every record ID to the SHA-256 of its exact public content,
   the rules version and the acts release (units.sqlite, acts.sqlite).

Any missing approval, unknown rules version, hash or binding mismatch, field outside the
closed set or court, path or portal marker anywhere in a record (also nested) aborts the
build before the output exists. Rules 3 (S03) keep every field of rules 2 except the
internal status and the provenance of the private research (series, also_in, source_ref,
source_refs, source_revision, discovery_method: series and item numbers of private
reports, revisions of private sources, how an item was first found; S04) and add dates.source_checked (the day the wording was re-checked against
the acts release): a public record carries exactly one public label, LABEL, with the
shared DISCLAIMER; internal statuses and review decisions stay private (the approval
list, the editorial register). Editors still write rules 2 (INTERNAL_RULES, with status);
to_public converts such a record. Rules v2 (P03) add: an editorial class (law-reproducible
or interpretation hypothesis; items needing case facts never become records), a discovery
method (internal since S04), the full editorial text fields, opaque random IDs (never derivable from a source
series and number; the private ID map is not read here), the "editorial" series without
source references for re-authored items (internal since S04), and text checks against the release: every act,
unit, quote and quoted span must be found in the acts (findings.normalize). The marker
scanner is a safety net, not an anonymity guarantee. Meta also records the data licence
and attribution configured in tools/project.json. The output is a new SQLite file with three tables
(meta, findings and links: provision <-> finding resolved in the bound acts release, P04),
its own indexes, no free pages and no WAL/SHM sidecars. No status or review type is
stored anywhere in the file. verify_db re-checks all
of it on every read that matters: package build (with the approval list and the acts of
the release) and package install (without them, against the signed manifest).

    python -m tools.public_findings build RECORDS.jsonl --approvals A.json --release R --out NEW.sqlite
    python -m tools.public_findings verify PUBLIC.sqlite [--approvals A.json] [--release R]
    python -m tools.public_findings draft-approvals RECORDS.jsonl --release R \
        --review-type TYPE --by NAME [--at YYYY-MM-DD] --out A.json

draft-approvals writes a candidate list for the records exactly as they are, with the
review type the caller states (no default: an agent's editorial pass is never recorded as
a human review). The review type stays on that private list: the public file stores no
review type and no status. Nothing here reads a working findings file or any judgment
store.
"""

import argparse
import functools
import hashlib
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import findings
from tools.public_export import ABS_PATH, EMAIL, HOME_PATH
from tools.public_export import SIGNATURE as CASE_NUMBER

SCHEMA = "lexscope-public-findings-1"
APPROVALS_SCHEMA = "lexscope-public-findings-approvals-1"
RULES_VERSION = "public-findings-rules-3"
# Only the current rules are known: records, approvals and files under an older (or any
# other) rules version are refused, never reinterpreted.
KNOWN_RULES = (RULES_VERSION,)
# Editors' batch records (tools.findings_editorial): rules 2, with the internal status and
# without dates.source_checked. Never published as such: to_public converts them.
INTERNAL_RULES = "public-findings-rules-2"
# The one public label of every record and the shared information shown with it (S03).
LABEL = "Wykryte przez AI"
DISCLAIMER = (
    "Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji "
    "prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst."
)
BUILDER = "tools/public_findings.py"
APPLICATION_ID = 0x4C585046  # "LXPF" in the SQLite header: a page-level builder marker
# 1: rules 2 (status and review_type columns); 2: rules 3 with series and
# discovery_method columns; 3: rules 3 without them (S04). Older files are refused.
USER_VERSION = 3
REVIEW_TYPES = findings.REVIEW_LABELS
SIDECARS = ("-wal", "-shm", "-journal")
SQLITE_MAGIC = b"SQLite format 3\x00"

# ------------------------------------------------------------------ rules (closed set)

ID = re.compile(r"fd-[0-9a-f]{16}")
ELI = re.compile(r"(?:DU|MP)/\d{4}/\d{1,5}")
UNIT = re.compile(r"[\w/:.^§-]{1,200}")
HEX = re.compile(r"[0-9a-f]{64}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
WORD = re.compile(r"[a-z_]{1,60}")
REVISION = re.compile(
    r"[A-Za-z0-9._-]{1,64}@[0-9a-f]{7,64}(?:\+[A-Za-z0-9._-]{1,64}@[0-9a-f]{7,64}){0,7}"
)
HOSTS = r"(?:eli\.gov\.pl|isap\.sejm\.gov\.pl|api\.sejm\.gov\.pl|dziennikustaw\.gov\.pl|monitorpolski\.gov\.pl)"
URL = re.compile(r"https://" + HOSTS + r"/[A-Za-z0-9/._~%?&=:+-]{0,400}")
URL_ELI = re.compile(r"/(DU|MP)/(\d{4})/(\d{1,5})(?![\d])")
# Series of internal records (never public since S04). "editorial" holds re-authored items whose upstream item number must not
# be published (everything discovered through case law or touching a concrete case): no
# source reference, no other series, no report date. The other labels name a series of
# the upstream results and may carry its item reference (e.g. "D3 #12").
EDITORIAL = "editorial"
SOURCE_SERIES = ("quote_check", "D1", "D3", "D4", "D5", "D6", "D8", "D10", "D11", "M1")
SERIES = (*SOURCE_SERIES, EDITORIAL)
SOURCE_REF = re.compile(r"(quote_check|D(?:1|3|4|5|6|8|10|11)|M1)\b.{0,70}", re.DOTALL)
# How the editor verified the problem (evidence) and how it was first found (discovery,
# internal only: "case_law_analysis" would tell the public a record came from judgments).
TYPES = ("formal_date_test", "metadata_check", "quote_check", "text_comparison", "interpretation")  # fmt: skip
DISCOVERY = findings.DISCOVERY_LABELS  # one vocabulary for the builder and the reader
# P03 editorial classes that may be published. Class 3 (the problem cannot be stated or
# verified without the case) is never a public record: it stays on the private list.
CLASSES = findings.CLASS_LABELS
STATUSES = ("confirmed", "needs_review", "observation", "disputed")  # internal only
QUOTE_MATCHES = ("exact", "normalized")

# ------------------------------------------------------------------ scanner
# A backstop, not the control: regexes do not make a text anonymous. Editorial review
# (P03, tools/findings_editorial.py and its guide) is the control; the scanner only
# refuses what review must never let through. Two groups:
#
# HARD markers apply to every string, also to verified statutory quotes: signatures and
# case numbers, judgment portals and their names, paths, file names, e-mail addresses,
# links outside the official legal portals and the court series label.
#
# PROSE markers apply to the editor's own text, with quoted spans („…”, "…") left out:
# those spans must be verified statutory text of the record's acts (verify_text), and
# statutes do contain words such as "sąd" or "oskarżony". Relaxed against rules 1 on
# purpose, each with a test: "uzasadnienie projektu" (legislative material), the
# Constitutional Tribunal named together with a Dz.U./M.P./ELI address (its rulings are
# published as acts and appear in the ELI relation "Orzeczenie TK"), and general words
# such as "analiza orzecznictwa" (a discovery method, never a case). Still refused:
# other court names and courts with a place, "sygn.", judgment dates, parties, initials.
ADDRESS = re.compile(r"Dz\.\s?U\.|M\.\s?P\.|\b(?:DU|MP)/\d{4}/\d{1,5}\b|eli\.gov\.pl")
TRIBUNAL = re.compile(r"Trybunał\w*\s+Konstytucyjn\w*|\bTK\b")
SPANS = re.compile(r"„([^„”]+)”|\"([^\"]+)\"")
HARD = (
    ("signature", findings.SIGNATURE),
    ("case_number", CASE_NUMBER),
    (
        "judgment_source",
        re.compile(
            r"\bSAOS\b|saos\.org\.pl|orzeczenia\.[a-z.]*gov\.pl|\bCBOSA\b|juddges"
            r"|portal\w*\s+orzecz\w*|\bLEX\s+nr\b|\bLegalis\b",
            re.IGNORECASE,
        ),
    ),
    ("home_path", HOME_PATH),
    ("absolute_path", ABS_PATH),
    ("email", EMAIL),
    (
        "file_reference",
        re.compile(r"\b[\w.-]+\.(?:md|jsonl?|sqlite|py|csv|log|txt)\b", re.IGNORECASE),
    ),
    ("link_outside_legal_portals", re.compile(r"https?://(?!" + HOSTS + r"/)\S+")),
    ("court_series", re.compile(r"\bD9\b")),
)
PROSE = (
    (
        "court_name",
        re.compile(
            r"(?<!\bo\s)\b(?:Sąd\w*\s+(?:Najwyższ|Apelacyjn|Okręgow|Rejonow|Administracyjn|Wojskow)\w*"
            r"|Naczeln\w+\s+Sąd\w*|Wojewódzk\w+\s+Sąd\w*"
            r"|Krajow\w+\s+Izb\w+\s+Odwoławcz\w*|NSA|WSA|KIO|SN)\b"
        ),
    ),
    (
        "court_with_place",
        re.compile(
            r"\b[Ss]ąd\w*\s+(?:[A-Za-ząćęłńóśźżĄĆĘŁŃÓŚŹŻ]+\s+){0,3}w\s+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]+"
        ),
    ),
    (
        "judgment_word",
        re.compile(r"\bsygn\.|\bsygnatur\w*|\bjudykat\w*", re.IGNORECASE),
    ),
    (
        "legislative_material_only",
        re.compile(r"\buzasadnieni\w*+(?!\s+(?:do\s+)?projekt)", re.IGNORECASE),
    ),
    (
        "case_date",
        re.compile(
            r"\b(?:wyrok\w*|postanowieni\w*|orzeczeni\w*|uchwał\w*)\s+(?:\S+\s+){0,4}?z\s+"
            r"(?:dnia\s+)?\d{1,2}(?:\s+[a-ząćęłńóśźż]+\s+|\s*[./-]\s*\d{1,2}\s*[./-]\s*)\d{4}",
            re.IGNORECASE,
        ),
    ),
    (
        "party",
        re.compile(
            r"\b(?:powód|powod(?:a|owi|em|ów|owie)|powódk\w*|pozwan\w+|oskarżon\w+"
            r"|skarżąc\w+|apelując\w+|obwinion\w+|poszkodowan\w+)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "initials",
        re.compile(
            r"(?<![\w.])(?!(?:M\.\s?P|S\.\s?A|U\.\s?E|S\.\s?C)\.)[A-ZĄĆĘŁŃÓŚŹŻ]\.\s?[A-ZĄĆĘŁŃÓŚŹŻ]\.(?!\w)"
        ),
    ),
)


# Raw bytes of the file: markers without two-letter abbreviations (random page bytes).
RAW_MARKERS = (
    ("signature", findings.SIGNATURE),
    ("case_number", CASE_NUMBER),
    (
        "judgment_source",
        re.compile(r"\bSAOS\b|saos\.org\.pl|orzeczenia\.[a-z.]*gov\.pl", re.IGNORECASE),
    ),
    ("home_path", HOME_PATH),
)


def _tribunal_or_judgment(text):
    """The Constitutional Tribunal and "wyrok" pass only next to a Dz.U./M.P./ELI address
    (a ruling published as an act); any other judgment reference is refused."""
    out = []
    addressed = bool(ADDRESS.search(text))
    if TRIBUNAL.search(text) and not addressed:
        out.append("tribunal_without_address")
    if re.search(r"\bwyrok\w*", text, re.IGNORECASE) and not (
        addressed and TRIBUNAL.search(text)
    ):
        out.append("judgment_word")
    return out


@functools.cache
def project_identity():
    """(author, repository URL) from tools/project.json, or None without a config."""
    from tools import project

    try:
        cfg = project.load()
    except project.ProjectError:
        return None
    return cfg["author"], cfg["repository_url"]


def licence_meta():
    """meta.licence and meta.attribution of a new file, from tools/project.json."""
    from tools import project

    try:
        lic = project.data_licence(project.load())
    except project.ProjectError as e:
        raise PublicFindingsError(f"no data licence configured: {e}") from e
    return canonical({k: lic[k] for k in LICENCE_KEYS}), lic["attribution"]


def licence_problems(meta):
    """Shape of meta.licence and meta.attribution (any well-formed values pass)."""
    out = []
    try:
        lic = json.loads(meta.get("licence") or "")
    except ValueError:
        lic = None
    if (
        not isinstance(lic, dict)
        or set(lic) != set(LICENCE_KEYS)
        or not all(isinstance(lic[k], str) and lic[k].strip() for k in LICENCE_KEYS)
        or not LICENCE_URL.fullmatch(lic["licence_url"])
    ):
        out.append("meta.licence is not a well-formed licence record")
    line = meta.get("attribution") or ""
    m = ATTRIBUTION.fullmatch(line)
    if not m:
        out.append("meta.attribution is not a well-formed attribution line")
    else:
        rest = f"{m['name']}, {m['author']}"
        if (
            markers(rest, identity=False)
            or HOME_PATH.search(line)
            or EMAIL.search(line)
        ):
            out.append("meta.attribution: forbidden material")
    return out


def hard_markers(text, identity=True):
    found = [name for name, rx in HARD if rx.search(text)]
    ident = project_identity() if identity else None
    if ident and any(v and v.casefold() in text.casefold() for v in ident):
        found.append("project_identity")
    return found


def markers(text, identity=True):
    """Scanner hits in the editor's own text (quoted spans are checked against the acts
    by verify_text instead of the prose rules)."""
    found = hard_markers(text, identity)
    prose = SPANS.sub(" ", text)
    found += [name for name, rx in PROSE if rx.search(prose)]
    found += [m for m in _tribunal_or_judgment(prose) if m not in found]
    return found


# field: (kind, spec, required). Kinds: text (max length; editor's prose), statute (max
# length; verified statutory quote, hard markers only), match (regex), choice (values),
# list (item kind and spec), objects (closed field spec), object.
OPTIONAL, REQUIRED = False, True
QUOTE = {
    "text": ("statute", 1500, REQUIRED),
    "match": ("choice", QUOTE_MATCHES, REQUIRED),
    "unit_ids": ("list", ("match", UNIT), REQUIRED),
}
SOURCE = {"label": ("text", 200, REQUIRED), "url": ("match", URL, REQUIRED)}
EVIDENCE = {
    "type": ("choice", TYPES, REQUIRED),
    "detail": ("text", 2000, OPTIONAL),
    "scope": ("text", 60, OPTIONAL),
}
ABOUT = {"date": ("match", DAY, REQUIRED), "what": ("text", 300, OPTIONAL)}
# reported: upstream report dates; analysed: the original analysis; law_as_of: the as_of
# date of the acts release; source_checked (rules 3): the day the record's wording was
# re-checked against that release (never earlier than the analysis).
INTERNAL_DATES = {
    "reported": ("list", ("match", DAY), REQUIRED),
    "analysed": ("match", DAY, REQUIRED),
    "law_as_of": ("match", DAY, REQUIRED),
    "about": ("objects", ABOUT, REQUIRED),
}
DATES = {**INTERNAL_DATES, "source_checked": ("match", DAY, REQUIRED)}
PROVISION = {
    "eli": ("match", ELI, REQUIRED),
    "provision": ("text", 300, OPTIONAL),
    "label": ("text", 300, OPTIONAL),
    "unit_ids": ("list", ("match", UNIT), REQUIRED),
}
ACT_CHECKED = {
    "eli": ("match", ELI, REQUIRED),
    "wording": ("text", 400, REQUIRED),
    "version_category": ("match", WORD, OPTIONAL),
}
INTERNAL_FIELDS = {
    "id": ("match", ID, REQUIRED),
    "series": ("choice", SERIES, REQUIRED),
    "also_in": ("list", ("choice", SOURCE_SERIES), REQUIRED),
    "source_ref": ("text", 80, OPTIONAL),
    "source_refs": ("list", ("text", 80), REQUIRED),
    "editorial_class": ("choice", tuple(CLASSES), REQUIRED),
    "discovery_method": ("choice", tuple(DISCOVERY), REQUIRED),
    "title": ("text", 300, REQUIRED),
    "claim": ("text", 4000, REQUIRED),  # problem description
    "detail": ("text", 12000, REQUIRED),  # comparison of provisions
    "consequence": ("text", 3000, REQUIRED),
    "counter_argument": ("text", 3000, REQUIRED),
    "alternative_readings": ("list", ("text", 2000), REQUIRED),
    "how_to_verify": ("text", 3000, REQUIRED),
    "eli": ("match", ELI, REQUIRED),
    "act_title": ("text", 1000, REQUIRED),
    "provision": ("text", 300, OPTIONAL),
    "label": ("text", 300, OPTIONAL),
    "unit_id": ("match", UNIT, OPTIONAL),
    "fragment_id": ("match", HEX, OPTIONAL),
    "unit_candidates": ("list", ("match", UNIT), REQUIRED),
    "provisions": ("objects", PROVISION, REQUIRED),
    "acts_checked": ("objects", ACT_CHECKED, REQUIRED),
    "quotes": ("objects", QUOTE, REQUIRED),
    "quote_match": ("choice", (*QUOTE_MATCHES, "no_quote"), REQUIRED),
    "version_category": ("match", WORD, OPTIONAL),
    "sources": ("objects", SOURCE, REQUIRED),
    "dates": ("object", INTERNAL_DATES, REQUIRED),
    "verification_type": ("choice", TYPES, REQUIRED),
    "evidence": ("objects", EVIDENCE, REQUIRED),
    "caveats": ("list", ("text", 2000), REQUIRED),
    "qualifiers": ("list", ("choice", tuple(findings.QUALIFIERS)), REQUIRED),
    "status": ("choice", STATUSES, REQUIRED),
    "source_revision": ("match", REVISION, REQUIRED),
}
# Private fields of an internal record that never reach a public one (to_public): the
# internal status and the provenance of the private research (series, source series and
# numbers, revision of the private reports, discovery method: "editorial" groups exactly
# the items derived from court material, "case_law_analysis" names it). S04: a public
# record names no working material.
PRIVATE_FIELDS = (
    "status",
    "series",
    "also_in",
    "source_ref",
    "source_refs",
    "source_revision",
    "discovery_method",
)
# The public record (rules 3): no status, dates with source_checked.
FIELDS = {
    k: ("object", DATES, REQUIRED) if k == "dates" else v
    for k, v in INTERNAL_FIELDS.items()
    if k not in PRIVATE_FIELDS
}
SCHEMAS = {RULES_VERSION: FIELDS, INTERNAL_RULES: INTERNAL_FIELDS}
COLUMNS = tuple(FIELDS)
JSON_COLUMNS = tuple(
    k for k, (kind, _, _) in FIELDS.items() if kind in ("list", "objects", "object")
)
# The exact schema: sqlite_master must hold these statements and nothing else.
# links (P04): provision <-> finding, derived at build time from the cleaned rows and the
# acts release the file is bound to. One row per unit a record names (unit_id or
# fragment_id, provisions[].unit_ids, unit_candidates, quotes[].unit_ids), strongest link
# first: "direct" when the record names exactly that unit, "candidate" when it names
# several units with the same label (two "Art. 38a") or lists unit_candidates. fragment_id
# is the unit in this acts release, so the link works without identity.sqlite (the basic
# install has acts and findings only); same_label counts units of the act with the label,
# so a duplicate number stays visible also for a direct link.
LINK_VIA = ("unit_id", "fragment_id", "provision", "unit_candidates", "quote")
LINK_KINDS = ("direct", "candidate")
TABLES = (
    "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE findings(id TEXT PRIMARY KEY, "
    + ", ".join(f"{c} TEXT" for c in COLUMNS[1:])
    + ", content_sha256 TEXT NOT NULL)",
    (
        "CREATE TABLE links(finding_id TEXT NOT NULL, seq INTEGER NOT NULL, "
        "eli TEXT NOT NULL, label TEXT, unit_id TEXT NOT NULL, fragment_id TEXT NOT NULL, "
        "link TEXT NOT NULL, via TEXT NOT NULL, same_label INTEGER NOT NULL, "
        "PRIMARY KEY(finding_id, seq))"
    ),
)
LINK_COLUMNS = ("finding_id", "seq", "eli", "label", "unit_id", "fragment_id", "link", "via", "same_label")  # fmt: skip
INDEXES = (  # the reader filters by act, unit and verification type (tools.findings)
    "CREATE INDEX f_eli ON findings(eli)",
    "CREATE INDEX f_unit ON findings(unit_id)",
    "CREATE INDEX f_type ON findings(verification_type)",
    "CREATE INDEX l_unit ON links(unit_id)",
    "CREATE INDEX l_fragment ON links(fragment_id)",
)
META_KEYS = (
    "schema",
    "builder",
    "rules_version",
    "records",
    "approvals_sha256",
    "acts",
    "units_sha256",
    "release",
    "as_of",
    "summary",
    "label",
    "disclaimer",
    "note",
    "licence",
    "attribution",
)
# Licence of the published findings (owner decision, tools/project.json): meta.licence is
# canonical JSON of LICENCE_KEYS, meta.attribution the attribution line. verify_db checks
# their shape, not equality with today's configuration, so a later rename does not
# invalidate older files. The author and the repository address are allowed there only;
# in records they are refused (identity markers below).
LICENCE_KEYS = ("licence_id", "licence_url", "licence_scope")
LICENCE_URL = re.compile(r"https://creativecommons\.org/licenses/[a-z-]+/\d\.\d/")
ATTRIBUTION = re.compile(
    r"(?P<name>[^,\n]{1,80}), (?P<author>[^,\n@]{1,120}), "
    r"(?P<url>https://[A-Za-z0-9.-]+/[A-Za-z0-9._/-]{3,200}), CC BY \d\.\d"
)
NOTE = (
    f"Każdy rekord ma jedną etykietę: {LABEL}. "
    + DISCLAIMER
    + " Opisy napisano od nowa w redakcji automatycznej i zbudowano od zera bez historii "
    "roboczej, materiału orzeczniczego i ścieżek. Cytaty sprawdzono mechanicznie z "
    "tekstem aktów tego wydania; nie oznacza to potwierdzenia wady prawnej. Pozycje "
    "klasy 2 są hipotezami interpretacyjnymi, nie dowodem. Test formalny (także w Lean) "
    "sprawdza model danych, nie rozstrzyga o wadzie prawnej. Identyfikatory są losowe. "
    + findings.FORMAL_NOTE
    + " Nie jest to porada prawna."
)
# Mirrors tools.findings_inventory.KEY_SALT (asserted by a test): candidate keys of the
# private register must not reappear as public IDs either.
INVENTORY_KEY_SALT = "p02-candidate-v1"


class PublicFindingsError(ValueError):
    """The input or the file is not a verified public findings set."""


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_sha256(record):
    """SHA-256 of the exact public content of one record (all fields, canonical JSON)."""
    return hashlib.sha256(canonical(record).encode()).hexdigest()


@functools.cache
def derived_ids():
    """IDs a reader could compute from a series and an item number: the import IDs of
    tools.findings and the inventory candidate keys, for every series and numbers
    1-1999. Public IDs are random (tools.findings_editorial), so none may be in here."""
    out = set()
    for s in (*findings.ORDER, "D2", "D10", "D11"):
        for n in range(1, 2000):
            key = f"{s}|{n}"
            out.add(findings.finding_id(s, key))
            out.add("fd-" + findings.sha(INVENTORY_KEY_SALT + "\0" + key)[:16])
    return frozenset(out)


def _check(value, kind, spec, where, out):
    if kind in ("text", "statute"):
        if not isinstance(value, str) or not value.strip():
            out.append(f"{where}: expected non-empty text")
        elif len(value) > spec:
            out.append(f"{where}: longer than {spec} characters")
        else:
            found = markers(value) if kind == "text" else hard_markers(value)
            if found:
                out.append(f"{where}: forbidden material ({', '.join(found)})")
    elif kind == "match":
        if not isinstance(value, str) or not spec.fullmatch(value):
            out.append(f"{where}: invalid value")
        elif hard_markers(value):
            out.append(
                f"{where}: forbidden material ({', '.join(hard_markers(value))})"
            )
    elif kind == "choice":
        if value not in spec:
            out.append(f"{where}: {value!r} is not allowed")
    elif kind == "list":
        if not isinstance(value, list):
            out.append(f"{where}: expected a list")
            return
        for i, v in enumerate(value):
            _check(v, *spec, f"{where}[{i}]", out)
    elif kind == "objects":
        if not isinstance(value, list):
            out.append(f"{where}: expected a list of objects")
            return
        for i, v in enumerate(value):
            _object(v, spec, f"{where}[{i}]", out)
    elif kind == "object":
        _object(value, spec, where, out)


def _object(value, spec, where, out):
    if not isinstance(value, dict):
        out.append(f"{where}: expected an object")
        return
    extra = sorted(set(value) - set(spec))
    if extra:
        out.append(f"{where}: fields outside the public set: {', '.join(extra)}")
    for key, (kind, sub, required) in spec.items():
        if key not in value:
            out.append(f"{where}.{key}: missing")
            continue
        if value[key] is None and not required:
            continue
        _check(value[key], kind, sub, f"{where}.{key}", out)


def url_elis(record):
    out = set()
    for s in record["sources"]:
        m = URL_ELI.search(s["url"])
        if m:
            out.add(f"{m[1]}/{m[2]}/{int(m[3])}")
    return out


def record_elis(record):
    """Acts a record is about: its main act and every compared provision's act."""
    return list(
        dict.fromkeys([record["eli"], *(p["eli"] for p in record["provisions"])])
    )


def _consistency(rec, rid, out):
    """Cross-field rules of rules 2 and 3 (the record already has the closed shape)."""
    if rec["id"] in derived_ids():
        out.append(
            f"{rid}: id computable from a series and item number; use a random id"
        )
    # Series, source references and the discovery method exist in internal (rules 2)
    # records only: a public record never carries them (PRIVATE_FIELDS), so these rules
    # run in check_internal.
    if "series" in rec:
        _provenance(rec, rid, out)
    if rec["editorial_class"] == "interpretation_hypothesis":
        if rec["verification_type"] != "interpretation":
            out.append(
                f"{rid}: class 2 (hypothesis) needs verification_type interpretation"
            )
        # Internal (rules 2) only: a hypothesis is never marked confirmed.
        if "status" in rec and rec["status"] not in ("needs_review", "disputed"):
            out.append(f"{rid}: class 2 (hypothesis) is needs_review or disputed, never {rec['status']}")  # fmt: skip
        # Without a status the record itself must show it is open: at least two
        # different readings and an argument against (counter_argument is required).
        readings = {findings.fold(x).strip() for x in rec["alternative_readings"]}
        if len(rec["alternative_readings"]) < 2 or len(readings) < 2:
            out.append(f"{rid}: class 2 (hypothesis) states at least two different readings")  # fmt: skip
    elif rec["verification_type"] == "interpretation":
        out.append(f"{rid}: an interpretation is class 2 (interpretation_hypothesis)")
    _shape_rules(rec, rid, out)


def _provenance(rec, rid, out):
    """Rules of the private provenance of an internal record: series, source references
    and discovery method (the editorial series carries no source reference, other series
    or report date; items found through case law are always editorial)."""
    if rec["series"] == EDITORIAL:
        if rec["source_ref"] is not None or rec["source_refs"] or rec["also_in"]:
            out.append(
                f"{rid}: editorial records carry no source reference or other series"
            )
        if rec["dates"]["reported"]:
            out.append(f"{rid}: editorial records carry no report date")
    else:
        refs = [rec["source_ref"]] if rec["source_ref"] is not None else []
        for ref in refs + rec["source_refs"]:
            m = SOURCE_REF.fullmatch(ref)
            if not m:
                out.append(f"{rid}: source reference {ref!r} does not name a series")
        if rec["source_ref"] is not None:
            m = SOURCE_REF.fullmatch(rec["source_ref"])
            if m and m[1] != rec["series"]:
                out.append(f"{rid}: source_ref names another series than the record")
    if rec["discovery_method"] == "case_law_analysis" and rec["series"] != EDITORIAL:
        out.append(f"{rid}: items found through case law are kept as series editorial")


def _shape_rules(rec, rid, out):
    """Rules of the public content shared by rules 2 and 3: caveats, provisions, dates,
    acts and links, quotes."""
    if not rec["caveats"]:
        out.append(f"{rid}: caveats must state at least the limit of the evidence")
    if not rec["provisions"]:
        out.append(f"{rid}: provisions must list at least the main provision")
    checked_on = rec["dates"].get("source_checked")
    if checked_on is not None:
        if checked_on < rec["dates"]["analysed"]:
            out.append(f"{rid}: dates.source_checked precedes dates.analysed")
        if checked_on < rec["dates"]["law_as_of"]:
            out.append(f"{rid}: dates.source_checked precedes dates.law_as_of")
    elis = record_elis(rec)
    checked = {a["eli"] for a in rec["acts_checked"]}
    linked = url_elis(rec)
    for e in elis:
        if e not in checked:
            out.append(f"{rid}: acts_checked has no wording entry for {e}")
        if e not in linked:
            out.append(f"{rid}: sources have no ELI link for {e}")
    if rec["quotes"]:
        worst = "normalized" if any(q["match"] == "normalized" for q in rec["quotes"]) else "exact"  # fmt: skip
        if rec["quote_match"] != worst:
            out.append(f"{rid}: quote_match must be {worst} (the weakest quote match)")
    elif rec["quote_match"] != "no_quote":
        out.append(f"{rid}: quote_match must be no_quote without quotes")


def check_record(record, rules_version=RULES_VERSION, internal=False):
    """Problems of one public record under a rules version ([] when it may be published).
    Every field is required to be present (null where optional); no other field exists.
    Quotes against the act texts are checked separately (verify_text, needs a release).
    internal=True checks an editor's batch record under INTERNAL_RULES instead (it is
    never publishable as such; to_public converts it)."""
    if internal:
        rules_version = INTERNAL_RULES
    elif rules_version not in KNOWN_RULES:
        return [f"unknown rules version {rules_version!r}"]
    out = []
    if not isinstance(record, dict):
        return ["record: expected an object"]
    rid = record.get("id") if isinstance(record.get("id"), str) else "?"
    if not internal:
        private = _private_fields(record, rid)
        if private:
            return [private]
    _object(record, SCHEMAS[rules_version], rid, out)
    if not out:
        _consistency(record, rid, out)
    return out


def check_internal(record):
    """Problems of one editor's batch record (INTERNAL_RULES, with status)."""
    return check_record(record, internal=True)


def to_public(record, source_checked):
    """(public record, private fields) of an internal (rules 2) record: the internal
    status and the provenance of the private research (PRIVATE_FIELDS) are dropped and
    returned apart, dates.source_checked is set to the day the
    record's wording was re-checked against the acts release. Every other field,
    analysed and law_as_of included, is kept as it is. Pure: the input is not changed
    and nothing is validated beyond the shape needed here (check_record the result)."""
    if not isinstance(source_checked, str) or not DAY.fullmatch(source_checked):
        raise PublicFindingsError("source_checked must be a day YYYY-MM-DD")
    if not isinstance(record, dict) or not isinstance(record.get("dates"), dict):
        raise PublicFindingsError("to_public needs an internal record with dates")
    if "source_checked" in record["dates"]:
        raise PublicFindingsError(
            f"{record.get('id')}: already public (dates.source_checked present)"
        )
    public = json.loads(json.dumps(record))  # deep copy, JSON values only
    private = {"id": record.get("id")}
    for k in PRIVATE_FIELDS:
        if k in public:
            private[k] = public.pop(k)
    public["dates"]["source_checked"] = source_checked
    return public, private


# ------------------------------------------------------------------ act texts


class ActTexts:
    """Read-only unit texts of an acts release (units.sqlite, acts.sqlite and, for stable
    unit IDs, identity.sqlite), for verbatim checks of statutory quotes."""

    def __init__(self, release):
        self.root = Path(release)
        for name in ("units.sqlite", "acts.sqlite"):
            if not (self.root / name).is_file():
                raise PublicFindingsError(f"{self.root.name} has no {name}")
        with closing(_ro(self.root / "acts.sqlite")) as db:
            self.titles = dict(db.execute("SELECT eli, title FROM acts"))
        self._units, self._stable = {}, {}

    def units(self, eli):
        """Units of an act in order: [{id, label, body, norm}] (cached, small LRU)."""
        if eli not in self._units:
            with closing(_ro(self.root / "units.sqlite")) as db:
                rows = db.execute(
                    "SELECT id, label, body, flags FROM units WHERE eli=? ORDER BY seq",
                    (eli,),
                ).fetchall()
            self._units[eli] = [
                {"id": i, "label": lab, "body": b, "norm": findings.normalize(b),
                 "flags": json.loads(fl or "[]")}
                for i, lab, b, fl in rows
            ]  # fmt: skip
            if len(self._units) > 48:
                self._units.pop(next(iter(self._units)))
        return self._units[eli]

    def stable(self, eli):
        """{fragment_id: stable unit ID} for an act ({} without identity.sqlite)."""
        if eli not in self._stable:
            frags = [u["id"] for u in self.units(eli)]
            path = self.root / "identity.sqlite"
            got = {}
            if path.is_file() and frags:
                from tools import identity

                got = {k: v[0] for k, v in identity.annotate(path, frags).items()}
            self._stable[eli] = got
        return self._stable[eli]

    def find(self, text, elis):
        """(level, [fragment IDs]) of a quote in the units of these acts: "exact" when the
        text is in a unit as stored, "normalized" after the quote normalisation of
        tools.findings (whitespace, soft hyphens, typography, footnote markers, page
        footers); (None, []) when not found."""
        norm = findings.normalize(text)
        if not norm:
            return None, []
        pattern = findings.loose(text)
        exact, close = [], []
        for eli in elis:
            for u in self.units(eli):
                if text in u["body"]:
                    exact.append(u["id"])
                elif norm in u["norm"] or pattern.search(u["norm"]):
                    close.append(u["id"])
        if exact:
            return "exact", exact
        return ("normalized", close) if close else (None, [])

    def in_titles(self, text, elis):
        norm = findings.fold(findings.normalize(text))
        return any(norm in findings.fold(findings.normalize(self.titles.get(e) or "")) for e in elis)  # fmt: skip

    def resolve(self, uid, elis):
        """(eli, fragment ID, label, units of the act with that label) of a stable unit
        ID or a fragment ID among these acts; None when it is not a unit of them."""
        for eli in elis:
            if eli not in self.titles:
                continue
            units = self.units(eli)
            by_frag = {u["id"]: u for u in units}
            frag = uid if uid in by_frag else None
            if frag is None:
                frag = next((f for f, s in self.stable(eli).items() if s == uid), None)
            if frag is not None and frag in by_frag:
                label = by_frag[frag]["label"]
                same = sum(1 for u in units if u["label"] == label)
                return eli, frag, label, same
        return None


def _prose(rec):
    """(where, text) of every prose string of a record (quoted spans are checked here)."""
    for key, (kind, spec, _) in FIELDS.items():
        v = rec.get(key)
        if kind == "text" and isinstance(v, str):
            yield key, v
        elif kind == "list" and spec[0] == "text":
            for i, x in enumerate(v or []):
                yield f"{key}[{i}]", x
    for i, e in enumerate(rec.get("evidence") or []):
        if e.get("detail"):
            yield f"evidence[{i}].detail", e["detail"]
    for i, a in enumerate((rec.get("dates") or {}).get("about") or []):
        if a.get("what"):
            yield f"dates.about[{i}].what", a["what"]
    for i, a in enumerate(rec.get("acts_checked") or []):
        yield f"acts_checked[{i}].wording", a["wording"]
    for i, s in enumerate(rec.get("sources") or []):
        yield f"sources[{i}].label", s["label"]


def text_problems(rec, texts):
    """Problems of one (schema-valid) record against the act texts of a release: every
    act present, unit IDs real, every quote and every quoted span in the prose found
    verbatim (after normalisation) in the units of the record's acts."""
    rid, out = rec["id"], []
    elis = [e for e in record_elis(rec) if e in texts.titles]
    for e in record_elis(rec):
        if e not in texts.titles:
            out.append(f"{rid}: act {e} is not in the acts release")
    if not elis:
        return out

    def known(eli):
        stable = texts.stable(eli)
        return set(stable.values()) | {u["id"] for u in texts.units(eli)}

    if rec["eli"] in texts.titles:
        frags = {u["id"] for u in texts.units(rec["eli"])}
        if rec["fragment_id"] is not None and rec["fragment_id"] not in frags:
            out.append(
                f"{rid}: fragment_id is not a unit of {rec['eli']} in this release"
            )
        if rec["unit_id"] is not None and rec["unit_id"] not in known(rec["eli"]):
            out.append(f"{rid}: unit_id is not a unit of {rec['eli']} in this release")
    every = set().union(*(known(e) for e in elis))
    for i, p in enumerate(rec["provisions"]):
        if p["eli"] in texts.titles:
            bad = sorted(set(p["unit_ids"]) - known(p["eli"]))
            if bad:
                out.append(
                    f"{rid}: provisions[{i}] unit IDs not in this release: {bad[:3]}"
                )
    bad = sorted(set(rec["unit_candidates"]) - every)
    if bad:
        out.append(f"{rid}: unit_candidates not in this release: {bad[:3]}")
    for i, q in enumerate(rec["quotes"]):
        level, hits = texts.find(q["text"], elis)
        if level is None:
            out.append(
                f"{rid}: quotes[{i}] not found verbatim in the acts of the record"
            )
            continue
        if q["match"] == "exact" and level != "exact":
            out.append(f"{rid}: quotes[{i}] matches only after normalisation (match normalized)")  # fmt: skip
        ids = set(hits)
        for e in elis:
            stable = texts.stable(e)
            ids |= {stable[h] for h in hits if h in stable}
        bad = sorted(set(q["unit_ids"]) - ids)
        if bad:
            out.append(f"{rid}: quotes[{i}] is not in the units it names: {bad[:3]}")
    for where, text in _prose(rec):
        for m in SPANS.finditer(text):
            span = (m[1] or m[2]).strip()
            if not span:
                continue
            level, _ = texts.find(span, elis)
            if level is None and not texts.in_titles(span, elis):
                out.append(
                    f"{rid}: {where}: quoted text not found in the acts of the record "
                    f"(«{span[:50]}»): quote only verified statutory text"
                )
    return out


def verify_text(records, release):
    """Problems of all records against the act texts of the release ([] when clean)."""
    texts = release if isinstance(release, ActTexts) else ActTexts(release)
    out = []
    for rec in records:
        out += text_problems(rec, texts)
    return out


# ------------------------------------------------------------------ provision links


def link_plan(rec):
    """[(unit ID, via, group)] of a record in link order, one entry per unit (first
    mention wins). group is the units named together in one provision or quote (link kind
    needs their labels, link_rows); None for unit_id, fragment_id and unit_candidates.
    Release-independent: verify_db checks it without the acts."""
    out, seen = [], set()

    def add(uid, via, group=None):
        if uid not in seen:
            seen.add(uid)
            out.append((uid, via, group))

    if rec["unit_id"]:
        add(rec["unit_id"], "unit_id")
    elif rec["fragment_id"]:
        add(rec["fragment_id"], "fragment_id")
    for p in rec["provisions"]:
        for uid in p["unit_ids"]:
            add(uid, "provision", tuple(p["unit_ids"]))
    for uid in rec["unit_candidates"]:
        add(uid, "unit_candidates")
    for q in rec["quotes"]:
        for uid in q["unit_ids"]:
            add(uid, "quote", tuple(q["unit_ids"]))
    return out


def link_rows(rec, texts):
    """Link rows (LINK_COLUMNS) of one record against an acts release. A unit is a
    candidate when the record lists it among unit_candidates, or names it in one
    provision or quote together with another unit of the same label (duplicate
    numbering: the record could not tell which one); otherwise direct. Raises when a
    unit is not in the acts (verify_text refuses such records first)."""
    elis = record_elis(rec)
    rows, resolved = [], {}

    def res(uid):
        if uid not in resolved:
            found = texts.resolve(uid, elis)
            if found is None:
                raise PublicFindingsError(f"{rec['id']}: unit {uid} is not in the acts")
            resolved[uid] = found
        return resolved[uid]

    for seq, (uid, via, group) in enumerate(link_plan(rec)):
        eli, frag, label, same = res(uid)
        if via == "unit_candidates":
            kind = "candidate"
        elif group and len(group) > 1:
            twins = [g for g in group if g != uid and res(g)[0] == eli and res(g)[2] == label]  # fmt: skip
            kind = "candidate" if twins else "direct"
        else:
            kind = "direct"
        rows.append((rec["id"], seq, eli, label, uid, frag, kind, via, same))
    return rows


def link_problems(rec, rows):
    """Release-independent checks of the stored link rows of one record."""
    rid, out = rec["id"], []
    plan = link_plan(rec)
    if [(r["seq"], r["unit_id"], r["via"]) for r in rows] != [
        (i, u, v) for i, (u, v, _) in enumerate(plan)
    ]:
        return [f"{rid}: links differ from the units the record names"]
    for r in rows:
        if r["link"] not in LINK_KINDS:
            out.append(f"{rid}: unknown link kind")
        elif r["via"] == "unit_candidates" and r["link"] != "candidate":
            out.append(f"{rid}: unit_candidates are candidate links")
        elif r["via"] in ("unit_id", "fragment_id") and r["link"] != "direct":
            out.append(f"{rid}: the record's own unit is a direct link")
        if not isinstance(r["eli"], str) or not ELI.fullmatch(r["eli"]):
            out.append(f"{rid}: link without a valid act")
        if not isinstance(r["fragment_id"], str) or not HEX.fullmatch(r["fragment_id"]):
            out.append(f"{rid}: link without a fragment of the acts")
        if not isinstance(r["same_label"], int) or r["same_label"] < 1:
            out.append(f"{rid}: link same_label must count at least the unit")
        if r["label"] is not None and (
            not isinstance(r["label"], str)
            or len(r["label"]) > 300
            or hard_markers(r["label"])
        ):
            out.append(f"{rid}: link label is not a unit label")
    return out


def link_summary(rows):
    """Counts of link rows for meta.summary and the candidate report."""
    by_finding = {}
    for r in rows:
        by_finding.setdefault(r[0], []).append(r)
    return {
        "rows": len(rows),
        "direct": sum(1 for r in rows if r[6] == "direct"),
        "candidate": sum(1 for r in rows if r[6] == "candidate"),
        "units": len({r[5] for r in rows}),
        "findings_linked": len(by_finding),
        "findings_with_candidates": sum(
            1 for rs in by_finding.values() if any(r[6] == "candidate" for r in rs)
        ),
        "duplicate_label_links": sum(1 for r in rows if r[8] > 1),
    }


# ------------------------------------------------------------------ approval list


def load_approvals(path):
    """The approval list ({id: entry}). Raises PublicFindingsError on any defect."""
    if path is None:
        raise PublicFindingsError("no approval list: public findings need --approvals")
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise PublicFindingsError(f"approval list {path.name} unreadable: {e}") from e
    if not isinstance(data, dict) or data.get("schema") != APPROVALS_SCHEMA:
        raise PublicFindingsError(f"approval list {path.name}: unknown schema")
    if set(data) != {"schema", "approved"} or not isinstance(data["approved"], list):
        raise PublicFindingsError("approval list: fields are schema and approved only")
    out, problems = {}, []
    # Rules 3: an approval binds id, exact content, rules and acts release; the content
    # hash already binds the content, so no source revision (private provenance, S04).
    # Any other key (an older source_revision included) is refused, never ignored.
    keys = {"id", "content_sha256", "rules_version", "acts_release", "review"}
    for i, e in enumerate(data["approved"]):
        where = f"approved[{i}]"
        if not isinstance(e, dict):
            problems.append(f"{where}: expected an object")
            continue
        if set(e) != keys:
            unknown = sorted(set(e) - keys)
            missing = sorted(keys - set(e))
            problems.append(
                f"{where}: fields must be {', '.join(sorted(keys))}"
                + (f" (unknown: {', '.join(unknown)})" if unknown else "")
                + (f" (missing: {', '.join(missing)})" if missing else "")
            )
            continue
        if not isinstance(e["id"], str) or not ID.fullmatch(e["id"]):
            problems.append(f"{where}: invalid id")
        elif e["id"] in out:
            problems.append(f"{where}: {e['id']} approved twice")
        if not isinstance(e["content_sha256"], str) or not HEX.fullmatch(e["content_sha256"]):  # fmt: skip
            problems.append(f"{where}: invalid content_sha256")
        if e["rules_version"] not in KNOWN_RULES:
            problems.append(f"{where}: unknown rules version {e['rules_version']!r}")
        acts = e["acts_release"]
        if (
            not isinstance(acts, dict)
            or set(acts) != {"units.sqlite", "acts.sqlite"}
            or not all(isinstance(v, str) and HEX.fullmatch(v) for v in acts.values())
        ):
            problems.append(f"{where}: acts_release needs units.sqlite and acts.sqlite SHA-256")  # fmt: skip
        r = e["review"]
        if not isinstance(r, dict) or not {"type", "by", "at"} <= set(r) <= {"type", "by", "at", "note"}:  # fmt: skip
            problems.append(f"{where}: review needs type, by, at (note optional)")
        elif r["type"] not in REVIEW_TYPES:
            problems.append(f"{where}: review type must be one of {', '.join(REVIEW_TYPES)}")  # fmt: skip
        elif not isinstance(r["by"], str) or not r["by"].strip() or not isinstance(r["at"], str) or not DAY.fullmatch(r["at"]):  # fmt: skip
            problems.append(f"{where}: review by and at (YYYY-MM-DD) required")
        if isinstance(e.get("id"), str):
            out.setdefault(e["id"], e)
    if problems:
        raise PublicFindingsError("approval list: " + "; ".join(problems[:10]))
    return out


def approval_problems(rid, digest, approval, acts):
    """Why one record's approval does not cover it ([] when it does)."""
    if approval is None:
        return [f"{rid}: no approval decision"]
    out = []
    if approval["content_sha256"] != digest:
        out.append(f"{rid}: content differs from the approved content")
    if approval["rules_version"] != RULES_VERSION:
        out.append(f"{rid}: approved under rules {approval['rules_version']}")
    if acts is not None and approval["acts_release"] != acts:
        out.append(f"{rid}: approved for another acts release")
    return out


def approvals_digest(rows):
    """Digest of (id, content SHA-256) of every published row (the review type stays
    on the private approval list)."""
    return hashlib.sha256(canonical(sorted(rows)).encode()).hexdigest()


def acts_of(release):
    """The acts release the findings are bound to (same digests as package compat)."""
    release = Path(release)
    out = {}
    for name in ("units.sqlite", "acts.sqlite"):
        if not (release / name).is_file():
            raise PublicFindingsError(f"{release.name} has no {name}")
        with (release / name).open("rb") as f:
            out[name] = hashlib.file_digest(f, "sha256").hexdigest()
    return out


# ------------------------------------------------------------------ build


def load_records(path):
    path = Path(path)
    with path.open("rb") as f:
        if f.read(16) == SQLITE_MAGIC:
            raise PublicFindingsError(
                f"{path.name} is an SQLite file: records are JSONL in the public schema; "
                "a findings database is never an input"
            )
    records = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise PublicFindingsError(f"{path.name}:{n}: not JSON ({e})") from e
    if not records:
        raise PublicFindingsError(f"{path.name}: no records")
    return records


def _validate(records, approvals, acts):
    problems, seen, rows = [], set(), []
    for rec in records:
        found = check_record(rec)
        if found:
            problems += found
            continue
        rid = rec["id"]
        if rid in seen:
            problems.append(f"{rid}: duplicate id")
            continue
        seen.add(rid)
        digest = content_sha256(rec)
        approval = approvals.get(rid)
        problems += approval_problems(rid, digest, approval, acts)
        if approval is not None:
            rows.append((rec, digest, approval["review"]["type"]))
    if problems:
        raise PublicFindingsError(
            f"{len(problems)} problem(s), nothing written: " + "; ".join(problems[:10])
        )
    return rows


def _private_fields(rec, rid):
    """The problem of a record that is still internal (rules 2) or carries private
    fields (status, source provenance), or None."""
    private = [k for k in PRIVATE_FIELDS if k in rec]
    if not private:
        return None
    return (
        f"{rid}: internal field(s) {', '.join(private)} in a public record "
        f"({INTERNAL_RULES} is not publishable; convert with to_public)"
    )


def _summary(records, links=()):
    def split(field):
        out = {}
        for r in records:
            out.setdefault(r[field], {"raw": 0, "distinct": 0})
            out[r[field]]["raw"] += 1
            out[r[field]]["distinct"] += 1
        return out

    return {
        "raw_occurrences": len(records),
        "distinct_findings": len(records),
        "verification_types": split("verification_type"),
        "editorial_classes": dict(Counter(r["editorial_class"] for r in records)),
        "quote_match": dict(Counter(r["quote_match"] for r in records)),
        "with_unit_id": sum(1 for r in records if r["unit_id"]),
        "with_eli": sum(1 for r in records if r["eli"]),
        "possibly_same_pairs": 0,
        "unparsed": 0,
        "links": link_summary(links),
    }


def no_sidecars(path):
    for s in SIDECARS:
        side = Path(str(path) + s)
        if side.exists() or side.is_symlink():
            raise PublicFindingsError(f"{side.name} beside {Path(path).name}: refused")


def build(records_path, approvals_path, release, out, now=None):
    """Write a new public findings file. Nothing is written unless every record is in the
    closed public schema and covered by its approval for these acts."""
    out = Path(out)
    if out.exists() or out.is_symlink():
        raise PublicFindingsError(f"{out} exists; the public file is always new")
    no_sidecars(out)
    approvals = load_approvals(approvals_path)
    records = load_records(records_path)
    acts = acts_of(release)
    rows = _validate(records, approvals, acts)
    texts = ActTexts(release)
    problems = verify_text([r for r, _, _ in rows], texts)
    if problems:
        raise PublicFindingsError(
            f"{len(problems)} problem(s), nothing written: " + "; ".join(problems[:10])
        )
    links = [x for r, _, _ in rows for x in link_rows(r, texts)]
    licence, attribution = licence_meta()
    at = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta = {
        "schema": SCHEMA,
        "builder": BUILDER,
        "rules_version": RULES_VERSION,
        "records": str(len(rows)),
        "approvals_sha256": approvals_digest([[r["id"], d] for r, d, _ in rows]),
        "acts": canonical(acts),
        "units_sha256": findings.units_sha(Path(release)) or "",
        "release": Path(release).resolve().name,
        "as_of": at,
        "summary": canonical(_summary([r for r, _, _ in rows], links)),
        "label": LABEL,
        "disclaimer": DISCLAIMER,
        "note": NOTE,
        "licence": licence,
        "attribution": attribution,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    for p in [tmp] + [Path(str(tmp) + s) for s in SIDECARS]:
        p.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(tmp, isolation_level=None)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute(f"PRAGMA user_version={USER_VERSION}")
            db.execute("BEGIN")
            for sql in TABLES:
                db.execute(sql)
            cols = (*COLUMNS, "content_sha256")
            insert = f"INSERT INTO findings({','.join(cols)}) VALUES({','.join('?' * len(cols))})"  # fmt: skip
            for rec, digest, _ in rows:
                db.execute(
                    insert,
                    [
                        canonical(rec[c]) if c in JSON_COLUMNS else rec[c]
                        for c in COLUMNS
                    ]
                    + [digest],
                )
            db.executemany(
                f"INSERT INTO links({','.join(LINK_COLUMNS)}) VALUES({','.join('?' * len(LINK_COLUMNS))})",
                links,
            )
            for sql in INDEXES:  # built from the cleaned rows only
                db.execute(sql)
            db.executemany("INSERT INTO meta VALUES(?,?)", list(meta.items()))
            db.execute("COMMIT")
            db.execute("VACUUM")  # this new file only: no free pages, packed b-trees
        no_sidecars(tmp)
        info = verify_db(tmp, approvals, acts, texts)
        with tmp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    return {
        "output": str(out),
        "records": info["records"],
        "rules_version": RULES_VERSION,
        "approvals_sha256": info["approvals_sha256"],
        # From the private approval list, for the caller only: never in the file.
        "review": dict(Counter(t for _, _, t in rows)),
        "unused_approvals": sorted(set(approvals) - set(info["ids"])),
        "links": link_summary(links),
        "sha256": _sha_file(out),
    }


def _sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


# ------------------------------------------------------------------ verification


def _ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def verify_db(path, approvals=None, acts=None, release=None):
    """Re-check a public findings file completely, read-only. With approvals, every row
    must be approved for its exact content; with acts, the file must be bound to them;
    with release (a directory or ActTexts), every link row is recomputed from the acts.
    Returns a summary; raises PublicFindingsError naming the first defects."""
    path = Path(path)
    name = path.name
    if path.is_symlink() or not path.is_file():
        raise PublicFindingsError(f"{name}: not a regular file")
    no_sidecars(path)
    with path.open("rb") as f:
        head = f.read(100)
    if not head.startswith(SQLITE_MAGIC):
        raise PublicFindingsError(f"{name}: not an SQLite file")
    if head[18:20] != b"\x01\x01":  # WAL mode files are working files, never public
        raise PublicFindingsError(f"{name}: journal mode is not the public one (WAL?)")
    if int.from_bytes(head[68:72], "big") != APPLICATION_ID:
        raise PublicFindingsError(
            f"{name} is not a public findings file built by {BUILDER} (no builder "
            "marker): working findings are never packaged; build the public file with "
            "python -m tools.public_findings build (FINDINGS.md)"
        )
    problems = []
    try:
        with closing(_ro(path)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise PublicFindingsError(f"{name}: integrity_check failed")
            if db.execute("PRAGMA freelist_count").fetchone()[0] != 0:
                problems.append("free pages present")
            if db.execute("PRAGMA user_version").fetchone()[0] != USER_VERSION:
                problems.append("unknown user_version")
            master = set(
                db.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master"
                ).fetchall()
            )
            want = {("table", "meta", "meta", TABLES[0])}
            want.add(("index", "sqlite_autoindex_meta_1", "meta", None))
            want.add(("table", "findings", "findings", TABLES[1]))
            want.add(("index", "sqlite_autoindex_findings_1", "findings", None))
            want.add(("table", "links", "links", TABLES[2]))
            want.add(("index", "sqlite_autoindex_links_1", "links", None))
            for sql in INDEXES:
                want.add(("index", sql.split()[2], sql.split()[4].split("(")[0], sql))
            if master != want:
                extra = sorted(f"{t} {n}" for t, n, _, _ in master - want)
                lost = sorted(f"{t} {n}" for t, n, _, _ in want - master)
                problems.append(
                    f"schema outside the closed set (extra: {extra}, missing: {lost})"
                )
                raise PublicFindingsError(f"{name}: " + "; ".join(problems))
            meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT * FROM findings ORDER BY rowid").fetchall()
            stored = db.execute(
                "SELECT * FROM links ORDER BY finding_id, seq"
            ).fetchall()
    except sqlite3.Error as e:
        raise PublicFindingsError(f"{name}: SQLite refuses to read it: {e}") from e
    if set(meta) != set(META_KEYS):
        problems.append(f"meta keys outside the closed set: {sorted(set(meta) ^ set(META_KEYS))}")  # fmt: skip
    if meta.get("schema") != SCHEMA or meta.get("builder") != BUILDER:
        problems.append("schema or builder marker missing")
    if meta.get("rules_version") not in KNOWN_RULES:
        problems.append(f"unknown rules version {meta.get('rules_version')!r}")
    if meta.get("label") != LABEL:
        problems.append(f"meta.label must be {LABEL!r}")
    if meta.get("disclaimer") != DISCLAIMER:
        problems.append("meta.disclaimer is not the shared information")
    for key in ("release", "as_of", "units_sha256"):
        found = markers(meta.get(key) or "")
        if found:
            problems.append(f"meta.{key}: forbidden material ({', '.join(found)})")
    problems += licence_problems(meta)
    digests, ids = [], []
    by_finding = {}
    for r in stored:
        by_finding.setdefault(r["finding_id"], []).append(r)
    texts = None
    if release is not None:
        texts = release if isinstance(release, ActTexts) else ActTexts(release)
    for row in rows:
        rec = {}
        try:
            for c in COLUMNS:
                rec[c] = json.loads(row[c]) if c in JSON_COLUMNS else row[c]
        except (TypeError, ValueError):
            problems.append(f"{row['id']}: undecodable JSON column")
            continue
        bad = check_record(rec, meta.get("rules_version"))
        problems += bad
        digest = content_sha256(rec)
        if row["content_sha256"] != digest:
            problems.append(f"{rec['id']}: stored content hash does not match the row")
        if approvals is not None:
            approval = approvals.get(rec["id"])
            problems += approval_problems(rec["id"], digest, approval, acts)
        digests.append([rec["id"], digest])
        ids.append(rec["id"])
        mine = by_finding.pop(rec["id"], [])
        found = link_problems(rec, mine) if not bad else []
        problems += found
        if texts is not None and not found and not bad:
            try:
                want_links = link_rows(rec, texts)
            except PublicFindingsError as e:
                problems.append(str(e))
            else:
                if [tuple(r) for r in mine] != want_links:
                    problems.append(f"{rec['id']}: links differ from the acts release")
    if by_finding:
        problems.append(f"links of findings that are not in the file: {sorted(by_finding)[:3]}")  # fmt: skip
    if meta.get("records") != str(len(rows)):
        problems.append("meta.records does not match the rows")
    if meta.get("approvals_sha256") != approvals_digest(digests):
        problems.append("meta.approvals_sha256 does not match the rows")
    if acts is not None and meta.get("acts") != canonical(acts):
        problems.append("bound to another acts release")
    raw = path.read_bytes().decode("utf-8", "replace")
    for kind, rx in RAW_MARKERS:
        if rx.search(raw):
            problems.append(f"raw file bytes carry {kind}")
    if problems:
        raise PublicFindingsError(
            f"{name}: {len(problems)} problem(s): " + "; ".join(problems[:10])
        )
    return {
        "schema": SCHEMA,
        "rules_version": meta["rules_version"],
        "records": len(rows),
        "approvals_sha256": meta["approvals_sha256"],
        "acts": json.loads(meta["acts"]),
        "ids": ids,
        "links": len(stored),
    }


def package_compat(info):
    """What a findings package manifest records about its verified public file."""
    return {
        k: info[k] for k in ("schema", "rules_version", "records", "approvals_sha256")
    }


def staged_problems(payload, manifest):
    """Install-time check of a staged findings payload against its signed manifest."""
    payload = Path(payload)
    names = sorted(f["path"] for f in manifest["files"])
    if names != ["findings.sqlite"]:
        return [f"findings package must hold findings.sqlite only, not {names}"]
    on_disk = sorted(
        p.relative_to(payload).as_posix() for p in payload.rglob("*") if not p.is_dir()
    )
    if on_disk != names:
        return [f"findings payload holds extra files: {on_disk}"]
    want = (manifest.get("compat") or {}).get("public_findings")
    if not isinstance(want, dict) or want.get("schema") != SCHEMA:
        return ["findings package was not built from a verified public findings file"]
    try:
        info = verify_db(payload / "findings.sqlite")
    except PublicFindingsError as e:
        return [str(e)]
    if package_compat(info) != want:
        return ["findings.sqlite differs from what the package manifest declares"]
    return []


def draft_approvals(records_path, release, review_type, by, at=None):
    """A candidate approval list for the records as they are (the caller states the real
    review type; there is no default)."""
    if review_type not in REVIEW_TYPES:
        raise PublicFindingsError(
            f"review type must be one of {', '.join(REVIEW_TYPES)}"
        )
    if not by or not by.strip():
        raise PublicFindingsError("--by is required")
    at = at or datetime.now(UTC).strftime("%Y-%m-%d")
    acts = acts_of(release)
    records = load_records(records_path)
    problems = [p for rec in records for p in check_record(rec)]
    if not problems:
        problems = verify_text(records, release)
    if problems:
        raise PublicFindingsError("records: " + "; ".join(problems[:10]))
    return {
        "schema": APPROVALS_SCHEMA,
        "approved": [
            {
                "id": rec["id"],
                "content_sha256": content_sha256(rec),
                "rules_version": RULES_VERSION,
                "acts_release": acts,
                "review": {"type": review_type, "by": by, "at": at},
            }
            for rec in records
        ],
    }


# ------------------------------------------------------------------ CLI


def main(argv=None):
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="new public findings file from approved records")
    b.add_argument("records", type=Path, help="public records, JSONL")
    b.add_argument("--approvals", type=Path, required=True)
    b.add_argument("--release", type=Path, required=True, help="acts release (read)")
    b.add_argument("--out", type=Path, required=True, help="new SQLite file")
    v = sub.add_parser("verify", help="re-check a public findings file (read-only)")
    v.add_argument("db", type=Path)
    v.add_argument("--approvals", type=Path)
    v.add_argument("--release", type=Path)
    d = sub.add_parser("draft-approvals", help="candidate approval list for records")
    d.add_argument("records", type=Path)
    d.add_argument("--release", type=Path, required=True)
    d.add_argument("--review-type", required=True, choices=tuple(REVIEW_TYPES))
    d.add_argument("--by", required=True)
    d.add_argument("--at")
    d.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    try:
        if a.cmd == "build":
            result = build(a.records, a.approvals, a.release, a.out)
        elif a.cmd == "verify":
            approvals = load_approvals(a.approvals) if a.approvals else None
            acts = acts_of(a.release) if a.release else None
            result = verify_db(a.db, approvals, acts)
            result["ids"] = len(result["ids"])
        else:
            if a.out.exists():
                raise PublicFindingsError(f"{a.out} exists")
            data = draft_approvals(a.records, a.release, a.review_type, a.by, a.at)
            a.out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")  # fmt: skip
            result = {"output": str(a.out), "approved": len(data["approved"])}
    except (PublicFindingsError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
