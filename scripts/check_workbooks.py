"""Run on real input files without copying them into the repository or logging cells."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import campus.workbook as workbook


def check(files):
    sheets = records = matches = 0
    for path in files:
        tables, skipped = workbook.parse(path.name, path.read_bytes())
        for table, links in zip(tables, workbook.links(tables), strict=True):
            assert len(table["records"]) == len(table["numbers"])
            assert table["header"] > 0
            assert all(n > table["header"] for n in table["numbers"])
            assert json.loads(json.dumps(table, allow_nan=False))["records"] == table["records"]
            for link in links:
                target = next(s for s in tables if s["name"] == link["target"])
                field = link["field"]
                keys = [workbook.label(r[target["headers"].index(field)]) for r in target["records"]]
                assert len(set(keys)) == len(keys)
                assert all(workbook.label(r[table["headers"].index(field)]) in set(keys)
                           for r in table["records"])
            sheets += 1
            records += len(table["records"])
            matches += len(links)
        print(f"{len(tables)} 张工作表，{len(skipped)} 张空表")
    return sheets, records, matches


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--expect", type=int, nargs=3, metavar=("SHEETS", "ROWS", "LINKS"))
    args = parser.parse_args()
    actual = check(args.files)
    print("工作表、记录、关联", actual)
    if args.expect and actual != tuple(args.expect):
        raise SystemExit("解析结果与核对数量不一致")
