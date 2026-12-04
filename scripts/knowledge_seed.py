"""Create fictional M1 documents; optionally import and publish to a DEMO instance."""
import argparse
from datetime import date
import json
from pathlib import Path

from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from campus_operations import Source, audit, import_files, publish, register
from identity import connect

SOURCE = "fictional-kb-fixtures"


def make_sample(root, today):
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise SystemExit("样例输出目录必须为空，避免覆盖现有资料。")
    data = []

    def item(name, suffix, title, term, body, role="student"):
        path = root / (name + "." + suffix)
        data.append({
            "file": path.name, "document": "sample-" + name, "source": SOURCE, "version": "v1",
            "title": "演示｜" + title, "category": "政策" if role == "student" else "工作资料",
            "keywords": [term], "publisher": "虚构信息学院（测试）", "audience": "仅测试环境",
            "department": "信息学院", "audience_roles": [role],
            "position": "辅导员" if role == "teacher" else "", "effective_on": today.isoformat(),
        })
        if suffix == "docx":
            doc = Document()
            doc.add_paragraph(body)
            doc.save(path)
        elif suffix == "xlsx":
            book = Workbook()
            book.active.title = "演示办事清单"
            book.active.append(["事项", "演示要求"])
            book.active.append([term, body])
            book.save(path)
        elif suffix == "pptx":
            show = Presentation()
            slide = show.slides.add_slide(show.slide_layouts[6])
            slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2)).text = body
            show.save(path)
        elif suffix == "pdf":
            pdf = PdfWriter()
            page = pdf.add_blank_page(400, 200)
            font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                     NameObject("/Subtype"): NameObject("/Type1"),
                                     NameObject("/BaseFont"): NameObject("/Helvetica")})
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 24 120 Td ({body}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = stream
            pdf.write(path)
        else:
            path.write_text(body, encoding="utf-8")

    item("internship", "docx", "实习证明办理", "实习证明", "仅为演示：实习证明需提交演示申请表 A 和单位确认单 B，示例办事入口由学校确认后补充。")
    item("calendar", "xlsx", "盖章预约表", "盖章预约", "示例演示馆每周三上午开放。")
    item("orientation", "pptx", "迎新说明", "迎新说明", "仅为演示：在示例报告厅领取活动材料。")
    item("exchange", "pdf", "Exchange sample", "exchange", "Fictional exchange guide: carry form EX01.")
    item("training", "md", "实验培训", "实验培训", "# 示例\n实验培训候场时间为下午两点。")
    item("library", "csv", "展柜预约", "展柜预约", "事项,操作\n展柜预约,带预约编号")
    item("campus", "json", "园区导览", "园区导览", '{"园区导览":"查看虚构路线图"}')
    item("teacher", "txt", "岗位督导演练", "岗位督导", "仅供辅导员演示：样例岗位督导编号为 STAFF-QA-735。", "teacher")
    (root / "manifest.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--load-demo", action="store_true", help="仅在演示数据库登记并发布")
    mode.add_argument("--stage-demo", action="store_true", help="仅在演示数据库登记待审资料")
    args = parser.parse_args()
    from campus_store import today
    data = make_sample(args.output, today())
    if args.load_demo or args.stage_demo:
        with connect() as db:
            if db.execute("SELECT 1 FROM campus_sources WHERE key=%s", (SOURCE,)).fetchone():
                raise SystemExit("此数据库已加载该组演示资料，请使用新建的演示实例。")
            register(db, Source(
                key=SOURCE, name="虚构学工测试资料", kind="人工补充", owner="演示管理员",
                homepage="https://example.invalid/", department="信息学院", cadence="仅测试"),
            )
            audit(db, "register-source", SOURCE, "demo-fixtures")
            import_files(db, args.output / "manifest.json", "demo-fixtures")
            for row in data if args.load_demo else []:
                publish(db, row["document"], row["version"])
                audit(db, "publish", row["document"] + ":" + row["version"], "demo-fixtures")
    print(f"已生成 {len(data)} 份虚构资料" + ("并发布到演示数据库。" if args.load_demo else
                                    "并登记为待审。" if args.stage_demo else "。"))


if __name__ == "__main__":
    main()
