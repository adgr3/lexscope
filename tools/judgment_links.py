"""Judgment -> provision links with version caveats (task C05, JUDGMENTS.md).

Citations such as "art. 52 § 1 pkt 1 k.p.", "art. 145 § 1 pkt 1 lit. c p.p.s.a." or
"art. 15 ust. 1 ustawy z dnia 11 marca 2004 r. o podatku od towarów i usług (Dz. U. z 2022 r.
poz. 931)" are read from the display text of a judgment (SAOS HTML converted) and resolved
to stable unit IDs of a release with the grammar and lookups of tools.references. Every link
keeps its span in the judgment text, a status (references.STATUSES), a reason, a rule, a
confidence and flags.

Versions. A court applies the wording in force on the legally relevant date of the case
(usually the date of the event or of the challenged decision), which is not recorded here.
The local text of a target act is either an ELI unified text (state of the release) or the
original publication. Each link therefore stores the judgment date, the Dz.U. address the
court cited (often a consolidated text, flag cited_consolidated_text), the version category
of versions.sqlite and flags such as target_original_amended, target_amended_after_judgment,
provision_not_in_original and target_version_differs. A link never says that the local
text is the wording the court applied.

    python -m tools.judgment_links build --release data/releases/2026-12-15 \
        --index data/audit/judgments-index --judgments data/audit/judgments --data "$SRC" \
        --out data/audit/judgments-index/links.sqlite --sample 30000 --workers 12
    python -m tools.judgment_links judgment --db data/audit/judgments-index/links.sqlite 2324851
    python -m tools.judgment_links cited-by --db data/audit/judgments-index/links.sqlite DU/1960/168:art-7

Inputs are read-only. The output is written to a temporary file, checked with
PRAGMA quick_check and moved into place.
"""

import argparse
import json
import multiprocessing
import os
import re
import sqlite3
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from pathlib import Path

from tools import references as R
from tools.judgment_text import display_text

SCHEME = "lexscope-judgment-links-v1"

# ---------------------------------------------------------------- abbreviations

# key (lower case, without dots and spaces) -> [(ELI, in force from, until)], dates inclusive.
# Where a code was replaced, the judgment date picks the act (flag abbreviation_by_date).
ABBREVIATIONS = {
    "kc": [("DU/1964/93", "1965-01-01", None)],
    "kpc": [("DU/1964/296", "1965-01-01", None)],
    "kp": [("DU/1974/141", "1975-01-01", None)],
    "kk": [
        ("DU/1969/94", "1970-01-01", "1998-08-31"),
        ("DU/1997/553", "1998-09-01", None),
    ],
    "kpk": [
        ("DU/1969/96", "1970-01-01", "1998-08-31"),
        ("DU/1997/555", "1998-09-01", None),
    ],
    "kkw": [
        ("DU/1969/98", "1970-01-01", "1998-08-31"),
        ("DU/1997/557", "1998-09-01", None),
    ],
    "kks": [("DU/1999/930", "1999-10-17", None)],
    "kpa": [("DU/1960/168", "1961-01-01", None)],
    "kro": [("DU/1964/59", "1965-01-01", None)],
    "ksh": [("DU/2000/1037", "2001-01-01", None)],
    "kw": [("DU/1971/114", "1972-01-01", None)],
    "kpw": [("DU/2001/1148", "2001-10-17", None)],
    "kpow": [("DU/2001/1148", "2001-10-17", None)],
    "ppsa": [("DU/2002/1270", "2004-01-01", None)],
    "pusa": [("DU/2002/1269", "2004-01-01", None)],
    "op": [("DU/1997/926", "1998-01-01", None)],
    "pzp": [
        ("DU/2004/177", "2004-03-02", "2020-12-31"),
        ("DU/2019/2019", "2021-01-01", None),
    ],
    "usg": [("DU/1990/95", "1990-05-27", None)],
    "updof": [("DU/1991/350", "1992-01-01", None)],
    "updop": [("DU/1992/86", "1992-01-01", None)],
    "uptu": [("DU/2004/535", "2004-05-01", None)],
    "ugn": [("DU/1997/741", "1998-01-01", None)],
    "upzp": [("DU/2003/717", "2003-07-11", None)],
    "udip": [("DU/2001/1198", "2002-01-01", None)],
    "upea": [("DU/1966/151", "1966-07-01", None)],
    "usus": [("DU/1998/887", "1999-01-01", None)],
    "ups": [("DU/2004/593", "2004-05-01", None)],
    "uokik": [("DU/2007/331", "2007-04-21", None)],
    "prbud": [("DU/1994/414", "1995-01-01", None)],
    "pb": [("DU/1994/414", "1995-01-01", None)],
    "upapp": [("DU/1994/83", "1994-05-23", None)],
    "usp": [("DU/2001/1070", "2001-10-01", None)],
    "prbank": [("DU/1997/939", "1998-01-01", None)],
    "praut": [("DU/1994/83", "1994-05-23", None)],
}
# written without dots only these are taken as abbreviations ("art. 415 kc", "art. 89 Pzp")
UNDOTTED = {
    "kc",
    "kpc",
    "kp",
    "kk",
    "kpk",
    "kkw",
    "kks",
    "kpa",
    "kro",
    "ksh",
    "ppsa",
    "pzp",
}
CONSTITUTION = "DU/1997/483"
TRANSITION_YEARS = 3  # after a replacement the old code may still apply to older facts

BASE = {
    "abbreviation": 0.9,
    "abbreviation_by_date": 0.8,
    "document_alias": 0.8,
    "constitution": 0.95,
    "act_name_unique": 0.85,
    "act_name_latest": 0.7,
    "act_name_by_date": 0.8,
    "dzu_address": 0.95,
    "dzu_notice": 0.9,
    "date_unique": 0.85,
    "date_title": 0.8,
    "title_only": 0.6,
    "anaphora_last": 0.6,
    "generic_alias": 0.6,
    "bare_noun_last": 0.5,
    "non_du": 0.0,
    "unresolved": 0.0,
}
PENALTY = dict(
    R.PENALTY,
    abbreviation_transition=0.2,
    chain=0.05,
    paragraph_of_previous_article=0.1,
    previous_code_by_article=0.2,
)
RULES = {
    "abbreviation": "skrót z tabeli (np. k.p.a.) wskazuje jeden akt",
    "abbreviation_by_date": "skrót kodeksu zastąpionego nowym; akt wybrany według daty orzeczenia",
    "document_alias": "skrót zdefiniowany w tym orzeczeniu („dalej: …”)",
    "constitution": "Konstytucja RP",
    "act_name_unique": "nazwa aktu (np. Kodeks pracy) jednoznaczna w wykazach ELI",
    "act_name_latest": "nazwa aktu: najnowszy akt o tej nazwie podpisany przed datą orzeczenia",
    "act_name_by_date": "nazwa aktu zastąpionego nowym (np. Prawo zamówień publicznych); akt obowiązujący w dacie orzeczenia",
    "dzu_address": "adres Dz.U. wskazuje akt",
    "dzu_notice": "adres Dz.U. wskazuje obwieszczenie o tekście jednolitym; akt z powiązania ELI",
    "date_unique": "rodzaj aktu i data „z dnia” jednoznaczne w wykazach ELI",
    "date_title": "rodzaj aktu, data i początek tytułu",
    "title_only": "sam tytuł „ustawy o …” jednoznaczny w wykazach ELI",
    "anaphora_last": "„tej ustawy”, „cyt. ustawy”: ostatni akt wskazany wcześniej w tym orzeczeniu",
    "generic_alias": "„zwanej dalej ustawą”: samo słowo „ustawy” odnosi się do aktu tak nazwanego",
    "bare_noun_last": "samo „ustawy”: ostatnia ustawa wskazana wcześniej w tym orzeczeniu (słaba reguła)",
    "non_du": "akt spoza Dz.U.",
    "unresolved": "akt nierozpoznany",
}
REASONS = dict(
    R.REASONS,
    no_act_designator="po adresie przepisu nie wskazano aktu ani nie ma łańcucha „w zw. z”",
    abbreviation_out_of_range="skrót kodeksu, który w dacie orzeczenia nie obowiązywał",
    title_unresolved="po „ustawy” następuje tytuł („o …”, „z 13 stycznia 2012 r.”) albo opis („ustawy emerytalnej”), którego nie odnaleziono",
    amending_act_unresolved="„ustawy zmieniającej/nowelizującej” bez wskazania aktu",
    not_in_local_text="brak w lokalnym tekście ujednoliconym; przepis mógł zostać uchylony lub przenumerowany po dacie orzeczenia",
)
FLAGS = dict(
    R.FLAGS,
    abbreviation_by_date="skrót oznacza różne kodeksy w różnych latach; akt wybrano według daty orzeczenia",
    abbreviation_transition="orzeczenie wkrótce po zmianie kodeksu; sąd mógł stosować poprzedni akt",
    chain="akt wskazany dopiero przy kolejnym przepisie („art. 7 w zw. z art. 77 k.p.a.”)",
    previous_code_by_article="przepisu nie ma w nowym kodeksie, więc przyjęto akt poprzedni (okres przejściowy)",
    paragraph_of_previous_article="„§ 2 k.p.c.” po „art. 339 § 1 k.p.c.”: paragraf artykułu wskazanego wcześniej",
    target_amended_after_judgment="lokalny tekst ujednolicony uwzględnia zmiany ogłoszone po dacie orzeczenia",
    provision_not_in_original="przepisu nie ma w lokalnej pierwotnej publikacji zmienianego aktu",
    judgment_date_unknown="brak wiarygodnej daty orzeczenia",
)
NOTE = (
    "Powiązania odczytano automatycznie z tekstu orzeczenia. Sąd stosuje brzmienie przepisu "
    "z daty istotnej dla sprawy, której nie znamy. Lokalny tekst przepisu to tekst ujednolicony "
    "(stan wydania) albo pierwotna publikacja, więc może się różnić od brzmienia stosowanego przez sąd."
)

# ---------------------------------------------------------------- grammar

LETTERS = "A-Za-zżźćńółęąśŻŹĆŃÓŁĘĄŚ"
WS = r"[^\S\n]*"
CHAIN = re.compile(
    rf"{WS}(?:,{WS})?(?:w{WS}zw\.?{WS}z|w{WS}związku{WS}z|oraz|i|a{WS}także|lub|albo|"
    rf"jak{WS}i|jak{WS}również|a{WS}nadto|względnie|ewentualnie|bądź|czy|,)"
    rf"(?:{WS}(?:z|ze|do))?{WS}(?=(?:art\.|§|[Aa]rtykuł))"
)
# references.HEAD plus "art." glued to the previous word, frequent in pl-court-enriched
# texts ("W trybieart. 339 § 2 k.p.c."), when a number follows
HEAD = re.compile(
    r"(?:(?<![\w.§])(?P<head>[Aa]rt\.|[Aa]rtykuł(?:u|em|owi|y|ów)?|§§?)"
    r"|(?<=[a-ząćęłńóśźż])(?P<glued>art\.)(?=[^\S\n]*\d))[^\S\n]*\n?[^\S\n]*"
)
RUN = re.compile(rf"[{LETTERS}][{LETTERS}. ]{{0,29}}")
CONST = re.compile(r"Konstytucj\w*(?:\s+(?:RP|Rzeczypospolitej\s+Polskiej))?")
NAMED = re.compile(
    rf"(?:ustaw\w*{WS}(?:[–—-]{WS})?)?(?P<name>(?:[Kk]odeks|[Oo]rdynacj|[Pp]raw[oaieu]\b|[Pp]rzepis)\w*)"
)
NOUN = re.compile(rf"(?P<noun>{R.ACT_NOUN})\b")
ANAPHOR = re.compile(
    r"(?:tej|tejże|tego|powołanej|powołanego|cytowanej|cytowanego|cyt\.|ww\.|w\.w\.|"
    r"wyżej\s+wymienionej|wymienionej|przywołanej|przywołanego|omawianej|omawianego|"
    r"tejże|tamtej|wskazanej|wskazanego|przedmiotowej)\s+"
    r"(?P<noun>ustaw\w*|rozporządze\w*|kodeks\w*|[Oo]rdynacj\w*|Konstytucj\w*|dekret\w*)"
)
DZU = re.compile(
    r"Dz\.\s*U\.(?!\s*(?:UE|WE|Urz))\s*(?:(?:z|Nr\s*\d+[a-z]?\s*z)\s*)?"
    r"(?:(?P<y>\d{4})\s*(?:r\.?)?)?\s*[,.]?\s*(?:Nr\s*\d+[a-z]?\s*[,.]?\s*)?"
    r"(?:poz\.\s*|(?<=\d)\.)(?P<p>\d{1,5})"
)
ALIAS = re.compile(
    r"(?:dalej|zwan\w*\s+dalej|w\s+skrócie|zwan\w*)\s*(?:jako|też|również)?\s*:?\s*[„\"“]?"
    rf"(?P<alias>[{LETTERS}][{LETTERS}.\s]{{0,40}}?)\s*[”\"“]?\s*(?=[),;]|$|\n)"
)
GENERIC = {
    "ustaw": "ustawa",
    "rozporządz": "rozporządzenie",
    "kodeks": "kodeks",
    "konstytuc": "konstytucja",
}
# "ustawy o …" or "ustawy zmieniającej": the act is named but was not found, so the
# weak "last act" fallback must not guess
TITLE_AFTER = re.compile(
    rf"[^\S\n]+(?:o[^\S\n]+[{LETTERS}]|z[^\S\n]+(?:[-–][^\S\n]*)?(?:dnia|\d)|zmieniając|nowelizując|nowelizowan|"
    r"wprowadzając|[A-ZŻŹĆŃÓŁĘĄŚ][a-zżźćńółęąś]{3,})"
)
# "ustawy systemowej", "ustawy emerytalnej": a descriptive name, resolved only through an
# alias defined in the judgment ("zwanej dalej ustawą systemową")
ADJECTIVE = re.compile(r"[^\S\n]+(?P<adj>[a-ząćęłńóśźż]{5,}(?:ej|ego))\b")
NOT_ADJECTIVE = {
    "której",
    "którego",
    "tamtej",
    "każdej",
    "takiej",
    "naszej",
    "jednej",
    "innej",
    "samej",
    "wyżej",
    "niżej",
}
# an abbreviation not in the table ("u.s.p.", "u.o.k.k."): the act is unknown, and a
# later "tej ustawy" must not jump over it to an earlier act
UNKNOWN_ABBREVIATION = re.compile(r"(?:[A-Za-ząćęłńóśźżŁŚŻ]{1,5}\.[^\S\n]?){2,}")
# superscript article numbers written inline: "art. 385 1 § 2 k.c.", "art. 385 (1) k.c.",
# "art. 385(1)"; rewritten to superscript digits read by references.parse_items, same length
SUPERSCRIPT = re.compile(
    r"(?<=\d)(?:[^\S\n](?P<a>\d{1,2})[^\S\n](?=§|k\.|K\.|kc\b|kpc\b|KC\b|Kc\b)"
    r"|[^\S\n]?\([^\S\n]?(?P<b>\d{1,2})[^\S\n]?\))"
)
RADA_MINISTROW = re.compile(r"rozporządze\w*\s+Rady\s+Ministrów")
# "k.k. w zw. z", "k.p.w zb. z": the trailing "w" starts "w związku", "w zbiegu"
W_CONNECTOR = re.compile(r"[^\S\n]*(?:zw\b|zw\.|zb\b|zb\.|związku|zbiegu)")
# multi-period entries of ABBREVIATIONS by act, for names like "Prawo zamówień publicznych"
BY_DATE_KEY = {
    eli: key
    for key, options in ABBREVIATIONS.items()
    if len(options) > 1
    for eli, _s, _e in options
}
MONTH_DATE = re.compile(
    rf"(?P<issuer>[^();:\n]{{0,120}}?)z\s+dnia\s+(?P<d>\d{{1,2}})\s+(?P<m>{R.MONTHS})\s+"
    rf"(?P<y>\d{{4}})\s*(?:roku|r\.|r\b)?"
)


def norm_key(token):
    return re.sub(r"[\s.]", "", token).casefold()


def abbreviation(key, judgment_date):
    """(eli, rule, flags) or (None, reason, flags) for an abbreviation key."""
    options = ABBREVIATIONS.get(key)
    if not options:
        return None
    if len(options) == 1:
        eli, start, _end = options[0]
        if judgment_date and start and judgment_date < start:
            return None, "abbreviation_out_of_range", []
        return eli, "abbreviation", []
    flags = ["abbreviation_by_date"]
    if not judgment_date:
        return options[-1][0], "abbreviation_by_date", flags + ["judgment_date_unknown"]
    for eli, start, end in options:
        if (start is None or judgment_date >= start) and (
            end is None or judgment_date <= end
        ):
            recent = (
                start and int(judgment_date[:4]) - int(start[:4]) < TRANSITION_YEARS
            )
            if recent and options.index((eli, start, end)) > 0:
                flags.append("abbreviation_transition")
            return eli, "abbreviation_by_date", flags
    if judgment_date < (options[0][1] or ""):
        return None, "abbreviation_out_of_range", flags
    return options[-1][0], "abbreviation_by_date", flags


def abbreviation_at(window, aliases):
    """Longest abbreviation or document alias at the start of window: (key, end, dotted).

    Letters, dots and single spaces after a dot are read ('k. p. a.', 'p.p.s.a', 'kpa',
    'u.p.t.u.'); a key may end where the next character is not a letter."""
    m = RUN.match(window)
    if not m:
        return None
    run, key, best, found = m.group(), "", None, []
    for i, ch in enumerate(run):
        if ch == " ":
            if i == 0 or run[i - 1] != ".":
                break
            continue
        if ch.isalpha():
            key += ch.casefold()
            nxt = run[i + 1] if i + 1 < len(run) else (window[i + 1 : i + 2] or " ")
            if not nxt.isalpha() and (key in ABBREVIATIONS or key in aliases):
                end = i + 1 + (nxt == ".")
                best = (key, end, "." in run[:i])  # a final dot may end the sentence
                found.append((best, i + 1))
    undotted_w = (
        best and best[0].endswith("w") and not best[2] and best[0][:-1] in ABBREVIATIONS
    )
    if undotted_w and W_CONNECTOR.match(window, found[-1][1]):  # "kkw zb. z"
        return (best[0][:-1], best[1] - 1, False)
    if (
        best
        and best[0].endswith("w")
        and len(found) > 1
        and found[-2][0][0] == best[0][:-1]
    ):
        at = found[-1][1]  # just after the "w"
        spaced_word = window[at - 2 : at - 1] == " " and window[at : at + 1] != "."
        if spaced_word or W_CONNECTOR.match(
            window, at
        ):  # "k.k. W przekonaniu", "k.k.w zw."
            return found[-2][0]
    return best


def generic_class(word):
    low = word.casefold()
    for stem, cls in GENERIC.items():
        if low.startswith(stem):
            return cls
    return None


class Doc:
    """Act mentions and aliases found so far in one judgment text."""

    def __init__(self, text, date):
        self.text = text
        self.date = date
        self.aliases = {}  # key -> (eli, surface)
        self.generic = {}  # 'ustawa' -> eli
        self.last = []  # (pos, eli, class)


def mention(eli=None, rule="unresolved", **kw):
    return {
        "eli": eli,
        "rule": rule,
        "flags": list(kw.get("flags", ())),
        "reason": kw.get("reason"),
        "cited_address": kw.get("cited_address"),
        "mapping": kw.get("mapping"),
        "candidates": list(kw.get("candidates", ())),
    }


def read_dzu(text, start, stop):
    """First Dz.U. address between start and stop: (DU/year/pos or None, year missing, span end)."""
    m = DZU.search(text, start, stop)
    if not m:
        return None
    return m["y"], int(m["p"]), m.end()


def resolve_dated(ctx, kind, signed, title, dzu, year):
    """Like references.resolve_dated for judgments: Dz.U. address first, checked by date."""
    m = mention()
    by_date = ctx.by_date.get((kind, signed), []) if signed else []
    date_eli = date_rule = None
    if len(by_date) == 1:
        date_eli, date_rule = by_date[0], "date_unique"
    elif len(by_date) > 1 and title:
        head = title[:40]
        tails = {e: R.title_tail(ctx.title(e) or "") or "" for e in by_date}
        narrowed = [
            e for e, t in tails.items() if t and (t == title or t.startswith(head))
        ]
        if len(narrowed) != 1:
            narrowed = [
                e for e, t in tails.items() if t and (head in t or t[:40] in title)
            ]
        if len(narrowed) == 1:
            date_eli, date_rule = narrowed[0], "date_title"
    if dzu:
        y, pos, _end = dzu
        years = [y] if y else ([year, str(int(year) + 1)] if year else [])
        options = []
        for yy in years:
            addr = f"DU/{yy}/{pos}"
            elis, mapping = ctx.by_address(addr)
            agree = bool(elis) and (
                not signed or all(ctx.signed(e) in (signed, None) for e in elis)
            )
            options.append((not agree, not elis, addr, elis, mapping))
        if options:
            _, _, addr, elis, mapping = min(options, key=lambda o: o[:2])
            m["cited_address"], m["mapping"] = addr, mapping if elis else "unknown"
            if not y:
                m["flags"].append("year_inferred")
            if elis:
                if mapping == "notice":
                    m["flags"].append("cited_consolidated_text")
                rule = "dzu_address" if mapping == "direct" else "dzu_notice"
                if len(elis) > 1:
                    m.update(rule=rule, candidates=elis, reason="several_acts")
                    return m
                eli = elis[0]
                if mapping == "direct" and ctx.nodes[eli][1] == "Obwieszczenie":
                    m["flags"].append("cited_consolidated_text")
                    m["mapping"] = "notice_by_date"
                    if date_rule:
                        m.update(eli=date_eli, rule=date_rule)
                    else:
                        m["reason"] = "date_ambiguous" if by_date else "date_not_found"
                    return m
                if signed and ctx.signed(eli) and ctx.signed(eli) != signed:
                    m["flags"].append("address_date_conflict")
                    if date_rule:
                        m.update(eli=date_eli, rule=date_rule, mapping="date_override")
                        return m
                m.update(eli=eli, rule=rule)
                return m
    if date_rule:
        m.update(eli=date_eli, rule=date_rule)
    elif by_date:
        m["reason"] = "date_ambiguous"
    elif m["mapping"] == "unknown":
        m["reason"] = "address_unknown"
    elif signed:
        m["reason"] = "date_not_found"
    else:
        m["reason"] = "act_name_unresolved"
    return m


def designate(doc, ctx, p):
    """Act designator right after a provision address at p.

    Returns (mention or None for a chain, end position). A chain means the act is given
    with the next address ("art. 7 w zw. z art. 77 § 1 k.p.a.")."""
    text = doc.text
    q = p + len(re.match(WS, text[p:]).group())
    window = text[q : q + 700]
    if CHAIN.match(text, p):
        return None, p
    if (R.NON_DU.match(window) and not RADA_MINISTROW.match(window)) or R.EU.match(
        window[:200]
    ):
        stop = re.search(r"[;),\n]", window[:120])  # the act's name, not the sentence
        return mention(rule="non_du", reason="not_dz_u"), q + (
            stop.start() if stop else 0
        )
    if c := CONST.match(window):
        return mention(CONSTITUTION, "constitution"), q + c.end()
    if a := ANAPHOR.match(window):
        cls = generic_class(a["noun"]) or "kodeks"
        best = None
        if cls == "konstytucja":
            return mention(CONSTITUTION, "constitution"), q + a.end()
        accept = (cls,)
        for pos, eli, kind in reversed(doc.last):
            if pos < p - 4000:
                break
            if kind in accept:
                best = eli
                break
        if best:
            return mention(best, "anaphora_last"), q + a.end()
        return mention(reason="anaphora_without_antecedent"), q + a.end()
    t = abbreviation_at(window, doc.aliases)
    if t:
        key, end, dotted = t
        if key in doc.aliases:
            return mention(doc.aliases[key][0], "document_alias"), q + end
        if dotted or key in UNDOTTED:
            eli, rule, flags = abbreviation(key, doc.date)
            if eli is None:
                return mention(reason=rule, flags=flags), q + end
            return mention(eli, rule, flags=flags), q + end
    n = NAMED.match(window)
    if n:
        start = n.start("name")
        words = [w.casefold() for w in R.WORD.findall(window[start : start + 160])][:8]
        hit = ctx.name_lookup(words, doc.date)
        if hit:
            eli, rule, count = hit
            if eli in BY_DATE_KEY and doc.date:
                dated, _rule, flags = abbreviation(BY_DATE_KEY[eli], doc.date)
                if dated:
                    eli, rule = dated, "act_name_by_date"
                    m_flags = [f for f in flags if f != "abbreviation_by_date"]
                else:
                    m_flags = []
            else:
                m_flags = []
            end = start
            for w in R.WORD.finditer(window, start):
                count -= 1
                end = w.end()
                if not count:
                    break
            return mention(eli, rule, flags=m_flags), q + end
        if n["name"].casefold().startswith("kodeks"):
            return mention(reason="act_name_unresolved"), q + n.end()
    nm = NOUN.match(window)
    if nm:
        noun = nm["noun"]
        kind = R.kind_of(noun)
        after = nm.end()
        skip = after + len(re.match(rf"{WS}(?:[–—-]{WS})?", window[after:]).group())
        t = abbreviation_at(window[skip:], doc.aliases)  # "ustawy Pzp", "ustawy o.p."
        if t and (t[2] or t[0] in UNDOTTED or t[0] in doc.aliases):
            key, end, _dotted = t
            if key in doc.aliases:
                return mention(doc.aliases[key][0], "document_alias"), q + skip + end
            eli, rule, flags = abbreviation(key, doc.date)
            if eli is None:
                return mention(reason=rule, flags=flags), q + skip + end
            return mention(eli, rule, flags=flags), q + skip + end
        d = MONTH_DATE.match(
            window, after + len(re.match(r"\s*", window[after:]).group())
        )
        if d and kind == "Ustawa" and d["issuer"].strip(" –—-"):
            d = None  # "ustawy o … z dnia" is another construction; issuers precede dates
        signed = year = None
        if d:
            signed, year, after = R.iso(d["d"], d["m"], d["y"]), d["y"], d.end()
        stop = re.search(r"(?:\bart\.|§|;|\n\s*\n)", window[after:])
        limit = after + (stop.start() if stop else 400)
        paren = window.find("(", after, limit)
        title_raw = window[after : paren if paren >= 0 else limit]
        title_raw = re.split(r"[,.](?:\s|$)", title_raw)[0]
        title = R.fold(title_raw).lstrip("-– ").strip()
        dzu = None
        if paren >= 0:
            close = window.find(")", paren)
            dzu = read_dzu(window, paren, close if close > 0 else limit)
        if dzu or signed:
            m = resolve_dated(ctx, kind, signed, title, dzu, year)
            end = dzu[2] if dzu else after + len(title_raw)
            close = window.find(")", end)
            if dzu and 0 <= close < end + 200:
                end = close + 1
            return m, q + end
        found = R.title_only(window, nm.end(), ctx)
        if found:
            return mention(found.eli, "title_only"), q + found.end
        cls = generic_class(noun)
        if cls and cls in doc.generic:
            return mention(doc.generic[cls], "generic_alias"), q + nm.end()
        adj = ADJECTIVE.match(window, nm.end())
        if adj and adj["adj"] not in NOT_ADJECTIVE:
            stem = adj["adj"][:6]
            for key, (eli, surface) in doc.aliases.items():
                if stem in surface.casefold():
                    return mention(eli, "document_alias"), q + adj.end()
        if TITLE_AFTER.match(window, nm.end()) or (
            adj and adj["adj"] not in NOT_ADJECTIVE
        ):
            low = window[nm.end() : nm.end() + 30].casefold()
            reason = (
                "amending_act_unresolved"
                if re.search(r"zmieniaj|nowelizuj|nowelizowan", low)
                else "title_unresolved"
            )
            return mention(reason=reason), q + nm.end()
        accept = (cls,)
        for pos, eli, kind in reversed(doc.last):
            if pos < p - 3000:
                break
            if kind in accept:
                if eli:
                    return mention(eli, "bare_noun_last"), q + nm.end()
                break
        return mention(reason="bare_act_noun"), q + nm.end()
    if u := UNKNOWN_ABBREVIATION.match(window):
        return mention(reason="unknown_abbreviation"), q + u.end()
    return mention(reason="no_act_designator"), p


def remember(doc, ctx, m, start, end):
    """Record a resolved act for anaphora and read an alias defined in or right after the
    designator ('(Dz. U. … ze zm.; dalej: u.p.t.u.)', 'zwanej dalej ustawą')."""
    if not m or not m["eli"]:
        return
    title = (ctx.title(m["eli"]) or "").casefold()
    if m["eli"] == CONSTITUTION:
        cls = "konstytucja"
    elif "kodeks" in title:
        cls = "kodeks"
    else:
        cls = "rozporządzenie" if title.startswith("rozporządz") else "ustawa"
    doc.last.append((end, m["eli"], cls))
    window = doc.text[start : end + 120]
    a = ALIAS.search(window)
    if a and a.start() < end - start + 60:
        surface = a["alias"].strip(" .")
        key = norm_key(surface)
        if 1 < len(key) <= 30:
            cls2 = generic_class(surface) if " " not in surface.strip() else None
            if cls2 and len(key) <= 12:
                doc.generic[cls2] = m["eli"]
            else:
                doc.aliases[key] = (m["eli"], surface)


# ---------------------------------------------------------------- unit lookup


class Targets:
    """Lazy unit indexes of target acts (tools.references.ActIndex), read-only."""

    def __init__(self, root, ctx):
        self.root = Path(root)
        self.ctx = ctx
        self.ident = R.identity_map(root)
        self.cache = {}
        self.rows = {}

    def index(self, eli):
        if eli not in self.cache:
            with closing(R.ro(self.root / "units.sqlite")) as db:
                rows = db.execute(
                    "SELECT id,label,seq,flags,body FROM units WHERE eli=? ORDER BY seq",
                    (eli,),
                ).fetchall()
            rows = [tuple(r) for r in rows]
            text = "".join(r[4] for r in rows)
            view = R.mask(text)
            quotes = R.quote_spans(view)
            starts, pos = [], 0
            for r in rows:
                starts.append(pos)
                pos += len(r[4])
            qstarts = [x[0] for x in quotes]
            index = R.ActIndex(eli)
            for i, (fragment, label, seq, _f, _b) in enumerate(rows):
                k = R.bisect_right(qstarts, starts[i]) - 1
                quoted = k >= 0 and quotes[k][0] < starts[i] <= quotes[k][1]
                index.add(i, fragment, self.ident.get(fragment), label, seq, quoted)
            self.cache[eli] = index
            self.rows[eli] = [(r[0], r[1]) for r in rows]
        return self.cache[eli]


def resolve_units(targets, ctx, m, item):
    """Status, reason, [(unit idx, role)], flags for one item in act m['eli']."""
    eli = m["eli"]
    flags = []
    if eli not in ctx.local:
        return "act_not_local", "not_in_release", [], flags
    index = targets.index(eli)
    kind = item["kind"]
    if any(k in item for k in ("ust", "pkt", "lit", "par", "zd", "akapit", "tiret")):
        flags.append("finer_address")
    tk = ctx.text_kind.get(eli)
    if item.get("to"):
        status, reason, members, extra = R.expand_range(index, kind, item)
        flags += extra
        if members:
            return status, reason, members, flags
        hits = []
    else:
        hits, flags = R.lookup(index, kind, item["n"], flags, item.get("_glued"))
        if len(hits) == 1:
            return "resolved", None, [(hits[0], "resolved")], flags
        if hits:
            return (
                "ambiguous",
                "duplicate_label",
                [(i, "candidate") for i in hits],
                flags + ["duplicate_label"],
            )
    if not index.kinds:
        reason = "target_unsplit"
    elif kind not in index.kinds:
        reason = "unit_kind_mismatch"
    elif tk == "O" and ctx.amended_original.get(eli):
        reason = "possibly_added_later"
        flags.append("provision_not_in_original")
    elif tk == "U":
        reason = "not_in_local_text"
    else:
        reason = "not_found_segmentation"
    return "act_only", reason, [], flags


def version_flags(ctx, eli, judgment_date):
    flags = []
    if not eli or eli not in ctx.local:
        return flags
    tk = ctx.text_kind.get(eli)
    if tk == "O" and ctx.amended_original.get(eli):
        flags += ["target_original_amended", "target_version_differs"]
    elif (
        tk == "U"
        and judgment_date
        and any(d > judgment_date for d in ctx.amendments.get(eli, []))
    ):
        flags += ["target_amended_after_judgment", "target_version_differs"]
    return flags


def confidence(rule, flags, status):
    if status in ("act_unidentified", "unparsed") or rule in ("non_du", "unresolved"):
        return 0.0
    c = BASE.get(rule, 0.5)
    for f in flags:
        c -= PENALTY.get(f, 0)
    if status == "ambiguous":
        c -= 0.3
    if status == "range":
        c -= 0.05
    return round(max(0.0, min(1.0, c)), 3)


BARRIERS = {
    "unknown_abbreviation",
    "title_unresolved",
    "amending_act_unresolved",
    "act_name_unresolved",
}


def previous_code(m):
    options = ABBREVIATIONS[BY_DATE_KEY[m["eli"]]]
    i = [o[0] for o in options].index(m["eli"])
    flags = [f for f in m["flags"] if f != "abbreviation_transition"] + [
        "previous_code_by_article"
    ]
    return dict(m, eli=options[i - 1][0], flags=flags)


def superscript(m):
    n = m["a"] or m["b"]
    return n.translate(str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")).ljust(len(m.group()))


def extract(text, judgment_date, ctx, targets):
    """All provision citations in one judgment text, resolved. Returns link dicts."""
    doc = Doc(text, judgment_date)
    parse_text = SUPERSCRIPT.sub(superscript, text)
    sup_ends = {}  # position inside a rewritten superscript -> its end in the original text
    for sm in SUPERSCRIPT.finditer(text):
        for i in range(sm.start(), sm.end()):
            sup_ends[i] = sm.end("a") if sm["a"] else sm.end()
    raw = []  # [items, head_start, end, mention or None (chain), designator end]
    consumed = 0
    for h in HEAD.finditer(text):
        if h.start() < consumed:
            continue
        head = h["head"] or h["glued"]
        kind = "par" if head.startswith("§") else "art"
        if kind == "par" and re.search(
            r"\d[^\S\n]*$", text[max(0, h.start() - 4) : h.start()]
        ):
            consumed = h.end()  # "art. 47945 § 2": part of an unreadable article number
            continue
        items, end = R.parse_items(parse_text, h.end(), kind)
        if sup_ends:
            end = sup_ends.get(end - 1, end)
            for item in items:
                item["end"] = sup_ends.get(item["end"] - 1, item["end"])
        if not items:
            if head.lower() == "art.":  # "artykułu" or "§" alone are prose
                raw.append(
                    (
                        [None],
                        h.start(),
                        h.end(),
                        mention(reason="number_unreadable"),
                        h.end(),
                    )
                )
            consumed = h.end()
            continue
        m, dend = designate(doc, ctx, end)
        if kind == "par" and m is not None and m.get("reason") == "no_act_designator":
            consumed = (
                end  # bare "§ 2" in a judgment: a part of an article cited before
            )
            continue
        if m is not None and m.get("eli"):
            remember(doc, ctx, m, end, dend)
        elif m is not None and m.get("reason") in BARRIERS:
            doc.last.append(
                (dend, None, "ustawa")
            )  # an act we cannot name ends anaphora
        raw.append((items, h.start(), end, m, dend))
        consumed = max(end, dend)
    # chains take the act of the next citation
    nxt = None
    for i in range(len(raw) - 1, -1, -1):
        items, hs, end, m, dend = raw[i]
        if m is None:
            if nxt is not None:
                m = dict(nxt, flags=nxt["flags"] + ["chain"])
            else:
                m = mention(reason="no_act_designator")
            raw[i] = (items, hs, end, m, dend)
        nxt = (
            raw[i][3]
            if raw[i][3].get("eli") or raw[i][3].get("rule") == "non_du"
            else None
        )
    links = []
    last_article = {}
    for items, hs, end, m, dend in raw:
        for item in items:
            if item is None:
                status, reason, members, flags = "unparsed", "number_unreadable", [], []
                rule = "unresolved"
            elif m["rule"] == "non_du":
                status, reason, members, flags, rule = (
                    "act_not_local",
                    "not_dz_u",
                    [],
                    [],
                    "non_du",
                )
            elif m["candidates"] and not m["eli"]:
                status, reason, rule, flags = "ambiguous", "several_acts", m["rule"], []
                members = []
            elif not m["eli"]:
                status = (
                    "act_not_local"
                    if m["reason"] == "address_unknown"
                    else "act_unidentified"
                )
                reason, members, flags, rule = m["reason"], [], [], "unresolved"
            else:
                rule = m["rule"]
                extra = []
                if item["kind"] == "par" and m["eli"] in ctx.local:
                    index = targets.index(m["eli"])
                    if index.main_kind == "art":
                        prev = last_article.get(m["eli"])
                        if prev is None:
                            continue  # "§ 2 k.c." without an article cited before
                        item = dict(
                            prev, par=item["n"], start=item["start"], end=item["end"]
                        )
                        item.pop("to", None)
                        extra = ["paragraph_of_previous_article"]
                status, reason, members, flags = resolve_units(targets, ctx, m, item)
                if status == "act_only" and "abbreviation_transition" in m["flags"]:
                    # shortly after a code was replaced, an article missing from the new
                    # code points to the old one ("art. 22a Pzp" in 2021)
                    m = previous_code(m)
                    rule = m["rule"]
                    status, reason, members, flags = resolve_units(
                        targets, ctx, m, item
                    )
                flags = flags + extra
                if item["kind"] == "art" and not item.get("to"):
                    last_article[m["eli"]] = item
            flags = sorted(
                set(flags + m["flags"] + version_flags(ctx, m["eli"], judgment_date))
            )
            if not judgment_date:
                flags = sorted(set(flags + ["judgment_date_unknown"]))
            s = item["start"] if item else hs
            e = item["end"] if item else end
            links.append(
                {
                    "start": s,
                    "end": e,
                    "cite_start": hs,
                    "cite_end": max(end, dend),
                    "cited": " ".join(text[hs : max(end, dend)].split())[
                        : R.CITED_LIMIT
                    ],
                    "kind": item["kind"] if item else None,
                    "address": R.address_json(item),
                    "rule": rule,
                    "target_eli": m["eli"] if m["eli"] else None,
                    "candidates_acts": m["candidates"],
                    "members": [(m["eli"], i, role) for i, role in members],
                    "cited_address": m["cited_address"],
                    "address_mapping": m["mapping"],
                    "status": status,
                    "reason": reason,
                    "confidence": confidence(rule, flags, status),
                    "flags": flags,
                }
            )
    return links


# ---------------------------------------------------------------- build

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE judgments(id INTEGER PRIMARY KEY, source TEXT, signature TEXT, court TEXT,
  court_type TEXT, kind TEXT, date TEXT, cluster INTEGER, chars INTEGER, links INTEGER);
CREATE TABLE links(id INTEGER PRIMARY KEY, judgment INTEGER NOT NULL, start INTEGER,
  end INTEGER, cite_start INTEGER, cite_end INTEGER, cited TEXT, kind TEXT, address TEXT,
  rule TEXT, target_eli TEXT, target_unit_id TEXT, target_fragment TEXT, target_label TEXT,
  cited_address TEXT, address_mapping TEXT, status TEXT NOT NULL, reason TEXT,
  confidence REAL NOT NULL, grade TEXT NOT NULL, candidates INTEGER NOT NULL,
  flags TEXT NOT NULL, judgment_date TEXT, target_text TEXT, target_published TEXT,
  version_category TEXT);
CREATE TABLE targets(link INTEGER NOT NULL, unit_id TEXT, fragment TEXT NOT NULL,
  label TEXT NOT NULL, eli TEXT NOT NULL, role TEXT NOT NULL);
"""
INDEXES = """
CREATE INDEX links_judgment ON links(judgment, start);
CREATE INDEX links_act ON links(target_eli, status);
CREATE INDEX targets_link ON targets(link);
CREATE INDEX targets_unit ON targets(unit_id);
CREATE INDEX targets_fragment ON targets(fragment);
CREATE INDEX judgments_cluster ON judgments(cluster);
"""
TEXT_COLUMN = {
    "pl-court-enriched": "text",
    "pl-nsa-enriched": "full_text",
    "uzp-kio": "text",
}


def sample_ids(index, size, seed=5):
    """Stratified sample: equal quotas per source, then per year within a source.
    Deterministic order by a multiplicative hash of the id. Catalogue and segment records
    with a checked date and text. size=None takes everything."""
    with closing(R.ro(Path(index) / "meta.sqlite")) as db:
        q = "SELECT id,source,substr(date,1,4) FROM docs WHERE date IS NOT NULL AND text_bytes>0"
        rows = db.execute(q).fetchall()
    if size is None:
        return sorted(r[0] for r in rows), {"scope": "full"}
    strata = defaultdict(list)
    for rid, src, year in rows:
        strata[(src, year)].append(rid)
    for ids in strata.values():
        ids.sort(key=lambda i: ((i * 2654435761 + seed) % 4294967296, i))
    sources = sorted({s for s, _ in strata})
    per_source = size // len(sources)
    chosen = []
    plan = {}
    for src in sources:
        years = sorted(y for s, y in strata if s == src)
        quota, left = per_source, list(years)
        taken = {y: 0 for y in years}
        while quota > 0 and left:
            share = max(1, quota // len(left))
            nxt = []
            for y in left:
                pool = strata[(src, y)]
                k = min(share, len(pool) - taken[y], quota)
                taken[y] += k
                quota -= k
                if taken[y] < len(pool):
                    nxt.append(y)
                if quota <= 0:
                    break
            left = nxt
        for y in years:
            chosen += strata[(src, y)][: taken[y]]
        plan[src] = {y: n for y, n in taken.items() if n}
    return sorted(chosen), {
        "scope": "sample",
        "size": len(chosen),
        "seed": seed,
        "by_source_year": plan,
    }


def _texts(task):
    """Yield (id, display text) for one source file or segment."""
    data, src, path, rows, segment = task
    if segment:
        with closing(R.ro(Path(segment) / "segment.sqlite")) as s:
            for rid, *_ in rows:
                b = s.execute("SELECT body FROM texts WHERE id=?", (rid,)).fetchone()
                yield rid, b[0] if b else ""
        return
    if src == "saos":
        for rid, rel, _idx in rows:
            body = json.loads((Path(data) / rel).read_bytes()).get("textContent") or ""
            yield rid, display_text("saos", body)[0]
        return
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(Path(data) / path)
    bounds, start = [], 0
    for g in range(pf.num_row_groups):
        n = pf.metadata.row_group(g).num_rows
        bounds.append((start, start + n))
        start += n
    by_group = defaultdict(list)
    for rid, _rel, idx in rows:
        g = next(i for i, (a, b) in enumerate(bounds) if a <= idx < b)
        by_group[g].append((rid, idx))
    for g, items in sorted(by_group.items()):
        col = pf.read_row_group(g, columns=[TEXT_COLUMN[src]]).column(0)
        for rid, idx in items:
            yield rid, col[idx - bounds[g][0]].as_py() or ""


_WORKER = {}


def _init(root):
    ctx = R.Context(root)
    _WORKER.update(ctx=ctx, targets=Targets(root, ctx))


def links_of(text, judgment_date, ctx, targets):
    """Resolved links of one display text, members as (eli, fragment, label, unit_id,
    role). Shared by the catalogue build and the user index (tools/user_judgments.py)."""
    links = (
        extract(text, judgment_date, ctx, targets)
        if ("art" in text or "§" in text)
        else []
    )
    for link in links:
        link["members"] = [
            (e, *targets.rows[e][i], targets.index(e).units[i][1], role)
            for e, i, role in link["members"]
        ]
    return links


def insert_judgment(db, ctx, row, length, links, link_id=None, schema="main"):
    """Write one judgment and its links. row = (id, source, signature, court, court_type,
    kind, date, cluster). link_id None lets SQLite number the links. Returns
    (statuses Counter, last link id)."""
    counts = Counter()
    db.execute(
        f"INSERT INTO {schema}.judgments VALUES(?,?,?,?,?,?,?,?,?,?)",
        (*row[:8], length, len(links)),
    )
    for link in links:
        if link_id is not None:
            link_id += 1
        single = link["members"][0] if link["status"] == "resolved" else None
        eli = link["target_eli"]
        cur = db.execute(
            f"INSERT INTO {schema}.links VALUES({','.join('?' * 26)})",
            (
                link_id, row[0], link["start"], link["end"], link["cite_start"],
                link["cite_end"], link["cited"], link["kind"], link["address"],
                link["rule"], eli, single[3] if single else None,
                single[1] if single else None, single[2] if single else None,
                link["cited_address"], link["address_mapping"], link["status"],
                link["reason"], link["confidence"], R.grade(link["confidence"]),
                len(link["members"]) or len(link["candidates_acts"]),
                json.dumps(link["flags"]), row[6], ctx.text_kind.get(eli),
                ctx.published(eli), ctx.versions.get(eli),
            ),
        )  # fmt: skip
        current = cur.lastrowid if link_id is None else link_id
        db.executemany(
            f"INSERT INTO {schema}.targets VALUES(?,?,?,?,?,?)",
            [
                (current, uid, frag, label, e, role)
                for e, frag, label, uid, role in link["members"]
            ],
        )
        counts[link["status"]] += 1
    return counts, link_id


def delete_judgment(db, rid, schema="main"):
    """Remove one judgment with its links and targets (user index deletions)."""
    db.execute(
        f"""DELETE FROM {schema}.targets WHERE link IN
        (SELECT id FROM {schema}.links WHERE judgment=?)""",
        (rid,),
    )
    n = db.execute(f"DELETE FROM {schema}.links WHERE judgment=?", (rid,)).rowcount
    db.execute(f"DELETE FROM {schema}.judgments WHERE id=?", (rid,))
    return n


def _job(task):
    ctx, targets = _WORKER["ctx"], _WORKER["targets"]
    data, src, path, rows, segment, dates = task
    out = []
    t0 = time.monotonic()
    chars = 0
    for rid, text in _texts((data, src, path, rows, segment)):
        chars += len(text)
        out.append((rid, len(text), links_of(text, dates.get(rid), ctx, targets)))
    return out, chars, time.monotonic() - t0


def build(root, index, judgments, data, out, sample=30000, workers=8):
    """Extract and resolve links for a sample (or sample=None: all records)."""
    t0 = time.monotonic()
    root, index, out = Path(root), Path(index), Path(out)
    ids, plan = sample_ids(index, sample)
    with (
        closing(R.ro(index / "meta.sqlite")) as meta,
        closing(R.ro(Path(judgments) / "judgments.sqlite")) as cat,
    ):
        meta_rows = {}
        for chunk in range(0, len(ids), 900):
            part = ids[chunk : chunk + 900]
            for r in meta.execute(
                f"""SELECT id,source,signature,court,court_type,kind_norm,date,cluster,origin
                FROM docs WHERE id IN ({",".join("?" * len(part))})""",
                part,
            ):
                meta_rows[r[0]] = r
        segments = dict(meta.execute("SELECT name,path FROM segments"))
        groups = defaultdict(list)
        for rid in ids:
            src, origin = meta_rows[rid][1], meta_rows[rid][8]
            if origin.startswith("segment:"):
                groups[(src, origin, segments[origin.split(":", 1)[1]])].append(
                    (rid, None, None)
                )
                continue
            path, idx = cat.execute(
                "SELECT path,row_index FROM documents WHERE rowid=?", (rid,)
            ).fetchone()
            key = (src, path if src != "saos" else f"saos-{rid // 2000}", None)
            groups[key].append((rid, path, idx))
    dates = {rid: r[6] for rid, r in meta_rows.items()}
    tasks = [
        (str(data), src, path, rows, seg, {r[0]: dates[r[0]] for r in rows})
        for (src, path, seg), rows in sorted(groups.items(), key=lambda kv: -len(kv[1]))
    ]
    with closing(R.ro(root / "identity.sqlite")) as ident:
        units_sha = dict(ident.execute("SELECT key,value FROM meta")).get(
            "units_sha256"
        )
    tmp = out.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    counts, by_source = Counter(), defaultdict(Counter)
    chars = 0
    ctx = R.Context(root)
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA)
        link_id = 0
        if workers <= 1:
            _init(root)
            results = map(_job, tasks)
        else:
            pool = ProcessPoolExecutor(
                workers, mp_context=multiprocessing.get_context("spawn"),
                initializer=_init, initargs=(str(root),),
            )  # fmt: skip
            results = pool.map(_job, tasks)
        try:
            for got, n_chars, _secs in results:
                chars += n_chars
                with db:
                    for rid, length, links in got:
                        r = meta_rows[rid]
                        got_counts, link_id = insert_judgment(
                            db, ctx, r, length, links, link_id
                        )
                        counts.update(got_counts)
                        by_source[r[1]].update(got_counts)
        finally:
            if workers > 1:
                pool.shutdown()
        db.executescript(INDEXES)
        summary = {
            "scheme": SCHEME,
            "release": root.name,
            "units_sha256": units_sha,
            "index_catalog_sha256": json.loads(
                (index / "manifest.json").read_text(encoding="utf-8")
            )["inputs"]["catalog_sha256"],
            "plan": plan,
            "judgments": len(ids),
            "chars": chars,
            "links": sum(counts.values()),
            "by_status": dict(counts),
            "by_source_status": {k: dict(v) for k, v in by_source.items()},
            "seconds": round(time.monotonic() - t0, 1),
        }
        with db:
            db.executemany(
                "INSERT INTO meta VALUES(?,?)",
                [
                    (k, json.dumps(v) if not isinstance(v, str) else v)
                    for k, v in summary.items()
                ],
            )
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("quick_check failed")
    os.replace(tmp, out)
    return summary


# ---------------------------------------------------------------- queries


def meta(db):
    with closing(R.ro(db)) as conn:
        return dict(conn.execute("SELECT key,value FROM meta"))


def check(db, release):
    """Refuse links built for another release (units.sqlite changed)."""
    built = meta(db).get("units_sha256")
    with closing(R.ro(Path(release) / "identity.sqlite")) as ident:
        current = dict(ident.execute("SELECT key,value FROM meta")).get("units_sha256")
    if built != current:
        raise ValueError("Rebuild judgment links after release changes")


def _decode(conn, rows):
    ids = [r["id"] for r in rows]
    tg = defaultdict(list)
    if ids:
        for t in conn.execute(
            f"SELECT link,unit_id,fragment,label,eli,role FROM targets WHERE link IN ({','.join('?' * len(ids))}) ORDER BY rowid",
            ids,
        ):
            d = dict(t)
            tg[d.pop("link")].append(d)
    out = []
    for r in rows:
        d = dict(r)
        d["address"] = json.loads(d["address"] or "{}")
        d["flags"] = json.loads(d["flags"])
        d["targets"] = tg[d["id"]][:20]
        d["version"] = {
            "judgment_date": d.pop("judgment_date"),
            "cited_address": d["cited_address"],
            "target_text": {
                "U": "tekst ujednolicony ELI",
                "O": "pierwotna publikacja",
            }.get(d["target_text"]),
            "target_published": d.pop("target_published"),
            "category": d.pop("version_category"),
        }
        out.append(d)
    return out


def judgment_provisions(db, jid, limit=100, offset=0, status=None):
    """Provisions cited by one judgment, in text order, with version caveats."""
    if not 1 <= limit <= 500 or offset < 0:
        raise ValueError("Expected limit 1–500 and offset >= 0")
    if status is not None and status not in R.STATUSES:
        raise ValueError(f"Unknown status {status}")
    with closing(R.ro(db)) as conn:
        conn.row_factory = sqlite3.Row
        j = conn.execute("SELECT * FROM judgments WHERE id=?", (int(jid),)).fetchone()
        info = dict(conn.execute("SELECT key,value FROM meta"))
        if j is None:
            return {
                "judgment": int(jid),
                "processed": False,
                "note": "Orzeczenie nie należy do przetworzonego zakresu ("
                + json.loads(info.get("plan", "{}")).get("scope", "?")
                + "). Brak powiązań nie oznacza braku cytowań.",
                "links": [],
            }
        counts = dict(
            conn.execute(
                "SELECT status,count(*) FROM links WHERE judgment=? GROUP BY 1",
                (j["id"],),
            )
        )
        filt, extra = (" AND status=?", [status]) if status else ("", [])
        rows = conn.execute(
            f"SELECT * FROM links WHERE judgment=?{filt} ORDER BY start,id LIMIT ? OFFSET ?",
            (j["id"], *extra, limit, offset),
        ).fetchall()
        result = {
            "judgment": dict(j),
            "processed": True,
            "total": counts.get(status, 0) if status else sum(counts.values()),
            "counts": counts,
            "offset": offset,
            "limit": limit,
            "links": _decode(conn, rows),
            "statuses": R.STATUSES,
            "note": NOTE,
        }
        return page_fields(result, len(rows))


def provision_judgments(
    db, target, limit=20, offset=0, collapse=True, min_confidence=0.0
):
    """Judgments citing a unit (stable unit_id or fragment id) or an act (ELI), ranked by
    the best link confidence, the number of citations and date; duplicates of a C04 cluster
    collapsed to one entry."""
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("Expected limit 1–100 and offset >= 0")
    target = str(target).strip()
    if re.fullmatch(r"DU/\d{4}/\d+", target):
        where, value = (
            "l.target_eli=? AND l.status IN ('resolved','ambiguous','range','act_only')",
            target,
        )
        join = ""
        level = "act"
    else:
        col = "t.unit_id" if ":" in target else "t.fragment"
        join = "JOIN targets t ON t.link=l.id"
        where, value = f"{col}=?", target
        level = "unit"
    with closing(R.ro(db)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f"""SELECT j.*, max(l.confidence) AS best, count(DISTINCT l.id) AS citations,
            min(l.start) AS first_start, group_concat(DISTINCT l.status) AS statuses
            FROM links l {join} JOIN judgments j ON j.id=l.judgment
            WHERE {where} AND l.confidence>=? GROUP BY j.id
            ORDER BY best DESC, citations DESC, j.date IS NULL, j.date DESC, j.id DESC""",
            (value, min_confidence),
        ).fetchall()
        info = dict(conn.execute("SELECT key,value FROM meta"))
    groups, seen = [], {}
    for r in rows:
        d = dict(r)
        c = d["cluster"] if collapse else None
        if c is not None and c in seen:
            groups[seen[c]].setdefault("also_in", []).append(
                {"id": d["id"], "source": d["source"]}
            )
            continue
        if c is not None:
            seen[c] = len(groups)
        groups.append(d)
    plan = json.loads(info.get("plan", "{}"))
    page = groups[offset : offset + limit]
    result = {
        "target": target,
        "level": level,
        "total": len(groups),
        "offset": offset,
        "limit": limit,
        "results": page,
        "scope": plan.get("scope"),
        "processed_judgments": int(info.get("judgments", "0")),
        "note": NOTE
        + (
            " Przetworzono tylko próbkę orzeczeń, lista nie jest pełna."
            if plan.get("scope") == "sample"
            else ""
        ),
    }
    return page_fields(result, len(page))


def page_fields(result, count):
    """has_more and next_offset as in the MCP paging convention (MCP.md)."""
    more = result["offset"] + count < result["total"]
    result.update(has_more=more, next_offset=result["offset"] + count if more else None)
    return result


def register(server, hints, db, release, index=None, rowid=None):
    """Read-only MCP tools for both link directions (called from tools/mcp_tools.py).
    index: the judgments side index, for typed judgment_id values; rowid: maps a
    judgment_id (judgment:<source>:<source_id>) to the catalogue number used in links."""
    check(db, release)
    from tools.ids import judgment_id as typed_id

    def typed(rows):
        every = rows + [o for d in rows for o in d.get("also_in") or []]
        found = (
            {r["id"]: r for r in index.rows([d["id"] for d in every])} if index else {}
        )
        for d in every:
            meta = found.get(d["id"])
            d["judgment_id"] = (
                typed_id(meta["source"], meta["source_id"]) if meta else None
            )
        for d in rows:
            d["document_type"] = d.get("kind")
            d["kind"] = "judgment"
        return rows

    @server.tool(name="judgment_provisions", annotations=hints)
    def judgment_provisions_tool(
        judgment_id: str | int,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
    ) -> dict[str, object]:
        """Provisions cited in one local judgment (judgment_id from search_judgments), each with its span in the judgment text (start/end characters of the plain text), status, confidence, stable unit_id and version caveats (judgment date, cited Dz.U. address, local text kind, flags such as target_version_differs). The local provision text is not necessarily the wording the court applied. Only judgments in the processed scope (a sample) have links."""
        rid = rowid(judgment_id) if rowid else int(judgment_id)
        result = judgment_provisions(db, rid, limit, offset, status)
        if result.get("processed"):
            typed([result["judgment"]])
        return result

    @server.tool(name="provision_judgments", annotations=hints)
    def provision_judgments_tool(
        target: str, limit: int = 20, offset: int = 0, collapse: bool = True
    ) -> dict[str, object]:
        """Local judgments citing a provision (stable unit_id such as DU/1960/168:art-7, or a fragment id) or an act (DU/year/position), ranked by link confidence, number of citations and date; the same judgment in several sources is shown once (also_in). Coverage is limited to the processed sample; absence is not evidence."""
        result = provision_judgments(db, target, limit, offset, collapse)
        typed(result["results"])
        return result


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="action", required=True)
    b = sub.add_parser("build")
    b.add_argument("--release", type=Path, required=True)
    b.add_argument("--index", type=Path, required=True)
    b.add_argument("--judgments", type=Path, required=True)
    b.add_argument("--data", type=Path, required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--sample", type=int, default=30000, help="0 = all records")
    b.add_argument("--workers", type=int, default=8)
    j = sub.add_parser("judgment")
    j.add_argument("--db", type=Path, required=True)
    j.add_argument("id", type=int)
    j.add_argument("--status")
    c = sub.add_parser("cited-by")
    c.add_argument("--db", type=Path, required=True)
    c.add_argument("target")
    c.add_argument("--limit", type=int, default=20)
    c.add_argument("--offset", type=int, default=0)
    c.add_argument("--no-collapse", action="store_true")
    a = p.parse_args()
    try:
        if a.action == "build":
            result = build(
                a.release,
                a.index,
                a.judgments,
                a.data,
                a.out,
                a.sample or None,
                a.workers,
            )
        elif a.action == "judgment":
            result = judgment_provisions(a.db, a.id, status=a.status)
        else:
            result = provision_judgments(
                a.db, a.target, a.limit, a.offset, not a.no_collapse
            )
    except ValueError as err:
        p.exit(1, f"error: {err}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
