"""Extraction-quality heuristics (QUALITY.md). They read text and never change it.

Everything here produces flags or a readable *view* of a text. Stored texts and unit
bodies stay byte-identical, so the SHA-256 concatenation check in tools/units.py holds.
"""

import re

# Dz.U. PDFs of roughly 2000-2009 embed a font whose Polish letters come out of
# pdftotext as Mac Roman characters of the Mac Central European code points
# (ł -> ∏, ą -> à, ę -> ´ ...). The mapping is 1:1, so a view keeps every offset.
POLISH = "ąćęłńśźżĄĆĘŁŃŚŹŻ"
MAC_VIEW = str.maketrans(
    {c.encode("mac_latin2").decode("mac_roman"): c for c in POLISH}
)
MOJIBAKE_MARKS = "∏´˝ƒ"
POLISH_MARKS = "łężń"


def font_mojibake(text):
    """True when the text layer uses the Mac CE glyph encoding described above."""
    odd = sum(text.count(c) for c in MOJIBAKE_MARKS)
    return odd >= 3 and odd > sum(text.count(c) for c in POLISH_MARKS)


def readable(text):
    """Same-length view with Mac CE letters repaired; for detection and search only."""
    return text.translate(MAC_VIEW) if font_mojibake(text) else text


VIEW_NOTE = (
    "readable view: Mac CE font glyphs mapped back to Polish letters, same length, so "
    "offsets match the raw text; nothing else is changed (raw=true for the original)"
)


def unit_view(body, flags):
    """(text, repaired) shown for a unit: the readable view of font_mojibake units,
    otherwise the body as stored. Same length; numbering, paragraphs, footnotes and
    uncertainty marks stay as extracted. flags: list or the JSON text of units.flags."""
    if "font_mojibake" in (flags or ()):
        return body.translate(MAC_VIEW), True
    return body, False


# Page furniture between two halves of one provision. pdftotext may drop a list marker of the
# next page into the footer ("©Kancelaria Sejmu\n\n3)\n\ns. 12/345"): it is kept.
SUP_DIGIT = "[⁰¹²³⁴⁵⁶⁷⁸⁹]"
SEJM_FOOTER = re.compile(
    r"(?:(?<=\s)|^)\d{4}-\d{2}-\d{2}\s*©\s?Kancelaria Sejmu\s*"
    r"(?P<keep>(?:(?:\d+[a-z]*\)|[a-z]{1,2}\)|[–-])\s*)*)s\.\s*\d+/\d+"
)
JOURNAL_HEADER = re.compile(
    r"\f\s*Dziennik Ustaw\s*[–-]\s?\d+\s?[–-]\s*Poz\.\s*\d+(?=\s)"
)
FOOTNOTE_MARK = re.compile(rf"(?m)^[^\S\n]*(?P<n>{SUP_DIGIT}+)⁾")
FOOTNOTE_OPENING = re.compile(
    r"(?:Zmian[ay]\b|Niniejsz|Minister\b|Dodan[aey]|Uchylon|Zmienion|Skreślon|Wprowadzon|"
    r"W brzmieniu|Ze zmian|Utraci[łl]|Oznaczenie|Przez art|Ust\.|Pkt |Obecnie|Uznan|"
    r"Wszed[łl]|Wejdzie|Wesz[łl]|Na podstawie|Stosownie|Z dniem|Nowe brzmienie|Zdanie)"
)
# a line that starts a provision: such text is never taken for a footnote
STRUCTURE = re.compile(r"(?m)^[^\S\n]*[„\"<\[]?(?:Art\.|§|\d+[a-z]*\.)\s")
FOOTNOTE_END = re.compile(r"(?<!\bU)(?<!\bpoz)(?<!\bstr)(?<!\bNr)(?<!\bz)[.;)”\"]$")
LONE_MARKER = re.compile(r"(?m)^[^\S\n]*(?:\d+[a-z]*|[a-z]{1,2})\)[^\S\n]*$")
FOOTNOTE_LIMIT = 6_000
BLANK = " \t\r\n\x07\x08"  # pdftotext leaves the control codes of some footnotes
LAYOUT_NOTE = (
    "page headers, footers and page footnotes are taken out of body; the footnotes are in "
    "footnotes (raw=true returns the text as extracted, with other offsets)"
)


def layout(view):
    """(text, footnotes, cuts) of a unit's readable view without page furniture.

    A provision that continues on the next page has the page footer, the running header and
    the page's footnotes in the middle of its sentence. They are cut out here for reading:
    footnotes, which start with a raised mark ("³⁾", tools/superscripts.py; "3)" is a point of
    the provision), are returned as [{mark, text}]. What does not look like a footnote stays.
    cuts: [(start, end)] removed from view, in order."""
    cuts, notes = [], []
    footers = list(SEJM_FOOTER.finditer(view))
    ends = [m.start() for m in footers]
    marks = list(FOOTNOTE_MARK.finditer(view))
    i = 0
    while i < len(marks):
        start = marks[i].start()
        stop = next((e for e in ends if e >= start), None)
        page = view.find("\f", start)
        if (
            stop is not None
            and not (0 <= page < stop)
            and stop - start <= FOOTNOTE_LIMIT
        ):
            block, last = view[start:stop], i  # bottom of a page of a unified text
            while last + 1 < len(marks) and marks[last + 1].start() < stop:
                last += 1
        else:  # one paragraph per mark
            end = re.compile(r"\n[^\S\n]*\n|\f|\Z").search(view, marks[i].end())
            if not view[marks[i].end() : end.start()].strip():
                end = re.compile(r"\n[^\S\n]*\n|\f|\Z").search(view, end.end())
            stop = end.start()
            if i + 1 < len(marks):
                stop = min(stop, marks[i + 1].start())
            block, last = view[start:stop], i
            if not FOOTNOTE_END.search(block.rstrip()):
                i += 1
                continue
        plain = LONE_MARKER.sub("", FOOTNOTE_MARK.sub("", block)).strip(BLANK)
        if (
            not FOOTNOTE_OPENING.match(plain)
            or STRUCTURE.search(block)
            or len(block) > FOOTNOTE_LIMIT
        ):
            i += 1
            continue
        at = start
        for m in LONE_MARKER.finditer(block):  # points of the provision printed inside
            cuts.append((at, start + m.start()))
            at = start + m.end()
        cuts.append((at, stop))
        own = marks[i : last + 1]
        texts = [
            " ".join(LONE_MARKER.sub("", t).split())
            for t in re.split(FOOTNOTE_MARK.pattern.replace("?P<n>", "?:"), block)[1:]
        ]
        if all(texts):
            notes += [
                {"mark": m["n"] + "⁾", "text": t}
                for m, t in zip(own, texts, strict=True)
            ]
        else:  # the marks were extracted before the texts: which is whose is not known
            notes.append(
                {
                    "mark": " ".join(m["n"] + "⁾" for m in own),
                    "text": " ".join(plain.split()),
                }
            )
        i = last + 1
    for m in footers:
        if m["keep"]:
            cuts += [(m.start(), m.start("keep")), (m.end("keep"), m.end())]
        else:
            cuts.append(m.span())
    cuts += [m.span() for m in JOURNAL_HEADER.finditer(view)]
    if not cuts:
        return view, notes, []
    merged = []
    for a, b in sorted(c for c in cuts if c[0] < c[1]):
        # the blank space around a cut goes with it, down to one line break
        while b < len(view) and view[b].isspace():
            b += 1
        while a > 0 and view[a - 1].isspace():
            a -= 1
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(b, merged[-1][1])
        else:
            merged.append([a, b])
    out, at = [], 0
    for k, (a, b) in enumerate(merged):
        if a > 0 and b > a:
            a += 1  # one of the removed blanks stays as the line break
            merged[k][0] = a
        out.append(view[at:a].rstrip() + "\n" if a > 0 else "")
        at = b
    out.append(view[at:])
    return "".join(out), notes, [tuple(c) for c in merged]


def view_offset(cuts, offset):
    """Offset in layout()'s text of a character of the full view."""
    return offset - sum(min(b, offset) - a for a, b in cuts if a < offset)


NOISE_CHARS = set("~|{}\\^_<>«»•·¦¬@#")
NOISE_LIMIT = 0.08  # share of malformed tokens; 109 of 14 618 texts reach 0.1


def noise_ratio(text):
    """Share of whitespace tokens that look like a damaged text layer, 0..1."""
    tokens = text.split()
    if not tokens:
        return 1.0
    bad = 0
    for token in tokens:
        core = token.strip(".,;:()„”\"'-–—!?")
        if not core:
            continue
        letters = sum(c.isalpha() for c in core)
        symbols = any(c in NOISE_CHARS for c in core)
        mixed = (
            letters > 1
            and any(c.isdigit() for c in core)
            and not re.fullmatch(r"\d+[a-z]{1,4}|[A-Za-z]+\d+|\d+[-–]?\w+", core)
        )
        case = letters >= 3 and re.search(r"[a-ząćęłńóśźż][A-ZĄĆĘŁŃÓŚŹŻ]", core)
        bad += bool(symbols or mixed or case)
    return bad / len(tokens)


def text_flags(text):
    """Act-level flags for the whole extracted text."""
    flags = []
    if font_mojibake(text):
        flags.append("font_mojibake")
    if len(text.split()) >= 50 and noise_ratio(readable(text)) >= NOISE_LIMIT:
        flags.append("garbled_text")
    return flags


def unsplit_reason(text, flags):
    """Why no heading was found; one short code (QUALITY.md, 81 unsplit acts)."""
    pages = text.split("\f")
    if pages and pages[-1] == "":
        pages.pop()
    chars = len("".join(text.split()))
    sparse = sum(len(p.strip()) < 80 for p in pages)
    if not pages or chars < 200 * len(pages) or sparse > len(pages) / 2:
        return "image_only"
    if "ocr_unverified" in flags:
        return "ocr_without_markers"
    if noise_ratio(readable(text)) >= NOISE_LIMIT:
        return "garbled_text_layer"
    if not re.search(r"Art\.\s*\d|§\s*\d", text):
        return "no_markers"
    return "markers_not_at_line_start"


# Footnotes of Dz.U. originals and of unified texts. The marker may stand on its own
# line. Only distinctive openings; ordinary points "1) minister właściwy ..." stay out.
FOOTNOTE = re.compile(
    r"(?m)^[^\S\n]*(?:\d{1,3}|\*{1,3})\)\s*(?:"
    r"Zmiany (?:tekstu jednolitego )?wymienionej|"
    r"Niniejsza ustawa (?:w zakresie|dokonuje|wdraża|służy)|"
    r"Minister [^\n]{0,200}kieruje działem|"
    r"(?:Dodan|Uchylon|Zmienion)[ya] przez|"
    r"W brzmieniu ustalonym przez|"
    r"Ze zmian(?:ą|ami) wprowadzon|"
    r"Utracił[a]? moc|"
    r"Oznaczenie [^\n]{0,80}(?:dyrektyw|publikacji)"
    r")"
)


def has_footnote(view):
    return bool(FOOTNOTE.search(view))


def _parse(label):
    m = re.fullmatch(r"(?:Art\.|§) (\d+)([a-z]*)", label)
    return (int(m[1]), m[2]) if m else None


def _superscript(n, plain):
    """k when n reads as plain followed by a flattened superscript k, else None."""
    s, p = str(n), str(plain)
    if len(s) <= len(p) or not s.startswith(p) or s[len(p)] == "0":
        return None
    k = int(s[len(p) :])
    return k if 1 <= k <= 40 else None


def superscript_suspects(labels):
    """Indexes of labels that look like 'Art. 21¹' flattened into 'Art. 211'.

    A digit after a letter ('Art. 4e1') is always suspect. A digit-only number needs
    a run starting at ¹ after the plain article (21 -> 211, 212 ...) that is followed
    by the same or the next plain number (21a or 22). Labels are never rewritten.
    """
    out = {i for i, label in enumerate(labels) if re.search(r"\d[a-z]+\d", label)}
    parsed = [_parse(label) for label in labels]
    plain, i = None, 0
    while i < len(parsed):
        item = parsed[i]
        if item is None:
            i += 1
            continue
        n, suffix = item
        if (
            plain is not None
            and not suffix
            and not plain < n <= plain + 3
            and _superscript(n, plain) == 1
        ):
            run, j, k = [i], i + 1, 2
            while j < len(parsed):
                if parsed[j] is None:
                    j += 1
                    continue
                if not parsed[j][1] and _superscript(parsed[j][0], plain) == k:
                    run.append(j)
                    j, k = j + 1, k + 1
                    continue
                break
            if j < len(parsed) and parsed[j] and parsed[j][0] in (plain, plain + 1):
                out.update(run)
                i = j
                continue
        plain = n
        i += 1
    return out


TITLES = (
    "ROZPORZĄDZENIE|USTAWA|OBWIESZCZENIE|ZARZĄDZENIE|UCHWAŁA|POSTANOWIENIE|DEKRET|"
    "INFORMACJA|OŚWIADCZENIE|KONSTYTUCJA|UMOWA|PROTOKÓŁ|KONWENCJA|ROZKAZ|"
    "ROZPORZÑDZENIE|ZARZÑDZENIE|UCHWA¸A|OÂWIADCZENIE|PROTOKÓ¸"
)
POSITION = re.compile(
    rf"(?m)^[^\S\n]*(?P<number>[0-9]{{1,5}})[^\S\n]*\n(?:[^\S\n]*\n)*[^\S\n]*(?:{TITLES})\b"
)
NEARBY = 30  # positions printed together in one issue are close to each other


def position_headings(text, eli):
    """[(offset, number, own)] for Dz.U. position headings ('98' over 'ROZPORZĄDZENIE').

    Only returned when the act's own heading and at least one other heading are found.
    Numbers far from the act's own position are ignored (page numbers).
    """
    if not eli or not re.fullmatch(r"DU/\d{4}/\d+", eli):
        return []
    own = int(eli.rsplit("/", 1)[1])
    found = []
    for m in POSITION.finditer(text):
        n = int(m["number"])
        if abs(n - own) <= NEARBY:
            found.append((m.start(), n, n == own))
    if not any(o for *_, o in found) or all(o for *_, o in found):
        return []
    return found


def foreign_positions(text, eli):
    """Other position numbers printed in a text whose own heading was not found."""
    if not eli or not re.fullmatch(r"DU/\d{4}/\d+", eli):
        return []
    own = int(eli.rsplit("/", 1)[1])
    numbers = {int(m["number"]) for m in POSITION.finditer(text)}
    return sorted(n for n in numbers if n != own and abs(n - own) <= NEARBY)
