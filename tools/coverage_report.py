"""Measure identifiers and text coverage of a built release independently of download stats."""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path


def report(root, judgments=None, lists=None, judgments_root=None):
    """Full coverage of a release. lists is a folder of ELI annual lists (YYYY.json)
    for real denominators; default: the release's own cache/eli/list/DU, if present.
    judgments_root is the user's judgments module (N09); absent means not installed."""
    info = json.loads((root / "sync.json").read_bytes())
    db = root / "acts.sqlite"
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        counts = dict(conn.execute("SELECT kind,count(*) FROM acts GROUP BY kind"))
        if counts != info["by_kind"]:
            raise ValueError("Database does not match release counts")
        flags = Counter(
            flag
            for row in conn.execute("SELECT flags FROM acts")
            for flag in json.loads(row[0])
        )
        has_versions = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='versions'"
        ).fetchone()
        units_db = root / "units.sqlite"
        if has_versions:
            pages, tokens = conn.execute(
                "SELECT count(*),sum(tokens) FROM versions"
            ).fetchone()
            missing = [
                row[0]
                for row in conn.execute(
                    "SELECT eli FROM acts WHERE NOT EXISTS (SELECT 1 FROM versions WHERE versions.eli=acts.eli)"
                )
            ]
        else:
            # lite-1 (S02): acts.sqlite keeps only the acts table; the one copy of the
            # text is units.sqlite. Pages and tokens of the dropped copy are unknown.
            pages = tokens = None
            with_text = set()
            if units_db.exists():
                with closing(
                    sqlite3.connect(units_db.resolve().as_uri() + "?mode=ro", uri=True)
                ) as units:
                    with_text = {
                        r[0] for r in units.execute("SELECT DISTINCT eli FROM units")
                    }
            missing = [
                row[0]
                for row in conn.execute("SELECT eli FROM acts")
                if row[0] not in with_text
            ]
        out = {
            "as_of": info["as_of"],
            "scope": "DU • Ustawa / Rozporządzenie • obowiązujący / akt posiada tekst jednolity",
            "selected": info["selected"],
            "by_kind": counts,
            "with_indexed_pages": info["selected"] - len(missing),
            "without_pages": missing,
            "pages": pages,
            "tokens": tokens,
            "flags": flags,
            "note": "Obecność tekstu nie potwierdza jego kompletności ani obowiązywania.",
        }
    from tools.pipeline import scope_counts

    # N02: default scope and opt-in history counted apart; text kinds per scope.
    out["by_scope"] = scope_counts(root)
    if out["by_scope"]["history"]:
        out["scope"] += (
            " + historia (pozostałe statusy, wyszukiwanie tylko na życzenie)"
        )
    from tools.units import quality_summary

    units = root / "units.sqlite"
    quality = quality_summary(units) if units.exists() else None
    if quality:
        out["units_quality"] = quality
    from tools.notice_index import summary

    out["notices"] = summary(root)
    from tools.versions import summary as versions

    out["versions"] = versions(root)
    from tools.references import summary as references

    out["references"] = references(root)
    from tools.findings import summary as findings

    out["findings"] = findings(root)
    if judgments:
        from tools.search_judgments import check, progress

        folder = judgments / "fts"
        cat = judgments / "judgments.sqlite"
        check(cat, folder, False)
        summary = progress(list(folder.glob("*.sqlite")))
        with closing(
            sqlite3.connect(cat.resolve().as_uri() + "?mode=ro", uri=True)
        ) as conn:
            summary["catalog_records"] = conn.execute(
                "SELECT count(*) FROM documents"
            ).fetchone()[0]
        summary["note"] = "Rekordy dokumentów mogą się powtarzać w różnych źródłach."
        summary["all_cases_poland"] = ALL_CASES
        out["judgments"] = summary
    out["measures"] = measures(root, out, lists)
    out["judgments_module"] = judgments_coverage(judgments_root, bool(judgments))
    return out


# --------------------------------------------------------------- N10 measures
# Every measure says what was counted (filter), the numerator and, where a local list
# of all items exists, the denominator. Without a denominator: a count and a date
# range, never a percentage.
LISTS = Path("cache/eli/list/DU")
MISSING_SHOWN = 200
ALL_CASES = {
    "denominator": None,
    "note": "Liczba wszystkich spraw i orzeczeń w Polsce nie jest dostępna w danych "
    "lokalnych ani w źródłach. Pokrycie podajemy tylko wobec portalu lub zbioru źródła, "
    "nigdy wobec wszystkich spraw w Polsce.",
}
NOT_DEDUPLICATED = (
    "Nie obliczono. Liczby z różnych źródeł nie są sumowane jako unikalne orzeczenia: "
    "to samo orzeczenie może występować w kilku źródłach, a ta sama sygnatura w różnych "
    "sądach to różne sprawy."
)


def _pct(n, d):
    return round(100 * n / d, 2) if d else None


def measure(mid, label, filt, numerator, denominator, source, missing=None, **extra):
    out = {
        "id": mid,
        "label": label,
        "filter": filt,
        "numerator": numerator,
        "denominator": denominator,
        "percent": _pct(numerator, denominator) if denominator is not None else None,
        "denominator_source": source,
    }
    if denominator is None:
        out["unknown"] = "denominator"
    if missing is not None:
        out["missing"] = {"count": len(missing), "items": missing[:MISSING_SHOWN]}
    out.update(extra)
    return out


def _lists(root, lists):
    from tools.audit_acts import STATUSES
    from tools.audit_coverage import read_lists

    folder = Path(lists) if lists else root / LISTS
    if not folder.is_dir():
        return None
    acts, info = read_lists(folder)
    if not info["years_present"]:
        return None
    return {
        "acts": acts,
        "in_scope": {e for e, r in acts.items() if r.get("status") in STATUSES},
        "meta": {
            "source": "podany katalog list ELI" if lists else "listy ELI w wydaniu",
            "years": [info["years_present"][0], info["years_present"][-1]],
            "files": len(info["years_present"]),
            "missing_years": info["missing_years"],
            "incomplete_years": info["incomplete_years"],
            "bad_files": len(info["bad_files"]),
            "duplicate_eli": len(info["duplicate_eli"]),
            "latest_promulgation": max(
                (r.get("promulgation") or "" for r in acts.values()), default=None
            )
            or None,
        },
    }


def measures(root, full, lists=None):
    """Numerators and denominators for the acts of a release (N10)."""
    from tools.audit_coverage import eli_key
    from tools.pipeline import scope_rows

    rows = scope_rows(root)
    current = {e for e, r in rows.items() if r[0] == "current"}
    history = {e for e, r in rows.items() if r[0] == "history"}
    found = _lists(root, lists)
    scope = "DU · Ustawa, Rozporządzenie · status „obowiązujący” albo „akt posiada tekst jednolity”"
    items = []
    if found:
        listed, in_scope = found["acts"], found["in_scope"]
        src = f"{found['meta']['source']}, roczniki {found['meta']['years'][0]}–{found['meta']['years'][1]}"
        items.append(
            measure(
                "acts_default_scope",
                "Akty domyślnego zakresu w wydaniu",
                scope,
                len(in_scope & current),
                len(in_scope),
                src,
                sorted(in_scope - current - history, key=eli_key),
                outside_lists=len(current - in_scope),
                outside_lists_note="Akty w wydaniu, których te listy nie zaliczają do zakresu (np. zmiana statusu po budowie wydania).",
            )
        )
        by_type = {}
        for kind in ("Ustawa", "Rozporządzenie"):
            of = {e for e, r in listed.items() if r.get("type") == kind}
            by_type[kind] = {
                "numerator": len(of & (current | history)),
                "denominator": len(of),
            }
        items.append(
            measure(
                "acts_all_statuses",
                "Wszystkie ustawy i rozporządzenia z list ELI",
                "DU · Ustawa, Rozporządzenie · każdy status",
                len(set(listed) & (current | history)),
                len(listed),
                src,
                by_type=by_type,
                note="Mianownik obejmuje akty uchylone i historyczne. Domyślne wyszukiwanie obejmuje tylko zakres domyślny.",
            )
        )
        outside = set(listed) - in_scope
        items.append(
            measure(
                "history",
                "Historia: akty spoza domyślnego zakresu",
                "DU · Ustawa, Rozporządzenie · pozostałe statusy",
                len(outside & history),
                len(outside),
                src,
                note="Akty historyczne są wyszukiwane tylko na życzenie (find --history, przełącznik w przeglądarce).",
            )
        )
    else:
        items.append(
            measure(
                "acts_default_scope",
                "Akty domyślnego zakresu w wydaniu",
                scope,
                len(current),
                None,
                None,
                denominator_note="Brak lokalnych list ELI (cache/eli/list/DU albo --lists), więc nie ma mianownika.",
            )
        )
        items.append(
            measure(
                "history",
                "Historia: akty spoza domyślnego zakresu",
                "DU · pozostałe statusy",
                len(history),
                None,
                None,
                denominator_note="Brak lokalnych list ELI, więc nie ma mianownika.",
            )
        )
    flags = full["flags"]
    selected = full["selected"]
    items.append(
        measure(
            "acts_with_text",
            "Akty wydania z przeszukiwalnym tekstem",
            "akty wydania · co najmniej jedna strona tekstu",
            full["with_indexed_pages"],
            selected,
            "akty wydania (acts.sqlite)",
            sorted(full["without_pages"], key=eli_key),
        )
    )
    items.append(
        measure(
            "ocr",
            "Tekst z OCR bez ręcznej weryfikacji",
            "akty wydania · flaga ocr_unverified",
            flags.get("ocr_unverified", 0),
            selected,
            "akty wydania (acts.sqlite)",
            sparse_pages_acts=flags.get("sparse_page", 0),
            note="Akty z bardzo małą ilością tekstu na części stron (możliwe skany bez OCR) liczone osobno w sparse_pages_acts.",
        )
    )
    versions = full.get("versions") or {}
    items.append(
        measure(
            "uncertain_versions",
            "Niepewna wersja: lokalnie pierwotna publikacja aktu zmienianego",
            "akty wydania · flaga original_with_amendments",
            flags.get("original_with_amendments", 0),
            selected,
            "akty wydania (acts.sqlite)",
            by_category=versions.get("categories"),
            note="Kategoria wersji nigdy nie potwierdza aktualności. Daty obowiązywania jednostek są nieznane (null) w całym wydaniu.",
        )
    )
    units = root / "units.sqlite"
    if units.exists():
        with closing(
            sqlite3.connect(units.resolve().as_uri() + "?mode=ro", uri=True)
        ) as conn:
            total, dup, acts = conn.execute(
                "SELECT count(*), sum(instr(flags,'duplicate_label')>0),"
                " count(DISTINCT CASE WHEN instr(flags,'duplicate_label')>0 THEN eli END)"
                " FROM units"
            ).fetchone()
        items.append(
            measure(
                "duplicate_labels",
                "Jednostki z powtórzonym oznaczeniem w akcie",
                "jednostki wydania · flaga duplicate_label",
                dup or 0,
                total,
                "jednostki wydania (units.sqlite)",
                acts=acts,
                note="Powtórzony numer (np. dwa art. 38a) to osobne jednostki z osobnymi unit_id, nie duplikaty do usunięcia.",
            )
        )
    found_f = full.get("findings") or {}
    duplicates = {
        "eli_in_lists": found["meta"]["duplicate_eli"] if found else None,
        "findings": {
            "raw_occurrences": found_f.get("raw_occurrences"),
            "distinct": found_f.get("distinct_findings"),
        }
        if found_f.get("available")
        else None,
    }
    return {
        "as_of": full["as_of"],
        "lists": found["meta"] if found else None,
        "items": items,
        "duplicates": duplicates,
        "note": "Licznik i mianownik dotyczą tego samego filtra. Bez mianownika podajemy liczbę i zakres dat, bez procentu.",
    }


def judgments_coverage(target=None, shared=False):
    """The user's judgments module per source: local records, date range, the portal
    count from the source registry when known (never all cases in Poland), and no
    deduplicated total unless computed. Not installed: the install instruction."""
    from tools import user_judgments as uj

    if target is None:
        if shared:
            return {
                "installed": None,
                "module": "shared",
                "note": "Wspólny katalog orzeczeń (--judgments), opisany w polu judgments.",
                "all_cases_poland": ALL_CASES,
            }
        return {
            "installed": False,
            "hint": uj.HINT.format(root="<katalog orzeczeń>"),
            "all_cases_poland": ALL_CASES,
        }
    try:
        out_dir = uj.require(target)
    except uj.NotInstalled:
        return {
            "installed": False,
            "hint": uj.HINT.format(root="<katalog orzeczeń>"),
            "all_cases_poland": ALL_CASES,
        }
    except uj.Refused as e:
        return {"installed": False, "incomplete": True, "note": str(e)}
    from tools.judgment_sources import load_registry

    registry = load_registry()["sources"]
    with closing(uj.ro(out_dir / "meta.sqlite")) as db:
        rows = db.execute(
            "SELECT source, count(*), sum(date_status='ok'),"
            " min(CASE WHEN date_status='ok' THEN date END),"
            " max(CASE WHEN date_status='ok' THEN date END) FROM docs GROUP BY source"
        ).fetchall()
        kinds = {}
        for source, kind, n in db.execute(
            "SELECT source, kind_norm, count(*) FROM docs GROUP BY 1, 2"
        ):
            kinds.setdefault(source, {})[kind] = n
    sources = []
    for source, n, dated, lo, hi in rows:
        manifest = (
            json.loads((Path(target) / source / "manifest.json").read_text())
            if (Path(target) / source / "manifest.json").is_file()
            else {}
        )
        window = (manifest.get("window") or {}).get("years")
        cov = (registry.get(source) or {}).get("coverage") or {}
        portal = cov.get("records")
        if portal and window:
            why = "Lokalny zbiór ma filtr lat, a licznik portalu obejmuje całość."
            portal_pct = None
        else:
            why = None if portal else (cov.get("records_note") or "Nieznane.")
            portal_pct = _pct(n, portal) if portal else None
        sources.append(
            {
                "source": source,
                "title": (registry.get(source) or {}).get("title"),
                "filter": {"years": window},
                "records": n,
                "dated": dated or 0,
                "undated": n - (dated or 0),
                "date_range": [lo, hi],
                "kinds": kinds.get(source, {}),
                "portal": {
                    "denominator": portal,
                    "as_of": cov.get("as_of"),
                    "percent": portal_pct,
                    "note": why
                    or "Licznik portalu źródła z rejestru źródeł (judgment_sources.json), nie liczba wszystkich spraw.",
                },
            }
        )
    return {
        "installed": True,
        "sources": sources,
        "deduplicated": None,
        "deduplicated_note": NOT_DEDUPLICATED,
        "all_cases_poland": ALL_CASES,
        "note": "Liczby są podane osobno dla każdego źródła.",
    }


SECTIONS = (
    "acts",
    "quality",
    "notices",
    "versions",
    "references",
    "findings",
    "judgments",
    "measures",
)
LIMITS = [
    "Tekst lokalny to wybrany PDF (pierwotny O albo jednolity U) i jego ekstrakcja. Obecność tekstu nie potwierdza obowiązywania ani aktualnego brzmienia.",
    "Daty obowiązywania jednostek i rewizji są nieznane (null), chyba że źródło je podaje.",
    "Podział na jednostki jest heurystyczny (flaga tentative). OCR bez ręcznej weryfikacji.",
    "Kategoria wersji nigdy nie potwierdza aktualności tekstu.",
    "Znaleziska zaimportowano bez ponownej weryfikacji. Orzeczenia mogą się powtarzać między źródłami.",
]


def compact_measures(m):
    """Measures with at most 10 missing items each (section measures has them all)."""
    if not m:
        return m
    items = []
    for item in m["items"]:
        item = dict(item)
        if "missing" in item:
            item["missing"] = {
                **item["missing"],
                "items": item["missing"]["items"][:10],
            }
        items.append(item)
    return {**m, "items": items}


def summarize(full, sections=()):
    """Compact coverage (counts and limits); each named section adds its full block."""
    unknown = set(sections) - set(SECTIONS)
    if unknown:
        raise ValueError("Unknown coverage section")
    notices = full.get("notices") or {}
    versions = full.get("versions") or {}
    refs = full.get("references") or {}
    found = full.get("findings") or {}
    out = {
        "as_of": full["as_of"],
        "scope": full["scope"],
        "acts": {
            "selected": full["selected"],
            "by_kind": full["by_kind"],
            "with_indexed_pages": full["with_indexed_pages"],
            "without_pages": len(full["without_pages"]),
            "pages": full["pages"],
            "tokens": full["tokens"],
            "by_scope": full.get("by_scope"),
        },
        "quality": {
            "act_flags": full["flags"],
            "units_quality": full.get("units_quality"),
        },
        "notices": {
            k: notices.get(k)
            for k in ("available", "documents", "readable", "complete", "gaps")
        },
        "versions": {k: versions.get(k) for k in ("available", "total", "categories")},
        "references": {k: refs.get(k) for k in ("available", "total", "by_status")},
        "findings": {
            k: found.get(k)
            for k in (
                "available",
                "stale",
                "as_of",
                "distinct_findings",
                "raw_occurrences",
                "withdrawn",
            )
        },
        "judgments": full.get("judgments"),
        "judgments_module": full.get("judgments_module"),
        "measures": compact_measures(full.get("measures")),
        "limits": LIMITS,
        "note": full["note"],
    }
    if notices.get("dates"):
        out["notices"]["dates"] = notices["dates"]
    for name in sections:
        if name == "acts":
            out["acts"] = {
                k: full[k]
                for k in (
                    "selected",
                    "by_kind",
                    "with_indexed_pages",
                    "without_pages",
                    "pages",
                    "tokens",
                )
            }
        elif name == "quality":
            out["quality"] = {
                "act_flags": full["flags"],
                "units_quality": full.get("units_quality"),
            }
        else:
            out[name] = full.get(name)
    out["sections"] = list(sections)
    return out
