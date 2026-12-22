"""Repeatable release build (B06, SYNC.md): one command from ELI refresh to promotion.

python -m tools.pipeline build --out data/releases/NEW --previous data/releases/OLD [--offline]
python lexscope.py release build|status|verify|diff|promote|rollback|active ...

Every step declares its inputs and outputs. A step runs only when the fingerprint of its
inputs (file contents, directory listings, parameters and the step's own source code)
differs from the one recorded in <release>/pipeline/state.json, or when one of its
outputs no longer matches. Outputs are written by the step tools to temporary files and
renamed into place, so a crash leaves either the old or the new file. A build writes only
into its own directory: the previous release and the seed are read, and unchanged raw
files are hardlinked from them, never modified in place.

The active release is named by one marker file (data/releases/ACTIVE, a path relative to
the marker's folder). Promotion replaces the marker with one atomic rename after the
verify step has passed; rollback renames the previous name back. Each change is appended
to ACTIVE.log next to the marker.

No step calls a paid or third-party service. Network use is limited to the refresh and
notice download steps (eli.gov.pl, plus dziennikustaw.gov.pl with --alternate), enforced
by a socket guard for the whole build; --offline blocks every host.
"""

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from tools import winfs

ROOT = Path(__file__).resolve().parent.parent
MARKER = Path(os.environ.get("LEXSCOPE_ACTIVE") or ROOT / "data/releases/ACTIVE")
TOKENIZER = ROOT / "data/tokenizer/qwen.json"
MODEL = ROOT / "data/models/mmlw"
SCHEMA = "lexscope-pipeline-1"
STATE_DIR = "pipeline"
ELI_HOSTS = frozenset({"eli.gov.pl"})
ALTERNATE_HOSTS = frozenset({"dziennikustaw.gov.pl"})
# Steps that would cost money or send data to a third party. None exists: the only
# such code in the repository (tools/eval_control_build.py, SubQ) builds an evaluation
# set and is not part of a release. Kept explicit so a future step has to be listed.
PAID_STEPS = ()
DATABASES = (
    "acts.sqlite",
    "units.sqlite",
    "relations.sqlite",
    "notices.sqlite",
    "versions.sqlite",
    "identity.sqlite",
    "references.sqlite",
    "lookup.sqlite",
)
KILL_AFTER = "LEXSCOPE_PIPELINE_KILL_AFTER"  # tests: SIGKILL after a step is recorded


class PipelineError(Exception):
    pass


class NetworkBlocked(PipelineError):
    """Raised instead of a connection. Not an OSError, so urllib does not retry it."""


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def log(*parts, **_):
    # stderr: user commands with --json (package rollback, sync, setup) keep exactly one
    # JSON object on stdout, also when they take over a stale lock (U10)
    print("[pipeline]", *parts, file=sys.stderr, flush=True)


# Network guard -------------------------------------------------------------------------


@contextmanager
def network_policy(allowed=frozenset()):
    """Allow DNS lookups and connections only for the given host names (none: offline).

    Covers every socket opened by this process (urllib, threads). Subprocesses such as
    pdftotext are local; the GPU embedder runs with Hugging Face offline variables."""
    allowed = frozenset(h.lower() for h in allowed)
    real_gai, real_connect, real_connect_ex = (
        socket.getaddrinfo,
        socket.socket.connect,
        socket.socket.connect_ex,
    )
    resolved = set()
    attempts = []

    def name(host):
        if isinstance(host, bytes):
            host = host.decode()
        return (host or "").lower().rstrip(".")

    def gai(host, *args, **kwargs):
        h = name(host)
        if h not in allowed:
            attempts.append(h)
            raise NetworkBlocked(
                f"network access to {h or 'localhost'} is not allowed in this build"
                + (" (--offline)" if not allowed else "")
            )
        result = real_gai(host, *args, **kwargs)
        resolved.update(r[4][0] for r in result)
        return result

    def check(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", None):
            return
        host = address[0] if isinstance(address, tuple) else address
        if name(host) not in resolved:
            attempts.append(name(host))
            raise NetworkBlocked(f"connection to {host} is not allowed in this build")

    def connect(sock, address):
        check(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        check(sock, address)
        return real_connect_ex(sock, address)

    socket.getaddrinfo = gai
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex
    try:
        yield attempts
    finally:
        socket.getaddrinfo = real_gai
        socket.socket.connect = real_connect
        socket.socket.connect_ex = real_connect_ex


# Files, hashes, links ------------------------------------------------------------------


def write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    winfs.replace(tmp, path)
    with contextlib.suppress(OSError):
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_json(path, obj):
    write_atomic(path, (json.dumps(obj, indent=1, ensure_ascii=False) + "\n").encode())


def link(src, dest):
    """Hardlink src to dest (copy with metadata where links are impossible).

    dest is replaced by rename, never opened for writing, so a hardlinked file shared
    with another release is never modified. Returns 'linked', 'copied' or 'same'."""
    src, dest = Path(src), Path(dest)
    if dest.exists() and os.path.samefile(src, dest):
        return "same"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.link")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    try:
        os.link(src, tmp)
        how = "linked"
    except OSError:
        shutil.copy2(src, tmp)
        how = "copied"
    winfs.replace(tmp, dest)
    return how


def link_tree(src, dest, skip=(".lock", "journal.bin")):
    counts = Counter()
    for path in sorted(Path(src).rglob("*")):
        if path.is_file() and path.name not in skip and not path.name.startswith("."):
            counts[link(path, Path(dest) / path.relative_to(src))] += 1
    return dict(counts)


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


class Hasher:
    """Content SHA-256 cached by (size, mtime, inode); files are never changed in place."""

    def __init__(self, cache=None):
        self.cache = cache if cache is not None else {}

    def file(self, path):
        path = Path(path)
        try:
            st = path.stat()
        except FileNotFoundError:
            return "missing"
        if not path.is_file():
            return "missing"
        key = str(path.resolve())
        sig = [st.st_size, st.st_mtime_ns, st.st_ino]
        hit = self.cache.get(key)
        if hit and hit[:3] == sig:
            return hit[3]
        digest = sha_file(path)
        self.cache[key] = [*sig, digest]
        return digest

    @staticmethod
    def files(folder):
        folder = Path(folder)
        if not folder.is_dir():
            return []
        out = []
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for n in sorted(filenames):
                if n.startswith(".") or n.endswith((".part", ".tmp", ".link")):
                    continue
                out.append(Path(dirpath) / n)
        return sorted(out)

    def stat(self, folder):
        """Listing of names, sizes and modification times (cheap, for large folders)."""
        h = hashlib.sha256()
        files = self.files(folder)
        if not files and not Path(folder).is_dir():
            return "missing"
        for p in files:
            st = p.stat()
            h.update(
                f"{p.relative_to(folder)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode()
            )
        return f"stat:{len(files)}:{h.hexdigest()}"

    def tree(self, folder):
        """Names and content hashes of every file (for small-file folders)."""
        h = hashlib.sha256()
        files = self.files(folder)
        if not files and not Path(folder).is_dir():
            return "missing"
        for p in files:
            h.update(f"{p.relative_to(folder)}\0{self.file(p)}\n".encode())
        return f"tree:{len(files)}:{h.hexdigest()}"

    def spec(self, spec):
        kind, value = spec
        if kind == "file":
            return self.file(value)
        if kind == "stat":
            return self.stat(value)
        if kind == "tree":
            return self.tree(value)
        if kind == "value":
            return hashlib.sha256(
                json.dumps(value, sort_keys=True, default=str).encode()
            ).hexdigest()
        if kind == "code":
            return {m: self.file(ROOT / m) for m in value}
        raise ValueError(kind)


# Locks ---------------------------------------------------------------------------------


def pid_alive(pid):
    """Whether a process with this PID exists, without touching it. On Windows os.kill(pid, 0)
    would call TerminateProcess, so the check asks the system for the process instead."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(
            0x1000, False, pid
        )  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel.GetLastError() == 5  # access denied: it exists
        try:
            code = ctypes.c_ulong()
            ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class Lock:
    """Exclusive, non-blocking lock with holder details (pid, start time, command).

    flock is released by the kernel when the holder dies, so a lock file left by a
    crashed build is stale and taken over; a live holder is never displaced."""

    def __init__(self, path, what):
        self.path, self.what, self.stale, self.f = Path(path), what, None, None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        info = {"pid": os.getpid(), "started": now(), "argv": sys.argv[1:]}
        try:
            import fcntl
        except ImportError:  # no flock: O_EXCL file with stale-pid detection
            return self._exclusive(info)
        self.f = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.f.seek(0)
            holder = self.f.read().strip()
            self.f.close()
            raise PipelineError(
                f"{self.what} is locked by a running process: {holder or 'unknown'}"
            ) from None
        self.f.seek(0)
        self.stale = self.f.read().strip() or None
        if self.stale:
            log(f"taking over stale lock {self.path} left by {self.stale}")
        self.f.seek(0)
        self.f.truncate()
        self.f.write(json.dumps(info))
        self.f.flush()
        return self

    def _exclusive(self, info):
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                holder = json.loads(self.path.read_text(encoding="utf-8") or "{}")
                if pid_alive(holder.get("pid", 0)):
                    raise PipelineError(
                        f"{self.what} is locked by a running process: {holder}"
                    ) from None
                self.stale = holder
                self.path.unlink()
                continue
            os.write(fd, json.dumps(info).encode())
            os.close(fd)
            return self
        raise PipelineError(f"Cannot lock {self.path}")

    def __exit__(self, *exc):
        if self.f is None:  # a lock file a scanner holds open is stale to the next run
            with contextlib.suppress(OSError):
                self.path.unlink()
            return
        self.f.seek(0)
        self.f.truncate()
        self.f.flush()
        self.f.close()  # closing releases the flock


# Configuration and state ----------------------------------------------------------------


@dataclass
class Config:
    out: Path
    previous: Path | None = None
    seed: Path | None = None
    offline: bool = False
    year: int | None = None
    as_of: date | None = None
    ocr: Path | None = None
    alternate: bool = False
    tokenizer: Path = TOKENIZER
    segmenter: str = "current"  # or "previous": keep the previous units.sqlite
    with_vectors: bool = False
    model: Path = MODEL
    embed_python: Path | None = None
    steps: tuple = ()
    force: tuple = ()
    promote: bool = False
    marker: Path = MARKER
    max_shrink: float = 0.05
    # N02 history and bounded fetching (SYNC.md). history: kinds selected outside the
    # default statuses (statute, regulation); local: tools.history plan.jsonl with
    # verified local copies; lists: annual lists instead of downloading them; only:
    # file with ELIs restricting the selection (trials); max_requests: request budget
    # of this run; stop_on_refusal: end at the first 429/403 without retrying.
    history: tuple = ()
    local: Path | None = None
    lists: Path | None = None
    only: Path | None = None
    max_requests: int | None = None
    stop_on_refusal: bool = False
    request_interval: float | None = None  # seconds between requests (sync default)
    # Python API only (tests): vector model manifest, tokenizer and embedding function.
    vector_manifest: dict | None = None
    vector_tokenizer: Path | None = None
    embed: object = None
    extra: dict = field(default_factory=dict)

    @property
    def name(self):
        return self.out.name

    @property
    def source(self):
        """Release whose cache seeds this one: --seed, else --previous."""
        return self.seed or self.previous


def state_path(root):
    return Path(root) / STATE_DIR / "state.json"


def load_state(root):
    path = state_path(root)
    if not path.is_file():
        return None
    state = json.loads(path.read_text(encoding="utf-8"))
    if state.get("schema") != SCHEMA:
        raise PipelineError(f"Unknown pipeline state schema in {path}")
    return state


def load_hashes(root):
    path = Path(root) / STATE_DIR / "hashes.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


# Steps -----------------------------------------------------------------------------------


@dataclass
class Step:
    name: str
    run: object
    inputs: object  # ctx -> {label: spec}
    outputs: tuple  # (relative path, kind) with kind file or stat
    code: tuple = ()
    network: bool = False
    adoptable: bool = False  # outputs may be hardlinked from a previous build's state


class Context:
    def __init__(self, cfg, hasher):
        self.cfg, self.hasher = cfg, hasher
        self.root = cfg.out
        self.previous = cfg.previous
        self.results = {}

    def path(self, rel):
        return self.root / rel

    def as_of(self):
        return json.loads((self.root / "sync.json").read_bytes())["as_of"]

    def vector_manifest(self):
        if self.cfg.vector_manifest is not None:
            return self.cfg.vector_manifest
        from tools.verify_model import manifest_for

        return manifest_for(self.cfg.model)

    def vector_tokenizer(self):
        return self.cfg.vector_tokenizer or self.cfg.model / "tokenizer.json"


def _ns(**kw):
    return argparse.Namespace(**kw)


def lists_year(folder):
    years = sorted(int(p.stem) for p in Path(folder).glob("[0-9][0-9][0-9][0-9].json"))
    if not years:
        raise PipelineError(f"No ELI annual lists in {folder}")
    return years[-1]


def run_refresh(ctx):
    from tools import sync

    cfg, root = ctx.cfg, ctx.root
    source = cfg.source
    lists = cfg.lists
    if cfg.offline and not lists:
        if not source or not (source / "cache/eli/list/DU").is_dir():
            raise PipelineError(
                "--offline needs --lists, or --previous or --seed with cached ELI lists"
                " (cache/eli/list/DU)"
            )
        lists = source / "cache/eli/list/DU"
    year = cfg.year or (lists_year(lists) if lists else date.today().year)
    as_of = cfg.as_of or date.today()
    args = _ns(
        out=root,
        seed=source,
        lists=lists,
        year=year,
        as_of=as_of,
        history=cfg.history,
        offline=cfg.offline,
        local=cfg.local,
        only=cfg.only,
    )
    try:
        sync.sync(args)
    except NetworkBlocked as e:
        raise PipelineError(
            f"refresh needs the network but it is blocked: {e}. Files missing from the"
            " seed would have to be downloaded; run without --offline."
        ) from e
    except (sync.BudgetExhausted, sync.SourceRefused) as e:
        raise PipelineError(f"refresh stopped: {e}") from e
    linked = Counter()
    if source and (source / "alternate").is_dir():
        linked.update(link_tree(source / "alternate", root / "alternate"))
    report = json.loads((root / "sync.json").read_bytes())
    out = {
        "year": year,
        "as_of": str(as_of),
        "selected": report["selected"],
        "added": len(report["added"]),
        "removed": len(report["removed"]),
        "changed": len(report["changed"]),
        "stats": report["stats"],
        "alternate": dict(linked),
        "cost": report.get("cost"),
    }
    for key in ("by_scope", "text_kinds"):
        if key in report:
            out[key] = report[key]
    for key in ("history_pending", "history_unavailable", "history_invalid_pdf"):
        if key in report:
            out[key] = len(report[key])
    return out


def inputs_refresh(ctx):
    cfg = ctx.cfg
    spec = {
        "params": (
            "value",
            [cfg.offline, cfg.year, str(cfg.as_of or date.today()), cfg.alternate],
        )
    }
    if cfg.source:
        spec["seed_cache"] = ("stat", cfg.source / "cache")
        spec["seed_alternate"] = ("stat", cfg.source / "alternate")
    # N02 inputs, present only when used (a default build keeps its earlier key shape)
    if cfg.history:
        spec["history"] = ("value", sorted(cfg.history))
    if cfg.local:
        spec["local_plan"] = ("file", cfg.local)
    if cfg.lists:
        spec["lists"] = ("stat", cfg.lists)
    if cfg.only:
        spec["only"] = ("file", cfg.only)
    return spec


def run_prepare(ctx):
    from tools.prepare import prepare

    cfg = ctx.cfg
    if not cfg.tokenizer.is_file():
        raise PipelineError(
            f"Tokenizer {cfg.tokenizer} is missing (AUDIT.md describes how to prepare it)"
        )
    prev = (
        ctx.previous
        if ctx.previous and (ctx.previous / "texts/manifest.jsonl").is_file()
        else None
    )
    prepare(
        _ns(
            out=ctx.root,
            reuse=prev,
            tokenizer=cfg.tokenizer,
            ocr=cfg.ocr,
            alternate=cfg.alternate,
        ),
        snapshot=False,
    )
    return json.loads((ctx.root / "texts/summary.json").read_bytes())


def inputs_prepare(ctx):
    r, cfg = ctx.root, ctx.cfg
    spec = {
        "acts": ("file", r / "audit/acts/acts.jsonl"),
        "pdf": ("stat", r / "cache/pdf"),
        "alternate": ("stat", r / "alternate"),
        "tokenizer": ("file", cfg.tokenizer),
        "params": ("value", [cfg.alternate]),
    }
    if cfg.ocr:
        spec["ocr"] = ("stat", cfg.ocr)
    if ctx.previous:
        spec["previous_texts"] = ("file", ctx.previous / "texts/manifest.jsonl")
    return spec


def run_snapshot(ctx):
    from tools.build_snapshot import build

    with contextlib.redirect_stdout(sys.stderr):
        build(ctx.root, ctx.root / "acts.sqlite")
    with closing(ro(ctx.root / "acts.sqlite")) as db:
        acts, pages = db.execute(
            "SELECT (SELECT count(*) FROM acts),(SELECT count(*) FROM versions)"
        ).fetchone()
    return {"acts": acts, "pages": pages}


def inputs_snapshot(ctx):
    r = ctx.root
    return {
        "acts": ("file", r / "audit/acts/acts.jsonl"),
        "manifest": ("file", r / "texts/manifest.jsonl"),
        "tokens": ("file", r / "tokens.jsonl"),
    }


def units_digest(root):
    """What units.sqlite is built from (tools.units.build/entries), in build order."""
    h = hashlib.sha256()
    with (Path(root) / "texts/manifest.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            keep = [r.get(k) for k in ("eli", "file", "sha256", "pdf_sha256", "src")]
            keep += [r.get(k) for k in ("kind", "type", "flags")]
            h.update(json.dumps(keep, ensure_ascii=False).encode() + b"\n")
    acts = {}
    with (Path(root) / "audit/acts/acts.jsonl").open(encoding="utf-8") as f:
        for line in f:
            a = json.loads(line)
            flags = sorted(set(a["flags"]) & {"future_entry", "unknown_entry"})
            acts[a["eli"]] = [a.get("amending_acts"), flags]
    h.update(json.dumps(acts, sort_keys=True).encode())
    return h.hexdigest()


def run_units(ctx):
    from tools import units

    root, prev, cfg = ctx.root, ctx.previous, ctx.cfg
    old = prev / "units.sqlite" if prev else None
    if old and old.is_file() and (prev / "texts/manifest.jsonl").is_file():
        seg = units.segmenter(old)
        same = units_digest(root) == units_digest(prev)
        if same and cfg.segmenter == "previous":
            how = link(old, root / "units.sqlite")
            return {"reused_from": str(prev), "how": how, "segmenter": seg}
        if cfg.segmenter == "previous" and seg != units.SEGMENTER:
            raise PipelineError(
                f"--segmenter previous: {prev} uses {seg}, the code builds "
                f"{units.SEGMENTER}, and the texts changed, so {seg} cannot be kept. "
                "Use --segmenter current (rebuilds units, identity, lookup, vectors)."
            )
    elif cfg.segmenter == "previous":
        raise PipelineError("--segmenter previous needs --previous with units.sqlite")
    with contextlib.redirect_stdout(sys.stderr):
        result = units.build(root, root / "units.sqlite")
    return {**result, "segmenter": units.SEGMENTER}


def inputs_units(ctx):
    r, cfg = ctx.root, ctx.cfg
    spec = {
        "manifest": ("file", r / "texts/manifest.jsonl"),
        "acts": ("file", r / "audit/acts/acts.jsonl"),
        "segmenter": ("value", cfg.segmenter),
    }
    if cfg.segmenter == "previous" and ctx.previous:
        spec["previous_units"] = ("file", ctx.previous / "units.sqlite")
    return spec


def run_relations(ctx):
    from tools import relations

    result = relations.build(ctx.root)
    return {k: result[k] for k in ("sources", "links", "warnings")}


def inputs_relations(ctx):
    r = ctx.root
    return {
        "lists": ("tree", r / "cache/eli/list/DU"),
        "details": ("tree", r / "cache/eli/act"),
        "acts": ("file", r / "acts.sqlite"),
    }


def run_notices(ctx):
    from tools import notices
    from tools.audit_acts import pdf_ok

    root, cfg = ctx.root, ctx.cfg
    ids = notices.candidates(root)
    targets = sorted(set(ids.values()))
    linked = Counter()
    source = ctx.previous or cfg.seed
    old = source / "notices" if source else None
    if old and old.is_dir():
        if (old / "fetched.json").is_file() and not (
            root / "notices/fetched.json"
        ).exists():
            write_atomic(
                root / "notices/fetched.json", (old / "fetched.json").read_bytes()
            )
        for t in targets:
            name = t.replace("/", "-") + ".pdf"
            dest = root / "notices/pdf" / name
            if not pdf_ok(dest) and pdf_ok(old / "pdf" / name):
                linked[link(old / "pdf" / name, dest)] += 1
        if (old / "text").is_dir():  # text cache keyed by the PDF's SHA-256
            for txt in sorted((old / "text").glob("*.txt")):
                if not (root / "notices/text" / txt.name).exists():
                    linked["text_" + link(txt, root / "notices/text" / txt.name)] += 1
    missing = [
        t
        for t in targets
        if not pdf_ok(root / "notices/pdf" / (t.replace("/", "-") + ".pdf"))
    ]
    if cfg.offline and missing:
        raise PipelineError(
            f"--offline: {len(missing)} notice PDFs are not in {source}: {missing[:5]}"
        )
    try:
        notices.fetch(root)
    except NetworkBlocked as e:
        raise PipelineError(f"notice download blocked: {e}") from e
    return {
        "acts": len(ids),
        "notices": len(targets),
        "to_download": len(missing),
        "linked": dict(linked),
        "unavailable": len(json.loads((root / "notices/missing.json").read_bytes())),
    }


def inputs_notices(ctx):
    r = ctx.root
    spec = {
        "acts": ("file", r / "audit/acts/acts.jsonl"),
        "details": ("tree", r / "cache/eli/act"),
        "params": ("value", [ctx.cfg.offline]),
    }
    source = ctx.previous or ctx.cfg.seed
    if source:
        spec["seed_pdf"] = ("stat", source / "notices/pdf")
    return spec


def run_notice_index(ctx):
    from tools import notice_index

    return dict(notice_index.build(ctx.root))


def inputs_notice_index(ctx):
    r = ctx.root
    return {
        "links": ("file", r / "notices/links.json"),
        "pdf": ("stat", r / "notices/pdf"),
        "fetched": ("file", r / "notices/fetched.json"),
        "relations": ("file", r / "relations.sqlite"),
    }


def run_versions(ctx):
    from tools import versions

    return versions.build(ctx.root)


def inputs_versions(ctx):
    r = ctx.root
    return {
        "relations": ("file", r / "relations.sqlite"),
        "notices": ("file", r / "notices.sqlite"),
        "details": ("tree", r / "cache/eli/act"),
        "as_of": ("value", ctx.as_of()),
    }


def previous_identity(ctx):
    prev = ctx.previous
    if (
        prev
        and (prev / "identity.sqlite").is_file()
        and (prev / "units.sqlite").is_file()
    ):
        return prev
    return None


def run_identity(ctx):
    from tools import identity

    prev = previous_identity(ctx)
    result = identity.build(ctx.root, prev, release=ctx.cfg.name)
    with contextlib.suppress(FileNotFoundError):  # build keeps a .bak of a rerun
        (ctx.root / "identity.sqlite.bak").unlink()
    return result


def inputs_identity(ctx):
    r = ctx.root
    spec = {
        "units": ("file", r / "units.sqlite"),
        "manifest": ("file", r / "texts/manifest.jsonl"),
        "release": ("value", ctx.cfg.name),
    }
    prev = previous_identity(ctx)
    if prev:
        spec["previous_identity"] = ("file", prev / "identity.sqlite")
        spec["previous_units"] = ("file", prev / "units.sqlite")
    return spec


def run_references(ctx):
    from tools import references

    with contextlib.redirect_stdout(sys.stderr):
        result = references.build(ctx.root)
    return {"links": result.get("links"), "by_status": result.get("by_status")}


def inputs_references(ctx):
    r = ctx.root
    return {
        "units": ("file", r / "units.sqlite"),
        "identity": ("file", r / "identity.sqlite"),
        "relations": ("file", r / "relations.sqlite"),
        "acts": ("file", r / "acts.sqlite"),
        "versions": ("file", r / "versions.sqlite"),
        "as_of": ("value", ctx.as_of()),
        "release": ("value", ctx.cfg.name),
    }


def lookup_meta(path):
    with closing(ro(path)) as db:
        return tuple(db.execute("SELECT units,titles FROM metadata").fetchone())


def run_lookup(ctx):
    from tools import retrieval

    root, prev = ctx.root, ctx.previous
    want = (
        ctx.hasher.file(root / "units.sqlite"),
        ctx.hasher.file(root / "acts.sqlite"),
    )
    # lookup.sqlite is a pure function of units.sqlite and acts.sqlite and records both.
    # A release with history also needs the default-scope table (words_current).
    with closing(ro(root / "acts.sqlite")) as law:
        need = {"words_current"} if retrieval.history_acts(law) else set()
    if prev and (prev / "lookup.sqlite").is_file():
        with contextlib.suppress(sqlite3.Error, TypeError):
            if lookup_meta(
                prev / "lookup.sqlite"
            ) == want and need <= retrieval.lookup_tables(prev / "lookup.sqlite"):
                return {
                    "reused_from": str(prev),
                    "how": link(prev / "lookup.sqlite", root / "lookup.sqlite"),
                }
    retrieval.index(root)
    return {"built": True}


def inputs_lookup(ctx):
    r = ctx.root
    return {"units": ("file", r / "units.sqlite"), "acts": ("file", r / "acts.sqlite")}


class EmbeddingNeeded(PipelineError):
    pass


def _no_embedding(seqs):
    raise EmbeddingNeeded(len(seqs))


def run_vectors(ctx):
    import subprocess

    from tools import vecstore

    cfg, root, prev = ctx.cfg, ctx.root, ctx.previous
    manifest = ctx.vector_manifest()
    tokenizer = ctx.vector_tokenizer()
    space = vecstore.Space(manifest)
    units_sha = ctx.hasher.file(root / "units.sqlite")
    acts_sha = ctx.hasher.file(root / "acts.sqlite")
    reuse = []
    if prev:
        try:
            index = vecstore.source_index(prev, space)
        except ValueError as e:
            log(f"vectors: no reusable index in {prev}: {e}")
            index = None
        if index is not None:
            reuse.append(prev)
            tag = index.tag
            if (tag.get("units"), tag.get("titles")) == (units_sha, acts_sha):
                problems = vecstore.check_index(index)
                if problems:
                    raise PipelineError(
                        "Previous vector index is corrupt: " + "; ".join(problems)
                    )
                linked = link_tree(prev / "vectors", root / "vectors")
                return {
                    "chunks": tag["chunks"],
                    "reused": tag["chunks"],
                    "embedded": 0,
                    "how": "linked whole index (same units.sqlite and acts.sqlite)",
                    "files": linked,
                }
    embed = cfg.embed or _no_embedding
    try:
        stats = vecstore.build(root, manifest, tokenizer, embed, reuse, log=log)
    except EmbeddingNeeded:
        plan = vecstore.build(root, manifest, tokenizer, None, reuse, log=log)
        command = [
            str(cfg.embed_python or "data/embed-env/bin/python"),
            "-m",
            "tools.vectors",
            str(root),
            "--model",
            str(cfg.model),
            "--device",
            "cuda",
            *[x for p in reuse for x in ("--reuse", str(p))],
        ]
        if not cfg.embed_python:
            raise PipelineError(
                f"{plan['missing_keys']} chunks need new embeddings (GPU, torch). This "
                "environment only reuses known vectors. Run\n  HF_HUB_OFFLINE=1 "
                + " ".join(command)
                + "\nthen repeat the build, or pass --embed-python data/embed-env/bin/python."
            ) from None
        log("vectors: embedding", plan["missing_keys"], "chunks with", command[0])
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
        subprocess.run(command, cwd=ROOT, env=env, check=True)
        stats = vecstore.build(root, manifest, tokenizer, _no_embedding, reuse, log=log)
        stats["embedded_by"] = command[0]
        stats["embedded"] = plan["missing_keys"]
    return {
        "chunks": stats["chunks"],
        "reused": stats["reused_from_index"],
        "embedded": stats.get("embedded", 0),
        "missing_keys": stats["missing_keys"],
        "generation": stats.get("generation"),
    }


def inputs_vectors(ctx):
    from tools import vecstore

    r = ctx.root
    manifest = ctx.vector_manifest()
    spec = {
        "units": ("file", r / "units.sqlite"),
        "acts": ("file", r / "acts.sqlite"),
        "space": ("value", vecstore.Space(manifest).hash),
        "tokenizer": ("file", ctx.vector_tokenizer()),
    }
    if ctx.previous:
        spec["previous"] = (
            "file",
            ctx.previous / "vectors" / vecstore.Space(manifest).name / "manifest.json",
        )
    return spec


def vector_output(ctx):
    from tools import vecstore

    return f"vectors/{vecstore.Space(ctx.vector_manifest()).name}/manifest.json"


def run_verify(ctx):
    cfg = ctx.cfg
    report = verify_release(
        ctx.root,
        previous=ctx.previous,
        vector_manifest=ctx.vector_manifest() if cfg.with_vectors else None,
        max_shrink=cfg.max_shrink,
        hasher=ctx.hasher,
    )
    write_json(ctx.root / STATE_DIR / "verify.json", report)
    if not report["ok"]:
        raise PipelineError("verification failed: " + "; ".join(report["problems"]))
    return {"checks": len(report["checks"]), "seconds": report["seconds"]}


def inputs_verify(ctx):
    r = ctx.root
    spec = {f: ("file", r / f) for f in DATABASES}
    spec["texts"] = ("file", r / "texts/manifest.jsonl")
    spec["links"] = ("file", r / "notices/links.json")
    spec["params"] = ("value", [ctx.cfg.with_vectors, ctx.cfg.max_shrink])
    if ctx.cfg.with_vectors:
        spec["vectors"] = ("file", r / vector_output(ctx))
    if ctx.previous:
        spec["previous"] = ("value", str(ctx.previous))
    return spec


def run_diff(ctx):
    report = diff_releases(ctx.previous, ctx.root, hasher=ctx.hasher)
    write_json(ctx.root / STATE_DIR / "diff.json", report)
    write_atomic(ctx.root / STATE_DIR / "diff.txt", summary_text(report).encode())
    return {"content_changes": report["content_changes"]}


def inputs_diff(ctx):
    spec = {f: ("file", ctx.root / f) for f in DATABASES}
    if ctx.previous:
        spec.update({"previous_" + f: ("file", ctx.previous / f) for f in DATABASES})
    return spec


STEPS = (
    Step(
        "refresh",
        run_refresh,
        inputs_refresh,
        (
            ("cache/eli/list/DU", "stat"),
            ("cache/eli/act", "stat"),
            ("cache/pdf", "stat"),
            ("audit/acts/acts.jsonl", "file"),
            ("sync.json", "file"),
            ("cache/provenance", "stat"),
        ),
        ("tools/sync.py", "tools/refresh_lists.py", "tools/audit_acts.py"),
        network=True,
    ),
    Step(
        "prepare",
        run_prepare,
        inputs_prepare,
        (("texts/manifest.jsonl", "file"), ("tokens.jsonl", "file"), ("texts", "stat")),
        ("tools/prepare.py", "tools/extract_texts.py", "tools/count_tokens.py"),
    ),
    Step(
        "snapshot",
        run_snapshot,
        inputs_snapshot,
        (("acts.sqlite", "file"),),
        ("tools/build_snapshot.py",),
        adoptable=True,
    ),
    Step(
        "units",
        run_units,
        inputs_units,
        (("units.sqlite", "file"),),
        ("tools/units.py", "tools/quality.py"),
        adoptable=True,
    ),
    Step(
        "relations",
        run_relations,
        inputs_relations,
        (("relations.sqlite", "file"),),
        ("tools/relations.py", "tools/chronology.py"),
        adoptable=True,
    ),
    Step(
        "notices",
        run_notices,
        inputs_notices,
        (
            ("notices/links.json", "file"),
            ("notices/missing.json", "file"),
            ("notices/pdf", "stat"),
        ),
        ("tools/notices.py", "tools/chronology.py"),
        network=True,
    ),
    Step(
        "notice_index",
        run_notice_index,
        inputs_notice_index,
        (("notices.sqlite", "file"), ("notices/summary.json", "file")),
        ("tools/notice_index.py", "tools/chronology.py"),
        adoptable=True,
    ),
    Step(
        "versions",
        run_versions,
        inputs_versions,
        (("versions.sqlite", "file"),),
        ("tools/versions.py", "tools/chronology.py"),
        adoptable=True,
    ),
    Step(
        "identity",
        run_identity,
        inputs_identity,
        (("identity.sqlite", "file"),),
        ("tools/identity.py",),
    ),
    Step(
        "references",
        run_references,
        inputs_references,
        (("references.sqlite", "file"),),
        ("tools/references.py", "tools/quality.py"),
    ),
    Step(
        "lookup",
        run_lookup,
        inputs_lookup,
        (("lookup.sqlite", "file"),),
        ("tools/retrieval.py",),
        adoptable=True,
    ),
    Step("vectors", run_vectors, inputs_vectors, (), ("tools/vecstore.py",)),
    Step(
        "verify",
        run_verify,
        inputs_verify,
        ((f"{STATE_DIR}/verify.json", "file"),),
        ("tools/pipeline.py",),
    ),
    Step(
        "diff",
        run_diff,
        inputs_diff,
        ((f"{STATE_DIR}/diff.json", "file"), (f"{STATE_DIR}/diff.txt", "file")),
        ("tools/pipeline.py",),
    ),
)
NAMES = tuple(s.name for s in STEPS)


def outputs_of(step, ctx):
    if step.name == "vectors":
        return ((vector_output(ctx), "file"),)
    return step.outputs


def fingerprint_outputs(step, ctx):
    h = ctx.hasher
    return {
        rel: (h.file(ctx.path(rel)) if kind == "file" else h.stat(ctx.path(rel)))
        for rel, kind in outputs_of(step, ctx)
    }


def step_key(step, ctx):
    inputs = {label: ctx.hasher.spec(spec) for label, spec in step.inputs(ctx).items()}
    inputs["code"] = ctx.hasher.spec(("code", step.code))
    key = hashlib.sha256(
        json.dumps([step.name, inputs], sort_keys=True).encode()
    ).hexdigest()
    return key, inputs


def adopt(step, ctx, key):
    """Hardlink outputs from the previous build when it recorded the same step key."""
    prev = ctx.previous
    if not step.adoptable or not prev:
        return None
    try:
        old = load_state(prev)
    except (PipelineError, ValueError):
        return None
    rec = (old or {}).get("steps", {}).get(step.name)
    if not rec or rec.get("status") != "done" or rec.get("key") != key:
        return None
    for rel, kind in step.outputs:
        if kind != "file" or ctx.hasher.file(prev / rel) != rec["outputs"].get(rel):
            return None
    return {
        "adopted_from": str(prev),
        "files": {rel: link(prev / rel, ctx.path(rel)) for rel, _ in step.outputs},
    }


# Build -------------------------------------------------------------------------------------


def active(marker=MARKER):
    """The active release named by the marker, or None without a marker."""
    marker = Path(marker)
    if not marker.is_file():
        return None
    name = marker.read_text(encoding="utf-8").strip()
    if not name:
        return None
    return (marker.parent / name).resolve()


def check_target(cfg):
    out = cfg.out.resolve()
    current = active(cfg.marker)
    for label, other in (
        ("the active release", current),
        ("--previous", cfg.previous),
        ("--seed", cfg.seed),
    ):
        if other is not None and Path(other).resolve() == out:
            raise PipelineError(f"--out is {label}; a build never writes into it")
    if out.exists() and not out.is_dir():
        raise PipelineError(f"{out} is not a directory")
    if out.is_dir() and any(out.iterdir()) and not (out / STATE_DIR).is_dir():
        raise PipelineError(
            f"{out} exists and was not created by the pipeline; choose a new --out"
        )
    for p in (cfg.previous, cfg.seed):
        if p is not None and not Path(p).is_dir():
            raise PipelineError(f"{p} is not a directory")


def enabled(cfg):
    names = [n for n in NAMES if n != "vectors" or cfg.with_vectors]
    for paid in PAID_STEPS:
        if paid in names:
            raise PipelineError(f"step {paid} would use a paid service")
    return names


def build(cfg):
    """Run the pipeline. Returns the state dict; raises PipelineError on failure."""
    cfg.out = Path(cfg.out).absolute()
    if cfg.previous:
        cfg.previous = Path(cfg.previous).absolute()
    if cfg.seed:
        cfg.seed = Path(cfg.seed).absolute()
    check_target(cfg)
    names = enabled(cfg)
    unknown = set(cfg.steps) - set(NAMES) | set(cfg.force) - set(NAMES)
    if unknown:
        raise PipelineError(
            f"Unknown steps {sorted(unknown)}; known: {', '.join(NAMES)}"
        )
    selected = [n for n in names if not cfg.steps or n in cfg.steps]
    folder = cfg.out / STATE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    with Lock(folder / "lock", f"Release build {cfg.out}"):
        state = load_state(cfg.out) or {
            "schema": SCHEMA,
            "release": cfg.name,
            "created": now(),
            "steps": {},
        }
        hasher = Hasher(load_hashes(cfg.out))
        ctx = Context(cfg, hasher)
        allowed = (
            frozenset()
            if cfg.offline
            else ELI_HOSTS | (ALTERNATE_HOSTS if cfg.alternate else frozenset())
        )
        run = {"started": now(), "steps": {}, "offline": cfg.offline, "reasons": {}}
        state.update(
            status="running",
            params={
                "previous": str(cfg.previous) if cfg.previous else None,
                "seed": str(cfg.seed) if cfg.seed else None,
                "offline": cfg.offline,
                "network": sorted(allowed),
                "segmenter": cfg.segmenter,
                "with_vectors": cfg.with_vectors,
                "model": str(cfg.model) if cfg.with_vectors else None,
                "paid_services": "none",
                "history": list(cfg.history),
                "local_plan": str(cfg.local) if cfg.local else None,
                "only": str(cfg.only) if cfg.only else None,
                "max_requests": cfg.max_requests,
                "stop_on_refusal": cfg.stop_on_refusal,
                "request_interval": cfg.request_interval,
            },
            last_run=run,
        )
        meter = Meter(cfg)

        def save(final=False):
            if not final:
                run["cost"] = meter.read()
            write_json(folder / "hashes.json", hasher.cache)
            state["updated"] = now()
            write_json(state_path(cfg.out), state)

        save()
        try:
            with network_policy(allowed) as attempts, meter:
                for step in STEPS:
                    if step.name not in selected:
                        continue
                    run_step(step, ctx, state, run, save, step.name in cfg.force)
                run["blocked_network_attempts"] = list(attempts)
        except BaseException as e:
            state["status"] = "failed"
            run["error"] = f"{type(e).__name__}: {e}"
            run["finished"] = now()
            run["cost"] = meter.read(disk_of=cfg.out)
            run["resume"] = resume_command(cfg)
            save(final=True)
            if isinstance(e, PipelineError):
                raise
            if isinstance(e, Exception):
                raise PipelineError(run["error"]) from e
            raise
        done = all(state["steps"].get(n, {}).get("status") == "done" for n in names)
        state["status"] = "verified" if done else "incomplete"
        run["finished"] = now()
        run["cost"] = meter.read(disk_of=cfg.out)
        save(final=True)
    if cfg.promote:
        if state["status"] != "verified":
            raise PipelineError("Not promoted: the build is not verified")
        promote(cfg.out, cfg.marker)
    return state


class Meter:
    """Requests, bytes and errors of one build (tools.sync.COST), its wall time and,
    at the end, the disk use of the release. Applies the request budget and the
    stop-at-first-refusal policy for the duration of the build only."""

    def __init__(self, cfg):
        from tools import sync

        self.cfg, self.sync = cfg, sync
        self.start, self.t0, self.saved = Counter(sync.COST), time.monotonic(), None

    def __enter__(self):
        policy = self.sync.POLICY
        self.saved = dict(policy)
        if self.cfg.max_requests is not None:
            policy["max_requests"] = self.sync.COST["requests"] + self.cfg.max_requests
        if self.cfg.stop_on_refusal:
            policy["stop_on"] = (403, 429)
        if self.cfg.request_interval is not None:
            policy["interval"] = max(policy["interval"], self.cfg.request_interval)
        return self

    def __exit__(self, *exc):
        self.sync.POLICY.clear()
        self.sync.POLICY.update(self.saved)

    def read(self, disk_of=None):
        c = self.sync.COST
        out = {k: c[k] - self.start[k] for k in ("requests", "bytes", "errors")}
        out["refusals"] = c["refusals"] - self.start["refusals"]
        out["seconds"] = round(time.monotonic() - self.t0, 2)
        if disk_of is not None:
            out["disk"] = disk_usage(disk_of)
        return out


def disk_usage(root):
    """Bytes of the release: own files (one link) and files hardlinked elsewhere."""
    out = Counter()
    for p in Hasher.files(root):
        st = p.stat()
        out["files"] += 1
        out["bytes"] += st.st_size
        out["bytes_own" if st.st_nlink == 1 else "bytes_hardlinked"] += st.st_size
    return {k: out[k] for k in ("files", "bytes", "bytes_own", "bytes_hardlinked")}


def resume_command(cfg):
    """The command that resumes this build (same --out, same inputs)."""
    parts = [".venv/bin/python", "lexscope.py", "release", "build", "--out", cfg.out]
    for flag, value in (
        ("--previous", cfg.previous),
        ("--seed", cfg.seed),
        ("--lists", cfg.lists),
        ("--local-plan", cfg.local),
        ("--only", cfg.only),
        ("--year", cfg.year),
        ("--as-of", cfg.as_of),
        ("--max-requests", cfg.max_requests),
        ("--request-interval", cfg.request_interval),
        ("--marker", cfg.marker if cfg.marker != MARKER else None),
        ("--tokenizer", cfg.tokenizer if cfg.tokenizer != TOKENIZER else None),
    ):
        if value is not None:
            parts += [flag, value]
    if cfg.history:
        parts += ["--history", HISTORY_NAMES.get(tuple(sorted(cfg.history)), "all")]
    for flag, on in (
        ("--offline", cfg.offline),
        ("--alternate", cfg.alternate),
        ("--stop-on-refusal", cfg.stop_on_refusal),
        ("--with-vectors", cfg.with_vectors),
    ):
        if on:
            parts.append(flag)
    if cfg.segmenter != "current":
        parts += ["--segmenter", cfg.segmenter]
    return " ".join(str(x) for x in parts)


HISTORY_KINDS = {
    "none": (),
    "statutes": ("statute",),
    "regulations": ("regulation",),
    "all": ("statute", "regulation"),
}
HISTORY_NAMES = {tuple(sorted(v)): k for k, v in HISTORY_KINDS.items()}


def dependencies(cfg=None):
    """Which step (index) reads what another step writes, from the input declarations.

    {step: {"after": [producer steps], "reads": [paths or labels]}}. A step reruns only
    when one of these inputs changed (state.json keeps the reason per run)."""
    root = Path("/release")
    cfg = cfg or Config(out=root)
    ctx = Context(cfg, Hasher())
    ctx.as_of = lambda: None  # labels only; sync.json is not read here
    producers = {}
    for st in STEPS:
        for rel, _ in st.outputs:
            producers[rel] = st.name
    producers["vectors"] = "vectors"
    out = {}
    for st in STEPS:
        if st.name == "vectors":  # its inputs need a model manifest
            specs = {"units": ("file", root / "units.sqlite")}
            specs["acts"] = ("file", root / "acts.sqlite")
        else:
            specs = st.inputs(ctx)
        after, reads = set(), []
        if st.name == "refresh":
            reads.append(
                "ELI lists, details and PDFs (network, --lists, --seed/--previous"
                " cache, --local-plan)"
            )
        for label, (kind, value) in specs.items():
            if kind not in ("file", "stat", "tree"):
                reads.append(f"{label} (parameter)")
                continue
            try:
                rel = str(Path(value).relative_to(cfg.out))
            except ValueError:
                reads.append(f"{label} (outside the release)")
                continue
            reads.append(rel)
            for out_rel, name in producers.items():
                if (
                    rel == out_rel
                    or rel.startswith(out_rel + "/")
                    or out_rel.startswith(rel + "/")
                ) and name != st.name:
                    after.add(name)
        if st.name in ("verify", "diff"):
            after |= {n for n in NAMES if n not in ("verify", "diff", "vectors")}
        if st.name == "diff":
            after.add("verify")
        out[st.name] = {
            "after": [n for n in NAMES if n in after],
            "reads": sorted(reads),
        }
    return out


def previous_record(ctx, name):
    """The done record of a step in the --previous build, if it has a state."""
    if not hasattr(ctx, "previous_state"):
        try:
            ctx.previous_state = load_state(ctx.previous) if ctx.previous else None
        except (PipelineError, ValueError, OSError):
            ctx.previous_state = None
    rec = ((ctx.previous_state or {}).get("steps") or {}).get(name)
    return rec if rec and rec.get("status") == "done" else None


def run_step(step, ctx, state, run, save, force):
    key, inputs = step_key(step, ctx)
    rec = state["steps"].get(step.name)
    if (
        not force
        and rec
        and rec.get("status") == "done"
        and rec.get("key") == key
        and rec.get("outputs") == fingerprint_outputs(step, ctx)
    ):
        run["steps"][step.name] = "skipped"
        log(f"{step.name}: up to date")
        save()
        return
    if force:
        why = ["forced"]
    elif not rec and previous_record(ctx, step.name):
        # A new release directory: name the inputs that differ from --previous.
        old = previous_record(ctx, step.name).get("inputs") or {}
        why = sorted(
            k for k in inputs.keys() | old.keys() if old.get(k) != inputs.get(k)
        )
        why = [f"changed since --previous: {k}" for k in why] or ["not adoptable"]
    elif not rec or rec.get("status") != "done":
        why = [f"previous status {rec.get('status')}" if rec else "never ran"]
    else:
        old = rec.get("inputs") or {}
        why = sorted(
            k for k in inputs.keys() | old.keys() if old.get(k) != inputs.get(k)
        )
        why = why or ["outputs changed"]
    run["reasons"][step.name] = why
    log(f"{step.name}: running ({', '.join(why)})")
    started = time.monotonic()
    state["steps"][step.name] = {"status": "running", "started": now(), "key": None}
    save()
    try:
        result = adopt(step, ctx, key) if not force else None
        if result is None:
            result = step.run(ctx)
    except BaseException as e:
        state["steps"][step.name].update(
            status="failed",
            error=f"{type(e).__name__}: {e}",
            seconds=round(time.monotonic() - started, 2),
        )
        run["steps"][step.name] = "failed"
        raise
    state["steps"][step.name] = {
        "status": "done",
        "key": key,
        "inputs": inputs,
        "outputs": fingerprint_outputs(step, ctx),
        "result": result,
        "finished": now(),
        "seconds": round(time.monotonic() - started, 2),
    }
    run["steps"][step.name] = (
        "adopted" if result and "adopted_from" in result else "ran"
    )
    save()
    log(f"{step.name}: done in {state['steps'][step.name]['seconds']} s")
    if os.environ.get(KILL_AFTER) == step.name:
        import signal

        os.kill(os.getpid(), signal.SIGKILL)


# Verification ------------------------------------------------------------------------------


def ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def jsonl(path):
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def verify_release(
    root, previous=None, vector_manifest=None, max_shrink=0.05, hasher=None
):
    """Read-only checks of a release; never writes. Returns {ok, problems, checks}."""
    from tools import identity, units

    root = Path(root)
    hasher = hasher or Hasher()
    started = time.monotonic()
    checks, problems = {}, []

    def check(name, ok, detail=None):
        checks[name] = {
            "ok": bool(ok),
            **({"detail": detail} if detail is not None else {}),
        }
        if not ok:
            problems.append(f"{name}: {detail}" if detail is not None else name)
        return ok

    required = [
        *DATABASES,
        "texts/manifest.jsonl",
        "audit/acts/acts.jsonl",
        "sync.json",
    ]
    missing = [f for f in required if not (root / f).is_file()]
    if not check("files", not missing, missing or None):
        return {"ok": False, "problems": problems, "checks": checks, "seconds": 0}
    for db in DATABASES:
        with closing(ro(root / db)) as conn:
            result = conn.execute("PRAGMA quick_check").fetchone()[0]
        check(f"quick_check:{db}", result == "ok", None if result == "ok" else result)
    sha = {f: hasher.file(root / f) for f in DATABASES}
    manifest = jsonl(root / "texts/manifest.jsonl")
    audit = jsonl(root / "audit/acts/acts.jsonl")
    with closing(ro(root / "acts.sqlite")) as db:
        acts = db.execute("SELECT count(*) FROM acts").fetchone()[0]
    with closing(ro(root / "units.sqlite")) as db:
        unit_acts, unit_rows = db.execute(
            "SELECT count(DISTINCT eli),count(*) FROM units"
        ).fetchone()
    with closing(ro(root / "relations.sqlite")) as db:
        coverage = db.execute("SELECT count(*) FROM coverage").fetchone()[0]
        selection = dict(
            db.execute(
                "SELECT eli,latest_notice FROM coverage WHERE original_with_amendments AND latest_notice IS NOT NULL"
            )
        )
    check(
        "counts:acts",
        acts == len(audit) == len(manifest) == coverage and acts > 0,
        {
            "acts.sqlite": acts,
            "acts.jsonl": len(audit),
            "manifest": len(manifest),
            "relations": coverage,
        },
    )
    texts = sum(1 for r in manifest if r["file"])
    check(
        "counts:units",
        unit_acts == texts and unit_rows >= unit_acts,
        {"acts_with_units": unit_acts, "texts": texts, "units": unit_rows},
    )
    # lookup.sqlite <-> units.sqlite and acts.sqlite (the Finder startup guard)
    with contextlib.suppress(sqlite3.Error):
        meta = lookup_meta(root / "lookup.sqlite")
        check("lookup:units", meta == (sha["units.sqlite"], sha["acts.sqlite"]), meta)
    ident = identity.meta(root / "identity.sqlite")
    check(
        "identity:units",
        ident.get("units_sha256") == sha["units.sqlite"],
        ident.get("units_sha256"),
    )
    check(
        "identity:segmenter",
        ident.get("segmenter") == units.segmenter(root / "units.sqlite"),
        ident.get("segmenter"),
    )
    with closing(ro(root / "identity.sqlite")) as db:
        current = db.execute(
            "SELECT count(*) FROM unit_revisions ur JOIN release_revisions rr ON rr.revision_id=ur.revision_id AND rr.release=?",
            (ident.get("release"),),
        ).fetchone()[0]
    check(
        "identity:fragments",
        current == unit_rows,
        {"identity": current, "units": unit_rows},
    )
    with closing(ro(root / "references.sqlite")) as db:
        ref_meta = dict(db.execute("SELECT key,value FROM meta"))
        ref_links = db.execute("SELECT count(*) FROM links").fetchone()[0]
    check(
        "references:units",
        ref_meta.get("units_sha256") == sha["units.sqlite"],
        ref_meta.get("units_sha256"),
    )
    as_of = json.loads((root / "sync.json").read_bytes())["as_of"]
    with closing(ro(root / "versions.sqlite")) as db:
        v_meta = dict(db.execute("SELECT key,value FROM meta"))
        v_rows = db.execute("SELECT count(*) FROM versions").fetchone()[0]
    check("versions:as_of", v_meta.get("as_of") == as_of, v_meta.get("as_of"))
    check(
        "versions:selection",
        v_rows
        == sum(1 for r in audit if "original_only_with_amendments" in r["flags"]),
        v_rows,
    )
    links = json.loads((root / "notices/links.json").read_bytes())
    check(
        "notices:relations",
        links == selection,
        f"{len(links)} links, {len(selection)} selected",
    )
    with closing(ro(root / "notices.sqlite")) as db:
        indexed = dict(db.execute("SELECT eli,notice FROM notices"))
    check("notices:index", indexed == links, f"{len(indexed)} indexed")
    # Text files and the lossless split (UNITS.md): bodies concatenate to the text SHA.
    bad_texts, bad_concat = [], []
    expect = {r["eli"]: r["sha256"] for r in manifest if r["file"]}
    for r in manifest:
        if r["file"] and hasher.file(root / "texts" / r["file"]) != r["sha256"]:
            bad_texts.append(r["eli"])
    with closing(ro(root / "units.sqlite")) as db:
        current, h = None, None
        for eli, body in db.execute("SELECT eli,body FROM units ORDER BY eli,seq"):
            if eli != current:
                if current is not None and h.hexdigest() != expect.get(current):
                    bad_concat.append(current)
                current, h = eli, hashlib.sha256()
            h.update(body.encode())
        if current is not None and h.hexdigest() != expect.get(current):
            bad_concat.append(current)
    check("texts:sha256", not bad_texts, bad_texts[:10] or None)
    check("units:concatenation", not bad_concat, bad_concat[:10] or None)
    if vector_manifest is not None:
        from tools import vecstore

        try:
            index = vecstore.open_index(root, vector_manifest)
            vproblems = vecstore.check_index(index)
            if index.layout != vecstore.LAYOUT:
                vproblems.append("legacy layout without keys")
            elif (index.tag.get("units"), index.tag.get("titles")) != (
                sha["units.sqlite"],
                sha["acts.sqlite"],
            ):
                vproblems.append("index built for another units.sqlite or acts.sqlite")
        except ValueError as e:
            vproblems = [str(e)]
        check("vectors:manifest", not vproblems, vproblems or None)
    if previous and (Path(previous) / "acts.sqlite").is_file():
        with closing(ro(Path(previous) / "acts.sqlite")) as db:
            old_acts = db.execute("SELECT count(*) FROM acts").fetchone()[0]
        with closing(ro(Path(previous) / "units.sqlite")) as db:
            old_units = db.execute("SELECT count(*) FROM units").fetchone()[0]
        check(
            "counts:shrink",
            acts >= (1 - max_shrink) * old_acts
            and unit_rows >= (1 - max_shrink) * old_units,
            {
                "acts": [old_acts, acts],
                "units": [old_units, unit_rows],
                "max_shrink": max_shrink,
            },
        )
    smoke(root, check, ref_links)
    return {
        "ok": not problems,
        "problems": problems,
        "checks": checks,
        "seconds": round(time.monotonic() - started, 1),
    }


def smoke(root, check, ref_links):
    """A few reads through the shared Explorer functions used by CLI, MCP and web."""
    import re

    from tools.explorer import Explorer

    try:
        app = Explorer(root)
    except (ValueError, OSError) as e:
        check("smoke:open", False, str(e))
        return
    with closing(ro(root / "units.sqlite")) as db:
        acts = [e for (e,) in db.execute("SELECT DISTINCT eli FROM units ORDER BY eli")]
    picks = acts[:: max(1, len(acts) // 5)][:5]
    failures = []
    for eli in picks:
        try:
            listed = app.contents(eli, limit=500)
            if not listed["total"]:
                failures.append(f"{eli}: no units")
                continue
            heading = next(
                (
                    u
                    for u in listed["units"]
                    if re.fullmatch(r"(Art\.|§) [0-9]+[a-z]*", u["label"])
                ),
                listed["units"][0],
            )
            unit = app.unit(heading["unit_id"] or heading["id"], 0, 2000)
            if unit["id"] != heading["id"]:
                failures.append(f"{eli}: unit_id resolves to {unit['id']}")
            m = re.fullmatch(r"(Art\.|§) ([0-9]+[a-z]*)", heading["label"])
            if m:
                q = f"{eli} {'art' if m[1] == 'Art.' else '§'} {m[2]}"
                found = app.find(q, 10, "text", history=True)
                if heading["id"] not in [r["id"] for r in found["results"]]:
                    failures.append(f"address {q!r} misses {heading['id']}")
            words = re.findall(r"[^\W\d_]{6,}", unit["body"])[:2]
            if words and not app.find(" ".join(words), 10, "text", True)["results"]:
                failures.append(f"text search {words} found nothing in {eli}")
            app.related(eli)
            app.version(eli)
            if ref_links:
                app.references(heading["unit_id"] or heading["id"], "both", 5)
        except ValueError as e:
            failures.append(f"{eli}: {e}")
    check("smoke:explorer", not failures and picks, failures or {"acts": picks})


# Diff --------------------------------------------------------------------------------------

SKIP_TABLES = {"meta"}


def table_digests(path):
    """Row count and SHA-256 of every ordinary table (virtual FTS tables excluded)."""
    out = {}
    with closing(ro(path)) as db:
        names = [
            n
            for (n, sql) in db.execute(
                "SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name"
            )
            if not (sql or "").upper().startswith("CREATE VIRTUAL")
            and not n.startswith("sqlite_")
        ]
        virtual = [
            n
            for (n,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL%'"
            )
        ]
        for n in names:
            if any(n.startswith(v + "_") for v in virtual):
                continue  # FTS shadow tables follow their content
            h = hashlib.sha256()
            rows = 0
            for row in db.execute(f'SELECT * FROM "{n}" ORDER BY 1'):
                h.update(repr(row).encode())
                rows += 1
            out[n] = [rows, h.hexdigest()]
    return out


def _query(path, sql, args=()):
    if not path or not Path(path).is_file():
        return []
    with closing(ro(path)) as db:
        return db.execute(sql, args).fetchall()


def _sample(items, n=50):
    items = sorted(items)
    return {"count": len(items), "sample": items[:n]}


def default_text_kind(source):
    """Text kind of a default-scope act from its selected source (chosen by tools.sync
    from ELI details): U unified (ujednolicony), O and the Dziennik Ustaw copy
    announced (ogłoszony). Consolidated texts (tekst jednolity) are notices."""
    source = source or ""
    if source.endswith("-U.pdf"):
        return "unified"
    if source.endswith("-O.pdf") or source.startswith("alternate/"):
        return "announced"
    return "unknown"


def scope_rows(root):
    """eli -> [scope, status, kind, text kind] from acts.sqlite."""
    out = {}
    path = Path(root) / "acts.sqlite"
    have = {r[0] for r in _query(path, "SELECT name FROM pragma_table_info('acts')")}
    cols = [c if c in have else "NULL" for c in ("eli", "kind", "source", "metadata")]
    for eli, kind, source, meta in _query(path, f"SELECT {','.join(cols)} FROM acts"):
        m = json.loads(meta or "{}")
        out[eli] = [
            m.get("scope", "current"),
            m.get("status"),
            kind,
            m.get("text_kind") or default_text_kind(source),
        ]
    return out


def scope_counts(root):
    """Separate counters for the default scope and the opt-in history."""
    rows = scope_rows(root)
    out = {"current": Counter(), "history": Counter(), "text_kinds": {}}
    for scope, _, kind, tk in rows.values():
        out[scope][kind] += 1
        out["text_kinds"].setdefault(scope, Counter())[tk] += 1
    return out


def diff_units(a, b):
    """Unit changes from identity.sqlite of b when its history contains release a."""
    ident = Path(b) / "identity.sqlite"
    if a and ident.is_file() and (Path(a) / "identity.sqlite").is_file():
        name_a = dict(
            _query(Path(a) / "identity.sqlite", "SELECT key,value FROM meta")
        ).get("release")
        name_b = dict(_query(ident, "SELECT key,value FROM meta")).get("release")
        with closing(ro(ident)) as db:
            if (
                db.execute(
                    "SELECT 1 FROM releases WHERE release=?", (name_a,)
                ).fetchone()
                and name_a != name_b
            ):
                revs_a = dict(
                    db.execute(
                        "SELECT eli,revision_id FROM release_revisions WHERE release=?",
                        (name_a,),
                    )
                )
                revs_b = dict(
                    db.execute(
                        "SELECT eli,revision_id FROM release_revisions WHERE release=?",
                        (name_b,),
                    )
                )
                same = [e for e in revs_b if revs_a.get(e) == revs_b[e]]
                changed = [e for e in revs_b if e in revs_a and revs_a[e] != revs_b[e]]
                matches = Counter()
                for e in changed:
                    matches.update(
                        dict(
                            db.execute(
                                "SELECT match,count(*) FROM unit_revisions WHERE revision_id=? GROUP BY match",
                                (revs_b[e],),
                            )
                        )
                    )
                carried = db.execute(
                    "SELECT count(*) FROM unit_revisions WHERE revision_id IN (SELECT revision_id FROM release_revisions WHERE release=?) AND revision_id IN (SELECT revision_id FROM release_revisions WHERE release=?)",
                    (name_a, name_b),
                ).fetchone()[0]
                retired = db.execute(
                    "SELECT count(*) FROM units WHERE retired_release=?", (name_b,)
                ).fetchone()[0]
                new_acts = [e for e in revs_b if e not in revs_a]
                added_units = db.execute(
                    "SELECT count(*) FROM unit_revisions WHERE revision_id IN (SELECT revision_id FROM release_revisions WHERE release=? AND eli NOT IN (SELECT eli FROM release_revisions WHERE release=?))",
                    (name_b, name_a),
                ).fetchone()[0]
                return {
                    "basis": "identity.sqlite",
                    "acts_same_revision": len(same),
                    "acts_changed_revision": _sample(changed),
                    "acts_new": _sample(new_acts),
                    "acts_absent": _sample(set(revs_a) - set(revs_b)),
                    "units_carried_unchanged_revision": carried,
                    "units_in_changed_acts_by_match": dict(sorted(matches.items())),
                    "units_in_new_acts": added_units,
                    "units_retired": retired,
                    "changes": bool(
                        changed or new_acts or set(revs_a) - set(revs_b) or retired
                    ),
                }
    ids_a = (
        {r[0] for r in _query(Path(a) / "units.sqlite", "SELECT id FROM units")}
        if a
        else set()
    )
    ids_b = {r[0] for r in _query(Path(b) / "units.sqlite", "SELECT id FROM units")}
    return {
        "basis": "fragment IDs (identity.sqlite of the new release does not include the old one)",
        "fragments_added": len(ids_b - ids_a),
        "fragments_removed": len(ids_a - ids_b),
        "fragments_kept": len(ids_a & ids_b),
        "changes": ids_a != ids_b,
    }


def diff_releases(a, b, hasher=None):
    """Content differences from release a (None: empty) to release b."""
    hasher = hasher or Hasher()
    b = Path(b)
    a = Path(a) if a else None
    report = {"from": str(a) if a else None, "to": str(b), "created": now()}

    def rows(rel, sql):
        return (
            dict(_query(a / rel, sql)) if a else {},
            dict(_query(b / rel, sql)),
        )

    sa, sb = rows("acts.sqlite", "SELECT eli,text_sha256 FROM acts")
    report["acts"] = {
        "total": [len(sa), len(sb)],
        "added": _sample(sb.keys() - sa.keys()),
        "removed": _sample(sa.keys() - sb.keys()),
        "changed_text": _sample(e for e in sa.keys() & sb.keys() if sa[e] != sb[e]),
    }
    report["units"] = diff_units(a, b)
    ka, kb = scope_rows(a) if a else {}, scope_rows(b)
    common = ka.keys() & kb.keys()
    report["scope"] = {
        "current": [
            sum(1 for v in ka.values() if v[0] == "current"),
            sum(1 for v in kb.values() if v[0] == "current"),
        ],
        "history": [
            sum(1 for v in ka.values() if v[0] == "history"),
            sum(1 for v in kb.values() if v[0] == "history"),
        ],
        "moved_to_history": _sample(
            e for e in common if ka[e][0] == "current" and kb[e][0] == "history"
        ),
        "moved_to_current": _sample(
            e for e in common if ka[e][0] == "history" and kb[e][0] == "current"
        ),
        "status_changed": _sample(e for e in common if ka[e][1] != kb[e][1]),
        "text_kind_changed": _sample(e for e in common if ka[e][3] != kb[e][3]),
    }
    edges = "SELECT src||char(31)||rel||char(31)||dst||char(31)||coalesce(art,'')||char(31)||coalesce(event_date,'')||char(31)||ordinal,rel FROM edges"
    ea, eb = rows("relations.sqlite", edges)
    report["relations"] = {
        "total": [len(ea), len(eb)],
        "by_type": {
            rel: {
                "before": ca,
                "after": cb,
                "added": sum(1 for k in eb.keys() - ea.keys() if eb[k] == rel),
                "removed": sum(1 for k in ea.keys() - eb.keys() if ea[k] == rel),
            }
            for rel in sorted(set(ea.values()) | set(eb.values()))
            for ca, cb in [(Counter(ea.values())[rel], Counter(eb.values())[rel])]
        },
    }
    na, nb = rows(
        "notices.sqlite", "SELECT eli,json_array(notice,digest,status) FROM notices"
    )
    na = {k: json.loads(v) for k, v in na.items()}
    nb = {k: json.loads(v) for k, v in nb.items()}
    report["notices"] = {
        "total": [len(na), len(nb)],
        "new_selection": _sample(e for e in nb if e not in na or na[e][0] != nb[e][0]),
        "dropped_selection": _sample(e for e in na if e not in nb),
        "pdf_changed": _sample(
            e for e in nb if e in na and na[e][0] == nb[e][0] and na[e][1] != nb[e][1]
        ),
        "status": {
            "before": dict(Counter(v[2] for v in na.values())),
            "after": dict(Counter(v[2] for v in nb.values())),
        },
    }
    va, vb = rows("versions.sqlite", "SELECT eli,category FROM versions")
    report["versions"] = {
        "total": [len(va), len(vb)],
        "transitions": dict(
            sorted(
                Counter(
                    f"{va.get(e)} -> {vb.get(e)}"
                    for e in va.keys() | vb.keys()
                    if va.get(e) != vb.get(e)
                ).items()
            )
        ),
    }
    ra, rb = rows(
        "references.sqlite", "SELECT status,count(*) FROM links GROUP BY status"
    )
    report["references"] = {
        "by_status": {
            s: [ra.get(s, 0), rb.get(s, 0)] for s in sorted(ra.keys() | rb.keys())
        },
        "total": [sum(ra.values()), sum(rb.values())],
    }
    artefacts = {}
    for f in DATABASES:
        fa = hasher.file(a / f) if a else "missing"
        fb = hasher.file(b / f)
        entry = {"sha256_equal": fa == fb}
        if fa != fb and fa != "missing" and fb != "missing":
            ta, tb = table_digests(a / f), table_digests(b / f)
            entry["tables_differ"] = sorted(
                t for t in ta.keys() | tb.keys() if ta.get(t) != tb.get(t)
            )
        artefacts[f] = entry
    report["artefacts"] = artefacts
    state = load_state(b) or {}
    steps = state.get("steps", {})
    report["vectors"] = steps.get("vectors", {}).get("result")
    report["timing"] = {n: steps[n].get("seconds") for n in NAMES if n in steps}
    last = state.get("last_run") or {}
    report["runs"] = last.get("steps")
    report["reasons"] = last.get("reasons")
    report["cost"] = last.get("cost")
    content_tables = {
        f: [t for t in e.get("tables_differ", []) if t not in SKIP_TABLES]
        for f, e in artefacts.items()
        if f != "identity.sqlite"
    }
    report["content_changes"] = bool(
        report["acts"]["added"]["count"]
        or report["acts"]["removed"]["count"]
        or report["acts"]["changed_text"]["count"]
        or report["units"]["changes"]
        or report["relations"]["total"][0] != report["relations"]["total"][1]
        or any(
            v["added"] or v["removed"] for v in report["relations"]["by_type"].values()
        )
        or report["notices"]["new_selection"]["count"]
        or report["notices"]["dropped_selection"]["count"]
        or report["notices"]["pdf_changed"]["count"]
        or report["versions"]["transitions"]
        or report["scope"]["status_changed"]["count"]
        or any(x != y for x, y in report["references"]["by_status"].values())
        or any(content_tables.values())
    )
    report["tables_with_content_differences"] = {
        f: t for f, t in content_tables.items() if t
    }
    return report


def summary_text(r):
    def n(x):
        return x["count"]

    u = r["units"]
    lines = [
        f"Różnice {r['from'] or '(brak poprzedniego wydania)'} -> {r['to']}",
        f"Zmiany treści: {'tak' if r['content_changes'] else 'brak'}",
        f"Akty: {r['acts']['total'][0]} -> {r['acts']['total'][1]}, nowe {n(r['acts']['added'])}, usunięte {n(r['acts']['removed'])}, zmieniony tekst {n(r['acts']['changed_text'])}",
    ]
    if u["basis"] == "identity.sqlite":
        lines.append(
            f"Jednostki: akty bez zmiany rewizji {u['acts_same_revision']}, ze zmianą {n(u['acts_changed_revision'])}, nowe akty {n(u['acts_new'])}; dopasowania {u['units_in_changed_acts_by_match']}, wycofane {u['units_retired']}"
        )
    else:
        lines.append(
            f"Fragmenty: +{u['fragments_added']} -{u['fragments_removed']} ={u['fragments_kept']}"
        )
    sc = r.get("scope")
    if sc:
        lines.append(
            f"Zakres: domyślny {sc['current'][0]} -> {sc['current'][1]}, historia"
            f" {sc['history'][0]} -> {sc['history'][1]}, do historii"
            f" {n(sc['moved_to_history'])}, z historii {n(sc['moved_to_current'])},"
            f" zmiana statusu {n(sc['status_changed'])}"
        )
    rel = r["relations"]
    moved = {
        k: (v["added"], v["removed"])
        for k, v in rel["by_type"].items()
        if v["added"] or v["removed"]
    }
    lines.append(
        f"Powiązania ELI: {rel['total'][0]} -> {rel['total'][1]}"
        + (f", zmiany {moved}" if moved else "")
    )
    no = r["notices"]
    lines.append(
        f"Obwieszczenia: {no['total'][0]} -> {no['total'][1]}, nowy wybór {n(no['new_selection'])}, porzucone {n(no['dropped_selection'])}, inny PDF {n(no['pdf_changed'])}"
    )
    lines.append(
        f"Wersje: przejścia kategorii {r['versions']['transitions'] or 'brak'}"
    )
    changed = {s: v for s, v in r["references"]["by_status"].items() if v[0] != v[1]}
    lines.append(
        f"Odesłania: {r['references']['total'][0]} -> {r['references']['total'][1]}"
        + (f", statusy {changed}" if changed else "")
    )
    if r.get("vectors"):
        v = r["vectors"]
        lines.append(
            f"Wektory: {v.get('chunks')} fragmentów, ponownie użyte {v.get('reused')}, policzone {v.get('embedded')}"
        )
    same = [f for f, e in r["artefacts"].items() if e["sha256_equal"]]
    lines.append(f"Pliki bajtowo równe: {', '.join(same) or 'brak'}")
    other = {
        f: e["tables_differ"]
        for f, e in r["artefacts"].items()
        if e.get("tables_differ")
    }
    if other:
        lines.append(f"Tabele z różnicami: {other}")
    if r.get("timing"):
        lines.append(
            "Czas kroków [s]: " + ", ".join(f"{k} {v}" for k, v in r["timing"].items())
        )
    if r.get("runs"):
        ran = [k for k, v in r["runs"].items() if v in ("ran", "adopted")]
        why = r.get("reasons") or {}
        lines.append(
            "Przebudowane: "
            + (
                ", ".join(
                    f"{k} ({', '.join(why.get(k, []))})" if why.get(k) else k
                    for k in ran
                )
                or "brak"
            )
        )
    if r.get("cost"):
        c = r["cost"]
        lines.append(
            f"Koszt (do kroku diff): zapytania {c.get('requests')}, bajty {c.get('bytes')},"
            f" błędy {c.get('errors')}, czas {c.get('seconds')} s"
        )
    return "\n".join(lines) + "\n"


# Promotion ---------------------------------------------------------------------------------


def write_marker(marker, release, action, previous):
    marker = Path(marker)
    rel = os.path.relpath(Path(release).resolve(), marker.parent.resolve())
    write_atomic(marker, (rel + "\n").encode())
    entry = {
        "time": now(),
        "action": action,
        "from": str(previous) if previous else None,
        "to": str(Path(release).resolve()),
    }
    with (marker.parent / (marker.name + ".log")).open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def ready(release):
    """Problems that block promotion of a release (empty list: ready)."""
    release = Path(release)
    state = load_state(release)
    if state is None:
        report = verify_release(release)
        return [] if report["ok"] else report["problems"]
    if state.get("status") != "verified":
        return [f"build status is {state.get('status')}, not verified"]
    hasher = Hasher(load_hashes(release))
    ctx = Context(Config(out=release), hasher)
    for step in STEPS:
        rec = state["steps"].get(step.name)
        if (
            not rec
            or step.name == "vectors"
            and not state["params"].get("with_vectors")
        ):
            continue
        if step.name == "vectors":
            outputs = {rel: hasher.file(release / rel) for rel in rec["outputs"]}
        else:
            outputs = fingerprint_outputs(step, ctx)
        if outputs != rec["outputs"]:
            return [f"outputs of {step.name} changed after verification; rebuild"]
    return []


def promote(release, marker=MARKER):
    release = Path(release).resolve()
    marker = Path(marker)
    with Lock(marker.parent / f".{marker.name}.lock", f"Active marker {marker}"):
        problems = ready(release)
        if problems:
            raise PipelineError("Not promoted: " + "; ".join(problems))
        current = active(marker)
        if current == release:
            return {"active": str(release), "changed": False}
        entry = write_marker(marker, release, "promote", current)
    log(f"active release: {release}")
    return {"active": str(release), "changed": True, **entry}


def rollback(marker=MARKER, to=None):
    marker = Path(marker)
    with Lock(marker.parent / f".{marker.name}.lock", f"Active marker {marker}"):
        current = active(marker)
        if to is None:
            history = marker.parent / (marker.name + ".log")
            entries = jsonl(history) if history.is_file() else []
            back = [e for e in entries if e["to"] == str(current) and e["from"]]
            if not back:
                raise PipelineError("No earlier active release recorded; use --to")
            to = back[-1]["from"]
        to = Path(to).resolve()
        if to == current:
            return {"active": str(to), "changed": False}
        missing = [
            f
            for f in ("acts.sqlite", "units.sqlite", "lookup.sqlite")
            if not (to / f).is_file()
        ]
        if missing:
            raise PipelineError(f"Cannot roll back to {to}: missing {missing}")
        from tools.explorer import Explorer

        try:
            Explorer(to)
        except (ValueError, OSError) as e:
            raise PipelineError(f"Cannot roll back to {to}: {e}") from e
        entry = write_marker(marker, to, "rollback", current)
    log(f"active release: {to}")
    return {"active": str(to), "changed": True, **entry}


# CLI ---------------------------------------------------------------------------------------


def options(p):
    sub = p.add_subparsers(dest="release_cmd", required=True)
    b = sub.add_parser("build", help="build or resume a release directory")
    b.add_argument("--out", type=Path, required=True)
    b.add_argument(
        "--previous", type=Path, help="earlier release: seed, reuse, IDs, diff"
    )
    b.add_argument("--seed", type=Path, help="cache source other than --previous")
    b.add_argument("--offline", action="store_true", help="no network at all")
    b.add_argument("--year", type=int)
    b.add_argument("--as-of", type=date.fromisoformat)
    b.add_argument("--ocr", type=Path)
    b.add_argument(
        "--alternate", action="store_true", help="allow dziennikustaw.gov.pl"
    )
    b.add_argument("--tokenizer", type=Path, default=TOKENIZER)
    b.add_argument("--segmenter", choices=("current", "previous"), default="current")
    b.add_argument("--with-vectors", action="store_true")
    b.add_argument("--vector-model", dest="vector_model", type=Path, default=MODEL)
    b.add_argument("--embed-python", type=Path)
    b.add_argument("--steps", default="", help=f"comma list from {','.join(NAMES)}")
    b.add_argument("--force", default="", help="steps to rerun although up to date")
    b.add_argument("--promote", action="store_true")
    b.add_argument("--marker", type=Path, default=MARKER)
    b.add_argument(
        "--history",
        choices=tuple(HISTORY_KINDS),
        default="none",
        help="also select acts outside the default statuses (opt-in; search stays"
        " on the default scope unless asked)",
    )
    b.add_argument(
        "--local-plan",
        dest="local",
        type=Path,
        help="plan.jsonl of python -m tools.history: verified local copies to reuse",
    )
    b.add_argument("--lists", type=Path, help="ELI annual lists instead of downloading")
    b.add_argument("--only", type=Path, help="file with ELIs restricting the selection")
    b.add_argument("--max-requests", type=int, help="request budget of this run")
    b.add_argument(
        "--request-interval",
        type=float,
        help="minimum seconds between requests (never below the default 0.58)",
    )
    b.add_argument(
        "--stop-on-refusal",
        action="store_true",
        help="stop at the first HTTP 429 or 403 instead of retrying",
    )
    s = sub.add_parser("status", help="state of a build")
    s.add_argument("dir", type=Path)
    sub.add_parser("deps", help="which indexes depend on which inputs")
    v = sub.add_parser("verify", help="read-only verification of any release")
    v.add_argument("dir", type=Path)
    v.add_argument("--previous", type=Path)
    d = sub.add_parser("diff", help="differences between two releases")
    d.add_argument("a", type=Path)
    d.add_argument("b", type=Path)
    d.add_argument("--json", action="store_true")
    pr = sub.add_parser("promote", help="make a verified release active")
    pr.add_argument("dir", type=Path)
    pr.add_argument("--marker", type=Path, default=MARKER)
    rb = sub.add_parser("rollback", help="switch back to the previously active release")
    rb.add_argument("--to", type=Path)
    rb.add_argument("--marker", type=Path, default=MARKER)
    ac = sub.add_parser("active", help="print the active release")
    ac.add_argument("--marker", type=Path, default=MARKER)
    from tools import public_export

    public_export.add_options(sub)


def split(text):
    return tuple(x for x in (text or "").split(",") if x)


def main(a):
    cmd = a.release_cmd
    if cmd == "export":  # N11, tools/public_export.py
        from tools import public_export

        return public_export.main(a)
    try:
        if cmd == "build":
            state = build(
                Config(
                    out=a.out,
                    previous=a.previous,
                    seed=a.seed,
                    offline=a.offline,
                    year=a.year,
                    as_of=a.as_of,
                    ocr=a.ocr,
                    alternate=a.alternate,
                    tokenizer=a.tokenizer,
                    segmenter=a.segmenter,
                    with_vectors=a.with_vectors,
                    model=a.vector_model,
                    embed_python=a.embed_python,
                    steps=split(a.steps),
                    force=split(a.force),
                    promote=a.promote,
                    marker=a.marker,
                    history=HISTORY_KINDS[a.history],
                    local=a.local,
                    lists=a.lists,
                    only=a.only,
                    max_requests=a.max_requests,
                    stop_on_refusal=a.stop_on_refusal,
                    request_interval=a.request_interval,
                )
            )
            run = state["last_run"]
            out = {
                "status": state["status"],
                "steps": run["steps"],
                "reasons": run.get("reasons"),
                "cost": run.get("cost"),
            }
        elif cmd == "status":
            state = load_state(a.dir)
            if state is None:
                raise PipelineError(f"{a.dir} has no pipeline state")
            out = {
                "status": state["status"],
                "steps": {
                    n: {
                        k: r.get(k)
                        for k in ("status", "seconds", "error")
                        if r.get(k) is not None
                    }
                    for n, r in state["steps"].items()
                },
                "last_run": state.get("last_run"),
                "scope": scope_counts(a.dir),
                "dependencies": dependencies(),
            }
        elif cmd == "deps":
            out = dependencies()
        elif cmd == "verify":
            out = verify_release(a.dir, a.previous)
        elif cmd == "diff":
            report = diff_releases(a.a, a.b)
            if not a.json:
                print(summary_text(report), end="")
                return 0
            out = report
        elif cmd == "promote":
            out = promote(a.dir, a.marker)
        elif cmd == "rollback":
            out = rollback(a.marker, a.to)
        else:
            current = active(a.marker)
            out = {"active": str(current) if current else None, "marker": str(a.marker)}
    except PipelineError as e:
        print(f"error: {e}", file=sys.stderr)
        if cmd == "build":
            with contextlib.suppress(PipelineError, OSError, ValueError):
                resume = ((load_state(a.out) or {}).get("last_run") or {}).get("resume")
                if resume:
                    print(f"resume: {resume}", file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if cmd != "verify" or out["ok"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    options(parser)
    sys.exit(main(parser.parse_args()))
