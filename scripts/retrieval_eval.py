"""Measure the Dify knowledge path on the frozen synthetic set (fictional documents and questions only).

Run where the platform code and its configuration are available, for example inside the app container of an
isolated instance that has Dify configured. Results are JSON lines; summarize them with retrieval_report.py.

    python scripts/retrieval_eval.py load tests/retrieval/corpus.json --phase 1
    python scripts/retrieval_eval.py ask tests/retrieval/questions_dev.json --out /tmp/dev.jsonl --repeat 3
    python scripts/retrieval_eval.py ask tests/retrieval/questions_dev.json --out /tmp/dev-gen.jsonl --generation
    python scripts/retrieval_eval.py crossbatch tests/retrieval/questions_dev.json
    python3 scripts/retrieval_report.py /tmp/dev.jsonl --labels 开发集

Dify's hit-testing API returns only the final score of one retrieval configuration, so `ask` sends the same
question, the same authorized markers and the same batches once per retrieval mode. Scores of different modes
are not on one scale: they are recorded side by side as a controlled comparison and never mixed.
"""
import argparse
from collections import Counter
from dataclasses import replace
import json
from pathlib import Path
import random
import re
import time

import campus_ai
import campus_dify
import campus_indexing
import campus_operations
import campus_store
import identity

MODES = ("bm25", "vector", "pool", "weighted", "rerank")
K = getattr(campus_dify, "TOP_K", 12)
BATCH = getattr(campus_dify, "BATCH", 50)
OPERATOR = "retrieval-eval"
DATA = Path(__file__).resolve().parent.parent / "tests" / "retrieval"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def scope_for(profile):
    return {"login": profile["login"], "role": profile["role"], "home": identity.HOME[profile["role"]],
            "department": profile["department"], "position": profile["position"], "insights": False}


def model_for(knowledge, mode):
    base = {"search_method": "hybrid_search", "top_k": K, "score_threshold_enabled": False}
    if mode == "bm25":
        return dict(base, search_method="full_text_search", reranking_enable=False)
    if mode == "vector":
        return dict(base, search_method="semantic_search", reranking_enable=False)
    if mode == "pool":
        return dict(base, reranking_enable=False)
    provider, embedding = knowledge.embedding()
    if mode == "weighted":
        return dict(base, reranking_enable=True, reranking_mode="weighted_score", weights={
            "weight_type": "customized", "vector_setting": {
                "vector_weight": 0.7, "embedding_provider_name": provider, "embedding_model_name": embedding},
            "keyword_setting": {"keyword_weight": 0.3}})
    return dict(base, reranking_enable=True, reranking_mode="reranking_model", reranking_model={
        "reranking_provider_name": knowledge.provider, "reranking_model_name": knowledge.model})


def stage_hits(knowledge, question, markers, mode, groups=None):
    """The platform's filter and grouping; one Dify request per group of markers."""
    hits = []
    for batch in groups or [markers[start:start + BATCH] for start in range(0, len(markers), BATCH)]:
        hits.extend((round(record["score"], 4), record["segment"]["document_id"]) for record in knowledge.request(
            "POST", "/retrieve", {"query": question, "retrieval_model": dict(model_for(knowledge, mode), metadata_filtering_conditions={
                "logical_operator": "or", "conditions": [
                    {"name": campus_dify.METADATA, "comparison_operator": "is", "value": marker} for marker in batch]})})["records"])
    return sorted(hits, reverse=True), len(groups) if groups else -(-len(markers) // BATCH)


def authorized(db, knowledge, scope):
    eligible = campus_store.materials(db, scope)
    rows = db.execute("""
        SELECT version_id, marker, document_id FROM campus_dify_index
        WHERE dataset_id = %s AND ready AND version_id = ANY(%s) ORDER BY version_id""",
        (knowledge.dataset, [row["id"] for row in eligible])).fetchall()
    by_id = {row["id"]: row for row in eligible}
    return (eligible, [str(marker) for _, marker, _ in rows],
            {str(document): by_id[version_id]["document"] for version_id, _, document in rows})


def rank_of(pairs, document, position=1):
    return next((n for n, pair in enumerate(pairs, 1) if pair[position] == document), None) if document else None


def index_rows(db, dataset):
    return [{"document": row[0], "version": row[1], "state": row[2], "ready": row[3], "requested_by": row[4],
             "error": row[5]} for row in db.execute("""
        SELECT v.document, v.version, v.state, i.ready, i.requested_by, i.last_error
        FROM campus_dify_index i JOIN campus_versions v ON v.id = i.version_id
        WHERE i.dataset_id = %s ORDER BY v.id, v.version""", (dataset,)).fetchall()]


def load(args):
    wanted = [item for item in read(args.corpus)["documents"] if (item["version"] == "v1") == (args.phase == 1)]
    # Documents of a category the platform does not index never get an index row.
    keys = {item["document"] + ":" + item["version"] for item in wanted if item["category"] in campus_dify.INDEXABLE}
    knowledge = campus_dify.configuration()
    with identity.connect() as db:
        source = read(args.corpus)["source"]
        if not db.execute("SELECT 1 FROM campus_sources WHERE key=%s", (source["key"],)).fetchone():
            campus_operations.register(db, campus_operations.Source.model_validate(source))
            campus_operations.audit(db, "register-source", source["key"], OPERATOR)
        for item in wanted:
            campus_operations.stage(db, campus_operations.Material.model_validate(item))
        for item in wanted:
            campus_operations.publish(db, item["document"], item["version"], OPERATOR)
    deadline = time.time() + 60 * len(wanted) + 180
    while time.time() < deadline:
        worked = campus_indexing.synchronize_one(knowledge)
        with identity.connect() as db:
            rows = [row for row in index_rows(db, knowledge.dataset) if row["document"] + ":" + row["version"] in keys]
        if len(rows) == len(wanted) and all(row["ready"] and not row["requested_by"] for row in rows) and not worked:
            break
        time.sleep(0 if worked else 1)
    else:
        raise SystemExit("索引未在限定时间内完成")
    print(json.dumps({"phase": args.phase, "indexed": len(rows), "ready": sum(row["ready"] for row in rows),
                      "published": sum(row["state"] == "published" for row in rows),
                      "errors": [row for row in rows if row["error"]][:5]}, ensure_ascii=False))


def check_facts(text, facts):
    flat = re.sub(r"\s+", "", text)
    return {"must_all": [fact for fact in facts["must_all"] if fact not in flat],
            "missing": [group for group in facts["groups"] if not any(fact in flat for fact in group)],
            "must_not": [fact for fact in facts.get("must_not", []) if fact in flat]}


def ask(args):
    corpus = read(args.corpus)
    questions = [item for item in read(args.questions)["questions"] if item["phase"] == args.phase
                 and (not args.only or item["id"] in args.only)]
    profiles = {profile["id"]: profile for profile in corpus["scopes"]}
    configured = campus_dify.configuration()
    knowledge = replace(configured, min_score=args.min_score) if args.min_score is not None else configured
    original = campus_dify.Knowledge.request
    counter = Counter()

    def counting(owner, method, path="", payload=None, **keywords):
        if path.startswith("/retrieve"):
            counter["retrieve"] += 1
        return original(owner, method, path, payload, **keywords)

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    campus_dify.Knowledge.request = counting
    try:
        with open(args.out, "a", encoding="utf-8") as stream:
            stream.write(json.dumps({"run": {
                "questions": Path(args.questions).name, "phase": args.phase, "repeat": args.repeat,
                "generation": args.generation, "top_k": K, "batch": BATCH, "min_score": knowledge.min_score,
                "rerank": f"{knowledge.provider}/{knowledge.model}" if knowledge.provider else "未配置（联调模式）",
                "embedding": "/".join(knowledge.embedding()), "dataset": str(knowledge.dataset)}}, ensure_ascii=False) + "\n")
            for item in questions:
                with identity.connect() as db:
                    eligible, markers, names = authorized(db, knowledge, scope_for(profiles[item["scope"]]))
                line = {key: item[key] for key in ("id", "kind", "question", "expected", "scope", "phase")}
                line.update(expected_version=item.get("expected_version", ""), authorized=len(markers))
                for mode in MODES:
                    hits, _ = stage_hits(knowledge, item["question"], markers, mode)
                    line[mode] = [[score, names[document]] for score, document in hits]
                line["rank"] = {mode: rank_of(line[mode], item["expected"]) for mode in MODES}
                line["kept"] = item["expected"] != "" and any(
                    document == item["expected"] and score >= knowledge.min_score for score, document in line["rerank"])
                seconds = []
                for _ in range(args.repeat):
                    counter.clear()
                    started = time.perf_counter()
                    with identity.connect() as db:
                        evidence = campus_dify.evidence(db, knowledge, eligible, item["question"])
                    seconds.append(round(time.perf_counter() - started, 3))
                line.update(seconds=seconds, requests=counter["retrieve"],
                            evidence=[[row["document"], row["version"]] for row in evidence],
                            excerpts={row["document"]: row["excerpt"][:400] for row in evidence})
                line["final"] = rank_of(line["evidence"], item["expected"], 0)
                line["wrong_version"] = sorted({version for document, version in line["evidence"]
                                                if document == item["expected"] and version != line["expected_version"]})
                line["forbidden"] = sorted(set(item.get("forbidden", ())) & {document for document, _ in line["evidence"]})
                if args.generation:
                    started = time.perf_counter()
                    result = campus_ai.answer(item["question"], scope_for(profiles[item["scope"]]), evidence)
                    line["answer"] = {"mode": result["mode"], "text": result["answer"], "seconds": round(time.perf_counter() - started, 3),
                                      "sources": [[source["document"], source["version"]] for source in result["sources"]]}
                    if item.get("facts"):
                        line["answer"]["facts"] = check_facts(result["answer"], item["facts"])
                stream.write(json.dumps(line, ensure_ascii=False) + "\n")
                stream.flush()
                print(item["id"], item["kind"], "final", line["final"], line["evidence"][:3], "seconds", seconds, flush=True)
    finally:
        campus_dify.Knowledge.request = original


def crossbatch(args):
    """Controlled measurement: the same rerank requests with the markers grouped into batches in different orders."""
    profiles = {profile["id"]: profile for profile in read(args.corpus)["scopes"]}
    knowledge = campus_dify.configuration()
    for item in read(args.questions)["questions"]:
        if item["phase"] != args.phase:
            continue
        with identity.connect() as db:
            _, markers, names = authorized(db, knowledge, scope_for(profiles[item["scope"]]))
        orders = {"version order": list(markers), "reversed": list(reversed(markers))}
        for seed in (1, 2, 3):
            random.Random(seed).shuffle(shuffled := list(markers))
            orders[f"shuffle {seed}"] = shuffled
        report = {}
        for label, order in orders.items():
            hits, requests = stage_hits(knowledge, item["question"], order, args.mode,
                                        [order[start:start + args.size] for start in range(0, len(order), args.size)])
            hits = [(score, names[document]) for score, document in hits]
            report[label] = {"top4": list(dict.fromkeys(document for _, document in hits))[:4],
                             "expected_rank": rank_of(hits, item["expected"]), "requests": requests,
                             "top_scores": [(document, score) for score, document in hits[:2]]}
        print(json.dumps({"id": item["id"], "question": item["question"], "authorized": len(markers), "mode": args.mode,
                          "expected": item["expected"], "orders": report}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("load", help="登记、发布并等待语料索引完成")
    command.add_argument("corpus")
    command.add_argument("--phase", type=int, choices=(1, 2), default=1)
    command = commands.add_parser("ask", help="逐题测量各检索阶段和平台结果")
    command.add_argument("questions")
    command.add_argument("--corpus", default=str(DATA / "corpus.json"))
    command.add_argument("--out", required=True)
    command.add_argument("--phase", type=int, choices=(1, 2), default=1)
    command.add_argument("--repeat", type=int, default=3, help="每题调用平台检索的次数（延迟统计）")
    command.add_argument("--generation", action="store_true", help="同时调用已配置的回答模型")
    command.add_argument("--min-score", type=float, help="覆盖 DIFY_MIN_SCORE（阈值校准用），不给则用实例配置")
    command.add_argument("--only", nargs="*", help="只运行这些题目编号")
    command = commands.add_parser("crossbatch", help="同一问题按不同分批顺序请求，比较结果是否漂移")
    command.add_argument("questions")
    command.add_argument("--corpus", default=str(DATA / "corpus.json"))
    command.add_argument("--phase", type=int, choices=(1, 2), default=1)
    command.add_argument("--size", type=int, default=BATCH)
    command.add_argument("--mode", default="rerank", choices=MODES)
    args = parser.parse_args()
    {"load": load, "ask": ask, "crossbatch": crossbatch}[args.command](args)


if __name__ == "__main__":
    main()
