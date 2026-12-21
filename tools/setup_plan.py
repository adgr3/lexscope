"""Diagnostics and the installation plan (N04, SETUP.md): doctor, status, setup --dry-run.

python lexscope.py doctor [--target DIR] [--json]
python lexscope.py status [--target DIR] [--json]
python lexscope.py setup --dry-run --profile extended --embeddings auto --json

Three layers, so that the installer (N05) can execute the very same plan from the
wizard and from flags:

1. detect_environment(target, probes) and inspect_installation(...) only read: OS,
   Python, dependencies (package metadata, no imports), disk, RAM, GPU (no torch), the
   releases and the state of every index. SQLite is opened with mode=ro and only after
   the file header, journal and temporary files have been checked. Nothing is written,
   created, locked or downloaded, and no judgment store is ever opened.
2. build_plan(env, installation, choices, catalogue) is a pure function returning one
   JSON-ready dict: components, actions, sizes, licences, provenance, steps, problems.
3. main() renders the result as one JSON object on stdout (--json) or as Polish text.

Component metadata lives in tools/setup_catalogue.json. A size that is not known is null
with a reason; sizes of an existing local copy are reported separately as
measured_locally. Exit codes are listed in EXIT and in SETUP.md.
"""

import importlib.metadata
import json
import os
import platform
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOGUE = Path(__file__).with_name("setup_catalogue.json")
DEFAULT_TARGET = ROOT / "data"
SCHEMA = "lexscope-setup-1"
COMMANDS = ("doctor", "status", "setup")
EMBEDDINGS = ("off", "auto", "on")
DEVICES = ("auto", "cpu", "gpu")
MCP_CLIENTS = ("none", "codex", "claude", "claude-desktop", "antigravity", "generic")
TEXT_INDEX = ("local", "prebuilt")  # B03: lookup.sqlite built here or a signed package
SEMANTIC = ("none", "small")  # B05: Qwen index of the installation (tools/semantic.py)
# Extras needed by optional features (pyproject.toml [project.optional-dependencies]).
EMBEDDING_EXTRAS = ("semantic",)
EXIT = {
    "ok": 0,  # report, plan or installation done, nothing blocks
    "error": 1,  # could not inspect or write (I/O, --release is not a directory)
    "usage": 2,  # invalid or missing parameter (argparse uses 2 as well)
    "blocked": 3,  # doctor found a problem / the plan cannot run here; nothing changed
    "partial": 4,  # done what was available; some selected components are unavailable
    "integrity": 5,  # a package was refused or verify found a damaged installation
    "interrupted": 6,  # stopped mid-way (Ctrl+C); the same command resumes
    "cancelled": 7,  # the wizard was declined; nothing changed
}
SQLITE_MAGIC = b"SQLite format 3\x00"
WRITES = ("install", "repair", "update")  # plan actions that change the target


class SetupError(Exception):
    pass


class ChoiceError(SetupError):
    """Invalid combination of setup parameters; names the parameter (N05 contract)."""

    def __init__(self, parameter, message):
        super().__init__(message)
        self.parameter = parameter


# Catalogue ---------------------------------------------------------------------------------


def load_catalogue(path=CATALOGUE, model_manifest=None, packages=(), release=None):
    """Component metadata with values derived from tracked manifests filled in.

    packages: local package paths (setup --package); their manifests replace the
    unknown sizes and the source of their component (tools/packages.describe).
    release: a verified release manifest (tools/release_dist.py, S10) does the same for
    every component it lists."""
    cat = json.loads(Path(path).read_text(encoding="utf-8"))
    from tools import model_fetch

    manifest = model_manifest or model_fetch.pinned_manifest()
    info = model_fetch.source_info(manifest)
    derived = {
        "model_manifest_runtime": (
            sum(
                f["size"]
                for f in manifest["files"].values()
                if f["profile"] == "runtime"
            ),
            "tools/model_manifest.json (pliki runtime)",
        ),
        "model_manifest_upstream": (
            info["transfer_bytes"],
            "tools/model_manifest.json (pliki upstream pobierane od producenta)",
        ),
        "model_manifest_download": (
            info["disk_bytes"],
            "tools/model_manifest.json (pliki upstream i eksport encoder.onnx)",
        ),
    }
    for comp in cat["components"].values():
        if comp.get("licence_from") == "model_manifest":
            comp["licence"] = manifest.get("licence")
        if comp.get("source_from") == "model_manifest":  # S08: producer download
            comp["source"] = {
                **comp["source"],
                **{
                    k: info[k]
                    for k in ("provider", "model", "revision", "url", "files")
                },
                "redistributed_by_lexscope": False,
            }
        for size in comp["sizes"].values():
            if size.get("from") in derived:
                size["bytes"], size["source"] = derived[size.pop("from")]
                size.pop("reason", None)
        if comp["source"].get("status") == "github_release":  # S10
            from tools import release_dist

            comp["source"]["url_template"] = release_dist.url_template()
    for p in packages:
        apply_package(cat, p)
    if release is not None:
        apply_release(cat, release)
    return cat


def apply_release(cat, rel):
    """Sizes and source of every component listed by a verified release manifest (S10)."""
    from tools import release_dist

    m = rel["manifest"]
    remote = rel["origin"] == "github_release"
    where = f"tag {m['tag']} w GitHub Releases" if remote else rel["dir"]
    src = f"manifest wydania {m['version']} ({where})"
    for cid, c in release_dist.entries(rel).items():
        comp = cat["components"].get(cid)
        if comp is None:
            continue
        comp["sizes"] = {
            "transfer": {"bytes": c["size"], "source": src},
            "unpacked": {"bytes": c["unpacked_bytes"], "source": src},
            "peak_update": {
                "bytes": c["shipped_bytes"],
                "source": src + ": nowe pliki obok zachowanej poprzedniej wersji",
            },
        }
        comp["source"] = {
            "status": "release_package",
            "origin": rel["origin"],
            "url": release_dist.asset_url(m["tag"], c["file"]) if remote else None,
            "path": str(release_dist.path_of(rel, cid)),
            "file": c["file"],
            "release": m["version"],
            "tag": m["tag"],
            "version": c["version"],
            "created": c["created"],
            "manifest_sha256": c["manifest_sha256"],
            "sha256": c["sha256"],
            "signing": m["signing"],
            "key_id": c["key_id"],
            "signature": rel["signature"]["status"],
            "expect": release_dist.expect_of(rel, cid),
            "reason": (
                "Pobranie z GitHub Releases po zgodzie, SHA-256 przed użyciem, podpis "
                "paczki i jej manifest wobec manifestu wydania przed aktywacją."
                if remote
                else "Paczka z lokalnego katalogu wydania: rozmiar i SHA-256 wobec "
                "podpisanego manifestu wydania, potem podpis paczki przed aktywacją."
            ),
        }
    cat["semantic_sets"] = {
        n: {
            "entry": e,
            "origin": rel["origin"],
            "dir": rel["dir"],
            "tag": m["tag"],
            "release": m["version"],
        }
        for n, e in m.get("semantic", {}).items()
    }
    cat["release"] = {
        "version": m["version"],
        "tag": m["tag"],
        "origin": rel["origin"],
        "dir": rel["dir"],
        "base_url": rel.get("base_url"),
        "signing": m["signing"],
        "signature": rel["signature"],
        "manifest_sha256": rel["manifest_sha256"],
        "created": m["created"],
        "counts": m.get("counts"),
        "totals": m.get("totals"),
        "licence": m.get("licence"),
        "code": m.get("code"),
        "components": sorted(release_dist.entries(rel)),
        "missing_files": rel.get("missing_files", []),
        "warnings": rel["warnings"],
    }


def apply_package(cat, path):
    """Sizes and source of one component from a local package manifest (N06)."""
    from tools import packages

    try:
        d = packages.describe(path)
    except (packages.PackageError, OSError, ValueError) as e:
        raise ChoiceError("--package", f"Paczka {path}: {e}") from e
    comp = cat["components"].get(d["component"])
    if comp is None:
        raise ChoiceError(
            "--package", f"Paczka {d['component']} nie jest komponentem instalacji."
        )
    src = f"manifest paczki {d['component']} {d['version']} ({d['path']})"
    comp["sizes"] = {
        "transfer": {
            "bytes": d["transfer_bytes"],
            "source": f"rozmiar pliku {d['path']}",
        },
        "unpacked": {"bytes": d["unpacked_bytes"], "source": src},
        "peak_update": {
            "bytes": d["peak_update_bytes"],
            "source": src + ": nowe pliki obok zachowanej poprzedniej wersji",
        },
    }
    comp["source"] = {
        "status": "local_package",
        "url": None,
        "path": d["path"],
        "version": d["version"],
        "created": d["created"],
        "manifest_sha256": d["manifest_sha256"],
        "signature": d["signature"],
        "reason": "Lokalna paczka. Instalacja: lexscope package install (PACKAGES.md).",
    }


# Environment probes ------------------------------------------------------------------------


class Probes:
    """Read-only probes of the machine. Tests replace single methods."""

    def system(self):
        return {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "platform": platform.platform(),
        }

    def python(self):
        return {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "executable": sys.executable,
        }

    def sqlite(self):
        with closing(sqlite3.connect(":memory:")) as db:
            try:
                db.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
                fts5 = True
            except sqlite3.OperationalError:
                fts5 = False
        return {"version": sqlite3.sqlite_version, "fts5": fts5}

    def distribution(self, name):
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return None

    def which(self, name):
        return shutil.which(name)

    def disk_usage(self, path):
        u = shutil.disk_usage(path)
        return {"total_bytes": u.total, "free_bytes": u.free}

    def writable(self, path):
        return os.access(path, os.W_OK | os.X_OK)

    def memory(self):
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            values = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    values[key] = int(parts[0]) * 1024
            return {
                "total_bytes": values.get("MemTotal"),
                "available_bytes": values.get("MemAvailable"),
                "method": "/proc/meminfo",
            }
        if sys.platform == "win32":
            return _windows_memory()
        try:
            total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            return {
                "total_bytes": None,
                "available_bytes": None,
                "method": None,
                "reason": "Nie udało się odczytać pamięci w tym systemie.",
            }
        return {
            "total_bytes": total,
            "available_bytes": None,
            "method": "sysconf",
            "reason": "Dostępna pamięć nie jest odczytywana w tym systemie.",
        }

    def gpu(self):
        """NVIDIA devices from the driver, without torch or CUDA libraries."""
        devices = []
        info = Path("/proc/driver/nvidia/gpus")
        if info.is_dir():
            for d in sorted(info.iterdir()):
                f = d / "information"
                if f.is_file():
                    model = re.search(
                        r"^Model:\s*(.+)$", f.read_text(encoding="utf-8"), re.MULTILINE
                    )
                    devices.append({"name": model.group(1).strip() if model else None})
            if devices:
                return {"detected": True, "devices": devices, "method": "procfs"}
        smi = self.which("nvidia-smi")
        if smi:
            try:
                out = subprocess.run(
                    [
                        smi,
                        "--query-gpu=name,memory.total",
                        "--format=csv,noheader,nounits",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    stdin=subprocess.DEVNULL,
                    check=False,
                ).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            for line in out.splitlines():
                name, _, mem = line.partition(",")
                if name.strip():
                    mib = mem.strip()
                    devices.append(
                        {
                            "name": name.strip(),
                            "memory_bytes": int(mib) * 1024 * 1024
                            if mib.isdigit()
                            else None,
                        }
                    )
            if devices:
                return {"detected": True, "devices": devices, "method": "nvidia-smi"}
        return {"detected": False, "devices": [], "method": "procfs, nvidia-smi"}


def _windows_memory():
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    s = Status()
    s.dwLength = ctypes.sizeof(Status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
    return {
        "total_bytes": s.ullTotalPhys,
        "available_bytes": s.ullAvailPhys,
        "method": "GlobalMemoryStatusEx",
    }


PROBES = Probes()


def requirements(pyproject=ROOT / "pyproject.toml"):
    """requires-python, core dependencies and extras declared in pyproject.toml."""
    import tomllib

    data = tomllib.loads(Path(pyproject).read_text(encoding="utf-8"))["project"]
    name = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

    def parse(specs):
        return [
            {"name": name.match(s).group(1), "requirement": s.strip()} for s in specs
        ]

    return {
        "python": data.get("requires-python"),
        "core": parse(data.get("dependencies", [])),
        "extras": {
            k: parse(v) for k, v in data.get("optional-dependencies", {}).items()
        },
    }


def python_ok(version, spec):
    """Only the >=X.Y form used by pyproject.toml; anything else is reported as None."""
    m = re.fullmatch(r"\s*>=\s*(\d+)\.(\d+)\s*", spec or "")
    if not m:
        return None
    have = tuple(int(x) for x in version.split(".")[:2])
    return have >= (int(m.group(1)), int(m.group(2)))


def existing_parent(path):
    path = Path(path).absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def detect_environment(target, probes=None):
    """Read-only facts about the machine and the target directory."""
    p = probes or PROBES
    target = Path(target).absolute()
    req = requirements()
    py = p.python()
    deps = []
    for d in req["core"]:
        version = p.distribution(d["name"])
        deps.append({**d, "installed": version, "ok": version is not None})
    extras = {}
    for extra, items in req["extras"].items():
        rows = [{**d, "installed": p.distribution(d["name"])} for d in items]
        extras[extra] = {
            "installed": all(r["installed"] for r in rows),
            "packages": rows,
        }
    checked = existing_parent(target)
    exists = target.is_dir()
    return {
        "os": p.system(),
        "python": {
            **py,
            "required": req["python"],
            "ok": python_ok(py["version"], req["python"]),
        },
        "sqlite": p.sqlite(),
        "dependencies": {"core": deps, "extras": extras},
        "tools": {"uv": p.which("uv") is not None},
        "target": {
            "path": str(target),
            "exists": exists,
            "is_dir": exists or not target.exists(),
            "checked_path": str(checked),
            "writable": p.writable(checked),
            "will_create": not target.exists(),
        },
        "disk": {"path": str(checked), **p.disk_usage(checked)},
        "memory": p.memory(),
        "gpu": {
            **p.gpu(),
            "note": "GPU jest opcjonalne: wyszukiwanie i zapytania semantyczne działają na CPU. "
            "GPU służy tylko do budowy wektorów w osobnym środowisku (MODEL.md).",
        },
    }


# Installation (read-only) ------------------------------------------------------------------


def _ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)


def inspect_sqlite(path, tables=()):
    """State of one SQLite index without writing: ok, missing, incomplete, unreadable."""
    path = Path(path)
    out = {"path": str(path), "bytes": None}
    if not path.exists():
        return {**out, "state": "missing"}
    if not path.is_file():
        return {**out, "state": "unreadable", "reason": "To nie jest plik."}
    size = path.stat().st_size
    out["bytes"] = size
    leftovers = sorted(
        x.name
        for x in path.parent.glob(f".{path.name}.*tmp")
        if x.name != path.name  # pipeline.write_atomic: .<name>.<pid>.tmp
    ) + [
        x.name
        for x in (path.with_name(path.name + "-journal"), Path(f"{path}.tmp"))
        if x.exists()
    ]
    if leftovers:
        return {
            **out,
            "state": "incomplete",
            "reason": "Przerwany zapis: pozostały pliki " + ", ".join(leftovers),
        }
    with path.open("rb") as f:
        head = f.read(100)
    if size == 0 or not head.startswith(SQLITE_MAGIC):
        return {**out, "state": "incomplete", "reason": "Brak nagłówka SQLite."}
    if len(head) >= 100:
        page = int.from_bytes(head[16:18], "big")
        page = 65536 if page == 1 else page
        pages = int.from_bytes(head[28:32], "big")
        valid = head[24:28] == head[92:96]  # in-header size is trustworthy
        if valid and pages and size < page * pages:
            return {
                **out,
                "state": "incomplete",
                "reason": f"Plik obcięty: {size} B zamiast {page * pages} B.",
            }
    try:
        with closing(_ro(path)) as db:
            names = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
    except sqlite3.Error as e:
        return {**out, "state": "unreadable", "reason": f"SQLite: {e}"}
    missing = [t for t in tables if t not in names]
    if missing:
        return {
            **out,
            "state": "incomplete",
            "reason": "Brak tabel: " + ", ".join(missing),
        }
    wal = path.with_name(path.name + "-wal")
    if wal.exists():
        out["note"] = (
            "Istnieje plik -wal: baza jest otwarta do zapisu lub zapis przerwano."
        )
    return {**out, "state": "ok"}


def inspect_vectors(path):
    """Committed vector spaces of a release (cheap: stat only, no hashing)."""
    from tools import vecstore

    path = Path(path)
    out = {"path": str(path), "bytes": None, "spaces": []}
    if not path.is_dir():
        return {**out, "state": "missing"}
    problems = []
    for d in sorted(x for x in path.iterdir() if x.is_dir()):
        entry = {"name": d.name}
        try:
            index = vecstore.read_space(d)
        except (ValueError, KeyError, OSError) as e:
            problems.append(f"{d.name}: {e}")
            entry["state"] = "incomplete"
            entry["reason"] = str(e)
        else:
            if index is None:
                entry["state"] = "incomplete"
                entry["reason"] = (
                    "Brak manifest.json (budowa nie została zatwierdzona)."
                )
                problems.append(f"{d.name}: brak manifest.json")
            else:
                entry.update(
                    state="ok",
                    model=index.tag.get("model"),
                    format=index.tag.get("format"),
                    chunks=index.tag.get("chunks"),
                )
        if (d / "journal.bin").exists() or (d / "manifest.json.tmp").exists():
            entry["note"] = "Przerwana budowa: dziennik lub tymczasowy manifest."
        out["spaces"].append(entry)
    legacy = path / "manifest.json"
    if legacy.is_file():
        try:
            tag = json.loads(legacy.read_text(encoding="utf-8"))
            out["spaces"].append(
                {
                    "name": "(legacy)",
                    "state": "ok",
                    "model": tag.get("model"),
                    "format": tag.get("format"),
                    "note": "Stary układ: pliki sprawdza dopiero retrieval przy wczytaniu.",
                }
            )
        except ValueError as e:
            problems.append(f"legacy manifest: {e}")
    if any(s["state"] == "ok" for s in out["spaces"]) and not problems:
        return {**out, "state": "ok"}
    if not out["spaces"] and not problems:
        return {**out, "state": "missing", "reason": "Pusty katalog wektorów."}
    return {**out, "state": "incomplete", "reason": "; ".join(problems) or None}


def inspect_model(path):
    """Runtime files of a model folder against its manifest; sizes only, no hashing."""
    from tools import verify_model

    path = Path(path)
    out = {"path": str(path), "bytes": None}
    if not path.is_dir():
        return {**out, "state": "missing"}
    manifest = verify_model.manifest_for(path)
    problems = verify_model.check_files(path, manifest, hashes=False, export=False)
    out["model"] = manifest.get("model")
    out["revision"] = manifest.get("revision")
    if problems:
        return {**out, "state": "incomplete", "reason": "; ".join(problems)}
    return {**out, "state": "ok"}


def tree_bytes(path):
    """Bytes of regular files under path (symlinks not followed), and file count."""
    path = Path(path)
    if path.is_file():
        return path.stat().st_size, 1
    total = count = 0
    for base, _dirs, files in os.walk(path):
        for name in files:
            f = Path(base, name)
            if not f.is_symlink():
                total += f.stat().st_size
                count += 1
    return total, count


def read_release_info(release):
    info = {}
    sync = Path(release) / "sync.json"
    if sync.is_file():
        try:
            data = json.loads(sync.read_bytes())
            info = {k: data.get(k) for k in ("as_of", "selected", "by_kind")}
        except ValueError:
            info = {"error": "sync.json nie jest poprawnym JSON."}
    from tools import pipeline

    try:
        state = pipeline.load_state(release)
    except (pipeline.PipelineError, ValueError):
        state = {"status": "unknown"}
    info["build_status"] = state.get("status") if state else None
    return info


def list_releases(folder, active):
    if not folder.is_dir():
        return []
    out = []
    for d in sorted(x for x in folder.iterdir() if x.is_dir()):
        out.append(
            {
                "name": d.name,
                "path": str(d),
                "active": active is not None and d.resolve() == active,
                "has_acts": (d / "acts.sqlite").is_file(),
                **read_release_info(d),
            }
        )
    return out


def inspect_sample(db):
    db = Path(db)
    state = inspect_sqlite(db, ("versions", "idx"))
    source = ROOT / "sample/constitution.jsonl"
    out = {"source": str(source), "source_exists": source.is_file(), "index": state}
    if state["state"] == "ok":
        with closing(_ro(db)) as conn:
            out["records"] = conn.execute("SELECT count(*) FROM versions").fetchone()[0]
    return out


def package_states(release, catalogue, indexes):
    """Components of a release composed from packages (N06), judged against their own
    manifests (stat only, no hashing): an optional index a package does not ship is not
    missing. Full SHA-256 checks: setup --verify."""
    from tools import packages as pk

    if release is None:
        return {}
    try:
        composed = pk.composition(release)
    except (OSError, ValueError, KeyError) as e:
        return {"acts": {"state": "partial", "reason": f"packages.json: {e}"}}
    root = Path(release).parent.parent  # <target>/releases/pkg-…
    out = {}
    for cid, entry in composed.items():
        info = {
            "version": entry.get("version"),
            "manifest_sha256": entry.get("manifest_sha256"),
            "created": entry.get("created"),
        }
        problems = []
        try:
            rec = json.loads(
                (root / entry["dir"] / pk.INSTALLED).read_text(encoding="utf-8")
            )
            files = rec["manifest"]["files"]
        except (OSError, ValueError, KeyError) as e:
            problems.append(f"zapis instalacji paczki: {e}")
            files = []
        for f in files:
            path = Path(release) / f["path"]
            if not path.is_file():
                problems.append(f"brak {f['path']}")
            elif path.stat().st_size != f["size"]:
                problems.append(f"{f['path']}: inny rozmiar niż w manifeście")
        shipped = {Path(f["path"]).name for f in files}
        for name in catalogue["components"].get(cid, {}).get("indexes", ()):
            idx = indexes.get(name, {})
            spec = catalogue["indexes"][name]
            if spec["path"] in shipped and idx.get("state") in (
                "incomplete",
                "unreadable",
            ):
                problems.append(f"{name}: {idx.get('reason')}")
        out[cid] = {
            "state": "partial" if problems else "complete",
            "package": info,
            "package_problems": problems[:20],
        }
    return out


def inspect_installation(target, catalogue, release=None, model=None, sample_db=None):
    """Releases, the inspected release, per-index and per-component states (read-only)."""
    from tools import pipeline

    target = Path(target).absolute()
    marker = target / "releases" / "ACTIVE"
    active = pipeline.active(marker)
    if release is not None:
        release = Path(release).absolute()
        if not release.is_dir():
            raise SetupError(f"--release {release} nie jest katalogiem")
        chosen, why = release, "--release"
    elif active is not None:
        chosen, why = active, "ACTIVE"
    else:
        chosen, why = None, None
    model_dir = Path(model).absolute() if model else None
    indexes = {}
    for name, spec in catalogue["indexes"].items():
        if spec["kind"] == "model":
            installed = chosen / "model" if chosen is not None else None
            if model_dir is None and installed is not None and installed.is_dir():
                path = installed  # model package in a composed release (N06)
            else:
                path = model_dir or target / spec["path"]
            indexes[name] = inspect_model(path)
        elif chosen is None:
            indexes[name] = {
                "path": None,
                "bytes": None,
                "state": "missing",
                "reason": "Brak wydania.",
            }
        elif spec["kind"] == "vectors":
            indexes[name] = inspect_vectors(chosen / spec["path"])
        else:
            indexes[name] = inspect_sqlite(
                chosen / spec["path"], spec.get("tables", ())
            )
    components = {}
    for cid, comp in catalogue["components"].items():
        names = comp["indexes"]
        if not names:
            continue  # judgments: never inspected here
        states = [indexes[n]["state"] for n in names]
        state = (
            "complete"
            if all(s == "ok" for s in states)
            else "missing"
            if all(s == "missing" for s in states)
            else "partial"
        )
        measured = None
        if state != "missing":
            total = files = 0
            paths = [indexes[n]["path"] for n in names if indexes[n]["path"]]
            base = chosen if chosen is not None else target
            paths += [str(base / p) for p in comp.get("optional_paths", ())]
            for p in paths:
                if Path(p).exists():
                    b, c = tree_bytes(p)
                    total, files = total + b, files + c
            measured = {
                "bytes": total,
                "files": files,
                "basis": "measured_locally",
                "note": "Rozmiar obecnej lokalnej kopii na tym komputerze, nie rozmiar paczki. "
                "Pliki z twardymi dowiązaniami liczone w całości.",
            }
        components[cid] = {
            "state": state,
            "indexes": {n: indexes[n]["state"] for n in names},
            "measured_locally": measured,
        }
    for cid, pkg in package_states(chosen, catalogue, indexes).items():
        if cid in components:
            components[cid].update(pkg)
    compat = None
    if chosen is not None and all(
        indexes[n]["state"] == "ok" for n in ("model", "vectors")
    ):
        from tools import embeddings

        try:
            problems = embeddings.compatibility(chosen, indexes["model"]["path"])
        except (OSError, ValueError, KeyError, sqlite3.Error) as e:
            problems = [str(e)]
        compat = {"compatible": not problems, "problems": problems}
    from tools import semantic

    try:
        sem_status = semantic.status(target, chosen)
    except (OSError, ValueError, KeyError) as e:
        sem_status = {"choice": "none", "sets": {}, "error": str(e)}
    sync = None  # beta.3 U05: local ELI sync overlay, read-only, distinct dates
    if active is not None and (target / "sync").is_dir():
        from tools import sync_read

        try:
            sync = sync_read.summary(target=target)
        except (OSError, ValueError, KeyError, sqlite3.Error) as e:
            sync = {
                "available": False,
                "error": {"code": "unreadable", "message": str(e)},
            }
    return {
        "target": str(target),
        "marker": str(marker),
        "sync": sync,
        "semantic": sem_status,
        "embeddings_compat": compat,
        "active_release": str(active) if active else None,
        "release": str(chosen) if chosen else None,
        "release_source": why,
        "release_info": read_release_info(chosen) if chosen else None,
        "releases": list_releases(target / "releases", active),
        "sample": inspect_sample(sample_db or target / "law.sqlite"),
        "indexes": indexes,
        "components": components,
    }


# Choices and the plan (pure) ---------------------------------------------------------------


@dataclass
class Choices:
    profile: str = "basic"
    components: tuple = ()
    embeddings: str = "off"
    device: str = "auto"
    judgments_sources: tuple = ()
    mcp: str = "none"
    mcp_config: str | None = None  # client config file (N07), resolved from HOME
    mcp_write: bool = False  # merge the entry into mcp_config (N07)
    offline: bool = False
    target: str = ""
    model: str | None = None
    packages: tuple = ()  # local package paths chosen for components (N05)
    model_download: bool = False  # S08: consent to download from the producer
    model_dir: str | None = None  # S08: verify and use an existing local model folder
    model_python: str | None = None  # S08: interpreter with torch for the ONNX export
    require_embeddings: bool = False  # S08: a missing model or vectors is exit 4
    release_tag: str | None = None  # S10: GitHub release of tools/project.json
    release_download: bool = False  # S10: consent to download its packages
    text_index: str = "local"  # B03: local build of lookup.sqlite or the prebuilt one
    semantic: str = "none"  # B05: none | small (Qwen index, tools/semantic.py)
    semantic_from: str | None = None  # "--semantic" or "config" (stored choice)
    ollama_pull: bool = False  # B05: consent to pull the missing model into Ollama
    defaults: tuple = field(default=())  # parameters that were not given explicitly


def validate(choices, catalogue):
    """Raise ChoiceError(parameter, message) for an impossible combination."""
    profiles = catalogue["profiles"]
    if choices.profile not in profiles:
        raise ChoiceError("--profile", f"Nieznany profil {choices.profile}")
    unknown = [c for c in choices.components if c not in catalogue["components"]]
    if unknown:
        raise ChoiceError("--component", "Nieznany komponent: " + ", ".join(unknown))
    if choices.profile == "manual" and not choices.components:
        raise ChoiceError(
            "--component", "Profil manual wymaga co najmniej jednego --component"
        )
    if choices.profile != "manual" and choices.components:
        raise ChoiceError("--component", "--component działa tylko z --profile manual")
    bad = [
        s for s in choices.judgments_sources if s not in catalogue["judgment_sources"]
    ]
    if bad:
        raise ChoiceError(
            "--judgments-source", "Nieznane źródło orzeczeń: " + ", ".join(bad)
        )
    if choices.judgments_sources and not profiles[choices.profile]["judgments"]:
        raise ChoiceError(
            "--judgments-source",
            f"Profil {choices.profile} nie obejmuje orzeczeń. "
            "Wybierz --profile research albo manual.",
        )
    if "judgments" in choices.components and not choices.judgments_sources:
        raise ChoiceError(
            "--judgments-source",
            "Orzeczenia wymagają jawnego wyboru źródła (--judgments-source).",
        )
    embedding_parts = [
        c for c in choices.components if catalogue["components"][c].get("embeddings")
    ]
    if embedding_parts and choices.embeddings == "off":
        raise ChoiceError(
            "--embeddings",
            "Komponenty "
            + ", ".join(embedding_parts)
            + " wymagają --embeddings on albo auto",
        )
    if choices.embeddings not in EMBEDDINGS:
        raise ChoiceError("--embeddings", f"Dozwolone: {', '.join(EMBEDDINGS)}")
    model_flags = [
        flag
        for flag, value in (
            ("--model-download", choices.model_download),
            ("--model-dir", choices.model_dir),
            ("--model-python", choices.model_python),
        )
        if value
    ]
    model_chosen = choices.embeddings == "on" or (
        choices.embeddings == "auto" and "model" in choices.components
    )
    if model_flags and not model_chosen:
        raise ChoiceError(
            model_flags[0],
            f"{model_flags[0]} wymaga --embeddings on (albo --component model). "
            "Model jest opcjonalny i nigdy nie wynika z profilu.",
        )
    if choices.model_download and choices.profile == "basic":
        raise ChoiceError(
            "--model-download",
            "Profil basic nigdy nie pobiera modelu. Wybierz extended albo manual.",
        )
    if choices.model_download and choices.offline:
        raise ChoiceError(
            "--model-download",
            "--model-download wymaga sieci, a wybrano --offline. Użyj --model-dir "
            "z lokalnym katalogiem modelu albo usuń --offline.",
        )
    if choices.model_download and choices.model_dir:
        raise ChoiceError(
            "--model-dir", "Podaj --model-download albo --model-dir, nie oba."
        )
    if choices.release_tag and choices.offline:
        raise ChoiceError(
            "--offline",
            "--release-tag pobiera z GitHub Releases, a wybrano --offline. Bez sieci "
            "podaj pobrany wcześniej katalog wydania przez --package-dir.",
        )
    if choices.release_download and not choices.release_tag:
        raise ChoiceError(
            "--release-download", "--release-download wymaga --release-tag"
        )
    if choices.text_index not in TEXT_INDEX:
        raise ChoiceError("--text-index", f"Dozwolone: {', '.join(TEXT_INDEX)}")
    if choices.semantic not in SEMANTIC:
        raise ChoiceError("--semantic", f"Dozwolone: {', '.join(SEMANTIC)}")
    if choices.ollama_pull and choices.semantic == "none":
        raise ChoiceError("--ollama-pull", "--ollama-pull wymaga --semantic small.")
    if choices.ollama_pull and choices.offline:
        raise ChoiceError(
            "--ollama-pull",
            "--ollama-pull pobiera model przez Ollama, a wybrano --offline.",
        )
    if choices.device not in DEVICES:
        raise ChoiceError("--device", f"Dozwolone: {', '.join(DEVICES)}")
    if choices.mcp not in MCP_CLIENTS:
        raise ChoiceError("--mcp", f"Dozwolone: {', '.join(MCP_CLIENTS)}")
    if choices.mcp_write and choices.mcp == "none":
        raise ChoiceError(
            "--mcp", "--mcp-write wymaga --mcp " + "|".join(MCP_CLIENTS[1:])
        )
    if choices.mcp_write and not choices.mcp_config:
        raise ChoiceError(
            "--mcp-config",
            f"{choices.mcp}: brak domyślnego pliku konfiguracji, podaj --mcp-config",
        )


def resolve_embeddings(choices, env, inst):
    extras = env["dependencies"]["extras"]
    missing_extras = [
        e for e in EMBEDDING_EXTRAS if not extras.get(e, {}).get("installed")
    ]
    model_ok = inst["indexes"]["model"]["state"] == "ok"
    reasons = []
    if not model_ok:
        reasons.append(
            "Model nie jest dostępny lokalnie ("
            + inst["indexes"]["model"]["state"]
            + "). LexScope go nie rozpowszechnia: setup --embeddings on "
            "--model-download pobiera go od producenta, --model-dir wskazuje kopię."
        )
    if missing_extras:
        reasons.append("Brak extra: " + ", ".join(missing_extras) + ".")
    compat = inst.get("embeddings_compat")
    if choices.embeddings == "off":
        return {"requested": "off", "resolved": "off", "reasons": []}
    if choices.embeddings == "on":
        return {
            "requested": "on",
            "resolved": "on",
            "reasons": reasons,
            "missing_extras": missing_extras,
            "compatibility": compat,
        }
    return {
        "requested": "auto",
        "resolved": "on" if not reasons else "off",
        "reasons": reasons
        or ["Model i extra semantic są dostępne lokalnie: wyszukiwanie hybrydowe."],
        "missing_extras": missing_extras,
        "compatibility": compat,
    }


def resolve_device(choices, env):
    found = bool(env["gpu"].get("detected"))
    return {
        "requested": choices.device,
        "query": "cpu",
        "vector_build": "gpu" if found and choices.device != "cpu" else None,
        "gpu_detected": found,
        "note": "Zapytania zawsze liczy ONNX na CPU. Budowa wektorów na GPU nie należy "
        "do instalacji (VECTORS.md).",
    }


def _size(spec):
    out = {"bytes": spec.get("bytes")}
    if out["bytes"] is None:
        out["status"] = "unknown"
        out["reason"] = spec.get("reason")
    else:
        out["status"] = "known"
        out["source"] = spec.get("source", "tools/setup_catalogue.json")
    return out


def select_components(choices, catalogue, embeddings_on):
    comps = catalogue["components"]
    if choices.profile == "manual":
        chosen = {c: "--component" for c in choices.components}
    else:
        chosen = {
            c: f"profil {choices.profile}"
            for c in catalogue["profiles"][choices.profile]["components"]
        }
    if embeddings_on:
        for c, comp in comps.items():
            if comp.get("embeddings"):
                chosen.setdefault(c, "--embeddings")
    if choices.judgments_sources:
        chosen.setdefault("judgments", "--judgments-source")
    prebuilt = comps.get("lookup", {}).get("source", {}).get("status") in (
        "local_package",
        "release_package",
    )
    if (
        "lookup" not in chosen
        and "acts" in chosen
        and prebuilt
        and choices.text_index == "prebuilt"
    ):
        chosen["lookup"] = "--text-index prebuilt"
    pending = list(chosen)
    while pending:
        c = pending.pop()
        for dep in comps[c].get("requires", ()):
            if dep not in chosen:
                chosen[dep] = f"wymagany przez {c}"
                pending.append(dep)
    return {c: chosen[c] for c in comps if c in chosen}  # catalogue order


def build_plan(env, inst, choices, catalogue):
    """One plan for the wizard and for flags (N05). Pure: reads only its arguments."""
    validate(choices, catalogue)
    emb = resolve_embeddings(choices, env, inst)
    device = resolve_device(choices, env)
    selected = select_components(choices, catalogue, emb["resolved"] == "on")
    problems, warnings, steps, unavailable = [], [], [], []
    optional_missing, model_step = [], None
    deps = env["dependencies"]
    missing_core = [d["name"] for d in deps["core"] if not d["ok"]]
    if env["python"]["ok"] is False:
        problems.append(
            _issue(
                "python_too_old",
                f"Python {env['python']['version']} nie spełnia {env['python']['required']}.",
                "Zainstaluj zgodny Python przez uv (uv python install).",
            )
        )
    if not env["sqlite"]["fts5"]:
        problems.append(
            _issue(
                "sqlite_no_fts5",
                "SQLite tego Pythona nie ma FTS5.",
                "Użyj Pythona zarządzanego przez uv.",
            )
        )
    if missing_core:
        steps.append(
            _step(
                "install_dependencies",
                "uv sync --locked",
                "planned",
                network=True,
                packages=missing_core,
            )
        )
    extras_needed = (
        list(emb.get("missing_extras", ())) if emb["resolved"] == "on" else []
    )
    if extras_needed:
        steps.append(
            _step(
                "install_extras",
                "uv sync --locked --extra audit --extra semantic",
                "planned",
                network=True,
                extras=extras_needed,
            )
        )
    if (missing_core or extras_needed) and choices.offline:
        problems.append(
            _issue(
                "offline_missing_dependencies",
                "Tryb offline, a brakuje pakietów: "
                + ", ".join(missing_core + extras_needed),
                "Zainstaluj zależności z siecią albo z lokalnego cache uv.",
            )
        )
    if choices.device == "gpu" and not device["gpu_detected"]:
        problems.append(
            _issue(
                "gpu_not_found",
                "Wybrano --device gpu, a nie wykryto GPU.",
                "Użyj --device auto albo cpu. Wyszukiwanie działa na CPU.",
            )
        )
    components = []
    for cid, comp in catalogue["components"].items():
        installed = inst["components"].get(cid, {})
        state = installed.get("state", "not_inspected")
        why = selected.get(cid)
        source = dict(comp["source"])
        have = (installed.get("package") or {}).get("manifest_sha256")
        built_here = cid == "lookup" and not installed.get("package")
        if why is None:
            # a locally built lookup.sqlite belongs to the acts, not to a package
            action = (
                "leave"
                if state in ("complete", "partial") and not built_here
                else "skip"
            )
        elif state == "complete":
            newer = (
                source["status"] in ("local_package", "release_package")
                and have is not None
            )
            action = (
                "update" if newer and source.get("manifest_sha256") != have else "keep"
            )
        elif state == "partial":
            action = "repair"
        else:
            action = "install"
        entry = {
            "id": cid,
            "title": comp["title"],
            "selected": why is not None,
            "selected_by": why,
            "installed_state": state,
            "installed_indexes": installed.get("indexes"),
            "installed_package": installed.get("package"),
            "action": action,
            "source": source,
            "licence": comp.get("licence"),
            "provenance": comp.get("provenance"),
            "sizes": {k: _size(v) for k, v in comp["sizes"].items()},
            "measured_locally": installed.get("measured_locally"),
        }
        if cid == "judgments":
            entry["judgment_sources"] = [
                {"id": s, **catalogue["judgment_sources"][s]}
                for s in choices.judgments_sources
            ]
        components.append(entry)
        if action in WRITES and source["status"] == "local_package":
            steps.append(
                _step(
                    f"{action}_{cid}",
                    "lexscope package install "
                    + shlex.join([source["path"], "--target", choices.target]),
                    "planned",
                    network=False,
                    component=cid,
                    package=source["path"],
                    reason="Lokalna paczka. Weryfikacja podpisu, ścieżek, SHA-256 i "
                    "SQLite przed aktywacją (PACKAGES.md).",
                )
            )
        elif action in WRITES and source["status"] == "release_package":  # S10
            remote = source["origin"] == "github_release"
            steps.append(
                _step(
                    f"{action}_{cid}",
                    "lexscope package install "
                    + shlex.join([source["path"], "--target", choices.target]),
                    "planned",
                    network=remote,
                    component=cid,
                    package=source["path"],
                    expect=source["expect"],
                    release=source["release"],
                    download={
                        "url": source["url"],
                        "bytes": entry["sizes"]["transfer"]["bytes"],
                        "sha256": source["sha256"],
                    }
                    if remote
                    else None,
                    reason=source["reason"],
                )
            )
        elif action in WRITES and source["status"] == "producer_download":
            model_step = _model_step(f"{action}_{cid}", choices, entry)
            if model_step["status"] != "planned":
                (
                    unavailable if choices.require_embeddings else optional_missing
                ).append(cid)
        elif action in WRITES and cid == "judgments":
            # N08: real per-source state; setup proposes only `sync judgments --plan`
            from tools.judgment_sources import setup_view

            status, per_source = setup_view(
                choices.judgments_sources, choices.target or "<target>"
            )
            if status == "unavailable":
                unavailable.append(cid)
            commands = [s["command"] for s in per_source if s["command"]]
            steps.append(
                _step(
                    f"{action}_{cid}",
                    " && ".join(commands) or None,
                    status,
                    network=False,
                    component=cid,
                    sources=per_source,
                    reason="Instalator niczego nie pobiera. Orzeczenia synchronizuje "
                    "osobno `lexscope sync judgments` po jawnym wyborze źródła "
                    "(JUDGMENTS.md). Źródła z niezweryfikowanymi warunkami są "
                    "eksperymentalne: bez automatycznych pobrań, przebieg wymaga "
                    "--accept-unverified-terms ŹRÓDŁO.",
                )
            )
        elif action in WRITES:
            status = (
                "source_not_published"
                if source["status"] in ("not_published", "github_release")
                else "not_implemented"
            )
            optional = bool(comp.get("embeddings")) and not choices.require_embeddings
            (optional_missing if optional else unavailable).append(cid)
            steps.append(
                _step(
                    f"{action}_{cid}",
                    None,
                    status,
                    network=False,
                    component=cid,
                    optional=optional,
                    reason=source["reason"]
                    + " Brak lokalnej paczki (--package, --package-dir) ani wydania "
                    "(--release-tag).",
                )
            )
    if model_step is not None:  # after the packages: vectors are checked against it
        steps.append(model_step)
    # B03: the prebuilt text index is stored before the acts, so composing the acts
    # links it instead of building lookup.sqlite locally first.
    ids = [x["id"] for x in steps]
    look = next((i for i, x in enumerate(ids) if x.endswith("_lookup")), None)
    act = next((i for i, x in enumerate(ids) if x.endswith("_acts")), None)
    if look is not None and act is not None and look > act:
        steps.insert(act, steps.pop(look))
    text_index = {
        "requested": choices.text_index,
        "resolved": "prebuilt" if "lookup" in selected else "local",
        "available": catalogue["components"]
        .get("lookup", {})
        .get("source", {})
        .get("status")
        in ("local_package", "release_package"),
    }
    if choices.text_index == "prebuilt" and "lookup" not in selected:
        warnings.append(
            _issue(
                "text_index_local",
                "Wydanie nie ma gotowego indeksu tekstowego: lookup.sqlite powstanie "
                "lokalnie.",
                None,
            )
        )
    sem = plan_semantic(choices, catalogue, inst)
    if sem["component"] is not None:
        components.append(sem["component"])
    if sem["step"] is not None:
        steps.append(sem["step"])
        if sem["step"]["status"] not in ("planned", "keep"):
            (unavailable if choices.require_embeddings else optional_missing).append(
                sem["component"]["id"]
            )
    warnings += sem["warnings"]
    ready = {
        x.get("component")
        for x in steps
        if x["status"] == "planned" and x.get("component")
    }
    if choices.profile == "research" and not choices.judgments_sources:
        warnings.append(
            _issue(
                "judgments_not_selected",
                "Profil research nie pobiera orzeczeń bez jawnego wyboru źródła.",
                "Dodaj --judgments-source z listy judgment_sources.",
            )
        )
    for cid in ("model", "vectors"):
        if (
            cid in selected
            and inst["indexes"][cid]["state"] != "ok"
            and cid not in ready
        ):
            if cid == "model" and model_step is not None:
                warnings.append(model_warning(model_step))
                continue
            warnings.append(
                _issue(
                    f"embeddings_{cid}_missing",
                    f"Embeddingi włączone, a {cid} nie jest gotowy lokalnie.",
                    "Bez niego działa wyszukiwanie tekstowe (FTS5).",
                )
            )
    compat = emb.get("compatibility")
    if emb["resolved"] == "on" and compat and not compat["compatible"]:
        warnings.append(
            _issue(
                "embeddings_incompatible",
                "Zainstalowany model i wektory są niezgodne: "
                + "; ".join(compat["problems"])[:500],
                "Wyszukiwanie z --embeddings auto wróci do FTS5 z tym powodem. "
                "Zainstaluj paczkę wektorów dla tego modelu (PACKAGES.md).",
            )
        )
    if emb["requested"] == "auto" and emb["resolved"] == "off":
        warnings.append(
            _issue(
                "embeddings_auto_off",
                "Embeddingi w trybie auto pozostają wyłączone: "
                + " ".join(emb["reasons"]),
                "Wyszukiwanie tekstowe (FTS5) działa bez modelu.",
            )
        )
    mcp = mcp_preview(
        choices.mcp,
        env["python"].get("executable"),
        choices.target,
        choices.mcp_config,
        choices.mcp_write,
    )
    if choices.mcp != "none":
        steps.append(
            _step(
                "configure_mcp",
                None,
                "planned",
                network=False,
                client=choices.mcp,
                config=choices.mcp_config,
                reason=(
                    f"Po instalacji dopisze wpis do {choices.mcp_config} (kopia "
                    "zapasowa obok, inne wpisy bez zmian, nieczytelny plik: odmowa)."
                    if choices.mcp_write
                    else "Tylko podgląd wpisu (plan.mcp.preview). Zapis: --mcp-write "
                    "albo lexscope mcp-config --write."
                ),
            )
        )
    steps.append(
        _step(
            "verify",
            "lexscope setup --verify --target " + shlex.quote(choices.target),
            "planned",
            network=False,
            reason="Po instalacji: pliki aktywnego zestawu wobec manifestów paczek.",
        )
    )
    disk = disk_check(env, components)
    if disk["verdict"] == "insufficient":
        problems.append(
            _issue(
                "disk_insufficient",
                f"Za mało miejsca: wolne {disk['free_bytes']} B, "
                f"znane wymagania co najmniej {disk['required_known_bytes']} B.",
                "Zwolnij miejsce albo wybierz inny --target.",
            )
        )
    elif disk["verdict"] == "unknown":
        warnings.append(
            _issue(
                "disk_unknown",
                "Nie da się potwierdzić miejsca: rozmiar części komponentów jest nieznany ("
                + ", ".join(disk["unknown_components"])
                + ").",
                None,
            )
        )
    writes = any(c["action"] in WRITES for c in components)
    if writes and not env["target"]["writable"]:
        problems.append(
            _issue(
                "target_not_writable",
                f"Brak zapisu w {env['target']['checked_path']}.",
                "Wybierz katalog użytkownika przez --target.",
            )
        )
    if writes and not env["target"]["is_dir"]:
        problems.append(
            _issue(
                "target_not_directory",
                f"{env['target']['path']} istnieje i nie jest katalogiem.",
                "Wybierz inny --target.",
            )
        )
    release = catalogue.get("release")
    if release:
        warnings.extend(release["warnings"])
    downloads = [x["download"] for x in steps if x.get("download")]
    blockers = []
    if problems:
        blockers.append("problems")
    if unavailable:
        blockers.append("sources_not_published")
    return {
        "choices": asdict(choices),
        "embeddings": emb,
        "device": device,
        "components": components,
        "judgments": {
            "selected_sources": list(choices.judgments_sources),
            "allowed_by_profile": catalogue["profiles"][choices.profile]["judgments"],
            "available_sources": [
                {"id": k, **v} for k, v in catalogue["judgment_sources"].items()
            ],
            "rule": "Orzeczenia nigdy nie są pobierane bez jawnego --judgments-source.",
        },
        "mcp": mcp,
        "text_index": text_index,
        "semantic": sem["summary"],
        "release": release,
        "download": {
            "files": len(downloads),
            "bytes": sum(d["bytes"] for d in downloads),
            "consent": choices.release_download,
            "rule": "Pakiety z GitHub Releases są pobierane dopiero po zgodzie "
            "(--release-download albo potwierdzenie planu), nigdy z --offline.",
        }
        if release and release["origin"] == "github_release"
        else None,
        "totals": totals(components),
        "disk": disk,
        "steps": steps,
        "unavailable": unavailable,
        "optional_missing": optional_missing,
        "can_execute": not problems,
        "executable_steps": [
            x["id"]
            for x in steps
            if x["status"] == "planned"
            and (x.get("package") or x.get("model_source") or x.get("semantic_set"))
        ],
        "blocked_by": blockers,
        "problems": problems,
        "warnings": warnings,
        "ok": not problems,
    }


def qwen_runtime():
    """numpy for the Qwen index (extra qwen; bootstrap --semantic). B06."""
    import importlib.util

    return importlib.util.find_spec("numpy") is not None


def plan_semantic(choices, catalogue, inst):
    """B04/B05: the Qwen set of the choice: sizes (transfer, installed, peak), source and
    one step. Pure; the model environment is checked only when the step runs."""
    from tools import semantic

    out = {"component": None, "step": None, "warnings": []}
    installed = (inst.get("semantic") or {}).get("sets", {})
    out["summary"] = {
        "requested": choices.semantic,
        "selected_by": choices.semantic_from,
        "stored_choice": (inst.get("semantic") or {}).get("choice", "none"),
        "installed": installed,
        "rule": "Podstawowy profil nigdy nie pobiera indeksu semantycznego. Wybór "
        "--semantic small zapisuje się w konfiguracji instalacji; model sprawdzany jest "
        "w lokalnym Ollama dopiero przy wykonaniu, pobierany tylko z --ollama-pull.",
    }
    if choices.semantic == "none":
        if out["summary"]["stored_choice"] != "none":
            out["step"] = _step(
                "semantic_off",
                None,
                "planned",
                network=False,
                semantic_set=None,
                reason="Wyłączenie: zapis wyboru none w konfiguracji. Pliki indeksu "
                "zostają na dysku (ponowne włączenie bez pobierania).",
            )
        return out
    name = semantic.SETS[choices.semantic]
    have = installed.get(name, {})
    offered = catalogue.get("semantic_sets", {}).get(name)
    entry = offered["entry"] if offered else None
    remote = bool(offered) and offered["origin"] == "github_release"
    local_dir = offered["dir"] if offered and not remote else None
    key = semantic.key_of(entry) if entry else None
    active_key = (
        Path(have["active"]).name.split(".repair-")[0] if have.get("active") else None
    )
    present = have.get("state") == "ok" and (entry is None or active_key == key)
    fits = have.get("fits_active_acts")
    if entry is not None:
        sz = semantic.sizes(entry, remote)
        missing_local = (
            [
                p["file"]
                for _, _, p in semantic.parts_of(entry)
                if not (Path(local_dir) / p["file"]).is_file()
            ]
            if local_dir
            else []
        )
    else:
        sz, missing_local = None, []
    if present and (fits is not False or entry is None):
        action, status = "keep", "keep"
        reason = "Indeks jest zainstalowany: tylko zapis wyboru (bez pobierania)."
    elif entry is None:
        action, status = "install", "unavailable"
        reason = (
            "Brak źródła indeksu: podaj --release-tag TAG (GitHub Releases) albo "
            "--package-dir z katalogiem wydania zawierającym części."
        )
    elif missing_local:
        action, status = "install", "unavailable"
        reason = f"W katalogu wydania brakuje {len(missing_local)} części: {missing_local[:3]}."
    elif not qwen_runtime():
        action, status = "install", "unavailable"
        reason = (
            "W środowisku LexScope brakuje pakietu numpy (dodatek qwen). Nic nie "
            "pobrano. Uruchom bootstrap ponownie z --semantic (PowerShell: -Semantic), "
            "potem powtórz to polecenie."
        )
    elif remote and choices.offline:
        action, status = "install", "offline"
        reason = "Wybrano --offline, a indeks trzeba pobrać."
    else:
        action, status = ("update" if have.get("active") else "install"), "planned"
        reason = (
            "Części z GitHub Releases po zgodzie (--release-download), wznawianie, "
            "SHA-256 każdej części, składanie w katalogu tymczasowym, weryfikacja "
            "(qwen_blocks.verify, związanie z units.sqlite) przed atomową aktywacją."
            if remote
            else "Części z lokalnego katalogu wydania, te same kontrole przed aktywacją."
        )

    def size(kind):
        if action == "keep":
            return {"bytes": 0, "status": "known", "source": "zainstalowany"}
        if sz is None:
            return {"bytes": None, "status": "unknown", "reason": reason}
        return {
            "bytes": sz[kind],
            "status": "known",
            "source": f"manifest wydania {offered['release']} (semantic.{name})",
        }

    model = (entry or {}).get("model") or (have.get("model") or {})
    out["component"] = {
        "id": name,
        "title": f"Indeks semantyczny {name} (Qwen3, Ollama)",
        "selected": True,
        "selected_by": choices.semantic_from,
        "installed_state": have.get("state", "not_installed"),
        "installed_package": None,
        "action": action,
        "source": {
            "status": "release_package" if entry else "not_published",
            "origin": offered["origin"] if offered else None,
            "tag": offered["tag"] if offered else None,
            "parts": sz["parts"] if sz else None,
            "reason": reason,
        },
        "licence": "CC BY 4.0 (opracowanie LexScope, licenses/semantic.md); model: "
        "licencja dostawcy, pobierany przez Ollama",
        "provenance": "tools/qwen.py i tools/qwen_blocks.py (B02), części do 1 GiB",
        "model": model,
        "sizes": {
            "transfer": size("transfer_bytes"),
            "unpacked": size("installed_bytes"),
            "peak_update": size("peak_bytes"),
        },
        "measured_locally": None,
    }
    out["step"] = _step(
        f"semantic_{name}",
        None,
        status,
        network=remote and status == "planned",
        component=name,
        semantic_set=name,
        optional=not choices.require_embeddings,
        entry=entry,
        source={"kind": "remote", "tag": offered["tag"]}
        if remote
        else ({"kind": "local", "dir": local_dir} if local_dir else None),
        download={"bytes": sz["transfer_bytes"], "parts": sz["parts"], "url": None}
        if remote and status == "planned"
        else None,
        model=model,
        ollama_pull=choices.ollama_pull,
        reason=reason,
    )
    if status not in ("planned", "keep"):
        out["warnings"].append(
            _issue(
                "semantic_unavailable",
                f"Indeks semantyczny {name} nie zostanie zainstalowany: {reason}",
                "Wyszukiwanie tekstowe (FTS5) działa bez niego.",
            )
        )
    if fits is False and status == "keep":
        out["warnings"].append(
            _issue(
                "semantic_other_acts",
                f"Zainstalowany {name} pasuje do innych aktów niż aktywne.",
                "Podaj wydanie z pasującym indeksem (--release-tag).",
            )
        )
    return out


def _model_step(sid, choices, entry):
    """install_model (S08): a local folder, a consented download, or skipped."""
    src, sizes = entry["source"], entry["sizes"]
    common = {
        "component": "model",
        "optional": not choices.require_embeddings,
        "model": src.get("model"),
        "revision": src.get("revision"),
        "url": src.get("url"),
        "licence": entry["licence"],
        "transfer_bytes": sizes["transfer"]["bytes"],
        "disk_bytes": sizes["peak_update"]["bytes"],
    }
    if choices.model_dir:
        return _step(
            sid,
            None,
            "planned",
            network=False,
            model_source="local_dir",
            model_dir=choices.model_dir,
            model_python=choices.model_python,
            **{**common, "transfer_bytes": 0},
            reason="Lokalny katalog modelu: pliki, SHA-256, rewizja i próbka zdania "
            "wobec tools/model_manifest.json. Nic nie jest pobierane. Pliki runtime "
            "trafiają do <target>/models/mmlw (dowiązanie albo kopia).",
        )
    if choices.model_download:
        return _step(
            sid,
            None,
            "planned",
            network=True,
            model_source="download",
            model_python=choices.model_python,
            files=src.get("files"),
            **common,
            reason="Pobranie od producenta (Hugging Face) w przypiętej rewizji z "
            "wznawianiem, kontrola rozmiaru, SHA-256 i rewizji każdego pliku, potem "
            "lokalny eksport ONNX (tools/convert_model.py, CPU) i próbka. LexScope nie "
            "rozpowszechnia wag.",
        )
    why = (
        "Wybrano --offline, więc model nie zostanie pobrany."
        if choices.offline
        else "Pobranie modelu wymaga jawnej zgody (--model-download)."
    )
    return _step(
        sid,
        None,
        "offline" if choices.offline else "needs_consent",
        network=False,
        **common,
        reason=why
        + " Model jest opcjonalny: instalacja i wyszukiwanie tekstowe (FTS5) działają "
        "bez niego. Później: lexscope setup ... --embeddings on --model-download "
        "albo --model-dir KATALOG.",
    )


def model_warning(step):
    return _issue(
        "model_not_installed",
        "Wyszukiwanie semantyczne pozostanie wyłączone: model "
        f"{step['model']} (rewizja {(step['revision'] or '')[:12]}) nie zostanie "
        f"zainstalowany. Źródło: {step['url']}. Licencja: {step['licence']} "
        f"Transfer {human(step['transfer_bytes'])}, miejsce {human(step['disk_bytes'])}.",
        (
            "Dodaj --model-download (sieć, zgoda) albo --model-dir KATALOG. "
            if step["status"] != "offline"
            else "Bez sieci wskaż kopię przez --model-dir KATALOG. "
        )
        + "Bez modelu działa FTS5.",
    )


def mcp_preview(client, python, target, config=None, write=False):
    """The entry a client gets (tools/mcp_config.py); written only with --mcp-write.
    B06: it names the installation (--target), never a release folder, so the same
    entry keeps working after an update."""
    from tools import mcp_config

    if client == "none":
        return {"client": "none", "status": "skipped", "writes_config": False}
    server = mcp_config.server_entry(python or "python", target=target)
    return {
        "client": client,
        "status": "planned",
        "writes_config": bool(write),
        "server": server,
        "preview": mcp_config.snippet(client, server),
        "config_path": config,
        "config_location": config or mcp_config.LOCATIONS[client],
        "target": str(target) if target else None,
        "note": (
            "Instalator dopisze ten wpis po instalacji (--mcp-write). "
            if write
            else "Podgląd, nic nie zapisano. Zapis po osobnej zgodzie: lexscope.py "
            "mcp-config KLIENT --target DANE --write. "
        )
        + "Wpis wskazuje katalog instalacji, więc działa także po aktualizacji. "
        "Aplikacja klienta wczyta go po ponownym uruchomieniu.",
    }


def _issue(code, message, hint):
    return {"code": code, "message": message, "hint": hint}


def _step(sid, command, status, network, **extra):
    return {
        "id": sid,
        "command": command,
        "status": status,
        "network": network,
        **extra,
    }


def totals(components):
    """Sums over components to install or repair; unknown parts are listed, never guessed."""
    out = {}
    todo = [c for c in components if c["action"] in WRITES]
    for kind in ("transfer", "unpacked", "peak_update"):
        known = [c["sizes"][kind]["bytes"] for c in todo]
        unknown = [c["id"] for c in todo if c["sizes"][kind]["bytes"] is None]
        out[kind] = {
            "known_bytes": sum(b for b in known if b is not None),
            "unknown_components": unknown,
            "complete": not unknown,
            "bytes": sum(known) if not unknown else None,
        }
    return out


def disk_check(env, components):
    todo = [c for c in components if c["action"] in WRITES]
    need = 0
    unknown = []
    for c in todo:
        s = c["sizes"]
        b = s["peak_update"]["bytes"] or s["unpacked"]["bytes"]
        if b is None:
            unknown.append(c["id"])
        else:
            need += b
    free = env["disk"]["free_bytes"]
    if need > free:
        verdict = "insufficient"
    elif unknown:
        verdict = "unknown"
    else:
        verdict = "ok"
    return {
        "path": env["disk"]["path"],
        "free_bytes": free,
        "required_known_bytes": need,
        "unknown_components": unknown,
        "verdict": verdict,
        "rule": "Wymaganie = szczyt podczas aktualizacji, a gdy nieznany, rozmiar po "
        "rozpakowaniu; tylko komponenty do instalacji lub naprawy.",
    }


# Reports -----------------------------------------------------------------------------------


def doctor_issues(env, inst):
    problems, warnings, info = [], [], []
    if env["python"]["ok"] is False:
        problems.append(
            _issue(
                "python_too_old",
                f"Python {env['python']['version']} nie spełnia {env['python']['required']}.",
                "uv python install, potem uv sync --locked",
            )
        )
    if not env["sqlite"]["fts5"]:
        problems.append(_issue("sqlite_no_fts5", "SQLite bez FTS5.", "Python z uv."))
    for d in env["dependencies"]["core"]:
        if not d["ok"]:
            problems.append(
                _issue(
                    "dependency_missing",
                    f"Brak pakietu {d['name']} ({d['requirement']}).",
                    "uv sync --locked",
                )
            )
    for name, extra in env["dependencies"]["extras"].items():
        if not extra["installed"]:
            info.append(
                _issue(
                    "extra_missing",
                    f"Extra {name} nie jest zainstalowane (opcjonalne).",
                    f"uv sync --locked --extra {name}",
                )
            )
    if not env["tools"]["uv"]:
        warnings.append(
            _issue("uv_missing", "Nie znaleziono uv w PATH.", "Zainstaluj uv (INSTALL)")
        )
    t = env["target"]
    if not t["writable"]:
        problems.append(
            _issue(
                "target_not_writable",
                f"Brak zapisu w {t['checked_path']}.",
                "Wybierz katalog użytkownika przez --target.",
            )
        )
    if not t["is_dir"]:
        problems.append(
            _issue("target_not_directory", f"{t['path']} nie jest katalogiem.", None)
        )
    if not env["gpu"].get("detected"):
        info.append(
            _issue(
                "gpu_absent",
                "Nie wykryto GPU. To normalne: wyszukiwanie działa na CPU.",
                None,
            )
        )
    if env["memory"].get("total_bytes") is None:
        info.append(_issue("memory_unknown", "Nie odczytano ilości RAM.", None))
    if inst["release"] is None:
        warnings.append(
            _issue(
                "no_release",
                "Brak zainstalowanego wydania. Działa tylko próbka Konstytucji.",
                "lexscope setup --dry-run pokaże plan.",
            )
        )
    for name, idx in inst["indexes"].items():
        if idx["state"] in ("incomplete", "unreadable"):
            problems.append(
                _issue(
                    f"index_{idx['state']}",
                    f"Indeks {name}: {idx.get('reason')}",
                    "Przebuduj wydanie (release build) albo przywróć poprzednie.",
                )
            )
        elif idx.get("note"):
            warnings.append(_issue(f"index_note_{name}", idx["note"], None))
    if inst["release"]:
        for cid, comp in inst["components"].items():
            if comp["state"] == "partial":
                warnings.append(
                    _issue(
                        "component_partial",
                        f"Komponent {cid} jest niepełny: {comp['indexes']}",
                        None,
                    )
                )
    status = (inst.get("release_info") or {}).get("build_status")
    if status not in (None, "verified"):
        warnings.append(
            _issue(
                "build_not_verified",
                f"Stan budowy wydania: {status}.",
                "lexscope release status",
            )
        )
    sample = inst["sample"]["index"]
    if sample["state"] in ("incomplete", "unreadable"):
        problems.append(
            _issue(
                "sample_index_broken", f"Indeks próbki: {sample.get('reason')}", None
            )
        )
    elif sample["state"] == "missing":
        info.append(
            _issue(
                "sample_not_indexed", "Próbka nie jest zaindeksowana.", "lexscope index"
            )
        )
    return problems, warnings, info


# B06: a concrete next step for every failure, by error code, else by exit name
HINTS = {
    "download_consent": "Pokaż plan użytkownikowi. Po zgodzie powtórz polecenie z "
    "--release-download.",
    "download_interrupted": "Powtórz to samo polecenie: pobieranie wznowi się od "
    "miejsca przerwania.",
    "network_unavailable": "Brak połączenia z GitHub. Sprawdź internet (lub proxy) i "
    "powtórz to samo polecenie.",
    "release_not_found": "Sprawdź tag wydania w instrukcji (np. v0.1.0-beta.2).",
    "release_http_error": "Serwer GitHub odpowiedział błędem. Odczekaj chwilę i powtórz "
    "to samo polecenie.",
    "disk_insufficient": "Zwolnij miejsce na dysku (plan podaje ile) i powtórz to samo "
    "polecenie.",
    "release_file_missing": "W katalogu wydania brakuje pliku. Pobierz wydanie "
    "ponownie (--release-tag ... --release-download).",
    "usage": "Popraw opcję wskazaną w error.parameter i powtórz.",
    "cancelled": "Nic nie zmieniono. Uruchom ponownie, gdy użytkownik zechce.",
}
EXIT_HINTS = {
    "error": "Powtórz to samo polecenie. Jeśli błąd wraca, pokaż użytkownikowi "
    "error.message i uruchom lexscope.py doctor --json.",
    "blocked": "Nic nie zmieniono. Pokaż użytkownikowi powód (problems lub error) i "
    "wskazówkę z planu.",
    "partial": "Podstawowe wyszukiwanie działa. Pokaż ostrzeżenia; brakujące elementy "
    "można doinstalować później tym samym poleceniem.",
    "integrity": "Zatrzymaj się. Plik nie przeszedł kontroli podpisu lub SHA-256 i "
    "niczego z niego nie aktywowano. Zgłoś to użytkownikowi, nie obchodź kontroli.",
    "interrupted": "Powtórz to samo polecenie, aby wznowić.",
}


def envelope(command, exit_name, **body):
    err = body.get("error")
    if isinstance(err, dict) and not err.get("hint"):
        hint = HINTS.get(err.get("code")) or EXIT_HINTS.get(exit_name)
        if hint:
            body["error"] = {**err, "hint": hint}
    return {
        "schema": SCHEMA,
        "command": command,
        "exit_code": EXIT[exit_name],
        "ok": exit_name == "ok",
        **body,
    }


def run_doctor(env, inst):
    problems, warnings, info = doctor_issues(env, inst)
    sync = inst.get("sync") or {}
    if sync.get("warning"):  # the overlay is ignored by every reader (U05)
        warnings.append(
            _issue(
                "sync_overlay_ignored",
                sync["warning"]["message"],
                "lexscope.py sync --rollback --target D albo sync --yes --target D",
            )
        )
    if (sync.get("retry_queue") or {}).get("total"):
        info.append(
            _issue(
                "sync_retry_queue",
                f"Synchronizacja: {sync['retry_queue']['total']} dokumentów w kolejce "
                f"ponowień ({sync['retry_queue']['by_reason']}).",
                "lexscope.py sync --yes --target D ponowi je przy kolejnym przebiegu",
            )
        )
    return envelope(
        "doctor",
        "blocked" if problems else "ok",
        environment=env,
        installation=inst,
        problems=problems,
        warnings=warnings,
        info=info,
    )


def run_status(inst):
    return envelope("status", "ok", installation=inst)


def run_setup(env, inst, choices, catalogue):
    plan = build_plan(env, inst, choices, catalogue)
    exit_name = "ok" if plan["ok"] else "blocked"
    return envelope(
        "setup",
        exit_name,
        dry_run=True,
        environment=env,
        installation={
            k: inst[k]
            for k in ("target", "active_release", "release", "release_source")
        },
        plan=plan,
    )


# CLI ---------------------------------------------------------------------------------------

PROFILES = ("basic", "extended", "research", "manual")
COMPONENT_IDS = (
    "acts",
    "lookup",
    "findings",
    "history",
    "model",
    "vectors",
    "judgments",
)
JUDGMENT_SOURCES = ("saos", "juddges-pl-nsa", "common-courts", "kio")
PACKAGE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.xz")
_JSON_PARSERS = []  # parsers whose usage errors become one JSON object with --json


def options(sub):
    """Register doctor, status and setup on the lexscope.py subparsers."""
    _JSON_PARSERS.clear()
    for name, text in (
        ("doctor", "check the machine and the installation (read-only)"),
        ("status", "state of the releases and indexes (read-only)"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--target", type=Path, help="data directory (default data/)")
        p.add_argument("--json", action="store_true", help="one JSON object on stdout")
        _JSON_PARSERS.append(p)
    p = sub.add_parser(
        "setup",
        help="install from local packages, plan, verify or repair (SETUP.md)",
    )
    _JSON_PARSERS.append(p)
    p.add_argument(
        "--target",
        type=Path,
        help="data directory (required to install, verify or repair; plan default data/)",
    )
    p.add_argument("--json", action="store_true", help="one JSON object on stdout")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="show the plan, change nothing"
    )
    mode.add_argument(
        "--verify",
        action="store_true",
        help="check the installed packages against their manifests (SHA-256)",
    )
    mode.add_argument(
        "--repair",
        action="store_true",
        help="re-install damaged components from --package/--package-dir; keeps the old",
    )
    p.add_argument("--profile", choices=PROFILES)
    p.add_argument(
        "--component",
        action="append",
        default=[],
        choices=COMPONENT_IDS,
        help="with --profile manual (repeatable)",
    )
    p.add_argument("--embeddings", choices=EMBEDDINGS)
    p.add_argument("--device", choices=DEVICES)
    p.add_argument(
        "--judgments-source",
        action="append",
        default=[],
        choices=JUDGMENT_SOURCES,
        help="explicit judgment source (repeatable; research or manual)",
    )
    p.add_argument(
        "--mcp",
        choices=MCP_CLIENTS,
        help="client config entry: preview, written only with --mcp-write",
    )
    p.add_argument(
        "--mcp-config",
        type=Path,
        metavar="PATH",
        help="client config file (default from HOME/APPDATA: codex "
        "~/.codex/config.toml, claude ~/.claude.json, claude-desktop "
        "claude_desktop_config.json, antigravity ~/.gemini/config/mcp_config.json; "
        "generic has none)",
    )
    p.add_argument(
        "--mcp-write",
        action="store_true",
        help="after installing, merge the entry into --mcp-config (backup next to it)",
    )
    p.add_argument(
        "--package",
        action="append",
        default=[],
        type=Path,
        help="local package to install (repeatable, PACKAGES.md)",
    )
    p.add_argument(
        "--package-dir",
        action="append",
        default=[],
        type=Path,
        help="folder of local packages; newest per component (repeatable)",
    )
    p.add_argument(
        "--release-tag",
        metavar="TAG",
        help="install the data release TAG from the project's GitHub Releases "
        "(address from tools/project.json; reads its signed manifest first, S10)",
    )
    p.add_argument(
        "--release-download",
        action="store_true",
        help="consent: download the packages of --release-tag (sizes in the plan)",
    )
    p.add_argument("--offline", action="store_true", help="no network at all")
    p.add_argument(
        "--text-index",
        choices=TEXT_INDEX,
        help="local (default): build lookup.sqlite here, no download; prebuilt: use the "
        "signed lookup package of the release when it has one (B03)",
    )
    p.add_argument(
        "--semantic",
        choices=SEMANTIC,
        help="semantic search of this installation: none or small (Qwen3 index, local "
        "Ollama); stored in the installation, also on an existing install (B05)",
    )
    p.add_argument(
        "--ollama-pull",
        action="store_true",
        help="consent: pull the missing Qwen model into the local Ollama from its "
        "provider; the digest must match the index",
    )
    p.add_argument(
        "--model-download",
        action="store_true",
        help="consent: download the optional model from its producer (Hugging Face) at "
        "the pinned revision, verify SHA-256, export ONNX locally (MODEL.md)",
    )
    p.add_argument(
        "--model-dir",
        type=Path,
        metavar="DIR",
        help="verify and use an existing local model folder instead of downloading",
    )
    p.add_argument(
        "--model-python",
        type=Path,
        metavar="PYTHON",
        help="interpreter with torch, transformers and onnx for the ONNX export",
    )
    p.add_argument(
        "--require-embeddings",
        action="store_true",
        help="a missing model or vectors ends with exit 4 instead of a warning",
    )
    p.add_argument(
        "--non-interactive",
        action="store_true",
        help="never ask: missing parameters are errors (default without a terminal)",
    )
    p.add_argument("--dev", action="store_true", help="allow dev keys (not production)")
    p.add_argument("--dev-trust-key", action="append", default=[], metavar="KEY")
    p.add_argument("--dev-allow-unsigned", action="store_true")


def json_errors(parser, argv=None):
    """With --json, argparse usage errors of doctor, status and setup become one JSON
    error object on stdout (exit 2) naming the parameter."""
    argv = sys.argv[1:] if argv is None else argv
    cmd, skip = None, False
    # the subcommand: the first word that is not a global option or its value
    for x in argv:
        if skip:
            skip = False
        elif x.startswith("-"):
            action = parser._option_string_actions.get(x)
            skip = action is not None and action.nargs != 0 and "=" not in x
        else:
            cmd = x
            break
    if cmd not in COMMANDS or "--json" not in argv:
        return

    def error(message):
        print(
            json.dumps(usage_error(cmd, message), ensure_ascii=False, indent=2),
            flush=True,
        )
        raise SystemExit(EXIT["usage"])

    for p in (parser, *_JSON_PARSERS):
        p.error = error


def usage_error(cmd, message):
    m = (
        re.search(r"argument ([^:/ ]+)", message)
        or re.search(r"arguments are required: ([^, ]+)", message)
        or re.search(r"unrecognized arguments: (\S+)", message)
    )
    return envelope(
        cmd,
        "usage",
        error={
            "code": "usage",
            "parameter": m.group(1) if m else None,
            "message": message,
        },
    )


def package_candidates(folder):
    """Packages directly in a folder: tar archives and unpacked package directories."""
    from tools import packages

    folder = Path(folder)
    if not folder.is_dir():
        raise ChoiceError("--package-dir", f"{folder} nie jest katalogiem")
    out = []
    for p in sorted(folder.iterdir()):
        if p.is_symlink() or p.name.startswith("."):
            continue
        archive = p.is_file() and p.name.endswith(PACKAGE_SUFFIXES)
        if archive or (p.is_dir() and (p / packages.MANIFEST).is_file()):
            out.append(p)
    return out


def resolve_packages(paths=(), dirs=()):
    """Local packages for the plan: one per component, the newest by its manifest.

    Returns (chosen paths in catalogue order, ignored [{path, component, reason}])."""
    from tools import packages, release_dist

    found = [(Path(p).absolute(), "--package") for p in paths]
    for d in dirs:
        if release_dist.is_release_dir(d):
            continue  # S10: a release folder is read through its manifest (resolve_release)
        found += [(p.absolute(), "--package-dir") for p in package_candidates(d)]
    by_comp, ignored = {}, []
    for path, flag in dict(found).items():  # a path given twice counts once
        try:
            d = packages.describe(path)
        except (packages.PackageError, OSError, ValueError, KeyError) as e:
            raise ChoiceError(flag, f"Paczka {path}: {e}") from e
        if d["component"] not in COMPONENT_IDS:
            ignored.append(
                {
                    "path": str(path),
                    "component": d["component"],
                    "reason": "Paczka code trafia tylko do magazynu (package install), "
                    "uruchamianie z niej jest planowane w N07.",
                }
            )
            continue
        prev = by_comp.get(d["component"])
        rank = (d["created"], d["version"])
        if prev is None or rank > (prev["created"], prev["version"]):
            if prev is not None:
                ignored.append(_older(prev))
            by_comp[d["component"]] = d
        elif str(path) != prev["path"]:
            ignored.append(_older(d))
    chosen = [by_comp[c]["path"] for c in COMPONENT_IDS if c in by_comp]
    return chosen, ignored


def resolve_release(a, target, trust):
    """S10: the verified release manifest of --release-tag (network: manifest and
    signature only) or of a --package-dir folder holding lexscope-release.json."""
    from tools import release_dist

    tag = getattr(a, "release_tag", None)
    dirs = [d for d in a.package_dir if release_dist.is_release_dir(d)]
    if tag:
        if a.package or a.package_dir:
            raise ChoiceError(
                "--release-tag",
                "--release-tag nie łączy się z --package ani --package-dir.",
            )
        if a.offline:
            raise ChoiceError(
                "--offline",
                "--release-tag pobiera z GitHub Releases, a wybrano --offline. Bez sieci "
                "podaj pobrany wcześniej katalog wydania przez --package-dir.",
            )
        return release_dist.open_remote(tag, trust, target)
    if not dirs:
        return None
    if len(dirs) > 1 or a.package or len(a.package_dir) > 1:
        raise ChoiceError(
            "--package-dir",
            "Katalog wydania (z lexscope-release.json) musi być jedynym źródłem paczek.",
        )
    rel = release_dist.open_local(dirs[0], trust)
    # A folder may hold only part of a release (e.g. a download of chosen components):
    # absent files leave their component unavailable, present ones must match.
    comps = rel["manifest"]["components"]
    rel["missing_files"] = sorted(
        c["file"]
        for cid, c in comps.items()
        if not release_dist.path_of(rel, cid).is_file()
    )
    for cid in [c for c in comps if comps[c]["file"] in rel["missing_files"]]:
        del comps[cid]
    release_dist.check_files(rel, hashes=False)  # sizes now, SHA-256 before installing
    return rel


def _older(d):
    return {
        "path": d["path"],
        "component": d["component"],
        "version": d["version"],
        "reason": "Starsza paczka tego komponentu: wybrano nowszą.",
    }


def choices_from_args(a, target, packages=()):
    defaults = tuple(
        name
        for name, value in (
            ("profile", a.profile),
            ("embeddings", a.embeddings),
            ("device", a.device),
            ("mcp", a.mcp),
        )
        if value is None
    )
    return Choices(
        profile=a.profile or "basic",
        components=tuple(dict.fromkeys(a.component)),
        embeddings=a.embeddings or "off",
        device=a.device or "auto",
        judgments_sources=tuple(dict.fromkeys(a.judgments_source)),
        mcp=a.mcp or "none",
        mcp_config=_mcp_config(a),
        mcp_write=bool(getattr(a, "mcp_write", False)),
        offline=a.offline,
        target=str(target),
        model=str(Path(a.model).absolute()) if getattr(a, "model", None) else None,
        packages=tuple(packages),
        model_download=bool(getattr(a, "model_download", False)),
        model_dir=_abs(getattr(a, "model_dir", None)),
        model_python=_python(getattr(a, "model_python", None)),
        require_embeddings=bool(getattr(a, "require_embeddings", False)),
        release_tag=getattr(a, "release_tag", None),
        release_download=bool(getattr(a, "release_download", False)),
        text_index=getattr(a, "text_index", None) or "local",
        semantic=_semantic_choice(a, target),
        semantic_from="--semantic"
        if getattr(a, "semantic", None)
        else ("config" if _semantic_choice(a, target) != "none" else None),
        ollama_pull=bool(getattr(a, "ollama_pull", False)),
        defaults=defaults,
    )


def _semantic_choice(a, target):
    """--semantic, else the choice stored in the installation (B05: kept on updates)."""
    from tools import semantic

    given = getattr(a, "semantic", None)
    if given:
        return given
    stored = semantic.configured(target)
    return stored if stored in SEMANTIC else "none"


def _abs(path):
    return str(Path(path).expanduser().absolute()) if path else None


def _python(path):
    """A path to an interpreter, or a command name looked up on PATH at export time."""
    if not path:
        return None
    p = Path(path).expanduser()
    return str(p.absolute()) if p.exists() or len(p.parts) > 1 else str(path)


def _mcp_config(a):
    from tools import mcp_config

    if not a.mcp or a.mcp == "none":
        return None
    if getattr(a, "mcp_config", None):
        return str(Path(a.mcp_config).expanduser().absolute())
    path = mcp_config.default_path(a.mcp)
    return str(path) if path else None


def main(a, probes=None, **io):
    """Entry point for lexscope.py doctor|status|setup. Returns the exit code.

    io: ask, say and tty for the wizard (tests inject them; tools/installer.py)."""
    as_json = a.json
    if a.cmd == "setup" and not a.dry_run:
        from tools import installer

        return installer.main(a, probes, **io)
    target = Path(a.target or DEFAULT_TARGET).absolute()
    try:
        ignored = []
        if a.cmd == "setup":
            if a.release_download and not a.release_tag:
                raise ChoiceError(
                    "--release-download", "--release-download wymaga --release-tag"
                )
            rel = resolve_release(a, target, _trust(a))
            chosen, ignored = resolve_packages(a.package, a.package_dir)
            catalogue = load_catalogue(packages=chosen, release=rel)
            choices = choices_from_args(a, target, chosen)
            validate(choices, catalogue)
        else:
            catalogue = load_catalogue()
        model = getattr(a, "model", None)
        inst = inspect_installation(
            target,
            catalogue,
            getattr(a, "release", None),
            model,
            getattr(a, "db", None),
        )
        if a.cmd == "status":
            return emit(run_status(inst), as_json)
        env = detect_environment(target, probes)
        if a.cmd == "doctor":
            return emit(run_doctor(env, inst), as_json)
        result = run_setup(env, inst, choices, catalogue)
        result["packages_ignored"] = ignored
        return emit(result, as_json)
    except ChoiceError as e:
        return emit(
            envelope(
                a.cmd,
                "usage",
                error={"code": "usage", "parameter": e.parameter, "message": str(e)},
            ),
            as_json,
        )
    except (SetupError, OSError, ValueError) as e:
        return emit(
            envelope(a.cmd, "error", error={"code": "error", "message": str(e)}),
            as_json,
        )
    except _package_errors() as e:
        name, err = package_error(e)
        return emit(envelope(a.cmd, name, error=err), as_json)


def _package_errors():  # the exception class, imported lazily
    from tools import packages

    return packages.PackageError


def _trust(a):
    from tools import packages

    try:
        return packages.Trust.from_config(a.dev, a.dev_trust_key, a.dev_allow_unsigned)
    except packages.PackageError as e:
        param = "--dev" if "need --dev" in str(e) else "--dev-trust-key"
        raise ChoiceError(param, str(e)) from e


def package_error(e):
    """(exit name, error={code, message}) of a package or release error (S10)."""
    from tools import packages

    default = "integrity" if isinstance(e, packages.Refused) else "error"
    name = getattr(e, "exit_name", None) or default
    code = getattr(e, "code", None) or name
    return name, {"code": code, "message": str(e)}


def emit(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        text = render(result)
        stream = sys.stdout if result["exit_code"] in (0, 3) else sys.stderr
        print(text, file=stream)
    return result["exit_code"]


# Text rendering (Polish) -------------------------------------------------------------------


def human(n):
    if n is None:
        return "nieznany"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000
    return str(n)


STATE_PL = {
    "ok": "ok",
    "missing": "brak",
    "incomplete": "niepełny",
    "unreadable": "nieczytelny",
    "complete": "kompletny",
    "partial": "niepełny",
}


STEP_PL = {
    "done": "wykonano",
    "kept": "bez zmian",
    "unavailable": "niedostępne",
    "manual": "do wykonania ręcznie",
    "preview": "podgląd",
    "failed": "błąd",
    "interrupted": "przerwano",
    "not_run": "nie uruchomiono",
    "skipped": "pominięto (opcjonalne)",
    "refused": "odrzucono",
}


def render(r):
    lines = []
    if "error" in r:
        e = r["error"]
        param = f" [{e['parameter']}]" if e.get("parameter") else ""
        hint = f"\nCo dalej: {e['hint']}" if e.get("hint") else ""
        return f"błąd{param}: {e['message']}{hint}"
    env, inst = r.get("environment"), r.get("installation")
    if env:
        o, py, sq = env["os"], env["python"], env["sqlite"]
        lines.append(
            f"System: {o['system']} {o['release']} {o['machine']}, Python {py['version']}"
            f", SQLite {sq['version']} (FTS5: {'tak' if sq['fts5'] else 'nie'})"
        )
        core = ", ".join(
            f"{d['name']} {d['installed'] or 'BRAK'}"
            for d in env["dependencies"]["core"]
        )
        extras = ", ".join(
            f"{k}: {'tak' if v['installed'] else 'nie'}"
            for k, v in env["dependencies"]["extras"].items()
        )
        lines.append(f"Zależności: {core}; extras {extras}")
        t, d = env["target"], env["disk"]
        lines.append(
            f"Katalog danych: {t['path']} ({'zapisywalny' if t['writable'] else 'bez zapisu'}"
            f"{', zostanie utworzony' if t['will_create'] else ''}), wolne "
            f"{human(d['free_bytes'])} z {human(d['total_bytes'])}"
        )
        m = env["memory"]
        lines.append(
            f"RAM: {human(m.get('total_bytes'))} (dostępne {human(m.get('available_bytes'))})"
        )
        g = env["gpu"]
        lines.append(
            "GPU: "
            + (
                ", ".join(x.get("name") or "?" for x in g["devices"])
                if g.get("detected")
                else "nie wykryto (to normalne, wyszukiwanie działa na CPU)"
            )
        )
    if inst and "indexes" in inst:
        lines.append(
            f"Wydanie: {inst['release'] or 'brak'}"
            + (f" ({inst['release_source']})" if inst["release_source"] else "")
        )
        for name, idx in inst["indexes"].items():
            extra = f" – {idx['reason']}" if idx.get("reason") else ""
            lines.append(
                f"  {name:<11}{STATE_PL.get(idx['state'], idx['state']):<12}"
                f"{human(idx['bytes']) if idx['bytes'] is not None else '':>10}{extra}"
            )
        comps = ", ".join(
            f"{k} {STATE_PL.get(v['state'], v['state'])}"
            for k, v in inst["components"].items()
        )
        lines.append(f"Komponenty: {comps}")
        old = [x["name"] for x in inst["releases"] if not x["active"]]
        if old:
            lines.append("Inne wydania: " + ", ".join(old))
        s = inst["sample"]
        lines.append(
            f"Próbka: {STATE_PL.get(s['index']['state'], s['index']['state'])}"
            + (f", {s['records']} rekordów" if "records" in s else "")
        )
    plan = r.get("plan")
    if plan:
        ch = plan["choices"]
        lines.append(
            f"Plan (bez zmian w systemie): profil {ch['profile']}, embeddingi "
            f"{plan['embeddings']['requested']} → {plan['embeddings']['resolved']}, "
            f"zapytania na {plan['device']['query']}"
        )
        rel = plan.get("release")
        if rel:
            c = rel.get("counts") or {}
            lines.append(
                f"Wydanie danych {rel['version']} (tag {rel['tag']}, "
                + (
                    "GitHub Releases"
                    if rel["origin"] == "github_release"
                    else f"katalog {rel['dir']}"
                )
                + f"), podpis {rel['signature']['status']}, signing {rel['signing']}; "
                f"aktów {c.get('acts')}, jednostek {c.get('units')}, znalezisk "
                f"{c.get('findings')}"
            )
        dl = plan.get("download")
        if dl:
            lines.append(
                f"Pobranie z GitHub Releases: {dl['files']} plików, {human(dl['bytes'])}"
                + (
                    " (zgoda: --release-download)"
                    if dl["consent"]
                    else " (wymaga zgody: --release-download albo potwierdzenia)"
                )
            )
            lines.append(
                "  Pobrane paczki zostają w <katalog>/downloads/releases (wznowienie, "
                "ponowna instalacja); po udanej instalacji można je usunąć."
            )
        for c in plan["components"]:
            if not c["selected"] and c["action"] == "skip":
                continue
            s = c["sizes"]
            lines.append(
                f"  {c['id']:<10}{c['action']:<8} transfer {human(s['transfer']['bytes'])}, "
                f"po rozpakowaniu {human(s['unpacked']['bytes'])}, szczyt "
                f"{human(s['peak_update']['bytes'])}"
                + (
                    f"; lokalnie zmierzone {human(c['measured_locally']['bytes'])}"
                    if c["measured_locally"]
                    else ""
                )
            )
            if c["id"] == "acts" and c["action"] in WRITES:
                lines.append(
                    "  + lokalny indeks wyszukiwania FTS5 (lookup.sqlite), budowany przy "
                    "instalacji, poza transferem i rozmiarem po rozpakowaniu; dla wydania "
                    "0.1.0-beta.1 zmierzono ok. 0,49 GB (razem ok. 1,6 GB)."
                )
        lines.append(
            f"Miejsce: {plan['disk']['verdict']}, wolne {human(plan['disk']['free_bytes'])}"
        )
        for c in plan["components"]:
            if c["selected"]:
                lines.append(f"  {c['id']}: licencja: {c['licence']}")
        for x in plan["steps"]:
            if x.get("component") == "model" and x.get("url"):
                how = {
                    "download": "pobranie po zgodzie (--model-download)",
                    "local_dir": f"lokalny katalog {x.get('model_dir')}, bez pobierania",
                }.get(
                    x.get("model_source"), "nie zostanie zainstalowany: " + x["reason"]
                )
                lines.append(
                    f"Model (opcjonalny): {x['model']} @ {x['revision']}, źródło "
                    f"{x['url']}; transfer {human(x['transfer_bytes'])}, miejsce "
                    f"{human(x['disk_bytes'])}; {how}"
                )
        if plan["unavailable"]:
            lines.append(
                "Niedostępne (brak lokalnej paczki lub źródło nieopublikowane): "
                + ", ".join(plan["unavailable"])
            )
        if plan.get("optional_missing"):
            lines.append(
                "Opcjonalne, nie zostaną zainstalowane (działa FTS5): "
                + ", ".join(plan["optional_missing"])
            )
        if plan["mcp"].get("preview"):
            lines.append(
                f"MCP {plan['mcp']['client']} ("
                + ("zapis po instalacji" if plan["mcp"]["writes_config"] else "podgląd")
                + f", {plan['mcp']['config_location']}):"
            )
            lines.extend("    " + x for x in plan["mcp"]["preview"].splitlines())
    ex = r.get("execution")
    if ex:
        lines.append("Wykonanie:")
        for x in ex["steps"]:
            extra = f" – {x['reason']}" if x.get("reason") else ""
            lines.append(
                f"  {x['id']:<20}{STEP_PL.get(x['status'], x['status'])}{extra}"
            )
        for w in ex.get("warnings") or []:
            hint = f" Wskazówka: {w['hint']}" if w.get("hint") else ""
            lines.append(f"  UWAGA [{w['code']}] {w['message']}{hint}")
        check = ex.get("embeddings_check")
        if check:
            lines.append(f"Zgodność wektorów z modelem i tekstem: {check['state']}")
        if ex.get("active_release"):
            lines.append(f"Aktywne wydanie: {ex['active_release']}")
        if ex.get("state_file"):
            lines.append(f"Stan instalacji: {ex['state_file']}")
    ver = r.get("verify")
    if ver:
        lines.append(f"Weryfikacja: {ver['state']}")
        for cid, c in (ver.get("components") or {}).items():
            probs = "; ".join(c["problems"][:3])
            lines.append(f"  {cid:<10}{c['state']}" + (f" – {probs}" if probs else ""))
    if r.get("equivalent_command"):
        lines.append("Polecenie bez pytań: " + r["equivalent_command"])
    for key, label in (("problems", "Problemy"), ("warnings", "Ostrzeżenia")):
        items = r.get(key) or (plan or {}).get(key) or []
        if items:
            lines.append(f"{label}:")
            for i in items:
                hint = f" Wskazówka: {i['hint']}" if i.get("hint") else ""
                lines.append(f"  - [{i['code']}] {i['message']}{hint}")
    lines.insert(0, f"Lexscope {r['command']}: {'OK' if r['ok'] else 'PROBLEMY'}")
    return "\n".join(lines)
