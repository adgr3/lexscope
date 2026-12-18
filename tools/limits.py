"""Expenditure-limit sums in unit texts (kalkulator sumy limitów, D02).

Polish statutes often set a "maksymalny limit wydatków" per year ("w 2024 r. –
1,2 mln zł") and sometimes state a total for the whole period ("na lata 2017–2028
… wynosi 1 541,55 mln zł"). Findings D6 #59, #132, #143 and #153 compare such a
total with the sum of yearly amounts or with the years listed. parse() reads the
year rows, the stated totals and the "w tym" parts of a row from the text of one
unit, with character spans into that text, and computes the sums. It does not judge
the law: a difference is "do sprawdzenia" (limits are often ceilings, not
allocations, and the local text may predate later amendments).

Amounts are integers in grosze, so sums are exact.
"""

import re
from decimal import Decimal

SPACE = "[    ]"
NUMBER = rf"(?<![\d,.])(\d{{1,3}}(?:{SPACE}\d{{3}})+|\d+)(?:,(\d+))?"
SCALE = r"(?:\s*(tys\.|tysięcy|tys|mln|milion(?:a|y|ów)?|mld|miliard(?:a|y|ów)?))?"
AMOUNT = NUMBER + SCALE + r"\s*(?:zł|złotych)(?![^\W\d_])"
DASH = r"\s*[–—:-]\s*"
YEAR = r"((?:19|20)\d{2})"
RANGE_ROW = re.compile(
    rf"\bw\s+latach\s+{YEAR}\s*[–—-]\s*{YEAR}\s*(?:r\.|roku)?{DASH}{AMOUNT}"
)
YEAR_ROW = re.compile(
    rf"(?:\bw\s+(?:roku\s+)?)?(?<![\d/.-]){YEAR}(?![\d-])\s*(?:r\.|roku)?{DASH}{AMOUNT}"
)
TABLE_ROW = re.compile(rf"(?m)^[ \t]*{YEAR}(?:[ \t]*r\.)?[ \t]*\n?[ \t]*{AMOUNT}")
ANY_AMOUNT = re.compile(AMOUNT)
STATED = re.compile(
    rf"(?:\bwynosi(?:ć)?\s*:?\s*|\b(?:łącznie|ogółem|w\s+sumie|razem)\s*:?\s*(?:do\s+)?(?:kwoty\s+)?){AMOUNT}",
    re.IGNORECASE,
)
PERIOD = re.compile(
    rf"(?:\bna\s+lata|\bw\s+latach)\s+{YEAR}\s*[–—-]\s*{YEAR}", re.IGNORECASE
)
PARTS = re.compile(r"\A\s*[,;]?\s*(?:w\s+tym|z\s+tego)\s*:?", re.IGNORECASE)
NEXT_PARAGRAPH = re.compile(r"\n\s*\d+[a-z]?\.\s+[A-ZĄĆĘŁŃÓŚŹŻ]")
MULTIPLIER = {
    "tys": 1000,
    "mln": 10**6,
    "milion": 10**6,
    "mld": 10**9,
    "miliard": 10**9,
}
HINT = re.compile(
    r"limit\w*\s+wydatk|wydatk\w*[^.]{0,80}\b(?:19|20)\d{2}\s*r\.\s*[–—-]",
    re.IGNORECASE,
)
NOTE = (
    "Kwoty odczytano automatycznie z lokalnego tekstu jednostki. Różnica między sumą a "
    "kwotą łączną jest do sprawdzenia, nie jest stwierdzeniem wady: limity bywają "
    "pułapami, a nie przydziałami, a późniejsze nowelizacje mogły zmienić kwoty."
)


def grosze(number, decimals, scale):
    """Amount in grosze from the parts of a match: '1 541', '55', 'mln'."""
    whole = re.sub(SPACE, "", number)
    value = Decimal(whole + ("." + decimals if decimals else ""))
    key = next((k for k in MULTIPLIER if scale and scale.startswith(k)), None)
    if key:
        value *= MULTIPLIER[key]
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValueError("Sub-grosz amount")
    return int(cents)


def zl(cents):
    """Display: 1 541 550 000,00 zł."""
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}{whole:,}".replace(",", " ") + f",{part:02d} zł"


def _amount(m, first):
    """Amount fields from groups first..first+2 of a match."""
    return {
        "grosze": grosze(m.group(first), m.group(first + 1), m.group(first + 2)),
        "amount_start": m.start(first),
        "amount_text": m.group(0)[m.start(first) - m.start() :].strip(),
    }


def detect(text):
    """Cheap check for the reader: does the text look like a limit provision?"""
    return bool(HINT.search(text or "")) and bool(ANY_AMOUNT.search(text or ""))


def parse(text):
    text = text or ""
    rows, taken = [], []

    def free(a, b):
        return all(b <= s or a >= e for s, e in taken)

    for m in RANGE_ROW.finditer(text):
        a, b = int(m.group(1)), int(m.group(2))
        if a <= b:
            rows.append(
                {"years": [a, b], "start": m.start(), "end": m.end(), **_amount(m, 3)}
            )
            taken.append((m.start(), m.end()))
    for m in YEAR_ROW.finditer(text):
        if free(m.start(), m.end()):
            y = int(m.group(1))
            rows.append(
                {"years": [y, y], "start": m.start(), "end": m.end(), **_amount(m, 2)}
            )
            taken.append((m.start(), m.end()))
    table = False
    if not rows:
        for m in TABLE_ROW.finditer(text):
            y = int(m.group(1))
            rows.append(
                {"years": [y, y], "start": m.start(), "end": m.end(), **_amount(m, 2)}
            )
            taken.append((m.start(), m.end()))
        table = bool(rows)
    rows.sort(key=lambda r: r["start"])

    stated = []
    for m in STATED.finditer(text):
        if not free(m.start(1), m.end()):
            continue
        before = text[max(0, m.start() - 400) : m.start()]
        periods = list(PERIOD.finditer(before))
        years = (
            [int(periods[-1].group(1)), int(periods[-1].group(2))] if periods else None
        )
        stated.append(
            {
                "start": m.start(),
                "end": m.end(),
                "years": years,
                "text": text[m.start() : m.end()],
                **_amount(m, 1),
            }
        )
        taken.append((m.start(), m.end()))

    # Lists: a new list starts when the years go back (e.g. two budget parts).
    lists = []
    for r in rows:
        if not lists or r["years"][0] <= lists[-1][-1]["years"][1]:
            lists.append([])
        lists[-1].append(r)
    for n, group in enumerate(lists):
        for i, r in enumerate(group):
            r["list"] = n
            end = group[i + 1]["start"] if i + 1 < len(group) else None
            if end is None:
                nxt = next(
                    (x["start"] for x in rows if x["start"] > r["end"]), len(text)
                )
                stop = NEXT_PARAGRAPH.search(text, r["end"])
                end = min(nxt, stop.start() if stop else len(text), r["end"] + 2000)
            segment = text[r["end"] : end]
            if PARTS.match(segment):
                parts = [
                    {
                        "start": r["end"] + p.start(),
                        "end": r["end"] + p.end(),
                        "grosze": grosze(p.group(1), p.group(2), p.group(3)),
                        "amount_text": p.group(0).strip(),
                    }
                    for p in ANY_AMOUNT.finditer(segment)
                    if free(r["end"] + p.start(), r["end"] + p.end())
                ]
                if parts:
                    total = sum(p["grosze"] for p in parts)
                    r["parts"] = parts
                    r["parts_sum"] = total
                    r["parts_match"] = total == r["grosze"]
    for r in rows:
        y0, y1 = r["years"]
        r["year"] = str(y0) if y0 == y1 else f"{y0}–{y1}"
        r["text"] = text[r["start"] : r["end"]]

    total = sum(r["grosze"] for r in rows)
    checks = []
    covered = {y for r in rows for y in range(r["years"][0], r["years"][1] + 1)}
    list_sums = [sum(r["grosze"] for r in g) for g in lists]
    for s in stated:
        diff = total - s["grosze"]
        check = {
            "kind": "total",
            "stated": s["grosze"],
            "computed": total,
            "difference": diff,
            "match": diff == 0,
            "stated_text": s["text"],
        }
        if diff and s["grosze"] in list_sums:
            check["equals_list"] = list_sums.index(s["grosze"])
        if rows:
            checks.append(check)
        if s["years"] and rows:
            missing = [
                y for y in range(s["years"][0], s["years"][1] + 1) if y not in covered
            ]
            extra = sorted(
                y for y in covered if not s["years"][0] <= y <= s["years"][1]
            )
            if missing or extra:
                checks.append(
                    {
                        "kind": "years",
                        "period": s["years"],
                        "missing": missing,
                        "outside": extra,
                    }
                )
    for r in rows:
        if "parts_match" in r and not r["parts_match"]:
            checks.append(
                {
                    "kind": "parts",
                    "year": r["year"],
                    "row": r["grosze"],
                    "parts_sum": r["parts_sum"],
                    "difference": r["parts_sum"] - r["grosze"],
                }
            )
    years = [r["years"][0] for r in rows]
    if not rows:
        outcome, confidence = ("stated_only" if stated else "no_pattern"), None
    else:
        outcome = "parsed"
        confidence = "high"
        if table or len(rows) == 1:
            confidence = "medium"
        if (
            any(len(set(years[: i + 1])) != i + 1 for i in range(len(years)))
            and len(lists) == 1
        ):
            confidence = "low"
        if len(stated) > 1:
            confidence = "medium" if confidence == "high" else confidence
    return {
        "outcome": outcome,
        "confidence": confidence,
        "rows": rows,
        "lists": [
            {
                "index": n,
                "rows": len(g),
                "years": [g[0]["years"][0], g[-1]["years"][1]],
                "sum": list_sums[n],
            }
            for n, g in enumerate(lists)
        ],
        "sum": total,
        "stated": stated,
        "checks": checks,
        "table": table,
        "note": NOTE,
    }
