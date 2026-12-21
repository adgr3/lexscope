"""Read-only records shared by CLI and MCP: notices, unit and act history, releases.

Every function only reads release files (sqlite mode=ro). Unknown validity dates stay
None and are described as unknown; none is derived from release or download dates.
"""

import json
from contextlib import closing
from itertools import pairwise

from tools import identity, notice_index
from tools.ids import unit_key
from tools.units import ro

VALIDITY = (
    "valid_from, valid_until and validity_basis are null: no direct source for the "
    "legal validity of this text is recorded. Unknown, not open-ended."
)
REVISION_NOTE = (
    "A revision is one extracted version of the source document, not a legal state. "
    "Removal means the text disappeared from the source file, not repeal."
)


def page_window(total, limit, offset):
    """Uniform pagination fields for a list of known length."""
    end = offset + limit
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": end < total,
        "next_offset": end if end < total else None,
    }


def check_page(limit, offset, maximum):
    if not 1 <= limit <= maximum or offset < 0:
        raise ValueError(f"Invalid page: limit 1–{maximum}, offset >= 0")


def notice(app, eli, page=1):
    """Consolidation notice of an act and one of its pages (1-based).

    An act without a local notice, or one whose PDF is missing or has no text layer,
    gives available=False with a reason instead of an error."""
    if eli not in app.finder.titles:
        raise ValueError(f"Unknown ELI {eli}")
    if page < 1:
        raise ValueError("Invalid page: page >= 1")
    path = app.root / "notices.sqlite"
    base = {"eli": eli, "page": None, "body": None}
    if not path.exists():
        return {
            **base,
            "available": False,
            "reason": "no_notice_index",
            "note": "Brak lokalnego indeksu obwieszczeń w tym wydaniu.",
        }
    with closing(ro(path)) as db:
        row = db.execute(
            "SELECT pages,status FROM notices WHERE eli=?", (eli,)
        ).fetchone()
    if row is None:
        return {
            **base,
            "available": False,
            "reason": "no_local_notice",
            "note": "Dla tego aktu nie wybrano obwieszczenia o tekście jednolitym. Sprawdź act_version.",
        }
    if row["pages"] and page > row["pages"]:
        raise ValueError(f"Page out of range: the notice has {row['pages']} pages")
    if not row["pages"] and page > 1:
        raise ValueError("Page out of range: the notice has no text pages")
    result = notice_index.read_notice(app.root, eli, page - 1)
    result["total_pages"] = row["pages"]
    result["next_page"] = page + 1 if page < (row["pages"] or 0) else None
    if not result["available"]:
        result["reason"] = {"missing": "pdf_missing", "empty": "no_text_layer"}.get(
            row["status"], row["status"]
        )
    result["dates_note"] = (
        "published: ogłoszenie w Dz.U., signed: data wydania, in_force: wejście w życie "
        "(null = nieznane), fetched: pobranie PDF (fetched_basis: recorded albo file_mtime)."
    )
    return result


def search_notices(app, query, limit=10, offset=0):
    if not (app.root / "notices.sqlite").exists():
        raise ValueError("No notices.sqlite in this release")
    return notice_index.search_notices(app.root, query, limit, offset)


def _identity(app):
    if not app.identity:
        raise ValueError("No identity.sqlite. Run python -m tools.identity RELEASE")
    return app.identity


def _sync_revision(app, key):
    """The overlay revision of a unit read from the sync overlay (beta.3 U05), as a
    row like identity.describe gives, or None (the base serves the unit)."""
    sync = getattr(app, "sync", None)
    if not sync:
        return None
    try:
        u = app.unit(key, 0, 1)
    except ValueError:
        return None
    if u.get("origin") != "sync" or u.get("status") != "current":
        return None
    with closing(ro(sync.units)) as db:
        body = db.execute("SELECT body FROM units WHERE id=?", (u["id"],)).fetchone()[0]
    return {
        "unit_id": u["unit_id"],
        "eli": u["eli"],
        "release": f"sync:{sync.generation}",
        "revision_id": u["revision_id"],
        "fragment_id": u["id"],
        "label": u["label"],
        "match": u["match"],
        "confidence": u["confidence"],
        "content_sha256": identity.content_sha(body),
        "origin": "sync",
        "synced": sync.synced,
    }


def unit_history(app, uid, limit=20, offset=0):
    """Revisions a unit appears in (oldest release first), label changes, tombstone.
    A unit served by the sync overlay ends with its overlay revision (release
    sync:gen-NNNN); a unit new in the overlay has only that one."""
    check_page(limit, offset, 100)
    path = _identity(app)
    key = unit_key(uid)
    synced = _sync_revision(app, key)
    found = identity.resolve(path, key)
    if found is None and synced:
        found = identity.resolve(path, synced["unit_id"])
    if found is None and synced:
        rows = [synced]
        return {
            "unit_id": synced["unit_id"],
            "eli": synced["eli"],
            "title": app.finder.titles.get(synced["eli"]),
            "status": "current",
            "resolved_from": None if uid == synced["unit_id"] else uid,
            "first_release": synced["release"],
            "first_revision": synced["revision_id"],
            "removed": None,
            "label_changes": [],
            "text_versions": 1,
            **page_window(1, limit, offset),
            "revisions": rows[offset : offset + limit],
            "validity": None,
            "validity_note": VALIDITY,
            "note": REVISION_NOTE,
            "sync": app.sync_info(synced["eli"]),
        }
    if found is None:
        raise ValueError("Unknown segment ID in this release")
    with closing(ro(path)) as db:
        unit = dict(
            db.execute(
                "SELECT * FROM units WHERE unit_id=?", (found["unit_id"],)
            ).fetchone()
        )
        rows = [dict(r) for r in reversed(identity.describe(db, found["unit_id"]))]
    for r in rows:
        r.pop("valid_from", None)
        r.pop("valid_until", None)
    if synced:
        rows.append({k: v for k, v in synced.items() if k not in ("unit_id", "eli")})
    labels = []
    for before, after in pairwise(rows):
        if before["label"] != after["label"]:
            labels.append(
                {
                    "release": after["release"],
                    "from": before["label"],
                    "to": after["label"],
                    "match": after["match"],
                    "confidence": after["confidence"],
                }
            )
    removed = None
    if unit["retired_release"]:
        removed = {
            "release": unit["retired_release"],
            "revision_id": unit["retired_revision"],
            "possible_successor": unit["successor"],
            "successor_similarity": unit["successor_similarity"],
        }
    return {
        "unit_id": unit["unit_id"],
        "eli": unit["eli"],
        "title": app.finder.titles.get(unit["eli"]),
        "status": found["status"],
        "resolved_from": None if uid == unit["unit_id"] else uid,
        "first_release": unit["first_release"],
        "first_revision": unit["first_revision"],
        "removed": removed,
        "label_changes": labels,
        "text_versions": len({r["content_sha256"] for r in rows}),
        **page_window(len(rows), limit, offset),
        "revisions": rows[offset : offset + limit],
        "validity": None,
        "validity_note": VALIDITY,
        "note": REVISION_NOTE,
        **({"sync": app.sync_info(unit["eli"])} if synced else {}),
    }


def _sync_act_revision(app, eli):
    """Revision row of an act text held by the sync overlay, or None."""
    sync = getattr(app, "sync", None)
    if not sync or eli not in sync.with_text:
        return None
    row = sync.acts[eli]
    with closing(ro(sync.units)) as db:
        rev = db.execute(
            "SELECT revision_id FROM unit_ids WHERE eli=? LIMIT 1", (eli,)
        ).fetchone()
    return {
        "revision_id": rev[0] if rev else None,
        "eli": eli,
        "source_kind": row["variant"],
        "source": row["source"],
        "pdf_sha256": row["pdf_sha256"],
        "text_sha256": row["text_sha256"],
        "engine": row["engine"],
        "eli_change_date": row["change_date"],
        "first_release": f"sync:{row['first_generation']}",
        "releases": [f"sync:{sync.generation}"],
        "fetched": sync.synced,
        "origin": "sync",
        "validity": None,
    }


def act_history(app, eli):
    """Source revisions of an act across releases, notice selection and version category.

    Dates are kept apart: the act's publication and signature (ELI), entry into force
    (audit), the notice's four dates and the revision's fetch date. Unknown ones are None."""
    path = _identity(app)
    with closing(ro(path)) as db:
        act = db.execute("SELECT * FROM acts WHERE eli=?", (eli,)).fetchone()
        sync = getattr(app, "sync", None)
        if act is None and sync and eli in sync.acts:  # published after the base
            rev = _sync_act_revision(app, eli)
            row = sync.acts[eli]
            return {
                "eli": eli,
                "title": app.finder.titles.get(eli) or row["title"],
                "in_this_release": False,
                "in_sync_overlay": True,
                "first_release": f"sync:{row['first_generation']}",
                "last_release": f"sync:{sync.generation}",
                "units": None,
                "revisions": [rev] if rev else [],
                "act_dates": {
                    "published": json.loads(row["record"]).get("promulgation"),
                    "signed": None,
                    "entry_into_force": row["entry"],
                },
                "notice": None,
                "version": None,
                "amending_acts": None,
                "validity": None,
                "validity_note": VALIDITY,
                "note": REVISION_NOTE,
                "sync": app.sync_info(eli),
            }
        if act is None:
            raise ValueError(f"Unknown ELI {eli}")
        order = dict(db.execute("SELECT release,ordinal FROM releases"))
        revisions = [dict(r) for r in db.execute(
            "SELECT * FROM revisions WHERE eli=?", (eli,)
        )]  # fmt: skip
        seen = {}
        for rel, rev in db.execute(
            "SELECT release,revision_id FROM release_revisions WHERE eli=?", (eli,)
        ):
            seen.setdefault(rev, []).append(rel)
        units = dict(
            db.execute(
                """SELECT CASE WHEN retired_release IS NULL THEN 'active' ELSE 'removed' END,
                count(*) FROM units WHERE eli=? GROUP BY 1""",
                (eli,),
            )
        )
    for r in revisions:
        r["source_kind"] = r.pop("kind")  # U consolidated text, O original publication
        r["releases"] = sorted(seen.get(r["revision_id"], []), key=order.get)
        r["validity"] = None
    revisions.sort(key=lambda r: (order.get(r["first_release"], 0), r["revision_id"]))
    rev = _sync_act_revision(app, eli)
    if rev:
        revisions.append(rev)
    present = eli in app.finder.titles
    result = {
        "eli": eli,
        "title": app.finder.titles.get(eli),
        "in_this_release": present,
        "standard_eli": bool(act["standard_eli"]),
        "first_release": act["first_release"],
        "last_release": act["last_release"],
        "units": {"active": units.get("active", 0), "removed": units.get("removed", 0)},
        "revisions": revisions,
        "act_dates": None,
        "notice": None,
        "version": None,
        "amending_acts": None,
        "validity": None,
        "validity_note": VALIDITY,
        "note": REVISION_NOTE,
    }
    if not present:
        return result
    with closing(ro(app.root / "acts.sqlite")) as db:
        row = db.execute(
            "SELECT entry,amendments,flags FROM acts WHERE eli=?", (eli,)
        ).fetchone()
    result["flags"] = json.loads(row["flags"])
    result["amending_acts"] = row["amendments"]
    dates = {"published": None, "signed": None, "entry_into_force": row["entry"]}
    links = app.root / "relations.sqlite"
    if links.exists():
        with closing(ro(links)) as db:
            node = db.execute(
                "SELECT published,signed FROM nodes WHERE eli=?", (eli,)
            ).fetchone()
            cov = db.execute("SELECT * FROM coverage WHERE eli=?", (eli,)).fetchone()
        if node:
            dates.update(published=node["published"], signed=node["signed"])
        if cov and cov["latest_notice"]:
            result["notice"] = {
                "notice": cov["latest_notice"],
                "notices_in_eli": cov["notice_count"],
                "published": cov["notice_published"],
                "signed": cov["notice_signed"],
                "in_force": cov["notice_in_force"],
                "fetched": None,
                "fetched_basis": None,
                "selection": [
                    f for f in (cov["notice_selection"] or "").split(",") if f
                ],
                "warning": cov["warning"],
                "local": False,
            }
            if cov["amendment_count"] is not None:
                result["amending_acts"] = cov["amendment_count"]
    result["act_dates"] = dates
    notices = app.root / "notices.sqlite"
    if result["notice"] and notices.exists():
        with closing(ro(notices)) as db:
            got = db.execute(
                "SELECT fetched,fetched_basis,status,pages FROM notices WHERE eli=?",
                (eli,),
            ).fetchone()
        if got:
            result["notice"].update(
                fetched=got["fetched"],
                fetched_basis=got["fetched_basis"],
                status=got["status"],
                pages=got["pages"],
                local=bool(got["pages"]),
            )
    if app.versions.exists():
        from tools import versions

        found = versions.version(app.versions, eli)
        if found:
            result["version"] = {
                k: found.get(k)
                for k in ("category", "notice", "amendments", "listed", "later")
            }
    info = app.sync_info(eli) if hasattr(app, "sync_info") else None
    if info:
        result["sync"] = info
    return result


def releases(app, limit=50, offset=0):
    """Releases known to this identity store, oldest first; serving marks this server's."""
    check_page(limit, offset, 200)
    path = _identity(app)
    serving = identity.meta(path).get("release")
    with closing(ro(path)) as db:
        rows = [
            {**dict(r), "serving": r["release"] == serving}
            for r in db.execute(
                "SELECT release,ordinal,previous,units_sha256 FROM releases ORDER BY ordinal"
            )
        ]
    return {
        "serving": serving,
        **page_window(len(rows), limit, offset),
        "releases": rows[offset : offset + limit],
        "note": "Each release is a separate directory; this server reads only the serving one. Older releases are known here only through identity history.",
    }


def vectors(root):
    """Vector index manifest of a release (model, revision, format), without loading it."""
    found = []
    for manifest in sorted(root.glob("vectors/**/manifest.json")):
        try:
            tag = json.loads(manifest.read_bytes())
        except (OSError, ValueError):
            continue
        found.append(
            {
                "index": str(manifest.parent.relative_to(root)),
                **{k: tag.get(k) for k in ("model", "revision", "format", "dim")},
            }
        )
    return found


_REPORTS = {}


def coverage(root, judgments=None, sections=(), judgments_root=None, lists=None):
    """Compact coverage of a release (tools.coverage_report.summarize) with the vector
    index and identity history. The full report is computed once per process; the
    optional judgments module (judgments_root) is read on every call, since the user
    may install or remove it while a server runs."""
    from tools.coverage_report import judgments_coverage, report, summarize

    key = (str(root), str(judgments), str(lists))
    if key not in _REPORTS:
        _REPORTS[key] = report(root, judgments, lists)
    full = json.loads(json.dumps(_REPORTS[key]))
    full["judgments_module"] = judgments_coverage(judgments_root, bool(judgments))
    out = summarize(full, sections)
    out["release"] = root.name
    from tools import sync_read  # beta.3 U05: the local sync overlay, read-only

    out["sync"] = sync_read.summary(root)
    out["vectors"] = {
        "indexes": vectors(root),
        "note": "Wyszukiwanie semantyczne wymaga modelu zgodnego z indeksem (--model).",
    }
    path = root / "identity.sqlite"
    out["identity"] = {"available": path.exists()}
    if path.exists():
        with closing(ro(path)) as db:
            out["identity"].update(
                releases=[
                    r[0]
                    for r in db.execute("SELECT release FROM releases ORDER BY ordinal")
                ],
                units=db.execute("SELECT count(*) FROM units").fetchone()[0],
                removed_units=db.execute(
                    "SELECT count(*) FROM units WHERE retired_release IS NOT NULL"
                ).fetchone()[0],
            )
    return out


# ------------------------------------------------------------------ N10 exploration
# One provision in context: the same function answers CLI `explore`, web /api/explore
# and MCP explore_unit, so IDs and sources agree in all three interfaces.
CAVEATS = {
    "duplicate_label": "Powtórzony numer w akcie: sprawdź stronę PDF i unit_id.",
    "original_with_amendments": "Lokalny tekst to pierwotna publikacja aktu zmienianego później. Sprawdź nowelizacje.",
    "future_entry": "Data wejścia w życie po dacie wydania indeksu.",
    "ocr_unverified": "Tekst rozpoznano automatycznie ze skanu (OCR bez weryfikacji).",
    "shared_pdf": "PDF obejmuje więcej niż jeden akt.",
}


def _judgments_context(app, unit_id, judgments_root, shared):
    from tools import user_judgments as uj

    if judgments_root is None:
        if shared:
            return {
                "installed": None,
                "module": "shared",
                "note": "Wspólny katalog orzeczeń (--judgments): użyj provision_judgments.",
            }
        return {"installed": False, "hint": uj.HINT.format(root="<katalog orzeczeń>")}
    try:
        found = uj.cited_by(judgments_root, unit_id, 10, 0)
    except uj.NotInstalled:
        return {"installed": False, "hint": uj.HINT.format(root="<katalog orzeczeń>")}
    except uj.Refused as e:
        return {"installed": False, "incomplete": True, "note": str(e)}
    except ValueError as e:  # module without provision links (built without --release)
        return {"installed": True, "linked": False, "note": str(e)}
    keys = ("judgment_id", "signature", "court", "date", "kind_norm", "source")
    return {
        "installed": True,
        "linked": True,
        "total": found["total"],
        "results": [
            {"kind": "judgment", **{k: r.get(k) for k in keys}}
            | {"citations": r["citations"], "confidence": r["best"]}
            for r in found["results"]
        ],
        "note": found["note"],
    }


def explore(app, uid, judgments_root=None, shared_judgments=False):
    """A unit with its version caveat, history, comparison candidates, act graph,
    references, findings at the provision and (optional module) judgments citing it."""
    u = app.unit(uid, 0, 1)
    if u.get("status") == "removed":
        raise ValueError(
            f"Unit {u['unit_id']} was removed in release {u['removed_in_release']}"
        )
    eli, unit_id = u["eli"], u.get("unit_id")
    key = unit_id or u["id"]
    badge = app.badges([eli]).get(eli)
    version = {"badge": badge, "category": None, "explanation": None}
    if badge and badge.get("category") and app.versions.exists():
        v = app.version(eli)
        version.update(category=v.get("category"), explanation=v.get("explanation"))
    caveats = [CAVEATS[f] for f in u.get("flags", []) if f in CAVEATS]
    if badge and badge.get("text") == "consolidated" and badge["changes_after_notice"]:
        caveats.append(
            "Tekst jednolity, ale ELI wymienia zmiany ogłoszone po nim. Sprawdź nowelizacje."
        )
    if eli in app.finder.history:
        caveats.append(
            "Akt spoza domyślnego zakresu (historia): wyszukiwany tylko na życzenie."
        )
    sync = app.sync_info(eli) if hasattr(app, "sync_info") else None
    if sync:
        caveats.extend(sync["caveats"])
    caveats.append(
        "Daty obowiązywania tej jednostki są nieznane. Brak daty nie oznacza obowiązywania bezterminowego."
    )
    out = {
        "kind": "unit_context",
        "unit": {
            "kind": "unit",
            "unit_id": unit_id,
            "fragment_id": "fragment:" + u["id"],
            "eli": eli,
            "label": u["label"],
            "title": u["title"],
            "seq": u["seq"],
            "page_start": u["page_start"],
            "page_end": u["page_end"],
            "source": u.get("source"),
            "url": u["url"],
            "scope": "history" if eli in app.finder.history else "current",
        },
        "version": version,
        "caveats": caveats,
    }
    if u.get("origin"):
        out["unit"]["origin"] = u["origin"]
    if sync:
        out["sync"] = sync
    if app.identity:
        h = app.unit_history(key, 5, 0)
        out["history"] = {
            "available": True,
            "releases": h["total"],
            "text_versions": h["text_versions"],
            "first_release": h["first_release"],
            "label_changes": len(h["label_changes"]),
            "revisions": [
                {k: r.get(k) for k in ("release", "label", "match", "confidence")}
                for r in h["revisions"]
            ],
            "note": h["note"],
        }
    else:
        out["history"] = {"available": False, "note": "Brak identity.sqlite."}
    with closing(ro(app.finder.units_db(eli))) as db:
        same = [
            r[0]
            for r in db.execute(
                "SELECT id FROM units WHERE eli=? AND label=? AND id<>? ORDER BY seq",
                (eli, u["label"], u["id"]),
            )
        ]
        near = {
            ("previous" if s < u["seq"] else "next"): i
            for i, s in db.execute(
                "SELECT id,seq FROM units WHERE eli=? AND seq IN (?,?)",
                (eli, u["seq"] - 1, u["seq"] + 1),
            )
        }
    ids = app.stable([{"id": i} for i in [*same, *near.values()]])
    stable = {r["id"]: r["unit_id"] or "fragment:" + r["id"] for r in ids}
    out["compare"] = {
        "same_label": [stable[i] for i in same],
        **{k: stable[i] for k, i in near.items()},
    }
    g = app.graph(eli, limit=1)
    out["graph"] = {
        "eli": eli,
        "total": g["total"],
        "counts": g["counts"],
    }
    if (app.root / "references.sqlite").exists():
        refs = app.references(key, "both", 1, 0)
        out["references"] = {
            "available": True,
            "outgoing": refs["outgoing"]["total"],
            "incoming": refs["incoming"]["total"],
        }
        if refs.get("sync"):
            out["references"]["note"] = refs["sync"]["note"]
    else:
        out["references"] = {"available": False}
    from tools import findings as F

    if (app.root / F.FILENAME).exists():
        f = app.findings(unit=key, limit=10)
        out["findings"] = {
            "available": True,
            "total": f["total"],
            "results": [
                {
                    "kind": "finding",
                    "finding_id": r["id"],
                    "link": r.get("link"),
                    "link_via": r.get("link_via"),
                    "same_label": r.get("same_label"),
                    "title": r.get("title"),
                    "verification_type": r.get("verification_type"),
                    # A public record has one label and no status (S03); a working
                    # import file keeps its source status.
                    **(
                        {"public_label": r["public_label"]}
                        if "public_label" in r
                        else {"status": r.get("status")}
                    ),
                }
                for r in f["results"]
            ],
        }
        for k in ("label", "disclaimer"):
            if k in f:
                out["findings"][k] = f[k]
    else:
        out["findings"] = {"available": False, "total": 0, "results": []}
    out["judgments"] = _judgments_context(
        app, unit_id or u["id"], judgments_root, shared_judgments
    )
    return out
