"""Small offline regression tests for the PDF text inventory."""

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.extract_texts import extract, selected


class TextInventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pdf = self.root / "cache/pdf"
        self.pdf.mkdir(parents=True)
        self.eli = "DU/2000/1"

    def test_select_and_missing(self):
        p = self.root / "cache/eli/list/DU"
        p.mkdir(parents=True)
        row = {"type": "Ustawa", "ELI": self.eli, "status": "obowiązujący"}
        (p / "2000.json").write_text(
            json.dumps({"items": [row, dict(row, ELI="DU/2000/2", status="uchylony")]}),
            encoding="utf-8",
        )
        self.assertEqual(selected(self.root), {self.eli: "Ustawa"})
        result = extract(self.root, self.root, self.eli, "Ustawa", 60)
        self.assertEqual(result["flags"], ["missing_pdf"])
        self.assertIsNone(result["file"])

    @patch("tools.extract_texts.subprocess.run")
    def test_source_preference_and_page_boundaries(self, run):
        for kind in ("U", "O"):
            (self.pdf / f"DU-2000-1-{kind}.pdf").write_bytes(kind.encode())
        body = "Art. 38a. Próba\fArt. 38a. Inna treść\f".encode()
        run.return_value = subprocess.CompletedProcess([], 0, body, b"")
        result = extract(self.root, self.root, self.eli, "Ustawa", 60)
        self.assertEqual(result["kind"], "U")
        self.assertEqual(result["pdf_sha256"], hashlib.sha256(b"U").hexdigest())
        self.assertEqual(result["pages"], 2)
        self.assertIn("sparse_page", result["flags"])
        self.assertEqual((self.root / result["file"]).read_bytes(), body)

    @patch("tools.extract_texts.subprocess.run")
    def test_no_text_layer(self, run):
        (self.pdf / "DU-2000-1-O.pdf").write_bytes(b"fixture")
        run.return_value = subprocess.CompletedProcess([], 0, b"\f\f", b"")
        result = extract(self.root, self.root, self.eli, "Ustawa", 60)
        self.assertEqual(result["kind"], "O")
        self.assertEqual(result["pages"], 2)
        self.assertEqual(result["flags"], ["empty"])
        self.assertIsNone(result["file"])
