import unittest
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import campus_files


class UploadLimitsTests(unittest.TestCase):
    def test_twenty_mib_within_byte_limit_and_one_byte_over_rejected(self):
        sample = b"supporting text"
        payload = sample + b" " * (campus_files.MAX_FILE - len(sample))
        self.assertEqual(campus_files.MAX_FILE, 20 * 1024 * 1024)
        self.assertEqual(campus_files.extract("fixture.txt", payload), sample.decode())
        with self.assertRaisesRegex(ValueError, "20 MiB"):
            campus_files.extract("fixture.txt", payload + b" ")

    def test_byte_limit_does_not_change_extraction_budget(self):
        with self.assertRaisesRegex(ValueError, "50,000"):
            campus_files.extract("fixture.txt", b"x" * (campus_files.MAX_TEXT + 1))

    def test_byte_limit_does_not_change_office_expansion_budget(self):
        archive = BytesIO()
        with ZipFile(archive, "w", ZIP_DEFLATED) as zipped:
            zipped.writestr("synthetic.xml", b"x" * (32 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "解压后过大"):
            campus_files.check_office_size(archive)
