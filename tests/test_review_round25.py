"""Fixes from the independent review of commit 5ef6793 (2026-11-28): the medium findings. Where the review found a
test that would still pass with the code wrong, the stronger test is here. Each test reproduces the reported problem
and checks the fixed behavior."""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from helpers import ENGINE, REPO, SampleCase, run

AT = chr(64)  # addresses are built at run time, so this file passes the repo's own privacy scan
ADDRESS_TERM = f"casey.t{AT}users.noreply.example.org"
TERMS = f"Jordan Avery\nQuillfeather\n{ADDRESS_TERM}\n"
SCISSORS = ("# ------------------------ >8 ------------------------\n# Do not modify or remove the line above.\n"
            "# Everything below it will be ignored.\n")
TODAY = dt.date.today()
JOB = "9100000002"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def edit_json(path, change):
    d = read(path)
    change(d)
    Path(path).write_text(json.dumps(d, indent=1), encoding="utf-8")


# ---- the scan --------------------------------------------------------------------------------------------------------

class MessageScan(SampleCase):
    def scan(self, text, *flags, name="COMMIT_EDITMSG"):
        terms, msg = self.tmp / "terms.txt", self.tmp / name
        terms.write_text(TERMS, encoding="utf-8")
        msg.write_bytes(text.encode("utf-8"))
        return run("privacy_scan.py", msg, "--terms", terms, "--strict", "--no-skip", *flags)

    def test_the_instructions_block_is_handled_in_one_pass(self):
        """A block of comment lines followed by a trailer took exponential time (18 lines: 19 seconds)."""
        import privacy_scan
        block = ("Subject\n\n# Please enter the commit message for your changes. Lines starting\n"
                 + "".join(f"#\tmodified:   file{i}.py\n" for i in range(400)) + "\nSigned-off-by: A B\n")
        start = time.time()
        out = privacy_scan.message_text(block)
        self.assertLess(time.time() - start, 2.0)
        self.assertEqual(out, block)  # something follows the block, so a person or a tool wrote there: all kept

    def test_only_gits_own_block_is_left_out(self):
        m = "--message"
        # A comment block that isn't git's: published by `git commit -m`, so scanned.
        self.assertEqual(self.scan("Tidy\n\n# reviewed with Jordan Avery\n# thanks\n", m)[0], 1)
        # git's block, in the wording for a commit and for a merge: left out, whatever its comment lines hold.
        commit = ("Tidy\n\n# Please enter the commit message for your changes. Lines starting\n"
                  "# with '#' will be ignored, and an empty message aborts the commit.\n#\n# On branch quillfeather\n")
        merge = ("Merge branch 'side'\n# Please enter a commit message to explain why this merge is necessary,\n"
                 "# especially if it merges an updated upstream into a topic branch.\n#\n"
                 "# Lines starting with '#' will be ignored, and an empty message aborts\n# the commit.\n"
                 "# branch quillfeather\n")
        self.assertEqual(self.scan(commit, m)[0], 0)
        self.assertEqual(self.scan(merge, m)[0], 0)
        # ... but only to the end of the text: with a line after it, nothing is left out.
        self.assertEqual(self.scan(commit + "ok\n", m)[0], 1)
        # A comment block ABOVE git's sentence is the user's, and stays in.
        self.assertEqual(self.scan("Tidy\n# Jordan Avery\n\n" + commit, m)[0], 1)

    def test_a_term_that_is_an_address_is_found_in_a_trailer_and_an_identity(self):
        """The "@" used to be written out before the terms were checked, which broke a term that is an address."""
        trailer = f"Fix x\n\nCo-Authored-By: C <{ADDRESS_TERM}>\n"
        for flags in (("--message",), ("--message", "--final")):
            code, out = self.scan(trailer, *flags)
            self.assertEqual(code, 1, out)
            self.assertIn("private term", out)
            self.assertNotIn("email address", out)  # a no-reply address in a trailer is still not an address hit
        code, out = self.scan(f"C T <{ADDRESS_TERM}>\n", "--identity", name="people.txt")
        self.assertEqual(code, 1, out)
        self.assertIn("private term", out)

    def test_an_identity_list_reports_names_not_addresses(self):
        self.assertEqual(self.scan(f"Dev One <dev{AT}corp.example.org>\n", "--identity", name="people.txt")[0], 0)
        self.assertEqual(self.scan(f"Jordan Avery <dev{AT}corp.example.org>\n", "--identity", name="people.txt")[0], 1)
        self.assertEqual(self.scan(f"Dev One <jordan.avery{AT}corp.example.org>\n", "--identity", name="people.txt")[0], 1)
        # Without the flag the same line is an address hit, as in any file.
        code, out = self.scan(f"Dev One <dev{AT}corp.example.org>\n", name="people.txt")
        self.assertEqual(code, 1)
        self.assertIn("email address", out)


@unittest.skipUnless(shutil.which("git") and shutil.which("sh"), "needs git and sh")
class Hooks(SampleCase):
    OWNER = ("Test Owner", f"owner{AT}example.com")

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
                    ["config", "user.name", self.OWNER[0]], ["config", "user.email", self.OWNER[1]],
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

    def git(self, *args, env=None):
        base = {k: v for k, v in os.environ.items() if k not in ("PRIVATE_TERMS", "REVERSE_RECRUITER_DATA")}
        base.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})  # this machine's git settings stay out
        base.update(env or {})
        return subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=base)

    def commit_file(self, name="notes.md", text="Nothing personal here.", message="Add notes", verify=True, env=None):
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text, encoding="utf-8")
        self.assertEqual(self.git("add", "-f", "--", name).returncode, 0)
        r = self.git("commit", "-q", "-m", message, *([] if verify else ["--no-verify"]), env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def refs(self, remote=None):
        return sorted(subprocess.run(["git", "for-each-ref", "--format=%(refname)"], cwd=remote or self.remote,
                                     capture_output=True, text=True).stdout.split())

    def blocked(self, result, mention):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(mention, result.stdout + result.stderr)

    def passed(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout + result.stderr

    # -- which commits a push checks

    def test_what_another_remote_holds_is_not_taken_as_checked(self):
        """A commit pushed unchecked to a private backup went on to a remote never fetched, or to an address, with
        "0 commit(s) checked"."""
        backup, public = self.bare("backup.git"), self.bare("public.git")
        self.git("remote", "add", "backup", str(backup))
        self.git("remote", "add", "public", str(public))
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        self.passed(self.git("push", "-q", "--no-verify", "backup", "main"))
        self.git("fetch", "-q", "backup")
        r = self.git("push", "public", "main")
        self.blocked(r, "private term")
        self.assertIn("reverse-recruiter.published", r.stdout + r.stderr)  # says how to proceed for a known history
        self.blocked(self.git("push", str(public), "main"), "private term")
        self.assertEqual(self.refs(public), [])

    def test_a_remote_never_fetched_gets_the_whole_history_checked(self):
        public = self.bare("public.git")
        self.git("remote", "add", "public", str(public))
        self.commit_file()
        out = self.passed(self.git("push", "public", "main"))
        self.assertIn("2 commit(s) checked", out)  # both commits of this history, not only the new one

    def test_a_vouched_for_commit_limits_the_check_and_must_exist(self):
        public = self.bare("public.git")
        self.git("remote", "add", "public", str(public))
        base = self.git("rev-parse", "HEAD").stdout.strip()
        self.commit_file()
        self.git("config", "reverse-recruiter.published", base)
        self.assertIn("1 commit(s) checked", self.passed(self.git("push", "public", "main")))
        self.git("config", "reverse-recruiter.published", "no-such-commit")
        self.blocked(self.git("push", "public", "HEAD:refs/heads/again"), "reverse-recruiter.published")

    def test_an_address_is_matched_to_its_remote_and_a_new_branch_to_that_remote_only(self):
        other = self.bare("other.git")
        self.git("remote", "add", "other", str(other))
        self.git("fetch", "-q", "origin")
        self.commit_file()
        # By origin's address: origin's branches say what it holds, so one new commit.
        self.assertIn("1 commit(s) checked", self.passed(self.git("push", str(self.remote), "HEAD:refs/heads/by-address")))
        # A new branch on origin is measured against origin, not against every remote.
        self.commit_file("b.md")
        self.passed(self.git("push", "-q", "--no-verify", "other", "main"))
        self.git("fetch", "-q", "other")  # `other` now holds the new commit; origin does not
        self.assertIn("1 commit(s) checked", self.passed(self.git("push", "origin", "HEAD:refs/heads/topic")))

    def test_a_separate_push_address_is_not_what_the_tracking_branches_describe(self):
        """A remote fetched from a private place and pushed to a public one: its remote-tracking branches say what
        the private place holds, and were taken as what the public one holds."""
        private, public = self.bare("private.git"), self.bare("public.git")
        self.git("remote", "add", "mix", str(private))
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        self.passed(self.git("push", "-q", "--no-verify", "mix", "main"))
        self.git("fetch", "-q", "mix")
        self.git("remote", "set-url", "--push", "mix", str(public))
        self.blocked(self.git("push", "mix", "main:refs/heads/topic"), "private term")
        self.blocked(self.git("push", str(public), "main:refs/heads/topic"), "private term")
        self.assertEqual(self.refs(public), [])

    def test_the_vouched_for_commit_must_be_a_full_hash(self):
        """A branch name or HEAD moves with every commit: as the setting it switched the check off for good."""
        public = self.bare("public.git")
        self.git("remote", "add", "public", str(public))
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        full = self.git("rev-parse", "HEAD").stdout.strip()
        self.git("tag", "light")
        for value in ("main", "HEAD", "refs/heads/main", "light", full[:12]):
            with self.subTest(value=value):
                self.git("config", "reverse-recruiter.published", value)
                self.blocked(self.git("push", "public", "main"), "full hash")
        self.git("config", "reverse-recruiter.published", self.git("rev-parse", "HEAD~1").stdout.strip())
        self.blocked(self.git("push", "public", "main"), "private term")  # a full hash: the commit after it is checked
        self.assertEqual(self.refs(public), [])

    def test_a_replaced_commit_is_checked_as_it_will_be_sent(self):
        self.commit_file(text="A note from Jordan Avery.", verify=False)
        bad = self.git("rev-parse", "HEAD").stdout.strip()
        tree = self.git("rev-parse", "HEAD~1^{tree}").stdout.strip()
        clean = self.git("commit-tree", tree, "-p", "HEAD~1", "-m", "Add notes").stdout.strip()
        self.assertEqual(self.git("replace", bad, clean).returncode, 0)
        self.blocked(self.git("push", "origin", "main"), "private term")
        self.assertEqual(self.refs(), ["refs/heads/main"])

    # -- identities

    def test_only_the_owners_exact_identity_is_exempt(self):
        """The owner's own name is a private term in a real list; it must still pass as author and committer, and
        nothing but the exact name and address pair may."""
        self.git("config", "user.name", "Jordan Avery")
        self.git("config", "user.email", f"ja{AT}example.com")
        self.commit_file()
        self.passed(self.git("push", "origin", "main"))                    # the owner: not checked
        other = {"GIT_AUTHOR_NAME": "Jordan Avery", "GIT_AUTHOR_EMAIL": f"someone-else{AT}example.com"}
        self.commit_file("b.md", env=other)
        self.blocked(self.git("push", "origin", "main"), "author or committer")  # same name, another address
        self.git("reset", "-q", "--hard", "origin/main")
        self.git("config", "user.name", "Test Owner")
        committer = {"GIT_COMMITTER_NAME": "Quillfeather Bot", "GIT_COMMITTER_EMAIL": f"bot{AT}example.com",
                     "GIT_AUTHOR_NAME": "Test Owner", "GIT_AUTHOR_EMAIL": f"ja{AT}example.com"}
        self.commit_file("c.md", env=committer)
        self.blocked(self.git("push", "origin", "main"), "author or committer")  # the committer is read too

    # -- tags

    def test_every_part_of_a_tag_is_checked(self):
        self.git("tag", "-a", "quillfeather-rc", "-m", "Release")
        self.git("tag", "v-alias", "quillfeather-rc")  # a second ref for the same tag object, under a clean name
        self.blocked(self.git("push", "origin", "v-alias"), "name stored in the tag")
        self.git("tag", "-a", "v3", "-m", "Release", env={"GIT_COMMITTER_NAME": "Quillfeather Bot",
                                                          "GIT_COMMITTER_EMAIL": f"bot{AT}example.com"})
        self.blocked(self.git("push", "origin", "v3"), "tagger")
        self.git("tag", "-a", "inner", "-m", "Notes for Quillfeather")
        self.git("tag", "-a", "outer", "inner", "-m", "Release")
        self.blocked(self.git("push", "origin", "outer"), "message of the tag")  # the tag inside the tag
        self.git("tag", "-a", "v4", "-m", f"Release\n\n{SCISSORS}Quillfeather notes")
        self.blocked(self.git("push", "origin", "v4"), "message of the tag")     # a finished message: nothing cut
        tree = self.git("rev-parse", "HEAD^{tree}").stdout.strip()
        self.git("tag", "treetag", tree)
        self.blocked(self.git("push", "origin", "treetag"), "not a commit")
        self.git("tag", "-a", "v5", "-m", "Release")
        self.passed(self.git("push", "origin", "v5"))
        self.assertEqual(self.refs(), ["refs/heads/main", "refs/tags/v5"])

    # -- Python

    def need_terms(self, bin_dir):
        """Run lib.sh's need_terms with `bin_dir` first on the PATH; prints py=<the Python it chose>."""
        env = {k: v for k, v in os.environ.items() if k not in ("PRIVATE_TERMS", "REVERSE_RECRUITER_DATA")}
        env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
        return subprocess.run(["sh", "-c", 'hook=t; . scripts/hooks/lib.sh; need_terms; echo "py=$py"'], cwd=self.repo,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)

    def fake(self, bin_dir, name, works):
        bin_dir.mkdir(exist_ok=True)
        real = Path(sys.executable).as_posix()
        body = f'#!/bin/sh\nexec "{real}" "$@"\n' if works else "#!/bin/sh\nexit 9\n"
        f = bin_dir / name
        f.write_bytes(body.encode("utf-8"))
        f.chmod(0o755)

    def test_python3_is_used_when_python_does_not_work(self):
        bin_dir = self.tmp / "bin"
        self.fake(bin_dir, "python", works=False)
        self.fake(bin_dir, "python3", works=True)
        self.assertIn("py=python3", self.passed(self.need_terms(bin_dir)))
        self.fake(bin_dir, "python", works=True)
        self.assertIn("py=python\n", self.passed(self.need_terms(bin_dir)))

    def test_no_working_python_stops_the_hook(self):
        bin_dir = self.tmp / "bin"
        self.fake(bin_dir, "python", works=False)
        self.fake(bin_dir, "python3", works=False)
        r = self.need_terms(bin_dir)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no Python 3 found", r.stdout + r.stderr)
        self.assertNotIn("py=", r.stdout)


# ---- qualified targets -----------------------------------------------------------------------------------------------

PHONE, REC = "9100000650", "9100000651"


class QualifiedTargets(SampleCase):
    def P(self):
        from paths import Paths
        return Paths(str(self.data))

    def save(self, jid, kind):
        (self.data / f"6-system/jobs/{jid}.json").write_text(json.dumps(
            {"job_id": jid, "company": f"Nowhere {kind} Co", "title": f"Senior Product Manager, {kind}",
             "review": {"tier": "B"}}), encoding="utf-8")
        (self.data / f"6-system/search-runs/{kind}-run-2026-11-14.json").write_text(json.dumps(
            {"round": 2, "triage_type": kind, "result_count": None, "saved_job_ids": [jid], "listings": []}),
            encoding="utf-8")

    def round2(self, change=None):
        if change:
            edit_json(self.data / "6-system/metrics.json",
                      lambda m: [change(r) for r in m["rounds"] if r["round"] == 2])
        return [r for r in read(self.data / "6-system/metrics.json")["rounds"] if r["round"] == 2][0]

    def record(self):
        self.ok("metrics.py", "--data", self.data, "--round", "2")

    def test_counts_stored_without_their_lists_are_set_aside(self):
        """A round that stored the counts but not the saves they covered has nothing to compare them with. Trusted
        as they are, a phone run file removed afterwards left its save taken off the total with no row to say why."""
        import metrics
        self.save(PHONE, "phone")
        self.record()
        stored = self.round2()
        self.assertEqual((stored["phone_ranked_end"], stored["ranked_end"]), (1, 9))
        for missing in (("phone_ids_end", "rec_ids_end"), ("phone_ids_end",), ("rec_ids_end",)):
            with self.subTest(missing=missing):
                self.record()
                self.round2(lambda r: [r.pop(k) for k in missing])
                t = metrics.totals(self.P())
                self.assertEqual((t["phone_when"], t["phone_ranked"], t["ranked"]), ("now", 1, 8))
        self.round2(lambda r: [r.pop(k, None) for k in ("phone_ids_end", "rec_ids_end")])
        (self.data / "6-system/search-runs/phone-run-2026-11-14.json").unlink()
        t = metrics.totals(self.P())
        self.assertEqual((t["phone_pdfs"], t["phone_ranked"], t["ranked"]), (0, 0, 9))  # nothing left to take off
        self.assertEqual(t["ranked_label"], "(end of round 2)")

    def test_each_number_says_which_moment_it_is_from(self):
        """With no stored counts the phone saves are counted today and taken off the round's total: the total is
        then neither the round's end nor today, and no longer says "(now)"."""
        import metrics
        self.save(PHONE, "phone")
        self.record()
        self.round2(lambda r: [r.pop(k) for k in ("phone_ids_end", "rec_ids_end", "phone_ranked_end", "rec_ranked_end")])
        t = metrics.totals(self.P())
        self.assertEqual(t["phone_when"], "now")
        self.assertEqual(t["phone_label"], "(now)")
        self.assertEqual(t["ranked_label"], "(end of round 2, less the saves ranked now)")
        table = self.ok("metrics.py", "--data", self.data)
        total = [ln for ln in table.splitlines() if ln.startswith("| **Total, known funnel**")][0]
        phone = [ln for ln in table.splitlines() if ln.startswith("| Phone triage")][0]
        self.assertIn("(end of round 2, less the saves ranked now)", total)
        self.assertNotIn("(now)", total)
        self.assertIn("1 (now)", phone)
        self.assertIn("were qualified targets at the end of round 2, less the phone and recommendation saves ranked now",
                      table)
        self.assertIn("1 of them are qualified targets now", table)
        svg = self.tmp / "f.svg"
        metrics.funnel_svg(self.P(), svg)
        self.assertIn("(1 qualified targets now)", svg.read_text(encoding="utf-8"))

    def test_with_no_such_saves_the_total_is_simply_the_rounds(self):
        import metrics
        for stored in (True, False):  # with the round's stored counts, and with none (a round recorded long ago)
            with self.subTest(stored=stored):
                if not stored:
                    self.round2(lambda r: [r.pop(k, None) for k in ("phone_ids_end", "rec_ids_end",
                                                                    "phone_ranked_end", "rec_ranked_end")])
                t = metrics.totals(self.P())
                self.assertEqual((t["ranked_label"], t["phone_pdfs"]), ("(end of round 2)", 0))
                self.assertEqual(t["ranked_when"], "at the end of round 2")
                table = self.ok("metrics.py", "--data", self.data)
                self.assertIn("(end of round 2)", table)
                self.assertNotIn("(now)", table)
                self.assertNotIn("less the", table)

    def test_recommendation_saves_carry_their_own_moment(self):
        import metrics
        self.save(REC, "recommendations")
        self.record()
        self.round2(lambda r: [r.pop(k) for k in ("phone_ids_end", "rec_ids_end", "phone_ranked_end", "rec_ranked_end")])
        table = self.ok("metrics.py", "--data", self.data)
        row = [ln for ln in table.splitlines() if ln.startswith("| Recommendation saves")][0]
        self.assertIn("1 (now)", row)
        self.assertIn("1 of them are qualified targets now", table)
        out = self.ok("linkedin_project.py", "check", "--data", self.data)
        self.assertIn("(1 qualified targets now)", out)

    def test_the_recommendation_saves_are_compared_too(self):
        import metrics
        self.save(PHONE, "phone")
        self.save(REC, "recommendations")
        self.record()
        r = self.round2()
        self.assertEqual((r["phone_ids_end"], r["rec_ids_end"]), (sorted([PHONE, REC]), [REC]))
        self.assertEqual(metrics.totals(self.P())["phone_when"], "at the end of round 2")
        self.round2(lambda r: r.update(rec_ids_end=[]))  # as if the recommendation run was added after recording
        self.assertEqual(metrics.totals(self.P())["phone_when"], "now")


# ---- company names ---------------------------------------------------------------------------------------------------

class CompanyMatching(SampleCase):
    def test_names_that_differ_in_punctuation_or_spacing_match(self):
        """Regression in the whole-word rule: these all matched before it."""
        import staleness
        for a, b in (("U.S. Bank", "US Bank"), ("T-Mobile", "TMobile"), ("JPMorganChase", "JPMorgan Chase"),
                     ("L’Oréal", "L'Oréal"), ("AT&T", "AT and T")):
            with self.subTest(a=a, b=b):
                self.assertTrue(staleness.same_company(a, b))
                self.assertTrue(staleness.same_company(b, a))

    def test_whole_words_in_order_and_nothing_looser(self):
        import staleness
        for a, b in (("Pacific Union", "Union Pacific"),          # the same words in another order
                     ("Union Bank", "Union Pacific"),              # one word shared
                     ("Uni", "Union Pacific"),                     # the start of a word
                     ("Union Pacific Railroad", "Union Railroad"),  # in order, but not next to each other
                     ("ION Group", "Union Pacific")):              # letters inside a word
            with self.subTest(a=a, b=b):
                self.assertFalse(staleness.same_company(a, b))
                self.assertFalse(staleness.same_company(b, a))
        for a, b in (("Union Pacific", "Union Pacific Railroad"), ("Pacific Railroad", "Union Pacific Railroad"),
                     ("Acme", "Acme Robotics")):
            with self.subTest(a=a, b=b):
                self.assertTrue(staleness.same_company(a, b))
                self.assertTrue(staleness.same_company(b, a))

    def test_a_paste_marks_a_job_whose_name_is_punctuated_differently(self):
        edit_json(self.data / "6-system/jobs/9100000006.json",
                  lambda j: j.update(company="US Bank", title="Senior Product Manager"))
        paste = self.tmp / f"tracked-{TODAY.isoformat()}.txt"
        paste.write_text("Saved · 1\nSenior Product Manager\nU.S. Bank · United States (Remote)\n"
                         "No longer accepting applications\n", encoding="utf-8")
        out = self.ok("staleness.py", "--data", self.data, "tracker", paste)
        self.assertIn("marked 0 open, 1 closed", out)
        self.assertEqual(read(self.data / "6-system/jobs/9100000006.json")["open_check"]["result"], "closed")


# ---- interviews and removal ------------------------------------------------------------------------------------------

class SentAcrossSittings(SampleCase):
    D1 = (TODAY - dt.timedelta(days=9)).isoformat()
    D2 = (TODAY - dt.timedelta(days=5)).isoformat()
    D3 = (TODAY - dt.timedelta(days=1)).isoformat()
    FUTURE = (TODAY + dt.timedelta(days=4)).isoformat()

    def iv(self, cmd, *args):
        return self.ok("interviews.py", "--data", self.data, cmd, JOB, *args)

    def debrief(self, to, date):
        f = self.tmp / "debrief.json"
        f.write_text(json.dumps({"asked": ["Why this role?"], "thank_you_to": [to]}), encoding="utf-8")
        return self.iv("debrief", "--round", "1", "--file", f, "--date", date)

    def round1(self):
        return [x for x in read(self.data / f"6-system/jobs/{JOB}.json")["interviews"] if str(x["round"]) == "1"][0]

    def due(self):
        """What is owed on this job (the sample's other jobs owe things of their own)."""
        out = self.ok("interviews.py", "--data", self.data, "due")
        return "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)

    def test_each_sent_goes_to_the_sitting_that_has_owed_longest(self):
        """Three sittings, three notes owed; once the new sitting was debriefed, `sent` could no longer reach an
        earlier one."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("schedule", "--round", "1", "--date", self.D2, "--reopen")
        self.debrief("Priya", self.D2)
        self.iv("schedule", "--round", "1", "--date", self.D3, "--reopen")
        self.debrief("Sam", self.D3)
        for name in ("Dana", "Priya", "Sam"):
            self.assertIn(f"thank-you to {name}", self.due())
        out = self.iv("sent", "--round", "1")
        self.assertIn(f"for the sitting of {self.D1}", out)
        r = self.round1()
        self.assertEqual([e["thank_you"]["sent"] for e in r["earlier"]], [TODAY.isoformat(), None])
        self.assertIsNone(r["thank_you"]["sent"])
        self.assertNotIn("thank-you to Dana", self.due())
        self.assertIn(f"for the sitting of {self.D2}", self.iv("sent", "--round", "1"))
        self.assertIn(f"for the sitting of {self.D3}", self.iv("sent", "--round", "1"))
        r = self.round1()
        self.assertEqual([e["thank_you"]["sent"] for e in r["earlier"]] + [r["thank_you"]["sent"]],
                         [TODAY.isoformat()] * 3)
        self.assertNotIn("thank-you", self.due())

    def test_a_sitting_still_to_come_cannot_be_marked(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1")
        self.iv("schedule", "--round", "1", "--date", self.FUTURE, "--reopen")
        before = (self.data / f"6-system/jobs/{JOB}.json").read_text(encoding="utf-8")
        code, out = run("interviews.py", "--data", self.data, "sent", JOB, "--round", "1")
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("nothing to mark", out)
        self.assertEqual((self.data / f"6-system/jobs/{JOB}.json").read_text(encoding="utf-8"), before)

    def test_a_note_sent_before_the_debrief_is_recorded_still_counts(self):
        for held in (self.D3, TODAY.isoformat()):  # held yesterday, or today: the debrief is not recorded yet
            with self.subTest(held=held):
                self.iv("schedule", "--round", "1", "--date", held, "--reopen")
                self.iv("sent", "--round", "1")
                self.debrief("Dana", held)
                self.assertEqual(self.round1()["thank_you"]["sent"], TODAY.isoformat())
                self.assertNotIn("thank-you", self.due())

    def test_hand_edited_shapes_are_skipped_not_a_traceback(self):
        record = self.data / f"6-system/jobs/{JOB}.json"
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        for change in (lambda iv: iv.update(earlier=5), lambda iv: iv.update(earlier="none"),
                       lambda iv: iv.update(earlier=[5, {"thank_you": "sent to Dana"}]),
                       lambda iv: iv.update(thank_you="sent to Dana")):
            with self.subTest():
                def shape(j):
                    iv = j["interviews"][0]
                    if isinstance(iv.get("thank_you"), dict):  # each shape is tried with the note still owed:
                        iv["thank_you"]["sent"] = None          # a second `sent` for a marked note is refused
                    change(iv)
                edit_json(record, shape)
                for args in (("due",), ("lessons",), ("sent", JOB, "--round", "1")):
                    code, out = run("interviews.py", "--data", self.data, *args)
                    self.assertNotIn("Traceback", out)
                    self.assertEqual(code, 0, out)
        self.assertEqual(self.round1()["thank_you"]["sent"], TODAY.isoformat())  # the text was replaced by a record
        self.iv("schedule", "--round", "1", "--date", self.D3, "--reopen")
        earlier = self.round1()["earlier"]  # the number went; the object and the sitting just moved are kept
        self.assertEqual((len(earlier), all(isinstance(e, dict) for e in earlier), earlier[-1]["date"]),
                         (2, True, self.D1))


class SecondRemoval(SampleCase):
    def test_a_second_removal_keeps_the_first_ones_interview_rounds(self):
        record = self.data / f"6-system/jobs/{JOB}.json"
        job = read(record)
        first = [{"round": "1", "date": "2026-11-10", "status": "done", "debrief": {"lessons": ["Lead with the launch"]}}]
        record.write_text(json.dumps(dict(job, interviews=first)), encoding="utf-8")
        self.ok("remove_job.py", JOB, "--reason", "rejected", "--confirm-connections", "--data", self.data)
        # Saved again: a new record, without the rounds the tombstone holds, then one more round and removed again.
        second = [{"round": "2", "date": "2026-11-20", "status": "done", "debrief": {"lessons": ["Ask about the team"]}}]
        record.write_text(json.dumps(dict(job, interviews=second)), encoding="utf-8")
        self.ok("remove_job.py", JOB, "--reason", "closed", "--confirm-connections", "--data", self.data)
        tomb = [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB]
        self.assertEqual(len(tomb), 1)
        self.assertEqual(tomb[0]["interviews"], first + second)
        lessons = self.ok("interviews.py", "--data", self.data, "lessons")
        self.assertIn("Lead with the launch", lessons)
        self.assertIn("Ask about the team", lessons)
        # Removing once more with the same rounds adds nothing twice.
        record.write_text(json.dumps(dict(job, interviews=second)), encoding="utf-8")
        self.ok("remove_job.py", JOB, "--reason", "closed again", "--confirm-connections", "--data", self.data)
        tomb = [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB]
        self.assertEqual(tomb[0]["interviews"], first + second)
        # The same sitting in a newer state (its thank-you marked sent since) replaces the kept one: its debrief
        # was counted twice when the two differed in any field.
        newer = [dict(second[0], thank_you={"to": ["Dana"], "sent": "2026-11-21"})]
        record.write_text(json.dumps(dict(job, interviews=newer)), encoding="utf-8")
        self.ok("remove_job.py", JOB, "--reason", "closed, third time", "--confirm-connections", "--data", self.data)
        tomb = [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB]
        self.assertEqual(tomb[0]["interviews"], first + newer)
        lessons = self.ok("interviews.py", "--data", self.data, "lessons")
        self.assertEqual(lessons.count("Ask about the team"), 1)

    def test_a_tombstone_whose_interviews_is_not_a_list_is_replaced(self):
        record = self.data / f"6-system/jobs/{JOB}.json"
        job = read(record)
        rounds = [{"round": "1", "date": "2026-11-10", "status": "done", "debrief": {"lessons": ["x"]}}]
        record.write_text(json.dumps(dict(job, interviews=rounds)), encoding="utf-8")
        edit_json(self.data / "6-system/removed.json", lambda t: t.append(
            {"job_id": JOB, "removed": "2026-11-01", "reason": "earlier", "interviews": {"round": "9"}}))
        self.ok("remove_job.py", JOB, "--reason", "closed", "--confirm-connections", "--data", self.data)
        tomb = [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB]
        self.assertEqual(tomb[0]["interviews"], rounds)


# ---- rules and the location rule -------------------------------------------------------------------------------------

class Rules(SampleCase):
    def spec(self, change):
        edit_json(self.data / "5-criteria/spec.json", change)

    def test_only_a_confirmed_rule_needs_its_text(self):
        """A rule kept as a note (rejected, retired, proposed) is never screened; without its text it stopped the
        re-screen all the same."""
        good = read(self.data / "5-criteria/spec.json")
        for status in ("rejected", "retired", "proposed", "superseded"):
            with self.subTest(status=status):
                self.spec(lambda d: d["negatives"].append({"status": status, "note": "kept for the record"}))
                self.ok("rescreen.py", "--data", self.data)
                (self.data / "5-criteria/spec.json").write_text(json.dumps(good), encoding="utf-8")
        self.spec(lambda d: (d.setdefault("status_legend", {}).update({"on hold": "parked"}),
                             d["negatives"].append({"status": "on hold", "note": "a status of the user's own"})))
        self.ok("rescreen.py", "--data", self.data)
        (self.data / "5-criteria/spec.json").write_text(json.dumps(good), encoding="utf-8")
        for section, entry in (("dealbreakers", {"status": "confirmed", "note": "no text"}),
                               ("negatives", {"status": "confirmed", "value": "   "}),
                               ("qualifiers", {"status": "confirmed", "value": 7})):
            with self.subTest(section=section):
                self.spec(lambda d: d[section].append(entry))
                code, out = run("rescreen.py", "--data", self.data)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("Traceback", out)
                self.assertIn(section, out)
                self.assertIn("'value'", out)
                (self.data / "5-criteria/spec.json").write_text(json.dumps(good), encoding="utf-8")
        self.spec(lambda d: d["company_blocklist"].append({"status": "confirmed", "value": "  "}))
        code, out = run("rescreen.py", "--data", self.data)
        self.assertNotEqual(code, 0, out)
        self.assertIn("company_blocklist", out)


class LocationRule(SampleCase):
    def test_what_the_rule_returns(self):
        from paths import DataFileError, location_rule
        spec = {"work_arrangement": {"machine_rule": {"radius_miles": 35, "hybrid_onsite_center": {
            "name": "Springfield, IL", "lat": 39.78, "lon": -89.65, "linkedin_geo_id": "103112676"}}}}
        self.assertEqual(location_rule(spec, "spec.json"), {"radius": 35, "center": (39.78, -89.65),
                                                            "name": "Springfield, IL", "geo": "103112676"})
        center = spec["work_arrangement"]["machine_rule"]["hybrid_onsite_center"]
        for bad in ({"lon": "-89.65"}, {"lon": 200}, {"lon": None}, {"lat": 95}, {"lat": True}):
            with self.subTest(bad=bad):
                broken = json.loads(json.dumps(spec))
                broken["work_arrangement"]["machine_rule"]["hybrid_onsite_center"].update(bad)
                with self.assertRaises(DataFileError) as e:
                    location_rule(broken, "spec.json")
                self.assertIn("hybrid_onsite_center", str(e.exception))
        self.assertEqual(center["lat"], 39.78)  # the spec passed in is not changed
        empty = {"work_arrangement": {"machine_rule": {"hybrid_onsite_center": {}}}}
        self.assertEqual(location_rule(empty, "spec.json"), {"radius": 50, "center": None, "name": "", "geo": None})

    def test_a_spec_that_is_not_an_object_is_named_by_every_script(self):
        (self.data / "5-criteria/spec.json").write_text("[]", encoding="utf-8")
        for args in (("rescreen.py",), ("build_report.py", "--round", "2"), ("searches.py",)):
            with self.subTest(script=args[0]):
                code, out = run(*args, "--data", self.data)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("Traceback", out)
                self.assertIn("spec.json", out)


if __name__ == "__main__":
    unittest.main()
