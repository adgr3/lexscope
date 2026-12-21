"""Optional Qwen3 semantic index of an installation (B04, B05; PACKAGES.md, MODEL.md).

One choice per installation: none | small (SETS maps a choice to a distributed set; the
code is generic, beta.2 ships only qwen-small). The choice lives in
<target>/lexscope-config.json; CLI find, web and mcp started on a release of that target
read it, so nobody passes paths, digests or model names.

Distribution (release side): a lexscope-qwen-blocks-1 folder (tools/qwen_blocks.py) is
cut into raw parts of at most 1 GiB per file. A descriptor lists, in order, every part
(file name, size, SHA-256) and every assembled file (size, SHA-256) with the binding to
units.sqlite, the Ollama model (name, digest, dim) and the oldest code that reads it. The
release manifest (tools/release_dist.py) embeds the descriptors under "semantic", so the
dev signature covers them. Assembly is plain Python (no archiver), the same on Windows.

    python -m tools.semantic parts BLOCKS --release R --version V --out RELEASE_DIR \
        [--set qwen-small] [--part-size BYTES]

Installation: parts are fetched (HTTP Range resume, SHA-256 per part) or read from a local
release folder, appended one by one to files in a staging folder (bounded 1 MiB buffer;
each downloaded part is deleted after it is appended, so the peak is the assembled size
plus one part), checked with qwen_blocks.verify against the installed units.sqlite, then
renamed into semantic/<set>/<version>-<sha12>/ and activated by rewriting
semantic/<set>/ACTIVE. Older versions are never deleted, so a running reader keeps its
memory-mapped files. Interrupted runs resume from semantic/<set>/.staging-<key>/.

Model environment (only after the choice): the local Ollama (OLLAMA_HOST, loopback only)
must have the model with the exact digest of the index. With explicit consent
(--ollama-pull) a missing model is pulled through the local Ollama API from its provider
and its digest checked; a model present with another digest is never replaced. Without a
matching model, files or server, search keeps working on full text with the reason.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

SETS = {"small": "qwen-small"}  # user choice -> distributed set (beta.2: small only)
CHOICES = ("none", *SETS)
SET_NAME = re.compile(r"qwen-[a-z0-9]{1,16}")
CONFIG = "lexscope-config.json"
CONFIG_SCHEMA = "lexscope-config-1"
FOLDER = "semantic"
ACTIVE = "ACTIVE"
INSTALLED = "installed.json"
PROGRESS = "progress.json"
DESCRIPTOR = ".parts.json"  # <set>.parts.json beside the parts in a release folder
DOWNLOADS = Path("downloads") / "semantic"
MAX_PART = 1 << 30  # 1 GiB; GitHub allows 2 GiB per release asset
CHUNK = 1 << 20  # memory buffer of every copy
FILE_ORDER = ("index.json", "keys.i32", "vectors.f16")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
SHA = re.compile(r"[0-9a-f]{64}")
RETRIES = (
    8  # Windows: a file opened by another process (scanner, reader) refuses rename
)


class SemanticError(Exception):
    """Could not complete now (I/O, network, missing source); nothing was activated."""

    code = "semantic_error"


class SemanticRefused(SemanticError):
    """A part, file or set failed verification or does not fit this installation."""

    code = "semantic_refused"


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _retry(action, *args):
    """os.replace and friends, retried while Windows reports the file in use."""
    for attempt in range(RETRIES):
        try:
            return action(*args)
        except PermissionError:
            if attempt == RETRIES - 1:
                raise
            time.sleep(0.05 * 2**attempt)
    return None


def write_atomic(path, data):
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    _retry(os.replace, tmp, path)


def _numeric(version):
    m = re.match(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(version or ""))
    return tuple(int(x or 0) for x in m.groups()) if m else None


# Installation config ------------------------------------------------------------------------


def read_config(target):
    try:
        data = json.loads((Path(target) / CONFIG).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return (
        data if isinstance(data, dict) and data.get("schema") == CONFIG_SCHEMA else {}
    )


def write_config(target, **changes):
    cfg = read_config(target) or {"schema": CONFIG_SCHEMA}
    cfg.update(changes, updated=now())
    Path(target).mkdir(parents=True, exist_ok=True)
    data = json.dumps(cfg, ensure_ascii=False, indent=1).encode() + b"\n"
    write_atomic(Path(target) / CONFIG, data)
    return cfg


def configured(target):
    """The stored choice (none when unset or unknown)."""
    value = (read_config(target).get("semantic") or {}).get("choice", "none")
    return value if value in CHOICES else "none"


def target_of(release):
    """<target> of a release composed by setup (<target>/releases/<name>), else None."""
    release = Path(release).resolve()
    return release.parent.parent if release.parent.name == "releases" else None


# Descriptors --------------------------------------------------------------------------------


def validate_set(name, e):
    """Schema of one set descriptor (signature already verified by the caller)."""
    from tools import qwen_blocks

    def bad(msg):
        raise SemanticRefused(f"semantic set {name}: {msg}")

    if not SET_NAME.fullmatch(str(name)) or not isinstance(e, dict):
        bad("invalid name or entry")
    if e.get("set") != name:
        bad("descriptor names another set")
    if e.get("format") != qwen_blocks.FORMAT:
        bad(f"format {e.get('format')!r}, this code reads {qwen_blocks.FORMAT}")
    model = e.get("model") or {}
    if not (
        isinstance(model.get("name"), str)
        and isinstance(model.get("ollama_digest"), str)
        and SHA.fullmatch(model["ollama_digest"])
        and isinstance(model.get("dim"), int)
        and model["dim"] > 0
    ):
        bad("model name, Ollama digest or dimension missing")
    req = e.get("requires") or {}
    if not SHA.fullmatch(str(req.get("units.sqlite"))):
        bad("no units.sqlite binding")
    files = e.get("files")
    if not isinstance(files, list) or [f.get("name") for f in files] != list(
        FILE_ORDER
    ):
        bad(f"files must be {', '.join(FILE_ORDER)} in this order")
    seen = set()
    for f in files:
        if not isinstance(f.get("bytes"), int) or f["bytes"] <= 0:
            bad(f"invalid size of {f['name']}")
        if not SHA.fullmatch(str(f.get("sha256"))):
            bad(f"invalid SHA-256 of {f['name']}")
        parts = f.get("parts")
        if not isinstance(parts, list) or not parts:
            bad(f"{f['name']} lists no parts")
        total = 0
        for p in parts:
            pn = p.get("file") if isinstance(p, dict) else None
            if not isinstance(pn, str) or not FILE.fullmatch(pn):
                bad(f"invalid part name {pn!r}")
            if pn.casefold() in seen:
                bad(f"part {pn} listed twice")
            seen.add(pn.casefold())
            if not isinstance(p.get("size"), int) or not 0 < p["size"] <= MAX_PART:
                bad(f"part {pn}: size must be 1..{MAX_PART} bytes")
            if not SHA.fullmatch(str(p.get("sha256"))):
                bad(f"part {pn}: invalid SHA-256")
            total += p["size"]
        if total != f["bytes"]:
            bad(f"parts of {f['name']} add up to {total}, the file has {f['bytes']}")
    return e


def parts_of(entry):
    """[(file name, offset, part)] in assembly order."""
    out = []
    for f in entry["files"]:
        offset = 0
        for p in f["parts"]:
            out.append((f["name"], offset, p))
            offset += p["size"]
    return out


def sizes(entry, remote=True):
    """Transfer, installed and peak bytes of a set (B04 plan)."""
    installed = sum(f["bytes"] for f in entry["files"])
    biggest = max(p["size"] for _, _, p in parts_of(entry))
    return {
        "transfer_bytes": sum(p["size"] for _, _, p in parts_of(entry))
        if remote
        else 0,
        "installed_bytes": installed,
        # parts are appended one by one; a downloaded part is deleted after use
        "peak_bytes": installed + (biggest if remote else 0),
        "parts": len(parts_of(entry)),
    }


def key_of(entry):
    return f"{entry['version']}-{hashlib.sha256(canonical(entry).encode()).hexdigest()[:12]}"


def build_parts(
    blocks, release, out, version, set_name="qwen-small", part_size=MAX_PART, keys=True
):
    """Cut a verified blocks folder into parts in out and write <set>.parts.json there.

    Reads blocks and release only; refuses to overwrite anything."""
    from tools import qwen_blocks

    if not SET_NAME.fullmatch(set_name):
        raise SemanticError(f"invalid set name {set_name}")
    if not 0 < part_size <= MAX_PART:
        raise SemanticError(f"part size must be 1..{MAX_PART} bytes")
    blocks, out = Path(blocks), Path(out)
    problems = qwen_blocks.verify(blocks, release, hashes=True, keys=keys)
    if problems:
        raise SemanticRefused("blocks folder: " + "; ".join(problems))
    meta = qwen_blocks.load_meta(blocks)
    descriptor = out / f"{set_name}{DESCRIPTOR}"
    if descriptor.exists():
        raise SemanticError(f"{descriptor} exists: never overwritten")
    out.mkdir(parents=True, exist_ok=True)
    files = []
    for name in FILE_ORDER:
        src = blocks / name
        size = src.stat().st_size
        parts, whole = [], hashlib.sha256()
        with src.open("rb") as f:
            for i in range(max(1, -(-size // part_size))):
                pname = f"lexscope-{set_name}-{version}-{name}.{i + 1:03d}"
                dest = out / pname
                if dest.exists():
                    raise SemanticError(f"{dest} exists: never overwritten")
                h, done = hashlib.sha256(), 0
                with dest.open("xb") as d:
                    while done < min(part_size, size - i * part_size):
                        block = f.read(min(CHUNK, part_size - done))
                        if not block:
                            break
                        h.update(block)
                        whole.update(block)
                        d.write(block)
                        done += len(block)
                parts.append({"file": pname, "size": done, "sha256": h.hexdigest()})
        files.append(
            {"name": name, "bytes": size, "sha256": whole.hexdigest(), "parts": parts}
        )
    from tools import packages as pk
    from tools import project

    cfg = project.load()
    model = meta["model"]
    entry = {
        "set": set_name,
        "format": meta["format"],
        "version": version,
        "created": now(),
        "model": {
            "name": model["name"],
            "ollama_digest": model["ollama_digest"],
            "dim": model["dim"],
            "quantization": model.get("quantization"),
            "gguf_sha256": model.get("gguf_sha256"),
        },
        "count": meta["count"],
        "requires": {
            "units.sqlite": meta["units_sha256"],
            "min_code_version": pk._version(),
        },
        "files": files,
        "part_size": part_size,
        "licence_status": cfg["data_licence"]["status"],
        "licence_id": cfg["data_licence"]["id"],
        "licence_notice": "licenses/semantic.md",
    }
    entry["totals"] = sizes(entry)
    validate_set(set_name, entry)
    write_atomic(descriptor, json.dumps(entry, indent=1, ensure_ascii=False).encode())
    return entry


def read_descriptors(folder):
    """Descriptors (<set>.parts.json) of a release folder being signed, each part checked."""
    out = {}
    for path in sorted(Path(folder).glob(f"*{DESCRIPTOR}")):
        name = path.name[: -len(DESCRIPTOR)]
        entry = validate_set(name, json.loads(path.read_text(encoding="utf-8")))
        for _, _, p in parts_of(entry):
            part = Path(folder) / p["file"]
            if not part.is_file() or part.stat().st_size != p["size"]:
                raise SemanticRefused(f"part {p['file']} missing or of another size")
            if sha_file(part) != p["sha256"]:
                raise SemanticRefused(f"part {p['file']}: SHA-256 differs")
        out[name] = entry
    return out


# Installed sets ----------------------------------------------------------------------------


def set_dir(target, name):
    return Path(target) / FOLDER / name


def active_folder(target, name):
    marker = set_dir(target, name) / ACTIVE
    try:
        key = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    folder = set_dir(target, name) / key
    return (
        folder
        if key and "/" not in key and "\\" not in key and folder.is_dir()
        else None
    )


def installed_entry(folder):
    try:
        return json.loads((Path(folder) / INSTALLED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def versions(target, name):
    d = set_dir(target, name)
    if not d.is_dir():
        return []
    return sorted(
        p.name for p in d.iterdir() if p.is_dir() and not p.name.startswith(".")
    )


def check_folder(folder, entry=None, hashes=False):
    """Problems of an installed set folder (sizes; SHA-256 with hashes)."""
    from tools import qwen_blocks

    rec = installed_entry(folder)
    if rec is None:
        return ["installed.json missing or unreadable"]
    entry = entry or rec["entry"]
    problems = []
    for f in entry["files"]:
        path = Path(folder) / f["name"]
        if not path.is_file():
            problems.append(f"{f['name']}: missing")
        elif path.stat().st_size != f["bytes"]:
            problems.append(f"{f['name']}: size {path.stat().st_size} != {f['bytes']}")
        elif hashes and sha_file(path) != f["sha256"]:
            problems.append(f"{f['name']}: SHA-256 differs from the release manifest")
    if not problems:
        problems += qwen_blocks.verify(folder, None, hashes=False)
    return problems


def damaged_parts(folder, entry):
    """Parts whose byte range in an installed file differs (repair re-fetches only those)."""
    bad = []
    for name, offset, p in parts_of(entry):
        path = Path(folder) / name
        if not _range_ok(path, offset, p):
            bad.append(p["file"])
    return bad


def _range_ok(path, offset, part):
    try:
        if path.stat().st_size < offset + part["size"]:
            return False
        h, left = hashlib.sha256(), part["size"]
        with path.open("rb") as f:
            f.seek(offset)
            while left:
                block = f.read(min(CHUNK, left))
                if not block:
                    return False
                h.update(block)
                left -= len(block)
        return h.hexdigest() == part["sha256"]
    except OSError:
        return False


def _copy(src, dest, size, sha, what, offset=0):
    """Append size bytes of src (from offset) to the open dest, hashing; Refused on a
    different hash. Bounded buffer."""
    h, left = hashlib.sha256(), size
    with Path(src).open("rb") as f:
        f.seek(offset)
        while left:
            block = f.read(min(CHUNK, left))
            if not block:
                raise SemanticRefused(f"{what}: shorter than {size} bytes")
            h.update(block)
            dest.write(block)
            left -= len(block)
    if h.hexdigest() != sha:
        raise SemanticRefused(
            f"{what}: SHA-256 differs from the release manifest (damaged or swapped part)"
        )


def install(target, entry, source, units_sha, root=None, log=print, repair=False):
    """Assemble, verify and activate one set. source: {"kind": "local", "dir": D} or
    {"kind": "remote", "tag": T}. units_sha: SHA-256 of the installed units.sqlite.

    Returns a report. Raises SemanticRefused (nothing activated) or SemanticError."""
    from tools import packages as pk
    from tools import pipeline, qwen_blocks
    from tools import release_dist as rd

    name = entry["set"]
    validate_set(name, entry)
    need = _numeric(entry["requires"].get("min_code_version"))
    have = _numeric(pk._version())
    if need and have and need > have:
        raise SemanticRefused(
            f"{name} needs LexScope {entry['requires']['min_code_version']} or newer"
        )
    if entry["requires"]["units.sqlite"] != units_sha:
        raise SemanticRefused(
            f"{name} was built for another units.sqlite (foreign database): install "
            "the acts of the same release first"
        )
    key = key_of(entry)
    base = set_dir(target, name)
    base.mkdir(parents=True, exist_ok=True)
    report = {"set": name, "key": key, "version": entry["version"]}
    with pipeline.Lock(base / ".lock", f"Semantic index {base}"):
        final = base / key
        current = active_folder(target, name)
        if final.is_dir() and not repair and not check_folder(final, entry):
            _activate(target, name, final.name)
            report.update(status="present", folder=str(final), transferred_bytes=0)
            report["switched"] = current is None or current.name != final.name
            return report
        reuse = [
            base / v
            for v in versions(target, name)
            if v == key or v.startswith(key + ".repair-")
        ]
        staging = base / f".staging-{key}"
        progress = _progress(staging, entry)
        remaining = sum(
            p["size"]
            for i, (n, _, p) in enumerate(parts_of(entry))
            if i >= progress["done"]
        )
        remote = source.get("kind") == "remote"
        peak = remaining + (
            max(p["size"] for _, _, p in parts_of(entry)) if remote else 0
        )
        free = shutil.disk_usage(base).free
        if peak * 1.01 + (16 << 20) > free:
            raise SemanticError(
                f"not enough space for {name}: {peak} bytes needed at peak, {free} free"
            )
        downloads = Path(target) / DOWNLOADS / name
        fetched = reused = 0
        parts = parts_of(entry)
        for i, (fname, offset, p) in enumerate(parts):
            if i < progress["done"]:
                continue
            path = staging / fname
            if offset == 0 and path.exists():
                path.unlink()
            log(f"  {name}: część {i + 1}/{len(parts)} {p['file']} ({p['size']} B)")
            with path.open("r+b" if path.exists() else "xb") as out:
                out.truncate(offset)
                out.seek(offset)
                src = next(
                    (r / fname for r in reuse if _range_ok(r / fname, offset, p)), None
                )
                if src is not None:
                    _copy(src, out, p["size"], p["sha256"], p["file"], offset)
                    reused += 1
                elif not remote:
                    local = Path(source["dir"]) / p["file"]
                    if not local.is_file():
                        raise SemanticError(
                            f"part {p['file']} missing in {source['dir']}"
                        )
                    _copy(local, out, p["size"], p["sha256"], p["file"])
                else:
                    downloads.mkdir(parents=True, exist_ok=True)
                    got = downloads / p["file"]
                    rd.download_file(
                        rd.asset_url(source["tag"], p["file"]),
                        got,
                        p["size"],
                        p["sha256"],
                        log,
                    )
                    _copy(got, out, p["size"], p["sha256"], p["file"])
                    fetched += p["size"]
                out.flush()
                os.fsync(out.fileno())
            progress["done"] = i + 1
            write_atomic(staging / PROGRESS, json.dumps(progress).encode())
            if remote and src is None:
                with contextlib.suppress(OSError):
                    (downloads / p["file"]).unlink()
        problems = []
        for f in entry["files"]:
            if sha_file(staging / f["name"]) != f["sha256"]:
                problems.append(f"{f['name']}: SHA-256 differs")
        meta = None
        if not problems:
            meta = qwen_blocks.load_meta(staging)
            want = entry["model"]
            got = meta["model"]
            if (got["name"], got["ollama_digest"], got["dim"]) != (
                want["name"],
                want["ollama_digest"],
                want["dim"],
            ):
                problems.append("index.json names another model than the release")
            problems += qwen_blocks.verify(
                staging, root, hashes=False, keys=root is not None
            )
        if problems:
            shutil.rmtree(staging, ignore_errors=True)
            raise SemanticRefused(
                f"{name}: assembled index refused, nothing activated: "
                + "; ".join(problems[:5])
            )
        (staging / PROGRESS).unlink()
        write_atomic(
            staging / INSTALLED,
            json.dumps(
                {
                    "schema": "lexscope-semantic-installed-1",
                    "installed": now(),
                    "key": key,
                    "source": {k: v for k, v in source.items() if k != "trust"},
                    "entry": entry,
                },
                indent=1,
                ensure_ascii=False,
            ).encode(),
        )
        dest = final
        if (
            dest.exists()
        ):  # repair: the damaged version stays, a new folder is activated
            dest = base / f"{key}.repair-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
        _retry(os.replace, staging, dest)
        _activate(target, name, dest.name)
        report.update(
            status="installed",
            folder=str(dest),
            transferred_bytes=fetched,
            reused_parts=reused,
            previous=str(current) if current else None,
            switched=True,
        )
    return report


def _progress(staging, entry):
    """Resume state of a staging folder; a staging of another entry starts over."""
    staging.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads((staging / PROGRESS).read_text(encoding="utf-8"))
        if data.get("key") == key_of(entry):
            return data
    except (OSError, ValueError):
        pass
    for p in staging.iterdir():
        if p.is_file():
            p.unlink()
    data = {"key": key_of(entry), "done": 0}
    write_atomic(staging / PROGRESS, json.dumps(data).encode())
    return data


def _activate(target, name, key):
    write_atomic(set_dir(target, name) / ACTIVE, (key + "\n").encode())


# Model environment (Ollama on loopback) -----------------------------------------------------


def model_state(model):
    """{state: ok|missing|digest_mismatch|unreachable|invalid_host, ...}: one /api/tags."""
    from tools import qwen

    out = {"model": model["name"], "expected_digest": model["ollama_digest"]}
    try:
        out["server"] = qwen.ollama_url()
        tags = qwen.request("tags", timeout=10)
    except ValueError as e:
        return {**out, "state": "invalid_host", "message": str(e)}
    except OSError as e:
        return {**out, "state": "unreachable", "message": str(e)}
    for item in tags.get("models", []):
        if item.get("name") == model["name"]:
            have = item.get("digest")
            out["digest"] = have
            return {
                **out,
                "state": "ok" if have == model["ollama_digest"] else "digest_mismatch",
            }
    return {**out, "state": "missing"}


def pull(model, log=print, timeout=3600):
    """Pull a missing model through the local Ollama API, then check its digest.

    Never called for a model that is present: a tag with another digest is the user's
    own model and stays untouched."""
    import http.client

    from tools import qwen

    state = model_state(model)
    if state["state"] != "missing":
        return state
    host, port = qwen.ollama_address()
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    last = None
    try:
        conn.request(
            "POST",
            "/api/pull",
            json.dumps({"model": model["name"], "stream": True}),
            {"Content-Type": "application/json"},
        )
        r = conn.getresponse()
        if r.status != 200:
            raise SemanticError(f"Ollama pull HTTP {r.status}")
        shown = 0.0
        for line in r:
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("error"):
                raise SemanticError(f"Ollama pull: {msg['error']}")
            last = msg.get("status")
            if time.monotonic() - shown > 5 and msg.get("total"):
                shown = time.monotonic()
                log(
                    f"  ollama pull {model['name']}: {last} "
                    f"{msg.get('completed', 0) >> 20}/{msg['total'] >> 20} MB"
                )
    except (OSError, http.client.HTTPException) as e:
        raise SemanticError(f"Ollama pull interrupted: {e}") from e
    finally:
        conn.close()
    state = model_state(model)
    if state["state"] == "digest_mismatch":
        raise SemanticRefused(
            f"{model['name']} pulled with digest {state.get('digest')}, the index needs "
            f"{model['ollama_digest']}: the tag has moved to another model. Semantic "
            "search stays off; the pulled model was left in Ollama untouched."
        )
    if state["state"] != "ok":
        raise SemanticError(f"pull ended ({last}), model state {state['state']}")
    return {**state, "pulled": True}


# Search (CLI, MCP, web) ----------------------------------------------------------------------


class Semantic:
    """The configured index for retrieval.Finder: lazy model check (one /api/tags, again
    after CHECK_EVERY seconds or after an error), one /api/embed per query. Any problem
    raises retrieval.SemanticUnavailable, so hybrid falls back to full text."""

    offset_field = "char_offset"
    CHECK_EVERY = 300

    def __init__(self, folder=None, root=None, units_sha=None, problem=None):
        self.problem, self.index, self.checked = problem, None, 0.0
        if folder is not None and problem is None:
            from tools import qwen_blocks

            try:
                self.index = qwen_blocks.BlockIndex(root, folder, units_sha)
            except (ValueError, OSError, KeyError, ImportError) as e:
                self.problem = (
                    f"semantic index {Path(folder).name} cannot be used ({e}); "
                    "lexscope setup --semantic small repairs or updates it."
                )

    def _unavailable(self, message):
        from tools.retrieval import SemanticUnavailable

        return SemanticUnavailable(message)

    @property
    def model(self):
        """(Ollama model name, digest, dim) of the index, or None when unusable."""
        idx = self.index
        return (idx.name, idx.hash, idx.dim) if idx is not None else None

    def search(self, q, k, extra=()):
        """extra: vectors of the sync overlay for the same model (BlockIndex.query)."""
        if self.problem:
            raise self._unavailable(self.problem)
        idx = self.index
        try:
            if time.monotonic() - self.checked > self.CHECK_EVERY or not self.checked:
                state = model_state({"name": idx.name, "ollama_digest": idx.hash})
                if state["state"] != "ok":
                    raise self._unavailable(model_message(state))
                self.checked = time.monotonic()
            return idx.query(q, k, extra)
        except OSError as e:
            self.checked = 0.0
            raise self._unavailable(f"Ollama does not answer ({e}).") from e
        except ValueError as e:
            from tools.retrieval import SemanticUnavailable

            self.checked = 0.0
            if isinstance(e, SemanticUnavailable):
                raise
            raise self._unavailable(str(e)) from e

    def chunk_span(self, text, offset):
        from tools import qwen

        return offset, min(len(text), offset + qwen.WIDTH)


def model_message(state):
    name = state.get("model")
    return {
        "unreachable": f"local Ollama not reachable at {state.get('server')}: start "
        "Ollama.",
        "invalid_host": state.get("message", "OLLAMA_HOST is not a loopback address."),
        "missing": f"model {name} is not in the local Ollama: lexscope setup --semantic "
        "small --ollama-pull fetches it.",
        "digest_mismatch": f"model {name} in Ollama has digest "
        f"{(state.get('digest') or '')[:12]}, the index needs "
        f"{state['expected_digest'][:12]}; LexScope does not replace your model.",
    }.get(state["state"], f"model state {state['state']}")


def units_sha_of(release):
    """SHA-256 of units.sqlite from the acts package record (no hashing), else hashed."""
    from tools import packages as pk

    release = Path(release)
    target = target_of(release)
    acts = pk.composition(release).get("acts")
    if acts and target is not None:
        with contextlib.suppress(OSError, ValueError, KeyError):
            files = pk._record(target, acts)["files"]
            return next(f["sha256"] for f in files if f["path"] == "units.sqlite")
    return sha_file(release / "units.sqlite")


def attach(app, release):
    """Attach the configured index to an Explorer. Returns a status dict or None
    (choice none). Reads files only: no model call at startup."""
    target = target_of(release)
    if target is None:
        return None
    choice = configured(target)
    if choice == "none":
        return None
    name = SETS[choice]
    folder = active_folder(target, name)
    if folder is None:
        sem = Semantic(
            problem=f"semantic search {choice} is selected but {name} is not installed: "
            "lexscope setup --semantic small with the release source installs it."
        )
    else:
        try:
            units = units_sha_of(release)
        except OSError as e:
            units = None
            sem = Semantic(problem=f"units.sqlite unreadable: {e}")
        if units is not None:
            sem = Semantic(folder, release, units)
    app.finder.vectors = sem
    return {
        "choice": choice,
        "set": name,
        "folder": str(folder) if folder else None,
        "ready": sem.problem is None,
        "problem": sem.problem,
    }


# Status, verify --------------------------------------------------------------------------


def status(target, release=None, hashes=False):
    target = Path(target)
    out = {"choice": configured(target), "config": str(target / CONFIG), "sets": {}}
    units = None
    if release is not None:
        with contextlib.suppress(OSError):
            units = units_sha_of(release)
    for name in sorted({*SETS.values(), *_installed_names(target)}):
        folder = active_folder(target, name)
        info = {
            "active": str(folder) if folder else None,
            "versions": versions(target, name),
        }
        if folder is not None:
            rec = installed_entry(folder) or {}
            entry = rec.get("entry")
            problems = check_folder(folder, entry, hashes)
            info.update(
                version=(entry or {}).get("version"),
                model=(entry or {}).get("model"),
                state="ok" if not problems else "damaged",
                problems=problems[:10],
                fits_active_acts=None
                if units is None or entry is None
                else entry["requires"]["units.sqlite"] == units,
                bytes=sum(f["bytes"] for f in (entry or {}).get("files", [])),
            )
            if problems and entry:
                info["damaged_parts"] = damaged_parts(folder, entry) if hashes else None
        else:
            info["state"] = "not_installed"
        staging = list(set_dir(target, name).glob(".staging-*"))
        if staging:
            info["unfinished"] = [p.name for p in staging]
        out["sets"][name] = info
    return out


def _installed_names(target):
    d = Path(target) / FOLDER
    return [p.name for p in d.iterdir() if p.is_dir()] if d.is_dir() else []


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="python -m tools.semantic", description=__doc__.split("\n\n")[0]
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("parts", help="cut a blocks folder into release parts")
    b.add_argument("blocks", type=Path)
    b.add_argument(
        "--release", type=Path, required=True, help="release with units.sqlite"
    )
    b.add_argument("--version", required=True)
    b.add_argument("--out", type=Path, required=True)
    b.add_argument("--set", default="qwen-small")
    b.add_argument("--part-size", type=int, default=MAX_PART)
    a = p.parse_args(argv)
    try:
        entry = build_parts(a.blocks, a.release, a.out, a.version, a.set, a.part_size)
    except (SemanticError, OSError, ValueError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(
        json.dumps(
            {"ok": True, "set": entry["set"], "totals": entry["totals"]}, indent=1
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
