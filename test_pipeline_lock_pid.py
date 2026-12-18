"""pid_alive never signals a process (on Windows os.kill(pid, 0) terminates it; S12)."""

import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from tools.pipeline import pid_alive


class TestPidAlive(unittest.TestCase):
    def test_own_process_is_alive(self):
        self.assertTrue(pid_alive(os.getpid()))

    def test_invalid_pids(self):
        for pid in (0, -1, None, "12"):
            self.assertFalse(pid_alive(pid))

    def test_finished_process_is_dead(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(pid_alive(p.pid))

    @unittest.skipIf(os.name == "nt", "POSIX branch")
    def test_posix_uses_signal_zero_only(self):
        with patch("os.kill") as kill:
            pid_alive(12345)
        kill.assert_called_once_with(12345, 0)


if __name__ == "__main__":
    unittest.main()
