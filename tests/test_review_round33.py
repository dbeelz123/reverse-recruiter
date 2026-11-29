"""Three low findings of the independent review of commit ec226bc (2026-11-28), all in the blocklist's name check.
Each test reproduces the reported problem and checks the fixed behavior."""
import unittest

import helpers  # noqa: F401  (puts the engine folder on the path)


class BlocklistNames(unittest.TestCase):
    def names(self, *values):
        from paths import blocklist
        return blocklist({"company_blocklist": [{"value": v} for v in values]}, "spec.json")

    def refusal(self, entry):
        from paths import DataFileError, blocklist
        with self.assertRaises(DataFileError) as e:
            blocklist({"company_blocklist": [entry]}, "spec.json")
        self.assertIn("company_blocklist[0]", str(e.exception))
        return str(e.exception)

    def test_a_word_that_is_only_a_modifier_mark_is_a_lost_word(self):
        """ec226bc left modifier letters (the okina) out of the check altogether, so a word made only of one was
        dropped whole and the name accepted, compared by what was left ("search")."""
        for name in ("ʻ Search", "Acme ʻ", "ー Labs", "々 Search"):
            for entry in ({"value": name}, {"value": "Acme Freight", "aliases": [name]}):
                with self.subTest(entry=entry):
                    self.refusal(entry)
        # Inside a word the mark is dropped like punctuation, and the word is still there.
        from paths import blocked_by
        ok = self.names("Hawaiʻi Pacific Health", "Oʼzbekiston Airways", "ʻOhana Health", "Rock ʼn Roll Media")
        self.assertIs(blocked_by("Hawaii Pacific Health", ok), ok[0])
        self.assertIs(blocked_by("Ohana Health Plan", ok), ok[2])

    def test_a_lost_word_is_found_wherever_the_comparison_ends_a_word(self):
        """The comparison ends a word at any punctuation; ec226bc looked for lost words between spaces only, so
        "Ø-Search" was accepted and compared as "search"."""
        from paths import blocked_by
        for name in ("Ø-Search", "Search-Ø", "Acme/Ø", "Ø.Search", "Ø&Co Labs", "Ø_Search"):
            with self.subTest(name=name):
                self.assertIn("dropped", self.refusal({"value": name}))
        ok = self.names("Ørsted-Wind", "Søk/Co", "Café-Bar", "Café Bar", "½ Price Books", "K² Labs", "7-Eleven",
                        "AT&T", "(ISC)²", "Société Générale", "Straße-GmbH", "Ⅳ Capital", "84.51°", "Å Energi AS",
                        "L’Oréal", "Yahoo!", "A.P. Møller-Mærsk", "ＡＣＭＥ Corp", "Acme™ Labs", "★ Search")
        self.assertIs(blocked_by("Orsted Wind", ok), None)  # compared as "rsted wind": the listing loses the Ø too
        self.assertIs(blocked_by("Ørsted-Wind A/S", ok), ok[0])
        self.assertIs(blocked_by("A.P. Møller-Mærsk Group", ok), ok[16])

    def test_each_refusal_says_what_is_wrong_with_that_name(self):
        """ec226bc told the user to write "Bar Ø" in Latin letters, which it is, and did not say a word was
        dropped."""
        lost = self.refusal({"value": "Bar Ø"})
        self.assertIn("'Ø'", lost)                         # the word that is dropped
        self.assertIn("'bar'", lost)                       # what the name is compared as
        self.assertIn("dropped", lost)
        self.assertIn("a to z", lost)                      # what to write instead
        self.assertNotIn("another script", lost)
        foreign = self.refusal({"value": "Яндекс Search"})
        self.assertIn("another script", foreign)
        self.assertIn("'search'", foreign)
        for message in (lost, foreign):
            self.assertIn("Latin letters", message)        # how names are compared, said in both


if __name__ == "__main__":
    unittest.main()
