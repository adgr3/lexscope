"""Word-level comparison of two unit texts (D02, side-by-side view).

Tokens are words with their following whitespace; whitespace differences (line
breaks from PDF extraction) are ignored when matching. The result is a list of
operations: equal, delete (only in A), insert (only in B) and replace (A text
replaced by B text). Concatenating the A sides gives text A, the B sides text B.
"""

import re
from difflib import SequenceMatcher

TOKEN = re.compile(r"\S+\s*|\s+")
MAX_CHARS = 30000


def tokens(text):
    return TOKEN.findall(text)


def diff(a, b):
    ta, tb = tokens(a), tokens(b)
    ka = [t.strip() for t in ta]
    kb = [t.strip() for t in tb]
    sm = SequenceMatcher(None, ka, kb, autojunk=False)
    ops = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        ops.append({"op": tag, "a": "".join(ta[i1:i2]), "b": "".join(tb[j1:j2])})
    words_a = sum(1 for k in ka if k)
    words_b = sum(1 for k in kb if k)
    same = sum(
        sum(1 for k in ka[i1:i2] if k)
        for tag, i1, i2, _, _ in sm.get_opcodes()
        if tag == "equal"
    )
    return {
        "ops": ops,
        "similarity": round(sm.ratio(), 4),
        "words": {"a": words_a, "b": words_b, "common": same},
    }
