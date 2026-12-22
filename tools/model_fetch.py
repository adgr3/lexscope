"""Optional embedding model for setup (S08, MODEL.md, SETUP.md).

LexScope never ships model weights. The model is obtained in one of two ways, only after an
explicit choice and never in the basic profile:

- setup --embeddings on --model-download: the files of tools/model_manifest.json are
  downloaded from the producer (Hugging Face, sdadas/mmlw-e5-small) at the pinned commit,
  with resume (HTTP Range on <name>.part), size and SHA-256 checks and a refusal of any
  other revision; then encoder.onnx is exported locally by tools/convert_model.py in an
  interpreter with torch (--model-python, the current one, or data/embed-env);
- setup --embeddings on --model-dir DIR: an existing local folder is verified, nothing is
  downloaded; runtime files are linked (or copied) into <target>/models/mmlw.

Both end with the same checks: runtime files and SHA-256 of the upstream files against the
manifest, the revision recorded next to the model, and (with the semantic extra) token ids
of the probe sentence and the ONNX inputs, outputs, dimension, norm and probe vector.
The folder is assembled in <target>/models/.mmlw-download and renamed into place only when
it passes; a previous folder is moved aside, never deleted.

Exceptions: ModelError (network, missing export environment: the rest of the installation
stands, exit 4), ModelRefused (hash, size, revision, behaviour: exit 5). KeyboardInterrupt
keeps the partial files, so the same command resumes (exit 6).
"""

import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from tools import winfs

ROOT = Path(__file__).resolve().parent.parent
HF = "https://huggingface.co"
HF_SUFFIXES = (".huggingface.co", ".hf.co")  # CDN hosts of Hugging Face downloads
SOURCE_FILE = "lexscope-model-source.json"  # provenance written next to the model
MODEL_DIR = Path("models") / "mmlw"
STAGING = Path("models") / ".mmlw-download"
TIMEOUT = 60
CHUNK = 1 << 20
MAX_REDIRECTS = 5
EXPORT_MODULES = ("torch", "transformers", "onnx", "onnxruntime")
SEMANTIC_MODULES = ("numpy", "onnxruntime", "tokenizers")
COMMIT = re.compile(r"[0-9a-f]{40}")


class ModelError(Exception):
    """The model could not be obtained now (network, export environment)."""


class ModelRefused(ModelError):
    """Files or revision differ from the manifest; nothing is installed."""


class NeedsExport(ModelError):
    """Upstream files are verified, encoder.onnx must be exported with torch."""

    def __init__(self, message, command):
        super().__init__(message)
        self.command = command


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pinned_manifest():
    from tools import verify_model

    return verify_model.load_manifest()


def pinned_revision(source=ROOT / "tools" / "vectors.py"):
    """REVISION of tools/vectors.py, read as text (that module imports torch)."""
    found = re.search(
        r'^REVISION = "([0-9a-f]{40})"',
        Path(source).read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    return found[1] if found else None


def upstream(manifest):
    return {k: v for k, v in manifest["files"].items() if v["origin"] == "upstream"}


def file_url(manifest, name, base=None):
    base = base or HF
    return (
        f"{base.rstrip('/')}/{manifest['model']}/resolve/{manifest['revision']}/"
        + quote(name)
    )


def source_info(manifest, base=None):
    base = base or HF
    """What the plan shows before anything happens: source, licence, transfer, disk."""
    files = upstream(manifest)
    transfer = sum(f["size"] for f in files.values())
    export = sum(
        f["size"] for f in manifest["files"].values() if f["origin"] == "export"
    )
    return {
        "provider": "Hugging Face (producent modelu)",
        "model": manifest["model"],
        "revision": manifest["revision"],
        "url": f"{base.rstrip('/')}/{manifest['model']}/tree/{manifest['revision']}",
        "licence": manifest.get("licence"),
        "files": [
            {
                "name": n,
                "bytes": f["size"],
                "sha256": f["sha256"],
                "url": file_url(manifest, n, base),
            }
            for n, f in files.items()
        ],
        "transfer_bytes": transfer,
        "export_bytes": export,
        "disk_bytes": transfer + export,
        "export": "python -m tools.convert_model <folder> (torch, transformers, onnx; "
        "CPU wystarcza, MODEL.md)",
        "redistributed_by_lexscope": False,
    }


def check_revision(manifest, pinned=None):
    """The manifest must name a full commit equal to REVISION of tools/vectors.py."""
    rev = manifest.get("revision") or ""
    if not COMMIT.fullmatch(rev):
        raise ModelRefused(f"Rewizja {rev!r} nie jest pełnym hashem commita.")
    pinned = pinned or pinned_revision()
    if rev != pinned:
        raise ModelRefused(
            f"Rewizja manifestu {rev} różni się od przypiętej w tools/vectors.py ({pinned})."
        )


def sha256(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


# Download -------------------------------------------------------------------------------


def _allowed(base):
    u = urlsplit(base)
    host = (u.hostname or "").lower()

    def ok(url):
        v = urlsplit(url)
        h = (v.hostname or "").lower()
        if v.scheme not in (u.scheme, "https"):
            return False
        if h == host:
            return True
        return (
            host == "huggingface.co" and v.scheme == "https" and h.endswith(HF_SUFFIXES)
        )

    return ok


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follows only a few redirects to the producer's own hosts; records X-Repo-Commit."""

    max_redirections = MAX_REDIRECTS

    def __init__(self, allowed, seen):
        self.allowed, self.seen = allowed, seen

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        commit = headers.get("X-Repo-Commit")
        if commit:
            self.seen.append(commit)
        if not self.allowed(newurl):
            raise ModelRefused(f"Przekierowanie poza źródło modelu odrzucone: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def opener_for(base, seen):
    """No proxies from the environment are bypassed; only redirects are limited."""
    return urllib.request.build_opener(_Redirects(_allowed(base), seen))


def _check_commit(seen, revision):
    other = [c for c in seen if c != revision]
    if other:
        raise ModelRefused(
            f"Serwer podał rewizję {other[0]}, przypięta to {revision}. Odrzucono."
        )


def fetch_file(url, final, spec, revision, opener, seen, log):
    """One file into final via final.part, resuming. Returns downloaded|resumed|present."""
    part = final.with_name(final.name + ".part")
    size, want = spec["size"], spec["sha256"]
    if final.is_file() and final.stat().st_size == size and sha256(final) == want:
        return "present"
    have = part.stat().st_size if part.is_file() else 0
    if have > size:
        part.unlink()
        have = 0
    how = "resumed" if have else "downloaded"
    if have < size:
        headers = {"User-Agent": "lexscope-setup", "Accept-Encoding": "identity"}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(url, headers=headers)
        try:
            with opener.open(req, timeout=TIMEOUT) as r:
                commit = r.headers.get("X-Repo-Commit")
                if commit:
                    seen.append(commit)
                _check_commit(seen, revision)
                mode = "ab"
                if r.status == 206:
                    rng = r.headers.get("Content-Range", "")
                    if not rng.startswith(f"bytes {have}-"):
                        raise ModelError(f"Nieoczekiwany zakres odpowiedzi: {rng!r}")
                else:  # 200: the server ignored Range, start over
                    have, mode, how = 0, "wb", "downloaded"
                with part.open(mode) as f:
                    while chunk := r.read(CHUNK):
                        if have + len(chunk) > size:
                            part.unlink()
                            raise ModelRefused(
                                f"{final.name}: serwer wysłał więcej niż {size} B z manifestu."
                            )
                        f.write(chunk)
                        have += len(chunk)
        except urllib.error.HTTPError as e:
            raise ModelError(f"{final.name}: HTTP {e.code} z {url}") from e
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            raise ModelError(
                f"{final.name}: przerwany transfer ({type(e).__name__}: {e}). "
                f"Pobrano {have} z {size} B; to samo polecenie wznowi pobieranie."
            ) from e
        if have < size:
            raise ModelError(
                f"{final.name}: transfer zakończył się po {have} z {size} B. "
                "To samo polecenie wznowi pobieranie."
            )
    if sha256(part) != want:
        part.unlink()
        raise ModelRefused(
            f"{final.name}: SHA-256 nie zgadza się z manifestem. Plik usunięto."
        )
    winfs.replace(part, final)
    log(f"  {url.rsplit('/resolve/', 1)[-1]}: {size} B, SHA-256 zgodne")
    return how


def download(staging, manifest, base=None, pinned=None, opener=None, log=print):
    """Upstream files of the manifest into staging. Refuses another revision first."""
    check_revision(manifest, pinned)
    base = base or HF
    staging = Path(staging)
    seen = []
    opener = opener or opener_for(base, seen)
    out = []
    for name, spec in upstream(manifest).items():
        final = staging / name
        final.parent.mkdir(parents=True, exist_ok=True)
        url = file_url(manifest, name, base)
        log(f"Pobieranie {name} ({spec['size']} B) z {url}")
        how = fetch_file(url, final, spec, manifest["revision"], opener, seen, log)
        out.append({"name": name, "bytes": spec["size"], "status": how})
    return {"files": out, "revision_seen": sorted(set(seen))}


# Export and checks -----------------------------------------------------------------------


def missing(modules):
    return [m for m in modules if importlib.util.find_spec(m) is None]


def export_python(given=None):
    """Interpreter for tools/convert_model.py: given, this one, or data/embed-env."""
    if given:
        return str(given)
    if not missing(EXPORT_MODULES):
        return sys.executable
    for rel in ("bin/python", "Scripts/python.exe"):
        p = ROOT / "data" / "embed-env" / rel
        if p.is_file():
            return str(p)
    return None


def export_command(python, folder):
    return [python, "-m", "tools.convert_model", str(folder)]


def export(folder, python=None, runner=None, log=print):
    """encoder.onnx from the verified upstream files, offline, on the CPU."""
    python = export_python(python)
    if python is None:
        cmd = export_command("<python z torch>", folder)
        raise NeedsExport(
            "Brak środowiska z torch, transformers i onnx do eksportu encoder.onnx "
            "(MODEL.md, sekcja 3). Pobrane pliki są zweryfikowane i zostają w "
            f"{folder}. Podaj --model-python albo uruchom: " + " ".join(cmd),
            cmd,
        )
    cmd = export_command(python, folder)
    log("Eksport ONNX: " + " ".join(cmd))
    env = {
        **os.environ,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "CUDA_VISIBLE_DEVICES": "",  # export runs on the CPU, no GPU needed
    }
    p = (runner or subprocess.run)(
        cmd,
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip()[-800:]
        raise ModelError(f"Eksport ONNX nie powiódł się (kod {p.returncode}): {tail}")
    return cmd


def behaviour(folder, manifest):
    """Probe token ids and ONNX behaviour; None when the semantic extra is missing."""
    if missing(SEMANTIC_MODULES) or "probe" not in manifest:
        return None
    from tools import verify_model

    try:
        np, tok, session = verify_model.open_model(folder)
        return verify_model.check_tokenizer(tok, manifest) + verify_model.check_onnx(
            np, session, tok, manifest
        )
    except Exception as e:  # noqa: BLE001 - onnxruntime raises its own error types
        return [f"model nie daje się wczytać: {type(e).__name__}: {e}"[:400]]


def verify_folder(folder, manifest, pinned=None):
    """(problems, checks) of a model folder: revision, files, hashes, behaviour."""
    from tools import verify_model

    folder = Path(folder)
    problems, checks = [], {}
    src = folder / SOURCE_FILE
    if src.is_file():
        try:
            rev = json.loads(src.read_text(encoding="utf-8")).get("revision")
        except ValueError:
            rev = None
        if rev != manifest["revision"]:
            problems.append(
                f"{SOURCE_FILE}: rewizja {rev}, manifest {manifest['revision']}"
            )
        checks["recorded_revision"] = rev
    problems += verify_model.check_files(folder, manifest, hashes=True, export=False)
    for name, spec in upstream(manifest).items():
        path = folder / name
        if spec["profile"] == "runtime" or not path.is_file():
            continue  # runtime files were checked above; build files are optional here
        if path.stat().st_size != spec["size"] or sha256(path) != spec["sha256"]:
            problems.append(f"SHA-256 lub rozmiar: {name} różni się od manifestu")
    checks["files"] = "ok" if not problems else "failed"
    if problems:
        return problems, checks
    found = behaviour(folder, manifest)
    if found is None:
        checks["behaviour"] = "skipped: brak extra semantic albo próbki w manifeście"
    else:
        checks["behaviour"] = "ok" if not found else "failed"
        problems += found
    return problems, checks


def _place(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)  # files are never modified in place, so a link is safe
        return "linked"
    except OSError:
        shutil.copyfile(src, dst)
        return "copied"


def install(
    target,
    manifest=None,
    *,
    model_dir=None,
    base=None,
    python=None,
    pinned=None,
    opener=None,
    runner=None,
    log=print,
):
    """Download (model_dir None) or take a local folder, verify, place in target."""
    manifest = manifest or pinned_manifest()
    check_revision(manifest, pinned)
    target = Path(target).absolute()  # the export runs with cwd at the repository
    dest, staging = target / MODEL_DIR, target / STAGING
    report = {
        "source": "local_dir" if model_dir else "download",
        "path": str(dest),
        "model": manifest["model"],
        "revision": manifest["revision"],
        "network": model_dir is None,
    }
    if model_dir is not None:
        model_dir = Path(model_dir).absolute()
        if not model_dir.is_dir():
            raise ModelError(f"--model-dir {model_dir} nie jest katalogiem.")
        report["from"] = str(model_dir)
        if dest.is_dir() and model_dir.resolve() == dest.resolve():
            problems, checks = verify_folder(dest, manifest, pinned)
            if problems:
                raise ModelRefused("; ".join(problems))
            return {**report, "placed": "in_place", "checks": checks}
        staging.mkdir(parents=True, exist_ok=True)
        needs_export = not (model_dir / "encoder.onnx").is_file()
        placed = {}
        for name, spec in manifest["files"].items():
            src = model_dir / name
            wanted = spec["profile"] == "runtime" or needs_export
            if src.is_file() and wanted:
                placed[name] = _place(src, staging / name)
        report["files"] = placed
    else:
        staging.mkdir(parents=True, exist_ok=True)
        report["download"] = download(staging, manifest, base, pinned, opener, log)
        needs_export = not (staging / "encoder.onnx").is_file()
    if needs_export:
        for name, spec in upstream(manifest).items():  # the export reads these
            path = staging / name
            if not path.is_file() or sha256(path) != spec["sha256"]:
                raise ModelRefused(f"{name}: brak albo inna suma przed eksportem ONNX.")
        report["export"] = export(staging, python, runner, log)
    problems, checks = verify_folder(staging, manifest, pinned)
    report["checks"] = checks
    if problems:
        raise ModelRefused("; ".join(problems))
    (staging / SOURCE_FILE).write_text(
        json.dumps(
            {
                "model": manifest["model"],
                "revision": manifest["revision"],
                "source": str(model_dir)
                if model_dir
                else source_info(manifest, base)["url"],
                "installed": now(),
                "files": {
                    n: manifest["files"][n]["sha256"]
                    for n in manifest["files"]
                    if (staging / n).is_file()
                },
                "note": "Wagi pobrane przez użytkownika od producenta; LexScope ich nie "
                "rozpowszechnia (MODEL.md).",
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    if dest.exists():
        aside = dest.with_name(f".mmlw.previous-{datetime.now(UTC):%Y%m%dT%H%M%S%f}")
        winfs.replace(dest, aside)
        report["previous_moved_to"] = str(aside)
    winfs.replace(staging, dest)
    report["placed"] = "installed"
    return report


def vectors_check(release, manifest=None, model=None):
    """Vector index of a release against the model manifest (and model, when present):
    identity, format, dimension, file hashes, chunk keys, binding to units.sqlite."""
    from tools import embeddings, vecstore, verify_model

    manifest = manifest or pinned_manifest()
    release = Path(release)
    try:
        index = vecstore.open_index(release, manifest)
    except (ValueError, KeyError, OSError) as e:
        return [f"vectors: {e}"]
    tag = index.tag
    problems = verify_model.check_identity(tag, manifest)
    if tag.get("format") not in vecstore.FORMATS:
        problems.append(f"nieznany format wektorów {tag.get('format')!r}")
    if tag.get("dim") != manifest["embedding"]["dim"]:
        problems.append(
            f"wymiar wektorów {tag.get('dim')}, model {manifest['embedding']['dim']}"
        )
    if index.layout == vecstore.LAYOUT:
        problems += vecstore.check_index(index)
        if not problems and not missing(("numpy",)):
            import numpy as np

            keys = np.load(index.keys, mmap_mode="r")
            if keys.shape != (tag["chunks"], vecstore.KEY_BYTES):
                problems.append(f"klucze fragmentów: kształt {keys.shape}")
    if model is not None:
        problems += [
            p for p in embeddings.compatibility(release, model) if p not in problems
        ]
    else:
        from contextlib import closing

        from tools.units import ro

        try:
            with closing(ro(release / "lookup.sqlite")) as db:
                meta = tuple(db.execute("SELECT units,titles FROM metadata").fetchone())
        except Exception as e:  # noqa: BLE001 - any unreadable lookup disables vectors
            problems.append(f"lookup.sqlite: {e}")
        else:
            if (tag.get("units"), tag.get("titles")) != meta:
                problems.append(
                    "wektory zbudowano dla innego units.sqlite lub acts.sqlite"
                )
    return problems
