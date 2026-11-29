"""Backlog sweeps, as the user decided after the first recommendation-driven sweep (2026-11-29):

1. A sweep is not a new triage type: a run file says "sweep": true (and may carry the user's own estimate of the
   listings gone through, "listings_estimate", which is shown as an estimate and never counted). The funnel and the
   mode signals label the round a backlog sweep.
2. The suffixes the user adds so one save doesn't overwrite another (_rec, _dup, _possdup, _possibleduplicate, each
   with or without a number) all mark a possible duplicate; files with the same base name are compared by job ID.
3. (no engine change: listings that come back are caught by the repost check, the repost watch and the sweep links)
4. The round after a sweep is marked: its search results are expected to be thin, and its keep rate is left out of
   the steady-keep-rate signal, which compares rounds that aren't comparable otherwise.

Also: a teaser that names only alumni, or just "People in your network", is not a connection (spec, 2026-11-29)."""
import json
import unittest

import helpers  # noqa: F401  (puts engine/ on the path)
from helpers import SampleCase
import connections
import metrics
import modes
from extract import dup_original, repost_check
from paths import Paths


class Suffixes(unittest.TestCase):
    def test_every_save_suffix_maps_to_the_base_name(self):
        for suffix in ("_rec", "_rec2", "_dup", "_dup16", "_possdup", "_possdup3", "_possibleduplicate",
                       "_possibleduplicate1", "_REC4", "_Dup"):
            with self.subTest(suffix=suffix):
                self.assertEqual(dup_original(f"1-inbox/job-pdfs/Acme PM _ Acme _ LinkedIn{suffix}.pdf"),
                                 "1-inbox/job-pdfs/Acme PM _ Acme _ LinkedIn.pdf")

    def test_people_files_and_plain_names_are_not_duplicates(self):
        for name in ("Acme PM _ Acme _ LinkedIn.pdf", "Acme PM _ Acme _ LinkedIn_people.pdf",
                     "Acme PM _ Acme _ LinkedIn_connections.pdf", "Acme PM _ Acme _ LinkedIn_rec_people.pdf",
                     "Product Recruiter _ Acme _ LinkedIn.pdf", "Acme PM _ Acme _ LinkedIn_record.pdf",
                     "Acme PM _ Acme _ LinkedIn_dupe.pdf"):
            with self.subTest(name=name):
                self.assertIsNone(dup_original(name))


class SameNameSaves(SampleCase):
    """Files that share a base name are compared by job ID, whatever suffixes they carry."""

    def setUp(self):
        super().setUp()
        self.P = Paths(self.data)
        self.jobs = sorted(self.P.jobs.glob("*.json"))[:3]

    def give(self, job_file, *names):
        rec = json.loads(job_file.read_text(encoding="utf-8"))
        rec["source_files"] = [f"1-inbox/job-pdfs/{n}" for n in names]
        job_file.write_text(json.dumps(rec), encoding="utf-8")

    def check(self, *files):
        return "\n".join(repost_check(self.P, [], [f"1-inbox/job-pdfs/{f}" for f in files]))

    def test_two_suffixed_copies_of_one_job_are_a_duplicate_save(self):
        self.give(self.jobs[0], "X _ LinkedIn_dup.pdf", "X _ LinkedIn_dup2.pdf")
        out = self.check("X _ LinkedIn_dup.pdf", "X _ LinkedIn_dup2.pdf")
        self.assertIn("DUPLICATE SAVE", out)
        self.assertIn("X _ LinkedIn_dup2.pdf", out)

    def test_suffixed_copies_of_different_jobs_are_flagged(self):
        self.give(self.jobs[0], "Y _ LinkedIn_rec.pdf")
        self.give(self.jobs[1], "Y _ LinkedIn_rec2.pdf")
        out = self.check("Y _ LinkedIn_rec.pdf", "Y _ LinkedIn_rec2.pdf")
        self.assertIn("SAME NAME, DIFFERENT JOB", out)

    def test_a_lone_recommendation_save_says_nothing(self):
        self.give(self.jobs[0], "Z _ LinkedIn_rec.pdf")
        self.assertEqual(self.check("Z _ LinkedIn_rec.pdf"), "")

    def test_a_lone_duplicate_marker_still_reports_the_missing_original(self):
        self.give(self.jobs[0], "W _ LinkedIn_dup.pdf")
        self.assertIn("NAME COLLISION", self.check("W _ LinkedIn_dup.pdf"))

    def test_the_original_and_a_copy_of_the_same_job(self):
        self.give(self.jobs[0], "V _ LinkedIn.pdf", "V _ LinkedIn_possdup2.pdf")
        self.assertIn("DUPLICATE SAVE", self.check("V _ LinkedIn_possdup2.pdf"))


class AlumniTeasers(unittest.TestCase):
    def hints(self, *lines):
        return connections.teaser_hints({"network_teaser": list(lines)})

    def test_alumni_and_bare_network_lines_are_not_connections(self):
        for line in ("School alumni from Example State University and others in your network",
                     "Company alumni from Example Corp and others in your network",
                     "People in your network", "School alumni from Example University"):
            with self.subTest(line=line):
                self.assertEqual(self.hints(line), [])

    def test_a_named_person_still_counts(self):
        self.assertEqual(self.hints("Ciara and others in your network"), ["Ciara and others in your network"])
        self.assertEqual(self.hints("Jane Doe    • 1st"), ["Jane Doe    • 1st"])


class SweepRounds(SampleCase):
    def setUp(self):
        super().setUp()
        self.P = Paths(self.data)

    def sweep_run(self, rnd, **extra):
        run = {"round": rnd, "triage_type": "recommendations", "date": "2026-11-13", "result_count": None,
               "saved_job_ids": [], "listings": [], "sweep": True, **extra}
        (self.P.search_runs / f"recs-sweep-run-r{rnd}.json").write_text(json.dumps(run), encoding="utf-8")

    def test_the_sweep_round_is_labelled_and_the_estimate_is_shown_as_an_estimate(self):
        self.sweep_run(2, listings_estimate="about 400 to 500")
        self.assertEqual(metrics.sweep_rounds(self.P), {2: "about 400 to 500"})
        out = metrics.table(self.P)
        self.assertIn("| 2 (backlog sweep) |", out)
        self.assertIn("about 400 to 500", out)
        self.assertIn("estimate", out)
        self.assertNotIn("| 1 (backlog sweep) |", out)

    def test_a_false_or_text_flag_is_not_a_sweep(self):
        self.sweep_run(2, sweep="yes")
        self.assertEqual(metrics.sweep_rounds(self.P), {})

    def test_the_signals_say_the_next_round_follows_a_sweep(self):
        self.sweep_run(2)
        out = "\n".join(modes.signals_md(self.P))
        self.assertIn("| 2 (backlog sweep) |", out)
        self.assertIn("follows a backlog sweep", out)

    def test_the_round_after_a_sweep_is_marked(self):
        self.sweep_run(1)
        out = "\n".join(modes.signals_md(self.P))
        self.assertIn("| 2 (after a sweep) |", out)
        self.assertIn("Round 2 follows the round 1 backlog sweep", out)

    def test_the_round_after_a_sweep_is_left_out_of_the_steady_keep_rate(self):
        row = lambda n, rate, after=False: {"round": n, "date": "2026-11-01", "processed": 100, "cards": 100,
                                            "keep_rate": rate, "rules_per_100": 5.0, "already": 0.1, "firm": 0,
                                            "agree": 0, "predicted": 0, "hedge": 0, "after_sweep": after}
        steady = [row(1, 10), row(2, 11), row(3, 12)]
        self.assertTrue(modes.verdict(self.P, steady)["stability"]["steady keep rate"])
        self.assertTrue(modes.verdict(self.P, steady + [row(4, 40, after=True)])["stability"]["steady keep rate"])
        self.assertFalse(modes.verdict(self.P, steady + [row(4, 40)])["stability"]["steady keep rate"])


if __name__ == "__main__":
    unittest.main()
