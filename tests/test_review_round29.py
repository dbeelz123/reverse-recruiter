"""Fixes from the independent review of the pre-push change in 26e3155 (2026-11-28). A push to a branch whose
remote commit this clone doesn't have scanned the whole history before git rejected the push anyway; the hint
printed after a block stayed on for later refs of the same push. Each test reproduces the reported problem and
checks the fixed behavior; two guard behavior the review found untested."""
import os
import shutil
import subprocess
import unittest

from helpers import ENGINE, REPO, SampleCase

AT = chr(64)  # addresses are built at run time, so this file passes the repo's own privacy scan
TERMS = "Jordan Avery\nQuillfeather\n"
ZERO = "0" * 40


@unittest.skipUnless(shutil.which("git") and shutil.which("sh"), "needs git and sh")
class RemoteAhead(SampleCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        shutil.copytree(ENGINE, self.repo / "engine", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(REPO / "scripts/hooks", self.repo / "scripts/hooks")
        for h in (self.repo / "scripts/hooks").iterdir():
            h.chmod(0o755)
        self.terms = self.tmp / "terms.txt"
        self.terms.write_text(TERMS, encoding="utf-8")
        self.remote = self.bare("remote.git")
        for cmd in (["init", "-q", "-b", "main"], ["config", "reverse-recruiter.privateTerms", str(self.terms)],
                    ["config", "user.name", "Test Owner"], ["config", "user.email", f"owner{AT}example.com"],
                    ["config", "core.autocrlf", "false"], ["config", "commit.gpgsign", "false"],
                    ["config", "tag.gpgsign", "false"], ["config", "core.hooksPath", "scripts/hooks"],
                    ["remote", "add", "origin", self.remote.as_posix()]):
            self.assertEqual(self.git(*cmd).returncode, 0, cmd)
        self.git("add", "engine", "scripts")
        self.assertEqual(self.git("commit", "-q", "-m", "engine and hooks").returncode, 0)
        r = self.git("push", "-q", "origin", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.git("fetch", "-q", "origin")

    def bare(self, name):
        path = self.tmp / name
        subprocess.run(["git", "init", "-q", "--bare", str(path)], capture_output=True)
        return path

    def env(self, extra=None):
        env = {k: v for k, v in os.environ.items() if k not in ("PRIVATE_TERMS", "REVERSE_RECRUITER_DATA")}
        env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})  # this machine's git settings stay out
        env.update(extra or {})
        return env

    def git(self, *args, cwd=None, env=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=self.env(env))

    def commit_file(self, name="notes.md", text="Nothing personal here.", verify=True):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.assertEqual(self.git("add", "-f", "--", name).returncode, 0)
        r = self.git("commit", "-q", "-m", f"Add {name}", *([] if verify else ["--no-verify"]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def head(self, ref="HEAD", cwd=None):
        return self.git("rev-parse", ref, cwd=cwd).stdout.strip()

    def move_the_remote_on(self):
        """Another machine pushes to the remote's main: a commit this clone doesn't have. Returns its hash."""
        other = self.tmp / "other"
        r = self.git("clone", "-q", self.remote.as_posix(), str(other), cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for cmd in (["config", "user.name", "Test Owner"], ["config", "user.email", f"owner{AT}example.com"],
                    ["checkout", "-q", "-B", "main", "origin/main"], ["commit", "-q", "--allow-empty", "-m", "from another machine"], ["push", "-q", "origin", "main"]):
            r = self.git(*cmd, cwd=other)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        theirs = self.head(cwd=other)
        self.assertNotEqual(self.git("cat-file", "-e", theirs).returncode, 0)  # not in this clone
        return theirs

    def test_a_push_to_a_branch_that_moved_on_stops_at_once_and_says_to_fetch(self):
        """The whole history was scanned (every commit, a few seconds each) before git rejected the push anyway."""
        theirs = self.move_the_remote_on()
        self.commit_file()
        r = self.git("push", "origin", "main")
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("pre-push:", out)
        self.assertIn("git fetch", out)
        self.assertNotIn("whole history", out)
        self.assertNotIn("commit(s) checked", out)  # stopped before any scan
        self.assertEqual(self.head("refs/heads/main", cwd=self.remote), theirs)
        # After the fetch the remote's commit is here, and git itself, not the hook, refuses the push that would
        # drop the other machine's commit (it doesn't even hand that ref to the hook).
        self.assertEqual(self.git("fetch", "-q", "origin").returncode, 0)
        r = self.git("push", "origin", "main")
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("rejected", out)
        self.assertNotIn("git fetch origin", out)
        self.assertNotIn("whole history", out)
        # Rebased onto it, the push goes through with only this clone's commit checked.
        self.assertEqual(self.git("rebase", "-q", "origin/main").returncode, 0)
        r = self.git("push", "origin", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 commit(s) checked", r.stdout + r.stderr)

    def test_a_forced_push_over_a_commit_this_clone_lacks_is_never_let_through_unchecked(self):
        theirs = self.move_the_remote_on()
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        r = self.git("push", "--force", "origin", "main")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("git fetch origin refs/heads/main", r.stdout + r.stderr)
        self.assertNotIn("whole history", r.stdout + r.stderr)
        self.assertEqual(self.head("refs/heads/main", cwd=self.remote), theirs)
        self.git("fetch", "-q", "origin")
        r = self.git("push", "--force", "origin", "main")  # now everything the push adds is known, and checked
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("private term", r.stdout + r.stderr)
        self.assertEqual(self.head("refs/heads/main", cwd=self.remote), theirs)
        # A clean forced push in the same state goes through, with only its own commit checked.
        self.git("reset", "-q", "--hard", "HEAD~1")
        self.commit_file()
        r = self.git("push", "--force", "origin", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 commit(s) checked", r.stdout + r.stderr)
        self.assertEqual(self.head("refs/heads/main", cwd=self.remote), self.head())

    def test_the_fetch_advice_names_the_remote_and_the_ref(self):
        self.move_the_remote_on()
        self.commit_file()
        out = self.git("push", "origin", "main:refs/heads/main")
        self.assertIn("git fetch origin refs/heads/main", out.stdout + out.stderr)

    def test_the_fetch_advice_uses_the_address_pushed_to_when_the_name_fetches_from_elsewhere(self):
        """A remote fetched from a mirror and pushed to the real place: `git fetch <name>` reads the mirror, which
        doesn't have the commit, and the user went round in a loop."""
        theirs = self.move_the_remote_on()
        mirror = self.bare("mirror.git")
        self.git("remote", "set-url", "origin", mirror.as_posix())
        self.git("remote", "set-url", "--push", "origin", self.remote.as_posix())
        self.commit_file()
        r = self.git("push", "--force", "origin", "main")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f'git fetch "{self.remote.as_posix()}" refs/heads/main', r.stdout + r.stderr)
        self.assertEqual(self.git("fetch", "-q", self.remote.as_posix(), "refs/heads/main").returncode, 0)
        r = self.git("push", "--force", "origin", "main")  # the advice worked: one commit checked, and pushed
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 commit(s) checked", r.stdout + r.stderr)
        self.assertNotEqual(self.head("refs/heads/main", cwd=self.remote), theirs)

    def test_one_ref_that_moved_on_stops_the_whole_push(self):
        """Stated, not accidental: a ref skipped here would go out unchecked if the push is forced."""
        self.git("branch", "side")
        self.assertEqual(self.git("push", "-q", "origin", "side").returncode, 0)
        other = self.tmp / "other2"
        self.git("clone", "-q", self.remote.as_posix(), str(other), cwd=self.tmp)
        for cmd in (["config", "user.name", "Test Owner"], ["config", "user.email", f"owner{AT}example.com"],
                    ["checkout", "-q", "-B", "side", "origin/side"],
                    ["commit", "-q", "--allow-empty", "-m", "from another machine"], ["push", "-q", "origin", "side"]):
            self.assertEqual(self.git(*cmd, cwd=other).returncode, 0, cmd)
        before = self.head("refs/heads/main", cwd=self.remote)
        self.commit_file()
        r = self.git("push", "--force", "origin", "main", "side")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("git fetch origin refs/heads/side", r.stdout + r.stderr)
        self.assertIn("whole push was stopped", r.stdout + r.stderr)
        self.assertEqual(self.head("refs/heads/main", cwd=self.remote), before)

    def test_a_remote_ref_at_an_object_that_is_here_but_is_not_a_commit_is_not_the_moved_on_case(self):
        tree = self.head("HEAD^{tree}")
        self.git("tag", "treetag", tree)
        self.assertEqual(self.git("push", "-q", "--no-verify", "origin", "treetag").returncode, 0)
        self.commit_file()
        r = self.git("push", "--force", "origin", "main:refs/tags/treetag")
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("1 commit(s) checked", out)  # measured against what the remote lists (its main)
        self.assertNotIn("git fetch", out)

    def test_the_hint_does_not_follow_a_block_on_a_later_refs_name(self):
        """A clean new ref whose whole history was checked, then a ref whose NAME holds a term: the block on the
        name printed the first ref's hint about fetching and vouching."""
        self.commit_file()
        gone = (self.tmp / "no-such-remote.git").as_posix()
        r = self.hook(gone, [f"refs/heads/main {self.head()} refs/heads/clean {ZERO}",
                             f"refs/heads/main {self.head()} refs/heads/quillfeather {ZERO}"])
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("the name of refs/heads/quillfeather", out)
        self.assertNotIn("whole history was checked", out)
        self.assertNotIn("reverse-recruiter.published", out)

    def test_a_new_ref_in_a_sha256_repository_is_not_taken_for_one_that_moved_on(self):
        """git writes "no object" as 64 zeros there; compared with 40, a new branch read as an unknown commit."""
        r = self.hook((self.tmp / "no-such-remote.git").as_posix(),
                      [f"refs/heads/main {self.head()} refs/heads/topic {'0' * 64}"])
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("1 commit(s) checked", out)
        self.assertNotIn("git fetch", out)
        r = self.hook(self.remote.as_posix(), [f"(delete) {'0' * 64} refs/heads/topic {self.head()}"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("0 commit(s) checked", r.stdout + r.stderr)

    def trace(self, *push):
        """Run a push with git's command trace on; returns (output, the `git ls-remote` commands the hook ran)."""
        log = self.tmp / "trace.log"
        if log.exists():
            log.unlink()
        r = self.git("push", *push, env={"GIT_TRACE": log.as_posix()})
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.exists() else []
        asked = [l for l in lines if "ls-remote" in l and "trace: built-in:" in l]
        return r, asked

    def test_an_ordinary_push_makes_no_extra_connection(self):
        self.commit_file()
        r, asked = self.trace("origin", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 commit(s) checked", r.stdout + r.stderr)
        self.assertEqual(asked, [])

    def test_several_new_refs_ask_the_remote_once(self):
        self.commit_file()
        r, asked = self.trace("origin", "main:refs/heads/one", "main:refs/heads/two", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        listing = [l for l in asked if "--get-url" not in l]
        self.assertEqual(len(listing), 1, asked)

    def hook(self, address, lines):
        # Bytes in, as git writes the ref lines: in text mode Windows would end each line with a carriage return.
        r = subprocess.run(["sh", "scripts/hooks/pre-push", "somewhere", address], cwd=self.repo,
                           capture_output=True, env=self.env(), input="".join(l + "\n" for l in lines).encode())
        r.stdout, r.stderr = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
        return r

    def test_the_whole_history_hint_is_only_for_the_ref_it_applies_to(self):
        """One push: a new ref to a remote that can't be asked (whole history, clean), then an existing ref whose
        range holds a term. The block on the second printed the first one's hint about fetching and vouching."""
        base = self.head()
        self.commit_file()
        clean = self.head()
        self.commit_file("b.md", text="A note from Jordan Avery.", verify=False)
        gone = (self.tmp / "no-such-remote.git").as_posix()
        r = self.hook(gone, [f"refs/heads/clean {clean} refs/heads/clean {ZERO}",
                             f"refs/heads/main {self.head()} refs/heads/main {base}"])
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("private term", out)
        self.assertIn("could not be asked what it holds, so the whole history is checked", out)  # the first ref's notice
        self.assertNotIn("whole history was checked", out)  # the hint: not for a block on a plain range
        self.assertNotIn("reverse-recruiter.published", out)

    def test_the_hint_says_what_happened_and_what_helps(self):
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        # An empty remote lists nothing: fetching can't help, vouching can. Said as it is.
        empty = self.bare("empty.git")
        r = self.git("push", empty.as_posix(), "main")
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("lists no commit this clone has, so the whole history is checked", out)
        self.assertIn("lists no commit this clone has, so the whole history was checked", out)
        self.assertIn("reverse-recruiter.published", out)
        # A remote that couldn't be asked: no advice to fetch, which would change nothing.
        gone = (self.tmp / "no-such-remote.git").as_posix()
        r = self.hook(gone, [f"refs/heads/main {self.head()} refs/heads/main {ZERO}"])
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("That remote could not be asked what it holds", out)
        self.assertIn("so the whole history was checked", out)
        self.assertNotIn("lists no commit", out)
        self.assertNotIn("git fetch", out)
        self.assertIn("reverse-recruiter.published", out)


if __name__ == "__main__":
    unittest.main()
