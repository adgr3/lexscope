"""Stable act and unit identities with separate source revisions (UNITS.md, "Tożsamość").

identity.sqlite sits next to units.sqlite and never changes it, so lookup.sqlite and the
vectors (keyed by units.sqlite rowid and its SHA-256) stay valid. Built from scratch, or
from the previous release's identity.sqlite plus its units.sqlite (for text similarity).
"""

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from tools.units import ro, segmenter

SCHEME = "lexscope-identity-v1"
SEGMENTER = "units-v1"  # default; units.sqlite records its own in meta (tools/units.py)
HEADING = re.compile(
    r"^\s*[<\[]?(?:Art\.|§)[ \t\xa0]*[0-9]+[^\s.]*(?:[–—-][0-9]+[^\s.]*)?\.\s*"
)
SUPERSCRIPT = str.maketrans({c: "^" + str(i) for i, c in enumerate("⁰¹²³⁴⁵⁶⁷⁸⁹")})
MIN_CONTENT = 30  # shorter texts such as "(uchylony)" never prove identity alone
RENUMBER = 0.85  # neighbourhood similarity that carries an ID to a new label
POSSIBLE = 0.5  # below RENUMBER: new ID, old unit records a possible successor

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE releases(release TEXT PRIMARY KEY, ordinal INTEGER UNIQUE NOT NULL,
  previous TEXT, units_sha256 TEXT NOT NULL);
CREATE TABLE acts(eli TEXT PRIMARY KEY, standard_eli INTEGER NOT NULL,
  first_release TEXT NOT NULL, last_release TEXT NOT NULL);
CREATE TABLE revisions(revision_id TEXT PRIMARY KEY, eli TEXT NOT NULL,
  pdf_sha256 TEXT NOT NULL, text_sha256 TEXT NOT NULL, source TEXT NOT NULL,
  kind TEXT, segmenter TEXT NOT NULL, first_release TEXT NOT NULL,
  fetched TEXT, valid_from TEXT, valid_until TEXT, validity_basis TEXT);
CREATE TABLE release_revisions(release TEXT NOT NULL, eli TEXT NOT NULL,
  revision_id TEXT NOT NULL, PRIMARY KEY(release, eli));
CREATE TABLE units(unit_id TEXT PRIMARY KEY, eli TEXT NOT NULL, slug TEXT NOT NULL,
  ordinal INTEGER NOT NULL, first_release TEXT NOT NULL, first_revision TEXT NOT NULL,
  retired_release TEXT, retired_revision TEXT, successor TEXT, successor_similarity REAL,
  UNIQUE(eli, slug, ordinal));
CREATE TABLE unit_revisions(unit_id TEXT NOT NULL, revision_id TEXT NOT NULL,
  fragment_id TEXT NOT NULL, label TEXT NOT NULL, seq INTEGER NOT NULL,
  content_sha256 TEXT NOT NULL, match TEXT NOT NULL, confidence REAL NOT NULL,
  valid_from TEXT, valid_until TEXT,
  PRIMARY KEY(unit_id, revision_id), UNIQUE(revision_id, seq));
"""
INDEXES = """
CREATE INDEX by_fragment ON unit_revisions(fragment_id);
CREATE INDEX by_act ON units(eli);
"""
HISTORY = (
    "releases",
    "acts",
    "revisions",
    "release_revisions",
    "units",
    "unit_revisions",
)


def slug(label):
    """URL-safe form of a display label. Not unique; the ordinal disambiguates."""
    text = re.sub(r"^Art\.\s*", "art-", label)
    text = re.sub(r"^§\s*", "par-", text).translate(SUPERSCRIPT)
    text = unicodedata.normalize("NFKD", text.replace("ł", "l").replace("Ł", "L"))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("[", "^").replace("]", "")
    return re.sub(r"[^a-z0-9^]+", "-", text).strip("-") or "unit"


def unit_id(eli, name, ordinal):
    return f"{eli}:{name}" + (f":{ordinal}" if ordinal > 1 else "")


def revision_id(eli, pdf_sha, text_sha, segmenter=SEGMENTER):
    key = f"{SCHEME}\0{eli}\0{pdf_sha}\0{text_sha}\0{segmenter}"
    return hashlib.sha256(key.encode()).hexdigest()


def content(body):
    """Body without its own heading number, whitespace collapsed. Renumbering keeps it."""
    return " ".join(HEADING.sub("", body, count=1).split())


def content_sha(body):
    return hashlib.sha256(content(body).encode()).hexdigest()


def shingles(text):
    words = text.lower().split()
    if len(words) < 3:
        return {tuple(words)}
    return {tuple(words[i : i + 3]) for i in range(len(words) - 2)}


def similarity(a, b):
    if a is None or b is None:
        return None
    x, y = shingles(content(a)), shingles(content(b))
    return len(x & y) / len(x | y) if x | y else 1.0


def match(old, new):
    """Pair units of two revisions of one act.

    old/new: lists of dicts with label, seq, sha (content_sha), body (may be None for old).
    Returns {new index: (old index, kind, confidence)} and {old index: (new index, sim)}
    for possible successors that were not trusted enough to carry the ID.
    """
    pairs, possible = {}, {}
    used = set()
    cache = {}

    def sim(i, j):
        """Jaccard of word trigrams, None without old text; sets computed once."""
        for side, k, items in (("o", i, old), ("n", j, new)):
            if (side, k) not in cache:
                body = items[k]["body"]
                cache[side, k] = None if body is None else shingles(content(body))
        x, y = cache["o", i], cache["n", j]
        if x is None or y is None:
            return None
        if min(len(x), len(y)) < POSSIBLE * max(len(x), len(y)):
            return 0.0  # sizes alone bound the Jaccard index below POSSIBLE
        return len(x & y) / len(x | y) if x | y else 1.0

    def free(items, taken):
        return [i for i in range(len(items)) if i not in taken]

    def pair_groups(key_old, key_new, kind, conf, unique=False, test=None):
        groups = defaultdict(lambda: ([], []))
        for i in free(old, used):
            groups[key_old(old[i])][0].append(i)
        for j in free(new, pairs):
            groups[key_new(new[j])][1].append(j)
        for key in sorted(groups, key=str):
            olds, news = groups[key]
            if not olds or not news or (unique and (len(olds), len(news)) != (1, 1)):
                continue
            if test and not test(key):
                continue
            for i, j in zip(olds, news, strict=False):
                pairs[j] = (i, kind, conf)
                used.add(i)

    # 1. Same label, same text (after the heading): unchanged.
    pair_groups(
        lambda u: (u["label"], u["sha"]),
        lambda u: (u["label"], u["sha"]),
        "unchanged",
        1.0,
    )
    # 2. Same non-trivial text unique on both sides under another label: renumbered.
    long_text = {
        new[j]["sha"] for j in range(len(new)) if new[j]["chars"] >= MIN_CONTENT
    }
    pair_groups(
        lambda u: u["sha"],
        lambda u: u["sha"],
        "renumbered",
        0.9,
        True,
        long_text.__contains__,
    )
    # 3. Same label (legal address), changed text: amended. A label repeated on either
    #    side is no unique address, so those pair only by similarity.
    groups = defaultdict(lambda: ([], []))
    for i in free(old, used):
        groups[old[i]["label"]][0].append(i)
    for j in free(new, pairs):
        groups[new[j]["label"]][1].append(j)
    total = Counter(u["label"] for u in old) + Counter(u["label"] for u in new)
    for label in sorted(groups):
        olds, news = groups[label]
        if not olds or not news:
            continue
        if total[label] == 2:  # one address on each side, not a repeated label
            value = similarity(old[olds[0]]["body"], new[news[0]]["body"])
            kind, conf = (
                ("amended", 0.8) if value is None or value >= 0.3 else ("replaced", 0.6)
            )
            pairs[news[0]] = (olds[0], kind, conf)
            used.add(olds[0])
            continue
        scored = sorted((-(sim(i, j) or 0), i, j) for i in olds for j in news)
        for neg, i, j in scored:
            if -neg >= POSSIBLE and i not in used and j not in pairs:
                pairs[j] = (i, "amended", round(0.8 * -neg, 3))
                used.add(i)
    # 4. Different label, similar text in the same neighbourhood: renumbered or possible.
    anchors = sorted((new[j]["seq"], old[i]["seq"]) for j, (i, _, _) in pairs.items())
    scored = []
    for j in free(new, pairs):
        before = [o for n, o in anchors if n < new[j]["seq"]]
        after = [o for n, o in anchors if n > new[j]["seq"]]
        low, high = (before[-1] if before else 0), (after[0] if after else float("inf"))
        for i in free(old, used):
            if low < old[i]["seq"] < high and new[j]["chars"] >= MIN_CONTENT:
                value = sim(i, j)
                if value is not None and value >= POSSIBLE:
                    scored.append((-value, i, j))
    for neg, i, j in sorted(scored):
        if i in used or j in pairs or i in possible:
            continue
        if -neg >= RENUMBER:
            pairs[j] = (i, "renumbered", round(0.8 * -neg, 3))
            used.add(i)
        else:
            possible[i] = (j, round(-neg, 3))
    possible = {
        i: v for i, v in possible.items() if i not in used and v[0] not in pairs
    }
    return pairs, possible


def read_manifest(root):
    with (root / "texts/manifest.jsonl").open(encoding="utf-8") as f:
        return {r["eli"]: r for r in map(json.loads, f)}


def acts_from_units(path):
    """Yield (eli, [rows]) in ELI order with rows in source order, independent of rowid."""
    with closing(ro(path)) as db:
        current, rows = None, []
        for row in db.execute(
            "SELECT id,eli,label,seq,body FROM units ORDER BY eli,seq"
        ):
            if row["eli"] != current:
                if rows:
                    yield current, rows
                current, rows = row["eli"], []
            rows.append(dict(row))
        if rows:
            yield current, rows


def fingerprint(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def build(root, previous=None, output=None, release=None):
    """Write identity.sqlite for release root. previous: earlier release directory."""
    root = Path(root)
    output = Path(output or root / "identity.sqlite")
    release = release or root.name
    manifest = read_manifest(root)
    units_sha = fingerprint(root / "units.sqlite")
    seg = segmenter(root / "units.sqlite")
    stats = defaultdict(int)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / "identity.sqlite"
        with closing(sqlite3.connect(target)) as db:
            db.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA
            )
            ordinal, prev_release = 1, None
            prev_units = None
            if previous:
                previous = Path(previous)
                source = previous / "identity.sqlite"
                if not source.exists():
                    raise ValueError(
                        f"No identity.sqlite in {previous}; build it first"
                    )
                with closing(ro(source)) as old:
                    meta = dict(old.execute("SELECT key,value FROM meta"))
                    if meta.get("scheme") != SCHEME:
                        raise ValueError("Unsupported previous identity scheme")
                    if meta["units_sha256"] != fingerprint(previous / "units.sqlite"):
                        raise ValueError(
                            "Previous identity.sqlite does not match its units.sqlite"
                        )
                    for table in HISTORY:
                        rows = old.execute(f"SELECT * FROM {table}").fetchall()
                        if rows:
                            marks = ",".join("?" * len(rows[0]))
                            db.executemany(
                                f"INSERT INTO {table} VALUES({marks})", map(tuple, rows)
                            )
                prev_release = meta["release"]
                if db.execute(
                    "SELECT 1 FROM releases WHERE release=?", (release,)
                ).fetchone():
                    raise ValueError(f"Release {release} is already in the history")
                ordinal = (
                    1 + db.execute("SELECT max(ordinal) FROM releases").fetchone()[0]
                )
                prev_units = previous / "units.sqlite"
            db.execute(
                "INSERT INTO releases VALUES(?,?,?,?)",
                (release, ordinal, prev_release, units_sha),
            )
            seen = set()
            old_bodies = closing(ro(prev_units)) if prev_units else None
            with old_bodies or closing(sqlite3.connect(":memory:")) as bodies:
                for eli, rows in acts_from_units(root / "units.sqlite"):
                    seen.add(eli)
                    add_act(
                        db,
                        bodies if prev_units else None,
                        release,
                        prev_release,
                        manifest,
                        eli,
                        rows,
                        stats,
                        seg,
                    )
            # Acts without extracted text (file is null) have no units, as verify expects.
            if seen != {e for e, r in manifest.items() if r["file"]}:
                raise ValueError(
                    "units.sqlite and texts/manifest.jsonl list different acts"
                )
            db.executemany(
                "INSERT INTO meta VALUES(?,?)",
                [
                    ("scheme", SCHEME),
                    ("segmenter", seg),
                    ("release", release),
                    ("previous", prev_release),
                    ("units_sha256", units_sha),
                ],
            )
            db.executescript(INDEXES)
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Integrity check failed")
            stats.update(
                zip(
                    ("units_total", "retired_total", "fragments_total"),
                    db.execute(
                        "SELECT (SELECT count(*) FROM units),(SELECT count(*) FROM units WHERE retired_release IS NOT NULL),(SELECT count(*) FROM unit_revisions)"
                    ).fetchone(),
                    strict=True,
                )
            )
        if output.exists():
            shutil.copy2(output, output.with_name(output.name + ".bak"))
        target.replace(output)
    return {"release": release, "previous": prev_release, **dict(sorted(stats.items()))}


def add_act(
    db, bodies, release, prev_release, manifest, eli, rows, stats, seg=SEGMENTER
):
    doc = manifest.get(eli)
    if doc is None:
        raise ValueError(f"{eli} missing from texts/manifest.jsonl")
    check = hashlib.sha256()
    for r in rows:
        check.update(r["body"].encode())
    if check.hexdigest() != doc["sha256"]:
        raise ValueError(f"Units of {eli} do not concatenate to the manifest text")
    rev = revision_id(eli, doc["pdf_sha256"], doc["sha256"], seg)
    known = db.execute("SELECT 1 FROM revisions WHERE revision_id=?", (rev,)).fetchone()
    if not known:
        db.execute(
            "INSERT INTO revisions(revision_id,eli,pdf_sha256,text_sha256,source,kind,segmenter,first_release) VALUES(?,?,?,?,?,?,?,?)",
            (
                rev,
                eli,
                doc["pdf_sha256"],
                doc["sha256"],
                doc["src"],
                doc.get("kind"),
                seg,
                release,
            ),
        )
    db.execute("INSERT INTO release_revisions VALUES(?,?,?)", (release, eli, rev))
    if db.execute("SELECT 1 FROM acts WHERE eli=?", (eli,)).fetchone():
        db.execute("UPDATE acts SET last_release=? WHERE eli=?", (release, eli))
    else:
        standard = bool(re.fullmatch(r"DU/\d{4}/\d+", eli))
        db.execute(
            "INSERT INTO acts VALUES(?,?,?,?)", (eli, standard, release, release)
        )
        stats["acts_nonstandard_eli"] += not standard
    new = [
        {**r, "sha": content_sha(r["body"]), "chars": len(content(r["body"]))}
        for r in rows
    ]
    last = db.execute(
        """SELECT rr.revision_id FROM release_revisions rr JOIN releases r USING(release)
        WHERE rr.eli=? AND rr.release<>? ORDER BY r.ordinal DESC LIMIT 1""",
        (eli, release),
    ).fetchone()
    if known and last and last[0] != rev:
        raise ValueError(f"{eli} returned to an earlier revision; not supported")
    if known:
        existing = db.execute(
            "SELECT unit_id,fragment_id,seq FROM unit_revisions WHERE revision_id=? ORDER BY seq",
            (rev,),
        ).fetchall()
        if [(f, s) for _, f, s in existing] != [(r["id"], r["seq"]) for r in rows]:
            raise ValueError(
                f"Revision {rev} of {eli} segmented differently than before"
            )
        stats["acts_same_revision"] += 1
        stats["units_carried"] += len(rows)
        return
    old, pairs, possible = [], {}, {}
    if last:
        old = [
            dict(zip(("unit_id", "fragment_id", "label", "seq", "sha"), r, strict=True))
            for r in db.execute(
                """SELECT ur.unit_id,ur.fragment_id,ur.label,ur.seq,ur.content_sha256
                FROM unit_revisions ur JOIN units u USING(unit_id)
                WHERE ur.revision_id=? AND u.retired_release IS NULL ORDER BY ur.seq""",
                (last[0],),
            )
        ]
        for u in old:
            row = None
            if bodies is not None:
                row = bodies.execute(
                    "SELECT body FROM units WHERE id=?", (u["fragment_id"],)
                ).fetchone()
            u["body"] = row[0] if row else None
        if bodies is None or any(u["body"] is None for u in old):
            stats["acts_matched_without_text"] += 1
        pairs, possible = match(old, new)
        stats["acts_changed_revision"] += 1
    else:
        stats["acts_new"] += 1
    ordinals = defaultdict(int)
    for name, top in db.execute(
        "SELECT slug,max(ordinal) FROM units WHERE eli=? GROUP BY slug", (eli,)
    ):
        ordinals[name] = top
    assigned = {}
    for j, r in enumerate(new):
        if j in pairs:
            i, kind, conf = pairs[j]
            uid = old[i]["unit_id"]
        else:
            name = slug(r["label"])
            ordinals[name] += 1
            uid = unit_id(eli, name, ordinals[name])
            kind, conf = "new", 1.0
            db.execute(
                "INSERT INTO units(unit_id,eli,slug,ordinal,first_release,first_revision) VALUES(?,?,?,?,?,?)",
                (uid, eli, name, ordinals[name], release, rev),
            )
        assigned[j] = uid
        stats["units_" + kind] += 1
        db.execute(
            "INSERT INTO unit_revisions(unit_id,revision_id,fragment_id,label,seq,content_sha256,match,confidence) VALUES(?,?,?,?,?,?,?,?)",
            (uid, rev, r["id"], r["label"], r["seq"], r["sha"], kind, conf),
        )
    matched = {i for i, _, _ in pairs.values()}
    for i, u in enumerate(old):
        if i in matched:
            continue
        succ, sim = possible.get(i, (None, None))
        db.execute(
            "UPDATE units SET retired_release=?,retired_revision=?,successor=?,successor_similarity=? WHERE unit_id=?",
            (release, rev, assigned.get(succ), sim, u["unit_id"]),
        )
        stats["units_retired"] += 1


def meta(path):
    with closing(ro(path)) as db:
        return dict(db.execute("SELECT key,value FROM meta"))


def describe(db, uid):
    """Fragment IDs per (unit, revision) from this identity, newest release first."""
    return db.execute(
        """SELECT ur.*, rr.release FROM unit_revisions ur
        JOIN release_revisions rr ON rr.revision_id=ur.revision_id
        JOIN releases r ON r.release=rr.release
        WHERE ur.unit_id=? ORDER BY r.ordinal DESC""",
        (uid,),
    ).fetchall()


def resolve(path, uid):
    """Map a stable unit ID or any fragment ID issued so far to this release.

    Returns None when the ID was never issued up to this release. Otherwise a dict with
    status current (fragment_id in this release), removed (tombstone) or absent (the act
    is not part of this release).
    """
    with closing(ro(path)) as db:
        release = db.execute("SELECT value FROM meta WHERE key='release'").fetchone()[0]
        unit = db.execute("SELECT * FROM units WHERE unit_id=?", (uid,)).fetchone()
        alias = None
        if unit is None:
            alias = db.execute(
                """SELECT ur.unit_id,ur.revision_id FROM unit_revisions ur
                JOIN release_revisions rr ON rr.revision_id=ur.revision_id
                JOIN releases r ON r.release=rr.release
                WHERE ur.fragment_id=? ORDER BY r.ordinal DESC LIMIT 1""",
                (uid,),
            ).fetchone()
            if alias is None:
                return None
            unit = db.execute(
                "SELECT * FROM units WHERE unit_id=?", (alias["unit_id"],)
            ).fetchone()
        history = describe(db, unit["unit_id"])
        result = {
            "unit_id": unit["unit_id"],
            "eli": unit["eli"],
            "requested": uid,
            "requested_revision": alias["revision_id"] if alias else None,
            "first_release": unit["first_release"],
        }
        here = [h for h in history if h["release"] == release]
        if here:
            h = here[0]
            return {
                **result,
                "status": "current",
                "fragment_id": h["fragment_id"],
                "revision_id": h["revision_id"],
                "label": h["label"],
                "match": h["match"],
                "confidence": h["confidence"],
            }
        last = history[0]
        result.update(
            last_release=last["release"],
            last_revision=last["revision_id"],
            last_fragment_id=last["fragment_id"],
            last_label=last["label"],
        )
        if unit["retired_release"]:
            return {
                **result,
                "status": "removed",
                "removed_in_release": unit["retired_release"],
                "removed_in_revision": unit["retired_revision"],
                "possible_successor": unit["successor"],
                "successor_similarity": unit["successor_similarity"],
            }
        return {**result, "status": "absent"}


def annotate(path, fragment_ids):
    """{fragment_id: (unit_id, revision_id, match, confidence)} for this release."""
    ids = list(dict.fromkeys(fragment_ids))
    if not ids:
        return {}
    with closing(ro(path)) as db:
        release = db.execute("SELECT value FROM meta WHERE key='release'").fetchone()[0]
        marks = ",".join("?" * len(ids))
        return {
            r[0]: tuple(r[1:])
            for r in db.execute(
                # CROSS JOIN keeps unit_revisions outer, so by_fragment is used
                # instead of scanning every revision of the release (~45 ms per find).
                f"""SELECT ur.fragment_id,ur.unit_id,ur.revision_id,ur.match,ur.confidence
                FROM unit_revisions ur CROSS JOIN release_revisions rr
                ON rr.revision_id=ur.revision_id AND rr.release=?
                WHERE ur.fragment_id IN ({marks})""",
                (release, *ids),
            )
        }


def revision(path, rev):
    with closing(ro(path)) as db:
        row = db.execute(
            "SELECT * FROM revisions WHERE revision_id=?", (rev,)
        ).fetchone()
        return dict(row) if row else None


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path, help="release directory with units.sqlite")
    p.add_argument("--previous", type=Path, help="earlier release with identity.sqlite")
    p.add_argument("--output", type=Path)
    p.add_argument("--release", help="release name (default: directory name)")
    a = p.parse_args()
    print(json.dumps(build(a.root, a.previous, a.output, a.release), indent=2))
