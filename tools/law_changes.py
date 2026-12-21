"""What changed in Polish law per ELI, on request, without writing anything (beta.3 U06).

Backs the MCP tool check_law_changes. It reads the installation (base release and the
active sync overlay, tools/overlay.py) and asks the official ELI changes feed
(GET https://eli.gov.pl/api/changes/acts?since=...&limit=...&offset=..., tools/eli_changes)
for records changed since the local cursor or a given date. Only the date, page size and
offset are sent: an act named by the user ("Kodeks pracy") is resolved locally to its ELI
and the feed is filtered here. Nothing is written: not the overlay, not state.json (the
CLI `sync --check` records last_check; this function does not).
"""

import re
from datetime import date

from tools import eli_changes as ec
from tools import ids, overlay

DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_DAYS_BACK = 400
MAX_REQUESTS = 40  # feed pages of 500 records; more: use the CLI
DEFAULT_KINDS = tuple(k for k in ec.KINDS if k != "metadata_only")


class Problem(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def resolve_act(app, act):
    """(eli, description) of an act named by ELI or title words, resolved locally."""
    act = (act or "").strip()
    if ids.classify(act) == "act":
        title = app.finder.titles.get(act) if app else None
        return act, {"eli": act, "title": title, "match": "eli", "query": act}
    if app is None:
        raise Problem("invalid_argument", "act: pass an ELI such as DU/1974/141")
    found = app.acts(act, 5)["results"]
    if not found or found[0]["match"] == "in_title":
        return None, {
            "eli": None,
            "query": act,
            "match": None,
            "candidates": [
                {"eli": r["eli"], "title": r["title"], "match": r["match"]}
                for r in found
            ],
            "note": "Nie rozpoznano aktu po nazwie: podaj ELI (np. DU/1974/141) "
            "z find_acts.",
        }
    top = found[0]
    return top["eli"], {
        "eli": top["eli"],
        "title": top["title"],
        "match": top["match"],
        "query": act,
        "alternatives": [
            {"eli": r["eli"], "title": r["title"]}
            for r in found[1:3]
            if r["match"] != "in_title"
        ],
    }


def relation(change, eli):
    """How a change touches act eli: self, amends, repeals, unified_text_for or None."""
    if change["eli"] == eli:
        return "self"
    if any(a["eli"] == eli for a in change["amends"]):
        return "amends"
    if any(a["eli"] == eli for a in change["repeals"]):
        return "repeals"
    if eli in change["unified_text_for"]:
        return "unified_text_for"
    return None


def item(change, rows, base, explicit):
    """Structured change for the answer: dates apart, link, local presence."""
    eli = change["eli"]
    row = rows.get(eli)
    stamp = change["dates"]["change_date"] or ""
    return {
        "eli": eli,
        "kind": change["kind"],
        "kinds": change["kinds"],
        "title": change["title"],
        "type": change["type"],
        "status": change["status"],
        "previous_status": change["previous_status"],
        "scope": change["scope"],
        "dates": change["dates"],
        "link": change["link"],
        "local": {
            "in_base": base.local(eli),
            "in_sync_overlay": row is not None,
            "synced_text": bool(row and row["has_units"]),
            # with an explicit since the feed also returns what sync already fetched
            "already_synced": bool(
                explicit and row and (row["change_date"] or "") >= stamp
            ),
        },
        "amends": [
            {"eli": a["eli"], "title": a["title"], "local": a["local"]}
            for a in change["amends"]
        ],
        "repeals": [
            {"eli": a["eli"], "title": a["title"], "local": a["local"]}
            for a in change["repeals"]
        ],
        "unified_text_for": change["unified_text_for"],
        "new_notices": change["new_notices"],
        "text_in_eli": sorted(change["files"]),
        "sync_would_fetch_text": change["text"]["action"] is not None,
    }


def check(
    target,
    client,
    since=None,
    kinds=None,
    act=None,
    limit=20,
    offset=0,
    app=None,
    today=None,
):
    """Changes in ELI since the last sync (or since `since`, YYYY-MM-DD), filtered by
    kinds and by one act; paged. Raises Problem for bad input or a missing install."""
    today = date.fromisoformat(today) if today else date.today()
    if since is not None:
        if not DATE.fullmatch(since or ""):
            raise Problem("invalid_argument", "since: use YYYY-MM-DD")
        try:
            day = date.fromisoformat(since)
        except ValueError:
            raise Problem("invalid_argument", "since: not a calendar date") from None
        if day > today:
            raise Problem("out_of_range", "since: date in the future")
        if (today - day).days > MAX_DAYS_BACK:
            raise Problem(
                "out_of_range",
                f"since: at most {MAX_DAYS_BACK} days back; for older changes use "
                "the act's ELI page or a newer base release",
            )
    wanted = tuple(kinds) if kinds else DEFAULT_KINDS
    bad = [k for k in wanted if k not in ec.KINDS]
    if bad:
        raise Problem("invalid_argument", f"kinds: unknown {bad[0]}")
    act_eli, act_info = (None, None)
    if act:
        act_eli, act_info = resolve_act(app, act)
    ctx = overlay.Context(target, client, log=lambda message: None)
    try:
        ctx.open()
    except overlay.Problem as p:
        raise Problem("unavailable", str(p)) from None
    explicit = since is not None
    if explicit:
        ctx.since = f"{since}T00:00:00"
    try:
        if explicit:  # everything in the window, the local state only annotates it
            items, feed = client.changes(ctx.since)
            changes = ec.classify(items, ctx.base, overlay.records_for_classify({}))
            pending = None
        else:  # only what the local base and overlay do not have yet
            changes = ctx.fetch()
            items, feed = ctx.items, ctx.feed
            pending = len(ctx.pending)
    except ec.SyncError as e:
        return {
            "status": "offline"
            if isinstance(e, (ec.SourceUnavailable, ec.SourceRefused))
            else "error",
            "error": {"code": e.code, "message": str(e)},
            "hint": "Brak połączenia z eli.gov.pl lub odmowa serwera. Lokalna baza "
            "działa bez zmian; spróbuj później.",
            "request": request_info(ctx),
        }
    counts = ec.counts(changes)
    chosen = [c for c in changes if any(k in wanted for k in c["kinds"])]
    if act_info is not None:
        if act_eli is None:
            chosen = []
        else:
            chosen = [c for c in chosen if relation(c, act_eli)]
    out_items = []
    for c in chosen[offset : offset + limit]:
        it = item(c, ctx.rows, ctx.base, explicit)
        if act_eli:
            it["relation_to_act"] = relation(c, act_eli)
        out_items.append(it)
    du = [i for i in items if i.get("publisher") == "DU"]
    stamps = [i.get("changeDate") or "" for i in items]
    total = len(chosen)
    return {
        "status": "ok",
        "since": ctx.since,
        "since_basis": "argument"
        if explicit
        else "local cursor (newest ELI changeDate already processed) minus 1 day",
        "checked_at": overlay.now_iso(),
        "feed": {
            "records": len(items),
            "du_records": len(du),
            "du_acts": len({i.get("ELI") for i in du}),
            "not_yet_in_local_base": pending,
            "newest_change_date": max(stamps) if stamps else None,
            "pages_restarted": feed.get("pages_restarted"),
        },
        "counts": counts,
        "kinds": list(wanted),
        "act": act_info,
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(out_items) < total,
        "next_offset": offset + len(out_items)
        if offset + len(out_items) < total
        else None,
        "items": out_items,
        "notes": [ec.NOTE_CHANGE_DATE, ec.NOTE_AMENDING],
        "request": request_info(ctx),
    }


def request_info(ctx):
    c = ctx.cost() if ctx.client is not None else {}
    return {
        "endpoint": ec.API + "changes/acts",
        "sent": "since, limit, offset only (no question text)",
        "requests": c.get("requests"),
        "bytes": c.get("bytes"),
        "wrote_files": False,
    }
