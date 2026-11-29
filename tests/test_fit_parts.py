"""What moved the fit ('fit_parts' on a review), and the score a removed job keeps.

A review may record how its fit was arrived at: a start value, then points added or taken away (requirements match,
level and scope, each positive and negative from the criteria, gaps). The parts must add up to the fit. When the
criteria ask for it (spec.json -> scoring.fit_parts), reviews from the named round on must carry it. The score sheet
shows the parts as columns. remove_job.py keeps a removed job's last score in its tombstone, so the sheet can list
the jobs that are out by score."""
import json
import unittest
from pathlib import Path

from helpers import SampleCase, run

from paths import fit_parts_problems, fit_parts_setting, review_score_problems
from test_score_sheet import Base as SheetBase, edit_json

REVIEWS = "6-system/reviews/round-02.json"
SPEC = "5-criteria/spec.json"
JOB = "9100000009"  # fit 80, core domain +6: total 86
PARTS = [{"kind": "start", "points": 50},
         {"kind": "requirements", "points": 18, "why": "meets 7 of the 9 required items"},
         {"kind": "level", "points": 6},
         {"kind": "positive", "rule": "Core domain (shipment visibility, carrier integrations)", "points": 8},
         {"kind": "positive", "rule": "Marketplace partnerships", "points": 3},
         {"kind": "negative", "rule": "Consumer web or mobile scope", "points": -2},
         {"kind": "gap", "what": "telematics devices (preferred)", "points": -3}]


def review(fit=80, parts=PARTS, **more):
    return dict({"fit": fit, "tier": "A", "network_bonus": 0, "adjustments": [], "fit_parts": parts}, **more)


class Checks(unittest.TestCase):
    def test_parts_that_add_up_are_accepted(self):
        self.assertEqual(sum(p["points"] for p in PARTS), 80)
        self.assertEqual(fit_parts_problems(review()), [])
        self.assertEqual(review_score_problems(review()), [])
        self.assertEqual(fit_parts_problems({"fit": 70}), [])                       # none recorded: nothing to check
        self.assertEqual(fit_parts_problems({"fit": 70, "fit_parts": []}), [])
        self.assertEqual(fit_parts_problems({"fit": None, "tier": "X"}), [])

    def test_parts_that_do_not_add_up_are_named(self):
        said = fit_parts_problems(review(fit=78))
        self.assertEqual(len(said), 1)
        self.assertIn("add up to 80", said[0])
        self.assertIn("78", said[0])
        self.assertTrue(review_score_problems(review(fit=78)))

    def test_what_a_part_needs(self):
        bad = lambda *parts: fit_parts_problems(review(parts=list(parts)))
        start = {"kind": "start", "points": 50}
        self.assertIn("'kind'", bad(start, {"kind": "bonus", "points": 30})[0])
        self.assertIn("'points'", bad(start, {"kind": "level", "points": "6"})[0])
        self.assertIn("'points'", bad(start, {"kind": "level", "points": True})[0])
        self.assertIn("'rule'", bad(start, {"kind": "positive", "points": 30})[0])
        self.assertIn("'rule'", bad(start, {"kind": "negative", "points": -3, "rule": " "})[0])
        self.assertIn("'what'", bad(start, {"kind": "gap", "points": -3})[0])
        self.assertIn("'what'", bad(start, {"kind": "other", "points": 3})[0])
        self.assertIn("exactly one", bad({"kind": "requirements", "points": 80})[0])
        self.assertIn("exactly one", bad(start, {"kind": "start", "points": 30})[0])
        self.assertIn("list", fit_parts_problems(review(parts="50 + 30"))[0])
        self.assertIn("list", fit_parts_problems(review(parts=[50, 30]))[0])
        self.assertIn("goes with a 'fit'", fit_parts_problems({"fit": None, "tier": "X", "fit_parts": PARTS})[0])

    def test_the_setting_in_the_criteria(self):
        self.assertIsNone(fit_parts_setting({}))
        self.assertIsNone(fit_parts_setting({"scoring": {"fit_parts": "yes"}}))
        self.assertIsNone(fit_parts_setting({"scoring": {"fit_parts": {"status": "superseded", "start": 50}}}))
        self.assertEqual(fit_parts_setting({"scoring": {"fit_parts": {"status": "confirmed", "start": 50, "from_round": 13}}}),
                         {"start": 50, "from_round": 13})
        self.assertEqual(fit_parts_setting({"scoring": {"fit_parts": {"start": "50", "from_round": True}}}),
                         {"start": None, "from_round": None})


class InTheReport(SampleCase):
    def setting(self, **s):
        edit_json(self.data / SPEC, lambda d: d.setdefault("scoring", {}).update(fit_parts=dict({"status": "confirmed"}, **s)))

    def parts(self, parts=PARTS, **more):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(dict(fit_parts=parts, **more)))

    def refused(self, *mention):
        code, out = run("build_report.py", "--data", self.data, "--round", "2")
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        for m in mention:
            self.assertIn(m, out)

    def test_a_review_with_parts_builds_and_the_copy_keeps_them(self):
        self.parts()
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        copy = json.loads((self.data / f"6-system/jobs/{JOB}.json").read_text(encoding="utf-8"))["review"]
        self.assertEqual(copy["fit_parts"], PARTS)
        self.assertEqual((copy["fit"], copy["total"], copy["tier"]), (80, 86, "A"))

    def test_parts_that_do_not_add_up_stop_the_report_and_the_rescreen(self):
        self.parts(fit=78)
        self.refused(JOB, "add up to 80")
        code, out = run("rescreen.py", "--data", self.data)
        self.assertNotEqual(code, 0, out)
        self.assertIn("add up to 80", out)

    def test_from_the_named_round_on_a_scored_review_must_carry_its_parts(self):
        self.setting(start=50, from_round=2)
        self.refused("'fit_parts' is missing", "from round 2", "round-02.json")
        # Round 1's reviews are older than the rule, and a job with no fit has no parts: only round 2's scored ones.
        code, out = run("build_report.py", "--data", self.data, "--round", "2")
        self.assertNotIn("round-01.json", out)

    def test_the_rule_does_not_reach_back_before_its_round(self):
        self.setting(start=50, from_round=3)
        self.ok("build_report.py", "--data", self.data, "--round", "2")

    def test_the_start_value_is_the_criterias(self):
        self.setting(start=40, from_round=9)
        self.parts()
        self.refused(JOB, "starts from 50", "40")

    def test_without_the_setting_nothing_is_required(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")


class KeptAtRemoval(SampleCase):
    def tomb(self, jid=JOB):
        tombs = json.loads((self.data / "6-system/removed.json").read_text(encoding="utf-8"))
        return next(t for t in tombs if t["job_id"] == jid)

    def test_the_tombstone_keeps_the_score_as_the_report_had_it(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(fit_parts=PARTS))
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        self.ok("remove_job.py", JOB, "--reason", "closed", "--data", self.data)
        kept = self.tomb()["last_review"]
        self.assertEqual((kept["fit"], kept["total"], kept["tier"], kept["round"]), (80, 86, "A", 2))
        self.assertEqual(kept["adjustments"], [{"reason": "core domain", "points": 6}])
        self.assertEqual(kept["fit_parts"], PARTS)
        self.assertEqual((kept["workplace"], kept["pay"]), ("Remote", "$165K-$195K"))
        self.assertNotIn("total_from", kept)
        self.assertNotIn("summary", kept)  # the numbers and why it is out, not the whole write-up

    def test_a_job_removed_before_any_report_takes_its_score_from_the_review_file(self):
        record = self.data / f"6-system/jobs/{JOB}.json"
        edit_json(record, lambda j: j.pop("review", None))
        self.ok("remove_job.py", JOB, "--reason", "closed", "--data", self.data)
        kept = self.tomb()["last_review"]
        self.assertEqual((kept["fit"], kept["total"], kept["round"], kept["total_from"]), (80, 86, 2, "the review file"))

    def test_a_job_with_no_review_keeps_no_score(self):
        record = self.data / f"6-system/jobs/{JOB}.json"
        edit_json(record, lambda j: j.pop("review", None))
        edit_json(self.data / REVIEWS, lambda d: d["jobs"].pop(JOB))
        self.ok("remove_job.py", JOB, "--reason", "closed", "--data", self.data)
        self.assertNotIn("last_review", self.tomb())

    def test_an_excluded_job_keeps_its_dealbreaker(self):
        self.ok("remove_job.py", "9100000004", "--reason", "hybrid too far", "--data", self.data)
        kept = self.tomb("9100000004")["last_review"]
        self.assertEqual((kept["tier"], kept["fit"]), ("X", 70))
        self.assertIn("Hybrid in Chicago", kept["dealbreakers"][0])


class InTheSheet(SheetBase):
    def with_parts(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(fit_parts=PARTS))
        self.build()
        return self.split()

    def test_no_review_records_parts_no_columns_for_them(self):
        self.build()
        head, _ = self.scores()
        self.assertEqual(head[head.index("Fit") + 1], "Domain")
        self.assertNotIn("Start", head)

    def test_the_parts_are_columns_between_the_fit_and_the_rules(self):
        head, ranked, _, _ = self.with_parts()
        fit, domain = head.index("Fit"), head.index("Domain")
        self.assertEqual(head[fit + 1:fit + 4], ["Start", "Requirements match", "Level and scope"])
        between = head[fit + 1:domain]
        self.assertEqual(between[-4:], ["Gaps", "Gaps (what)", "Other fit parts", "Other fit parts (what)"])
        self.assertIn("Marketplace partnerships", between)            # a rule the criteria don't list: its own wording
        self.assertIn("Consumer web or mobile scope (in the fit)", between)  # the spec negative it names, which
        self.assertEqual(head.count("Consumer web or mobile scope"), 1)      # has a rule column of its own too
        self.assertEqual(len(head), len(set(head)))
        self.assertLess(head.index("Domain"), head.index("Blocklist"))
        row = next(r for r in ranked if r["Company"] == "Arcadia Fleet")
        self.assertEqual((row["Start"], row["Requirements match"], row["Level and scope"], row["Gaps"]), (50, 18, 6, -3))
        self.assertIn("telematics", row["Gaps (what)"])
        numbers = [row[h] for h in between if isinstance(row[h], float)]
        self.assertEqual(sum(numbers), row["Fit"])
        self.assertEqual(row["Fit"] + row["Domain"], row["Total"])
        other = next(r for r in ranked if r["Company"] == "Cobalt Route")  # reviewed without parts: cells empty
        self.assertEqual([other[h] for h in between], [""] * len(between))

    def test_the_first_row_names_each_group_of_columns(self):
        self.with_parts()
        import test_score_sheet
        top = test_score_sheet.read_sheet(self.data / test_score_sheet.SHEET, 1)[0]
        head, _ = self.scores()
        self.assertEqual(top[0], "The job")
        self.assertEqual(top[head.index("Total")], "Score")
        self.assertTrue(top[head.index("Start")].startswith("What moved the Fit"))
        self.assertTrue(top[head.index("Domain")].startswith("Added to the Fit by a rule"))
        self.assertEqual(top[head.index("Blocklist")], "Why a job is out")

    def test_parts_changed_since_the_report_stop_the_sheet(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(fit_parts=PARTS))
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        moved = [dict(p) for p in PARTS]
        moved[1]["points"], moved[2]["points"] = 20, 4  # the same fit, arrived at differently
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(fit_parts=moved))
        code, out = run("score_sheet.py", "--data", self.data, "--round", "2")
        self.assertNotEqual(code, 0, out)
        self.assertIn("build_report.py --round 2", out)

    def test_a_removed_job_shows_the_parts_of_the_score_it_had(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(fit_parts=PARTS))
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        self.ok("remove_job.py", JOB, "--reason", "closed", "--data", self.data)
        self.build(report=False)
        _, _, _, out = self.split()
        gone = out[0]  # 86: the highest score among the jobs that are out
        self.assertEqual((gone["Company"], gone["Total"], gone["Fit"], gone["Start"], gone["Requirements match"]),
                         ("Arcadia Fleet", 86, 80, 50, 18))


if __name__ == "__main__":
    unittest.main()
