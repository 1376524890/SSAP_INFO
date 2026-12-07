# 信息 Agent、Skills 与资料入库 Workflow 验证报告

记录日期：2026-12-07。实例：Dify 1.20.0 Community。

## 结论

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| Skills 管理（workspace 级） | ✅ **可用，7/7 导入成功** | `POST /workspaces/current/skills/import` → 201 ×7；`GET /workspaces/current/skills` → `total: 7` |
| Human Input v2 节点 | ✅ **通过发布校验** | 资料入库 Workflow 发布 `result: success`，含 `human-input` 节点（version 2, `all_workspace_contacts`） |
| Contacts（审核人员） | ✅ 可用 | `GET /workspaces/current/human-input/v2/contacts` → 200，1 个 contact |
| Webhook 触发器 | ✅ 注册成功 | 资料入库 Workflow `triggers` → `trigger-webhook: enabled`，webhook_id `8jcHL_OG-Sf1XrgWiWz2VxtP` |
| Agent roster（新 Agents Beta） | ⚠️ 路由可用，0 个 | `GET /agent` → 200，`total: 0` |
| **Agent Strategy 插件** | ❌ **缺失** | `GET /workspaces/current/agent-providers` → `[]` |

**Agent 实例化被阻断**：无 Agent Strategy 插件时 Agent 节点无法选择推理策略（ReAct / Function Calling 等）。安装 `langgenius/agent` 等策略插件后可解除。插件在本地 `plugin_daemon` 运行，安装本身不出域（见环境报告 §3）。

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

按任务要求：**只允许用于受控内部任务，禁止未经隔离验证向学生和教师开放**。当前状态：
- 0 个 Agent 实例，无对外暴露
- Skills 是workspace 级资源，未绑定到任何 Agent
- 资料入库 Workflow 的 Human Input 只发给 workspace 成员（内部）

## 未完成项

1. **Agent 实例**：需先安装 Agent Strategy 插件（用户授权），再创建 `智汇学工-校园信息 Agent` 并绑定 7 个 Skills。
2. **网页搜索 / OCR**：实例无此类插件，「官方来源核验」Skill 当前只比对平台登记信息，不做真实网页核验。
3. **Human Input 端到端**：节点通过校验，但未实际投递表单（需 SMTP 或 IM 配置，且触发器执行依赖 Celery worker，见态势研判报告）。
