import unittest
from io import BytesIO
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import campus.files as campus_files


class UploadLimitsTests(unittest.TestCase):
    def test_file_limit_within_byte_limit_and_one_byte_over_rejected(self):
        # Raised from 20 MiB on 2026-12-17 at the owner's request.
        sample = b"supporting text"
        payload = sample + b" " * (campus_files.MAX_FILE - len(sample))
        self.assertEqual(campus_files.MAX_FILE, 100 * 1024 * 1024)
        self.assertEqual(campus_files.extract("fixture.txt", payload), sample.decode())
        with self.assertRaisesRegex(ValueError, "100 MiB"):
            campus_files.extract("fixture.txt", payload + b" ")

    def test_text_limit_is_what_one_material_may_hold(self):
        # 300,000 characters; a longer text is split by the platform for the information run (campus_intake).
        self.assertEqual(campus_files.MAX_TEXT, 300_000)
        with self.assertRaisesRegex(ValueError, "300,000"):
            campus_files.extract("fixture.txt", b"x" * (campus_files.MAX_TEXT + 1))

    def test_byte_limit_does_not_change_office_expansion_budget(self):
        archive = BytesIO()
        with ZipFile(archive, "w", ZIP_DEFLATED) as zipped:
            zipped.writestr("synthetic.xml", b"x" * 4096)
        # The budget is read at call time, so a small archive stands in for a 512 MiB one.
        with patch.object(campus_files, "MAX_OFFICE", 1024), self.assertRaisesRegex(ValueError, "解压后过大"):
            campus_files.check_office_size(archive)
