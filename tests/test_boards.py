"""Company job-board readers (engine/boards.py), each fed a small saved answer in its system's shape: the right
addresses are asked for, titles outside the field are dropped, and each posting's text, location and address come
through. No network: a fake get() answers from a table."""
import json
import unittest

from helpers import SampleCase
import boards


class Fake:
    """get(url, body=None) answering from {substring: answer}; the first key found in the URL wins. Records calls."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, url, body=None):
        self.calls.append((url, body))
        for k, v in self.table.items():
            if k in url:
                return 200, v
        return 404, None


SENIOR, JUNIOR, OTHER = "Senior Product Manager", "Associate Product Manager", "Senior Software Engineer"


class Titles(unittest.TestCase):
    def test_wanted(self):
        self.assertTrue(boards.wanted("Principal Technical Program Manager"))
        self.assertTrue(boards.wanted("Sr. Solutions Architect"))
        self.assertFalse(boards.wanted("Product Manager"))  # no level
        self.assertFalse(boards.wanted(JUNIOR))
        self.assertFalse(boards.wanted("Director, Product Management"))
        self.assertFalse(boards.wanted(OTHER))
        self.assertFalse(boards.wanted(None))


class Feeds(unittest.TestCase):
    def test_greenhouse_reads_each_board(self):
        job = lambda i, t: {"id": i, "title": t, "absolute_url": f"https://x/{i}", "content": "&lt;p&gt;Body&lt;/p&gt;",
                            "location": {"name": "Remote"}}
        get = Fake({"/boards/a/": {"jobs": [job(1, SENIOR), job(2, OTHER)]}, "/boards/b/": {"jobs": [job(3, SENIOR)]}})
        rows = boards.greenhouse("Acme", "a; b (intl)", get)
        self.assertEqual([r["feed_url"] for r in rows], ["https://x/1", "https://x/3"])
        self.assertEqual(rows[0]["text"], "Body")
        self.assertEqual(rows[0]["location"], "Remote")

    def test_ashby_skips_unlisted_and_adds_pay(self):
        get = Fake({"job-board/acme": {"jobs": [
            {"title": SENIOR, "jobUrl": "u1", "descriptionPlain": "Text", "isRemote": True, "location": "US",
             "compensation": {"compensationTierSummary": "$150K – $200K"}},
            {"title": SENIOR, "jobUrl": "u2", "isListed": False}]}})
        rows = boards.ashby("Acme", "acme", get)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["workplace"], "Remote")
        self.assertIn("$150K", rows[0]["text"])

    def test_lever_joins_lists(self):
        get = Fake({"postings/acme": [{"text": SENIOR, "hostedUrl": "u", "descriptionPlain": "Intro",
                                       "lists": [{"text": "You have", "content": "<li>Ten years</li>"}],
                                       "categories": {"location": "Remote US"}, "workplaceType": "remote"}]})
        r = boards.lever("Acme", "acme", get)[0]
        self.assertIn("You have:\nTen years", r["text"])
        self.assertEqual(r["location"], "Remote US")


class Workday(unittest.TestCase):
    def test_searches_then_reads_each_wanted_posting(self):
        get = Fake({"/job/US/Senior-PM_R1": {"jobPostingInfo": {"jobDescription": "<p>Do things</p>", "location": "Remote",
                                                              "additionalLocations": ["Austin, TX"], "remoteType": "Remote"}},
                    "/Careers/jobs": {"jobPostings": [{"title": SENIOR, "externalPath": "/job/US/Senior-PM_R1"},
                                                      {"title": OTHER, "externalPath": "/job/US/Eng_R2"}]}})
        rows = boards.workday("Acme", "https://acme.wd5.myworkdayjobs.com/Careers", get, keywords=("pm",))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["feed_url"], "https://acme.wd5.myworkdayjobs.com/Careers/job/US/Senior-PM_R1")
        self.assertEqual(rows[0]["location"], "Remote; Austin, TX")
        self.assertEqual(get.calls[0][0], "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Careers/jobs")
        self.assertEqual(get.calls[0][1]["searchText"], "pm")


class Oracle(unittest.TestCase):
    def test_us_search_then_details(self):
        get = Fake({"recruitingCEJobRequisitionDetails": {"items": [{"ExternalDescriptionStr": "<p>About</p>",
                                                                     "ExternalQualificationsStr": "<p>Quals</p>"}]},
                    "recruitingCEJobRequisitions": {"items": [{"requisitionList": [
                        {"Id": "9", "Title": SENIOR, "PrimaryLocation": "United States", "PrimaryLocationCountry": "US",
                         "secondaryLocations": [{"Name": "Nashville, TN"}]},
                        {"Id": "8", "Title": SENIOR, "PrimaryLocationCountry": "IN"}]}]}})
        rows = boards.oracle("Acme", "https://h.example.com/hcmUI/CandidateExperience/en/sites/jobs", get, keywords=("pm",))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["location"], "United States; Nashville, TN")
        self.assertEqual(rows[0]["text"], "About\nQuals")
        self.assertIn("locationId=" + boards.US_LOCATION_ID, get.calls[0][0])
        self.assertTrue(rows[0]["feed_url"].endswith("/sites/jobs/job/9"))

    def test_board_without_site_reads_nothing(self):
        self.assertEqual(boards.oracle("Acme", "unknown (front end acme.jobs)", Fake({})), [])


class HtmlBoards(unittest.TestCase):
    def test_avature(self):
        page = ('<a href="https://jobs.acme.com/en_US/careers/JobDetail/Senior-PM/1">Senior Product Manager</a>'
                '<a href="https://jobs.acme.com/en_US/careers/JobDetail/Senior-PM/1">Apply</a>')
        field = ('<div class="article__content__view__field__label">{}</div> '
                 '<div class="article__content__view__field__value">{}</div>')
        detail = field.format("Req #", "R1") + field.format("Country/Region:", "United States") + \
            field.format("City:", "Remote") + "<script>var x;</script><p>" + "x" * 1600 + "</p>"
        get = Fake({"JobDetail/Senior-PM/1": detail, "SearchJobs": page})
        rows = boards.avature("Acme", "jobs.acme.com/en_US/careers", get, keywords=("pm",))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["location"], "United States; Remote")
        self.assertNotIn("var x", rows[0]["text"])

    def test_jobvite(self):
        get = Fake({"/acme/job/o1": '<p class="jv-job-detail-meta">Remote,\n US</p>Body',
                    "/acme/jobs": '<a href="/acme/job/o1">Senior Product Manager</a><a href="/acme/job/o2">Engineer</a>'})
        rows = boards.jobvite("Acme", "acme", get)
        self.assertEqual([r["location"] for r in rows], ["Remote, US"])

    def test_bamboohr(self):
        get = Fake({"/careers/5/detail": {"result": {"jobOpening": {"description": "<p>Role</p>"}}},
                    "/careers/list": {"result": [{"id": 5, "jobOpeningName": SENIOR, "isRemote": True,
                                                  "location": {"city": "Austin", "state": "TX"}}]}})
        r = boards.bamboohr("Acme", "acme.bamboohr.com/careers", get)[0]
        self.assertEqual((r["workplace"], r["location"], r["text"]), ("Remote", "Austin, TX", "Role"))

    def test_paylocity(self):
        page = 'x\nwindow.pageData = {"Jobs": [{"JobId": 7, "JobTitle": "Senior Product Manager", "IsRemote": true}]};\n'
        get = Fake({"Details/7": "<p>Role</p>", "jobs/All/g": page})
        rows = boards.paylocity("Acme", "https://recruiting.paylocity.com/recruiting/jobs/All/g", get)
        self.assertEqual(rows[0]["feed_url"], "https://recruiting.paylocity.com/Recruiting/Jobs/Details/7")

    def test_ibm_rows_are_summaries_and_units_named(self):
        get = Fake({"search/api/v2": {"hits": {"hits": [
            {"_source": {"url": "u1", "title": "Red Hat - Senior Product Manager", "description": "Sum",
                         "field_keyword_17": "Remote", "field_keyword_19": "Raleigh, US"}}]}}})
        r = boards.ibm("IBM", "ibm", get, queries=("pm",))[0]
        self.assertEqual(r["company"], "IBM (Red Hat)")
        self.assertFalse(r["full_text"])

    def test_sitemap_uses_the_posting_json_ld(self):
        ld = json.dumps({"@type": "JobPosting", "title": "Senior Staff Product Manager", "description": "<p>Role</p>",
                         "jobLocationType": "TELECOMMUTE"})
        get = Fake({"sitemap.xml": "<loc>https://c.acme.com/jobs/1/senior-staff-product-manager/</loc>"
                                   "<loc>https://c.acme.com/jobs/2/software-engineer/</loc>"
                                   "<loc>https://c.acme.com/jobs/3/staff-product-manager-platform/</loc>",
                    "/jobs/1/": f'<script type="application/ld+json">{ld}</script>',
                    "/jobs/3/": "<title>Staff Product Manager, Platform, San Diego | Acme Careers</title><p>Role</p>"})
        rows = boards.sitemap("Acme", "c.acme.com (sitemap.xml lists every job)", get)
        self.assertEqual([(r["title"], r["workplace"], r["text"]) for r in rows],
                         [("Senior Staff Product Manager", "TELECOMMUTE", "Role"),
                          ("Staff Product Manager, Platform", None, "Staff Product Manager, Platform, San Diego | Acme Careers\nRole")])
        self.assertEqual(rows[1]["location"], "San Diego")


class Google(unittest.TestCase):
    def test_reads_the_postings_own_block_not_the_results_list(self):
        page = ("<title>Senior Technical Program Manager, Cloud — Google Careers</title>"
                "<p>Other Job</p><p>Singapore | Remote eligible</p>"
                "<p>Back to jobs search</p><p>Senior Technical Program Manager, Cloud</p><p>place</p>"
                "<p>Austin, TX, USA</p><p>; Remote eligible</p><p>bar_chart</p><p>Minimum qualifications</p>")
        get = Fake({"jobs/results/1-senior-technical-program-manager-cloud": page,
                    "jobs/results?q": '<a href="jobs/results/1-senior-technical-program-manager-cloud">x</a>'
                                      '<a href="jobs/results/2-software-engineer">y</a>'})
        rows = boards.google("Google", "", get, queries=("tpm",))
        self.assertEqual([(r["location"], r["workplace"]) for r in rows], [("Austin, TX, USA; Remote eligible", "Remote")])
        self.assertEqual(len(get.calls), 2)  # the engineer page is never fetched
        page2 = page.replace("<p>; Remote eligible</p>", "")
        rows = boards.google("Google", "", Fake({"jobs/results/1-": page2, "jobs/results?q": get.table["jobs/results?q"]}),
                             queries=("tpm",))
        self.assertIsNone(rows[0]["workplace"])


class ReaderFor(unittest.TestCase):
    def test_dispatch(self):
        f = lambda s, b="": boards.reader_for({"system": s, "board": b})
        self.assertIs(f("workday"), boards.workday)
        self.assertIs(f("other: avature", "jobs.lenovo.com/en_US/careers"), boards.avature)
        self.assertIs(f("other: avature", "ibmglobal.avature.net/en_US/careers"), boards.ibm)
        self.assertIs(f("own-site", "https://www.google.com/about/careers/applications/jobs/results"), boards.google)
        self.assertIs(f("own-site", "careers.acme.com (sitemap.xml lists every job)"), boards.sitemap)
        self.assertIsNone(f("icims"))
        self.assertIsNone(f("smartrecruiters"))

    def test_readable(self):
        self.assertTrue(boards.readable({"readable": "yes"}))
        self.assertTrue(boards.readable({"readable": "tested 12/31: listings returned"}))
        self.assertFalse(boards.readable({"readable": "untested"}))
        self.assertFalse(boards.readable({"readable": "no"}))


class ReadUrl(unittest.TestCase):
    def test_greenhouse_address_reads_the_feed(self):
        get = Fake({"boards-api.greenhouse.io/v1/boards/acme/jobs/5": {"content": "<p>Role</p>",
                                                                        "location": {"name": "Remote"}}})
        self.assertEqual(boards.read_url("https://job-boards.greenhouse.io/acme/jobs/5?gh_src=z", get),
                         ("greenhouse", "Remote", "Role"))

    def test_workday_address_reads_the_json(self):
        get = Fake({"/wday/cxs/acme/Careers/job/US/PM_R1": {"jobPostingInfo": {"jobDescription": "Role"}}})
        how, loc, body = boards.read_url("https://acme.wd5.myworkdayjobs.com/Careers/job/US/PM_R1/apply", get)
        self.assertEqual((how, body), ("workday", "Role"))

    def test_other_page_uses_json_ld_then_text(self):
        ld = json.dumps({"@graph": [{"@type": ["JobPosting"], "description": "<b>Role</b>"}]})
        get = Fake({"careers.acme.com/1": f'<script type="application/ld+json">{ld}</script>'})
        self.assertEqual(boards.read_url("https://careers.acme.com/1", get)[0::2], ("jsonld", "Role"))
        self.assertEqual(boards.read_url("https://careers.acme.com/2", Fake({}))[0], "none:404")


class Commands(SampleCase):
    def test_sweep_reads_only_readable_employers_and_survives_a_failure(self):
        emp = lambda n, s, b, r: {"employer": n, "system": s, "board": b, "readable": r}
        (self.data / "6-system/target-employers.json").write_text(json.dumps({"employers": [
            emp("Acme", "greenhouse", "acme", "public feed"), emp("Globex", "lever", "globex", "yes"),
            emp("Initech", "greenhouse", "initech", "untested"), emp("Hooli", "icims", "hooli", "yes")]}),
            encoding="utf-8")

        class F:
            counts = {"requests": 0, "robots": 0, "errors": 0}

            def get(self, url, body=None):
                if "globex" in url:
                    raise RuntimeError("boom")
                return 200, {"jobs": [{"id": 1, "title": SENIOR, "absolute_url": "u", "content": "c"}]}

        P = boards.Paths(self.data)
        out = self.tmp / "sweep.json"
        rows, log = boards.sweep(P, out=out, fetcher=F())
        self.assertEqual(log, {"Acme": 1, "Globex": "error: boom"})
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))[0]["company"], "Acme")

    def test_read_a_list(self):
        src = self.tmp / "in.json"
        src.write_text(json.dumps([{"company": "Acme", "title": SENIOR, "original_url": "https://careers.acme.com/1"},
                                   {"company": "X", "title": "no address"}]), encoding="utf-8")

        class F:
            counts = {"robots": 0}
            get = Fake({"careers.acme.com/1": "<p>" + "word " * 400 + "</p>"})

        rows = boards.read(boards.Paths(self.data), str(src), out=self.tmp / "out.json", fetcher=F())
        self.assertEqual([(r["company"], r["read_as"], r["full_text"]) for r in rows], [("Acme", "page", True)])


if __name__ == "__main__":
    unittest.main()
