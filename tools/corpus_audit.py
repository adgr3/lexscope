"""Automatic quality audit of a whole release: extraction errors apart from possible
legislative defects (Q04, QUALITY.md).

python -m tools.corpus_audit RELEASE --out NEW_DIR [--sample 25]

Read-only: SQLite in mode=ro, texts read, nothing in the release is written. The output
directory must not exist. Writes report.json, summary.md and one TSV per category.

Extraction errors are properties of our copy: the text layer, OCR, encoding or the
segmentation (tools.quality, tools.quality_report). Legislative candidates are places
where a clean text itself looks inconsistent: an internal reference to a provision the
act does not contain, a regulation whose statutory basis is missing from the current
consolidated statute or was repealed, a repeated article number. They are counted only
in acts without any extraction flag, because a damaged text produces the same symptoms.
Every legislative item is a candidate for a lawyer to check, never a finding: a missing
designator may be a provision added by a later amendment, a repeal may be intended, and
a consolidated text may lag behind.
"""

import argparse
import json
import re
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from tools.quality_report import (
    act_units,
    concat_check,
    extraction,
    read_manifest,
    ro,
    summarize,
)

IN_FORCE = ("obowiązujący", "akt posiada tekst jednolity")
REPEALED = (
    "uchylony",
    "uznany za uchylony",
    "wygaśnięcie aktu",
    "uchylony wykazem",
    "nieobowiązujący - uchylona podstawa prawna",
)
# Act-level extraction flags (texts/manifest.jsonl and tools.quality.text_flags).
DIRTY_MANIFEST = {"sparse_page", "encoding", "ocr_unverified", "no_unit_marker"}
DIRTY_TEXT = {"font_mojibake", "garbled_text"}
# Unit flags that point at our segmentation or text layer, not at the act.
DIRTY_UNIT = {"suspected_superscript", "font_mojibake", "garbled_text", "no_heading"}
# Reference reasons that are extraction or parsing limits wherever they occur.
EXTRACTION_REASONS = {"number_unreadable", "target_unsplit"}
UNIT_LABEL = re.compile(r"(Art\.|§) \d+[a-z]*$")
AMENDING = re.compile(r"\bo zmianie\b|zmieniając|nowelizując", re.IGNORECASE)
# Gate only: a lower noise share than tools.quality.NOISE_LIMIT. Old scans with an
# embedded OCR layer stay under the limit and still break references and numbering.
NOISY = 0.03
SNIPPET = 160
# Measured on random samples of the 16.12 candidate (STATUS.md, Q04): the first two
# classes held about half real inconsistencies, the low-precision ones almost none.
CLASSES = {
    "basis_provision_missing_in_statute": "candidate",
    "basis_in_repealed_statute": "candidate",
    "reference_to_repealed_act": "low_precision",
    "repeated_unit_number": "low_precision",
    "internal_reference_to_missing_unit": "low_precision",
}
# Parser limits recognised from the text right after a citation: a footnote number
# glued to the cited number ("art. 32" + footnote "20)" reads as "art. 3220)"), or a
# citation that belongs to another act named after it.
OTHER_ACT = re.compile(
    r"^\S*\s*(?:\S+\s+){0,3}?(ustawy (?:zmienianej|uchylanej|wymienionej)|"
    r"kodeksu|rozporządzenia|dyrektywy|konwencji|umowy|porozumienia|ustawy [A-ZŁŚŻ]|"
    r"[a-z]\.[a-z]\.[a-z]\.)"
)


def acts_meta(root):
    out = {}
    with closing(ro(root / "acts.sqlite")) as db:
        for eli, kind, title, meta in db.execute(
            "SELECT eli, kind, title, metadata FROM acts"
        ):
            m = json.loads(meta or "{}")
            out[eli] = {
                "kind": kind,
                "title": title,
                "status": m.get("status"),
                "scope": m.get("scope") or "current",
                "text_kind": m.get("text_kind"),
                "amending": bool(AMENDING.search(title or "")),
            }
    return out


def dirty_acts(root, records, units):
    """{eli: sorted reasons} for acts whose text or segmentation carries a flag."""
    from tools.quality import noise_ratio, readable, text_flags

    dirty = defaultdict(set)
    for r in records:
        for flag in set(r["flags"]) & DIRTY_MANIFEST:
            dirty[r["eli"]].add("manifest:" + flag)
        if r.get("file"):
            text = (root / "texts" / r["file"]).read_text(encoding="utf-8")
            flags = set(text_flags(text)) & DIRTY_TEXT
            for flag in flags:
                dirty[r["eli"]].add("text:" + flag)
            if not flags and noise_ratio(readable(text)) >= NOISY:
                dirty[r["eli"]].add("text:noisy")
        else:
            dirty[r["eli"]].add("manifest:no_text")
    for eli, rows in units.items():
        for _, label, flags in rows:
            for flag in set(flags) & DIRTY_UNIT:
                dirty[eli].add("unit:" + flag)
            if label == "Bez podziału":
                dirty[eli].add("unit:unsplit")
    return {e: sorted(v) for e, v in dirty.items()}


def references(root):
    path = root / "references.sqlite"
    if not path.is_file():
        return []
    with closing(ro(path)) as db:
        return db.execute(
            "SELECT rule, status, reason, source_eli, source_label, cited, target_eli,"
            " target_label, cited_address, source_fragment, start, end FROM links"
        ).fetchall()


def snippets(root):
    """fragment, start, end -> text around a citation, from units.sqlite."""
    db = ro(root / "units.sqlite")

    def get(fragment, start, end):
        if fragment is None or start is None:
            return ""
        row = db.execute("SELECT body FROM units WHERE id=?", (fragment,)).fetchone()
        if not row:
            return ""
        body = row[0]
        return " ".join(body[max(0, start - SNIPPET) : (end or start) + 60].split())

    return get


def parser_limit(row):
    """Why an internal citation is our misreading, from its context; or None."""
    context, cited = row.get("context") or "", row.get("cited") or ""
    at = context.rfind(cited) if cited else -1
    if at < 0:
        return None
    after = context[at + len(cited) :]
    if re.match(r"\)", after) and re.search(r"\d{3,}$", cited):
        return "footnote_number_glued"
    if OTHER_ACT.match(after):
        return "citation_of_other_act"
    return None


def legislative(meta, dirty, units, links, snippet=None):
    """Candidate lists per category (see module docstring).

    Only clean acts count. Internal references, repeated numbers and references to
    repealed acts count only in acts in force in the default scope that do not amend
    other acts: an amending act cites the amended act's articles as if they were its
    own, and repealed historical texts were never maintained."""
    cats = defaultdict(list)
    snippet = snippet or (lambda *a: "")

    def clean(eli):
        return eli in meta and eli not in dirty

    def live(eli):
        m = meta.get(eli)
        return (
            clean(eli)
            and m["status"] in IN_FORCE
            and m["scope"] == "current"
            and not m["amending"]
        )

    for rule, status, reason, src, label, cited, tgt, _, address, *pos in links:
        m = meta.get(src, {})
        row = {
            "source_eli": src,
            "source_label": label,
            "cited": cited,
            "target_eli": tgt,
            "address": address,
            "source_status": m.get("status"),
            "scope": m.get("scope"),
        }
        if pos:
            row["_pos"] = tuple(pos)
        if (
            rule in ("internal", "internal_explicit")
            and reason == "not_found_segmentation"
            and live(src)
        ):
            cats["internal_reference_to_missing_unit"].append(row)
        elif (
            rule == "basis_statute"
            and reason == "not_in_consolidated_text"
            and m.get("status") in IN_FORCE
            and clean(src)
            and clean(tgt)
            and not m.get("amending")
        ):
            cats["basis_provision_missing_in_statute"].append(row)
        elif (
            rule == "basis_statute"
            and tgt in meta
            and meta[tgt]["status"] in REPEALED
            and m.get("status") in IN_FORCE
            and clean(src)
        ):
            cats["basis_in_repealed_statute"].append(
                {**row, "target_status": meta[tgt]["status"]}
            )
        elif (
            rule not in ("amendment_instruction", "quoted_text", "basis_statute")
            and status in ("resolved", "act_only", "range")
            and tgt in meta
            and tgt != src
            and meta[tgt]["status"] in REPEALED
            and live(src)
        ):
            cats["reference_to_repealed_act"].append(
                {**row, "target_status": meta[tgt]["status"]}
            )
    for rows in cats.values():
        for row in rows:
            if "_pos" in row:
                row["context"] = snippet(*row.pop("_pos"))
    kept, parser = [], Counter()
    for row in cats.pop("internal_reference_to_missing_unit", []):
        reason = parser_limit(row)
        if reason:
            parser[reason] += 1
        else:
            kept.append(row)
    if kept:
        cats["internal_reference_to_missing_unit"] = kept
    cats["_parser"] = [{"reason": k, "items": v} for k, v in parser.items()]
    for eli, rows in units.items():
        if not live(eli):
            continue
        counts = Counter(label for _, label, _ in rows if UNIT_LABEL.match(label))
        for label, n in sorted(counts.items()):
            if n > 1:
                cats["repeated_unit_number"].append(
                    {
                        "source_eli": eli,
                        "source_label": label,
                        "occurrences": n,
                        "kind": meta[eli]["kind"],
                        "source_status": meta[eli]["status"],
                        "scope": meta[eli]["scope"],
                    }
                )
    return cats


def extraction_references(dirty, links):
    out = Counter()
    for rule, status, reason, src, *_ in links:
        if reason in EXTRACTION_REASONS:
            out[reason] += 1
        elif reason == "not_found_segmentation" and src in dirty:
            out["not_found_segmentation_in_flagged_act"] += 1
        elif reason == "not_found_segmentation":
            out["not_found_segmentation_in_clean_act"] += 1
    return dict(out.most_common())


def audit(root, sample=25):
    root = Path(root)
    records = read_manifest(root)
    by_eli = {r["eli"]: r for r in records}
    texts = [r for r in records if r.get("file")]
    counts, lists, ocr = extraction(root, texts)
    units = act_units(root / "units.sqlite")
    meta = acts_meta(root)
    dirty = dirty_acts(root, records, units)
    links = references(root)
    cats = legislative(meta, dirty, units, links, snippets(root))
    parser = {r["reason"]: r["items"] for r in cats.pop("_parser", [])}
    reasons = Counter(r for v in dirty.values() for r in v)
    seg = summarize(units, root, by_eli)
    seg.pop("unsplit_acts")
    report = {
        "tool": "tools.corpus_audit",
        "release": root.name,
        "acts": len(meta),
        "acts_with_text": len(texts),
        "units": sum(len(v) for v in units.values()),
        "extraction": {
            "acts_flagged": len(dirty),
            "acts_clean": len(meta) - len(dirty),
            "act_flag_counts": dict(reasons.most_common()),
            "text_checks": counts,
            "segmentation": seg,
            "concatenation": concat_check(root / "units.sqlite", texts),
            "ocr": {
                "acts": len(ocr),
                "noise_over_0_08": sum(o["noise"] >= 0.08 for o in ocr),
            },
            "references": extraction_references(dirty, links),
            "internal_citations_misread": parser,
        },
        "legislative_candidates": {},
        "notes": [
            "Legislative items are candidates for review by a lawyer, not findings.",
            "They are counted only in acts without any extraction flag.",
            "A missing designator may be a provision added by a later amendment.",
            "References to repealed acts are often intended (transitional rules).",
            (
                "low_precision: repeated numbers are mostly [old] and <future> wording"
                " markers, annex paragraphs and several acts in one PDF; unresolved"
                " internal citations are mostly lists and anaphora citing another act."
            ),
            "Statuses come from ELI metadata at the release date.",
        ],
    }
    for name, rows in sorted(cats.items()):
        by_act = Counter(r["source_eli"] for r in rows)
        by_scope = Counter(r.get("scope") for r in rows)
        report["legislative_candidates"][name] = {
            "class": CLASSES.get(name, "low_precision"),
            "items": len(rows),
            "acts": len(by_act),
            "by_scope": dict(by_scope),
            "top_acts": [
                {"eli": e, "items": n, "title": meta[e]["title"][:160]}
                for e, n in by_act.most_common(10)
            ],
            "sample": rows[:sample],
        }
    report["_lists"] = {k: v[:200] for k, v in lists.items()}
    return report, cats, dirty


def summary_md(report):
    ext, leg = report["extraction"], report["legislative_candidates"]
    out = [
        f"# Audyt korpusu · {report['release']}",
        "",
        (
            f"Akty {report['acts']}, z tekstem {report['acts_with_text']}, jednostki "
            f"{report['units']}. Akty z flagą ekstrakcji {ext['acts_flagged']}, czyste "
            f"{ext['acts_clean']}."
        ),
        "",
        "## Błędy ekstrakcji",
        "",
        "| Flaga | Akty |",
        "|---|---:|",
        *[f"| {k} | {v} |" for k, v in ext["act_flag_counts"].items()],
        "",
        (
            f"Bez podziału: {ext['segmentation']['unsplit']}. Sklejenie jednostek zgodne z "
            f"tekstem: {ext['concatenation']['concatenation_matches']} z "
            f"{ext['concatenation']['acts']}. OCR {ext['ocr']['acts']} aktów, szum ≥ 0,08: "
            f"{ext['ocr']['noise_over_0_08']}."
        ),
        "",
        "| Odesłania z przyczyną po naszej stronie | Liczba |",
        "|---|---:|",
        *[f"| {k} | {v} |" for k, v in ext["references"].items()],
        *[
            f"| internal, w aktach czystych: {k} | {v} |"
            for k, v in ext["internal_citations_misread"].items()
        ],
        "",
        "## Kandydaci na usterki legislacyjne (do przeglądu prawnika)",
        "",
        "| Kategoria | Klasa | Pozycje | Akty |",
        "|---|---|---:|---:|",
        *[
            f"| {k} | {v['class']} | {v['items']} | {v['acts']} |"
            for k, v in sorted(leg.items(), key=lambda kv: (kv[1]["class"], kv[0]))
        ],
        "",
        *[f"- {n}" for n in report["notes"]],
        "",
    ]
    return "\n".join(out)


def write(out, report, cats):
    out = Path(out)
    if out.exists():
        raise SystemExit(f"{out} exists; give a new directory")
    out.mkdir(parents=True)
    (out / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    (out / "summary.md").write_text(summary_md(report), encoding="utf-8")
    for name, rows in cats.items():
        keys = sorted({k for r in rows for k in r})
        lines = ["\t".join(keys)]
        for r in rows:
            lines.append(
                "\t".join(
                    str(r.get(k, "")).replace("\t", " ").replace("\n", " ")
                    for k in keys
                )
            )
        (out / f"{name}.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("release", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sample", type=int, default=25)
    a = p.parse_args(argv)
    report, cats, _ = audit(a.release, a.sample)
    write(a.out, report, cats)
    print(summary_md(report))


if __name__ == "__main__":
    main()
