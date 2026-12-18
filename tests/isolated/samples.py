"""Sample workbooks for the browser check of the account and record pages (tests/isolated/ui.cjs).

Run inside the test image:  python tests/isolated/samples.py  →  tests/isolated/samples/*.xlsx
"""
from pathlib import Path

from openpyxl import Workbook

HERE = Path(__file__).with_name("samples")
DEP = "信息学院"


def book(name, sheets):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, rows in sheets:
        sheet = workbook.create_sheet(title)
        for row in rows:
            sheet.append(row)
    path = HERE / (name + ".xlsx")
    workbook.save(path)
    return path


def main():
    HERE.mkdir(exist_ok=True)
    for old in HERE.glob("*.xlsx"):
        old.unlink()
    print(book("roster", [("名册", [["学号", "姓名", "学院", "班级"], ["2025000001", "测试甲", DEP, "测试2401"]])]))
    # A student on two lines of one sheet, and a sheet of records behind it that is not a roster.
    print(book("personal", [("个人信息", [["学号", "姓名", "学院", "年级", "手机号", "班级"],
                             ["2025000001", "测试甲", DEP, None, "13800000001", None],
                             ["2025000001", "测试甲", None, "2026", None, "测试2401"]]),
                ("获奖记录", [["学号", "姓名", "奖项名称"], ["2025000001", "测试甲", "光华奖学金"]])]))
    # One workbook, two record sheets behind a cover sheet.
    print(book("records", [("说明", [["本工作簿含获奖与成绩两张表"]]),
                ("获奖", [["学号", "姓名", "奖项名称"], ["2025000001", "测试甲", "光华奖学金"]]),
                ("成绩", [["学号", "姓名", "课程名称", "成绩"], ["2025000001", "测试甲", "高等数学", "90"]])]))


if __name__ == "__main__":
    main()
