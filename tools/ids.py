"""Typed identifiers at the interface boundary (MCP.md, "Identyfikatory").

Fragment IDs, PDF page IDs and sample article IDs are all 64 hex characters, so a bare
hex string does not say what it names. MCP results carry explicit forms that say their
kind, and every interface accepts them. Older bare forms stay accepted where they were
accepted before (CLI, web, get_article), so existing links and scripts keep working.

| kind            | form                                   | read by                |
| --------------- | -------------------------------------- | ---------------------- |
| act             | DU/2010/857                            | list_units, act_history, get_notice |
| unit            | DU/2010/857:art-38a, ...:art-38a:2     | get_unit, unit_history |
| fragment        | fragment:<64 hex>                      | get_unit (alias of a unit in one revision) |
| page            | page:DU/2010/857/p3                    | get_article            |
| sample_article  | sample:<64 hex>                        | get_article            |
| notice_page     | {eli, page}                            | get_notice             |
| judgment        | judgment:<source>:<source_id>          | get_judgment           |
| finding         | fd-<16 hex>                            | get_finding            |

Pure functions; judgment_rowid only reads the catalogue (mode=ro).
"""

import re
import sqlite3
from contextlib import closing
from pathlib import Path

ELI = r"[A-Z]{2,6}/\d{4}/\d{1,6}"
HEX = r"[0-9a-f]{64}"
PATTERNS = {
    "act": re.compile(ELI),
    "unit": re.compile(rf"(?P<eli>{ELI}):[a-z0-9^][a-z0-9^-]{{0,80}}(?::\d{{1,4}})?"),
    "fragment": re.compile(rf"fragment:(?P<hex>{HEX})"),
    "page": re.compile(rf"page:(?P<key>(?P<eli>{ELI})/p\d{{1,5}})"),
    "sample_article": re.compile(rf"sample:(?P<hex>{HEX})"),
    "judgment": re.compile(
        r"judgment:(?P<source>[a-z][a-z0-9-]{0,40}):(?P<sid>[^\s:]{1,200})"
    ),
    "finding": re.compile(r"fd-[0-9a-f]{16}"),
    # Legacy forms without a kind marker.
    "hex": re.compile(HEX),
    "integer": re.compile(r"\d{1,12}"),
}
# Which tool reads each kind; used in wrong_kind hints.
READER = {
    "act": "list_units, act_history, act_version, related_acts or get_notice (parameter eli)",
    "unit": "get_unit or unit_history (parameter unit_id)",
    "fragment": "get_unit or unit_history (parameter unit_id)",
    "page": "get_article (parameter id)",
    "sample_article": "get_article (parameter id)",
    "judgment": "get_judgment (parameter judgment_id)",
    "finding": "get_finding (parameter finding_id)",
    "integer": "get_judgment (legacy catalogue number; prefer judgment:<source>:<source_id>)",
    "hex": "a bare 64-hex ID is ambiguous: write fragment:<hex> for a unit fragment, or use the id field returned by search_law",
}
NAMES = {
    "act": "act ELI (DU/2010/857)",
    "unit": "stable unit_id (DU/2010/857:art-38a)",
    "fragment": "unit fragment (fragment:<64 hex>)",
    "page": "PDF page (page:DU/2010/857/p3)",
    "sample_article": "sample article (sample:<64 hex>)",
    "judgment": "judgment (judgment:<source>:<source_id>)",
    "finding": "finding (fd-<16 hex>)",
    "integer": "number (legacy judgment catalogue number)",
    "hex": "bare 64-hex ID",
}


class WrongKind(ValueError):
    """An identifier of another kind, or no identifier at all, was passed."""

    def __init__(self, got, expected, param):
        self.got, self.expected, self.param = got, expected, param
        want = " or ".join(NAMES[k] for k in expected)
        if got is None:
            message = f"{param}: not a valid identifier. Expected {want}."
        else:
            message = f"{param}: got {NAMES[got]}, expected {want}. Use {READER[got]}."
        super().__init__(message)


def classify(value):
    """Kind of an identifier string, or None. Ints count as legacy integers."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return "integer" if value >= 0 else None
    if not isinstance(value, str):
        return None
    for kind, pattern in PATTERNS.items():
        if pattern.fullmatch(value):
            return kind
    return None


def expect(value, expected, param):
    """Return the kind of value if it is one of expected, else raise WrongKind."""
    kind = classify(value)
    if kind not in expected:
        raise WrongKind(kind, expected, param)
    return kind


def fragment(value):
    """fragment:<hex> for a bare fragment ID; None and prefixed values unchanged."""
    if isinstance(value, str) and PATTERNS["hex"].fullmatch(value):
        return "fragment:" + value
    return value


def unit_key(value):
    """Key for Explorer.unit and identity.resolve: stable unit_id or bare fragment hex.

    Accepts fragment:<hex> in addition to the older forms, which pass unchanged."""
    if isinstance(value, str) and value.startswith("fragment:"):
        found = PATTERNS["fragment"].fullmatch(value)
        if found:
            return found["hex"]
    return value


def article_key(value):
    """SQL condition and parameters for one row of the versions table (lexscope get).

    page:DU/y/n/pK and sample:<hex> are the typed forms; a bare hex ID stays accepted."""
    found = PATTERNS["page"].fullmatch(value)
    if found:
        return "eli=? AND unit_key=?", (found["eli"], found["key"])
    found = PATTERNS["sample_article"].fullmatch(value)
    if found:
        return "id=?", (found["hex"],)
    return "id=?", (value,)


def article_id(row, pages):
    """Typed ID of a versions row: page:<unit_key> in a PDF snapshot, else sample:<hex>."""
    if pages:
        return "page:" + row["unit_key"]
    return "sample:" + row["id"]


def judgment_id(source, source_id):
    return f"judgment:{source}:{source_id}"


def judgment_rowid(catalog, value):
    """Catalogue rowid for judgment:<source>:<source_id> or a legacy rowid (int or digits).

    The rowid depends on one build of the catalogue; source and source_id do not."""
    kind = classify(value)
    if kind == "integer":
        return int(value)
    found = PATTERNS["judgment"].fullmatch(value) if kind == "judgment" else None
    if not found:
        raise WrongKind(kind, ("judgment", "integer"), "judgment_id")
    with closing(
        sqlite3.connect(Path(catalog).resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        row = db.execute(
            "SELECT rowid FROM documents WHERE source=? AND source_id=?",
            (found["source"], found["sid"]),
        ).fetchone()
    if row is None:
        raise ValueError("Unknown judgment ID")
    return row[0]
