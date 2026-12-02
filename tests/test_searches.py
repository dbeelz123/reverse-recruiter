"""Search links (engine/searches.py): LinkedIn's late-2026 search page and its f_SAL filter codes."""
import unittest
from urllib.parse import parse_qs, urlparse

import helpers  # noqa: F401  (puts engine/ on the path)
from searches import sal, url

S = {"id": "S1", "titles": ['"product manager"'], "any_of": ["replication", "backup"], "where": "remote"}
D = {"exclude": ["crypto"], "posted_within": "week", "experience": ["senior"]}


class Links(unittest.TestCase):
    def test_remote_search_uses_the_new_page_with_senior_and_remote(self):
        u = url(S, D, "")
        self.assertTrue(u.startswith("https://www.linkedin.com/jobs/search-results/?"))
        q = parse_qs(urlparse(u).query)
        self.assertEqual(q["f_SAL"], ["f_SA_id_225001:272001$f_SA_id_227001:277001"])  # as copied from LinkedIn
        self.assertEqual(q["f_TPR"], ["r604800"])
        self.assertEqual(q["geoId"], ["103644278"])
        self.assertEqual(q["sortBy"], ["DD"])
        self.assertTrue(q["keywords"][0].startswith('"product manager" AND (replication OR backup)'))
        for old in ("f_E", "f_WT"):
            self.assertNotIn(old, q)  # ignored by the new page

    def test_old_mid_senior_setting_means_senior(self):
        q = parse_qs(urlparse(url(S, {**D, "experience": ["mid-senior"]}, "")).query)
        self.assertEqual(q["f_SAL"], ["f_SA_id_225001:272001$f_SA_id_227001:277001"])

    def test_no_experience_sets_remote_only(self):
        q = parse_qs(urlparse(url(S, {**D, "experience": []}, "")).query)
        self.assertEqual(q["f_SAL"], ["f_SA_id_227001:277001"])

    def test_unknown_or_several_levels_stop_with_a_clear_message(self):
        for levels in (["director"], ["senior", "director"]):
            with self.assertRaises(SystemExit) as e:
                sal(levels, remote=True)
            self.assertIn("SA_LEVEL", str(e.exception))

    def test_local_search_keeps_the_old_page_and_radius(self):
        q = urlparse(url({**S, "where": "local"}, D, "Springfield, Illinois", "1234", radius=50))
        self.assertEqual(q.path, "/jobs/search/")
        p = parse_qs(q.query)
        self.assertEqual(p["distance"], ["50"])
        self.assertEqual(p["f_WT"], ["1,3"])


if __name__ == "__main__":
    unittest.main()
