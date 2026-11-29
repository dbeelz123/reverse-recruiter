"""Fixes from the review of commit 9714765 (2026-11-29, areas 4 and 5: scoring and the report; funnel, modes and
public numbers): each test reproduces the reported problem and checks the fixed behavior."""
import json
import unittest
from pathlib import Path

from helpers import SampleCase

import precision

REVIEWS = "6-system/reviews/round-02.json"
METRICS = "6-system/metrics.json"
JOB = "9100000009"  # round 2's "likely keep" card, kept, reviewed in round 2 as tier A


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def edit_json(path, change):
    d = read(path)
    change(d)
    Path(path).write_text(json.dumps(d, indent=1), encoding="utf-8")


class PrecisionOutcome(SampleCase):
    """#1: a review entry changed after the report copied it into the job record (a re-screen setting tier X, a
    re-score) is the outcome the precision report shows, in the same round too. Before, only an entry from a later
    round replaced the copy, so the report showed the old tier until the next build_report.py."""

    def row(self, call="likely keep"):
        out = self.ok("precision.py", "--data", self.data, "--round", "2")
        line = next(l for l in out.splitlines() if l.startswith(f"| {call} |"))
        cells = [c.strip() for c in line.strip("|").split("|")]
        names = ("call", "cards", "agrees", "gated", "other", "kept", "good", "cd", "excluded", "removed", "open")
        return dict(zip(names, cells))

    def test_a_job_excluded_in_the_same_round_shows_as_excluded(self):
        """The reported case end to end."""
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        self.assertEqual(read(self.data / f"6-system/jobs/{JOB}.json")["review"]["tier"], "A")
        before = self.row()
        self.assertEqual((before["good"], before["excluded"]), ("1", "0"))
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(tier="X", dealbreakers=["re-screen: on-site"]))
        after = self.row()
        self.assertEqual((after["good"], after["excluded"]), ("0", "1"))

    def test_a_job_rescored_in_the_same_round_shows_its_new_tier(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        edit_json(self.data / REVIEWS, lambda d: d["jobs"][JOB].update(fit=50, tier="C"))
        after = self.row()
        self.assertEqual((after["good"], after["cd"]), ("0", "1"))

    def outcome(self, copy, entry=None, rnd=2):
        jobs = {JOB: {"job_id": JOB, **({"review": copy} if copy is not None else {})}}
        return precision.outcome({"job_id": JOB}, jobs, {}, {JOB: (entry, rnd)} if entry is not None else {})

    def test_the_records_copy_still_wins_when_the_entry_is_as_it_was_copied(self):
        """Deliberate, and unchanged: the copy carries the tier after connection levels, the file's entry doesn't."""
        entry = {"fit": 74, "adjustments": [{"reason": "core domain", "points": 6}], "network_bonus": 8,
                 "dealbreakers": [], "tier": "A"}
        copy = dict(entry, network_bonus=4, total=84, tier="A", round=2)
        self.assertEqual(self.outcome(dict(copy, network_bonus=0, total=80)), "A")
        neutral = dict(entry, network_bonus=0, tier="B", total=76, round=2)  # a neutral connection: 76, tier B
        self.assertEqual(self.outcome(neutral, dict(entry)), "B")
        self.assertEqual(self.outcome(neutral, dict(entry, summary="reworded", pay="$150K")), "B")

    def test_what_counts_as_changed(self):
        entry = {"fit": 80, "adjustments": [], "dealbreakers": [], "tier": "A"}
        copy = dict(entry, total=80, round=2)
        self.assertEqual(self.outcome(copy, dict(entry, tier="X")), "X")
        self.assertEqual(self.outcome(copy, dict(entry, tier="?")), "?")
        self.assertEqual(self.outcome(copy, dict(entry, fit=60, tier="C")), "C")
        self.assertEqual(self.outcome(copy, dict(entry, adjustments=[{"reason": "travel", "points": -20}], tier="C")), "C")
        self.assertEqual(self.outcome(copy, dict(entry, dealbreakers=["clearance"], tier="X")), "X")
        self.assertEqual(self.outcome(dict(copy, tier="X"), dict(entry)), "A")  # un-excluded since the copy
        self.assertEqual(self.outcome(copy, dict(entry, held=True, tier="B")), "B")

    def test_the_earlier_cases_read_as_before(self):
        entry = {"fit": 80, "adjustments": [], "dealbreakers": [], "tier": "B"}
        self.assertEqual(self.outcome(None, entry), "B")                                  # no copy yet
        self.assertEqual(self.outcome(dict(entry, tier="A", round=1), entry, rnd=2), "B")  # a later round's review
        self.assertEqual(self.outcome(dict(entry, tier="A", round=2)), "A")                # no entry in the files
        self.assertEqual(self.outcome(None), "not reviewed")
        self.assertEqual(self.outcome(None, "junk"), "not reviewed")
        self.assertEqual(self.outcome({"tier": "A", "round": 2}, "junk"), "A")


class LateRound(SampleCase):
    """#2: a round first recorded after a later one has no ranked list of its own to count: today's count is kept
    but marked as approximate (the funnel table prints it with its sign), and the command says so."""

    def rounds(self):
        return {r["round"]: r for r in read(self.data / METRICS)["rounds"]}

    def late(self):
        edit_json(self.data / METRICS, lambda m: m.update(rounds=[{"round": 1, "ranked_end": None}, m["rounds"][1]]))
        return self.ok("metrics.py", "--data", self.data, "--round", "1")

    def test_the_count_is_marked_approximate_and_the_command_says_so(self):
        out = self.late()
        r1 = self.rounds()[1]
        self.assertIs(r1.get("ranked_approx"), True)
        self.assertEqual(r1["ranked_end"], 8)  # today's list; round 1 ended with 6, which nothing records any more
        self.assertIn("today", out)
        self.assertIn("ranked_end", out)
        self.assertIn("| ≈8 |", out)
        self.assertNotIn("ranked_approx", self.rounds()[2])

    def test_the_last_round_is_still_exact(self):
        out = self.late()
        row = next(l for l in out.splitlines() if l.startswith("| 2 |"))
        self.assertTrue(row.rstrip().endswith("| 8 |"), row)

    def test_a_round_recorded_in_order_is_not_marked(self):
        self.ok("metrics.py", "--data", self.data, "--round", "3")
        self.assertNotIn("ranked_approx", self.rounds()[3])
        self.ok("metrics.py", "--data", self.data, "--round", "3")  # recorded again: still the last round
        self.assertNotIn("ranked_approx", self.rounds()[3])


if __name__ == "__main__":
    unittest.main()
