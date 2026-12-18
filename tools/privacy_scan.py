"""Privacy scan, layer 1 (S04): every field of every public findings record, locally.

It extends the markers of tools/public_findings.py (signatures, case numbers, courts,
parties, initials, paths, e-mail) with checks for:

- identifiers validated by their checksum: PESEL, NIP, REGON (9 and 14 digits), Polish
  IBAN/NRB, KRS numbers, identity-card numbers;
- contact data: phone numbers, postal code with a town, street addresses;
- roles of participants and sensitive topics (health, family, criminal matters) in the
  editor's own prose;
- unusual combinations: an exact day, a place and an event or role in one record;
- text hidden by encoding: every string is also read after NFKC normalisation, removal of
  invisible characters, URL decoding, HTML entities and \\uXXXX escapes.

Results carry codes, severities and field paths only, never the matched text, so a report
can be logged or shared without repeating what it found. Severity "block" means the
record must be rewritten or held before any further review; "review" means a person or a
second reader must look at that field; the scan is a safety net, not an anonymity proof.

    python -m tools.privacy_scan records RECORDS.jsonl [--json]
    python -m tools.privacy_scan db PUBLIC.sqlite [--json]
"""

import argparse
import html
import json
import re
import sqlite3
import sys
import unicodedata
import urllib.parse
from collections import Counter
from contextlib import closing
from pathlib import Path

RULES = "privacy-scan-1"
INVISIBLE = re.compile(r"[\u00ad\u200b-\u200f\u2028-\u202e\u2060-\u2064\ufeff]")
ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
SPANS = re.compile(
    r"„([^„”]+)”|\"([^\"]+)\""
)  # quoted statutory text (verified elsewhere)

DIGITS11 = re.compile(r"(?<![\d/.,-])(\d{11})(?![\d/.,-])")
NIP = re.compile(
    r"(?<![\d/.,-])(\d{3}-?\d{3}-?\d{2}-?\d{2}|\d{3}-?\d{2}-?\d{2}-?\d{3})(?![\d/.,-])"
)
REGON = re.compile(r"(?<![\d/.,-])(\d{9}|\d{14})(?![\d/.,-])")
IBAN = re.compile(r"\b(?:PL\s?)?(\d{2}(?:\s?\d{4}){6})\b")
KRS = re.compile(r"\bKRS\s*(?:nr\.?\s*)?:?\s*\d{10}\b")
ID_CARD = re.compile(r"\b[A-Z]{3}\s?\d{6}\b")
PHONE = re.compile(
    r"(?:\+48[\s-]?\d{3}[\s-]?\d{3}[\s-]?\d{3}\b"
    r"|\btel(?:\.|efon\w*)?\s*:?\s*(?:\+48\s?)?\d{2,3}[\s-]?\d{3}[\s-]?\d{2,3}[\s-]?\d{0,3}\b)",
    re.IGNORECASE,
)
POSTAL = re.compile(r"\b\d{2}-\d{3}\s+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]+")
STREET = re.compile(
    r"\b(?:ul\.|ulic[ayi]|al\.|alej[ai]?|os\.|pl\.)\s+[A-ZĄĆĘŁŃÓŚŹŻ0-9][\w.ąćęłńóśźż-]*"
    r"(?:\s+[A-ZĄĆĘŁŃÓŚŹŻ][\wąćęłńóśźż-]*){0,2}\s+\d+[a-zA-Z]?(?:\s*/\s*\d+)?\b"
)
ROLE = re.compile(
    r"\b(?:wnioskodawc\w+|uczestni\w+\s+postępowani\w+|pokrzywdzon\w+|świad(?:ek|k\w+)|biegł(?:y|ego|emu|ym|ych|ymi)\b"
    r"|małoletni\w*|dłużni\w+|wierzyciel\w*|spadkobierc\w+|spadkodawc\w+|podejrzan\w+"
    r"|skazan\w+|ofiar\w+|pacjent\w*|pełnomocni\w+|obrońc\w+|kurator\w*|opiekun\w*)\b",
    re.IGNORECASE,
)
SENSITIVE = re.compile(  # concrete states of a person, not statute vocabulary
    r"\b(?:stan\w*\s+zdrowia|chor(?:oba|oby|obie|obę|y|ego|emu|zy|ych)\b|niepełnospraw\w+|psychiatr\w+"
    r"|uzależni\w+|HIV|w\s+ciąży|ciężarn\w+|rozw[oó]d\w*|alimen\w+|przemoc\w*|wyznani\w+"
    r"|orientacj\w+\s+seksualn\w+|pochodzeni\w+\s+etniczn\w+|karaln\w+\s+\w+\s+osob\w+)",
    re.IGNORECASE,
)
DAY = re.compile(  # a day not preceded by "z dnia" (dates of acts are everywhere)
    r"(?<!z dnia )(?<!z dn\. )\b\d{1,2}\s+(?:stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia"
    r"|września|października|listopada|grudnia)\s+\d{4}\b|\b\d{1,2}[./]\d{1,2}[./]\d{4}\b"
)
PLACE = re.compile(
    r"\b(?:w|we|z|ze)\s+(?!(?:Dz|M|Polsce|Rzeczypospolitej|Dzienni\w*|Monitor\w*|Fundusz\w*|Urzęd\w*"
    r"|Urząd\w*|Policj\w*|Ministerst\w*|Minist\w*|Narodow\w*|Sejm\w*|Senac\w*|Uni\w*|Europ\w*|Kodeks\w*"
    r"|Ustaw\w*|Trybunal\w*|Skarb\w*|Bank\w*|Zakład\w*|Agencj\w*|Instytu\w*|Komisj\w*|Rad\w*|Izb\w*"
    r"|Państw\w*|Krajow\w*|Centr\w*|Inspekc\w*|Służb\w*|Straż\w*|Wojsk\w*|Siłach|Rozporządzeni\w*"
    r"|Załącznik\w*|Konstytucj\w*|Prawie|Ordynacj\w*|Rejestr\w*|Biulety\w*|Systemi\w*)\b)"
    r"[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]{3,}"
)
EVENT = re.compile(
    r"\b(?:wypad(?:ek|ku|kiem)\b|zatrzyman\w+|zgon\w*|zmarł\w*|urodził\w*|pobit\w+|kradzież\w*"
    r"|zwolnion\w+|eksmisj\w+|rozprawa\w*|posiedzeni\w+|sprawa\s+(?:o|z|przeciwko))\b",
    re.IGNORECASE,
)

# Traces of the private research process (S04 layer 2 finding): working packages and
# materials, private series numbers, processing flags, tool commands and environment
# variables, first-person work narrative, hints at a court source. "block": the public
# text must not describe how the private work was done.
PROVENANCE = re.compile(
    r"\b(?:w|z|ze|do|poza|spoza|tym|tego|tego samego) pakie(?:t|tu|cie|tem)\b|\bpakie\w* (?:robocz|redakcyjn|kandydat|partii)|materia\w* robocz|raport\w* robocz|rejestr\w* robocz"
    r"|\b(?:D(?:1|3|4|5|6|8|9|10|11)|M1)(?:-B)?\s+(?:[A-Z]?\d+|#\d+)\b|\b(?:raport|seri\w*|pozycj\w*) (?:D(?:1|3|4|5|6|8|9|10|11)|M1)\b"
    r"|\bfont_mojibake\b|\bfootnote_\w+|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+=|python -m\b|\$\{?[A-Z_]{3,}"
    r"|(?:/home/|/Users/|[A-Z]:\\Users\\|~/|\bdata/(?:candidates|releases|private)\b|\.sqlite\b|\.jsonl?\b)"
    r"|\b(?:sprawdzi|zweryfikowa|przeanalizowa|odczyta|znalaz)(?:łem|łam)\b|\bnie cytuję\b|\bopieram się\b",
    re.IGNORECASE,
)
# Softer traces of the work process (S04 round 2): local copies, review state, undisclosed
# sources, internal test names, processing artefacts. "review": a reader decides.
PROCESS_HINT = re.compile(
    r"lokaln\w* (?:wydani|tekst|kopi)|recenzj\w*|bez (?:przeglądu|weryfikacji) prawn"
    r"|test\w* daty formalnej|według dostępnych informacji|nieujawnion\w* źród"
    r"|wewnętrzn\w* (?:test|raport|ocen|procedur)|materiał\w* źródłow|w tym przeglądzie"
    r"|błęd\w* odczytu",
    re.IGNORECASE,
)
# A hint that the description came from a court case ("review": statute titles also say
# "w sprawach sądowych").
COURT_HINT = re.compile(r"\bspraw\w* sądow|\bakt\w* sprawy\b|\bsygnatur", re.IGNORECASE)

CODES = {
    "provenance": "block",
    "court_hint": "review",
    "process_hint": "review",
    "pesel": "block",
    "nip": "block",
    "regon": "block",
    "iban": "block",
    "krs": "block",
    "id_card": "review",
    "phone": "block",
    "postal_address": "review",
    "street_address": "review",
    "role_in_prose": "review",
    "sensitive_in_prose": "review",
    "combination": "review",
    "hidden_encoding": "review",
    "marker": "block",
}


def _pesel(d):
    w = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
    if (10 - sum(int(a) * b for a, b in zip(d, w, strict=False)) % 10) % 10 != int(
        d[10]
    ):
        return False
    month = int(d[2:4]) % 20
    return 1 <= month <= 12 and 1 <= int(d[4:6]) <= 31


def _nip(d):
    w = (6, 5, 7, 2, 3, 4, 5, 6, 7)
    c = sum(int(a) * b for a, b in zip(d, w, strict=False)) % 11
    return c != 10 and c == int(d[9]) and len(set(d)) > 2


def _regon(d):
    w = (
        (8, 9, 2, 3, 4, 5, 6, 7)
        if len(d) == 9
        else (2, 4, 8, 5, 0, 9, 7, 3, 6, 1, 2, 4, 8)
    )
    return (
        sum(int(a) * b for a, b in zip(d, w, strict=False)) % 11 % 10 == int(d[-1])
        and len(set(d)) > 2
    )


def _iban(d):
    digits = d.replace(" ", "")
    if len(digits) != 26:
        return False
    n = int(digits[2:] + "2521" + digits[:2])  # PL = 25 21
    return n % 97 == 1


def views(text):
    """The text and its decoded readings (only distinct ones)."""
    out = [text]
    norm = INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    for v in (
        norm,
        urllib.parse.unquote(norm),
        html.unescape(norm),
        ESCAPE.sub(lambda m: chr(int(m[1], 16)), norm),
    ):
        if v not in out:
            out.append(v)
    return out


def scan_text(text, prose=True):
    """Codes found in one string. prose=False for verified statutory quotes, where only
    identifiers and contact data count (statutes mention roles and health)."""
    found = set()
    readings = views(text)
    norm = INVISIBLE.sub("", unicodedata.normalize("NFKC", text))
    if INVISIBLE.search(text) or any(
        v != norm for v in readings if v not in (text, norm)
    ):
        found.add("hidden_encoding")
    for t in readings:
        for m in DIGITS11.finditer(t):
            if _pesel(m[1]):
                found.add("pesel")
        for m in NIP.finditer(t):
            d = m[1].replace("-", "")
            if len(d) == 10 and "-" in m[1] and _nip(d):
                found.add("nip")
        for m in REGON.finditer(t):
            if _regon(m[1]) and re.search(
                r"REGON", t[max(0, m.start() - 20) : m.start()], re.IGNORECASE
            ):
                found.add("regon")
        for m in IBAN.finditer(t):
            if _iban(m[1]):
                found.add("iban")
        if KRS.search(t):
            found.add("krs")
        if PHONE.search(t):
            found.add("phone")
        if POSTAL.search(t):
            found.add("postal_address")
        if STREET.search(t):
            found.add("street_address")
        if ID_CARD.search(t) and re.search(r"dowod|paszport|seri", t, re.IGNORECASE):
            found.add("id_card")
        if prose:
            own = SPANS.sub(" ", t)
            if PROVENANCE.search(own):
                found.add("provenance")
            if PROCESS_HINT.search(own):
                found.add("process_hint")
            if COURT_HINT.search(own):
                found.add("court_hint")
            if ROLE.search(own):
                found.add("role_in_prose")
            if SENSITIVE.search(own):
                found.add("sensitive_in_prose")
    return found


def leaves(value, path=""):
    """(path, string) for every string in a nested record, keys included."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield f"{path}.{k}#key" if path else f"{k}#key", str(k)
            yield from leaves(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from leaves(v, f"{path}[{i}]")
    elif value is not None:
        yield path, str(value)


def _statutory(path):
    """Fields holding verified statutory wording."""
    return (
        re.fullmatch(
            r"quotes\[\d+\]\.text|acts_checked\[\d+\]\.wording|act_title|title#key",
            path,
        )
        is not None
    )


def scan_record(rec, markers=None):
    """{"id", "hits": [{"code", "severity", "fields"}], "decision"}: decision is block,
    review or pass. markers: callable text -> codes (tools.public_findings.markers)."""
    if markers is None:
        from tools.public_findings import markers as _markers

        markers = _markers
    by_code = {}
    prose_all = []
    for path, text in leaves(rec):
        if path.endswith("#key") and re.fullmatch(r"[a-z_]+", text):
            continue  # schema field names
        statutory = _statutory(path)
        codes = scan_text(text, prose=not statutory)
        for t in views(text)[1:]:
            if t != text and markers(t, identity=False):
                codes.add("marker")
        if not statutory and markers(text, identity=False):
            codes.add("marker")
        for c in codes:
            by_code.setdefault(c, set()).add(re.sub(r"\[\d+\]", "[]", path))
        if not statutory:
            prose_all.append(SPANS.sub(" ", text))
    joined = "\n".join(prose_all)
    if (
        DAY.search(joined)
        and PLACE.search(joined)
        and (EVENT.search(joined) or ROLE.search(joined))
    ):
        by_code.setdefault("combination", set()).add("*")
    hits = [
        {"code": c, "severity": CODES[c], "fields": sorted(f)}
        for c, f in sorted(by_code.items())
    ]
    severities = {h["severity"] for h in hits}
    decision = "block" if "block" in severities else "review" if hits else "pass"
    return {"id": rec.get("id"), "hits": hits, "decision": decision}


def scan_records(records, markers=None):
    results = [scan_record(r, markers) for r in records]
    return {
        "rules": RULES,
        "records": len(results),
        "decisions": dict(Counter(r["decision"] for r in results)),
        "codes": dict(Counter(h["code"] for r in results for h in r["hits"])),
        "results": results,
    }


def scan_db(path):
    """Every table, column and meta value of a public SQLite file, read-only; JSON
    columns are walked as records. Returns {"cells", "hits": [{table, column, code}]}."""
    hits, cells = Counter(), 0
    with closing(
        sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    ) as db:
        tables = [
            n
            for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        for t in tables:
            cols = [c[1] for c in db.execute(f'PRAGMA table_info("{t}")')]
            for row in db.execute(f'SELECT * FROM "{t}"'):
                for col, val in zip(cols, row, strict=True):
                    if not isinstance(val, str):
                        continue
                    cells += 1
                    try:
                        value = json.loads(val) if val[:1] in "[{" else val
                    except ValueError:
                        value = val
                    statutory = col in ("quotes", "acts_checked", "act_title")
                    for _, text in leaves(value):
                        for code in scan_text(
                            text, prose=not statutory and t == "findings"
                        ):
                            hits[(t, col, code)] += 1
    return {
        "cells": cells,
        "hits": [
            {"table": t, "column": c, "code": k, "count": n}
            for (t, c, k), n in sorted(hits.items())
        ],
    }


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="python -m tools.privacy_scan", description=__doc__.split("\n")[0]
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("records")
    r.add_argument("path", type=Path)
    d = sub.add_parser("db")
    d.add_argument("path", type=Path)
    a = p.parse_args(argv)
    if a.cmd == "records":
        recs = [
            json.loads(x)
            for x in a.path.read_text(encoding="utf-8").splitlines()
            if x.strip()
        ]
        out = scan_records(recs)
    else:
        out = scan_db(a.path)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
