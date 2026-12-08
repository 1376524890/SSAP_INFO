# 学生复杂问题 Agent 的历史导出记录

本页记录初版配置。当前导入和绑定说明见 [Dify 导入说明](../README.md)。旧 YAML 与规范化 Skill 副本保留在历史提交 `a15db3f`。

Agent 导出文件 `student-complex-agent.app.yaml` 来自 Dify 1.20.0 **真实导出**（`GET /console/api/apps/9bde9284-…/export?include_secret=false`，format `dify.roster-agent` v1）。`app.yaml` 6716 字节，sha256 `601360851175b4b05ab81f99bf5fd49ab0f7e72b9b4335debce215fd983c4d3b`，与导出包内 `manifest.yaml` 记录一致。

> 该导出是 LLM 切换前的快照（`01a25025`，模型 `glm-5.4`）。实例自 2026-12-08 起只有 `deepseek-flash`，Agent 现行快照为 `01a253be-ce5c-7e94-b10a-af825cada148`（v5）；本文件尚未按新快照重新导出，重新导出后需同步更新上面的 sha256 与下表。见 [../reports/llm-switch-deepseek.md](../reports/llm-switch-deepseek.md)。

> Dify 的 Agent DSL **不内嵌 Skill 文件**：导出包把 Skill 作为独立条目（`s_00000N.zip`），`app.yaml` 里只保留 `file_id` 引用与 `hash`。下表记录每个引用对应的仓库源文件，导入时需另行添加。

## Agent 标识

| 项 | 值 |
| --- | --- |
| 名称 | 智汇学工-学生复杂问题 Agent |
| Agent ID | `01a2500b-add2-7320-9bfe-58d35dd69973` |
| backing app | `9bde9284-d42d-44de-a378-ac4426adfb3f` |
| 发布快照 | `01a253be-ce5c-7e94-b10a-af825cada148`（v5，2026-12-08）；导出文件对应 `01a25025-4c95-7363-bb89-23101412961e` |
| 模型 | `deepseek-flash` / `langgenius/openai_api_compatible`（2026-12-08 起；导出文件里是切换前的 `glm-5.4`） |
| 对外访问 | `enable_api: false`，`enable_site: false`（仅由学生 Chatflow 的 `agent` 节点内部调用） |
| 知识库 | **无**（`knowledge.sets: []`）——所有检索经 Workflow Tool |

## Skills（4 个，均为内嵌 `tool_file`）

Dify 导入时会把 SKILL.md **规范化**（去掉 frontmatter 的 `metadata.display-name`、标题改为 skill 名、描述精简），导出包里的是规范化后的版本。下表的 sha256 是 Dify 导出包内 zip 条目的哈希（`dify/skills/exported/<name>/SKILL.md` 是其解包内容，字节数与 zip 条目一一对应）；仓库 `dify/skills/<name>/SKILL.md` 是导入前的原始作者版本。

| 导出包条目 | Skill | zip 大小 | sha256（manifest） | 导出内容（规范化） | 导入源（作者版） |
| --- | --- | --- | --- | --- | --- |
| `s_000001.zip` | `policy-interpretation` | 576 | `5bd704042b8fa785fa24d535df3e448389d68341c0eca24d96dbde62ad754113` | `dify/skills/exported/policy-interpretation/SKILL.md` | `dify/skills/policy-interpretation.skill` |
| `s_000002.zip` | `activity-info-extraction` | 550 | `9d1e8d395629f01d892a73cd0e5a1a2ecc1f37b08e6dd502f4fc42e146cbf354` | `dify/skills/exported/activity-info-extraction/SKILL.md` | `dify/skills/activity-info-extraction.skill` |
| `s_000003.zip` | `service-guide-organization` | 547 | `f72a3bd6159e28cb3b7af4ad70608f18130555788cea419663076f1be9d39b38` | `dify/skills/exported/service-guide-organization/SKILL.md` | `dify/skills/service-guide-organization.skill` |
| `s_000004.zip` | `career-info-organization` | 549 | `d8d804092207c1800ddee03e37bbdd815839dec1a23a2527e112d9a7ccfa7a69` | `dify/skills/exported/career-info-organization/SKILL.md` | `dify/skills/career-info-organization.skill` |

四个 `.skill` 包与「校园信息 Agent」共用同一组已导入的 tool_file（`file_id` 相同），**未**绑定 `document-change-detection`、`document-quality-review`、`official-source-verification`（这三个属于资料审核场景，不属于学生问答）。

## Dify 工具（1 个）

| 导出字段 | 值 | 来源 |
| --- | --- | --- |
| `provider_type` | `workflow` | Workflow Tool |
| `provider_id` | `2fb0995d-306e-49fe-a9f7-8e29fa2f739a` | `智汇学工-学生资料检索工具`（Workflow app `cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a`，DSL `dify/apps/student-retrieval.app.yaml`） |
| `tool_name` | `student_material_retrieval` | 发布为工具时的 `name` |
| `credential_type` | `unauthorized` | Workflow Tool 不需要凭据 |
| `runtime_parameters` | `{}` | 5 个参数（query / category / department / position / role）均为 `llm` form，运行时由模型填写 |

## 在 Chatflow 中的引用

| 项 | 值 |
| --- | --- |
| 节点 | `7fd21722…` draft 节点 `agent`（`type: agent, version: "2", agent_node_kind: dify_agent`） |
| 节点数据 | `agent_binding: {binding_type: roster_agent, agent_id: 01a2500b…}`（`dify/apps/agent-binding.json`） |
| DB 绑定 | `WorkflowAgentNodeBinding 01a25017-f8ce-7473-8c6b-a172d21d4bbb`，`soul_lock: roster_agent_shared_version` |
| 节点任务 | `STUDENT_AGENT_TASK`（`build_graphs.py`），含 `{{#pe_mixed.sub_questions#}}` 引用 → 自动派生 `previous_node_output_refs` |
| declared outputs | 无（沿用 `glm-5.4` 时期的文本契约：下游 Code 节点从 `text` 解析 JSON；`deepseek-flash` 下结构化输出层未重新验证） |

## 导入步骤（其他工作空间）

1. `POST /console/api/apps/imports` 导入 `student-retrieval.app.yaml` → 发布 → `POST /workspaces/current/tool-provider/workflow/create` 发布为工具（`name: student_material_retrieval`，5 个 `llm` 参数）。
2. `POST /console/api/agent` 创建 Agent（`mode: agent`，`agent_soul` 会被忽略），再 `PUT /agent/{id}/composer` 写入 `app.yaml` 里 `agent_packages.agent_1.soul`，把 `dify_tools[0].provider_id` 改为第 1 步的新 tool provider id。
3. 逐个上传 4 个 `.skill`（`POST /workspaces/current/skills/import` 或 Agent 的「上传 skill.zip」），核对 `config_skills[].file_id/is_missing=false`。
4. `POST /agent/{id}/publish`；随后 `POST /agent/{id}/api-enable {enable_api:false}` 与 `POST /apps/{backing}/site-enable {enable_site:false}`（发布会把两者重新置为 true）。
5. 学生 Chatflow 导入时 `agent_binding.agent_id` 改为新 Agent id；draft sync 时 Dify 自动创建绑定。
