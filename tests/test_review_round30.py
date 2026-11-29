"""Findings of the independent review of commit fa8b75a (2026-11-28), the low fixes of round 28, and the test gaps
its mutation run found. Each test reproduces the reported problem and checks the fixed behavior."""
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

class BlocklistNames(SampleCase):
    def test_a_name_left_with_only_legal_words_is_refused(self):
        """A name partly in another script passed the check on the strength of its legal words, and then matched
        every company carrying them ("... LLC") instead of its own."""
        from paths import DataFileError, blocked_by, blocklist
        for name in ("Яндекс LLC", "三星电子 Co., Ltd.", "The Яндекс Group"):
            for entry in ({"value": name}, {"value": "Acme", "aliases": [name]}):
                with self.subTest(entry=entry):
                    with self.assertRaises(DataFileError) as e:
                        blocklist({"company_blocklist": [entry]}, "spec.json")
                    self.assertIn("company_blocklist[0]", str(e.exception))
                    self.assertIn("Latin letters", str(e.exception))
        # A letter the comparison drops is no fault when what is left still names the company: the listing's
        # name loses the same letter.
        ok = blocklist({"company_blocklist": [{"value": "Ørsted"}, {"value": "Ørsted Wind"}, {"value": "Acme LLC"},
                                              {"value": "Café Group"}]}, "spec.json")
        self.assertIs(blocked_by("Ørsted A/S", ok), ok[0])
        self.assertIs(blocked_by("Acme LLC", ok), ok[2])
        self.assertIsNone(blocked_by("Nowhere LLC", ok))

    def test_a_value_that_is_only_a_note_in_parentheses_gives_no_name(self):
        """With a space before the parenthesis it was refused; without one the note itself became the name."""
        from paths import DataFileError, blocked_by, blocklist, blocklist_names
        for value in ("(defense arm)", "  (defense arm)", " (defense arm)"):
            with self.subTest(value=value):
                with self.assertRaises(DataFileError) as e:
                    blocklist({"company_blocklist": [{"value": value}]}, "spec.json")
                self.assertIn("gives no name", str(e.exception))
        ok = blocklist({"company_blocklist": [{"value": "(defense arm)", "aliases": ["Acme Defense"]}]}, "spec.json")
        self.assertEqual(blocklist_names(ok[0]), ["Acme Defense"])
        self.assertIsNone(blocked_by("Nowhere Defense Arm", ok))
        self.assertEqual(blocklist_names({"value": "Acme (defense arm)"}), ["Acme"])

    def test_aliases_written_as_null_are_no_aliases(self):
        """The check allowed "aliases": null and then stopped with a traceback reading it."""
        from paths import blocked_by, blocklist
        ok = blocklist({"company_blocklist": [{"value": "Acme", "aliases": None}]}, "spec.json")
        self.assertIs(blocked_by("Acme Inc.", ok), ok[0])
        edit_json(self.data / "5-criteria/spec.json", lambda d: d["company_blocklist"].append(
            {"value": "Nowhere Freight", "aliases": None, "status": "confirmed"}))
        cards = self.tmp / "cards.json"
        cards.write_text(json.dumps([{"company": "Nowhere Freight", "title": "Product Manager"}]), encoding="utf-8")
        for args in (("rescreen.py",), ("build_report.py", "--round", "2"), ("triaged.py", "check", cards)):
            with self.subTest(script=args[0]):
                code, out = run(args[0], "--data", self.data, *args[1:])
                self.assertNotIn("Traceback", out)
                self.assertEqual(code, 0, out)
        self.assertEqual(read(cards)[0]["triaged"]["action"], "blocklist (confirm)")


# ---- interviews ------------------------------------------------------------------------------------------------------

class Interviews(SampleCase):
    D1 = (TODAY - dt.timedelta(days=9)).isoformat()
    D2 = (TODAY - dt.timedelta(days=5)).isoformat()
    D3 = (TODAY - dt.timedelta(days=1)).isoformat()
    FUTURE = (TODAY + dt.timedelta(days=4)).isoformat()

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
        f.write_text(json.dumps(data or {"asked": ["Why this role?"], "thank_you_to": ["Dana"]}), encoding="utf-8")
        return f

    def debrief(self, to, date=None, rnd="1"):
        f = self.debrief_file(asked=["Why this role?"], thank_you_to=[to])
        return self.iv("debrief", "--round", rnd, "--file", f, *(["--date", date] if date else []))

    def round1(self):
        return [x for x in read(self.record)["interviews"] if isinstance(x, dict) and str(x.get("round")) == "1"][0]

    def due(self):
        out = self.ok("interviews.py", "--data", self.data, "due")
        return "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)

    # -- a debrief over odd shapes

    def test_a_debrief_over_one_edited_into_text_stops_without_writing(self):
        """It stopped with a traceback. The text may be the user's only note of the round, so nothing is written
        over it."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        for odd in ("went fine", ["a"], 7):
            with self.subTest(odd=odd):
                edit_json(self.record, lambda j: j["interviews"][0].update(debrief=odd))
                before = self.record.read_text(encoding="utf-8")
                code, out = self.cli("debrief", JOB, "--round", "1", "--file", self.debrief_file())
                self.assertNotEqual(code, 0, out)
                self.assertIn("debrief", out)
                self.assertIn("nothing was changed", out.lower())
                self.assertEqual(self.record.read_text(encoding="utf-8"), before)

    def test_a_debrief_merges_into_answers_of_another_shape(self):
        """A list answer the record holds as a number or as text made the merge stop with a traceback."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        edit_json(self.record, lambda j: j["interviews"][0].update(
            debrief={"asked": 7, "lessons": "One lesson", "landed": [{"odd": 1}, "Kept"], "missed": None}))
        f = self.debrief_file(asked=["Why this role?"], lessons=["Another", "One lesson"], landed=["Kept", "New"],
                              missed=["A gap"])
        code, out = self.cli("debrief", JOB, "--round", "1", "--file", f)
        self.assertEqual(code, 0, out)
        db = self.round1()["debrief"]
        self.assertEqual(db["asked"], [7, "Why this role?"])  # nothing the record held is dropped
        self.assertEqual(db["lessons"], ["One lesson", "Another"])
        self.assertEqual(db["landed"], [{"odd": 1}, "Kept", "New"])
        self.assertEqual(db["missed"], ["A gap"])

    def test_a_debrief_on_a_list_with_items_that_are_not_rounds(self):
        """Gap in round 28: `debrief` was never run against such a list."""
        edit_json(self.record, lambda j: j.update(interviews=["x", None, 7]))
        self.debrief("Dana", self.D1)
        ivs = read(self.record)["interviews"]
        self.assertEqual(ivs[:3], ["x", None, 7])
        self.assertEqual((ivs[3]["round"], ivs[3]["status"]), ("1", "done"))

    def test_interviews_written_as_null_is_an_empty_list(self):
        """Gap in round 28."""
        for cmd in ("schedule", "debrief"):
            with self.subTest(cmd=cmd):
                edit_json(self.record, lambda j: j.update(interviews=None))
                if cmd == "schedule":
                    self.iv("schedule", "--round", "1", "--date", self.FUTURE)
                else:
                    self.debrief("Dana", self.D1)
                self.assertEqual([x["round"] for x in read(self.record)["interviews"]], ["1"])

    # -- what is printed

    def test_answers_that_are_not_lists_of_text_are_read_as_they_can_be(self):
        """`due` stopped on a recipient that is a number, `lessons` on a question that is one; an answer written
        as one text was printed a letter at a time."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        edit_json(self.record, lambda j: (j["interviews"][0]["thank_you"].update(to=[1, "Dana", None]),
                                          j["interviews"][0]["debrief"].update(asked=[7, "Why this role?", None],
                                                                               lessons="One lesson", landed=5)))
        self.assertIn("thank-you to Dana (draft", self.due())
        code, out = self.cli("lessons")
        self.assertEqual(code, 0, out)
        self.assertIn("- Lesson: One lesson", out)
        self.assertIn("1x why this role?", out)
        self.assertNotIn("- Lesson: O\n", out)
        edit_json(self.record, lambda j: j["interviews"][0]["thank_you"].update(to="Dana Smith"))
        self.assertIn("thank-you to Dana Smith (draft", self.due())
        edit_json(self.record, lambda j: j["interviews"][0]["thank_you"].update(to=5))
        self.assertIn("thank-you to the panel", self.due())
        self.ok("pipeline.py", "queue", "--data", self.data)

    def test_a_round_with_no_number_reads_as_a_question_mark(self):
        """Gap in round 28 (the `due` lines never printed such a round), and a round number written as null was
        printed as "None"."""
        edit_json(self.record, lambda j: j.update(interviews=[
            {"status": "scheduled", "date": self.D3},
            {"round": None, "status": "scheduled", "date": self.FUTURE},
            {"round": None, "status": "done", "date": self.D1, "debrief": {"lessons": ["No number"]},
             "thank_you": {"to": ["Dana"], "due": self.D2, "sent": None}}]))
        code, out = self.cli("due", "--soon", "7")
        self.assertEqual(code, 0, out)
        mine = "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)
        self.assertIn("Debrief round ? (", mine)
        self.assertIn("Round ? on ", mine)
        self.assertIn("Send the round ? thank-you", mine)
        self.assertNotIn("None", mine)
        lessons = self.ok("interviews.py", "--data", self.data, "lessons")
        self.assertIn("round ? (", lessons)
        # A round with no number is not "round None": it can't be picked by typing that.
        code, out = self.cli("sent", JOB, "--round", "None")
        self.assertNotEqual(code, 0, out)
        self.assertIn("No round None", out)

    # -- sent: sittings by position, and what --unmark says

    def held_twice(self, d1, d2):
        """Two sittings of round 1, the first one's note marked."""
        self.iv("schedule", "--round", "1", *(["--date", d1] if d1 else []))
        self.debrief("Dana", d1)
        self.iv("sent", "--round", "1", "--date", self.D2)
        self.iv("schedule", "--round", "1", *(["--date", d2] if d2 else []), "--reopen")
        self.debrief("Priya", d2)

    def test_sittings_on_one_date_are_told_apart_by_position(self):
        """Gap in round 28 (taking the first of two sittings on one date passed every test), and such sittings,
        like sittings with no date, could not be named at all."""
        self.held_twice(self.D1, self.D1)
        out = self.refused("--correct", "--sitting", self.D1)
        self.assertIn("more than one", out)
        self.assertIn(f"1: {self.D1}, 2: {self.D1}", out)
        self.assertIn("--sitting 1", out)
        self.iv("sent", "--round", "1", "--correct", "--sitting", "1", "--date", self.D3)
        r = self.round1()
        self.assertEqual((r["earlier"][0]["thank_you"]["sent"], r["thank_you"]["sent"]), (self.D3, None))

    def test_a_sitting_with_no_date_is_named_by_position(self):
        """Both sittings undated: the earlier one's recorded date could be neither corrected nor taken back, and
        the message advised a --sitting that could not be given."""
        self.iv("schedule", "--round", "1")
        f = self.debrief_file(asked=["Why this role?"], thank_you_to=["Dana"])
        self.iv("debrief", "--round", "1", "--file", f)
        edit_json(self.record, lambda j: j["interviews"][0].update(date=None))  # as if held with no date known
        self.iv("sent", "--round", "1", "--date", self.D2)
        self.iv("schedule", "--round", "1", "--reopen")
        self.iv("debrief", "--round", "1", "--file", f)
        edit_json(self.record, lambda j: j["interviews"][0].update(date=None))
        out = self.refused("--correct")
        self.assertIn("1: no date, 2: no date", out)
        self.assertIn("--sitting 1", out)
        self.iv("sent", "--round", "1", "--correct", "--sitting", "1", "--date", self.D3)
        self.assertEqual(self.round1()["earlier"][0]["thank_you"]["sent"], self.D3)
        out = self.iv("sent", "--round", "1", "--unmark", "--sitting", "1")
        self.assertIn("sitting 1", out)
        self.assertIsNone(self.round1()["earlier"][0]["thank_you"]["sent"])
        self.assertIn("no sitting 3", self.refused("--unmark", "--sitting", "3"))
        self.assertIn("no sitting 0", self.refused("--unmark", "--sitting", "0"))

    def test_unmark_takes_no_date_and_says_what_follows(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1", "--date", self.D2)
        self.assertIn("--unmark takes no --date", self.refused("--unmark", "--date", self.D3))
        self.assertIn("counts as not sent", self.iv("sent", "--round", "1", "--unmark"))
        # A mark with no recipients behind it (made before the debrief): nothing is owed afterwards, and it says so.
        self.iv("schedule", "--round", "2", "--date", self.D3)
        out = self.ok("interviews.py", "--data", self.data, "sent", JOB, "--round", "2")
        out = self.ok("interviews.py", "--data", self.data, "sent", JOB, "--round", "2", "--unmark")
        self.assertNotIn("owed again", out)
        self.assertIn("no thank-you is recorded", out)

    def test_a_plain_sent_still_dates_the_mark_today(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1")
        self.assertEqual(self.round1()["thank_you"]["sent"], TODAY.isoformat())
        self.iv("sent", "--round", "1", "--correct")
        self.assertEqual(self.round1()["thank_you"]["sent"], TODAY.isoformat())


if __name__ == "__main__":
    unittest.main()
