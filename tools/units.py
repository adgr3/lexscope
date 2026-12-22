"""Lossless tentative article and paragraph spans over an existing PDF text snapshot."""

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from pathlib import Path

from tools.quality import (
    has_footnote,
    position_headings,
    readable,
    superscript_suspects,
    text_flags,
    unsplit_reason,
)
from tools.superscripts import SUPERSCRIPTS, TO_PLAIN

# units-v2 (B04, QUALITY.md): fallback markers, OCR "$", Roman and decimal numbers,
# quoted amendments, flattened superscripts, Dz.U. position headings. Fragment IDs keep
# their "v1:" hash prefix, so unchanged segments of unchanged texts keep their IDs.
SEGMENTER = "units-v2"
# a digit right after a letter is a flattened superscript: "Art. 4e1." is art. 4e¹
FLAT_SUPERSCRIPT = r"(?<=[a-z])[0-9]{1,2}(?![0-9])[a-z]*"
NUMBER = rf"[0-9]+[a-z]*(?:\[[a-z0-9]+\][a-z]*|[⁰¹²³⁴⁵⁶⁷⁸⁹]+[a-z]*|{FLAT_SUPERSCRIPT})*"


def _marker(prefix, number=NUMBER):
    return re.compile(
        rf"(?<![^\n\f])[^\S\r\n\f]*(?P<editor>[<\[]?){prefix}[ \t\xa0]*(?P<number>{number}(?:[–—-]{number})?)\."
    )


MARKERS = {"Art.": _marker(r"Art\."), "§": _marker("§")}
OCR_PARAGRAPH = _marker("(?P<sign>[§$])")  # Tesseract reads § as $
ROMAN = _marker(r"Art\.", "[IVXL]+")
DECIMAL = _marker("§", r"[0-9]+\.[0-9]{2}")  # "§ 1.01." (DU/2003/2072)
DECIMAL_EVIDENCE = re.compile(r"(?m)^[^\S\n]*§[ \t\xa0]*[0-9]+\.0[1-9]\.")
INTRO = re.compile(
    r"brzmieni[eu][^\S\n]*:\s*$"
)  # "otrzymuje brzmienie:", "w brzmieniu:"
OPEN, CLOSE = "„", '”ˮ“"'
QUOTE_LIMIT = 300_000
QUALITY_FLAGS = (  # counted into meta 'quality' at build time (QUALITY.md)
    "font_mojibake",
    "garbled_text",
    "footnote_glued",
    "quoted_headings",
    "suspected_quoted_heading",
    "suspected_superscript",
    "other_position",
    "decimal_numbering",
    "marker_fallback",
    "ocr_marker",
    "no_heading",
)
FIELDS = "id,eli,label,seq,page_start,page_end,flags,source,revision"
COLUMNS = FIELDS + ",body"


def _cuts(text, regex, prefix, extra):
    for m in regex.finditer(text):
        number = m["number"]
        flags = list(extra)
        if m["editor"]:
            flags.append("editorial_marker")
        if re.search("[–—-]", number):
            flags.append("range")
        if "sign" in m.groupdict() and m["sign"] == "$":
            flags.append("ocr_marker")
        yield [m.start(), prefix + " " + number, flags]


def headings(text, regulation, ocr=False):
    """Article or paragraph headings; the other kind only if the expected one is absent."""

    def paragraphs():
        cuts = {
            c[0]: c
            for c in _cuts(text, OCR_PARAGRAPH if ocr else MARKERS["§"], "§", [])
        }
        if len(DECIMAL_EVIDENCE.findall(text)) >= 3:
            for c in _cuts(text, DECIMAL, "§", ["decimal_numbering"]):
                cuts[c[0]] = c
        return [cuts[k] for k in sorted(cuts)]

    def articles():
        return list(_cuts(text, MARKERS["Art."], "Art.", []))

    def roman():
        return list(_cuts(text, ROMAN, "Art.", ["roman_numbering"]))

    order = (
        (paragraphs, articles, roman) if regulation else (articles, roman, paragraphs)
    )
    for k, find in enumerate(order):
        cuts = find()
        if cuts:
            for c in cuts:
                if k:
                    c[2].append("marker_fallback")
            return cuts
    return []


def amendment_quotes(text):
    """(start, end) of quoted new wording: „ after '... brzmienie:' up to its closing quote.

    Depth counts nested „…”. A quote that never closes, or in which another amendment
    quote begins, is ignored, so a damaged text keeps its current headings.
    """
    spans = []
    for m in re.finditer(OPEN, text):
        q = m.start()
        if not INTRO.search(text, max(0, q - 80), q):
            continue
        depth, end = 1, None
        for n in re.finditer(f"[{OPEN}{CLOSE}]", text[q + 1 : q + QUOTE_LIMIT]):
            at = q + 1 + n.start()
            if n.group() == OPEN:
                if depth == 1 and INTRO.search(text, max(0, at - 80), at):
                    break
                depth += 1
            else:
                depth -= 1
                if not depth:
                    end = at
                    break
        if end is not None:
            spans.append((q, end))
    return spans


def _number(label):
    m = re.fullmatch(r"(?:Art\.|§) ([0-9]+)([a-z]*)", label)
    return (int(m[1]), m[2]) if m else None


def _raised(label):
    """('Art. 40', 3) of 'Art. 40³', else None."""
    m = re.fullmatch(rf"(.*[0-9a-z])([{SUPERSCRIPTS}]+)", label)
    return (m[1], int(m[2].translate(TO_PLAIN))) if m else None


def _continues(previous, label):
    """True when label could be the next own heading after previous (5 -> 6, 5 -> 5a)."""
    x, y = _raised(previous), _raised(label)
    if x and y:  # 40³ -> 40⁴
        return x[0] == y[0] and y[1] == x[1] + 1
    a, b = _number(previous), _number(label)
    if not a or not b:
        return False
    return (b[0] == a[0] + 1 and not b[1]) or (b[0] == a[0] and b[1] > a[1])


def _drop_quoted(text, cuts):
    spans = amendment_quotes(text)
    if not spans:
        return cuts
    kept, s = [], 0
    for cut in cuts:
        start = cut[0]
        while s < len(spans) and spans[s][1] < start:
            s += 1
        inside = s < len(spans) and spans[s][0] < start < spans[s][1]
        if inside:
            if kept and _continues(kept[-1][1], cut[1]):
                cut[2].append("suspected_quoted_heading")
            else:
                if kept and "quoted_headings" not in kept[-1][2]:
                    kept[-1][2].append("quoted_headings")
                continue
        kept.append(cut)
    return kept


def _positions(text, eli, cuts):
    found = position_headings(text, eli)
    if not found:
        return cuts
    marks = []
    for i, (offset, number, own) in enumerate(found):
        if own and all(o for _, _, o in found[:i]):
            continue  # own heading first: the text before it stays "Początek"
        flags = ["position_heading"] + ([] if own else ["other_position"])
        marks.append([offset, f"Poz. {number}", flags])
    starts = {c[0] for c in cuts}
    cuts = sorted(cuts + [m for m in marks if m[0] not in starts])
    owner = None if found[0][2] else False  # before the first heading
    k = 0
    for cut in cuts:
        while k < len(found) and found[k][0] <= cut[0]:
            owner = found[k][2]
            k += 1
        foreign = owner is False and cut[1].startswith(("Art.", "§", "Poz."))
        if foreign and "other_position" not in cut[2]:
            cut[2].append("other_position")
    return cuts


def split_text(text, regulation, ocr=False, eli=None):
    """Yield (label, seq, page_start, page_end, flags, body); bodies concatenate to text."""
    common = text_flags(text)
    cuts = _drop_quoted(text, headings(text, regulation, ocr))
    cuts = _positions(text, eli, cuts)
    if not cuts:
        reason = unsplit_reason(text, ["ocr_unverified"] if ocr else [])
        cuts.append([0, "Bez podziału", ["no_heading", "unsplit:" + reason]])
    elif cuts[0][0]:
        cuts.insert(0, [0, "Początek", ["front_matter"]])
    for i in superscript_suspects([c[1] for c in cuts]):
        cuts[i][2].append("suspected_superscript")
    counts = Counter(c[1] for c in cuts)
    view = readable(text)
    breaks = [m.start() for m in re.finditer("\f", text)]
    for i, (start, label, flags) in enumerate(cuts):
        end = cuts[i + 1][0] if i + 1 < len(cuts) else len(text)
        if counts[label] > 1:
            flags.append("duplicate_label")
        if has_footnote(view[start:end]):
            flags.append("footnote_glued")
        body = text[start:end]
        page_start = 1 + bisect_right(breaks, start - 1)
        page_end = 1 + bisect_right(breaks, start + len(body.rstrip()) - 1)
        yield label, i + 1, page_start, page_end, flags + common, body


def entries(root, r, a, repeated):
    eli = r["eli"]
    if r["file"] != eli.replace("/", "-") + ".txt":
        raise ValueError(f"Unexpected filename for {eli}")
    raw = (root / "texts" / r["file"]).read_bytes()
    if not raw.strip() or hashlib.sha256(raw).hexdigest() != r["sha256"]:
        raise ValueError(f"Missing or modified text for {eli}")
    common = ["tentative", *r["flags"]]
    if repeated:
        common.append("shared_pdf")
    if r["kind"] == "O" and a["amending_acts"]:
        common.append("original_with_amendments")
    common.extend(f for f in a["flags"] if f in {"future_entry", "unknown_entry"})
    check = hashlib.sha256()
    for label, seq, first, last, specific, body in split_text(
        raw.decode("utf-8"),
        r["type"] == "Rozporządzenie",
        ocr="ocr_unverified" in r["flags"],
        eli=eli,
    ):
        check.update(body.encode())
        uid = hashlib.sha256(
            f"v1:{eli}:{r['pdf_sha256']}:{r['sha256']}:{seq}:{label}".encode()
        ).hexdigest()
        yield (
            uid,
            eli,
            label,
            seq,
            first,
            last,
            json.dumps(common + specific),
            r["src"],
            r["pdf_sha256"],
            body,
        )
    if check.hexdigest() != r["sha256"]:
        raise ValueError(f"Lossy segmentation of {eli}")


def read_rows(path):
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def build(root, output):
    records = read_rows(root / "texts/manifest.jsonl")
    acts = {a["eli"]: a for a in read_rows(root / "audit/acts/acts.jsonl")}
    if (
        not acts
        or {r["eli"] for r in records} != acts.keys()
        or len(records) != len(acts)
    ):
        raise ValueError("Incomplete manifest")
    # A history act whose PDF has no text layer (scan awaiting OCR) gets no units; the
    # default scope stays strict and fails in entries().
    no_text = sorted(
        r["eli"]
        for r in records
        if not r["file"] and acts[r["eli"]].get("scope") == "history"
    )
    records = [r for r in records if r["eli"] not in set(no_text)]
    counts = Counter(r["pdf_sha256"] for r in records)
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / "units.sqlite"
        with closing(sqlite3.connect(target)) as db:
            db.executescript("""
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=OFF;
            PRAGMA cache_size=-64000;
            CREATE TABLE units(
                id TEXT PRIMARY KEY,eli TEXT NOT NULL,label TEXT NOT NULL,seq INTEGER NOT NULL,
                page_start INTEGER NOT NULL,page_end INTEGER NOT NULL,flags TEXT NOT NULL,
                source TEXT NOT NULL,revision TEXT NOT NULL,body TEXT NOT NULL,
                UNIQUE(eli,seq), CHECK(page_start>=1 AND page_end>=page_start));
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            """)
            db.execute("INSERT INTO meta VALUES('segmenter',?)", (SEGMENTER,))
            for r in sorted(records, key=lambda item: item["kind"] != "U"):
                db.executemany(
                    f"INSERT INTO units({COLUMNS}) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    entries(root, r, acts[r["eli"]], counts[r["pdf_sha256"]] > 1),
                )
            db.execute("CREATE INDEX by_label ON units(eli,label,seq)")
            stats = db.execute(
                """SELECT count(distinct eli),count(*),sum(label like 'Art. %'),sum(label like '§ %'),sum(label='Bez podziału'),sum(flags LIKE '%duplicate_label%') FROM units"""
            ).fetchone()
            quality = {
                "segments": stats[1],
                **({"history_acts_without_text": len(no_text)} if no_text else {}),
                "unsplit": stats[4],
                "segments_by_flag": dict(
                    db.execute(
                        f"""SELECT j.value,count(*) FROM units, json_each(units.flags) j
                        WHERE j.value IN ({",".join("?" * len(QUALITY_FLAGS))})
                        GROUP BY j.value ORDER BY j.value""",
                        QUALITY_FLAGS,
                    ).fetchall()
                ),
                "acts_by_flag": dict(
                    db.execute(
                        f"""SELECT j.value,count(DISTINCT eli) FROM units, json_each(units.flags) j
                        WHERE j.value IN ({",".join("?" * len(QUALITY_FLAGS))})
                        GROUP BY j.value ORDER BY j.value""",
                        QUALITY_FLAGS,
                    ).fetchall()
                ),
            }
            db.execute(
                "INSERT INTO meta VALUES('quality',?)",
                (json.dumps(quality, ensure_ascii=False, sort_keys=True),),
            )
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Integrity check failed")
        target.replace(output)
    return dict(
        zip(
            [
                "acts",
                "segments",
                "articles",
                "paragraphs",
                "unsplit",
                "duplicate_label_rows",
            ],
            stats,
            strict=True,
        )
    )


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def segmenter(db):
    """Segmenter version of a units.sqlite; files without a meta table are units-v1."""
    with closing(ro(db)) as conn:
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key='segmenter'"
            ).fetchone()
        except sqlite3.OperationalError:
            return "units-v1"
        return row[0] if row else "units-v1"


def quality_summary(db):
    """Flag counts stored by build (units-v2 and later); None for older files."""
    with closing(ro(db)) as conn:
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='quality'").fetchone()
        except sqlite3.OperationalError:
            return None
        return {"segmenter": segmenter(db), **json.loads(row[0])} if row else None


def decode(row):
    return {**row, "flags": json.loads(row["flags"])}


def list_units(db, eli, label=None, limit=100, offset=0):
    """List tentative source spans in document order, retaining every repeated label."""
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("limit 1–500, offset >= 0")
    sql = f"SELECT {FIELDS} FROM units WHERE eli=?"
    params = [eli]
    if label is not None:
        sql += " AND label=?"
        params.append(label)
    with closing(ro(db)) as conn:
        return [
            decode(r)
            for r in conn.execute(
                sql + " ORDER BY seq LIMIT ? OFFSET ?", (*params, limit, offset)
            )
        ]


def get_unit(db, uid):
    """Return one tentative source span by its snapshot-specific ID."""
    with closing(ro(db)) as conn:
        row = conn.execute(f"SELECT {COLUMNS} FROM units WHERE id=?", (uid,)).fetchone()
        if row is None:
            raise ValueError("Unknown segment ID")
        return decode(row)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("output", nargs="?", type=Path)
    args = p.parse_args()
    print(
        json.dumps(
            build(args.root, args.output or args.root / "units.sqlite"), indent=2
        )
    )
