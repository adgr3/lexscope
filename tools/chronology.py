"""Shared choice of the newest consolidation notice and four separate notice dates.

Ordering rule (total and deterministic, independent of input order):

1. Identifiers of the form DU/<year>/<position> rank above anything else.
   Dziennik Ustaw assigns positions consecutively within a yearly volume at
   publication, so (year, position) compared as integers is the publication order.
   It is always available, unlike ELI dates, and never ties for distinct notices.
2. Other identifiers rank below and compare as plain strings. They are flagged.

The ELI publication date (promulgation) never changes the choice. It is only a
cross-check: when it disagrees with the identifier the result carries a flag.

Date kinds are kept apart and never substituted for one another:
- published: dzień ogłoszenia, ELI ``promulgation`` (publication in Dz.U.)
- signed:    dzień wydania/podpisania, ELI ``announcementDate`` (the "z dnia" date)
- in_force:  dzień wejścia w życie, ELI ``entryIntoForce`` from the detail record only
- fetched:   local download time of the PDF, with its basis
"""

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

NOTICE_ID = re.compile(r"DU/(\d{4})/(\d+)")
DATE_KINDS = ("published", "signed", "in_force", "fetched")
FLAGS = (
    "unparsed_id",
    "malformed_date",
    "undated_selection",
    "date_order_conflict",
    "year_mismatch",
)
# Flags meaning the order itself is uncertain, not just that a date is unknown.
CONFLICTS = frozenset({"unparsed_id", "date_order_conflict", "year_mismatch"})


class Selection(NamedTuple):
    notice: str
    flags: tuple[str, ...]


def notice_key(eli):
    """Sort key: parsed (year, position) above unparsed identifiers."""
    m = NOTICE_ID.fullmatch(eli)
    if m:
        return (1, int(m[1]), int(m[2]), "")
    return (0, 0, 0, eli)


def iso_date(value):
    """Return a valid YYYY-MM-DD string or None. Malformed values are unknown."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def select_notice(ids, published=None):
    """Pick the newest notice by identifier. ``published`` maps id to raw ELI
    promulgation; when given, disagreements are reported as flags. None if no ids."""
    ids = set(ids)
    if not ids:
        return None
    chosen = max(ids, key=notice_key)
    flags = set()
    if any(not NOTICE_ID.fullmatch(i) for i in ids):
        flags.add("unparsed_id")
    if published is not None:
        raw = {i: published.get(i) for i in ids}
        if any(v is not None and iso_date(v) is None for v in raw.values()):
            flags.add("malformed_date")
        known = {i: iso_date(v) for i, v in raw.items() if iso_date(v)}
        own = known.get(chosen)
        if own is None:
            flags.add("undated_selection")
        else:
            if any(d > own for d in known.values()):
                flags.add("date_order_conflict")
            m = NOTICE_ID.fullmatch(chosen)
            if m and own[:4] != m[1]:
                flags.add("year_mismatch")
    return Selection(chosen, tuple(f for f in FLAGS if f in flags))


def notice_dates(record, detail=None):
    """Three ELI date kinds of one notice. ``record`` is the annual-list entry,
    ``detail`` the optional cached detail record. Missing stays None."""
    record = record or {}
    return {
        "published": iso_date(record.get("promulgation")),
        "signed": iso_date(record.get("announcementDate")),
        "in_force": iso_date((detail or {}).get("entryIntoForce")),
    }


def fetched_at(notice, pdf, log):
    """Local download time and its basis: 'recorded' by tools.notices, else the
    PDF modification time ('file_mtime', weaker: copies may reset it), else None."""
    if notice in log:
        return log[notice], "recorded"
    pdf = Path(pdf)
    if pdf.exists():
        stamp = datetime.fromtimestamp(pdf.stat().st_mtime, UTC)
        return stamp.strftime("%Y-%m-%dT%H:%M:%SZ"), "file_mtime"
    return None, None


def read_log(path):
    path = Path(path)
    return json.loads(path.read_bytes()) if path.exists() else {}


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def count_dates(rows):
    """Known/unknown per date kind. ``rows`` are mappings with DATE_KINDS keys."""
    rows = list(rows)
    out = {}
    for kind in DATE_KINDS:
        known = sum(1 for r in rows if r.get(kind))
        out[kind] = {"known": known, "unknown": len(rows) - known}
    basis = [r.get("fetched_basis") for r in rows if r.get("fetched")]
    out["fetched"].update(
        recorded=basis.count("recorded"), file_mtime=basis.count("file_mtime")
    )
    return out
