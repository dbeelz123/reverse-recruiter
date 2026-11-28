"""Fixes from the independent review of commit f5fe162 (2026-11-28): four medium findings, and four gaps that
review found in the tests of round 25. Each test reproduces the reported problem and checks the fixed behavior."""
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
    """Decision: a blocklist entry needs its company name whatever its status, because triage and the report's lead
    list match entries of every status. The message says so, and the rule check for the other sections no longer
    describes a blocklist case it can never reach."""

    def spec(self, change):
        edit_json(self.data / "5-criteria/spec.json", change)

    def test_an_entry_of_any_status_needs_its_name_and_the_message_says_why(self):
        good = read(self.data / "5-criteria/spec.json")
        cards = self.tmp / "cards.json"
        cards.write_text(json.dumps([{"company": "Nowhere Freight", "title": "Product Manager"}]), encoding="utf-8")
        for status in ("rejected", "retired", "proposed", "superseded", "confirmed"):
            self.spec(lambda d: d["company_blocklist"].append({"status": status, "reason": "kept as a note"}))
            for args in (("rescreen.py",), ("build_report.py", "--round", "2"), ("triaged.py", "check", cards)):
                with self.subTest(status=status, script=args[0]):
                    code, out = run(args[0], "--data", self.data, *args[1:])
                    self.assertNotEqual(code, 0, out)
                    self.assertNotIn("Traceback", out)
                    self.assertIn("company_blocklist[1]", out)
                    self.assertIn("whatever its status", out)
            (self.data / "5-criteria/spec.json").write_text(json.dumps(good), encoding="utf-8")

    def test_an_entry_that_is_not_confirmed_still_matches_by_its_name(self):
        """Why the name is needed: a proposed entry already hides leads and stops a triage card."""
        from paths import blocked_by, blocklist
        spec = {"company_blocklist": [{"value": "Nowhere Freight", "status": "proposed"}]}
        entries = blocklist(spec, "spec.json")
        self.assertIs(blocked_by("Nowhere Freight, Inc.", entries), entries[0])
        self.assertIsNone(blocked_by("Nowhere Freight, Inc.", entries, confirmed_only=True))

    def test_the_rule_message_no_longer_speaks_of_the_blocklist(self):
        from paths import DataFileError, spec_rules
        with self.assertRaises(DataFileError) as e:
            spec_rules({"negatives": [{"status": "confirmed"}]}, "spec.json", "negatives")
        self.assertIn("'value'", str(e.exception))
        self.assertNotIn("blocklist", str(e.exception))

    def test_a_mistyped_status_is_reported_before_a_missing_text(self):
        """Gap in round 25: checking the text first would have hidden the real slip (the status)."""
        from paths import DataFileError, spec_rules
        for section in ("dealbreakers", "negatives", "qualifiers"):
            with self.subTest(section=section):
                with self.assertRaises(DataFileError) as e:
                    spec_rules({section: [{"status": "confimed", "note": "no text either"}]}, "spec.json", section)
                self.assertIn("has the status 'confimed'", str(e.exception))
                self.assertNotIn("has no 'value'", str(e.exception))
        self.spec(lambda d: d["negatives"].append({"status": "confimed"}))
        code, out = run("rescreen.py", "--data", self.data)
        self.assertNotEqual(code, 0, out)
        self.assertIn("has the status 'confimed'", out)
        self.assertNotIn("has no 'value'", out)


# ---- thank-you notes -------------------------------------------------------------------------------------------------

class SentOncePerNote(SampleCase):
    D1 = (TODAY - dt.timedelta(days=9)).isoformat()
    D2 = (TODAY - dt.timedelta(days=5)).isoformat()
    D3 = (TODAY - dt.timedelta(days=1)).isoformat()
    OTHER = (TODAY - dt.timedelta(days=2)).isoformat()
    FUTURE = (TODAY + dt.timedelta(days=4)).isoformat()

    def setUp(self):
        super().setUp()
        self.record = self.data / f"6-system/jobs/{JOB}.json"

    def iv(self, cmd, *args):
        return self.ok("interviews.py", "--data", self.data, cmd, JOB, *args)

    def refused(self, *args):
        """`sent` with these arguments stops, says why and leaves the record as it was."""
        before = self.record.read_text(encoding="utf-8")
        code, out = run("interviews.py", "--data", self.data, "sent", JOB, "--round", "1", *args)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        return out

    def debrief(self, to, date):
        f = self.tmp / "debrief.json"
        f.write_text(json.dumps({"asked": ["Why this role?"], "thank_you_to": [to]}), encoding="utf-8")
        return self.iv("debrief", "--round", "1", "--file", f, "--date", date)

    def round1(self):
        return [x for x in read(self.record)["interviews"] if str(x["round"]) == "1"][0]

    def due(self):
        out = self.ok("interviews.py", "--data", self.data, "due")
        return "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)

    def test_one_sent_too_many_changes_nothing(self):
        """After every note was marked, another `sent` replaced the current sitting's date without a word."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("schedule", "--round", "1", "--date", self.D2, "--reopen")
        self.debrief("Priya", self.D2)
        self.iv("sent", "--round", "1", "--date", self.D2)
        self.iv("sent", "--round", "1", "--date", self.D3)
        out = self.refused("--date", self.OTHER)
        self.assertIn("already", out)
        self.assertIn(self.D3, out)  # the date that is recorded
        r = self.round1()
        self.assertEqual((r["earlier"][0]["thank_you"]["sent"], r["thank_you"]["sent"]), (self.D2, self.D3))

    def test_a_plain_round_is_marked_once_and_names_its_sitting(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        out = self.iv("sent", "--round", "1", "--date", self.D2)
        self.assertIn(f"for the sitting of {self.D1}", out)  # which sitting, also when there is only one
        self.assertIn("already", self.refused("--date", self.D3))
        self.assertEqual(self.round1()["thank_you"]["sent"], self.D2)

    def test_a_sitting_not_yet_debriefed_is_marked_once_and_said_to_be(self):
        """A reopened round dated in the past and not debriefed: an extra `sent` marked the new sitting, so its
        note never came up in `due`. The first mark is the legitimate one (sent before the debrief was recorded);
        it now says which sitting it went to, and a second one is refused."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1")
        self.iv("schedule", "--round", "1", "--date", self.D3, "--reopen")
        out = self.iv("sent", "--round", "1", "--date", self.D3)
        self.assertIn(f"for the sitting of {self.D3}", out)
        self.assertIn("not debriefed yet", out)
        self.assertIn("already", self.refused())
        self.debrief("Priya", self.D3)
        self.assertEqual(self.round1()["thank_you"], {"to": ["Priya"], "due": TODAY.isoformat(), "sent": self.D3})
        self.assertNotIn("thank-you", self.due())

    def test_a_recorded_date_is_corrected_only_when_asked(self):
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.assertIn("nothing to correct", self.refused("--correct", "--date", self.D2))  # one is still owed
        self.iv("sent", "--round", "1", "--date", self.D2)
        out = self.iv("sent", "--round", "1", "--date", self.D3, "--correct")
        self.assertIn(self.D2, out)
        self.assertIn(self.D3, out)
        self.assertEqual(self.round1()["thank_you"]["sent"], self.D3)

    def test_a_plain_round_still_to_come_cannot_be_marked(self):
        """Gap in round 25: the refusal was tested only for a round held again."""
        self.iv("schedule", "--round", "1", "--date", self.FUTURE)
        self.assertIn("nothing to mark", self.refused())
        self.assertNotIn("thank_you", self.round1())

    def test_a_round_with_no_date_cannot_be_marked(self):
        """Gap in round 25: an undated round could be made markable without a test failing."""
        self.iv("schedule", "--round", "1")
        self.assertIsNone(self.round1()["date"])
        self.assertIn("nothing to mark", self.refused())
        self.assertIn("nothing to correct", self.refused("--correct"))
        self.assertNotIn("thank_you", self.round1())

    def test_a_debrief_over_a_thank_you_edited_into_text(self):
        """`debrief` stopped with a traceback; `sent`, `due` and `lessons` already read past that shape."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        edit_json(self.record, lambda j: j["interviews"][0].update(thank_you="sent to Dana"))
        f = self.tmp / "debrief.json"
        f.write_text(json.dumps({"asked": ["Why this role?"], "thank_you_to": ["Dana"]}), encoding="utf-8")
        code, out = run("interviews.py", "--data", self.data, "debrief", JOB, "--round", "1", "--file", f)
        self.assertNotIn("Traceback", out)
        self.assertEqual(code, 0, out)
        due = (dt.date.fromisoformat(self.D1) + dt.timedelta(days=1)).isoformat()
        self.assertEqual(self.round1()["thank_you"], {"to": ["Dana"], "due": due, "sent": None})


# ---- company names ---------------------------------------------------------------------------------------------------

class CompanyMatching(SampleCase):
    def test_a_punctuation_variant_of_a_shortened_name_matches(self):
        """Names equal once spaces are removed matched, and a shortened name matched on whole words, but not the
        two together."""
        import staleness
        for a, b in (("US Bank", "U.S. Bank, N.A."), ("T-Mobile US", "TMobile"), ("Moody's", "Moodys Analytics"),
                     ("Wal-Mart", "Walmart Global Tech"), ("JP Morgan", "JPMorgan Chase & Co.")):
            with self.subTest(a=a, b=b):
                self.assertTrue(staleness.same_company(a, b))
                self.assertTrue(staleness.same_company(b, a))

    def test_never_on_letters_inside_a_word(self):
        import staleness
        for a, b in (("ION Group", "Union Pacific"), ("Via Technologies", "Aviatrix"), ("The Group Company", "Groupon"),
                     ("Co", "Costco"), ("Pacific Union", "Union Pacific"), ("Union Bank", "Union Pacific"),
                     ("Uni", "Union Pacific"), ("Union Pacific Railroad", "Union Railroad"),
                     ("Monarch", "Arc Technologies"),
                     ("Mart", "Walmart Stores"),        # "mart" is inside a word
                     ("Wal", "Walmart Stores"),
                     ("Bank", "U.S. Bancorp"),
                     ("S Bank", "US Bank"),             # a run that would have to start inside "us"
                     # Written apart on one side and together on the other, but not from the start of the name:
                     # found on real data, where the first key is "globe wide" once the legal word is dropped.
                     ("Globe Wide Technologies", "Acme Globewide"), ("Wal-Mart", "Global Walmart"),
                     ("Mobile US", "TMobile USA")):
            with self.subTest(a=a, b=b):
                self.assertFalse(staleness.same_company(a, b))
                self.assertFalse(staleness.same_company(b, a))

    def test_nothing_matches_an_empty_name(self):
        import staleness
        for a, b in (("", "Acme"), (None, "Acme"), ("...", "Acme"), ("", "")):
            with self.subTest(a=a, b=b):
                self.assertFalse(staleness.same_company(a, b))
                self.assertFalse(staleness.same_company(b, a))

    def test_a_paste_marks_a_job_under_a_longer_punctuated_name(self):
        edit_json(self.data / "6-system/jobs/9100000006.json",
                  lambda j: j.update(company="US Bank", title="Senior Product Manager"))
        paste = self.tmp / f"tracked-{TODAY.isoformat()}.txt"
        paste.write_text("Saved · 1\nSenior Product Manager\nU.S. Bank, N.A. · United States (Remote)\n"
                         "No longer accepting applications\n", encoding="utf-8")
        out = self.ok("staleness.py", "--data", self.data, "tracker", paste)
        self.assertIn("marked 0 open, 1 closed", out)
        self.assertNotIn("not in the project", out)
        self.assertEqual(read(self.data / "6-system/jobs/9100000006.json")["open_check"]["result"], "closed")


# ---- a second removal ------------------------------------------------------------------------------------------------

def sitting(rnd, date, lesson, **more):
    return dict({"round": rnd, "date": date, "status": "done", "debrief": {"lessons": [lesson]}}, **more)


class SecondRemoval(SampleCase):
    def setUp(self):
        super().setUp()
        self.record = self.data / f"6-system/jobs/{JOB}.json"
        self.job = read(self.record)

    def remove(self, rounds, reason):
        """Save the job (again) with these interview rounds, and remove it."""
        self.record.write_text(json.dumps(dict(self.job, interviews=rounds)), encoding="utf-8")
        code, out = run("remove_job.py", JOB, "--reason", reason, "--confirm-connections", "--data", self.data)
        self.assertNotIn("Traceback", out)
        self.assertEqual(code, 0, out)
        return out

    def kept(self):
        tomb = [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB]
        self.assertEqual(len(tomb), 1)
        return tomb[0]["interviews"]

    def lessons(self):
        return self.ok("interviews.py", "--data", self.data, "lessons")

    def test_two_undated_sittings_with_one_round_number_are_both_kept(self):
        """One from each time the job was saved: they shared the key (round, no date), and the first was dropped."""
        first, second = [sitting("1", None, "Lead with the launch")], [sitting("1", None, "Ask about the team")]
        self.remove(first, "rejected")
        self.remove(second, "closed")
        self.assertEqual(self.kept(), first + second)
        self.assertIn("Lead with the launch", self.lessons())
        self.assertIn("Ask about the team", self.lessons())

    def test_the_same_round_number_on_two_dates_keeps_both(self):
        """Gap in round 25: a merge keyed by the round number alone passed every test."""
        first, second = [sitting("1", "2026-11-10", "Lead with the launch")], [sitting("1", "2026-11-20", "Ask about the team")]
        self.remove(first, "rejected")
        self.remove(second, "closed")
        self.assertEqual(self.kept(), first + second)

    def test_a_date_corrected_since_the_first_removal_is_one_sitting(self):
        """The same debrief under a corrected date gave two entries, and `lessons` printed the lesson twice."""
        self.remove([sitting("1", "2026-11-10", "Lead with the launch")], "rejected")
        newer = [sitting("1", "2026-11-11", "Lead with the launch", thank_you={"to": ["Dana"], "sent": "2026-11-12"})]
        self.remove(newer, "closed")
        self.assertEqual(self.kept(), newer)
        self.assertEqual(self.lessons().count("Lead with the launch"), 1)

    def test_a_date_that_is_not_text_gives_no_traceback_and_loses_nothing(self):
        odd = {"year": 2026}
        for first, second in (([sitting("1", odd, "Lead with the launch")], [sitting("1", odd, "Ask about the team")]),
                              ([sitting("1", ["2026-11-10"], "Lead with the launch")], [sitting({"n": 1}, 5, "Ask about the team")]),
                              (["not a round", sitting("1", None, "Lead with the launch")], [7, sitting("1", None, "Ask about the team")])):
            with self.subTest(first=first):
                (self.data / "6-system/removed.json").write_text("[]", encoding="utf-8")
                self.remove(first, "rejected")
                self.remove(second, "closed")
                self.assertEqual(self.kept(), first + second)

    def test_a_sitting_the_record_holds_as_an_earlier_one_is_not_kept_twice(self):
        """Removed, the same record held again for the same round (schedule --reopen), then removed again: the
        first sitting is in the record under "earlier", so the copy the tombstone held goes."""
        first = sitting("1", "2026-11-10", "Lead with the launch")
        self.remove([first], "rejected")
        again = sitting("1", "2026-11-20", "Ask about the team",
                        earlier=[{k: first[k] for k in ("date", "debrief")}])
        self.remove([again], "closed")
        self.assertEqual(self.kept(), [again])
        self.assertEqual(self.lessons().count("Lead with the launch"), 1)

    def test_a_kept_round_with_an_earlier_sitting_the_record_lacks_stays(self):
        """Not clearly the same sitting in a newer state: the record's round has no trace of the earlier sitting,
        so replacing the kept round would lose that debrief. Both are kept."""
        held_twice = sitting("1", "2026-11-20", "Ask about the team",
                             earlier=[{"date": "2026-11-10", "debrief": {"lessons": ["Lead with the launch"]}}])
        self.remove([held_twice], "rejected")
        plain = sitting("1", "2026-11-20", "Ask about the team", thank_you={"sent": "2026-11-21"})
        self.remove([plain], "closed")
        self.assertEqual(self.kept(), [held_twice, plain])
        self.assertIn("Lead with the launch", self.lessons())

    def test_the_same_round_and_date_replaces_only_when_nothing_is_lost(self):
        """Found by the review of this change: a round of the same number and date replaced the kept one even
        when the record's had no debrief, or another one, so the kept lesson was gone."""
        first = [sitting("1", "2026-11-10", "Lead with the launch")]
        for second in ([{"round": "1", "date": "2026-11-10", "status": "scheduled"}],
                       [sitting("1", "2026-11-10", "Ask about the team")]):
            with self.subTest(second=second):
                (self.data / "6-system/removed.json").write_text("[]", encoding="utf-8")
                self.remove(first, "rejected")
                self.remove(second, "closed")
                self.assertEqual(self.kept(), first + second)
                self.assertIn("Lead with the launch", self.lessons())
        # A newer state of the same sitting (its debrief added to, the round number typed as a number) replaces it.
        (self.data / "6-system/removed.json").write_text("[]", encoding="utf-8")
        self.remove(first, "rejected")
        newer = [{"round": 1, "date": "2026-11-10", "status": "done",
                  "debrief": {"how": "Went well", "lessons": ["Lead with the launch", "Ask about the team"]}}]
        self.remove(newer, "closed")
        self.assertEqual(self.kept(), newer)

    def test_another_round_number_on_the_same_date_is_another_round(self):
        first, second = [sitting("1", "2026-11-10", "Lead with the launch")], [sitting("2", "2026-11-10", "Lead with the launch")]
        self.remove(first, "rejected")
        self.remove(second, "closed")
        self.assertEqual(self.kept(), first + second)

    def test_a_new_round_removed_the_same_day_for_the_same_reason_is_kept(self):
        """The merge was skipped when the day and the reason matched the tombstone (taken for a rerun of an
        interrupted removal), so a record saved again with a new round lost it."""
        first, second = [sitting("1", "2026-11-10", "Lead with the launch")], [sitting("2", "2026-11-20", "Ask about the team")]
        self.remove(first, "closed")
        out = self.remove(second, "closed")
        self.assertIn("tombstone updated", out)
        self.assertEqual(self.kept(), first + second)
        tomb = [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB][0]
        self.assertNotIn("earlier", tomb)  # not a removal on another day or for another reason: nothing to list

    def test_a_rerun_with_the_same_record_changes_nothing(self):
        first = [sitting("1", "2026-11-10", "Lead with the launch")]
        self.remove(first, "closed")
        before = (self.data / "6-system/removed.json").read_text(encoding="utf-8")
        out = self.remove(first, "closed")
        self.assertNotIn("tombstone updated", out)
        self.assertEqual((self.data / "6-system/removed.json").read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
