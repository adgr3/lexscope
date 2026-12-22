"""Search exact statute references or combine FTS5 with offline document embeddings."""

import argparse
import contextlib
import hashlib
import json
import math
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import ClassVar

from tools.build_snapshot import fold
from tools.quality import MAC_VIEW, SEJM_FOOTER, layout, unit_view, view_offset
from tools.superscripts import SUPERSCRIPTS, TO_PLAIN, TO_SUPER
from tools.units import ro

MODES = ("hybrid", "semantic", "text", "inflected")
# Vector chunks (format cls-v1-416-32, tools/vectors.py): windows of 416 body tokens
# starting every 384 tokens of the whitespace-normalised unit text.
CHUNK = 416
PREVIEW = 380
WORD = re.compile(r"[^\W_]+")
SPACES = re.compile(r"\s{2,}")
# Exact token-to-character mapping reads at most this long a prefix of a unit.
EXACT_CHARS = 32_000
# Previews of text matches look at most this far into a unit (a few units are megabytes).
PREVIEW_SCAN = 200_000


class _Fold(dict):
    """str.translate table folding one character to one (keeps positions)."""

    def __missing__(self, code):
        c = chr(code)
        f = fold(c)
        self[code] = f if len(f) == 1 else (f[:1] or c)
        return self[code]


_FOLD = _Fold()


def raw_offset(body, n):
    """Character offset in body of position n of its whitespace-normalised text."""
    lead = len(body) - len(body.lstrip())
    raw = n + lead
    # Only runs of two or more whitespace characters shift positions.
    for m in SPACES.finditer(body, lead):
        if m.start() >= raw:
            break
        raw += m.end() - m.start() - 1
    return raw


def _anchor(text, lo, hi, terms, size):
    """Start of the match that has most distinct terms within one preview, or None."""
    if not terms:
        return None
    hi = min(hi, lo + PREVIEW_SCAN)  # bounded work on pathological units
    pattern = "|".join(re.escape(t) for t in sorted(set(terms), key=len, reverse=True))
    found = []
    for m in re.finditer(
        rf"(?<![^\W_])(?:{pattern})(?![^\W_])", text[lo:hi].translate(_FOLD)
    ):
        found.append((lo + m.start(), m.group()))
        if len(found) >= 500:
            break
    best, best_count = None, 0
    for i, (pos, _) in enumerate(found):
        count = len({t for p, t in found[i:] if p < pos + size * 4 // 5})
        if count > best_count:
            best, best_count = pos, count
    return best


def excerpt(body, span=None, terms=(), size=PREVIEW, text=None, more=False):
    """Preview of a unit: from its start, from a character span of the normalised text
    (the matching vector chunk), or centred on folded query terms within that span.

    Returns preview (ellipses mark cut sides, cuts at spaces), preview_offset (character
    offset in the raw body, usable as get_unit offset) and preview_from (start, chunk,
    terms). text may pass the already normalised body, or a prefix of it with more=True."""
    text = " ".join(body.split()) if text is None else text
    lo, hi = span or (0, len(text))
    lo = max(0, min(lo, len(text)))
    hi = max(lo, min(hi, len(text)))
    start, source = lo, "chunk" if lo else "start"
    anchor = _anchor(text, lo, hi, terms, size)
    if anchor is not None and anchor >= lo + size * 2 // 3:
        start, source = max(lo, anchor - size // 5), "terms"
    if 0 < start < len(text) and text[start - 1] != " ":
        nxt = text.find(" ", start, start + 40)
        start = nxt + 1 if nxt >= 0 else start
    end = start + size
    if end < len(text):
        cut = text.rfind(" ", start + size // 2, end)
        end = cut if cut > 0 else end
    else:
        end = len(text)
    preview = text[start:end].strip()
    if start:
        preview = "… " + preview
    if end < len(text) or more:
        preview += " …"
    return {
        "preview": preview,
        "preview_offset": raw_offset(body, start) if start else 0,
        "preview_from": source,
    }


def chunk_span(tokenizer, text, token_offset, width=CHUNK, exact_chars=EXACT_CHARS):
    """Character span in text of tokens token_offset .. token_offset+width, or None.

    Encodes a prefix cut at a space, doubling it until it reaches token_offset: the
    tokenizer splits on whitespace first, so a prefix yields the same leading tokens.
    The start is exact; the end is exact when the prefix covers it, otherwise estimated
    from the characters per token of the prefix. Past exact_chars (a few very long units)
    the start is estimated the same way."""
    limit = min((token_offset + 1) * 5 + 200, exact_chars)
    while True:
        cut = text if limit >= len(text) else text[: max(text.rfind(" ", 0, limit), 1)]
        offsets = tokenizer.encode(cut, add_special_tokens=False).offsets
        whole = len(cut) == len(text)
        if len(offsets) > token_offset or whole or limit >= exact_chars:
            break
        limit = min(limit * 2, exact_chars)
    if not offsets:
        return None
    ratio = len(cut) / len(offsets)
    if len(offsets) > token_offset:
        start = offsets[token_offset][0]
    elif whole:
        return None
    else:
        start = min(round(token_offset * ratio), len(text))
    need = token_offset + width
    if len(offsets) >= need:
        return start, offsets[need - 1][1]
    if whole:
        return start, len(text)
    return start, min(len(text), start + round(width * ratio))


class SemanticUnavailable(ValueError):
    """The configured semantic index cannot answer now (model or server missing,
    index incompatible). Hybrid search falls back to full text with this reason."""


# lookup.sqlite layout (B03): a prebuilt lookup package is used only when its format
# equals this one, otherwise setup builds the index locally.
LOOKUP_FORMAT = "lexscope-lookup-2"  # 2: numbers with superscripts as one word
# Units of the sync overlay (tools/overlay.py FIRST_ROWID) never collide with a base.
FIRST_OVERLAY_ROWID = 100_000_000
NOTE_MARK = re.compile(rf"[{SUPERSCRIPTS}]+⁾")
LETTER = rf"[^\W\d_{SUPERSCRIPTS}]"  # Python counts ¹ among the letters of \w
UNIT_POWER = re.compile(rf"(?<!{LETTER})[kdcmµ]?m[{SUPERSCRIPTS}](?!\w)")
WORD_MARK = re.compile(rf"(?<={LETTER}{{2}})[{SUPERSCRIPTS}]+")
# the rare bracket first, the digits before it second: the text index runs this on 800 MB
BRACKETED = re.compile(
    r"[\[(^](?<=[0-9].)(?<![0-9]{5}.)(?:(?<=\[)([0-9]{1,3})(?=[a-z]{0,3}\])|"
    r"(?<=\()([0-9]{1,3})(?=[a-z]{0,3}\))|(?<=\^)([0-9]{1,3}))(?:([a-z]{0,3})[\])])?"
)
ANY_RAISED = re.compile(f"[{SUPERSCRIPTS}]")
LOOKUP_TOKENIZER = "tokenize='unicode61 remove_diacritics 2'"


def fingerprint(file):
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def history_acts(law):
    """ELIs outside the default scope (N02) from an open acts.sqlite."""
    return {
        e
        for (e,) in law.execute(
            "SELECT eli FROM acts WHERE json_extract(metadata,'$.scope')='history'"
        )
    }


def lookup_tables(path):
    with closing(ro(path)) as db:
        return {
            n
            for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }


def search_text(text):
    """The one spelling of raised numbers used by the index and by queries.

    "94³", "94[3]", "94(3)" and "94^3" all become the word "94³"; a unit such as "m²" is
    searched as "m2", as people type it; a footnote mark no longer sticks to its word."""
    if ANY_RAISED.search(text):
        text = NOTE_MARK.sub(" ", text)
        text = UNIT_POWER.sub(lambda m: m[0].translate(TO_PLAIN), text)
    text = BRACKETED.sub(
        lambda m: (m[1] or m[2] or m[3]).translate(TO_SUPER) + (m[4] or ""), text
    )
    return WORD_MARK.sub(" ", text) if ANY_RAISED.search(text) else text


def indexed_body(body, flags):
    """Text put into FTS: Mac CE glyphs of font_mojibake units repaired (QUALITY.md),
    ł folded to l, superscripts as search_text writes them. The stored unit text is never
    changed."""
    body = search_text(unit_view(body, flags)[0])
    return body.replace("ł", "l").replace("Ł", "L")


def index(root, compact=False):
    """Build lookup.sqlite. compact: VACUUM afterwards (no free pages), required for the
    signed lookup package (B03, B07); a local build skips it to stay fast."""
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        target = Path(tmp) / "lookup.sqlite"
        with (
            closing(sqlite3.connect(target)) as idx,
            closing(ro(root / "units.sqlite")) as db,
            closing(ro(root / "acts.sqlite")) as law,
        ):
            idx.executescript("""
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=OFF;
            PRAGMA cache_size=-128000;
            CREATE TABLE metadata(units TEXT,titles TEXT);
            CREATE VIRTUAL TABLE words USING fts5(title,body,content='', tokenize='unicode61 remove_diacritics 2');
            """)
            titles = {e: fold(t) for e, t in law.execute("SELECT eli,title FROM acts")}
            history = history_acts(law)
            idx.execute(
                "INSERT INTO metadata VALUES (?,?)",
                (fingerprint(root / "units.sqlite"), fingerprint(root / "acts.sqlite")),
            )
            idx.executemany(
                "INSERT INTO words(rowid,title,body) VALUES(?,?,?)",
                (
                    (i, titles[e], indexed_body(body, flags))
                    for i, e, body, flags in db.execute(
                        "SELECT rowid,eli,body,flags FROM units"
                    )
                ),
            )
            idx.execute("INSERT INTO words(words) VALUES ('integrity-check')")
            if history:
                # The default scope alone: searches without --history read only these
                # postings and get the term statistics of a release without history.
                idx.execute(
                    "CREATE VIRTUAL TABLE words_current USING fts5(title,body,content='',"
                    " tokenize='unicode61 remove_diacritics 2')"
                )
                idx.executemany(
                    "INSERT INTO words_current(rowid,title,body) VALUES(?,?,?)",
                    (
                        (i, titles[e], indexed_body(body, flags))
                        for i, e, body, flags in db.execute(
                            "SELECT rowid,eli,body,flags FROM units"
                        )
                        if e not in history
                    ),
                )
                idx.execute(
                    "INSERT INTO words_current(words_current) VALUES ('integrity-check')"
                )
            idx.commit()
            if compact:
                idx.execute("VACUUM")
        target.replace(root / "lookup.sqlite")


# Names people write after an article number, folded, in the forms used in citations
# ("art. 94[3] Kodeksu pracy"); the longest name wins ("kodeks karny skarbowy").
CODES = {
    "DU/1997/483": r"konstytucj[aieęy]+(?: rp| rzeczypospolitej polskiej)?|krp",
    "DU/1974/141": r"kodeks\w* pracy|kp",
    "DU/1964/93": r"kodeks\w* cywiln\w+|kc",
    "DU/1964/296": r"kodeks\w* postepowania cywilnego|kpc",
    "DU/1964/59": r"kodeks\w* rodzinn\w+(?: i opiekuncz\w+)?|kro|krio",
    "DU/1997/553": r"kodeks\w* karn\w+|kk",
    "DU/1997/555": r"kodeks\w* postepowania karnego|kpk",
    "DU/1997/557": r"kodeks\w* karn\w+ wykonawcz\w+|kkw",
    "DU/1999/930": r"kodeks\w* karn\w+ skarbow\w+|kks",
    "DU/1960/168": r"kodeks\w* postepowania administracyjnego|kpa",
    "DU/2000/1037": r"kodeks\w* spolek handlowych|ksh",
    "DU/1971/114": r"kodeks\w* wykroczen|kw",
    "DU/2001/1148": r"kodeks\w* postepowania w sprawach o wykroczenia|kpw|kpsw",
    "DU/1997/926": r"ordynacj\w+ podatkow\w+|op",
    "DU/2002/1270": r"praw\w+ o postepowaniu przed sadami administracyjnymi|ppsa",
    "DU/1994/414": r"praw\w+ budowlan\w+|pb",
    "DU/1997/602": r"praw\w+ o ruchu drogowym|prd",
    "DU/2004/535": r"(?:ustaw\w+ o )?vat|(?:ustaw\w+ )?o podatku od towarow i uslug",
    "DU/1991/350": r"(?:ustaw\w+ o )?pit|(?:ustaw\w+ )?o podatku dochodowym od osob fizycznych",
    "DU/1992/86": r"(?:ustaw\w+ o )?cit|(?:ustaw\w+ )?o podatku dochodowym od osob prawnych",
}
CODES = {eli: re.compile(names) for eli, names in CODES.items()}
RAISED = rf"[{SUPERSCRIPTS}]"
ADDRESS = re.compile(
    rf"(?:(?P<sign>art\.?|artykul\w*|§|par\.?|paragraf\w*)\s*)?"
    rf"(?P<n>\d{{1,4}}[a-z]{{0,3}}{RAISED}*[a-z]{{0,3}})"
    r"(?P<tail>(?:,?\s*(?:§|(?:par|ust|pkt|lit|zd)(?:\.|\b))\s*"
    rf"(?:\d+[a-z]*{RAISED}*[a-z]*|[a-z]{{1,2}}\)?))*)"
)


def _labels(sign, number):
    """Every spelling of the number used by unit labels: 'Art. 94³' and 'Art. 94[3]'."""
    raised = re.fullmatch(rf"(\d+[a-z]*)({RAISED}+)([a-z]*)", number)
    names = [number]
    if raised:
        names.append(f"{raised[1]}[{raised[2].translate(TO_PLAIN)}{raised[3]}]")
    return tuple(f"{sign} {n}" for n in names)


def missing_address(db, eli, labels):
    """What to say about a citation without a unit: '2112' may be a flattened 21¹²."""
    sign, number = labels[0].split(" ", 1)
    guesses = []
    if number.isdigit():
        for cut in range(len(number) - 1, 0, -1):
            guesses += _labels(sign, number[:cut] + number[cut:].translate(TO_SUPER))
    known = {
        label
        for (label,) in db.execute(
            f"SELECT label FROM units WHERE eli=? AND label IN ({','.join('?' * len(guesses))})",
            (eli, *guesses),
        )
    }
    similar = [g for g in guesses if g in known]
    note = (
        f"W tekście {eli} w bazie nie ma jednostki {labels[0]}. Przepis mógł zostać "
        "uchylony, objęty nagłówkiem zakresowym albo mieć inny numer."
    )
    if similar:
        note += f" Czy chodziło o {' lub '.join(similar)}?"
    return {"eli": eli, "labels": list(labels), "similar": similar, "note": note}


def address(q):
    """(eli, unit labels) of a query that is a citation of one unit, else None: 'art. 52
    kp', 'art. 94(3) § 2 Kodeksu pracy', 'DU/2000/1037 art. 21¹', 'ksh 21^1'. The
    smaller units (§, ust., pkt) are read and left out: a unit is the whole article."""
    text = search_text(" ".join(fold(q).split())).strip(" .?!,;")
    act = re.match(r"du/(\d{4})/(\d+)[,:]?\s+", text)
    if act:
        found = ADDRESS.fullmatch(text[act.end() :])
        if not found or not found["sign"]:
            return None
        sign = "Art." if found["sign"].startswith("art") else "§"
        return f"DU/{act[1]}/{int(act[2])}", _labels(sign, found["n"])

    def code(name):
        name = re.sub(r"(?<=\b[a-z])\.\s?", "", name).strip(" .,")  # k.p.c. -> kpc
        name = re.sub(r"\brp$", "", name).strip() or name
        return next((e for e, names in CODES.items() if names.fullmatch(name)), None)

    found = ADDRESS.match(text)
    if found and text[found.end() :][:1] in (" ", ","):
        eli, number = code(text[found.end() :]), found
    else:
        eli = number = None
    if eli is None:  # the code first: "kodeks pracy art. 94³"
        found = re.search(rf"\s(?P<rest>{ADDRESS.pattern})$", text)
        if found:
            eli, number = code(text[: found.start()]), found
    if eli is None or (number["sign"] or "art").startswith(("§", "par")):
        return None
    return eli, _labels("Art.", number["n"])


class LocalVectors:
    def __init__(self, root, model, meta):
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as e:
            raise ValueError(
                f"Semantic search needs {e.name}. Run uv sync --locked --extra audit --extra semantic, "
                "or search without --model."
            ) from e
        from tools.vecstore import FORMATS, open_index
        from tools.verify_model import manifest_for, require_compatible

        # The model folder selects the index: vectors/<model space>/, else the legacy
        # vectors/ of the default model. Another model's vectors are refused.
        manifest = manifest_for(model)
        index = open_index(root, manifest)
        tag = index.tag
        require_compatible(tag, model, manifest)
        if (
            (tag["units"], tag["titles"]) != meta
            or tag["tokenizer"] != fingerprint(model / "tokenizer.json")
            or tag["format"] not in FORMATS
        ):
            raise ValueError("Incompatible vector index")
        self.window = FORMATS[tag["format"]]["window"]
        self.query_prefix = manifest["embedding"]["query_prefix"]
        self.tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        # Untruncated copy maps a chunk's token_offset back to characters for previews.
        self.splitter = Tokenizer.from_file(str(model / "tokenizer.json"))
        self.splitter.no_truncation()
        cfg = ort.SessionOptions()
        cfg.intra_op_num_threads = 3
        self.session = ort.InferenceSession(
            str(model / "encoder.onnx"), cfg, providers=["CPUExecutionProvider"]
        )
        if self.session.get_outputs()[0].shape[-1] != tag["dim"]:
            raise ValueError("Encoder dimension differs from the vector index")
        with closing(ro(root / "units.sqlite")) as db:
            n = db.execute("SELECT max(rowid) FROM units").fetchone()[0]
        self.parts = []
        self._rows = self._offsets = None
        if [i for _, i, _ in index.blocks] != list(range(0, n, tag["block"])):
            raise ValueError("Incomplete vector index")
        for file, i, _ in index.blocks:
            if not file.is_file():
                raise ValueError(f"Incomplete vector index: {file.name} missing")
            with np.load(file) as part:
                rows = part["row"]
                if not np.array_equal(
                    np.unique(rows), np.arange(i + 1, min(i + tag["block"], n) + 1)
                ):
                    raise ValueError("Incomplete vector index")
                self.parts.append((rows, part["offset"], part["v"].astype(np.float32)))

    def search(self, q, k):
        import numpy as np

        tokens = np.array(
            [self.tokenizer.encode(self.query_prefix + q).ids], dtype=np.int64
        )
        vector = self.session.run(
            None, {"input_ids": tokens, "attention_mask": np.ones_like(tokens)}
        )[0][0]
        return self.top(vector, k)

    def top(self, vector, k):
        """{rowid: (best chunk score, token offset)} of the k best units.

        Chunks are ordered by (score, rowid, offset), all descending, as the earlier
        per-part Python sort did; selection and ordering now run in numpy over every
        chunk score, widening the window until k distinct units are found."""
        import numpy as np

        if self._rows is None:
            self._rows = np.concatenate([rows for rows, _, _ in self.parts])
            self._offsets = np.concatenate([off for _, off, _ in self.parts])
        score = np.concatenate(
            [np.einsum("ij,j->i", matrix, vector) for _, _, matrix in self.parts]
        )
        n = len(score)
        m = min(k * 3, n)
        while True:
            pick = np.argpartition(score, -m)[-m:] if m < n else np.arange(n)
            order = pick[
                np.lexsort((self._offsets[pick], self._rows[pick], score[pick]))[::-1]
            ]
            best = {}
            for i in order:
                best.setdefault(
                    int(self._rows[i]), (float(score[i]), int(self._offsets[i]))
                )
                if len(best) >= k:
                    return best
            if m >= n:
                return best
            m = min(m * 4, n)

    def chunk_span(self, text, token_offset):
        return chunk_span(self.splitter, text, token_offset, self.window)


def _idf(n, total):
    """IDF of FTS5 bm25() (fts5_aux.c): log((N - n + 0.5) / (n + 0.5)), at least 1e-6."""
    return max(math.log((total - n + 0.5) / (n + 0.5)), 1e-6)


def _quote(token):
    return '"' + token.replace('"', '""') + '"'


def overlay_bm25(idx, table, oidx, otable, groups, weight, hits):
    """BM25 of overlay hits on the statistics of the whole law: {rowid: value}.

    bm25() takes the IDF of a phrase from its own index. The overlay holds a few
    thousand units dominated by a few long acts, so a word common there (spółek in a
    replaced Kodeks spółek handlowych) or rare in the law but present in a new act gets
    an IDF far from its IDF in the base, and overlay hits would not compare with base
    hits. bm25() of an OR or AND query is a sum over its phrases, so each group (one
    query word with its variants, or a whole phrase) is scored apart on the overlay
    hits and weighted by IDF(base + overlay) / IDF(overlay) of the group: FTS5 doc
    counts per token from fts5vocab, per phrase from a MATCH count. groups: lists of
    folded tokens; a group with one multi-word string is a phrase."""
    if not hits:
        return {}
    for conn, t in ((idx, table), (oidx, otable)):
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS temp.vocab_{t} USING "
            f"fts5vocab(main,{t},row)"
        )
    nb = idx.execute(f"SELECT count(*) FROM {table}_docsize").fetchone()[0]
    no = oidx.execute(f"SELECT count(*) FROM {otable}_docsize").fetchone()[0]

    def docs(conn, t, token):
        if " " in token:  # a phrase: rows matching it
            return conn.execute(
                f"SELECT count(*) FROM {t} WHERE {t} MATCH ?", (_quote(token),)
            ).fetchone()[0]
        row = conn.execute(
            f"SELECT doc FROM temp.vocab_{t} WHERE term=?", (token,)
        ).fetchone()
        return row[0] if row else 0

    out = dict.fromkeys(hits, 0.0)
    marks = ",".join("?" * len(hits))
    for group in groups:
        group = list(dict.fromkeys(group))
        over = {v: docs(oidx, otable, v) for v in group}
        present = [v for v in group if over[v]]
        if not present:
            continue
        base = {v: docs(idx, table, v) for v in present}
        # variants weighted by how many overlay units carry them
        low = sum(_idf(over[v], no) * over[v] for v in present)
        high = sum(_idf(base[v] + over[v], nb + no) * over[v] for v in present)
        ratio = high / low if low > 0 else 1.0
        for rid, value in oidx.execute(
            f"SELECT rowid,bm25({otable},{weight},1) FROM {otable} WHERE {otable} "
            f"MATCH ? AND rowid IN ({marks})",
            (" OR ".join(_quote(v) for v in present), *hits),
        ):
            out[rid] += value * ratio
    return out


def fuse(rankings, k):
    """Reciprocal-rank fusion: each (ranking, weight) adds weight / (k + rank from 0).
    Shared by the acts search (Finder) and the judgments module (N10)."""
    scores = {}
    for ranking, weight in rankings:
        for i, rid in enumerate(ranking):
            scores[rid] = scores.get(rid, 0) + weight / (k + i)
    return scores


class Finder:
    # Reciprocal-rank fusion: each list adds weight / (RRF_K + rank from 0).
    RRF_K = 15
    # Vector weight 2.0 (was 1.3) chosen in C02 on the dev set and the control "tune"
    # split only (EVAL.md); the held-out split was not used.
    WEIGHTS: ClassVar[dict] = {"text": 1, "semantic": 2.0, "inflected": 1, "phrase": 1}
    # beta.3 U09: units of acts whose title holds at least TITLE_SHARE of the query
    # keywords (two at least) weigh TITLE_BOOST times more, in every FTS mode. Chosen
    # on data/candidates/beta3/u09 (new acts of a real sync, base and replaced-text
    # controls); base controls moved by one position at most.
    TITLE_BOOST = 1.5
    TITLE_SHARE = 0.75
    # Source priors in fused modes: consolidated text (U), headers and future text,
    # originals that have later amendments. Acts published after the base (sync
    # overlay, U09) count as current text: the consolidated prior unless a later
    # synced act amends them, never the future prior (nearly all of them enter into
    # force after their publication). Hybrid MRR of new acts .657 -> .753, base and
    # replaced-text controls unchanged (data/candidates/beta3/u09).
    PRIORS: ClassVar[dict] = {
        "consolidated": 1.28,
        "header_or_future": 0.5,
        "amended_original": 0.82,
    }

    def __init__(self, root, model=None, sync=True):
        """sync=False reads the base alone; by default the active sync overlay of the
        installation (D/sync, tools/sync_read.py) is read next to it when valid."""
        self.root = root
        with closing(ro(root / "acts.sqlite")) as db:
            self.base_titles = dict(db.execute("SELECT eli,title FROM acts"))
            # Acts outside the default scope (N02 --history). Search leaves them out
            # unless asked; an explicit address still reaches them.
            try:
                self.base_history = {
                    e
                    for (e,) in db.execute(
                        "SELECT eli FROM acts WHERE json_extract(metadata,'$.scope')='history'"
                    )
                }
            except sqlite3.OperationalError:  # acts.sqlite without metadata
                self.base_history = set()
            as_of = None
            with contextlib.suppress(sqlite3.OperationalError):
                row = db.execute("SELECT value FROM meta WHERE key='as_of'").fetchone()
                as_of = row[0] if row else None
        with closing(ro(root / "lookup.sqlite")) as db:
            meta = tuple(db.execute("SELECT * FROM metadata").fetchone())
        # Older lookups have no default-scope table: they search all units and drop
        # history hits afterwards (the same results, other term statistics).
        self.current = (
            "words_current"
            if self.base_history
            and "words_current" in lookup_tables(root / "lookup.sqlite")
            else None
        )
        if meta != (
            fingerprint(root / "units.sqlite"),
            fingerprint(root / "acts.sqlite"),
        ):
            raise ValueError("Rebuild lookup.sqlite after release changes")
        self.vectors = LocalVectors(root, model, meta) if model else None
        # beta.3 U05: the sync overlay (new acts, replaced texts, status changes)
        self.sync, self.sync_warning = None, None
        if sync:
            from tools import sync_read

            self.sync, self.sync_warning = sync_read.load(root, self.base_titles, as_of)
        self.titles = dict(self.base_titles)
        self.history = set(self.base_history)
        if self.sync:
            self.titles.update(self.sync.new_titles)
            self.history = (self.base_history - self.sync.current) | self.sync.history

    def _title_match(self, q, inflect):
        """eli -> True when the act title holds (nearly) every query keyword; None when
        the query has fewer than two keywords."""
        words = [w for w in WORD.findall(fold(q)) if len(w) > 2]
        try:
            from tools.inflection import STOP, keywords, variants

            stop = {fold(w) for w in STOP}
            words = [w for w in dict.fromkeys(words) if w not in stop]
            forms = (
                [set(variants(w)) | {fold(w)} for w in keywords(q)]
                if inflect
                else [{w} for w in words]
            )
        except ImportError:
            forms = [{w} for w in dict.fromkeys(words)]
        if len(forms) < 2:
            return None
        need = max(2, math.ceil(self.TITLE_SHARE * len(forms)))
        cache = {}

        def titled(eli):
            if eli not in cache:
                have = set(WORD.findall(fold(self.titles.get(eli) or "")))
                cache[eli] = sum(bool(f & have) for f in forms) >= need
            return cache[eli]

        return titled

    def units_db(self, eli):
        """units.sqlite holding the current text of an act (overlay or base)."""
        if self.sync and eli in self.sync.with_text:
            return self.sync.units
        return self.root / "units.sqlite"

    def sync_block(self, mode=None, hits=None, overlay_vectors=None):
        """What the result owes to the sync overlay (None without one)."""
        if self.sync_warning:
            return {"active": False, "warning": self.sync_warning}
        if not self.sync:
            return None
        out = self.sync.block()
        if hits is not None:
            out["hits_from_sync"] = hits
        if mode in ("semantic", "hybrid"):
            # U09: which texts fetched by sync have vectors in this generation
            out["semantic_note"], out["vectors"] = self.sync.vectors_note(
                overlay_vectors
            )
        return out

    def find(self, q, limit=10, mode="hybrid", history=False):
        """Shared search for CLI, MCP, web and the evaluator.

        Modes: text (FTS, all words required; when none has all words, any keyword
        ranked by BM25 and relaxed=True), inflected (FTS with Morfeusz inflection
        alternatives and the exact phrase, fused by reciprocal rank with source priors),
        semantic (vectors only) and hybrid (inflected plus vectors). An address such as
        'art. 52 kp' overrides the mode. Without vectors, hybrid falls back to text.
        history=True includes acts outside the default scope (N02); by default they are
        left out, so a release with history answers as one without it.

        With a sync overlay (beta.3 U05, tools/sync_read.py) every FTS query is run on
        the base lookup and on the overlay lookup, and the hits of both are merged into
        one ranking by BM25 before the reciprocal-rank fusion; the overlay values are
        recomputed on the term statistics of the whole law (overlay_bm25, U09), since
        bm25() of the small overlay index alone does not compare. Base hits of acts whose
        text the overlay replaced (FTS, vectors, addresses) are dropped, acts the overlay
        moved to history are hidden like base history acts, and each hit has origin base
        or sync. Overlay units have vectors when sync computed them for the active
        generation with the model of the attached base index (U09)."""
        if not 1 <= limit <= 50 or not 1 <= len(q.strip()) <= 500 or mode not in MODES:
            raise ValueError("Invalid search options")
        asked = mode
        direct = address(q)
        sync = self.sync
        hide = self.history if not history else set()
        drop = sync.shadowed if sync else set()
        cap = 300 if hide or drop else 100  # room for hits dropped by the filters
        table = self.current if hide and self.current else "words"
        fts_cap = 100 if table == "words_current" and not drop else cap
        otable = "words_current" if hide else "words"
        with contextlib.ExitStack() as stack:
            db = stack.enter_context(closing(ro(self.root / "units.sqlite")))
            odb = stack.enter_context(closing(ro(sync.units))) if sync else None
            scores = {}
            sem = {}
            overlay_vectors = None
            lex, morph, phrase = [], [], []
            olex, omorph, ophrase = [], [], []
            bm25, texts = {}, set()
            highlight = []
            relaxed = False
            fallback = None
            inflected = None
            if direct:
                mode = "address"
                # an act whose text is in the overlay is read there only
                src = odb if sync and direct[0] in sync.with_text else db
                scores = dict(
                    src.execute(
                        "SELECT rowid,1 FROM units WHERE eli=? AND label IN "
                        f"({','.join('?' * len(direct[1]))}) ORDER BY seq",
                        (direct[0], *direct[1]),
                    )
                )
            else:
                if mode == "semantic" and not self.vectors:
                    raise ValueError(
                        "Semantic index not enabled: no local model is loaded. The "
                        "optional model is installed by lexscope setup --embeddings on "
                        "--model-download (or --model-dir), see MODEL.md; then use "
                        "--embeddings auto or --model. Text search works: --mode text."
                    )
                if mode == "hybrid" and not self.vectors:
                    mode = "text"
                    fallback = (
                        "hybrid requested, no local model loaded: text search (FTS5) "
                        "only (MODEL.md)"
                    )
                terms = list(dict.fromkeys(WORD.findall(search_text(fold(q)))))
                from tools.inflection import STOP

                stop = {fold(w) for w in STOP}
                highlight = [t for t in terms if t not in stop and len(t) > 2] or terms
                if mode != "semantic":
                    if not terms:
                        return {"mode": mode, "relaxed": False, "results": []}
                    expr = " AND ".join('"' + term + '"' for term in terms)
                    idx = stack.enter_context(closing(ro(self.root / "lookup.sqlite")))
                    oidx = (
                        stack.enter_context(closing(ro(sync.lookup))) if sync else None
                    )

                    def match(kind, query, weight, groups=()):
                        """(base ranking, overlay ranking) of one FTS5 query; the BM25
                        values (lower is better) are kept in bm25[kind] for the merge."""
                        sql = (
                            "SELECT rowid,bm25({t},"
                            f"{weight},1) AS s FROM {{t}} WHERE {{t}} MATCH ? "
                            "ORDER BY s LIMIT {n}"
                        )
                        base = idx.execute(
                            sql.format(t=table, n=fts_cap), (query,)
                        ).fetchall()
                        over = (
                            oidx.execute(
                                sql.format(t=otable, n=cap), (query,)
                            ).fetchall()
                            if oidx
                            else []
                        )
                        bm25[kind] = dict(base) | dict(over)
                        if over:
                            bm25[kind].update(
                                overlay_bm25(
                                    idx,
                                    table,
                                    oidx,
                                    otable,
                                    groups,
                                    weight,
                                    [r for r, _ in over],
                                )
                            )
                        return [r for r, _ in base], [r for r, _ in over]

                    lex, olex = match("text", expr, 0.3, [[t] for t in terms])
                    if mode == "text" and not lex and not olex:
                        # Natural questions rarely have every word in one unit:
                        # fall back to any keyword, ranked by BM25.
                        relaxed = True
                        lex, olex = match(
                            "text",
                            " OR ".join('"' + t + '"' for t in highlight),
                            0.3,
                            [[t] for t in highlight],
                        )
                    if mode in ("hybrid", "inflected"):
                        try:
                            from tools.inflection import (
                                expansion,
                                keywords,
                                variants,
                            )

                            inflected = expansion(q)
                        except ImportError as e:
                            if mode == "inflected":
                                raise ValueError(
                                    f"Inflected search needs {e.name}. Run uv sync --locked --extra audit --extra semantic."
                                ) from e
                            # hybrid in the basic or qwen environment (B07): plain FTS5
                            # words plus vectors, inflection only with the semantic extra
                            inflected = None
                            fallback = (
                                "hybrid without inflection: "
                                f"{e.name} is not installed (FTS5 words and vectors)"
                            )
                        if inflected:
                            morph, omorph = match(
                                "inflected",
                                inflected,
                                0.12,
                                [variants(w) for w in keywords(q)],
                            )
                            highlight += [v for w in keywords(q) for v in variants(w)]
                        if len(terms) > 1:
                            phrase, ophrase = match(
                                "phrase",
                                '"' + " ".join(terms) + '"',
                                0.3,
                                [[" ".join(terms)]],
                            )
                if mode in ("semantic", "hybrid"):
                    # U09: vectors of the overlay units scored with the same query
                    overlay_vectors = sync.vector_index(self.vectors) if sync else None
                    try:
                        sem = (
                            self.vectors.search(
                                q,
                                300 if hide or drop else 100,
                                extra=(overlay_vectors,),
                            )
                            if overlay_vectors is not None
                            else self.vectors.search(q, 300 if hide or drop else 100)
                        )
                    except SemanticUnavailable as e:
                        if mode == "semantic":
                            raise ValueError(
                                f"Semantic search unavailable: {e} Text search works: "
                                "--mode text."
                            ) from e
                        # B05: hybrid keeps the full-text rankings (FTS5, inflection)
                        words = (
                            "FTS5 with inflection"
                            if inflected
                            else "FTS5 words, no inflection: morfeusz2 is not installed"
                        )
                        mode, sem = "inflected", {}
                        fallback = (
                            f"hybrid requested, semantic index unavailable: {e} "
                            f"Text search ({words}) only."
                        )
                if hide or drop:
                    # base hits: history acts (unless asked) and acts whose text the
                    # overlay replaced, from every ranking including the vectors
                    every = tuple(set(lex) | set(morph) | set(phrase) | set(sem))
                    out = set()
                    for i in range(0, len(every), 500):
                        part = every[i : i + 500]
                        marks = ",".join("?" * len(part))
                        out |= {
                            rid
                            for rid, eli in db.execute(
                                f"SELECT rowid,eli FROM units WHERE rowid IN ({marks})",
                                part,
                            )
                            if eli in hide or eli in drop
                        }
                    lex, morph, phrase = (
                        [r for r in ranking if r not in out][:100]
                        for ranking in (lex, morph, phrase)
                    )
                    sem = dict([(r, v) for r, v in sem.items() if r not in out][:100])
                if sync:
                    # overlay hits: acts the overlay still serves (a newer base may
                    # have taken some over) and not hidden as history
                    elis = sync.elis(
                        set(olex)
                        | set(omorph)
                        | set(ophrase)
                        | {r for r in sem if r >= FIRST_OVERLAY_ROWID}
                    )
                    keep = {
                        rid
                        for rid, eli in elis.items()
                        if eli in sync.with_text and eli not in hide
                    }
                    olex, omorph, ophrase = (
                        [r for r in ranking if r in keep][:100]
                        for ranking in (olex, omorph, ophrase)
                    )
                    sem = dict(
                        [
                            (r, v)
                            for r, v in sem.items()
                            if r < FIRST_OVERLAY_ROWID or r in keep
                        ][:100]
                    )
                w = self.WEIGHTS
                if sync:
                    # one ranking per FTS query: base and overlay hits by BM25, the
                    # overlay values on the statistics of the whole law (overlay_bm25)
                    lex, morph, phrase = (
                        sorted(b + o, key=lambda r, k=kind: bm25[k][r])[:100]
                        for kind, b, o in (
                            ("text", lex, olex),
                            ("inflected", morph, omorph),
                            ("phrase", phrase, ophrase),
                        )
                    )
                    olex = omorph = ophrase = []
                    texts = set(lex) | set(morph) | set(phrase)
                scores = fuse(
                    [
                        (lex, w["text"]),
                        (olex, w["text"]),
                        (sem, w["semantic"]),
                        (morph, w["inflected"]),
                        (omorph, w["inflected"]),
                        (phrase, w["phrase"]),
                        (ophrase, w["phrase"]),
                    ],
                    self.RRF_K,
                )
                titled = (
                    self._title_match(q, inflected is not None)
                    if mode != "semantic"
                    else None
                )
                if scores and (mode in ("hybrid", "inflected") or titled):
                    fused = mode in ("hybrid", "inflected")
                    for src, part in (
                        (db, [r for r in scores if r < FIRST_OVERLAY_ROWID]),
                        (odb, [r for r in scores if r >= FIRST_OVERLAY_ROWID]),
                    ):
                        if not part:
                            continue
                        marks = ",".join("?" * len(part))
                        for rid, eli, label, source, flags in src.execute(
                            f"SELECT rowid,eli,label,source,flags FROM units WHERE rowid IN ({marks})",
                            part,
                        ):
                            if titled and titled(eli):
                                scores[rid] *= self.TITLE_BOOST
                            if not fused:
                                continue
                            new = sync is not None and eli in sync.new_titles
                            if source.endswith("-U.pdf") or (
                                new and eli not in sync.amended
                            ):
                                scores[rid] *= self.PRIORS["consolidated"]
                            if label == "Początek" or (
                                "future_entry" in flags and not new
                            ):
                                scores[rid] *= self.PRIORS["header_or_future"]
                            if "original_with_amendments" in flags:
                                scores[rid] *= self.PRIORS["amended_original"]
            texts = texts | set(olex) | set(omorph) | set(ophrase)
            results = []
            for rid in sorted(scores, key=scores.get, reverse=True)[:limit]:
                synced = rid >= FIRST_OVERLAY_ROWID
                r = dict(
                    (odb if synced else db)
                    .execute(
                        "SELECT id,eli,label,page_start,page_end,flags,body FROM units WHERE rowid=?",
                        (rid,),
                    )
                    .fetchone()
                )
                body = r.pop("body")
                r["flags"] = json.loads(r["flags"])
                deep = rid in sem and sem[rid][1] > 0
                more = not deep and len(body) > PREVIEW_SCAN
                text = " ".join((body[:PREVIEW_SCAN] if more else body).split())
                span = self.vectors.chunk_span(text, sem[rid][1]) if deep else None
                # Readable view (same length): spans from the raw text stay valid.
                shown, repaired = unit_view(body, r["flags"])
                if repaired:
                    text, r["view"] = text.translate(MAC_VIEW), "readable"
                r.update(excerpt(shown, span, highlight, text=text, more=more))
                r["preview"] = " ".join(
                    SEJM_FOOTER.sub(lambda m: m["keep"] or " ", r["preview"]).split()
                )
                # get_unit shows the text without page furniture
                if r["preview_offset"]:
                    r["preview_offset"] = view_offset(
                        layout(shown)[2], r["preview_offset"]
                    )
                r["title"] = self.titles[r["eli"]]
                r["score"] = round(scores[rid], 6)
                r["matches"] = (
                    (["address"] if direct else [])
                    + (
                        ["text"]
                        if rid in lex or rid in morph or rid in phrase or rid in texts
                        else []
                    )
                    + (["semantic"] if rid in sem else [])
                )
                if rid in sem:
                    r[getattr(self.vectors, "offset_field", "token_offset")] = sem[rid][
                        1
                    ]
                    r["similarity"] = round(sem[rid][0], 4)
                if sync or self.sync_warning:
                    r["origin"] = "sync" if synced else "base"
                results.append(r)
            found = {"mode": mode, "relaxed": relaxed, "results": results}
            if getattr(self.vectors, "eli", None):
                found["semantic_scope_eli"] = self.vectors.eli
            if fallback:
                found["fallback"] = fallback
            if direct and not results:
                found["address"] = missing_address(src, *direct)
            if self.history:
                found["history"] = {
                    "included": bool(history),
                    "acts_outside_default_scope": len(self.history),
                }
            block = self.sync_block(
                asked,
                sum(1 for r in results if r.get("origin") == "sync"),
                overlay_vectors,
            )
            if block:
                found["sync"] = block
            return found


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument(
        "--compact", action="store_true", help="VACUUM: no free pages (for packages)"
    )
    a = p.parse_args()
    index(a.root, a.compact)
