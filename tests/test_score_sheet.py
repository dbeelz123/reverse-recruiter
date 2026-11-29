"""The score sheet (engine/score_sheet.py): a spreadsheet, made on request, that shows how each job's total is made
up: the fit, every scoring rule's points, the connection bonus, and the reasons a job is out."""
import json
import os
import re
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest import mock

from helpers import SampleCase, run

import score_sheet

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
SHEET = "2-reports/2026-11-14-round-02-scores.xlsx"
REVIEWS = "6-system/reviews/round-02.json"


def edit_json(path, change):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    change(d)
    Path(path).write_text(json.dumps(d, indent=1), encoding="utf-8")


def col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_sheet(xlsx, number):
    """A worksheet as rows of cell values (numbers as numbers, text as text, empty as ""), placed by cell reference."""
    with zipfile.ZipFile(xlsx) as z:
        root = ET.fromstring(z.read(f"xl/worksheets/sheet{number}.xml"))
    rows = []
    for row in root.find("m:sheetData", NS):
        cells = {}
        for c in row:
            text, value = c.find("m:is/m:t", NS), c.find("m:v", NS)
            if text is not None:
                v = text.text or ""
            elif value is not None:
                v = value.text if c.get("t") == "str" else float(value.text)
            else:
                v = ""
            cells[col_index(c.get("r"))] = v
        rows.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
    return rows


class Base(SampleCase):
    def build(self, report=True):
        if report:
            self.ok("build_report.py", "--data", self.data, "--round", "2")
        out = self.ok("score_sheet.py", "--data", self.data, "--round", "2")
        return out

    def scores(self):
        rows = read_sheet(self.data / SHEET, 1)
        head = rows[1]  # row 1 names each group of columns; row 2 is the columns
        return head, [dict(zip(head, r + [""] * (len(head) - len(r)))) for r in rows[2:]]

    def split(self):
        head, rows = self.scores()
        at = next(i for i, r in enumerate(rows) if str(r["Company"]).startswith("DISQUALIFIED"))
        return head, rows[:at], rows[at], rows[at + 1:]


class Layout(Base):
    def test_the_columns_come_in_the_order_asked_for(self):
        self.build()
        head, _ = self.scores()
        self.assertEqual(head[:8], ["Company", "Job", "Workplace", "Location", "Pay", "Total", "Tier", "Fit"])
        self.assertEqual(head[8:11], ["Domain", "Travel", "Connection"])
        self.assertEqual(head[-4:], ["Blocklist", "Dealbreaker", "Other reason out", "Notes"])
        rules = head[8:-4]  # every score column sits left of the reasons a job is out
        self.assertIn("Other adjustments", rules)
        self.assertTrue(all(h not in rules for h in ("Blocklist", "Dealbreaker", "Other reason out")))

    def test_ranked_jobs_come_first_by_total_then_a_titled_row_then_the_jobs_that_are_out(self):
        self.build()
        _, ranked, band, out = self.split()
        totals = [r["Total"] for r in ranked]
        self.assertEqual(totals, sorted(totals, reverse=True))
        self.assertEqual(totals, [90, 88, 86, 76, 70, 68, 54, 52])
        self.assertTrue(all(r["Tier"] in "ABCD" for r in ranked))
        self.assertIn("DISQUALIFIED (3)", band["Company"])
        self.assertEqual([r["Tier"] for r in out], ["X", "X", "X"])
        self.assertEqual([r["Total"] for r in out], [70, 66, ""])  # by score too; the one with no score last
        self.assertGreater(min(totals) + 100, 0)
        with zipfile.ZipFile(self.data / SHEET) as z:
            sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
        self.assertIn(f'<mergeCell ref="A{len(ranked) + 3}:', sheet)       # the titled row spans the table
        self.assertIn('state="frozen"', sheet)

    def test_the_parts_add_up_to_the_total_and_penalties_carry_a_minus(self):
        self.build()
        head, ranked, _, _ = self.split()
        rule_cols = head[8:head.index("Other (what)")]
        for r in ranked:
            parts = r["Fit"] + sum(r[c] for c in rule_cols if r[c] != "")
            self.assertEqual(parts, r["Total"], r["Company"])
        top = ranked[0]
        self.assertEqual((top["Fit"], top["Domain"], top["Travel"], top["Connection"], top["Total"]),
                         (80, 6, -4, 8, 90))

    def test_rule_points_show_their_sign_and_fit_and_total_do_not(self):
        """Points added to the fit read +6, points taken away -4; they stay numbers (the sign is the cell's number
        format), so they can still be summed. Fit and Total have no sign."""
        self.build()
        with zipfile.ZipFile(self.data / SHEET) as z:
            styles = ET.fromstring(z.read("xl/styles.xml"))
            sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        formats = {f.get("numFmtId"): f.get("formatCode") for f in styles.find("m:numFmts", NS)}
        xfs = [x.get("numFmtId") for x in styles.find("m:cellXfs", NS)]
        shown = lambda c: formats.get(xfs[int(c.get("s") or 0)], "plain")
        head = [c.find("m:is/m:t", NS).text for c in sheet.find("m:sheetData", NS)[1]]
        top = {head[col_index(c.get("r"))]: c for c in sheet.find("m:sheetData", NS)[2]}
        self.assertEqual({k: (float(top[k].find("m:v", NS).text), shown(top[k])) for k in ("Domain", "Travel", "Connection")},
                         {"Domain": (6, "+0;-0;0"), "Travel": (-4, "+0;-0;0"), "Connection": (8, "+0;-0;0")})
        self.assertEqual((shown(top["Fit"]), shown(top["Total"])), ("plain", "plain"))
        self.assertIsNone(top["Domain"].get("t"))  # a number, not text
        self.assertNotIn("+", "".join(v.text for v in sheet.iter(f"{{{NS['m']}}}v")))

    def test_a_part_of_a_point_shows_its_decimals(self):
        cell = ET.fromstring(score_sheet.cell_xml("J2", (-2.4, score_sheet.PTS_MINUS_DEC)))
        self.assertEqual(cell.find("v").text, "-2.4")
        self.assertIn('formatCode="+0.0#;-0.0#;0"', score_sheet.STYLES)
        ET.fromstring(score_sheet.STYLES)

    def test_the_sheet_shows_the_reports_own_totals_and_tiers(self):
        self.build()
        _, ranked, _, out = self.split()
        records = [json.loads(f.read_text(encoding="utf-8")) for f in (self.data / "6-system/jobs").glob("*.json")]
        want = {(j["company"], j["review"]["total"] if j["review"]["total"] is not None else "", j["review"]["tier"])
                for j in records}
        self.assertEqual({(r["Company"], r["Total"], r["Tier"]) for r in ranked + out}, want)

    def test_workplace_location_and_pay(self):
        self.build()
        _, ranked, _, out = self.split()
        cobalt = next(r for r in ranked if r["Company"] == "Cobalt Route")
        self.assertEqual((cobalt["Workplace"], cobalt["Location"], cobalt["Pay"]), ("Remote", "Denver, CO", "$170K-$200K"))
        self.assertEqual(next(r for r in ranked if r["Company"] == "Tessellate Systems")["Pay"], "")  # "not listed"
        self.assertTrue(cobalt["Job"].startswith("Staff Product Manager"))

    def test_the_reasons_a_job_is_out(self):
        self.build()
        _, _, _, out = self.split()
        by = {r["Company"]: r for r in out}
        self.assertIn("Hybrid in Chicago", by["Meridian Parcel"]["Dealbreaker"])
        self.assertIn("Ironbridge Defense Systems", by["Ironbridge Defense Systems"]["Blocklist"])
        self.assertEqual(by["Meridian Parcel"]["Blocklist"], "")

    def test_a_rule_that_took_points_has_its_own_column(self):
        self.build()
        head, ranked, _, _ = self.split()
        lumen = next(r for r in ranked if r["Company"] == "Lumen Cart")
        col = next(h for h in head if h.startswith("Consumer web or mobile"))
        self.assertEqual(lumen[col], -8)
        self.assertEqual(lumen["Other adjustments"], "")

    def test_the_other_two_sheets(self):
        self.build()
        triage = read_sheet(self.data / SHEET, 2)
        self.assertEqual(triage[0][:2], ["Company", "Job"])
        self.assertEqual(len(triage) - 1, 5)
        self.assertIn("consumer scope", [r[6] for r in triage[1:]])
        key = read_sheet(self.data / SHEET, 3)
        self.assertIn("Fit", [r[0] for r in key])
        self.assertTrue(any("Total = Fit" in r[1] for r in key))
        with zipfile.ZipFile(self.data / SHEET) as z:
            for name in z.namelist():
                ET.fromstring(z.read(name))  # every part is well-formed
            self.assertIn('name="Scores"', z.read("xl/workbook.xml").decode())


class Adjustments(Base):
    def test_which_column_an_adjustment_goes_to(self):
        negs = [{"value": "Required growth / consumer-metrics track record: moving activation", "points": -8},
                {"value": "Pure storage-product roles (file, object, block)", "points": -8}]
        col = lambda reason, **k: score_sheet.column_for(dict(reason=reason, points=-1, **k), negs)[0]
        self.assertEqual(col("core domain (60/40 weighting)"), "Domain")
        self.assertEqual(col("AI tooling stretch (60/40 weighting)"), "Domain")
        self.assertEqual(col("travel up to 10% (sliding scale)"), "Travel")
        self.assertEqual(col("Regular team off-sites (implied, unstated percentage)"), "Travel")
        self.assertEqual(col("required growth / consumer-metrics track record"), "Required growth / consumer-metrics track record")
        self.assertEqual(col("product consultancies confirmed in scope"), "Other adjustments")
        self.assertEqual(col("anything", rule="Pure storage-product roles"), "Pure storage-product roles")
        self.assertEqual(col("anything", rule="Night shifts"), "Night shifts")

    def test_an_adjustment_no_rule_explains_is_shown_with_its_wording(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"]["9100000009"]["adjustments"].append(
            {"reason": "partner marketplace confirmed in scope", "points": 2}))
        self.build()
        head, ranked, _, _ = self.split()
        row = next(r for r in ranked if r["Company"] == "Arcadia Fleet")
        self.assertEqual(row["Other adjustments"], 2)
        self.assertIn("partner marketplace", row["Other (what)"])
        self.assertEqual(row["Total"], 88)
        self.assertEqual(row["Fit"] + row["Domain"] + row["Other adjustments"], row["Total"])

    def test_a_review_that_names_its_rule_gets_that_column(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"]["9100000009"]["adjustments"].append(
            {"reason": "rotating on-call weeks", "points": -3, "rule": "On-call rotation"}))
        self.build()
        head, ranked, _, _ = self.split()
        self.assertIn("On-call rotation", head)
        self.assertLess(head.index("On-call rotation"), head.index("Blocklist"))
        self.assertEqual(next(r for r in ranked if r["Company"] == "Arcadia Fleet")["On-call rotation"], -3)


class Groups(Base):
    def test_a_job_held_for_calibration_sits_between_the_ranked_jobs_and_the_ones_that_are_out(self):
        edit_json(self.data / REVIEWS, lambda d: d["jobs"]["9100000009"].update(held=True))
        self.build()
        head, rows = self.scores()
        names = [str(r["Company"]) for r in rows]
        held = next(i for i, n in enumerate(names) if n.startswith("NOT ON THE RANKED LIST YET (1)"))
        out = next(i for i, n in enumerate(names) if n.startswith("DISQUALIFIED"))
        self.assertEqual(names[held + 1], "Arcadia Fleet")
        self.assertEqual(out, held + 2)
        self.assertIn("held for calibration", rows[held + 1]["Notes"])

    def test_a_job_removed_in_its_round_is_listed_as_out_with_the_reason(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        self.ok("remove_job.py", "9100000009", "--reason", "closed: no longer accepting applications",
                "--data", self.data)
        self.build()
        _, ranked, band, out = self.split()
        self.assertNotIn("Arcadia Fleet", [r["Company"] for r in ranked])
        gone = next(r for r in out if r["Company"] == "Arcadia Fleet")
        # It keeps the score it had (remove_job.py stores it), shown part by part, and sorts by it among the jobs out.
        self.assertEqual((gone["Total"], gone["Tier"], gone["Fit"], gone["Domain"]), (86, "X", 80, 6))
        self.assertEqual((gone["Workplace"], gone["Location"], gone["Pay"]), ("Remote", "United States", "$165K-$195K"))
        self.assertIn("no longer accepting", gone["Other reason out"])
        self.assertIn("score as it stood when removed", gone["Notes"])
        self.assertEqual([r["Total"] for r in out], [86, 70, 66, ""])
        self.assertIn("DISQUALIFIED (4)", band["Company"])
        self.assertIn("3 with a score", band["Company"])

    def test_a_job_removed_before_scores_were_kept_is_listed_with_no_score(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        self.ok("remove_job.py", "9100000009", "--reason", "closed", "--data", self.data)
        edit_json(self.data / "6-system/removed.json", lambda t: [x.pop("last_review", None) for x in t])
        self.build()
        _, _, _, out = self.split()
        gone = next(r for r in out if r["Company"] == "Arcadia Fleet")
        self.assertEqual((gone["Total"], gone["Tier"], gone["Fit"]), ("", "X", ""))
        self.assertEqual([r["Total"] for r in out], [70, 66, "", ""])  # no score: below the scored ones

    def test_a_job_removed_in_an_earlier_round_is_not_listed(self):
        self.build()
        _, ranked, _, out = self.split()
        self.assertNotIn("Velocity Rideshare Freight", [r["Company"] for r in ranked + out])


class WhenItRuns(Base):
    def test_the_report_alone_makes_no_sheet(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        self.assertEqual(list((self.data / "2-reports").rglob("*.xlsx")), [])

    def test_a_review_changed_since_the_report_stops_the_sheet(self):
        self.ok("build_report.py", "--data", self.data, "--round", "2")
        edit_json(self.data / REVIEWS, lambda d: d["jobs"]["9100000009"].update(fit=40))
        code, out = run("score_sheet.py", "--data", self.data, "--round", "2")
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("build_report.py --round 2", out)
        self.assertIn("Arcadia Fleet", out)
        self.assertFalse((self.data / SHEET).exists())

    def test_an_earlier_rounds_sheet_is_archived_by_the_next_sheet_and_by_the_next_report(self):
        old = self.data / "2-reports/2026-11-10-round-01-scores.xlsx"
        for maker in (lambda: self.build(), lambda: self.ok("build_report.py", "--data", self.data, "--round", "2")):
            old.write_bytes(b"an earlier sheet")
            maker()
            self.assertFalse(old.exists())
            kept = self.data / "2-reports/archive" / old.name
            self.assertEqual(kept.read_bytes(), b"an earlier sheet")
            kept.unlink()

    def test_a_sheet_open_in_another_program_is_named_and_left_as_it_was(self):
        self.build()
        before = (self.data / SHEET).read_bytes()

        def locked(src, dst):
            raise PermissionError(13, "Permission denied")
        with mock.patch.object(os, "replace", locked):
            with self.assertRaises(SystemExit) as e:
                score_sheet.write_xlsx(self.data / SHEET, [("Scores", [["x"]], [10], None, ())])
        self.assertIn("close it", str(e.exception))
        self.assertEqual((self.data / SHEET).read_bytes(), before)
        self.assertEqual([p.name for p in (self.data / "2-reports").glob("*.part")], [])

    def test_a_round_with_no_review_file_is_named(self):
        code, out = run("score_sheet.py", "--data", self.data, "--round", "9")
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        self.assertIn("round 9", out)


class Cells(unittest.TestCase):
    def test_text_that_xml_cannot_hold_is_made_safe(self):
        xml = score_sheet.cell_xml("A1", 'R&D <lead> "x"\x07')
        ET.fromstring(f"<r>{xml}</r>")
        self.assertIn("R&amp;D &lt;lead&gt;", xml)
        self.assertNotIn("\x07", xml)

    def test_a_link_is_a_formula_with_its_quotes_doubled(self):
        xml = score_sheet.cell_xml("B2", {"link": "https://example.com/jobs/1", "text": 'PM, "Atlas" team'})
        cell = ET.fromstring(xml)
        self.assertEqual(cell.find("f").text, 'HYPERLINK("https://example.com/jobs/1","PM, ""Atlas"" team")')
        self.assertEqual(cell.find("v").text, 'PM, "Atlas" team')

    def test_column_letters(self):
        self.assertEqual([score_sheet.col_letter(i) for i in (0, 25, 26, 27, 701, 702)],
                         ["A", "Z", "AA", "AB", "ZZ", "AAA"])


if __name__ == "__main__":
    unittest.main()
