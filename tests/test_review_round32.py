"""Findings of the independent review of commit 6b59a6e (2026-11-28), all low, and the test gaps its mutation run
found. Each test reproduces the reported problem and checks the fixed behavior."""
import datetime as dt
import json
import unittest
from pathlib import Path

from helpers import SampleCase, run

TODAY = dt.date.today()
JOB = "9100000002"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def edit_json(path, change):
    d = read(path)
    change(d)
    Path(path).write_text(json.dumps(d, indent=1), encoding="utf-8")


# ---- the blocklist ---------------------------------------------------------------------------------------------------

class BlocklistNames(unittest.TestCase):
    def names(self, *values):
        from paths import blocklist
        return blocklist({"company_blocklist": [{"value": v} for v in values]}, "spec.json")

    def refused(self, entry, saying):
        from paths import DataFileError, blocklist
        with self.assertRaises(DataFileError) as e:
            blocklist({"company_blocklist": [entry]}, "spec.json")
        self.assertIn(saying, str(e.exception))

    def test_a_mark_that_is_no_letter_of_another_script_is_not_one(self):
        """6b59a6e took the okina in "Hawaiʻi" for a letter of another script and refused a name that is in Latin
        letters and loses nothing in the comparison; one such entry stopped every report."""
        from paths import blocked_by
        ok = self.names("Hawaiʻi Pacific Health", "Oʼzbekiston Airways", "Hawai‘i Gas")
        self.assertIs(blocked_by("Hawaii Pacific Health", ok), ok[0])
        self.assertIs(blocked_by("Hawaiʻi Pacific Health", ok), ok[0])

    def test_a_name_that_loses_a_whole_word_is_refused(self):
        """A word made only of letters the comparison drops ("Ø Search") left "search", which matched other
        companies; 6b59a6e refused that only when legal words were left."""
        from paths import blocked_by
        for name in ("Ø Search", "Æ Software", "ÆØ Analytics Group", "Ø and Company", "Ω Labs", "Яндекс Search"):
            for entry in ({"value": name}, {"value": "Acme", "aliases": [name]}):
                with self.subTest(entry=entry):
                    self.refused(entry, "Latin letters")
        # A letter dropped inside a word leaves the word, and the name, recognizable.
        ok = self.names("Ørsted Wind", "Ørsted", "Straße GmbH", "Æon Software", "★ Search", "Søk & Co")
        self.assertIs(blocked_by("Ørsted Wind A/S", ok), ok[0])  # the first entry that matches
        self.assertIs(blocked_by("Æon Software Inc.", ok), ok[3])
        self.assertIsNone(blocked_by("Nowhere Software", ok))

    def test_a_value_made_only_of_notes_gives_no_name(self):
        """6b59a6e took only one pair of parentheses for a note: two notes, or a note inside a note, became a
        name and blocked companies carrying the note's words."""
        from paths import blocklist_names
        for value in ("(defense arm) (see note)", "((note))", "(a) (b)", "(defense arm)", " ( note ) ", "()"):
            with self.subTest(value=value):
                self.refused({"value": value}, "gives no name")
        self.refused({"value": "Acme", "aliases": ["(defense arm)"]}, "company_blocklist[0]")
        ok = self.names(" (ISC)2", "(ISC)² (certification body)", "Acme (defense arm) (see note)", "(US) Acme (x)")
        self.assertEqual([blocklist_names(e) for e in ok], [["(ISC)2"], ["(ISC)²"], ["Acme"], ["(US) Acme"]])


# ---- interviews ------------------------------------------------------------------------------------------------------

class Interviews(SampleCase):
    D1 = (TODAY - dt.timedelta(days=9)).isoformat()
    D2 = (TODAY - dt.timedelta(days=5)).isoformat()
    D3 = (TODAY - dt.timedelta(days=1)).isoformat()

    def setUp(self):
        super().setUp()
        self.record = self.data / f"6-system/jobs/{JOB}.json"

    def iv(self, cmd, *args):
        return self.ok("interviews.py", "--data", self.data, cmd, JOB, *args)

    def cli(self, *args):
        code, out = run("interviews.py", "--data", self.data, *args)
        self.assertNotIn("Traceback", out)
        return code, out

    def refused(self, *args):
        """The command stops, says why and leaves the record as it was."""
        before = self.record.read_text(encoding="utf-8")
        code, out = self.cli(*args)
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        return out

    def debrief_file(self, **data):
        f = self.tmp / "debrief.json"
        f.write_text(json.dumps(data), encoding="utf-8")
        return f

    def debrief(self, to, date=None, rnd="1"):
        f = self.debrief_file(asked=["Why this role?"], thank_you_to=to)
        return self.iv("debrief", "--round", rnd, "--file", f, *(["--date", date] if date else []))

    def rounds(self):
        return read(self.record)["interviews"]

    def test_a_blank_round_is_refused_as_blank_and_creates_nothing(self):
        """`schedule --round ""` answered "No round  recorded ...; schedule it first", and nothing tested that a
        blank or all-space round is never created."""
        f = self.debrief_file(asked=["Why this role?"])
        for args in (("schedule", JOB, "--round", "", "--date", self.D3), ("schedule", JOB, "--round", "  "),
                     ("debrief", JOB, "--round", " ", "--file", f), ("sent", JOB, "--round", "")):
            with self.subTest(args=args[:4]):
                out = self.refused(*args)
                self.assertIn("--round is blank", out)
                self.assertNotIn("schedule it first", out)

    def test_a_round_whose_number_is_only_spaces_has_no_number(self):
        edit_json(self.record, lambda j: j.update(interviews=[
            {"round": "  ", "status": "scheduled", "date": self.D3}]))
        out = self.ok("interviews.py", "--data", self.data, "due")
        self.assertIn("Debrief round ? (", out)

    def test_the_note_about_numberless_rounds_comes_only_when_a_round_is_added(self):
        """6b59a6e printed it on every schedule and debrief for the job, numbered rounds included."""
        edit_json(self.record, lambda j: j.update(
            pipeline={"status": "applied", "events": [{"date": self.D1, "stage": "applied"}]},
            interviews=[{"round": None, "status": "done", "date": self.D1, "debrief": {"lessons": ["Kept"]}}]))
        out = self.debrief(["Dana"], self.D3, rnd="None")          # adds a round beside the numberless one
        self.assertIn("no number", out)
        job = read(self.record)
        self.assertEqual([r["round"] for r in job["interviews"]], [None, "None"])
        # The numberless round is not "round None": this debrief was of a round never scheduled, so the
        # application moves to the interview stage as for any such debrief.
        self.assertEqual(job["pipeline"]["status"], "interview")
        self.assertNotIn("no number", self.debrief(["Dana"], rnd="None"))   # the round is there now
        self.assertNotIn("no number", self.iv("schedule", "--round", "None", "--date", self.D3, "--reopen"))

    def test_a_date_must_be_a_day_where_one_is_recorded(self):
        """`debrief --date unknown` stored "unknown" as the day the round was held; `--sitting unknown` was
        never tried."""
        self.iv("schedule", "--round", "1")
        f = self.debrief_file(asked=["Why this role?"], thank_you_to=["Dana"])
        self.assertIn("unknown", self.refused("debrief", JOB, "--round", "1", "--file", f, "--date", "unknown"))
        self.iv("debrief", "--round", "1", "--file", f, "--date", self.D1)
        self.iv("sent", "--round", "1")
        out = self.refused("sent", JOB, "--round", "1", "--correct", "--sitting", "unknown")
        self.assertIn("position", out)
        self.iv("schedule", "--round", "2", "--date", "unknown")  # still what `schedule` takes for no date yet
        self.assertIsNone(self.rounds()[1]["date"])

    def test_a_repeated_debrief_says_what_it_cannot_do(self):
        """Since 6b59a6e the note's recipients are everyone the debrief names, so a second debrief can't correct
        or clear a name, and nothing said so. A name added after the note was marked sent rode on that mark
        without a word."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief(["Dnaa"], self.D1)
        out = self.debrief(["Dana"])
        self.assertEqual(self.rounds()[0]["thank_you"]["to"], ["Dnaa", "Dana"])
        self.assertIn("Dnaa, Dana", out)                  # who the note now goes to
        self.assertIn("by hand", out)                     # and how to take a name out
        self.iv("sent", "--round", "1", "--date", self.D2)
        out = self.debrief(["Priya"])
        ty = self.rounds()[0]["thank_you"]
        self.assertEqual((ty["to"], ty["sent"]), (["Dnaa", "Dana", "Priya"], self.D2))  # the mark is kept
        self.assertIn("already marked as sent", out)
        self.assertIn("Priya", out)
        self.assertIn("--unmark", out)
        out = self.debrief(["Priya"])                     # nobody new: nothing to say
        self.assertNotIn("already marked as sent", out)
        self.assertNotIn("by hand", out)
        self.assertIn("by hand", " ".join(self.ok("interviews.py", "debrief", "--help").split()))

    def test_lessons_prints_no_empty_answer(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief(["Dana"], self.D1)
        edit_json(self.record, lambda j: j["interviews"][0]["debrief"].update(signals=[4], how=["", " "]))
        out = self.ok("interviews.py", "--data", self.data, "lessons")
        self.assertNotIn("- Signals:", out.split("Cobalt Route")[1].split("##")[0])
        self.assertNotIn("- How it went:", out.split("Cobalt Route")[1].split("##")[0])


if __name__ == "__main__":
    unittest.main()
