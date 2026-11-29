"""Fixes from the review of commit 8031f2a (2026-11-29, areas 2 and 8: ingest, command lines): each test reproduces
the reported problem and checks the fixed behavior."""
import json
import unittest
from pathlib import Path

from helpers import SampleCase, run

RUN = "6-system/search-runs/s1-run-2026-11-09.json"
NOT_UTF8 = (bytes([0xFF, 0xFE, 0x80]),                       # the reported bytes
            "Senior PM\nCafé Labs\nRemote\n".encode("cp1252"),  # Notepad "ANSI"
            "Senior PM\nAcme\nRemote\n".encode("utf-16"))       # Notepad "Unicode"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def edit_json(path, change):
    d = read(path)
    change(d)
    Path(path).write_text(json.dumps(d, indent=1), encoding="utf-8")


class Base(SampleCase):
    def fails(self, script, *args, mention=()):
        code, out = run(script, *args)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn("Traceback", out)
        for m in mention:
            self.assertIn(m, out)
        return out


class SourceFiles(Base):
    """#1: a job record whose 'source_files' was hand-edited into something that isn't a list of paths stops with
    the file named. Before, text was taken a character at a time and written back ("bad" -> "a", "b", "d")."""

    BAD = ("bad", 5, {"a": 1}, ["1-inbox/job-pdfs/a.pdf", None], [7], [""])

    def external(self):
        kit = self.data / "3-applications/extx"
        kit.mkdir(parents=True, exist_ok=True)
        (kit / "role.txt").write_text("About the role\nLead the platform roadmap.", encoding="utf-8")
        return ("ingest_external.py", kit / "role.txt", "--id", "ext-x", "--company", "A", "--title", "B",
                "--data", self.data)

    def test_an_external_ingest_names_the_record_and_leaves_it(self):
        args = self.external()
        self.ok(*args)
        record = self.data / "6-system/jobs/ext-x.json"
        for bad in self.BAD:
            with self.subTest(source_files=bad):
                edit_json(record, lambda j: j.update(source_files=bad))
                before = record.read_text(encoding="utf-8")
                self.fails(*args, mention=("ext-x.json", "source_files"))
                self.assertEqual(record.read_text(encoding="utf-8"), before)

    def test_extract_stops_before_it_processes_anything(self):
        record = self.data / "6-system/jobs/9100000001.json"
        ledger = self.data / "6-system/ledger.json"
        for bad in self.BAD:
            with self.subTest(source_files=bad):
                edit_json(record, lambda j: j.update(source_files=bad))
                before = record.read_text(encoding="utf-8"), ledger.read_text(encoding="utf-8")
                self.fails("extract.py", "--data", self.data, mention=("9100000001.json", "source_files"))
                self.assertEqual((record.read_text(encoding="utf-8"), ledger.read_text(encoding="utf-8")), before)

    def test_a_removal_names_the_record_and_removes_nothing(self):
        record = self.data / "6-system/jobs/9100000006.json"
        for bad in self.BAD:
            with self.subTest(source_files=bad):
                edit_json(record, lambda j: j.update(source_files=bad))
                before = record.read_text(encoding="utf-8")
                self.fails("remove_job.py", "9100000006", "--reason", "test", "--data", self.data,
                           mention=("9100000006.json", "source_files"))
                self.assertEqual(record.read_text(encoding="utf-8"), before)
                self.assertNotIn("9100000006", (self.data / "6-system/removed.json").read_text(encoding="utf-8"))

    def test_a_list_of_paths_or_none_at_all_is_read(self):
        from paths import source_files
        self.assertEqual(source_files({}, "x.json"), [])
        self.assertEqual(source_files({"source_files": None}, "x.json"), [])
        self.assertEqual(source_files({"source_files": []}, "x.json"), [])
        self.assertEqual(source_files({"source_files": ["a.pdf", "b.pdf"]}, "x.json"), ["a.pdf", "b.pdf"])
        for f in sorted((self.data / "6-system/jobs").glob("*.json")):
            source_files(read(f), f)
        args = self.external()
        self.ok(*args)
        self.ok(*args)  # a second ingest of the same file keeps one entry
        self.assertEqual(read(self.data / "6-system/jobs/ext-x.json")["source_files"], ["3-applications/extx/role.txt"])


class TextEncoding(Base):
    """#2: a pasted results page, a card file or a job description that isn't UTF-8 (Notepad's "ANSI" or "Unicode",
    a spreadsheet's plain CSV) stops with the file named and how to save it, instead of a traceback."""

    def test_a_results_file_that_is_not_utf8_is_named(self):
        out = self.tmp / "cards.json"
        for ext in (".txt", ".md"):
            for raw in NOT_UTF8:
                with self.subTest(ext=ext, raw=raw[:6]):
                    src = self.tmp / f"results{ext}"
                    src.write_bytes(raw)
                    self.fails("ingest_results.py", src, out, mention=(src.name, "UTF-8"))
                    self.assertFalse(out.exists())

    def test_a_csv_that_is_not_utf8_is_named(self):
        out = self.tmp / "cards.json"
        src = self.tmp / "cards.csv"
        for raw in ("title,company,location\nSenior PM,Café Labs,Remote\n".encode("cp1252"),
                    "title,company,location\nSenior PM,Acme,Remote\n".encode("utf-16"),
                    "title,company,locatión\nSenior PM,Acme,Remote\n".encode("cp1252")):  # in the header row
            with self.subTest(raw=raw[:30]):
                src.write_bytes(raw)
                self.fails("ingest_results.py", src, out, mention=("cards.csv", "UTF-8"))
                self.assertFalse(out.exists())

    def test_a_description_that_is_not_utf8_is_named_and_not_recorded(self):
        kit = self.data / "3-applications/extx"
        kit.mkdir(parents=True)
        for ext in (".txt", ".md"):
            for raw in NOT_UTF8:
                with self.subTest(ext=ext, raw=raw[:6]):
                    src = kit / f"role{ext}"
                    src.write_bytes(raw)
                    self.fails("ingest_external.py", src, "--id", "ext-x", "--company", "A", "--title", "B",
                               "--data", self.data, mention=(src.name, "UTF-8"))
                    self.assertFalse((self.data / "6-system/jobs/ext-x.json").exists())

    def test_utf8_with_and_without_a_byte_order_mark_is_still_read(self):
        out = self.tmp / "cards.json"
        src = self.tmp / "cards.csv"
        for encoding in ("utf-8", "utf-8-sig"):
            src.write_text("title,company,location\nSenior PM,Café Labs,Remote\n", encoding=encoding)
            self.ok("ingest_results.py", src, out)
            cards = read(out)
            self.assertEqual([(c["title"], c["company"]) for c in cards], [("Senior PM", "Café Labs")])
        kit = self.data / "3-applications/extx"
        kit.mkdir(parents=True)
        (kit / "role.txt").write_text("About the role: café tooling.", encoding="utf-8")
        self.ok("ingest_external.py", kit / "role.txt", "--id", "ext-x", "--company", "A", "--title", "B",
                "--data", self.data)
        self.assertIn("café", read(self.data / "6-system/jobs/ext-x.json")["posting_text"])


class TriageReason(Base):
    """#3: a decided listing whose reason, note or status was hand-edited into something that isn't text stops the
    seed with the run file and the listing named, instead of a traceback."""

    def decided(self, d):
        return next(x for x in d["listings"] if x.get("decision") == "dq")

    def test_a_reason_that_is_not_text_is_named(self):
        good = (self.data / RUN).read_text(encoding="utf-8")
        triaged = self.data / "6-system/triaged.json"
        before = triaged.read_text(encoding="utf-8")
        for field in ("reason", "note"):
            for bad in ({"bad": "object"}, ["blocklist"], 5, True):
                with self.subTest(field=field, value=bad):
                    def change(d):
                        x = self.decided(d)
                        x.pop("reason", None)  # 'note' is read only when there is no reason
                        x[field] = bad
                    edit_json(self.data / RUN, change)
                    self.fails("triaged.py", "seed", "--data", self.data, mention=("s1-run-2026-11-09.json", field))
                    self.assertEqual(triaged.read_text(encoding="utf-8"), before)
                    (self.data / RUN).write_text(good, encoding="utf-8")

    def test_a_status_that_is_not_text_is_named(self):
        def change(d):
            x = self.decided(d)
            x.pop("reason", None)
            x["status"] = 5
        edit_json(self.data / RUN, change)
        self.fails("triaged.py", "seed", "--data", self.data, mention=("s1-run-2026-11-09.json", "status"))

    def test_a_listing_with_no_reason_is_still_read(self):
        def change(d):
            x = self.decided(d)
            x["reason"] = None
            x["note"] = None
        edit_json(self.data / RUN, change)
        self.ok("triaged.py", "seed", "--data", self.data)

    def test_the_sample_runs_seed_as_before(self):
        self.ok("triaged.py", "seed", "--data", self.data)


if __name__ == "__main__":
    unittest.main()
