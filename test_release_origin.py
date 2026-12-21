"""LEXSCOPE_RELEASE_ORIGIN: a release candidate mirror with github.com paths (beta.3 U10/U11)."""

import os
import unittest
from unittest import mock

from tools import release_dist as rd
from tools import update


class MirrorOrigin(unittest.TestCase):
    def test_default_is_github(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(rd.ORIGIN_ENV, None)
            self.assertIsNone(rd.override())
            self.assertTrue(
                rd.asset_url("v1.0.0", "a.zip").startswith("https://github.com/")
            )
            self.assertTrue(
                update.releases_url().startswith("https://api.github.com/repos/")
            )
            self.assertFalse(rd._allowed("http://10.0.2.2:8765/x"))

    def test_mirror_replaces_downloads_api_and_redirect_hosts(self):
        with mock.patch.dict(os.environ, {rd.ORIGIN_ENV: "http://10.0.2.2:8765/"}):
            self.assertEqual(rd.override(), "http://10.0.2.2:8765")
            owner, repo, _ = rd.repository()
            self.assertEqual(
                rd.asset_url("v1.0.0", "a.zip"),
                f"http://10.0.2.2:8765/{owner}/{repo}/releases/download/v1.0.0/a.zip",
            )
            self.assertTrue(
                update.releases_url().startswith(
                    f"http://10.0.2.2:8765/api/repos/{owner}/{repo}/"
                )
            )
            self.assertTrue(rd._allowed("http://10.0.2.2:8765/y"))
            self.assertFalse(rd._allowed("https://github.com/y"))
            self.assertEqual(rd.allowed_hosts(), ("10.0.2.2",))

    def test_update_steps_keep_the_mirror(self):
        """update --yes runs the new code's bootstrap, source-verify, setup and selftest
        as children: they must ask the same mirror (U10), other LEXSCOPE_* do not leak."""
        env = {rd.ORIGIN_ENV: "http://127.0.0.1:8765", "LEXSCOPE_OTHER": "x"}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(update.subprocess, "run") as run,
        ):
            run.return_value = mock.Mock(returncode=0, stdout="{}")
            update.run_child(["python", "lexscope.py", "setup"])
        child = run.call_args.kwargs["env"]
        self.assertEqual(child[rd.ORIGIN_ENV], "http://127.0.0.1:8765")
        self.assertNotIn("LEXSCOPE_OTHER", child)


if __name__ == "__main__":
    unittest.main()
