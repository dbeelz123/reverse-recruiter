"""The low findings of the independent review of the round 26 fixes (2026-11-28), and the test gaps its mutation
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

class BlocklistNamesThatCannotMatch(SampleCase):
    def spec(self, change):
        edit_json(self.data / "5-criteria/spec.json", change)

    def test_a_name_the_matcher_cannot_read_stops_the_command(self):
        """Names are compared by their Latin letters and digits. An entry whose name has none passed the check and
        then matched nothing, not even its own company, without a word."""
        from paths import DataFileError, blocked_by, blocklist
        for entry in ({"value": "Яндекс"}, {"value": "三星电子"}, {"value": "???"}, {"value": "-"},
                      {"value": " (defense arm)"}, {"value": "Acme Defense", "aliases": ["Acme", "三星电子"]}):
            with self.subTest(entry=entry):
                with self.assertRaises(DataFileError) as e:
                    blocklist({"company_blocklist": [dict(entry, status="confirmed")]}, "spec.json")
                self.assertIn("company_blocklist[0]", str(e.exception))
                self.assertIn("Latin letters", str(e.exception))
        # With a readable name beside it, the entry is usable and matches by that name.
        ok = blocklist({"company_blocklist": [{"value": "Яндекс", "aliases": ["Yandex"], "status": "confirmed"},
                                              {"value": " (defense arm)", "aliases": ["Acme Defense"]}]}, "spec.json")
        self.assertIs(blocked_by("Yandex LLC", ok), ok[0])
        self.assertIs(blocked_by("Acme Defense", ok), ok[1])

    def test_a_category_entry_without_aliases_is_still_allowed(self):
        """A value starting "Companies ..." names a category, matches only through its aliases, and may stand as a
        note with none (paths.blocklist_names)."""
        from paths import blocked_by, blocklist
        ok = blocklist({"company_blocklist": [{"value": "Companies owned by a defense group"}]}, "spec.json")
        self.assertIsNone(blocked_by("Companies owned by a defense group", ok))

    def test_every_script_names_the_entry(self):
        cards = self.tmp / "cards.json"
        cards.write_text(json.dumps([{"company": "Nowhere Freight", "title": "Product Manager"}]), encoding="utf-8")
        self.spec(lambda d: d["company_blocklist"].append({"status": "confirmed", "value": "???"}))
        for args in (("rescreen.py",), ("build_report.py", "--round", "2"), ("triaged.py", "check", cards)):
            with self.subTest(script=args[0]):
                code, out = run(args[0], "--data", self.data, *args[1:])
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("Traceback", out)
                self.assertIn("company_blocklist[1]", out)

    def test_a_mistyped_status_is_reported_before_a_missing_name(self):
        """The re-screen checked the name first, so the slip it reported was not the one made."""
        self.spec(lambda d: d["company_blocklist"].append({"status": "confimed"}))
        code, out = run("rescreen.py", "--data", self.data)
        self.assertNotEqual(code, 0, out)
        self.assertIn("has the status 'confimed'", out)
        self.assertNotIn("needs a 'value'", out)


# ---- thank-you notes -------------------------------------------------------------------------------------------------

class Sittings(SampleCase):
    D1 = (TODAY - dt.timedelta(days=9)).isoformat()
    D2 = (TODAY - dt.timedelta(days=5)).isoformat()
    D3 = (TODAY - dt.timedelta(days=1)).isoformat()
    FUTURE = (TODAY + dt.timedelta(days=4)).isoformat()

    def setUp(self):
        super().setUp()
        self.record = self.data / f"6-system/jobs/{JOB}.json"

    def iv(self, cmd, *args):
        return self.ok("interviews.py", "--data", self.data, cmd, JOB, *args)

    def refused(self, *args):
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
        return [x for x in read(self.record)["interviews"] if isinstance(x, dict) and str(x.get("round")) == "1"][0]

    def due(self):
        out = self.ok("interviews.py", "--data", self.data, "due")
        return "\n".join(ln for ln in out.splitlines() if "Cobalt Route" in ln)

    def held_twice(self):
        """Sitting D1 (note marked D2), then the round held again on D2 (note still owed)."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1", "--date", self.D2)
        self.iv("schedule", "--round", "1", "--date", self.D2, "--reopen")
        self.debrief("Priya", self.D2)

    def test_correct_without_a_sitting_is_refused_while_an_earlier_note_is_owed(self):
        """Gap in round 26: with the latest sitting marked and an earlier one still owed, --correct must not act
        (the next plain `sent` would go to the earlier sitting; which date is meant is unclear)."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("schedule", "--round", "1", "--date", self.D2, "--reopen")
        self.debrief("Priya", self.D2)
        edit_json(self.record, lambda j: j["interviews"][0]["thank_you"].update(sent=self.D3))
        self.assertIn("nothing to correct", self.refused("--correct"))

    def test_an_earlier_sittings_date_can_be_corrected_by_naming_it(self):
        """--correct reached only the round as it stands; after a reopen the earlier sitting's date was out of
        reach."""
        self.held_twice()
        out = self.iv("sent", "--round", "1", "--correct", "--sitting", self.D1, "--date", self.D3)
        self.assertIn(f"the sitting of {self.D1}", out)
        r = self.round1()
        self.assertEqual((r["earlier"][0]["thank_you"]["sent"], r["thank_you"]["sent"]), (self.D3, None))
        self.assertIn("thank-you to Priya", self.due())  # the latest sitting's note is still owed

    def test_a_sitting_that_is_not_there_or_not_marked_is_refused(self):
        self.held_twice()
        out = self.refused("--correct", "--sitting", "2020-01-01")
        self.assertIn(self.D1, out)  # the sittings there are, by date
        self.assertIn(self.D2, out)
        self.assertIn("nothing to correct", self.refused("--correct", "--sitting", self.D2))
        self.assertIn("--correct or --unmark", self.refused("--sitting", self.D1))

    def test_a_mark_made_by_mistake_can_be_removed(self):
        """A past sitting not yet debriefed, marked by one `sent` too many: the mark could be re-dated but not
        taken back, so that note never came up in `due`."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        self.iv("sent", "--round", "1")
        self.iv("schedule", "--round", "1", "--date", self.D3, "--reopen")
        self.iv("sent", "--round", "1")                       # the mistake: it went to the new sitting
        self.assertEqual(self.round1()["thank_you"], {"sent": TODAY.isoformat()})
        out = self.iv("sent", "--round", "1", "--unmark")
        self.assertIn(f"the sitting of {self.D3}", out)
        self.assertNotIn("thank_you", self.round1())           # as it was before the mark
        self.debrief("Priya", self.D3)
        self.assertIn("thank-you to Priya", self.due())

    def test_unmark_keeps_who_and_when_and_names_an_earlier_sitting(self):
        self.held_twice()
        self.assertIn("no sent date", self.refused("--unmark"))  # the latest sitting is not marked
        self.iv("sent", "--round", "1", "--unmark", "--sitting", self.D1)
        ty = self.round1()["earlier"][0]["thank_you"]
        self.assertEqual((ty["to"], ty["sent"]), (["Dana"], None))
        self.assertIn("thank-you to Dana", self.due())
        self.refused("--unmark", "--correct")

    def test_items_that_are_not_rounds_are_skipped_by_every_command(self):
        """`lessons` stopped with a traceback on an "interviews" list holding something that is not an object;
        a second removal now keeps such items in the tombstone as they are."""
        self.iv("schedule", "--round", "1", "--date", self.D1)
        self.debrief("Dana", self.D1)
        edit_json(self.record, lambda j: j.update(interviews=["x", None, 7] + j["interviews"]
                                                  + [{"round": "2", "status": "done", "debrief": "went fine"},
                                                     {"status": "done", "debrief": {"lessons": ["No round number"]}}]))
        edit_json(self.data / "6-system/removed.json", lambda t: t.append(
            {"job_id": "9100000999", "removed": "2026-11-01", "reason": "x", "company": "Nowhere Co", "title": "PM",
             "interviews": ["x", {"round": "1", "debrief": {"lessons": ["Kept in a tombstone"]}}]}))
        for args in (("due",), ("lessons",), ("sent", JOB, "--round", "1"),
                     ("schedule", JOB, "--round", "3", "--date", self.FUTURE)):
            with self.subTest(args=args):
                code, out = run("interviews.py", "--data", self.data, *args)
                self.assertNotIn("Traceback", out)
                self.assertEqual(code, 0, out)
        lessons = self.ok("interviews.py", "--data", self.data, "lessons")
        self.assertIn("Kept in a tombstone", lessons)
        self.assertIn("No round number", lessons)
        self.assertEqual(read(self.record)["interviews"][:3], ["x", None, 7])  # left as they were
        self.ok("pipeline.py", "queue", "--data", self.data)

    def test_interviews_that_is_not_a_list_is_named_not_a_traceback(self):
        edit_json(self.record, lambda j: j.update(interviews={"round": "1"}))
        for args in (("due",), ("lessons",)):
            code, out = run("interviews.py", "--data", self.data, *args)
            self.assertNotIn("Traceback", out)
            self.assertEqual(code, 0, out)
        before = self.record.read_text(encoding="utf-8")
        code, out = run("interviews.py", "--data", self.data, "schedule", JOB, "--round", "1", "--date", self.FUTURE)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("interviews", out)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)


# ---- a second removal: gaps the mutation run found -------------------------------------------------------------------

class SecondRemovalGaps(SampleCase):
    def setUp(self):
        super().setUp()
        self.record = self.data / f"6-system/jobs/{JOB}.json"
        self.job = read(self.record)

    def remove(self, rounds, reason):
        self.record.write_text(json.dumps(dict(self.job, interviews=rounds)), encoding="utf-8")
        code, out = run("remove_job.py", JOB, "--reason", reason, "--confirm-connections", "--data", self.data)
        self.assertNotIn("Traceback", out)
        self.assertEqual(code, 0, out)
        return out

    def kept(self):
        return [t for t in read(self.data / "6-system/removed.json") if t["job_id"] == JOB][0]["interviews"]

    def test_sittings_with_nothing_to_tell_them_apart_by_are_both_kept(self):
        for first, second in (
                ([{"round": "1", "date": None, "status": "done", "with": "Dana", "debrief": {}}],
                 [{"round": "1", "date": None, "status": "done", "with": "Priya", "debrief": {}}]),      # empty debriefs
                ([{"round": "1", "date": None, "status": "done", "with": "Dana", "debrief": {"lessons": []}}],
                 [{"round": "1", "date": None, "status": "done", "with": "Priya", "debrief": {"lessons": []}}]),
                ([{"round": "1", "date": "", "status": "done", "debrief": {"lessons": ["Lead with the launch"]}}],
                 [{"round": "1", "date": "", "status": "done", "debrief": {"lessons": ["Ask about the team"]}}]),  # blank dates
                ([{"round": "1", "date": "  ", "status": "scheduled", "with": "Dana"}],
                 [{"round": "1", "date": "  ", "status": "scheduled", "with": "Priya"}])):
            with self.subTest(first=first):
                (self.data / "6-system/removed.json").write_text("[]", encoding="utf-8")
                self.remove(first, "rejected")
                self.remove(second, "closed")
                self.assertEqual(self.kept(), first + second)

    def test_a_rerun_adds_nothing_twice_whatever_the_rounds_hold(self):
        rounds = [{"round": "1", "date": None, "status": "scheduled"}, "not a round", 7, None,
                  {"round": "2", "date": None, "status": "done", "debrief": {}}]
        self.remove(rounds, "closed")
        before = (self.data / "6-system/removed.json").read_text(encoding="utf-8")
        self.assertNotIn("tombstone updated", self.remove(rounds, "closed"))
        self.assertEqual((self.data / "6-system/removed.json").read_text(encoding="utf-8"), before)
        self.remove(rounds, "closed for another reason")
        self.assertEqual(self.kept(), rounds)


if __name__ == "__main__":
    unittest.main()
