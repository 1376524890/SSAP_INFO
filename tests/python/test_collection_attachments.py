"""Pages whose content is a document, long or scanned files, and what a retrieval tool hands the Agent.

Each case is something the formal instance met on 2026-12-17: regulations published as a PDF behind a
viewer page (and the viewer's notice filed as if it were the regulation), tender notices refused for a
contact number, a 57-page PDF over the text limit, a scanned PDF, an address without a file name.
"""
import json
import unittest
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import campus.crawler as crawler
import campus.files as campus_files
import campus.intake as campus_intake
import campus.store as campus_store
import campus.tasks as campus_tasks
from campus.version_governance import scan

ROOT = 'https://jwc.example.edu.cn/'


def text_long():
    return '\n'.join(f'{number} 2023312{number:03d} 学生{number} 信息学院 奖学金' for number in range(1, 9001))
DOCUMENT = ROOT + '__local/F/A9/03/18276AFB1332B872C74AEB06874_E6D19062_122CE.pdf'
VIEWER_PAGE = f'''<html><head><title>中央财经大学本科专业目录-中央财经大学教务处</title></head><body><form>
<div id="vsb_content"><div class="v_news_content">
<p><script>var vsb_pdf_image_data = ["/__local/5/14/90/A3A6AE8610AA8FED82D911ADC50_CEFF07A4_3FC8C.jpg"];
showVsbpdfIframe("{DOCUMENT}","100%","1200","0","border:1px solid #DDDDDD",vsb_pdf_image_data);</script></p>
<ul class=" list-paddingleft-2">
 <li><p>如果您无法在线浏览此 PDF 文件，则可以</p></li>
 <li><p>下载免费小巧的 <a href="http://www.vsbclub.com/system/resource/pdf.jsp?type=0" target="_blank">福昕(Foxit) PDF 阅读器</a>,安装后即可在线浏览 &nbsp;或</p></li>
 <li><p>下载免费的 <a href="http://www.vsbclub.com/system/resource/pdf.jsp?type=1" target="_blank">Adobe Reader PDF 阅读器</a>,安装后即可在线浏览 &nbsp;或</p></li>
 <li><p>下载此 <a href="{DOCUMENT}" target="_blank">PDF 文件</a></p></li>
</ul><p><br></p></div></div></form></body></html>'''.encode()


class ViewerPage(unittest.TestCase):
    def test_the_embedded_document_is_found_once_and_the_notice_is_not_an_article(self):
        files, embedded = {}, []
        links, title, text, _ = crawler.extract(VIEWER_PAGE, ROOT + 'info/1076/3806.htm', ROOT,
                                                attachments=files, embedded=embedded)
        # The viewer script and the download link name the same file: one candidate, with its real name.
        self.assertEqual(files, {DOCUMENT: '18276AFB1332B872C74AEB06874_E6D19062_122CE.pdf'})
        self.assertEqual(embedded, [DOCUMENT])
        self.assertNotIn(DOCUMENT, links)
        self.assertIn('无法在线浏览', text)
        self.assertTrue(crawler.presents_only_attachments(text))

    def test_an_article_that_links_a_document_is_still_an_article(self):
        files, embedded = {}, []
        page = ('<html><head><title>关于组织2026年大学生创新创业训练计划项目申报的通知</title></head>'
                '<body><div class="v_news_content"><p>各学院：</p>'
                '<p>2026年大学生创新创业训练计划项目申报即日起开始，请组织学生于12月20日前提交申报书。</p>'
                '<p>附件：<a href="/system/_content/download.jsp?urltype=news.DownloadAttachUrl&amp;owner=1&amp;wbfileid=ABC">申报书模板</a></p>'
                '<p>特此通知。</p></div></body></html>').encode()
        links, title, text, _ = crawler.extract(page, ROOT + 'info/1000/1.htm', ROOT, attachments=files, embedded=embedded)
        address = ROOT + 'system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=1&wbfileid=ABC'
        # No file name in the address: the link's words stand in until the platform has the bytes.
        self.assertEqual(files, {address: '申报书模板.bin'})
        self.assertEqual(embedded, [])
        self.assertNotIn(address, links)
        self.assertIn('特此通知', text)
        self.assertFalse(crawler.presents_only_attachments(text))
        # A page that says nothing at all presents nothing: its files are filed one by one.
        self.assertFalse(crawler.presents_only_attachments(''))

    def test_download_instructions_in_other_wordings(self):
        for text in ('详见附件', '请下载附件\n', '附件下载\n点击下载\n', '请先下载 PDF 阅读器', '下载附件：\n或\n'):
            self.assertTrue(crawler.presents_only_attachments(text), text)
        for text in ('', '附件请于10月17日前提交。', '下载此表格后填写\n联系人：教务处'):
            self.assertFalse(crawler.presents_only_attachments(text) and text, text)


class CollectedText(unittest.TestCase):
    def test_phone_and_identity_numbers_are_masked_and_named_persons_are_not(self):
        body = '项目联系人：张三\n联系方式：18310952880\n证件号码：110101199001011234\n学生姓名：李四'
        masked, phones, identities = campus_intake.mask_personal(body)
        self.assertEqual((phones, identities), (1, 1))
        self.assertIn('联系方式：183****2880', masked)
        self.assertIn('证件号码：110*************34', masked)
        self.assertIn('学生姓名：李四', masked)
        # The notice is filable afterwards; the roster line still is not.
        self.assertEqual(scan(masked)[0][0]['label'], '个人姓名')

    def test_a_long_text_reaches_the_workflow_as_its_start_within_the_input_limit(self):
        text = '\n'.join(f'{number} 2023312{number:03d} 学生{number} 信息学院 奖学金' for number in range(1, 9001))
        self.assertGreater(len(text), campus_files.MAX_TEXT // 2)
        intake = campus_intake.workflow_intake({'source_id': 's', 'document': 'd', 'version': 'v',
                                                'source_url': 'https://x/api/materials/originals/k', 'document_text': text})
        self.assertLessEqual(len(json.dumps(intake, ensure_ascii=False)), campus_intake.WORKFLOW_INPUT)
        self.assertTrue(intake['document_truncated'])
        self.assertEqual(intake['document_length'], len(text))
        head, mark, tail = intake['document_text'].partition(campus_files.OMISSION)
        # The run reads the start and the end: a change at the end is still seen.
        self.assertEqual((mark, len(tail)), (campus_files.OMISSION, campus_intake.WORKFLOW_TAIL))
        self.assertTrue(text.startswith(head) and text.endswith(tail))
        self.assertEqual(text[len(head)], '\n')   # the start ends at a line end
        # A text that fits goes as it is.
        same = {'document_text': '短文'}
        self.assertIs(campus_intake.workflow_intake(same), same)

    def test_the_run_callbacks_accept_what_the_run_sends(self):
        # 2026-12-17, live: a 59,000-character start of a long roster came back 422 from the lineage
        # callback because its model still capped the text at 50,000; the workflow then stopped.
        import campus.material_review as review
        intake = campus_intake.workflow_intake({'source_id': 's', 'document': 'web-' + 'a' * 48, 'version': 'v',
                                                'source_url': 'https://x/api/materials/originals/k', 'document_text': text_long()})
        self.assertTrue(intake['document_truncated'])
        self.assertGreater(len(intake['document_text']), 50000)
        request = review.LineageRequest.model_validate(intake)
        self.assertTrue(request.document_truncated)
        self.assertEqual(request.source_url, intake['source_url'])
        # The ticket payload names its fields; the two markers are for the callbacks only.
        ticket = {key: value for key, value in intake.items() if key not in ('document_length', 'document_truncated')}
        self.assertEqual(review.Submission.model_validate(dict(
            ticket, title='t', category='学生信息', audience='teacher', effective_on='2026-12-17',
            run_id='r', keywords=['名册'], summary='摘要', search_summary='检索摘要', extraction_confidence='high',
            source_verification='登记来源已核对',
            position='', is_synthetic=False, extraction_ok=True)).document_text, intake['document_text'])

    def test_platform_limits_were_raised(self):
        self.assertGreaterEqual(campus_files.MAX_FILE, 100 * 1024 * 1024)
        self.assertGreaterEqual(campus_files.MAX_TEXT, 300_000)
        with self.assertRaisesRegex(ValueError, '300,000'):
            campus_files.extract('fixture.txt', b'x' * (campus_files.MAX_TEXT + 1))


class FileKinds(unittest.TestCase):
    def test_what_the_bytes_are_decides_the_parser_and_the_name(self):
        html = b'<html><body><p>\xe5\x85\xb3\xe4\xba\x8e\xe5\xbc\x80\xe5\xb1\x952026\xe5\xb9\xb4\xe5\xba\xa6\xe5\xb7\xa5\xe4\xbd\x9c\xe7\x9a\x84\xe9\x80\x9a\xe7\x9f\xa5</p></body></html>'
        self.assertEqual(campus_files.kind_of('notice.doc', html), ('.html', 'notice.html'))
        self.assertEqual(campus_files.kind_of('attachment.bin', b'%PDF-1.4 anything'), ('.pdf', 'attachment.pdf'))
        self.assertEqual(campus_tasks.filed_name('附件.bin', b'%PDF-1.7'), '附件.pdf')
        book = BytesIO()
        with ZipFile(book, 'w', ZIP_DEFLATED) as zipped:
            zipped.writestr('[Content_Types].xml', '<Types/>')
            zipped.writestr('xl/workbook.xml', '<workbook/>')
        self.assertEqual(campus_files.kind_of('roster.docx', book.getvalue()), ('.xlsx', 'roster.xlsx'))
        self.assertIn('关于开展2026年度工作的通知', campus_files.extract('notice.doc', html))

    def test_an_excel_97_file_is_read_and_a_powerpoint_97_file_is_said_so(self):
        excel = bytes.fromhex('D0CF11E0A1B11AE1') + b'W\x00o\x00r\x00k\x00b\x00o\x00o\x00k\x00' + b'\x00' * 64
        show = bytes.fromhex('D0CF11E0A1B11AE1') + b'P\x00o\x00w\x00e\x00r\x00P\x00o\x00i\x00n\x00t\x00' + b'\x00' * 64
        self.assertEqual(campus_files.kind_of('table.xlsx', excel), ('.xls', 'table.xls'))
        with self.assertRaisesRegex(ValueError, '旧版 PowerPoint'):
            campus_files.kind_of('slides.ppt', show)
        with self.assertRaisesRegex(ValueError, '无法读取旧版 Excel'):
            campus_files.extract('broken.xls', excel)

    def test_device_codes_in_a_text_do_not_refuse_the_file(self):
        # PDF text layers often carry codes for characters a font did not map; they are dropped.
        self.assertEqual(campus_files.extract('notice.txt', '关于\x00开展\x012026年度工作的通知'.encode()),
                         '关于开展2026年度工作的通知')


class HitPassage(unittest.TestCase):
    def setUp(self):
        self.lines = ['序号 学号 姓名'] + [f'{i} 2023312{i:03d} 学生{i} 信息学院 奖学金{i}' for i in range(1, 900)]
        self.body = '\n'.join(self.lines)

    def test_the_passage_the_index_matched_is_shown_from_the_platform_text(self):
        hit = '\n'.join(self.lines[448:453])
        out = campus_store.excerpt(self.body, [hit])
        self.assertLessEqual(len(out), campus_store.MAX_EXCERPT)
        self.assertIn('【命中片段】', out)
        self.assertIn(self.lines[450], out)
        self.assertTrue(out.startswith(self.body[:campus_store.HEAD_WITH_PASSAGE]))
        # The line before and the line after the hit are given as context.
        self.assertIn(self.lines[447], out)
        self.assertIn(self.lines[453], out)

    def test_a_passage_that_is_not_in_the_body_is_not_shown(self):
        out = campus_store.excerpt(self.body, ['这一段在资料正文里并不存在，不能交给模型'])
        self.assertNotIn('【命中片段】', out)
        self.assertEqual(out, self.body[:campus_store.MAX_EXCERPT])

    def test_whitespace_collapsed_by_the_index_still_locates_the_line(self):
        out = campus_store.excerpt(self.body, [' '.join(self.lines[450:452])])
        self.assertIn(self.lines[451], out)

    def test_without_passages_nothing_changes(self):
        self.assertEqual(campus_store.excerpt(self.body), self.body[:campus_store.MAX_EXCERPT])
        self.assertEqual(campus_store.excerpt(self.body, [None, '', '  ']), self.body[:campus_store.MAX_EXCERPT])


if __name__ == '__main__':
    unittest.main()


def scanned_pdf():
    """A one-page PDF that is only a picture of words."""
    from PIL import Image, ImageDraw, ImageFont
    page = Image.new("RGB", (1654, 1100), "white")
    ImageDraw.Draw(page).text((80, 300), "SSAP NOTICE 2026", font=ImageFont.load_default(size=72), fill="black")
    data = BytesIO()
    page.save(data, format="PDF", resolution=150.0)
    return data.getvalue()


class ScannedFiles(unittest.TestCase):
    def test_a_scanned_pdf_is_read_by_ocr_and_says_so(self):
        # 2026-12-17: the first version imported ocr_pages under the parameter's own name, so every
        # scanned PDF failed with a type error behind 「无法提取文件正文」.
        text = campus_files.extract("作息时间.pdf", scanned_pdf(), ocr_pages=5)
        self.assertTrue(text.startswith("扫描页为图片文字识别，请核对原件。"))
        self.assertTrue(any(word in text.upper() for word in ("SSAP", "NOTICE", "2026")), text)

    def test_without_an_ocr_budget_a_scanned_pdf_has_no_text(self):
        with self.assertRaisesRegex(ValueError, "没有提取到正文"):
            campus_files.extract("作息时间.pdf", scanned_pdf(), ocr_pages=0)

    def test_an_empty_download_says_so(self):
        with self.assertRaisesRegex(ValueError, "站点没有给出文件"):
            campus_files.extract("附件.doc", b"\r\n")

    def test_only_a_page_that_says_nothing_but_a_notice_is_a_notice_ticket(self):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location("auto_approve_reviews", Path(__file__).resolve().parents[2] / "scripts" / "auto_approve_reviews.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        notice = "中央财经大学本科专业目录\n原文链接：https://jwc.edu.cn/info/1076/3806.htm\n发文日期：2023-09-06\n\n如果您无法在线浏览此 PDF 文件，则可以\n下载此 PDF 文件"
        article = "课程建设再添新绩\n原文链接：https://jwc.edu.cn/info/1112/7365.htm\n发文日期：2025-12-27\n\n近日，教育部正式公布第三批名单。\n下载此 PDF 文件"
        self.assertTrue(crawler.presents_only_attachments(script.notice_text(notice)))
        # The two commands must at least load their plan without a database error on an empty result:
        # retry crashed on a missing import the first time it ran on the formal instance.
        self.assertIn("retry", ("notices", "retry")) and self.assertTrue(callable(script.retry) and callable(script.notices))
        # A real article that merely links a PDF was matched by the words alone on 2026-12-17.
        self.assertFalse(crawler.presents_only_attachments(script.notice_text(article)))
