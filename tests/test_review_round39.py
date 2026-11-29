"""The hook tests read their throwaway remotes in a way that works whatever git's safe.bareRepository setting is,
and a read that fails is an error. Found 2026-11-29: in a terminal where git refuses a bare repository it finds by
folder, 11 hook tests failed ("the push arrived" read back nothing) and, worse, a test that compared the remote
before and after a blocked push compared two failed reads and passed without having looked."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import remote_ref, remote_refs

EXPLICIT = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.bareRepository", "GIT_CONFIG_VALUE_0": "explicit"}


@unittest.skipUnless(shutil.which("git"), "needs git")
class ReadingABareRemote(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        tmp = Path(self._td.name)
        self.remote, work = tmp / "remote.git", tmp / "work"
        git = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True)
        self.assertEqual(git("init", "-q", "--bare", str(self.remote)).returncode, 0)
        self.assertEqual(git("init", "-q", "-b", "main", str(work)).returncode, 0)
        made = git("-c", "user.name=Test", "-c", "user.email=test.example", "commit", "-q", "--allow-empty", "-m",
                   "first", cwd=work)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.head = git("rev-parse", "HEAD", cwd=work).stdout.strip()
        self.assertEqual(git("push", "-q", str(self.remote), "main", cwd=work).returncode, 0)

    def tearDown(self):
        self._td.cleanup()

    def test_the_setting_that_caused_it_does_refuse_a_read_by_folder(self):
        """What the old helpers did; if git ever stops refusing this, the test below proves nothing."""
        r = subprocess.run(["git", "rev-parse", "main"], cwd=self.remote, capture_output=True, text=True,
                           env=dict(os.environ, **EXPLICIT))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_the_helpers_read_the_remote_with_the_setting_on_and_off(self):
        for env in ({}, EXPLICIT):
            with self.subTest(setting=bool(env)), mock.patch.dict(os.environ, env):
                self.assertEqual(remote_ref(self.remote, "refs/heads/main"), self.head)
                self.assertEqual(remote_refs(self.remote), ["refs/heads/main"])
                self.assertEqual(remote_ref(self.remote, "refs/heads/none"), "")  # no such ref: empty, no error

    def test_a_read_that_fails_is_an_error_not_an_empty_answer(self):
        gone = Path(self._td.name) / "not-a-repository"
        gone.mkdir()
        with self.assertRaises(AssertionError):
            remote_ref(gone, "refs/heads/main")
        with self.assertRaises(AssertionError):
            remote_refs(gone)


if __name__ == "__main__":
    unittest.main()
