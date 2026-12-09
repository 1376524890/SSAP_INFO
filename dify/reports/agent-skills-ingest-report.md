# 信息 Agent、Skills 与资料入库 Workflow 验证报告

记录日期：2026-12-07（第二轮追加「学生复杂问题 Agent」与「学生资料检索 Workflow Tool」）。实例：Dify 1.20.0 Community。

> 2026-12-08 更新：两个 roster Agent 已按 `deepseek-flash` 重新发布（第 5 版）。本报告的结论是 `glm-5.4` 时期的，未用新模型复测；见 [llm-switch-deepseek.md](llm-switch-deepseek.md)。

## 第二轮新增：学生复杂问题 Agent + 学生资料检索工具

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| Workflow 发布为 Tool | ✅ `student_material_retrieval` | `POST /workspaces/current/tool-provider/workflow/create` → `result: success`；provider `2fb0995d`，5 个 `llm` 参数 |
| 检索 Workflow 真实运行 | ✅ 4 类别 + 无依据 | 单次 1.0–3.7s；每条输出含 `version_id / document_id / title / score`；非法 category 在入口被拒 |
| 新建 roster Agent | ✅ `01a2500b` | `POST /agent`（`agent_soul` 被忽略）→ `PUT /agent/{id}/composer` 写 Soul → `POST /agent/{id}/publish` |
| Soul：4 Skills + 1 workflow tool，0 知识库 | ✅ | `config_skills` 4 个无 MISSING；`knowledge.sets: []`；`dify_tools: [workflow:student_material_retrieval]` |
| 不绑定教师库 | ✅ | 检索 Workflow 只连 4 个学生库；Agent 无知识库直连 |
| 对外访问 | ✅ 关闭 | 发布后 `enable_api/enable_site` 自动变 true，已显式关闭 |
| Community 版独立预览 | ❌ `agent_preview_unavailable` | 设计如此：仅由 Chatflow 节点调用 |
| Agent 节点 v2 接入 Chatflow | ✅ | 图 sync 自动创建 `WorkflowAgentNodeBinding`；`agent_task` 的 `{{#pe_mixed.sub_questions#}}` 派生 `previous_node_output_refs` |
| 运行时 backend / 沙箱 | ✅ | `agent_backend.status: succeeded`，`session_snapshot_persisted: true`——**上一轮「Sandbox 未配置」的阻碍已不存在** |
| glm-5.4 结构化输出 | ❌ | 最小探针（1 个 string 输出）也 `Exceeded maximum output retries (1)`；零 declared outputs 后成功 |
| glm-5.4 工具调用 | ❌ | 模型把 tool call 当文本写出（`"I'll actually issue tool call now."`）；Dify 文档已警告 OpenAI-compatible 模型的此限制 |
| Agent 日志 | ✅ | `GET /agent/01a2500b…/logs`，`source = workflow:7fd21722…:agent`，每条含注入的 `sub_questions` |
| 真实导出 | ✅ | `dify/apps/student-complex-agent.app.yaml`（`dify.roster-agent` v1，`app.yaml` sha256 `60136085…` 与 manifest 一致）；对应关系见 `dify/apps/student-complex-agent.md` |

**结论**：Dify 侧链路（Chatflow → Agent 节点 → roster Agent → 沙箱 → Workflow Tool 绑定）全部打通；唯一阻断是实例模型不支持原生 function calling。mixed 分支在当前实例按契约降级为 `unavailable`，接入支持工具调用的模型后无需改图。

## 结论（第一轮）

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| Skills 管理（workspace 级） | ✅ **可用，7/7 导入成功** | `POST /workspaces/current/skills/import` → 201 ×7；`GET /workspaces/current/skills` → `total: 7` |
| Human Input v2 节点 | ✅ **通过发布校验** | 资料入库 Workflow 发布 `result: success`，含 `human-input` 节点（version 2, `all_workspace_contacts`） |
| Contacts（审核人员） | ✅ 可用 | `GET /workspaces/current/human-input/v2/contacts` → 200，1 个 contact |
| Webhook 触发器 | ✅ 注册成功 | 资料入库 Workflow `triggers` → `trigger-webhook: enabled`，webhook_id `8jcHL_OG-Sf1XrgWiWz2VxtP` |
| Agent roster（新 Agents Beta） | ✅ **已创建并发布** | `智汇学工-校园信息 Agent` `01a24fc3`，3 个版本，最新 v3 |
| Agent Strategy 插件 | ✅ **已安装** `langgenius/agent@0.0.52` | `agent-providers` → `function_calling` + `ReAct` |

Agent 使用 **Agent Soul** 声明式配置（非画布 workflow）：`system_prompt` + `knowledge.sets`（5 个库，hybrid + rerank，staff 库 `role=teacher` 过滤）+ `config_skills`（7 个）。模型自动绑定 `glm-5.4`。写入路径：`PUT /agent/{id}/build-draft`（`ComposerSavePayload`，`save_strategy: save_to_current_version`）→ `POST /agent/{id}/publish`。

**对外访问已关闭**：`enable_api: false`（`POST /agent/{id}/api-enable`）、`enable_site: false`（`POST /apps/{backing_app_id}/site-enable`）。发布后两者默认为 true，必须显式关闭。

## 已导入的 Skills

| Skill | 用途 | Dify skill_id |
| --- | --- | --- |
| `policy-interpretation` | 校园政策识别与解读 | `01a24fad-0fd5-7e65-81b6-6174f0aea014` |
| `official-source-verification` | 官方来源核验（比对平台登记，不做网页搜索） | （列表中） |
| `activity-info-extraction` | 活动信息提取 | （列表中） |
| `service-guide-organization` | 办事资料整理 | （列表中） |
| `career-info-organization` | 就业信息整理 | （列表中） |
| `document-change-detection` | 新旧资料变化识别 | （列表中） |
| `document-quality-review` | 资料质量审核（只提建议） | （列表中） |

源文件：`dify/skills/<name>/SKILL.md`；打包：`dify/skills/<name>.skill`（zip，根目录 `SKILL.md`，YAML frontmatter `name` + `description`，遵循 Anthropic Skills 规范，Dify 1.20.0 `services/agent/skill_package_service.py` 校验）。

导入后 Dify 自动补 `metadata.display-name` 并把 frontmatter 规范化。

## 资料入库 Workflow

应用：`智汇学工-资料入库审核`，ID `6f31a960-f012-4d69-a7b0-73fbdf275bf2`，已发布。

```
trigger_webhook (平台提交: document_text, source_id)
  → pe_meta (Parameter Extractor: 10 字段)
  → validate (Code: 必填/日期格式/摘要长度/敏感信息)
  → guard (If-Else: valid?)
      ├─ ok    → review (Human Input v2: 表单 + 三动作 approve/needs_edit/reject, 3 天超时)
      └─ false → invalid_tpl (VALIDATION_FAILED)
  → decision (Code: 归一为 approved/needs_edit/rejected/validation_failed)
  → end (输出: source_id, decision, reviewer_note, problems, 元数据建议)
```

**边界**：Workflow 只输出**审核建议**。平台（FastAPI）消费 webhook 回调或轮询 run 结果后，写 PostgreSQL 审核记录，通过后才触发索引和正式发布。Dify 不直接写知识库。

### Human Input 配置

| 项 | 值 |
| --- | --- |
| 收件人 | `all_workspace_contacts`（当前 1 人：ssap-qa-admin） |
| 表单字段 | `reviewer_note`（paragraph）、`effective_confirm`（select：correct/unclear/expires_soon） |
| 动作按钮 | 同意入库（primary）/ 需修改后重审（default）/ 不通过（ghost） |
| 超时 | 3 天 |
| 调试通道 | email（需实例配置 SMTP 才能真发） |

**正式接入前需平台校验审核人身份**：Dify Contacts 只是工作区成员列表，不是学校身份系统。平台侧应在收到审核结果时核对 `__action_id` 来源的 contact 是否在平台授权的审核员名单内。

## 新 Agents Beta 使用边界

- 1 个 Agent 实例，`enable_api=false`、`enable_site=false`，无对外暴露
- 7 个 Skills 已绑定到该 Agent（`config_skills`）
- 5 个知识库已绑定，检索结果未经平台复核，**仅供内部整理建议，不作为学生/教师答复依据**
- 资料入库 Workflow 的 Human Input 只发给 workspace 成员（内部）

## 未完成项

1. ~~**Agent 对话实测**：Agent 已发布但未跑对话（`build-draft/apply` 返回 `agent_build_sandbox_not_found`，Sandbox 未配置；对话接口需 `enable_api`）。~~ **第二轮已解决**：Agent 节点 v2 在 Chatflow 内运行成功（backend `succeeded`，沙箱 `session_snapshot_persisted: true`）。Community 版无独立预览，Agent 只能经节点调用；glm-5.4 未能实际发起工具调用（模型能力限制，见上）。
2. **网页搜索 / OCR**：实例无此类插件，「官方来源核验」Skill 当前只比对平台登记信息。
3. **Human Input 端到端**：节点通过校验，未实际投递（需 SMTP；触发器执行依赖 Celery worker）。

## 隐私保护

按 2026-12-07 决定：开发阶段暂不评估出域与脱敏，插件按需安装。开发结束后统一评估。
