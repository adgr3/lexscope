"""Offline search for versioned Polish legal texts."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SAMPLE = ROOT / "sample/constitution.jsonl"
DEFAULT = ROOT / "data/law.sqlite"


def fold(text):
    return "".join(
        c
        for c in unicodedata.normalize("NFD", text.casefold().replace("ł", "l"))
        if not unicodedata.combining(c)
    )


def ingest(db, source):
    db.parent.mkdir(exist_ok=True, parents=True)
    conn = sqlite3.connect(db)
    try:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='acts'").fetchone():
            raise ValueError(
                "PDF snapshot is read-only. Choose a different database for index."
            )
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS versions (
          rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, unit_key TEXT NOT NULL, eli TEXT NOT NULL,
          label TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
          revision TEXT NOT NULL, content_hash TEXT NOT NULL,
          valid_from TEXT, valid_until TEXT, UNIQUE(unit_key,revision));
        CREATE VIRTUAL TABLE IF NOT EXISTS idx USING fts5(title,label,body);
        """)
        count = 0
        with conn, source.open(encoding="utf-8") as lines:
            conn.execute("BEGIN")
            conn.execute("CREATE TEMP TABLE incoming (unit_key TEXT PRIMARY KEY)")
            for line in lines:
                row = json.loads(line)
                eli, unit, label, title, body, rev = (
                    row[k]
                    for k in ("eli", "unit", "label", "title", "text", "revision")
                )
                if (
                    not re.fullmatch(r"DU/\d{4}/\d+", eli)
                    or not re.fullmatch(r"[\w.-]+", unit)
                    or not all(v.strip() for v in (title, label, body, rev))
                ):
                    raise ValueError(f"Invalid record {count + 1}")
                key = f"{eli}/{unit}"
                conn.execute("INSERT INTO incoming VALUES (?)", (key,))
                digest = hashlib.sha256(body.encode()).hexdigest()
                uid = hashlib.sha256(
                    json.dumps([key, rev, title, label, digest]).encode()
                ).hexdigest()
                conn.execute(
                    "INSERT INTO versions(id,unit_key,eli,label,title,body,revision,content_hash) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                    (uid, key, eli, label, title, body, rev, digest),
                )
                if not count:
                    conn.execute("DELETE FROM idx")
                rid = conn.execute(
                    "SELECT rowid FROM versions WHERE id=?", (uid,)
                ).fetchone()[0]
                conn.execute(
                    "INSERT INTO idx(rowid,title,label,body) VALUES(?,?,?,?)",
                    (rid, fold(title), fold(label), fold(body)),
                )
                count += 1
            if not count:
                raise ValueError("Empty snapshot")
        return count
    finally:
        conn.close()


def read(db, sql, args):
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute(sql, args)]
        for row in rows:
            row["url"] = "https://eli.gov.pl/eli/" + row["eli"] + "/ogl"
        return rows
    finally:
        conn.close()


def search(db, query, limit=10, offset=0):
    if len(query) > 500 or not 1 <= limit <= 30 or offset < 0:
        raise ValueError("Max 500 characters, 1–30 results")
    terms = re.findall(r"\w+", fold(query))
    if not terms:
        return []
    match = " AND ".join('"' + t + '"' for t in terms)
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:  # a release acts.sqlite: leave out history acts (N02, opt-in via find)
        scoped = conn.execute(
            "SELECT 1 FROM pragma_table_info('acts') WHERE name='metadata'"
        ).fetchone()
    finally:
        conn.close()
    scope = (
        " AND NOT EXISTS (SELECT 1 FROM acts a WHERE a.eli=v.eli"
        " AND json_extract(a.metadata,'$.scope')='history')"
        if scoped
        else ""
    )
    return read(
        db,
        """SELECT v.id,v.eli,v.title,v.label,v.revision,substr(v.body,1,280) AS preview,v.unit_key
    FROM idx JOIN versions v ON v.rowid=idx.rowid WHERE idx MATCH ?"""
        + scope
        + """
    ORDER BY bm25(idx,1,20,1),v.unit_key,v.rowid LIMIT ? OFFSET ?""",
        (match, limit, offset),
    )


def fetch(db, uid):
    from tools.ids import article_key  # page:DU/y/n/pK, sample:<hex> or a bare ID

    where, args = article_key(uid)
    rows = read(db, f"SELECT * FROM versions WHERE {where}", args)
    if not rows:
        raise ValueError("Unknown version ID")
    return rows[0]


def serve(
    db,
    judgments=None,
    sources=None,
    explorer=None,
    judgments_root=None,
    model=None,
    eli_online=False,
):
    """Read-only MCP over stdio. Tools and conventions live in tools/mcp_tools.py (MCP.md).
    eli_online: eli_source may fetch from eli.gov.pl (mcp --allow-eli-online, S07)."""
    from tools.mcp_tools import build_server

    server = build_server(
        db, judgments, sources, explorer, judgments_root, model, eli_online
    )
    server.run(transport="stdio")


def build_parser():
    """The whole command line; also read by the release test of agents/install.md."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT)
    parser.add_argument("--release", type=Path)
    parser.add_argument(
        "--target",
        dest="install_target",
        type=Path,
        help="data directory of lexscope setup: read its active release at start "
        "(releases/ACTIVE), so the same command keeps working after an update (B06)",
    )
    parser.add_argument("--qwen-index", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument(
        "--embeddings",
        dest="embeddings_mode",
        choices=("off", "auto", "on"),
        help="hybrid only when a local model matches the vectors, else FTS5 with the "
        "reason (tools/embeddings.py, MODEL.md)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("index").add_argument(
        "snapshot", type=Path, nargs="?", default=SAMPLE
    )
    sub.add_parser("search").add_argument("query")
    sub.add_parser("get").add_argument("id")
    find = sub.add_parser("find")
    find.add_argument("query")
    find.add_argument(
        "--mode",
        choices=("hybrid", "text", "inflected", "semantic"),
        default="hybrid",
        help="text: all words; inflected: words with inflected forms; semantic: vectors",
    )
    find.add_argument("--limit", type=int, default=10)
    find.add_argument(
        "--history",
        action="store_true",
        help="also search acts outside the default scope (release built with --history)",
    )
    units = sub.add_parser("units")
    units.add_argument("eli")
    units.add_argument("--label")
    units.add_argument("--offset", type=int, default=0)
    units.add_argument("--limit", type=int, default=100)
    units.add_argument("--text", action="store_true", help="include unit bodies (S07)")
    unit = sub.add_parser("unit")
    unit.add_argument("id")
    unit.add_argument("--offset", type=int, default=0)
    unit.add_argument(
        "--raw",
        action="store_true",
        help="extracted text as stored (default: readable view of font_mojibake units)",
    )
    links = sub.add_parser("links")
    links.add_argument("eli")
    links.add_argument("--relation")
    links.add_argument("--offset", type=int, default=0)
    sub.add_parser("version").add_argument("eli")
    refs = sub.add_parser("refs", help="unit-level references from and to one unit")
    refs.add_argument("id")
    refs.add_argument("--direction", choices=("both", "out", "in"), default="both")
    refs.add_argument("--status")
    refs.add_argument("--limit", type=int, default=20)
    refs.add_argument("--offset", type=int, default=0)
    found = sub.add_parser("findings", help="findings catalogue (FINDINGS.md)")
    found.add_argument("--type", dest="vtype")
    found.add_argument("--eli")
    found.add_argument("--unit")
    found.add_argument("--limit", type=int, default=20)
    found.add_argument("--offset", type=int, default=0)
    found.add_argument(
        "--query", help="words in any public text of a finding, provision or act"
    )
    sub.add_parser("finding", help="one finding, full description").add_argument("id")
    # D02 views: same Explorer functions as the web reader (WEB.md)
    acts = sub.add_parser("acts", help="acts by title, abbreviation (kpa) or ELI")
    acts.add_argument("query")
    acts.add_argument("--limit", type=int, default=10)
    acts.add_argument("--offset", type=int, default=0)
    sub.add_parser("outline", help="all units of an act, compact").add_argument("eli")
    compare = sub.add_parser("compare", help="word-level diff of two units")
    compare.add_argument("a")
    compare.add_argument("b")
    sub.add_parser("limits", help="expenditure limits per year in a unit").add_argument(
        "id"
    )
    sub.add_parser("timeline", help="chronology of an act from ELI").add_argument("eli")
    graph = sub.add_parser("graph", help="an act and its nearest ELI neighbours")
    graph.add_argument("eli")
    graph.add_argument("--relation")
    graph.add_argument("--direction", choices=("in", "out", "both"), default="both")
    graph.add_argument("--limit", type=int, default=40)
    # D04: CLI twins of the MCP tools get_notice, search_notices, unit_history,
    # act_history and list_releases (MCP.md)
    notice = sub.add_parser("notice", help="consolidation notice of an act, one page")
    notice.add_argument("eli")
    notice.add_argument("--page", type=int, default=1)
    notices = sub.add_parser("notices", help="search consolidation notice pages")
    notices.add_argument("query")
    notices.add_argument("--limit", type=int, default=10)
    notices.add_argument("--offset", type=int, default=0)
    history = sub.add_parser("history", help="revisions and tombstone of one unit")
    history.add_argument("id")
    history.add_argument("--limit", type=int, default=20)
    history.add_argument("--offset", type=int, default=0)
    sub.add_parser("act-history", help="source revisions of an act").add_argument("eli")
    # N10: one unit in context, same function as web /api/explore and MCP explore_unit
    explore = sub.add_parser(
        "explore",
        help="a unit with version caveat, history, compare, graph, findings, judgments",
    )
    explore.add_argument("id")
    explore.add_argument(
        "--judgments-root", type=Path, help="your judgments directory (optional, N09)"
    )
    # S07: official ELI links; network only with --online (MCP.md, "Źródło ELI")
    source = sub.add_parser("eli-source", help="official ELI source of an act or unit")
    source.add_argument("id", help="act ELI, unit_id or fragment:<hex>")
    source.add_argument(
        "--online",
        action="store_true",
        help="fetch ELI details and HTML from eli.gov.pl and compare (off by default)",
    )
    known = sub.add_parser("releases", help="releases known to identity.sqlite")
    known.add_argument("--limit", type=int, default=50)
    known.add_argument("--offset", type=int, default=0)
    web = sub.add_parser("web")
    web.add_argument("--judgments", type=Path)
    web.add_argument("--sources", type=Path)
    web.add_argument(
        "--judgments-index",
        type=Path,
        help="judgments side index (C05); default <judgments>-index beside the catalogue",
    )
    web.add_argument(
        "--judgments-root",
        type=Path,
        help="your judgments directory with _index (N09, judgments index)",
    )
    web.add_argument("--port", type=int, default=8754)
    mcp = sub.add_parser("mcp")
    mcp.add_argument("--judgments", type=Path)
    mcp.add_argument("--sources", type=Path)
    mcp.add_argument(
        "--judgments-index",
        type=Path,
        help="judgments side index (C05); default <judgments>-index beside the catalogue",
    )
    mcp.add_argument(
        "--judgments-root",
        type=Path,
        help="your judgments directory with _index (N09, judgments index)",
    )
    mcp.add_argument(
        "--allow-eli-online",
        action="store_true",
        help="let eli_source fetch from eli.gov.pl when called with online=true (S07)",
    )
    from tools import mcp_config  # N07: preview or merge a client entry (INSTALL.md)

    mcp_config.options(
        sub.add_parser("mcp-config", help="client config entry: preview, --write")
    )
    from tools import sync
    from tools.coverage_report import SECTIONS

    coverage = sub.add_parser("coverage")
    coverage.add_argument("release", type=Path)
    coverage.add_argument("--judgments", type=Path)
    coverage.add_argument(
        "--judgments-root", type=Path, help="your judgments directory (optional, N09)"
    )
    coverage.add_argument(
        "--lists",
        type=Path,
        help="ELI annual lists (YYYY.json) for denominators; default: the release's own",
    )
    coverage.add_argument("--compact", action="store_true", help="summary as in MCP")
    coverage.add_argument(
        "--section",
        action="append",
        choices=SECTIONS,
        help="with the summary, one full block (repeatable)",
    )
    sync_parser = sub.add_parser(
        "sync",
        help="user: --check/--dry-run/--yes/--status/--rollback --target D (ELI overlay,"
        " tools/overlay.py); developer build: --out DIR",
    )
    sync.options(sync_parser)
    from tools import overlay  # beta.3 U03/U04: incremental sync from ELI

    overlay.options(sync_parser)
    from tools import judgment_sources  # N08: sources, sync judgments (JUDGMENTS.md)

    judgment_sources.options(sub, sync_parser)
    from tools import user_judgments  # N09: judgments index/embed/search (JUDGMENTS.md)

    user_judgments.options(sub)
    from tools import pipeline

    pipeline.options(sub.add_parser("release", help="build, verify, diff, promote"))
    from tools import setup_plan  # N04/N05: doctor, status, setup (SETUP.md)

    setup_plan.options(sub)
    from tools import packages  # N06: signed packages (PACKAGES.md)

    packages.options(sub.add_parser("package", help="build, verify, install packages"))
    from tools import lifecycle  # B06: selftest, clients, uninstall (INSTALL.md)

    lifecycle.options(sub)
    from tools import update  # U07: program update from GitHub Releases

    update.options(sub)
    return parser


def utf8_output():
    """Redirected output is always UTF-8. On Windows Python would take the ANSI code page
    (cp1250), which has no ¹²³, so printing art. 21¹ stopped with UnicodeEncodeError.
    A console and an explicit PYTHONIOENCODING stay as they are."""
    if os.environ.get("PYTHONIOENCODING"):
        return
    for stream in (sys.stdout, sys.stderr):
        name = (getattr(stream, "encoding", None) or "").lower().replace("_", "-")
        if name in ("", "utf-8", "utf8") or stream.isatty():
            continue
        stream.reconfigure(encoding="utf-8")


def main():
    utf8_output()
    from tools import (
        judgment_sources,
        lifecycle,
        mcp_config,
        packages,
        pipeline,
        setup_plan,
        sync,
        user_judgments,
    )

    parser = build_parser()
    setup_plan.json_errors(parser)  # with --json, usage errors are one JSON object
    a = parser.parse_args(user_judgments.rewrite_alias(sys.argv[1:]))
    if a.install_target is not None and getattr(a, "target", None) is None:
        a.target = a.install_target  # setup, doctor, status, mcp-config, selftest
    if a.cmd in lifecycle.COMMANDS:
        raise SystemExit(lifecycle.main(a))
    if a.cmd == "update":
        from tools import update

        raise SystemExit(update.main(a))
    if a.cmd in setup_plan.COMMANDS:
        raise SystemExit(setup_plan.main(a))
    if a.cmd == "package":
        raise SystemExit(packages.main(a))
    if a.cmd == "sync" and getattr(a, "sync_target", None) is None:
        from tools import overlay  # user-side sync never starts the developer build

        if (code := overlay.cli(a, parser)) is not None:
            raise SystemExit(code)
    if (code := judgment_sources.dispatch(a, parser)) is not None:
        raise SystemExit(code)
    if a.cmd == "judgments":
        raise SystemExit(user_judgments.main(a))
    if a.cmd == "mcp-config":
        raise SystemExit(mcp_config.main(a, DEFAULT))
    if getattr(a, "judgments_index", None):  # read by search_judgments.locate_index
        import os

        os.environ["LEXSCOPE_JUDGMENTS_INDEX"] = str(a.judgments_index)
    if a.cmd == "release":
        raise SystemExit(pipeline.main(a))
    app = None
    if a.qwen_index and (
        a.cmd not in ("find", "mcp") or a.model or a.embeddings_mode or not a.release
    ):
        parser.error(
            "--qwen-index requires --release and find or mcp, without --model or --embeddings"
        )
    release_cmds = ("units", "find", "unit", "links", "version", "refs", "web")
    release_cmds += ("findings", "finding")
    release_cmds += ("acts", "outline", "compare", "limits", "timeline", "graph")
    release_cmds += ("notice", "notices", "history", "act-history", "releases")
    release_cmds += ("explore", "eli-source")
    if (
        a.install_target is not None
        and not a.release
        and (a.cmd in release_cmds or a.cmd == "mcp")
    ):
        # B06: an MCP entry names the installation, not a release folder; the active
        # release is read here, at every start, so an update needs no new entry
        marker = a.install_target.expanduser().absolute() / "releases" / "ACTIVE"
        a.release = pipeline.active(marker)
        if a.release is None:
            parser.exit(
                1,
                f"error: no active release in {marker.parent.parent}: install it with "
                f"lexscope.py setup --target ... (INSTALL.md)\n",
            )
    if not a.release and a.cmd in release_cmds:
        a.release = pipeline.active()  # data/releases/ACTIVE (SYNC.md), if present
    if a.release:
        a.db = a.release / "acts.sqlite"
    if a.cmd in release_cmds or (a.cmd == "mcp" and a.release):
        if not a.release:
            parser.error("Provide --release before this command")
        from tools.explorer import Explorer

        embeddings = None
        try:
            if a.embeddings_mode:  # N06: FTS5 fallback with the reason
                from tools.embeddings import open_explorer

                app, embeddings = open_explorer(a.release, a.model, a.embeddings_mode)
                print(
                    "embeddings: " + "; ".join(embeddings["reasons"]), file=sys.stderr
                )
            else:
                app = Explorer(a.release, a.model)
                if a.qwen_index:
                    if a.qwen_index.is_dir():  # lexscope-qwen-blocks-1 (B02)
                        from tools.qwen_blocks import BlockIndex as QwenIndex
                    else:
                        from tools.qwen import QwenIndex

                    app.finder.vectors = QwenIndex(a.release, a.qwen_index)
                elif a.cmd in ("find", "mcp", "web"):
                    # B05: the semantic choice stored in the installation (setup
                    # --semantic); files only, no model call before the first query
                    from tools import semantic

                    status = semantic.attach(app, a.release)
                    if status and status["problem"]:
                        print("semantic: " + status["problem"], file=sys.stderr)
        except (ValueError, OSError) as err:
            parser.exit(1, f"error: {err}\n")
        if app.finder.sync_warning:  # beta.3 U05: a broken overlay is ignored, visibly
            print("sync: " + app.finder.sync_warning["message"], file=sys.stderr)
        if a.cmd in release_cmds and a.cmd != "web":
            try:
                result = {
                    "units": lambda: app.contents(
                        a.eli, a.label, a.limit, a.offset, a.text
                    ),
                    "find": lambda: app.find(a.query, a.limit, a.mode, a.history),
                    "unit": lambda: app.unit(a.id, a.offset, raw=a.raw),
                    "links": lambda: app.related(
                        a.eli, offset=a.offset, relation=a.relation
                    ),
                    "version": lambda: app.version(a.eli),
                    "refs": lambda: app.references(
                        a.id, a.direction, a.limit, a.offset, a.status
                    ),
                    "findings": lambda: app.findings(
                        None,  # no series filter: a public record has no series (S04)
                        a.vtype,
                        None,  # no status filter: a public record has one label (S03)
                        a.eli,
                        a.unit,
                        a.limit,
                        a.offset,
                        query=a.query,
                    ),
                    "finding": lambda: app.finding(a.id),
                    "acts": lambda: app.acts(a.query, a.limit, a.offset),
                    "outline": lambda: app.outline(a.eli),
                    "compare": lambda: app.compare(a.a, a.b),
                    "limits": lambda: app.limits(a.id),
                    "timeline": lambda: app.timeline(a.eli),
                    "graph": lambda: app.graph(a.eli, a.relation, a.direction, a.limit),
                    "notice": lambda: app.notice(a.eli, a.page),
                    "notices": lambda: app.notices(a.query, a.limit, a.offset),
                    "history": lambda: app.unit_history(a.id, a.limit, a.offset),
                    "act-history": lambda: app.act_history(a.eli),
                    "releases": lambda: app.releases(a.limit, a.offset),
                    "explore": lambda: app.explore(a.id, a.judgments_root),
                    "eli-source": lambda: app.eli_source(a.id, a.online),
                }[a.cmd]()
            except ValueError as err:
                parser.exit(1, f"error: {err}\n")
            if embeddings and a.cmd == "find":
                result["embeddings"] = embeddings
            if a.cmd == "find" and result.get("fallback"):  # S08: visible, on stderr
                print("note: " + result["fallback"], file=sys.stderr)
            warned = (
                (result.get("sync") or {}).get("warning") if a.cmd == "find" else None
            )
            if warned:
                print("note: " + warned["message"], file=sys.stderr)
            if a.cmd == "find" and result.get("address"):
                print("note: " + result["address"]["note"], file=sys.stderr)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
    if a.cmd == "web":
        from tools.viewer import run

        return run(app, a.judgments, a.sources, a.port, a.judgments_root, a.model)
    if a.cmd == "coverage":
        from tools.coverage_report import report

        if a.compact or a.section:  # same summary as MCP get_coverage
            from tools.records import coverage as summary

            result = summary(
                a.release,
                a.judgments,
                tuple(a.section or ()),
                a.judgments_root,
                a.lists,
            )
        else:
            result = report(a.release, a.judgments, a.lists, a.judgments_root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if a.cmd == "sync":
        sync.sync(a)
        if a.notices:
            from tools.notices import fetch as fetch_notices

            fetch_notices(a.out)
        if a.index:
            from tools.prepare import prepare

            prepare(a)
        return
    if a.cmd == "index":
        print(ingest(a.db, a.snapshot))
    elif not a.db.exists():
        parser.error("Run index first")
    elif a.cmd == "mcp":
        serve(
            a.db, a.judgments, a.sources, app, a.judgments_root, a.model,
            a.allow_eli_online,
        )  # fmt: skip
    else:
        try:
            result = search(a.db, a.query) if a.cmd == "search" else fetch(a.db, a.id)
        except ValueError as err:
            parser.exit(1, f"error: {err}\n")
        except sqlite3.OperationalError:
            parser.exit(
                1,
                f"error: {a.db} has no sample index (search/get read the bundled sample;"
                " a release in format lite-1 has none): use find and unit\n",
            )
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
