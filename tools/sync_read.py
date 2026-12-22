"""Read side of the sync overlay (beta.3 U05): what Finder, Explorer, CLI, web and MCP
see of D/sync/ (tools/overlay.py) next to the signed base. Never writes anything.

The overlay is read only for the release of an installation (root = D/releases/<folder>)
when D/sync/ACTIVE names a generation and that generation passes the read checks
(files present, lookup.sqlite built from exactly these units.sqlite and acts.sqlite,
overlay rowids from overlay.FIRST_ROWID). A broken generation is ignored with a warning
(`load` returns it), so search keeps answering from the base.

Rules the readers follow (docs/BETA3.md, "Odczyt"):
- an act with units in the overlay is read from the overlay only: base units of these
  acts (FTS, vectors, addresses) are hidden (`shadowed`), so no act has two current
  copies; stable unit_ids carried by the overlay keep links and findings resolving;
- acts the overlay moves out of the default scope (repealed, expired) join the base
  history acts, which are left out unless history is asked for;
- acts published after the base are found by title and text, and by vectors when
  sync computed them for the generation (U09, tools/sync_vectors.py);
- data sync does not update (relations, versions, notices, unit references, findings)
  stays from the base and every answer touching a synced act says so (`caveats`);
- a base act amended by an act fetched by sync keeps its base wording and says that it
  was amended after the base release.
"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from tools import overlay

FIRST_ROWID = overlay.FIRST_ROWID
VARIANT_PL = {"U": "tekst ujednolicony (U)", "O": "tekst ogłoszony (O)"}
NO_VECTORS = (
    "Teksty pobrane synchronizacją nie mają wektorów: znajduje je tylko wyszukiwanie "
    "tekstowe (FTS5), a wyszukiwanie semantyczne obejmuje wyłącznie wydanie bazowe "
    "(bez aktów, których tekst zastąpiła synchronizacja)."
)
WITH_VECTORS = (
    "Teksty pobrane synchronizacją mają wektory ({done} z {total} jednostek, generacja "
    "{generation}): wyszukiwanie semantyczne obejmuje je razem z wydaniem bazowym."
)
SOME_VECTORS = (
    "Wektory ma {done} z {total} jednostek z synchronizacji (liczenie nie zostało "
    "dokończone; dokończy je kolejne sync --yes ze zmianami albo z --vectors-minutes 60). Pozostałe teksty z synchronizacji "
    "znajduje tylko wyszukiwanie tekstowe (FTS5)."
)
BASE_ONLY_DATA = (
    "relacje ELI, ocena wersji, obwieszczenia, odesłania między jednostkami i "
    "znaleziska pochodzą z wydania bazowego"
)


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def target_of(root):
    """Installation folder D of a release folder D/releases/<name>, else None."""
    root = Path(root).absolute()
    return root.parent.parent if root.parent.name == "releases" else None


def pl_date(stamp):
    """2026-12-21T09:05:06Z -> 21.12.2026 (None stays None)."""
    if not stamp or len(stamp) < 10:
        return stamp
    y, m, d = stamp[:10].split("-")
    return f"{d}.{m}.{y}"


def check(ov):
    """Read problems of an overlay generation (empty: usable)."""
    from tools.retrieval import fingerprint

    problems = []
    for path in (ov.acts_db, ov.units_db, ov.lookup_db):
        if not path.is_file():
            problems.append(f"missing {path.name}")
    if problems:
        return problems
    if ov.meta.get("text") != overlay.TEXT_RULES:
        return [OUTDATED]  # its Art. 211 may be Art. 21¹ and would hide the right one
    with closing(ro(ov.lookup_db)) as idx:
        tables = {
            n
            for (n,) in idx.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        meta = idx.execute("SELECT units,titles FROM metadata").fetchone()
    if not {"words", "words_current", "metadata"} <= tables:
        problems.append("lookup.sqlite without words/words_current")
    if meta is None or tuple(meta) != (
        fingerprint(ov.units_db),
        fingerprint(ov.acts_db),
    ):
        problems.append("lookup.sqlite does not match the overlay units/acts")
    with closing(ro(ov.units_db)) as db:
        low = db.execute("SELECT min(rowid) FROM units").fetchone()[0]
        ids = db.execute("SELECT count(*) FROM unit_ids").fetchone()[0]
        n = db.execute("SELECT count(*) FROM units").fetchone()[0]
    if low is not None and low < FIRST_ROWID:
        problems.append(f"overlay rowids below {FIRST_ROWID}")
    if ids < n:
        problems.append("overlay units without a stable unit_id")
    return problems


class SyncView:
    """The active overlay generation as the readers of one base release see it."""

    def __init__(self, ov, base_titles, base_as_of=None):
        self.ov = ov
        self.generation = ov.generation
        self.units = ov.units_db
        self.lookup = ov.lookup_db
        self.acts = ov.acts
        self.state = ov.state or {}
        self.created = ov.meta.get("created")
        self.base_as_of = base_as_of or (ov.meta.get("base") or {}).get("as_of")
        self.base_matches = ov.base_matches
        base = set(base_titles)
        self.with_text = set(ov.with_text)
        # Recomputed against the release actually read (not the stored in_base column),
        # so a newer base never gets a second current copy of an act.
        self.shadowed = {e for e in self.with_text if e in base}
        self.new_titles = {
            e: r["title"]
            for e, r in ov.acts.items()
            if e not in base and r["scope"] != "outside"
        }
        self.kinds = {e: ov.acts[e]["kind"] for e in self.new_titles}
        self.history = set(ov.history)
        self.current = set(ov.current)
        self._vectors, self._units_sha, self.vectors_problem = None, None, None
        self.amended = {}  # {amended eli: [(amending eli, date), ...]}
        with closing(ro(ov.acts_db)) as db:
            for amending, amended, when in db.execute(
                "SELECT amending,amended,date FROM amendments WHERE local<>'absent'"
                " ORDER BY amended,amending"
            ):
                if amending in ov.acts:
                    self.amended.setdefault(amended, []).append((amending, when))

    # ------------------------------------------------------------------ dates, acts

    @property
    def synced(self):
        """Date of the active generation (when its texts were fetched from ELI)."""
        return self.created

    def block(self):
        """Compact description for result lists (find, coverage)."""
        return {
            "active": True,
            "generation": self.generation,
            "generation_created": self.created,
            "last_success": self.state.get("last_success"),
            "last_check": self.state.get("last_check"),
            "base_as_of": self.base_as_of,
            "base_matches": self.base_matches,
            "acts_with_synced_text": len(self.with_text),
            "base_acts_replaced": len(self.shadowed),
            "new_acts": len(self.new_titles),
            "moved_to_history": len(self.history),
            "amended_after_base": len(self.amended),
        }

    # ------------------------------------------------------------------ vectors (U09)

    def vector_index(self, vectors):
        """OverlayVectors of this generation usable with the attached base index
        (same Ollama model, digest and dimension), else None; the reason why not is
        kept for the semantic note."""
        from tools import sync_vectors

        self.vectors_problem = None
        model = getattr(vectors, "model", None)
        if not model:
            self.vectors_problem = "no_base_index"
            return None
        if (
            self._vectors is None
            or self._vectors != (model, self._vectors[1])
            or (self._vectors[1] is None)
        ):
            index = None
            for path in sorted(self.ov.path.glob("*.sqlite")):
                if path.name in ("acts.sqlite", "units.sqlite", "lookup.sqlite"):
                    continue
                try:
                    candidate = sync_vectors.OverlayVectors(path, self.units_sha)
                except (OSError, ValueError, KeyError, sqlite3.Error):
                    continue
                if (candidate.name, candidate.hash, candidate.dim) == tuple(model):
                    index = candidate
                    break
            self._vectors = (model, index)
        if self._vectors[1] is None:
            self.vectors_problem = "not_computed"
        return self._vectors[1]

    @property
    def units_sha(self):
        if self._units_sha is None:
            from tools.retrieval import fingerprint

            self._units_sha = fingerprint(self.units)
        return self._units_sha

    def vectors_note(self, index):
        """(semantic note, vectors block) for semantic and hybrid results."""
        with closing(ro(self.units)) as db:
            total = db.execute("SELECT count(*) FROM units").fetchone()[0]
            if index is None:
                return NO_VECTORS, {"units": total, "units_with_vectors": 0}
            have = index.unit_rids()
            missing = sorted(
                {
                    eli
                    for rid, eli in db.execute("SELECT rowid,eli FROM units")
                    if rid not in have
                }
            )
        block = {
            "units": total,
            "units_with_vectors": len(have),
            "complete": index.done,
        }
        if missing:
            block["acts_without_vectors"] = missing[:20]
        text = WITH_VECTORS if len(have) >= total else SOME_VECTORS
        return text.format(
            done=len(have), total=total, generation=self.generation
        ), block

    def text_here(self, eli):
        return eli in self.with_text

    def caveats(self, eli):
        row = self.acts.get(eli)
        when = pl_date(self.synced)
        base = pl_date(self.base_as_of)
        out = []
        if row and eli in self.with_text:
            kind = VARIANT_PL.get(row["variant"], "tekst")
            if eli in self.shadowed:
                out.append(
                    f"Akt zsynchronizowany z ELI {when}: {kind} z synchronizacji zastępuje "
                    f"tekst z wydania bazowego ({base}); {BASE_ONLY_DATA}."
                )
            else:
                out.append(
                    f"Akt opublikowany po wydaniu bazowym ({base}), pobrany "
                    f"synchronizacją z ELI {when} ({kind}). Relacje ELI, ocena wersji, "
                    "obwieszczenia i odesłania między jednostkami nie są dla niego "
                    "dostępne lokalnie."
                )
        elif row and row["in_base"] == "absent" and eli not in self.with_text:
            pending = json.loads(row["pending"]) if row["pending"] else None
            reason = (
                "dokument bez warstwy tekstowej (needs_ocr), czeka w kolejce ponowień"
                if row["text_state"] == "needs_ocr"
                else "pobranie nie powiodło się, czeka w kolejce ponowień"
                if row["text_state"] == "failed" or pending
                else "ELI nie udostępniło jeszcze pliku PDF"
            )
            out.append(
                f"Akt znany z synchronizacji z ELI {when}, bez tekstu lokalnie: {reason}."
            )
        if row and row["in_base"] != "absent" and eli in self.history:
            out.append(
                f"Według ELI (synchronizacja {when}) status: {row['status']}. Akt "
                "poza domyślnym zakresem wyszukiwania (historia)."
            )
        if eli in self.amended:
            by = ", ".join(
                a + (f" (data zmiany w ELI: {d})" if d else "")
                for a, d in self.amended[eli]
            )
            if eli in self.with_text:
                out.append(
                    f"Zmieniony po wydaniu bazowym aktem {by}; tekst z synchronizacji "
                    "może nie obejmować tej zmiany, dopóki ELI nie udostępni nowego "
                    "tekstu ujednoliconego."
                )
            else:
                out.append(
                    f"Zmieniony po wydaniu bazowym aktem {by}, tekst w bazie sprzed "
                    "zmiany."
                )
        return out

    def act_info(self, eli):
        """Sync block of one act, or None when the overlay says nothing about it."""
        row = self.acts.get(eli)
        if row is None and eli not in self.amended:
            return None
        out = {"generation": self.generation, "synced": self.synced}
        if row is not None:
            out.update(
                text_from="sync"
                if eli in self.with_text
                else "base"
                if row["in_base"] != "absent"
                else None,
                text_state=row["text_state"],
                variant=row["variant"] if eli in self.with_text else None,
                status=row["status"],
                scope=row["scope"],
                eli_change_date=row["change_date"],
                new_after_base=eli not in self.shadowed and row["in_base"] == "absent",
            )
        if eli in self.amended:
            out["amended_after_base_by"] = [
                {"eli": a, "date": d} for a, d in self.amended[eli]
            ]
        out["caveats"] = self.caveats(eli)
        return out

    def record(self, eli):
        """(source, metadata dict, title) of an act from the overlay, or None."""
        row = self.acts.get(eli)
        if row is None:
            return None
        return row["source"], json.loads(row["metadata"] or "{}"), row["title"]

    # ------------------------------------------------------------------ units

    def has_fragment(self, fid):
        with closing(ro(self.units)) as db:
            return bool(db.execute("SELECT 1 FROM units WHERE id=?", (fid,)).fetchone())

    def identity(self, fragment_ids):
        """{fragment id: (unit_id, revision_id, match, confidence)} of overlay units."""
        ids = list(dict.fromkeys(i for i in fragment_ids if i))
        if not ids:
            return {}
        out = {}
        with closing(ro(self.units)) as db:
            for i in range(0, len(ids), 500):
                part = ids[i : i + 500]
                marks = ",".join("?" * len(part))
                for r in db.execute(
                    "SELECT id,unit_id,revision_id,match,confidence FROM unit_ids"
                    f" WHERE id IN ({marks})",
                    part,
                ):
                    out[r[0]] = tuple(r[1:])
        return out

    def fragment_of(self, unit_id):
        with closing(ro(self.units)) as db:
            row = db.execute(
                "SELECT id FROM unit_ids WHERE unit_id=?", (unit_id,)
            ).fetchone()
        return row[0] if row else None

    def retired(self, unit_id):
        with closing(ro(self.units)) as db:
            row = db.execute(
                "SELECT * FROM retired_units WHERE unit_id=?", (unit_id,)
            ).fetchone()
        return dict(row) if row else None

    def elis(self, rowids):
        rowids = list(rowids)
        if not rowids:
            return {}
        out = {}
        with closing(ro(self.units)) as db:
            for i in range(0, len(rowids), 500):
                part = rowids[i : i + 500]
                marks = ",".join("?" * len(part))
                out.update(
                    db.execute(
                        f"SELECT rowid,eli FROM units WHERE rowid IN ({marks})", part
                    )
                )
        return out


OUTDATED = "texts read by an earlier program version"


def _warning(name, problems):
    if problems == [OUTDATED]:
        return {
            "code": "sync_overlay_outdated",
            "generation": name,
            "message": (
                "Zmiany pobrane wcześniej z ELI są pominięte, bo starsza wersja programu "
                "spłaszczała w nich numery (art. 21¹ jako 211). Wyniki pochodzą z wydania "
                "bazowego. Synchronizacja pobierze te teksty jeszcze raz (ok. minuty): "
                "lexscope.py sync --yes --target D."
            ),
            "problems": problems,
        }
    return {
        "code": "sync_overlay_ignored",
        "generation": name,
        "message": (
            f"Nakładka synchronizacji {name or ''} jest niespójna i została pominięta: "
            "wyniki pochodzą tylko z wydania bazowego. Naprawa: lexscope.py sync "
            "--rollback --target D (poprzednia generacja) albo lexscope.py sync --yes "
            "--target D."
        ).replace("  ", " "),
        "problems": [str(p)[:200] for p in problems[:5]],
    }


def load(root, base_titles, base_as_of=None):
    """(SyncView or None, warning dict or None) for the release folder root."""
    target = target_of(root)
    if target is None:
        return None, None
    store = overlay.Store(target)
    if not store.marker.is_file():
        return None, None
    try:
        named = store.marker.read_text(encoding="utf-8").strip()
    except OSError as e:
        return None, _warning(None, [f"ACTIVE unreadable: {type(e).__name__}"])
    if not named:  # rolled back to the base alone
        return None, None
    name = store.active_name()
    if name is None:
        return None, _warning(named[:40], ["ACTIVE names a missing generation"])
    try:
        ov = overlay.Overlay(store, name, Path(root))
        problems = check(ov)
        view = None if problems else SyncView(ov, base_titles, base_as_of)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as e:
        problems, view = [f"{type(e).__name__}: {e}"], None
    if problems:
        return None, _warning(name, problems)
    return view, None


def summary(root=None, target=None):
    """Local sync state for coverage, status, doctor and MCP get_sync_status: dates
    kept apart (base release as_of, generation created, last successful sync, last ELI
    check), counts and the retry queue. Reads only; no network."""
    if target is None and root is not None:
        target = target_of(root)
    if target is None:
        return {
            "available": False,
            "installation": False,
            "note": "Czytany katalog nie jest instalacją (D/releases/<wydanie>): "
            "synchronizacja z ELI dotyczy tylko instalacji użytkownika.",
        }
    target = Path(target)
    try:
        st = overlay.status(target)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as e:
        # the active generation cannot be read: readers ignore it (see load)
        return {
            "available": False,
            "installation": True,
            "read_check": "ignored",
            "warning": _warning(
                overlay.Store(target).active_name(), [f"{type(e).__name__}: {e}"]
            ),
        }
    if not st.get("ok"):
        return {
            "available": False,
            "installation": (target / "releases").is_dir(),
            "error": st.get("error"),
        }
    retry = st.get("retry") or []
    reasons = {}
    for r in retry:
        reasons[r.get("reason") or "unknown"] = reasons.get(r.get("reason"), 0) + 1
    out = {
        "available": True,
        "installation": True,
        "dates": {
            "base_as_of": st["base"]["as_of"],
            "overlay_generation_created": (st.get("overlay") or {}).get("created"),
            "last_successful_sync": st.get("last_success"),
            "last_eli_check": st.get("last_check"),
            "eli_cursor": st.get("cursor"),
        },
        "dates_note": (
            "Daty są rozdzielne: base_as_of to stan wydania bazowego, "
            "overlay_generation_created to utworzenie aktywnej generacji nakładki, "
            "last_successful_sync to ostatnie udane polecenie sync (także bez zmian), "
            "last_eli_check to ostatnie sprawdzenie kanału zmian ELI przez CLI (sync "
            "--check albo sync; narzędzie MCP check_law_changes go nie zapisuje), "
            "eli_cursor to najnowsza data zmiany (changeDate) ELI przetworzona lokalnie."
        ),
        "base": st["base"],
        "overlay": st.get("overlay"),
        "generations": st.get("generations"),
        "retry_queue": {
            "total": len(retry),
            "by_reason": reasons,
            "items": retry[:20],
        },
        "last_run": st.get("last_run"),
        "disk_bytes": st.get("disk_bytes"),
        "message": st.get("message"),
    }
    # the read check of the active generation, as Finder sees it
    if st.get("overlay"):
        store = overlay.Store(target)
        name = store.active_name()
        try:
            ov = overlay.Overlay(store, name, store.base_dir())
            problems = check(ov)
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError) as e:
            problems = [f"{type(e).__name__}: {e}"]
        except overlay.Problem as e:
            problems = [str(e)]
        out["read_check"] = "ok" if not problems else "ignored"
        if problems:
            out["warning"] = _warning(name, problems)
    else:
        out["read_check"] = "no_overlay"
    return out
