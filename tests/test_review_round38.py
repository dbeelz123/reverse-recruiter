"""Fixes from the review of commit 43b7eb4 (2026-11-29, areas 6 and 7: applications and interviews, privacy): each
test reproduces the reported problem and checks the fixed behavior."""
import datetime as dt
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from helpers import SampleCase, run

import prep_pdf

JOB = "9100000002"
TODAY = dt.date.today().isoformat()
TOMORROW = (dt.date.today() + dt.timedelta(days=1)).isoformat()
YESTERDAY = (dt.date.today() - dt.timedelta(days=1)).isoformat()


class InterviewDates(SampleCase):
    """#1: the day a round was held and the day a thank-you was sent can't be in the future. A typo (2026-12-25 for
    11-25) was stored, and pushed the follow-up timers out or marked a note as sent before it could have been."""

    def setUp(self):
        super().setUp()
        self.record = self.data / f"6-system/jobs/{JOB}.json"
        self.file = self.tmp / "debrief.json"
        self.file.write_text(json.dumps({"how": "went well", "asked": ["Why this role?"], "lessons": []}),
                             encoding="utf-8")

    def cmd(self, *args):
        return run("interviews.py", "--data", self.data, *args)

    def refused(self, *args):
        before = self.record.read_text(encoding="utf-8")
        code, out = self.cmd(*args)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("future", out)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)

    def test_a_debrief_dated_in_the_future_is_refused(self):
        for date in (TOMORROW, "2999-12-31"):
            with self.subTest(date=date):
                self.refused("debrief", JOB, "--round", "1", "--file", self.file, "--date", date)

    def test_a_note_sent_in_the_future_is_refused(self):
        code, out = self.cmd("debrief", JOB, "--round", "1", "--file", self.file, "--date", YESTERDAY)
        self.assertEqual(code, 0, out)
        for date in (TOMORROW, "2999-12-31"):
            with self.subTest(date=date):
                self.refused("sent", JOB, "--round", "1", "--date", date)
        code, out = self.cmd("sent", JOB, "--round", "1", "--date", YESTERDAY)
        self.assertEqual(code, 0, out)
        self.refused("sent", JOB, "--round", "1", "--correct", "--date", TOMORROW)

    def test_today_and_earlier_are_accepted(self):
        code, out = self.cmd("debrief", JOB, "--round", "1", "--file", self.file, "--date", TODAY)
        self.assertEqual(code, 0, out)
        code, out = self.cmd("sent", JOB, "--round", "1", "--date", TODAY)
        self.assertEqual(code, 0, out)
        code, out = self.cmd("sent", JOB, "--round", "1", "--correct", "--date", YESTERDAY)
        self.assertEqual(code, 0, out)
        rounds = json.loads(self.record.read_text(encoding="utf-8"))["interviews"]
        self.assertEqual((rounds[0]["date"], rounds[0]["thank_you"]["sent"]), (TODAY, YESTERDAY))

    def test_a_round_is_still_scheduled_for_a_future_day(self):
        code, out = self.cmd("schedule", JOB, "--round", "1", "--date", "2999-12-31")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(self.record.read_text(encoding="utf-8"))["interviews"][0]["date"], "2999-12-31")


class BrowserFailures(unittest.TestCase):
    """#2: a browser that hangs past the time limit, or can't be started, stops with the PDF named and what to try,
    instead of a traceback. The PDF that was there stays."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.pdf = Path(self._td.name) / "packet.pdf"
        self.pdf.write_bytes(b"%PDF old")

    def tearDown(self):
        self._td.cleanup()

    def stops(self, error):
        with mock.patch.object(prep_pdf.subprocess, "run", side_effect=error):
            with self.assertRaises(SystemExit) as e:
                prep_pdf.print_pdf("edge-that-is-not-there", "<html></html>", self.pdf, timeout=7)
        self.assertEqual(self.pdf.read_bytes(), b"%PDF old")
        self.assertEqual([p.name for p in self.pdf.parent.iterdir()], ["packet.pdf"])
        return str(e.exception)

    def test_a_browser_that_hangs_is_named(self):
        said = self.stops(subprocess.TimeoutExpired("edge", 7))
        self.assertIn("packet.pdf", said)
        self.assertIn("7 seconds", said)

    def test_a_browser_that_cannot_be_started_is_named(self):
        for error in (FileNotFoundError(2, "No such file or directory"), PermissionError(13, "Permission denied")):
            with self.subTest(error=error):
                said = self.stops(error)
                self.assertIn("packet.pdf", said)
                self.assertIn("edge-that-is-not-there", said)
                self.assertIn("--browser", said)

    def test_a_missing_browser_from_the_command_line(self):
        """End to end, no mock: the browser path given doesn't exist."""
        from test_prep_pdf import make_kit
        make_kit(self._td.name)
        kit = Path(self._td.name) / "kit"
        code, out = run("prep_pdf.py", "all", kit, "--browser", str(kit / "no-such-browser.exe"))
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)


if __name__ == "__main__":
    unittest.main()
