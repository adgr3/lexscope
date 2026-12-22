"""Per-act assessment of the actual version of amended originals (task B02).

The release indexes the original publication of each act. For acts that ELI
lists as amended, this module compares ELI's list of amending acts with the
list of changes that the newest consolidation notice says it incorporates.
The result is a category from VOCABULARY with evidence, a Polish explanation
and source links. No category asserts that a text is current: the strongest
claim is that no later amendment was found in local ELI metadata.

Inputs (read-only): relations.sqlite, notices.sqlite, cache/eli, sync.json.
Output: versions.sqlite in the release, built in a temporary file, checked
with PRAGMA quick_check and then moved into place.
"""

import argparse
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.chronology import NOTICE_ID, iso_date, notice_key

NOTICE_REL = "Inf. o tekście jednolitym"
CHANGE_REL = "Akty zmieniające"

VOCABULARY = {
    "no_notice": "Brak obwieszczenia o tekście jednolitym w ELI. Lokalnie dostępna jest tylko pierwotna publikacja, a akt był zmieniany. Aktualne brzmienie jest nieznane.",
    "later_amendments": "Obwieszczenie istnieje, ale ELI wymienia akty zmieniające ogłoszone po jego wydaniu. Tekst jednolity ich nie obejmuje.",
    "notice_matches_eli": "Wykaz zmian w obwieszczeniu zgadza się z aktami zmieniającymi w lokalnych metadanych ELI i nie znaleziono późniejszej zmiany. To nie jest gwarancja aktualności.",
    "notice_unverified": "Obwieszczenie istnieje, ale nie udało się go automatycznie porównać z ELI albo wykazy się różnią. Wymaga ręcznej kontroli.",
}
CATEGORIES = tuple(VOCABULARY)
REASONS = {
    "pdf_missing": "brak pliku PDF obwieszczenia",
    "pdf_empty": "PDF obwieszczenia bez warstwy tekstowej",
    "pdf_sparse": "część stron PDF ma mało tekstu (skan bez OCR)",
    "legacy_format": "dawny format Dziennika Ustaw (kilka aktów w jednym PDF), bez automatycznej analizy",
    "notice_not_found": "nie odnaleziono tekstu obwieszczenia na pierwszej stronie",
    "annex_not_found": "nie odnaleziono nagłówka „Załącznik do obwieszczenia”",
    "list_not_parsed": "nie odczytano wykazu uwzględnionych zmian",
    "list_unresolved": "część pozycji wykazu nie ma rozpoznawalnego adresu Dz.U.",
    "base_not_parsed": "adres tekstu bazowego nie wskazuje aktu ani obwieszczenia znanego ELI",
    "unlisted_amendments": "ELI wymienia zmiany sprzed obwieszczenia, których nie ma w jego wykazie",
    "undated_amendments": "część aktów zmieniających nie ma daty ogłoszenia w lokalnych metadanych",
    "notice_dates_incomplete": "niepełne daty obwieszczenia w metadanych ELI",
    "selection_conflict": "niepewny wybór najnowszego obwieszczenia",
    "listed_not_in_eli": "obwieszczenie wymienia zmiany, których ELI nie podaje dla tego aktu",
    "later_ruling": "ELI podaje orzeczenie TK ogłoszone po wydaniu obwieszczenia",
}
NOTES = {
    "pdf_sparse": "część stron PDF ma mało tekstu (zwykle grafika lub skan); nie wpływa na porównanie wykazów",
    "deferred_effect": "część uwzględnionych zmian wchodzi w życie według ELI po dacie wydania obwieszczenia",
    "listed_indirect": "wykaz obejmuje sprostowania lub zmiany aktów zmieniających, których ELI nie przypisuje temu aktowi",
    "exclusions": "obwieszczenie wylicza przepisy nieobjęte tekstem jednolitym",
    "repeal_scheduled": "ELI podaje przyszłą datę uchylenia lub wygaśnięcia",
    "repeal_date_passed": "ELI podaje minioną datę uchylenia lub wygaśnięcia, choć status to obowiązujący",
    "repeal_not_in_force": "ELI oznacza akt jako nieobowiązujący",
}
LEGACY_BEFORE = (
    "2012-01-01"  # Dz.U. without "Nr" since 2012; older PDFs hold whole issues.
)
SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE versions(
 eli TEXT PRIMARY KEY,category TEXT NOT NULL,reasons TEXT NOT NULL,explanation TEXT NOT NULL,
 notice TEXT,notice_published TEXT,notice_signed TEXT,notice_status TEXT,local_notice INTEGER,
 annex_page INTEGER,list_parsed INTEGER,listed INTEGER,exclusions INTEGER,
 amendments INTEGER,incorporated INTEGER,before_base INTEGER,unlisted INTEGER,later INTEGER,
 repeal TEXT,evidence TEXT NOT NULL,links TEXT NOT NULL);
CREATE INDEX by_category ON versions(category);
"""

MONTHS = "stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|września|października|listopada|grudnia"
ACT_DATE = re.compile(r"z\s+dnia\s+\d{1,2}\s+(?:" + MONTHS + r")\s+(\d{4})\s*r\.")
CITATION = re.compile(r"\(\s*Dz\.\s*U\.(?:\s*R\.\s*P\.)?([^()]*)\)")
CITE_TOKEN = re.compile(r"z\s+(\d{4})\s*r\.|Nr\.?\s*\d+|poz\.|(\d+)")
INCLUDES = re.compile(r"z\s+uwzględnieniem\s+zmian(?:y)?\s+wprowadzon(?:ych|ej)")
ANNEX = re.compile(r"Załącznik\s+do\s+obwieszczenia", re.IGNORECASE)
EXCLUDES = re.compile(r"Podany\s+w\s+załączniku[^.]{0,160}?nie\s+obejmuje")
CLAUSE = re.compile(
    r"oraz\s+zmian\s+wynikających\s+z\s+przepisów\s+ogłoszonych\s+przed\s+dniem\s+(\d{1,2}\s+(?:"
    + MONTHS
    + r")\s+\d{4})\s*r\."
)
SOFT_HYPHEN = re.compile(r"\u00ad\s*")
# Footnote naming a minister's portfolio; pdftotext may place it inside the list.
FOOTNOTE = re.compile(
    r"\n\s*(?:\d\)|[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,2}⁾)\s*\n?\s*[^\n]{0,200}?kieruje\s+działem.*?\(Dz\.\s*U\.[^()]*\)\.?",
    re.DOTALL,
)
INDIRECT = re.compile(
    r"o\s+sprostowaniu|zmiany\s+rozporządzenia\s+zmieniającego|zmieniające\s+rozporządzenie\s+zmieniające|zmianie\s+ustawy\s+zmieniającej"
)
STOP = re.compile(r"\n\s*2\.\s|Podany\s+w\s+załączniku|" + ANNEX.pattern)


def citation_ids(body, default_year):
    """DU identifiers in one '(Dz. U. ...)' parenthetical. Without an explicit
    'z RRRR r.' the year is the year of the cited act ('z dnia ... RRRR r.')."""
    year, positions, out = default_year, False, []
    for m in CITE_TOKEN.finditer(body):
        if m[1]:
            year, positions = m[1], False
        elif m[0] == "poz.":
            positions = True
        elif m[2] and positions and year:
            out.append(f"DU/{year}/{int(m[2])}")
    return out


def citations(text):
    """(raw item, ids) for each Dz.U. parenthetical, year taken from the
    nearest preceding act date in the same item."""
    out, start = [], 0
    for m in CITATION.finditer(text):
        before = text[start : m.start()]
        dates = ACT_DATE.findall(before)
        ids = citation_ids(m[1], dates[0] if dates else None)
        out.append((" ".join((before + m[0]).split())[-400:], ids))
        start = m.end()
    return out


def parse_notice(pages):
    """Heuristic reading of a modern consolidation notice.

    Returns: found (preamble located), base (ids of the text being consolidated),
    items (incorporated changes: raw text and ids), clause (date of the catch-all
    'zmian wynikających z przepisów ogłoszonych przed dniem'), exclusions (raw
    text and count), annex_page (1-based page with 'Załącznik do obwieszczenia')."""
    pages = [FOOTNOTE.sub("\n", SOFT_HYPHEN.sub("", p)) for p in pages]
    annex = next((i for i, p in enumerate(pages, 1) if ANNEX.search(p)), None)
    # The notice proper: everything before the annex heading (at most 10 pages).
    if annex and annex <= 10:
        last = pages[annex - 1]
        first = "\n".join([*pages[: annex - 1], last[: ANNEX.search(last).start()]])
    else:
        first = "\n".join(pages[:3])
    result = {
        "found": False,
        "base": [],
        "items": [],
        "clause": None,
        "exclusions": None,
        "annex_page": annex,
    }
    head = re.search(r"jednolit(?:y|ego)\s+tekst", first)
    inc = INCLUDES.search(first, head.end()) if head else None
    if not inc:
        return result
    result["found"] = True
    base = citations(first[head.end() : inc.start()])
    result["base"] = base[-1][1] if base else []
    stop = STOP.search(first, inc.end())
    end = stop.start() if stop else len(first)
    # The list sentence ends at the catch-all clause or at the first ")." .
    clause = CLAUSE.search(first, inc.end(), end)
    if clause:
        result["clause"] = " ".join(clause[1].split())
        end = clause.start()
    period = re.search(r"\)\s*\.(?=\s|$)", first[inc.end() : end])
    if period:
        end = inc.end() + period.start() + 1
    region = first[inc.end() : end]
    result["items"] = [{"text": t, "ids": ids} for t, ids in citations(region)]
    ex = EXCLUDES.search(first, inc.end())
    if ex:
        body = first[ex.start() :]
        # Each excluded provision is quoted after "który stanowi" / "które stanowią".
        quoted = re.findall(r"któr[ye]\s+stanow", body)
        result["exclusions"] = {
            "count": len(quoted) or 1,
            "text": " ".join(body.split())[:600],
        }
    return result


def eli_url(eli):
    """Public ELI page, only for identifiers of the form DU/year/position."""
    return (
        f"https://eli.gov.pl/eli/{eli}/ogl"
        if eli and NOTICE_ID.fullmatch(eli)
        else None
    )


def repeal_status(detail, as_of):
    """Repeal and expiry facts from the cached ELI detail record, kept apart
    from amendments. Values are raw ELI data; missing stays None."""
    detail = detail or {}
    refs = detail.get("references") or {}
    repeal = iso_date(detail.get("repealDate"))
    expiry = iso_date(detail.get("expirationDate"))
    by = [
        {"rel": rel, "id": r.get("id"), "date": r.get("date")}
        for rel in ("Akty uchylające", "Uchylenia wynikające z")
        for r in refs.get(rel, [])
    ]
    if detail.get("inForce") not in (None, "IN_FORCE"):
        state = "not_in_force"
    elif (repeal and repeal <= as_of) or (expiry and expiry <= as_of):
        state = "date_passed"
    elif repeal or expiry:
        state = "scheduled"
    else:
        state = None
    return {
        "state": state,
        "in_force": detail.get("inForce"),
        "status": detail.get("status"),
        "repeal_date": repeal,
        "expiration_date": expiry,
        "repealed_by": by,
        "comments": (detail.get("comments") or "").strip()[:300] or None,
    }


def assess(act, notice, parsed, nodes, as_of):
    """Category, reasons, notes and evidence for one amended original.

    act: eli, title, amendments [{id, effective}], other (ELI relation -> ids,
         including all notices), detail (cached ELI record or None).
    notice: None, or latest, published, signed, selection, status, pages.
    parsed: parse_notice() result or None. nodes: id -> {published, signed, title}.
    Classification of each ELI amending act, in order: listed in the notice,
    published after the notice was signed (later), published before the
    consolidated base text (before_base), no publication date (undated),
    otherwise unlisted. Dates only support the comparison of lists."""

    def pub(i):
        return iso_date((nodes.get(i) or {}).get("published"))

    amendments = [
        {
            "id": a["id"],
            "published": pub(a["id"]),
            "effective": iso_date(a.get("effective")),
            "title": (nodes.get(a["id"]) or {}).get("title"),
        }
        for a in act["amendments"]
    ]
    repeal = repeal_status(act.get("detail"), as_of)
    evidence = {
        "amendments": amendments,
        "repeal": repeal,
        "as_of": as_of,
        "rulings": act.get("other", {}).get("Orzeczenie TK", []),
    }
    reasons, notes = [], []
    if repeal["state"]:
        notes.append("repeal_" + repeal["state"])
    if not notice:
        return finish(act, "no_notice", reasons, notes, evidence, None, parsed)
    cutoff = notice.get("signed") or notice.get("published")
    status = notice.get("status")
    if status == "missing" or status is None:
        reasons.append("pdf_missing")
    elif status == "empty" or not notice.get("pages"):
        reasons.append("pdf_empty")
    elif status == "sparse":
        notes.append("pdf_sparse")
    year = NOTICE_ID.fullmatch(notice["notice"] or "")
    legacy = not year or year[1] < LEGACY_BEFORE
    if parsed is None or legacy:
        if legacy and parsed is not None:
            reasons.append("legacy_format")
        parsed = None
    elif not parsed["found"]:
        reasons.append("notice_not_found")
    if parsed:
        if not parsed["annex_page"]:
            reasons.append("annex_not_found")
        if not parsed["items"]:
            reasons.append("list_not_parsed")
        elif not all(i["ids"] for i in parsed["items"]):
            reasons.append("list_unresolved")
    if not notice.get("signed") or not notice.get("published"):
        reasons.append("notice_dates_incomplete")
    if set((notice.get("selection") or "").split(",")) & {
        "date_order_conflict",
        "year_mismatch",
        "unparsed_id",
    }:
        reasons.append("selection_conflict")
    listed = {i for item in (parsed or {}).get("items", []) for i in item["ids"]}
    base = (parsed or {}).get("base") or []
    # The base is the original or an earlier consolidated text known to ELI.
    # Dz.U. positions are assigned at publication, so (year, position) orders
    # publications exactly (tools.chronology): it decides "before the base".
    # Dates decide "after signing", with that order as fallback when undated.
    known_base = base == [act["eli"]] or (
        bool(base) and set(base) <= set(act.get("other", {}).get(NOTICE_REL, []))
    )
    if parsed and parsed["found"] and not known_base:
        reasons.append("base_not_parsed")
    base_key = max(notice_key(i) for i in base) if known_base else None
    for a in amendments:
        key = notice_key(a["id"])
        if a["published"]:
            later = bool(cutoff) and a["published"] > cutoff
        else:
            later = bool(key[0]) and key > notice_key(notice["notice"])
        if a["id"] in listed:
            a["class"] = "listed"
        elif later:
            a["class"] = "later"
        elif base_key and key[0] and key < base_key:
            a["class"] = "before_base"
        elif not a["published"]:
            a["class"] = "undated"
        else:
            a["class"] = "unlisted"
        if (
            a["class"] == "listed"
            and a["effective"]
            and cutoff
            and a["effective"] > cutoff
        ):
            a["deferred"] = True
    classes = Counter(a["class"] for a in amendments)
    if parsed:
        if classes["unlisted"]:
            reasons.append("unlisted_amendments")
        if classes["undated"]:
            reasons.append("undated_amendments")
        known = {a["id"] for a in amendments}
        for rel in ("Sprostowanie", "Orzeczenie TK"):
            known.update(act.get("other", {}).get(rel, []))
        extra = sorted(listed - known)
        # Errata and amendments of an amending act are cited in notices but are
        # not ELI amending acts of the original. Recognised by ELI title only.
        indirect = [
            i for i in extra if INDIRECT.search((nodes.get(i) or {}).get("title") or "")
        ]
        evidence["listed_not_in_eli"] = [i for i in extra if i not in indirect]
        evidence["listed_indirect"] = indirect
        if evidence["listed_not_in_eli"]:
            reasons.append("listed_not_in_eli")
        if indirect:
            notes.append("listed_indirect")
        if any(a.get("deferred") for a in amendments):
            notes.append("deferred_effect")
        if parsed.get("exclusions"):
            notes.append("exclusions")
    later_rulings = [
        r for r in evidence["rulings"] if pub(r) and cutoff and pub(r) > cutoff
    ]
    if later_rulings:
        reasons.append("later_ruling")
        evidence["later_rulings"] = later_rulings
    category = (
        "later_amendments"
        if classes["later"]
        else "notice_unverified"
        if reasons
        else "notice_matches_eli"
    )
    return finish(act, category, reasons, notes, evidence, notice, parsed)


def dz(eli):
    m = NOTICE_ID.fullmatch(eli or "")
    return f"Dz.U. {m[1]} poz. {m[2]}" if m else str(eli)


def upper(text):
    return text[:1].upper() + text[1:]


def listing(rows, limit=3):
    out = ", ".join(
        dz(a["id"]) + (f" (ogł. {a['published']})" if a.get("published") else "")
        for a in rows[:limit]
    )
    return out + (f" i {len(rows) - limit} innych" if len(rows) > limit else "")


def explain(act, category, reasons, notes, evidence, notice, parsed):
    """Short Polish explanation generated only from the evidence."""
    amendments = evidence["amendments"]
    newest = max(amendments, key=lambda a: a["published"] or "", default=None)
    parts = [f"Lokalny tekst to pierwotna publikacja ({dz(act['eli'])})."]
    if category == "no_notice":
        parts.append(
            f"ELI wymienia aktów zmieniających: {len(amendments)}"
            + (f", najnowszy {listing([newest], 1)}." if newest else ".")
            + " ELI nie wskazuje obwieszczenia o tekście jednolitym. Aktualne brzmienie nie jest dostępne lokalnie, sprawdź je w źródle."
        )
    else:
        by = {}
        for a in amendments:
            by.setdefault(a["class"], []).append(a)
        parts.append(
            f"Najnowsze obwieszczenie {dz(notice['notice'])}: data wydania {notice.get('signed') or 'nieznana'}, ogłoszenie {notice.get('published') or 'nieznane'}."
        )
        if parsed:
            parts.append(
                f"Wykaz uwzględnionych zmian: pozycji {len(parsed['items'])}"
                + (
                    f", tekst bazowy {', '.join(dz(i) for i in parsed['base'])}."
                    if parsed["base"]
                    else "."
                )
            )
        if category == "later_amendments":
            parts.append(
                "Po wydaniu obwieszczenia ELI wymienia aktów zmieniających: "
                f"{len(by['later'])} ({listing(by['later'])}). Tekst jednolity ich nie obejmuje."
            )
        elif category == "notice_matches_eli":
            parts.append(
                f"Wszystkie akty zmieniające z ELI ogłoszone po tekście bazowym ({len(by.get('listed', []))}) są w wykazie,"
                f" a ELI nie wymienia zmian ogłoszonych później (metadane z {evidence['as_of']})."
                " Nie jest to gwarancja aktualności."
            )
        unlisted = by.get("unlisted", []) + by.get("undated", [])
        if unlisted:
            parts.append(
                ("Poza wykazem obwieszczenia" if parsed else "Bez odczytanego wykazu")
                + f", nie później niż obwieszczenie lub bez daty: {listing(unlisted)}."
            )
        if evidence.get("listed_not_in_eli"):
            parts.append(
                "W wykazie, ale bez powiązania w ELI: "
                + ", ".join(dz(i) for i in evidence["listed_not_in_eli"])
                + "."
            )
        if reasons:
            parts.append(
                "Nie potwierdzono automatycznie: "
                + "; ".join(REASONS[r] for r in reasons)
                + "."
            )
        if parsed and parsed.get("exclusions"):
            parts.append(
                f"Tekst jednolity nie obejmuje części przepisów (pozycji: {parsed['exclusions']['count']}), zwykle przejściowych i końcowych."
            )
        if "deferred_effect" in notes:
            parts.append(upper(NOTES["deferred_effect"]) + ".")
    r = evidence["repeal"]
    if r["state"]:
        dates = ", ".join(
            f"{k} {v}"
            for k, v in (
                ("uchylenie", r["repeal_date"]),
                ("wygaśnięcie", r["expiration_date"]),
            )
            if v
        )
        parts.append(
            upper(NOTES["repeal_" + r["state"]]) + (f": {dates}." if dates else ".")
        )
    return " ".join(parts)


def finish(act, category, reasons, notes, evidence, notice, parsed):
    if parsed:
        evidence.update(
            base=parsed["base"],
            items=parsed["items"],
            clause=parsed["clause"],
            exclusions=parsed["exclusions"],
            annex_page=parsed["annex_page"],
        )
    for a in evidence["amendments"]:
        a.setdefault("class", None)
        a["url"] = eli_url(a["id"])
    evidence["reasons"] = reasons
    evidence["notes"] = notes
    links = [{"label": "Akt w ELI", "url": eli_url(act["eli"])}]
    if notice:
        links.append({"label": "Obwieszczenie w ELI", "url": eli_url(notice["notice"])})
    classes = Counter(a["class"] for a in evidence["amendments"])
    return {
        "eli": act["eli"],
        "category": category,
        "reasons": reasons,
        "notes": notes,
        "explanation": explain(act, category, reasons, notes, evidence, notice, parsed),
        "notice": notice and notice["notice"],
        "notice_published": notice and notice.get("published"),
        "notice_signed": notice and notice.get("signed"),
        "notice_status": notice and notice.get("status"),
        "local_notice": bool(
            notice
            and notice.get("pages")
            and notice.get("status") in ("text", "sparse")
        ),
        "annex_page": parsed and parsed["annex_page"],
        "list_parsed": bool(parsed and parsed["items"]) if notice else None,
        "listed": len(parsed["items"]) if parsed else None,
        "exclusions": (parsed["exclusions"] or {}).get("count", 0) if parsed else None,
        "amendments": len(evidence["amendments"]),
        "incorporated": classes["listed"],
        "before_base": classes["before_base"],
        "unlisted": classes["unlisted"] + classes["undated"],
        "later": classes["later"],
        "repeal": evidence["repeal"]["state"],
        "evidence": evidence,
        "links": links,
    }


COLUMNS = [
    "eli",
    "category",
    "reasons",
    "explanation",
    "notice",
    "notice_published",
    "notice_signed",
    "notice_status",
    "local_notice",
    "annex_page",
    "list_parsed",
    "listed",
    "exclusions",
    "amendments",
    "incorporated",
    "before_base",
    "unlisted",
    "later",
    "repeal",
    "evidence",
    "links",
]


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def collect(root):
    """Yield assessments for every amended original in a release."""
    as_of = json.loads((root / "sync.json").read_bytes())["as_of"]
    with closing(ro(root / "relations.sqlite")) as rel:
        nodes = {
            r["eli"]: {
                "published": r["published"],
                "signed": r["signed"],
                "title": r["title"],
            }
            for r in rel.execute("SELECT eli,published,signed,title FROM nodes")
        }
        edges = {}
        for r in rel.execute(
            "SELECT e.src,e.rel,e.dst,e.event_date FROM edges e JOIN coverage c ON c.eli=e.src"
            " WHERE c.original_with_amendments=1 ORDER BY e.src,e.rel,e.ordinal"
        ):
            edges.setdefault(r["src"], []).append(r)
        acts = list(
            rel.execute(
                "SELECT c.*,n.title FROM coverage c JOIN nodes n USING(eli) WHERE original_with_amendments=1 ORDER BY eli"
            )
        )
    notices = root / "notices.sqlite"
    db = ro(notices) if notices.exists() else None
    try:
        for c in acts:
            eli = c["eli"]
            other, amendments = {}, []
            for e in edges.get(eli, []):
                if e["rel"] == CHANGE_REL:
                    amendments.append({"id": e["dst"], "effective": e["event_date"]})
                else:
                    other.setdefault(e["rel"], []).append(e["dst"])
            path = root / "cache/eli/act" / (eli + ".json")
            detail = json.loads(path.read_bytes()) if path.is_file() else None
            act = {
                "eli": eli,
                "title": c["title"],
                "amendments": amendments,
                "other": other,
                "detail": detail,
            }
            notice = parsed = None
            if c["latest_notice"]:
                row = (
                    db
                    and db.execute(
                        "SELECT * FROM notices WHERE eli=?", (eli,)
                    ).fetchone()
                )
                notice = {
                    "notice": c["latest_notice"],
                    "published": c["notice_published"],
                    "signed": c["notice_signed"],
                    "selection": c["notice_selection"],
                    "status": row["status"] if row else None,
                    "pages": row["pages"] if row else 0,
                }
                if row and row["notice"] != c["latest_notice"]:
                    raise ValueError(
                        f"Notice index inconsistent with relations for {eli}"
                    )
                if row and row["pages"]:
                    pages = [
                        p
                        for (p,) in db.execute(
                            "SELECT body FROM pages WHERE eli=? ORDER BY page", (eli,)
                        )
                    ]
                    parsed = parse_notice(pages)
            yield assess(act, notice, parsed, nodes, as_of)
    finally:
        if db:
            db.close()


def build(root, dest=None):
    root = Path(root)
    dest = Path(dest or root / "versions.sqlite")
    counts = Counter()
    with TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / dest.name
        with closing(sqlite3.connect(path)) as db:
            db.executescript(SCHEMA)
            for rec in collect(root):
                counts[rec["category"]] += 1
                db.execute(
                    f"INSERT INTO versions VALUES ({','.join('?' * len(COLUMNS))})",
                    [
                        json.dumps(rec[k], ensure_ascii=False)
                        if k in ("reasons", "evidence", "links")
                        else rec[k]
                        for k in COLUMNS
                    ],
                )
            as_of = json.loads((root / "sync.json").read_bytes())["as_of"]
            db.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [
                    ("as_of", as_of),
                    ("vocabulary", json.dumps(VOCABULARY, ensure_ascii=False)),
                ],
            )
            db.commit()
            # No amended original is valid for a small history release (N02); the
            # pipeline's verify step compares the row count with acts.jsonl flags.
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("versions.sqlite integrity check failed")
        path.replace(dest)
    return dict(counts)


def decode(row):
    out = dict(row)
    for k in ("reasons", "evidence", "links"):
        out[k] = json.loads(out[k])
    out["notes"] = out["evidence"]["notes"]
    out["local_notice"] = bool(out["local_notice"])
    if out["list_parsed"] is not None:
        out["list_parsed"] = bool(out["list_parsed"])
    out["label"] = VOCABULARY[out["category"]]
    return out


def version(db, eli):
    """Assessment of one act, or None when the act is not an amended original."""
    with closing(ro(db)) as conn:
        row = conn.execute("SELECT * FROM versions WHERE eli=?", (eli,)).fetchone()
    return decode(row) if row else None


def summary(root):
    """Counts per category, reasons and parse rates for coverage reports."""
    path = Path(root) / "versions.sqlite"
    if not path.exists():
        return {
            "available": False,
            "note": "Brak versions.sqlite. Zbuduj: python -m tools.versions RELEASE.",
        }
    with closing(ro(path)) as db:
        categories = dict(
            db.execute("SELECT category,count(*) FROM versions GROUP BY category")
        )
        reasons, notes = Counter(), Counter()
        for r, e in db.execute("SELECT reasons,evidence FROM versions"):
            reasons.update(json.loads(r))
            notes.update(json.loads(e)["notes"])
        parse = dict(
            zip(
                (
                    "notices",
                    "readable",
                    "annex_found",
                    "list_parsed",
                    "exclusions_found",
                ),
                db.execute(
                    "SELECT count(notice),sum(notice_status IN ('text','sparse')),count(annex_page),"
                    "sum(list_parsed),sum(exclusions>0) FROM versions"
                ).fetchone(),
            )
        )
        repeal = dict(
            db.execute(
                "SELECT repeal,count(*) FROM versions WHERE repeal IS NOT NULL GROUP BY repeal"
            )
        )
        as_of = db.execute("SELECT value FROM meta WHERE key='as_of'").fetchone()[0]
    return {
        "available": True,
        "as_of": as_of,
        "total": sum(categories.values()),
        "categories": {k: categories.get(k, 0) for k in CATEGORIES},
        "vocabulary": VOCABULARY,
        "reasons": dict(reasons.most_common()),
        "notes": dict(notes.most_common()),
        "parse": parse,
        "repeal": repeal,
        "note": "Żadna kategoria nie potwierdza aktualności. Najmocniejsze stwierdzenie: brak późniejszej zmiany w lokalnych metadanych ELI.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.release, args.out), indent=2))
