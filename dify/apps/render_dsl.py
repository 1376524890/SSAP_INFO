"""Render a Dify 1.20.0 ``app.yaml`` (DSL) from build_graphs.py output.

The file matches what ``GET /console/api/apps/{id}/export`` puts inside the
.difypkg zip (format_version 2, app DSL version 0.7.0). Keeping the DSL in the
repo as a generated artefact means it can be diffed and re-imported; the
sha256 printed by Dify's manifest.yaml is recorded in the run log for
reconciliation.
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_graphs import (  # noqa: E402
    FEATURES, maintenance_graph, validity_review_graph, STAFF_ENV_VARS, ingest_review_graph, insights_report_graph,
    staff_graph, staff_insights_graph, staff_retrieval_graph, student_graph, student_retrieval_graph, topic_analysis_graph,
    batch_review_graph, conversation_title_graph, table_schema_graph, wall_information_graph, wall_analysis_graph, authorized_data_graph, profile_query_graph,
    growth_portrait_graph, question_router_graph, portrait_schedule_graph, question_suggestions_graph,
)

APPS = {
    "portrait-schedule": ("成长档案更新调度", "workflow", "🗓️", "#ECFDF5", portrait_schedule_graph, None),
    "growth-portrait": ("学生成长画像", "workflow", "🌱", "#ECFDF5", growth_portrait_graph, None),
    "knowledge-maintenance": ("知识库归档与清理", "workflow", "📚", "#ECFDF5", maintenance_graph, None),
    "validity-review": ("资料有效期复核", "workflow", "📅", "#ECFDF5", validity_review_graph, None),
    "question-router": ("问题分流", "workflow", "🧭", "#E0F2FE", question_router_graph, None),
    "question-suggestions": ("热点选题", "workflow", "💬", "#FEF3C7", question_suggestions_graph, "suggestions"),
    "student-retrieval": ("学生资料检索工具", "workflow", "🔎", "#ECFDF5", student_retrieval_graph, None),
    "staff-retrieval": ("教师资料检索工具", "workflow", "🔎", "#ECFDF5", staff_retrieval_graph, None),
    "profile-query": ("个人档案查询", "workflow", "📋", "#E0F2FE", profile_query_graph, None),
    "authorized-data": ("授权查数工具", "workflow", "📊", "#ECFDF5", authorized_data_graph, None),
    "staff-insights": ("匿名统计查询工具", "workflow", "📊", "#DCFCE7", staff_insights_graph, None),
    "topic-analysis": ("专题研判工具", "workflow", "📈", "#DCFCE7", topic_analysis_graph, "insights"),
    "student-qa": ("学生统一问答", "advanced-chat", "🎓", "#E0F2FE", student_graph, "student"),
    "staff-assistant": ("教师工作助手", "advanced-chat", "🧑‍🏫", "#FEF3C7", staff_graph, "staff"),
    "ingest-review": ("资料入库审核", "workflow", "📥", "#EDE9FE", ingest_review_graph, "info"),
    "batch-review": ("混合资料归纳", "workflow", "📚", "#E0F2FE", batch_review_graph, "info"),
    "conversation-title": ("对话命名", "workflow", "💬", "#E0F2FE", conversation_title_graph, None),
    "wall-information": ("校园墙信息整理", "workflow", "📥", "#EDE9FE", wall_information_graph, None),
    "wall-analysis": ("校园墙态势研判", "workflow", "📈", "#ECFDF5", wall_analysis_graph, "insights"),
    "table-schema": ("表格字段识别", "workflow", "📋", "#E0F2FE", table_schema_graph, "info"),
    "scheduled-insights": ("定期态势研判", "workflow", "📈", "#DCFCE7", insights_report_graph, "insights"),
}


def render(key, bindings=None):
    name, mode, icon, background, builder, binding_key = APPS[key]
    name = f"智绘学工-{name}"
    meta = {"name": name, "mode": mode, "icon": icon, "icon_background": background,
            "description": name + "（Agent 调度联调）", "env_vars": STAFF_ENV_VARS if mode == "workflow" else []}
    entry = (bindings or {}).get(binding_key)
    if key in ("knowledge-maintenance", "validity-review", "batch-review", "conversation-title", "table-schema", "wall-information", "wall-analysis",
               "question-router", "growth-portrait", "question-suggestions"):
        meta["env_vars"] = []
    if key == "portrait-schedule":
        meta["env_vars"] = [STAFF_ENV_VARS[0], {"name": "DIFY_PORTRAIT_DISPATCH_TOKEN",
                            "value_type": "secret", "value": "", "description": "仅允许唤醒成长档案更新"}]
    if key == "ingest-review":
        meta["env_vars"] = [
            STAFF_ENV_VARS[0],
            {"name": "SSAP_INGEST_TOKEN", "value_type": "secret", "value": "",
             "description": "平台资料整理服务凭据"},
        ]
    graph = builder(entry) if binding_key else builder()
    for node in graph["nodes"]:
        data = node["data"]
        if data["type"] == "agent" and not (data.get("agent_binding") or {}).get("agent_id"):
            data.pop("agent_binding", None)
    # Workflow apps carry an empty features block; chat features only apply to advanced-chat.
    features = FEATURES if meta["mode"] == "advanced-chat" else {}
    doc = {
        "app": {
            "name": meta["name"], "description": meta["description"], "mode": meta["mode"],
            "icon": meta["icon"], "icon_background": meta["icon_background"], "icon_type": "emoji",
            "use_icon_as_answer_icon": False,
        },
        "dependencies": [{
            "type": "marketplace",
            "current_identifier": None,
            "value": {
                "marketplace_plugin_unique_identifier":
                    "langgenius/openai_api_compatible:0.0.87@f91aff12eb99ddf7a35c82403f25f086fd65391914c3f5d48ce6f702bc7274ef",
                "version": None,
            },
        }],
        "kind": "app",
        "site": {
            "chat_color_theme": None, "chat_color_theme_inverted": False, "copyright": None,
            "custom_disclaimer": "", "default_language": "zh-Hans", "description": None,
            "icon": meta["icon"], "icon_background": meta["icon_background"], "icon_type": "emoji",
            "input_placeholder": None, "privacy_policy": None,
            "show_workflow_steps": True, "title": meta["name"], "use_icon_as_answer_icon": False,
        },
        "version": "0.7.0",
        "workflow": {
            "conversation_variables": [],
            "environment_variables": [
                {"id": f"env-{v['name'].lower()}", "name": v["name"], "value_type": v["value_type"],
                 "value": v["value"], "description": v["description"]}
                for v in meta.get("env_vars", [])
            ],
            "features": features, "graph": graph, "rag_pipeline_variables": [],
        },
    }
    return doc, meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成或核对 Dify 1.20.0 应用 DSL")
    parser.add_argument("keys", metavar="APP", nargs="*", help="应用名，可选值为 " + "、".join(APPS))
    parser.add_argument("--check", action="store_true", help="核对现有文件")
    args = parser.parse_args()
    unknown = set(args.keys) - APPS.keys()
    if unknown:
        parser.error("未知应用：" + "、".join(sorted(unknown)))

    out_dir = Path(__file__).resolve().parent
    # Agent ids are workspace-private: the deployer writes agent-binding.json (gitignored)
    # before rendering into a target workspace. The committed DSLs carry no binding.
    binding_file = out_dir / "agent-binding.json"
    try:
        bindings = json.loads(binding_file.read_text(encoding="utf-8")) if binding_file.exists() else {}
    except ValueError:
        bindings = {}
    for key in (args.keys or APPS):
        doc, _ = render(key, bindings)
        text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=1000)
        target = out_dir / f"{key}.app.yaml"
        if args.check:
            if not target.exists() or target.read_text(encoding="utf-8") != text:
                raise SystemExit(f"{target.name} 与画布定义不一致")
        else:
            target.write_text(text, encoding="utf-8")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        print(f"{target.name} sha256={digest}")
