"""A JSON file saved with a byte-order mark (Notepad's "UTF-8 with BOM", Windows PowerShell's Set-Content) is read
like any other. Before, a data file with one was reported as "Damaged data file ... restore it from a backup",
though it is valid JSON with three extra bytes at the front; the text files the engine reads already allowed one.
Found 2026-11-29, when a reviewer's own reproduction step wrote a review file that way."""
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from helpers import SampleCase, run

import prep_pdf
from test_prep_pdf import make_kit

BOM = b"\xef\xbb\xbf"
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def add_bom(path):
    raw = Path(path).read_bytes()
    assert not raw.startswith(BOM)
    Path(path).write_bytes(BOM + raw)


class DataFiles(SampleCase):
    def test_a_data_file_with_a_mark_is_read(self):
        from paths import read_json
        for rel in ("5-criteria/spec.json", "6-system/reviews/round-02.json", "6-system/jobs/9100000001.json",
                    "6-system/ledger.json", "6-system/removed.json"):
            with self.subTest(file=rel):
                plain = read_json(self.data / rel)
                add_bom(self.data / rel)
                self.assertEqual(read_json(self.data / rel), plain)

    def test_the_commands_run_on_files_with_a_mark(self):
        """The case that was reported: a review file written with a mark stopped the precision report."""
        before = [self.ok(*args, "--data", self.data) for args in
                  (("rescreen.py",), ("precision.py", "--round", "2"), ("metrics.py",))]
        for f in sorted(self.data.rglob("*.json")):
            add_bom(f)
        after = [self.ok(*args, "--data", self.data) for args in
                 (("rescreen.py",), ("precision.py", "--round", "2"), ("metrics.py",))]
        self.assertEqual(after, before)
        self.ok("build_report.py", "--round", "2", "--data", self.data)

    def test_the_mark_is_gone_once_the_engine_writes_the_file(self):
        from paths import read_json, write_json
        target = self.data / "6-system/ledger.json"
        add_bom(target)
        write_json(target, read_json(target))
        self.assertFalse(target.read_bytes().startswith(BOM))
        record = self.data / "6-system/jobs/9100000001.json"
        add_bom(record)
        self.ok("build_report.py", "--round", "2", "--data", self.data)  # copies the review into the record
        self.assertFalse(record.read_bytes().startswith(BOM))

    def test_a_damaged_file_is_still_named(self):
        from paths import DataFileError, read_json
        bad = self.tmp / "bad.json"
        for raw in (BOM + b"{", BOM, b"", BOM + BOM + b"{}", "{}".encode("utf-16")):
            with self.subTest(raw=raw):
                bad.write_bytes(raw)
                with self.assertRaises(DataFileError) as e:
                    read_json(bad)
                self.assertIn("bad.json", str(e.exception))


class OtherJsonFiles(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_a_prep_manifest_with_a_mark_is_read(self):
        make_kit(self.tmp)
        kit = self.tmp / "kit"
        plain = prep_pdf.load_manifest(kit)
        add_bom(kit / "prep-pdf.json")
        self.assertEqual(prep_pdf.load_manifest(kit), plain)

    def test_a_resume_edits_file_with_a_mark_is_read(self):
        doc = (f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>'
               f'<w:p><w:r><w:t>Led Acme migrations</w:t></w:r></w:p></w:body></w:document>')
        src, dst, edits = self.tmp / "resume.docx", self.tmp / "out.docx", self.tmp / "edits.json"
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("word/document.xml", doc)
        edits.write_text(json.dumps([["Led", "", "Led", "Ran", "*"]]), encoding="utf-8-sig")
        code, out = run("tailor_resume.py", src, dst, edits)
        self.assertEqual(code, 0, out)
        self.assertIn("<w:ins ", zipfile.ZipFile(dst).read("word/document.xml").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
