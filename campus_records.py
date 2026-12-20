"""Student record intake: a workbook or a document that states facts about named students.

The flow is one for every kind of record. 识别资料类型 → 提取字段和原文证据 → 按学号关联学生 → 对比已有记录
→ 审核后写入. A spreadsheet is read by the program, with merged cells filled in; a document is read
from its text, one line per row, after a header that names the columns. Every row keeps the text it
came from as evidence. A row that matches no student, says too little, or is older than what is on
record is listed apart and never blocks the rest.

Nothing here writes a student's record by itself. Staging writes a change list
(``campus_record_imports`` / ``campus_records_rows``) through ``ssap_stage_records``; applying it goes
through ``ssap_apply_records``, once for an administrator who confirmed the list and once for the
unattended run, which may only apply what its rules allow (a new record, a repeated piece of
evidence, an update that is not older than what is there, and no restricted field).

Records are keyed by student and by kind; the three restricted business kinds (困难认定, 资助申请与
审核, 实际发放) are granted to teachers field by field and are never applied unattended. Contact
details keep their source and date, so an older sheet never replaces a newer one and a student's own
confirmation stands. Facts and judgements are stored apart: notes stay on the import's rows.
"""
import asyncio
import csv
import json
import logging
import os
import re
import unicodedata
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from io import BytesIO, StringIO
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, UploadFile
from psycopg import OperationalError
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import campus_admin
import campus_growth_links
import campus_dify
import campus_files
import campus_indexing
import campus_unplaced
import campus_operations as operations
import campus_profiles
import campus_store
from campus_files import MAX_FILE
from campus_store import today

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/record-intake")

KINDS = campus_profiles.ALL_KINDS
RESTRICTED = campus_profiles.RESTRICTED
STATES = {"new": "新增", "same": "已有相同记录，补充证据", "update": "更新已有记录", "stale": "旧表，不覆盖已有记录",
          "conflict": "同日资料与已有记录不一致", "unmatched": "学号未匹配", "invalid": "内容无法识别",
          "applied": "已写入档案", "skipped": "已跳过"}
# An unattended list is applied the moment it is made. A row that matches no student of the college is
# skipped there and then, not left for a person: the list is usually the whole school's and only the
# college's students have accounts (2026-12-19, the owner). A name that does point at a student of the
# college still waits.
SKIPPED = {"unmatched": "已跳过 · 不在本院名册", "invalid": "已跳过 · 内容无法识别"}
MAX_ROWS = 50000
MAX_SHEETS = 20      # change lists made from one workbook
MAX_AGENT_ASKS = 5   # sheets of one workbook the information Agent is asked about
CHANNELS = {"phone": ("手机号", "手机", "联系电话", "电话", "联系方式", "移动电话", "学生电话"),
            "email": ("邮箱", "电子邮箱", "电子邮件", "email"), "qq": ("qq", "qq号", "qq号码")}
LOGIN = ("学号", "学生学号", "学生编号", "学籍号")
# A project list names the student by their part in the project, and often puts the name before the number.
LOGIN_ROLE = ("负责人学号", "项目负责人学号", "主持人学号", "组长学号", "队长学号")
NAME = ("姓名", "学生姓名", "名字")
NAME_ROLE = ("主持人", "负责人", "项目负责人", "组长", "队长")
TERM = ("学年", "学期", "获奖学年", "获奖年度", "认定学年", "认定年度", "评定年度", "年度", "起止时间")
NOISE = ("", "无", "-", "—", "/", "否", "不填写", "0")
# Columns that say where a student belongs; a row without 学号 is matched inside them.
SCOPE_COLUMNS = {"学院": ("学院", "院系", "所属学院", "单位", "所在学院", "负责人所在学院"), "专业": ("专业", "专业名称"), "班级": ("班级", "行政班", "教学班"),
                 "年级": ("年级",)}
DATE_WORD = re.compile(r"日期|时间|年月|年月日")

HEADER_WORDS = {    "awards": {"by": ("获奖名称", "奖项名称", "获奖等级", "奖项"), "item": (("获奖名称", "奖项名称", "获奖项目"), ""),
               "value": (("奖学金等级", "获奖等级", "等级"), "获奖", False)},
    "grades": {"by": ("成绩", "分数"), "item": (("课程", "科目"), ""), "value": (("成绩", "分数"), "", True)},
    "credits": {"by": ("学分",), "item": (("课程", "科目"), ""), "value": (("学分",), "", True)},
    "hardship": {"by": ("困难等级", "认定等级"), "item": (("认定项目",), "困难认定"),
                 "value": (("困难等级", "认定等级", "认定层次"), "", True)},
    "disbursement": {"by": ("实发金额", "发放金额", "到账"), "item": (("发放项目", "项目名称", "资助项目"), "发放"),
                     "value": (("实发金额", "发放金额", "到账金额", "金额"), "", True)},
    "funding": {"by": ("资助项目", "助学金", "审核结果"), "item": (("项目名称", "资助项目", "助学金名称", "项目"), "资助"),
                "value": (("审核结果", "审核状态", "申请状态"), "申请", False)},
    "competitions": {"by": ("竞赛名称", "比赛名称", "赛事"), "item": (("竞赛名称", "比赛名称", "赛事名称"), ""),
                     "value": (("获奖等级", "奖项", "名次"), "参赛", False)},
    "discipline": {"by": ("处分",), "item": (("处分名称", "处分类型", "处分种类"), "处分"),
                   "value": (("处分等级", "处分级别"), "处分", False)},
    "practice": {"by": ("实习单位", "实践项目"), "item": (("实习单位", "实践项目", "活动名称", "项目名称"), ""),
                 "value": (("岗位", "职务"), "参加", False)},
}
BY = {"funding": ("审核", "申请", "资助", "助学金", "贷款", "补助"), "disbursement": ("发放", "实发", "到账", "打款"),
       "research": ("成果", "论文", "专利", "课题", "期刊", "科研", "项目级别", "项目类别", "项目类型", "立项", "结项", "定级", "依托单位"),
       "competitions": ("竞赛", "比赛", "赛事"),
       "awards": ("奖", "荣誉", "表彰"), "practice": ("实习", "实践", "志愿"), "student_work": ("职务", "任职", "岗位", "干部", "班委"),
       "hardship": ("困难",), "activities": ("考场", "重修", "讲座", "安排", "日程", "考试") }
ROW_COLUMNS = ("id", "row_no", "locator", "evidence", "person_id", "login", "name_in_source", "field", "term", "item", "value",
               "attrs", "state", "old_value", "old_attrs", "message")
IMPORT_COLUMNS = ("id", "department", "kind", "filename", "fingerprint", "source", "data_date", "automatic", "created_by",
                  "created_at", "batch", "status", "note", "counts", "decided_by", "decided_at", "creator", "batch_source", "written")


def normal(value):
    """A header as it is compared: no spaces or punctuation, lower case."""
    return re.sub(r"[\s（）()【】\[\]：:·*＊_\-—–~～/\\、，,。.]+", "", str(value or "")).lower()


LOGIN_WORDS = {normal(word) for word in LOGIN + LOGIN_ROLE}
NAME_WORDS = {normal(word) for word in NAME + NAME_ROLE}

# For every kind: which column names the item (project, course, award ...), which the result, and
# which become attributes of the record. ``required`` kinds have no record without the result.
# Synonyms are compared without spaces or punctuation.
SPECS = {
    "awards": {"item": ("获奖名称", "奖项名称", "奖励名称", "荣誉称号", "荣誉名称", "获奖项目", "奖项", "奖励项目"), "default": "获奖",
               "value": ("奖学金等级", "获奖等级", "奖项等级", "评定等级", "等级", "奖级"),
               "attrs": {"等级": ("获奖等级", "奖项等级", "评定等级", "奖级"), "级别": ("获奖级别", "级别"),
                         "是否发放": ("是否发放奖学金", "是否发放", "发放情况"), "金额": ("奖金", "奖励金额", "获奖金额", "金额"),
                         "牵头部门": ("牵头部门", "主办单位", "颁发单位"), "项目类别": ("项目类别", "奖项类别"),
                         "人员类别": ("人员类别",), "专业": ("专业", "专业名称"),
                         "学院": ("学院", "院系", "所在学院", "所属学院"), "备注": ("备注",)}},
    "grades": {"item": ("课程名称", "课程", "科目", "修读课程", "课程名"), "required": True,
               "value": ("总评成绩", "期末成绩", "综合成绩", "最终成绩", "总成绩", "成绩", "分数"),
               "attrs": {"学分": ("学分",), "课程编号": ("课程编号", "课程号"), "课程性质": ("课程性质", "课程类别", "课程类型"),
                         "备注": ("备注",)}},
    "credits": {"item": ("课程名称", "课程", "科目"), "required": True, "value": ("学分", "获得学分", "已修学分"),
                "attrs": {"课程编号": ("课程编号", "课程号")}},
    "courses": {"item": ("课程名称", "课程", "科目"), "default": "选修", "value": ("选课类别", "课程类别", "选课类型"),
                "attrs": {"学分": ("学分",), "课程编号": ("课程编号", "课程号"), "课程性质": ("课程性质", "课程类型")}},
    "competitions": {"item": ("竞赛名称", "比赛名称", "赛事名称", "竞赛项目", "竞赛"), "default": "参赛",
                     "attrs": {"获奖等级": ("获奖等级", "奖项等级", "奖项", "名次", "获奖名次"), "级别": ("竞赛级别", "赛事级别", "级别"),
                               "日期": ("获奖时间", "获奖日期", "比赛时间", "比赛日期"), "角色": ("担任角色", "角色")}},
    "research": {"item": ("成果名称", "论文题目", "论文名称", "专利名称", "课题名称", "项目名称", "成果"), "default": "成果",
                 # A 大创 project list (2026-12-19): the level it was rated at, or its 结项 result, is the record's value.
                 "value": ("结项成绩", "结项结果", "验收结果", "验收成绩", "结项状态", "项目状态", "定级", "项目级别", "级别"),
                 "attrs": {"类型": ("成果类型", "成果类别", "类型", "项目类别", "项目类型"), "级别": ("项目级别", "级别", "定级"),
                           "评价": ("结项成绩", "结项结果", "验收结果", "验收成绩", "结项状态"), "依托单位": ("依托单位", "所在单位"),
                           "发表期刊": ("期刊名称", "发表期刊", "期刊", "出版社"),
                           "日期": ("发表时间", "发表日期", "授权日期", "发表年月"), "排名": ("作者排序", "排名")}},
    "student_work": {"item": ("职务", "岗位", "任职", "担任职务", "职务名称", "岗位名称"), "default": "任职",
                     "attrs": {"组织": ("组织", "部门", "单位", "所在组织", "社团", "任职单位"),
                               "任职时间": ("任职时间", "任职学期", "任期", "开始时间"), "离任时间": ("离任时间", "结束时间", "离任日期")}},
    "practice": {"item": ("实习单位", "实践项目", "活动名称", "单位名称", "实践单位", "实习岗位", "项目名称", "项目"), "default": "参加",
                 "attrs": {"岗位": ("岗位", "职位", "角色", "担任职务"), "开始时间": ("开始时间", "开始日期", "实践时间", "实习时间"),
                           "结束时间": ("结束时间", "结束日期"), "时长": ("时长", "学时", "天数"), "评价": ("评价", "考核结果", "评定")}},
    "hardship": {"item": ("认定项目", "认定类型"), "item_default": "困难认定", "required": True,
                 "value": ("困难等级", "认定等级", "认定层次", "困难程度"),
                 "attrs": {"认定类别": ("困难类型", "认定类别"), "认定日期": ("认定日期", "认定时间"), "状态": ("状态", "是否有效")}},
    "funding": {"item": ("项目名称", "资助项目", "助学金名称", "申请项目", "奖助项目", "资助名称", "项目"), "default": "申请",
                "value": ("审核结果", "审核状态", "申请状态", "审核情况", "审批结果", "结果", "状态"),
                "attrs": {"金额": ("申请金额", "资助金额", "获批金额", "项目金额", "金额"), "项目类别": ("项目类别", "资助类型", "类别"),
                          "申请日期": ("申请日期", "申请时间"), "审核日期": ("审核日期", "审核时间", "审批日期"), "备注": ("备注",)}},
    "disbursement": {"item": ("发放项目", "项目名称", "资助项目", "款项名称", "发放名称", "项目"), "required": True,
                     "value": ("实发金额", "发放金额", "到账金额", "实发", "金额"),
                     "attrs": {"发放日期": ("发放日期", "到账日期", "发放时间", "日期", "到账时间"), "发放方式": ("发放方式", "渠道"),
                               "批次": ("发放批次", "批次")}},
    # Time-sensitive facts: kept apart from the term-based records and archived after the event.
    "activities": {"item": ("事项", "安排", "考试科目", "科目", "讲座主题", "活动名称", "事项名称", "考试名称"), "item_default": "安排",
                   "default": "安排",
                   "attrs": {"时间": ("时间", "考试时间", "活动时间", "讲座时间", "上课时间", "日期", "考试日期"),
                             "地点": ("地点", "考场", "教室", "考试地点", "上课地点", "活动地点"),
                             "结束时间": ("结束时间", "截止时间", "散场时间"), "类别": ("类别", "类型"), "备注": ("备注",)}},
    "discipline": {"item": ("处分名称", "处分类型", "处分种类", "违纪行为", "处分原因", "违纪类型"), "default": "处分",
                   "value": ("处分等级", "处分级别"),
                   "attrs": {"处分日期": ("处分日期", "决定日期", "处分时间"), "是否解除": ("是否解除", "处分状态", "解除日期"),
                             "备注": ("备注",)}},
}
# How a table shown as text in a document says which kind it holds: the words of the header that
# identify it, the header that names the item, and the header that carries the result (with a default
# when the column is missing, and whether a record is impossible without it).
DOCUMENT = {
    "awards": {"by": ("获奖名称", "奖项名称", "获奖等级", "奖项"), "item": (("获奖名称", "奖项名称", "获奖项目"), ""),
               "value": (("奖学金等级", "获奖等级", "等级"), "获奖", False)},
    "grades": {"by": ("成绩", "分数"), "item": (("课程", "科目"), ""), "value": (("成绩", "分数"), "", True)},
    "credits": {"by": ("学分",), "item": (("课程", "科目"), ""), "value": (("学分",), "", True)},
    "hardship": {"by": ("困难等级", "认定等级"), "item": (("认定项目",), "困难认定"),
                 "value": (("困难等级", "认定等级", "认定层次"), "", True)},
    "disbursement": {"by": ("实发金额", "发放金额", "到账"), "item": (("发放项目", "项目名称", "资助项目"), "发放"),
                     "value": (("实发金额", "发放金额", "到账金额", "金额"), "", True)},
    "funding": {"by": ("资助项目", "助学金", "审核结果"), "item": (("项目名称", "资助项目", "助学金名称", "项目"), "资助"),
                "value": (("审核结果", "审核状态", "申请状态"), "申请", False)},
    "competitions": {"by": ("竞赛名称", "比赛名称", "赛事"), "item": (("竞赛名称", "比赛名称", "赛事名称"), ""),
                     "value": (("获奖等级", "奖项", "名次"), "参赛", False)},
    "discipline": {"by": ("处分",), "item": (("处分名称", "处分类型", "处分种类"), "处分"),
                   "value": (("处分等级", "处分级别"), "处分", False)},
    "practice": {"by": ("实习单位", "实践项目"), "item": (("实习单位", "实践项目", "活动名称", "项目名称"), ""),
                 "value": (("岗位", "职务"), "参加", False)},
}
for _event_kind in ("credits", "courses", "grades", "research", "competitions", "awards", "student_work", "practice"):
    SPECS[_event_kind]["attrs"].update(campus_growth_links.COLUMNS)

# More synonyms for a site's own wording can be added without a code change:
# SSAP_RECORD_HEADERS='{"awards": {"item": ["奖励项目"], "attrs": {"级别": ["层次"]}}}'.
try:
    _EXTRA = json.loads(os.getenv("SSAP_RECORD_HEADERS", "{}") or "{}")
except ValueError:
    _EXTRA = {}
for _kind, _spec in (_EXTRA.items() if isinstance(_EXTRA, dict) else ()):
    if _kind in SPECS and isinstance(_spec, dict):
        _more = _spec.get("attrs") or {}
        SPECS[_kind] = dict(SPECS[_kind], item=tuple(dict.fromkeys((*SPECS[_kind]["item"], *_spec.get("item", ())))),
                            value=tuple(dict.fromkeys((*SPECS[_kind].get("value", ()), *_spec.get("value", ())))))
        SPECS[_kind]["attrs"] = {key: tuple(dict.fromkeys((*names, *_more.get(key, ()))))
                                 for key, names in SPECS[_kind]["attrs"].items()}

# A spreadsheet shows the same table in many shapes: these rows are not student records.
NOT_A_RECORD = {normal(word) for word in ("合计", "总计", "小计", "共计", "备注", "说明", "填表人", "审核人", "负责人")} | LOGIN_WORDS

def text(value, date_column=False):
    """A cell as text. Dates are ISO; a whole number is written without «.0»; a 学号 that the
    spreadsheet shows as 2.0233E+09 or 2023000001.0 is written out in full."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if date_column and isinstance(value, (int, float)) and not isinstance(value, bool) and 20000 <= value <= 80000:
        return (date(1899, 12, 30) + timedelta(days=int(value))).isoformat()   # an Excel serial date
    if isinstance(value, str) and re.fullmatch(r"\d(\.\d+)?[eE]\+?0?9", value.strip()):
        try:
            return str(int(float(value)))
        except ValueError:
            pass
    return "" if value is None else str(value).strip()


def squash(value):
    """A 学号 as it is compared: full-width digits and spaces removed, as spreadsheets often carry them."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text(value)))


def sheets(filename, content):
    """Visible sheets of a workbook as rows of cell text, with merged cells filled in from their
    first cell (a merged 「牵头部门」 names every row under it). CSV is one sheet."""
    suffix = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if suffix == "csv":
        # Chinese offices save CSV as GBK about as often as UTF-8, and separate with commas, semicolons or tabs.
        try:
            decoded = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                decoded = content.decode("gb18030")
            except UnicodeDecodeError:
                raise ValueError("CSV 不是 UTF-8 或 GBK 编码") from None
        sample = decoded[:65536]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|") if sample.strip() else csv.excel
        except csv.Error:
            dialect = csv.excel
        yield "CSV", [[cell if cell is not None else "" for cell in row]
                      for row in csv.reader(StringIO(decoded, newline=""), dialect, strict=True)]
        return
    if suffix == "xls" or suffix in ("xlsx", "xlsm", "xlsb") and content.startswith(campus_files.OLE):
        # Excel 97-2003: the same grid as the .xlsx reader makes, a merged cell filled in from its first cell.
        for sheet in campus_files.xls_sheets(content):
            if not sheet.visible or len(sheet.rows) > MAX_ROWS:
                continue
            grid = [list(row) for row in sheet.rows]
            for first, end, left, right in sheet.merged:
                anchor = grid[first][left] if first < len(grid) and left < len(grid[first]) else None
                for r in range(first, min(end, len(grid))):
                    for c in range(left, min(right, len(grid[r]))):
                        if (r, c) != (first, left) and grid[r][c] is None:
                            grid[r][c] = anchor
            yield sheet.title, grid
        return
    if suffix not in ("xlsx", "xlsm", "xlsb"):
        raise ValueError("只支持 .xlsx、.xls、.xlsm、.csv")
    from openpyxl import load_workbook
    book = load_workbook(BytesIO(content), read_only=False, data_only=True, keep_links=False)
    try:
        for ws in book.worksheets:
            if ws.sheet_state != "visible" or (ws.max_row or 0) > MAX_ROWS:
                continue
            grid = [[cell.value for cell in row] for row in ws.iter_rows()]
            for merged in ws.merged_cells.ranges:
                if merged.min_row - 1 >= len(grid) or merged.min_col - 1 >= len(grid[merged.min_row - 1]):
                    continue
                anchor = grid[merged.min_row - 1][merged.min_col - 1]
                for r in range(merged.min_row - 1, min(merged.max_row, len(grid))):
                    for c in range(merged.min_col - 1, min(merged.max_col, len(grid[r]))):
                        if (r, c) != (merged.min_row - 1, merged.min_col - 1) and grid[r][c] is None:
                            grid[r][c] = anchor
            yield ws.title, grid
    finally:
        book.close()


def term_by_month(year, month):
    """The platform's term: September to January is the first term, February to August the second."""
    return f"{year}-1" if month >= 9 or month <= 1 else f"{year - 1}-2"


def term_of(value, default):
    """A term as the records keep it (YYYY-N). A school year is its first term, a date is the term of
    its month, a bare year its first term; anything without a year is the default."""
    raw = text(value)
    year = re.search(r"(20\d\d)", raw)
    if not year:
        head = default.rsplit("-", 1)[0]
        if re.search(r"第一学期|秋季|上学期", raw):
            return head + "-1"
        if re.search(r"第二学期|春季|下学期", raw):
            return head + "-2"
        return default
    number = int(year[1])
    month = re.search(r"20\d\d\s*年\s*(\d{1,2})\s*月", raw)
    if month:
        return term_by_month(number, int(month[1]))
    span = re.search(r"20\d\d\s*[-–—~至到]\s*20\d\d", raw)
    if re.search(r"第二学期|下学期|春季?", raw):
        return f"{number if span else number - 1}-2"
    if re.search(r"第一学期|上学期|秋季?", raw):
        return f"{number}-1"
    part = re.search(r"20\d\d\s*(?:[-–—~至到]\s*20\d\d\s*)?[-–—~至到]\s*([12])(?!\d)", raw)
    return f"{number}-{part[1]}" if part else f"{number}-1"


def locate(headers, synonyms):
    """The index of the first header that is one of the synonyms, or None."""
    wanted = {normal(word) for word in synonyms}
    return next((index for index, header in enumerate(headers) if normal(header) in wanted), None)


def learned(db):
    """Header words the information Agent matched and the platform has since confirmed (campus_record_headers)."""
    extra = {}
    for kind, role, header in db.execute("SELECT kind, role, header FROM ssap_record_headers()").fetchall():
        more = extra.setdefault(kind, {"attrs": {}})
        if role in ("item", "value"):
            more[role] = [*more.get(role, ()), header]
        elif role in ("login", "name", "term"):
            more[role] = header
        else:
            more["attrs"][role] = [*more["attrs"].get(role, ()), header]
    return extra


def login_column(headers):
    """Where a sheet names the student's number: a 学号 column, else the 主持人 / 负责人's of a project."""
    return locate(headers, LOGIN) if locate(headers, LOGIN) is not None else locate(headers, LOGIN_ROLE)


def name_column(headers):
    """Where a sheet names the student: a 姓名 column, else the 主持人 / 负责人 of a project, else any
    column that says 姓名 and is not another member's or a teacher's."""
    found = locate(headers, NAME)
    if found is None:
        found = locate(headers, NAME_ROLE)
    if found is None:
        found = next((index for index, header in enumerate(headers) if "姓名" in normal(header)
                      and not re.search("组员|成员|其他|教师|指导", normal(header))), None)
    return found


def identify(grid, extra=None):
    """What kind of records a sheet holds and which columns carry what.

    Returns ``(kind, columns)``, or ``("contact", columns)`` for a sheet of contact details, or
    ``(None, reason)`` when the header names no known kind, names several equally, or lacks the result.
    ``extra`` holds header words learned from earlier sheets (``learned``).
    """
    headers = login = None
    for row in grid[:12]:
        if login_column(row) is not None:
            headers, login = row, login_column(row)
            break
    if headers is None:
        # A list published without 学号 (a notice on the web site) is matched by 姓名 instead.
        for row in grid[:12]:
            if name_column(row) is not None:
                headers, login = row, None
                break
    if headers is None:
        return None, "表头里没有「学号」或「姓名」列，无法关联学生"
    columns = {"login": login, "name": name_column(headers), "headers": headers, "term": locate(headers, TERM)}
    scores = {}
    for kind, spec in SPECS.items():
        more = (extra or {}).get(kind) or {}
        item = locate(headers, (*spec["item"], *more.get("item", ())))
        value = locate(headers, (*spec.get("value", ()), *more.get("value", ())))
        if item is None and not (spec.get("item_default") and value is not None):
            continue
        score = 2 + (2 if value is not None and "value" in spec else 0)
        score += 0.5 * sum(locate(headers, (*names, *((more.get("attrs") or {}).get(key, ())))) is not None
                           for key, names in spec["attrs"].items())
        scores[kind] = (score, item, value)
    channels = {channel: locate(headers, names) for channel, names in CHANNELS.items()}
    if not scores:
        if any(index is not None for index in channels.values()):
            return "contact", dict(columns, channels=channels)
        return None, "表头里没有可识别的记录列（获奖名称、课程、成绩、金额、等级等）"
    # Kinds that share a column name (项目名称, 金额) are told apart by a word only they use.
    headers_text = [normal(header) for header in headers]
    scores = {name: score for name, score in scores.items()
              if name not in BY or any(word in header for word in BY[name] for header in headers_text)}
    if not scores:
        return None, "表头里没有可识别的记录列（获奖名称、课程、成绩、金额、等级等）"
    best = sorted(scores.items(), key=lambda item: -item[1][0])
    kind, (_, item, value) = best[0]
    if len(best) > 1 and best[0][1][0] - best[1][1][0] < 0.5:
        return None, "表头同时像" + "、".join(KINDS[name] for name, _ in best[:2]) + "，请指定资料类型"
    if SPECS[kind].get("required") and value is None:
        return None, f"表头里没有{KINDS[kind]}的结果列（{'、'.join(SPECS[kind]['value'][:3])}）"
    more = (extra or {}).get(kind) or {}
    return kind, dict(columns, item=item, value=value,
                      attrs={key: locate(headers, (*names, *((more.get("attrs") or {}).get(key, ()))))
                             for key, names in SPECS[kind]["attrs"].items()})


def forced_columns(grid, kind, mapping=None):
    """The columns of a sheet read as one named kind: ``(kind, columns)`` by a mapping of role → header
    (the information Agent's), else by the kind's own words; ``(None, reason)`` when the sheet cannot be
    read that way. The item's column must still be there."""
    for row in grid[:12]:
        index = {normal(header): number for number, header in enumerate(row) if normal(header)}

        def placed(role):
            return index.get(normal(mapping[role])) if mapping and mapping.get(role) else None

        def either(role, words):
            return placed(role) if placed(role) is not None else locate(row, words)

        login = placed("login") if placed("login") is not None else login_column(row)
        name = placed("name") if placed("name") is not None else name_column(row)
        if login is None and (name is None or kind == "contact"):
            continue
        headers = row
        if kind == "contact":
            channels = {channel: placed(channel) for channel in CHANNELS}
            if not any(column is not None for column in channels.values()):
                return None, "表头里没有联系方式列（手机、邮箱等）"
            return kind, dict(login=login, name=name, headers=headers, channels=channels)
        if kind not in SPECS:
            return None, f"「{KINDS.get(kind, kind)}」不是可入档的类别"
        spec = SPECS[kind]
        item = either("item", spec["item"])
        if item is None and not spec.get("item_default"):
            return None, f"表头里没有{KINDS[kind]}的项目列（{'、'.join(spec['item'][:3])}）"
        return kind, dict(login=login, name=name, headers=headers, term=either("term", TERM), item=item,
                          value=either("value", spec.get("value", ())),
                          attrs={key: either(key, names) for key, names in spec["attrs"].items()})
    return None, "表头里没有「学号」列，无法按学号关联学生"


# What the information Agent is told about each kind when the words of a header are not among the
# synonyms: the roles a column can have and what it is called on real sheets.
TYPE_WORDS = {
    "awards": ("获奖记录", "奖项、奖励、荣誉称号", "等级或评定结果（没有可空）", "学年、学期、获奖年度",
               {"等级": "获奖等级、奖级", "级别": "国家级、省级、校级等层次", "金额": "奖金、奖励金额", "是否发放": "是否发放、发放情况"}),
    "grades": ("成绩记录", "课程名称", "成绩、分数", "学期", {"学分": "学分", "课程编号": "课程号", "课程性质": "必修、选修等类别"}),
    "credits": ("学分记录", "课程名称", "学分", "学期", {"课程编号": "课程号"}),
    "courses": ("选课记录", "课程名称", "选课类别", "学期", {"学分": "学分", "课程编号": "课程号"}),
    "competitions": ("竞赛记录", "竞赛、比赛、赛事名称", "获奖等级、名次", "学年、学期", {"级别": "国家级、省级等", "日期": "获奖或比赛时间", "角色": "担任角色"}),
    "research": ("科研记录（论文、专利、课题，以及大创等创新训练、创业训练、创业实践项目）", "论文、专利、课题、项目的名称",
                 "结项成绩、验收结果，或项目的定级、级别（没有可空）", "发表、立项或结项时间",
                 {"类型": "成果类型、项目类别", "级别": "项目级别、定级", "评价": "结项成绩、验收结果", "依托单位": "依托单位、所在单位",
                  "发表期刊": "期刊、出版社", "排名": "作者排序"}),
    "student_work": ("学生工作任职记录", "职务、岗位", "", "任职学期或时间", {"组织": "单位、部门、社团", "任职时间": "任职时间", "离任时间": "离任时间"}),
    "practice": ("实习实践记录", "实习单位、实践项目", "岗位、角色", "起止时间", {"岗位": "岗位", "开始时间": "开始日期", "结束时间": "结束日期", "时长": "学时、天数", "评价": "考核结果"}),
    "hardship": ("困难认定记录", "认定项目（没有可空）", "困难等级、认定等级", "学年、认定年度", {"认定类别": "困难类型", "认定日期": "认定日期"}),
    "funding": ("资助申请与审核记录", "资助项目、助学金名称", "审核结果、申请状态", "学年、学期", {"金额": "金额", "项目类别": "类别", "申请日期": "申请日期", "审核日期": "审核日期"}),
    "disbursement": ("实际发放记录", "发放项目", "发放金额、实发金额", "学期、批次", {"发放日期": "发放日期、到账日期", "发放方式": "发放方式"}),
    "discipline": ("处分记录", "处分名称、类型", "处分等级", "处分日期所在学期", {"处分日期": "处分日期", "是否解除": "是否解除"}),
    "contact": ("联系方式记录", "", "", "", {"phone": "手机、电话", "email": "邮箱", "qq": "QQ 号"}),
}


def agent_schema(headers):
    """Which kind a sheet holds and which header carries which role, judged by the information Agent
    when the known words did not say (the deployed table-schema workflow; only header names are sent,
    never a row). Returns ``(kind, mapping)`` or None; the platform trusts it only after every mapped
    header is really among the ones sent and the kind is one it can file."""
    import campus_intake
    key = os.getenv("DIFY_TABLE_SCHEMA_KEY", "")
    if not key or not os.getenv("DIFY_CHAT_BASE_URL"):
        return None
    names = [text(header).splitlines()[0] if text(header) else "" for header in headers]
    sent = [name[:64] for name in names if name and len(name) <= 64 and not re.search(r"\d{7,}|@|^\s*[=+\-]", name)]
    # The Agent node shows its model the first 2,000 characters of a workflow variable (measured on this
    # Dify 1.20.0, 2026-12-19). With every kind described in full the headers, at the end of the JSON, were
    # always cut off, and the Agent answered that it had no table to name or asked until the run timed out.
    # So the headers come first, and a kind is named by the roles it takes.
    types = {kind: {"name": words[0], "required": ["login"] + (["item"] if kind != "hardship" else []),
                    # value and term keep a short hint: told the roles alone, the Agent took 组员姓名 as a result.
                    "roles": dict([("value", words[2][:26]), ("term", words[3][:14])] + [(role, "") for role in words[4]])}
             for kind, words in TYPE_WORDS.items()}
    types["login"] = {"name": "学号列", "required": [], "roles": {}}
    try:
        proposal, _ = campus_intake.run_workflow({"mode": "record", "headers": sent, "types": types}, api_key=key, schema_only=True)
    except (campus_intake.IntakeTimedOut, campus_intake.IntakeRejected, campus_intake.IntakeUnavailable):
        return None
    if not isinstance(proposal, dict) or proposal.get("kind") not in TYPE_WORDS:
        return None
    kind, mapping = proposal["kind"], {}
    for role, header in (proposal["mapping"] if isinstance(proposal.get("mapping"), dict) else {}).items():
        wanted = normal(header)
        match = next((name for name in sent if normal(name) == wanted), None)
        if match is None or role not in {"login", "name", "item", "value", "term", *types[kind]["roles"]}:
            continue   # a header that was not sent, or a role this kind does not have, is not used
        mapping[role[:40]] = match
    login = mapping.get("login") or next((name for name in sent if normal(name) in LOGIN_WORDS), None)
    named = mapping.get("name") or next((name for name in sent if normal(name) in LOGIN_WORDS | NAME_WORDS
                                          or "姓名" in normal(name)), None)
    if not login and not named:
        return None     # no column names a student
    # The Agent now and then names the kind alone (「符合科研/大创项目记录，缺级别与时间字段」) and maps no
    # column: the platform then places what the kind's own words know (forced_columns), which takes the item's column.
    if "item" not in mapping and kind not in ("hardship", "contact") and not SPECS[kind].get("item_default") \
            and locate(sent, SPECS[kind]["item"]) is None:
        return None
    if login:
        mapping.setdefault("login", login)
    return kind, mapping


CLOCK = re.compile(r"\d{1,2}:\d{2}")
DATE = re.compile(r"(?:(20\d\d)\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日?")


def moment(value, data_date, day=None):
    """「12月20日 9:00」, 「2026-12-20 09:00」 or a clock time on ``day`` as an ISO stamp in Beijing time; a
    year that is not written is the data date's. None when nothing in the text is a date or a clock."""
    raw = text(value)
    found = DATE.search(raw) if day is None else None
    clock = CLOCK.search(raw)
    if day is None and not found:
        return None
    year, month, day_ = ((int(found[1]) if found[1] else data_date.year), int(found[2]), int(found[3])) if day is None \
        else (int(day[:4]), int(day[5:7]), int(day[8:10]))
    try:
        hour, minute = (int(clock[0].split(":")[0]), int(clock[0].split(":")[1])) if clock else (0, 0)
        return datetime(year, month, day_, hour, minute, tzinfo=campus_store.CAMPUS_TIME).isoformat()
    except ValueError:
        return None


def headers_of(raw, filename, sheet):
    """The header row of one sheet of a workbook, for the queue."""
    try:
        for title, grid in sheets(filename, raw):
            if title == sheet:
                return [text(h).splitlines()[0][:64] for h in (grid[0] if grid else []) if text(h)]
    except (ValueError, OSError, KeyError, TypeError):
        pass
    return []


def unknown_columns(grid, columns, limit=12):
    """Headers of a record sheet that no role was given to (neither item, value, attribute nor 学号/姓名/
    学期), with the first few values under each: what the queue is asked about."""
    taken = {columns.get(key) for key in ("login", "name", "term", "item", "value")} | set(columns.get("attrs", {}).values())
    taken |= {index for index in (columns.get("channels") or {}).values()} if isinstance(columns.get("channels"), dict) else set()
    headers, start = columns["headers"], grid.index(columns["headers"])
    found = []
    for index, header in enumerate(headers):
        if index in taken or not text(header) or locate([header], LOGIN + NAME + TERM) is not None:
            continue
        values = [text(row[index]) for row in grid[start + 1:start + 40] if index < len(row) and text(row[index])][:3]
        if values:
            found.append({"header": text(header).splitlines()[0][:64], "values": [v[:60] for v in values]})
        if len(found) >= limit:
            break
    return found


# A table's 学院/班级/专业/姓名 column is where a student belongs, not the award or item itself.
STRUCTURAL_ITEM_WORDS = {normal(word) for word in (
    "序号", "学号", "姓名", "学院", "院系", "所属学院", "所在学院", "单位", "所在单位",
    "班级", "行政班", "教学班", "专业", "专业名称", "年级", "负责人", "主持人", "团队负责人", "队长", "备注")}


def title_item(title):
    """The award or fact a list is about when the table has no column for it (e.g. a 三好学生认定名单
    whose only columns are 序号 姓名 学号 学院). Reads the list's own title; never invents a name."""
    text = re.sub(r"\.(?:pdf|xlsx?|xlsm|docx?|txt|wps)$", "", (title or "").strip(), flags=re.I)
    text = re.sub(r"^附件\s*(?:\d+|[一二三四五六七八九十]+)?\s*[：:、.．\-\s]*", "", text)
    text = re.sub(r"^20\d{2}\s*[-–—~至到]\s*20\d{2}\s*(?:学?年)?度?", "", text)
    text = re.sub(r"^(?:中央财经大学|学校)", "", text)
    text = re.sub(r"^20\d{2}\s*年", "", text)
    text = re.sub(r"(?:拟)?(?:认定|获奖|推荐|受助|入选|表彰|评定|公示)?(?:学生)?名单.*$", "", text)
    return text.strip(" ：:、．.-_")[:120]


def repair_item_columns(kind, rows, columns, title):
    """When the header the Agent took for the item is really 学院/姓名/学号 (or there is no item column),
    use the list title as the item for every row and keep the row's scope columns as attributes."""
    headers = columns.get("headers") or []
    index = columns.get("item")
    header = headers[index] if index is not None and index < len(headers) else ""
    if index is not None and normal(header) not in STRUCTURAL_ITEM_WORDS:
        return rows
    item = title_item(title)
    if not item or kind not in SPECS:
        return rows
    default = SPECS[kind].get("default", "")
    for row in rows:
        if row.get("field") != kind:
            continue
        row["item"] = item[:300]
        if not row.get("value") and default:
            row["value"] = default
        if row.get("state") == "invalid" and str(row.get("message", "")).startswith("缺少项目名称"):
            row["state"], row["message"] = "new", ""
        scope = row.get("scope") or {}
        if scope:
            attrs = dict(row.get("attrs") or {})
            for key, value in scope.items():
                attrs.setdefault(key, value)
            row["attrs"] = attrs
    return rows


def rows_of_sheet(grid, kind, columns, data_date, where="工作表", term="", lines_at=None):
    """One record per data row of a sheet: 学号, name, kind, term, item, value, attributes, and the
    row itself as evidence. A table inside a document's text is read the same way (spread_table):
    ``where`` names the place, ``lines_at`` the line of each row, ``term`` the term the document's
    own title or date gives when a row carries none."""
    headers, start = columns["headers"], grid.index(columns["headers"])
    default_term = term or term_by_month(data_date.year, data_date.month)
    rows = []
    for number, row in enumerate(grid[start + 1:], start + 2):
        if not any(text(cell) for cell in row):
            continue
        head_login = squash(row[columns["login"]]) if columns["login"] is not None and columns["login"] < len(row) else ""
        if normal(head_login) in LOGIN_WORDS:
            continue   # the header repeats on a later page of the sheet
        cell = lambda index: text(row[index], index is not None and DATE_WORD.search(text(headers[index]))) \
            if index is not None and index < len(row) else ""
        evidence = " | ".join(f"{text(header).splitlines()[0] if text(header) else '第 ' + str(index + 1) + ' 列'} {cell(index)}"
                              for index, header in enumerate(headers) if cell(index))[:2000]
        entry = {"locator": f"{where}第 {lines_at[number - 2] if lines_at and number - 2 < len(lines_at) else number} 行",
                 "evidence": evidence, "name": cell(columns.get("name"))[:80],
                 # What the row says about the student's place, for matching a row that has no 学号.
                 "scope": {label: cell(locate(headers, names))[:40] for label, names in SCOPE_COLUMNS.items()
                           if locate(headers, names) is not None and cell(locate(headers, names))}}
        raw_login = cell(columns["login"]) if columns["login"] is not None else ""
        login = squash(raw_login)
        if login and normal(login) in NOT_A_RECORD:
            rows.append(dict(entry, login=raw_login[:40], field=kind, item="", value="", state="invalid",
                             message="合计或说明行，不是学生记录"))
            continue
        if columns["login"] is None and len(entry["name"]) < 2:
            rows.append(dict(entry, login="", field=kind, item="", value="", state="invalid",
                             message="没有学号，也没有姓名，无法关联学生"))
            continue
        if login and not re.fullmatch(r"[A-Za-z0-9_-]{4,24}", login):
            rows.append(dict(entry, login=raw_login[:40], field=kind, item="", value="", state="invalid",
                             message="学号缺失或不是文本学号（须为 4–24 位字母数字，保留前导零）"))
            continue
        entry["login"] = login
        if kind == "contact":
            for channel, index in columns["channels"].items():
                value = cell(index)
                if value and value not in NOISE:
                    rows.append(dict(entry, field="contact", item=channel, value=value[:200], state="new"))
            continue
        attrs = {key: cell(index)[:120] for key, index in columns["attrs"].items()
                 if index is not None and cell(index) and cell(index) not in NOISE}
        if kind == "research" and "角色" not in attrs and columns["login"] is not None \
                and re.search("负责人|主持人", text(headers[columns["login"]])):
            attrs["角色"] = "项目负责人"   # the list names the student as the project's own 主持人 / 负责人
        if "成长事件编号" in attrs or "前序事件编号" in attrs:
            attrs["_explicit_term"] = bool(re.fullmatch(r"20\d{2}-[12]", cell(columns.get("term")).strip()))
        item, value = cell(columns.get("item")).replace("\n", " ")[:300], cell(columns.get("value"))
        term = term_of(cell(columns.get("term")), default_term)
        if kind == "disbursement":
            stamp = re.search(r"(20\d\d)\D{1,3}(\d{1,2})?(?!\d)", attrs.get("发放日期", ""))
            if stamp:
                term = term_of(attrs["发放日期"], default_term)
                item = f"{item} {stamp[1]}" + (f"-{int(stamp[2]):02d}" if stamp[2] else "")
        elif not cell(columns.get("term")) and kind in ("discipline", "research", "competitions"):
            stamp = next((attrs[key] for key in ("处分日期", "日期") if attrs.get(key)), "")
            term = term_of(stamp, default_term) if stamp else default_term
        item = item or SPECS[kind].get("item_default", "")
        value = value or SPECS[kind].get("default", "")
        if kind == "activities":
            # When it happens, as ISO the database can order and expire by; the text stays in the attributes.
            begin = moment(attrs.get("时间"), data_date)
            finish = moment(attrs.get("结束时间"), data_date) if attrs.get("结束时间") else None
            clocks = CLOCK.findall(attrs.get("时间", ""))
            if begin and not finish and len(clocks) > 1:
                finish = moment(clocks[1], data_date, day=begin[:10])
            attrs.update({key: stamp for key, stamp in (("_start", begin), ("_end", finish)) if stamp})
        if not item or not value:
            rows.append(dict(entry, field=kind, term=term, item=item, value=value, state="invalid",
                             message="缺少项目名称或结果" + ("（没有成绩的行不导入）" if kind == "grades" else "")))
            continue
        rows.append(dict(entry, field=kind, term=term, item=item, value=value[:500], attrs=attrs, state="new"))
    return rows


LINE = re.compile(r"^\s*(?:(\d{1,6})\s+)?(\d{8,14}[0-9Xx]?)\s+(\S+)\s+(.+?)\s*$")
ROW_START = re.compile(r"^\s*(?:(\d{1,6})\s+)?(\d{8,14}[0-9Xx]?)\s+(\S+)\s*$")   # a row broken after its name
SKIP = re.compile(r"^\s*(?:第\s*\d+\s*页|—+|-+|扫码.*)$")
TITLE_TERM = re.compile(r"(20\d\d\s*[-–—~至到]\s*20\d\d\s*学?\s*年|20\d\d\s*[-–]\s*[12]\s*学期?|(?:19|20)\d\d\s*年?\s*(?:秋|春))")


def _header_of(names, words):
    return next((name for name in names if any(word in name for word in words)), None)


CELL = re.compile(r"\s*\|\s*")
NUMBER = re.compile(r"\d{8,14}[0-9Xx]?")
PERSON = re.compile(r"[一-鿿·•]{2,12}|[A-Za-z][A-Za-z .'-]{1,30}")


def _spread(tokens, columns, join_last):
    """Tokens of a row that a PDF broke at spaces, over the columns they belong to: one each when they
    line up; otherwise from the far end towards the student's name, what is left over joining the cell
    next to it (a project's name has spaces, a 学院 has not). ``columns`` are header indexes."""
    if not columns:
        return {}
    if len(tokens) < len(columns):
        # A cell the page left blank: before the name the cells that are there are the first, after the number the last.
        return dict(zip(columns[:len(tokens)] if join_last else columns[len(columns) - len(tokens):], tokens))
    if len(tokens) == len(columns):
        return dict(zip(columns, tokens))
    if join_last:
        return dict(zip(columns[:-1], tokens[:len(columns) - 1])) | {columns[-1]: "".join(tokens[len(columns) - 1:])}
    extra = len(tokens) - len(columns) + 1
    return {columns[0]: "".join(tokens[:extra])} | dict(zip(columns[1:], tokens[extra:]))


@lru_cache(maxsize=512)
def _named_by_agent(headers):
    """The information Agent's answer for one set of header names, asked once however many lists share it
    (a site publishes the same table every day)."""
    return agent_schema(list(headers))


def title_kind(title):
    """The record kind a list title names when its table has no column saying what the row is.
    Only used when the header and body are already a clean table (学号/姓名 rows)."""
    text = str(title or "")
    if re.search(r"奖学金|助学金|奖助|三好学生|优秀学生|优秀干部|荣誉称号|表彰|获奖|荣誉|十佳|先进个人|标兵|双优", text):
        return "awards"
    if re.search(r"竞赛|比赛|大赛", text):
        return "competitions"
    if re.search(r"立项|结项|科研|课题|专利|论文|项目", text):
        return "research"
    return None


def soft_columns(grid, kind, extra=None):
    """Columns by the known words when the header has a student column but no content column; the item
    and value columns stay None and the list title names the item (repair_item_columns fills it)."""
    more = (extra or {}).get(kind) or {}
    for row in grid[:12]:
        login, name = login_column(row), name_column(row)
        if login is None and name is None:
            continue
        spec = SPECS[kind]
        item = locate(row, (*spec["item"], *more.get("item", ())))
        value = locate(row, (*spec.get("value", ()), *more.get("value", ())))
        return {"login": login, "name": name, "headers": row, "term": locate(row, TERM),
                "item": item, "value": value,
                "attrs": {key: locate(row, (*names, *((more.get("attrs") or {}).get(key, ()))))
                          for key, names in spec["attrs"].items()}}
    return None


def spread_table(lines, data_date, extra=None, title=""):
    """A table inside a document's text, read the way a workbook's sheet is: the cells of each row
    under their headers, then the kind and the columns by the known words (identify), else named by
    the information Agent, who is shown the header names alone (agent_schema). For the text of a
    workbook (cells between ``|``) and for a list read from a PDF that names the student before the
    学号 (项目名称 主持人 主持人学号 …: the 学号 itself says where the row's cells are).
    Returns ``(kind, rows, mapping)``, the mapping when the Agent named the columns, or ``(None, [], None)``.
    """
    header_at = headers = None
    for number, line in enumerate(lines[:400]):
        if "|" in line:
            cells = [cell.strip() for cell in CELL.split(line)]
            if len(cells) >= 3 and (login_column(cells) is not None or name_column(cells) is not None):
                header_at, headers = number, cells
                break
        tokens = line.split()
        name_at, login_at = name_column(tokens), login_column(tokens)
        if len(tokens) >= 3 and name_at is not None and login_at is not None and name_at < login_at:
            header_at, headers = number, tokens
            break
    if header_at is None:
        return None, [], None
    grid, places = [list(headers)], []
    bars = "|" in lines[header_at]
    name_at, login_at = name_column(headers), login_column(headers)
    for number in range(header_at + 1, len(lines)):
        line = lines[number]
        if bars:
            if "|" not in line:
                continue
            cells = [cell.strip() for cell in CELL.split(line)]
            if not any(cells) or abs(len(cells) - len(headers)) > 2:
                continue
            grid.append((cells + [""] * len(headers))[:len(headers)])
        else:
            if "学号" in line:
                continue
            tokens = line.split()
            serial = headers[0] == "序号" and tokens[:1] and tokens[0].isdigit()
            start = 1 if serial else 0
            at = next((index for index, token in enumerate(tokens)
                       if NUMBER.fullmatch(token) and index >= start + 1), None)
            if at is None or login_at is None or name_at is None:
                continue
            # A two-character name is often printed with a space (王 晨); join the pieces before 学号.
            name_start = at - 1
            while name_start > start and not PERSON.fullmatch("".join(tokens[name_start:at])):
                name_start -= 1
            name = "".join(tokens[name_start:at])
            if not PERSON.fullmatch(name):
                continue
            cells = [""] * len(headers)
            if serial:
                cells[0] = tokens[0]
            cells[name_at], cells[login_at] = name, tokens[at]
            for index, value in _spread(tokens[start:name_start],
                                        list(range(start, name_at)), True).items():
                cells[index] = value
            for index, value in _spread(tokens[at + 1:], list(range(login_at + 1, len(headers))), False).items():
                cells[index] = value
            grid.append(cells)
        places.append(number + 1)
    if len(grid) < 2:
        return None, [], None
    found, columns, mapping = identify(grid, extra) + (None,)
    if not found:
        guessed_kind = title_kind(title)
        columns = soft_columns(grid, guessed_kind, extra) if guessed_kind else None
        if columns is not None:
            found = guessed_kind
    if not found:
        guessed = _named_by_agent(tuple(headers))
        if guessed:
            named, placed = forced_columns(grid, guessed[0], guessed[1])
            if named:
                found, columns, mapping = named, placed, guessed[1]
    if not found:
        return None, [], None
    # The term the document itself gives: its title's year or school year, else the day it was issued.
    default_term = term_by_month(data_date.year, data_date.month)
    for line in lines[:header_at][::-1]:
        dated = TITLE_TERM.search(line) or re.search(r"(?:19|20)\d\d\s*年", line)
        if dated:
            default_term = term_of(dated[0], default_term)
            break
    else:
        issued = next((day for day in (re.search(r"发文日期[：:]\s*(20\d\d)-(\d{1,2})-\d{1,2}", line)
                                       for line in lines[:header_at]) if day), None)
        if issued:
            default_term = term_by_month(int(issued[1]), int(issued[2]))
    rows = rows_of_sheet(grid, found, columns, data_date, where="正文", term=default_term, lines_at=places)
    return found, repair_item_columns(found, rows, columns, title), mapping


def _alike(value):
    """Text as a copied cell is compared with the line it was copied from: a PDF's text carries zero-width
    spaces and non-breaking spaces that the eye never sees; letters and digits alone remain."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(value or "")))


def flat_table(lines, data_date, title=""):
    """A list that a PDF shows as text (a 获奖名单 with names and no 学号, a record to a line, a merged
    获奖等级 on a line of its own). The information Agent reads it in stretches and copies each record's
    cells under their headers; a record is kept only when its cells are really in the stretch, in order,
    so nothing enters that the document does not say. The lines no kept record covers are put before the
    Agent once more: it passes over some records in a long stretch. A student named without a 学号 is
    matched by name and left for a person to confirm (stage). Returns ``(kind, rows, mapping)`` or
    ``(None, [], None)``."""
    import campus_intake
    key = os.getenv("DIFY_TABLE_SCHEMA_KEY", "")
    body = [(line.strip(), number + 1) for number, line in enumerate(lines) if line.strip()]
    if not key or len(body) < 6:
        return None, [], None
    headers = kind = mapping = None
    row_form = None      # True when each line carries a whole row (序号 姓名 学号 学院), not one cell

    def read(part):
        """The records the Agent copies from these ``(line, number)`` pairs, each with the number of its last line."""
        nonlocal headers, kind, mapping, row_form
        found, previous, at = [], None, 0
        while at < len(part):
            chunk, size = [], 0
            # The node shows the Agent the first 2,000 characters of what it is sent (agent_schema), and the
            # Agent's answer has a 4,096-token ceiling: a stretch is kept inside both.
            for line in part[at:]:
                if chunk and size + len(line[0]) + 5 > 1500:
                    break
                chunk.append(line)
                size += len(line[0]) + 5
            at += len(chunk)
            proposal = None
            raw = [line for line, _ in chunk]
            if headers is not None and row_form is None:
                row_form = any(len(line.split()) >= 3 and sum(1 for h in headers if str(h) and str(h) in line) >= 2
                               for line in raw)
            # Every later stretch gets the header at its front: the Agent needs a header to know the
            # columns (a long list split into stretches lost every row after the first two when it was
            # sent headerless chunks — 2026-12-21). Whole-row lines need one joined header line; a cell
            # per line needs the header cells separately.
            if headers is None:
                sent = raw
            elif row_form:
                sent = [" ".join(str(h) for h in headers), *raw]
            else:
                sent = [*headers, *raw]
            for _ in range(3):          # now and then the Agent answers as if there were no lines: asked again
                try:
                    proposal, _ = campus_intake.run_workflow({"mode": "record", "lines": sent},
                                                             api_key=key, schema_only=True)
                except (campus_intake.IntakeRejected, campus_intake.IntakeTimedOut, campus_intake.IntakeUnavailable):
                    proposal = None
                if isinstance(proposal, dict) and (headers is not None or isinstance(proposal.get("headers"), list)) \
                        and isinstance(proposal.get("rows"), list):
                    break
            if not isinstance(proposal, dict):
                continue
            if headers is None:
                headers, kind, mapping = proposal.get("headers"), proposal.get("kind"), proposal.get("mapping")
                if not isinstance(headers, list) or not 3 <= len(headers) <= 16 or kind not in TYPE_WORDS:
                    return None
            # The stretch as one line of letters and digits. A record is kept when its last cell is there,
            # after the record before it, and its other cells lie between the two; a cell repeated from the
            # record before (a merged 获奖等级) may sit anywhere above.
            flat = _alike(" ".join(line for line, _ in chunk))
            starts, offset = [], 0
            for line, _ in chunk:
                starts.append(offset)
                offset += len(_alike(line))
            kept, cursor = [], 0
            for row in (proposal.get("rows") or []):
                if not isinstance(row, list) or len(row) != len(headers):
                    continue
                cells = [cell if isinstance(cell, str) else "" for cell in row]
                filled = [index for index, cell in enumerate(cells) if _alike(cell)]
                if not filled:
                    continue
                place = flat.find(_alike(cells[filled[-1]]), cursor)
                if place < 0:
                    continue
                end = place + len(_alike(cells[filled[-1]]))
                for index in filled[:-1]:
                    if _alike(cells[index]) in flat[cursor:end]:
                        continue
                    if previous is not None and _alike(previous[index]):
                        cells[index] = previous[index]      # a merged cell that began above this stretch
                        continue
                    break
                else:
                    if previous is not None:                 # what the stretch does not show continues the record before
                        cells = [cell or previous[index] for index, cell in enumerate(cells[:-1])] + cells[-1:]
                    kept.append((cells, end))
                    cursor, previous = end, cells
            held = len(kept)
            if kept and at < len(part) and any(not _alike(cell) for cell in kept[-1][0]) and len(flat) - kept[-1][1] < 40:
                kept.pop()                 # the stretch may end inside this record: it is read again with the next
            if kept:
                line_of = lambda end: chunk[max(index for index, start in enumerate(starts) if start < end)][1]
                found.extend((cells, line_of(end)) for cells, end in kept)
                if len(kept) < held:
                    at = next(index for index, line in enumerate(part) if line[1] == line_of(kept[-1][1])) + 1
        return found or None

    first = read(body)
    if not first:
        return None, [], None
    copied = [_alike("".join(cell for cell in cells if isinstance(cell, str))) for cells, _ in first]
    # A line no kept record covers (title and header lines among them) goes before the Agent once more.
    left = [line for line in body if not any(_alike(line[0]) in text for text in copied)]
    records = {number: cells for cells, number in first}
    if len(left) >= 3:
        for cells, number in (read(left) or []):
            records.setdefault(number, cells)
    grid = [records[number] for number in sorted(records)]
    for index in range(1, len(grid)):
        # A merged cell (获奖等级) that began above the lines a second reading was given continues down.
        grid[index] = [cell or grid[index - 1][column] for column, cell in enumerate(grid[index][:-1])] + grid[index][-1:]
    places = sorted(records)
    if len(grid) < 2 or not isinstance(mapping, dict):
        return None, [], None
    named, columns = forced_columns([headers, *grid], kind, mapping)
    if not named:
        return None, [], None
    by_words = forced_columns([headers, *grid], kind)     # what the mapping left unnamed, the kind's own words name
    if by_words[0]:
        columns = dict(columns, **{role: columns.get(role) if columns.get(role) is not None else by_words[1].get(role)
                                   for role in ("item", "value", "term")},
                       attrs={key_: index if index is not None else by_words[1]["attrs"].get(key_)
                              for key_, index in columns["attrs"].items()})
    default_term = term_by_month(data_date.year, data_date.month)
    for line in lines[:12]:
        dated = TITLE_TERM.search(line) or re.search(r"(?:19|20)\d\d\s*年", line)
        if dated:
            default_term = term_of(dated[0], default_term)
            break
    rows = rows_of_sheet([headers, *grid], named, columns, data_date, where="正文", term=default_term,
                         lines_at=places)
    return named, repair_item_columns(named, rows, columns, title), mapping


def table_rows(body, data_date):
    """Rows of a table that a document shows as text: one line each after a header that names the
    columns (序号 学号 姓名 学院 专业 获奖名称 …). A line whose cells do not line up with the header
    is kept as invalid, not guessed. Returns ``(kind, rows)`` or ``(None, [])``."""
    lines = [line for line in (body or "").splitlines() if line.strip() and not SKIP.match(line)]
    header_at = next((number for number, line in enumerate(lines[:400])
                      if "学号" in line and len(line.split()) >= 3), None)
    if header_at is None:
        return None, []
    spec = next((DOCUMENT[name] for name in DOCUMENT if any(word in lines[header_at] for word in DOCUMENT[name]["by"])), None)
    if spec is None:
        return None, []
    kind = next(name for name in DOCUMENT if DOCUMENT[name] is spec)
    headers = lines[header_at].split()
    serial = headers[0] == "序号"
    names = ["序号", "学号", "姓名", *headers[3:]] if serial else ["学号", "姓名", *headers[2:]]
    item_header, (value_words, default, required) = _header_of(names, spec["item"][0]), spec["value"]
    value_header = _header_of(names, value_words)
    term, default_term = "", term_by_month(data_date.year, data_date.month)
    for line in lines[:header_at][::-1]:
        found = TITLE_TERM.search(line)
        if found:
            term = term_of(found[1], default_term)
            break
    cols = names[3:] if serial else names[2:]   # the columns after 序号 / 学号 / 姓名
    vocab = {name: set() for name in names}

    def assemble(tokens):
        """Columns of one row whose cells may have been split over two or three lines by the PDF.

        Returns ``{header: value}`` or None when the row is not understood. The table's own earlier rows
        say which values each column holds; a row is accepted only when its first and last cells are
        values that column has shown before and at most one other cell is new.
        """
        if len(tokens) < 3:
            return None
        t, head = (tokens[1:], [tokens[0]]) if serial else (tokens, [])
        login, rest = t[0], t[1:]
        if not re.fullmatch(r"\d{8,14}[0-9Xx]?", login) or not rest or len(cols) < 2:
            return None
        if len(rest) == len(cols) + 1:      # the name, then one cell per column
            return dict(zip(("序号", "学号", "姓名", *cols), (*head, login, *rest)))
        if not vocab[cols[0]] or not vocab[cols[-1]]:
            return None
        at = next((index for index in range(1, len(rest)) if rest[index] in vocab[cols[0]]), None)
        if at is None:
            return None
        # A name has no spaces; a wrapped cell is joined the same way, unless its pieces hold Latin text.
        join = lambda pieces: "".join(pieces) if all(re.fullmatch(r"[一-鿿·•・（）()]+", piece) for piece in pieces) else " ".join(pieces)
        pairs, tail, left, filled = {cols[0]: rest[at]}, rest[at + 1:], cols[1:], {}
        while tail and left and len(tail) > 1 and tail[-1] in vocab[left[-1]]:
            filled[left[-1]] = tail.pop()
            left = left[:-1]
        if not left:
            return None
        if len(tail) == len(left):
            pairs.update(zip(left, tail))
        else:
            extra = len(tail) - len(left) + 1
            pairs[left[0]] = join(tail[:extra])
            pairs.update(zip(left[1:], tail[extra:]))
        if len(tail) < len(left):
            return None
        pairs.update(filled)
        fresh = sum(1 for column in cols[1:-1] if pairs[column] not in vocab[column])
        if fresh > 1 or pairs[cols[0]] not in vocab[cols[0]] or pairs[cols[-1]] not in vocab[cols[-1]]:
            return None
        return dict(zip(("序号", "学号", "姓名", *cols), (*head, login, join(rest[:at]), *(pairs[column] for column in cols))))

    rows, gap = [], 0
    joined = []
    for line in lines[header_at + 1:]:
        if "学号" in line:
            continue  # the header repeats on every page
        if LINE.match(line) or ROW_START.match(line):
            joined.append([line, len(line.split())])
        elif joined and re.search(r"名单|名录|公示|序号|第\s*\d+\s*页", line) or (TITLE_TERM.search(line) and len(line) <= 60):
            joined.append([line, 0])      # a page break: its number, the list's title, the header again
        elif joined and joined[-1][1]:
            joined[-1][0] += " " + line    # the rest of the row before it
        # anything before the first row, or after a page break that is not a row, is skipped
    for text_line, first in joined:
        if not first:
            gap += 1
            continue
        gap = 0
        tokens = text_line.split()
        pairs = assemble(tokens)
        if pairs is None and first != len(tokens):
            pairs, finish = assemble(tokens[:first]), True    # the rest was not part of this row
        else:
            finish = False
        if pairs is None:
            rows.append({"login": tokens[1], "name": tokens[2][:80], "field": kind, "term": term, "item": "",
                         "value": "", "state": "invalid", "message": "这一行的列与表头对不上（可能被拆成了几行）",
                         "locator": "正文", "evidence": text_line.strip()[:2000]})
            continue
        for column, value in pairs.items():
            if value and value not in NOISE:
                vocab[column].add(value)
        item = (pairs.get(item_header) or "") if item_header else spec["item"][1]
        value = (pairs.get(value_header) or "") if value_header else ""
        if not value and not required:
            value = default
        skip = {"序号", "学号", "姓名", item_header, value_header}
        attrs = {key: val[:120] for key, val in pairs.items() if key not in skip and val and val not in NOISE}
        state, message = ("new", "") if item and value else ("invalid", "缺少项目名称或结果")
        rows.append({"login": pairs["学号"], "name": pairs["姓名"][:80], "field": kind, "term": term, "item": item[:300],
                     "value": value[:500], "attrs": attrs, "state": state, "message": message, "locator": "正文",
                     "evidence": " | ".join(f"{key} {val}" for key, val in pairs.items() if val)[:2000]})
        if finish:
            break
    return kind, rows



def same(left, right):
    return (left or "").strip() == (right or "").strip()


def takes(day, current):
    """Whether a sheet dated ``day`` may replace a contact detail kept as ``(source, date)``: a later
    date always, the same date unless the student confirmed the detail themselves."""
    source, source_date = current
    return day > source_date or source != "student" and day >= source_date


ACCOUNT_ONLY = {"department", "grade", "major", "class_name", "work", "is_committee", "committee", "staff_title"}


def roster_role(grid):
    """Whether a sheet is an account roster (a 学号 or 工号 column beside 姓名) and for which role;
    also whether it carries columns only an account has (学院、年级、专业、班级…), which tells a roster
    with phone numbers apart from a table of contact records."""
    for row in grid[:campus_admin.ACCOUNT_HEADER_ROWS]:
        keys = ["".join(str(cell or "").split()) for cell in row]
        named = any(campus_admin.HEADERS.get(key) == "name" for key in keys)
        role = ("student" if campus_admin.STUDENT_HEADERS.intersection(keys)
                else "teacher" if campus_admin.STAFF_HEADERS.intersection(keys) else None)
        if named and role:
            fields = {campus_admin.HEADERS.get(key) for key in keys} - {None}
            return role, bool(fields & ACCOUNT_ONLY or fields & set(campus_profiles.ROSTER_FIELDS))
    return None, False


def classify_upload(raw, filename):
    """What an uploaded table is, sheet by sheet, so that the one upload entry can send each part where it
    belongs: an account roster to the account import (it never goes to the knowledge library), a table of
    records to the record intake, the rest on to the review queue. Reads only; asks no model."""
    name = (filename or "").lower()
    if not name.endswith((".xlsx", ".xlsm", ".xls", ".csv")):
        return {"kind": "material", "sheets": [], "roster": None, "records": [], "reason": ""}
    try:
        book = list(sheets(filename, raw))
    except (ValueError, OSError, KeyError, TypeError) as error:
        return {"kind": "material", "sheets": [], "roster": None, "records": [],
                "reason": f"表格无法读取，按附件整理：{error}"[:200]}
    result = {"kind": "material", "sheets": [], "roster": None, "records": [], "reason": ""}
    day = today()
    for title, grid in book:
        found, columns = identify(grid)
        role, account_columns = roster_role(grid)
        # A roster that also lists phone numbers is still a roster; a bare list of contacts is a record table.
        roster = bool(role) and (not found or found == "contact" and account_columns)
        sheet = {"title": title, "kind": "material", "role": None, "records": None, "rows": 0, "reason": ""}
        if roster:
            sheet.update(kind="roster", role=role,
                         rows=max(sum(1 for row in grid if any(text(cell) for cell in row)) - 1, 0))
            result["roster"] = result["roster"] or {"sheet": title, "role": role, "rows": sheet["rows"]}
        elif found:
            sheet.update(kind="records", records=found, rows=len(rows_of_sheet(grid, found, columns, day)))
            result["records"].append({"sheet": title, "kind": found, "rows": sheet["rows"]})
        elif isinstance(columns, str):
            sheet["reason"] = columns
        result["sheets"].append(sheet)
    kinds = {sheet["kind"] for sheet in result["sheets"]}
    result["kind"] = ("mixed" if {"roster", "records"} <= kinds else "roster" if "roster" in kinds
                      else "records" if "records" in kinds else "material")
    return result


SUGGESTIONS = 6


def name_pattern(name):
    """「张*三」 matches 张X三 and 「张**」 any two characters after 张; an unmasked name only itself."""
    clean = re.sub(r"[＊✱×]", "*", text(name))
    if not 2 <= len(clean) <= 8:
        return ""
    return "^" + ".".join(re.escape(part) for part in clean.split("*")) + "$"


def suggest(db, row, department):
    """Students who may be the one a row names without a 学号."""
    pattern = name_pattern(row.get("name"))
    if not pattern:
        return []
    scope = row.get("scope") or {}
    return db.execute("SELECT person_id,login,name,department,class_name,major FROM ssap_roster_find(%s,%s,%s,%s,%s,%s)",
                      (pattern, scope.get("学院") or department or "", scope.get("班级") or "", scope.get("专业") or "",
                       scope.get("年级") or "", SUGGESTIONS)).fetchall()


def stage(db, *, kind, filename, marks, data_date, department, created_by, source=None, note="", automatic=False,
          operator="system"):
    """Match every row to a student by 学号, compare it with what is already on record, and store the
    change list. The same file staged again gives the list already made for it: ``(id, created)``."""
    source, marks = source or {}, [dict(row) for row in marks]
    digest = sha256(json.dumps([filename.rsplit(".", 1)[-1].lower(), [[row["locator"], row["evidence"]] for row in marks]],
                               ensure_ascii=False).encode()).hexdigest() if marks else ""
    if not marks:
        raise HTTPException(422, "没有读到任何数据行")
    kinds = sorted({row["field"] for row in marks})
    logins = sorted({row["login"] for row in marks if row["state"] != "invalid"})
    people = {row[1]: row for row in db.execute(
        "SELECT person_id,login,name,department,class_name,active FROM ssap_roster_lookup(%s)", (logins,)).fetchall()}
    ids = sorted({person[0] for person in people.values()})
    records = {row[:4]: row[4:] for row in db.execute(
        "SELECT person_id,field,term,item,value,attrs,data_date FROM ssap_records_of(%s,%s)", (ids, kinds)).fetchall()}
    contacts = {(row[0], row[1]): (row[2], row[3], row[4]) for row in db.execute(
        "SELECT person_id,channel,value,source,source_date FROM ssap_contacts_of(%s)", (ids,)).fetchall()}
    for row in marks:
        person = people.get(row["login"]) if row.get("login") else None
        if person:
            row["person_id"] = person[0]
        if row["state"] == "invalid":
            continue
        if not person:
            # No 学号 on the row: the name, masked or not, inside the college, class, major and grade the
            # row states. When the list itself names the college and the college has one student by that
            # name, that is the student and the record is written (2026-12-19, the owner: 不要让这些影响流程).
            # A list that names no college leaves its match for a person to confirm; several are listed.
            found = suggest(db, row, department) if not row.get("login") else []
            college = (row.get("scope") or {}).get("学院")
            if college:
                found = [one for one in found if one[3] == college]   # the list says the college: nobody else is offered
            if len(found) == 1 and college:
                person = (found[0][0], found[0][1], found[0][2], found[0][3], found[0][4], True)
                row.update(login=found[0][1], person_id=found[0][0], message=f"没有学号：名单注明{college}，学院内同名唯一")
            elif len(found) == 1:
                where = "，".join(part for part in (found[0][3], found[0][4] or found[0][5]) if part)
                row.update(state="unmatched", old_value=found[0][1],
                           message=f"没有学号，按姓名「{row.get('name', '')}」找到唯一候选：{found[0][2]}（{found[0][1]}）"
                                   + (f"，{where}" if where else "") + "；请确认")
                continue
            elif found:
                row.update(state="unmatched", message="没有学号，按姓名找到" + ("至少 " if len(found) >= SUGGESTIONS else "")
                           + str(len(found)) + " 个候选，请指定学号：" + "、".join(f"{one[2]} {one[1]}" for one in found))
                continue
            else:
                row.update(state="unmatched", message="学号不在学生账号里，或该学生没有所属学院" if row.get("login")
                           else "没有学号，按姓名也没有找到学生")
            continue
        person_id, _, name, college, _, active = person
        if not active:
            row.update(state="unmatched", message="学生账号已停用")
            continue
        notes = []
        if row.get("name") and not same(row["name"], name):
            notes.append(f"资料姓名「{row['name']}」与账号「{name}」不一致")
        if college and department and college != department:
            notes.append(f"学生所属学院为{college}")
        if row["field"] == "contact":
            current = contacts.get((person_id, row["item"]))
            row.update(state="new" if current is None else "same" if same(current[0], row["value"])
                       else "update" if takes(data_date, current[1:]) else "stale", old_value=current[0] if current else None)
            if row["state"] == "stale":
                notes.append(f"已有{current[2]}登记的{KINDS['contact']}（{current[1]}），这份资料没有覆盖")
        else:
            current = records.get((person_id, row["field"], row["term"], row["item"]))
            if current is not None:
                # Details only add, never remove (the owner's word, 2026-12-21): a later list that omits an
                # attribute or carries only the generic result keeps what the record already knows.
                default = SPECS.get(row["field"], {}).get("default", "")
                if default and row["value"] == default and current[0] not in ("", default):
                    row["value"] = current[0]
                row["attrs"] = {**dict(current[1] or {}), **dict(row.get("attrs") or {})}
            if current is None:
                row.update(state="new")
            elif same(current[0], row["value"]) and (current[1] or {}) == (row.get("attrs") or {}):
                row.update(state="same")
            elif current[2] is None or data_date >= current[2]:
                row.update(state="conflict" if current[2] == data_date else "update",
                           old_value=current[0], old_attrs=current[1])
            else:
                row.update(state="stale", old_value=current[0], message=f"已有{current[2]}的记录「{current[0]}」，这份资料没有覆盖")
            if row["state"] == "update" and data_date < (current[2] or data_date):
                row.update(state="stale")
        row["message"] = "；".join(notes + ([row["message"]] if row.get("message") and row["state"] in ("invalid", "stale", "unmatched") else []))
    payload = {"department": department or "", "kind": "document" if source.get("version_id") and source.get("from_text") else "workbook",
               "filename": filename[:300], "fingerprint": digest, "source": source, "data_date": data_date.isoformat(),
               "automatic": automatic, "created_by": created_by, "note": note[:2000], "operator": operator, "rows": marks}
    staged = db.execute("SELECT ssap_stage_records(%s)", (Jsonb(payload),)).fetchone()[0]
    return UUID(staged.split(":", 1)[1]), staged.startswith("new:")


def _candidates(db, ids):
    """Rows of these lists that wait for a person although no 学号 matched: a name with a candidate."""
    found = db.execute("""SELECT import_id, count(*) FROM campus_record_rows WHERE import_id=ANY(%s) AND state='unmatched'
                          AND message LIKE '%%候选%%' GROUP BY import_id""", (ids,)).fetchall() if ids else []
    return {row[0]: row[1] for row in found}


def _split(automatic, counts, candidates=0):
    """(waiting, skipped) of one list by the state of its rows."""
    waiting = sum(counts.get(name, 0) for name in ("new", "update", "conflict", "same"))
    rest = sum(counts.get(name, 0) for name in ("unmatched", "invalid"))
    return (waiting + rest, 0) if not automatic else (waiting + candidates, rest - candidates)


def _row_state(automatic, state, message):
    """What one row's state is called. In an unattended list a row nobody matched is a skip, unless
    the name does have a candidate: that row waits for a person."""
    if automatic and state in SKIPPED and "候选" not in (message or ""):
        return SKIPPED[state]
    return STATES.get(state, state)


def detail(db, import_id, state="", offset=0, limit=200):
    row = db.execute("""
        SELECT i.id, i.department, i.kind, i.filename, i.fingerprint, i.source, i.data_date, i.automatic, i.created_by,
               i.created_at, i.batch, i.status, i.note, i.counts, i.decided_by, i.decided_at, a.login AS creator,
               b.source AS batch_source, (SELECT count(*) FROM campus_student_records r WHERE r.import_id=i.id) AS written
        FROM campus_record_imports i JOIN accounts a ON a.id=i.created_by
        LEFT JOIN campus_profile_batches b ON b.id=i.batch WHERE i.id=%s""", (import_id,)).fetchone()
    if not row:
        raise HTTPException(404, "资料导入记录不存在")
    head = dict(zip(IMPORT_COLUMNS, row))
    head["counts"] = {name: count for name, count in db.execute(
        "SELECT state,count(*) FROM campus_record_rows WHERE import_id=%s GROUP BY state", (import_id,)).fetchall()}
    head["kinds"] = [name for (name,) in db.execute(
        "SELECT DISTINCT field FROM campus_record_rows WHERE import_id=%s ORDER BY field", (import_id,)).fetchall()]
    candidates = _candidates(db, [key]).get(key, 0)
    head["waiting"], head["skipped"] = _split(head["automatic"], head["counts"], candidates)
    head["rows"] = [dict(zip(ROW_COLUMNS, values), state_label=_row_state(head["automatic"], values[12], values[15]),
                         kind=KINDS.get(values[7], values[7]), restricted=values[7] in RESTRICTED)
                    for values in db.execute("""
        SELECT id,row_no,locator,evidence,person_id,login,name_in_source,field,term,item,value,attrs,state,old_value,old_attrs,message
        FROM campus_record_rows WHERE import_id=%s AND (%s='' OR state=%s) ORDER BY id LIMIT %s OFFSET %s""",
        (import_id, state, state, min(limit, 500), offset)).fetchall()]
    ticket = (head["source"] or {}).get("ticket_id")
    if ticket:
        material = db.execute("""
            SELECT t.status, t.material->>'title', t.version_id, v.state, v.category, x.ready,
                   EXISTS (SELECT 1 FROM campus_workbooks w WHERE w.ticket_id=t.id)
            FROM material_review_tickets t LEFT JOIN campus_versions v ON v.id=t.version_id
            LEFT JOIN LATERAL (SELECT ready FROM campus_dify_index x WHERE x.version_id=v.id LIMIT 1) x ON true
            WHERE t.id=%s""", (int(ticket),)).fetchone()
        if material:
            head["material"] = dict(zip(("status", "title", "version_id", "state", "category", "indexed", "workbook"), material))
            head["title"] = material[1]
    return head


def listing(db, status="", offset=0, limit=50):
    """Change lists, newest first, each with its three states apart: what waits for a person, what is
    on record already, and whether the source material is in the knowledge library."""
    rows = db.execute("""
        SELECT i.id, i.kind, i.filename, i.data_date, i.automatic, i.status, i.created_at, i.source->>'title',
               (SELECT jsonb_object_agg(state, n) FROM (SELECT state, count(*) AS n FROM campus_record_rows r
                         WHERE r.import_id=i.id GROUP BY state) s),
               (SELECT count(*) FROM campus_student_records r WHERE r.import_id=i.id),
               t.version_id, v.state, x.ready, i.source->>'sheet'
        FROM campus_record_imports i
        LEFT JOIN material_review_tickets t ON t.id=(i.source->>'ticket_id')::bigint
        LEFT JOIN campus_versions v ON v.id=t.version_id
        LEFT JOIN LATERAL (SELECT ready FROM campus_dify_index x WHERE x.version_id=v.id LIMIT 1) x ON true
        WHERE (%s='' OR i.status=%s) ORDER BY i.created_at DESC LIMIT %s OFFSET %s""", (status, status, min(limit, 200), offset)).fetchall()
    found = _candidates(db, [row[0] for row in rows])
    split = [_split(row[4], row[8] or {}, found.get(row[0], 0)) for row in rows]
    return [{"id": row[0], "kind": row[1], "filename": row[2], "data_date": row[3], "automatic": row[4], "status": row[5],
             "created_at": row[6], "title": row[7], "counts": row[8] or {}, "written": row[9],
             "waiting": split[index][0], "skipped": split[index][1],
             "material": None if row[10] is None else {"version_id": row[10], "state": row[11], "indexed": row[12]},
             "sheet": row[13]}
            for index, row in enumerate(rows)]


def history(db, person_id):
    """Every change made to one student's records, newest first, with what was there before."""
    return [dict(zip(("id", "field", "term", "item", "action", "old_value", "new_value", "old_attrs", "new_attrs",
                      "import_id", "data_date", "changed_at", "source"), row), kind=KINDS.get(row[1], row[1]),
               action_label="写入" if row[4] == "insert" else "更正")
            for row in db.execute("""
                SELECT c.id, c.field, c.term, c.item, c.action, c.old_value, c.new_value, c.old_attrs, c.new_attrs,
                       c.import_id, c.data_date, c.changed_at, i.filename
                FROM campus_record_changes c JOIN campus_record_imports i ON i.id=c.import_id
                WHERE c.person_id=%s ORDER BY c.id DESC LIMIT 500""", (person_id,)).fetchall()]


def withdraw(db, knowledge, version_id, operator):
    """Take a material out of the libraries once its facts are on record; the original stays as evidence."""
    if not db.execute("SELECT 1 FROM campus_versions WHERE id=%s AND state IN ('pending','published','archived')",
                      (version_id,)).fetchone():
        return False
    db.execute("SELECT pg_advisory_xact_lock(%s)", (campus_dify.INDEX_LOCK,))
    if knowledge:
        campus_indexing.retire(db, knowledge, version_id)
    operations.cancel_publication(db, db.execute("SELECT document FROM campus_versions WHERE id=%s", (version_id,)).fetchone()[0])
    changed = db.execute("""
        UPDATE campus_versions SET state='withdrawn' WHERE id=%s AND state IN ('pending','published','archived')""",
        (version_id,)).rowcount
    db.execute("DELETE FROM campus_dify_index WHERE version_id=%s", (version_id,))
    operations.audit(db, "record-intake-withdraw", str(version_id), operator)
    return bool(changed)


def read_sheets(raw, filename, data_date, kind="", sheet="", *, extra=None, agent=None, unread=None):
    """One result per sheet that reads as a kind of records, in the workbook's order: ``(kind, rows,
    title, mapping)``. The mapping is not None when the header's words came from the information Agent,
    who is asked about at most ``MAX_AGENT_ASKS`` sheets of one workbook. A sheet that does not read is
    named with its reason in ``unread`` and yields nothing."""
    if not 0 < len(raw) <= MAX_FILE:
        raise HTTPException(413, f"文件不能超过 {MAX_FILE // 1024 // 1024} MiB")
    unread = [] if unread is None else unread
    asked = 0
    try:
        for title, grid in sheets(filename, raw):
            if sheet and title != sheet:
                continue
            found, columns, mapping = identify(grid, extra) + (None,)
            why = columns if not found else ""
            if not found and agent is not None and asked < MAX_AGENT_ASKS:
                # The known words did not recognise it: the information Agent names the kind and the columns.
                for row in grid[:12]:
                    if any(normal(cell) in LOGIN_WORDS for cell in row):
                        asked += 1
                        guessed = agent(list(row))
                        if guessed:
                            # Only headers that are really on the sheet are kept from the mapping.
                            present = {normal(cell) for cell in row if normal(cell)}
                            guessed = guessed[0], {role: name for role, name in guessed[1].items() if normal(name) in present} \
                                if isinstance(guessed[1], dict) else {}
                            named, placed = forced_columns(grid, guessed[0], guessed[1])
                            if named:
                                found, columns, mapping = named, placed, guessed[1] or None
                            else:
                                why = placed
                        break
            if not found and kind in SPECS and kind != "contact":
                found, columns = forced_columns(grid, kind)
            if not found:
                unread.append(f"「{title}」{why or columns}")
                continue
            if kind and kind != found:
                unread.append(f"「{title}」识别为{KINDS[found]}，与指定的{KINDS.get(kind, kind)}不符")
                continue
            rows = rows_of_sheet(grid, found, columns, data_date)
            if not rows:
                unread.append(f"「{title}」没有数据行")
                continue
            unknown = unknown_columns(grid, columns)
            yield found, rows, title, mapping, unknown
    except HTTPException:
        raise
    except (ValueError, KeyError, OSError, TypeError) as error:
        raise HTTPException(422, f"文件无法读取：{error}") from None


def parse_workbook(raw, filename, data_date, kind="", sheet="", *, extra=None, agent=None):
    """The first sheet (or the named one) that reads as one kind of records: ``(kind, rows, sheet,
    mapping)``, or a 422 that names every sheet that did not read and why."""
    unread = []
    for found, rows, title, mapping, _unknown in read_sheets(raw, filename, data_date, kind, sheet, extra=extra, agent=agent, unread=unread):
        return found, rows, title, mapping
    if agent is None:
        raise HTTPException(422, "没有可识别的记录表：" + "；".join(unread) if unread else "文件里没有可读取的工作表")
    raise HTTPException(422, "没能识别这份表的类别和表头（" + "；".join(unread)[:200] + "），请核对表头：第一行应含「学号」和记录列（如获奖名称、课程、成绩、金额）")


def stage_material(db, ticket_id, data_date, kind="", sheet="", *, account_id, operator, automatic=False):
    """Stage the change list of an approved material: its stored workbook, or the table in its text."""
    source = db.execute("""SELECT title, category, version_id, body, filename, original, department, owner
                           FROM ssap_record_source(%s)""", (ticket_id,)).fetchone()
    if not source:
        raise HTTPException(404, "资料不存在或尚未审核通过")
    title, _, version_id, body, filename, original, department, owner = source
    origin = {"ticket_id": ticket_id, "title": (title or "")[:200], "version_id": version_id}
    note = f"来自已审核资料「{(title or '')[:120]}」"
    if original is not None:
        found, rows, title_, mapping = parse_workbook(original, filename or title or "资料.xlsx", data_date, kind, sheet,
                                                      extra=learned(db), agent=agent_schema)
        origin["sheet"] = title_
        if mapping:
            origin.update(kind=found, header_mapping=mapping)
        note += f"的工作表「{title_}」"
    else:
        # A table laid out in cells (the text of a workbook), or one that names the student before the 学号,
        # is read as a sheet is, the information Agent naming what the known words did not (and the
        # platform learning it); the rest keeps the reader for a list whose 学号 comes first.
        found, rows, mapping = spread_table((body or "").splitlines(), data_date, learned(db), title=title or filename or "")
        if found:
            if mapping:
                origin.update(kind=found, header_mapping=mapping)
        else:
            found, rows = table_rows(body, data_date)
            if not found and "|" not in body and re.search("名单|公示|结果|获奖|表彰|录取|入选|立项|结项|评定", title or ""):
                # A list a PDF shows one cell to a line: the information Agent says which line is which cell.
                found, rows, mapping = flat_table((body or "").splitlines(), data_date, title=title or filename or "")
                if found and mapping:
                    origin.update(kind=found, header_mapping=mapping)
        usable = [row for row in rows if row["state"] != "invalid"]
        if not found or len(usable) < 3:
            # Not a table the program can read. Nothing is guessed and no line of a student's record
            # goes to a model: the material is left to an administrator, who converts it to a table.
            raise HTTPException(422, "这份资料的正文里没有带学号的记录行" if len(re.findall(r"(?<!\d)\d{8,14}(?!\d)", body or "")) < 3 else
                                "这份资料的正文读不出记录行（需要一行一条记录、首行是含「学号」和记录列的表头），请转为表格后上传")
        origin["from_text"] = True
        note += "的正文"
    import_id, created = stage(db, kind=found, filename=(filename or title or "资料")[:300], marks=rows, data_date=data_date,
                               department=department or "", created_by=account_id or owner, source=dict(origin, kind=found),
                               note=note, automatic=automatic, operator=operator)
    return import_id, created, found


# ---- Administrative entry points -------------------------------------------------------------------

class Resolve(BaseModel):
    action: str = Field(pattern=r"^(match|accept|skip)$")
    login: str = Field(default="", max_length=40)


class Apply(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=MAX_ROWS)
    include_conflict: bool = False
    withdraw_source: bool = False


class FromMaterial(BaseModel):
    ticket_id: int
    data_date: str | None = None
    kind: str = ""
    sheet: str = ""


def _key(value):
    try:
        return UUID(value)
    except (ValueError, AttributeError):
        raise HTTPException(404, "资料导入记录不存在") from None


def _date(value, fallback):
    try:
        return date.fromisoformat(value) if value else fallback
    except (ValueError, TypeError):
        raise HTTPException(422, "资料日期应为 YYYY-MM-DD") from None


@router.get("")
def imports(status: str = Query("", pattern=r"^(pending|applied|dismissed)?$"), offset: int = Query(0, ge=0),
            ctx=campus_admin.admin_context):
    return listing(ctx[0], status, offset)


@router.post("/workbook")
def intake_workbook(file: UploadFile, data_date: str = "", kind: str = Query("", pattern=r"^(|[a-z_]+)$"),
                    sheet: str = Query("", max_length=80), ctx=campus_admin.admin_context):
    """Stage a workbook: what it holds, which students match, what would change. Nothing is written to a
    record until the list is confirmed. Every sheet that reads as one kind of records gets a change list
    of its own; the answer is the first list, with the others (``others``) and the sheets that did not
    read (``unread``) named beside it."""
    db, user = ctx
    raw = file.file.read(MAX_FILE + 1)
    if not raw:
        raise HTTPException(422, "文件为空")
    day = _date(data_date, today())
    name = file.filename or "资料.xlsx"
    department = campus_store.profile(db, user)["department"]
    unread, lists = [], []
    college = campus_store.profile(db, user)["department"]
    for found, rows, title, mapping, unknown in read_sheets(raw, name, day, kind, sheet, extra=learned(db), agent=agent_schema,
                                                            unread=unread):
        # Columns nobody gave a role to are not dropped silently: the queue asks the Agent what they are.
        for column in unknown:
            campus_unplaced.register(db, origin="record_column", filename=name, department=college, locator=f"工作表「{title}」",
                                     evidence=f"{column['header']}：" + " | ".join(column["values"]),
                                     seen={"headers": headers_of(raw, name, title) or [column["header"]], "sheet": title, "kind": found},
                                     reason=f"表里有一列「{column['header']}」没有任何角色（不是项目、结果、属性、学号、姓名、学期）",
                                     operator=user["login"])

        if len(lists) >= MAX_SHEETS:
            unread.insert(0, f"一次最多读取 {MAX_SHEETS} 个工作表，其余的没有读取")
            break
        import_id, created = stage(db, kind=found, filename=(file.filename or "资料")[:300], marks=rows, data_date=day,
                                   department=department, created_by=user["account_id"],
                                   source={"title": (file.filename or "资料")[:200], "sheet": title, "kind": found,
                                           **({"header_mapping": mapping} if mapping else {})},
                                   note=f"工作表「{title}」，识别为{KINDS[found]}" + ("，表头由信息 Agent 判定" if mapping else
                                                                                          "，由管理员指定类型" if kind else ""),
                                   operator=user["login"])
        campus_admin.audit(ctx, "record-intake-stage", import_id)
        lists.append(detail(db, import_id) | {"created": created})
    for reason in unread:
        title_ = reason.split("」", 1)[0].lstrip("「")
        campus_unplaced.register(db, origin="record_sheet", filename=name, department=college, locator=f"工作表「{title_}」",
                                 evidence=reason, seen={"headers": headers_of(raw, name, title_)},
                                 reason="这一页读不出记录表：" + reason.split("」", 1)[-1].lstrip("：: "), operator=user["login"])
    if not lists:
        # Nothing could be read here: the workbook is on the queue, and the page says so instead of refusing it.
        raise HTTPException(422, "已登记为待归置，Agent 处理中：" + "；".join(unread)[:200])
    first, *rest = lists
    waiting = lambda head: sum(head["counts"].get(name, 0) for name in ("new", "update", "conflict", "same", "unmatched", "invalid"))
    return first | {"others": [{"id": head["id"], "sheet": head["source"].get("sheet"), "kind": head["kinds"][0] if head["kinds"] else "",
                                "created": head["created"], "waiting": waiting(head)} for head in rest],
                    "unread": unread}


@router.post("/material")
def intake_material(item: FromMaterial, ctx=campus_admin.admin_context):
    """Stage the change list of a material that was already reviewed and filed."""
    db, user = ctx
    import_id, created, _ = stage_material(db, item.ticket_id, _date(item.data_date, today()), item.kind, item.sheet,
                                           account_id=user["account_id"], operator=user["login"])
    campus_admin.audit(ctx, "record-intake-stage", import_id)
    return detail(db, import_id) | {"created": created}


@router.post("/{import_id}/apply")
def apply(import_id: str, item: Apply, ctx=campus_admin.admin_context):
    """Write the confirmed rows. Stale, unmatched and unrecognised rows are never written here."""
    db, user = ctx
    key = _key(import_id)
    head = db.execute("SELECT status, source FROM campus_record_imports WHERE id=%s FOR UPDATE", (key,)).fetchone()
    if not head:
        raise HTTPException(404, "资料导入记录不存在")
    if head[0] != "pending":
        raise HTTPException(409, "这份资料没有待写入的行" if head[0] == "applied" else "这份资料已被忽略")
    states = "('new','same','update','conflict')" if item.include_conflict else "('new','same','update')"
    ids = item.ids or [row[0] for row in db.execute(
        f"SELECT id FROM campus_record_rows WHERE import_id=%s AND state IN {states} ORDER BY id", (key,)).fetchall()]
    if not ids:
        raise HTTPException(409, "没有可写入的行：请先处理未匹配的学号，或勾选「同日不一致也以这份为准」")
    result = db.execute("SELECT ssap_apply_records(%s,%s)", (key, Jsonb({
        "rows": [{"id": row_id} for row_id in ids], "operator": user["login"], "account_id": user["account_id"]}))).fetchone()[0]
    withdrawn = bool(item.withdraw_source and (head[1] or {}).get("version_id")
                     and withdraw(db, campus_dify.configuration(), head[1]["version_id"], user["login"]))
    campus_admin.audit(ctx, "record-intake-confirm", f"{import_id}:{result}")
    return detail(db, key) | {"result": result, "withdrawn": withdrawn}


@router.post("/{import_id}/dismiss")
def dismiss(import_id: str, ctx=campus_admin.admin_context):
    db, user = ctx
    changed = db.execute("""UPDATE campus_record_imports SET status='dismissed', decided_by=%s, decided_at=now()
                            WHERE id=%s AND status='pending'""", (user["account_id"], _key(import_id))).rowcount
    if not changed:
        raise HTTPException(409, "只有待确认的资料可以忽略")
    campus_admin.audit(ctx, "record-intake-dismiss", import_id)
    return {"dismissed": True}


@router.post("/{import_id}/rows/{row_id}")
def resolve(import_id: str, row_id: int, item: Resolve, ctx=campus_admin.admin_context):
    """An administrator settles one row the program could not: name its student, decide that this sheet
    is the one to keep, or drop it."""
    db, user = ctx
    key = _key(import_id)
    row = db.execute("""SELECT state, field, term, item, value, attrs FROM campus_record_rows
                        WHERE id=%s AND import_id=%s FOR UPDATE""", (row_id, key)).fetchone()
    if not row:
        raise HTTPException(404, "行不存在")
    state, field, term, item_name, value, attrs = row
    if state == "applied":
        raise HTTPException(409, "这一行已写入档案")
    if item.action == "match":
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,24}", item.login.strip()):
            raise HTTPException(422, "请填写文本学号")
        person = db.execute("SELECT person_id, active, name FROM ssap_roster_lookup(ARRAY[%s])", (item.login.strip(),)).fetchone()
        if not person or not person[1]:
            raise HTTPException(422, "学号不在学生账号里，或账号已停用")
        if field == "contact":
            current = db.execute("""SELECT c.value, c.source, c.source_date FROM ssap_contacts_of(ARRAY[%s]::bigint[]) c
                                    WHERE c.channel=%s""", (person[0], item_name)).fetchone()
            new_state = ("new" if not current else "same" if same(current[0], value)
                         else "update" if takes(today(), current[1:]) else "stale")
        else:
            current = db.execute("""SELECT value, data_date FROM campus_student_records
                                    WHERE person_id=%s AND field=%s AND term=%s AND item=%s""",
                                 (person[0], field, term, item_name)).fetchone()
            new_state = "new" if not current else "same" if same(current[0], value) else "update"
        db.execute("""UPDATE campus_record_rows SET person_id=%s, login=%s, state=%s, old_value=%s, message=''
                      WHERE id=%s""", (person[0], item.login.strip(), new_state, current[0] if current else None, row_id))
    elif item.action == "accept":
        if state not in ("stale", "conflict"):
            raise HTTPException(409, "只有「旧表」或「同日不一致」的行需要这条决定")
        db.execute("UPDATE campus_record_rows SET state='update', message='管理员决定以这份资料为准' WHERE id=%s", (row_id,))
    else:
        db.execute("UPDATE campus_record_rows SET state='skipped', message='管理员跳过' WHERE id=%s", (row_id,))
    if item.action in ("match", "accept"):
        # A list already written is open again as long as a row of it can now be written.
        db.execute("UPDATE campus_record_imports SET status='pending' WHERE id=%s AND status='applied'", (key,))
    campus_admin.audit(ctx, "record-intake-resolve", f"{import_id}:{row_id}:{item.action}")
    return detail(db, key) | {"resolved": row_id}


@router.get("/student/{person_id}")
def student_history(person_id: int, ctx=campus_admin.admin_context):
    return history(ctx[0], person_id)


@router.get("/{import_id}")
def one(import_id: str, state: str = Query("", pattern=r"^(|[a-z]+)$"), offset: int = Query(0, ge=0),
        limit: int = Query(200, ge=1, le=500), ctx=campus_admin.admin_context):
    return detail(ctx[0], _key(import_id), state, offset, limit)


# ---- The unattended run ----------------------------------------------------------------------------

STARTED = datetime.now(campus_store.CAMPUS_TIME)


def cutoff(db):
    """Approved materials before this moment are never read by the unattended run. The owner may set it;
    otherwise this is the first moment the intake ever recorded work, fixed for good. Processed tickets
    are excluded by ssap_record_candidates themselves, so this floor must not move forward as rounds run:
    taking the latest audit time used to skip every material approved in the same batch (2026-12-21)."""
    value = os.getenv("SSAP_RECORD_INTAKE_SINCE", "").strip()
    if value:
        return datetime.fromisoformat(value)
    first = db.execute("""SELECT min(recorded_at) FROM campus_audit
                          WHERE action IN ('record-import-automatic', 'record-import-staged', 'record-intake-skipped')""").fetchone()[0]
    return first.astimezone(campus_store.CAMPUS_TIME) if first else STARTED


def automatic(db):
    """Read one approved material filed since the cutoff, stage its change list and apply what the
    rules allow. One per round. What the rules do not cover stays for an administrator."""
    since = cutoff(db)
    ticket = db.execute("SELECT ticket_id FROM ssap_record_candidates(1, %s)", (since,)).fetchone()
    if not ticket:
        return False
    ticket_id = ticket[0]
    try:
        with db.transaction():
            import_id, created, kind = stage_material(db, ticket_id, today(), account_id=None, operator="record-intake",
                                                      automatic=True)
            if not created:
                return True
            # No session here, so the list's rows are hidden by row-level security: the function takes them
            # itself (it runs as the owner) and only writes what the unattended rules allow.
            result = db.execute("SELECT ssap_apply_records(%s,%s)", (import_id, Jsonb({
                "automatic": True, "operator": "record-intake"}))).fetchone()[0]
            logger.info("档案入库：资料 %s 的变更清单 %s，自动处理 %s", ticket_id, import_id, result)
    except HTTPException as error:
        # Not a table, or nothing a student can be matched to: say so once and do not read it again.
        db.rollback()
        db.execute("INSERT INTO campus_audit(action,target,operator) VALUES ('record-intake-skipped', %s, 'record-intake')",
                   (f"{ticket_id}: {error.detail}",))
    return True


def _one(connect):
    with connect() as db:
        return automatic(db)


LAST_EXPIRY = 0.0


def _expire(connect):
    """Once an hour: activities a week past are archived, those archived a year ago are removed."""
    global LAST_EXPIRY
    import time
    if time.time() - LAST_EXPIRY < 3600:
        return
    LAST_EXPIRY = time.time()
    with connect() as db:
        result = db.execute("SELECT ssap_activities_expire(%s)", (today(),)).fetchone()[0]
        db.commit()
        if result.get("archived") or result.get("removed"):
            logger.info("活动数据归档 %s 份，清理 %s 份", result["archived"], result["removed"])


async def run(stopped):
    if os.getenv("SSAP_RECORD_INTAKE", "on").strip().lower() in ("off", "false", "0", "no"):
        return
    from identity import connect
    while not stopped.is_set():
        try:
            await asyncio.to_thread(_expire, connect)
            worked = await asyncio.to_thread(_one, connect)
        except OperationalError:
            logger.warning("档案入库任务暂时无法连接 PostgreSQL")
            worked = False
        except Exception:  # noqa: BLE001 - logged with its trace; the next round reads on
            logger.exception("档案入库循环异常")
            worked = False
        try:
            await asyncio.wait_for(stopped.wait(), timeout=1 if worked else 30)
        except TimeoutError:
            continue
