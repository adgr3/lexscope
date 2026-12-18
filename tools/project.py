"""Project name, author and attribution address from one file (P05).

python -m tools.project show | check | sync

tools/project.json is the only place that holds the project name, the author and the
repository address used for attribution, together with the data licence (CC BY 4.0,
owner decision of 2026-12-16). Documents carry generated blocks

    <!-- project:BLOCK -->
    text rendered from tools/project.json
    <!-- /project:BLOCK -->

in the files listed in GENERATED. `sync` re-renders them, `check` reports stale, missing
or unknown blocks. tools/packages.py renders the same blocks into the LICENSES/ notices
and writes the attribution into every CC BY package manifest; `release export` runs
`check` on the exported tree and reports the author or the address anywhere outside a
generated block (tools/public_export.py). A rename is one edit of tools/project.json
followed by `sync`.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
CONFIG = "tools/project.json"
SCHEMA = "lexscope-project-1"
BLOCK = re.compile(
    r"<!-- project:(?P<name>[a-z-]+) -->\n(?P<body>.*?)<!-- /project:(?P=name) -->",
    re.DOTALL,
)
# File (relative to the repository) -> blocks it must carry.
GENERATED = {
    "NOTICE": ("notice",),
    "README.md": ("attribution", "install"),
    "INSTALL.md": ("install",),
    "agents/install.md": ("install",),
    "SOURCES.md": ("attribution",),
    "licenses/acts.md": ("cc-by",),
    "licenses/history.md": ("cc-by",),
    "licenses/vectors.md": ("cc-by",),
    "licenses/findings.md": ("cc-by",),
}
# Never part of a configured value: they would turn the exemption into a hole.
FORBIDDEN_IN_VALUES = re.compile(r"@|/home/|/Users/|\\Users\\|[\r\n]")
DATA_KEYS = ("id", "status", "name", "name_en", "url", "deed_pl", "legalcode")
DATA_KEYS += ("scope", "scope_en", "decision")


class ProjectError(Exception):
    pass


def load(root=ROOT):
    path = Path(root) / CONFIG
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProjectError(f"{CONFIG}: {e}") from e
    if cfg.get("schema") != SCHEMA:
        raise ProjectError(f"{CONFIG}: unknown schema")
    lic = cfg.get("data_licence") or {}
    need = {
        "name": cfg.get("name"),
        "author": cfg.get("author"),
        "repository_url": cfg.get("repository_url"),
        **{f"data_licence.{k}": lic.get(k) for k in DATA_KEYS},
    }
    for key, value in need.items():
        if not isinstance(value, str) or not value.strip():
            raise ProjectError(f"{CONFIG}: {key} missing")
    for key in ("name", "author", "repository_url"):
        if FORBIDDEN_IN_VALUES.search(cfg[key]):
            raise ProjectError(f"{CONFIG}: {key} holds a path, e-mail or line break")
    url = urlparse(cfg["repository_url"])
    if url.scheme != "https" or not url.netloc or len(url.path.strip("/")) < 3:
        raise ProjectError(f"{CONFIG}: repository_url must be an https:// address")
    return cfg


def attribution(cfg):
    """The attribution line users give when they share LexScope's elaborations."""
    return f"{cfg['name']}, {cfg['author']}, {cfg['repository_url']}, CC BY 4.0"


def data_licence(cfg):
    """Manifest fields of a CC BY 4.0 package (tools/packages.py)."""
    lic = cfg["data_licence"]
    return {
        "licence_id": lic["id"],
        "licence_url": lic["url"],
        "attribution": attribution(cfg),
        "licence_scope": lic["scope"],
    }


def _fields(cfg):
    lic = cfg["data_licence"]
    return {
        "name": cfg["name"],
        "author": cfg["author"],
        "url": cfg["repository_url"],
        "line": attribution(cfg),
        "lic_name": lic["name"],
        "lic_name_en": lic["name_en"],
        "lic_url": lic["url"],
        "deed_pl": lic["deed_pl"],
        "legalcode": lic["legalcode"],
        "scope": lic["scope"],
        "scope_en": lic["scope_en"],
        "decision": lic["decision"],
    }


TEMPLATES = {
    "notice": """\
{name}'s own data elaborations (database structure, division into units, indexes,
relations, history, act embeddings/vectors) and {name}'s own findings write-ups are licensed
by {author} under the
  {lic_name_en}
  {lic_url} (deed in Polish: {deed_pl}),
{scope_en}. Owner decision of {decision}.
Opracowania danych i znaleziska {name}: {lic_name},
{scope}.

Attribution / oznaczenie: {line}
Point to the repository above and indicate whether you changed the material. Do not apply
additional terms or technical measures that restrict others under the licence.

Not covered by CC BY 4.0: the texts of normative acts and official documents (outside
copyright, see below), third-party material (model weights, Python dependencies, Lexifina's
material) and personal data. Publication of an individual finding also needs its editorial
and privacy approval (FINDINGS.md); the licence does not replace that review.
""",
    "attribution": """\
**Oznaczenie autorstwa opracowań na CC BY 4.0:** {line}
([{lic_name}]({deed_pl})). Wskaż ten adres i to, czy zmieniłeś materiał. Nazwa projektu,
autor i adres pochodzą z `tools/project.json`.
""",
    "install": """\
**Repozytorium:** {url} ({name}, kod na MIT). Wydania danych i archiwa ZIP:
{url}/releases. Klon Git: `git clone {url}.git lexscope`.

Prompt do wklejenia w lokalnej sesji Codexa (albo innego asystenta z dostępem do terminala):

```text
Zainstaluj LexScope z {url} według pliku agents/install.md z tego
repozytorium. Najpierw pokaż plan (pobrania, miejsce na dysku, zmiany w plikach) i poczekaj
na moją zgodę. Nie uruchamiaj skryptów z sieci przez potok do powłoki. Konfigurację MCP
najpierw pokaż, zapisz ją dopiero po mojej zgodzie i nie usuwaj innych serwerów. Na koniec
sprawdź instalację pytaniem „Co mówi art. 1 Konstytucji?”.
```
""",
    "cc-by": """\
**Licencja opracowania: CC BY 4.0.** {author} udostępnia opracowanie {name} zawarte w tej
paczce na licencji {lic_name}:
{lic_url} (opis po polsku: {deed_pl},
tekst prawny: {legalcode}).
Licencji udzielono {scope}
(art. 4 ustawy z dnia 4 lutego 1994 r. o prawie autorskim i prawach pokrewnych). Decyzja
właściciela z {decision} (SOURCES.md).

- **Oznaczenie** (sekcja 3(a)(1)): „{line}”. Adres materiału: {url}.
- **Zmiany:** wskaż, czy i jak zmieniłeś materiał. Zmiany wprowadzone przez {name} względem
  źródeł opisuje sekcja „Zmiany” tego pliku.
- **Bez dodatkowych ograniczeń** (sekcja 2(a)(5)(B)): nie nakładaj warunków prawnych ani
  środków technicznych, które ograniczają innym korzystanie z materiału na warunkach licencji.
- Licencja nie obejmuje tekstów aktów ani materiałów osób trzecich (model, zależności,
  materiał Lexifiny) i nie rozstrzyga kwestii danych osobowych. Brak gwarancji: sekcja 5.
""",
}


def block_text(name, cfg):
    if name not in TEMPLATES:
        raise ProjectError(f"unknown generated block {name!r}")
    return TEMPLATES[name].format(**_fields(cfg))


def render(text, cfg):
    """text with every generated block re-rendered from cfg."""
    return BLOCK.sub(
        lambda m: (
            f"<!-- project:{m['name']} -->\n{block_text(m['name'], cfg)}"
            f"<!-- /project:{m['name']} -->"
        ),
        text,
    )


def valid_blocks(text, cfg):
    """(start, end) of the blocks whose text equals the rendering from cfg."""
    out = []
    for m in BLOCK.finditer(text):
        if m["name"] in TEMPLATES and m["body"] == block_text(m["name"], cfg):
            out.append(m.span())
    return out


def check(root=ROOT, cfg=None):
    """Problems of the generated blocks under root: [{path, block, problem}]."""
    root = Path(root)
    cfg = cfg or load(root)
    problems = []
    for rel, blocks in GENERATED.items():
        p = root / rel
        if not p.is_file():
            problems.append({"path": rel, "block": None, "problem": "missing file"})
            continue
        text = p.read_text(encoding="utf-8")
        found = {}
        for m in BLOCK.finditer(text):
            found.setdefault(m["name"], []).append(m["body"])
        for name in blocks:
            if name not in found:
                problems.append({"path": rel, "block": name, "problem": "missing"})
        for name, bodies in found.items():
            if name not in blocks:
                problems.append({"path": rel, "block": name, "problem": "unexpected"})
                continue
            if any(b != block_text(name, cfg) for b in bodies):
                problems.append({"path": rel, "block": name, "problem": "stale"})
    return problems


def sync(root=ROOT):
    root = Path(root)
    cfg = load(root)
    changed = []
    for rel in GENERATED:
        p = root / rel
        text = p.read_text(encoding="utf-8")
        new = render(text, cfg)
        if new != text:
            p.write_text(new, encoding="utf-8")
            changed.append(rel)
    return {"changed": changed, "problems": check(root, cfg)}


def scanner_rules(cfg):
    """Strings release export masks inside generated blocks and reports elsewhere."""
    account = urlparse(cfg["repository_url"]).path.strip("/").split("/")[0]
    markers = [cfg["author"], cfg["repository_url"].split("://", 1)[1]]
    if len(account) >= 3:
        markers.append(account)
    return {
        "mask": sorted({cfg["author"], cfg["repository_url"]}, key=len, reverse=True),
        "markers": markers,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m tools.project", description=__doc__)
    ap.add_argument("command", choices=("show", "check", "sync"))
    ap.add_argument("--root", type=Path, default=ROOT)
    a = ap.parse_args(argv)
    try:
        if a.command == "show":
            cfg = load(a.root)
            out = {"config": cfg, "attribution": attribution(cfg)}
        elif a.command == "check":
            out = {"problems": check(a.root)}
        else:
            out = sync(a.root)
    except ProjectError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 1 if out.get("problems") else 0


if __name__ == "__main__":
    sys.exit(main())
