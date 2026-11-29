"""Every engine command runs cleanly against the fictional sample candidate."""
import re
import unittest

from helpers import SAMPLE, SampleCase


class EndToEnd(SampleCase):
    def test_every_command_runs(self):
        d = ["--data", self.data]
        self.ok("extract.py", *d)
        self.ok("rescreen.py", *d)
        self.ok("searches.py", *d)
        self.ok("metrics.py", *d)
        self.ok("modes.py", "signals", *d)
        self.ok("precision.py", *d)
        self.ok("pipeline.py", "queue", *d)
        self.ok("staleness.py", *d, "status", "--all")
        self.ok("interviews.py", *d, "due", "--soon", "30")
        self.ok("interviews.py", *d, "lessons")
        self.ok("primer.py", *d, "draft", "arcadia")
        self.ok("linkedin_project.py", "check", *d)
        self.ok("triaged.py", "keeps", self.data / "6-system/search-runs/s1-run-2026-11-13.json", *d)
        out = self.ok("build_report.py", *d, "--round", "2")
        self.assertIn("11 jobs", out)

    def test_report_ranks_and_excludes(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        report = (self.data / "2-reports/2026-11-14-round-02-report.md").read_text(encoding="utf-8")
        self.assertIn("| 1 | 90 (80 +2 +8 net) | A |", report)          # connection bonus and adjustments
        self.assertIn("Hybrid in Chicago", report)                        # dealbreaker shown with its reason
        self.assertIn("(~37 mi)", report)                                 # local radius from places.json

    def test_the_whole_sample_report_is_rebuilt_as_committed(self):
        """Every ranked row, score, tier, exclusion and section, not only the rows the test above names: the report
        rebuilt from the sample data is the one kept in sample-data/2-reports/, line for line. A dropped job, a
        wrong rank or a wrong tier shows as a difference. The "Triage mode" section is left out: its pace and
        volume lines are counted from today's date."""
        name = "2-reports/2026-11-14-round-02-report.md"
        committed = (SAMPLE / name).read_text(encoding="utf-8")
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        rebuilt = (self.data / name).read_text(encoding="utf-8")

        def stable(text):
            out, skipping = [], False
            for line in text.splitlines():
                if line.startswith("#"):
                    skipping = line.strip() == "### Triage mode"
                if not skipping:
                    out.append(line)
            return out
        self.assertEqual(stable(rebuilt), stable(committed))
        # The comparison is of the real report: the ranked table and the dealbreaker write-ups are in it.
        kept = stable(committed)
        self.assertLess(len(kept), len(committed.splitlines()))            # the dated section was there, and left out
        self.assertGreater(len(kept), 150)
        ranked = [l for l in kept if re.match(r"\| \d+ \| [^|]+ \| [ABCDX?] \| ", l)]
        self.assertEqual(len(ranked), 11, ranked)                          # the 11 sample jobs, each on its row
        self.assertTrue(any(l.startswith("**Dealbreaker:**") for l in kept))

    def test_primer_check_passes_on_the_sample_kit(self):
        out = self.ok("primer.py", "--data", self.data, "check", "northwind")
        self.assertIn("PRIMER COMPLETE", out)

    def test_funnel_per_100(self):
        out = self.ok("linkedin_project.py", "check", "--data", self.data)
        # 92 listings: 90 search cards + 2 saves that were never cards (the removed rideshare job, the external job)
        self.assertIn("per 100 100 / 30 / 13 / 9 (real 92 /", out)


if __name__ == "__main__":
    unittest.main()
