"""Report observed information Agent runtimes from the platform's review tickets."""
import argparse
from collections import Counter
from datetime import date
from math import ceil
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from identity import connect


def histogram(rows, key):
    values = sorted(item[key] for item in rows if item.get(key) is not None)
    p95 = str(values[ceil(.95 * len(values)) - 1]) if values else "暂无记录"
    counts = "，".join(f"{value} × {count}" for value, count in sorted(Counter(values).items()))
    print(f"- {key} 的 P95 为 {p95}。分布为 {counts or '暂无记录'}。缺少记录 {len(rows) - len(values)} 次。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=date.fromisoformat, help="北京时间起始日期，包含当日")
    args = parser.parse_args()
    with connect() as db:
        rows = db.execute("""
            SELECT DISTINCT ON (run_id) runtime_metrics, extraction_ok
            FROM material_review_tickets
            WHERE (%s::date IS NULL OR (submitted_at AT TIME ZONE 'Asia/Shanghai')::date >= %s::date)
            ORDER BY run_id, id DESC
        """, (args.since, args.since)).fetchall()
    metrics = [item for item, _ in rows]
    observed = sum(bool(item) for item in metrics)
    degraded = sum(not complete for _, complete in rows)
    count = len(rows)
    print("# 信息 Agent 运行统计\n")
    print(f"- 创建工单的运行 {count} 次，有运行指标 {observed} 次。")
    print(f"- 整理不完整 {degraded} 次，降级率 {degraded / count:.1%}。" if count else "- 暂无降级率样本。")
    print(f"- 达到轮次上限 {sum(bool(item.get('limit_reached')) for item in metrics)} 次，"
          f"运行超时 {sum(bool(item.get('timed_out')) for item in metrics)} 次。")
    histogram(metrics, "rounds")
    histogram(metrics, "llm_calls")


if __name__ == "__main__":
    main()
