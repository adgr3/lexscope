"""Portable smoke script tools/smoke.py (N12): it must pass on a working install.

The script itself uses a temporary --db and --target; nothing in data/ is written.
"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class SmokeTest(unittest.TestCase):
    def test_smoke_passes_and_prints_one_json_object(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("LEXSCOPE_")}
        p = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "smoke.py"), "--json"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            timeout=600,
            check=False,
        )
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        report = json.loads(p.stdout)
        self.assertTrue(report["ok"])
        self.assertEqual(
            [s["step"] for s in report["steps"]],
            ["doctor", "index", "search", "get", "mcp", "setup_dry_run"],
        )


if __name__ == "__main__":
    unittest.main()
