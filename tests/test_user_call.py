"""The user's own call on a posting (pipeline.py rate) groups the apply queue and never touches the score."""
import argparse
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts engine/ on the import path)


class UserCall(unittest.TestCase):
    def setUp(self):
        from paths import Paths
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.P = Paths(self.tmp.name)
        self.P.jobs.mkdir(parents=True)
        for jid, company, total in (("1", "Acme", 90), ("2", "Beta", 70), ("3", "Gamma", 80), ("4", "Delta", 66)):
            (self.P.jobs / f"{jid}.json").write_text(json.dumps(
                {"job_id": jid, "company": company, "title": "PM", "url": "u",
                 "review": {"tier": "A" if total >= 80 else "B", "total": total}}), encoding="utf-8")

    def rate(self, job, call, note=None):
        import pipeline
        with contextlib.redirect_stdout(io.StringIO()):
            pipeline.rate(self.P, argparse.Namespace(job=job, call=call, date="2026-12-01", note=note))

    def queue(self):
        import pipeline
        with contextlib.redirect_stdout(io.StringIO()):
            pipeline.build(self.P)
        text = (self.P.reports / "apply-queue.md").read_text(encoding="utf-8")
        return text[text.index("## Apply next"):]

    def job(self, jid):
        return json.loads((self.P.jobs / f"{jid}.json").read_text(encoding="utf-8"))

    def order(self, text):
        return sorted(("Acme", "Beta", "Gamma", "Delta"), key=lambda n: text.index(f"[{n}:"))

    def test_no_calls_leaves_one_table_by_score(self):
        text = self.queue()
        self.assertNotIn("###", text)
        self.assertEqual(self.order(text), ["Acme", "Gamma", "Beta", "Delta"])

    def test_calls_group_the_queue_before_the_score(self):
        self.rate("1", "lower")
        self.rate("2", "apply")
        self.rate("4", "maybe")
        text = self.queue()
        self.assertEqual(self.order(text), ["Beta", "Delta", "Gamma", "Acme"])
        self.assertIn("Calibrate its qualifications before any kit", text)

    def test_a_call_changes_neither_score_nor_status_and_can_be_cleared(self):
        self.rate("1", "lower", "thin fit")
        j = self.job("1")
        self.assertEqual(j["review"]["total"], 90)
        self.assertNotIn("status", j["pipeline"])
        self.assertEqual(j["pipeline"]["user_call"], {"call": "lower", "date": "2026-12-01", "note": "thin fit"})
        self.rate("1", "clear")
        self.assertNotIn("user_call", self.job("1")["pipeline"])
        self.assertNotIn("###", self.queue())


if __name__ == "__main__":
    unittest.main()
