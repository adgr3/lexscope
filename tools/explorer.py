"""One read-only interface for CLI, MCP and local web clients."""

import json
from contextlib import closing
from pathlib import Path

from tools import findings, identity, records, references, relations, units, versions
from tools.ids import unit_key
from tools.quality import LAYOUT_NOTE, VIEW_NOTE, layout, unit_view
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

    @property
    def sync(self):
        """Active sync overlay (tools/sync_read.SyncView) or None."""
        return self.finder.sync

    def sync_info(self, eli):
        """Sync block of one act (dates, text origin, caveats) or None."""
        return self.sync.act_info(eli) if self.sync and eli else None

    def _with_sync(self, result, eli):
        info = self.sync_info(eli)
        if info:
            result["sync"] = info
        return result

    def stable(self, rows):
        """Add the stable unit_id to fragment rows; None without identity.sqlite.
        Overlay fragments take theirs from the overlay (carried from the base)."""
        ids = [r["id"] for r in rows]
        synced = self.sync.identity(ids) if self.sync else {}
        found = (
            identity.annotate(self.identity, [i for i in ids if i not in synced])
            if self.identity
            else {}
        )
        for r in rows:
            got = synced.get(r["id"]) or found.get(r["id"])
            r["unit_id"] = got[0] if got else None
        return rows

    def find(self, query, limit=10, mode="hybrid", history=False):
        """history=True includes acts outside the default scope (N02, opt-in)."""
        result = self.finder.find(query, limit, mode, history)
        self.stable(result["results"])
        self.badge(result["results"])
        for r in result["results"]:  # acts outside the default scope (N02, N10)
            if r.get("eli") in self.finder.history:
                r["scope"] = "history"
            self._with_sync(r, r.get("eli"))  # synced text, later amendment, status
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
        path = self.finder.units_db(eli)
        with closing(units.ro(path)) as db:
            total = db.execute(
                "SELECT COUNT(*) FROM units WHERE eli=? AND (? IS NULL OR label=?)",
                (eli, label, label),
            ).fetchone()[0]
        rows = units.list_units(path, eli, label, limit, offset)
        if text and rows:
            with closing(units.ro(path)) as db:
                marks = ",".join("?" * len(rows))
                bodies = dict(
                    db.execute(
                        f"SELECT id,body FROM units WHERE id IN ({marks})",
                        [r["id"] for r in rows],
                    )
                )
            for r in rows:  # same readable view as unit() (font_mojibake, S01)
                body, repaired = unit_view(bodies[r["id"]], r.get("flags"))
                r["body"], notes, _ = layout(body)
                if repaired:
                    r.update(view="readable", view_note=VIEW_NOTE)
                if notes:
                    r["footnotes"] = notes
        result = {
            "title": self.finder.titles.get(eli),
            "eli": eli,
            "total": total,
            "units": self.stable(rows),
        }
        if self.sync or self.finder.sync_warning:
            result["origin"] = "sync" if path != self.units else "base"
        return self._with_sync(result, eli)

    def unit(self, uid, offset=0, length=12000, raw=False):
        """raw=False shows the readable view: repaired letters of font_mojibake units
        (tools.quality.unit_view), page footers, headers and footnotes taken out of the
        provision (tools.quality.layout, the footnotes in footnotes); raw=True the
        extracted text as stored."""
        if not 1 <= length <= 50000 or offset < 0:
            raise ValueError("Invalid text range")
        uid = unit_key(uid)  # also typed fragment:<hex> (tools/ids.py)
        """Read by fragment ID of this release, stable unit_id, or a fragment ID from an
        earlier release (alias). A removed unit returns a tombstone without body. A unit
        of an act whose text the sync overlay holds is read from the overlay, also when
        asked by a base fragment ID (resolved through its stable unit_id)."""
        routed = self._sync_unit(uid) if self.sync else None
        if routed is not None and routed["status"] == "removed":
            return routed
        if routed is not None:
            result = units.get_unit(self.sync.units, routed["fragment_id"])
            ident = self.sync.identity([result["id"]]).get(result["id"])
            unit_id, revision_id, match, confidence = ident or (None,) * 4
            result.update(
                status="current",
                unit_id=unit_id,
                revision_id=revision_id,
                match=match,
                confidence=confidence,
                resolved_from=None if uid == result["id"] else uid,
                origin="sync",
            )
            return self._unit_view(result, offset, length, raw)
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
        if self.sync or self.finder.sync_warning:
            result["origin"] = "base"
        return self._unit_view(result, offset, length, raw)

    def _unit_view(self, result, offset, length, raw):
        body, repaired = (
            (result["body"], False)
            if raw
            else unit_view(result["body"], result.get("flags"))
        )
        notes, cuts = [], []
        if not raw:
            body, notes, cuts = layout(body)
        if cuts:
            result["layout_note"] = LAYOUT_NOTE
        if notes:
            result["footnotes"] = notes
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
        return self._with_sync(result, result["eli"])

    def _sync_unit(self, uid):
        """Where the overlay serves a unit: {status current, fragment_id} of an overlay
        fragment, a tombstone (removed by the synced text), or None (read the base)."""
        sync = self.sync
        if sync.has_fragment(uid):
            return {"status": "current", "fragment_id": uid}
        eli, unit_id, found = None, None, None
        if ":" in uid and uid.split(":", 1)[0] in self.finder.titles:
            eli, unit_id = uid.split(":", 1)[0], uid
        else:
            try:
                eli = units.get_unit(self.units, uid)["eli"]
            except ValueError:
                eli = None
            if eli is not None and eli not in sync.with_text:
                return None
            found = identity.resolve(self.identity, uid) if self.identity else None
            if found is None:
                if eli is not None:  # a base fragment of a replaced text, no identity
                    raise ValueError(
                        f"Unknown segment ID: the text of {eli} was replaced by sync; "
                        "search again or use list_units"
                    )
                return None
            eli, unit_id = found["eli"], found["unit_id"]
        if eli not in sync.with_text:
            return None
        frag = sync.fragment_of(unit_id)
        if frag:
            return {"status": "current", "fragment_id": frag}
        gone = sync.retired(unit_id)
        if gone:
            return {
                "status": "removed",
                "unit_id": unit_id,
                "eli": eli,
                "requested": uid,
                "removed_in_release": f"sync:{gone['generation']}",
                "removed_in_sync": gone["generation"],
                "possible_successor": gone["successor"],
                "successor_similarity": gone["successor_similarity"],
                "title": self.finder.titles.get(eli),
                "url": "https://eli.gov.pl/eli/" + eli + "/ogl",
                "origin": "sync",
                "sync": self.sync_info(eli),
            }
        if found is None and self.identity:
            found = identity.resolve(self.identity, uid)
        if found is not None and found["status"] == "removed":
            return None  # the base tombstone answers
        raise ValueError(
            f"Unknown segment ID: the synced text of {eli} has no unit {uid}"
        )

    def act_source(self, eli):
        """(source PDF name, metadata dict) of the act text served: overlay or base."""
        if self.sync and (eli in self.sync.with_text or eli in self.sync.new_titles):
            source, meta, _ = self.sync.record(eli)
            return source, meta
        with closing(units.ro(self.root / "acts.sqlite")) as db:
            row = db.execute(
                "SELECT source,metadata FROM acts WHERE eli=?", (eli,)
            ).fetchone()
        if row is None:
            return None
        meta = json.loads(row["metadata"] or "{}")
        if (
            self.sync and eli in self.sync.acts
        ):  # status and dates from the newer record
            _, newer, _ = self.sync.record(eli)
            meta.update(
                {k: newer.get(k) for k in ("status", "change_date") if newer.get(k)}
            )
        return row["source"], meta

    def eli_source(self, target, online=False, fetcher=None):
        """Official ELI links, and with online=True a fetch and comparison (S07)."""
        from tools import eli_source

        result = eli_source.source(self, target, online, fetcher)
        local = result.get("local") if isinstance(result.get("local"), dict) else {}
        return self._with_sync(result, local.get("eli") or result.get("eli"))

    def _sync_only(self, eli):
        """Relations of an act known only from the sync overlay: none in the base
        relations.sqlite, so the references listed by its own ELI record are given."""
        if not (self.sync and eli in self.sync.acts and eli in self.sync.new_titles):
            return None
        record = json.loads(self.sync.acts[eli]["record"])
        refs = {
            name: [r.get("id") for r in items if isinstance(r, dict)]
            for name, items in (record.get("references") or {}).items()
            if isinstance(items, list)
        }
        return {
            "eli": eli,
            "title": self.finder.titles.get(eli),
            "status": record.get("status"),
            "eli_record_references": refs,
            "relations_note": "Akt spoza wydania bazowego: lokalny graf relacji go "
            "nie obejmuje; eli_record_references to odesłania z jego rekordu ELI "
            "pobranego synchronizacją.",
            "sync": self.sync_info(eli),
        }

    def related(self, eli, limit=20, offset=0, relation=None):
        only = self._sync_only(eli)
        if only is not None:
            return {**only, "counts": {}, "total": 0, "offset": offset, "links": []}
        result = relations.related(self.links, eli, limit, offset, relation)
        return self._with_sync(result, eli)

    def version(self, eli):
        """Actual-version assessment (tools.versions). category is None for acts
        that are not amended originals; no category asserts current validity."""
        if eli not in self.finder.titles:
            raise ValueError(f"Unknown ELI {eli}")
        if self.sync and eli in self.sync.new_titles:  # not in the base release
            return self._with_sync(
                {
                    "eli": eli,
                    "category": None,
                    "explanation": "Akt pobrany synchronizacją z ELI po wydaniu bazowym: lokalna ocena wersji go nie obejmuje. Sprawdź źródło.",
                    "links": [{"label": "Akt w ELI", "url": versions.eli_url(eli)}],
                },
                eli,
            )
        if not self.versions.exists():
            raise ValueError("No versions.sqlite. Run python -m tools.versions RELEASE")
        found = versions.version(self.versions, eli)
        if found:
            return self._with_sync(found, eli)
        return self._with_sync(
            {
                "eli": eli,
                "category": None,
                "explanation": "Akt nie jest oznaczony jako pierwotna publikacja z późniejszymi zmianami, więc nie jest objęty oceną wersji. Sprawdź źródło.",
                "links": [{"label": "Akt w ELI", "url": versions.eli_url(eli)}],
            },
            eli,
        )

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
        if found.get("origin") == "sync":
            result["sync"] = {
                "text_from": "sync",
                "note": "Odesłania między jednostkami wyznaczono na tekście z wydania "
                "bazowego (po stałym unit_id); synchronizacja ich nie aktualizuje.",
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
        if self.sync:
            touched = sorted(
                {
                    r.get("eli")
                    for r in result["results"]
                    if r.get("eli") in self.sync.shadowed
                    or r.get("eli") in self.sync.amended
                }
            )
            if touched:
                result["sync"] = {
                    "acts": touched,
                    "note": "Znaleziska przeanalizowano na tekście z wydania bazowego; "
                    "te akty mają nowszy tekst lub zmianę z synchronizacji z ELI.",
                }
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
                if u.get("origin"):
                    entry["origin"] = u["origin"]
            provisions.append(entry)
        if self.sync and any(p.get("origin") == "sync" for p in provisions):
            out["sync"] = {
                "note": "Znalezisko przeanalizowano na tekście z wydania bazowego; "
                "jednostka jest teraz czytana z tekstu z synchronizacji z ELI (ten sam "
                "unit_id). Sprawdź, czy brzmienie się nie zmieniło.",
            }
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
        if self.sync:  # beta.3 U05: the text served and what sync knows
            for eli in elis:
                info = self.sync.act_info(eli)
                if info is None:
                    continue
                if eli in self.sync.with_text:
                    b = out.get(eli) or dict.fromkeys(
                        ("amended", "amendments", "notice", "notice_published",
                         "changes_after_notice")
                    )  # fmt: skip
                    variant = info.get("variant")
                    b["text"] = (
                        "consolidated"
                        if variant == "U"
                        else "original"
                        if variant == "O"
                        else "other"
                    )
                    b["category"] = None  # the version assessment is of the base text
                    out[eli] = b
                if eli in out:
                    out[eli]["sync"] = {
                        "text_from": info.get("text_from"),
                        "status": info.get("status"),
                        "amended_after_base": [
                            a["eli"] for a in info.get("amended_after_base_by", [])
                        ],
                        "synced": info["synced"],
                    }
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
            if self.sync:  # acts published after the base (overlay titles)
                kinds.update(self.sync.kinds)
            self._title_index = TitleIndex(self.finder.titles, kinds)
        return self._title_index

    def acts(self, query, limit=30, offset=0):
        """Acts by title, abbreviation (kpa, ppsa, ksh…) or ELI (tools.titles)."""
        result = self.title_index.search(query, limit, offset)
        self.badge(result["results"])
        if self.sync:
            for r in result["results"]:
                info = self.sync.act_info(r.get("eli"))
                if info:
                    r["status"] = info.get("status")
                    r["origin"] = (
                        "sync" if r.get("eli") in self.sync.new_titles else "base"
                    )
                    r["sync"] = info
        return result

    def outline(self, eli):
        """Every unit of an act in document order, compact, for jump-to-number."""
        if eli not in self.finder.titles:
            raise ValueError(f"Unknown ELI {eli}")
        with closing(units.ro(self.finder.units_db(eli))) as db:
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
        return self._with_sync(
            {
                "eli": eli,
                "title": self.finder.titles[eli],
                "total": len(rows),
                "units": rows,
            },
            eli,
        )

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
        only = self._sync_only(eli)
        if only is not None:
            record = json.loads(self.sync.acts[eli]["record"])
            events = [
                {"date": record.get(k), "type": t, "eli": eli, "local": True}
                for k, t in (("promulgation", "publication"),
                             ("entryIntoForce", "entry_into_force"))
                if record.get(k)
            ]  # fmt: skip
            return {
                **only,
                "events": events,
                "undated": [],
                "findings_without_date": [],
                "counts": {e["type"]: 1 for e in events},
                "badge": self.badges([eli]).get(eli),
            }
        result = timeline(
            self.links, eli, version, found, self.finder.titles, entry and entry[0]
        )
        result["badge"] = self.badges([eli]).get(eli)
        return self._with_sync(result, eli)

    def graph(self, eli, relation=None, direction="both", limit=40):
        """One act and its nearest ELI neighbours (tools.graph), capped at limit."""
        from tools.graph import graph

        only = self._sync_only(eli)
        if only is not None:
            centre = {
                "eli": eli,
                "title": only["title"],
                "local": True,
                "url": "https://eli.gov.pl/eli/" + eli + "/ogl",
            }
            return {
                **only,
                "kind": "act_graph",
                "relation": relation,
                "direction": direction,
                "limit": limit,
                "centre": centre,
                "nodes": [centre],
                "edges": [],
                "counts": {},
                "total": 0,
                "shown": 0,
                "truncated": False,
            }
        result = graph(self.links, eli, relation, direction, limit, self.finder.titles)
        return self._with_sync(result, eli)

    # D04 read functions shared by CLI and MCP (tools/records.py).
    def notice(self, eli, page=1):
        return self._with_sync(records.notice(self, eli, page), eli)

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
