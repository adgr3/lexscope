"""Network-independent tests of aggregate inventory and cross-source checks."""

import sqlite3
import unittest
from unittest.mock import patch

from tools import coverage_saos as coverage


class SaosTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE documents (source,source_id,original_source,original_id,sentence_flag,text_bytes);
        INSERT INTO documents VALUES
        ('saos','9','COMMON_COURT','uid1',1,20),
        ('saos','12','COMMON_COURT','uid2',0,0),
        ('pl-court-enriched','uid1',NULL,NULL,1,18);
        """)

    def test_overlap(self):
        self.assertEqual(coverage.local(self.db, "COMMON_COURT"), (2, 1, 1))
        self.assertEqual(coverage.common_match(self.db)["matched_original_ids"], 1)
        with patch.object(
            coverage,
            "request",
            return_value={
                "data": {
                    "id": 9,
                    "courtType": "COMMON",
                    "source": {"judgmentId": "uid1"},
                }
            },
        ):
            check = coverage.inspect_id(self.db, 9)
            self.assertTrue(check["same_original_id"])
            self.assertTrue(check["juddges_match"])

    def test_ignored_filter(self):
        with (
            patch.object(
                coverage,
                "request",
                return_value={
                    "queryTemplate": {
                        "courtType": {"value": "COMMON"},
                        "judgmentTypes": {"value": []},
                    }
                },
            ),
            self.assertRaisesRegex(ValueError, "Filters ignored"),
        ):
            coverage.counts("COMMON", True)

    def test_cache_gap(self):
        with patch.object(coverage, "counts", side_effect=[{"count": 8}, {"count": 6}]):
            result = coverage.audit_one(self.db, "COMMON", "COMMON_COURT")
        self.assertEqual(result["min_missing_ids"], 6)
