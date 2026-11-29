"""Findings of the independent review of the round 30 change (2026-11-28), all low, and the test gaps its mutation
run found. Each test reproduces the reported problem and checks the fixed behavior."""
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

    def test_a_name_that_starts_with_a_parenthesis_is_a_name(self):
        """Round 30 took every value starting "(" for a note, so a company written "(ISC)2" stopped every report."""
        from paths import blocked_by, blocklist_names
        ok = self.names("(ISC)²", "(ISC)2 (certification body)", "( Acme")
        self.assertEqual([blocklist_names(e) for e in ok], [["(ISC)²"], ["(ISC)2"], ["( Acme"]])
        self.assertIs(blocked_by("(ISC)²", ok), ok[0])
        self.assertIs(blocked_by("Acme Inc.", ok), ok[2])

    def test_a_value_that_is_one_note_in_parentheses_gives_no_name(self):
        from paths import DataFileError
        for value in ("(defense arm)", "\t(note)", " ( note ) "):
            with self.subTest(value=value):
                with self.assertRaises(DataFileError) as e:
                    self.names(value)
                self.assertIn("gives no name", str(e.exception))

    def test_a_name_partly_in_another_script_is_refused_whatever_is_left(self):
        """Round 30 refused it only when legal words were left; with one ordinary word left ("search") it blocked
        every company carrying that word."""
        from paths import DataFileError, blocked_by, blocklist
        for name in ("Яндекс Search", "北京 Software", "Яндекс 2 LLC", "Acme 北京", "٣ Rivers"):
            for entry in ({"value": name}, {"value": "Acme", "aliases": [name]}):
                with self.subTest(entry=entry):
                    with self.assertRaises(DataFileError) as e:
                        blocklist({"company_blocklist": [entry]}, "spec.json")
                    self.assertIn("company_blocklist[0]", str(e.exception))
                    self.assertIn("Latin letters", str(e.exception))
        # Still accepted: a value wholly in another script beside an alias that can be read.
        ok = blocklist({"company_blocklist": [{"value": "Яндекс", "aliases": ["Yandex"]}]}, "spec.json")
        self.assertIs(blocked_by("Yandex N.V.", ok), ok[0])

    def test_latin_names_are_left_alone(self):
        """Gaps in round 30: a name made of legal words in Latin letters, a Latin letter the comparison drops
        beside a legal word and a real one, and a sign that is no letter, were never tried."""
        from paths import DataFileError, blocked_by
        ok = self.names("LLC", "The Company", "Ørsted Group", "Ørsted", "™ LLC", "Straße GmbH", "Société Générale",
                        "Škoda Auto", "²LLC")
        self.assertIs(blocked_by("Ørsted Group A/S", ok), ok[2])
        for name in ("Ø Company", "Ł Inc"):  # a dropped Latin letter with only legal words left: every "... Company"
            with self.subTest(name=name):
                with self.assertRaises(DataFileError):
                    self.names(name)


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
        before = self.record.read_text(encoding="utf-8")
        code, out = self.cli("sent", JOB, "--round", "1", *args)
        self.assertNotEqual(code, 0, out)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        return out

    def debrief_file(self, **data):
        f = self.tmp / "debrief.json"
        f.write_text(json.dumps(data), encoding="utf-8")
        return f

    def debrief(self, to, date=None, rnd="1"):
        f = self.debrief_file(asked=["Why this role?"], **({"thank_you_to": [to]} if to else {}))
        return self.iv("debrief", "--round", rnd, "--file", f, *(["--date", date] if date else []))

    def rounds(self):
        return read(self.record)["interviews"]

    def due(self):
        out = self.ok("interviews.py", "--data", self.data, "due")
        return "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)

    # -- the debrief merge

    def test_the_merge_keeps_every_item_the_record_holds(self):
        """Items Python counts as equal (1, true, 1.0) were merged into one, and repeats in the record collapsed,
        against the rule that what the record holds stays."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        held = [1, True, 1.0, 0, False, "a", "a", " a", None, None, [1], [1]]
        edit_json(self.record, lambda j: j["interviews"][0].update(debrief={"asked": list(held), "lessons": ""}))
        f = self.debrief_file(asked=["a", "b", "b", 1, True], lessons=["New", "New"])
        code, out = self.cli("debrief", JOB, "--round", "1", "--file", f)
        self.assertNotEqual(code, 0)  # the file's own list must be text (an older check): nothing written
        f = self.debrief_file(asked=["a", "b", "b"], lessons=["New", "New"])
        code, out = self.cli("debrief", JOB, "--round", "1", "--file", f)
        self.assertEqual(code, 0, out)
        db = self.rounds()[0]["debrief"]
        self.assertEqual(json.dumps(db["asked"]), json.dumps(held + ["b"]))  # by text: 1 and true are not one item
        self.assertEqual(db["lessons"], ["New"])  # an empty answer is no item; a repeat in the file counts once

    def test_the_closing_line_counts_what_can_be_read(self):
        """With "asked": 7 on the record and a file that doesn't name it, the record was saved and then the
        closing line stopped with a traceback; one text was counted by its letters."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        edit_json(self.record, lambda j: j["interviews"][0].update(debrief={"asked": 7, "lessons": "One lesson"}))
        code, out = self.cli("debrief", JOB, "--round", "1", "--file", self.debrief_file(how="fine"))
        self.assertEqual(code, 0, out)
        self.assertIn("(0 questions, 1 lessons)", out)

    def test_who_to_thank_follows_the_whole_debrief(self):
        """A second debrief naming someone else left the first name in the debrief but out of the note, so `due`
        named only the second."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.debrief("Priya")
        self.assertEqual(self.rounds()[0]["thank_you"]["to"], ["Dana", "Priya"])
        self.assertIn("thank-you to Dana, Priya", self.due())

    # -- what is printed

    def test_a_round_number_that_is_blank_or_not_one_reads_as_a_question_mark(self):
        """Gap in round 30 ("round": null on the debrief line), and "" and false were printed as they are."""
        future = (TODAY + dt.timedelta(days=3)).isoformat()
        edit_json(self.record, lambda j: j.update(interviews=[
            {"round": None, "status": "scheduled", "date": self.D3},
            {"round": "", "status": "scheduled", "date": future},
            {"round": False, "status": "done", "date": self.D1, "debrief": {"how": ["x", "y"], "lessons": ["L", " "]},
             "thank_you": {"to": ["Dana", "  "], "due": self.D2, "sent": None}}]))
        code, out = self.cli("due", "--soon", "7")
        mine = "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)
        self.assertIn("Debrief round ? (", mine)
        self.assertIn("Round ? on ", mine)
        self.assertIn("Send the round ? thank-you to Dana (draft", mine)  # a blank recipient is none
        lessons = self.ok("interviews.py", "--data", self.data, "lessons")
        self.assertIn("round ? (", lessons)
        self.assertIn("- How it went: x; y", lessons)
        self.assertEqual(lessons.count("- Lesson:"), lessons.count("- Lesson: ") - lessons.count("- Lesson:  "))
        # None of them can be picked by typing what Python would print for it, and the message says what to do.
        for typed in ("None", "", "False"):
            with self.subTest(typed=typed):
                before = self.record.read_text(encoding="utf-8")
                code, out = self.cli("sent", JOB, "--round", typed)
                self.assertNotEqual(code, 0, out)
                self.assertIn("no number", out)
                self.assertEqual(self.record.read_text(encoding="utf-8"), before)

    def test_a_round_with_no_number_is_not_taken_for_one_typed(self):
        """Gaps in round 30 (schedule and debrief), and `debrief --round None` added a round beside the numberless
        one without a word."""
        edit_json(self.record, lambda j: j.update(interviews=[
            {"round": None, "status": "done", "date": self.D1, "debrief": {"lessons": ["Kept"]}}]))
        out = self.iv("schedule", "--round", "None", "--date", self.D3)  # not "already took place": another round
        self.assertIn("no number", out)
        self.debrief("Dana", self.D3, rnd="None")  # the round is there now: nothing is added, no note
        rounds = self.rounds()
        self.assertEqual([r["round"] for r in rounds], [None, "None"])
        self.assertEqual(rounds[0]["debrief"], {"lessons": ["Kept"]})

    # -- sent

    def held_twice(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1", "--date", self.D2)
        self.iv("schedule", "--round", "1", "--date", self.D2, "--reopen")
        self.debrief("Priya", self.D2)
        self.iv("sent", "--round", "1", "--date", self.D3)

    def test_the_last_sitting_can_be_named_by_its_position(self):
        """Gap in round 30: only the first position was ever used."""
        self.held_twice()
        self.iv("sent", "--round", "1", "--correct", "--sitting", "2", "--date", self.D2)
        r = self.rounds()[0]
        self.assertEqual((r["earlier"][0]["thank_you"]["sent"], r["thank_you"]["sent"]), (self.D2, self.D2))

    def test_what_is_not_a_date_or_a_position_is_refused_and_says_so(self):
        self.held_twice()
        for bad in ("1.0", "+1", "١", "first"):
            with self.subTest(bad=bad):
                out = self.refused("--correct", "--sitting", bad)
                self.assertIn("position", out)
                self.assertIn("YYYY-MM-DD", out)
        help_text = " ".join(self.ok("interviews.py", "sent", "--help").split())
        self.assertEqual(help_text.count("named with --sitting"), 2)  # said for --correct and for --unmark
        self.assertNotIn("owed again", help_text)

    def test_a_sent_date_must_be_a_date(self):
        """`--date unknown` is for `schedule`; here it recorded "unknown" as the day the note went out."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.assertIn("unknown", self.refused("--date", "unknown"))
        self.iv("sent", "--round", "1")
        self.assertIn("unknown", self.refused("--correct", "--date", "unknown"))

    def test_unmark_says_only_what_is_true(self):
        """It said "owed again" for a job closed out, which `due` never lists, and for an earlier sitting it
        advised a debrief that no command can record."""
        self.iv("schedule", "--round", "1", "--date", self.D3)
        self.iv("sent", "--round", "1")                         # before the debrief: a mark with nobody named
        self.debrief(None, self.D3)                             # the debrief names nobody either
        self.iv("schedule", "--round", "1", "--date", self.D3, "--reopen")
        out = self.iv("sent", "--round", "1", "--unmark", "--sitting", "1")
        self.assertIn("no thank-you is recorded for it now", out)
        self.assertNotIn("debrief", out)                        # an earlier sitting can't be debriefed again
        self.assertNotIn("owed again", out)
        self.debrief("Priya", self.D3)
        self.iv("sent", "--round", "1")
        out = self.iv("sent", "--round", "1", "--unmark")
        self.assertIn("counts as not sent", out)
        self.assertNotIn("owed again", out)


if __name__ == "__main__":
    unittest.main()
