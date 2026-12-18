"""One read-only interface for CLI, MCP and local web clients."""

import json
from contextlib import closing
from pathlib import Path

from tools import findings, identity, records, references, relations, units, versions
from tools.ids import unit_key
from tools.quality import VIEW_NOTE, unit_view
from tools.retrieval import Finder


class Explorer:
    def __init__(self, root, model=None):
        self.root = Path(root)
        self.finder = Finder(self.root, model)
        self.units = self.root / "units.sqlite"
        self.links = self.root / "relations.sqlite"
        self.versions = self.root / "versions.sqlite"
        self.identity = self.root / "identity.sqlite"
        if self.identity.exists():
            # Finder has checked lookup.sqlite against units.sqlite, so compare to it.
            with closing(units.ro(self.root / "lookup.sqlite")) as db:
                current = db.execute("SELECT units FROM metadata").fetchone()[0]
            if identity.meta(self.identity).get("units_sha256") != current:
                raise ValueError("Rebuild identity.sqlite after release changes")
        else:
            self.identity = None

    def stable(self, rows):
        """Add the stable unit_id to fragment rows; None without identity.sqlite."""
        found = (
            identity.annotate(self.identity, [r["id"] for r in rows])
            if self.identity
            else {}
        )
        for r in rows:
            r["unit_id"] = found[r["id"]][0] if r["id"] in found else None
        return rows

    def find(self, query, limit=10, mode="hybrid", history=False):
        """history=True includes acts outside the default scope (N02, opt-in)."""
        result = self.finder.find(query, limit, mode, history)
        self.stable(result["results"])
        self.badge(result["results"])
        for r in result["results"]:  # acts outside the default scope (N02, N10)
            if r.get("eli") in self.finder.history:
                r["scope"] = "history"
        # Acts whose name matches the query (tools.titles), shown above unit hits.
        hidden = self.finder.history if not history else set()
        result["acts"] = [
            a
            for a in self.acts(query, 3)["results"]
            if a["match"] != "in_title" and a.get("eli") not in hidden
        ]
        return result

    def contents(self, eli, label=None, limit=100, offset=0, text=False):
        """Units of an act in source order; text=True adds each body (S07: reading a
        whole act page by page with the same limit/offset)."""
        if eli not in self.finder.titles:
            raise ValueError(f"Unknown ELI {eli}")
        with closing(units.ro(self.units)) as db:
            total = db.execute(
                "SELECT COUNT(*) FROM units WHERE eli=? AND (? IS NULL OR label=?)",
                (eli, label, label),
            ).fetchone()[0]
        rows = units.list_units(self.units, eli, label, limit, offset)
        if text and rows:
            with closing(units.ro(self.units)) as db:
                marks = ",".join("?" * len(rows))
                bodies = dict(
                    db.execute(
                        f"SELECT id,body FROM units WHERE id IN ({marks})",
                        [r["id"] for r in rows],
                    )
                )
            for r in rows:  # same readable view as unit() (font_mojibake, S01)
                body, repaired = unit_view(bodies[r["id"]], r.get("flags"))
                r["body"] = body
                if repaired:
                    r.update(view="readable", view_note=VIEW_NOTE)
        return {
            "title": self.finder.titles.get(eli),
            "eli": eli,
            "total": total,
            "units": self.stable(rows),
        }

    def unit(self, uid, offset=0, length=12000, raw=False):
        """raw=False shows the readable view of font_mojibake units (same length,
        tools.quality.unit_view); raw=True the extracted text as stored."""
        if not 1 <= length <= 50000 or offset < 0:
            raise ValueError("Invalid text range")
        uid = unit_key(uid)  # also typed fragment:<hex> (tools/ids.py)
        """Read by fragment ID of this release, stable unit_id, or a fragment ID from an
        earlier release (alias). A removed unit returns a tombstone without body."""
        try:
            result = units.get_unit(self.units, uid)
            found = None
        except ValueError:
            found = identity.resolve(self.identity, uid) if self.identity else None
            if found is None:
                raise ValueError("Unknown segment ID in this release") from None
            if found["status"] == "absent":
                raise ValueError(
                    f"Unknown segment ID in this release: act {found['eli']} last seen in release {found['last_release']}"
                ) from None
            if found["status"] == "removed":
                return {
                    **found,
                    "title": self.finder.titles.get(found["eli"]),
                    "url": "https://eli.gov.pl/eli/" + found["eli"] + "/ogl",
                }
            result = units.get_unit(self.units, found["fragment_id"])
        if self.identity:
            if found is None:
                found = identity.resolve(self.identity, result["id"])
            result.update(
                status="current",
                unit_id=found["unit_id"],
                revision_id=found["revision_id"],
                match=found["match"],
                confidence=found["confidence"],
                resolved_from=None if uid == result["id"] else uid,
            )
        else:
            result["unit_id"] = None
        body, repaired = (
            (result["body"], False)
            if raw
            else unit_view(result["body"], result.get("flags"))
        )
        if repaired:
            result.update(view="readable", view_note=VIEW_NOTE)
        elif "font_mojibake" in (result.get("flags") or ()):
            result["view"] = "raw"
        result.update(
            body=body[offset : offset + length],
            offset=offset,
            total=len(body),
            title=self.finder.titles[result["eli"]],
            url="https://eli.gov.pl/eli/" + result["eli"] + "/ogl",
        )
        return result

    def eli_source(self, target, online=False, fetcher=None):
        """Official ELI links, and with online=True a fetch and comparison (S07)."""
        from tools import eli_source

        return eli_source.source(self, target, online, fetcher)

    def related(self, eli, limit=20, offset=0, relation=None):
        return relations.related(self.links, eli, limit, offset, relation)

    def version(self, eli):
        """Actual-version assessment (tools.versions). category is None for acts
        that are not amended originals; no category asserts current validity."""
        if eli not in self.finder.titles:
            raise ValueError(f"Unknown ELI {eli}")
        if not self.versions.exists():
            raise ValueError("No versions.sqlite. Run python -m tools.versions RELEASE")
        found = versions.version(self.versions, eli)
        if found:
            return found
        return {
            "eli": eli,
            "category": None,
            "explanation": "Akt nie jest oznaczony jako pierwotna publikacja z późniejszymi zmianami, więc nie jest objęty oceną wersji. Sprawdź źródło.",
            "links": [{"label": "Akt w ELI", "url": versions.eli_url(eli)}],
        }

    def references(self, uid, direction="both", limit=20, offset=0, status=None):
        """Unit-level references (tools.references): outgoing links of the unit and
        incoming links that name it as target or candidate, each with status,
        confidence and basis. Unmatched means not matched locally, not a defect."""
        db = self.root / "references.sqlite"
        if not db.exists():
            raise ValueError(
                "No references.sqlite: unit references are in the optional history package (lexscope setup --component history); a local build: python -m tools.references RELEASE"
            )
        if self.identity and not getattr(self, "_references_checked", False):
            built = references.ro(db)
            with closing(built):
                sha = dict(built.execute("SELECT key,value FROM meta")).get(
                    "units_sha256"
                )
            if sha != identity.meta(self.identity).get("units_sha256"):
                raise ValueError("Rebuild references.sqlite after release changes")
            self._references_checked = True
        found = self.unit(uid, 0, 1)
        if found.get("status") == "removed":
            raise ValueError(
                f"Unit {found['unit_id']} was removed in release {found['removed_in_release']}"
            )
        result = references.unit_links(
            db, found.get("unit_id"), found["id"], direction, limit, offset, status
        )
        result["unit"] = {
            k: found.get(k) for k in ("id", "unit_id", "eli", "label", "title")
        }
        return result

    def _findings(self):
        db = self.root / findings.FILENAME
        if not db.exists():
            raise ValueError(
                "No findings.sqlite. Run python -m tools.findings import <results> --release RELEASE"
            )
        return db

    def findings(
        self,
        series=None,
        vtype=None,
        status=None,
        eli=None,
        unit=None,
        limit=20,
        offset=0,
        query=None,
    ):
        """Imported or public findings (tools.findings), deduplicated. unit accepts a
        fragment ID or a stable unit_id; status (working import files only, a public
        file has one label and no status) =withdrawn lists withdrawn ones. query
        searches the public text fields by words (no diacritics needed) and adds match
        (field and verbatim excerpt); facets give counts per filter value under the other
        filters. With unit every row has link direct or candidate (one of several units
        with the same label, e.g. two Art. 38a), link_via and same_label."""
        db = self._findings()
        keys, found = (), None
        if unit is not None:
            keys, found = self._unit_keys(unit)
        result = findings.list_findings(
            db, series, vtype, status, eli, keys or None, limit, offset, query=query
        )
        self.badge(result["results"])
        checks = self._checks([r["id"] for r in result["results"]])
        for r in result["results"]:
            c = checks.get(r["id"])
            r["update_state"] = c["state"] if c else None
            if keys and r.get("link") is None:
                # A working import file has no links table: a direct link, or one of
                # several candidates (two units labelled Art. 38a) it did not choose.
                direct = r["unit_id"] in keys or r.get("fragment_id") in keys
                r["link"] = "direct" if direct else "candidate"
        if unit is not None:
            result["unit"] = found
        result["facets"] = findings.facets(db, series, vtype, status, eli, keys or None, query)  # fmt: skip
        result["summary"] = self.findings_summary()
        return result

    def _unit_keys(self, unit):
        """(keys, unit summary) of one unit: its fragment in this release and its stable
        unit_id. Without identity.sqlite (the basic install) a stable unit_id is still
        found through the links of a public findings file, which carry the fragment of
        the acts release they were built against."""
        try:
            u = self.unit(unit, 0, 1)
        except ValueError:
            frag = self._linked_fragment(unit)
            if frag is None:
                raise
            u = self.unit(frag, 0, 1)
            u["unit_id"] = u.get("unit_id") or unit
        keys = tuple(dict.fromkeys(k for k in (u.get("unit_id"), u.get("id"), unit) if k))  # fmt: skip
        return keys, {k: u.get(k) for k in ("id", "unit_id", "eli", "label", "status")}

    def _linked_fragment(self, uid):
        db = self.root / findings.FILENAME
        if not db.exists():
            return None
        with closing(findings.ro(db)) as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='links'").fetchone():  # fmt: skip
                return None
            row = con.execute(
                "SELECT fragment_id FROM links WHERE unit_id=? LIMIT 1", (uid,)
            ).fetchone()
        return row[0] if row else None

    def _checks(self, ids):
        """Newest post-change check (tools.findings_update) kept apart from the import."""
        from tools.findings_update import latest

        return latest(self.root / findings.CHECKS_FILE, ids)

    def finding(self, fid):
        """One finding with quotes, sources, caveats, occurrences and revision history,
        its layers (observation, evidence type, Lean scope, manual assessment, state
        after update) and release_units, its units resolved in this release (finding ->
        provision):
        unit_id, fragment_id, label, link (direct, candidate, correction), via and
        same_label (units of the act with that label; above 1 the number is repeated)."""
        out = findings.get_finding(self._findings(), fid)
        check = self._checks([fid]).get(fid)
        if check:
            out["model"]["after_update"] = check
        provisions, seen = [], set()
        corrected = out["corrected"].get("unit_id")
        wanted = [(corrected, None, "correction", None)] if corrected else []
        if out.get("links"):  # public file: links resolved against its acts release
            wanted += [(x["unit_id"], x["fragment_id"], x["link"], x) for x in out["links"]]  # fmt: skip
        else:
            wanted += [(out["unit_id"], None, "direct", None)]
            wanted += [(c, None, "candidate", None) for c in out["unit_candidates"]]
        for uid, frag, link, row in wanted:
            if not uid or uid in seen:
                continue
            seen.add(uid)
            u = None
            for key in (uid, frag):
                if not key:
                    continue
                try:
                    u = self.unit(key, 0, 1)
                    break
                except ValueError:
                    continue
            entry = {
                "unit_id": uid,
                "fragment_id": frag,
                "link": link,
                "via": row["via"] if row else None,
                "same_label": row["same_label"] if row else None,
                "eli": row["eli"] if row else None,
                "label": row["label"] if row else None,
                "status": "unknown",
            }
            if u is not None:
                entry.update(
                    unit_id=u.get("unit_id") or uid,
                    fragment_id=u.get("id") or u.get("last_fragment_id"),
                    status=u.get("status") or "current",
                    eli=u.get("eli"),
                    label=u.get("label") or u.get("last_label"),
                )
            provisions.append(entry)
        # Not "provisions": a public record has its own provisions field (rules 2).
        out["release_units"] = provisions
        out["ambiguous"] = [p for p in provisions if p["link"] == "candidate"]
        return out

    def findings_summary(self):
        info = findings.summary(self.root)
        out = {
            k: info.get(k)
            for k in (
                "available",
                "as_of",
                "stale",
                "raw_occurrences",
                "distinct_findings",
                "note",
            )
        }
        if info.get("public"):  # one label and the shared information (S03)
            out.update(label=info.get("label"), disclaimer=info.get("disclaimer"))
        else:
            out["withdrawn"] = info.get("withdrawn")
        return out

    # ------------------------------------------------------------ D02 views

    def badges(self, elis):
        """Compact version state per act for result lists (one batch lookup):
        text (consolidated/original), amended, category from versions.sqlite,
        latest notice and whether ELI lists changes after it. Never a validity claim."""
        elis = sorted({e for e in elis if e})
        if not elis:
            return {}
        marks = ",".join("?" * len(elis))
        out = {}
        with closing(units.ro(self.links)) as db:
            for r in db.execute(
                f"SELECT eli,source,original_with_amendments,amendment_count,latest_notice,notice_published,changes_after_publication FROM coverage WHERE eli IN ({marks})",
                elis,
            ):
                source = r["source"] or ""
                out[r["eli"]] = {
                    "text": "consolidated"
                    if source.endswith("-U.pdf")
                    else "original"
                    if source.endswith("-O.pdf")
                    else "other",
                    "amended": bool(r["original_with_amendments"]),
                    "amendments": r["amendment_count"],
                    "category": None,
                    "notice": r["latest_notice"],
                    "notice_published": r["notice_published"],
                    "changes_after_notice": bool(r["changes_after_publication"]),
                }
        if self.versions.exists():
            with closing(units.ro(self.versions)) as db:
                for eli, category in db.execute(
                    f"SELECT eli,category FROM versions WHERE eli IN ({marks})", elis
                ):
                    if eli in out:
                        out[eli]["category"] = category
        return out

    def badge(self, rows):
        """Add the version field (see badges) to rows with an eli."""
        found = self.badges(r.get("eli") for r in rows)
        for r in rows:
            r["version"] = found.get(r.get("eli"))
        return rows

    @property
    def title_index(self):
        if getattr(self, "_title_index", None) is None:
            from tools.titles import TitleIndex

            with closing(units.ro(self.root / "acts.sqlite")) as db:
                kinds = dict(db.execute("SELECT eli,kind FROM acts"))
            self._title_index = TitleIndex(self.finder.titles, kinds)
        return self._title_index

    def acts(self, query, limit=30, offset=0):
        """Acts by title, abbreviation (kpa, ppsa, ksh…) or ELI (tools.titles)."""
        result = self.title_index.search(query, limit, offset)
        self.badge(result["results"])
        return result

    def outline(self, eli):
        """Every unit of an act in document order, compact, for jump-to-number."""
        if eli not in self.finder.titles:
            raise ValueError(f"Unknown ELI {eli}")
        with closing(units.ro(self.units)) as db:
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT id,label,seq,page_start,page_end,flags FROM units WHERE eli=? ORDER BY seq",
                    (eli,),
                )
            ]
        self.stable(rows)
        for r in rows:
            r["duplicate"] = "duplicate_label" in r.pop("flags")
        return {
            "eli": eli,
            "title": self.finder.titles[eli],
            "total": len(rows),
            "units": rows,
        }

    def _whole(self, uid):
        u = self.unit(uid, 0, 50000)
        if u.get("status") == "removed":
            raise ValueError(
                f"Unit {u['unit_id']} was removed in release {u['removed_in_release']}"
            )
        return u

    def _meta(self, u):
        keys = ("id", "unit_id", "eli", "label", "title", "seq", "page_start")
        keys += ("page_end", "flags", "total", "source", "url")
        return {k: u.get(k) for k in keys}

    def compare(self, a, b):
        """Word-level comparison of two units (tools.compare): ops equal, delete,
        insert, replace; texts over 30 000 characters are cut (truncated)."""
        from tools.compare import MAX_CHARS, diff

        ua, ub = self._whole(a), self._whole(b)
        result = diff(ua["body"][:MAX_CHARS], ub["body"][:MAX_CHARS])
        sides = [self._meta(ua), self._meta(ub)]
        self.badge(sides)
        result.update(
            a=sides[0],
            b=sides[1],
            truncated=max(ua["total"], ub["total"]) > MAX_CHARS,
            note="Porównanie słów po ekstrakcji PDF. Różnice w łamaniu wierszy są pomijane. Nie jest to porównanie brzmień prawnych w czasie.",
        )
        return result

    def limits(self, uid):
        """Year-by-year expenditure limits read from one unit (tools.limits): rows
        with spans, sums, stated totals and checks; findings attached to the unit."""
        from tools import limits

        u = self._whole(uid)
        if u["total"] > 50000:
            raise ValueError("Unit too long for the limit calculator")
        result = {"unit": self._meta(u), "body": u["body"], **limits.parse(u["body"])}
        self.badge([result["unit"]])
        result["findings"] = []
        if (self.root / findings.FILENAME).exists():
            key = u.get("unit_id") or u["id"]
            result["findings"] = findings.list_findings(
                self._findings(), unit=key, limit=50
            )["results"]
        return result

    def timeline(self, eli):
        """Chronology of one act from local ELI relations, version assessment and
        findings (tools.timeline). Undated events are listed apart, never guessed."""
        from tools.timeline import timeline

        if eli not in self.finder.titles:
            raise ValueError(f"Unknown ELI {eli}")
        version = self.version(eli) if self.versions.exists() else None
        found = []
        if (self.root / findings.FILENAME).exists():
            found = findings.list_findings(self._findings(), eli=eli, limit=200)[
                "results"
            ]
            with closing(findings.ro(self._findings())) as db:
                dates = dict(
                    db.execute(
                        "SELECT id,dates FROM findings WHERE eli=?", (eli,)
                    ).fetchall()
                )
            for f in found:
                f["dates"] = json.loads(dates.get(f["id"]) or "{}")
        with closing(units.ro(self.root / "acts.sqlite")) as db:
            entry = db.execute("SELECT entry FROM acts WHERE eli=?", (eli,)).fetchone()
        result = timeline(
            self.links, eli, version, found, self.finder.titles, entry and entry[0]
        )
        result["badge"] = self.badges([eli]).get(eli)
        return result

    def graph(self, eli, relation=None, direction="both", limit=40):
        """One act and its nearest ELI neighbours (tools.graph), capped at limit."""
        from tools.graph import graph

        return graph(self.links, eli, relation, direction, limit, self.finder.titles)

    # D04 read functions shared by CLI and MCP (tools/records.py).
    def notice(self, eli, page=1):
        return records.notice(self, eli, page)

    def notices(self, query, limit=10, offset=0):
        return records.search_notices(self, query, limit, offset)

    def unit_history(self, uid, limit=20, offset=0):
        return records.unit_history(self, uid, limit, offset)

    def act_history(self, eli):
        return records.act_history(self, eli)

    def releases(self, limit=50, offset=0):
        return records.releases(self, limit, offset)

    def explore(self, uid, judgments_root=None, shared_judgments=False):
        """N10: one unit in context (records.explore), shared by CLI, web and MCP."""
        return records.explore(self, uid, judgments_root, shared_judgments)

    def coverage(self, judgments=None, sections=(), judgments_root=None, lists=None):
        return records.coverage(self.root, judgments, sections, judgments_root, lists)
