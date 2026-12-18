"""Generate bounded inflection alternatives for natural-language search."""

import re
import threading
from functools import lru_cache

from tools.build_snapshot import fold

STOP = {
    "a",
    "ale",
    "albo",
    "by",
    "czy",
    "co",
    "czekać",
    "do",
    "dla",
    "dlaczego",
    "gdzie",
    "gdy",
    "i",
    "ile",
    "jak",
    "jakie",
    "jaki",
    "kiedy",
    "kto",
    "mi",
    "mnie",
    "ma",
    "mogę",
    "można",
    "może",
    "na",
    "nie",
    "o",
    "od",
    "po",
    "powinno",
    "przez",
    "przy",
    "są",
    "się",
    "to",
    "u",
    "w",
    "we",
    "z",
    "za",
    "ze",
    "że",
    "jest",
    "być",
}
_local = threading.local()


@lru_cache(maxsize=8192)
def variants(word):
    if not word.isalpha() or len(word) > 42:
        return (fold(word),)
    if not hasattr(_local, "m"):
        import morfeusz2

        _local.m = morfeusz2.Morfeusz()
    m = _local.m
    lemmas = []
    for _, _, (original, lemma, tag, *_) in m.analyse(word):
        if (
            original.lower() != word
            or lemma in lemmas
            or tag.startswith(("ign", "brev", "interp"))
        ):
            continue
        lemmas.append(lemma)
    result = {fold(word): None}
    for lemma in lemmas[:3]:
        for form, _, tag, *_ in m.generate(lemma):
            if form.isalpha() and tag.startswith(
                ("subst", "adj", "fin", "inf", "ger", "imps", "praet")
            ):
                result[fold(form)] = None
            if len(result) >= 24:
                return tuple(result)
    return tuple(result)


def keywords(text):
    """Up to 10 distinct query words without stop words and very short words."""
    return list(
        dict.fromkeys(
            t
            for t in re.findall(r"[^\W_]+", text.lower())
            if t not in STOP and len(t) > 2
        )
    )[:10]


def expansion(text):
    return " OR ".join('("' + '" OR "'.join(variants(w)) + '")' for w in keywords(text))
