import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from tools.judgment_text import display_text, html_to_text, is_html, public_url

SAMPLE = (
    "<p>Sygnatura akt II AKa 1/23</p>\n    \n    <div>\n      <h2>WYROK</h2>\n"
    "      <p>\n<strong>\n<!-- -->Sąd Apelacyjny w składzie:</strong>\n</p>\n"
    '      <p>oskarżonego z <a href="http://isap.sejm.gov.pl/x">art. 12 § 1 kk</a>'
    ' <span class="anon-block">M. B.</span></p>\n    </div>'
)


class ConvertTests(unittest.TestCase):
    def test_paragraphs_and_inline_markup(self):
        self.assertEqual(
            html_to_text(SAMPLE),
            "Sygnatura akt II AKa 1/23\n\nWYROK\n\nSąd Apelacyjny w składzie:\n\n"
            "oskarżonego z art. 12 § 1 kk M. B.",
        )

    def test_entities_and_special_characters(self):
        text = html_to_text(
            "<p>a&nbsp;b &lt;tag&gt; &amp;amp; &sect;&#167;&#xA7; "
            "Zażółć gęślą jaźń &quot;x&quot; &#8222;cytat&#8221; &bogus;</p>"
        )
        self.assertEqual(
            text, 'a b <tag> &amp; §§§ Zażółć gęślą jaźń "x" „cytat” &bogus;'
        )

    def test_table_rows_and_cells(self):
        text = html_to_text(
            "<p>Przed</p><table><tr><th>Lp.</th><th>Kwota</th></tr>"
            "<tr><td>1</td><td><p>100&nbsp;zł</p></td></tr></table><p>Po</p>"
        )
        self.assertEqual(text, "Przed\n\nLp. | Kwota\n1 | 100 zł\n\nPo")

    def test_lists_breaks_and_nesting(self):
        text = html_to_text(
            "<div><div><p>Wstęp<br>druga linia<br/>trzecia</p></div>"
            "<ul><li>jeden</li><li>dwa <b>pogrubione</b></li></ul>"
            "<ol><li>pierwszy</li><li>drugi</li></ol></div>"
        )
        self.assertEqual(
            text,
            "Wstęp\ndruga linia\ntrzecia\n\n- jeden\n- dwa pogrubione\n\n"
            "1. pierwszy\n2. drugi",
        )

    def test_script_style_and_hidden_content_removed(self):
        text = html_to_text(
            "<p>A</p><script>alert('x')</script><style>p{color:red}</style>"
            '<p onclick="alert(1)">B<img src=x onerror=alert(2)></p>'
            "<SCRIPT type='text/javascript'>document.write('<p>C</p>')</SCRIPT>"
            "<!-- <p>ukryte</p> --><p>D</p>"
        )
        self.assertEqual(text, "A\n\nB\n\nD")
        for word in ("alert", "color", "onerror", "document", "ukryte"):
            self.assertNotIn(word, text)

    def test_malformed_markup(self):
        self.assertEqual(
            html_to_text("<p>a < b i c > d<p>nowy <b>niezamknięty<div>blok"),
            "a < b i c > d\n\nnowy niezamknięty\n\nblok",
        )
        self.assertEqual(html_to_text("<p>koniec <"), "koniec <")
        self.assertEqual(html_to_text(""), "")

    def test_detection_leaves_plain_sources_alone(self):
        plain = "RTT do <40 ms\nplan < zaangażowanie, b) plan\n<>\n&amp; <b>?"
        self.assertFalse(is_html("a < b, c > d\n<>"))
        self.assertTrue(is_html(SAMPLE))
        self.assertEqual(display_text("uzp-kio", plain), (plain, "text"))
        self.assertEqual(display_text("pl-nsa-enriched", SAMPLE), (SAMPLE, "text"))
        self.assertEqual(
            display_text("saos", "Sygn. akt\n<>"), ("Sygn. akt\n<>", "text")
        )
        self.assertEqual(display_text("saos", SAMPLE)[1], "html")


class LinkTests(unittest.TestCase):
    def test_links(self):
        self.assertEqual(
            public_url("saos", "999901"), "https://www.saos.org.pl/judgments/999901"
        )
        self.assertEqual(
            public_url("pl-nsa-enriched", "/doc/000000FFFF"),
            "https://orzeczenia.nsa.gov.pl/doc/000000FFFF",
        )
        for source, sid in [
            ("saos", "0"),
            ("saos", "12a"),
            ("saos", "1/../2"),
            ("saos", " 999901"),
            ("saos", "١٢٣"),
            ("saos", None),
            ("pl-nsa-enriched", "/doc/000000FFFF/../x"),
            ("pl-nsa-enriched", "//evil.example/doc/000000FFFF"),
            ("pl-nsa-enriched", "/doc/javascript:1"),
            (
                "pl-court-enriched",
                "150500000000503_I_ACa_000001_2015_Uz_2015-01-27_001",
            ),
            ("uzp-kio", "uzp_orzeczenia_pl_1"),
            ("other", "1"),
        ]:
            self.assertIsNone(public_url(source, sid), (source, sid))


@unittest.skipUnless(importlib.util.find_spec("pyarrow"), "install the audit extra")
class ReadTests(unittest.TestCase):
    def test_pages_are_contiguous_and_original_kept(self):
        from tools.audit_judgments import run
        from tools.search_judgments import read

        body = SAMPLE + "".join(
            f"<p>Akapit {i} &amp; <b>§ {i}</b> zażółć</p><table><tr><td>{i}</td>"
            f"<td>x&lt;y</td></tr></table><script>alert({i})</script>"
            for i in range(60)
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saos = root / "cache/saos/j"
            saos.mkdir(parents=True)
            raw = json.dumps({"id": 7, "textContent": body}).encode()
            (saos / "7.json").write_bytes(raw)
            run(root, root / "out")
            cat = root / "out/judgments.sqlite"
            full = read(root, cat, 1, 0, 50000)
            self.assertEqual(full["format"], "html")
            self.assertEqual(full["url"], "https://www.saos.org.pl/judgments/7")
            text = full["body"]
            self.assertEqual(full["total"], len(text))
            self.assertEqual(text, html_to_text(body))
            self.assertNotRegex(text, r"</?(p|b|td|tr|table|script)\b|&(amp|lt);|alert")
            self.assertIn("0 | x<y", text)
            for length in (7, 100, 333, 4096):
                pages, offset = [], 0
                while offset < full["total"]:
                    page = read(root, cat, 1, offset, length)
                    self.assertEqual(page["offset"], offset)
                    self.assertLessEqual(len(page["body"]), length)
                    pages.append(page["body"])
                    offset += length
                self.assertEqual("".join(pages), text, length)
            original = read(root, cat, 1, 0, 50000, raw=True)
            self.assertEqual(original["body"], body)
            self.assertEqual(original["format"], "original")
            self.assertEqual((saos / "7.json").read_bytes(), raw)
            with self.assertRaises(ValueError):
                read(root, cat, 1, -1, 10)
            with self.assertRaises(ValueError):
                read(root, cat, 1, 0, 0)


if __name__ == "__main__":
    unittest.main()
