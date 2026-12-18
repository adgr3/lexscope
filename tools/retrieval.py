"""Search exact statute references or combine FTS5 with offline document embeddings."""

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import ClassVar

from tools.build_snapshot import fold
from tools.quality import MAC_VIEW, unit_view
from tools.units import ro

ALIASES = {
    "kp": "DU/1974/141",
    "kc": "DU/1964/93",
    "kk": "DU/1997/553",
    "kpa": "DU/1960/168",
    "kpc": "DU/1964/296",
    "kpk": "DU/1997/555",
    "konstytucja": "DU/1997/483",
    "konstytucji": "DU/1997/483",
    "ksh": "DU/2000/1037",
    "kw": "DU/1971/114",
}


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
LOOKUP_FORMAT = "lexscope-lookup-1"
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


def indexed_body(body, flags):
    """Text put into FTS: Mac CE glyphs of font_mojibake units repaired (QUALITY.md),
    ł folded to l. The stored unit text is never changed."""
    body, _ = unit_view(body, flags)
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


def address(q):
    text = fold(q).strip().replace(".", "").removesuffix(" rp")
    found = re.fullmatch(r"(?:art\s*)?(\d+[a-z]*)\s+([a-z]+)", text)
    if found and found[2] in ALIASES:
        return ALIASES[found[2]], "Art. " + found[1]
    found = re.fullmatch(r"du/(\d{4})/(\d+)\s+(art|§)\s*(\d+[a-z]*)", text)
    if found:
        return f"DU/{found[1]}/{found[2]}", (
            "Art. " if found[3] == "art" else "§ "
        ) + found[4]
    return None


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
    # Source priors in fused modes: consolidated text (U), headers and future text,
    # originals that have later amendments.
    PRIORS: ClassVar[dict] = {
        "consolidated": 1.28,
        "header_or_future": 0.5,
        "amended_original": 0.82,
    }

    def __init__(self, root, model=None):
        self.root = root
        with closing(ro(root / "acts.sqlite")) as db:
            self.titles = dict(db.execute("SELECT eli,title FROM acts"))
            # Acts outside the default scope (N02 --history). Search leaves them out
            # unless asked; an explicit address still reaches them.
            try:
                self.history = {
                    e
                    for (e,) in db.execute(
                        "SELECT eli FROM acts WHERE json_extract(metadata,'$.scope')='history'"
                    )
                }
            except sqlite3.OperationalError:  # acts.sqlite without metadata
                self.history = set()
        with closing(ro(root / "lookup.sqlite")) as db:
            meta = tuple(db.execute("SELECT * FROM metadata").fetchone())
        # Older lookups have no default-scope table: they search all units and drop
        # history hits afterwards (the same results, other term statistics).
        self.current = (
            "words_current"
            if self.history and "words_current" in lookup_tables(root / "lookup.sqlite")
            else None
        )
        if meta != (
            fingerprint(root / "units.sqlite"),
            fingerprint(root / "acts.sqlite"),
        ):
            raise ValueError("Rebuild lookup.sqlite after release changes")
        self.vectors = LocalVectors(root, model, meta) if model else None

    def find(self, q, limit=10, mode="hybrid", history=False):
        """Shared search for CLI, MCP, web and the evaluator.

        Modes: text (FTS, all words required; when none has all words, any keyword
        ranked by BM25 and relaxed=True), inflected (FTS with Morfeusz inflection
        alternatives and the exact phrase, fused by reciprocal rank with source priors),
        semantic (vectors only) and hybrid (inflected plus vectors). An address such as
        'art. 52 kp' overrides the mode. Without vectors, hybrid falls back to text.
        history=True includes acts outside the default scope (N02); by default they are
        left out, so a release with history answers as one without it."""
        if not 1 <= limit <= 50 or not 1 <= len(q.strip()) <= 500 or mode not in MODES:
            raise ValueError("Invalid search options")
        direct = address(q)
        hide = self.history if not history else set()
        cap = 300 if hide else 100  # room for hits dropped by the scope filter
        table = self.current if hide and self.current else "words"
        fts_cap = 100 if table == "words_current" else cap
        with closing(ro(self.root / "units.sqlite")) as db:
            scores = {}
            sem = {}
            lex = []
            morph = []
            phrase = []
            highlight = []
            relaxed = False
            fallback = None
            inflected = None
            if direct:
                mode = "address"
                scores = dict(
                    db.execute(
                        "SELECT rowid,1 FROM units WHERE eli=? AND label=? ORDER BY seq",
                        direct,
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
                terms = list(dict.fromkeys(WORD.findall(fold(q))))
                from tools.inflection import STOP

                stop = {fold(w) for w in STOP}
                highlight = [t for t in terms if t not in stop and len(t) > 2] or terms
                if mode != "semantic":
                    if not terms:
                        return {"mode": mode, "relaxed": False, "results": []}
                    expr = " AND ".join('"' + term + '"' for term in terms)
                    with closing(ro(self.root / "lookup.sqlite")) as idx:
                        lex = [
                            r[0]
                            for r in idx.execute(
                                f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table},0.3,1) LIMIT {fts_cap}",
                                (expr,),
                            )
                        ]
                        if mode == "text" and not lex:
                            # Natural questions rarely have every word in one unit:
                            # fall back to any keyword, ranked by BM25.
                            relaxed = True
                            lex = [
                                r[0]
                                for r in idx.execute(
                                    f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table},0.3,1) LIMIT {fts_cap}",
                                    (" OR ".join('"' + t + '"' for t in highlight),),
                                )
                            ]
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
                                morph = [
                                    r[0]
                                    for r in idx.execute(
                                        f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table},0.12,1) LIMIT {fts_cap}",
                                        (inflected,),
                                    )
                                ]
                                highlight += [
                                    v for w in keywords(q) for v in variants(w)
                                ]
                            if len(terms) > 1:
                                phrase = [
                                    r[0]
                                    for r in idx.execute(
                                        f"SELECT rowid FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table},0.3,1) LIMIT {fts_cap}",
                                        ('"' + " ".join(terms) + '"',),
                                    )
                                ]
                if mode in ("semantic", "hybrid"):
                    try:
                        sem = self.vectors.search(q, 300 if hide else 100)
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
                if hide:
                    every = set(lex) | set(morph) | set(phrase) | set(sem)
                    marks = ",".join("?" * len(every))
                    out = {
                        rid
                        for rid, eli in db.execute(
                            f"SELECT rowid,eli FROM units WHERE rowid IN ({marks})",
                            tuple(every),
                        )
                        if eli in hide
                    }
                    lex, morph, phrase = (
                        [r for r in ranking if r not in out][:100]
                        for ranking in (lex, morph, phrase)
                    )
                    sem = dict([(r, v) for r, v in sem.items() if r not in out][:100])
                w = self.WEIGHTS
                scores = fuse(
                    [
                        (lex, w["text"]),
                        (sem, w["semantic"]),
                        (morph, w["inflected"]),
                        (phrase, w["phrase"]),
                    ],
                    self.RRF_K,
                )
                if mode in ("hybrid", "inflected") and scores:
                    marks = ",".join("?" * len(scores))
                    for rid, label, source, flags in db.execute(
                        f"SELECT rowid,label,source,flags FROM units WHERE rowid IN ({marks})",
                        tuple(scores),
                    ):
                        if source.endswith("-U.pdf"):
                            scores[rid] *= self.PRIORS["consolidated"]
                        if label == "Początek" or "future_entry" in flags:
                            scores[rid] *= self.PRIORS["header_or_future"]
                        if "original_with_amendments" in flags:
                            scores[rid] *= self.PRIORS["amended_original"]
            results = []
            for rid in sorted(scores, key=scores.get, reverse=True)[:limit]:
                r = dict(
                    db.execute(
                        "SELECT id,eli,label,page_start,page_end,flags,body FROM units WHERE rowid=?",
                        (rid,),
                    ).fetchone()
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
                r["title"] = self.titles[r["eli"]]
                r["score"] = round(scores[rid], 6)
                r["matches"] = (
                    (["address"] if direct else [])
                    + (["text"] if rid in lex or rid in morph or rid in phrase else [])
                    + (["semantic"] if rid in sem else [])
                )
                if rid in sem:
                    r[getattr(self.vectors, "offset_field", "token_offset")] = sem[rid][
                        1
                    ]
                    r["similarity"] = round(sem[rid][0], 4)
                results.append(r)
            found = {"mode": mode, "relaxed": relaxed, "results": results}
            if getattr(self.vectors, "eli", None):
                found["semantic_scope_eli"] = self.vectors.eli
            if fallback:
                found["fallback"] = fallback
            if self.history:
                found["history"] = {
                    "included": bool(history),
                    "acts_outside_default_scope": len(self.history),
                }
            return found


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument(
        "--compact", action="store_true", help="VACUUM: no free pages (for packages)"
    )
    a = p.parse_args()
    index(a.root, a.compact)
