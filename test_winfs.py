import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import winfs


def busy(code=5):
    e = PermissionError(13, "Odmowa dostępu")
    e.winerror = code
    return e


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        self.now, self.pauses = 0.0, []

    def sleep(self, s):
        self.pauses.append(s)
        self.now += s

    def run_with(self, effects, src="a"):
        with mock.patch.object(winfs.os, "replace", side_effect=effects) as r:
            winfs.replace(src, "b", True, self.sleep, lambda: self.now)
        return r.call_count

    def test_waits_until_the_scanner_lets_go(self):
        self.assertEqual(self.run_with([busy(), busy(32), None]), 3)
        self.assertEqual(self.pauses, [0.05, 0.1])

    def test_gives_up_with_the_original_error(self):
        with self.assertRaises(PermissionError):
            self.run_with([busy()] * 500)
        self.assertGreaterEqual(self.now, winfs.WAIT_FILE)
        self.assertLess(self.now, winfs.WAIT_FILE + 2)

    def test_other_errors_are_not_retried(self):
        for e in (FileNotFoundError(2, "x"), busy(19)):
            with self.assertRaises(OSError):
                self.run_with([e, None])
        self.assertEqual(self.pauses, [])

    def test_real_directory(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "a"
            src.mkdir()
            (src / "f").write_text("x")
            winfs.replace(src, Path(d) / "b", True)
            self.assertEqual((Path(d) / "b" / "f").read_text(), "x")


if __name__ == "__main__":
    unittest.main()
