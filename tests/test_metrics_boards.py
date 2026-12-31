"""Company boards (added 2026-12-30): listings read off employers' public job boards (a run file with "source":
"company boards") count as known listings, apart from search cards ("board"); decisions made from a posting read on
a company board ("read_from": "board" or a "feed_url") are counted as a share of the decided stage ("board_read")."""
import json

from helpers import SampleCase

import metrics
from paths import Paths


class CompanyBoards(SampleCase):
    def P(self):
        return Paths(str(self.data))

    def add_board_run(self, rnd=2, listings=None):
        listings = listings or [
            {"id": "BS-001", "company": "Board Only Co", "title": "Staff Product Manager, Self-Hosted",
             "read_from": "board", "status": "candidate", "decision": "keep", "reason": "passes"},
            {"id": "BS-002", "company": "Board Only Co", "title": "Senior Program Manager, Recruiting",
             "read_from": "board", "status": "candidate", "decision": "dq", "reason": "internal recruiting"},
        ]
        run = {"round": rnd, "search": "Board sweep", "date": "2026-11-13", "source": "company boards",
               "listings": listings}
        (self.data / "6-system/search-runs/board-sweep-run-2026-11-13.json").write_text(json.dumps(run),
                                                                                       encoding="utf-8")

    def test_board_listings_count_as_listings_apart_from_cards(self):
        before = metrics.funnel_from_runs(self.P())
        self.add_board_run()
        after = metrics.funnel_from_runs(self.P())
        self.assertEqual(after[2]["board"], 2)
        self.assertEqual(after[2]["cards"], before[2]["cards"])
        self.assertEqual(after[2]["processed"], before[2]["processed"] + 2)
        self.assertEqual(after[2]["decided"], before[2]["decided"] + 2)
        self.assertEqual(after[2]["board_read"], 2)

    def test_a_board_listing_already_seen_as_a_card_counts_once(self):
        before = metrics.funnel_from_runs(self.P())
        card = next(x for x in json.loads((self.data / "6-system/search-runs/s1-run-2026-11-09.json")
                                          .read_text(encoding="utf-8"))["listings"] if x.get("company"))
        self.add_board_run(listings=[{"id": "BS-001", "company": card["company"], "title": card["title"],
                                      "read_from": "board", "status": "candidate", "decision": "dq", "reason": "x"}])
        after = metrics.funnel_from_runs(self.P())
        self.assertEqual(after[2]["board"], 0)
        self.assertEqual(after[2]["processed"], before[2]["processed"])

    def test_a_card_read_on_a_board_is_a_card_with_a_board_read(self):
        p = self.data / "6-system/search-runs/s1-run-2026-11-13.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        before = metrics.funnel_from_runs(self.P())
        marked = 0
        for x in d["listings"]:
            if x.get("decision") in ("keep", "maybe", "dq") and not marked:
                x["feed_url"] = "https://boards.example/jobs/1"
                marked = 1
        p.write_text(json.dumps(d), encoding="utf-8")
        after = metrics.funnel_from_runs(self.P())
        self.assertEqual(marked, 1)
        self.assertEqual(after[2]["board_read"], 1)
        self.assertEqual(after[2]["processed"], before[2]["processed"])
        self.assertEqual(after[2]["decided"], before[2]["decided"])

    def test_the_table_names_the_board_share(self):
        self.add_board_run()
        t = metrics.table(self.P())
        self.assertIn("from company boards", t)
        self.assertIn("2 read from company boards", t)
        self.assertIn("Company boards: round 2:", t)

    def test_without_board_runs_the_table_says_nothing_about_boards(self):
        self.assertNotIn("company boards", metrics.table(self.P()))
