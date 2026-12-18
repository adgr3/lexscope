"""P04: one reproducible command from validated editorial batches to a signed public
findings package, its report and an offline proof that a user can read it.

    python -m tools.findings_candidate publish --run RUN --release R --batch NAME [--batch ...]
        --by NAME [--approvals REVIEWED.json] [--out-root DIR] [--version V]
        [--sign-key TEST.pem] [--at YYYY-MM-DD] [--source-checked YYYY-MM-DD]
        [--no-prove]
    python -m tools.findings_candidate probe --release INSTALLED --records RECORDS.jsonl
        [--forbid DIR ...] [--withdrawn ID ...]

publish (nothing under RUN/review is written; the acts release is only read):

1. validates the named batches in memory (tools.findings_editorial.collect) and refuses
   when one fails; batches still being drafted are simply not named; the internal records
   are converted into public ones (rules 3: no status, dates.source_checked = the day of
   this run, when every record was re-checked against the release; --source-checked
   repeats the day of an earlier run whose records a reviewed --approvals list covers:
   the day is part of the approved content);
2. approvals: the reviewed list given with --approvals (records it does not approve are
   left out and reported: that is how a record is withdrawn), otherwise a draft of type
   agent_editorial for every record (never a human review);
3. builds the public findings SQLite against the acts release (tools.public_findings:
   closed schema, links provision <-> finding, every quote checked in the acts);
4. signs a findings package with a TEST key generated for this run (its private part is
   never written to the output; --sign-key takes another dev key, never the production
   one) into OUT = <out-root>/<UTC time>/, a new empty directory;
5. writes OUT/report.json and OUT/REPORT.md (private, never packaged): counts per series,
   class, discovery method, internal status and review type, linked units, ambiguous links, unresolved items, dead-link
   check, date, rules version, acts release digests and scope, licence, limitations;
6. proves the result (unless --no-prove) in a temporary user directory inside OUT that
   is removed afterwards: an acts package of the same release and the findings package
   are installed with the basic profile (lexscope setup, dev trust of the test key, HOME
   pointing at an empty folder), then probe reads every approved record offline; then a
   record is withdrawn (rebuilt without its approval), the update is installed and probe
   checks it is gone everywhere and that no old findings file or index stays active.

probe runs in a child process with an audit hook: any open() under a --forbid directory
(the private review and inventory directories and the upstream result trees) and any
socket connection or name lookup is recorded and fails the probe. It reads every
record through the CLI (lexscope.py finding / findings --query / findings --unit, run
in-process), the web API (Viewer.route, the function behind /api/<action>) and MCP
(build_server, list_findings / get_finding / explore_unit), compares the full text with
the public records, checks that every search excerpt is a verbatim part of a public
field of that record and that every provision link resolves in the installed acts.
"""

import argparse
import asyncio
import contextlib
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tools import findings as F
from tools import findings_editorial as fe
from tools import public_findings as pf

SCHEMA = "lexscope-findings-candidate-1"
ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "lexscope.py"
TEXT_FIELDS = ("title", "claim", "detail", "consequence", "counter_argument", "how_to_verify")  # fmt: skip
FULL_FIELDS = (*TEXT_FIELDS, "alternative_readings", "caveats", "quotes", "sources", "provisions", "acts_checked", "evidence", "dates")  # fmt: skip
LIMITATIONS = (
    "Przegląd każdego rekordu ma typ agent_editorial: redakcja i kontrola przez agenta, bez akceptacji człowieka (chyba że podano listę --approvals z innym typem).",
    "Kandydat obejmuje tylko wskazane partie redakcyjne; pozostałe partie nie były walidowane ani budowane.",
    "Paczka jest podpisana kluczem TESTOWYM wygenerowanym na ten przebieg. Instaluje się tylko z --dev --dev-trust-key; klucza produkcyjnego nie ma.",
    "Powiązania przepisów (links) wskazują fragmenty wydania aktów, do którego plik jest przypięty. Po instalacji innych aktów summary.stale = true i fragmenty mogą być nieaktualne; stały unit_id pozostaje w rekordzie.",
    "Wyszukiwanie: słowa (bez polskich znaków) jako podciągi w publicznych polach tekstowych, wszystkie słowa naraz, kolejność według wag pól; bez odmiany i bez semantyki.",
    "Skaner znaczników to zabezpieczenie dodatkowe, nie gwarancja anonimowości; kontrolą jest redakcja P03.",
    "Sprawdzenie martwych linków obejmuje dozwolone hosty, ELI aktów i jednostki w wydaniu; adresów nie otwierano (bez sieci).",
)


class CandidateError(ValueError):
    """The candidate could not be built; the output directory says how far it got."""


def stamp(now=None):
    return (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")  # fmt: skip


def write_jsonl(path, rows):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")  # fmt: skip


# ------------------------------------------------------------------ keys


def test_key(folder):
    """A fresh Ed25519 TEST key as PEM in folder (a temporary directory)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key = ed25519.Ed25519PrivateKey.generate()
    path = Path(folder) / "TEST-ONLY-ed25519.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    return path


def dev_key(path):
    """(public key hex, key id) of a dev signing key; refuses a configured production key."""
    from tools import packages as pk

    raw = pk.public_bytes(pk.load_private_key(path))
    keys = json.loads((ROOT / "tools/package_keys.json").read_text(encoding="utf-8"))
    for k in keys.get("keys", []):
        if k.get("public_key") and k["public_key"].lower() in (raw.hex(), raw.hex().lower()):  # fmt: skip
            raise CandidateError(f"{Path(path).name} is the {k.get('name')} key: P04 signs with a dev test key only")  # fmt: skip
    return raw.hex(), pk.key_id(raw)


# ------------------------------------------------------------------ checks


def dead_links(records, db, release):
    """Every source URL on an allowed legal host whose ELI is in the release, every act
    of a record in the release and every link row a unit of the acts release."""
    texts = pf.ActTexts(release)
    problems, sources, elis = [], 0, 0
    for rec in records:
        for s in rec["sources"]:
            sources += 1
            if not pf.URL.fullmatch(s["url"]):
                problems.append(f"{rec['id']}: source URL outside the allowed hosts")
            m = pf.URL_ELI.search(s["url"])
            if m:
                elis += 1
                eli = f"{m[1]}/{m[2]}/{int(m[3])}"
                if eli not in texts.titles:
                    problems.append(f"{rec['id']}: ELI link {eli} not in the acts release")  # fmt: skip
        for eli in pf.record_elis(rec):
            if eli not in texts.titles:
                problems.append(f"{rec['id']}: act {eli} not in the acts release")
    with closing(pf._ro(db)) as con:
        links = con.execute("SELECT finding_id, fragment_id FROM links").fetchall()
    frags = sorted({f for _, f in links})
    found = set()
    with closing(pf._ro(Path(release) / "units.sqlite")) as con:
        for i in range(0, len(frags), 500):
            part = frags[i : i + 500]
            found |= {
                r[0]
                for r in con.execute(
                    f"SELECT id FROM units WHERE id IN ({','.join('?' * len(part))})",
                    part,
                )
            }
    for fid, frag in links:
        if frag not in found:
            problems.append(f"{fid}: linked fragment not in the acts release")
    return {
        "sources_checked": sources,
        "eli_links_checked": elis,
        "unit_links_checked": len(links),
        "problems": problems,
    }


def link_report(db):
    """Linked units, ambiguous links and unresolved items of a built public file."""
    with closing(pf._ro(db)) as con:
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT * FROM links ORDER BY finding_id, seq").fetchall()
        ids = [r[0] for r in con.execute("SELECT id FROM findings ORDER BY rowid")]
        unit = dict(con.execute("SELECT id, unit_id FROM findings"))
    by = {}
    for r in rows:
        by.setdefault(r["finding_id"], []).append(dict(r))
    ambiguous, duplicate_direct = [], []
    for fid, rs in by.items():
        cands = [r for r in rs if r["link"] == "candidate"]
        if cands:
            ambiguous.append(
                {
                    "id": fid,
                    "candidates": len(cands),
                    "labels": sorted({f"{r['eli']} {r['label']}" for r in cands}),
                    "main_unit_known": unit.get(fid) is not None,
                }
            )
        for r in rs:
            if r["link"] == "direct" and r["same_label"] > 1:
                duplicate_direct.append(
                    {
                        "id": fid,
                        "unit": f"{r['eli']} {r['label']}",
                        "same_label": r["same_label"],
                        "via": r["via"],
                    }
                )
    return {
        **pf.link_summary([tuple(r) for r in rows]),
        "ambiguous": ambiguous,
        "duplicate_label_direct": duplicate_direct,
        "unlinked": [i for i in ids if i not in by],
        "without_main_unit": [i for i in ids if unit.get(i) is None],
    }


def counts(records, approvals, private=None):
    """Counts of the private report. private ({id: private fields of to_public}) holds
    the internal status, series and discovery method: the public records and the public
    file have none (S03, S04)."""
    private = private or {}

    def c(key):
        return dict(sorted(Counter(r[key] for r in records).items()))

    def p(key):
        return dict(
            sorted(
                Counter(
                    private[r["id"]].get(key) for r in records if r["id"] in private
                ).items()
            )
        )

    return {
        "records": len(records),
        "series": p("series"),
        "editorial_class": c("editorial_class"),
        "discovery_method": p("discovery_method"),
        "status": p("status"),
        "verification_type": c("verification_type"),
        "review_type": dict(
            Counter(approvals[r["id"]]["review"]["type"] for r in records)
        ),
    }


def acts_scope(release):
    release = Path(release)
    sync = {}
    if (release / "sync.json").is_file():
        sync = json.loads((release / "sync.json").read_text(encoding="utf-8"))
    return {
        "name": release.resolve().name,
        "digests": pf.acts_of(release),
        "units_sha256": F.units_sha(release),
        "as_of": sync.get("as_of"),
        "selected": sync.get("selected"),
        "by_kind": sync.get("by_kind"),
    }


# ------------------------------------------------------------------ publish


def publish(run, release, batches, by, out_root=None, approvals=None, version=None,
            sign_key=None, at=None, prove=True, now=None, source_checked=None):  # fmt: skip
    """The whole P04 path into a new directory; returns the report (also on disk)."""
    from tools import packages as pk

    now = now or datetime.now(UTC)
    run = fe.Run(Path(run).resolve())  # absolute: the proof runs children elsewhere
    release = Path(release).resolve()
    if not batches:
        raise CandidateError("name the batches to publish (--batch); none is implied")
    out_root = Path(out_root).resolve() if out_root else run.root / "p04"
    out = out_root / stamp(now)
    out_root.mkdir(parents=True, exist_ok=True)
    out.mkdir()  # a new, empty directory; an existing one is an error
    version = version or f"p04-{stamp(now)}"
    report = {
        "schema": SCHEMA,
        "created": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "failed",
        "rules_version": pf.RULES_VERSION,
        "batches": [],
        "output": out.name,
    }
    try:
        got = fe.collect(run, release, batches)
        report["batches"] = [
            {k: r[k] for k in ("batch", "status", "candidates", "decisions", "records")}
            | {"errors": len(r["errors"]), "warnings": len(r["warnings"])}
            for r in got["reports"]
        ]
        if got["failed"]:
            raise CandidateError(f"batches failed validation: {', '.join(got['failed'])}")  # fmt: skip
        source_checked = source_checked or now.strftime("%Y-%m-%d")
        report["source_checked"] = source_checked
        records, private = fe.to_public(got["records"], source_checked)
        private = {p["id"]: p for p in private}
        build = out / "build"
        all_path = build / "records.all.jsonl"
        write_jsonl(all_path, records)
        if approvals is not None:
            given = pf.load_approvals(approvals)
            source = "given"
            excluded = [r["id"] for r in records if r["id"] not in given]
            records = [r for r in records if r["id"] in given]
            apath = build / "approvals.json"
            shutil.copyfile(approvals, apath)
        else:
            source = "draft agent_editorial"
            excluded = []
            data = pf.draft_approvals(all_path, release, "agent_editorial", by, at or now.strftime("%Y-%m-%d"))  # fmt: skip
            apath = build / "approvals.json"
            write_json(apath, data)
        if not records:
            raise CandidateError("no approved record to publish")
        rpath = build / "records.jsonl"
        write_jsonl(rpath, records)
        all_path.unlink()
        db = out / "findings" / "public-findings.sqlite"
        built = pf.build(rpath, apath, release, db, now=now)
        approved = pf.load_approvals(apath)
        with tempfile.TemporaryDirectory(prefix="lexscope-p04-key-") as keydir:
            pem = Path(sign_key) if sign_key else test_key(keydir)
            key_hex, kid = dev_key(pem)
            package = out / "package" / f"findings-{version}.tar"
            package.parent.mkdir()
            pk.build(release, "findings", package, version, sign_key=pem,
                     created=now.strftime("%Y-%m-%dT%H:%M:%SZ"), findings=db,
                     approvals=apath)  # fmt: skip
            manifest = _manifest(package)
            meta = _meta(db)
            report.update(
                status="built",
                by=by,
                approvals={
                    "source": source,
                    "sha256": sha_file(apath),
                    "excluded_without_approval": excluded,
                    "unused": built["unused_approvals"],
                },
                acts_release=acts_scope(release),
                counts=counts(records, approved, private),
                links=link_report(db),
                dead_links=dead_links(records, db, release),
                licence={
                    "licence": json.loads(meta["licence"]),
                    "attribution": meta["attribution"],
                },
                public_db={
                    "path": db.relative_to(out).as_posix(),
                    "sha256": built["sha256"],
                    "bytes": db.stat().st_size,
                    "records": built["records"],
                    "approvals_sha256": built["approvals_sha256"],
                },
                package={
                    "path": package.relative_to(out).as_posix(),
                    "version": version,
                    "sha256": sha_file(package),
                    "bytes": package.stat().st_size,
                    "key_id": kid,
                    "public_key_hex": key_hex,
                    "key": "dev TEST key generated for this run; private part discarded"
                    if not sign_key
                    else "dev key given with --sign-key",
                    "manifest_compat": manifest["compat"].get("public_findings"),
                    "manifest_licence": manifest.get("licence_status"),
                },
                limitations=list(LIMITATIONS),
            )
            if report["dead_links"]["problems"]:
                report["status"] = "dead_links"
            if prove:
                forbid = [run.review, run.inventory] + _trees(run)
                report["proof"] = prove_candidate(out, release, package, pem, key_hex, rpath, apath, version, forbid, now)  # fmt: skip
                if not report["proof"]["ok"]:
                    report["status"] = "proof_failed"
                elif report["status"] == "built":
                    report["status"] = "ok"
            else:
                report["proof"] = {"skipped": True}
    except (CandidateError, fe.EditorialError, pf.PublicFindingsError, OSError) as e:
        report["error"] = str(e)
    except Exception as e:  # recorded, then raised: the directory explains the stop
        report["error"] = f"{type(e).__name__}: {e}"
        _write_report(out, report)
        raise
    _write_report(out, report)
    return report


def _manifest(package):
    import tarfile

    from tools import packages as pk

    with tarfile.open(package) as tar:
        return json.loads(tar.extractfile(pk.MANIFEST).read())


def _meta(db):
    with closing(pf._ro(db)) as con:
        return dict(con.execute("SELECT key, value FROM meta"))


def _trees(run):
    """Upstream result trees named by the private inventory (never read by the user)."""
    out = []
    for s in run.manifest.get("sources", []):
        p = (s.get("pin") or {}).get("path")
        if p:
            out.append(Path(p))
    return out


def _write_report(out, report):
    write_json(out / "report.json", report)
    (out / "REPORT.md").write_text(report_markdown(report), encoding="utf-8")


def report_markdown(r):
    def table(d):
        return ", ".join(f"{k} {v}" for k, v in d.items()) or "brak"

    lines = [
        f"# Kandydat paczki znalezisk (P04) · {r['created']}",
        "",
        f"Stan: **{r['status']}**"
        + (f" · błąd: {r['error']}" if r.get("error") else ""),
        f"Reguły: {r['rules_version']} · katalog wyjściowy: {r['output']}"
        + (
            f" · sprawdzono ze źródłem: {r['source_checked']}"
            if r.get("source_checked")
            else ""
        ),
        "",
        "## Partie",
        "",
    ]
    for b in r["batches"]:
        lines.append(f"- {b['batch']}: {b['status']}, kandydatów {b['candidates']}, rekordów {b['records']}, decyzje {table(b['decisions'])}, ostrzeżeń {b['warnings']}")  # fmt: skip
    if r.get("counts"):
        c, a, ln = r["counts"], r["acts_release"], r["links"]
        lines += [
            "",
            "## Liczby",
            "",
            f"- Rekordy: {c['records']}",
            f"- Serie: {table(c['series'])}",
            f"- Klasy: {table(c['editorial_class'])}",
            f"- Metody odkrycia: {table(c['discovery_method'])}",
            f"- Statusy wewnętrzne (prywatne, poza plikiem publicznym): {table(c['status'])}",
            f"- Typy weryfikacji: {table(c['verification_type'])}",
            f"- Przegląd: {table(c['review_type'])}",
            f"- Akceptacje: {r['approvals']['source']}; pominięte bez akceptacji: {len(r['approvals']['excluded_without_approval'])}; nieużyte: {len(r['approvals']['unused'])}",
            "",
            "## Powiązania przepisów",
            "",
            f"- Wiersze: {ln['rows']} (bezpośrednie {ln['direct']}, kandydaci {ln['candidate']}), jednostki: {ln['units']}, rekordy z powiązaniem: {ln['findings_linked']}",
            f"- Niejednoznaczne (kandydaci): {len(ln['ambiguous'])} rekordów; bezpośrednie przy powtórzonym numerze: {len(ln['duplicate_label_direct'])}",
            f"- Bez powiązania: {len(ln['unlinked'])}; bez głównej jednostki (unit_id): {len(ln['without_main_unit'])}",
            f"- Martwe linki: {len(r['dead_links']['problems'])} (sprawdzono źródła {r['dead_links']['sources_checked']}, linki ELI {r['dead_links']['eli_links_checked']}, jednostki {r['dead_links']['unit_links_checked']})",
            "",
            "## Wydanie aktów",
            "",
            f"- {a['name']} · stan na {a['as_of']} · units.sqlite {a['digests']['units.sqlite']} · acts.sqlite {a['digests']['acts.sqlite']}",
            f"- Zakres: {a['selected']} aktów, {table(a['by_kind'] or {})}",
            "",
            "## Paczka",
            "",
            f"- {r['package']['path']} · wersja {r['package']['version']} · SHA-256 {r['package']['sha256']} · {r['package']['bytes']} B",
            f"- Klucz: {r['package']['key']} · key_id {r['package']['key_id']}",
            f"- Plik publiczny: {r['public_db']['path']} · SHA-256 {r['public_db']['sha256']}",
            f"- Licencja: {r['licence']['licence']['licence_id']} · {r['licence']['attribution']}",
        ]
    p = r.get("proof") or {}
    if p and not p.get("skipped"):
        lines += ["", "## Dowód instalacji offline", ""]
        for step in p.get("steps", []):
            lines.append(f"- {step['step']}: {'ok' if step['ok'] else 'BŁĄD'} · {step.get('summary', '')}")  # fmt: skip
        for prob in p.get("problems", [])[:30]:
            lines.append(f"  - {prob}")
    if r.get("limitations"):
        lines += ["", "## Ograniczenia", ""] + [f"- {x}" for x in r["limitations"]]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ proof


def _child_env(home):
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
    env.update(HOME=str(home), PYTHONPATH=str(ROOT), NO_COLOR="1", PAGER="cat")
    return env


def prove_candidate(out, release, package, pem, key_hex, records, approvals, version,
                    forbid, now):  # fmt: skip
    """Install acts + findings with the basic profile into a temporary user directory
    under out, probe it, withdraw one record, update and probe again; then remove it."""
    from tools import packages as pk
    from tools import pipeline

    steps, problems = [], []
    work = Path(tempfile.mkdtemp(prefix=".prove-", dir=out))
    try:
        home, pkgs, target = work / "home", work / "packages", work / "user-data"
        home.mkdir()
        pkgs.mkdir()
        scope = acts_scope(release)
        acts_version = f"acts-{(scope['as_of'] or 'local').replace(':', '')}"[:60]
        pk.build(release, "acts", pkgs / "acts.tar", acts_version, sign_key=pem,
                 created=now.strftime("%Y-%m-%dT%H:%M:%SZ"))  # fmt: skip
        os.link(package, pkgs / package.name) if package.stat().st_dev == pkgs.stat().st_dev else shutil.copyfile(package, pkgs / package.name)  # fmt: skip
        env = _child_env(home)
        cmd = [sys.executable, str(CLI), "setup", "--profile", "basic", "--target", str(target),
               "--package-dir", str(pkgs), "--dev", "--dev-trust-key", key_hex,
               "--non-interactive", "--json"]  # fmt: skip
        r = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)  # fmt: skip
        try:
            setup = json.loads(r.stdout)
        except ValueError:
            setup = {}
        comps = (setup.get("execution") or {}).get("components") or {}
        ok = r.returncode == 0 and comps.get("acts") == "installed" and comps.get("findings") == "installed"  # fmt: skip
        steps.append({"step": "setup --profile basic (acts + findings)", "ok": ok,
                      "summary": f"exit {r.returncode}, components {comps}, network {((setup.get('execution') or {}).get('network') or {}).get('attempts')}"})  # fmt: skip
        if not ok:
            problems.append((r.stderr or r.stdout)[-2000:])
            return {"ok": False, "steps": steps, "problems": problems}
        if os.listdir(home):
            problems.append("setup wrote into HOME")
        active = pipeline.active(target / "releases" / "ACTIVE")
        p1 = _probe(active, records, forbid, [], work, env)
        steps.append({"step": "probe (CLI, /api, MCP) offline", "ok": p1["ok"], "summary": p1["summary"]})  # fmt: skip
        problems += p1["problems"]
        recs = [json.loads(x) for x in Path(records).read_text(encoding="utf-8").splitlines() if x.strip()]  # fmt: skip
        if len(recs) >= 2:
            gone = recs[-1]["id"]
            wd = work / "withdraw"
            wd.mkdir()
            kept = [x for x in recs if x["id"] != gone]
            write_jsonl(wd / "records.jsonl", kept)
            data = json.loads(Path(approvals).read_text(encoding="utf-8"))
            data["approved"] = [a for a in data["approved"] if a["id"] != gone]
            write_json(wd / "approvals.json", data)
            db2 = wd / "public-findings.sqlite"
            pf.build(wd / "records.jsonl", wd / "approvals.json", release, db2, now=now)
            pkg2 = wd / f"findings-{version}-w.tar"
            later = (now + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            pk.build(release, "findings", pkg2, f"{version}-w"[:64], sign_key=pem,
                     created=later, findings=db2, approvals=wd / "approvals.json")  # fmt: skip
            cmd = [sys.executable, str(CLI), "package", "install", str(pkg2), "--target", str(target),
                   "--dev", "--dev-trust-key", key_hex, "--json"]  # fmt: skip
            r = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)  # fmt: skip
            new = pipeline.active(target / "releases" / "ACTIVE")
            files = sorted(p.name for p in new.iterdir())
            fresh = (new / "findings.sqlite").is_file() and sha_file(new / "findings.sqlite") == sha_file(db2)  # fmt: skip
            stale = [
                n for n in files if n.startswith("findings") and n != "findings.sqlite"
            ]
            ok = r.returncode == 0 and new != active and fresh and not stale
            steps.append({"step": "withdraw one record, rebuild, package install (update)", "ok": ok,
                          "summary": f"exit {r.returncode}, new active release {new != active}, findings.sqlite is the rebuilt file {fresh}, other findings files {stale}"})  # fmt: skip
            if not ok:
                problems.append((r.stderr or r.stdout)[-2000:])
            p2 = _probe(new, wd / "records.jsonl", forbid, [gone], work, env)
            steps.append({"step": "probe after withdrawal", "ok": p2["ok"], "summary": p2["summary"]})  # fmt: skip
            problems += p2["problems"]
        return {"ok": all(s["ok"] for s in steps) and not problems, "steps": steps, "problems": problems}  # fmt: skip
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _probe(release, records, forbid, withdrawn, cwd, env):
    cmd = [sys.executable, "-m", "tools.findings_candidate", "probe", "--release", str(release),
           "--records", str(records)]  # fmt: skip
    for f in forbid:
        cmd += ["--forbid", str(f)]
    for w in withdrawn:
        cmd += ["--withdrawn", w]
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)  # fmt: skip
    try:
        out = json.loads(r.stdout)
    except ValueError:
        return {"ok": False, "summary": f"probe exit {r.returncode}", "problems": [r.stderr[-2000:]]}  # fmt: skip
    return out


# ------------------------------------------------------------------ probe (child process)


class Guard:
    """Audit hook: opens under forbidden directories and any network use."""

    def __init__(self, forbid):
        self.forbid = [os.path.realpath(f) for f in forbid]
        self.opened, self.network = [], []
        self.active = True

    def __call__(self, event, args):
        if not self.active:
            return
        if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
            path = os.fsdecode(args[0])
            real = os.path.realpath(path)
            if any(real == f or real.startswith(f + os.sep) for f in self.forbid):
                self.opened.append(path)
        elif event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"):  # fmt: skip
            self.network.append(event)
            raise OSError(f"network blocked in probe ({event})")


def probe(release, records_path, forbid=(), withdrawn=()):
    """Read every record of records_path through CLI, web API and MCP (see module doc).
    Returns {ok, summary, problems, counts}. The audit hook stays installed (Python
    cannot remove one) but is inactive after the probe."""
    from tools import explorer as ex

    real = ex.Explorer
    guard = Guard(forbid)
    sys.addaudithook(guard)
    problems, n = [], Counter()
    try:
        _read_everything(Path(release), records_path, withdrawn, problems, n)
    finally:
        guard.active = False
        ex.Explorer = real  # the in-process CLI shared one Explorer per release
    if guard.opened:
        problems.append(f"private paths opened: {len(guard.opened)} (first under {Path(guard.opened[0]).parent.name})")  # fmt: skip
    if guard.network:
        problems.append(f"network attempts: {sorted(set(guard.network))}")
    summary = (
        f"{n['read']} records read and {n['searched']} searched via CLI, /api and MCP; "
        f"{n['links']} provision links checked; {n['withdrawn_checked']} withdrawn absent; "
        f"private opens {len(guard.opened)}, network attempts {len(guard.network)}, problems {len(problems)}"
    )
    return {"ok": not problems, "summary": summary, "problems": problems[:200], "counts": dict(n), "opened": guard.opened[:20], "network": guard.network[:20]}  # fmt: skip


def _read_everything(release, records_path, withdrawn, problems, n):
    records = [json.loads(x) for x in Path(records_path).read_text(encoding="utf-8").splitlines() if x.strip()]  # fmt: skip
    from tools import explorer as ex
    from tools import mcp_tools
    from tools.viewer import Viewer

    real = ex.Explorer
    cache = {}

    def shared(root, model=None):  # one Explorer per release for the in-process CLI
        key = str(Path(root).resolve())
        if key not in cache:
            cache[key] = real(root, model)
        return cache[key]

    ex.Explorer = shared
    app = shared(release)
    viewer = Viewer(app)
    server = mcp_tools.build_server(release / "acts.sqlite", app=app)
    db = release / F.FILENAME
    with closing(pf._ro(db)) as con:
        con.row_factory = sqlite3.Row
        links = {}
        for r in con.execute("SELECT * FROM links ORDER BY finding_id, seq"):
            links.setdefault(r["finding_id"], []).append(dict(r))
        stored = {r[0] for r in con.execute("SELECT id FROM findings")}

    def cli(*argv):
        import lexscope

        buf = io.StringIO()
        old = sys.argv
        sys.argv = ["lexscope.py", "--release", str(release), *argv]
        try:
            with contextlib.redirect_stdout(buf):
                lexscope.main()
        except SystemExit as e:
            return {"_exit": e.code}
        finally:
            sys.argv = old
        return json.loads(buf.getvalue())

    def api(action, **params):
        try:
            return json.loads(
                json.dumps(viewer.route(action, params), ensure_ascii=False)
            )
        except (ValueError, KeyError, sqlite3.Error) as e:
            return {"_error": str(e)}

    async def mcp(name, **args):
        result = await server.call_tool(name, args)
        if result.isError:
            return {"_error": str(result.content)[:300]}
        return result.structuredContent

    def call(name, **args):
        return asyncio.run(mcp(name, **args))

    def same_text(where, rid, got, rec):
        for k in FULL_FIELDS:
            if got.get(k) != rec[k] and not (k == "caveats" and got.get(k, [])[-len(rec[k]):] == rec[k]):  # fmt: skip
                problems.append(f"{where} {rid}: {k} differs from the public record")

    def excerpt_ok(where, rid, row, rec):
        m = row.get("match")
        if not m:
            problems.append(f"{where} {rid}: search result without match excerpt")
            return
        value = rec.get(m["field"])
        texts = value if isinstance(value, list) else [value]
        if not any(isinstance(t, str) and m["excerpt"] in t for t in texts):
            problems.append(f"{where} {rid}: excerpt not a verbatim part of public field {m['field']}")  # fmt: skip

    for rec in records:
        rid = rec["id"]
        words = " ".join(F.fold(rec["title"]).split()[:6])[:200]
        # read
        got = cli("finding", rid)
        same_text("cli finding", rid, got, rec) if "_exit" not in got else problems.append(f"cli finding {rid}: exit {got['_exit']}")  # fmt: skip
        got = api("finding", id=rid)
        same_text("api finding", rid, got, rec) if "_error" not in got else problems.append(f"api finding {rid}: {got['_error']}")  # fmt: skip
        got = call("get_finding", finding_id=rid)
        same_text("mcp get_finding", rid, got, rec) if "_error" not in got else problems.append(f"mcp get_finding {rid}: {got['_error']}")  # fmt: skip
        n["read"] += 1
        # search over the public text
        hits = {
            "cli": cli("findings", "--query", words, "--limit", "200").get(
                "results", []
            ),
            "api": [],
            "mcp": call("list_findings", query=words, limit=100).get("results", []),
        }
        for off in range(0, 1000, 50):
            page = api("findings", q=words, offset=str(off))
            hits["api"] += page.get("results", [])
            if off + 50 >= page.get("total", 0):
                break
        for where, rows in hits.items():
            row = next(
                (x for x in rows if (x.get("id") or x.get("finding_id")) == rid), None
            )
            if row is None:
                problems.append(f"{where} search: {rid} not found by its title words")
            else:
                excerpt_ok(f"{where} search", rid, row, rec)
            for x in rows:  # no excerpt of any record outside its own public fields
                other = next((r for r in records if r["id"] == (x.get("id") or x.get("finding_id"))), None)  # fmt: skip
                if other is not None:
                    excerpt_ok(f"{where} search", other["id"], x, other)
        n["searched"] += 1
        # provision -> finding for every link
        for lk in links.get(rid, []):
            frag = lk["fragment_id"]
            rows = {
                "cli": cli("findings", "--unit", frag, "--limit", "200").get(
                    "results", []
                ),
                "api": api("findings", unit=frag).get("results", []),
                "mcp": call("list_findings", unit_id=f"fragment:{frag}", limit=100).get(
                    "results", []
                ),
            }
            for where, rs in rows.items():
                row = next((x for x in rs if (x.get("id") or x.get("finding_id")) == rid), None)  # fmt: skip
                if row is None:
                    problems.append(f"{where} unit {lk['eli']} {lk['label']}: {rid} missing")  # fmt: skip
                elif row.get("link") not in ("direct", "candidate"):
                    problems.append(f"{where} unit: {rid} without link kind")
            ctx = api("explore", id=frag)
            if rid not in [x["finding_id"] for x in (ctx.get("findings") or {}).get("results", [])] and (ctx.get("findings") or {}).get("total", 0) <= 10:  # fmt: skip
                problems.append(f"api explore {lk['eli']} {lk['label']}: {rid} missing")
            try:
                app.unit(frag, 0, 1)
            except ValueError:
                problems.append(f"{rid}: linked unit {lk['eli']} {lk['label']} does not open")  # fmt: skip
            n["links"] += 1
        got = cli("finding", rid)
        provs = got.get("release_units") or []
        if links.get(rid) and not all(p.get("status") == "current" for p in provs):
            problems.append(f"cli finding {rid}: a provision does not resolve in this release")  # fmt: skip
    for rid in withdrawn:
        if rid in stored:
            problems.append(f"withdrawn {rid} still in findings.sqlite")
        if rid in links:
            problems.append(f"withdrawn {rid} still has link rows")
        if "_exit" not in cli("finding", rid):
            problems.append(f"cli finding {rid}: withdrawn record still readable")
        if "_error" not in api("finding", id=rid):
            problems.append(f"api finding {rid}: withdrawn record still readable")
        if "_error" not in call("get_finding", finding_id=rid):
            problems.append(f"mcp get_finding {rid}: withdrawn record still readable")
        everything = cli("findings", "--limit", "200", "--query", rid).get(
            "results", []
        )
        if any(x["id"] == rid for x in everything):
            problems.append(f"cli search: withdrawn {rid} still listed")
        n["withdrawn_checked"] += 1
    if stored != {r["id"] for r in records}:
        problems.append(f"installed file holds {len(stored)} records, expected {len(records)}")  # fmt: skip
    listed = cli("findings", "--limit", "200")
    if listed.get("total") != len(records):
        problems.append(f"cli findings total {listed.get('total')} != {len(records)}")


# ------------------------------------------------------------------ CLI


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("publish", help="validated batches -> public file, package, report, proof")  # fmt: skip
    b.add_argument("--run", type=Path, required=True)
    b.add_argument("--release", type=Path, required=True, help="target acts release (read)")  # fmt: skip
    b.add_argument("--batch", action="append", required=True, help="batch to publish (repeat)")  # fmt: skip
    b.add_argument("--by", required=True, help="reviewer name for the agent_editorial draft")  # fmt: skip
    b.add_argument("--approvals", type=Path, help="reviewed approval list (else draft)")
    b.add_argument("--out-root", type=Path, help="default RUN/p04")
    b.add_argument("--version")
    b.add_argument("--sign-key", type=Path, help="dev key PEM (default: fresh test key)")  # fmt: skip
    b.add_argument("--at", help="review date YYYY-MM-DD of the draft")
    b.add_argument("--source-checked", help="dates.source_checked YYYY-MM-DD (default: today)")  # fmt: skip
    b.add_argument("--no-prove", action="store_true")
    q = sub.add_parser("probe", help="read every record offline (child of publish)")
    q.add_argument("--release", type=Path, required=True)
    q.add_argument("--records", type=Path, required=True)
    q.add_argument("--forbid", type=Path, action="append", default=[])
    q.add_argument("--withdrawn", action="append", default=[])
    a = p.parse_args(argv)
    if a.cmd == "probe":
        result = probe(a.release, a.records, a.forbid, a.withdrawn)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result["ok"] else 1
    try:
        report = publish(a.run, a.release, a.batch, a.by, a.out_root, a.approvals,
                         a.version, a.sign_key, a.at, not a.no_prove,
                         source_checked=a.source_checked)  # fmt: skip
    except (CandidateError, fe.EditorialError, pf.PublicFindingsError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    brief = {k: report.get(k) for k in ("status", "output", "error")}
    brief["counts"] = report.get("counts")
    brief["links"] = {k: v for k, v in (report.get("links") or {}).items() if not isinstance(v, list)}  # fmt: skip
    print(json.dumps(brief, ensure_ascii=False, indent=1))
    return 0 if report["status"] == "ok" or (a.no_prove and report["status"] == "built") else 1  # fmt: skip


if __name__ == "__main__":
    sys.exit(main())
