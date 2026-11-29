"""Shared helpers for the test suite: run engine scripts against throwaway copies of sample-data."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENGINE = REPO / "engine"
SAMPLE = REPO / "sample-data"
sys.path.insert(0, str(ENGINE))


def run(script, *args, cwd=REPO):
    """Run an engine script (or scripts/ file) with -B; returns (exit code, combined output)."""
    path = script if Path(str(script)).is_absolute() else (REPO / script if "/" in str(script) else ENGINE / script)
    # The caller's own settings must not reach the scripts under test: a private-terms list or a data folder set
    # in the environment would change what they read (every test passes its own --data and --terms).
    env = {k: v for k, v in os.environ.items() if k not in ("PRIVATE_TERMS", "REVERSE_RECRUITER_DATA")}
    env.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run([sys.executable, "-B", str(path), *map(str, args)], cwd=cwd, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env)
    return r.returncode, r.stdout + r.stderr


def bare_git(remote, *args):
    """Run git on a bare repository (a test's throwaway remote), named outright with --git-dir. Run from inside its
    folder instead, git refuses when it is set not to trust a bare repository it finds by folder
    (safe.bareRepository=explicit, which some editor and agent terminals set): every read then came back empty, so
    "the push arrived" failed and "nothing arrived" passed without having looked."""
    return subprocess.run(["git", "--git-dir", str(remote), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def remote_ref(remote, ref):
    """The commit a bare repository holds for `ref`, or "" when it has no such ref. A read that fails for any other
    reason is an error, never an empty answer."""
    r = bare_git(remote, "rev-parse", "--verify", "--quiet", f"{ref}^{{object}}")
    if r.returncode not in (0, 1):  # 1: no such ref, said quietly; anything else: git could not read the repository
        raise AssertionError(f"could not read {remote} (git rev-parse exit {r.returncode}): {r.stdout}{r.stderr}")
    return r.stdout.strip()


def remote_refs(remote):
    """Every ref a bare repository holds, sorted. A read that fails is an error, never an empty list."""
    r = bare_git(remote, "for-each-ref", "--format=%(refname)")
    if r.returncode != 0:
        raise AssertionError(f"could not read {remote} (git for-each-ref exit {r.returncode}): {r.stdout}{r.stderr}")
    return sorted(r.stdout.split())


class SampleCase(unittest.TestCase):
    """Each test gets its own copy of sample-data in a temporary folder (self.data) and a scratch folder (self.tmp)."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self.data = self.tmp / "data"
        shutil.copytree(SAMPLE, self.data)

    def tearDown(self):
        self._td.cleanup()

    def ok(self, script, *args):
        code, out = run(script, *args)
        self.assertEqual(code, 0, f"{script} {' '.join(map(str, args))} failed:\n{out}")
        return out
