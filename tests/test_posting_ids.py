"""Posting IDs in the triage history (engine/triaged.py): two postings with the same company and title are kept
apart when their listings carry different IDs, and a card whose ID matches no entry of its title is flagged
"other posting" instead of skipped as decided. A card without an ID still matches by title."""
import json
import unittest

from helpers import SampleCase
import triaged


def listing(title, decision, feed_url=None, job_id=None, company="Acme"):
    x = {"id": title[:3], "company": company, "title": title, "decision": decision, "reason": decision + " reason"}
    if feed_url:
        x["feed_url"] = feed_url
    if job_id:
        x["job_id"] = job_id
    return x


def entries_of(*listings):
    out = []
    triaged.merge(out, list(triaged.listing_entries({"search": "S", "date": "2027-01-01", "listings": list(listings)},
                                                    "test")))
    return out


class NormUrl(unittest.TestCase):
    def test_tracking_parameters_and_apply_step_are_dropped(self):
        a = triaged.norm_url("https://jobs.lever.co/acme/abc?lever-source=Ziprecruiter&utm_source=x")
        self.assertEqual(a, triaged.norm_url("https://jobs.lever.co/acme/abc/"))

    def test_a_parameter_that_names_the_posting_is_kept(self):
        a = triaged.norm_url("https://acme.eightfold.ai/careers?pid=1&utm_source=x")
        b = triaged.norm_url("https://acme.eightfold.ai/careers?pid=2")
        self.assertNotEqual(a, b)

    def test_workday_posting_is_its_site_and_requisition(self):
        a = triaged.norm_url("https://acme.wd5.myworkdayjobs.com/Careers/job/Remote-USA/Senior-PM_R26_0001-1/apply")
        b = triaged.norm_url("https://acme.wd5.myworkdayjobs.com/Careers/job/Austin-TX/Senior-PM_R26_0001")
        self.assertEqual(a, b)
        self.assertTrue(a.endswith("/Careers/R26_0001"))

    def test_not_an_address(self):
        self.assertIsNone(triaged.norm_url("see posting"))
        self.assertIsNone(triaged.norm_url(None))


class Merge(unittest.TestCase):
    def test_same_title_different_postings_stay_apart(self):
        # The case that prompted the change: one company, one title, one posting kept and one DQ'd.
        es = entries_of(listing("Senior Customer TPM", "dq", "https://acme.wd5.myworkdayjobs.com/S/job/X/T_JR1"),
                        listing("Senior Customer TPM", "keep", "https://acme.wd5.myworkdayjobs.com/S/job/X/T_JR2"))
        self.assertEqual(sorted(e["decision"] for e in es), ["dq", "keep"])

    def test_same_posting_again_merges_and_latest_decision_wins(self):
        es = entries_of(listing("PM", "keep", "https://jobs.lever.co/acme/1?utm_source=a"),
                        listing("PM", "dq", "https://jobs.lever.co/acme/1"))
        self.assertEqual(len(es), 1)
        self.assertEqual(es[0]["decision"], "dq")

    def test_older_entry_without_ids_takes_the_first_id_then_a_new_one_splits(self):
        es = entries_of(listing("PM", "dq"))  # recorded before IDs were kept
        new = lambda u, d: list(triaged.listing_entries({"listings": [listing("PM", d, u)]}, "t"))
        triaged.merge(es, new("https://jobs.lever.co/acme/1", "dq"))
        self.assertEqual(len(es), 1)
        self.assertEqual(es[0]["postings"], ["jobs.lever.co/acme/1"])
        triaged.merge(es, new("https://jobs.lever.co/acme/2", "keep"))
        self.assertEqual(len(es), 2)

    def test_listing_without_id_still_matches_by_title(self):
        es = entries_of(listing("PM", "dq", job_id="111"), listing("PM", "keep"))
        self.assertEqual(len(es), 1)
        self.assertEqual(es[0]["decision"], "keep")

    def test_job_id_and_address_recorded_separately(self):
        es = entries_of(listing("PM", "dq", "https://jobs.lever.co/acme/1", job_id="111"))
        self.assertEqual(es[0]["job_id"], "111")
        self.assertEqual(es[0]["postings"], ["jobs.lever.co/acme/1"])

    def test_whole_company_entry_gets_no_posting(self):
        x = listing("PM", "dq", "https://jobs.lever.co/acme/1")
        x["reason"] = "blocklist: test"
        es = entries_of(x)
        self.assertEqual(es[0]["title"], "*")
        self.assertNotIn("postings", es[0])


class Check(SampleCase):
    def setUp(self):
        super().setUp()
        triaged.use_data(self.data)
        db = {"updated": None, "entries": entries_of(
            listing("Senior Program Manager", "dq", "https://acme.wd5.myworkdayjobs.com/S/job/X/T_R1"),
            listing("Staff PM", "keep", "https://jobs.lever.co/acme/9"),
            listing("Principal PM", "dq"))}
        triaged.OUT.write_text(json.dumps(db), encoding="utf-8")

    def tearDown(self):
        triaged.use_data()
        super().tearDown()

    def check(self, *cards):
        f = self.tmp / "cards.json"
        f.write_text(json.dumps([dict(company="Acme", **c) for c in cards]), encoding="utf-8")
        triaged.check(f)
        return [c["triaged"]["action"] if c["triaged"] else "new"
                for c in json.loads(f.read_text(encoding="utf-8"))]

    def test_other_posting_with_a_decided_title_is_flagged_not_skipped(self):
        got = self.check({"title": "Senior Program Manager",
                          "feed_url": "https://acme.wd5.myworkdayjobs.com/S/job/Y/T_R2"})
        self.assertEqual(got, [triaged.OTHER])

    def test_same_posting_is_skipped(self):
        got = self.check({"title": "Senior Program Manager",
                          "feed_url": "https://acme.wd5.myworkdayjobs.com/S/job/Other-City/T_R1-1"})
        self.assertEqual(got, ["skip"])

    def test_card_without_id_matches_by_title(self):
        self.assertEqual(self.check({"title": "Senior Program Manager"}), ["skip"])

    def test_entry_without_ids_still_covers_a_card_with_one(self):
        self.assertEqual(self.check({"title": "Principal PM", "job_id": "555"}), [triaged.UNREAD])

    def test_kept_posting_is_flagged(self):
        self.assertEqual(self.check({"title": "Staff PM", "feed_url": "https://jobs.lever.co/acme/9?lever-source=x"}),
                         ["flag"])


if __name__ == "__main__":
    unittest.main()


class UnreadDQ(SampleCase):
    """A DQ made from the card alone is not final (set by the user 2027-01-01): a card matching it is marked for a
    read, not skipped. A DQ made on the read posting, a removed job and a whole-company DQ stay final."""

    def setUp(self):
        super().setUp()
        triaged.use_data(self.data)

    def tearDown(self):
        triaged.use_data()
        super().tearDown()

    def test_read_marker_from_listing(self):
        self.assertFalse(triaged.was_read({"decision": "dq"}))
        self.assertTrue(triaged.was_read({"full_text_read": True}))
        self.assertTrue(triaged.was_read({"read_from": "board"}))
        self.assertTrue(triaged.was_read({"feed_url": "https://jobs.lever.co/acme/1"}))
        self.assertFalse(triaged.was_read({"read_from": "card"}))

    def test_card_only_dq_is_rechecked_read_dq_is_skipped(self):
        es = entries_of(listing("Card PM", "dq"), listing("Read PM", "dq", "https://jobs.lever.co/acme/1"))
        triaged.OUT.write_text(json.dumps({"entries": es}), encoding="utf-8")
        f = self.tmp / "cards.json"
        f.write_text(json.dumps([{"company": "Acme", "title": "Card PM"}, {"company": "Acme", "title": "Read PM"}]),
                     encoding="utf-8")
        triaged.check(f)
        self.assertEqual([c["triaged"]["action"] for c in json.loads(f.read_text(encoding="utf-8"))],
                         [triaged.UNREAD, "skip"])

    def test_a_read_confirming_the_dq_makes_it_final(self):
        es = entries_of(listing("Card PM", "dq"))
        self.assertFalse(es[0]["read"])
        x = listing("Card PM", "dq")
        x["full_text_read"] = True
        triaged.merge(es, list(triaged.listing_entries({"listings": [x]}, "t")))
        self.assertTrue(es[0]["read"])

    def test_a_new_decision_from_the_card_alone_is_unread_again(self):
        x = listing("PM", "keep")
        x["full_text_read"] = True
        es = entries_of(x)
        triaged.merge(es, list(triaged.listing_entries({"listings": [listing("PM", "dq")]}, "t")))
        self.assertEqual((es[0]["decision"], es[0]["read"]), ("dq", False))

    def test_removed_jobs_count_as_read(self):
        self.assertTrue(all(e["read"] for e in [] + [
            {"read": True}]))  # shape check below uses the sample data's removed.json
        es = []
        triaged.add_tombstones(es)
        self.assertTrue(es and all(e["read"] for e in es))
