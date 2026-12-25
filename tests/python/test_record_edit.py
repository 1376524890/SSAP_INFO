"""Teacher record editor validation: no database, no server."""
import unittest

from fastapi import HTTPException

import campus.record_edit as record_edit


class Validation(unittest.TestCase):
    def refused(self, *args, **options):
        with self.assertRaises(HTTPException) as caught:
            record_edit.check_key(*args, **options)
        return caught.exception

    def test_valid_and_boundary_values(self):
        record_edit.check_key("grades", "2026-1", "高等数学", "90", {"课程性质": "必修"})
        record_edit.check_key("hardship", "2026-2", "困难认定", "", {})
        self.assertEqual(self.refused("contact", "2026-1", "phone", "138").status_code, 422)
        self.assertEqual(self.refused("grades", "2026-3", "数学", "90").status_code, 422)
        self.assertEqual(self.refused("grades", "26-1", "数学", "90").status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "", "90").status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "x" * (record_edit.MAX_ITEM + 1), "90").status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "数学", "x" * (record_edit.MAX_VALUE + 1)).status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "数学", "90",
                                      {str(i): "v" for i in range(record_edit.MAX_ATTRS + 1)}).status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "数学", "90",
                                      {"": "v"}).status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "数学", "90",
                                      {"k" * (record_edit.MAX_ATTR_KEY + 1): "v"}).status_code, 422)
        self.assertEqual(self.refused("grades", "2026-1", "数学", "90",
                                      {"k": "v" * (record_edit.MAX_ATTR_VALUE + 1)}).status_code, 422)

    def test_every_record_kind_is_editable_but_other_tables_are_not(self):
        for field in ("credits", "courses", "grades", "awards", "discipline", "competitions",
                      "research", "student_work", "practice", "hardship", "funding", "disbursement"):
            self.assertIn(field, record_edit.RECORD_FIELDS)
        for field in ("contact", "activities", "roster"):
            self.assertEqual(self.refused(field, "2026-1", "x", "1").status_code, 422)


if __name__ == "__main__":
    unittest.main()
