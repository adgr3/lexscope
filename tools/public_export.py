"""Clean public tree from an explicit allowlist (N11).

python lexscope.py release export --out DIR [--allow-unreleasable] [--run-outside current|uv]

Only files named by tools/export_allowlist.json leave the working copy. Candidates are the
files tracked by Git (or, without .git, the files on disk). Each one is copied by content
into DIR/tree: symlinks are never followed, hardlinked files and working databases are left
out. Public instructions are generated from templates. The produced tree is then scanned as
raw bytes, including SQLite free pages and nested archives, for secrets, private paths,
host and user names, e-mail addresses, case numbers outside the synthetic registry, extra
strings from --forbid, symlinks and files that should not be there. Any such finding blocks
the export and removes the tree; only DIR/report.json stays.

Licences: every exported component and every locked dependency gets a licence entry (from
the allowlist, from installed package metadata, or from evidence recorded in the allowlist
for the exact locked version; unknown stays unknown). Dependencies are marked as installed
by the user, never redistributed. A missing file from `required_files` (LICENSE, NOTICE,
SOURCES.md, the sample's source licence) blocks the export like a leak.

Attribution (P05): the author's name and the repository address from tools/project.json
are public only as the attribution. The scanner masks those exact strings inside
tools/project.json and inside generated blocks whose text equals the rendering from that
file (tools/project.py); anywhere else they are reported as attribution_outside_config, and
a stale or missing generated block is reported as generated_block_stale. Everything else in
those blocks is scanned as usual: home paths, e-mail addresses, host and sibling-repository
names still block. An unresolved
licence question or an unknown licence blocks the export unless --allow-unreleasable is
given; then the tree carries NOT-RELEASABLE.txt and the report lists the open items.
The tree gets EXPORT-MANIFEST.json (path, size, SHA-256 of every file) for comparison.
"""

import argparse
import bz2
import getpass
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import project

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = ROOT / "tools/export_allowlist.json"
SCHEMA = "lexscope-export-1"
MANIFEST = "EXPORT-MANIFEST.json"
PROVENANCE = "PROVENANCE.json"
UNRELEASABLE = "NOT-RELEASABLE.txt"
WALK_SKIP = {".git", ".venv", "__pycache__", "data", "node_modules", ".ruff_cache"}

SIGNATURE = re.compile(
    r"(?<![\w/])(?:KIO(?:\s*/\s*UZP)?\s*/?\s*\d{1,5}\s*/\s*\d{2}(?:\d{2})?"
    r"|(?:\d+/)?[IVX]{1,5}\s+[A-ZŁ][A-Za-złŁżŻ]{0,5}(?:/[A-ZŁ][a-złż]{0,3}\.?)?\s+\d{1,6}\s*/\s*\d{2}(?:\d{2})?"
    r"|(?:SK|Kp|Kpt|Pp|Ts|K|P|U)\s+\d{1,4}/\d{2})(?![\w/])"
)
SECRETS = (
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{40,})"),
    ),
    ("api_key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{20,}")),
    ("hf_token", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    (
        "assigned_secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d)\w*\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"
        ),
    ),
)
EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"
)
HOME_PATH = re.compile(
    r"(?:/home|/Users)/[A-Za-z0-9._-]+|\b[A-Za-z]:\\+Users\\+[^\\\s\"']+"
)
ABS_PATH = re.compile(
    r"(?<![\w.:/~$-])/(?:root|srv|mnt|media|opt|data|var/www|var/lib)/[A-Za-z0-9._-]+"
)
SQLITE_MAGIC = b"SQLite format 3\x00"
# Findings travel only as a verified findings package (FINDINGS.md, PACKAGES.md); any
# findings database in the code tree, working or public, blocks the export always.
FINDINGS_TABLE = re.compile(rb'CREATE\s+TABLE\s+"?findings"?\s*\(', re.IGNORECASE)
FINDINGS_NAME = re.compile(
    r"(?:^|[/!])[^/!]*findings[^/!]*\.(?:sqlite|db)(?:-\w+)?\Z", re.IGNORECASE
)


class ExportError(Exception):
    pass


# ------------------------------------------------------------------------------ rules


def pattern_rx(pattern):
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def load_allowlist(path):
    rules = json.loads(Path(path).read_text(encoding="utf-8"))
    if rules.get("schema") != "lexscope-export-allowlist-1":
        raise ExportError(f"{path}: unknown allowlist schema")
    components = rules.get("components") or {}
    for e in rules.get("allow", []):
        if not e.get("reason") or e.get("component") not in components:
            raise ExportError(f"allow entry without reason or known component: {e}")
    for g in rules.get("generated", []):
        if g.get("component") not in components:
            raise ExportError(f"generated entry without known component: {g}")
    return rules


def names_hidden(path, pattern):
    """True when every hidden component of path (".name") is spelled out in the pattern:
    wildcards never allow a hidden copy such as agents/.CLAUDE.md (S11)."""
    parts = pattern.split("/")
    return all(c in parts for c in path.split("/") if c.startswith("."))


def classify(path, rules):
    """('never'|'held'|'allow'|'unlisted', rule)."""
    for kind in ("never", "held"):
        for e in rules.get(kind, []):
            if pattern_rx(e["pattern"]).match(path):
                return kind, e
    for e in rules.get("allow", []):
        if pattern_rx(e["pattern"]).match(path) and names_hidden(path, e["pattern"]):
            return "allow", e
    return "unlisted", None


# ------------------------------------------------------------------------- candidates


def git(source, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    return subprocess.run(
        ["git", "-C", str(source), *args],
        capture_output=True,
        check=True,
        env=env,
    ).stdout


def candidates(source):
    """Tracked files (relative POSIX paths) and a description of the source."""
    if (source / ".git").exists():
        q = ("-c", "core.quotepath=off", "ls-files", "-z")
        tracked = {n for n in git(source, *q).decode("utf-8").split("\0") if n}
        new = git(source, *q, "--others", "--exclude-standard").decode("utf-8")
        untracked = {n for n in new.split("\0") if n}
        files = sorted(tracked | untracked)
        # untracked files not ignored by .gitignore count as part of the working copy
        info = {"mode": "git", "untracked": sorted(untracked)}
        try:
            info["commit"] = git(source, "rev-parse", "HEAD").decode().strip()
            dirty = git(source, "status", "--porcelain", "-z", "--untracked-files=no")
            info["dirty_tracked"] = sorted(
                x[3:] for x in dirty.decode("utf-8").split("\0") if len(x) > 3
            )
        except subprocess.CalledProcessError:
            info["commit"] = None
        return files, info
    files = []
    for top, dirs, names in os.walk(source, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in WALK_SKIP)
        rel = Path(top).relative_to(source)
        for n in names:
            files.append((rel / n).as_posix())
        for d in list(dirs):
            if (Path(top) / d).is_symlink():
                files.append((rel / d).as_posix())
                dirs.remove(d)
    return sorted(files), {"mode": "walk"}


def safe_source(source, rel):
    """lstat of a candidate, refusing symlinks anywhere along the path."""
    p = source
    for part in Path(rel).parts:
        p = p / part
        st = os.lstat(p)  # FileNotFoundError for deleted tracked files
        if stat.S_ISLNK(st.st_mode):
            return None, "symlink (not followed)"
    if not stat.S_ISREG(st.st_mode):
        return None, "not a regular file"
    if st.st_nlink > 1:
        return None, "hardlinked data"
    return st, None


# --------------------------------------------------------------------------- scanning


class Scanner:
    def __init__(self, rules, forbid=(), source=None):
        self.rules = rules
        self.synthetic = {norm(s) for s in rules.get("synthetic_signatures", [])}
        self.domains = {d.lower() for d in rules.get("allowed_email_domains", [])}
        self.allowed = tuple(rules.get("allowed_strings", []))
        prefixes = rules.get("fictitious_prefixes", [])
        self.prefix = re.compile(
            r"(?:" + "|".join(map(re.escape, prefixes)) + r")\s+\Z"
            if prefixes
            else r"(?!)"
        )
        limits = rules.get("limits", {})
        self.max_archive = limits.get("max_archive_bytes", 256 << 20)
        self.depth = limits.get("archive_depth", 4)
        markers = [("forbidden_marker", s) for s in forbid if s]
        markers += [("private_marker", s) for s in rules.get("private_markers", [])]
        markers += [("private_marker", s) for s in runtime_markers(source)]
        self.attribution = attribution_rules(source)
        self.kinds = {}
        for kind, s in markers:
            self.kinds.setdefault(s.casefold(), kind)
        alternatives = sorted(self.kinds, key=len, reverse=True)
        self.literal = (
            re.compile(
                r"(?<![\w-])(?:"
                + "|".join(map(re.escape, alternatives))
                + r")(?![\w-])",
                re.IGNORECASE,
            )
            if alternatives
            else None
        )

    def text(self, text, where):
        hits = []

        def add(kind, m, shown=None):
            line = text.count("\n", 0, m.start()) + 1
            hits.append(
                {
                    "kind": kind,
                    "path": where,
                    "line": line,
                    "match": shown or m.group(0),
                }
            )

        if self.attribution:
            text = self.mask_attribution(text, where)
            for m in self.attribution["rx"].finditer(text):
                add("attribution_outside_config", m)
        if self.literal:
            for m in self.literal.finditer(text):
                add(self.kinds.get(m.group(0).casefold(), "private_marker"), m)
        for kind, rx in SECRETS:
            for m in rx.finditer(text):
                add("secret:" + kind, m, m.group(0)[:6] + "…")
        for m in EMAIL.finditer(text):
            dom = m.group(1).lower()
            if not any(dom == d or dom.endswith("." + d) for d in self.domains):
                add("email", m)
        for rx, kind in ((HOME_PATH, "home_path"), (ABS_PATH, "absolute_path")):
            for m in rx.finditer(text):
                around = text[max(0, m.start() - 20) : m.end() + 20]
                if not any(a in around for a in self.allowed):
                    add(kind, m)
        for m in SIGNATURE.finditer(text):
            before = text[max(0, m.start() - 12) : m.start()]
            if norm(m.group(0)) not in self.synthetic and not self.prefix.search(
                before
            ):
                add("case_number", m)
        return hits

    def mask_attribution(self, text, where):
        """text with the configured attribution blanked where it is generated from config.

        Only the exact configured strings are blanked (same length, so line numbers stay),
        only in tools/project.json and in generated blocks that match the rendering."""
        cfg = self.attribution["cfg"]
        if where == project.CONFIG:
            spans = [(0, len(text))]
        elif where in project.GENERATED:
            spans = project.valid_blocks(text, cfg)
        else:
            return text
        for start, end in reversed(spans):
            part = text[start:end]
            for value in self.attribution["mask"]:
                part = part.replace(value, " " * len(value))
            text = text[:start] + part + text[end:]
        return text

    def data(self, data, where, depth=0):
        hits = []
        if FINDINGS_NAME.search(where) or (
            data.startswith(SQLITE_MAGIC) and FINDINGS_TABLE.search(data)
        ):
            hits.append({"kind": "findings_database", "path": where, "match": where})
        texts = [data.decode("utf-8", "replace")]
        if data.startswith(SQLITE_MAGIC):  # raw pages incl. free pages and freeblocks
            texts += [
                data.decode("utf-16-le", "replace"),
                data[1:].decode("utf-16-le", "replace"),
            ]
        seen = set()
        for t in texts:
            for h in self.text(t, where):
                key = (h["kind"], h["match"])
                if key not in seen:
                    seen.add(key)
                    hits.append(h)
        hits += self.archive(data, where, depth)
        return hits

    def archive(self, data, where, depth):
        try:
            members = list(unpack(data, self.max_archive))
        except Exception as e:  # noqa: BLE001  damaged archive: report, never ignore
            return [
                {"kind": "archive_unreadable", "path": where, "match": type(e).__name__}
            ]
        if members and depth >= self.depth:
            return [{"kind": "archive_too_deep", "path": where, "match": str(depth)}]
        hits = []
        for name, kind, content in members:
            inner = f"{where}!{name}"
            if kind == "symlink":
                hits.append(
                    {"kind": "symlink", "path": inner, "match": "archive member"}
                )
            elif content is not None:
                hits += self.data(content, inner, depth + 1)
        return hits


def norm(sig):
    return re.sub(r"\s*/\s*", "/", re.sub(r"\s+", " ", sig)).strip().casefold()


def attribution_rules(source):
    """Attribution strings of tools/project.json under source, or None without it."""
    if source is None or not (Path(source) / project.CONFIG).is_file():
        return None
    try:
        cfg = project.load(source)
    except project.ProjectError as e:
        raise ExportError(str(e)) from e
    rules = project.scanner_rules(cfg)
    parts = [
        r"\s+".join(map(re.escape, m.split()))
        for m in sorted(rules["markers"], key=len)[::-1]
    ]
    rx = re.compile(r"(?<![\w-])(?:" + "|".join(parts) + r")(?![\w-])", re.IGNORECASE)
    return {"cfg": cfg, "mask": rules["mask"], "rx": rx}


def runtime_markers(source):
    """Machine-specific strings that must never reach the tree (not stored in Git)."""
    out = set()
    home = Path.home()
    if str(home) not in ("/", ""):
        out.add(str(home))
    for v in (getpass.getuser(), socket.gethostname().split(".")[0]):
        if v and len(v) >= 3 and v not in ("root", "user", "runner", "localhost"):
            out.add(v)
    if source is not None:
        source = Path(source).resolve()
        out.update({str(source), str(source.parent)})
        try:
            siblings = [p for p in source.parent.iterdir() if p.is_dir()]
        except OSError:
            siblings = []
        for p in siblings:
            if (
                p.name != source.name
                and len(p.name) >= 5
                and not p.name.startswith(".")
            ):
                out.add(p.name)
    return sorted(out)


def gunzip(fileobj):
    return gzip.GzipFile(fileobj=fileobj)


def unpack(data, cap):
    """(name, 'file'|'symlink'|'dir', bytes or None) of an archive, else nothing."""
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            total = 0
            for i in z.infolist():
                mode = i.external_attr >> 16
                if stat.S_ISLNK(mode):
                    yield i.filename, "symlink", None
                elif i.is_dir():
                    continue
                else:
                    total += i.file_size
                    if total > cap:
                        raise ExportError("archive too large")
                    yield i.filename, "file", z.read(i)
        return
    opener = None
    if data.startswith(b"\x1f\x8b"):
        opener = gunzip
    elif data.startswith(b"BZh"):
        opener = bz2.BZ2File
    elif data.startswith(b"\xfd7zXZ\x00"):
        opener = lzma.LZMAFile
    if opener is not None:
        with opener(io.BytesIO(data)) as single:
            out = single.read(cap + 1)
        if len(out) > cap:
            raise ExportError("archive too large")
        yield "(decompressed)", "file", out
        return
    if len(data) > 262 and data[257:262] == b"ustar":
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as t:
            total = 0
            for m in t.getmembers():
                if m.issym() or m.islnk():
                    yield m.name, "symlink", None
                elif m.isfile():
                    total += m.size
                    if total > cap:
                        raise ExportError("archive too large")
                    yield m.name, "file", t.extractfile(m).read()


def is_binary(data):
    if b"\0" in data[:8192]:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def scan_tree(tree, expected, scanner, rules):
    """Findings over the produced tree: content, symlinks, unexpected and oversized files."""
    findings = []
    limits = rules.get("limits", {})
    max_text = limits.get("max_text_bytes", 1 << 20)
    binary = {b["path"]: b for b in rules.get("binary", [])}
    seen = set()
    for top, dirs, names in os.walk(tree, followlinks=False):
        for n in sorted(dirs + names):
            p = Path(top) / n
            rel = p.relative_to(tree).as_posix()
            if p.is_symlink():
                findings.append(
                    {"kind": "symlink", "path": rel, "match": os.readlink(p)}
                )
                continue
            if p.is_dir():
                continue
            seen.add(rel)
            if rel not in expected:
                findings.append({"kind": "not_allowlisted", "path": rel, "match": rel})
            data = p.read_bytes()
            declared = binary.get(rel)
            if is_binary(data) and not declared:
                findings.append(
                    {"kind": "undeclared_binary", "path": rel, "match": len(data)}
                )
            limit = declared.get("max_bytes", max_text) if declared else max_text
            if len(data) > limit:
                findings.append({"kind": "oversized", "path": rel, "match": len(data)})
            findings += scanner.data(data, rel)
    for rel in sorted(set(expected) - seen):
        findings.append({"kind": "missing", "path": rel, "match": rel})
    return findings


# --------------------------------------------------------------------------- licences


def metadata_licence(dist):
    md = dist.metadata
    expr = md.get("License-Expression")
    if expr:
        return expr.strip()
    lic = (md.get("License") or "").strip()
    if lic and lic.upper() != "UNKNOWN":
        first = lic.splitlines()[0].strip()
        return first if len(lic) < 120 else f"{first[:80]} (full text in metadata)"
    classifiers = [
        c.split("::")[-1].strip()
        for c in md.get_all("Classifier") or []
        if c.startswith("License ::") and c.split("::")[-1].strip() != "OSI Approved"
    ]
    return "; ".join(sorted(set(classifiers))) or None


DISTRIBUTION = (
    "installed by the user from PyPI (uv sync --locked); not redistributed by LexScope"
)


def dependency_inventory(lock_path, evidence=()):
    """Licence of every package in uv.lock, from installed metadata when versions match.

    evidence: entries {name, version, licence, evidence: [{url, checked}]} from the
    allowlist for packages whose licence was checked elsewhere (PyPI, licence pages),
    e.g. platform-only packages never installed here. They apply only to the exact locked
    version; the installed metadata value is kept next to them."""
    import importlib.metadata as im

    checked = {(e["name"], e["version"]): e for e in evidence}

    lock = tomllib.loads(Path(lock_path).read_text(encoding="utf-8"))
    packages = {p["name"]: p for p in lock.get("package", [])}
    root = next(
        (
            p
            for p in packages.values()
            if p.get("source", {}).get("virtual") or p.get("source", {}).get("editable")
        ),
        None,
    )
    groups = {}

    def walk(name, group, extras=()):
        p = packages.get(name)
        if p is None or group in groups.setdefault(name, set()):
            return
        groups[name].add(group)
        for d in p.get("dependencies", []):
            walk(d["name"], group, d.get("extra", ()))
        for extra in extras:
            for d in p.get("optional-dependencies", {}).get(extra, []):
                walk(d["name"], group, d.get("extra", ()))

    if root:
        for d in root.get("dependencies", []):
            walk(d["name"], "core", d.get("extra", ()))
        for extra, deps in root.get("optional-dependencies", {}).items():
            for d in deps:
                walk(d["name"], f"extra:{extra}", d.get("extra", ()))
        for group, deps in root.get("dev-dependencies", {}).items():
            for d in deps:
                walk(d["name"], f"group:{group}", d.get("extra", ()))
    out = []
    for name in sorted(packages):
        p = packages[name]
        if p is root:
            continue
        entry = {
            "name": name,
            "version": p.get("version"),
            "groups": sorted(groups.get(name, ())) or ["unreachable"],
            "licence": None,
            "licence_source": "unknown",
            "distribution": DISTRIBUTION,
        }
        try:
            dist = im.distribution(name)
        except im.PackageNotFoundError:
            dist = None
        if dist is not None and dist.version == p.get("version"):
            entry["licence"] = metadata_licence(dist)
            entry["licence_source"] = (
                "installed metadata" if entry["licence"] else "unknown"
            )
        elif dist is not None:
            entry["licence_source"] = f"unknown (installed {dist.version})"
        else:
            entry["licence_source"] = "unknown (not installed here)"
        e = checked.get((name, p.get("version")))
        if e:
            if entry["licence"]:
                entry["installed_metadata"] = entry["licence"]
            entry["licence"] = e["licence"]
            entry["licence_source"] = "evidence: " + "; ".join(
                f"{x['url']} ({x['checked']})" for x in e["evidence"]
            )
        out.append(entry)
    return out


def licence_inventory(rules, exported, lock_path):
    components = {}
    for name, c in rules.get("components", {}).items():
        files = sorted(p for p, comp in exported.items() if comp == name)
        if files:
            components[name] = dict(c, files=len(files))
    deps = (
        dependency_inventory(lock_path, rules.get("dependency_evidence", []))
        if lock_path and lock_path.exists()
        else []
    )
    return {
        "licence_question": rules.get("licence_question"),
        "components": components,
        "dependencies": deps,
        "external": rules.get("external", []),
    }


def open_items(inventory):
    items = []
    q = inventory.get("licence_question") or {}
    if q.get("status") != "resolved":
        items.append(
            {"item": "licence_question", "files": q.get("files"), "note": q.get("note")}
        )
    for name, c in inventory["components"].items():
        if c.get("status") != "verified":
            items.append(
                {
                    "item": f"component:{name}",
                    "status": c.get("status"),
                    "licence": c.get("licence"),
                }
            )
    for d in inventory["dependencies"]:
        if not d["licence"]:
            items.append(
                {
                    "item": f"dependency:{d['name']}",
                    "groups": d["groups"],
                    "status": d["licence_source"],
                }
            )
    return items


# ---------------------------------------------------------------------------- export


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def write(tree, rel, data, mode=0o644):
    p = tree / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    os.chmod(p, mode)


def clean_env(home):
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
    env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")
    env.pop("PYTHONPATH", None)
    return env


def sample_check(tree, scanner, python=None):
    """Build the sample database twice from the exported sources in a temporary folder
    and compare the rows; the tree itself never contains a database."""
    if (
        not (tree / "lexscope.py").exists()
        or not (tree / "sample/constitution.jsonl").exists()
    ):
        return {"status": "skipped", "reason": "no lexscope.py or sample in the tree"}
    digests = []
    findings = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in (1, 2):
            db = Path(tmp) / f"sample{i}.sqlite"
            proc = subprocess.run(
                [python or sys.executable, "lexscope.py", "--db", str(db), "index"],
                cwd=tree,
                env=clean_env(tmp),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if proc.returncode:
                return {"status": "failed", "stderr": proc.stderr[-2000:]}
            with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as c:
                rows = c.execute(
                    "SELECT id,unit_key,eli,label,title,body,revision,content_hash"
                    " FROM versions ORDER BY id"
                ).fetchall()
            digests.append(sha256(json.dumps(rows, ensure_ascii=False).encode()))
            findings += scanner.data(db.read_bytes(), f"(rebuilt sample database {i})")
    return {
        "status": "ok" if digests[0] == digests[1] and not findings else "failed",
        "rows": len(rows),
        "rows_sha256": digests[0],
        "identical": digests[0] == digests[1],
        "findings": findings,
    }


def link_warnings(tree, files):
    """Relative Markdown links from exported documents to files that are not exported."""
    out = []
    rx = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")
    for rel in files:
        if not rel.endswith(".md"):
            continue
        text = (tree / rel).read_text(encoding="utf-8")
        for m in rx.finditer(text):
            target = m.group(1)
            if re.match(r"[a-z]+:", target) or target.startswith("/"):
                continue
            resolved = os.path.normpath((Path(rel).parent / target).as_posix())
            if resolved not in files and not (tree / resolved).is_dir():
                out.append({"file": rel, "link": target})
    return out


def export(
    source,
    out,
    allowlist=None,
    allow_unreleasable=False,
    forbid=(),
    keep_blocked=False,
    python=None,
):
    """Export the public tree into out/tree and write out/report.json. Returns the report."""
    source = Path(source).resolve()
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ExportError(f"{out} is not empty; export always goes to a new folder")
    out.mkdir(parents=True, exist_ok=True)
    tree = out / "tree"
    tree.mkdir()
    allowlist = Path(allowlist) if allowlist else source / "tools/export_allowlist.json"
    rules = load_allowlist(allowlist)
    scanner = Scanner(rules, forbid, source)
    files, src_info = candidates(source)

    excluded = {}
    exported = {}  # rel -> component
    copied = 0
    for rel in files:
        try:
            st, problem = safe_source(source, rel)
        except FileNotFoundError:
            st, problem = None, "missing in the working tree"
        kind, rule = classify(rel, rules)
        if kind != "allow" or problem:
            reason = (
                problem
                if problem and kind == "allow" or problem == "symlink (not followed)"
                else None
            )
            reason = reason or (
                "not on the allowlist"
                if kind == "unlisted"
                else f"{kind}: {rule['reason']}"
            )
            excluded.setdefault(reason, []).append(rel)
            continue
        data = (source / rel).read_bytes()
        write(tree, rel, data, 0o755 if st.st_mode & stat.S_IXUSR else 0o644)
        exported[rel] = rule["component"]
        copied += 1

    generated = []
    for g in rules.get("generated", []):
        src = source / g["from"]
        if src.is_symlink() or not src.is_file():
            raise ExportError(f"template {g['from']} missing or a symlink")
        write(tree, g["to"], src.read_bytes())
        exported[g["to"]] = g["component"]
        generated.append(g["to"])

    lock = tree / "uv.lock"
    inventory = licence_inventory(rules, exported, lock)
    items = open_items(inventory)
    write(tree, PROVENANCE, dumps(inventory))
    generated.append(PROVENANCE)
    if items:
        write(tree, UNRELEASABLE, unreleasable_text(items).encode())
        generated.append(UNRELEASABLE)

    sample = sample_check(tree, scanner, python)
    entries = manifest_entries(tree)
    manifest = {
        "schema": SCHEMA,
        "allowlist_sha256": sha256(allowlist.read_bytes()),
        "files": entries,
        "total_bytes": sum(e["size"] for e in entries),
    }
    write(tree, MANIFEST, dumps(manifest))
    expected = set(exported) | set(generated) | {MANIFEST}
    findings = scan_tree(tree, expected, scanner, rules)
    findings += sample.pop("findings", [])
    # Licence and provenance files every public tree must carry (P05, SOURCES.md).
    findings += [
        {"kind": "missing_licence_file", "path": r["path"], "match": r["reason"]}
        for r in rules.get("required_files", [])
        if r["path"] not in exported
    ]
    findings += generated_blocks(tree)

    blocked = []
    if findings:
        blocked.append(f"{len(findings)} leak-scan findings")
    if sample["status"] == "failed":
        blocked.append("sample database could not be rebuilt identically")
    if items and not allow_unreleasable:
        blocked.append(f"{len(items)} unresolved licence or provenance items")
    if blocked:
        status = "blocked"
    elif items:
        status = "NOT RELEASABLE (override --allow-unreleasable)"
    else:
        status = "releasable"
    report = {
        "schema": SCHEMA + "-report",
        "status": status,
        "blocked": blocked,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "source": src_info,
        "allowlist": str(allowlist),
        "counts": {
            "candidates": len(files),
            "exported": copied,
            "generated": len(generated) + 1,
            "files_in_tree": len(entries) + 1,
            "bytes": manifest["total_bytes"] + (tree / MANIFEST).stat().st_size,
            "excluded": sum(len(v) for v in excluded.values()),
        },
        "manifest_sha256": sha256((tree / MANIFEST).read_bytes()),
        "excluded": {k: sorted(v) for k, v in sorted(excluded.items())},
        "unresolved": items,
        "licences": {
            "components": inventory["components"],
            "dependencies_unknown": [
                d["name"] for d in inventory["dependencies"] if not d["licence"]
            ],
            "dependencies": len(inventory["dependencies"]),
        },
        "findings": findings,
        "findings_by_kind": count_by(findings, "kind"),
        "sample_database": sample,
        "link_warnings": link_warnings(tree, set(exported) | set(generated)),
        "databases": "none in the tree; the sample database is rebuilt by `lexscope.py index`, findings and acts are separate artifacts",
    }
    if status == "blocked" and not keep_blocked:
        shutil.rmtree(tree)
        report["tree"] = "removed because the export is blocked"
    else:
        report["tree"] = str(tree)
    (out / "report.json").write_text(dumps(report).decode(), encoding="utf-8")
    return report


def generated_blocks(tree):
    """Generated licence blocks in the tree that do not match tools/project.json."""
    if not (tree / project.CONFIG).is_file():
        return []
    try:
        problems = project.check(tree)
    except project.ProjectError as e:
        problems = [{"path": project.CONFIG, "block": None, "problem": str(e)}]
    return [
        {
            "kind": "generated_block_stale",
            "path": p["path"],
            "match": f"{p['block']}: {p['problem']}",
        }
        for p in problems
    ]


def manifest_entries(tree):
    entries = []
    for p in sorted(tree.rglob("*")):
        if p.is_file() and not p.is_symlink() and p.name != MANIFEST:
            data = p.read_bytes()
            entries.append(
                {
                    "path": p.relative_to(tree).as_posix(),
                    "size": len(data),
                    "sha256": sha256(data),
                }
            )
    return entries


def count_by(rows, key):
    out = {}
    for r in rows:
        out[r[key]] = out.get(r[key], 0) + 1
    return dict(sorted(out.items()))


def dumps(obj):
    return (
        json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    ).encode()


def unreleasable_text(items):
    lines = [
        "NOT RELEASABLE. This tree was exported with --allow-unreleasable for a local test.",
        "Open licence and provenance items:",
        "",
    ]
    lines += [f"- {i['item']}" for i in items]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- run outside the tree

AUDIT_HOOK = """
import os, sys
_F = [p for p in os.environ.get("EXPORT_FORBID", "").split(os.pathsep) if p]
_A = [p for p in os.environ.get("EXPORT_ALLOW", "").split(os.pathsep) if p]
_LOG = os.environ.get("EXPORT_AUDIT_LOG")
_busy = [False]
def _under(p, roots):
    return any(p == r or p.startswith(r.rstrip(os.sep) + os.sep) for r in roots)
def _bad(p):
    if isinstance(p, int) or p is None:
        return None
    try:
        p = os.path.abspath(os.fsdecode(p))
    except Exception:
        return None
    for q in (p, os.path.realpath(p)):
        if _under(q, _F) and not _under(q, _A):
            return q
    return None
def _hook(event, args):
    if _busy[0] or not _LOG or not args:
        return
    if event in ("open", "os.listdir", "os.scandir", "sqlite3.connect", "os.chdir"):
        hit = _bad(args[0])
    elif event == "subprocess.Popen":
        hit = _bad(args[0]) or (_bad(args[2]) if len(args) > 2 else None)
    else:
        return
    if hit:
        _busy[0] = True
        try:
            fd = os.open(_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            os.write(fd, (event + "\\t" + hit + "\\n").encode())
            os.close(fd)
        finally:
            _busy[0] = False
sys.addaudithook(_hook)
"""


def run_outside(tree, work, source, python=None, tests=None, venv="current", uv=None):
    """Copy the tree to work/copy and run its tests and a sample search there with an
    empty HOME and an audit hook that records any access below the source's parent folder
    (the private working copy and its sibling repositories)."""
    work = Path(work)
    copy = work / "copy"
    shutil.copytree(tree, copy, symlinks=True)
    home = work / "home"
    home.mkdir()
    hook = work / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(AUDIT_HOOK, encoding="utf-8")
    log = work / "audit.log"
    source = Path(source).resolve()
    result = {"copy": str(copy), "venv": venv}
    python = python or sys.executable
    if venv == "uv":
        uv = uv or shutil.which("uv")
        steps = []
        ok = bool(uv)
        if ok:
            env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
            env.update(UV_OFFLINE="1", UV_PYTHON_DOWNLOADS="never", UV_NO_CONFIG="1")
            env.pop("VIRTUAL_ENV", None)
            for cmd in (
                [
                    uv,
                    "venv",
                    "--offline",
                    "--python",
                    f"{sys.version_info[0]}.{sys.version_info[1]}",
                    ".venv",
                ],
                [
                    uv,
                    "sync",
                    "--locked",
                    "--offline",
                    "--extra",
                    "audit",
                    "--extra",
                    "semantic",
                ],
            ):
                p = subprocess.run(
                    cmd,
                    cwd=copy,
                    env=env,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                steps.append(
                    {"cmd": cmd[1:], "code": p.returncode, "tail": p.stderr[-800:]}
                )
                if p.returncode:
                    ok = False
                    break
        result["uv_steps"] = steps
        if ok:
            python = str(copy / ".venv/bin/python")
        else:
            result["venv"] = "current (uv offline install failed, fallback)"
            shutil.rmtree(copy / ".venv", ignore_errors=True)
    allow = set()
    if result["venv"] != "uv":  # this interpreter and its environment may be read
        allow = {os.path.realpath(sys.prefix), os.path.realpath(sys.base_prefix)}
        allow.add(os.path.realpath(Path(python).parent.parent))
    env = clean_env(home)
    env.update(
        PYTHONPATH=str(hook),
        EXPORT_FORBID=os.pathsep.join(sorted({str(source.parent), str(source)})),
        EXPORT_ALLOW=os.pathsep.join(sorted(a for a in allow if a)),
        EXPORT_AUDIT_LOG=str(log),
    )
    env.pop("VIRTUAL_ENV", None)
    result["python"] = python

    def run(*args, timeout=1800):
        p = subprocess.run(
            [python, *args],
            cwd=copy,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return p.returncode, p.stdout, p.stderr

    code, so, se = run("-m", "unittest", *(tests or []))
    m = re.search(r"Ran (\d+) tests?", se)
    result["tests"] = {
        "code": code,
        "ran": int(m.group(1)) if m else None,
        "summary": se.strip().splitlines()[-1] if se.strip() else "",
        "tail": se[-3000:] if code else "",
    }
    db = home / "law.sqlite"
    code_i, so_i, se_i = run("lexscope.py", "--db", str(db), "index")
    code_s, so_s, se_s = run(
        "lexscope.py", "--db", str(db), "search", "wolnosc wyrazania"
    )
    try:
        hits = json.loads(so_s)
    except ValueError:
        hits = None
    result["sample_search"] = {
        "index_code": code_i,
        "code": code_s,
        "results": len(hits) if isinstance(hits, list) else None,
        "stderr": (se_i + se_s)[-1000:],
    }
    outputs = so + se + so_i + se_i + so_s + se_s
    # The interpreter may live inside the working copy (.venv); its own path in the
    # output (e.g. MCP client logs) is not a leak of the source (found in N12).
    for prefix in sorted(
        allow | {str(Path(python).parent.parent)}, key=len, reverse=True
    ):
        if prefix:
            outputs = outputs.replace(prefix, "")
    result["forbidden_access"] = (
        sorted(set(log.read_text(encoding="utf-8").splitlines()))
        if log.exists()
        else []
    )
    result["source_paths_in_output"] = sorted(
        {p for p in (str(source), str(source.parent)) if p in outputs}
    )
    result["ok"] = (
        code == 0
        and code_i == 0
        and code_s == 0
        and bool(result["sample_search"]["results"])
        and not result["forbidden_access"]
        and not result["source_paths_in_output"]
    )
    return result


# -------------------------------------------------------------------------------- CLI


def add_options(sub):
    x = sub.add_parser("export", help="clean public tree from the allowlist (N11)")
    x.add_argument("--out", type=Path, required=True, help="new or empty folder")
    x.add_argument(
        "--allowlist", type=Path, help="default: tools/export_allowlist.json"
    )
    x.add_argument("--source", type=Path, default=ROOT, help=argparse.SUPPRESS)
    x.add_argument(
        "--allow-unreleasable",
        action="store_true",
        help="local test export despite open licence items; marks the tree NOT RELEASABLE",
    )
    x.add_argument(
        "--forbid",
        action="append",
        default=[],
        help="extra string that must not appear",
    )
    x.add_argument(
        "--run-outside",
        choices=("no", "current", "uv"),
        default="no",
        help="copy the tree to a temporary folder and run its tests and a sample search"
        " there (uv: fresh offline venv, falls back to this interpreter)",
    )


def main(a):
    try:
        report = export(a.source, a.out, a.allowlist, a.allow_unreleasable, a.forbid)
    except (ExportError, OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if a.run_outside != "no" and report["status"] != "blocked":
        with tempfile.TemporaryDirectory(prefix="lexscope-export-run-") as tmp:
            report["outside"] = run_outside(
                Path(report["tree"]), tmp, a.source, venv=a.run_outside
            )
        (Path(a.out) / "report.json").write_text(
            dumps(report).decode(), encoding="utf-8"
        )
    summary = {
        k: report[k]
        for k in ("status", "blocked", "counts", "findings_by_kind", "tree")
    }
    summary["unresolved"] = [i["item"] for i in report["unresolved"]]
    summary["report"] = str(Path(a.out) / "report.json")
    if "outside" in report:
        o = report["outside"]
        summary["outside"] = {
            k: o.get(k)
            for k in ("ok", "venv", "tests", "sample_search", "forbidden_access")
        }
        summary["outside"]["tests"] = {
            k: o["tests"][k] for k in ("code", "ran", "summary")
        }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if report["status"] == "blocked":
        return 1
    if "outside" in report and not report["outside"]["ok"]:
        return 1
    return 0
