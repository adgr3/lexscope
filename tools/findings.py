"""Findings (znaleziska) imported from a user-supplied results directory.

The results directory comes from an earlier audit of Polish law (series D1, D3-D6, D8, D9,
M1 and the mechanical quote check). Its texts are data: they are parsed, stored and shown
escaped, never followed as instructions. The store is a derived, rebuildable file
(<release>/findings.sqlite by default) with an append-only revision history.

    python -m tools.findings import RESULTS_DIR --release RELEASE [--report data/d01-import-report.json]

See FINDINGS.md for the record schema and vocabularies.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = "findings-v1"
FILENAME = "findings.sqlite"

# Import order: quote examples first (best-verified, quote level), then the series.
ORDER = ("quote_check", "D1", "D3", "D4", "D5", "D6", "D8", "D9", "M1")
FILES = {
    "quote_check": ["quote_check.md"],
    "D1": ["d1_triage.md"],
    "D3": ["d3_findings.md", "d3_findings.json"],
    "D4": ["d4_findings.md"],
    "D5": ["d5_findings.md", "d5_findings.json"],
    "D6": ["d6_findings.md"],
    "D8": ["d8_findings.md"],
    "D9": ["d9_findings.md"],
    "M1": ["m1_isap_metadata.md"],
    "REPORT": ["REPORT.md"],
}
# Series that exist only in public files (tools.public_findings, rules 2): regulation
# versus statute comparisons and re-authored items without an upstream item number.
PUBLIC_SERIES = ("D10", "D11", "editorial")
# Files of the results directory that are read but deliberately not imported as findings.
NOT_IMPORTED = (
    (r"^d2_", "seria D2 poza zakresem D01 (REPORT łączy ją z D3)"),
    (r"^d7_", "seria D7 poza zakresem D01 (lista robocza)"),
    (r"worklist|_top\.md$|_origin\.md$", "lista robocza kandydatów, nie znaleziska"),
    (r"_notes\.md$|_stats\.md$", "notatki i statystyki pomocnicze"),
    (
        r"date_audit|since_audit",
        "surowe werdykty audytu dat (model); wynik opisany w raportach",
    ),
    (
        r"_claims|_verify|_snap|_pilot|_unmatched|_seen|_missing|_wave5|_flags|_entry_flags",
        "surowe wyjścia modeli lub detektorów, nie znaleziska",
    ),
    (r"^d6/|^d6_bundles/", "surowe odpowiedzi modelu (D6)"),
    (r"^snap_vs_jev/", "badanie porównawcze modeli, nie znaleziska"),
    (
        r"^d3_date_audit\.md$",
        "opis audytu dat D3/D5; korekty są w nagłówkach znalezisk",
    ),
)

TYPES = {
    "formal_date_test": "Formalny test dat",
    "court_ruling": "Orzeczenie sądu",
    "interpretation": "Interpretacja",
    "metadata_check": "Kontrola metadanych",
    "quote_check": "Kontrola cytatu",
    "text_comparison": "Porównanie brzmienia przepisów",
    "unverified": "Niezweryfikowane",
}
STATUSES = {
    "confirmed": "Potwierdzone w źródle",
    "needs_review": "Nierozstrzygnięte w źródle",
    "observation": "Obserwacja, źródło nie liczy jako wady",
    "as_reported": "Jak w źródle, bez ponownej weryfikacji",
    "disputed": "Sporne w źródle",
    "superseded": "Zastąpione inną pozycją źródła",
    "retracted": "Odwołane przez źródło",
    "withdrawn": "Wycofane: zniknęło ze źródła",
}
MATCHES = {
    "exact": "cytat dosłownie w lokalnym tekście",
    "normalized": "cytat po ujednoliceniu odstępów i typografii",
    "letters": "cytat tylko po porównaniu liter i cyfr",
    "partial": "część cytatów znaleziona",
    "not_found": "cytatu nie znaleziono w lokalnym tekście",
    "no_quote": "brak cytatu do sprawdzenia",
    "act_not_local": "aktu nie ma w lokalnym wydaniu",
    "no_act": "nie ustalono aktu",
    "no_release": "import bez wydania",
}
QUALIFIERS = {
    "weaker": "Słabsze: istnieje argument, że przepis działa (wg źródła).",
    "minor": "Drobne (wg źródła).",
    "historical": "Historyczne (wg źródła).",
    "relic": "Relikt (wg źródła).",
    "fresh": "Świeże: wada powstała niedawno (wg źródła).",
    "weakened": "Osłabione po audycie (wg źródła).",
    "lapsed": "Przepis wygasły w praktyce (wg źródła).",
    "corrected": "Źródło poprawiło dane tej pozycji (np. datę).",
}
# Primary verification type per series (and sub-kind), from the reports' method sections.
SERIES_TYPE = {
    "D1": "formal_date_test",
    "D3": "formal_date_test",
    "D4": "formal_date_test",
    "D4:status": "metadata_check",
    "D4:observation": "metadata_check",
    "D5": "formal_date_test",
    "D5:metadata": "metadata_check",
    "D6": "interpretation",
    "D8": "formal_date_test",
    "D9": "court_ruling",
    "M1": "metadata_check",
    "quote_check": "quote_check",
}
SERIES_EVIDENCE = {
    "D1": [
        (
            "formal_date_test",
            "Lean D1 (faults_eq) sprawdza na datach z ELI brak żywej podstawy na dzień migawki.",
        ),
        (
            "interpretation",
            "Przepisy przejściowe aktu uchylającego przeczytane ręcznie (d1_triage.md).",
        ),
        ("metadata_check", "Status ISAP/ELI „obowiązujący” sprawdzony 10.12.2026."),
    ],
    "D3": [
        (
            "formal_date_test",
            "Lean D3 sprawdza na danych ELI, że odesłanie wisi na dzień migawki; daty uchylenia audytowane 12.12.2026.",
        ),
        (
            "interpretation",
            "Przepis, historia nowelizacji i przepisy przejściowe przeczytane w źródle.",
        ),
    ],
    "D4": [
        (
            "formal_date_test",
            "d4_entry.py: data wejścia w życie z ELI wobec daty wyliczonej z przepisu o wejściu w życie i dnia ogłoszenia; przepis przeczytany.",
        )
    ],
    "D4:status": [
        (
            "metadata_check",
            "d4_metadata.py: status „obowiązujący” wobec relacji „uznany za uchylony”; sprawdzone w API ELI 11.12.2026.",
        )
    ],
    "D4:observation": [
        ("metadata_check", "d4_metadata.py: sprzeczność statusu i relacji ELI.")
    ],
    "D5": [
        (
            "formal_date_test",
            "Lean D5 sprawdza lukę i dzień jej początku na datach z ELI.",
        ),
        (
            "metadata_check",
            "Brak rozporządzenia ustalony wyszukiwaniem w ELI („Podstawa prawna z art.”, tytuły, akty wykonawcze).",
        ),
        ("interpretation", "Upoważnienie i przepisy przejściowe przeczytane ręcznie."),
    ],
    "D5:metadata": [
        ("metadata_check", "Pole ELI „Podstawa prawna z art.” wobec preambuły.")
    ],
    "D6": [
        (
            "interpretation",
            "Wskazanie modelu SubQ Savant na całym tekście ustawy, przeczytane i sprawdzone w historii nowelizacji.",
        )
    ],
    "D8": [
        (
            "formal_date_test",
            "Data końca mocy aktu UE z EUR-Lex (CELLAR) wobec obowiązującego odesłania.",
        ),
        (
            "interpretation",
            "Czy odesłanie działa (a nie jest historyczne), ustalono lekturą po triage modelu Qwen.",
        ),
    ],
    "D9": [
        (
            "court_ruling",
            "Wada opisana w uzasadnieniu orzeczenia; fragment uzasadnienia i obecny przepis przeczytane.",
        )
    ],
    "M1": [
        (
            "metadata_check",
            "m1_preamble.py: pole ISAP „Podstawa prawna z art.” wobec preambuły w Dzienniku Ustaw.",
        )
    ],
    "quote_check": [
        (
            "quote_check",
            "verify_quotes.py: cytat porównany znak po znaku z tekstem ujednoliconym ELI, bez modelu.",
        )
    ],
}
SERIES_CAVEATS = {
    "D1": ["Statusy ISAP sprawdzone 10.12.2026; ISAP mógł je od tego czasu poprawić."],
    "D4": ["Dane ELI sprawdzone 11.12.2026; ISAP mógł je od tego czasu poprawić."],
    "D5": [
        "Brak rozporządzenia może oznaczać projekt w toku w RCL; projektów nie sprawdzano (wg źródła)."
    ],
    "D6": [
        "Wskazanie wygenerował model językowy; pozycję potwierdziła lektura autora badania."
    ],
    "D8": [
        "Akt uchylający może kazać czytać stare odesłania przez tabelę korelacji (wg źródła)."
    ],
    "D9": [
        "Ocena sądu w konkretnej sprawie; źródło sprawdziło, że brzmienie przepisu się nie zmieniło."
    ],
    "M1": [
        "Lista wygenerowana skryptem (m1_report.py); REPORT zalicza ją do potwierdzonych."
    ],
}
COMMON_CAVEAT = "Bez recenzji prawnika (zastrzeżenie źródła)."
# N03: shown with every formal date test, in every interface and in the public export.
FORMAL_NOTE = (
    "Formalny test dat sam w sobie nie jest dowodem błędu prawnego: pokazuje niezgodność "
    "dat w danych ELI, a skutek prawny wymaga lektury przepisów przejściowych i wykładni."
)
# What the Lean formalisation of a series covers (from the series' method sections) and
# what stays outside it. Series without Lean say so; nothing here re-verifies a finding.
LEAN_SCOPE = {
    "D1": {
        "formalized": True,
        "covers": "Lean D1 (faults_eq): czy podstawa prawna rozporządzenia żyje na dzień migawki, na datach z ELI.",
        "outside": "Przepisy przejściowe aktu uchylającego, wykładnia, poprawność dat w ELI.",
    },
    "D3": {
        "formalized": True,
        "covers": "Lean D3: czy odesłanie wskazuje przepis uchylony na dzień migawki, na datach z ELI.",
        "outside": "Czy odesłanie należy czytać dynamicznie lub przez przepis przejściowy; poprawność dat w ELI.",
    },
    "D5": {
        "formalized": True,
        "covers": "Lean D5: luka w wykonaniu upoważnienia i dzień jej początku, na datach z ELI.",
        "outside": "Projekty rozporządzeń w toku, przepisy przejściowe, wykładnia upoważnienia.",
    },
}
NO_LEAN = {
    "formalized": False,
    "covers": None,
    "outside": "Seria bez formalizacji w Lean.",
}
MANUAL = {
    "agree": "Ocena ręczna zgodna ze źródłem",
    "disagree": "Ocena ręczna niezgodna ze źródłem",
    "uncertain": "Ocena ręczna: niepewne",
}
CORRECTABLE = ("unit_id", "provision", "eli", "claim", "note")
CHECKS_FILE = "findings-checks.sqlite"  # recomputed results, apart from the import
UPDATE_STATES = {
    "unchanged": "Przepis bez zmian",
    "provision_changed": "Przepis zmieniony",
    "provision_removed": "Przepis usunięty",
    "ambiguous": "Dopasowanie niejednoznaczne",
    "needs_review": "Wymaga przeglądu",
}
# Kinds of occurrence, in order of preference for the record's text.
KINDS = (
    "finding",
    "table_row",
    "structured",
    "summary",
    "quote_check",
    "court_confirmation",
)

SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
DATE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.((?:19|20)\d{2})\b")
ISO = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")
ELI = re.compile(r"\bDU/(\d{4})/(\d+)\b")
DZU = re.compile(
    r"Dz\.\s?U\.\s*(?:z\s*)?(\d{4})(?:\s*r\.)?\s*(?:nr\s*\d+\s*,?\s*)?poz\.\s*(\d+)"
)
QUOTE = re.compile(r"„([^„”]{2,}?)”")
PROVISION = re.compile(
    r"(?<![\w.])(?:art\.\s*(\d+[a-z]{0,4}[⁰¹²³⁴⁵⁶⁷⁸⁹]*)((?:\s+(?:§|ust\.|pkt|lit\.)\s*\d*[a-z]{0,4}[⁰¹²³⁴⁵⁶⁷⁸⁹]*)*)|(§\s*\d+[a-z]{0,3}[⁰¹²³⁴⁵⁶⁷⁸⁹]*))",
    re.IGNORECASE,
)
SIGNATURE = re.compile(
    r"\b(?:KIO\s+\d+/\d{2}|[IVX]{1,4}\s+[A-ZŁ][A-Za-złŁżŻ]{0,5}(?:/[A-ZŁ][a-złż]{0,3}\.?)?\s+\d{1,5}/\d{2})\b"
)
SAOS = re.compile(r"SAOS\s+(\d+)")
HEADING_NUMBER = re.compile(
    r"^(?:(D\d+|M\d+)\s+)?#?(\d+)\.\s*(?:\(([^)]*)\)\s*)?(.*)$", re.DOTALL
)

# Act names used in the reports that do not appear literally in ELI titles. Values are a
# title phrase (resolved against acts.sqlite of the release) or an ELI.
ALIASES = {
    "kp": "kodeks pracy",
    "k.p.": "kodeks pracy",
    "kpa": "kodeks postępowania administracyjnego",
    "k.p.a.": "kodeks postępowania administracyjnego",
    "kc": "kodeks cywilny",
    "k.c.": "kodeks cywilny",
    "kk": "kodeks karny",
    "k.k.": "kodeks karny",
    "kpk": "kodeks postępowania karnego",
    "k.p.k.": "kodeks postępowania karnego",
    "kpc": "kodeks postępowania cywilnego",
    "k.p.c.": "kodeks postępowania cywilnego",
    "kro": "kodeks rodzinny i opiekuńczy",
    "kw": "kodeks wykroczeń",
    "kpsw": "kodeks postępowania w sprawach o wykroczenia",
    "km": "kodeks morski",
    "kks": "kodeks karny skarbowy",
    "kkw": "kodeks karny wykonawczy",
    "ksh": "kodeks spółek handlowych",
    "cit": "o podatku dochodowym od osób prawnych",
    "ustawa o cit": "o podatku dochodowym od osób prawnych",
    "pit": "o podatku dochodowym od osób fizycznych",
    "ustawa o pit": "o podatku dochodowym od osób fizycznych",
    "ustawa o vat": "o podatku od towarów i usług",
    "vat": "o podatku od towarów i usług",
    "pord": "prawo o ruchu drogowym",
    "ustawa o oze": "o odnawialnych źródłach energii",
    "ustawa o pis": "o państwowej inspekcji sanitarnej",
    "pzp": "prawo zamówień publicznych",
    "ustawa o kas": "o krajowej administracji skarbowej",
    "ustawa o arimr": "o agencji restrukturyzacji i modernizacji rolnictwa",
    "ustawa o pan": "o polskiej akademii nauk",
    "ustawa o kcpd": "o krajowym centrum przetwarzania danych",
    "ustawa o sop": "o służbie ochrony państwa",
    "ustawa o bor": "o urzędzie ochrony państwa",
    "ustawa covidowa": "DU/2020/374",
    "ordynacja": "ordynacja podatkowa",
    "ustawa o świadczeniach (nfz)": "o świadczeniach opieki zdrowotnej finansowanych ze środków publicznych",
    "ustawa o świadczeniach": "o świadczeniach opieki zdrowotnej finansowanych ze środków publicznych",
    "ustawa aml": "o przeciwdziałaniu praniu pieniędzy oraz finansowaniu terroryzmu",
    "ustawa o skw oraz sww": "o służbie kontrwywiadu wojskowego oraz służbie wywiadu wojskowego",
    "uokik": "o ochronie konkurencji i konsumentów",
    "usp": "prawo o ustroju sądów powszechnych",
    "prawo ochrony środowiska": "prawo ochrony środowiska",
    "poś": "prawo ochrony środowiska",
    "ustawa o udziale rp w sis i vis": "o udziale rzeczypospolitej polskiej w systemie informacyjnym schengen oraz wizowym systemie informacyjnym",
    "ustawa deweloperska": "o ochronie praw nabywcy lokalu mieszkalnego lub domu jednorodzinnego oraz deweloperskim funduszu gwarancyjnym",
    "ustawa o wytwarzaniu i obrocie bronią": "o wykonywaniu działalności gospodarczej w zakresie wytwarzania i obrotu materiałami wybuchowymi, bronią",
    "ustawa o wykonywaniu działalności gospodarczej w zakresie wytwarzania i obrotu bronią": "o wykonywaniu działalności gospodarczej w zakresie wytwarzania i obrotu materiałami wybuchowymi, bronią",
    "ustawa o środkach nadzwyczajnych ograniczających ceny energii elektrycznej": "o środkach nadzwyczajnych mających na celu ograniczenie wysokości cen energii elektrycznej",
}


def fold(text):
    text = unicodedata.normalize(
        "NFKD", (text or "").replace("ł", "l").replace("Ł", "L")
    )
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


FOLDED_ALIASES = {
    fold(k): (v if ELI.fullmatch(v) else fold(v)) for k, v in ALIASES.items()
}


# ---------------------------------------------------------------- text helpers


def sup(text):
    """Superscript digits as in unit labels: 304² -> 304[2]."""
    return re.sub(
        r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+", lambda m: "[" + m.group().translate(SUPERSCRIPT) + "]", text
    )


FOOTER = re.compile(
    r"\d{4}-\d{2}-\d{2}\s*\f?\s*©Kancelaria Sejmu\s*((?:\d+[a-z]?\)|[a-z]\)|-)\s*)?s\.\s*\d+/\d+"
)
# Footnote marker glued to a word in the unified text: "drugie6) i".
FOOTNOTE = re.compile(r"(?<=[^\W\d_])\d{1,3}\)(?=[\s,.;:])")


def normalize(text):
    """Whitespace, typography, superscripts, page footers and line-end hyphenation."""
    text = re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹]+⁾", "", text or "")  # footnote marks
    text = sup(text).replace("­", "").replace("\f", "\n")
    text = FOOTER.sub(lambda m: f" {m.group(1) or ''} ", text)
    text = FOOTNOTE.sub("", text)
    text = re.sub(r"(\w)-[ \t]*\n\s*(\w)", r"\1\2", text)
    for a, b in (("„", '"'), ("”", '"'), ("“", '"'), ("«", '"'), ("»", '"')):
        text = text.replace(a, b)
    for a in ("’", "‘"):
        text = text.replace(a, "'")
    for a in ("–", "—", "−", "‑"):
        text = text.replace(a, "-")
    text = unicodedata.normalize("NFKC", text.replace("**", ""))
    return " ".join(text.split())


def letters(text):
    return "".join(c for c in fold(normalize(text)) if c.isalnum())


def words(text):
    return {w for w in re.findall(r"\w+", fold(text)) if len(w) >= 4}


def jaccard(a, b):
    x, y = words(a), words(b)
    return len(x & y) / len(x | y) if x and y else 0.0


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def iso(day, month, year):
    try:
        return datetime(int(year), int(month), int(day)).date().isoformat()
    except ValueError:
        return None


def ymd(value):
    if value is None:
        return None
    s = str(value)
    return iso(s[6:8], s[4:6], s[:4]) if re.fullmatch(r"\d{8}", s) else None


def first_date(text):
    m = ISO.search(text)
    if m:
        return iso(m[3], m[2], m[1])
    m = DATE.search(text)
    return iso(m[1], m[2], m[3]) if m else None


def dates_in(text, label="w nagłówku"):
    out = []
    for m in DATE.finditer(text):
        day = iso(m[1], m[2], m[3])
        if day:
            before = text[max(0, m.start() - 40) : m.start()].split()
            out.append({"what": label + ": " + " ".join(before[-4:]), "date": day})
    return out


def elis(text):
    found = [f"DU/{y}/{n}" for y, n in ELI.findall(text)]
    found += [f"DU/{y}/{n}" for y, n in DZU.findall(text)]
    return list(dict.fromkeys(found))


def quotes(text):
    return [q.strip() for q in QUOTE.findall(text.replace("**", "")) if q.strip()]


def provision(text):
    """First provision address in text: ('art. 304² § 2', 'Art. 304[2]') or (None, None)."""
    m = PROVISION.search(text or "")
    if not m:
        return None, None
    if m[3]:
        number = sup(re.sub(r"\s+", " ", m[3]).replace("§ ", "§").replace("§", "§ "))
        return " ".join(m[0].split()), number
    return " ".join(m[0].split()), "Art. " + sup(m[1])


def address_label(address):
    """d3/d5 json address 'art:304^2/par:2' -> ('art. 304^2 § 2', 'Art. 304[2]')."""
    parts, label = [], None
    for piece in address.split("/"):
        kind, _, value = piece.partition(":")
        value = re.sub(r"\^(\w+)", r"[\1]", value)
        word = {"art": "art.", "par": "§", "ust": "ust.", "pkt": "pkt", "lit": "lit."}
        parts.append(word.get(kind, kind) + " " + value)
        if label is None and kind in ("art", "par"):
            label = ("Art. " if kind == "art" else "§ ") + value
    return " ".join(parts), label


def provision_key(text):
    return re.sub(r"\s+", "", fold(sup(text or "")))


def strip_md(text):
    text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", text)
    return " ".join(text.replace("**", "").replace("`", "").split())


def qualifiers(text):
    t = fold(text or "")
    out = []
    for key, needles in (
        ("weaker", ("slabsz",)),
        ("minor", ("drobne",)),
        ("historical", ("historyczn",)),
        ("relic", ("relikt",)),
        ("fresh", ("swieze",)),
        ("weakened", ("oslabion",)),
        ("lapsed", ("wygasly w praktyce",)),
        ("corrected", ("poprawion", "korekta", "data poprawiona")),
    ):
        if any(n in t for n in needles):
            out.append(key)
    return out


# ---------------------------------------------------------------- markdown helpers


class Doc:
    """A markdown file as numbered lines with heading-based sections."""

    def __init__(self, path, name):
        self.name = name
        self.lines = path.read_text(encoding="utf-8").splitlines()
        self.heads = [
            (i + 1, len(m[1]), m[2].strip())
            for i, line in enumerate(self.lines)
            if (m := re.match(r"^(#{1,6})\s+(.*)$", line))
        ]
        self.date = first_date("\n".join(self.lines[:6]))

    def section(self, line, level):
        """Lines after a heading up to the next heading of the same or higher level."""
        end = len(self.lines)
        for n, lv, _ in self.heads:
            if n > line and lv <= level:
                end = n - 1
                break
        return line + 1, end

    def text(self, start, end):
        return "\n".join(self.lines[start - 1 : end])

    def parent(self, line, level):
        """Nearest heading above line with a level lower than level."""
        found = None
        for n, lv, t in self.heads:
            if n >= line:
                break
            if lv < level:
                found = (n, lv, t)
        return found

    def tables(self, start, end):
        """Markdown tables in a line range: (header, rows[(line, cells)], bad[(line, text)])."""
        out, i = [], start
        while i <= end:
            if self.lines[i - 1].lstrip().startswith("|"):
                block = []
                while i <= end and self.lines[i - 1].lstrip().startswith("|"):
                    block.append((i, self.lines[i - 1]))
                    i += 1
                cells = [
                    (n, [c.strip() for c in t.strip().strip("|").split("|")])
                    for n, t in block
                ]
                header = [fold(strip_md(c)) for c in cells[0][1]]
                rows, bad = [], []
                for n, row in cells[1:]:
                    if all(re.fullmatch(r":?-+:?", c) for c in row if c):
                        continue
                    if len(row) != len(header):
                        bad.append((n, self.lines[n - 1]))
                    else:
                        rows.append((n, row))
                out.append((header, rows, bad))
            else:
                i += 1
        return out

    def items(self, start, end):
        """Top-level list items (numbered or bulleted) with continuation lines."""
        out, current = [], None
        for n in range(start, end + 1):
            line = self.lines[n - 1]
            m = re.match(r"^(?:(\d+)\.|[-*])\s+(.*)$", line)
            if m:
                if current:
                    out.append(current)
                current = [n, n, m[1], m[2]]
            elif current and line.startswith((" ", "\t")) and line.strip():
                current[1] = n
                current[3] += " " + line.strip()
            elif current:
                out.append(current)
                current = None
        if current:
            out.append(current)
        return [tuple(c) for c in out]


class Src:
    """A non-markdown source file (JSON) with a name and a snapshot date."""

    def __init__(self, name, date):
        self.name, self.date = name, date


# ---------------------------------------------------------------- occurrences


def occurrence(series, key, doc, kind, start, end, **fields):
    occ = {
        "series": series,  # series of the finding this occurrence belongs to
        "origin": fields.pop("origin", series),  # series/file family it was read from
        "key": key,
        "file": doc.name,
        "anchor": fields.pop("anchor", ""),
        "line_start": start,
        "line_end": end,
        "kind": kind,
        "source_ref": fields.pop("source_ref", None),
        "title": "",
        "claim": "",
        "detail": "",
        "quotes": [],
        "eli": None,
        "act_name": None,
        "provision": None,
        "label": None,
        "judgments": [],
        "dates": [],
        "qualifiers": [],
        "status": "confirmed",
        "subtype": None,
        "evidence": [],
        "caveats": [],
        "dup_key": None,
        "reported": doc.date,
    }
    occ.update(fields)
    return occ


class Parse:
    """Collects occurrences and problems for one import; nothing is dropped silently."""

    def __init__(self, root):
        self.root = Path(root)
        self.occ = []
        self.problems = []
        self.skipped = []
        self.used = {}
        self.aliases = {}  # (series, number) -> (series, number) declared as the same finding

    def doc(self, name, series):
        path = self.root / name
        if not path.exists():
            self.problems.append(
                {"file": name, "line": None, "reason": "missing_file", "series": series}
            )
            return None
        self.used[name] = series
        return Doc(path, name)

    def problem(self, doc, line, reason, text=None):
        self.problems.append(
            {
                "file": doc.name,
                "line": line,
                "reason": reason,
                "text": (text if text is not None else doc.lines[line - 1])[:300],
            }
        )

    def skip(self, doc, line, title, reason, items=None):
        start, end = doc.section(line, next(lv for n, lv, _ in doc.heads if n == line))
        if items is None:
            items = sum(
                1
                for i in range(start, end + 1)
                if re.match(r"^(\d+\.|-|\|)\s", doc.lines[i - 1])
                and not re.match(r"^\|[\s:|-]+\|?$", doc.lines[i - 1])
            )
        self.skipped.append(
            {
                "file": doc.name,
                "heading": title,
                "lines": [line, end],
                "items": items,
                "reason": reason,
            }
        )


def heading_finding(parse, doc, series, line, level, title):
    """'### 2. (słabszy) Act, art. 5: claim' or '### D6 #12. ...' -> occurrence."""
    m = HEADING_NUMBER.match(title)
    if not m or (m[1] and m[1] != series):
        parse.problem(doc, line, "unparsed_heading")
        return None
    number, qual, claim = m[2], m[3] or "", m[4].strip()
    start, end = doc.section(line, level)
    body = doc.text(start, end)
    key = (series, number)
    kind = "finding"
    status = "confirmed"
    dup = re.search(r"(?:duplikat|połączone z)\s*#(\d+)", qual)
    fields = {}
    if dup:
        key = (series, dup[1])
        parse.aliases[(series, number)] = key
        fields["aliased"] = True
    occ = occurrence(
        series,
        key,
        doc,
        kind,
        line,
        end,
        anchor=f"{'#' * level} {title[:80]}",
        source_ref=f"{series} #{number}",
        title=strip_md(claim),
        claim=strip_md(claim),
        detail=body.strip()[:8000],
        qualifiers=qualifiers(qual),
        status=status,
        dates=dates_in(claim),
        **fields,
    )
    if dup:
        occ["caveats"].append(
            f"Źródło: {series} #{number} to {('duplikat' if 'dupl' in qual else 'część')} #{dup[1]}, liczone raz."
        )
    if re.search(r"poprawion|korekta", claim) and "corrected" not in occ["qualifiers"]:
        occ["qualifiers"].append("corrected")
    occ["quotes"] = [{"text": q, "origin": "nagłówek"} for q in quotes(claim)]
    name_part = re.split(r"\s+art\.|\s+§|:|,\s|\s\(", claim, maxsplit=1)[0]
    occ["act_name"] = name_part.strip() or None
    # Only an ELI written right after the act name identifies the act; other ELIs in the
    # heading are usually amending acts and are kept as mentions.
    own = re.match(r"\s*\((DU/\d{4}/\d+)\)", claim[len(name_part) :])
    occ["eli"] = own[1] if own else None
    occ["mentions"] = elis(claim)
    occ["provision"], occ["label"] = provision(claim)
    return occ


def legal_quotes(body):
    """Quotes from the '**Przepis…:**' bullet (the cited legal text) of a findings section."""
    out, inside = [], False
    for line in body.splitlines():
        if re.match(r"^- \*\*Przepis", line):
            inside = True
        elif re.match(r"^- \*\*", line) or (inside and re.match(r"^\S", line)):
            inside = False
        if inside:
            out.append(line)
    text = " ".join(x.strip() for x in out)
    return text, quotes(text)


def judgments(text):
    out = []
    for m in SIGNATURE.finditer(text):
        window = text[max(0, m.start() - 120) : m.end() + 40]
        saos = SAOS.search(text[m.end() : m.end() + 30])
        day = None
        before = list(DATE.finditer(text[max(0, m.start() - 40) : m.start()]))
        if before:
            day = iso(before[-1][1], before[-1][2], before[-1][3])
        court = None
        cm = re.search(
            r"((?:Sąd|SA|SO|SR|SN|NSA|WSA|KIO|Krajowa Izba)[^,;()„]{0,60}?),\s*(?:\d{1,2}\.\d{1,2}\.\d{4},\s*)?$",
            text[max(0, m.start() - 120) : m.start()],
        )
        if cm:
            court = cm[1].strip()
        out.append(
            {
                "signature": " ".join(m[0].split()),
                "court": court,
                "date": day,
                "saos_id": saos[1] if saos else None,
                "context": " ".join(window.split())[:240],
            }
        )
    seen, unique = set(), []
    for j in out:
        if j["signature"] not in seen:
            seen.add(j["signature"])
            unique.append(j)
    return unique


# ---------------------------------------------------------------- per-series parsers


def parse_quote_check(parse):
    doc = parse.doc("quote_check.md", "quote_check")
    if not doc:
        return
    for line, level, title in doc.heads:
        if level != 2:
            continue
        m = re.match(r"^(D\d+|M\d+)\s+#(\d+)\s*(?:\(([^)]*)\))?:\s*(.*)$", title)
        if not m:
            parse.problem(doc, line, "unparsed_heading")
            continue
        series, number, nick, act_title = m[1], m[2], m[3], m[4]
        start, end = doc.section(line, level)
        found, absent, eli, local = [], [], None, None
        summaries = []
        for n in range(start, end + 1):
            text = doc.lines[n - 1]
            if text.startswith("- ELI "):
                eli = (elis(text) or [None])[0]
                local = text[2:].strip()
            elif mm := re.match(r"^- cytat (exact|letters):\s*„(.*)”\s*$", text):
                found.append(
                    {"text": mm[2], "origin": "quote_check", "source_level": mm[1]}
                )
            elif mm := re.match(r"^- „(.*)”: nie występuje", text):
                absent.append(mm[1])
            elif mm := re.match(r"^<details><summary>(.*)</summary>", text):
                summaries.append(mm[1].strip())
            elif text.startswith("- "):
                parse.problem(doc, n, "unparsed_quote_line")
        evidence = [
            {
                "type": "quote_check",
                "detail": f"{len(found)} cytat(y) znalezione w tekście ujednoliconym ({local or 'brak danych pliku'}); "
                + (
                    f"frazy nieobecne zgodnie z opisem: {', '.join(absent)}"
                    if absent
                    else ""
                )
                + f" (kontrola {doc.date}).",
                "file": doc.name,
            }
        ]
        label = None
        if len(summaries) == 1:
            label = "Art. " + sup(summaries[0].replace("Art.", "").strip())
        parse.occ.append(
            occurrence(
                series,
                (series, number),
                doc,
                "quote_check",
                line,
                end,
                origin="quote_check",
                anchor=f"## {title[:80]}",
                source_ref=f"{series} #{number}",
                title=f"{nick or ''}: {act_title}".strip(": "),
                claim="",
                quotes=found,
                eli=eli,
                label=label,
                provision=None,
                evidence=evidence,
                status="confirmed",
                candidates=summaries,
                act_title=act_title,
            )
        )


def parse_d1(parse):
    doc = parse.doc("d1_triage.md", "D1")
    if not doc:
        return
    top = [(n, lv, t) for n, lv, t in doc.heads if lv == 2]
    for line, level, title in top:
        if not title.startswith("A."):
            parse.skip(
                doc,
                line,
                title,
                "sekcja bez znalezisk (odrzucone zarzuty lub domknięcie)",
            )
            continue
        start, end = doc.section(line, level)
        for n, lv, t in doc.heads:
            if not (start <= n <= end and lv == 3):
                continue
            s, e = doc.section(n, lv)
            m = re.match(r"^A(\d+)\.\s*(DU/\d{4}/\d+)?:?\s*(.*)$", t)
            if not m:
                parse.problem(doc, n, "unparsed_heading")
                continue
            if m[2]:
                body = doc.text(s, e)
                parse.occ.append(
                    occurrence(
                        "D1",
                        ("D1", m[2]),
                        doc,
                        "finding",
                        n,
                        e,
                        anchor=f"### {t[:80]}",
                        source_ref=f"D1 A{m[1]}",
                        title=strip_md(m[3]),
                        claim=strip_md(m[3]),
                        detail=body.strip()[:8000],
                        eli=m[2],
                        provision=None,
                        dates=dates_in(body, "w opisie")[:6],
                    )
                )
                continue
            for header, rows, bad in doc.tables(s, e):
                for bn, text in bad:
                    parse.problem(doc, bn, "table_row_columns", text)
                for rn, row in rows:
                    cell = dict(zip(header, row, strict=True))
                    regs = elis(cell.get("rozporzadzenie", ""))
                    if not regs:
                        parse.problem(doc, rn, "table_row_without_eli")
                        continue
                    desc = "; ".join(
                        f"{h}: {strip_md(v)}" for h, v in zip(header, row, strict=True)
                    )
                    lost = cell.get("od") or cell.get("utrata mocy") or ""
                    for reg in regs:
                        name = re.search(r"\(([^)]*)\)", cell.get("rozporzadzenie", ""))
                        parse.occ.append(
                            occurrence(
                                "D1",
                                ("D1", reg),
                                doc,
                                "table_row",
                                rn,
                                rn,
                                anchor=f"### A{m[1]}, wiersz {reg}",
                                source_ref=f"D1 A{m[1]}",
                                title=f"{reg}: {name[1] if name else ''}".strip(": "),
                                claim=desc,
                                eli=reg,
                                dates=[
                                    {"what": "utrata podstawy lub mocy", "date": d}
                                    for d in [first_date(lost)]
                                    if d
                                ],
                            )
                        )


def parse_numbered(parse, series, name, sections_ok):
    """D3/D5 style: '## Potwierdzone' with '### N. ...' findings."""
    doc = parse.doc(name, series)
    if not doc:
        return None
    for line, level, title in doc.heads:
        if level != 2:
            continue
        if not sections_ok(title):
            if not title.startswith("Błędy metadanych"):
                parse.skip(
                    doc, line, title, "sekcja bez znalezisk (obserwacje, odrzucone)"
                )
            continue
        start, end = doc.section(line, level)
        for n, lv, t in doc.heads:
            if start <= n <= end and lv == 3:
                occ = heading_finding(parse, doc, series, n, lv, t)
                if occ is None:
                    continue
                text, qs = legal_quotes(occ["detail"])
                occ["quotes"] += [{"text": q, "origin": "Przepis"} for q in qs]
                occ["mentions"] = list(dict.fromkeys(occ["mentions"] + elis(text)))
                parse.occ.append(occ)
    return doc


def parse_d3(parse):
    parse_numbered(
        parse, "D3", "d3_findings.md", lambda t: t.startswith("Potwierdzone")
    )
    path = parse.root / "d3_findings.json"
    if not path.exists():
        parse.problems.append(
            {"file": "d3_findings.json", "line": None, "reason": "missing_file"}
        )
        return
    parse.used["d3_findings.json"] = "D3"
    data = json.loads(path.read_text(encoding="utf-8"))
    doc = Src("d3_findings.json", ymd(data.get("snapshot")))
    for i, ref in enumerate(data.get("refs", [])):
        m = re.fullmatch(r"F(\d+)([a-z]?)", str(ref.get("id", "")))
        citing = str(ref.get("citing", "")).split(" ", 1)
        if not m or len(citing) != 2 or not ELI.fullmatch(citing[0]):
            parse.problems.append(
                {
                    "file": doc.name,
                    "line": None,
                    "reason": "unparsed_record",
                    "text": json.dumps(ref)[:300],
                    "index": i,
                }
            )
            continue
        number = str(int(m[1]))
        shown, label = address_label(citing[1])
        dates = [
            {"what": what, "date": ymd(ref.get(k))}
            for k, what in (
                ("citing_since", "przepis odsyłający w obecnym brzmieniu od"),
                ("target_gone", "cel odesłania przestał istnieć"),
                ("citing_until", "przepis odsyłający do"),
            )
            if ymd(ref.get(k))
        ]
        target = ref.get("target", "")
        notes = [
            k
            for k in (
                "never_existed",
                "never_in_force",
                "sibling_fixed",
                "bridge",
                "intended",
            )
            if ref.get(k)
        ]
        parse.occ.append(
            occurrence(
                "D3",
                ("D3", number),
                doc,
                "structured",
                None,
                None,
                anchor=f"refs[{ref['id']}]",
                source_ref=f"D3 #{number} ({ref['id']})",
                eli=citing[0],
                provision=shown,
                label=label,
                claim=f"{ref['id']}: {citing[0]} {shown} → {target}"
                + (f" ({', '.join(notes)})" if notes else ""),
                dates=dates,
                evidence=[
                    {
                        "type": "formal_date_test",
                        "detail": f"{ref['id']}: dane wejściowe twierdzeń Lean D3 (citing_since, target_gone"
                        + (", " + ", ".join(notes) if notes else "")
                        + ").",
                        "file": doc.name,
                    }
                ],
            )
        )


def parse_d4(parse):
    doc = parse.doc("d4_findings.md", "D4")
    if not doc:
        return
    for line, level, title in doc.heads:
        if level not in (2, 3):
            continue
        start, end = doc.section(line, level)
        if title.startswith(("D4-A.", "D4-A2.")):
            sub_end = end
            for n, lv, _ in doc.heads:
                if n > line and lv <= 3:
                    sub_end = n - 1
                    break
            for header, rows, bad in doc.tables(start, sub_end):
                for bn, text in bad:
                    parse.problem(doc, bn, "table_row_columns", text)
                for rn, row in rows:
                    cell = dict(zip(header, row, strict=True))
                    act = cell.get("akt", "")
                    eli = (elis(act) or [None])[0]
                    if not eli:
                        parse.problem(doc, rn, "table_row_without_eli")
                        continue
                    eli_date = cell.get("eli entryintoforce", "")
                    text_date = strip_md(cell.get("wg tekstu aktu", ""))
                    rule = strip_md(
                        cell.get("przepis o wejsciu w zycie", cell.get("przepis", ""))
                    )
                    published = cell.get("ogloszenie (eli)", "")
                    q = quotes(rule)
                    parse.occ.append(
                        occurrence(
                            "D4",
                            ("D4", eli, "entry"),
                            doc,
                            "table_row",
                            rn,
                            rn,
                            anchor=f"### {title[:40]}, wiersz {eli}",
                            source_ref=f"D4 {title.split('.')[0]} {eli}",
                            title=f"{strip_md(act)[:160]}: ELI {eli_date}, według tekstu {text_date}",
                            claim=f"Data wejścia w życie w ELI {eli_date}, według tekstu aktu {text_date} ({rule}); ogłoszenie {published}.",
                            eli=eli,
                            quotes=[
                                {"text": x, "origin": "przepis o wejściu w życie"}
                                for x in q
                            ],
                            dates=[
                                {"what": w, "date": d}
                                for w, d in (
                                    ("wejście w życie według ELI", eli_date),
                                    ("wejście w życie według tekstu", text_date),
                                    ("ogłoszenie według ELI", published),
                                )
                                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d or "")
                            ],
                            subtype=None,
                        )
                    )
        elif title.startswith("D4-B."):
            for n, e, _, text in doc.items(start, end):
                m = re.match(r"^\*\*([^*]+)\*\*:?\s*(.*)$", text)
                if not m:
                    parse.problem(doc, n, "unparsed_item", text)
                    continue
                head, rest = m[1].strip(), m[2]
                found = elis(head)
                if head.startswith("Pominięte"):
                    parse.skipped.append(
                        {
                            "file": doc.name,
                            "heading": head,
                            "lines": [n, e],
                            "items": 1,
                            "reason": "pominięte w źródle",
                        }
                    )
                    continue
                status, subtype = "confirmed", "status"
                if head.startswith("Nierozstrzygnięte"):
                    status, found = "needs_review", elis(rest)[:2]
                elif not found:
                    status, subtype = "observation", "observation"
                    found = elis(rest)[:1]
                if not found:
                    parse.problem(doc, n, "item_without_eli", text)
                    continue
                for eli in found if status == "needs_review" else found[:1]:
                    parse.occ.append(
                        occurrence(
                            "D4",
                            ("D4", eli, subtype),
                            doc,
                            "finding",
                            n,
                            e,
                            anchor=f"### D4-B, {head[:60]}",
                            source_ref=f"D4-B {head[:60]}",
                            title=strip_md(head + ": " + rest)[:240],
                            claim=strip_md(rest),
                            eli=eli,
                            status=status,
                            subtype=subtype,
                            dates=dates_in(rest, "w opisie")[:4],
                        )
                    )
        elif level == 2 and not title.startswith("D4-A"):
            parse.skip(doc, line, title, "sekcja bez znalezisk (obserwacje)")


def parse_d5(parse):
    doc = parse_numbered(
        parse, "D5", "d5_findings.md", lambda t: t.startswith("Potwierdzone")
    )
    if doc:
        for line, level, title in doc.heads:
            if level == 2 and title.startswith("Błędy metadanych"):
                start, end = doc.section(line, level)
                for header, rows, bad in doc.tables(start, end):
                    for bn, text in bad:
                        parse.problem(doc, bn, "table_row_columns", text)
                    for rn, row in rows:
                        cell = dict(zip(header, row, strict=True))
                        eli = (elis(cell.get("rozporzadzenie", "")) or [None])[0]
                        if not eli:
                            parse.problem(doc, rn, "table_row_without_eli")
                            continue
                        isap = strip_md(cell.get("eli: podstawa", ""))
                        pre = strip_md(cell.get("preambula", ""))
                        parse.occ.append(
                            occurrence(
                                "D5",
                                ("D5", eli, "metadata"),
                                doc,
                                "table_row",
                                rn,
                                rn,
                                anchor=f"## {title[:40]}, wiersz {eli}",
                                source_ref=f"D5 metadane {eli}",
                                title=f"{strip_md(cell.get('rozporzadzenie', ''))}: ELI podaje {isap}, preambuła {pre}",
                                claim=f"Pole ELI „Podstawa prawna z art.”: {isap}; preambuła: {pre}.",
                                eli=eli,
                                label="Początek",
                                provision="preambuła",
                                subtype="metadata",
                                dup_key=meta_key(isap, pre),
                                quotes=[],
                            )
                        )
                # the trailing status note is prose, not a table row
                for n in range(start, end + 1):
                    if doc.lines[n - 1].startswith("Do tego dochodzi błąd statusu"):
                        parse.skipped.append(
                            {
                                "file": doc.name,
                                "heading": title,
                                "lines": [n, n],
                                "items": 1,
                                "reason": "proza o błędzie statusu (DU/2007/707), bez wiersza tabeli",
                            }
                        )
    path = parse.root / "d5_findings.json"
    if not path.exists():
        parse.problems.append(
            {"file": "d5_findings.json", "line": None, "reason": "missing_file"}
        )
        return
    parse.used["d5_findings.json"] = "D5"
    data = json.loads(path.read_text(encoding="utf-8"))
    jdoc = Src("d5_findings.json", ymd(data.get("snapshot")))
    for i, d in enumerate(data.get("delegations", [])):
        unit = str(d.get("unit", "")).split(" ", 1)
        if not d.get("finding") or len(unit) != 2 or not ELI.fullmatch(unit[0]):
            parse.problems.append(
                {
                    "file": jdoc.name,
                    "line": None,
                    "reason": "unparsed_record",
                    "text": json.dumps(d)[:300],
                    "index": i,
                }
            )
            continue
        shown, label = address_label(unit[1])
        dates = (
            [
                {
                    "what": "upoważnienie w obecnym brzmieniu od",
                    "date": ymd(d.get("since")),
                }
            ]
            if ymd(d.get("since"))
            else []
        )
        for impl in d.get("impls", []):
            for k, what in (
                ("lost_on", "pierwszy dzień bez rozporządzenia"),
                ("kept_from", "utrzymane przepisem przejściowym od"),
            ):
                if ymd(impl.get(k)):
                    dates.append(
                        {"what": f"{what} ({impl.get('id')})", "date": ymd(impl.get(k))}
                    )
        parse.occ.append(
            occurrence(
                "D5",
                ("D5", str(d["finding"])),
                jdoc,
                "structured",
                None,
                None,
                anchor=f"delegations[{d.get('id')}]",
                source_ref=f"D5 #{d['finding']} ({d.get('id')})",
                eli=unit[0],
                provision=shown,
                label=label,
                claim=f"{d.get('id')}: {unit[0]} {shown}; rozporządzenia: "
                + (", ".join(i.get("id", "?") for i in d.get("impls", [])) or "brak"),
                dates=dates,
                qualifiers=["weaker"] if d.get("weak") else [],
                evidence=[
                    {
                        "type": "formal_date_test",
                        "detail": f"{d.get('id')}: dane wejściowe twierdzeń Lean D5 (since, lost_on, kept_from).",
                        "file": jdoc.name,
                    }
                ],
            )
        )


def meta_key(isap, preamble):
    """Same wrong metadata address and same preamble address, however the cells are written."""
    a, b = provision(isap)[0], provision(preamble)[0]
    if not a or not b:
        return None
    return "meta:" + provision_key(a) + ">" + provision_key(b)


def parse_d6(parse):
    doc = parse.doc("d6_findings.md", "D6")
    if not doc:
        return
    for line, level, title in doc.heads:
        if level == 3 and title.startswith("D6 #"):
            parent = doc.parent(line, 3)
            section_eli = elis(parent[2]) if parent else []
            occ = heading_finding(
                parse, doc, "D6", line, level, title.replace("D6 #", "D6 ", 1)
            )
            if occ is None:
                continue
            if len(section_eli) == 1:
                occ["section_eli"] = section_eli[0]
            if parent:
                occ["reported"] = first_date(parent[2]) or doc.date
            parse.occ.append(occ)
        elif level == 3 and not title.startswith("D6 #"):
            parse.skip(
                doc,
                line,
                title,
                "wskazania modelu poza numerowaną listą (tabele werdyktów)",
            )
        elif level == 2:
            start, end = doc.section(line, 2)
            first = next(
                (n for n, lv, _ in doc.heads if start <= n <= end and lv == 3), end + 1
            )
            rows = sum(
                1
                for i in range(start, first)
                if doc.lines[i - 1].startswith("|")
                and not re.match(r"^\|[\s:|-]+\|?$", doc.lines[i - 1])
            )
            if rows:
                parse.skip(
                    doc,
                    line,
                    title,
                    "tabela werdyktów modelu (nagłówek i wiersze), nie numerowane znaleziska",
                    rows,
                )


def parse_d8(parse):
    doc = parse.doc("d8_findings.md", "D8")
    if not doc:
        return
    for line, level, title in doc.heads:
        if level == 3 and title.startswith("D8 #"):
            occ = heading_finding(
                parse, doc, "D8", line, level, title.replace("D8 #", "D8 ", 1)
            )
            if occ is None:
                continue
            found = judgments(occ["detail"])
            if found:
                occ["judgments"] = found
                occ["evidence"].append(
                    {
                        "type": "court_ruling",
                        "detail": "Orzeczenie w opisie: "
                        + "; ".join(j["signature"] for j in found),
                        "file": doc.name,
                    }
                )
            parse.occ.append(occ)
        elif level == 2 and title.startswith("Zestawienie"):
            start, end = doc.section(line, level)
            for header, rows, bad in doc.tables(start, end):
                for bn, text in bad:
                    parse.problem(doc, bn, "table_row_columns", text)
                for rn, row in rows:
                    cell = dict(zip(header, row, strict=True))
                    number = cell.get("#", "").strip()
                    if not number.isdigit():
                        parse.problem(doc, rn, "table_row_without_number")
                        continue
                    eu = strip_md(cell.get("akt ue (koniec mocy)", ""))
                    parse.occ.append(
                        occurrence(
                            "D8",
                            ("D8", number),
                            doc,
                            "table_row",
                            rn,
                            rn,
                            anchor=f"## Zestawienie, wiersz {number}",
                            source_ref=f"D8 #{number}",
                            title=strip_md(cell.get("ustawa, przepis", "")),
                            claim="; ".join(
                                f"{h}: {strip_md(v)}"
                                for h, v in zip(header, row, strict=True)
                            ),
                            dates=dates_in(eu, "koniec mocy aktu UE"),
                        )
                    )
        elif level == 2 and title.startswith(
            ("Przeczytane, słabsze", "Odrzucone", "Do zrobienia", "Skala")
        ):
            parse.skip(doc, line, title, "sekcja bez numerowanych znalezisk")


def parse_d9(parse):
    doc = parse.doc("d9_findings.md", "D9")
    if not doc:
        return
    for line, level, title in doc.heads:
        if level == 3 and title.startswith("D9 #"):
            occ = heading_finding(
                parse, doc, "D9", line, level, title.replace("D9 #", "D9 ", 1)
            )
            if occ is None:
                continue
            found = judgments(occ["detail"])
            occ["judgments"] = found
            if not found:
                parse.problem(doc, line, "court_ruling_without_signature")
            occ["evidence"].append(
                {
                    "type": "court_ruling",
                    "detail": "; ".join(
                        " ".join(
                            x for x in (j["court"], j["date"], j["signature"]) if x
                        )
                        for j in found
                    )
                    or "brak sygnatury w opisie",
                    "file": doc.name,
                }
            )
            parse.occ.append(occ)
        elif level == 2 and title.startswith("Potwierdzenia"):
            start, end = doc.section(line, level)
            for n, e, _, text in doc.items(start, end):
                m = re.match(r"^\*\*(D\d+)\s+#(\d+)\s*\(([^)]*)\)", text)
                if not m:
                    parse.problem(doc, n, "unparsed_item", text)
                    continue
                found = judgments(text)
                related = m[1] == "D6"
                parse.occ.append(
                    occurrence(
                        m[1],
                        (m[1], m[2]),
                        doc,
                        "court_confirmation",
                        n,
                        e,
                        origin="D9",
                        anchor=f"## Potwierdzenia, {m[1]} #{m[2]}",
                        source_ref=f"D9 potwierdzenie {m[1]} #{m[2]}",
                        title=m[3],
                        claim="",
                        judgments=found,
                        evidence=[
                            {
                                "type": "court_ruling",
                                "detail": strip_md(text)[:600],
                                "file": doc.name,
                            }
                        ],
                        caveats=[
                            "Orzeczenie dotyczy tego samego artykułu, ale nie musi opisywać tej samej wady (wg źródła: „jedyny ślad”)."
                        ]
                        if related
                        else [],
                    )
                )
        elif level in (2, 3) and not title.startswith(
            ("D9 #", "Pozycje", "Partia 5 (", "Metoda")
        ):
            parse.skip(
                doc,
                line,
                title,
                "sekcja bez numerowanych znalezisk (luki, słabsze, odrzucone)",
            )


def parse_m1(parse):
    doc = parse.doc("m1_isap_metadata.md", "M1")
    if not doc:
        return
    for header, rows, bad in doc.tables(1, len(doc.lines)):
        for bn, text in bad:
            parse.problem(doc, bn, "table_row_columns", text)
        for rn, row in rows:
            cell = dict(zip(header, row, strict=True))
            raw = cell.get("regulation", "")
            eli = (elis(raw) or [None])[0]
            if not eli:
                parse.problem(doc, rn, "table_row_without_eli")
                continue
            url = re.search(
                r"\((https://isap\.sejm\.gov\.pl/isap\.nsf/DocDetails\.xsp\?id=W[DM]U\d+)\)",
                raw,
            )
            isap = strip_md(cell.get("isap metadata", ""))
            pre = strip_md(cell.get("preamble (dziennik ustaw)", ""))
            statute = strip_md(cell.get("statute", ""))
            parse.occ.append(
                occurrence(
                    "M1",
                    ("M1", eli),
                    doc,
                    "table_row",
                    rn,
                    rn,
                    anchor=f"tabela, wiersz {eli}",
                    source_ref=f"M1 {eli}",
                    title=f"{strip_md(raw)[:140]}: ISAP {isap}, preambuła {pre}",
                    claim=f"Pole ISAP „Podstawa prawna z art.” dla {statute}: {isap}; preambuła: {pre}; klasa: {strip_md(cell.get('class', ''))}.",
                    eli=eli,
                    label="Początek",
                    provision="preambuła",
                    quotes=[{"text": pre, "origin": "preambuła (adres)"}]
                    if pre
                    else [],
                    dup_key=meta_key(isap, pre),
                    urls=[{"label": "ISAP", "url": url[1]}] if url else [],
                )
            )


def parse_report(parse):
    doc = parse.doc("REPORT.md", "REPORT")
    if not doc:
        return
    listing = next(
        (n for n, lv, t in doc.heads if lv == 2 and t.startswith("Lista znalezisk")),
        None,
    )
    for line, level, title in doc.heads:
        if level == 2 and title != "Lista znalezisk":
            parse.skip(
                doc,
                line,
                title,
                "część opisowa raportu (zestawienia i przykłady), nie lista pozycji",
            )
            continue
        if level != 3 or not listing or line < listing:
            continue
        m = re.match(r"^(D\d+|M\d+)(?:/D\d+)?:", title)
        if not m:
            continue
        series = m[1]
        start, end = doc.section(line, level)
        numbered = [it for it in doc.items(start, end) if it[2]]
        if not numbered:
            parse.skip(
                doc, line, title, "lista opisowa bez numerów; pozycje są w pliku serii"
            )
            continue
        for n, e, number, text in numbered:
            claim = strip_md(text)
            mq = re.match(r"^\(([^)]*)\)\s*(.*)$", claim)
            qual = mq[1] if mq else ""
            parse.occ.append(
                occurrence(
                    series,
                    (series, number),
                    doc,
                    "summary",
                    n,
                    e,
                    origin="REPORT",
                    anchor=f"### {title[:40]}, poz. {number}",
                    source_ref=f"{series} #{number}",
                    title=(mq[2] if mq else claim)[:240],
                    claim=mq[2] if mq else claim,
                    qualifiers=qualifiers(qual),
                    mentions=elis(claim),
                    judgments=judgments(claim) if series == "D9" else [],
                )
            )


PARSERS = {
    "quote_check": parse_quote_check,
    "D1": parse_d1,
    "D3": parse_d3,
    "D4": parse_d4,
    "D5": parse_d5,
    "D6": parse_d6,
    "D8": parse_d8,
    "D9": parse_d9,
    "M1": parse_m1,
    "REPORT": parse_report,
}


def read_results(root):
    parse = Parse(root)
    for series in (*ORDER, "REPORT"):
        PARSERS[series](parse)
    for occ in parse.occ:
        target = parse.aliases.get(occ["key"])
        if target and occ["key"] != target:
            occ["caveats"].append(
                f"Wystąpienie dla {occ['key'][0]} #{occ['key'][1]} przypisane do #{target[1]}, bo źródło uznało je za tę samą pozycję."
            )
            occ["key"] = target
            occ["aliased"] = True
    used = set(parse.used)
    unused = []
    for path in sorted(p for p in Path(root).rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        if rel in used:
            continue
        reason = next(
            (r for pat, r in NOT_IMPORTED if re.search(pat, rel)),
            "nieznany plik, nie importowany",
        )
        unused.append({"file": rel, "reason": reason})
    return parse, unused


# ---------------------------------------------------------------- release lookups


class Release:
    """Read-only lookups in a release: act titles, units, stable IDs, version category."""

    def __init__(self, root):
        self.root = Path(root) if root else None
        self.titles, self.meta, self.flags = {}, {}, {}
        self.statutes = []
        if not self.root:
            return
        with closing(ro(self.root / "acts.sqlite")) as db:
            for eli, kind, title, flags, metadata in db.execute(
                "SELECT eli,kind,title,flags,metadata FROM acts"
            ):
                self.titles[eli] = title
                self.flags[eli] = json.loads(flags or "[]")
                try:
                    m = json.loads(metadata or "{}")
                except ValueError:
                    m = {}
                self.meta[eli] = {k: m.get(k) for k in ("pdf", "change_date", "status")}
                # Real releases use statute/constitution; older snapshots the Polish type.
                if fold(kind or "") in (
                    "statute",
                    "constitution",
                    "ustawa",
                    "konstytucja",
                ):
                    self.statutes.append((eli, fold(title)))
        self.units = self.root / "units.sqlite"
        self.identity = self.root / "identity.sqlite"
        self.versions = self.root / "versions.sqlite"
        self._units = {}

    def act(self, name):
        """(eli, method, candidates) for an act name such as 'Ustawa o sporcie' or 'KPA'."""
        if not name or not self.statutes:
            return None, None, []
        raw = fold(name).strip(" .,:;")
        raw = re.sub(r"\s+", " ", raw)
        phrase = FOLDED_ALIASES.get(raw)
        method = "alias" if phrase else "title"
        if phrase and ELI.fullmatch(phrase):
            return phrase, "alias", [phrase]
        if not phrase:
            phrase = re.sub(r"^(ustawa|ustawy|ustawie)\s+", "", raw)
            phrase = re.sub(r"\s*\(.*$", "", phrase).strip()
        if len(phrase) < 5:
            return None, None, []
        lead = r"r\.\s*(?:-\s*)?"
        exact = [
            e
            for e, t in self.statutes
            if re.search(lead + re.escape(phrase) + r"\.?$", t)
        ]
        if len(exact) == 1:
            return exact[0], method, exact
        prefix = [
            e
            for e, t in self.statutes
            if re.search(lead + re.escape(phrase) + r"\b", t)
        ]
        if len(prefix) == 1:
            return prefix[0], method + "_prefix", prefix
        return None, None, (exact or prefix)[:5]

    def act_units(self, eli):
        if eli not in self._units:
            with closing(ro(self.units)) as db:
                self._units[eli] = [
                    dict(r)
                    for r in db.execute(
                        "SELECT id,label,seq,body FROM units WHERE eli=? ORDER BY seq",
                        (eli,),
                    )
                ]
            if len(self._units) > 64:
                self._units.pop(next(iter(self._units)))
        return self._units[eli]

    def stable(self, fragments):
        if not fragments or not self.identity.exists():
            return {}
        from tools import identity

        return {k: v[0] for k, v in identity.annotate(self.identity, fragments).items()}

    def category(self, eli):
        if not self.versions.exists():
            return None
        with closing(ro(self.versions)) as db:
            row = db.execute(
                "SELECT category FROM versions WHERE eli=?", (eli,)
            ).fetchone()
        return row[0] if row else None


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def segments(quote):
    parts = re.split(r"\[…\]|\[\.\.\.\]|\(…\)|…|\.\.\.", quote)
    return [p.strip(" ,;:") for p in parts if len(p.split()) >= 3]


def loose(part):
    """Normalised quote that tolerates footnote markers after numbers ("ust. 24)")."""
    pattern = re.sub(r"(\d+)", r"\1(?:\\d{1,3}\\))?", re.escape(normalize(part)))
    return re.compile(pattern)


def locate(release, eli, label, quote_list):
    """Quote outcomes against the local text of the act. Not found is not an error."""
    if not release.root:
        return "no_release", None, [], quote_list
    if not eli:
        return "no_act", None, [], quote_list
    if eli not in release.titles:
        return "act_not_local", None, [], quote_list
    units = release.act_units(eli)
    by_label = [u for u in units if label and u["label"] == label]
    levels = {"exact": 0, "normalized": 1, "letters": 2}
    out, hit_units = [], []
    for q in quote_list:
        parts = segments(q["text"])
        if not parts:
            out.append({**q, "match": "too_short"})
            continue
        worst, where = 0, set()
        for part in parts:
            best = None
            # Short fragments only count inside the named provision, unless none is named.
            pools = (by_label, units) if len(part) >= 25 or not label else (by_label,)
            pattern = loose(part)
            for pool in pools:
                for u in pool:
                    body = u["body"]
                    if part in body:
                        lvl = 0
                    elif normalize(part) in u.setdefault(
                        "_n", normalize(body)
                    ) or pattern.search(u["_n"]):
                        lvl = 1
                    elif letters(part) in u.setdefault("_l", letters(body)):
                        lvl = 2
                    else:
                        continue
                    if best is None or lvl < best[0]:
                        best = (lvl, {u["id"]})
                    elif lvl == best[0]:
                        best[1].add(u["id"])
                if best is not None:
                    break
            if best is None:
                worst = None
                break
            worst = max(worst, best[0])
            where |= best[1]
        if worst is None:
            out.append({**q, "match": "not_found"})
        else:
            name = next(k for k, v in levels.items() if v == worst)
            out.append({**q, "match": name, "fragments": sorted(where)})
            hit_units.append(where)
    checked = [q for q in out if q["match"] != "too_short"]
    if not checked:
        outcome = "no_quote"
    elif all(q["match"] == "not_found" for q in checked):
        outcome = "not_found"
    elif any(q["match"] == "not_found" for q in checked):
        outcome = "partial"
    else:
        outcome = max((q["match"] for q in checked), key=lambda m: levels[m])
    fragment = None
    common = set.intersection(*hit_units) if hit_units else set()
    if len(common) == 1:
        fragment = next(iter(common))
    elif len(by_label) == 1 and (not hit_units or by_label[0]["id"] in common):
        fragment = by_label[0]["id"]
    candidates = []
    if not fragment:
        if len(common) > 1:
            candidates = sorted(common)
        elif len(by_label) > 1:
            candidates = [u["id"] for u in by_label]
    stable = release.stable([x for x in [fragment, *candidates] if x])
    for q in out:
        if q.get("fragments"):
            ids = release.stable(q["fragments"])
            q["unit_ids"] = [ids.get(f, f) for f in q.pop("fragments")]
    located = {
        "fragment_id": fragment,
        "unit_id": stable.get(fragment) if fragment else None,
        "candidates": [stable.get(c, c) for c in candidates],
    }
    return outcome, located, candidates, out


# ---------------------------------------------------------------- merge, dedup


def group_key(occ):
    return "|".join(str(x) for x in occ["key"])


def finding_id(series, key):
    return "fd-" + sha(SCHEMA + "\0" + series + "\0" + key)[:16]


def series_rank(series):
    return ORDER.index(series) if series in ORDER else len(ORDER)


def build_records(parse, release):
    groups = defaultdict(list)
    for occ in parse.occ:
        groups[group_key(occ)].append(occ)
    # Resolve act names per group before merging (merge never crosses different ELI).
    resolution = {key: resolve_act(occs, release) for key, occs in groups.items()}
    # Cross-group merge: same ELI and same provision and (shared long quote or same
    # metadata claim) and similar wording. Weaker overlaps are linked as possibly same.
    keys = sorted(groups, key=lambda k: (series_rank(k.split("|")[0]), natural(k)))
    parent = {k: k for k in keys}

    def find(k):
        while parent[k] != k:
            k = parent[k]
        return k

    merges, maybe = [], []
    by_eli = defaultdict(list)
    for k in keys:
        if resolution[k]["eli"]:
            by_eli[resolution[k]["eli"]].append(k)
    for ks in by_eli.values():
        for i, a in enumerate(ks):
            for b in ks[i + 1 :]:
                fa, fb = (
                    facts(groups[a], resolution[a]),
                    facts(groups[b], resolution[b]),
                )
                same_label = fa["label"] and fa["label"] == fb["label"]
                shared_eu = fa["eu"] & fb["eu"]
                shared = fa["quotes"] & fb["quotes"]
                sim = jaccard(fa["text"], fb["text"])
                meta = fa["dup"] and fa["dup"] == fb["dup"]
                same_series = a.split("|")[0] == b.split("|")[0]
                # Within one series the source's own numbering decides: link, never merge.
                if not same_series and (meta or (same_label and shared and sim >= 0.5)):
                    parent[find(b)] = find(a)
                    merges.append(
                        {
                            "into": a,
                            "merged": b,
                            "reason": "metadata_claim" if meta else "provision_quote",
                            "similarity": round(sim, 2),
                        }
                    )
                elif (
                    same_label
                    and (shared or sim >= 0.25)
                    or sim >= 0.5
                    or shared
                    or shared_eu
                ):
                    reason = (
                        "same_provision"
                        if same_label
                        else "shared_quote"
                        if shared
                        else "shared_cited_act"
                        if shared_eu and sim < 0.5
                        else "similar_text"
                    )
                    maybe.append((a, b, round(sim, 2), reason))
    clusters = defaultdict(list)
    for k in keys:
        clusters[find(k)].append(k)
    records = []
    for root_key, members in clusters.items():
        occs = [o for m in members for o in groups[m]]
        rec = merge(root_key, members, occs, resolution, release)
        records.append(rec)
    ids = {k: finding_id(find(k).split("|")[0], find(k)) for k in keys}
    related = []
    for a, b, sim, reason in maybe:
        ia, ib = ids[a], ids[b]
        if ia != ib:
            related.append(
                {"a": min(ia, ib), "b": max(ia, ib), "score": sim, "reason": reason}
            )
    related = list({(r["a"], r["b"]): r for r in related}.values())
    return records, merges, related


AUTHORITY = (
    ("structured", "dane strukturalne serii (JSON)"),
    ("quote_check", "kontrola cytatów (ELI tekstu ujednoliconego)"),
    ("table_row", "wiersz tabeli serii"),
    ("finding", "ELI przy nazwie aktu w nagłówku"),
)


def resolve_act(occs, release):
    """Act of a finding: {eli, method, candidates, label, provision, conflicts, refs}.

    Authority order: structured JSON, quote check, table row, ELI right after the act name
    in a heading, the act name resolved against release titles, a section heading.
    """
    ordered = sorted(occs, key=kind_rank)
    seen = []
    for kind, _ in AUTHORITY:
        for o in ordered:
            if o["kind"] == kind and o["eli"] and o["eli"] not in seen:
                seen.append(o["eli"])
    out = {
        "eli": None,
        "method": None,
        "candidates": [],
        "label": None,
        "provision": None,
    }
    for kind, _ in AUTHORITY:
        o = next((o for o in ordered if o["kind"] == kind and o["eli"]), None)
        if o:
            out.update(
                eli=o["eli"], method=kind, label=o["label"], provision=o["provision"]
            )
            break
    if not out["eli"]:
        for o in ordered:
            names = [o.get("act_name")]
            if o.get("act_title"):
                names.append(re.sub(r"^Ustawa z dnia .*? r\.\s*", "", o["act_title"]))
            for name in names:
                found, method, cands = release.act(name)
                if found:
                    out.update(
                        eli=found,
                        method=method,
                        label=o["label"],
                        provision=o["provision"],
                    )
                    break
                out["candidates"] = out["candidates"] or cands
            if out["eli"]:
                break
    if out["eli"] and out["method"] not in ("structured", "quote_check"):
        named = [o for o in ordered if o.get("act_name")]
        if named:
            found = release.act(named[0]["act_name"])[0]
            if found and found not in seen and found != out["eli"]:
                seen.append(found)
    if not out["eli"]:
        section = next(
            (o["section_eli"] for o in ordered if o.get("section_eli")), None
        )
        if section:
            main = next((o for o in ordered if o["kind"] == "finding"), ordered[0])
            out.update(
                eli=section,
                method="section",
                label=main["label"],
                provision=main["provision"],
            )
    if out["eli"] and not out["label"]:
        out["label"] = next((o["label"] for o in ordered if o["label"]), None)
        out["provision"] = out["provision"] or next(
            (o["provision"] for o in ordered if o["provision"]), None
        )
    if out["eli"] and not out["provision"]:
        out["provision"] = next(
            (
                o["provision"]
                for o in ordered
                if o["provision"] and o["label"] in (None, out["label"])
            ),
            None,
        )
    out["conflicts"] = [e for e in seen if e != out["eli"]]
    refs = []
    for o in ordered:
        if o["kind"] == "structured" and (o["eli"], o["label"]) not in [
            (r["eli"], r["label"]) for r in refs
        ]:
            refs.append(
                {"eli": o["eli"], "provision": o["provision"], "label": o["label"]}
            )
    out["refs"] = refs
    return out


def natural(key):
    return [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", key)]


def kind_rank(occ):
    return (
        KINDS.index(occ["kind"]) if occ["kind"] in KINDS else 9,
        series_rank(occ["origin"]),
    )


EU_CONTEXT = re.compile(
    r"rozporządz|dyrektyw|decyzj|\((?:UE|WE|EWG|EURATOM)|\bnr\s*$", re.IGNORECASE
)


def eu_acts(text):
    """EU act numbers such as 98/2013 or 2019/1148, cited in an EU context (not DU/ ELIs)."""
    out = set()
    for m in re.finditer(r"(?<![\w/])(\d{1,4}/\d{2,4})(?![\w/])", text):
        if EU_CONTEXT.search(text[max(0, m.start() - 60) : m.start()]):
            out.add(m[1])
    return out


def facts(occs, act):
    label = act["label"]
    qs = {
        normalize(q["text"]) for o in occs for q in o["quotes"] if len(q["text"]) >= 25
    }
    text = " ".join(o["claim"] or o["title"] for o in occs)
    dup = next((o["dup_key"] for o in occs if o["dup_key"]), None)
    eu = eu_acts(text)
    return {"label": label, "quotes": qs, "text": text, "dup": dup, "eu": eu}


def merge(root_key, members, occs, resolution, release):
    series = root_key.split("|")[0]
    # Occurrences the source declared duplicates of another number go last, so the record
    # keeps the source's own number as source_ref whatever the order in the file.
    occs = sorted(
        occs,
        key=lambda o: (
            kind_rank(o),
            bool(o.get("aliased")),
            o["file"],
            o["line_start"] or 0,
        ),
    )
    main = occs[0]
    act = resolution[root_key]
    for m in members:
        if not act["eli"] and resolution[m]["eli"]:
            act = resolution[m]
    eli, method, cands = act["eli"], act["method"], act["candidates"]
    label, shown = act["label"], act["provision"]
    subtype = next((o["subtype"] for o in occs if o["subtype"]), None)
    vtype = SERIES_TYPE.get(
        f"{series}:{subtype}", SERIES_TYPE.get(series, "unverified")
    )
    if all(o["kind"] in ("quote_check", "court_confirmation") for o in occs):
        vtype = (
            "court_ruling"
            if all(o["kind"] == "court_confirmation" for o in occs)
            else "quote_check"
        )
    quote_list, seen = [], set()
    for o in occs:
        for q in o["quotes"]:
            k = normalize(q["text"])
            if k and k not in seen:
                seen.add(k)
                quote_list.append(
                    {
                        "text": q["text"],
                        "origin": q.get("origin"),
                        "source_level": q.get("source_level"),
                    }
                )
    targets = [(eli, label)] + [
        (r["eli"], r["label"])
        for r in act["refs"]
        if (r["eli"], r["label"]) != (eli, label)
    ]
    outcome, located, _, located_quotes = locate(release, eli, label, quote_list)
    for other, other_label in targets[1:]:
        if outcome not in ("not_found", "partial", "no_quote") or not other:
            break
        alt = locate(release, other, other_label, quote_list)
        if alt[0] in ("exact", "normalized", "letters"):
            outcome, located, _, located_quotes = alt
            eli, label = other, other_label
            break
    quote_list = located_quotes
    evidence = []
    for t, d in SERIES_EVIDENCE.get(
        f"{series}:{subtype}", SERIES_EVIDENCE.get(series, [])
    ):
        evidence.append({"type": t, "detail": d, "file": None, "scope": "seria"})
    for o in occs:
        for ev in o["evidence"]:
            if ev not in evidence:
                evidence.append(ev)
    quals = sorted({q for o in occs for q in o["qualifiers"]})
    statuses = {
        o["status"]
        for o in occs
        if o["kind"]
        not in ("quote_check", "court_confirmation", "summary", "structured")
    }
    status = (
        "needs_review"
        if "needs_review" in statuses
        else "observation"
        if statuses == {"observation"}
        else "confirmed"
        if statuses
        else "as_reported"
    )
    caveats = list(SERIES_CAVEATS.get(series, []))
    caveats.append(COMMON_CAVEAT)
    caveats += [QUALIFIERS[q] for q in quals]
    for o in occs:
        caveats += [c for c in o["caveats"] if c not in caveats]
    if vtype == "interpretation":
        caveats.append(
            "Ocena analityczna, sporna: typ weryfikacji to interpretacja, nie test formalny."
        )
    version = release.category(eli) if eli and release.root else None
    local = release.meta.get(eli, {}) if eli else {}
    if outcome in ("not_found", "partial"):
        kind = (
            "tekst ujednolicony"
            if str(local.get("pdf") or "").endswith("-U.pdf")
            else "tekst ogłoszony (pierwotny)"
        )
        note = f"Cytatu nie znaleziono w lokalnym tekście ({kind}"
        note += (
            f", zmiana w ELI {local['change_date'][:10]}"
            if local.get("change_date")
            else ""
        )
        note += f", kategoria wersji {version}" if version else ""
        caveats.append(
            note
            + "). Źródło mogło cytować inne brzmienie; to nie jest błąd znaleziska."
        )
    if outcome == "act_not_local":
        caveats.append("Aktu nie ma w lokalnym wydaniu; cytatu nie sprawdzono.")
    if version == "later_amendments":
        caveats.append(
            "Akt zmieniano po ostatnim tekście jednolitym; lokalny tekst może być nieaktualny."
        )
    if not eli:
        caveats.append("Importer nie ustalił aktu (ELI); nazwa aktu jak w źródle.")
    elif method in ("alias", "alias_prefix", "title", "title_prefix"):
        caveats.append(
            f"ELI ustalone przez importer z nazwy aktu ({method}), nie podane w źródle."
        )
    elif method == "section":
        caveats.append("ELI wzięte z nagłówka sekcji źródła, nie z samej pozycji.")
    if act["conflicts"]:
        caveats.append(
            "Źródła wskazują też inne akty: "
            + ", ".join(act["conflicts"])
            + " (np. kilka przepisów albo akt zmieniający)."
        )
    if located and located["candidates"] and not located["unit_id"]:
        caveats.append(
            "Kilka jednostek o tej etykiecie lub z tym cytatem; nie wybrano jednej."
        )
    dates = {
        "reported": sorted({o["reported"] for o in occs if o["reported"]}),
        "about": [],
    }
    for o in occs:
        for d in o["dates"]:
            if d not in dates["about"]:
                dates["about"].append(d)
    found_j, seen_sig = [], set()
    for o in occs:
        for j in o["judgments"]:
            if j["signature"] not in seen_sig:
                seen_sig.add(j["signature"])
                found_j.append(j)
    urls = []
    if eli:
        urls.append({"label": f"ELI {eli}", "url": f"https://eli.gov.pl/eli/{eli}/ogl"})
    for o in occs:
        urls += [u for u in o.get("urls", []) if u not in urls]
    for j in found_j:
        if j.get("saos_id"):
            urls.append(
                {
                    "label": f"SAOS {j['signature']}",
                    "url": f"https://www.saos.org.pl/judgments/{j['saos_id']}",
                }
            )
    title = (
        next(
            (
                o["title"]
                for o in occs
                if o["kind"] in ("finding", "table_row") and o["title"]
            ),
            None,
        )
        or main["title"]
    )
    claim = (
        next(
            (
                o["claim"]
                for o in occs
                if o["kind"] in ("finding", "table_row") and o["claim"]
            ),
            None,
        )
        or main["claim"]
        or title
    )
    detail = next((o["detail"] for o in occs if o["detail"]), "")
    also = sorted({o["origin"] for o in occs} - {series}, key=series_rank)
    refs = list(dict.fromkeys(o["source_ref"] for o in occs if o["source_ref"]))
    record = {
        "id": finding_id(series, root_key),
        "series": series,
        "also_in": also,
        "source_ref": refs[0] if refs else None,
        "source_refs": refs,
        "title": title,
        "claim": claim,
        "detail": detail,
        "eli": eli,
        "act_title": release.titles.get(eli) if eli else None,
        "act_method": method,
        "act_candidates": cands if not eli else [],
        "act_refs": act["refs"],
        "act_conflicts": act["conflicts"],
        "provision": shown,
        "label": label,
        "unit_id": located["unit_id"] if located else None,
        "fragment_id": located["fragment_id"] if located else None,
        "unit_candidates": located["candidates"] if located else [],
        "quotes": quote_list,
        "quote_match": outcome,
        "version_category": version,
        "sources": urls,
        "judgments": found_j,
        "dates": dates,
        "verification_type": vtype,
        "evidence": evidence,
        "caveats": caveats,
        "qualifiers": quals,
        "status": status,
        "occurrences": [
            {
                k: o[k]
                for k in (
                    "origin",
                    "file",
                    "anchor",
                    "line_start",
                    "line_end",
                    "kind",
                    "source_ref",
                )
            }
            for o in occs
        ],
    }
    record["content_hash"] = content_hash(record)
    return record


TRACKED = (
    "title",
    "claim",
    "eli",
    "provision",
    "quotes_text",
    "verification_type",
    "qualifiers",
    "detail",
)


def tracked(record):
    out = {k: record.get(k) for k in TRACKED}
    out["quotes_text"] = [q["text"] for q in record["quotes"]]
    return out


def content_hash(record):
    return sha(json.dumps(tracked(record), ensure_ascii=False, sort_keys=True))


# ---------------------------------------------------------------- store

DDL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE runs(run_id TEXT PRIMARY KEY, at TEXT NOT NULL, source TEXT, inputs TEXT, counts TEXT, changes INTEGER, pin TEXT);
CREATE TABLE reviews(seq INTEGER PRIMARY KEY, finding_id TEXT NOT NULL, at TEXT NOT NULL,
  kind TEXT NOT NULL, field TEXT, value TEXT, note TEXT, by TEXT);
CREATE TABLE findings(
  id TEXT PRIMARY KEY, series TEXT NOT NULL, also_in TEXT, source_ref TEXT, source_refs TEXT,
  title TEXT, claim TEXT, detail TEXT, eli TEXT, act_title TEXT, act_method TEXT, act_candidates TEXT,
  act_refs TEXT, act_conflicts TEXT,
  provision TEXT, label TEXT, unit_id TEXT, fragment_id TEXT, unit_candidates TEXT,
  quotes TEXT, quote_match TEXT, version_category TEXT, sources TEXT, judgments TEXT, dates TEXT,
  verification_type TEXT NOT NULL, evidence TEXT, caveats TEXT, qualifiers TEXT,
  status TEXT NOT NULL, source_status TEXT, occurrence_count INTEGER, content_hash TEXT,
  first_run TEXT, last_run TEXT, withdrawn_run TEXT);
CREATE TABLE occurrences(finding_id TEXT, origin TEXT, file TEXT, anchor TEXT, line_start INTEGER,
  line_end INTEGER, kind TEXT, source_ref TEXT);
CREATE TABLE related(a TEXT, b TEXT, score REAL, reason TEXT, PRIMARY KEY(a,b));
CREATE TABLE history(seq INTEGER PRIMARY KEY, finding_id TEXT NOT NULL, run_id TEXT NOT NULL,
  at TEXT NOT NULL, change TEXT NOT NULL, field TEXT, before TEXT, after TEXT);
CREATE INDEX f_eli ON findings(eli);
CREATE INDEX f_unit ON findings(unit_id);
CREATE INDEX f_series ON findings(series, verification_type, status);
CREATE INDEX o_finding ON occurrences(finding_id);
CREATE INDEX h_finding ON history(finding_id, seq);
CREATE INDEX r_finding ON reviews(finding_id, seq);
"""
JSON_FIELDS = (
    "also_in",
    "source_refs",
    "act_candidates",
    "act_refs",
    "act_conflicts",
    "unit_candidates",
    "quotes",
    "sources",
    "judgments",
    "dates",
    "evidence",
    "caveats",
    "qualifiers",
    # public files, rules 2 (tools.public_findings)
    "provisions",
    "acts_checked",
    "alternative_readings",
)


def previous_state(path):
    if not path.exists():
        return None
    with closing(ro(path)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        return {
            "findings": {
                r["id"]: dict(r) for r in db.execute("SELECT * FROM findings")
            },
            "history": [
                dict(r) for r in db.execute("SELECT * FROM history ORDER BY seq")
            ],
            "runs": [
                dict(r) for r in db.execute("SELECT * FROM runs ORDER BY at, run_id")
            ],
            # Manual assessments and corrections survive every re-import (N03).
            "reviews": [
                dict(r) for r in db.execute("SELECT * FROM reviews ORDER BY seq")
            ]
            if "reviews" in tables
            else [],
        }


def diff(old, new):
    """Changed tracked fields between a stored row and a new record."""
    before = json.loads(old.get("tracked") or "{}") if old.get("tracked") else None
    after = tracked(new)
    if before is None:
        return ["content"] if old["content_hash"] != new["content_hash"] else []
    return [k for k in TRACKED if before.get(k) != after.get(k)]


def store(path, records, related, run, previous):
    tmp = path.with_name(path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    at, run_id = run["at"], run["run_id"]
    history = list(previous["history"]) if previous else []
    old = previous["findings"] if previous else {}
    changes = []
    current = {r["id"] for r in records}
    for r in records:
        prev = old.get(r["id"])
        r["first_run"] = prev["first_run"] if prev else run_id
        if prev is None:
            changes.append((r["id"], "created", None, None, r["status"]))
            continue
        if prev["status"] == "withdrawn":
            changes.append((r["id"], "restored", "status", "withdrawn", r["status"]))
        elif prev["source_status"] != r["status"]:
            changes.append(
                (
                    r["id"],
                    "status_changed",
                    "status",
                    prev["source_status"],
                    r["status"],
                )
            )
        fields = diff(prev, r)
        if fields:
            before = json.loads(prev["tracked"]) if prev.get("tracked") else {}
            after = tracked(r)
            for f in fields:
                changes.append(
                    (
                        r["id"],
                        "text_changed",
                        f,
                        json.dumps(before.get(f), ensure_ascii=False)[:4000]
                        if before
                        else prev["content_hash"],
                        json.dumps(after.get(f), ensure_ascii=False)[:4000],
                    )
                )
    carried = []
    for fid, prev in old.items():
        if fid in current:
            continue
        if prev["status"] != "withdrawn":
            changes.append(
                (fid, "withdrawn", "status", prev["source_status"], "withdrawn")
            )
            prev = {**prev, "status": "withdrawn", "withdrawn_run": run_id}
        carried.append(prev)
    seq = max((h["seq"] for h in history), default=0)
    for fid, change, field, before, after in changes:
        seq += 1
        history.append(
            {
                "seq": seq,
                "finding_id": fid,
                "run_id": run_id,
                "at": at,
                "change": change,
                "field": field,
                "before": before,
                "after": after,
            }
        )
    run["changes"] = len(changes)
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript(DDL)
        db.execute("ALTER TABLE findings ADD COLUMN tracked TEXT")
        for r in records:
            row = {
                k: (json.dumps(r[k], ensure_ascii=False) if k in JSON_FIELDS else r[k])
                for k in r
                if k not in ("occurrences",)
            }
            row.update(
                source_status=r["status"],
                occurrence_count=len(r["occurrences"]),
                last_run=run_id,
                withdrawn_run=None,
                tracked=json.dumps(tracked(r), ensure_ascii=False, sort_keys=True),
            )
            cols = ",".join(row)
            db.execute(
                f"INSERT INTO findings({cols}) VALUES({','.join('?' * len(row))})",
                list(row.values()),
            )
            db.executemany(
                "INSERT INTO occurrences VALUES(?,?,?,?,?,?,?,?)",
                [
                    (
                        r["id"],
                        o["origin"],
                        o["file"],
                        o["anchor"],
                        o["line_start"],
                        o["line_end"],
                        o["kind"],
                        o["source_ref"],
                    )
                    for o in r["occurrences"]
                ],
            )
        for prev in carried:
            cols = ",".join(prev)
            db.execute(
                f"INSERT INTO findings({cols}) VALUES({','.join('?' * len(prev))})",
                list(prev.values()),
            )
        db.executemany(
            "INSERT OR IGNORE INTO related VALUES(?,?,?,?)",
            [(x["a"], x["b"], x["score"], x["reason"]) for x in related],
        )
        db.executemany(
            "INSERT INTO history VALUES(?,?,?,?,?,?,?,?)",
            [
                (
                    h["seq"],
                    h["finding_id"],
                    h["run_id"],
                    h["at"],
                    h["change"],
                    h["field"],
                    h["before"],
                    h["after"],
                )
                for h in history
            ],
        )
        for prev_run in previous["runs"] if previous else []:
            # Runs of a findings-v1 store have no pin column; keep them as they were.
            cols = ",".join(prev_run)
            db.execute(
                f"INSERT INTO runs({cols}) VALUES({','.join('?' * len(prev_run))})",
                tuple(prev_run.values()),
            )
        for review in previous["reviews"] if previous else []:
            cols = ",".join(review)
            db.execute(
                f"INSERT INTO reviews({cols}) VALUES({','.join('?' * len(review))})",
                tuple(review.values()),
            )
        pin = json.dumps(run.get("pin"), ensure_ascii=False) if run.get("pin") else None
        db.execute(
            "INSERT INTO runs VALUES(?,?,?,?,?,?,?)",
            (
                run_id,
                at,
                run["source"],
                json.dumps(run["inputs"]),
                json.dumps(run["counts"], ensure_ascii=False),
                run["changes"],
                pin,
            ),
        )
        meta = {
            "schema": SCHEMA,
            "last_run": run_id,
            "as_of": at,
            "release": run.get("release"),
            "units_sha256": run.get("units_sha256"),
            "summary": json.dumps(run["counts"], ensure_ascii=False),
            "source_pin": pin,
        }
        db.executemany("INSERT INTO meta VALUES(?,?)", list(meta.items()))
        db.commit()
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("findings.sqlite failed quick_check")
    os.replace(tmp, path)
    return changes


def counts(parse, records, related, merges):
    raw = Counter(o["origin"] for o in parse.occ)
    active = list(records)

    def split(field):
        out = defaultdict(lambda: {"raw": 0, "distinct": 0})
        for r in active:
            out[r[field]]["raw"] += len(r["occurrences"])
            out[r[field]]["distinct"] += 1
        return dict(out)

    series = split("series")
    return {
        "raw_occurrences": len(parse.occ),
        "distinct_findings": len(active),
        "raw_by_origin": dict(sorted(raw.items(), key=lambda x: series_rank(x[0]))),
        "series": {s: series[s] for s in sorted(series, key=series_rank)},
        "verification_types": split("verification_type"),
        "statuses": dict(Counter(r["status"] for r in active)),
        "quote_match": dict(Counter(r["quote_match"] for r in active)),
        "with_unit_id": sum(1 for r in active if r["unit_id"]),
        "with_eli": sum(1 for r in active if r["eli"]),
        "possibly_same_pairs": len(related),
        "cross_series_merges": len(merges),
        "unparsed": len(parse.problems),
        "skipped_sections": len(parse.skipped),
    }


def source_pin(source, inputs, expect_commit=None, require=False):
    """Pin of the results snapshot: SHA-256 over the imported files and, when the
    directory is in a Git work tree, its commit, commit date and whether it is dirty.
    Git is only read (GIT_OPTIONAL_LOCKS=0: status does not refresh the index)."""
    source = Path(source).resolve()
    pin = {
        "kind": "files",
        "inputs_sha256": sha(json.dumps(inputs, sort_keys=True)),
        "files": len(inputs),
    }

    def git(*args):
        try:
            run = subprocess.run(
                ["git", "-C", str(source), *args],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
                stdin=subprocess.DEVNULL,
                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return run.stdout.strip() if run.returncode == 0 else None

    top = git("rev-parse", "--show-toplevel")
    if top:
        pin.update(
            kind="git",
            commit=git("rev-parse", "HEAD"),
            commit_date=git("log", "-1", "--format=%cI"),
            subdir=source.relative_to(Path(top).resolve()).as_posix(),
            dirty=bool(git("status", "--porcelain", "--", ".")),
        )
    if expect_commit and not (pin.get("commit") or "").startswith(expect_commit):
        raise ValueError(
            f"Results are not at the expected commit {expect_commit}: {pin.get('commit')}"
        )
    if require and (pin["kind"] != "git" or pin["dirty"]):
        raise ValueError("Results directory is not a clean Git checkout; not pinned")
    return pin


def import_results(
    source,
    release=None,
    out=None,
    report=None,
    now=None,
    expect_commit=None,
    require_pin=False,
):
    """Parse a results directory, dedupe, locate quotes and write findings.sqlite."""
    source = Path(source)
    if not source.is_dir():
        raise ValueError(f"Not a directory: {source}")
    rel = Release(release)
    out = Path(out) if out else (Path(release) / FILENAME if release else None)
    if out is None:
        raise ValueError("Provide --release or --out")
    parse, unused = read_results(source)
    records, merges, related = build_records(parse, rel)
    records.sort(
        key=lambda r: (
            series_rank(r["series"]),
            natural(r["source_ref"] or ""),
            r["id"],
        )
    )
    stats = counts(parse, records, related, merges)
    at = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    inputs = {
        name: hashlib.sha256((source / name).read_bytes()).hexdigest()
        for name in sorted(parse.used)
    }
    pin = source_pin(source, inputs, expect_commit, require_pin)
    previous = previous_state(out)
    number = len(previous["runs"]) + 1 if previous else 1
    run = {
        "at": at,
        "run_id": f"run-{number:04d}-" + at.replace(":", "").replace("-", ""),
        "source": source.name,
        "inputs": inputs,
        "counts": stats,
        "release": rel.root.name if rel.root else None,
        "units_sha256": units_sha(rel.root),
        "pin": pin,
    }
    changes = store(out, records, related, run, previous)
    summary = {
        "run_id": run["run_id"],
        "at": at,
        "output": str(out),
        "pin": pin,
        "counts": stats,
        "changes": dict(Counter(c[1] for c in changes)),
    }
    if report:
        Path(report).parent.mkdir(parents=True, exist_ok=True)
        detail = {
            **summary,
            "files_used": parse.used,
            "files_not_imported": unused,
            "unparsed": parse.problems,
            "skipped_sections": parse.skipped,
            "cross_series_merges": merges,
            "possibly_same": related,
            "unresolved_acts": [
                {
                    "id": r["id"],
                    "source_ref": r["source_ref"],
                    "title": r["title"][:160],
                    "candidates": r["act_candidates"],
                }
                for r in records
                if not r["eli"]
            ],
            "history_changes": [
                {"finding_id": c[0], "change": c[1], "field": c[2]} for c in changes
            ],
        }
        Path(report).write_text(
            json.dumps(detail, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return summary


def units_sha(root):
    if not root or not (root / "lookup.sqlite").exists():
        return None
    with closing(ro(root / "lookup.sqlite")) as db:
        try:
            return db.execute("SELECT units FROM metadata").fetchone()[0]
        except sqlite3.Error:
            return None


# ---------------------------------------------------------------- read API

LIST_FIELDS = (
    "id",
    "series",
    "also_in",
    "source_ref",
    "title",
    "eli",
    "provision",
    "label",
    "unit_id",
    "fragment_id",
    "verification_type",
    "status",  # working import files only: a public file has no status column
    "qualifiers",
    "caveats",
    "quote_match",
    "occurrence_count",
    "act_title",
    "version_category",
    # public files (tools.public_findings)
    "editorial_class",
)
# Columns never shown for a public file, whatever a file holds: internal statuses and
# review decisions stay private (S03); series and discovery method are provenance of the
# private research (S04).
PRIVATE_PUBLIC = (
    "status",
    "status_label",
    "source_status",
    "review_type",
    "review_label",
    "series",
    "series_label",
    "also_in",
    "source_ref",
    "source_refs",
    "source_revision",
    "discovery_method",
    "discovery_label",
)
# Labels of internal records (tools.public_findings rules 2): series, editorial class,
# discovery method. Public files carry the class only (S04).
SERIES_LABELS = {
    "quote_check": "Mechaniczna kontrola cytatów",
    "D1": "D1 · podstawa prawna rozporządzeń (test dat)",
    "D3": "D3 · odesłania do przepisów uchylonych (test dat)",
    "D4": "D4 · wejście w życie i status aktu w ELI",
    "D5": "D5 · niewykonane upoważnienia ustawowe (test dat)",
    "D6": "D6 · niespójności w treści ustaw",
    "D8": "D8 · odesłania do nieobowiązujących aktów UE",
    "D9": "D9 · materiał orzeczniczy (tylko roboczy plik importu)",
    "D10": "D10 · rozporządzenie wobec ustawy",
    "D11": "D11 · rozporządzenie wobec ustawy",
    "M1": "M1 · metadane ISAP wobec preambuły",
    "editorial": "Opracowanie redakcyjne napisane od nowa (bez numeru pozycji źródła)",
}
CLASS_LABELS = {
    "law_reproducible": "1: problem odtwarzalny z brzmienia prawa",
    "interpretation_hypothesis": "2: hipoteza interpretacyjna z alternatywnymi odczytaniami",
}
DISCOVERY_LABELS = {
    "formal_date_test": "Test dat w danych ELI",
    "metadata_check": "Kontrola metadanych aktu",
    "text_comparison": "Porównanie brzmienia przepisów",
    "regulation_statute_comparison": "Porównanie rozporządzenia z ustawą",
    "interpretation_analysis": "Analiza wykładni",
    "case_law_analysis": "Analiza orzecznictwa",
    "mechanical_quote_check": "Mechaniczna kontrola cytatów",
}
# Review types of the private approval list (tools.public_findings); never shown with a
# public record.
REVIEW_LABELS = {
    "agent_editorial": "Redakcja i kontrola przez agenta (bez akceptacji człowieka)",
    "human_editorial": "Kontrola redakcyjna przez człowieka",
    "human_legal": "Kontrola prawna przez człowieka",
}
# The one public label of every public record and the shared information (S03); the
# values are those of tools.public_findings (asserted by a test), repeated here so that
# the reader does not import the builder.
PUBLIC_LABEL = "Wykryte przez AI"
PUBLIC_DISCLAIMER = (
    "Znaleziska pochodzą z automatycznej analizy. Nie przeszły niezależnej weryfikacji "
    "prawniczej. Mogą zawierać błędy lub pomijać istotny kontekst."
)
LINK_LABELS = {
    "direct": "Przepis wskazany w znalezisku",
    "candidate": "Jeden z kilku możliwych przepisów (ten sam numer albo lista kandydatów)",
    "correction": "Korekta ręczna",
}
LINK_VIA_LABELS = {
    "unit_id": "główny przepis rekordu",
    "fragment_id": "główny przepis rekordu",
    "provision": "przepis porównywany",
    "unit_candidates": "kandydat wskazany przez redakcję",
    "quote": "przepis z cytatem",
}
EDITORIAL_LEAN = {
    "formalized": False,
    "covers": None,
    "outside": "Opracowanie redakcyjne napisane od nowa: nie jest wynikiem formalizacji Lean.",
}
HYPOTHESIS_LEAN = {
    "formalized": False,
    "covers": None,
    "outside": "Hipoteza interpretacyjna: nie jest wynikiem formalizacji Lean ani rozstrzygnięciem.",
}
# Shown with every Lean scope: a formal test checks a model of the data, never the law.
LEAN_NOTE = (
    "Formalizacja w Lean sprawdza model danych (np. daty z ELI), nie potwierdza wady "
    "prawnej; wynik testu nie zastępuje lektury przepisów i wykładni."
)
# Text a user can search in (public text fields; a working import file has fewer).
# Weight per field ranks the results; the snippet comes from the first matching field.
SEARCH_FIELDS = {
    "title": 6,
    "provision": 4,
    "label": 4,
    "act_title": 3,
    "eli": 3,
    "id": 3,
    "claim": 3,
    "detail": 2,
    "consequence": 2,
    "counter_argument": 1,
    "how_to_verify": 1,
    "alternative_readings": 1,
    "caveats": 1,
}
SNIPPET = 220  # characters of context around the first hit
NOTE = (
    "Znaleziska z katalogu wyników wcześniejszego badania, zaimportowane bez ponownej weryfikacji. "
    "Liczby po deduplikacji; obok liczba surowych wystąpień w plikach źródłowych. "
    "Typ weryfikacji opisuje metodę podaną w źródle. „Potwierdzone w źródle” nie oznacza "
    "potwierdzonego błędu prawnego. " + FORMAL_NOTE + " Nie jest to porada prawna."
)


def decode(row, public=False):
    out = dict(row)
    for k in JSON_FIELDS:
        if k in out and out[k] is not None:
            out[k] = json.loads(out[k])
    out.pop("tracked", None)
    if (
        out.get("verification_type") == "formal_date_test"
        and isinstance(out.get("caveats"), list)
        and FORMAL_NOTE not in out["caveats"]
    ):
        out["caveats"].insert(0, FORMAL_NOTE)
    if "verification_type" in out:
        out["verification_label"] = TYPES.get(out["verification_type"])
    if public:  # one public label; no status or review decision (S03)
        for k in PRIVATE_PUBLIC:
            out.pop(k, None)
        out["public_label"] = PUBLIC_LABEL
    elif "status" in out:
        out["status_label"] = STATUSES.get(out["status"])
    if "quote_match" in out:
        out["quote_match_label"] = MATCHES.get(out["quote_match"])
    if "series" in out:
        out["series_label"] = SERIES_LABELS.get(out["series"])
    if out.get("editorial_class"):
        out["editorial_class_label"] = CLASS_LABELS.get(out["editorial_class"])
    if out.get("review_type") and not public:
        out["review_label"] = REVIEW_LABELS.get(out["review_type"])
    return out


def _shape(db):
    """(public file?, tables, findings columns) of an open findings file."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    cols = {r[1] for r in db.execute("PRAGMA table_info(findings)")}
    schema = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    from tools.public_findings import SCHEMA as PUBLIC

    return bool(schema and schema[0] == PUBLIC), tables, cols


def summary(root):
    path = Path(root) / FILENAME
    if not path.exists():
        return {
            "available": False,
            "note": "Brak findings.sqlite. Zaimportuj: python -m tools.findings import <katalog results> --release RELEASE.",
        }
    try:
        with closing(ro(path)) as db:
            meta = dict(db.execute("SELECT key,value FROM meta"))
            public, tables, cols = _shape(db)
            # A public file holds approved records only: nothing withdrawn, no status.
            withdrawn = (
                db.execute(
                    "SELECT COUNT(*) FROM findings WHERE status='withdrawn'"
                ).fetchone()[0]
                if "status" in cols
                else 0
            )
            # A public findings file (tools.public_findings) has no import runs.
            runs = (
                db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
                if "runs" in tables
                else 0
            )
        stats = json.loads(meta["summary"])
    except (sqlite3.OperationalError, KeyError, ValueError) as e:
        # Incomplete or foreign file: report it instead of failing the caller
        # (web start-up, coverage, MCP get_coverage). Found in N12.
        return {
            "available": False,
            "note": f"findings.sqlite jest niepełny ({e}). Zaimportuj ponownie: python -m tools.findings import <katalog results> --release RELEASE.",
        }
    current = units_sha(Path(root))
    out = {
        "available": True,
        "public": public,
        # Quote locations and unit IDs were computed against these units.
        "stale": bool(
            meta.get("units_sha256") and current and meta["units_sha256"] != current
        ),
        "as_of": meta.get("as_of"),
        "last_run": meta.get("last_run"),
        "source_pin": json.loads(meta["source_pin"])
        if meta.get("source_pin")
        else None,
        "runs": runs,
        "withdrawn": withdrawn,
        # Public files (tools.public_findings): licence and attribution of the write-ups.
        "licence": json.loads(meta["licence"]) if meta.get("licence") else None,
        "attribution": meta.get("attribution"),
        **{
            k: stats[k]
            for k in (
                "raw_occurrences",
                "distinct_findings",
                "verification_types",
                "quote_match",
                "with_unit_id",
                "with_eli",
                "possibly_same_pairs",
                "unparsed",
            )
        },
        "types": TYPES,
        "match_labels": MATCHES,
        "note": meta.get("note") if public and meta.get("note") else NOTE,
    }
    if public:  # classes and provision links; one label, no status, series (S03, S04)
        out.update(
            label=meta.get("label") or PUBLIC_LABEL,
            disclaimer=meta.get("disclaimer") or PUBLIC_DISCLAIMER,
            rules_version=meta.get("rules_version"),
            release=meta.get("release"),
            acts=json.loads(meta["acts"]) if meta.get("acts") else None,
            editorial_classes=stats.get("editorial_classes", {}),
            links=stats.get("links"),
            class_labels=CLASS_LABELS,
            link_labels=LINK_LABELS,
        )
    else:  # a working import file (local development) keeps its series and statuses
        out.update(
            series=stats.get("series", {}),
            series_labels=SERIES_LABELS,
            statuses=stats.get("statuses", {}),
            status_labels=STATUSES,
        )
    return out


def unit_keys(unit):
    """A unit filter as a tuple of keys (a stable unit_id and/or a fragment ID)."""
    if unit is None:
        return ()
    keys = (unit,) if isinstance(unit, str) else tuple(unit)
    return tuple(dict.fromkeys(k for k in keys if k))


def _filters(series, vtype, status, eli, unit, query, withdrawn, skip=None, shape=None):
    """SQL conditions for list_findings and facets; skip leaves one filter out. shape is
    _shape(db): public files link units through the links table and are searched over
    every public text field."""
    public, tables, cols = shape or (False, set(), set())
    if public and status is not None:
        raise ValueError("Public findings have no status filter (one label: Wykryte przez AI)")  # fmt: skip
    if public and series is not None:
        raise ValueError("Public findings have no series filter")
    where, args = [], []
    for col, val in (
        ("series", series),
        ("verification_type", vtype),
        ("status", status),
        ("eli", eli),
    ):
        if val is not None and col != skip:
            where.append(f"{col}=?")
            args.append(val)
    keys = unit_keys(unit)
    if keys:
        marks = ",".join("?" * len(keys))
        if "links" in tables:
            # Provision -> findings through the links of the public file (P04): stable
            # unit_id or the fragment of the bound acts release, no identity.sqlite needed.
            where.append(
                f"id IN (SELECT finding_id FROM links WHERE unit_id IN ({marks}) OR fragment_id IN ({marks}))"
            )
            args += [*keys, *keys]
        else:
            where.append(
                f"(unit_id IN ({marks}) OR fragment_id IN ({marks}) OR EXISTS (SELECT 1 FROM json_each(unit_candidates) WHERE value IN ({marks})))"
            )
            args += [*keys, *keys, *keys]
    fields = [f for f in SEARCH_FIELDS if f in cols] or [
        "title", "claim", "provision", "act_title", "eli"
    ]  # fmt: skip
    text = "||' '||".join(f"coalesce({f},'')" for f in fields)
    for word in fold(query or "").split():
        # Free text over the public text fields, without diacritics.
        where.append(f"instr(fold({text}),?)>0")
        args.append(word)
    if (
        not withdrawn
        and status != "withdrawn"
        and skip != "status"
        and (not cols or "status" in cols)
    ):
        where.append("status!='withdrawn'")
    return (" WHERE " + " AND ".join(where) if where else ""), args


def _reader(path):
    db = ro(path)
    db.create_function("fold", 1, lambda t: fold(t or ""), deterministic=True)
    return db


def _check(limit, offset, series, vtype, status, query):
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("limit 1–200, offset >= 0")
    if series is not None and series not in ORDER + PUBLIC_SERIES:
        raise ValueError(f"Unknown series {series}")
    if vtype is not None and vtype not in TYPES:
        raise ValueError(f"Unknown verification type {vtype}")
    if status is not None and status not in STATUSES:
        raise ValueError(f"Unknown status {status}")
    if query is not None and len(query) > 200:
        raise ValueError("Query too long")


def _texts(value):
    """Strings of one decoded field (lists of texts give each item)."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def snippet(row, words):
    """{field, text, hits} for the first public field of a decoded row holding a query
    word: a verbatim excerpt of that field (ellipses mark cuts), never other data."""
    for field in SEARCH_FIELDS:
        for text in _texts(row.get(field)):
            folded = "".join(fold(c)[:1] or " " for c in text)  # same length as text
            hits = sorted(i for w in words for i in [folded.find(w)] if i >= 0)
            if not hits:
                continue
            start = max(0, hits[0] - SNIPPET // 3)
            if start:
                cut = text.rfind(" ", 0, start)
                start = cut + 1 if cut > start - 30 else start
            end = min(len(text), start + SNIPPET)
            if end < len(text):
                cut = text.find(" ", end)
                end = cut if 0 < cut < end + 30 else end
            part = text[start:end]
            return {
                "field": field,
                "text": ("…" if start else "")
                + part
                + ("…" if end < len(text) else ""),
                "excerpt": part,
                "words": sorted(w for w in words if w in folded),
            }
    return None


def _score(row, words):
    score = 0
    for field, weight in SEARCH_FIELDS.items():
        folded = fold(" ".join(_texts(row.get(field))))
        score += weight * sum(1 for w in words if w in folded)
    return score


def _links_for(db, fids, keys):
    """{finding_id: best link row for these unit keys} (direct before candidate)."""
    if not fids or not keys:
        return {}
    km, fm = ",".join("?" * len(keys)), ",".join("?" * len(fids))
    out = {}
    for r in db.execute(
        f"""SELECT finding_id, link, via, label, same_label, unit_id, fragment_id, eli
        FROM links WHERE finding_id IN ({fm}) AND (unit_id IN ({km}) OR fragment_id IN ({km}))
        ORDER BY finding_id, link='candidate', seq""",
        (*fids, *keys, *keys),
    ):
        out.setdefault(r[0], dict(zip(("finding_id", "link", "via", "label", "same_label", "unit_id", "fragment_id", "eli"), r, strict=True)))  # fmt: skip
    return out


def list_findings(
    path,
    series=None,
    vtype=None,
    status=None,
    eli=None,
    unit=None,
    limit=20,
    offset=0,
    withdrawn=False,
    query=None,
):
    """Findings under the filters, in file order, or by relevance with a query (then
    every row carries match: the field and a verbatim excerpt of that public field).
    With unit (a key or keys of one unit) every row carries link, link_via and
    same_label from the links of a public file (or from unit_id/fragment_id/
    unit_candidates of a working file)."""
    _check(limit, offset, series, vtype, status, query)
    keys = unit_keys(unit)
    words = fold(query or "").split()
    with closing(_reader(path)) as db:
        shape = _shape(db)
        public, tables, have = shape
        sql, args = _filters(series, vtype, status, eli, keys, query, withdrawn, shape=shape)  # fmt: skip
        fields = [f for f in LIST_FIELDS if f in have]  # public files: other columns
        if words:
            search = [f for f in SEARCH_FIELDS if f in have and f not in fields]
            rows = [
                decode(r, public)
                for r in db.execute(
                    f"SELECT {','.join(fields + search)} FROM findings{sql} ORDER BY rowid",
                    args,
                )
            ]
            for r in rows:
                r["match"] = snippet(r, words)
            order = sorted(range(len(rows)), key=lambda i: (-_score(rows[i], words), i))
            total = len(rows)
            results = [rows[i] for i in order[offset : offset + limit]]
            for r in results:
                for f in search:
                    r.pop(f, None)
        else:
            total = db.execute(f"SELECT COUNT(*) FROM findings{sql}", args).fetchone()[
                0
            ]
            results = [
                decode(r, public)
                for r in db.execute(
                    f"SELECT {','.join(fields)} FROM findings{sql} ORDER BY rowid LIMIT ? OFFSET ?",
                    (*args, limit, offset),
                )
            ]
        if keys and "links" in tables:
            best = _links_for(db, [r["id"] for r in results], keys)
            for r in results:
                b = best.get(r["id"]) or {}
                r["link"] = b.get("link")
                r["link_via"] = b.get("via")
                r["same_label"] = b.get("same_label")
                r["linked_label"] = b.get("label")
    out = {"total": total, "offset": offset, "results": results}
    if public:
        out.update(label=PUBLIC_LABEL, disclaimer=PUBLIC_DISCLAIMER)
    return out


def facets(path, series=None, vtype=None, status=None, eli=None, unit=None, query=None):
    """Counts per series and status (working files only), verification type and act under
    the other active filters (each facet ignores its own filter), for filter menus."""
    _check(1, 0, series, vtype, status, query)
    out = {}
    with closing(_reader(path)) as db:
        shape = _shape(db)
        args = (series, vtype, status, eli, unit_keys(unit), query, False)
        for name, col in (
            ("series", "series"),
            ("verification_type", "verification_type"),
            ("status", "status"),
        ):
            if col not in shape[2]:  # a public file has no status
                continue
            sql, a = _filters(*args, skip=col, shape=shape)
            out[name] = dict(
                db.execute(
                    f"SELECT {col},COUNT(*) FROM findings{sql} GROUP BY {col} ORDER BY COUNT(*) DESC,{col}",
                    a,
                ).fetchall()
            )
        if "editorial_class" in shape[2]:  # public files
            sql, a = _filters(*args, shape=shape)
            out["editorial_class"] = dict(
                db.execute(
                    f"SELECT editorial_class,COUNT(*) FROM findings{sql} GROUP BY editorial_class ORDER BY COUNT(*) DESC,editorial_class",
                    a,
                ).fetchall()
            )
        sql, a = _filters(*args, skip="eli", shape=shape)
        out["eli"] = [
            {"eli": r[0], "act_title": r[1], "count": r[2]}
            for r in db.execute(
                f"SELECT eli,max(act_title),COUNT(*) FROM findings{sql}{' AND' if sql else ' WHERE'} eli IS NOT NULL GROUP BY eli ORDER BY COUNT(*) DESC,eli",
                a,
            )
        ]
    return out


def get_finding(path, fid):
    with closing(ro(path)) as db:
        row = db.execute("SELECT * FROM findings WHERE id=?", (fid,)).fetchone()
        if row is None:
            raise ValueError("Unknown finding ID")
        public, tables, _ = _shape(db)
        out = decode(row, public)
        # A public findings file (tools.public_findings) has only meta, findings, links.
        out["occurrences"] = [
            dict(r)
            for r in db.execute(
                "SELECT origin,file,anchor,line_start,line_end,kind,source_ref FROM occurrences WHERE finding_id=? ORDER BY rowid",
                (fid,),
            )
        ] if "occurrences" in tables else []  # fmt: skip
        out["possibly_same"] = [
            {"id": r[0], "score": r[1], "reason": r[2], "title": r[3], "series": r[4]}
            for r in db.execute(
                """SELECT f.id, x.score, x.reason, f.title, f.series FROM related x
                JOIN findings f ON f.id = CASE WHEN x.a=? THEN x.b ELSE x.a END
                WHERE x.a=? OR x.b=? ORDER BY x.score DESC""",
                (fid, fid, fid),
            )
        ] if "related" in tables else []  # fmt: skip
        out["history"] = [
            dict(r)
            for r in db.execute(
                "SELECT run_id,at,change,field,before,after FROM history WHERE finding_id=? ORDER BY seq",
                (fid,),
            )
        ] if "history" in tables else []  # fmt: skip
        out["reviews"] = (
            [
                dict(r)
                for r in db.execute(
                    "SELECT seq,at,kind,field,value,note,by FROM reviews WHERE finding_id=? ORDER BY seq",
                    (fid,),
                )
            ]
            if "reviews" in tables
            else []
        )
        # Finding -> provisions (P04): every unit the record names, resolved in the
        # acts release the public file is bound to.
        out["links"] = [
            dict(r)
            for r in db.execute(
                "SELECT seq,eli,label,unit_id,fragment_id,link,via,same_label FROM links WHERE finding_id=? ORDER BY seq",
                (fid,),
            )
        ] if "links" in tables else []  # fmt: skip
        meta = dict(db.execute("SELECT key,value FROM meta").fetchall())
    pin = json.loads(meta["source_pin"]) if meta.get("source_pin") else None
    out["corrected"] = {
        r["field"]: r["value"] for r in out["reviews"] if r["kind"] == "correction"
    }
    out["public"] = public
    out["model"] = layers(out, pin, meta, public)
    if public:  # no manual reviews in a public file; the key would only suggest one
        out.pop("reviews", None)
    out["licence"] = json.loads(meta["licence"]) if meta.get("licence") else None
    out["attribution"] = meta.get("attribution")
    out["note"] = meta.get("note") if public and meta.get("note") else NOTE
    if public:
        out["disclaimer"] = meta.get("disclaimer") or PUBLIC_DISCLAIMER
    return out


def layers(f, pin, meta, public=False):
    """The finding split into the layers N03 keeps apart: what the source observed, the
    type of evidence, the scope of the Lean formalisation, the manual assessment and the
    state after an update of the law (filled by tools.findings_update when checked).
    A public record describes its own verification: how_to_verify and its evidence,
    never the upstream series' method or source files; its assessment is the one public
    label with the shared information, never a status or a review decision (S03)."""
    manual = [r for r in f["reviews"] if r["kind"] == "assessment"]
    quote = next((q for q in f["quotes"] if q.get("text")), None)
    order = list(TYPES)
    types = sorted(
        {e["type"] for e in f["evidence"]},
        key=lambda t: order.index(t) if t in order else len(order),
    )
    if public:
        # A public record has no series (S04): every one is re-authored, so the Lean
        # scope of an upstream series is not claimed for it.
        if f.get("editorial_class") == "interpretation_hypothesis":
            lean = HYPOTHESIS_LEAN
        else:
            lean = EDITORIAL_LEAN
        reproduction = {
            "method": [f["how_to_verify"]] if f.get("how_to_verify") else [],
            "evidence": [e["detail"] for e in f["evidence"] if e.get("detail")],
            "source_lines": [],
            # Three dates: the original analysis, the as_of date of the acts release
            # and the day the wording was re-checked against that release.
            "analysed": (f.get("dates") or {}).get("analysed"),
            "law_as_of": (f.get("dates") or {}).get("law_as_of"),
            "source_checked": (f.get("dates") or {}).get("source_checked"),
            "local": "lexscope.py unit ID (tekst przepisu w tym wydaniu)",
        }
    else:
        lean = LEAN_SCOPE.get(f["series"], NO_LEAN)
        reproduction = {
            "method": [d for _, d in SERIES_EVIDENCE.get(f["series"], [])],
            "source_lines": [
                f"{o['file']}:{o['line_start']}-{o['line_end']}"
                for o in f.get("occurrences", [])
                if o["file"] and o["line_start"]
            ][:10],
            "local": "python -m tools.findings check FINDINGS --release RELEASE (cytaty, numeracja, sumy limitów)",
        }
    lean = {**lean, "note": LEAN_NOTE}
    if public:
        assessment = {
            "label": PUBLIC_LABEL,
            "disclaimer": meta.get("disclaimer") or PUBLIC_DISCLAIMER,
            "editorial_class": f.get("editorial_class"),
            "editorial_class_label": CLASS_LABELS.get(f.get("editorial_class")),
        }
    else:
        assessment = {
            "source_status": f["status"],
            "source_status_label": STATUSES.get(f["status"]),
            "manual": manual[-1]["value"] if manual else None,
            "manual_label": MANUAL.get(manual[-1]["value"]) if manual else None,
            "manual_entries": len(manual),
        }
    out = {
        "observation": {
            # Imported texts stay in fields named claim/text (MCP text-field convention).
            "claim": f["claim"] or f["title"],
            "provision": f["provision"],
            "quote": {"text": quote["text"]} if quote else None,
            "quote_match": f["quote_match"],
            "reported": f["dates"]["reported"],
        },
        "evidence_type": {
            "primary": f["verification_type"],
            "label": TYPES.get(f["verification_type"]),
            "all": types,
            "proves_legal_error": False,
            "note": FORMAL_NOTE
            if f["verification_type"] == "formal_date_test"
            else "Typ dowodu opisuje metodę źródła; nie jest oceną prawną.",
        },
        "lean_scope": lean,
        "assessment": assessment,
        "after_update": {"state": "not_checked"},
        "source": {
            "pin": pin,
            "imported_at": meta.get("as_of"),
            "release": meta.get("release"),
        },
        "version": {
            "category": f["version_category"],
            "release": meta.get("release"),
            "units_sha256": meta.get("units_sha256"),
        },
        "reproduction": reproduction,
        "back_link": {
            "web": f"#finding?id={f['id']}",
            "cli": f"lexscope.py finding {f['id']}",
            "mcp": f"get_finding(finding_id={f['id']})",
        },
    }
    # Source series, numbers and revisions are provenance of the private research: a
    # working file shows them, a public file (rules 3) has no such columns (S04).
    if not public:
        out["observation"]["source_refs"] = f.get("source_refs") or []
        out["source"]["source_revision"] = f.get("source_revision")
    return out


def review(path, fid, kind, value=None, field=None, note=None, by=None, now=None):
    """Append a manual assessment or correction to findings.sqlite (never the release's
    imported values): one reviews row and one history row; nothing is overwritten."""
    if kind == "assessment" and value not in MANUAL:
        raise ValueError(f"Assessment must be one of {', '.join(MANUAL)}")
    if kind == "correction" and field not in CORRECTABLE:
        raise ValueError(f"Correction field must be one of {', '.join(CORRECTABLE)}")
    if kind == "correction" and not value:
        raise ValueError("A correction needs --value")
    if kind not in ("assessment", "correction"):
        raise ValueError("kind is assessment or correction")
    if note is not None and len(note) > 2000 or value is not None and len(value) > 2000:
        raise ValueError("Text too long")
    at = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM findings WHERE id=?", (fid,)).fetchone():
            raise ValueError("Unknown finding ID")
        db.execute(
            "CREATE TABLE IF NOT EXISTS reviews(seq INTEGER PRIMARY KEY, finding_id TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, field TEXT, value TEXT, note TEXT, by TEXT)"
        )
        before = db.execute(
            "SELECT value FROM reviews WHERE finding_id=? AND kind=? AND coalesce(field,'')=coalesce(?,'') ORDER BY seq DESC LIMIT 1",
            (fid, kind, field),
        ).fetchone()
        run = db.execute("SELECT value FROM meta WHERE key='last_run'").fetchone()[0]
        db.execute(
            "INSERT INTO reviews(finding_id,at,kind,field,value,note,by) VALUES(?,?,?,?,?,?,?)",
            (fid, at, kind, field, value, note, by),
        )
        db.execute(
            "INSERT INTO history(finding_id,run_id,at,change,field,before,after) VALUES(?,?,?,?,?,?,?)",
            (fid, run, at, kind, field, before[0] if before else None, value),
        )
        db.commit()
    return get_finding(path, fid)


def main(argv=None):
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    imp = sub.add_parser("import", help="import a results directory")
    imp.add_argument("results", type=Path)
    imp.add_argument(
        "--release",
        type=Path,
        help="release for quote location; findings.sqlite goes there by default",
    )
    imp.add_argument("--out", type=Path)
    imp.add_argument("--report", type=Path, default=Path("data/d01-import-report.json"))
    imp.add_argument(
        "--expect-commit", help="fail unless the results are at this Git commit"
    )
    imp.add_argument(
        "--require-pin",
        action="store_true",
        help="fail unless the results are a clean Git checkout",
    )
    rev = sub.add_parser(
        "review", help="append a manual assessment or correction (never overwrites)"
    )
    rev.add_argument("findings", type=Path, help="findings.sqlite to append to")
    rev.add_argument("id")
    rev.add_argument("--assessment", choices=sorted(MANUAL))
    rev.add_argument("--correct", choices=CORRECTABLE, help="field to correct")
    rev.add_argument("--value", help="corrected value")
    rev.add_argument("--note")
    rev.add_argument("--by")
    from tools import findings_update

    findings_update.add_commands(sub)
    a = p.parse_args(argv)
    try:
        if a.cmd == "import":
            result = import_results(
                a.results,
                a.release,
                a.out,
                a.report,
                expect_commit=a.expect_commit,
                require_pin=a.require_pin,
            )
        elif a.cmd == "review":
            if bool(a.assessment) == bool(a.correct):
                raise ValueError("Give --assessment or --correct with --value")
            if a.assessment:
                result = review(a.findings, a.id, "assessment", a.assessment, None, a.note, a.by)  # fmt: skip
            else:
                result = review(a.findings, a.id, "correction", a.value, a.correct, a.note, a.by)  # fmt: skip
        else:
            result = findings_update.run_command(a)
    except (ValueError, OSError, sqlite3.Error) as err:
        p.exit(1, f"error: {err}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
