"""Loopback-only viewer. Only named, read-only endpoints are exposed."""

import json
import re
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tools.coverage_report import report
from tools.units import ro

STATIC = Path(__file__).resolve().parent.parent / "web"


class Viewer:
    def __init__(
        self, app, judgments=None, sources=None, judgments_root=None, model=None
    ):
        self.app = app
        self.root = app.root
        self.model = model  # hybrid search in the user's judgments module (N10)
        self.info = report(self.root, judgments, judgments_root=judgments_root)
        self.info["semantic"] = bool(app.finder.vectors)
        self.info["read_judgments"] = bool(judgments and sources)
        self.sources = sources
        self.judgments = judgments
        self.title_index = app.title_index  # built once, before the first request
        with closing(ro(app.links)) as con:
            self.info["edges"] = con.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        if judgments:
            self.catalog = judgments / "judgments.sqlite"
            self.shards = sorted((judgments / "fts").glob("*.sqlite"))
        # C05 side index and judgment links (JUDGMENTS.md)
        self.jindex = self.jlinks = None
        if judgments:
            from tools.search_judgments import locate_index

            self.jindex = locate_index(judgments)
            links = self.jindex / "links.sqlite" if self.jindex else None
            if links and links.exists():
                from tools.judgment_links import check, meta

                check(links, self.root)
                self.jlinks = links
                plan = json.loads(meta(links)["plan"])
                self.info["judgment_links_scope"] = plan["scope"]
        self.info["judgments_index"] = bool(self.jindex)
        self.info["judgment_links"] = bool(self.jlinks)
        # N09: the user's own judgments directory (tools/user_judgments.py)
        self.uroot = judgments_root
        if judgments_root is not None:
            from tools.user_judgments import status

            self.info["user_judgments"] = status(judgments_root)["installed"]
        self.info["judgments_model"] = bool(model and judgments_root is not None)
        self.info["judgments_mode"] = (
            "user" if judgments_root is not None else "shared" if judgments else None
        )

    def route(self, action, params):
        query = params.get("q", "").strip()
        if len(query) > 500:
            raise ValueError("Query too long")
        eli = params.get("eli", "")
        uid = params.get("id", "")
        start = int(params.get("offset", "0"))
        if not 0 <= start <= 100000000:
            raise ValueError("Invalid offset")
        if action == "info":
            if self.uroot is not None:  # the module may be installed or removed live
                from tools.coverage_report import judgments_coverage
                from tools.user_judgments import status

                self.info["user_judgments"] = status(self.uroot)["installed"]
                self.info["judgments_module"] = judgments_coverage(self.uroot)
            return self.info
        if (
            action == "explore"
        ):  # N10: same function as CLI explore and MCP explore_unit
            return self.app.explore(uid, self.uroot, bool(self.judgments))
        if action == "acts":
            return self.app.acts(query, 30, start)
        if action == "find":
            return self.app.find(
                query, 25, params.get("mode", "hybrid"), params.get("history") == "1"
            )
        if action == "contents":
            return self.app.contents(eli, params.get("label"), 100, start)
        if action == "unit":
            return self.app.unit(uid, start, 20000)
        if action == "related":
            return self.app.related(eli, 20, start, params.get("relation"))
        if action == "version" and self.info["versions"]["available"]:
            return self.app.version(eli)
        if action == "references" and self.info["references"]["available"]:
            return self.app.references(
                uid,
                params.get("direction", "both"),
                20,
                start,
                params.get("status") or None,
            )
        if action == "findings" and self.info["findings"]["available"]:
            return self.app.findings(
                params.get("series") or None,
                params.get("type") or None,
                params.get("status") or None,
                eli or None,
                params.get("unit") or None,
                50,
                start,
                query=query or None,
            )
        if action == "outline":
            return self.app.outline(eli)
        if action == "compare":
            return self.app.compare(params.get("a", ""), params.get("b", ""))
        if action == "limits":
            return self.app.limits(uid)
        if action == "timeline":
            return self.app.timeline(eli)
        if action == "graph":
            return self.app.graph(
                eli,
                params.get("relation") or None,
                params.get("direction") or "both",
                40,
            )
        if action == "finding" and self.info["findings"]["available"]:
            return self.app.finding(uid)
        if getattr(self, "uroot", None) is not None and action in (
            "judgments",
            "judgment",
            "unit-judgments",
        ):
            return self.user_judgments(action, query, uid, start, params)
        if action == "judgments" and self.judgments and self.jindex:
            from tools.search_judgments import find

            return find(
                self.judgments,
                query,
                index=self.jindex,
                court=params.get("court") or None,
                kind=params.get("kind") or None,
                date_from=params.get("from") or None,
                date_to=params.get("to") or None,
                source=params.get("source") or None,
                sort=params.get("sort") or "relevance",
                limit=30,
                offset=min(start, 10000),
                collapse=params.get("collapse") != "0",
            )
        if action == "judgments" and self.judgments:
            from tools.search_judgments import lookup

            return lookup(self.catalog, self.shards, query, 30)
        if action == "judgment-links" and self.jlinks:
            from tools.ids import judgment_rowid
            from tools.judgment_links import judgment_provisions

            rid = judgment_rowid(self.catalog, uid)
            return judgment_provisions(self.jlinks, rid, 200, start)
        if action == "unit-judgments" and self.jlinks:
            from tools.judgment_links import provision_judgments

            return provision_judgments(self.jlinks, uid, 20, start)
        if action == "judgment" and self.sources and self.judgments:
            from tools.ids import judgment_rowid  # judgment:<source>:<id> or number
            from tools.search_judgments import read

            raw = params.get("raw") == "1"
            rid = judgment_rowid(self.catalog, uid)
            return read(
                self.sources, self.catalog, rid, start, 20000, raw, index=self.jindex
            )
        if action in ("judgments", "unit-judgments") and not self.judgments:
            # No module configured at all: the same install instruction as CLI and MCP.
            from tools.user_judgments import HINT

            return {
                "error": "module_not_installed",
                "installed": False,
                "hint": HINT.format(root="<katalog orzeczeń>"),
            }
        if action == "notice":
            # Shared with CLI notice and MCP get_notice: an act without a local notice
            # answers available=false with a reason instead of an error (N10).
            return self.app.notice(eli, start + 1)
        if action == "notice-search" and self.info["notices"]["available"]:
            from tools.notice_index import search_notices

            return search_notices(self.root, query)
        raise ValueError("Unknown request")

    def user_judgments(self, action, query, uid, start, params):
        """Same functions as the CLI and MCP; an absent module answers with the hint."""
        from tools import user_judgments as uj

        try:
            if action == "judgments":
                return uj.search_mode(
                    self.uroot,
                    query,
                    params.get("mode") or "text",
                    self.model,
                    court=params.get("court") or None,
                    kind=params.get("kind") or None,
                    date_from=params.get("from") or None,
                    date_to=params.get("to") or None,
                    source=params.get("source") or None,
                    sort=params.get("sort") or "relevance",
                    limit=30 if params.get("mode") != "hybrid" else 25,
                    offset=min(start, 10000),
                )
            if action == "judgment":
                return uj.read(self.uroot, uid, start, 20000)
            return uj.cited_by(self.uroot, uid, 20, start)
        except uj.NotInstalled:
            return {
                "error": "module_not_installed",
                "installed": False,
                "hint": uj.HINT.format(root="<katalog orzeczeń>"),
            }
        except uj.Refused:  # e.g. an interrupted index: answered as unavailable
            raise ValueError("judgments module refused") from None


class Handler(BaseHTTPRequestHandler):
    def send(self, data, content, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
        )
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_port
        if (
            self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}")
            or self.headers.get("Sec-Fetch-Site") == "cross-site"
        ):
            self.send_error(403)
            return
        url = urlsplit(self.path)
        files = {
            "/": ("index.html", "text/html"),
            "/app.js": ("app.js", "text/javascript"),
            "/style.css": ("style.css", "text/css"),
            "/route.js": ("route.js", "text/javascript"),
        }
        if url.path in files:
            name, typ = files[url.path]
            return self.send((STATIC / name).read_bytes(), typ + "; charset=utf-8")
        if not re.fullmatch(r"/api/[a-z-]+", url.path):
            return self.send_error(404)
        try:
            params = {
                k: v[0] for k, v in parse_qs(url.query, max_num_fields=12).items()
            }
            data = self.server.viewer.route(url.path[5:], params)
            self.send(json.dumps(data, ensure_ascii=False).encode(), "application/json")
        except (ValueError, KeyError, OverflowError, sqlite3.Error, FileNotFoundError):
            self.send(b'{"error":"unavailable"}', "application/json", 400)


def run(app, judgments, sources, port, judgments_root=None, model=None):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.viewer = Viewer(app, judgments, sources, judgments_root, model)
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()
