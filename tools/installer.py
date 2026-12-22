"""Installer (N05, SETUP.md): the plan of tools/setup_plan.py executed from local packages.

python lexscope.py setup --profile extended --embeddings auto --device auto --mcp codex \
    --target DIR --package-dir PKGS --non-interactive --json
python lexscope.py setup --verify --target DIR [--json]
python lexscope.py setup --repair --target DIR --package-dir PKGS [--json]

One plan for a human and for an agent. The Polish wizard only turns answers into setup
flags; those flags go through the same argparse parser, choices_from_args and
build_plan(env, installation, choices, catalogue) as flags typed by an agent, and the
wizard prints that equivalent command before it asks to execute.

Execution installs components from LOCAL packages only (tools/packages.py: signature,
paths, SHA-256, SQLite, atomic activation, the previous version kept). A component without
a local package is reported as unavailable (exit 4). S10 (tools/release_dist.py): a
--package-dir with lexscope-release.json is read through its signed manifest, and
--release-tag fetches that manifest from the project's GitHub Releases, shows the plan and
downloads the packages only with --release-download (or the wizard's confirmation), never
with --offline, verifying SHA-256 before use; the execution itself stays offline.
The one exception is the optional model (S08, tools/model_fetch.py): with the explicit
--model-download it is fetched from its producer at the pinned revision after the packages,
or --model-dir verifies a local copy. Without either, or with --offline, the model step is
skipped with a visible warning and exit 0 (exit 4 with --require-embeddings).
The MCP step previews the client entry, or with --mcp-write merges it into the client
config after installing (tools/mcp_config.py, N07); judgments are N08.

Automation mode (--non-interactive, --json or no terminal): stdin is /dev/null for this
process and its children, children get no pager, colour or prompts, stdout carries one
JSON object (or the text report) and progress goes to stderr. A missing parameter is an
error naming it, never a question. Network access is blocked while executing.

Resume: <target>/lexscope-setup-state.json records every step. The plan is rebuilt from
the installation on each run, so finished components are kept without any work, and a
half-done step is redone (package install is idempotent and clears its staging).
"""

import argparse
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import sqlite3
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from tools import setup_plan as sp
from tools import winfs
from tools.progress import heartbeat

STATE_FILE = "lexscope-setup-state.json"
STATE_SCHEMA = "lexscope-setup-state-1"
# Inherited by every child process in automation mode: never page, colour or prompt.
CHILD_ENV = {
    "NO_COLOR": "1",
    "PAGER": "cat",
    "GIT_PAGER": "cat",
    "GIT_TERMINAL_PROMPT": "0",
    "PIP_NO_INPUT": "1",
    "UV_NO_PROGRESS": "1",
}
# B06: stage names an agent can repeat to the user without the log
STAGE = {
    "acts": "przepisy",
    "findings": "znaleziska",
    "lookup": "gotowy indeks tekstowy",
    "history": "historię aktów",
    "vectors": "wektory",
    "model": "model",
}
YES = ("t", "tak", "y", "yes")
NO = ("n", "nie", "no")
ATTEMPTS = 5  # wrong answers to one question before the wizard gives up


class Cancelled(Exception):
    """The wizard was declined or its input ended; nothing was changed."""


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stamp():
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def log(message):
    print(message, file=sys.stderr, flush=True)


def _isatty(stream):
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


@contextlib.contextmanager
def automation():
    """No stdin for this process and its children, no pager, colour or prompts."""
    saved_env = {k: os.environ.get(k) for k in CHILD_ENV}
    saved_stdin = sys.stdin
    os.environ.update(CHILD_ENV)
    devnull = open(os.devnull, encoding="utf-8")  # noqa: SIM115 (closed below)
    sys.stdin = devnull
    try:
        yield
    finally:
        sys.stdin = saved_stdin
        devnull.close()
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# Flags, the equivalent command and the wizard -------------------------------------------


def parse_setup(flags, base=None):
    """Parse setup flags with the same parser lexscope.py uses (global options from base)."""
    parser = argparse.ArgumentParser(prog="lexscope")
    sub = parser.add_subparsers(dest="cmd")
    sp.options(sub)
    a = parser.parse_args(["setup", *flags])
    for k in ("db", "release", "model", "embeddings_mode"):
        setattr(a, k, getattr(base, k, None))
    return a


def flags_of(a):
    """Canonical setup flags of parsed arguments (the non-interactive equivalent)."""
    f = []
    if a.target is not None:
        f += ["--target", str(Path(a.target).absolute())]
    if a.verify:
        f.append("--verify")
    if a.repair:
        f.append("--repair")
    if a.profile:
        f += ["--profile", a.profile]
    for c in dict.fromkeys(a.component):
        f += ["--component", c]
    for s in dict.fromkeys(a.judgments_source):
        f += ["--judgments-source", s]
    for k in ("embeddings", "device", "mcp"):
        if getattr(a, k):
            f += [f"--{k}", getattr(a, k)]
    if getattr(a, "mcp_config", None):
        f += ["--mcp-config", str(Path(a.mcp_config).expanduser().absolute())]
    if getattr(a, "mcp_write", False):
        f.append("--mcp-write")
    for p in a.package:
        f += ["--package", str(Path(p).absolute())]
    for d in a.package_dir:
        f += ["--package-dir", str(Path(d).absolute())]
    f += release_flags(a)
    if a.offline:
        f.append("--offline")
    f += model_flags(a)
    f += semantic_flags(a)
    if a.dev:
        f.append("--dev")
    for k in a.dev_trust_key:
        f += ["--dev-trust-key", k]
    if a.dev_allow_unsigned:
        f.append("--dev-allow-unsigned")
    f.append("--non-interactive")
    return f


def release_flags(a):
    """S10 flags of a GitHub release, canonical."""
    f = []
    if getattr(a, "release_tag", None):
        f += ["--release-tag", a.release_tag]
    if getattr(a, "release_download", False):
        f.append("--release-download")
    return f


def semantic_flags(a):
    """B03/B05 flags, canonical."""
    f = []
    if getattr(a, "text_index", None):
        f += ["--text-index", a.text_index]
    if getattr(a, "semantic", None):
        f += ["--semantic", a.semantic]
    if getattr(a, "ollama_pull", False):
        f.append("--ollama-pull")
    return f


def model_flags(a):
    """S08 flags of the optional model, canonical."""
    f = []
    if getattr(a, "model_download", False):
        f.append("--model-download")
    if getattr(a, "model_dir", None):
        f += ["--model-dir", str(Path(a.model_dir).expanduser().absolute())]
    if getattr(a, "model_python", None):
        f += ["--model-python", sp._python(a.model_python)]
    if getattr(a, "require_embeddings", False):
        f.append("--require-embeddings")
    return f


def command_of(a):
    return "lexscope setup " + shlex.join(flags_of(a))


def _ask(ask, say, prompt, check):
    """Ask until check(answer) returns a value; Cancelled on end of input."""
    for _ in range(ATTEMPTS):
        try:
            answer = ask(prompt)
        except (EOFError, KeyboardInterrupt):
            raise Cancelled("Przerwano odpowiedzi kreatora.") from None
        try:
            return check(answer.strip())
        except ValueError as e:
            say(f"  {e}")
    raise Cancelled("Zbyt wiele błędnych odpowiedzi.")


def _one(options, default):
    def check(answer):
        if not answer:
            return default
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        if answer in options:
            return answer
        raise ValueError("Wybierz jedną z wartości: " + ", ".join(options))

    return check


def _many(options, default, required=False):
    def check(answer):
        if not answer:
            if required and not default:
                raise ValueError("Podaj co najmniej jedną wartość.")
            return list(default)
        if answer == "-":
            if required:
                raise ValueError("Podaj co najmniej jedną wartość.")
            return []
        picked = []
        for part in answer.replace(" ", ",").split(","):
            if not part:
                continue
            value = _one(options, None)(part)
            if value not in picked:
                picked.append(value)
        return picked

    return check


def _yes(default):
    def check(answer):
        a = answer.casefold()
        if not a:
            return default
        if a in YES:
            return True
        if a in NO:
            return False
        raise ValueError("Odpowiedz t (tak) albo n (nie).")

    return check


def wizard(a, ask, say, catalogue=None):
    """Polish questions; returns setup flags. Values already given as flags are the
    defaults. Changes nothing: execution starts only after the plan is confirmed."""
    cat = catalogue or sp.load_catalogue()
    say("Kreator instalacji Lexscope. Enter przyjmuje wartość w nawiasie.")
    say("Nic nie zostanie zmienione przed pokazaniem planu i Twoim potwierdzeniem.")
    default_target = str(Path(a.target or sp.DEFAULT_TARGET).absolute())

    def directory(answer):
        path = Path(answer or default_target).expanduser().absolute()
        if path.exists() and not path.is_dir():
            raise ValueError(f"{path} istnieje i nie jest katalogiem.")
        return str(path)

    target = _ask(ask, say, f"Katalog danych [{default_target}]: ", directory)
    profiles = list(cat["profiles"])
    say("Profile:")
    for i, pid in enumerate(profiles, 1):
        say(f"  {i}. {pid}: {cat['profiles'][pid]['title']}")
    profile_default = a.profile or "basic"
    profile = _ask(
        ask, say, f"Profil [{profile_default}]: ", _one(profiles, profile_default)
    )
    components = []
    if profile == "manual":
        ids = list(sp.COMPONENT_IDS)
        say("Komponenty:")
        for i, cid in enumerate(ids, 1):
            say(f"  {i}. {cid}: {cat['components'][cid]['title']}")
        components = _ask(
            ask,
            say,
            f"Komponenty po przecinku [{','.join(a.component) or 'brak'}]: ",
            _many(ids, a.component, required=True),
        )
    sources = []
    if cat["profiles"][profile]["judgments"]:
        ids = list(sp.JUDGMENT_SOURCES)
        say(
            "Źródła orzeczeń (instalator niczego nie pobiera; potem "
            "`lexscope sync judgments`, JUDGMENTS.md):"
        )
        from tools.judgment_sources import load_registry, needs_ack

        registry = load_registry()["sources"]
        for i, sid in enumerate(ids, 1):
            src = cat["judgment_sources"][sid]
            mark = (
                " [EKSPERYMENTALNE: warunki niezweryfikowane, bez automatycznych pobrań]"
                if needs_ack(registry[sid])
                else ""
            )
            say(f"  {i}. {sid}: {src['title']}{mark}. Licencja: {src['licence']}")
        sources = _ask(
            ask,
            say,
            f"Źródła po przecinku, - = żadne [{','.join(a.judgments_source) or 'żadne'}]: ",
            _many(ids, a.judgments_source),
        )
    say(
        "Embeddingi: off = tylko wyszukiwanie tekstowe FTS5, auto = gdy model jest "
        "dostępny lokalnie, on = dołącz model i wektory."
    )
    emb_default = a.embeddings or "off"
    embeddings = _ask(
        ask, say, f"Embeddingi [{emb_default}]: ", _one(sp.EMBEDDINGS, emb_default)
    )
    say("Urządzenie: zapytania zawsze liczy CPU, GPU służy tylko do budowy wektorów.")
    dev_default = a.device or "auto"
    device = _ask(
        ask, say, f"Urządzenie [{dev_default}]: ", _one(sp.DEVICES, dev_default)
    )
    mcp_default = a.mcp or "none"
    mcp = _ask(
        ask,
        say,
        f"Klient MCP, podgląd wpisu (zapis tylko z --mcp-write) [{mcp_default}]: ",
        _one(sp.MCP_CLIENTS, mcp_default),
    )
    if a.package:
        say("Paczki z wiersza poleceń: " + ", ".join(str(p) for p in a.package))
    dirs_default = [str(Path(d).absolute()) for d in a.package_dir]

    def package_dirs(answer):
        if not answer:
            return dirs_default
        if answer == "-":
            return []
        path = Path(answer).expanduser().absolute()
        if not path.is_dir():
            raise ValueError(f"{path} nie jest katalogiem.")
        return [str(path)]

    dirs = _ask(
        ask,
        say,
        f"Katalog z lokalnymi paczkami, - = bez [{'; '.join(dirs_default) or 'bez'}]: ",
        package_dirs,
    )
    offline = _ask(
        ask,
        say,
        f"Tryb offline, bez żadnych połączeń [{'T/n' if a.offline else 't/N'}]: ",
        _yes(a.offline),
    )
    download = False
    wants_model = embeddings == "on" or (embeddings == "auto" and "model" in components)
    if wants_model and not offline and profile != "basic" and not a.model_dir:
        from tools import model_fetch

        info = model_fetch.source_info(model_fetch.pinned_manifest())
        say(
            f"Model {info['model']} (opcjonalny, LexScope go nie rozpowszechnia). Źródło: "
            f"{info['url']}. Licencja: {info['licence']} Transfer "
            f"{sp.human(info['transfer_bytes'])}, miejsce {sp.human(info['disk_bytes'])}. "
            "Eksport ONNX wymaga środowiska z torch (MODEL.md). Bez modelu działa FTS5."
        )
        download = _ask(
            ask,
            say,
            f"Pobrać model od producenta? [{'T/n' if a.model_download else 't/N'}]: ",
            _yes(bool(a.model_download)),
        )
    semantic_choice, pull = (
        getattr(a, "semantic", None),
        getattr(a, "ollama_pull", False),
    )
    from tools import release_dist, semantic

    offered = (
        semantic_choice
        or getattr(a, "release_tag", None)
        or any(release_dist.is_release_dir(d) for d in dirs)
        or semantic.configured(target) != "none"
    )
    if offered:
        say(
            "Wyszukiwanie po znaczeniu: none = tylko tekst, small = gotowy indeks Qwen3 "
            "(ok. 1,4 GB) i model qwen3-embedding:0.6b w lokalnym Ollama. Rozmiar podaje "
            "plan."
        )
        sem_default = semantic_choice or semantic.configured(target)
        semantic_choice = _ask(
            ask,
            say,
            f"Wyszukiwanie semantyczne [{sem_default}]: ",
            _one(sp.SEMANTIC, sem_default),
        )
        if semantic_choice != "none" and not offline:
            pull = _ask(
                ask,
                say,
                "Jeśli w Ollama brakuje modelu, pobrać go od dostawcy przez Ollama? "
                f"[{'T/n' if pull else 't/N'}]: ",
                _yes(bool(pull)),
            )
    f = ["--target", target, "--profile", profile]
    for c in components:
        f += ["--component", c]
    for s in sources:
        f += ["--judgments-source", s]
    f += ["--embeddings", embeddings, "--device", device, "--mcp", mcp]
    if mcp != "none" and getattr(a, "mcp_config", None):
        f += ["--mcp-config", str(Path(a.mcp_config).expanduser().absolute())]
    if mcp != "none" and getattr(a, "mcp_write", False):
        f.append("--mcp-write")
    for p in a.package:
        f += ["--package", str(Path(p).absolute())]
    for d in dirs:
        f += ["--package-dir", d]
    f += release_flags(a)
    if offline:
        f.append("--offline")
    if wants_model:
        f += model_flags(argparse.Namespace(**{**vars(a), "model_download": download}))
    if getattr(a, "text_index", None):
        f += ["--text-index", a.text_index]
    if semantic_choice:
        f += ["--semantic", semantic_choice]
        if pull and semantic_choice != "none":
            f.append("--ollama-pull")
    if a.dev:
        f.append("--dev")
    for k in a.dev_trust_key:
        f += ["--dev-trust-key", k]
    if a.dev_allow_unsigned:
        f.append("--dev-allow-unsigned")
    f.append("--non-interactive")
    return f


# State file ------------------------------------------------------------------------------


def read_state(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return (
        data if isinstance(data, dict) and data.get("schema") == STATE_SCHEMA else None
    )


def save_state(path, state):
    path = Path(path)
    state["updated"] = now()
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    winfs.replace(tmp, path)


def plan_id(choices):
    data = {k: v for k, v in asdict(choices).items() if k != "defaults"}
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:16]


# Execution -------------------------------------------------------------------------------


def trust_from(a):
    from tools import packages

    try:
        return packages.Trust.from_config(a.dev, a.dev_trust_key, a.dev_allow_unsigned)
    except packages.PackageError as e:
        param = "--dev" if "need --dev" in str(e) else "--dev-trust-key"
        raise sp.ChoiceError(param, str(e)) from e


RESULT = {"install": "installed", "update": "updated", "repair": "repaired"}


def execute(target, plan, choices, trust, python=None):
    """Run the plan's steps. Returns (execution report, exit name)."""
    from tools import packages, pipeline

    target = Path(target)
    runnable = {
        s["id"] for s in plan["steps"] if s["status"] == "planned" and s.get("package")
    }
    state_path = target / STATE_FILE
    state, resumed = None, None
    marker = target / "releases" / "ACTIVE"
    before = pipeline.active(marker) if marker.is_file() else None
    if runnable:  # nothing is written when nothing can be installed
        target.mkdir(parents=True, exist_ok=True)
        previous = read_state(state_path)
        pid = plan_id(choices)
        if previous and previous.get("plan_id") == pid and previous["status"] != "done":
            state = previous
            resumed = {
                "previous_status": previous["status"],
                "started": previous.get("started"),
                "half_done": [
                    k
                    for k, v in previous["steps"].items()
                    if v["status"] in ("running", "interrupted", "failed")
                ],
                "done_earlier": [
                    k for k, v in previous["steps"].items() if v["status"] == "done"
                ],
            }
        else:
            state = {
                "schema": STATE_SCHEMA,
                "plan_id": pid,
                "choices": asdict(choices),
                "started": now(),
                "runs": 0,
                "steps": {},
            }
        state["status"] = "running"
        state["runs"] = state.get("runs", 0) + 1
        save_state(state_path, state)
    steps, exit_name, stop = [], "ok", False
    done_by_component, mcp_written, model_out = {}, None, None
    semantic_out = semantic_report = None
    total = len(runnable)
    with (
        pipeline.network_policy() as attempts,
        contextlib.redirect_stdout(sys.stderr),
    ):
        try:
            for step in plan["steps"]:
                out = {"id": step["id"], "component": step.get("component")}
                steps.append(out)
                if stop:
                    out["status"] = "not_run"
                    continue
                if step["id"] in runnable:
                    rec = state["steps"].setdefault(step["id"], {})
                    redo = rec.get("status") in ("running", "interrupted", "failed")
                    rec.update(status="running", package=step["package"], started=now())
                    rec.pop("error", None)
                    save_state(state_path, state)
                    n = len([x for x in steps if x["id"] in runnable])
                    log(
                        f"Etap {n}/{total}: instaluję {STAGE.get(step['component'], step['component'])}"
                        f" ({Path(step['package']).name})"
                    )
                    try:
                        with heartbeat(STAGE.get(step["component"], "instalacja"), log):
                            report = packages.install(
                                step["package"],
                                target,
                                trust,
                                log=log,
                                expect=step.get("expect"),
                            )
                    except KeyboardInterrupt:
                        rec["status"] = "interrupted"
                        out.update(status="interrupted", redone=redo)
                        exit_name, stop = "interrupted", True
                        continue
                    except packages.Refused as e:
                        rec.update(status="failed", error=str(e))
                        out.update(status="failed", error=str(e), refused=True)
                        exit_name, stop = "integrity", True
                        continue
                    except (
                        packages.PackageError,
                        pipeline.PipelineError,
                        OSError,
                        sqlite3.Error,
                        ValueError,
                    ) as e:
                        rec.update(status="failed", error=str(e))
                        out.update(status="failed", error=str(e))
                        exit_name, stop = "error", True
                        continue
                    finally:
                        save_state(state_path, state)
                    summary = {
                        k: report.get(k)
                        for k in (
                            "version",
                            "stored",
                            "written_files",
                            "linked_files",
                            "activated",
                            "changed",
                            "warnings",
                            "dropped",
                        )
                    }
                    summary["signature"] = (report.get("signature") or {}).get("status")
                    rec.update(status="done", finished=now(), result=summary)
                    save_state(state_path, state)
                    out.update(
                        status="done", package=step["package"], redone=redo, **summary
                    )
                    done_by_component[step["component"]] = step["id"].split("_")[0]
                elif step["id"] == "verify":
                    out["status"] = "pending"  # after the loop
                elif step["id"] == "configure_mcp":
                    mcp_written = configure_mcp(out, step, choices, python, marker)
                elif step.get("model_source") and step["status"] == "planned":
                    out["status"] = "pending"  # S08: after the packages, see below
                    model_out = out
                elif step["id"].startswith("semantic_") and step["status"] in (
                    "planned",
                    "keep",
                ):
                    out["status"] = "pending"  # B05: after the packages, see below
                    semantic_out = out
                elif step["status"] in (
                    "source_not_published",
                    "not_implemented",
                    "unavailable",  # N08: judgment sources without an adapter
                    "needs_consent",  # S08: the model needs --model-download
                    "offline",
                ):
                    out.update(
                        status="skipped" if step.get("optional") else "unavailable",
                        reason=step["reason"],
                    )
                else:
                    out.update(
                        status="manual",
                        command=step.get("command"),
                        reason="Instalator nie uruchamia uv ani sieci. Wykonaj to "
                        "polecenie sam (N07).",
                    )
        except KeyboardInterrupt:
            exit_name, stop = "interrupted", True
        verify_report = None
        vstep = next(x for x in steps if x["id"] == "verify")
        if stop:
            vstep["status"] = "not_run"
        elif pipeline.active(marker) is not None:
            verify_report = verify(target, hashes=False, in_setup=True)
            ok = verify_report["state"] in ("ok", "not_package_release")
            vstep.update(
                status="done" if ok else "failed", state=verify_report["state"]
            )
            if not ok:
                exit_name = "integrity"
        else:
            vstep.update(status="not_run", reason="Nic nie jest zainstalowane.")
    model_report = None
    if model_out is not None:
        if stop:
            model_out["status"] = "not_run"
        else:
            step = next(x for x in plan["steps"] if x["id"] == model_out["id"])
            model_report, exit_name = model_step(target, step, model_out, exit_name)
    emb_check = embeddings_check(target, plan, marker) if not stop else None
    warnings = []
    if semantic_out is not None:
        if stop:
            semantic_out["status"] = "not_run"
        else:
            step = next(x for x in plan["steps"] if x["id"] == semantic_out["id"])
            semantic_report, exit_name = semantic_step(
                target, step, semantic_out, exit_name, choices, warnings
            )
    if emb_check and emb_check["state"] == "failed":
        warnings.append(
            sp._issue(
                "embeddings_check_failed",
                "Wektory nie zgadzają się z modelem lub tekstem jednostek: "
                + "; ".join(emb_check["problems"])[:600],
                "Wyszukiwanie z --embeddings auto wróci do FTS5. Zainstaluj wektory "
                "zbudowane dla tego wydania i modelu (VECTORS.md).",
            )
        )
        if exit_name == "ok":
            exit_name = "partial"
    for x in steps:
        if x["status"] == "skipped" and x.get("component") == "model":
            step = next(s for s in plan["steps"] if s["id"] == x["id"])
            warnings.append(sp.model_warning(step))
        elif x["status"] == "skipped":
            warnings.append(
                sp._issue(
                    f"optional_{x['component']}_skipped",
                    f"Opcjonalny komponent {x['component']} nie został zainstalowany: "
                    + x["reason"],
                    "Bez niego działa wyszukiwanie tekstowe (FTS5).",
                )
            )
        elif x.get("component") == "model" and x["status"] in ("failed", "manual"):
            warnings.append(
                sp._issue(
                    "model_not_installed",
                    "Model nie został zainstalowany: "
                    + x.get("error", x.get("reason", "")),
                    "Pozostałe komponenty i FTS5 działają. To samo polecenie wznowi "
                    "pobieranie.",
                )
            )
    for w in warnings:
        log(f"UWAGA [{w['code']}]: {w['message']}")
    if exit_name == "ok" and any(
        x["status"] in ("unavailable", "manual", "failed") for x in steps
    ):
        exit_name = "partial"
    if state is not None:
        state["status"] = {
            "ok": "done",
            "partial": "done",
            "interrupted": "interrupted",
        }.get(exit_name, "failed")
        state["finished"] = now()
        save_state(state_path, state)
    after = pipeline.active(marker) if marker.is_file() else None
    components = {}
    for c in plan["components"]:
        cid = c["id"]
        if not c["selected"]:
            components[cid] = "left" if c["action"] == "leave" else "not_selected"
        elif c["action"] == "keep":
            components[cid] = "kept"
        elif cid in done_by_component:
            components[cid] = RESULT[done_by_component[cid]]
        elif semantic_out is not None and cid == semantic_out.get("component"):
            components[cid] = {
                "done": RESULT.get(c["action"], "kept"),
                "keep": "kept",
            }.get(semantic_out["status"], semantic_out["status"])
        elif cid == "model" and model_report is not None:
            components[cid] = RESULT.get(c["action"], "installed")
        elif cid in plan["unavailable"]:
            components[cid] = "unavailable"
        elif cid in plan.get("optional_missing", ()):
            components[cid] = "skipped"
        else:
            components[cid] = "not_done"
    return {
        "state_file": str(state_path)
        if state is not None or state_path.is_file()
        else None,
        "resumed": resumed,
        "steps": steps,
        "components": components,
        "active_release_before": str(before) if before else None,
        "active_release": str(after) if after else None,
        "verify": verify_report,
        "mcp": {
            **sp.mcp_preview(
                choices.mcp, python, target, choices.mcp_config, choices.mcp_write
            ),
            **({"write": mcp_written} if mcp_written else {}),
        },
        "network": {
            "allowed": False,
            "attempts": list(attempts),
            "model_download": bool(model_report and model_report.get("network")),
            "semantic_download_bytes": (semantic_report or {}).get(
                "transferred_bytes", 0
            ),
        },
        "model": model_report,
        "semantic": semantic_report,
        "embeddings_check": emb_check,
        "warnings": warnings,
        "note": "Zainstalowane z lokalnych paczek"
        + (
            ", model pobrany od producenta po zgodzie (--model-download)"
            if model_report and model_report.get("network")
            else ""
        )
        + ". Nic nie zostało usunięte. Poprzednie wydanie zostaje na dysku "
        "(package rollback).",
    }, exit_name


def model_step(target, step, out, exit_name):
    """Install the optional model (S08). Returns (report, exit name)."""
    from tools import model_fetch, pipeline

    local = step["model_source"] == "local_dir"
    log(
        f"Model {step['model']} @ {step['revision']}: "
        + (
            f"weryfikacja katalogu {step['model_dir']}"
            if local
            else f"pobieranie z {step['url']} ({step['transfer_bytes']} B)"
        )
    )
    policy = pipeline.network_policy() if local else contextlib.nullcontext()
    try:
        with policy, contextlib.redirect_stdout(sys.stderr):
            report = model_fetch.install(
                target,
                model_dir=step.get("model_dir"),
                python=step.get("model_python"),
                log=log,
            )
    except KeyboardInterrupt:
        out.update(
            status="interrupted",
            reason="Pobrane części zostają w models/.mmlw-download; to samo polecenie "
            "wznowi pobieranie.",
        )
        return None, "interrupted"
    except model_fetch.ModelRefused as e:
        out.update(status="refused", error=str(e))
        return None, "integrity" if exit_name in ("ok", "partial") else exit_name
    except model_fetch.NeedsExport as e:
        out.update(status="manual", reason=str(e), command=e.command)
        return None, exit_name
    except (model_fetch.ModelError, OSError) as e:
        out.update(status="failed", error=str(e))
        return None, exit_name
    out.update(status="done", path=report["path"], checks=report.get("checks"))
    return report, exit_name


def semantic_step(target, step, out, exit_name, choices, warnings):
    """B04/B05: install or switch the Qwen set, store the choice, check the model in the
    local Ollama (pull only with --ollama-pull). Returns (report, exit name)."""
    from tools import pipeline, semantic
    from tools import release_dist as rd

    if step["id"] == "semantic_off":
        semantic.write_config(target, semantic={"choice": "none", "set": None})
        out.update(status="done", choice="none")
        return {"choice": "none"}, exit_name
    marker = Path(target) / "releases" / "ACTIVE"
    release = pipeline.active(marker) if marker.is_file() else None
    name = step["semantic_set"]
    report = {"choice": choices.semantic, "set": name}
    if release is None:
        out.update(status="failed", error="Brak aktywnego wydania z aktami.")
        return report, "partial" if exit_name == "ok" else exit_name
    try:
        if step["status"] == "planned":
            src = step["source"]
            log(
                f"Indeks semantyczny {name}: "
                + (
                    "pobieranie części"
                    if src["kind"] == "remote"
                    else "składanie z katalogu wydania"
                )
            )
            policy = (
                pipeline.network_policy()
                if src["kind"] == "local"
                else contextlib.nullcontext()  # download_file allows GitHub hosts only
            )
            with policy:
                report["install"] = semantic.install(
                    target,
                    step["entry"],
                    src,
                    semantic.units_sha_of(release),
                    root=release,
                    log=log,
                )
            report["transferred_bytes"] = report["install"]["transferred_bytes"]
        else:
            folder = semantic.active_folder(target, name)
            report["install"] = {"status": "present", "folder": str(folder)}
        rec = semantic.installed_entry(semantic.active_folder(target, name))
        model = rec["entry"]["model"]
    except KeyboardInterrupt:
        out.update(
            status="interrupted",
            reason="Pobrane części zostają; to samo polecenie wznowi pracę.",
        )
        return report, "interrupted"
    except (semantic.SemanticRefused, rd.ReleaseRefused) as e:
        out.update(status="failed", error=str(e), refused=True)
        return report, "integrity" if exit_name in ("ok", "partial") else exit_name
    except rd.ReleaseError as e:
        out.update(status="failed", error=str(e), code=e.code)
        return report, {"interrupted": "interrupted"}.get(e.exit_name, "partial")
    except (semantic.SemanticError, pipeline.PipelineError, OSError, ValueError) as e:
        out.update(status="failed", error=str(e))
        return report, "partial" if exit_name == "ok" else exit_name
    semantic.write_config(target, semantic={"choice": choices.semantic, "set": name})
    state = semantic.model_state(model)
    if state["state"] == "missing" and choices.ollama_pull:
        log(
            f"Pobieranie modelu {model['name']} przez lokalne Ollama ({state['server']})"
        )
        try:
            state = semantic.pull(model, log=log)
        except semantic.SemanticError as e:
            state = {**state, "state": "pull_failed", "message": str(e)}
    report["model"] = state
    out.update(status="done", model_state=state["state"])
    if state["state"] != "ok":
        warnings.append(
            sp._issue(
                "semantic_model_not_ready",
                "Indeks semantyczny jest zainstalowany, ale model nie jest gotowy: "
                + state.get("message", semantic.model_message(state)),
                "Do tego czasu wyszukiwanie hybrydowe działa na samym tekście (FTS5). "
                + (
                    "Za zgodą: lexscope setup --target … --semantic small --ollama-pull."
                    if state["state"] == "missing"
                    else ""
                ),
            )
        )
        if choices.require_embeddings and exit_name == "ok":
            exit_name = "partial"
    return report, exit_name


def embeddings_check(target, plan, marker):
    """Vectors of the active release against the model manifest and the model (S08)."""
    from tools import model_fetch, pipeline, verify_model

    chosen = {c["id"] for c in plan["components"] if c["selected"]}
    if not chosen & {"model", "vectors"}:
        return None
    release = pipeline.active(marker) if marker.is_file() else None
    if release is None or not (release / "vectors").is_dir():
        return {"state": "skipped", "reason": "Aktywne wydanie nie ma wektorów."}
    model = next(
        (
            p
            for p in (release / "model", Path(target) / model_fetch.MODEL_DIR)
            if (p / "tokenizer.json").is_file()
        ),
        None,
    )
    manifest = (
        verify_model.manifest_for(model) if model else model_fetch.pinned_manifest()
    )
    with pipeline.network_policy():
        try:
            problems = model_fetch.vectors_check(release, manifest, model)
        except (OSError, ValueError, KeyError, sqlite3.Error) as e:
            problems = [str(e)]
    return {
        "state": "ok" if not problems else "failed",
        "release": str(release),
        "model": str(model) if model else None,
        "checked": "tożsamość przestrzeni (model, rewizja, wagi, tokenizer), format, "
        "wymiar, SHA-256 bloków i kluczy, związanie z units.sqlite"
        + (", model" if model else ", bez modelu"),
        "problems": problems,
    }


def configure_mcp(out, step, choices, python, marker):
    """The configure_mcp step: a preview, or with --mcp-write a safe merge into the
    client config (tools/mcp_config.py). A refused config is a manual step (exit 4)."""
    from tools import mcp_config, pipeline

    if not choices.mcp_write:
        out.update(status="preview", reason=step["reason"])
        return None
    release = pipeline.active(marker) if marker.is_file() else None
    if release is None:
        out.update(
            status="manual",
            reason="Brak aktywnego wydania, więc wpis MCP nie został zapisany.",
        )
        return None
    # B06: the entry names the installation; the server reads ACTIVE at every start
    entry = mcp_config.server_entry(python, target=marker.parent.parent)
    try:
        _data, text = mcp_config._read(mcp_config._target(choices.mcp_config))
        name, _note, _others = mcp_config.choose_name(choices.mcp, text)
        written = mcp_config.write(choices.mcp, entry, choices.mcp_config, name)
    except mcp_config.ConfigRefused as e:
        out.update(
            status="manual",
            code=e.code,
            config=choices.mcp_config,
            reason=f"{e} Dodaj wpis ręcznie (execution.mcp.preview).",
        )
        return {"status": "refused", "code": e.code, "message": str(e)}
    except OSError as e:
        out.update(status="manual", config=choices.mcp_config, reason=str(e))
        return {"status": "failed", "message": str(e)}
    out.update(status="done", config=written["written_path"], write=written)
    return written


# Verify and repair -----------------------------------------------------------------------


def _file_problem(path, f, hashes):
    from tools import packages

    if not path.is_file():
        return "brak pliku"
    size = path.stat().st_size
    if size != f["size"]:
        return f"rozmiar {size} B zamiast {f['size']} B"
    if hashes and packages.sha_file(path) != f["sha256"]:
        return "inna suma SHA-256 niż w manifeście"
    return None


def check_version(folder, hashes=True):
    """Problems of one stored package version (its payload against its manifest)."""
    from tools import packages

    folder = Path(folder)
    try:
        data = (folder / packages.MANIFEST).read_bytes()
        manifest = json.loads(data)
        files = manifest["files"]
    except (OSError, ValueError, KeyError) as e:
        return None, [f"manifest: {e}"]
    problems = []
    for f in files:
        p = _file_problem(folder / packages.PAYLOAD / f["path"], f, hashes)
        if p:
            problems.append(f"magazyn {f['path']}: {p}")
    return hashlib.sha256(data).hexdigest(), problems


def check_component(target, release, entry, hashes, tables):
    from tools import packages

    folder = Path(target) / entry["dir"]
    sha, store = check_version(folder, hashes)
    info = {
        "version": entry.get("version"),
        "manifest_sha256": entry.get("manifest_sha256"),
        "dir": str(folder),
    }
    if sha is None:
        return {
            **info,
            "state": "damaged",
            "store_damaged": True,
            "release_damaged": True,
            "problems": store,
        }
    if sha != entry.get("manifest_sha256"):
        store.append("manifest w magazynie różni się od zapisanego w zestawie")
    manifest = json.loads((folder / packages.MANIFEST).read_bytes())
    rel = []
    for f in manifest["files"]:
        stored = folder / packages.PAYLOAD / f["path"]
        path = Path(release) / f["path"]
        if not path.is_file():
            rel.append(f"wydanie {f['path']}: brak pliku")
        elif stored.is_file() and os.path.samefile(stored, path):
            continue  # one inode: its problem is reported for the store
        else:
            p = _file_problem(path, f, hashes)
            if p:
                rel.append(f"wydanie {f['path']}: {p}")
    if hashes and not store and not rel:
        for f in manifest["files"]:
            if f["path"].endswith(".sqlite"):
                rel += packages.check_sqlite(
                    Path(release) / f["path"], tables.get(Path(f["path"]).name, ())
                )
    return {
        **info,
        "state": "damaged" if store or rel else "ok",
        "files": len(manifest["files"]),
        "store_damaged": bool(store),
        "release_damaged": bool(rel),
        "problems": (store + rel)[:50],
    }


def verify(target, hashes=True, in_setup=False):
    """The active package set against its manifests. Reads only. in_setup: called by
    setup's own verify step, whose state file still says running."""
    from tools import packages, pipeline

    target = Path(target).absolute()
    marker = target / "releases" / "ACTIVE"
    active = pipeline.active(marker)
    out = {
        "target": str(target),
        "active_release": str(active) if active else None,
        "hashes": hashes,
        "components": {},
        "warnings": [],
    }
    st = read_state(target / STATE_FILE)
    if not in_setup and st and st.get("status") in ("running", "interrupted", "failed"):
        out["warnings"].append(
            sp._issue(
                "setup_unfinished",
                f"Ostatnia instalacja ma stan {st['status']}.",
                "Uruchom ponownie to samo polecenie setup: wznowi pracę.",
            )
        )
    if active is None:
        return {**out, "state": "not_installed", "ok": False}
    if not active.is_dir():
        return {
            **out,
            "state": "release_missing",
            "ok": False,
            "hint": "Aktywne wydanie zniknęło z dysku: lexscope package rollback.",
        }
    try:
        composed = packages.composition(active)
    except (OSError, ValueError, KeyError) as e:
        return {**out, "state": "damaged", "ok": False, "problems": [str(e)]}
    if not composed:
        return {
            **out,
            "state": "not_package_release",
            "ok": False,
            "hint": "Wydanie z release build, nie z paczek: lexscope release verify.",
        }
    tables = packages.catalogue_tables()
    for cid, entry in composed.items():
        out["components"][cid] = check_component(target, active, entry, hashes, tables)
    bad = any(c["state"] != "ok" for c in out["components"].values())
    out["semantic"] = semantic_verify(target, active, hashes)
    bad = bad or out["semantic"]["state"] == "damaged"
    return {**out, "state": "damaged" if bad else "ok", "ok": not bad}


def semantic_verify(target, release, hashes):
    """B04: the active Qwen set(s): sizes, with hashes every file against the release
    manifest and the damaged parts (repair re-fetches only those)."""
    from tools import semantic

    st = semantic.status(target, release, hashes=hashes)
    sets = {n: i for n, i in st["sets"].items() if i["state"] != "not_installed"}
    damaged = [n for n, i in sets.items() if i["state"] == "damaged"]
    return {
        "choice": st["choice"],
        "sets": sets,
        "state": "damaged" if damaged else "ok",
        "hint": "lexscope setup --repair --target … --package-dir KATALOG_WYDANIA albo "
        "lexscope setup --repair --target … --release-tag TAG --release-download "
        "(pobiera tylko uszkodzone części)"
        if damaged
        else None,
    }


def semantic_repair(target, rel, before):
    """Damaged Qwen sets from a local release folder: good byte ranges are reused, only
    the damaged parts are read again; the damaged folder stays, a new one is activated."""
    from tools import pipeline, semantic
    from tools import release_dist as rd

    out = {}
    for name, info in (before.get("semantic") or {}).get("sets", {}).items():
        if info["state"] != "damaged":
            continue
        entry = ((rel or {}).get("manifest") or {}).get("semantic", {}).get(name)
        if entry is None:
            out[name] = {
                "action": "unavailable",
                "reason": "Brak katalogu wydania z tym indeksem (--package-dir).",
                "damaged_parts": info.get("damaged_parts"),
            }
            continue
        remote = rel["origin"] == "github_release"
        source = {"kind": "remote", "tag": rel["tag"]} if remote else None
        source = source or {"kind": "local", "dir": rel["dir"]}
        try:
            policy = contextlib.nullcontext() if remote else pipeline.network_policy()
            with policy, contextlib.redirect_stdout(sys.stderr):
                report = semantic.install(
                    target,
                    entry,
                    source,
                    semantic.units_sha_of(Path(before["active_release"])),
                    root=Path(before["active_release"]),
                    log=log,
                    repair=True,
                )
        except (semantic.SemanticError, rd.ReleaseError, rd.ReleaseRefused) as e:
            out[name] = {"action": "unavailable", "reason": str(e)}
            continue
        out[name] = {
            "action": "reinstall",
            "transferred_bytes": report.get("transferred_bytes"),
            "damaged_parts": info.get("damaged_parts"),
            "reused_parts": report.get("reused_parts"),
            "folder": report.get("folder"),
        }
    return out


def recompose(target, when):
    """A fresh composed release from the store beside the damaged one; ACTIVE switches
    atomically and the damaged release is kept under a new name."""
    from tools import packages, pipeline

    target = Path(target)
    store = packages.store_dir(target)
    marker = target / "releases" / "ACTIVE"
    with (
        pipeline.Lock(store / ".lock", f"Package store {store}"),
        pipeline.Lock(
            marker.parent / f".{marker.name}.lock", f"Active marker {marker}"
        ),
    ):
        current = pipeline.active(marker)
        chosen = packages.composition(current)
        base = current.name.split(".repair-")[0].split(".damaged-")[0]
        new, _ = packages.compose(target, chosen, name=f"{base}.repair-{when}")
        try:
            packages._open_check(new)
        except packages.Refused:
            shutil.rmtree(new)
            raise
        kept = current.with_name(f"{base}.damaged-{when}")
        pipeline.write_marker(marker, new, "setup-repair", kept)
        winfs.replace(current, kept)
    return {"active": str(new), "previous_kept": str(kept)}


def repair(target, given, trust, before):
    """Re-install damaged components from the given packages (same manifest only).

    Damaged store versions are moved to packages/.previous/, the damaged release is
    renamed, never deleted. Returns (actions, recompose report)."""
    from tools import packages, pipeline

    target = Path(target)
    when = stamp()
    actions = {}
    for cid, c in before["components"].items():
        if c["state"] == "ok":
            continue
        if not c["store_damaged"]:
            actions[cid] = {"action": "relink"}
            continue
        d = given.get(cid)
        if d is None:
            actions[cid] = {
                "action": "unavailable",
                "reason": "Brak lokalnej paczki tego komponentu (--package, --package-dir).",
            }
        elif d["manifest_sha256"] != c["manifest_sha256"]:
            actions[cid] = {
                "action": "unavailable",
                "reason": f"Paczka {d['path']} ({d['version']}) to inna wersja niż "
                f"zainstalowana {c['version']}. Naprawa wymaga tej samej paczki; "
                "aktualizację robi zwykłe setup.",
            }
        else:
            actions[cid] = {"action": "reinstall", "package": d["path"]}
    store = packages.store_dir(target)
    todo = [cid for cid, x in actions.items() if x["action"] == "reinstall"]
    with pipeline.Lock(store / ".lock", f"Package store {store}"):
        for cid in todo:
            moved = []
            for key, rec in packages.installed_versions(target, cid).items():
                _sha, problems = check_version(rec["dir"], hashes=True)
                if problems:  # never reused for linking, kept for inspection
                    dest = store / ".previous" / cid / f"{key}-{when}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    winfs.replace(rec["dir"], dest)
                    moved.append(str(dest))
            actions[cid]["moved_aside"] = moved
    for cid in todo:
        log(f"naprawa {cid}: ponowna instalacja z {actions[cid]['package']}")
        report = packages.install(actions[cid]["package"], target, trust, log=log)
        actions[cid].update(
            stored=report.get("stored"), written_files=report.get("written_files")
        )
    composed = None
    if any(x["action"] in ("reinstall", "relink") for x in actions.values()):
        try:
            composed = {**recompose(target, when), "switched": True}
        except packages.Refused as e:
            if not any(x["action"] == "unavailable" for x in actions.values()):
                raise
            # e.g. damaged acts without a package: a fresh composition would not open
            # either, so the active release stays as it is
            composed = {"switched": False, "error": str(e)}
    return actions, composed


# Entry point -----------------------------------------------------------------------------


def main(a, probes=None, ask=None, say=None, tty=None):
    """setup without --dry-run: install, --verify or --repair. Returns the exit code."""
    from tools import packages, pipeline

    as_json = a.json
    mode = "verify" if a.verify else "repair" if a.repair else "install"
    if tty is None:
        tty = _isatty(sys.stdin) and _isatty(sys.stdout)
    interactive = bool(tty) and not a.non_interactive and not as_json
    interactive = interactive and mode != "verify"
    ctx = contextlib.nullcontext() if interactive else automation()
    with ctx:
        try:
            return _run(a, mode, interactive, probes, ask or input, say or print)
        except sp.ChoiceError as e:
            err = {"code": "usage", "parameter": e.parameter, "message": str(e)}
            return sp.emit(sp.envelope("setup", "usage", mode=mode, error=err), as_json)
        except Cancelled as e:
            err = {"code": "cancelled", "message": f"{e} Nic nie zmieniono."}
            return sp.emit(
                sp.envelope("setup", "cancelled", mode=mode, error=err), as_json
            )
        except KeyboardInterrupt:
            err = {
                "code": "interrupted",
                "message": "Przerwano. To samo polecenie wznowi pracę.",
            }
            return sp.emit(
                sp.envelope("setup", "interrupted", mode=mode, error=err), as_json
            )
        except (
            sp.SetupError,
            packages.PackageError,
            pipeline.PipelineError,
            OSError,
            ValueError,
            sqlite3.Error,
        ) as e:
            name, err = sp.package_error(e)
            return sp.emit(sp.envelope("setup", name, mode=mode, error=err), as_json)


def _require(a, mode):
    if a.target is None:
        raise sp.ChoiceError(
            "--target",
            "Podaj katalog danych --target (wymagany do instalacji, verify i repair).",
        )
    if mode == "install" and a.profile is None and _installed_profile(a):
        return
    if mode == "install" and a.profile is None:
        raise sp.ChoiceError(
            "--profile",
            "Podaj --profile basic|extended|research|manual (instalacja nie zgaduje).",
        )


def _installed_profile(a):
    """B05: setup --semantic (or --text-index) on an existing installation keeps the
    installed components: profile manual with the active composition."""
    from tools import packages, pipeline

    if not (getattr(a, "semantic", None) or getattr(a, "text_index", None)):
        return False
    active = pipeline.active(Path(a.target).absolute() / "releases" / "ACTIVE")
    comps = [
        c
        for c in packages.composition(active)
        if c in sp.COMPONENT_IDS and c not in ("model", "vectors")
    ]
    if not comps:
        return False
    a.profile, a.component = "manual", comps
    return True


def _run(a, mode, interactive, probes, ask, say):
    as_json = a.json
    if mode == "install" and interactive and (a.profile is None or a.target is None):
        a = parse_setup(wizard(a, ask, say), a)  # with --target and --profile: no
        # questions, the plan and one consent (B06, simple text mode)
    _require(a, mode)
    target = Path(a.target).absolute()
    if mode == "verify":
        with contextlib.redirect_stdout(sys.stderr):
            report = verify(target, hashes=True)
        name = {
            "ok": "ok",
            "not_installed": "blocked",
            "not_package_release": "blocked",
        }
        exit_name = name.get(report["state"], "integrity")
        return sp.emit(
            sp.envelope("setup", exit_name, mode="verify", verify=report), as_json
        )
    trust = trust_from(a)
    if mode == "repair":
        return _repair(a, target, trust, interactive, ask, say)
    if a.release_download and not a.release_tag:
        raise sp.ChoiceError(
            "--release-download", "--release-download wymaga --release-tag"
        )
    rel = sp.resolve_release(a, target, trust)  # --release-tag: manifest and signature
    chosen, ignored = sp.resolve_packages(a.package, a.package_dir)
    catalogue = sp.load_catalogue(packages=chosen, release=rel)
    choices = sp.choices_from_args(a, target, chosen)
    sp.validate(choices, catalogue)
    inst = sp.inspect_installation(target, catalogue, None, getattr(a, "model", None))
    env = sp.detect_environment(target, probes)
    plan = sp.build_plan(env, inst, choices, catalogue)
    body = {
        "mode": "install",
        "dry_run": False,
        "interactive": interactive,
        "equivalent_command": command_of(a),
        "environment": env,
        "installation": {
            k: inst[k]
            for k in ("target", "active_release", "release", "release_source")
        },
        "plan": plan,
        "packages_ignored": ignored,
    }
    for w in (rel or {}).get("warnings", ()):
        log(f"UWAGA [{w['code']}]: {w['message']} {w['hint']}")
    if not plan["ok"]:
        return sp.emit(sp.envelope("setup", "blocked", **body), as_json)
    fetch = [s for s in plan["steps"] if s["status"] == "planned" and s.get("download")]
    size = sum(s["download"]["bytes"] for s in fetch)
    if interactive:
        say(sp.render(sp.envelope("setup", "ok", **body)))
        question = (
            f"Pobrać {len(fetch)} plików ({sp.human(size)}) z GitHub Releases i "
            "wykonać ten plan? [t/N]: "
            if fetch
            else "Wykonać ten plan? [t/N]: "
        )
        if not _ask(ask, say, question, _yes(False)):
            raise Cancelled("Nie potwierdzono planu.")
    else:
        if fetch and not a.release_download:
            err = {
                "code": "download_consent",
                "parameter": "--release-download",
                "message": f"Plan wymaga pobrania {len(fetch)} plików ({size} B) z "
                "GitHub Releases. Nic nie pobrano. Dodaj --release-download, żeby "
                "wyrazić zgodę.",
            }
            return sp.emit(sp.envelope("setup", "blocked", **body, error=err), as_json)
        log("lexscope setup: " + body["equivalent_command"])
    if rel is not None:
        from tools import release_dist

        components = [s["component"] for s in plan["steps"] if s.get("expect")]
        if fetch:  # size cap and SHA-256 of every file before it is kept
            body["download"] = release_dist.download(rel, components, log)
        else:  # a local release folder: SHA-256 of every file before it is used
            release_dist.check_files(rel, components, hashes=True)
        # every package signature before the first activation: all or nothing
        release_dist.check_packages(rel, components, trust)
    log("Etap: sprawdzam i instaluję pobrane pliki")
    execution, exit_name = execute(
        target, plan, choices, trust, env["python"].get("executable")
    )
    # only a target composed by setup (its state file); setup that does nothing on a
    # development release writes nothing
    served = (target / STATE_FILE).is_file() and any(
        x in ("installed", "updated", "repaired", "kept")
        for x in execution.get("components", {}).values()
    )
    if exit_name in ("ok", "partial") and served:  # U07: code version of the target
        from tools import update

        with contextlib.suppress(OSError):
            execution["program"] = update.record(target, "setup")
    if (
        interactive
        and exit_name in ("ok", "partial")
        and choices.mcp not in ("none", None)
        and not choices.mcp_write
        and choices.mcp_config
    ):
        # B06: writing the client's settings is a separate consent, after the install
        written = ask_mcp_write(
            ask, say, choices, target, env["python"].get("executable")
        )
        if written is not None:
            execution["mcp"]["write"] = written
    log(
        "Gotowe."
        if exit_name == "ok"
        else f"Zakończono z kodem {sp.EXIT[exit_name]} ({exit_name})."
    )
    return sp.emit(
        sp.envelope("setup", exit_name, **body, execution=execution), as_json
    )


def ask_mcp_write(ask, say, choices, target, python):
    """One question, then a safe merge (backup, no duplicate); None when declined."""
    from tools import mcp_config

    app = mcp_config.APP_NAMES.get(choices.mcp, choices.mcp)
    entry = mcp_config.server_entry(python, target=target)
    say(mcp_config.snippet(choices.mcp, entry))
    question = (
        f"Dodać LexScope do {app}, żeby można było pytać o przepisy w rozmowie? "
        f"Zmienię plik {choices.mcp_config}, zachowam inne ustawienia i zrobię kopię. "
        "[t/N]: "
    )
    if not _ask(ask, say, question, _yes(False)):
        say("Nie zmieniono ustawień aplikacji.")
        return None
    try:
        _data, text = mcp_config._read(mcp_config._target(choices.mcp_config))
        name, _note, _others = mcp_config.choose_name(choices.mcp, text)
        written = mcp_config.write(choices.mcp, entry, choices.mcp_config, name)
    except (mcp_config.ConfigRefused, OSError) as e:
        say(f"Nie zapisano: {e}")
        return {
            "status": "refused",
            "code": getattr(e, "code", "error"),
            "message": str(e),
        }
    say(mcp_config.client_app_note(choices.mcp, written)["note"])
    return written


def _repair(a, target, trust, interactive, ask, say):
    from tools import packages, pipeline

    as_json = a.json
    if getattr(a, "release_tag", None) and not getattr(a, "release_download", False):
        raise sp.ChoiceError(
            "--release-download",
            "Naprawa z --release-tag pobiera tylko uszkodzone części indeksu "
            "semantycznego i wymaga zgody --release-download. Paczki naprawia katalog "
            "wydania (--package-dir; pobrane wydanie leży w "
            "<target>/downloads/releases/<tag>).",
        )
    rel = sp.resolve_release(a, target, trust)
    chosen, ignored = sp.resolve_packages(a.package, a.package_dir)
    if rel is not None and rel["origin"] == "local_dir":
        from tools import release_dist

        chosen += list(release_dist.check_files(rel, hashes=True).values())
    given = {}
    for path in chosen:
        d = packages.describe(path)
        given[d["component"]] = d
    body = {
        "mode": "repair",
        "interactive": interactive,
        "equivalent_command": command_of(a),
        "packages_ignored": ignored,
    }
    with pipeline.network_policy(), contextlib.redirect_stdout(sys.stderr):
        before = verify(target, hashes=True)
    if before["state"] in ("not_installed", "not_package_release", "release_missing"):
        return sp.emit(sp.envelope("setup", "blocked", **body, verify=before), as_json)
    if before["ok"] or (
        not any(c["state"] != "ok" for c in before["components"].values())
        and before.get("semantic", {}).get("state") == "ok"
    ):
        return sp.emit(
            sp.envelope("setup", "ok", **body, verify=before, repair={"actions": {}}),
            as_json,
        )
    if interactive:
        say(sp.render(sp.envelope("setup", "ok", **body, verify=before)))
        if not _ask(ask, say, "Naprawić uszkodzone komponenty? [t/N]: ", _yes(False)):
            raise Cancelled("Nie potwierdzono naprawy.")
    with pipeline.network_policy() as attempts, contextlib.redirect_stdout(sys.stderr):
        actions, composed = repair(target, given, trust, before)
    # B04: outside the offline block; a remote source fetches only damaged parts
    actions.update(semantic_repair(target, rel, before))
    with pipeline.network_policy(), contextlib.redirect_stdout(sys.stderr):
        after = verify(target, hashes=True)
    if after["ok"]:
        exit_name = "ok"
    elif any(x["action"] == "unavailable" for x in actions.values()):
        exit_name = "partial"  # a package is missing; the rest waits for it
    else:
        exit_name = "integrity"
    return sp.emit(
        sp.envelope(
            "setup",
            exit_name,
            **body,
            verify=after,
            repair={
                "before": before,
                "actions": actions,
                "release": composed,
                "network": {"allowed": False, "attempts": list(attempts)},
            },
        ),
        as_json,
    )
