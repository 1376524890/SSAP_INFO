"""Summarize retrieval evaluation results (pure standard library; runs anywhere).

    python3 scripts/retrieval_report.py before.jsonl after.jsonl --labels 修复前 修复后
    python3 scripts/retrieval_report.py dev.jsonl --labels 开发集

Input lines come from scripts/retrieval_eval.py `ask`. Percentages are not reported: every rate is given
with its numerator and denominator because the sample is small.
"""
import argparse
import json
from pathlib import Path
import statistics

MODES = {"bm25": "关键词", "vector": "向量", "pool": "候选池", "weighted": "加权", "rerank": "重排"}


def percentile(values, share):
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, round(share * len(ordered) + 0.5) - 1))]


def generated_ok(line):
    """The answer cites the expected source first, in the expected version, and states what the question asks for.
    Further sources are allowed as long as the expected source is not cited in another version."""
    answer = line["answer"]
    facts = answer["facts"]
    return (answer["mode"] == "generated" and bool(answer["sources"])
            and tuple(answer["sources"][0]) == (line["expected"], line["expected_version"])
            and all(version == line["expected_version"] for document, version in answer["sources"]
                    if document == line["expected"])
            and not facts["must_all"] and not facts["missing"] and not facts["must_not"])


def ratio(hit, total):
    return f"{hit}/{total}"


def metrics(lines):
    answerable = [line for line in lines if line["expected"]]
    refused = [line for line in lines if not line["expected"]]
    seconds = [value for line in lines for value in line["seconds"]]
    requests = [line["requests"] for line in lines]
    generated = [line for line in lines if line.get("answer", {}).get("facts")]

    def hit(mode, n=1):
        if mode == "final":
            return sum(1 for line in answerable if line["final"] is not None and line["final"] <= n)
        return sum(1 for line in answerable if line["rank"][mode] is not None and line["rank"][mode] <= n)

    def top(mode):
        return sum(line["rank"][mode] == 1 for line in answerable)

    correct = [max(hit[0] for hit in line["rerank"] if hit[1] == line["expected"]) for line in answerable]
    incorrect = [line["rerank"][0][0] for line in refused if line["rerank"]]
    return {
        "题目数（可回答／应拒答）": f"{len(lines)}（{len(answerable)}／{len(refused)}）",
        "候选池召回": ratio(sum(line["rank"]["pool"] is not None for line in answerable), len(answerable)),
        "关键词召回": ratio(sum(line["rank"]["bm25"] is not None for line in answerable), len(answerable)),
        "向量召回": ratio(sum(line["rank"]["vector"] is not None for line in answerable), len(answerable)),
        "重排后仍在前 12": ratio(sum(line["rank"]["rerank"] is not None for line in answerable), len(answerable)),
        "各阶段排第一（关键词／向量／加权／重排）": "／".join(ratio(top(mode), len(answerable)) for mode in ("bm25", "vector", "weighted", "rerank")),
        "重排后过阈值": ratio(sum(line["kept"] for line in answerable), len(answerable)),
        "最终 Top-1 命中": ratio(hit("final"), len(answerable)),
        "最终 Top-3 命中": ratio(hit("final", 3), len(answerable)),
        "应拒答题正确拒答": ratio(sum(not line["evidence"] for line in refused), len(refused)),
        "应拒答却返回资料": [line["id"] for line in refused if line["evidence"]],
        "引用错误版本": [line["id"] for line in lines if line["wrong_version"]],
        "返回无权资料": [line["id"] for line in lines if line["forbidden"]],
        "真实模型回答通过": f"{sum(generated_ok(line) for line in generated)}/{len(generated)}" if generated else "未运行",
        "真实模型回答耗时（中位数／P95，秒）": (
            f"{statistics.median(times):.1f}／{percentile(times, 0.95):.1f}"
            if (times := [line["answer"]["seconds"] for line in lines if "answer" in line]) else "未运行"),
        "真实模型暂不可用（超时或出错）": [line["id"] for line in lines if line.get("answer", {}).get("mode") == "unavailable"],
        "检索延迟中位数（秒）": round(statistics.median(seconds), 3),
        "检索延迟 P95（秒）": round(percentile(seconds, 0.95), 3),
        "Dify 检索请求（中位数／最大）": f"{statistics.median(requests):g}／{max(requests)}",
        "得分区间（应拒答最高分 ／ 正确资料最低分）": (
            f"{max(incorrect):.4f} ／ {min(correct):.4f}" if incorrect and correct else "—"),
    }


def cell(line, mode):
    rank = line["rank"][mode]
    if rank is None:
        return "—"
    score = next((hit[0] for hit in line[mode] if hit[1] == line["expected"]), None)
    return f"{rank}（{score}）"


def table(lines):
    print("| 编号 | 类型 | 问题 | 期望来源 | 关键词名次 | 向量名次 | 候选池名次 | 加权名次 | 重排名次（得分） | 过阈值 | 最终名次 | 引用来源（版本） | 延迟中位数（毫秒） |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for line in lines:
        cited = "、".join(f"{document}（{version}）" for document, version in line["evidence"]) or "拒答"
        kept = "—" if not line["expected"] else ("是" if line["kept"] else "否")
        print(f"| {line['id']} | {line['kind']} | {line['question']} | {line['expected'] or '无（应拒答）'} | "
              f"{cell(line, 'bm25')} | {cell(line, 'vector')} | {cell(line, 'pool')} | {cell(line, 'weighted')} | "
              f"{cell(line, 'rerank')} | {kept} | {line['final'] or '—'} | {cited} | {round(statistics.median(line['seconds']) * 1000)} |")


def answers(lines):
    rows = [line for line in lines if line.get("answer", {}).get("facts")]
    if not rows:
        return
    print("\n| 编号 | 回答模式 | 引用来源（版本） | 必须出现的要点缺失 | 要点组缺失 | 不应出现 | 通过 |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for line in rows:
        facts = line["answer"]["facts"]
        cited = "、".join(f"{document}（{version}）" for document, version in line["answer"]["sources"]) or "无"
        print(f"| {line['id']} | {line['answer']['mode']} | {cited} | {'、'.join(facts['must_all']) or '无'} | "
              f"{'；'.join('／'.join(group) for group in facts['missing']) or '无'} | {'、'.join(facts['must_not']) or '无'} | "
              f"{'是' if generated_ok(line) else '否'} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+")
    parser.add_argument("--labels", nargs="+", required=True)
    parser.add_argument("--compare", action="store_true", help="两个文件时输出逐题对比")
    args = parser.parse_args()
    if len(args.labels) != len(args.files):
        parser.error("--labels 与文件数量须一致")
    results = {}
    for label, path in zip(args.labels, args.files):
        lines = [json.loads(row) for row in Path(path).read_text(encoding="utf-8").splitlines() if row.strip()]
        results[label] = [line for line in lines if "id" in line]
        run = next((parsed["run"] for row in Path(path).read_text(encoding="utf-8").splitlines()
                    if row.strip() and "run" in (parsed := json.loads(row))), {})
        print(f"\n## {label}\n")
        print("运行信息：", json.dumps(run, ensure_ascii=False))
        table(results[label])
        answers(results[label])
        print("\n| 指标 | 数值 |")
        print("| --- | --- |")
        for key, value in metrics(results[label]).items():
            print(f"| {key} | {value} |")
    if args.compare and len(results) == 2:
        before, after = list(results.values())
        print(f"\n## 逐题对比（{args.labels[0]} → {args.labels[1]}）\n")
        print("| 编号 | 期望来源 | 最终名次 | 重排名次 | 引用来源（版本） |")
        print("| --- | --- | --- | --- | --- |")
        after_by_id = {line["id"]: line for line in after}
        for line in before:
            other = after_by_id.get(line["id"])
            if other:
                show = lambda row: "、".join(f"{d}（{v}）" for d, v in row["evidence"]) or "拒答"  # noqa: E731
                print(f"| {line['id']} | {line['expected'] or '无'} | {line['final'] or '—'} → {other['final'] or '—'} | "
                      f"{line['rank']['rerank'] or '—'} → {other['rank']['rerank'] or '—'} | {show(line)} → {show(other)} |")
        print("\n| 指标 | " + " | ".join(args.labels) + " |")
        print("| --- | --- | --- |")
        first, second = metrics(before), metrics(after)
        for key in first:
            print(f"| {key} | {first[key]} | {second[key]} |")


if __name__ == "__main__":
    main()
