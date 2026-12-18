"""Timeline of changes for one act, built only from local release data (D02).

Sources: relations.sqlite (ELI nodes and edges: amending acts, consolidation
notices, repeals, corrections, Constitutional Tribunal rulings), versions.sqlite
(classes of amending acts versus the newest notice, repeal state) and imported
findings. Events are placed by the ELI publication date ("published"). An event
without a known publication date goes to the separate "undated" list with
whatever other date ELI gives; no date is guessed.
"""

import sqlite3
from contextlib import closing

KINDS = {
    "Akty zmieniające": "amendment",
    "Inf. o tekście jednolitym": "notice",
    "Akty uchylające": "repeal",
    "Uchylenia wynikające z": "repeal",
    "Sprostowanie": "correction",
    "Orzeczenie TK": "ruling",
}


def eli_url(eli):
    return "https://eli.gov.pl/eli/" + eli + "/ogl"


def _ro(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def timeline(links, eli, version=None, findings=(), local=(), entry=None):
    """links: relations.sqlite; version: Explorer.version() record or None;
    findings: list_findings rows for the act; local: ELIs present in the release;
    entry: entry-into-force date of the act from ELI (acts.sqlite)."""
    with closing(_ro(links)) as db:
        node = db.execute("SELECT * FROM nodes WHERE eli=?", (eli,)).fetchone()
        if node is None:
            raise ValueError(f"Unknown ELI {eli}")
        cov = db.execute("SELECT * FROM coverage WHERE eli=?", (eli,)).fetchone()
        rows = db.execute(
            f"""SELECT e.rel,e.dst,e.art,e.event_date,e.ordinal,n.title,n.published,n.signed,n.status
            FROM edges e LEFT JOIN nodes n ON n.eli=e.dst
            WHERE e.src=? AND e.rel IN ({",".join("?" * len(KINDS))})
            ORDER BY e.rel,e.ordinal""",
            (eli, *KINDS),
        ).fetchall()
    classes = {}
    if version and version.get("evidence"):
        classes = {a["id"]: a.get("class") for a in version["evidence"]["amendments"]}
    latest = cov["latest_notice"] if cov else None
    latest_published = cov["notice_published"] if cov else None
    events = []

    def add(**ev):
        ev.setdefault("url", eli_url(ev["eli"]) if ev.get("eli") else None)
        ev["local"] = bool(ev.get("eli") in local)
        events.append(ev)

    add(
        type="publication",
        eli=eli,
        title=node["title"],
        date=node["published"],
        date_basis="published",
        signed=node["signed"],
    )
    if entry:
        add(
            type="in_force",
            eli=eli,
            title="Wejście w życie według ELI",
            date=entry,
            date_basis="in_force",
        )
    seen = set()
    for r in rows:
        kind = KINDS[r["rel"]]
        key = (kind, r["dst"])
        if key in seen:
            continue
        seen.add(key)
        ev = {
            "type": kind,
            "eli": r["dst"],
            "title": r["title"],
            "date": r["published"],
            "date_basis": "published",
            "signed": r["signed"],
            "effective": r["event_date"],
            "art": r["art"],
        }
        if kind == "amendment":
            ev["class"] = classes.get(r["dst"])
            if latest_published and r["published"]:
                ev["vs_notice"] = (
                    "after" if r["published"] > latest_published else "before"
                )
            elif latest:
                ev["vs_notice"] = "unknown"
        if kind == "notice":
            ev["latest"] = r["dst"] == latest
        add(**ev)
    repeal = (version or {}).get("repeal") or {}
    for field, label in (
        ("repeal_date", "Uchylenie według ELI"),
        ("expiration_date", "Wygaśnięcie według ELI"),
    ):
        if repeal.get(field):
            add(
                type="repeal",
                eli=None,
                title=label,
                date=repeal[field],
                date_basis="eli_record",
                url=eli_url(eli),
            )
    unplaced = []
    for f in findings:
        dated = [
            d
            for d in (f.get("dates") or {}).get("about", [])
            if d.get("date") and not str(d.get("what", "")).startswith("w opisie")
        ]
        item = {
            "id": f["id"],
            "title": f["title"],
            "verification_type": f.get("verification_type"),
            # Working import files only: a public record has no series (S04).
            **{k: f[k] for k in ("series", "source_ref") if k in f},
            # Public records: the one label, never a status (S03).
            **(
                {"public_label": f["public_label"]}
                if "public_label" in f
                else {"status": f.get("status")}
            ),
        }
        if not dated:
            unplaced.append(item)
        for d in dated:
            events.append(
                {
                    "type": "finding",
                    **item,
                    "eli": None,
                    "date": d["date"],
                    "date_basis": "finding_about",
                    "what": d.get("what"),
                    "url": None,
                    "local": True,
                }
            )
    dated = sorted(
        (e for e in events if e.get("date")),
        key=lambda e: (e["date"], e["type"] != "publication", e.get("eli") or ""),
    )
    undated = [e for e in events if not e.get("date")]
    years = {}
    for e in dated:
        years[e["date"][:4]] = years.get(e["date"][:4], 0) + 1
    counts = {}
    for e in events:
        counts[e["type"]] = counts.get(e["type"], 0) + 1
    return {
        "eli": eli,
        "title": node["title"],
        "status": node["status"],
        "source": cov["source"] if cov else None,
        "latest_notice": latest,
        "notice_published": latest_published,
        "notice_signed": cov["notice_signed"] if cov else None,
        "version": {
            k: version.get(k)
            for k in (
                "category",
                "explanation",
                "notice",
                "later",
                "incorporated",
                "before_base",
                "unlisted",
            )
        }
        if version and version.get("category")
        else None,
        "events": dated,
        "undated": undated,
        "findings_without_date": unplaced,
        "years": years,
        "counts": counts,
        "note": "Zdarzenia z metadanych ELI w lokalnym wydaniu, ułożone według daty ogłoszenia. Bez daty ogłoszenia trafiają do osobnej grupy. Daty wejścia w życie pochodzą z ELI i nie są weryfikowane z tekstem.",
    }
