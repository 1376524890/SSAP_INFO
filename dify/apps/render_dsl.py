"""Render a Dify 1.20.0 ``app.yaml`` (DSL) from build_graphs.py output.

The file matches what ``GET /console/api/apps/{id}/export`` puts inside the
.difypkg zip (format_version 2, app DSL version 0.7.0). Keeping the DSL in the
repo as a generated artefact means it can be diffed and re-imported; the
sha256 printed by Dify's manifest.yaml is recorded in the run log for
reconciliation.
"""
import hashlib
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_graphs import (  # noqa: E402
    FEATURES, INSIGHTS_ENV_VARS, STAFF_ENV_VARS, ingest_review_graph, insights_report_graph,
    staff_graph, student_agent_soul, student_graph, student_retrieval_graph,
)

APPS = {
    "student-qa": {
        "name": "智汇学工-学生统一问答",
        "description": "学生问答调度中心：Question Classifier（唯一分类，8 类）→ 分支 Knowledge Retrieval → LLM；"
                       "mixed → 学生复杂问题 Agent（通过 Workflow Tool 检索）；clarify/personal 固定答复不调用模型。"
                       "六种答复状态：answered/clarify/partial/conflict/no_evidence/unavailable。",
        "mode": "advanced-chat",
        "icon": "🎓", "icon_background": "#E0F2FE",
        "dify_app_id": "7fd21722-0c59-4523-ae47-f45584edf9f4",
        "graph": student_graph,
    },
    "student-retrieval": {
        "name": "智汇学工-学生资料检索工具",
        "description": "学生复杂问题 Agent 的检索工具：Start → If-Else 选类别 → Knowledge Retrieval（仅四个学生知识库）→ 规范化资料 → Output。"
                       "输出 version_id/document_id/title/category/department/role/content/score。",
        "mode": "workflow",
        "icon": "🔎", "icon_background": "#ECFDF5",
        "dify_app_id": "",
        "graph": student_retrieval_graph,
    },
    "staff-assistant": {
        "name": "智汇学工-教师工作助手",
        "description": "教师工作助手：政策与工作资料检索 + 匿名统计指标（只读 token）。",
        "mode": "advanced-chat",
        "icon": "🧑‍🏫", "icon_background": "#FEF3C7",
        "dify_app_id": "6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7",
        "graph": staff_graph,
        "env_vars": STAFF_ENV_VARS,
    },
    "scheduled-insights": {
        "name": "智汇学工-定期态势研判",
        "description": "每周定时或 Webhook 触发：调用平台匿名统计接口 → LLM 分析 → 结构化报告。数字只来自平台统计。",
        "mode": "workflow",
        "icon": "📈", "icon_background": "#DCFCE7",
        "dify_app_id": "df1653ab-d93e-40c7-8ea7-aa14e59501e0",
        "graph": insights_report_graph,
        "env_vars": INSIGHTS_ENV_VARS,
    },
    "ingest-review": {
        "name": "智汇学工-资料入库审核",
        "description": "平台提交资料 → 提取要素 → 字段校验 → Human Input 人工审核 → 输出审核建议。只提建议，不直接发布。",
        "mode": "workflow",
        "icon": "📥", "icon_background": "#EDE9FE",
        "dify_app_id": "6f31a960-f012-4d69-a7b0-73fbdf275bf2",
        "graph": ingest_review_graph,
    },
}


def render(key, agent_binding=None):
    meta = APPS[key]
    graph = meta["graph"](agent_binding) if key == "student-qa" else meta["graph"]()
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
            "input_placeholder": None, "privacy_policy": None, "prompt_public": False,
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
    out_dir = Path(__file__).resolve().parent
    binding_file = out_dir / "agent-binding.json"
    # The roster binding is created server-side (agent-composer API); its node
    # fields are kept next to the DSL so the rendered graph matches the published one.
    binding = json.loads(binding_file.read_text(encoding="utf-8")) if binding_file.exists() else None
    for key in (sys.argv[1:] or list(APPS)):
        doc, meta = render(key, binding if key == "student-qa" else None)
        text = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=1000)
        target = out_dir / f"{key}.app.yaml"
        target.write_text(text, encoding="utf-8")
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        print(f"{target.name}: {len(text)} bytes sha256={digest[:16]}… dify_app_id={meta['dify_app_id']}")
