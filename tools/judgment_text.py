"""Display text and public links for stored judgments. Source data is never modified."""

import re
from html.parser import HTMLParser

BLOCKS = {
    "address", "article", "aside", "blockquote", "body", "caption", "center",
    "dd", "div", "dl", "dt", "figcaption", "figure", "footer", "form", "h1",
    "h2", "h3", "h4", "h5", "h6", "header", "hr", "html", "main", "nav", "p",
    "pre", "section",
}  # fmt: skip
HIDDEN = {
    "head", "iframe", "noscript", "object", "script", "select", "style", "svg",
    "template", "textarea", "title",
}  # fmt: skip
MARKUP = re.compile(
    r"</?(?:p|div|br|table|tr|td|th|h[1-6]|ul|ol|li|blockquote|pre|section|"
    r"article|body|html)\b[^<>]*>",
    re.IGNORECASE,
)
SPACE = re.compile(r"\s+")


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.newlines = 0
        self.space = False
        self.hidden = 0
        self.pre = 0
        self.lists = []
        self.cells = []

    def brk(self, n):
        self.newlines = max(self.newlines, n)

    def emit(self, text):
        if not text:
            return
        if self.out and self.newlines:
            self.out.append("\n" * self.newlines)
        elif self.out and self.space:
            self.out.append(" ")
        self.newlines = 0
        self.space = False
        self.out.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in HIDDEN:
            self.hidden += 1
        elif tag == "br":
            if self.out:
                self.newlines = min(2, self.newlines + 1)
        elif tag in ("td", "th"):
            if self.cells and self.cells[-1]:
                self.emit("|")
                self.space = True
            if self.cells:
                self.cells[-1] += 1
        elif self.cells and self.cells[-1] and tag in BLOCKS:
            self.space = True
        elif tag == "tr":
            self.brk(1)
            if self.cells:
                self.cells[-1] = 0
        elif tag == "table":
            self.brk(2)
            self.cells.append(0)
        elif tag in ("ul", "ol"):
            self.brk(2 if not self.lists else 1)
            self.lists.append([tag, 0])
        elif tag == "li":
            self.brk(1)
            if self.lists:
                self.lists[-1][1] += 1
            kind, n = self.lists[-1] if self.lists else ("ul", 1)
            self.emit(f"{n}." if kind == "ol" else "-")
            self.space = True
        elif tag in BLOCKS:
            self.brk(2)
            self.pre += tag == "pre"

    def handle_endtag(self, tag):
        if tag in HIDDEN:
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("td", "th") or (self.cells and self.cells[-1] and tag in BLOCKS):
            self.space = True
        elif tag == "tr":
            self.brk(1)
        elif tag == "table":
            if self.cells:
                self.cells.pop()
            self.brk(2)
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.brk(2 if not self.lists else 1)
        elif tag == "li":
            self.brk(1)
        elif tag in BLOCKS:
            self.brk(2)
            if tag == "pre":
                self.pre = max(0, self.pre - 1)

    def handle_data(self, data):
        if self.hidden:
            return
        if self.pre:
            lines = data.replace("\r\n", "\n").split("\n")
            for i, line in enumerate(lines):
                if i:
                    self.newlines = min(2, self.newlines + 1) if self.out else 0
                self.emit(line.replace("\xa0", " "))
            return
        if data[:1].isspace():
            self.space = True
        words = SPACE.sub(" ", data).strip()
        self.emit(words)
        if words and data[-1:].isspace():
            self.space = True

    def text(self):
        self.close()
        lines = "".join(self.out).split("\n")
        return "\n".join(line.rstrip() for line in lines).strip("\n")


def html_to_text(html):
    """Readable plain text with paragraph breaks. Scripts, styles and comments are dropped."""
    parser = _Text()
    parser.feed(html)
    return parser.text()


def is_html(text):
    return bool(MARKUP.search(text))


def display_text(source, text):
    """Return (text, format). Only SAOS stores HTML markup; other sources stay unchanged."""
    if source == "saos" and is_html(text):
        return html_to_text(text), "html"
    return text, "text"


LINKS = {
    "saos": (re.compile(r"[1-9][0-9]{0,11}"), "https://www.saos.org.pl/judgments/{}"),
    "pl-nsa-enriched": (re.compile(r"/doc/[0-9A-F]{10}"), "https://orzeczenia.nsa.gov.pl{}"),
}  # fmt: skip


def public_url(source, source_id):
    """Deterministic public page for a stored identifier, or None. Never fetched."""
    if source not in LINKS or not isinstance(source_id, str):
        return None
    pattern, template = LINKS[source]
    if not pattern.fullmatch(source_id):
        return None
    return template.format(source_id)
