"""ELI changes feed and classification against the local base and overlay (beta.3, U03).

`GET https://eli.gov.pl/api/changes/acts?since=YYYY-MM-DDTHH:MM:SS&limit=500&offset=N`
returns full act records sorted by changeDate (Polish local time, no zone). Both
journals (DU, MP) appear and old acts move too (status, references, keywords). Only DU
records are kept. A moved changeDate says that *something* in the record changed: it is
never read as a change of the text. Only a new file in `texts` (U) or a new notice
reference says that, and only the downloaded file proves it (tools/overlay.py compares
SHA-256).

Client: fixed host eli.gov.pl, fixed path templates, no redirects, a size cap per kind,
at least `interval` seconds between requests, Retry-After and backoff on 429/5xx, short
retries on connection errors, an optional request budget. Errors carry a stable `code`:
eli_unreachable (no network, DNS, timeout), eli_refused (HTTP 403/429 beyond retries),
eli_error (other HTTP status), bad_response (not JSON, wrong act, not a PDF),
budget_exhausted. Tests pass `transport` (url, cap, accept) -> bytes and `sleep`.

classify(items, base, overlay) returns one change per act (the latest record), with
kind in KINDS, the dates kept apart, the official link, amended and repealed acts with
their local presence, the local presence of the act itself and the text action the
sync would take (fetch, recheck_u or none). Base reads a release folder read-only.
"""

import functools
import hashlib
import json
import re
import sqlite3
import ssl
import time
from collections import Counter
from contextlib import closing, suppress
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from tools.audit_acts import CONSTITUTION, STATUSES, TYPES

API = "https://eli.gov.pl/api/"
PAGE = "https://eli.gov.pl/eli/{eli}/ogl"
USER_AGENT = "LexScope sync (on user request)"
FEED_LIMIT = 500  # maximum page size of /changes/acts
FEED_SHIFT = 86_400  # seconds: the feed query starts up to a day early (Client.changes)
ELI_RE = re.compile(r"DU/(\d{4})/([1-9]\d{0,5})")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.pdf")
CAPS = {"feed": 60_000_000, "pdf": 300_000_000}
TIMEOUT = 60.0
STAMP = "%Y-%m-%dT%H:%M:%S"
# Kinds in display order; the first matching one is the primary kind of a change.
KINDS = (
    "new_act",
    "new_amending_act",
    "new_regulation",
    "repealed",
    "status_changed",
    "new_unified_text",
    "metadata_only",
)
NEW_KINDS = KINDS[:3]
REPEALED = ("uchylony", "uznany za uchylony", "wygaśnięcie aktu")
AMENDING_TITLE = re.compile(
    r"\b(o zmianie|zmieniając[aey]|w sprawie zmiany)\b", re.IGNORECASE
)
NEW_WINDOW = 60  # days before the base date within which an unknown act counts as new
NOTE_AMENDING = (
    "Akt zmieniający nie ujednolica tekstu aktu zmienianego: w lokalnej bazie akt "
    "zmieniany zostaje w brzmieniu sprzed zmiany, dopóki ELI nie udostępni nowego "
    "tekstu ujednoliconego (U)."
)
NOTE_CHANGE_DATE = (
    "Data zmiany w ELI (changeDate) przesuwa się także przy samych metadanych "
    "(słowa kluczowe, odesłania). Nie oznacza zmiany tekstu."
)


class SyncError(Exception):
    code = "error"
    retryable = True

    def __init__(self, message, code=None, status=None):
        super().__init__(message)
        self.code = code or self.code
        self.status = status


class SourceUnavailable(SyncError):
    code = "eli_unreachable"


class SourceRefused(SyncError):
    code = "eli_refused"


class BadResponse(SyncError):
    code = "bad_response"


class BudgetExhausted(SyncError):
    code = "budget_exhausted"


class HttpStatus(Exception):
    """Raised by transports for a non-2xx answer."""

    def __init__(self, status, retry_after=None):
        super().__init__(f"HTTP {status}")
        self.status, self.retry_after = status, retry_after


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@functools.cache
def tls_context():
    """System trust store plus the certifi bundle when it is installed.

    Windows adds a root to its store only when CryptoAPI first validates a chain that needs
    it (automatic root update); OpenSSL never triggers that. On a Windows 11 that had not
    seen a Certum site, eli.gov.pl (Certum EC-384 CA) failed with CERTIFICATE_VERIFY_FAILED
    (U11). certifi is installed with mcp (httpx), so the union costs no new dependency.
    One shared context per process."""
    ctx = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return ctx
    with suppress(OSError, ValueError, ssl.SSLError):
        ctx.load_verify_locations(cafile=certifi.where())
    return ctx


def urllib_transport(url, cap, accept):
    if not url.startswith(API):
        raise ValueError("only the official ELI API is allowed")
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=tls_context()))
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    try:
        with opener.open(req, timeout=TIMEOUT) as res:
            if res.geturl() != url:
                raise HttpStatus(310)
            length = res.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > cap:
                raise BadResponse(f"response over {cap} bytes")
            parts, size = [], 0
            while chunk := res.read(1 << 16):
                size += len(chunk)
                if size > cap:
                    raise BadResponse(f"response over {cap} bytes")
                parts.append(chunk)
            return b"".join(parts)
    except HTTPError as e:
        value = e.headers.get("Retry-After") if e.headers else None
        try:
            wait = float(value) if value is not None else None
        except ValueError:
            wait = None
        raise HttpStatus(e.code, wait) from None


class Client:
    """Polite GET client for the ELI API. cost: requests, bytes, errors, retries."""

    def __init__(
        self,
        transport=None,
        interval=0.35,
        max_requests=None,
        sleep=time.sleep,
        clock=time.monotonic,
        max_wait=120,
        log=None,
        wall=time.time,
    ):
        self.transport = transport or urllib_transport
        self.interval, self.max_requests, self.max_wait = (
            interval,
            max_requests,
            max_wait,
        )
        self.sleep, self.clock, self.log, self.wall = sleep, clock, log, wall
        self.cost = Counter()
        self.urls = []
        self._last = None

    def _pause(self):
        if self._last is not None:
            wait = self._last + self.interval - self.clock()
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()

    def get(self, url, cap, accept):
        if self.max_requests is not None and self.cost["requests"] >= self.max_requests:
            raise BudgetExhausted(
                f"request budget of {self.max_requests} spent; the same command resumes"
            )
        self.cost["requests"] += 1
        self.urls.append(url)
        for attempt in range(5):
            self._pause()
            try:
                data = self.transport(url, cap, accept)
            except HttpStatus as e:
                self.cost["errors"] += 1
                transient = e.status in (429, 500, 502, 503, 504)
                if not transient or attempt == 4:
                    if e.status in (403, 429):
                        self.cost["refusals"] += 1
                        raise SourceRefused(
                            f"ELI refused the request (HTTP {e.status})",
                            status=e.status,
                        ) from None
                    raise SyncError(
                        f"ELI answered HTTP {e.status}", "eli_error", e.status
                    ) from None
                if e.retry_after is not None and e.retry_after > self.max_wait:
                    self.cost["refusals"] += 1
                    raise SourceRefused(
                        f"ELI asked to wait {e.retry_after:.0f} s (HTTP {e.status})",
                        status=e.status,
                    ) from None
                self.cost["retries"] += 1
                self.sleep(max(e.retry_after or 0, 5 * (attempt + 1)))
                continue
            except (URLError, TimeoutError, ConnectionError, OSError) as e:
                self.cost["errors"] += 1
                if isinstance(getattr(e, "reason", e), ssl.SSLCertVerificationError):
                    raise SourceUnavailable(  # a retry gives the same answer
                        f"eli.gov.pl TLS certificate not verified ({e})"
                    ) from None
                if attempt >= 2:
                    raise SourceUnavailable(
                        f"eli.gov.pl is unreachable ({type(e).__name__}: {e})"
                    ) from None
                self.cost["retries"] += 1
                self.sleep(2.0 * (attempt + 1))
                continue
            self.cost["bytes"] += len(data)
            return data
        raise SourceUnavailable("eli.gov.pl is unreachable")

    def changes(self, since, limit=FEED_LIMIT):
        """All DU and MP records changed since `since` (str), oldest first.

        eli.gov.pl keeps the answer of /changes/acts per URL for hours (U10, 21.12.2026: the
        same URL answered with a feed two hours old, a shifted `since` with the fresh one),
        and every installation of one base release asks with the same `since`. So the
        query starts up to a day earlier, by a shift that changes every second (wall
        clock modulo FEED_SHIFT), and records older than `since` are dropped here: the
        same records as a query from `since`, from a URL nobody asked for recently."""
        shift = int(self.wall()) % FEED_SHIFT
        asked = (parse(since) - timedelta(seconds=shift)).strftime(STAMP)
        items, offset, total, restarted = [], 0, None, False
        while True:
            query = urlencode({"since": asked, "limit": limit, "offset": offset})
            raw = self.get(
                f"{API}changes/acts?{query}", CAPS["feed"], "application/json"
            )
            try:
                page = json.loads(raw)
                batch = page["items"]
                count = int(page.get("totalCount", page.get("count", len(batch))))
            except (ValueError, KeyError, TypeError):
                raise BadResponse("the ELI changes feed did not return JSON") from None
            if total is not None and count != total and not restarted:
                # the feed moved while paging: read it again once from the start
                items, offset, total, restarted = [], 0, None, True
                continue
            total = count
            items.extend(batch)
            offset += len(batch)
            if self.log:
                self.log(f"Kanał zmian ELI: {offset} z {total} pozycji")
            if not batch or offset >= total:
                break
        start = parse(since)
        items = [
            i
            for i in items
            if not isinstance(i, dict)
            or not i.get("changeDate")
            or _after(i["changeDate"], start)
        ]
        return items, {
            "since": since,
            "asked_since": asked,
            "total": total,
            "pages_restarted": restarted,
        }

    def pdf(self, eli, variant, file_name):
        if not ELI_RE.fullmatch(eli) or variant not in ("O", "U"):
            raise ValueError(f"unsupported ELI text {eli} {variant}")
        if not FILE_RE.fullmatch(file_name or ""):
            raise BadResponse(f"unexpected file name {file_name!r} for {eli}")
        url = f"{API}acts/{eli}/text/{variant}/{quote(file_name, safe='')}"
        raw = self.get(url, CAPS["pdf"], "application/pdf")
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
            raise BadResponse(f"{eli} {variant}: not a complete PDF ({len(raw)} bytes)")
        return raw


# Time stamps -----------------------------------------------------------------------------


def parse(stamp):
    return datetime.strptime(stamp[:19], STAMP)


def _after(stamp, start):
    """changeDate at or after start; an unreadable stamp is kept (classify decides)."""
    try:
        return parse(str(stamp)) >= start
    except ValueError:
        return True


def cursor_cap(now=None):
    """The newest changeDate the sync cursor may take: tomorrow (UTC).

    On 21.12.2026 the feed carried DU/2016/64 with changeDate 2027-12-18T00:00:00. As the
    cursor it would have hidden every later change for a year (U11). Such a record is still
    classified and fetched; it only does not move the cursor."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    return (now + timedelta(days=1)).strftime(STAMP)


def since_from(cursor, margin_days=1.0):
    return (parse(cursor) - timedelta(days=margin_days)).strftime(STAMP)


# Local base (read-only) -------------------------------------------------------------------


def ro(path):
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Base:
    """What the signed base release knows, read once and never written."""

    def __init__(self, root):
        self.root = Path(root)
        self.acts = {}
        with closing(ro(self.root / "acts.sqlite")) as db:
            meta = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
                meta = dict(db.execute("SELECT key,value FROM meta").fetchall())
            for row in db.execute(
                "SELECT eli,kind,title,source,pdf_sha256,text_sha256,metadata FROM acts"
            ):
                m = json.loads(row["metadata"] or "{}")
                self.acts[row["eli"]] = {
                    "kind": row["kind"],
                    "title": row["title"],
                    "source": row["source"],
                    "pdf_sha256": row["pdf_sha256"],
                    "text_sha256": row["text_sha256"],
                    "status": m.get("status"),
                    "change_date": m.get("change_date"),
                    "promulgation": m.get("promulgation"),
                    "scope": "history" if m.get("scope") == "history" else "current",
                    "pdf_size": m.get("pdf_size"),
                }
        self.meta = meta
        self.history_kinds = {
            a["kind"] for a in self.acts.values() if a["scope"] == "history"
        }
        self.nodes, self.notices = {}, {}
        rel = self.root / "relations.sqlite"
        if rel.is_file():
            with closing(ro(rel)) as db:
                self.nodes = dict(db.execute("SELECT eli,status FROM nodes").fetchall())
                for src, dst in db.execute(
                    "SELECT src,dst FROM edges WHERE rel='Inf. o tekście jednolitym'"
                ):
                    self.notices.setdefault(src, set()).add(dst)
        stamps = [a["change_date"] for a in self.acts.values() if a["change_date"]]
        as_of = meta.get("as_of")
        if not as_of and (self.root / "sync.json").is_file():
            as_of = json.loads((self.root / "sync.json").read_text()).get("as_of")
        self.as_of = as_of
        self.cursor = (
            max(stamps) if stamps else (f"{as_of}T00:00:00" if as_of else None)
        )

    def binding(self):
        """Identity of the base: overlay entries are valid only against this base."""
        lite = self.root / "lite.json"
        files = {}
        if lite.is_file():
            files = json.loads(lite.read_text(encoding="utf-8")).get("files", {})
        out = {"folder": self.root.name, "release": self.meta.get("release")}
        for name in ("acts.sqlite", "units.sqlite"):
            entry = files.get(name) or {}
            out[name.split(".")[0] + "_sha256"] = entry.get("sha256") or sha_file(
                self.root / name
            )
        out["as_of"] = self.as_of
        return out

    def local(self, eli):
        act = self.acts.get(eli)
        return act["scope"] if act else "absent"

    def known(self, eli):
        return eli in self.acts or eli in self.nodes

    def title(self, eli):
        act = self.acts.get(eli)
        return act["title"] if act else None


# Classification ---------------------------------------------------------------------------


def link(eli):
    return PAGE.format(eli=eli)


def act_kind(item):
    if item.get("ELI") == CONSTITUTION:
        return "constitution"
    return TYPES.get(item.get("type"))


def pdf_files(item):
    return {
        t.get("type"): t.get("fileName")
        for t in item.get("texts") or []
        if str(t.get("fileName", "")).lower().endswith(".pdf")
    }


def repealed(status):
    return bool(status) and (status in REPEALED or status.startswith("nieobowiązujący"))


def refs(item, *names):
    out = []
    for name in names:
        for r in (item.get("references") or {}).get(name) or []:
            if isinstance(r, dict) and r.get("id"):
                out.append(r)
    return out


def latest(items):
    """DU records only, the newest record of each act, oldest first."""
    best = {}
    for item in items:
        eli = item.get("ELI") or ""
        if item.get("publisher") != "DU" or not ELI_RE.fullmatch(eli):
            continue
        if eli not in best or (item.get("changeDate") or "") >= (
            best[eli].get("changeDate") or ""
        ):
            best[eli] = item
    return sorted(best.values(), key=lambda i: (i.get("changeDate") or "", i["ELI"]))


def reference(eli, base, overlay):
    """Previous local state of an act: overlay record, else base row, else node."""
    prev = (overlay or {}).get(eli)
    b = base.acts.get(eli)
    if prev:
        return {
            "where": "overlay",
            "status": prev.get("status"),
            "change_date": prev.get("change_date"),
            "variant": prev.get("variant"),
            "pdf_sha256": prev.get("pdf_sha256"),
            "notices": set(prev.get("notices") or ()),
            "has_text": bool(prev.get("has_text")) or bool(b),
            "new": bool(prev.get("new")),
        }
    if b:
        src = b["source"] or ""
        return {
            "where": "base",
            "status": b["status"],
            "change_date": b["change_date"],
            "variant": "U" if src.endswith("-U.pdf") else "O" if src else None,
            "pdf_sha256": b["pdf_sha256"],
            "notices": base.notices.get(eli, set()),
            "has_text": bool(b["text_sha256"]),
            "new": False,
        }
    if eli in base.nodes:
        return {"where": "node", "status": base.nodes[eli], "notices": set()}
    return None


def is_new(item, base):
    """Published after the base: unknown to the base and recent."""
    if base.known(item["ELI"]):
        return False
    prom = item.get("promulgation") or item.get("announcementDate")
    if not prom or not base.as_of:
        return True
    limit = date.fromisoformat(base.as_of) - timedelta(days=NEW_WINDOW)
    return date.fromisoformat(prom[:10]) >= limit


def scope_of(item, has_local, base):
    """current / history / outside following the base selection (audit_acts): the
    default statuses, history only for kinds the base keeps history of."""
    status, kind = item.get("status"), act_kind(item)
    if has_local:
        return "current" if status in STATUSES else "history"
    if kind is None:
        return "outside"
    if status in STATUSES:
        return "current"
    return "history" if kind in base.history_kinds else "outside"


def describe_refs(entries, base, overlay):
    out = []
    for r in entries:
        eli = r["id"]
        where = base.local(eli)
        if where == "absent" and eli in (overlay or {}):
            where = "overlay"
        out.append(
            {
                "eli": eli,
                "date": r.get("date"),
                "local": where,
                "title": base.title(eli)
                or ((overlay or {}).get(eli) or {}).get("title"),
            }
        )
    return out


def classify(items, base, overlay=None):
    """One change per act. overlay: {eli: record} of the active generation (or {})."""
    overlay = overlay or {}
    out = []
    for item in latest(items):
        eli = item["ELI"]
        ref = reference(eli, base, overlay)
        has_local = ref is not None and ref["where"] in ("overlay", "base")
        scope = scope_of(item, has_local, base)
        files = pdf_files(item)
        status = item.get("status")
        kinds = []
        first_time = ref is None or ref["where"] == "node"
        amends = describe_refs(refs(item, "Akty zmienione"), base, overlay)
        if first_time and ref is None and is_new(item, base):
            if amends or AMENDING_TITLE.search(item.get("title") or ""):
                kinds.append("new_amending_act")
            elif item.get("type") == "Rozporządzenie":
                kinds.append("new_regulation")
            else:
                kinds.append("new_act")
        previous = ref.get("status") if ref else None
        if previous is not None and previous != status:
            kinds.append("repealed" if repealed(status) else "status_changed")
        notices = {r["id"] for r in refs(item, "Inf. o tekście jednolitym")}
        new_notices = sorted(notices - ref["notices"]) if has_local else []
        new_u = "U" in files and has_local and ref.get("variant") == "O"
        if has_local and (new_notices or new_u):
            kinds.append("new_unified_text")
        if not kinds:
            kinds.append("metadata_only")
        # Text action, following fetch_one: U when ELI has it, else O.
        want = "U" if "U" in files else "O" if "O" in files else None
        action = None
        if scope != "outside" and want:
            missing = not has_local or not ref.get("has_text") or not ref.get("variant")
            if missing or (want == "U" and ref.get("variant") == "O"):
                action = "fetch"
            elif want == "U" and ref.get("change_date") != item.get("changeDate"):
                action = "recheck_u"
        kinds.sort(key=KINDS.index)
        out.append(
            {
                "eli": eli,
                "kind": kinds[0],
                "kinds": kinds,
                "title": item.get("title"),
                "type": item.get("type"),
                "act_kind": act_kind(item),
                "status": status,
                "previous_status": previous,
                "in_force": item.get("inForce"),
                "scope": scope,
                "local": ref["where"] if has_local else "known" if ref else "absent",
                "dates": {
                    "promulgation": item.get("promulgation"),
                    "announcement_date": item.get("announcementDate"),
                    "entry_into_force": item.get("entryIntoForce"),
                    "valid_from": item.get("validFrom"),
                    "repeal_date": item.get("repealDate"),
                    "change_date": item.get("changeDate"),
                },
                "link": link(eli),
                "amends": amends,
                "repeals": describe_refs(
                    refs(item, "Akty uchylone", "Akty uznane za uchylone"),
                    base,
                    overlay,
                ),
                "unified_text_for": [
                    r["id"] for r in refs(item, "Tekst jednolity dla aktu")
                ],
                "new_notices": new_notices,
                "files": {k: v for k, v in files.items() if k in ("O", "U")},
                "text": {
                    "action": action,
                    "variant": want if action else None,
                    "file": files.get(want) if action else None,
                },
                "record": item,
            }
        )
    out.sort(key=lambda c: (KINDS.index(c["kind"]), c["eli"]))
    return out


def counts(changes):
    by = Counter(c["kind"] for c in changes)
    return {k: by[k] for k in KINDS if by[k]}


def public(change):
    """A change without the raw ELI record (for JSON output and reports)."""
    return {k: v for k, v in change.items() if k != "record"}
