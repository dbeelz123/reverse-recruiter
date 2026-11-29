"""Fixes from the review of commit a874e00 (2026-11-29, areas 1 and 3: data integrity, screening and removal): each
test reproduces the reported problem and checks the fixed behavior."""
import json
import unittest
from pathlib import Path
from unittest import mock

from helpers import SampleCase, run

JOB = "6-system/jobs/9100000001.json"
READERS = (("rescreen.py",), ("build_report.py", "--round", "2"))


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


class UnreadableFile(Base):
    """#1: a data file that is there but can't be read (open in another program, mid-sync, no permission, a folder
    at its name) stops with the file named, like a damaged one, instead of a traceback."""

    def test_a_file_that_cannot_be_opened_is_named(self):
        from paths import DataFileError, read_json
        target = self.tmp / "ledger.json"
        target.write_text('{"kept": true}', encoding="utf-8")

        def locked(path, *a, **k):
            raise PermissionError(13, "Permission denied")
        with mock.patch.object(Path, "read_text", locked):
            with self.assertRaises(DataFileError) as e:
                read_json(target, default={})
        self.assertIn("ledger.json", str(e.exception))
        self.assertIn("Permission denied", str(e.exception))
        self.assertEqual(target.read_text(encoding="utf-8"), '{"kept": true}')

    def test_a_folder_at_the_files_name_is_named(self):
        from paths import DataFileError, read_json
        target = self.tmp / "ledger.json"
        target.mkdir()
        with self.assertRaises(DataFileError) as e:
            read_json(target, default={})
        self.assertIn("ledger.json", str(e.exception))

    def test_a_removal_stops_before_changing_anything(self):
        """The reported case end to end."""
        ledger = self.data / "6-system/ledger.json"
        ledger.unlink()
        ledger.mkdir()
        record = self.data / "6-system/jobs/9100000006.json"
        before = record.read_text(encoding="utf-8")
        self.fails("remove_job.py", "9100000006", "--reason", "test", "--data", self.data, mention=("ledger.json",))
        self.assertEqual(record.read_text(encoding="utf-8"), before)

    def test_a_missing_file_and_a_damaged_file_read_as_before(self):
        from paths import DataFileError, read_json
        self.assertEqual(read_json(self.tmp / "none.json", default=[]), [])
        with self.assertRaises(DataFileError) as e:
            read_json(self.tmp / "none.json")
        self.assertIn("Missing data file", str(e.exception))
        (self.tmp / "bad.json").write_text("{", encoding="utf-8")
        with self.assertRaises(DataFileError) as e:
            read_json(self.tmp / "bad.json")
        self.assertIn("Damaged data file", str(e.exception))


class JobRecordText(Base):
    """#2: a job record whose title, company or location was hand-edited into something that isn't text stops the
    re-screen and the report with the file and the field named, instead of a traceback part way through."""

    def test_a_field_that_is_not_text_is_named(self):
        good = (self.data / JOB).read_text(encoding="utf-8")
        for field in ("title", "company", "location"):
            for bad in (123, 4.5, True, ["Product Manager"], {"name": "Acme"}):
                with self.subTest(field=field, value=bad):
                    edit_json(self.data / JOB, lambda j: j.update({field: bad}))
                    for args in READERS:
                        self.fails(*args, "--data", self.data, mention=("9100000001.json", f"'{field}'"))
                    (self.data / JOB).write_text(good, encoding="utf-8")

    def test_the_rescreen_stops_before_it_prints_any_job(self):
        edit_json(self.data / JOB, lambda j: j.update(title=123))
        out = self.fails("rescreen.py", "--data", self.data)
        self.assertNotIn("Re-screen against", out)

    def test_an_empty_or_missing_field_is_still_read(self):
        """Deliberate: a null or absent title, company or location reads as empty, as it always has."""
        from paths import read_job
        for change in (lambda j: j.update(title=None, company=None, location=None),
                       lambda j: [j.pop(k, None) for k in ("title", "company", "location")]):
            edit_json(self.data / JOB, change)
            self.assertEqual(read_job(self.data / JOB)["job_id"], "9100000001")
            code, out = run("rescreen.py", "--data", self.data)
            self.assertNotIn("Traceback", out)

    def test_a_job_with_no_review_and_no_title_is_still_listed(self):
        """The 'NOT REVIEWED' line read the title and company as keys that must be there."""
        def strip(j):
            for k in ("title", "company", "review"):
                j.pop(k, None)
        edit_json(self.data / JOB, strip)
        for rf in (self.data / "6-system/reviews").glob("round-*.json"):
            edit_json(rf, lambda d: d["jobs"].pop("9100000001", None))
        code, out = run("rescreen.py", "--data", self.data)
        self.assertNotIn("Traceback", out)
        self.assertIn("NOT REVIEWED", out)
        self.assertIn("9100000001", out)

    def test_the_sample_records_pass(self):
        from paths import read_job
        for f in sorted((self.data / "6-system/jobs").glob("*.json")):
            read_job(f)
        self.ok("rescreen.py", "--data", self.data)


if __name__ == "__main__":
    unittest.main()
