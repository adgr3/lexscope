import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import lexscope as law


class Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite"
        self.assertEqual(law.ingest(self.db, law.SAMPLE), 244)

    def test_duplicates_and_rollback(self):
        src = self.db.with_suffix(".jsonl")
        row = {
            "eli": "DU/2000/1",
            "title": "Test",
            "label": "Art. 38a",
            "revision": "r1",
            "text": "Próba",
            "unit": "first",
        }

        def load(rows):
            src.write_text(
                "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
            )
            law.ingest(self.db, src)

        load([row, dict(row, unit="second")])
        results = law.search(self.db, "art 38a")
        self.assertEqual(len(results), 2)
        with self.assertRaises(sqlite3.IntegrityError):
            load([row, row])
        self.assertEqual(results, law.search(self.db, "art 38a"))
        load([dict(row, revision="r2", text="Update")])
        self.assertEqual(law.search(self.db, "proba"), [])
        self.assertEqual(law.fetch(self.db, results[0]["id"])["body"], "Próba")

    async def test_mcp(self):
        law.ingest(self.db, law.SAMPLE)
        config = StdioServerParameters(
            command=sys.executable, args=[law.__file__, "--db", str(self.db), "mcp"]
        )
        async with stdio_client(config) as (r, w), ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            self.assertEqual({t.name for t in tools}, {"search_law", "get_article"})
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
            result = await s.call_tool("search_law", {"query": "wolnosc wyrazania"})
            first = result.structuredContent["results"][0]
            self.assertEqual(first["label"], "Art. 54")
            article = await s.call_tool("get_article", {"id": first["id"]})
            self.assertIn("Cenzura prewencyjna", article.structuredContent["body"])
