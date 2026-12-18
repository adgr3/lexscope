"""Publication gate, privacy layer 4 (S11): scan the real outputs, audit, check.

    python -m tools.release_gate audit --set code=TREE --set dist=DIST:data \
        [--held HELD.json] [--accept ACCEPT.json] [--forbid S] --out AUDIT.json
    python -m tools.release_gate check --audit AUDIT.json --set code=TREE --set dist=DIST:data

audit lists every file of every set (hidden ones included, symlinks never followed),
records size and SHA-256, and scans the bytes it would publish: archives are unpacked
recursively (zip, tar, tar.gz/xz/bz2, single gz/xz/bz2) into a temporary folder, every
leaf is read in chunks (UTF-8, and UTF-16 for SQLite, so free pages, FTS shadow tables,
meta tables and JSON fields are covered as raw bytes) with the scanner of
tools/public_export.py (secrets, home and absolute paths, e-mail, case numbers outside
the synthetic list, host, user and sibling-repository names, attribution outside its
place), plus: held record IDs (--held), extra strings (--forbid), file names, hidden
files, symlinks, special files, SQLite sidecars (-wal, -shm, -journal), WAL mode, free
pages, findings databases and, for any database with a findings table, the block codes
of tools/privacy_scan.py. Sets marked ":data" also get the private field names and
judgment-text markers (MARKERS_DATA) in SQLite and JSON leaves, and the configured
attribution is masked everywhere in them (package notices carry it by design).

A finding blocks unless an --accept entry names its leaf (glob), kind, the exact number of
distinct matches and the SHA-256 of their sorted list, with a reason (e.g. Constitutional
Tribunal case numbers quoted in public act texts). Any new match changes the digest and
blocks again. The audit record (lexscope-release-audit-1) holds the rules digest (this
module, the export allowlist, held IDs, accept list, forbid strings), the files with size,
SHA-256 and their own scan result, and the status.

check refuses publication (exit 1) when the audit is missing or unreadable, its status is
not clean, a file has no scan result (scan skipped), the rules changed since the audit, a
file is present that the audit does not list (unknown artefact), a listed file is missing,
or a size or SHA-256 differs. Every later change of a package needs a new audit.
"""

import argparse
import bz2
import fnmatch
import gzip
import hashlib
import json
import lzma
import os
import re
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import zipfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from tools import privacy_scan, project
from tools import public_export as pe

SCHEMA = "lexscope-release-audit-1"
RULES_VERSION = "release-gate-1"
CHUNK = 32 << 20
OVERLAP = 4096
DEPTH = 4
HIDDEN_OK = {".gitignore", ".gitattributes", ".github"}
# Private record fields, internal statuses and judgment-text markers: never in public data.
MARKERS_DATA = (
    "needs_review",
    "confirmed",
    "observation",
    "source_ref",
    "source_refs",
    "source_revision",
    "series",
    "also_in",
    "discovery_method",
    "review_type",
    "case_law",
    "case_law_analysis",
    "private@",
    "UZASADNIENIE",
    "W IMIENIU RZECZYPOSPOLITEJ POLSKIEJ",
    "Sygn. akt",
)
SIDECAR = re.compile(r"-(?:wal|shm|journal)\Z", re.IGNORECASE)


class GateError(Exception):
    pass


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def literal_rx(strings):
    strings = sorted({s for s in strings if s}, key=len, reverse=True)
    if not strings:
        return None
    alt = "|".join(map(re.escape, strings))
    return re.compile(r"(?<![\w-])(?:" + alt + r")(?![\w-])", re.IGNORECASE)


def parse_set(text):
    """NAME=DIR[:data] -> (name, Path, data?)."""
    name, sep, rest = text.partition("=")
    if not sep or not name or "/" in name:
        raise GateError(f"--set wants NAME=DIR[:data], got {text!r}")
    data = rest.endswith(":data")
    return name, Path(rest[: -len(":data")] if data else rest), data


def list_files(root):
    """(relative POSIX path, kind) of everything under root; symlinks are not followed."""
    out = []
    for top, dirs, names in os.walk(root, followlinks=False):
        for n in sorted(dirs + names):
            p = Path(top) / n
            rel = p.relative_to(root).as_posix()
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                out.append((rel, "symlink"))
                if n in dirs:
                    dirs.remove(n)
            elif stat.S_ISREG(st.st_mode):
                out.append((rel, "file"))
            elif not stat.S_ISDIR(st.st_mode):
                out.append((rel, "special"))
    return sorted(out)


# ---------------------------------------------------------------------------- unpacking


def archive_kind(path):
    with open(path, "rb") as f:
        head = f.read(512)
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if head.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00")) or (
        len(head) > 262 and head[257:262] == b"ustar"
    ):
        return "compressed_or_tar"
    return None


def unpack(path, dest):
    """Unpack one archive into dest. Returns problems (unsafe members) as findings."""
    problems = []
    kind = archive_kind(path)
    if kind == "zip":
        with zipfile.ZipFile(path) as z:
            for i in z.infolist():
                mode = i.external_attr >> 16
                if stat.S_ISLNK(mode):
                    problems.append(("symlink", i.filename))
                    continue
                if i.is_dir():
                    continue
                target = safe_target(dest, i.filename)
                if target is None:
                    problems.append(("archive_unsafe_member", i.filename))
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(i) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, CHUNK)
        return problems
    try:
        with tarfile.open(path, mode="r:*") as t:
            for m in t:
                if m.issym() or m.islnk():
                    problems.append(("symlink", m.name))
                    continue
                if m.isdir():
                    continue
                if not m.isfile():
                    problems.append(("special_file", m.name))
                    continue
                target = safe_target(dest, m.name)
                if target is None:
                    problems.append(("archive_unsafe_member", m.name))
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with t.extractfile(m) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, CHUNK)
        return problems
    except tarfile.ReadError:
        pass
    with open(path, "rb") as f:
        head = f.read(6)
    opener = (
        gzip.open
        if head.startswith(b"\x1f\x8b")
        else bz2.open
        if head.startswith(b"BZh")
        else lzma.open
    )
    dest.mkdir(parents=True, exist_ok=True)
    with opener(path, "rb") as src, open(dest / "(decompressed)", "wb") as out:
        shutil.copyfileobj(src, out, CHUNK)
    return problems


def safe_target(dest, name):
    parts = Path(name).parts
    if not parts or Path(name).is_absolute() or ".." in parts:
        return None
    return dest.joinpath(*parts)


# ----------------------------------------------------------------------------- scanning


class Gate:
    def __init__(self, held=(), forbid=(), source=pe.ROOT, allowlist=pe.ALLOWLIST):
        self.rules = pe.load_allowlist(allowlist)
        self.scanner = pe.Scanner(self.rules, forbid, source)
        self.held = literal_rx(held)
        self.data_markers = literal_rx(MARKERS_DATA)
        self.leaves = 0
        cfg = None
        if source is not None and (Path(source) / project.CONFIG).is_file():
            cfg = project.load(source)
        self.attribution = project.scanner_rules(cfg)["mask"] if cfg else []
        if cfg:  # "github.com/account/repo" without the scheme
            self.attribution += [
                m.split("://", 1)[1] for m in self.attribution if "://" in m
            ]

    # -- one leaf -------------------------------------------------------------------

    def text_hits(self, text, where, data):
        hits = []
        if data:
            for value in self.attribution:
                text = text.replace(value, " " * len(value))
        for h in self.scanner.text(text, where):
            hits.append((h["kind"], str(h["match"])))
        if self.held:
            hits += [("held_id", m.group(0)) for m in self.held.finditer(text)]
        return hits

    def leaf(self, path, where, data):
        """Findings of one regular file (not an archive): list of (kind, match)."""
        hits = []
        name = where.rsplit("!", 1)[-1]
        hits += [(k, f"name: {m}") for k, m in self.text_hits(name, name, False)]
        if pe.FINDINGS_NAME.search(where):
            hits.append(("findings_database", "name"))
        if SIDECAR.search(name):
            hits.append(("sqlite_sidecar", name))
        with open(path, "rb") as f:
            magic = f.read(16)
        is_sqlite = magic == pe.SQLITE_MAGIC
        strict = data and (is_sqlite or name.endswith((".json", ".jsonl")))
        encodings = ["utf-8"] + (["utf-16-le", "utf-16-le@1"] if is_sqlite else [])
        rel = scanner_path(where)
        with open(path, "rb") as f:
            prev = b""
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                buf = prev + chunk
                if is_sqlite and pe.FINDINGS_TABLE.search(buf):
                    hits.append(("findings_database", "findings table"))
                for enc in encodings:
                    raw = buf[1:] if enc.endswith("@1") else buf
                    text = raw.decode(enc.split("@")[0], "replace")
                    hits += self.text_hits(text, rel, data)
                    if strict:
                        hits += [
                            ("private_field_or_judgment_marker", m.group(0))
                            for m in self.data_markers.finditer(text)
                        ]
                prev = chunk[-OVERLAP:]
        if is_sqlite:
            hits += sqlite_checks(path)
        return hits

    # -- a tree, recursively ----------------------------------------------------------

    def walk(self, root, prefix, data, work, depth=0):
        """{leaf: [(kind, match)]} for everything under root (a folder)."""
        out = {}
        entries = list_files(root)
        names = {rel for rel, _ in entries}
        for rel, kind in entries:
            where = f"{prefix}{rel}"
            hits = out.setdefault(where, [])
            if any(p.startswith(".") and p not in HIDDEN_OK for p in rel.split("/")):
                hits.append(("hidden_file", rel))
            if kind != "file":
                hits.append((kind if kind == "symlink" else "special_file", rel))
                continue
            p = root / rel
            if SIDECAR.search(rel) is None and (
                f"{rel}-wal" in names or f"{rel}-shm" in names
            ):
                hits.append(("sqlite_sidecar", f"{rel} has -wal/-shm next to it"))
            if archive_kind(p):
                if depth >= DEPTH:
                    hits.append(("archive_too_deep", str(depth)))
                    continue
                inner = Path(tempfile.mkdtemp(dir=work))
                try:
                    try:
                        problems = unpack(p, inner)
                    except (OSError, EOFError, ValueError, zipfile.BadZipFile) as e:
                        hits.append(("archive_unreadable", type(e).__name__))
                        continue
                    hits += problems
                    out.update(self.walk(inner, f"{where}!", data, work, depth + 1))
                finally:
                    shutil.rmtree(inner, ignore_errors=True)
            else:
                self.leaves += 1
                hits += self.leaf(p, where, data)
        return {k: v for k, v in out.items() if v or "!" not in k}


def scanner_path(where):
    """Path inside the set or archive, as the export scanner knows it (for the masked
    attribution in tools/project.json and generated blocks): the set name, or the one
    top folder of a source archive, is dropped when that gives such a path."""
    inner = where.rsplit("!", 1)[-1]
    known = {project.CONFIG, *project.GENERATED}
    for cand in (inner, inner.split("/", 1)[-1]):
        if cand in known:
            return cand
    return inner.split("/", 1)[-1] if "!" not in where else inner


def sqlite_checks(path):
    hits = []
    with open(path, "rb") as f:
        header = f.read(100)
    if len(header) >= 20 and (header[18] == 2 or header[19] == 2):
        hits.append(("sqlite_wal_mode", "header"))
    try:
        uri = f"file:{Path(path).resolve()}?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            if free:
                hits.append(("sqlite_free_pages", str(free)))
            tables = {
                n
                for (n,) in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
    except sqlite3.DatabaseError as e:
        return hits + [("sqlite_unreadable", type(e).__name__)]
    if "findings" in tables:
        result = privacy_scan.scan_db(path)
        for h in result["hits"]:
            if privacy_scan.CODES.get(h["code"]) == "block":
                hits.append(
                    ("privacy_scan_block", f"{h['table']}.{h['column']}:{h['code']}")
                )
    return hits


def group(hits):
    """{(leaf, kind): sorted distinct matches}."""
    out = {}
    for leaf, items in hits.items():
        for kind, match in items:
            out.setdefault((leaf, kind), set()).add(match)
    return {k: sorted(v) for k, v in sorted(out.items())}


def digest(matches):
    return hashlib.sha256("\n".join(matches).encode()).hexdigest()


def judge(groups, accept):
    """(blocking, accepted) lists of finding groups."""
    blocking, accepted = [], []
    for (leaf, kind), matches in groups.items():
        row = {
            "leaf": leaf,
            "kind": kind,
            "distinct": len(matches),
            "sha256": digest(matches),
        }
        rule = next(
            (
                a
                for a in accept
                if a["kind"] == kind
                and fnmatch.fnmatchcase(leaf, a["leaf"])
                and a["distinct"] == row["distinct"]
                and a["sha256"] == row["sha256"]
            ),
            None,
        )
        if rule:
            accepted.append(dict(row, reason=rule["reason"]))
        else:
            blocking.append(dict(row, matches=matches[:50]))
    return blocking, accepted


def load_accept(path):
    if path is None:
        return []
    rows = json.loads(Path(path).read_text(encoding="utf-8"))
    for a in rows:
        if not all(a.get(k) for k in ("leaf", "kind", "sha256", "reason")) or not (
            isinstance(a.get("distinct"), int)
        ):
            raise GateError(
                f"accept entry needs leaf, kind, distinct, sha256, reason: {a}"
            )
    return rows


def load_held(path):
    if path is None:
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    ids = data.get("held", data) if isinstance(data, dict) else data
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise GateError(f"{path}: expected a list of IDs or {{'held': [...]}}")
    return ids


def rules_digest(held, accept, forbid, allowlist=pe.ALLOWLIST):
    h = hashlib.sha256()
    for part in (
        RULES_VERSION,
        Path(__file__).read_bytes(),
        Path(allowlist).read_bytes(),
        json.dumps(sorted(held)),
        json.dumps(accept, sort_keys=True),
        json.dumps(sorted(forbid)),
    ):
        h.update(part if isinstance(part, bytes) else part.encode())
        h.update(b"\0")
    return h.hexdigest()


# ------------------------------------------------------------------------ audit, check


def inventory(sets):
    files = {}
    for name, root, _ in sets:
        if not root.is_dir():
            raise GateError(f"set {name}: {root} is not a folder")
        for rel, kind in list_files(root):
            if kind == "file":
                p = root / rel
                files[f"{name}/{rel}"] = {
                    "size": p.stat().st_size,
                    "sha256": sha_file(p),
                }
            else:
                files[f"{name}/{rel}"] = {"kind": kind}
    return files


def audit(sets, held=(), accept=(), forbid=(), source=pe.ROOT, work=None):
    gate = Gate(held, forbid, source)
    files = inventory(sets)
    hits = {}
    with tempfile.TemporaryDirectory(prefix="lexscope-gate-", dir=work) as tmp:
        for name, root, data in sets:
            hits.update(gate.walk(root, f"{name}/", data, Path(tmp)))
    blocking, accepted = judge(group(hits), list(accept))
    by_file = {}
    for row in blocking:
        top = row["leaf"].split("!", 1)[0]
        by_file[top] = by_file.get(top, 0) + 1
    for path, entry in files.items():
        entry["scan"] = {
            "status": "blocked" if by_file.get(path) or "kind" in entry else "clean",
            "blocking": by_file.get(path, 0),
        }
    return {
        "schema": SCHEMA,
        "rules_version": RULES_VERSION,
        "rules_sha256": rules_digest(held, list(accept), forbid),
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "sets": {name: {"data": data} for name, _, data in sets},
        "status": "blocked" if blocking or by_file else "clean",
        "leaves_scanned": gate.leaves,
        "files": files,
        "blocking": blocking,
        "accepted": accepted,
    }


def check(audit_path, sets, held=(), accept=(), forbid=()):
    """Reasons to refuse publication; an empty list means the files match the audit."""
    try:
        record = json.loads(Path(audit_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"audit missing or unreadable: {type(e).__name__}"]
    if record.get("schema") != SCHEMA:
        return ["audit has an unknown schema"]
    problems = []
    if record.get("status") != "clean" or record.get("blocking"):
        problems.append(f"audit status is {record.get('status')!r}, not clean")
    if record.get("rules_sha256") != rules_digest(held, list(accept), forbid):
        problems.append(
            "scan rules changed since the audit (or other held/accept/forbid)"
        )
    if {n for n, _, _ in sets} != set(record.get("sets", {})) or any(
        record["sets"][n].get("data") != d for n, _, d in sets
    ):
        problems.append("sets differ from the audit")
    audited = record.get("files") or {}
    now = inventory(sets)
    for path in sorted(set(now) - set(audited)):
        problems.append(f"unknown artefact (not audited): {path}")
    for path in sorted(set(audited) - set(now)):
        problems.append(f"audited file missing: {path}")
    for path in sorted(set(now) & set(audited)):
        a, n = audited[path], now[path]
        if (a.get("scan") or {}).get("status") != "clean":
            problems.append(f"scan skipped or not clean: {path}")
        if (a.get("size"), a.get("sha256")) != (n.get("size"), n.get("sha256")):
            problems.append(f"changed after the audit: {path}")
    return problems


# --------------------------------------------------------------------------------- CLI


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="python -m tools.release_gate", description=__doc__
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("audit", "check"):
        p = sub.add_parser(name)
        p.add_argument("--set", dest="sets", action="append", required=True)
        p.add_argument("--held", type=Path)
        p.add_argument("--accept", type=Path)
        p.add_argument("--forbid", action="append", default=[])
        if name == "audit":
            p.add_argument("--out", type=Path, required=True)
            p.add_argument("--work", type=Path, help="temporary folder for unpacking")
        else:
            p.add_argument("--audit", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        sets = [parse_set(s) for s in a.sets]
        held, accept = load_held(a.held), load_accept(a.accept)
        if a.cmd == "audit":
            record = audit(sets, held, accept, a.forbid, work=a.work)
            a.out.write_text(
                json.dumps(record, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            summary = {
                k: record[k] for k in ("status", "rules_version", "leaves_scanned")
            }
            summary["files"] = len(record["files"])
            summary["blocking"] = [
                {k: r[k] for k in ("leaf", "kind", "distinct")}
                for r in record["blocking"]
            ]
            summary["accepted"] = len(record["accepted"])
            print(json.dumps(summary, ensure_ascii=False, indent=1))
            return 0 if record["status"] == "clean" else 1
        problems = check(a.audit, sets, held, accept, a.forbid)
        print(
            json.dumps(
                {
                    "publish": "allowed" if not problems else "refused",
                    "problems": problems,
                },
                ensure_ascii=False,
                indent=1,
            )
        )
        return 1 if problems else 0
    except (GateError, pe.ExportError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
