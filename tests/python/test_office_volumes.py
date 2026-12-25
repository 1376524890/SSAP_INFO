"""Three things the OA crawl got wrong on 2026-12-20/22, and what now happens instead.

A kicked school session answered every attachment with a page, and the platform filed 235 broken
files; seven real .doc files were refused by antiword; a whole-semester timetable was refused for
its length. These are the download check, the fallback reader and the filing in volumes.
"""
import os
import shutil
import subprocess
import unittest
from io import BytesIO

from openpyxl import Workbook

import campus.files as campus_files
import campus.oa as campus_oa


def workbook(rows, columns=3):
    book = Workbook()
    sheet = book.active
    sheet.append(["课程号", "课程名", "上课时间地点"] + [f"列{index}" for index in range(4, columns + 1)])
    for number in range(rows):
        sheet.append([f"CS{number:05d}", f"课程{number}", f"周一第 {number % 10 + 1} 节 沙河校区 教学楼{number % 7}-{number % 40:02d}"]
                     + [f"值{number}-{column}" for column in range(4, columns + 1)])
    data = BytesIO()
    book.save(data)
    return data.getvalue()


class TheSchoolsAnswerIsNotTheFile(unittest.TestCase):
    def test_a_binary_name_needs_binary_bytes(self):
        self.assertTrue(campus_oa.file_like("附件1.docx", b"PK\x03\x04" + b"0" * 40))
        self.assertTrue(campus_oa.file_like("通知.pdf", b"%PDF-1.7\n%"))
        self.assertTrue(campus_oa.file_like("名单.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 40))
        for name, body in (("通知.docx", b""), ("通知.docx", "<html><body>被迫下线</body></html>".encode()),
                           ("通知.doc", b'{"error":"file not found"}'), ("通知.pdf", b"\n")):
            self.assertFalse(campus_oa.file_like(name, body), name)

    def test_anything_else_only_has_to_be_there(self):
        self.assertTrue(campus_oa.file_like("说明.txt", "请见附件".encode()))
        self.assertTrue(campus_oa.file_like("", b"whatever"))
        self.assertFalse(campus_oa.file_like("说明.txt", b""))

    def test_the_download_address_carries_the_name_the_check_reads(self):
        from urllib.parse import parse_qs, urlsplit
        url = ("https://oa.cufe.edu.cn/seeyon/fileDownload.do?method=download&fileId=1&v=abc"
               "&filename=%E9%99%84%E4%BB%B61.docx")
        self.assertEqual(parse_qs(urlsplit(url).query)["filename"][0], "附件1.docx")


class ALongWorkbookIsFiledInVolumes(unittest.TestCase):
    def test_volumes_split_at_the_budget_and_repeat_the_heading(self):
        text = campus_files.extract("课表.xlsx", workbook(400), volumes=3000)
        self.assertIsInstance(text, list)
        self.assertGreater(len(text), 1)
        heading = text[0].splitlines()[:2]
        self.assertEqual(heading[0], "工作表：Sheet")
        self.assertIn("课程号 | 课程名", heading[1])
        for number, part in enumerate(text, 1):
            self.assertLessEqual(len(part), 3000 + len("\n".join(heading)) + 1)
            if number > 1:
                self.assertTrue(part.startswith("\n".join(heading)), "every volume opens with the header row")
        self.assertEqual(sum(part.count("CS") for part in text), 400, "every row exactly once")
        self.assertLess(text[0].find("CS00000"), text[-1].find("CS00399"))

    def test_without_a_budget_the_same_text_is_refused_as_before(self):
        # A whole-semester timetable: 9,000 rows are over 300,000 characters.
        book = workbook(9000)
        whole = campus_files.extract("课表.xlsx", book, volumes=10**7)
        self.assertEqual(len(whole), 1)
        self.assertGreater(len(whole[0]), campus_files.MAX_TEXT)
        with self.assertRaises(ValueError) as refused:
            campus_files.extract("课表.xlsx", book)
        self.assertIn("请先分档", str(refused.exception))
        volumes = campus_files.extract("课表.xlsx", book, volumes=campus_files.MAX_TEXT - 6000)
        self.assertGreater(len(volumes), 1)
        self.assertTrue(all(len(part) <= campus_files.MAX_TEXT - 6000 + 4000 for part in volumes))

    def test_a_short_file_is_one_volume(self):
        text = campus_files.extract("课表.xlsx", workbook(5), volumes=3000)
        self.assertEqual(len(text), 1)
        self.assertIn("CS00004", text[0])

    def test_one_row_longer_than_the_budget_is_still_refused(self):
        book = Workbook()
        book.active.append(["课程号", "课程名", "备注"])
        book.active.append(["CS1", "课", "长" * 5000])
        data = BytesIO()
        book.save(data)
        with self.assertRaises(ValueError) as refused:
            campus_files.extract("课表.xlsx", data.getvalue(), volumes=3000)
        self.assertIn("一行超过分档上限", str(refused.exception))


class SimilarityOfAVolumeIsNotRecomputedPerCandidate(unittest.TestCase):
    def test_a_known_shingle_set_gives_the_same_score_without_rebuilding_it(self):
        import campus.version_governance as governance
        timetable = " | ".join(f"CS{number:05d} | 课程{number} | 周一第{number % 9 + 1}节 沙河校区 教学楼{number % 7}-{number % 40:02d}"
                              for number in range(4000)) * 3          # ~290k characters, like a filed volume
        other = "课程00001 | 周一第2节 沙河校区 教学楼1-01 | 任课教师 张老师"
        direct = governance.similarity(timetable, other)
        known = governance.shingles(timetable)
        self.assertEqual(governilarity := governance.similarity(timetable, other, known=known), direct)
        self.assertGreater(direct, 0)
        # The set is the caller's: a different set gives the score of that set, nothing is rebuilt.
        self.assertEqual(governance.similarity(timetable, other, known=set()), 0.0)
        self.assertEqual(governance.similarity("短文本", "短文"), round(__import__("difflib").SequenceMatcher(None, "短文本", "短文").ratio(), 6))


@unittest.skipUnless(shutil.which("soffice"), "LibreOffice is not in this image")
class LibreOfficeReadsWhatAntiwordCannot(unittest.TestCase):
    def test_a_document_converts_to_text(self):
        book = Workbook()
        book.active.append(["课程", "教师"])
        book.active.append(["高等数学", "张老师"])
        data = BytesIO()
        book.save(data)
        # The conversion machinery itself: an .xls LibreOffice writes is read back as .xlsx.
        converted = campus_files.libreoffice(campus_files.libreoffice(data.getvalue(), ".xlsx", "xls"), ".xls", "xlsx")
        self.assertTrue(converted.startswith(b"PK\x03\x04"))
        text = campus_files.extract("converted.xlsx", converted)
        self.assertIn("高等数学", text)
        self.assertIn("张老师", text)


if __name__ == "__main__":
    unittest.main()
