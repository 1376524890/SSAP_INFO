#!/usr/bin/env python3
"""Deploy the rendered Dify graphs and Agent Souls from the command line.

Reuses the QA stack's console login (``dify_admin.py``: session cookies + CSRF,
credentials in a private 0600 file). No browser needed.

usage: dify_deploy.py <command> [args]
  graphs [key ...]          sync + publish the listed graphs (default: all)
  tool <app_id>             re-sync the Workflow Tool provider bound to app_id to the latest published version
  env <app_id>              write SSAP_API_BASE_URL / SSAP_DIFY_TOKEN / SSAP_DEPARTMENT on app_id and publish
  soul student|staff|info|insights   write the Agent Soul (prompt, temperature 0) and publish
  agents                    list roster agents with their published snapshot
  create-agent <key>        create the roster agent for key (staff / insights)
  tools                     list workflow tool providers
  publish <app_id>          publish the draft of app_id
  service-key <app_id> <name>   create a Service API key and store it privately under <name>
  status <app_id>           draft vs published version of app_id

Keys read from the SSAP project .env: DIFY_INSIGHTS_TOKENS (platform token for the HTTP nodes).
Secrets are written only to private files; this script prints ids and statuses only.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, "/home/marktom/ssap-qa-dify/scripts")
sys.path.insert(0, str(ROOT / "dify" / "apps"))

import dify_admin  # noqa: E402
from build_graphs import (FEATURES, STAFF_ENV_VARS, ingest_review_graph, insights_report_graph,  # noqa: E402
                          staff_graph, staff_insights_graph, staff_retrieval_graph, student_graph,
                          student_retrieval_graph, topic_analysis_graph, student_agent_soul, agent_soul,
                          STUDENT_AGENT_PROMPT, STAFF_AGENT_PROMPT, INFO_AGENT_PROMPT, INSIGHTS_AGENT_PROMPT)

STATE = Path(os.environ.get("DIFY_STATE_DIR", "/home/marktom/ssap-qa-dify"))
BINDING_FILE = ROOT / "dify" / "apps" / "agent-binding.json"

APPS = {
    "student": "7fd21722-0c59-4523-ae47-f45584edf9f4",
    "student-retrieval": "cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a",
    "staff": "6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7",
    "insights": "df1653ab-d93e-40c7-8ea7-aa14e59501e0",
    "ingest": "6f31a960-f012-4d69-a7b0-73fbdf275bf2",
}
AGENTS = {
    "student": "01a2500b-add2-7320-9bfe-58d35dd69973",
    "info": "01a24fc3-7fb5-7179-b8bc-92bb3e175fd0",
}
GRAPHS = {
    "student": lambda b: student_graph(b), "staff": lambda b: staff_graph(b),
    "student-retrieval": lambda b: student_retrieval_graph(), "staff-retrieval": lambda b: staff_retrieval_graph(),
    "staff-insights": lambda b: staff_insights_graph(), "topic-analysis": lambda b: topic_analysis_graph(b),
    "insights": lambda b: insights_report_graph(b), "ingest": lambda b: ingest_review_graph(b),
}
TOOL_APPS = {"student-retrieval": "cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a"}
SOUL_PROMPTS = {"student": STUDENT_AGENT_PROMPT, "staff": STAFF_AGENT_PROMPT, "info": INFO_AGENT_PROMPT,
                "insights": INSIGHTS_AGENT_PROMPT}


def console(method, path, body=None):
    dify_admin.ensure_login()
    status, payload = dify_admin.console(method, path, body)
    if status >= 400:
        raise SystemExit(f"{method} {path}: HTTP {status} {json.dumps(payload, ensure_ascii=False)[:300]}")
    return payload


def env(name, default=""):
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith(name + "="):
            return line.split("=", 1)[1].strip()
    return default


def load_bindings():
    if BINDING_FILE.exists():
        return json.loads(BINDING_FILE.read_text(encoding="utf-8"))
    return {}


def binding_for(key):
    data = load_bindings()
    entry = data.get(key) or {}
    if not entry.get("agent_id"):
        raise SystemExit(f"agent-binding.json 缺少 {key}；先运行 create-agent {key}")
    snapshot = entry.get("current_snapshot_id") or active_snapshot(entry["agent_id"])
    return {"binding_type": "roster_agent", "agent_id": entry["agent_id"], "current_snapshot_id": snapshot}


def active_snapshot(agent_id):
    composer = console("GET", f"/agent/{agent_id}/composer")
    return (composer.get("active_config_snapshot") or {}).get("id", "")


def save_binding(key, agent_id, snapshot=""):
    data = load_bindings()
    data[key] = {"binding_type": "roster_agent", "agent_id": agent_id, "current_snapshot_id": snapshot}
    BINDING_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def cmd_graphs(keys):
    for key in keys:
        app_id = APPS.get(key)
        if not app_id:
            created = find_app_by_name({"staff-retrieval": "智汇学工-教师资料检索工具", "staff-insights": "智汇学工-匿名统计查询工具",
                                        "topic-analysis": "智汇学工-专题研判工具"}.get(key, ""))
            if not created:
                created = create_app({"staff-retrieval": "智汇学工-教师资料检索工具", "staff-insights": "智汇学工-匿名统计查询工具",
                                       "topic-analysis": "智汇学工-专题研判工具"}[key], "workflow")
            app_id = APPS[key] = created
        binding = binding_for(key) if key in ("student", "staff", "ingest", "insights", "topic-analysis") else None
        graph = GRAPHS[key](binding)
        env_vars = [dict(v, value=env("DIFY_" + v["name"]) if v["name"] != "SSAP_API_BASE_URL" else platform_url())
                    for v in STAFF_ENV_VARS] if key not in ("student", "staff") else []
        result = deploy_graph(app_id, graph, env_vars, note=f"agent dispatch refactor: {key}")
        print(f"{key}: {result}")


def platform_url():
    # The FastAPI container's address on the Dify network (set in .env as SSAP_PLATFORM_URL).
    return env("SSAP_PLATFORM_URL", "http://172.31.250.17:8080")


def deploy_graph(app_id, graph, env_vars, note=""):
    draft = console("GET", f"/apps/{app_id}/workflows/draft")
    existing = {n["id"]: n for n in (draft.get("graph") or {}).get("nodes", [])}
    for node in graph["nodes"]:
        old = existing.get(node["id"])
        if old and node["data"].get("type") == "agent" and node["data"].get("agent_binding") and old["data"].get("agent_binding"):
            node["data"]["agent_binding"]["current_snapshot_id"] = old["data"]["agent_binding"].get("current_snapshot_id") or node["data"]["agent_binding"].get("current_snapshot_id")
    body = {"graph": graph, "features": FEATURES, "hash": draft.get("hash")}
    if env_vars:
        existing_env = {e["name"]: e for e in draft.get("environment_variables", [])}
        body["environment_variable_patch"] = {"environment_variables": [
            {"id": existing_env.get(v["name"], {}).get("id") or "env-" + v["name"].lower(), "name": v["name"],
             "value_type": v["value_type"], "value": v["value"], "description": v.get("description", "")} for v in env_vars],
            "deleted_environment_variable_ids": []}
    console("POST", f"/apps/{app_id}/workflows/draft", body)
    pub = console("POST", f"/apps/{app_id}/workflows/publish", {"marked_name": "", "marked_comment": note})
    return pub.get("version", "published")


def create_app(name, mode):
    created = console("POST", "/apps", {"name": name, "mode": mode, "icon_type": "emoji", "icon": "🧩", "icon_background": "#FFE4E6"})
    print(f"created app {name}: {created['id']}")
    return created["id"]


def find_app_by_name(name):
    if not name:
        return None
    page = 1
    while True:
        listing = console("GET", f"/apps?page={page}&limit=100")
        for item in listing.get("data", []):
            if item["name"] == name:
                return item["id"]
        if not listing.get("has_more"):
            return None
        page += 1


def cmd_tool(app_id):
    current = console("GET", f"/workspaces/current/tool-provider/workflow/get?workflow_app_id={app_id}")
    if not current or not current.get("workflow_tool_id"):
        created = console("POST", "/workspaces/current/tool-provider/workflow/create", {
            "workflow_app_id": app_id, "name": TOOL_NAMES[app_id], "label": TOOL_LABELS[app_id],
            "icon": {"background": "#ECFDF5", "content": "🔎"}, "description": TOOL_DESC[app_id],
            "parameters": [{"name": p, "description": d, "form": "llm"} for p, d in TOOL_PARAMS[app_id]], "privacy_policy": ""})
        print(f"created tool {TOOL_NAMES[app_id]}: {created.get('result')}")
        current = console("GET", f"/workspaces/current/tool-provider/workflow/get?workflow_app_id={app_id}")
    console("POST", "/workspaces/current/tool-provider/workflow/update", {
        "workflow_tool_id": current["workflow_tool_id"], "name": current["name"], "label": current["label"],
        "description": current["description"], "icon": current["icon"],
        "parameters": [{"name": p, "description": d, "form": "llm"} for p, d in TOOL_PARAMS[app_id]],
        "privacy_policy": current.get("privacy_policy") or "", "labels": []})
    after = console("GET", f"/workspaces/current/tool-provider/workflow/get?workflow_app_id={app_id}")
    print(f"tool {after['name']}: version={after.get('version')} synced={after.get('synced')}")


TOOL_NAMES = {"cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a": "student_material_retrieval"}
TOOL_LABELS = {"cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a": "学生资料检索工具"}
TOOL_DESC = {"cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a": "按类别检索四类学生资料（活动/政策/办事/就业）。只能引用返回的 version_id。"}
TOOL_PARAMS = {"cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a": [
    ("query", "需要检索的问题或子问题原文"), ("category", "知识类别：activity、policy、service、career 之一"),
    ("request_context_id", "平台签发的请求上下文标识，从任务说明中原样复制传入")]}


def cmd_env(app_id):
    vars_ = [{"name": "SSAP_API_BASE_URL", "value_type": "string", "value": platform_url(), "description": "平台 API（Dify 容器可达）"},
             {"name": "SSAP_DIFY_TOKEN", "value_type": "secret", "value": env("DIFY_INSIGHTS_TOKENS").partition(":")[0], "description": "平台只读统计 token"},
             {"name": "SSAP_DEPARTMENT", "value_type": "string", "value": env("DIFY_INSIGHTS_TOKENS").partition(":")[2], "description": "凭据对应院系"}]
    draft = console("GET", f"/apps/{app_id}/workflows/draft")
    existing = {e["name"]: e for e in draft.get("environment_variables", [])}
    console("POST", f"/apps/{app_id}/workflows/draft", {
        "graph": draft["graph"], "features": draft["features"], "hash": draft["hash"],
        "environment_variable_patch": {"environment_variables": [
            {"id": existing.get(v["name"], {}).get("id") or "env-" + v["name"].lower(), **v} for v in vars_],
            "deleted_environment_variable_ids": []}})
    pub = console("POST", f"/apps/{app_id}/workflows/publish", {"marked_name": "", "marked_comment": "env: platform URL + token"})
    print(f"env {app_id}: published {pub.get('version')}")


def cmd_soul(key):
    agent_id = load_bindings().get(key, {}).get("agent_id") or AGENTS.get(key)
    if not agent_id:
        raise SystemExit(f"unknown agent {key}; run create-agent first")
    composer = console("GET", f"/agent/{agent_id}/composer")
    soul = composer["agent_soul"]
    soul["prompt"]["system_prompt"] = SOUL_PROMPTS[key]
    soul["model"]["model_settings"] = dict(soul["model"].get("model_settings") or {}, temperature=0.0, max_tokens=4096)
    console("PUT", f"/agent/{agent_id}/composer", {"variant": "agent_app", "agent_soul": soul,
                                                    "save_strategy": "save_to_current_version", "version_note": f"{key} Agent: prompt + temperature 0"})
    pub = console("POST", f"/agent/{agent_id}/publish", {"version_note": f"{key} Agent: prompt + temperature 0"})
    snapshot = pub.get("active_config_snapshot_id", "")
    save_binding(key, agent_id, snapshot)
    print(f"soul {key}: published snapshot {snapshot}")


def cmd_agents():
    for item in console("GET", "/agent?page=1&limit=50").get("data", []):
        snap = active_snapshot(item["id"])
        print(f"{item['name']}: id={item['id']} active_snapshot={snap}")


def cmd_create_agent(key):
    names = {"staff": ("智汇学工-教师问答 Agent", "教师政策解读、工作资料检索、匿名统计与专题研判（仅由教师 Chatflow 内部调用）", "🧑‍🏫"),
             "insights": ("智汇学工-态势研判 Agent", "根据授权范围内匿名统计生成周期研判报告（由定期研判 Workflow 与专题研判工具调用）", "📈")}
    name, role, icon = names[key]
    created = console("POST", "/agent", {"name": name, "description": role, "role": role, "icon_type": "emoji", "icon": icon,
                                          "icon_background": "#FEF3C7", "agent_soul": agent_soul(SOUL_PROMPTS[key], workflow_tools=[], skills=[])})
    agent_id = created["id"]
    console("PUT", f"/agent/{agent_id}/composer", {"variant": "agent_app", "agent_soul": agent_soul(SOUL_PROMPTS[key], workflow_tools=[], skills=[]),
                                                    "save_strategy": "save_to_current_version", "version_note": "initial soul"})
    pub = console("POST", f"/agent/{agent_id}/publish", {"version_note": "initial"})
    save_binding(key, agent_id, pub.get("active_config_snapshot_id", ""))
    # Publish flips enable_api / enable_site on; keep the roster Agent internal.
    console("POST", f"/agent/{agent_id}/api-enable", {"enable_api": False})
    print(f"created {name}: id={agent_id} snapshot={pub.get('active_config_snapshot_id')}")


def cmd_tools():
    listing = console("GET", "/workspaces/current/tool-provider/workflow/tools") if False else None
    for app_id, name in TOOL_NAMES.items():
        try:
            current = console("GET", f"/workspaces/current/tool-provider/workflow/get?workflow_app_id={app_id}")
            print(f"{current['name']}: id={current.get('workflow_tool_id')} version={current.get('version')} synced={current.get('synced')}")
        except SystemExit as error:
            print(f"{name}: {error}")


def cmd_publish(app_id):
    pub = console("POST", f"/apps/{app_id}/workflows/publish", {"marked_name": "", "marked_comment": "manual publish"})
    print(f"published {app_id}: {pub.get('version')}")


def cmd_service_key(app_id, name):
    created = console("POST", f"/apps/{app_id}/api-keys", {})
    target = STATE / f".dify-svc-{name}.key"
    dify_admin.write_private(target, created["token"])
    print(f"service key {name}: id={created['id']} (token stored privately)")


def cmd_status(app_id):
    draft = console("GET", f"/apps/{app_id}/workflows/draft")
    pub = console("GET", f"/apps/{app_id}/workflows/publish")
    nodes = [n["data"]["title"] for n in (pub.get("graph") or {}).get("nodes", [])]
    print(f"{app_id}: draft={draft.get('updated_at')} published={pub.get('version')} nodes={len(nodes)}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        raise SystemExit(0)
    command, rest = args[0], args[1:]
    if command == "graphs":
        cmd_graphs(rest or list(GRAPHS))
    elif command == "tool":
        cmd_tool(rest[0])
    elif command == "env":
        cmd_env(rest[0])
    elif command == "soul":
        cmd_soul(rest[0])
    elif command == "agents":
        cmd_agents()
    elif command == "create-agent":
        cmd_create_agent(rest[0])
    elif command == "tools":
        cmd_tools()
    elif command == "publish":
        cmd_publish(rest[0])
    elif command == "service-key":
        cmd_service_key(rest[0], rest[1])
    elif command == "status":
        cmd_status(rest[0])
    else:
        print(__doc__)
