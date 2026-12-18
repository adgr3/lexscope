"""Identity evidence for judgments from different sources: case numbers, courts, texts.

Pure functions without I/O. Used by the deduplication report and the incremental importer.
Evidence order: (1) source + source ID, (2) normalised signature + date + court, (3) text.
Nothing here merges or deletes records. Results are labels for review.
"""

import datetime
import hashlib
import re
import unicodedata
import zlib

try:
    from tools.judgment_text import display_text
except ImportError:  # run as python tools/...
    from judgment_text import display_text

ROMAN = {
    1: "I", 2: "II", 3: "III", 4: "IV", 5: "V", 6: "VI", 7: "VII", 8: "VIII",
    9: "IX", 10: "X", 11: "XI", 12: "XII", 13: "XIII", 14: "XIV", 15: "XV",
    16: "XVI", 17: "XVII", 18: "XVIII", 19: "XIX", 20: "XX",
}  # fmt: skip
DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_PREFIX = re.compile(r"^\s*(?:sygn(?:atura)?\.?\s*(?:akt)?\s*[:.]?\s*)", re.IGNORECASE)
_ROMAN_DIGIT = re.compile(r"^([IVX]+)(\d+)\b")
_ARABIC_DIV = re.compile(r"^(\d{1,2})(?=\s+[A-Z])")
_YEAR4 = re.compile(r"/((?:19|20)\d{2})$")
_KIO = re.compile(r"^(KIO(?:/UZP)?)\s*/\s*(?=\d)")


def normalize_signature(sig):
    """Canonical case number for comparison, or None.

    Handles whitespace, case, the 'Sygn. akt' prefix, spaces around '/' and '-', dash variants,
    leading zeros, an arabic division number ('2 AKa' -> 'II AKA'), a digit glued to the roman
    division ('I1 C' -> 'I 1 C'), 'KIO/123/10' -> 'KIO 123/10' and four-digit years ('/2023' -> '/23').
    The display signature stays unchanged in the source; this key only groups candidates.
    """
    if not sig or not isinstance(sig, str):
        return None
    s = unicodedata.normalize("NFKC", sig).translate(DASHES)
    s = _PREFIX.sub("", s).replace("\xa0", " ")
    s = re.sub(r"\s+", " ", s).strip().upper().rstrip(".,;")
    s = re.sub(r"\s*([/-])\s*", r"\1", s)
    s = _KIO.sub(r"\1 ", s)
    s = _ROMAN_DIGIT.sub(r"\1 \2", s)
    m = _ARABIC_DIV.match(s)
    if m and int(m[1]) in ROMAN:
        s = ROMAN[int(m[1])] + s[m.end() :]
    s = re.sub(r"(?<![\d/])0+(\d)", r"\1", s)
    s = _YEAR4.sub(lambda y: "/" + y[1][2:], s)
    return s or None


_HEADER_SIG = re.compile(
    r"\bsygn\.?\s*akt\.?\s*:?\s*([^\n]{3,60})|\b(KIO(?:\s*/\s*UZP)?[ /]+\d+\s*/\s*\d+)",
    re.IGNORECASE,
)


def header_signature(text, window=800):
    """Case number written at the top of a text ('Sygn. akt: KIO/UZP 777/08'), or None."""
    m = _HEADER_SIG.search((text or "")[:window])
    if not m:
        return None
    raw = m[1] or m[2]
    raw = re.split(r"\s{2,}|\b(?:WYROK|POSTANOWIENIE|UCHWAŁA)\b", raw)[0]
    return normalize_signature(raw)


MONTHS = [
    "stycznia", "lutego", "marca", "kwietnia", "maja", "czerwca", "lipca", "sierpnia",
    "września", "października", "listopada", "grudnia",
]  # fmt: skip
_HEADER_DATE = re.compile(
    r"\bdnia\s+(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(\d{4})", re.IGNORECASE
)


def header_date(text, window=1500):
    """First 'dnia 8 września 2025' in the header as ISO date, or None."""
    m = _HEADER_DATE.search((text or "")[:window])
    if not m:
        return None
    try:
        return datetime.date(
            int(m[3]), MONTHS.index(m[2].lower()) + 1, int(m[1])
        ).isoformat()
    except ValueError:
        return None


def split_signatures(sig):
    """SAOS joins several case numbers with '; '. Returns distinct normalised keys."""
    if not sig:
        return []
    keys = (normalize_signature(part) for part in re.split(r"\s*[;,]\s*(?=\S)", sig))
    return list(dict.fromkeys(k for k in keys if k))


_FOLD = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


def fold(text):
    """Lower case without Polish diacritics. Other accents go through NFKD."""
    text = text.translate(_FOLD)
    if not text.isascii():
        text = _COMBINING.sub("", unicodedata.normalize("NFKD", text))
    return text.casefold()


_COMBINING = re.compile(r"[̀-ͯ]")


CITY_ABBREV = {"wlkp": "wielkopolskim", "maz": "mazowieckim", "tryb": "trybunalskim"}
_COURT = re.compile(
    r"^(?:sad\s*)?(apelacyjny|okregowy|rejonowy)\s*(?:(?:w|we|dla)\b\s*)?(.*)$"
)
SAOS_TYPES = {
    "SUPREME": "sn",
    "SUPREME_COURT": "sn",
    "CONSTITUTIONAL_TRIBUNAL": "tk",
    "NATIONAL_APPEAL_CHAMBER": "kio",
}
UNKNOWN = "unknown"


def _place(text):
    words = re.findall(r"[a-z]+", text)
    return "-".join(CITY_ABBREV.get(w, w) for w in words if w not in ("w", "we"))


def court_key(court, signature=None):
    """Canonical court identity, e.g. 'nsa', 'wsa:warszawie', 'so:warszawa-praga-warszawie',
    'sn', 'tk', 'kio' or 'unknown'. Admin courts before 2004 ('NSA oz.') get 'nsa-oz:<city>'.
    A KIO signature identifies the KIO even when the court field is missing."""
    raw = (court or "").strip()
    if raw in SAOS_TYPES:
        return SAOS_TYPES[raw]
    f = fold(raw)
    f = re.sub(r"\bapelacyjnyw\b", "apelacyjny w", f)
    f = re.sub(r"\bokregowyw\b", "okregowy w", f)
    f = re.sub(r"\brejonowyw\b", "rejonowy w", f)
    f = re.sub(r"\s+", " ", f).strip()
    if f in ("naczelny sad administracyjny", "nsa") or f.startswith("nsa w warszawie"):
        return "nsa"
    if f.startswith("nsa oz"):
        return "nsa-oz:" + _place(f[6:])
    if f.startswith("wojewodzki sad administracyjny"):
        return "wsa:" + _place(f[len("wojewodzki sad administracyjny") :])
    if f in ("sad najwyzszy",):
        return "sn"
    if f in ("trybunal konstytucyjny",):
        return "tk"
    if f in ("kio", "krajowa izba odwolawcza"):
        return "kio"
    m = _COURT.match(f)
    if m and m[2]:
        return (
            {"apelacyjny": "sa", "okregowy": "so", "rejonowy": "sr"}[m[1]]
            + ":"
            + _place(m[2])
        )
    sig = normalize_signature(signature)
    if sig and sig.startswith("KIO"):
        return "kio"
    return UNKNOWN


def court_relation(a, b):
    """'same', 'conflict' or 'unknown' for two court keys."""
    if UNKNOWN in (a, b):
        return "unknown"
    return "same" if a == b else "conflict"


# Anonymisation marks differ between portals: [...], (...), […], X., A. B.
_ANON = re.compile(r"\[\s*(?:\.\.\.|…)\s*\]|\(\s*(?:\.\.\.|…)\s*\)|…|\.\.\.")


def plain_text(source, body):
    """Text used for hashing and indexing. SAOS HTML is converted; others unchanged."""
    return display_text(source, body or "")[0]


def text_tokens(text):
    text = _ANON.sub(" ", fold(text))
    return re.findall(r"[a-z0-9]+", text)


def text_hash(tokens):
    """SHA-1 of the normalised token stream (case, diacritics, spacing, punctuation ignored)."""
    return hashlib.sha1(" ".join(tokens).encode()).hexdigest() if tokens else None


def shingles(tokens, k=4):
    """Set of 32-bit hashes of k-word shingles. Single-letter tokens (initials) are dropped
    so that different anonymisation of names does not dominate the measure."""
    words = [t for t in tokens if len(t) > 1]
    if len(words) < k:
        return {zlib.crc32(" ".join(words).encode())} if words else set()
    return {
        zlib.crc32(" ".join(words[i : i + k]).encode())
        for i in range(len(words) - k + 1)
    }


MINHASH = 64
_MASK = (1 << 64) - 1
_COEF = [
    (
        int.from_bytes(hashlib.sha256(b"a%d" % i).digest()[:8], "big") | 1,
        int.from_bytes(hashlib.sha256(b"b%d" % i).digest()[:8], "big"),
    )
    for i in range(MINHASH)
]


def minhash(shingle_set):
    """64 MinHash values (multiply-shift hashing modulo 2**64, top 32 bits).
    Estimated Jaccard is the share of equal positions."""
    if not shingle_set:
        return None
    try:
        import numpy as np
    except ImportError:  # pragma: no cover - numpy comes with pyarrow
        return tuple(
            min(((a * x + b) & _MASK) >> 32 for x in shingle_set) for a, b in _COEF
        )
    xs = np.fromiter(shingle_set, dtype=np.uint64, count=len(shingle_set))
    with np.errstate(over="ignore"):
        return tuple(
            int(((xs * np.uint64(a) + np.uint64(b)) >> np.uint64(32)).min())
            for a, b in _COEF
        )


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def minhash_similarity(a, b):
    if not a or not b:
        return 0.0
    return sum(x == y for x, y in zip(a, b, strict=True)) / len(a)


SAME_TEXT = 0.8
DIFFERENT_TEXT = 0.2


def classify(a, b):
    """Label a candidate pair with the same normalised signature.

    a and b are dicts with keys: source, source_id, original_id, date, court (court key),
    hash and similarity (0-1, may be None when a text is missing). Returns (label, reason).
    Labels: 'same', 'distinct', 'uncertain'. Order of evidence follows the task:
    source ID first, then signature + date + court, then text.
    """
    if a["source"] == b["source"] and a["source_id"] == b["source_id"]:
        return "same", "source_id"
    ids_a = {a["source_id"], a.get("original_id")} - {None, ""}
    ids_b = {b["source_id"], b.get("original_id")} - {None, ""}
    if a["source"] != b["source"] and ids_a & ids_b:
        return "same", "original_id"
    sim = a.get("similarity")
    text_same = a.get("hash") is not None and a.get("hash") == b.get("hash")
    near = sim is not None and sim >= SAME_TEXT
    far = sim is not None and sim < DIFFERENT_TEXT and not text_same
    court = court_relation(a["court"], b["court"])
    dated = bool(a["date"]) and bool(b["date"])
    if dated and a["date"] != b["date"] or court == "conflict":
        what = "court" if court == "conflict" else "date"
        if text_same or near:
            return "uncertain", f"{what}_differs_text_same"
        return "distinct", f"{what}_differs"
    if not dated:
        if court == "same" and text_same:
            return "same", "signature_court_hash_date_missing"
        if far:
            return "distinct", "different_text_date_missing"
        return "uncertain", "date_missing"
    if court == "same":
        if text_same:
            return "same", "signature_date_court_hash"
        if near and a["source"] == b["source"]:
            # one publisher, one formatting: a different text under another ID is often a
            # separate decision in the same case (e.g. several postanowienia on one day)
            return "uncertain", "same_source_near_text"
        if near:
            return "same", "signature_date_court_near_text"
        if far:
            return "distinct", "different_text_same_case"
        if sim is None:
            return "uncertain", "text_missing"
        return "uncertain", "partial_text_overlap"
    # court unknown on at least one side: text must carry the decision
    if text_same:
        return "same", "signature_date_hash_court_unknown"
    if far:
        return "distinct", "different_text_court_unknown"
    return "uncertain", "court_unknown"
