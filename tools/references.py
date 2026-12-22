"""Unit-level references between provisions (task B05, REFERENCES.md).

Two kinds of links are kept apart in ``basis``:

- ``metadata``: ELI relations that carry an article hint. In the cached detail records
  only "Podstawa prawna z art." has one (field ``art``, kept in relations.sqlite).
- ``text``: explicit citations parsed from unit text, internal ("art. 5 ust. 2") and
  external with an identifiable act (Dz.U. address, act date, act name).

Every link has a source unit, the cited text and its span, the parsed address, a target
act and unit(s) or none, a ``status`` from STATUSES with a ``reason`` from REASONS, a
numeric confidence with a grade, flags (FLAGS) and the dates needed to see that a local
target text may be a different wording than the cited one. A link that is not matched
is a limit of local data or of the heuristics, never a finding about the law.

Inputs (read-only): units.sqlite, identity.sqlite, relations.sqlite, acts.sqlite,
versions.sqlite (optional), sync.json. Output: references.sqlite in the release, built
in a temporary file, checked with PRAGMA quick_check and then moved into place.
Deterministic and offline.
"""

import argparse
import json
import re
import sqlite3
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.quality import font_mojibake, readable, superscript_suspects
from tools.units import amendment_quotes

SCHEME = "lexscope-references-v1"
NOTICE_REL = "Inf. o tekście jednolitym"
CHANGE_REL = "Akty zmieniające"
BASIS_REL = ("Podstawa prawna", "Podstawa prawna z art.")
HINT_REL = "Podstawa prawna z art."

STATUSES = {
    "resolved": "Dopasowano dokładnie jedną jednostkę lokalnego tekstu.",
    "ambiguous": "Kilka możliwych jednostek (powtórzony numer, spłaszczony indeks górny). Zapisano wszystkich kandydatów.",
    "range": "Zakres przepisów rozwinięty do jednostek w kolejności dokumentu.",
    "act_only": "Akt rozpoznany i dostępny lokalnie, ale przepisu nie dopasowano lokalnie.",
    "act_not_local": "Akt rozpoznany albo wskazany, ale nie należy do lokalnego wydania.",
    "act_unidentified": "Cytat wskazuje inny akt, którego nie udało się jednoznacznie rozpoznać.",
    "unparsed": "Nie odczytano adresu przepisu.",
}
REASONS = {
    # ambiguous
    "duplicate_label": "w akcie jest kilka jednostek z tym numerem",
    "several_acts": "adres Dz.U. wskazuje kilka aktów",
    # range
    "range_partial": "jeden z końców zakresu nie jest jednostką lokalnego tekstu",
    "range_truncated": "zakres obcięty do limitu jednostek",
    # act_only
    "possibly_added_later": "brak w lokalnym tekście pierwotnym; przepis mógł zostać dodany lub przenumerowany późniejszą zmianą",
    "added_by_this_amendment": "przepis dodawany przez cytujący akt; lokalny tekst pochodzi sprzed tej zmiany",
    "not_in_consolidated_text": "brak w lokalnym tekście ujednoliconym; przepis mógł zostać uchylony lub przenumerowany po dacie cytatu",
    "not_found_segmentation": "brak jednostki o tym numerze; możliwa luka w podziale tekstu lub w odczycie numeru",
    "target_unsplit": "tekst aktu nie został podzielony na jednostki",
    "unit_kind_mismatch": "akt docelowy dzieli się na inne jednostki (art. / §)",
    "range_not_found": "żaden przepis z zakresu nie jest jednostką lokalnego tekstu",
    # act_not_local
    "not_in_release": "akt jest w wykazach ELI, ale nie w lokalnym wydaniu",
    "no_text_in_release": "akt jest w wydaniu, ale jego PDF nie ma warstwy tekstowej",
    "address_unknown": "adresu Dz.U. nie ma w lokalnych wykazach ELI",
    "not_dz_u": "akt spoza Dziennika Ustaw (UE, umowa międzynarodowa i podobne)",
    # act_unidentified
    "bare_act_noun": "samo słowo „ustawy” lub „rozporządzenia” bez wskazania aktu",
    "anaphora_ambiguous": "odesłanie do aktu wymienionego wcześniej, ale wskazany przepis wymienia kilka aktów albo żadnego",
    "designator_not_found": "„art.” w akcie dzielonym na paragrafy bez wskazania aktu w tym samym zdaniu",
    "anaphora_without_antecedent": "„tej ustawy” bez wcześniejszego aktu w tej jednostce",
    "act_name_unresolved": "nazwa lub skrót aktu nierozpoznany w wykazach ELI",
    "date_not_found": "brak aktu tego rodzaju z tą datą w wykazach ELI",
    "date_ambiguous": "kilka aktów tego rodzaju z tą datą, tytuł nie rozstrzyga",
    "amended_act_unknown": "nie rozpoznano aktu zmienianego w przepisie nowelizującym",
    "annex_reference": "przepis załącznika (np. „§ 15 załącznika nr 1”); załączniki nie są dzielone na jednostki",
    # unparsed
    "number_unreadable": "po „art.” lub „§” nie ma czytelnego numeru",
    "hint_unparsed": "nie odczytano adresu z metadanych ELI",
}
FLAGS = {
    "finer_address": "cytat wskazuje ustęp, punkt, literę lub paragraf wewnątrz jednostki; dopasowano całą jednostkę",
    "duplicate_label": "numer jednostki powtarza się w akcie docelowym",
    "footnote_suspect": "numer z doklejonym odnośnikiem przypisu (np. „art. 4919)” jako art. 49 i przypis 19)",
    "superscript_suspect": "możliwy spłaszczony indeks górny (np. 21¹ jako 211)",
    "within_range_label": "przepis mieści się w jednostce zakresowej, np. „Art. 12–15. (uchylone)”",
    "target_in_quote": "jedyny kandydat leży w cytowanej nowelizacji innego aktu",
    "source_mojibake": "tekst źródła ma zniekształcone polskie znaki; adres odczytano z widoku naprawionego",
    "in_quoted_amendment": "cytat leży w nowym brzmieniu przepisu wprowadzanym nowelizacją",
    "amendment_instruction": "przepis nowelizujący wskazuje jednostkę aktu zmienianego",
    "year_inferred": "rocznik Dz.U. przyjęty z daty aktu",
    "address_date_conflict": "data aktu w cytacie nie zgadza się z aktem pod adresem Dz.U.",
    "notice_title_differs": "tytuł obwieszczenia o tekście jednolitym różni się od tytułu aktu z powiązania ELI (zmiana tytułu albo błędne powiązanie w metadanych)",
    "address_title_conflict": "tytuł w cytacie wskazuje inny akt z tą datą niż powiązanie ELI adresu Dz.U.; przyjęto akt z tytułu",
    "cited_consolidated_text": "cytowany adres Dz.U. to obwieszczenie o tekście jednolitym, zamieniony na akt",
    "target_original_amended": "lokalny tekst aktu docelowego to pierwotna publikacja, a ELI wymienia zmiany",
    "target_amended_after_citation": "akt docelowy był zmieniany po dacie cytującego tekstu",
    "target_version_differs": "lokalny tekst jednostki docelowej może być innym brzmieniem niż to, do którego odsyła cytat",
    "list_item": "jeden z kilku przepisów wymienionych w jednym cytacie",
}
RULES = {
    "eli_hint": "metadane ELI „Podstawa prawna z art.” (pole art)",
    "internal": "odesłanie wewnętrzne bez wskazania innego aktu",
    "internal_explicit": "„niniejszej ustawy” / „niniejszego rozporządzenia”",
    "amendment_instruction": "przepis nowelizujący: akt z wprowadzenia „W ustawie … wprowadza się zmiany”",
    "quoted_text": "cytat w nowym brzmieniu: akt zmieniany z wprowadzenia nowelizacji",
    "dzu_address": "adres Dz.U. wskazuje akt",
    "dzu_notice": "adres Dz.U. wskazuje obwieszczenie o tekście jednolitym; akt z powiązania ELI",
    "date_unique": "rodzaj aktu i data „z dnia” jednoznaczne w wykazach ELI",
    "date_title": "rodzaj aktu, data i początek tytułu",
    "act_name_unique": "nazwa aktu (np. Kodeks pracy) jednoznaczna w wykazach ELI",
    "act_name_latest": "nazwa aktu: najnowszy akt o tej nazwie wydany przed cytującym tekstem",
    "date_in_act": "data „z dnia” jak we wcześniejszym cytacie tego tekstu z adresem Dz.U. lub tytułem",
    "designator_later": "akt wskazany dalej w tym samym zdaniu (np. „art. 5 … ustawy”) w akcie dzielonym na paragrafy",
    "title_only": "sam tytuł „ustawy o …” jednoznaczny w wykazach ELI",
    "anaphora_unit": "„ustawy, o której mowa w art. N”: akt z przepisu N",
    "anaphora_last": "„tej ustawy”: ostatni akt wymieniony wcześniej w tej jednostce",
    "basis_statute": "samo „ustawy” w rozporządzeniu: jedyna ustawa z podstawy prawnej w ELI",
    "non_du": "akt spoza Dz.U.",
    "unresolved": "akt nierozpoznany",
}
BASE = {
    "eli_hint": 0.9,
    "internal": 0.95,
    "internal_explicit": 0.95,
    "amendment_instruction": 0.8,
    "quoted_text": 0.7,
    "dzu_address": 0.95,
    "dzu_notice": 0.9,
    "date_unique": 0.85,
    "date_title": 0.8,
    "act_name_unique": 0.8,
    "act_name_latest": 0.65,
    "date_in_act": 0.8,
    "designator_later": 0.6,
    "title_only": 0.55,
    "anaphora_unit": 0.75,
    "anaphora_last": 0.7,
    "basis_statute": 0.6,
    "non_du": 0.0,
    "unresolved": 0.0,
}
PENALTY = {
    "finer_address": 0.05,
    "source_mojibake": 0.05,
    "year_inferred": 0.05,
    "within_range_label": 0.15,
    "superscript_suspect": 0.25,
    "footnote_suspect": 0.25,
    "address_date_conflict": 0.25,
    "address_title_conflict": 0.15,
    "notice_title_differs": 0.25,
    "target_in_quote": 0.3,
}
GRADES = ((0.8, "high"), (0.55, "medium"), (0.0, "low"))
RANGE_LIMIT = 300
CITED_LIMIT = 240

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE links(
 id INTEGER PRIMARY KEY, basis TEXT NOT NULL, rule TEXT NOT NULL,
 source_eli TEXT NOT NULL, source_unit_id TEXT, source_fragment TEXT, source_label TEXT,
 start INTEGER, end INTEGER, cite_start INTEGER, cite_end INTEGER, cited TEXT NOT NULL,
 kind TEXT, address TEXT NOT NULL,
 target_eli TEXT, target_unit_id TEXT, target_fragment TEXT, target_label TEXT,
 cited_address TEXT, address_mapping TEXT,
 status TEXT NOT NULL, reason TEXT, confidence REAL NOT NULL, grade TEXT NOT NULL,
 candidates INTEGER NOT NULL, flags TEXT NOT NULL,
 source_text TEXT, source_published TEXT, target_text TEXT, target_published TEXT);
CREATE TABLE targets(link INTEGER NOT NULL, unit_id TEXT, fragment TEXT NOT NULL,
 label TEXT NOT NULL, eli TEXT NOT NULL, role TEXT NOT NULL);
"""
INDEXES = """
CREATE INDEX by_source_unit ON links(source_unit_id, start);
CREATE INDEX by_source_fragment ON links(source_fragment, start);
CREATE INDEX by_target_act ON links(target_eli, status);
CREATE INDEX by_link ON targets(link);
CREATE INDEX by_target_unit ON targets(unit_id);
CREATE INDEX by_target_fragment ON targets(fragment);
"""
COLUMNS = [
    "basis",
    "rule",
    "source_eli",
    "source_unit_id",
    "source_fragment",
    "source_label",
    "start",
    "end",
    "cite_start",
    "cite_end",
    "cited",
    "kind",
    "address",
    "target_eli",
    "target_unit_id",
    "target_fragment",
    "target_label",
    "cited_address",
    "address_mapping",
    "status",
    "reason",
    "confidence",
    "grade",
    "candidates",
    "flags",
    "source_text",
    "source_published",
    "target_text",
    "target_published",
]

# ---------------------------------------------------------------- text grammar

MONTHS = (
    "stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|"
    "października|listopada|grudnia"
)
MONTH_NO = {m: i + 1 for i, m in enumerate(MONTHS.split("|"))}
LOWER = "a-ząćęłńóśźż"
SUP = "⁰¹²³⁴⁵⁶⁷⁸⁹"
NUM = rf"\d{{1,4}}[a-z]{{0,3}}(?:\[\d{{1,2}}[a-z]{{0,2}}\]|[{SUP}]{{1,3}}[a-z]{{0,2}})?(?![\d{LOWER}\[{SUP}])"
NUM_RE = re.compile(NUM)
HEAD = re.compile(
    r"(?<![\w.§])(?P<head>[Aa]rt\.|[Aa]rtykuł(?:u|em|owi|y|ów)?|§§?)[^\S\n]*\n?[^\S\n]*"
)
DASH = r"[–—-]"
RANGE_NUM = re.compile(rf"\s*{DASH}\s*(?P<n>{NUM})")
SEP = re.compile(r"\s*,\s*|\s+(?:i|oraz|lub|albo|a\s+także)\s+")
NEXT_HEAD = re.compile(r"(?:w\s+)?(?:art\.|§)\s*(?=\d)")  # "… i w § 45"
SUB = re.compile(
    r"(?:\s*,\s*|\s+(?:i|oraz|lub|albo)\s+)?"
    r"\s*(?P<lvl>ust\.|pkt\.?|lit\.|§|zdanie|zd\.|akapit|tiret|część\s+wspólna)\s*"
)
SUB_VALUE = {
    "ust": NUM_RE,
    "pkt": NUM_RE,
    "par": NUM_RE,
    "lit": re.compile(rf"(?!(?:pkt|ust|lit|art|zd)\b)[{LOWER}]{{1,3}}\)?(?![{LOWER}])"),
    "zd": re.compile(
        r"(?:pierwsze|drugie|trzecie|czwarte|piąte|szóste|ostatnie|\d{1,2})(?!\w)"
    ),
    "akapit": re.compile(r"(?:pierwszy|drugi|trzeci|czwarty|piąty|\d{1,2})(?!\w)"),
    "tiret": re.compile(r"(?:pierwsze|drugie|trzecie|czwarte|piąte|\d{1,2})(?!\w)"),
    "cw": re.compile(r"(?=\W)"),
}
LEVEL = {
    "ust.": "ust",
    "pkt": "pkt",
    "pkt.": "pkt",
    "lit.": "lit",
    "§": "par",
    "zdanie": "zd",
    "zd.": "zd",
    "akapit": "akapit",
    "tiret": "tiret",
}
HEADING_AT = re.compile(rf"(?:Art\.|§)\s*{NUM}(?:\s*{DASH}\s*{NUM})?\.")

FURNITURE = re.compile(
    r"(?:\n[^\S\n]*(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4}|\d{2}-\d{2}-\d{2})[^\S\n]*\n?)?"
    r"\s*\f\s*©Kancelaria Sejmu\s*s\.\s*\d+/\d+\s*"
    r"|\f﻿?\s*Dziennik Ustaw(?:\s+Nr\s+\d+)?(?:\s*[–—-]\s*\d+\s*[–—-])?(?:\s*Poz\.\s*\d+)?"
    r"|\f﻿?\s*[–—-]\s*\d+\s*[–—-]"
)

ACT_NOUN = (
    r"(?:[Uu]staw(?:a|y|ie|ę|ą|om|ami|ach)?|[Rr]ozporządze(?:nie|nia|niu|niem|ń)|"
    r"[Dd]ekret(?:u|em|owi|cie)?|[Oo]bwieszczeni(?:e|a|u|em))"
)
NOUN_KIND = (
    ("ustaw", "Ustawa"),
    ("rozporządze", "Rozporządzenie"),
    ("dekret", "Dekret"),
    ("obwieszcz", "Obwieszczenie"),
)
LOCATIVE = re.compile(r"ustawie|rozporządzeniu|dekrecie|Kodeksie|kodeksie|Ordynacji")
DATE = re.compile(
    rf"z\s+dnia\s+(?P<d>\d{{1,2}})\s+(?P<m>{MONTHS})\s+(?P<y>\d{{4}})\s*r\.?"
)
NOUN_BEFORE = re.compile(rf"\b{ACT_NOUN}\b")
DZU = re.compile(r"\(\s*Dz\.\s*U\.(?!\s*Urz)(?P<body>[^()]{0,600})\)")
DZU_FIRST = re.compile(
    r"\s*(?:R\.\s*P\.\s*)?(?:z\s+(?P<y>\d{4})\s*r\.\s*)?(?:Nr\s*\d+[a-z]?\s*,?\s*)?poz\.\s*(?P<p>\d+)"
)
EU = re.compile(
    r"\(\s*(?:UE|WE|EWG|EWWiS|Euratom|EWEA)\s*\)|Parlamentu\s+Europejskiego|Komisji\s+(?:Europejskiej|\(|nr)|"
    r"Rady\s+(?:\(|nr|UE|Unii|Wspólnot)|Unii\s+Europejskiej|\d{2,4}/\d{2,4}/(?:UE|WE|EWG)"
)
NON_DU = re.compile(
    r"(?:rozporządze\w*|dyrektyw\w*|decyzj\w*|decyzji\s+ramowej)\s+(?:delegowanego\s+|wykonawczego\s+)?"
    r"(?:Parlamentu\s+Europejskiego|Rady|Komisji|\((?:UE|WE|EWG|Euratom)\)|nr\s+\d+/\d+|\d+/\d+)"
    r"|(?:Traktatu|TFUE|TUE|TWE|Karty\s+praw\s+podstawowych|Konwencji|konwencji|[Uu]mowy|"
    r"[Pp]orozumienia|[Pp]rotokołu|Statutu|Regulaminu|Układu|[Dd]yrektywy|Dz\.\s*Urz)\b"
)
EXPLICIT = re.compile(
    r"niniejsz\w+\s+(?:ustaw|rozporządze|dekret|kodeks)|ustaw\w*\s+niniejsz|"
    r"(?:tego|tej)\s+(?:artykułu|paragrafu)"
)
ANAPHOR_REF = re.compile(
    rf"(?P<noun>ustaw\w*|rozporządze\w*|dekret\w*|[Kk]odeks\w*)\s*,?\s*"
    rf"(?:o\s+której|o\s+którym|zmienian\w+|zmienion\w+|wymienion\w+|powołan\w+|określon\w+|"
    rf"uchylan\w+|uchylon\w+)\s+(?:mowa\s+)?w\s+(?P<ref>art\.|§|ust\.)\s*(?P<n>{NUM})"
    rf"(?:\s*(?P<lvl>ust\.|pkt)\s*(?P<sub>{NUM}))?"
)
ANAPHOR_LAST = re.compile(
    r"(?:tej|tego|tejże|powołan\w+|wymienion\w+|cytowan\w+|ww\.|wyżej\s+wymienion\w+)\s+"
    r"(?:ustaw\w*|rozporządze\w*|dekret\w*|[Kk]odeks\w*)\b"
)
ANNEX = re.compile(r"\s*,?\s*(?:do\s+)?załącznik\w*(?:\s+nr\s*\d+\w*)?")
BARE = re.compile(r"(?:ustaw\w*|rozporządze\w*|dekret\w*|[Kk]odeks\w*)\b")
ACRONYM = re.compile(
    r"(?:[A-ZĄĆĘŁŃÓŚŹŻ]{2,}[a-ząćęłńóśźż]*|[A-Z][a-z]{1,2}|Prawa|Ordynacji|Kodeksu|Konstytucji|Karty)(?![\w])"
)
ABBREVIATIONS = {
    "k.c.": "Kodeks cywilny",
    "k.p.c.": "Kodeks postępowania cywilnego",
    "k.p.": "Kodeks pracy",
    "k.k.": "Kodeks karny",
    "k.p.k.": "Kodeks postępowania karnego",
    "k.k.w.": "Kodeks karny wykonawczy",
    "k.k.s.": "Kodeks karny skarbowy",
    "k.p.a.": "Kodeks postępowania administracyjnego",
    "k.r.o.": "Kodeks rodzinny i opiekuńczy",
    "k.s.h.": "Kodeks spółek handlowych",
    "k.w.": "Kodeks wykroczeń",
}
ABBREVIATION = re.compile(r"[kK]\.\s?(?:[a-z]\.\s?){1,2}(?![\w])")
NAME_START = re.compile(
    r"(?:(?P<noun>ustaw\w*)\s*[–—-]\s*)?(?P<name>(?:Kodeks|Ordynacj|Praw[oaieu]|Przepis|Konstytucj)\w*)"
)
CONSTITUTION = "konstytucja rzeczypospolitej polskiej"
WORD = re.compile(rf"[\w{LOWER}]+")
TRIGGER = re.compile(
    r"(?<![\w])W\s+(?:(?:art\.|§)[^;:„]{0,160}?\s)?(?=(?:ustaw|rozporządze|dekre|[Kk]odeks|Ordynac|Praw|Konstytuc))"
)
VERBS = re.compile(
    r"wprowadza\s+się|otrzymuj[eą]\s+brzmienie|dodaje\s+się|uchyla\s+się|skreśla\s+się|"
    r"zastępuje\s+się|wyrazy|w\s+brzmieniu"
)
ADDS = re.compile(r"dodaje\s+się\s*(?:nowy|nowe)?\s*$")


def mask(text):
    """Same-length view: Mac CE letters repaired, page furniture blanked."""
    view = readable(text)
    view = re.sub(f"[{SUP}]+⁾", lambda m: " " * len(m.group()), view)  # footnote marks
    return FURNITURE.sub(lambda m: re.sub(r"\S", " ", m.group()), view)


def norm_num(raw):
    """'4[1]' / '4¹' / '4(1)' -> '4^1', lower case, no spaces."""
    s = raw.strip().lower().replace(" ", "")
    s = re.sub(r"\[(\w+)\]|\((\d+)\)", lambda m: "^" + (m[1] or m[2]), s)
    return re.sub(f"[{SUP}]+", lambda m: "^" + str(int(m.group().translate(SUPMAP))), s)


SUPMAP = str.maketrans(SUP, "0123456789")


def order(key):
    m = re.fullmatch(r"(\d+)([a-z]*)(?:\^(\d+)([a-z]*))?", key or "")
    return (int(m[1]), m[2], int(m[3] or 0), m[4] or "") if m else None


def label_key(label):
    """('art'|'par', key, range_end_key or None) for a unit label, else None."""
    m = re.fullmatch(
        rf"(Art\.|§) ({NUM_LABEL})(?:\s*{DASH}\s*({NUM_LABEL}))?", label.strip()
    )
    if not m:
        return None
    return (
        "art" if m[1] == "Art." else "par",
        norm_num(m[2]),
        norm_num(m[3]) if m[3] else None,
    )


NUM_LABEL = rf"\d+[a-z]*(?:\[\d+[a-z]*\]|[{SUP}]+[a-z]*)?[a-z]*"


def parse_items(text, pos, kind):
    """Address items after a head ('art.' / '§'). Returns (items, end).

    An item is {'kind','n','to','ust','pkt','lit','par',...,'start','end'}. Numbers
    after a separator are article-level only while no sub-level was read; after a
    sub-level ('ust. 1 i 2') the list belongs to that level and a new article needs
    its own 'art.'.
    """
    items = []
    while True:
        m = NUM_RE.match(text, pos)
        if not m:
            break
        item = {"kind": kind, "n": norm_num(m.group()), "start": m.start()}
        if text[m.end() : m.end() + 1] == ")" and re.fullmatch(r"\d{2,}", m.group()):
            item["_glued"] = True  # "art. 4919)": maybe art. 49 + footnote 19)
        pos = m.end()
        r = RANGE_NUM.match(text, pos)
        if r and not HEADING_AFTER_BREAK(text, r):
            item["to"] = norm_num(r["n"])
            pos = r.end()
        subs = 0
        while True:
            s = SUB.match(text, pos)
            if not s:
                break
            lvl = LEVEL.get(re.sub(r"\s+", " ", s["lvl"]), "cw")
            if lvl == "par" and kind == "par":
                break
            if "\n" in text[pos : s.start("lvl")] and HEADING_AT.match(
                text, s.start("lvl")
            ):
                break  # next line is a heading such as "§ 2."
            vals, p2 = sub_values(text, s.end(), lvl)
            if vals is None:
                break
            if vals:
                item[lvl] = item[lvl] + " i " + vals if lvl in item else vals
            pos, subs = p2, subs + 1
        item["end"] = pos
        items.append(item)
        c = SEP.match(text, pos)
        if not c:
            break
        h = NEXT_HEAD.match(text, c.end())
        if h and ("§" in h.group()) == (kind == "par"):
            pos = h.end()
            continue
        if not subs and NUM_RE.match(text, c.end()) and not YEARISH(text, c.end()):
            pos = c.end()
            continue
        break
    return items, pos


def HEADING_AFTER_BREAK(text, m):
    return "\n" in m.group() and HEADING_AT.match(text, m.start("n") - 1) is not None


def YEARISH(text, pos):
    """'art. 5, 2024 r.' or a date: the number after a comma is not an article."""
    return re.match(r"\d{4}\s*r\.|\d{1,2}\s+(?:" + MONTHS + ")", text[pos : pos + 20])


def sub_values(text, pos, lvl):
    if lvl == "cw":
        return "", pos
    rx = SUB_VALUE[lvl]
    m = rx.match(text, pos)
    if not m:
        return None, pos
    vals, pos = [m.group()], m.end()
    while True:
        r = re.compile(rf"\s*{DASH}\s*").match(text, pos)
        if r and rx.match(text, r.end()):
            v = rx.match(text, r.end())
            vals[-1] += "–" + v.group()
            pos = v.end()
            continue
        c = SEP.match(text, pos)
        if c and rx.match(text, c.end()) and not NEXT_HEAD.match(text, c.end()):
            if lvl in ("ust", "pkt", "par") and YEARISH(text, c.end()):
                break
            v = rx.match(text, c.end())
            vals.append(v.group())
            pos = v.end()
            continue
        break
    return " i ".join(vals), pos


STRAIGHT = re.compile(r"brzmieni[eu][^\S\n]*:\s*\"")


def quote_spans(view):
    """Quoted new wording: tools.units.amendment_quotes („…”) plus straight quotes
    ("…") after '…brzmienie:', which older texts use and which cannot nest."""
    spans = amendment_quotes(view)
    for m in STRAIGHT.finditer(view):
        q = m.end() - 1
        if any(a <= q <= b for a, b in spans):
            continue
        end = view.find('"', q + 1, q + 300_000)
        if end > 0:
            spans.append((q, end))
    return sorted(spans)


def heading_like(text, start):
    """'Art. 5.' / '§ 5.' at the start of a line or after an opening quote is a heading."""
    if not HEADING_AT.match(text, start):
        return False
    return start == 0 or bool(
        re.search(r"(?:\n|[„\"(\[<])[^\S\n]*$", text[max(0, start - 12) : start])
    )


# ---------------------------------------------------------------- metadata context


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def iso(day, month, year):
    return f"{int(year):04d}-{MONTH_NO[month]:02d}-{int(day):02d}"


def fold(text):
    text = readable(text).replace("­", "")
    text = re.sub(r"-\s*\n\s*", "", text)
    text = re.sub(r"[–—-]", "-", text)
    return re.sub(r"\s+", " ", text).strip(" .,;:").casefold()


def stems(words):
    return tuple(w[:4] if len(w) >= 4 else w for w in words)


def title_tail(title):
    """Part of an ELI title after the 'z dnia … r.' date."""
    m = DATE.search(title or "")
    return fold(title[m.end() :]).lstrip("- ").strip() if m else None


class Context:
    """Release-wide metadata used to identify acts. Read once, read-only."""

    def __init__(self, root):
        root = Path(root)
        self.root = root
        self.as_of = json.loads((root / "sync.json").read_bytes()).get("as_of")
        with closing(ro(root / "relations.sqlite")) as rel:
            self.nodes = {
                r["eli"]: (r["title"], r["kind"], r["published"], r["signed"])
                for r in rel.execute(
                    "SELECT eli,title,kind,published,signed FROM nodes"
                )
            }
            self.amended_original = {
                r[0]: bool(r[1])
                for r in rel.execute(
                    "SELECT eli,original_with_amendments FROM coverage"
                )
            }
            self.notice_acts = defaultdict(list)
            self.amendments = defaultdict(list)
            self.basis = defaultdict(set)
            self.hints = []
            for src, rel_name, dst, art in rel.execute(
                "SELECT src,rel,dst,art FROM edges ORDER BY src,rel,ordinal"
            ):
                if rel_name == NOTICE_REL:
                    self.notice_acts[dst].append(src)
                elif rel_name == CHANGE_REL:
                    pub = self.nodes.get(dst, (None,) * 4)[2]
                    if pub:
                        self.amendments[src].append(pub)
                if rel_name in BASIS_REL and self.nodes.get(dst, (0, 0))[1] == "Ustawa":
                    self.basis[src].add(dst)
                if rel_name == HINT_REL and art:
                    self.hints.append((src, dst, art))
        with closing(ro(root / "acts.sqlite")) as acts:
            self.text_kind = {
                eli: ("U" if source.endswith("-U.pdf") else "O")
                for eli, source in acts.execute("SELECT eli,source FROM acts")
            }
        self.local = set(self.text_kind)
        self.notice_differs = set()
        for notice, elis in self.notice_acts.items():
            m = re.search(
                r"jednolitego\s+tekstu\s+\w+(.*)", fold(self.title(notice) or "")
            )
            for eli in elis if m else ():
                own = set(stems(WORD.findall(fold(self.title(eli) or ""))))
                words = stems(w for w in WORD.findall(m[1]) if len(w) > 3)[:6]
                if words and sum(w in own for w in words) < len(words) / 2:
                    self.notice_differs.add((notice, eli))
        self.by_date = defaultdict(list)
        self.names = defaultdict(list)
        for eli, (title, kind, _published, signed) in self.nodes.items():
            if kind and signed:
                self.by_date[(kind, signed)].append(eli)
            if kind == "Ustawa" and title:
                tail = title_tail(title)
                raw = title[DATE.search(title).end() :] if DATE.search(title) else ""
                raw = raw.strip().lstrip("-–— ").strip()
                if tail and raw[:1].isupper():
                    self.names[stems(WORD.findall(tail))].append(eli)
            if title and fold(title).startswith(CONSTITUTION):
                self.names[stems(WORD.findall(CONSTITUTION))].append(eli)
        self.max_name = max((len(k) for k in self.names), default=1)
        self.versions = {}
        path = root / "versions.sqlite"
        if path.exists():
            with closing(ro(path)) as db:
                self.versions = dict(db.execute("SELECT eli,category FROM versions"))

    def published(self, eli):
        return self.nodes.get(eli, (None,) * 4)[2]

    def signed(self, eli):
        return self.nodes.get(eli, (None,) * 4)[3]

    def title(self, eli):
        return self.nodes.get(eli, (None,) * 4)[0]

    def name_lookup(self, words, cited_at):
        """Longest stem match of an act name; (eli, rule, n_words) or None."""
        for n in range(min(len(words), self.max_name), 0, -1):
            found = self.names.get(stems(words[:n]))
            if found:
                return self.pick_latest(found, cited_at) + (n,)
        return None

    def pick_latest(self, elis, cited_at):
        cands = sorted(set(elis), key=lambda e: (self.signed(e) or "", e))
        if len(cands) == 1:
            return cands[0], "act_name_unique"
        before = [e for e in cands if cited_at and (self.signed(e) or "") <= cited_at]
        return (before or cands)[-1], "act_name_latest"

    def by_address(self, addr):
        """(eli list, mapping) for a cited DU/year/position."""
        if addr in self.local:
            return [addr], "direct"
        if addr in self.notice_acts:
            return sorted(set(self.notice_acts[addr])), "notice"
        if addr in self.nodes:
            return [addr], "direct"
        return [], "unknown"


# ---------------------------------------------------------------- act mentions


class Mention:
    __slots__ = (
        "candidates",
        "cited_address",
        "eli",
        "end",
        "flags",
        "locative",
        "mapping",
        "reason",
        "rule",
        "start",
    )

    def __init__(self, start, end, **kw):
        self.start, self.end = start, end
        self.eli = kw.get("eli")
        self.rule = kw.get("rule", "unresolved")
        self.flags = list(kw.get("flags", ()))
        self.reason = kw.get("reason")
        self.cited_address = kw.get("cited_address")
        self.mapping = kw.get("mapping")
        self.locative = kw.get("locative", False)
        self.candidates = kw.get("candidates", ())


def kind_of(noun):
    low = noun.lower()
    for prefix, kind in NOUN_KIND:
        if low.startswith(prefix):
            return kind
    return None


def dated_mentions(view, ctx):
    out, memo = {}, {}
    for d in DATE.finditer(view):
        window = view[max(0, d.start() - 160) : d.start()]
        nouns = list(NOUN_BEFORE.finditer(window))
        if not nouns:
            continue
        noun = nouns[-1]
        start = d.start() - len(window) + noun.start()
        mid = view[start + len(noun.group()) : d.start()]
        if re.search(r"[;()]|\bart\.|z\s+dnia", mid) or len(mid.strip()) > 140:
            continue
        kind = kind_of(noun.group())
        if kind == "Rozporządzenie" and EU.search(view[start : d.end() + 40]):
            out[start] = Mention(start, d.end(), rule="non_du", reason="not_dz_u")
            continue
        if kind == "Ustawa" and mid.strip() and not re.fullmatch(r"\s*[–—-]?\s*", mid):
            continue
        signed = iso(d["d"], d["m"], d["y"])
        after = view[d.end() : d.end() + 600]
        z = DZU.search(after)
        title_raw = after[: z.start()] if z else ""
        if z and re.search(r"z\s+dnia\s+\d|;|\(|\)", title_raw):
            z, title_raw = None, ""
        if not z:
            stop = re.search(r"[,;(]|\.\s|\n\s*\n", after)
            title_raw = after[: stop.start() if stop else 160]
        end = d.end() + (z.end() if z else 0)
        m = Mention(start, end, locative=bool(LOCATIVE.fullmatch(noun.group())))
        title = fold(title_raw).lstrip("-– ").strip()
        resolve_dated(m, ctx, kind, signed, title, z, d["y"])
        if m.eli and m.rule in ("dzu_address", "dzu_notice", "date_title"):
            keep = [f for f in m.flags if f == "notice_title_differs"]
            memo.setdefault((kind, signed), (m.eli, keep))
        elif not m.eli and m.reason == "date_ambiguous" and (kind, signed) in memo:
            m.eli, keep = memo[(kind, signed)]
            m.rule, m.reason = "date_in_act", None
            m.flags.extend(keep)
        out[start] = m
    return out


def resolve_dated(m, ctx, kind, signed, title, z, year):
    """Identify a dated act mention: Dz.U. address first, checked against the date."""
    by_date = ctx.by_date.get((kind, signed), [])
    date_eli = date_rule = None
    if len(by_date) == 1:
        date_eli, date_rule = by_date[0], "date_unique"
    elif len(by_date) > 1 and title:
        head = title[:40]
        narrowed = [
            e
            for e in by_date
            if (t := title_tail(ctx.title(e) or "")) and (head in t or t[:40] in title)
        ]
        if len(narrowed) == 1:
            date_eli, date_rule = narrowed[0], "date_title"
    first = DZU_FIRST.match(z["body"]) if z else None
    if first:
        years = [first["y"]] if first["y"] else [year, str(int(year) + 1)]
        options = []
        for y in years:
            addr = f"DU/{y}/{int(first['p'])}"
            elis, mapping = ctx.by_address(addr)
            agree = bool(elis) and all(ctx.signed(e) in (signed, None) for e in elis)
            options.append((not agree, not elis, addr, elis, mapping))
        best = min(options, key=lambda o: o[:2])
        _, _, addr, elis, mapping = best
        m.cited_address, m.mapping = addr, mapping if elis else "unknown"
        if not first["y"]:
            m.flags.append("year_inferred")
        if elis:
            if mapping == "notice":
                m.flags.append("cited_consolidated_text")
                if any((addr, e) in ctx.notice_differs for e in elis):
                    m.flags.append("notice_title_differs")
            rule = "dzu_address" if mapping == "direct" else "dzu_notice"
            if len(elis) > 1:
                m.rule, m.candidates, m.reason = rule, elis, "several_acts"
                return
            eli = elis[0]
            if mapping == "direct" and ctx.nodes[eli][1] == "Obwieszczenie" != kind:
                # Consolidated text of an act outside the release: no notice link in
                # relations.sqlite, so the act is found by its own date.
                m.flags.append("cited_consolidated_text")
                m.mapping = "notice_by_date"
                if date_rule:
                    m.eli, m.rule = date_eli, date_rule
                else:
                    m.reason = "date_ambiguous" if by_date else "date_not_found"
                return
            if date_rule == "date_title" and date_eli != eli:
                # The ELI notice link (or the address) names another act than the
                # cited title; relations.sqlite has a few such mislinks.
                m.flags.append("address_title_conflict")
                m.eli, m.rule, m.mapping = date_eli, date_rule, "date_override"
                return
            if ctx.signed(eli) and ctx.signed(eli) != signed:
                m.flags.append("address_date_conflict")
                if date_rule:
                    m.eli, m.rule, m.mapping = date_eli, date_rule, "date_override"
                    return
            m.eli, m.rule = eli, rule
            return
    if date_rule:
        m.eli, m.rule = date_eli, date_rule
    elif by_date:
        m.reason = "date_ambiguous"
    elif m.mapping == "unknown":
        m.reason = "address_unknown"
    else:
        m.reason = "date_not_found"


def named_mentions(view, ctx, cited_at):
    out = {}
    for n in NAME_START.finditer(view):
        if n.start() in out:
            continue
        words = WORD.findall(view[n.start("name") : n.start("name") + 160])[:8]
        words = [w.casefold() for w in words]
        hit = ctx.name_lookup(words, cited_at)
        if not hit:
            continue
        eli, rule, count = hit
        end = n.start("name")
        for w in WORD.finditer(view, n.start("name")):
            count -= 1
            end = w.end()
            if not count:
                break
        out[n.start()] = Mention(n.start(), end, eli=eli, rule=rule)
    return out


# ---------------------------------------------------------------- per act


class ActIndex:
    """Unit lookup for one act: key -> units, excluding units inside quoted amendments."""

    __slots__ = ("eli", "keys", "kinds", "quoted", "ranges", "suspect", "units")

    def __init__(self, eli):
        self.eli = eli
        self.units = []  # (fragment, unit_id, label, seq, order_key, kind)
        self.keys = defaultdict(list)
        self.quoted = defaultdict(list)
        self.ranges = []
        self.kinds = Counter()
        self.suspect = set()

    def add(self, i, fragment, unit_id, label, seq, quoted):
        key = label_key(label)
        self.units.append((fragment, unit_id, label, seq))
        if not key:
            return
        kind, k, to = key
        if quoted:
            self.quoted[(kind, k)].append(i)
            return
        self.kinds[kind] += 1
        if to:
            self.ranges.append((kind, order(k), order(to), i))
        else:
            self.keys[(kind, k)].append(i)

    @property
    def main_kind(self):
        return self.kinds.most_common(1)[0][0] if self.kinds else None


class Pending:
    """One citation item before target lookup."""

    __slots__ = (
        "basis",
        "cite_end",
        "cite_start",
        "cited",
        "context",
        "end",
        "flags",
        "item",
        "mention",
        "rule",
        "source_eli",
        "start",
        "unit",
    )


def act_mentions(view, ctx, cited_at, year):
    found = dated_mentions(view, ctx)
    for k, v in named_mentions(view, ctx, cited_at).items():
        if not any(m.start <= k < m.end for m in found.values()):
            found.setdefault(k, v)
    return found


def outside_sequence(labels):
    """Indexes of article/paragraph labels outside the longest increasing run of
    numbers (document order). Labels without a number are never outside."""
    keys = [(i, label_key(lb)) for i, lb in enumerate(labels)]
    keys = [(i, order(k[1])) for i, k in keys if k and not k[2] and order(k[1])]
    tails, prev, at = [], [None] * len(keys), []
    for j, (_i, o) in enumerate(keys):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if keys[tails[mid]][1] < o:
                lo = mid + 1
            else:
                hi = mid
        prev[j] = tails[lo - 1] if lo else None
        if lo == len(tails):
            tails.append(j)
        else:
            tails[lo] = j
    keep, j = set(), tails[-1] if tails else None
    while j is not None:
        keep.add(j)
        j = prev[j]
    at = [keys[j][0] for j in range(len(keys)) if j not in keep]
    return at


def process_act(eli, rows, ctx, ident):
    """Parse one act. rows: (fragment, label, seq, flags, body). Returns (index, pending)."""
    text = "".join(r[4] for r in rows)
    view = mask(text)
    mojibake = font_mojibake(text)
    starts, pos = [], 0
    for r in rows:
        starts.append(pos)
        pos += len(r[4])
    quotes = quote_spans(view)
    qstarts = [q[0] for q in quotes]

    def quote_at(p):
        i = bisect_right(qstarts, p) - 1
        return quotes[i] if i >= 0 and quotes[i][0] < p <= quotes[i][1] else None

    cited_at = ctx.published(eli) if ctx.text_kind.get(eli) == "O" else None
    year = (cited_at or ctx.as_of or "2000")[:4]
    mentions = act_mentions(view, ctx, cited_at, year)
    ordered = sorted(mentions.values(), key=lambda m: m.start)
    mstarts = [m.start for m in ordered]

    def mention_at(p):
        m = mentions.get(p)
        if m is None:
            k = bisect_right(mstarts, p) - 1
            if k >= 0 and ordered[k].start <= p < ordered[k].end:
                m = ordered[k]
        return m

    triggers = []
    for t in TRIGGER.finditer(view):
        m = None if quote_at(t.start()) else mention_at(t.end())
        if m is not None and VERBS.search(view, m.end, m.end + 3000):
            triggers.append((t.start(), m))
    quoted = [quote_at(s) is not None for s in starts]
    if triggers:
        # Quoted articles that quote detection missed (two columns, odd quotes): out
        # of the act's own number sequence and after an amendment intro (QUALITY.md).
        first = triggers[0][0]
        own = [i for i in range(len(rows)) if not quoted[i]]
        for i in outside_sequence([rows[i][1] for i in own]):
            if starts[own[i]] > first:
                quoted[own[i]] = True
    index = ActIndex(eli)
    genuine = []
    for i, (fragment, label, seq, _flags, _body) in enumerate(rows):
        index.add(i, fragment, ident.get(fragment), label, seq, quoted[i])
        if not quoted[i]:
            genuine.append(starts[i])
    keep = [i for i in range(len(rows)) if not quoted[i]]
    labels = [rows[i][1] for i in keep]
    index.suspect = {rows[keep[j]][0] for j in superscript_suspects(labels)}

    def genuine_start(p):
        j = bisect_right(genuine, p) - 1
        return genuine[j] if j >= 0 else 0

    def genuine_end(p):
        j = bisect_right(genuine, p)
        return genuine[j] if j < len(genuine) else len(view)

    # Amendment scopes: "W ustawie z dnia … wprowadza się zmiany" until the next own article.
    scopes = []
    for start, m in triggers:
        end = genuine_end(start)
        if VERBS.search(view, m.end, min(end, m.end + 3000)):
            scopes.append((start, end, m))
    scopes.sort(key=lambda s: s[0])
    sstarts = [s[0] for s in scopes]

    def scope_at(p):
        j = bisect_right(sstarts, p) - 1
        return scopes[j][2] if j >= 0 and p < scopes[j][1] else None

    def mentions_between(a, b):
        lo = bisect_right(mstarts, a - 1)
        hi = bisect_right(mstarts, b - 1)
        return ordered[lo:hi]

    def unit_of(p):
        return bisect_right(starts, p) - 1

    def unit_mentions(n_key, kind, point=None):
        """Act mentioned in the own unit with this label (for anaphora). ``point``
        ('pkt', '2') narrows the text to that point or paragraph of the unit."""
        hits = index.keys.get((kind, n_key), [])
        if len(hits) != 1:
            return None
        a = starts[hits[0]]
        b = genuine_end(a)
        if point:
            mark = r"\)" if point[0] == "pkt" else r"\.\s"
            m = re.search(rf"(?m)^\s*{re.escape(point[1])}{mark}", view[a:b])
            if m:
                nxt = re.search(rf"(?m)^\s*\d+[a-z]*{mark}", view[a + m.end() : b])
                a, b = a + m.start(), (a + m.end() + nxt.start()) if nxt else b
        found = [s[2] for s in scopes if a <= s[0] < b]
        if found:
            return found[0]
        acts = {m.eli for m in mentions_between(a, b) if m.eli}
        if len(acts) == 1:
            return next(m for m in mentions_between(a, b) if m.eli)
        return None

    pending, consumed = [], -1
    for h in HEAD.finditer(view):
        if h.start() < consumed:
            continue  # "art. 31" read as part of "art. 5, art. 31 …"
        p = h.end()
        head = h["head"]
        kind = "par" if head.startswith("§") else "art"
        if quote_at(h.start()) and not NUM_RE.match(view, p):
            continue
        if heading_like(view, h.start()):
            continue  # a heading such as "Art. 5." (own or quoted), not a citation
        u = unit_of(h.start())
        if u < 0 or starts[u] == h.start():
            continue
        items, end = parse_items(view, p, kind)
        consumed = end
        context = {
            "quote": quote_at(h.start()),
            "main_kind": index.main_kind,
            "ordered": (mstarts, ordered),
        }
        if not items:
            if head.startswith(("§", "Art", "art")) and not re.search(
                r"\d", view[p : p + 6]
            ):
                continue  # "tego artykułu", Roman "Art. II": not a unit address
            if not head.lower().startswith("art."):
                continue
            pending.append(
                make_pending(eli, rows, starts, u, h.start(), p, None, view, "unparsed")
            )
            continue
        desig_start = end
        gap = re.match(r"\s*", view[end:]).end()
        q = end + gap
        rule, mention, cite_end = designate(
            view, q, kind, mentions, ctx, eli, context, scope_at, unit_mentions,
            mentions_between, genuine_start, h.start(),
        )  # fmt: skip
        if rule == "skip":
            continue
        cite_end = cite_end or desig_start
        prefix = view[max(0, h.start() - 25) : h.start()]
        for j, item in enumerate(items):
            pe = Pending()
            pe.basis = "text"
            pe.source_eli = eli
            pe.unit = u
            ustart = starts[u]
            pe.start = (h.start() if j == 0 else item["start"]) - ustart
            pe.end = item["end"] - ustart
            pe.cite_start = h.start() - ustart
            pe.cite_end = cite_end - ustart
            pe.cited = view[h.start() : cite_end]
            pe.item = item
            pe.mention = mention
            pe.rule = rule
            pe.flags = []
            if len(items) > 1:
                pe.flags.append("list_item")
            if mojibake:
                pe.flags.append("source_mojibake")
            if rule == "quoted_text":
                pe.flags.append("in_quoted_amendment")
            if rule == "amendment_instruction":
                pe.flags.append("amendment_instruction")
            pe.context = {"adds": bool(ADDS.search(prefix)) and j == 0}
            pending.append(pe)
    return index, pending


def make_pending(eli, rows, starts, u, a, b, item, view, rule):
    pe = Pending()
    pe.basis, pe.source_eli, pe.unit = "text", eli, u
    pe.start = pe.cite_start = a - starts[u]
    pe.end = pe.cite_end = b - starts[u] + 0
    pe.cited = view[a : min(len(view), b + 12)].strip()
    pe.item, pe.mention, pe.rule, pe.flags, pe.context = item, None, rule, [], {}
    return pe


def designate(
    view, q, kind, mentions, ctx, eli, context, scope_at, unit_mentions,
    mentions_between, genuine_start, head_at,
):  # fmt: skip
    """Classify what follows an address. Returns (rule, mention, cite_end)."""
    rest = view[q : q + 300]
    if EXPLICIT.match(rest):
        return "internal_explicit", None, q + EXPLICIT.match(rest).end()
    a = ANAPHOR_REF.match(rest)
    if a:
        end = q + a.end()
        if a["ref"] == "ust.":
            found = {
                m.eli: m
                for m in mentions_between(genuine_start(head_at), head_at)
                if m.eli
            }
            if len(found) == 1:
                return "anaphora_unit", next(iter(found.values())), end
            return "unresolved", Mention(q, end, reason="anaphora_ambiguous"), end
        ref_kind = "par" if a["ref"] == "§" else "art"
        point = (a["lvl"].rstrip("."), a["sub"]) if a["sub"] else None
        tries = [a["n"]]
        if rest[a.end("n") : a.end("n") + 1] == ")" and re.fullmatch(
            r"\d{3,4}", a["n"]
        ):
            # "ustawy zmienianej w art. 9213)": art. 92 and footnote 13
            tries += [a["n"][:-1], a["n"][:-2]]
        for n in tries:
            m = unit_mentions(norm_num(n), ref_kind, point)
            if m is not None and (m.eli or m.candidates):
                return "anaphora_unit", m, end
        return "unresolved", Mention(q, end, reason="anaphora_ambiguous"), end
    a = ANAPHOR_LAST.match(rest)
    if a:
        end = q + a.end()
        before = [m for m in mentions_between(genuine_start(head_at), head_at)]
        if before:
            return "anaphora_last", before[-1], end
        s = scope_at(head_at)
        if s is not None:
            return "anaphora_last", s, end
        return "unresolved", Mention(q, end, reason="anaphora_without_antecedent"), end
    x = ANNEX.match(rest)
    if x:
        return (
            "unresolved",
            Mention(q, q + x.end(), reason="annex_reference"),
            q + x.end(),
        )
    n = NON_DU.match(rest)
    if n:
        return "non_du", Mention(q, q + n.end(), reason="not_dz_u"), q + n.end()
    m = mentions.get(q)
    if m is not None:
        if m.rule == "non_du":
            return "non_du", m, m.end
        return (m.rule if m.eli or m.candidates else "unresolved"), m, m.end
    ab = ABBREVIATION.match(rest)
    if ab:
        name = ABBREVIATIONS.get(re.sub(r"\s", "", ab.group()).lower())
        hit = name and ctx.name_lookup(name.casefold().split(), None)
        if hit:
            mm = Mention(q, q + ab.end(), eli=hit[0], rule=hit[1])
            return hit[1], mm, q + ab.end()
        return (
            "unresolved",
            Mention(q, q + ab.end(), reason="act_name_unresolved"),
            q + ab.end(),
        )
    b = BARE.match(rest)
    if b:
        end = q + b.end()
        after = view[end : end + 40]
        if re.match(r"\s*(?:z\s+dnia|o\s|w\s+sprawie|[–—-]\s*\w)", after):
            title = title_only(view, end, ctx)
            if title:
                return "title_only", title, title.end
            return "unresolved", Mention(q, end, reason="act_name_unresolved"), end
        if b.group().lower().startswith("ustaw"):
            basis = ctx.basis.get(eli, ())
            if ctx.nodes.get(eli, (0, 0))[1] == "Rozporządzenie" and len(basis) == 1:
                return "basis_statute", Mention(q, end, eli=next(iter(basis)), rule="basis_statute"), end  # fmt: skip
        return "unresolved", Mention(q, end, reason="bare_act_noun"), end
    c = ACRONYM.match(rest)
    if c and q > 0 and not re.search(r"[.:;]\s*$", view[max(0, q - 3) : q]):
        end = q + c.end()
        return "unresolved", Mention(q, end, reason="act_name_unresolved"), end
    quote = context["quote"]
    s = scope_at(head_at)
    if quote is not None:
        host = s
        if host is None:
            return "unresolved", Mention(q, q, reason="amended_act_unknown"), None
        return "quoted_text", host, None
    if s is not None:
        return "amendment_instruction", s, None
    if kind == "art" and context["main_kind"] == "par":
        # Regulations have no articles: the act is named later ("art. 5 … ustawy")
        later = designator_later(view, q, context["ordered"])
        if later is not None:
            rule = "non_du" if later.rule == "non_du" else "designator_later"
            return rule, later, later.end
        return "unresolved", Mention(q, q, reason="designator_not_found"), None
    return "internal", None, None


SENTENCE_END = re.compile(r"\.\s+[A-ZĄĆĘŁŃÓŚŹŻ]|;|:\s|\n\s*\n|\.\s*$")


def designator_later(view, q, ordered):
    """First act mention after q in the same clause (at most 200 characters)."""
    stop = SENTENCE_END.search(view, q, q + 200)
    limit = stop.start() if stop else q + 200
    starts, mentions = ordered
    i = bisect_right(starts, q)
    return mentions[i] if i < len(mentions) and starts[i] <= limit else None


def title_only(view, end, ctx):
    """'ustawy o systemie oświaty' -> unique act whose title tail equals the phrase."""
    m = re.match(r"\s*((?:o|w\s+sprawie|[–—-])\s+[^,;()\n]{3,150})", view[end:])
    if not m:
        return None
    phrase = fold(m[1]).lstrip("- ").strip()
    if len(phrase) < 12:
        return None
    table = ctx_titles(ctx)
    hits = table.get(phrase)
    # "ustawy o podatku dochodowym" also starts longer titles ("… od osób
    # fizycznych"): a short form used as a defined name, not a unique title.
    if hits and len(hits) == 1 and not longer_title(table, phrase):
        return Mention(end, end + m.end(), eli=hits[0], rule="title_only")
    return None


_TITLES = {}
_SORTED = {}


def longer_title(table, phrase):
    key = id(table)
    if key not in _SORTED:
        _SORTED.clear()
        _SORTED[key] = sorted(table)
    keys = _SORTED[key]
    i = bisect_left(keys, phrase + " ")
    return i < len(keys) and keys[i].startswith(phrase + " ")


def ctx_titles(ctx):
    key = id(ctx)
    if key not in _TITLES:
        table = defaultdict(list)
        for eli, (title, kind, _p, _s) in ctx.nodes.items():
            if kind == "Ustawa" and title:
                tail = title_tail(title)
                if tail:
                    table[tail].append(eli)
        _TITLES.clear()
        _TITLES[key] = table
    return _TITLES[key]


# ---------------------------------------------------------------- resolution


def candidates_in(index, kind, key):
    hits = index.keys.get((kind, key), [])
    return list(hits)


def lookup(index, kind, key, flags, glued=False):
    """Units for one address in a target act: (list of unit idx, extra flags)."""
    hits = candidates_in(index, kind, key)
    if hits:
        return hits, flags
    if "^" in key:
        flat = key.replace("^", "")
        hits = candidates_in(index, kind, flat)
        if hits:
            return hits, flags + ["superscript_suspect"]
    elif m := re.fullmatch(r"(\d{3,})([a-z]*)", key):
        # "art. 1793" in a text with flattened superscripts may be art. 179³
        digits, letters = m.groups()
        for cut in (1, 2):
            if digits[-cut] != "0":
                alt = digits[:-cut] + "^" + digits[-cut:] + letters
                hits = candidates_in(index, kind, alt)
                if hits:
                    return hits, flags + ["superscript_suspect"]
    o = order(key)
    if o:
        for rkind, lo, hi, i in index.ranges:
            if rkind == kind and lo and hi and lo <= o <= hi:
                return [i], flags + ["within_range_label"]
    if glued:
        for cut in (1, 2):
            if len(key) > cut:
                hits = candidates_in(index, kind, key[:-cut])
                if hits:
                    return hits, flags + ["footnote_suspect"]
    hits = index.quoted.get((kind, key), [])
    if hits:
        return hits, flags + ["target_in_quote"]
    return [], flags


def temporal(pe, ctx, target, internal):
    """Flags telling that the local target text may differ from the cited wording."""
    flags = []
    if internal:
        return flags
    tk = ctx.text_kind.get(target)
    src_kind = ctx.text_kind.get(pe.source_eli)
    cited_at = ctx.published(pe.source_eli) if src_kind == "O" else None
    if tk == "O" and ctx.amended_original.get(target):
        flags.append("target_original_amended")
        flags.append("target_version_differs")
    elif tk == "U":
        later = [d for d in ctx.amendments.get(target, []) if cited_at and d > cited_at]
        if later:
            flags.append("target_amended_after_citation")
            flags.append("target_version_differs")
    amending = pe.rule in ("amendment_instruction", "quoted_text")
    if amending and (tk == "U" or ctx.amended_original.get(target)):
        flags.append("target_version_differs")
    return sorted(set(flags))


def missing_reason(pe, ctx, index, kind, target, internal):
    if not index.kinds:
        return "target_unsplit"
    if kind not in index.kinds:
        return "unit_kind_mismatch"
    tk = ctx.text_kind.get(target)
    if pe.rule in ("amendment_instruction", "quoted_text") or pe.context.get("adds"):
        if pe.context.get("adds") and tk == "O":
            return "added_by_this_amendment"
        if tk == "O":
            return "possibly_added_later"
        return "not_in_consolidated_text"
    if internal:
        return "not_found_segmentation"
    if tk == "O" and ctx.amended_original.get(target):
        return "possibly_added_later"
    if tk == "U":
        return "not_in_consolidated_text"
    return "not_found_segmentation"


def confidence(rule, flags, status, act_conf=None):
    """Rule base (BASE), capped by how the act was identified, minus PENALTY per flag."""
    if status in ("act_unidentified", "unparsed") or rule in ("non_du", "unresolved"):
        return 0.0
    c = BASE.get(rule, 0.5)
    if act_conf is not None:
        c = min(c, act_conf)
    for f in flags:
        c -= PENALTY.get(f, 0)
    if status == "ambiguous":
        c -= 0.3
    if status == "range":
        c -= 0.05
    return round(max(0.0, min(1.0, c)), 3)


def grade(c):
    return next(g for limit, g in GRADES if c >= limit)


def resolve(pe, ctx, indexes, rows_of):
    """Turn a Pending into (link dict, [(eli, unit idx, role)]), or None to drop it."""
    m, rule, item = pe.mention, pe.rule, pe.item
    flags = list(pe.flags)
    status = reason = target = None
    cited_address = mapping = None
    act_conf = None
    if m is not None:
        flags += [f for f in m.flags if f not in flags]
        cited_address, mapping = m.cited_address, m.mapping
        if m.eli and rule not in ("non_du", "unresolved"):
            target = m.eli
            act_conf = BASE.get(m.rule)
    if rule in ("internal", "internal_explicit"):
        target = pe.source_eli
    internal = target == pe.source_eli and rule not in (
        "amendment_instruction",
        "quoted_text",
    )
    out = []
    if item is None:
        status = "unparsed"
        reason = "number_unreadable" if pe.basis == "text" else "hint_unparsed"
    elif rule == "non_du" or (m is not None and m.rule == "non_du"):
        status, reason = "act_not_local", "not_dz_u"
    elif m is not None and m.candidates and not m.eli:
        status, reason = "ambiguous", "several_acts"
        for e in m.candidates:
            if e in indexes:
                hits, _ = lookup(indexes[e], item["kind"], item["n"], [])
                out += [(e, i, "candidate") for i in hits]
        act_conf = BASE.get(m.rule)
    elif target is None:
        if item["kind"] == "par" and indexes[pe.source_eli].main_kind == "art":
            return None  # bare "§ 2" in an act divided into articles: inside an article
        reason = m.reason if m is not None and m.reason else "act_name_unresolved"
        status = "act_not_local" if reason == "address_unknown" else "act_unidentified"
        rule = "unresolved"
    elif target not in ctx.local:
        status, reason = "act_not_local", "not_in_release"
    elif target not in indexes:
        # In the release, but without extracted text (history scan awaiting OCR).
        status, reason = "act_not_local", "no_text_in_release"
    if status is None:
        index = indexes[target]
        kind = item["kind"]
        if kind == "par" and not internal_or_par(index, item):
            return None
        if any(
            k in item for k in ("ust", "pkt", "lit", "par", "zd", "akapit", "tiret")
        ):
            flags.append("finer_address")
        if item.get("to"):
            status, reason, members, extra = expand_range(index, kind, item)
            flags += extra
            out = [(target, i, role) for i, role in members]
            if not members:
                status = "act_only"
                if not index.kinds or kind not in index.kinds:
                    reason = missing_reason(pe, ctx, index, kind, target, internal)
                else:
                    reason = "range_not_found"
        else:
            hits, flags = lookup(index, kind, item["n"], flags, item.get("_glued"))
            if not hits:
                status = "act_only"
                reason = missing_reason(pe, ctx, index, kind, target, internal)
            elif len(hits) == 1:
                status = "resolved"
                out = [(target, hits[0], "resolved")]
                if rows_of(target, hits[0])[0] in index.suspect:
                    flags.append("superscript_suspect")
            else:
                status, reason = "ambiguous", "duplicate_label"
                flags.append("duplicate_label")
                out = [(target, i, "candidate") for i in hits]
        flags += [f for f in temporal(pe, ctx, target, internal) if f not in flags]
    flags = sorted(set(flags))
    conf = confidence(rule, flags, status, act_conf)
    return {
        "basis": pe.basis,
        "rule": rule,
        "target_eli": target,
        "cited_address": cited_address,
        "address_mapping": mapping,
        "status": status,
        "reason": reason,
        "confidence": conf,
        "grade": grade(conf),
        "flags": flags,
    }, out


def internal_or_par(index, item):
    """A bare '§ N' is a unit address only in acts divided into paragraphs."""
    return index.main_kind == "par" or not index.kinds


def flat_alternative(index, kind, key):
    """Existing label 'N^k' for a flattened 'Nk' (both range ends must convert)."""
    m = re.fullmatch(r"(\d{3,})([a-z]*)", key)
    if not m or index.keys.get((kind, key)):
        return None
    digits, letters = m.groups()
    for cut in (1, 2):
        alt = digits[:-cut] + "^" + digits[-cut:] + letters
        if digits[-cut] != "0" and index.keys.get((kind, alt)):
            return alt
    return None


def expand_range(index, kind, item):
    a, b = (flat_alternative(index, kind, item[k]) for k in ("n", "to"))
    if a and b and a.split("^")[0] == b.split("^")[0]:
        item = {**item, "n": a, "to": b}
        status, reason, members, extra = expand_range(index, kind, item)
        return status, reason, members, extra + ["superscript_suspect"]
    lo, hi = order(item["n"]), order(item["to"])
    if not lo or not hi or hi < lo:
        return "act_only", "range_not_found", [], []
    members = []
    seen = set()
    for (k, key), idxs in index.keys.items():
        if k != kind:
            continue
        o = order(key)
        if o and lo <= o <= hi:
            for i in idxs:
                if i not in seen:
                    seen.add(i)
                    members.append(i)
    for rkind, a, b, i in index.ranges:
        if rkind == kind and a and b and not (b < lo or a > hi) and i not in seen:
            seen.add(i)
            members.append(i)
    members.sort()
    ends = bool(index.keys.get((kind, item["n"]))) and bool(
        index.keys.get((kind, item["to"]))
    )
    extra = []
    reason = None if ends else "range_partial"
    if any(
        len(index.keys.get((kind, label_key_of(index, i)), [])) > 1 for i in members
    ):
        extra.append("duplicate_label")
    if len(members) > RANGE_LIMIT:
        members = members[:RANGE_LIMIT]
        reason = "range_truncated"
    roles = []
    for i in members:
        role = "member"
        if index.keys.get((kind, item["n"])) and i in index.keys[(kind, item["n"])]:
            role = "range_start"
        elif index.keys.get((kind, item["to"])) and i in index.keys[(kind, item["to"])]:
            role = "range_end"
        roles.append((i, role))
    return "range", reason, roles, extra


def label_key_of(index, i):
    k = label_key(index.units[i][2])
    return k[1] if k else None


# ---------------------------------------------------------------- metadata hints


def parse_hint(art):
    """ELI 'art. 44 ust. 6' / 'art. 6(1) par. 2' -> address items."""
    s = re.sub(r"(\d)\((\d+)\)", r"\1[\2]", art)
    s = re.sub(r"\bpar\.", "§", s)
    items = []
    for h in HEAD.finditer(s):
        kind = "par" if h["head"].startswith("§") else "art"
        if kind == "par" and items:
            continue  # "par." after an article is a sub-level, read by parse_items
        got, _ = parse_items(s, h.end(), kind)
        items += got
    return items


def hint_links(ctx, preambles):
    """Pending links from 'Podstawa prawna z art.' of local acts."""
    out = []
    for src, dst, art in ctx.hints:
        if src not in preambles:
            continue
        u, body = preambles[src]
        items = parse_hint(art)
        view = mask(body)
        if not items:
            pe = Pending()
            pe.basis, pe.source_eli, pe.unit = "metadata", src, u
            pe.start = pe.end = pe.cite_start = pe.cite_end = None
            pe.cited, pe.item, pe.rule, pe.flags, pe.context = (
                art,
                None,
                "eli_hint",
                [],
                {},
            )
            pe.mention = Mention(0, 0, eli=dst, rule="eli_hint")
            out.append(pe)
            continue
        for j, item in enumerate(items):
            pe = Pending()
            pe.basis, pe.source_eli, pe.unit = "metadata", src, u
            hit = re.search(
                rf"art\.\s*{re.escape(item['n'].split('^')[0])}(?![\d{LOWER}])", view
            )
            pe.start = hit.start() if hit else None
            pe.end = hit.end() if hit else None
            pe.cite_start, pe.cite_end = pe.start, pe.end
            pe.cited = art
            pe.item = item
            pe.rule = "eli_hint"
            pe.flags = ["list_item"] if len(items) > 1 else []
            pe.context = {}
            pe.mention = Mention(0, 0, eli=dst, rule="eli_hint")
            out.append(pe)
    return out


# ---------------------------------------------------------------- build


def identity_map(root):
    path = Path(root) / "identity.sqlite"
    if not path.exists():
        return {}
    with closing(ro(path)) as db:
        release = db.execute("SELECT value FROM meta WHERE key='release'").fetchone()[0]
        return dict(
            db.execute(
                """SELECT ur.fragment_id,ur.unit_id FROM unit_revisions ur
                JOIN release_revisions rr ON rr.revision_id=ur.revision_id AND rr.release=?""",
                (release,),
            )
        )


def address_json(item):
    if not item:
        return "{}"
    return json.dumps(
        {k: v for k, v in item.items() if k not in ("start", "end") and k[0] != "_"},
        ensure_ascii=False,
    )


def build(root, dest=None, only=None):
    """Build references.sqlite. ``only`` limits the text parser to some acts (tests)."""
    root = Path(root)
    dest = Path(dest or root / "references.sqlite")
    t0 = time.monotonic()
    ctx = Context(root)
    ident = identity_map(root)
    indexes, units_of, pending, preambles = {}, {}, [], {}
    with closing(ro(root / "units.sqlite")) as db:
        current, rows = None, []

        def flush():
            if current is None:
                return
            index, found = process_act(current, rows, ctx, ident)
            indexes[current] = index
            units_of[current] = [(r[0], r[1]) for r in rows]
            for i, r in enumerate(rows):
                if r[1] == "Początek":
                    preambles[current] = (i, r[4])
                    break
            if only is None or current in only:
                pending.extend(found)

        for r in db.execute(
            "SELECT id,label,seq,flags,body,eli FROM units ORDER BY eli,seq"
        ):
            if r[5] != current:
                flush()
                current, rows = r[5], []
            rows.append(tuple(r)[:5])
        flush()
    parsed = time.monotonic() - t0
    pending.extend(hint_links(ctx, preambles))

    def rows_of(eli, i):
        return units_of[eli][i]

    counts = Counter()
    with TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / dest.name
        with closing(sqlite3.connect(path)) as out:
            out.executescript(SCHEMA)
            link_id = 0
            for pe in pending:
                got = resolve(pe, ctx, indexes, rows_of)
                if got is None:
                    continue
                link, targets = got
                link_id += 1
                src_frag, src_label = units_of[pe.source_eli][pe.unit]
                tgt = [
                    (e, *units_of[e][i], indexes[e].units[i][1], role)
                    for e, i, role in targets
                ]
                single = tgt[0] if link["status"] == "resolved" else None
                row = {
                    **link,
                    "source_eli": pe.source_eli,
                    "source_unit_id": ident.get(src_frag),
                    "source_fragment": src_frag,
                    "source_label": src_label,
                    "start": pe.start,
                    "end": pe.end,
                    "cite_start": pe.cite_start,
                    "cite_end": pe.cite_end,
                    "cited": " ".join(pe.cited.split())[:CITED_LIMIT],
                    "kind": pe.item["kind"] if pe.item else None,
                    "address": address_json(pe.item),
                    "target_unit_id": single[3] if single else None,
                    "target_fragment": single[1] if single else None,
                    "target_label": single[2] if single else None,
                    "candidates": len(tgt),
                    "flags": json.dumps(sorted(set(link["flags"]))),
                    "source_text": ctx.text_kind.get(pe.source_eli),
                    "source_published": ctx.published(pe.source_eli),
                    "target_text": ctx.text_kind.get(link["target_eli"]),
                    "target_published": ctx.published(link["target_eli"]),
                }
                out.execute(
                    f"INSERT INTO links(id,{','.join(COLUMNS)}) VALUES (?{',?' * len(COLUMNS)})",
                    [link_id, *(row[c] for c in COLUMNS)],
                )
                out.executemany(
                    "INSERT INTO targets VALUES (?,?,?,?,?,?)",
                    [
                        (link_id, uid, frag, label, e, role)
                        for e, frag, label, uid, role in tgt
                    ],
                )
                counts[(row["basis"], row["status"])] += 1
            out.executescript(INDEXES)
            meta = {
                "scheme": SCHEME,
                "as_of": ctx.as_of,
                "release": root.name,
                "units_sha256": identity_meta(root).get("units_sha256"),
                "vocabulary": json.dumps(
                    {
                        "statuses": STATUSES,
                        "reasons": REASONS,
                        "flags": FLAGS,
                        "rules": RULES,
                    },
                    ensure_ascii=False,
                ),
                "parse_seconds": f"{parsed:.1f}",
            }
            out.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
            out.commit()
            summary = compute_summary(out)
            out.execute(
                "INSERT INTO meta VALUES ('summary',?)",
                (json.dumps(summary, ensure_ascii=False),),
            )
            out.commit()
            if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("references.sqlite integrity check failed")
        path.replace(dest)
    summary["seconds"] = round(time.monotonic() - t0, 1)
    return summary


def identity_meta(root):
    path = Path(root) / "identity.sqlite"
    if not path.exists():
        return {}
    with closing(ro(path)) as db:
        return dict(db.execute("SELECT key,value FROM meta"))


UNMATCHED = ("act_only", "act_not_local", "act_unidentified", "unparsed")


def compute_summary(db):
    def table(sql):
        return {
            " / ".join(str(x) for x in r[:-1]): r[-1]
            for r in db.execute(sql).fetchall()
        }

    total = db.execute("SELECT count(*) FROM links").fetchone()[0]
    flags = Counter()
    for (f,) in db.execute("SELECT flags FROM links"):
        flags.update(json.loads(f))
    return {
        "total": total,
        "by_basis": table("SELECT basis,count(*) FROM links GROUP BY 1 ORDER BY 1"),
        "by_status": table(
            "SELECT status,count(*) FROM links GROUP BY 1 ORDER BY 2 DESC"
        ),
        "by_basis_status": table(
            "SELECT basis,status,count(*) FROM links GROUP BY 1,2 ORDER BY 1,3 DESC"
        ),
        "by_grade": table("SELECT grade,count(*) FROM links GROUP BY 1 ORDER BY 1"),
        "by_rule": table("SELECT rule,count(*) FROM links GROUP BY 1 ORDER BY 2 DESC"),
        "unmatched_by_reason": table(
            "SELECT status,reason,count(*) FROM links WHERE status IN "
            f"({','.join(repr(s) for s in UNMATCHED)}) GROUP BY 1,2 ORDER BY 1,3 DESC"
        ),
        "matched_by_reason": table(
            "SELECT status,coalesce(reason,'-'),count(*) FROM links WHERE status NOT IN "
            f"({','.join(repr(s) for s in UNMATCHED)}) GROUP BY 1,2 ORDER BY 1,3 DESC"
        ),
        "flags": dict(flags.most_common()),
        "targets": db.execute("SELECT count(*) FROM targets").fetchone()[0],
        "source_units": db.execute(
            "SELECT count(DISTINCT source_fragment) FROM links"
        ).fetchone()[0],
        "target_units": db.execute(
            "SELECT count(DISTINCT fragment) FROM targets"
        ).fetchone()[0],
    }


# ---------------------------------------------------------------- reading


NOTE = (
    "Odesłania wyznaczono automatycznie z tekstu i metadanych ELI. Brak dopasowania "
    "oznacza ograniczenie lokalnych danych lub heurystyki (nie dopasowano lokalnie), "
    "a nie wadę przepisu. Lokalny tekst jednostki docelowej może być innym brzmieniem "
    "niż to, do którego odsyłał cytat."
)


def summary(root):
    path = Path(root) / "references.sqlite"
    if not path.exists():
        return {
            "available": False,
            "note": "Brak references.sqlite. Zbuduj: python -m tools.references RELEASE.",
        }
    with closing(ro(path)) as db:
        meta = dict(db.execute("SELECT key,value FROM meta"))
    return {
        "available": True,
        "as_of": meta.get("as_of"),
        **json.loads(meta["summary"]),
        "statuses": STATUSES,
        "note": NOTE,
    }


def decode(row, targets):
    out = dict(row)
    out["flags"] = json.loads(out["flags"])
    out["address"] = json.loads(out["address"])
    out["status_label"] = STATUSES.get(out["status"])
    out["reason_label"] = REASONS.get(out["reason"]) if out["reason"] else None
    out["rule_label"] = RULES.get(out["rule"])
    out["flag_labels"] = {f: FLAGS[f] for f in out["flags"] if f in FLAGS}
    out["targets"] = targets
    eli = out["target_eli"]
    out["target_url"] = (
        "https://eli.gov.pl/eli/" + eli + "/ogl"
        if eli and eli.startswith("DU/")
        else None
    )
    return out


def unit_links(
    db, unit_id, fragment, direction="both", limit=20, offset=0, status=None
):
    """Outgoing and incoming links of one unit, paginated; read-only."""
    if not 1 <= limit <= 200 or offset < 0:
        raise ValueError("Expected limit 1–200 and offset >= 0")
    if status is not None and status not in STATUSES:
        raise ValueError(f"Unknown status {status}")
    if direction not in ("both", "out", "in"):
        raise ValueError("direction: both, out or in")
    with closing(ro(db)) as conn:
        result = {}
        key, value = (
            ("source_unit_id", unit_id) if unit_id else ("source_fragment", fragment)
        )
        tkey = "unit_id" if unit_id else "fragment"

        def targets_of(ids):
            got = defaultdict(list)
            if not ids:
                return got
            marks = ",".join("?" * len(ids))
            for t in conn.execute(
                f"SELECT link,unit_id,fragment,label,eli,role FROM targets WHERE link IN ({marks}) ORDER BY rowid",
                ids,
            ):
                d = dict(t)
                got[d.pop("link")].append(d)
            return got

        filt = " AND status=?" if status else ""
        extra = [status] if status else []
        if direction in ("both", "out"):
            counts = dict(
                conn.execute(
                    f"SELECT status,count(*) FROM links WHERE {key}=? GROUP BY status",
                    (value,),
                )
            )
            rows = conn.execute(
                f"SELECT * FROM links WHERE {key}=?{filt} ORDER BY coalesce(start,-1),id LIMIT ? OFFSET ?",
                (value, *extra, limit, offset),
            ).fetchall()
            tg = targets_of([r["id"] for r in rows])
            result["outgoing"] = {
                "total": sum(counts.values()),
                "counts": counts,
                "offset": offset,
                "links": [decode(r, tg[r["id"]][:50]) for r in rows],
            }
        if direction in ("both", "in"):
            counts = dict(
                conn.execute(
                    f"""SELECT l.status,count(DISTINCT l.id) FROM targets t JOIN links l ON l.id=t.link
                    WHERE t.{tkey}=? GROUP BY l.status""",
                    (value,),
                )
            )
            rows = conn.execute(
                f"""SELECT l.*,t.role AS role FROM targets t JOIN links l ON l.id=t.link
                WHERE t.{tkey}=?{filt.replace("status", "l.status")}
                GROUP BY l.id ORDER BY l.confidence DESC,l.source_eli,l.start,l.id LIMIT ? OFFSET ?""",
                (value, *extra, limit, offset),
            ).fetchall()
            tg = targets_of([r["id"] for r in rows])
            result["incoming"] = {
                "total": sum(counts.values()),
                "counts": counts,
                "offset": offset,
                "links": [decode(r, tg[r["id"]][:50]) for r in rows],
            }
        meta = dict(
            conn.execute("SELECT key,value FROM meta WHERE key IN ('as_of','release')")
        )
    result.update(limit=limit, as_of=meta.get("as_of"), note=NOTE, statuses=STATUSES)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.release, args.out), indent=2, ensure_ascii=False))
