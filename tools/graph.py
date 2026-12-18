"""Neighbourhood of one act from ELI relations (D03), shared by CLI, MCP and web.

An edge is one ELI relation as stored in relations.sqlite: the act whose ELI
record lists it (source) points at the act it names (target). Seen from the
centre act, "out" edges come from its own ELI record and "in" edges come from
the records of other acts. Duplicate rows (same source, relation, target with
different article notes) form one edge. Neighbours are capped: the cap is
shared round-robin between (direction, relation) groups, newest first inside a
group, so a code with hundreds of amendments still shows every relation type.
"""

import sqlite3
from contextlib import closing

DIRECTIONS = ("in", "out", "both")
MAX_LIMIT = 200


def eli_url(eli):
    return "https://eli.gov.pl/eli/" + eli + "/ogl"


def _year(eli, published):
    if published:
        return int(published[:4])
    parts = eli.split("/")
    return int(parts[1]) if len(parts) > 2 and parts[1].isdigit() else None


def _node(row, local):
    return {
        "eli": row["eli"],
        "title": row["title"],
        "year": _year(row["eli"], row["published"]),
        "published": row["published"],
        "type": row["kind"],
        "local": row["eli"] in local,
        "url": eli_url(row["eli"]),
    }


def graph(links, eli, relation=None, direction="both", limit=40, local=()):
    """links: relations.sqlite; local: ELIs with text in the release."""
    if direction not in DIRECTIONS:
        raise ValueError("Expected direction in, out or both")
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"Expected limit 1–{MAX_LIMIT}")
    db = sqlite3.connect(f"file:{links}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    with closing(db):
        centre = db.execute("SELECT * FROM nodes WHERE eli=?", (eli,)).fetchone()
        if centre is None:
            raise ValueError(f"Unknown ELI {eli}")
        rows = db.execute(
            """SELECT e.src,e.rel,e.dst,min(e.event_date) AS date,
            CASE WHEN e.src=? THEN 'out' ELSE 'in' END AS direction
            FROM edges e WHERE (e.src=? OR e.dst=?) AND e.src<>e.dst
            GROUP BY e.src,e.rel,e.dst""",
            (eli, eli, eli),
        ).fetchall()
        others = {r["dst"] if r["direction"] == "out" else r["src"] for r in rows}
        found = {
            n["eli"]: n
            for n in db.execute(
                f"SELECT * FROM nodes WHERE eli IN ({','.join('?' * len(others))})",
                tuple(others),
            )
        }
    counts = {}
    for r in rows:
        counts.setdefault(r["rel"], {"in": 0, "out": 0})[r["direction"]] += 1
    groups = {}
    for r in rows:
        if relation and r["rel"] != relation:
            continue
        if direction != "both" and r["direction"] != direction:
            continue
        groups.setdefault((r["direction"], r["rel"]), []).append(r)

    def newest(r):
        n = found.get(r["dst"] if r["direction"] == "out" else r["src"])
        return (n["published"] if n else None) or "", r["src"], r["dst"]

    for g in groups.values():
        g.sort(key=newest, reverse=True)
    total = sum(len(g) for g in groups.values())
    picked, keys, depth = [], sorted(groups), 0
    while len(picked) < min(limit, total):
        for k in keys:
            if depth < len(groups[k]) and len(picked) < limit:
                picked.append(groups[k][depth])
        depth += 1
    picked.sort(key=lambda r: (r["direction"], r["rel"]))
    nodes = {eli: _node(centre, local)}
    edges = []
    for r in picked:
        other = r["dst"] if r["direction"] == "out" else r["src"]
        if other not in nodes:
            n = found.get(other)
            nodes[other] = (
                _node(n, local)
                if n
                else {
                    "eli": other,
                    "title": None,
                    "year": _year(other, None),
                    "published": None,
                    "type": None,
                    "local": other in local,
                    "url": eli_url(other),
                }
            )
        edges.append(
            {
                "source": r["src"],
                "target": r["dst"],
                "relation": r["rel"],
                "direction": r["direction"],
                "date": r["date"],
            }
        )
    return {
        "kind": "act_graph",
        "eli": eli,
        "relation": relation,
        "direction": direction,
        "limit": limit,
        "centre": nodes[eli],
        "nodes": list(nodes.values()),
        "edges": edges,
        "counts": dict(sorted(counts.items())),
        "total": total,
        "shown": len(edges),
        "truncated": total > len(edges),
        "note": (
            "Krawędź: akt, którego rekord ELI wymienia relację → akt wskazany. "
            "out: z rekordu tego aktu; in: z rekordów innych aktów. "
            "Metadane ELI, nie ocena prawna."
        ),
    }
