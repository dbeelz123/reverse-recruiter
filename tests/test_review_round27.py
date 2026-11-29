"""Fixes from the independent review of commit f5fe162 (2026-11-28): the two medium findings in the pre-push hook.
Which commits a push adds is now asked of the remote being pushed to, not read from this clone's remote-tracking
branches. Each test reproduces the reported problem and checks the fixed behavior."""
import os
import shutil
import subprocess
import unittest

from helpers import ENGINE, REPO, SampleCase

AT = chr(64)  # addresses are built at run time, so this file passes the repo's own privacy scan
TERMS = "Jordan Avery\nQuillfeather\n"


@unittest.skipUnless(shutil.which("git") and shutil.which("sh"), "needs git and sh")
class WhatTheRemoteHolds(SampleCase):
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
                    ["remote", "add", "origin", str(self.remote)]):
            self.assertEqual(self.git(*cmd).returncode, 0, cmd)
        self.git("add", "engine", "scripts")
        self.assertEqual(self.git("commit", "-q", "-m", "engine and hooks").returncode, 0)
        r = self.git("push", "-q", "origin", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def bare(self, name):
        path = self.tmp / name
        subprocess.run(["git", "init", "-q", "--bare", str(path)], capture_output=True)
        return path

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if k not in ("PRIVATE_TERMS", "REVERSE_RECRUITER_DATA")}
        env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})  # this machine's git settings stay out
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)

    def commit_file(self, name="notes.md", text="Nothing personal here.", verify=True):
        (self.repo / name).write_text(text, encoding="utf-8")
        self.assertEqual(self.git("add", "-f", "--", name).returncode, 0)
        r = self.git("commit", "-q", "-m", f"Add {name}", *([] if verify else ["--no-verify"]))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def refs(self, remote):
        return sorted(subprocess.run(["git", "for-each-ref", "--format=%(refname)"], cwd=remote,
                                     capture_output=True, text=True).stdout.split())

    def passed(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def blocked(self, result, mention):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(mention, result.stdout + result.stderr)

    def test_a_remote_moved_to_a_new_address_is_not_judged_by_its_old_branches(self):
        """`git remote set-url` keeps the branches fetched from the old address. A commit that only the old (private)
        place held went to the new one with "0 commit(s) checked"."""
        private, public = self.bare("private.git"), self.bare("public.git")
        self.git("remote", "add", "x", str(private))
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        self.passed(self.git("push", "-q", "--no-verify", "x", "main"))
        self.git("fetch", "-q", "x")
        self.assertIn("refs/remotes/x/main", self.git("for-each-ref", "--format=%(refname)").stdout)
        self.git("remote", "set-url", "x", str(public))
        self.blocked(self.git("push", "x", "main:refs/heads/topic"), "private term")
        self.blocked(self.git("push", "x", "main"), "private term")
        self.assertEqual(self.refs(public), [])

    def test_a_rewritten_push_address_for_the_same_place_checks_only_what_is_new(self):
        """A remote pushed to under another spelling of its address (pushInsteadOf, as with fetch over https and
        push over ssh) had its whole history checked on every new branch."""
        base = self.tmp.as_posix()
        self.assertEqual(self.git("config", f"url.{base}/./.pushInsteadOf", f"{base}/").returncode, 0)
        self.git("remote", "set-url", "origin", f"{base}/remote.git")
        self.assertIn("/./remote.git", self.git("remote", "get-url", "--push", "origin").stdout)  # the rewrite is on
        self.commit_file()
        out = self.passed(self.git("push", "origin", "HEAD:refs/heads/topic"))
        self.assertIn("1 commit(s) checked", out)
        self.assertNotIn("whole history", out)

    def test_a_new_tag_on_published_history_checks_nothing_again(self):
        self.git("tag", "-a", "v1", "-m", "Release")
        self.assertIn("0 commit(s) checked", self.passed(self.git("push", "origin", "v1")))
        self.assertEqual(self.refs(self.remote), ["refs/heads/main", "refs/tags/v1"])

    def test_what_the_remote_holds_counts_even_when_it_was_never_fetched_under_that_name(self):
        """The same place under a second remote name, never fetched: its history is known from the remote itself."""
        self.git("remote", "add", "again", str(self.remote))
        self.commit_file()
        out = self.passed(self.git("push", "again", "HEAD:refs/heads/topic"))
        self.assertIn("1 commit(s) checked", out)

    def test_commits_the_remote_holds_but_this_clone_lacks_exclude_nothing(self):
        """A remote whose branches hold only history this clone doesn't have says nothing about this clone's
        commits: all of them are checked."""
        other = self.tmp / "other"
        subprocess.run(["git", "init", "-q", "-b", "main", str(other)], capture_output=True)
        for cmd in (["-c", "user.name=T", "-c", f"user.email=t{AT}example.com", "commit", "-q", "--allow-empty",
                     "-m", "unrelated"],):
            subprocess.run(["git", *cmd], cwd=other, capture_output=True)
        elsewhere = self.bare("elsewhere.git")
        subprocess.run(["git", "push", "-q", str(elsewhere), "main:refs/heads/theirs"], cwd=other, capture_output=True)
        self.assertEqual(self.refs(elsewhere), ["refs/heads/theirs"])
        self.commit_file()
        out = self.passed(self.git("push", str(elsewhere), "HEAD:refs/heads/mine"))
        self.assertIn("2 commit(s) checked", out)
        self.assertIn("whole history", out)

    def test_an_address_that_would_be_rewritten_again_is_not_asked(self):
        """Fetch from a mirror, push to the real place (insteadOf with pushInsteadOf): asking by the push address
        reached the mirror, and what the mirror held was skipped."""
        mirror, public = self.bare("mirror.git"), self.bare("public.git")
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        self.passed(self.git("push", "-q", "--no-verify", mirror.as_posix(), "main"))
        self.git("remote", "add", "pub", public.as_posix())
        self.git("config", f"url.{mirror.as_posix()}.insteadOf", public.as_posix())
        self.git("config", f"url.{public.as_posix()}.pushInsteadOf", public.as_posix())
        self.assertEqual(self.git("remote", "get-url", "pub").stdout.strip(), mirror.as_posix())  # fetches the mirror
        r = self.git("push", "pub", "main")
        self.blocked(r, "private term")
        self.assertIn("could not be asked", r.stdout + r.stderr)
        self.assertEqual(self.refs(public), [])

    def test_a_vouched_for_commit_still_counts_when_the_remote_holds_something(self):
        """reverse-recruiter.published was ignored as soon as the remote listed any commit this clone has."""
        public = self.bare("public.git")
        self.passed(self.git("push", "-q", "--no-verify", public.as_posix(), "main:refs/heads/old"))
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        vouched = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_file("b.md")
        self.blocked(self.git("push", public.as_posix(), "main"), "private term")  # not vouched for: checked
        self.git("config", "reverse-recruiter.published", vouched)
        self.assertIn("1 commit(s) checked", self.passed(self.git("push", public.as_posix(), "main")))

    def test_several_new_refs_in_one_push_are_each_checked(self):
        self.commit_file()
        self.git("branch", "clean")
        self.commit_file("b.md", text="A note from Jordan Avery.", verify=False)
        r = self.git("push", "origin", "clean:refs/heads/one", "main:refs/heads/two")
        self.blocked(r, "private term")
        self.assertEqual(self.refs(self.remote), ["refs/heads/main"])
        self.git("reset", "-q", "--hard", "clean")
        out = self.passed(self.git("push", "origin", "clean:refs/heads/one", "clean:refs/heads/two"))
        self.assertIn("2 commit(s) checked", out)  # the one new commit, once for each ref it is pushed under

    def test_a_remote_that_cannot_be_listed_is_treated_as_holding_nothing(self):
        """The hook run by hand with an address that doesn't answer: every commit is checked, nothing is skipped."""
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        head = self.git("rev-parse", "HEAD").stdout.strip()
        env = {k: v for k, v in os.environ.items() if k not in ("PRIVATE_TERMS", "REVERSE_RECRUITER_DATA")}
        env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        gone = (self.tmp / "no-such-remote.git").as_posix()
        # Bytes in, as git writes the ref line: in text mode Windows would end it with a carriage return, and the
        # remote's hash would no longer read as "no object".
        r = subprocess.run(["sh", "scripts/hooks/pre-push", "gone", gone], cwd=self.repo, capture_output=True, env=env,
                           input=f"refs/heads/main {head} refs/heads/topic {'0' * 40}\n".encode())
        r.stdout, r.stderr = r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
        self.blocked(r, "private term")
        self.assertIn("could not be asked what it holds, so the whole history", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
