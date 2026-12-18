"""EXPERIMENTAL: JuDDGES from Hugging Face on demand, on the user's computer (S09).

    python lexscope.py sync judgments --source juddges-pl-nsa --target DIR --download \
        --dry-run [--json]
    python lexscope.py sync judgments --source juddges-pl-nsa --target DIR --download \
        --accept-unverified-terms juddges-pl-nsa [--non-interactive] [--json] \
        [--limit N] [--years RRRR-RRRR] [--keep-parts] [--index]
    python lexscope.py sync judgments --source juddges-pl-nsa --target DIR --remove

The local import (`--parquet`) stays as it was. `--download` fetches the Parquet parts of
one pinned revision listed in tools/juddges_hf.json (repo, commit sha, path, size and the
LFS SHA-256 of every part, read from public Hugging Face metadata). Before any transfer
the user sees the revision, the licence and terms, the source limitations, the number of
parts, the total size and the expected disk space; --dry-run stops there without
creating anything or opening a socket. The transfer needs the per-source opt-in and, on a
terminal without --non-interactive, a typed confirmation. Nothing here runs from `setup`.

Streaming: parts are fetched one at a time into DIR/<source>/download/<revision>/ as
`<part>.part`, resumed with HTTP Range after an interruption, checked against the pinned
size and SHA-256, renamed, imported into DIR/<source>/segment.sqlite by the existing
Parquet importer (cursor per row batch) and deleted unless --keep-parts. A corrupted part
is deleted and never imported. `--index` then updates DIR/_index (tools/user_judgments.py).
Requests go only to huggingface.co (redirects only to https *.huggingface.co / *.hf.co),
without cookies, tokens or user data and with a generic User-Agent. Tested on synthetic
Parquet and a local HTTP server only; the base URL can be replaced by tests only.
"""

import errno
import hashlib
import json
import os
import shutil
import sys
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from tools import judgment_sources as js

MANIFEST = Path(__file__).with_name("juddges_hf.json")
HF_BASE = "https://huggingface.co"
USER_AGENT = "lexscope/0.1 (dataset download)"
ALLOWED_HOSTS = ("huggingface.co", "hf.co")
CHUNK = 1 << 20
RESERVE = 64 << 20  # bytes kept free besides the part and its import
BACKOFF = (5, 20, 60)
EXPERIMENTAL = (
    "EKSPERYMENTALNE: pobieranie JuDDGES z Hugging Face sprawdzono tylko na "
    "syntetycznym Parquet i lokalnej atrapie HTTP."
)


DOWNLOAD_RESTRICTION = (
    "Pobranie tylko po jawnym --download ze zgodą dla źródła; przypięta rewizja, części "
    "po kolei, każda sprawdzona sumą SHA-256 przed importem. Nigdy w setup."
)
CHECKSUM_BASIS = "rozmiary części z metadanych Hugging Face (przypięta rewizja)"


class Corrupt(js.Stop):
    """A part does not match its pinned size or SHA-256; it was deleted."""


class NoSpace(js.Stop):
    """The disk filled up during a transfer; the partial file is kept for resume."""


def load_manifest(path=MANIFEST):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def dataset(sid, manifest=None):
    ds = (manifest or load_manifest())["datasets"].get(sid)
    if ds is None:
        raise js.Refused(f"{sid}: brak przypiętego zbioru Hugging Face do pobrania.")
    return ds


def _allowed(url, allow_loopback):
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and any(
        host == h or host.endswith("." + h) for h in ALLOWED_HOSTS
    ):
        return True
    return allow_loopback and js._loopback(url)


class _Redirects(HTTPRedirectHandler):
    max_redirections = 3

    def __init__(self, allow_loopback, revision):
        self.allow_loopback, self.revision = allow_loopback, revision

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl, self.allow_loopback):
            raise js.Stop(f"Przekierowanie poza Hugging Face odrzucone: {newurl}")
        _check_headers(headers, self.revision, getattr(req, "expected_sha", None))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_headers(headers, revision, sha):
    commit = headers.get("X-Repo-Commit")
    if commit and commit != revision:
        raise js.Stop(f"Inna rewizja u źródła ({commit}), oczekiwano {revision}.")
    linked = (headers.get("X-Linked-Etag") or "").strip('"')
    if sha and len(linked) == 64 and linked != sha:
        raise Corrupt("Suma SHA-256 części u źródła różni się od przypiętej.")


def make_opener(allow_loopback=False, revision=None):
    return build_opener(_Redirects(allow_loopback, revision))


def human(n):
    if n is None:
        return js.UNKNOWN
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


def free_bytes(path, disk_usage=shutil.disk_usage):
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return disk_usage(p).free


# --------------------------------------------------------------------------- download


class Download:
    """The `download` hook of judgment_sources.sync(): pinned infos, lazy fetch of one
    part (prepare), deletion after import (release)."""

    def __init__(
        self,
        sid,
        directory,
        *,
        manifest=None,
        base_url=None,
        opener=None,
        keep_parts=False,
        sleep=time.sleep,
        disk_usage=shutil.disk_usage,
        progress=None,
        timeout=60,
        retries=None,
    ):
        self.sid = sid
        self.ds = dataset(sid, manifest)
        if base_url is not None and not js._loopback(base_url):
            raise js.Refused("Zastępczy adres Hugging Face dozwolony tylko w testach.")
        self.base = (base_url or HF_BASE).rstrip("/")
        self.opener = opener or make_opener(base_url is not None, self.ds["revision"])
        self.dir = Path(directory) / "download" / self.ds["revision"]
        self.keep_parts = keep_parts
        self.sleep, self.disk_usage = sleep, disk_usage
        self.progress = progress or (lambda _msg: None)
        self.timeout = timeout
        self.retries = len(BACKOFF) if retries is None else retries
        self.requests = 0
        self.bytes = 0
        self.verified = []

    def url(self, part):
        ds = self.ds
        return (
            f"{self.base}/datasets/{ds['repo']}/resolve/{ds['revision']}/"
            f"{quote(part['name'])}"
        )

    def infos(self):
        return [
            {"name": f["path"], "sha256": f["sha256"], "bytes": f["size"], "rows": None}
            for f in self.ds["files"]
        ]

    def inputs(self):
        ds = self.ds
        return {
            "repo": ds["repo"],
            "revision": ds["revision"],
            "parts": len(ds["files"]),
            "bytes": sum(f["size"] for f in ds["files"]),
            "verified_this_run": self.verified,
            "requests": self.requests,
            "transferred_bytes": self.bytes,
            "experimental": True,
        }

    def _final(self, info):
        return self.dir / info["name"]

    def prepare(self, info):
        import pyarrow.parquet as pq

        final = self._final(info)
        if final.is_file() and final.stat().st_size == info["bytes"]:
            if _sha256(final) == info["sha256"]:
                return self._ready(info, final, pq)
            final.unlink()
        final.parent.mkdir(parents=True, exist_ok=True)
        self.fetch(info, final)
        return self._ready(info, final, pq)

    def _ready(self, info, final, pq):
        info["path"] = str(final)
        info["rows"] = pq.ParquetFile(final).metadata.num_rows
        return info

    def release(self, info):
        if not self.keep_parts:
            Path(info["path"]).unlink(missing_ok=True)

    def _space(self, need, where):
        free = free_bytes(where, self.disk_usage)
        if free < need:
            raise NoSpace(
                f"Za mało miejsca: potrzeba {human(need)}, wolne {human(free)} "
                f"({where}). Zwolnij miejsce i powtórz to samo polecenie."
            )

    def fetch(self, info, final):
        """Fetch one part to final via <final>.part with resume, size and SHA-256."""
        part = final.with_name(final.name + ".part")
        size, sha = info["bytes"], info["sha256"]
        have = part.stat().st_size if part.is_file() else 0
        if have > size:
            part.unlink()
            have = 0
        factor = self.ds.get("disk_factor", 3.0)
        self._space(size - have + int(size * factor) + RESERVE, final.parent)
        h = hashlib.sha256()
        if have:
            with open(part, "rb") as fh:
                for block in iter(lambda: fh.read(CHUNK), b""):
                    h.update(block)
        failures = 0
        while have < size:
            req = Request(self.url(info), headers={"User-Agent": USER_AGENT})
            req.expected_sha = sha
            if have:
                req.add_header("Range", f"bytes={have}-")
            self.requests += 1
            try:
                with self.opener.open(req, timeout=self.timeout) as res:
                    _check_headers(res.headers, self.ds["revision"], sha)
                    if res.status == 206:
                        start = _range_start(res.headers.get("Content-Range"))
                        if start != have:
                            raise js.Stop(f"Zły zakres odpowiedzi dla {info['name']}")
                        mode = "ab"
                    elif res.status == 200:
                        if have:
                            self.progress(f"{info['name']}: serwer bez Range, od nowa")
                        have, h, mode = 0, hashlib.sha256(), "wb"
                    else:
                        raise js.Stop(f"HTTP {res.status} dla {info['name']}")
                    with open(part, mode) as out:
                        while have < size:
                            block = res.read(min(CHUNK, size - have))
                            if not block:
                                break
                            try:
                                self._write(out, block)
                            except OSError as e:
                                if e.errno == errno.ENOSPC:
                                    raise NoSpace(
                                        f"Brak miejsca na dysku podczas {info['name']}; "
                                        "część zostaje, to samo polecenie wznowi."
                                    ) from e
                                raise
                            h.update(block)
                            have += len(block)
                            self.bytes += len(block)
                        extra = res.read(1)
                    if extra:
                        part.unlink(missing_ok=True)
                        raise Corrupt(
                            f"{info['name']}: więcej danych niż przypięty rozmiar"
                        )
                if have < size:
                    raise HTTPException("connection closed early")
                failures = 0
            except HTTPError as e:
                if e.code in (429,) or e.code >= 500:
                    failures = self._retry(failures, info, f"HTTP {e.code}")
                    continue
                if e.code == 416 and have:
                    part.unlink(missing_ok=True)
                    have, h = 0, hashlib.sha256()
                    failures = self._retry(failures, info, "HTTP 416")
                    continue
                raise js.Stop(f"HTTP {e.code} dla {info['name']}") from e
            except (HTTPException, URLError, TimeoutError, ConnectionError) as e:
                actual = part.stat().st_size if part.is_file() else 0
                if actual != have:  # never trust a hash of bytes not on disk
                    have, h = actual, _rehash(part, actual)
                failures = self._retry(failures, info, str(e) or type(e).__name__)
        if h.hexdigest() != sha:
            part.unlink(missing_ok=True)
            raise Corrupt(
                f"{info['name']}: suma SHA-256 nie zgadza się z przypiętą; część usunięta "
                "i niezaimportowana. Powtórz polecenie albo zgłoś problem ze źródłem."
            )
        os.replace(part, final)
        self.verified.append(info["name"])
        self.progress(f"{info['name']}: {human(size)} sprawdzone (SHA-256)")

    def _write(self, out, block):
        out.write(block)
        out.flush()

    def _retry(self, failures, info, why):
        if failures >= self.retries:
            raise js.Stop(
                f"Giving up: {info['name']} ({why}). Pobrany fragment zostaje; to samo "
                "polecenie wznowi od miejsca przerwania."
            )
        wait = BACKOFF[min(failures, len(BACKOFF) - 1)]
        self.progress(f"{info['name']}: {why}; ponowienie za {wait} s")
        self.sleep(wait)
        return failures + 1


def _range_start(value):
    try:
        return int(value.split()[1].split("-")[0])
    except (AttributeError, IndexError, ValueError):
        return None


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _rehash(path, length):
    h = hashlib.sha256()
    if length:
        with open(path, "rb") as fh:
            left = length
            while left:
                block = fh.read(min(CHUNK, left))
                if not block:
                    break
                h.update(block)
                left -= len(block)
    return h


# --------------------------------------------------------------------------- disclosure


def remaining(sid, target, ds):
    """Parts not imported yet according to the source state (same pinned snapshot)."""
    state = js._read_json(Path(target) / sid / "state.json") or {}
    names = [f["path"] for f in ds["files"]]
    done_names = [f.get("name") for f in state.get("files") or []]
    if done_names != names:
        return ds["files"], False
    if state.get("complete"):
        return [], True
    return ds["files"][state.get("file", 0) :], False


def disclosure(
    sid,
    target,
    *,
    keep_parts=False,
    years=None,
    limit=None,
    manifest=None,
    disk_usage=shutil.disk_usage,
):
    """Everything the user must see before a transfer. Pure apart from reading the
    source state and the free disk space; opens no socket and creates nothing."""
    reg = js.load_registry()["sources"][sid]
    ds = dataset(sid, manifest)
    files = ds["files"]
    total = sum(f["size"] for f in files)
    todo, complete = remaining(sid, target, ds)
    todo_bytes = sum(f["size"] for f in todo)
    factor = ds.get("disk_factor", 3.0)
    largest = max((f["size"] for f in todo), default=0)
    parts_peak = todo_bytes if keep_parts else largest
    segment = int(todo_bytes * factor)
    free = free_bytes(target, disk_usage)
    base = js.disclosure(sid, reg, years=years, limit=limit)
    base["restrictions"] = [
        r if not r.startswith("Tylko lokalny plik") else DOWNLOAD_RESTRICTION
        for r in base["restrictions"]
    ]
    base["size"].update(
        transfer_bytes=todo_bytes, input_bytes=total, transfer_basis=CHECKSUM_BASIS
    )
    return {
        **base,
        "experimental": True,
        "experimental_note": EXPERIMENTAL,
        "download": {
            "provider": "huggingface",
            "repo": ds["repo"],
            "page": ds["page"],
            "revision": ds["revision"],
            "revision_last_modified": ds["last_modified"],
            "doi": ds.get("doi"),
            "licence": ds["licence"],
            "licence_scope": ds["licence_scope"],
            "terms": ds["terms"],
            "limitations": ds["limitations"],
            "metadata_verified": ds["verified"],
            "parts": len(files),
            "bytes": total,
            "parts_to_fetch": len(todo),
            "bytes_to_fetch": todo_bytes,
            "already_complete": complete,
            "checksums": "SHA-256 każdej części (LFS oid z metadanych HF)",
            "disk": {
                "parts_peak_bytes": parts_peak,
                "segment_estimate_bytes": segment,
                "expected_bytes": parts_peak + segment,
                "free_bytes": free,
                "enough": free >= parts_peak + segment + RESERVE,
                "basis": ds["disk_factor_basis"],
                "keep_parts": keep_parts,
                "index_note": "Indeks wyszukiwania (--index, DIR/_index) nie jest "
                "wliczony; szacunek: judgments index --estimate.",
            },
            "directory": str(Path(target) / sid),
            "parts_directory": str(Path(target) / sid / "download" / ds["revision"]),
            "automatic": False,
        },
    }


def disclosure_text(d):
    dl = d["download"]
    disk = dl["disk"]
    lines = [
        f"Pobranie z Hugging Face · {dl['repo']} → {dl['directory']}",
        EXPERIMENTAL,
        (
            f"Wersja: rewizja {dl['revision']} (przypięta, zmiana "
            f"{dl['revision_last_modified']}); strona {dl['page']}"
        ),
        f"Licencja: {dl['licence']}. {dl['licence_scope']}",
        "Warunki:",
        *(f"  - {t}" for t in dl["terms"]),
        "Ograniczenia źródła:",
        *(f"  - {t}" for t in dl["limitations"]),
        (
            f"Części Parquet: {dl['parts']} ({human(dl['bytes'])}, {dl['bytes']} B); "
            f"do pobrania {dl['parts_to_fetch']} ({human(dl['bytes_to_fetch'])})"
        ),
        f"Sprawdzanie: {dl['checksums']}; wznowienie przerwanego transferu (HTTP Range).",
        f"Miejsce: części naraz {human(disk['parts_peak_bytes'])}"
        + (" (--keep-parts)" if disk["keep_parts"] else " (po imporcie usuwane)")
        + f", segment.sqlite ok. {human(disk['segment_estimate_bytes'])}; razem ok. "
        f"{human(disk['expected_bytes'])}, wolne {human(disk['free_bytes'])}"
        + ("" if disk["enough"] else " — ZA MAŁO"),
        f"  ({disk['basis']} {disk['index_note']})",
        js.disclosure_text(d),
    ]
    return "\n".join(lines)


# --------------------------------------------------------------------------- run


def confirm_prompt(d):
    dl = d["download"]
    return (
        f"Pobrać {dl['parts_to_fetch']} części ({human(dl['bytes_to_fetch'])}) z "
        f"{dl['repo']}@{dl['revision'][:12]}? Wpisz 'tak', aby kontynuować: "
    )


def ask_stdin(prompt):
    print(prompt, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower()


def _isatty(stream):
    """False for a closed or missing stream (stdin closed by an agent: sys.stdin None)."""
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def run(
    sid,
    target,
    *,
    accept_unverified_terms=None,
    dry_run=False,
    non_interactive=False,
    keep_parts=False,
    years=None,
    limit=None,
    index=False,
    notify=None,
    progress=None,
    ask=None,
    interactive=None,
    base_url=None,
    opener=None,
    sleep=time.sleep,
    disk_usage=shutil.disk_usage,
    manifest=None,
    interrupt=None,
):
    """Plan or run the experimental download. Returns (result, exit name)."""
    reg = js.load_registry()["sources"]
    if sid not in reg:
        raise js.Refused(f"Nieznane źródło: {sid}")
    entry = reg[sid]
    target = js.check_target(target)
    years_t = js.parse_years(years)
    if limit is not None and limit < 1:
        raise js.Refused("--limit musi być dodatni")
    dataset(sid, manifest)
    d = disclosure(
        sid,
        target,
        keep_parts=keep_parts,
        years=years_t,
        limit=limit,
        manifest=manifest,
        disk_usage=disk_usage,
    )
    acknowledged = accept_unverified_terms == sid
    d["opt_in"]["given"] = acknowledged
    if dry_run:
        if notify:
            notify(d)
        return {
            "source": sid,
            "action": "dry_run",
            "changes": False,
            "network_now": False,
            "disclosure": d,
        }, "ok"
    try:
        js.require_opt_in(sid, entry, accept_unverified_terms)
    except js.Refused as e:
        e.disclosure = d
        raise
    if notify:
        notify(d)
    if not d["download"]["disk"]["enough"] and d["download"]["parts_to_fetch"]:
        raise js.Refused(
            f"Za mało miejsca: potrzeba ok. {human(d['download']['disk']['expected_bytes'])}"
            f", wolne {human(d['download']['disk']['free_bytes'])}. Nic nie pobrano."
        )
    if interactive is None:
        interactive = _isatty(sys.stdin) and _isatty(sys.stderr)
    if interactive and not non_interactive and d["download"]["parts_to_fetch"]:
        answer = (ask or ask_stdin)(confirm_prompt(d))
        if answer not in ("tak", "t", "yes", "y"):
            raise js.Refused("Pobieranie anulowane przez użytkownika. Nic nie pobrano.")
    dl = Download(
        sid,
        target / sid,
        manifest=manifest,
        base_url=base_url,
        opener=opener,
        keep_parts=keep_parts,
        sleep=sleep,
        disk_usage=disk_usage,
        progress=progress,
    )
    try:
        result, exit_name = js.sync(
            sid,
            target,
            years=years,
            limit=limit,
            accept_unverified_terms=accept_unverified_terms,
            interrupt=interrupt,
            download=dl,
        )
    except js.Stop as e:
        result = {
            "source": sid,
            "action": "download",
            "complete": False,
            "stopped": str(e),
            "reason": type(e).__name__,
            "resume": "powtórz to samo polecenie",
            "download": dl.inputs(),
        }
        return result, "stopped"
    if result.get("complete") and not keep_parts and dl.dir.is_dir():
        for leftover in dl.dir.rglob("*.parquet"):  # imported, release interrupted
            leftover.unlink()
    result.update(action="download", disclosure=d, download=dl.inputs())
    result["experimental"] = True
    if index and result.get("complete"):
        from tools import user_judgments

        m = user_judgments.build(target)
        result["index"] = {
            "directory": str(user_judgments.index_dir(target)),
            "complete": m.get("complete"),
            "last_run": m.get("last_run"),
        }
    return result, exit_name


# --------------------------------------------------------------------------- CLI


def main(a):
    """`sync judgments --download` (registered in tools/judgment_sources.py)."""
    quiet = a.json

    def show(d):
        if not quiet:
            print(disclosure_text(d), file=sys.stderr, flush=True)

    def progress(msg):
        if not quiet:
            print(msg, file=sys.stderr, flush=True)

    try:
        if a.parquet:
            raise js.Refused("--download i --parquet wykluczają się.")
        result, exit_name = run(
            a.source,
            a.target,
            accept_unverified_terms=a.accept_unverified_terms,
            dry_run=a.dry_run or a.plan,
            non_interactive=a.non_interactive,
            keep_parts=a.keep_parts,
            years=a.years,
            limit=a.limit,
            index=a.index,
            notify=show,
            progress=progress,
        )
    except js.Refused as e:
        out = {"source": a.source, "error": str(e), "refused": True}
        if getattr(e, "disclosure", None) is not None:
            out["disclosure"] = e.disclosure
            show(e.disclosure)
        js._emit(out)
        return js.EXIT["refused"]
    except (OSError, ValueError) as e:
        js._emit({"source": a.source, "error": str(e)})
        return js.EXIT["error"]
    except KeyboardInterrupt:
        print("przerwano; to samo polecenie wznawia", file=sys.stderr)
        return js.EXIT["stopped"]
    js._emit(result)
    return js.EXIT[exit_name]
