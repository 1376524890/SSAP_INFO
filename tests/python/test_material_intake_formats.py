"""Verify the files shipped in the platform image without including student data."""
from datetime import date
from io import BytesIO
from pathlib import Path
import unittest
from zipfile import ZipFile, ZIP_DEFLATED

import campus.archives as campus_archives
import campus.freshness as campus_freshness


class MaterialIntakeTests(unittest.TestCase):
    def test_zip_preserves_document(self):
        path = Path(__file__).resolve().parents[2] / "dify/apps/table-schema.app.yaml"
        data = (path.parents[2] / "requirements.txt").read_bytes()
        bundle = BytesIO()
        with ZipFile(bundle, "w", ZIP_DEFLATED) as pack:
            pack.writestr("部署/requirements.txt", data)
            pack.writestr(path.name, path.read_bytes())
        files, skipped = campus_archives.unpack("工作流.zip", bundle.getvalue())
        self.assertEqual(files, [("部署 · requirements.txt", data)])
        self.assertEqual(skipped, [path.name])

    def test_web_dates(self):
        title = "中央财经大学2025年专题学术讲座商学院卓越学术讲坛第十期"
        today = date(2026, 12, 16)
        self.assertFalse(campus_freshness.historical(title, None, today))
        self.assertFalse(campus_freshness.historical(title, "2025-12-16", today))
        self.assertFalse(campus_freshness.historical("考试安排", "2016-12-17", today))
        self.assertFalse(campus_freshness.historical("考试安排", "2016-12-16", today))
        self.assertTrue(campus_freshness.historical("考试安排", "2016-12-15", today))
        self.assertFalse(campus_freshness.historical("本科生考试考场规则", "2016-12-16", today))
