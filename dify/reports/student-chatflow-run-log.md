# 学生统一问答 Chatflow 运行记录

应用：`智汇学工-学生统一问答`（advanced-chat），ID `7fd21722-0c59-4523-ae47-f45584edf9f4`。
**已发布版本**：`4b8fa250-62df-4300-983c-302a75c70b13` / `2026-12-07 11:45:30`（本轮 3 次发布：`c06df99f` 11:09 → envelope 版 → 本版）。
运行方式：`POST /console/api/apps/{id}/advanced-chat/workflows/draft/run`，SSE；以及真实 `POST /v1/chat-messages`（blocking）。
模型：`glm-5.4`（openai_api_compatible，无原生 function calling）；Embedding `bge-m3`；Rerank `bge-reranker-base`；全部 Ollama CPU。

> 2026-12-08 更新：实例的 LLM 已换为 `deepseek-flash`，学生问答已按新模型重新发布（`62e3b3af`）。本记录的数字是 `glm-5.4` 时期的结果，未用新模型复测；见 [llm-switch-deepseek.md](llm-switch-deepseek.md)。

## 图结构（19 节点 / 25 边）

```
start → qc (Question Classifier：唯一分类，8 类，memory window=3)
  ├ 1 activity → kr_activity ─┐
  ├ 2 policy   → kr_policy   ─┤
  ├ 3 service  → kr_service  ─┼→ agg_kr → fmt → llm → parse ───────────────┐
  ├ 4 career   → kr_career   ─┤                                           │
  ├ 8 other    → kr_other(四库)┘                                           │
  ├ 5 mixed    → pe_mixed (PE：只拆 sub_questions) → agent(v2, roster 绑定) → agent_parse ─┤
  ├ 6 clarify  → fixed_clarify (Code，不检索不调模型) ──────────────────────┤
  └ 7 personal → fixed_personal (Code，不检索不调模型) ─────────────────────┤
                                              agg_final(string) → final → answer(envelope)
```

Question Classifier 是**唯一**路由来源：`route` 取 `qc.class_label`，全图没有任何节点读 PE 的意图（PE 已不输出 `intent`）。

## 冻结题集结果（12 题，最终图）

| # | 问题 | 期望 | QC | status | 执行节点 | evidence | 耗时 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 奖学金评定标准是什么 | policy | policy | answered | kr_policy→llm | policy-schol | 20.9s |
| 2 | 请假超过三天找谁审批 | policy | policy | answered | kr_policy→llm | policy-leave | 25.3s |
| 3 | 周五宣讲会在哪 | career | career | answered | kr_career→llm | activity-jobf | 15.0s |
| 4 | 迎新志愿者什么时候培训 | activity | activity | answered | kr_activity→llm | activity-vol | 15.7s |
| 5 | 实习证明需要什么材料 | service | service | answered | kr_service→llm | service-inte | 15.0s |
| 6 | 学生证丢了怎么补 | service | service | answered | kr_service→llm | service-stud | 35.1s |
| 7 | 就业协议解约流程 | career | career | partial | kr_career→llm | career-agree | 23.7s |
| 8 | 暑期实习补贴多少 | career | career | answered | kr_career→llm | career-summe | 13.6s |
| 9 | 那个怎么办 | clarify | clarify | clarify | **fixed_clarify** | — | 4.1s |
| 10 | 我的奖学金申请到哪一步了 | personal | personal | no_evidence | **fixed_personal** | — | 9.4s |
| 11 | 食堂几点开门 | other | other | no_evidence | kr_other→llm | — | 24.5s |
| 12 | 实习证明怎么开还有周五宣讲会在哪 | mixed | mixed | **unavailable** | pe_mixed→agent | — | 26.1s |

**分类准确率 12/12。QC 与 route 100% 一致（第 8 题旧版 PE/QC 不一致的案例已消除）。六种状态覆盖 6/6**：answered / clarify / partial / conflict（新题 4）/ no_evidence / unavailable（第 12 题）。

第 12 题 `unavailable` 是**预期结果**：Agent 节点执行成功，但 glm-5.4 无法发起工具调用，`agent_parse` 按契约降级。见下文「Agent 节点」。

## 新增 10 题

| # | 新题 | QC | status | 说明 | 耗时 |
| --- | --- | --- | --- | --- | --- |
| 1 | 奖学金评定标准是什么，另外迎新志愿者什么时候培训 | mixed | unavailable | PE 拆出 2 个子问题；Agent 未能调工具 | 19.6s |
| 2 | 就业协议怎么解约，还有实习证明要什么材料 | mixed | unavailable | 同上 | 18.3s |
| 3 | 奖学金评定标准、迎新志愿者培训、学生证补办 | mixed | unavailable | **PE 正确拆出 3 个子问题**；Agent 输出合规 JSON：`sub_questions` 3 条、`status: unavailable`、`evidence_refs: []`、`pending_fields` 3 条 | 17.4s |
| 4 | 事假超过三天到底由谁最终审批 | policy | **conflict** | 两份现行资料（`policy-leave` vs `policy-leave-supp`）同范围口径冲突，**分列双方依据，不选边**，pending 指向教务处 | 18.8s |
| 5 | 我的国家励志奖学金申请到哪一步了 | personal | no_evidence | 不虚构状态 | 4.6s |
| 6 | 要交什么 | clarify | clarify | 一句话追问事项名称，零检索 | 5.6s |
| 7 | 学校附近哪家打印店便宜 | other | no_evidence | 四库检索后诚实拒答 | 21.7s |
| 8 | Agent 工具调用失败（=冻结题 12） | mixed | unavailable | 明确返回 unavailable，零引用 | 44.0s |
| 9 | 交换生申请要交什么 | service | no_evidence | 库里没有，不编造 | 9.7s |
| 10 | 多轮澄清：「那个怎么办」→「实习证明」 | clarify → **service** | clarify → answered | 第 2 轮引 `service-inte`。**修复前第 2 轮误分到 career**（QC 无对话记忆），开启 QC memory + 修正 service/career 边界后通过 | 4.1s + 15.7s |

多轮补充场景：

| 场景 | 第 2 轮 QC | 结果 |
| --- | --- | --- |
| 澄清后补「奖学金」（孤立词） | clarify | 仍澄清——缺动作（评定/申请/发放），合理 |
| 澄清后问全新问题「奖学金评定标准是什么」 | policy | answered，**不继承旧话题** |
| 答后追问「办理时限是多久」 | service | answered，LLM 节点有记忆，引对两份 |

## 必须验证项

| 测试 | 预期 | 结果 |
| --- | --- | --- |
| 简单问题不调用 Agent | 是 | ✅ 9 道简单/other 题执行节点均无 `agent`、无 `pe_mixed` |
| 混合问题 Agent 调用检索 Workflow | 是 | ⚠️ Agent 节点执行且工具已绑定（`dify_tool_names: ["student_material_retrieval"]`），但 glm-5.4 **未实际发起调用** |
| 两个子问题最多两次工具调用 | ≤2 | 无法计数（0 次调用）；Workflow 本身单次 1.0–3.7s 可用 |
| 三个子问题最多三次 | ≤3 | 同上 |
| 个人业务状态不虚构 | 是 | ✅ 固定文案，零引用 |
| 澄清问题不执行无意义检索 | 是 | ✅ 只跑 QC + Code |
| Agent 输出引用全部来自工具返回 | 是 | ✅ `agent_parse`：声称 answered/partial/conflict 但 `evidence_refs` 为空 → 降 `no_evidence`；`unavailable` → 清空引用 |
| 撤回资料不能作为有效引用 | 是 | ✅ 平台侧：`verified_sources()` 只放行 `campus_versions.id` 且当前 `allowed_ids` 内的；历史展示前重新 `allowed_ids(lock=True)`。**本轮未在 Dify 侧做撤回操作**（合成语料无平台记录） |
| 教师专用资料学生不可见 | 是 | ✅ 学生图 5 个 KR 节点与检索 Workflow 的 4 个 KR 均不含 staff 库（`build_graphs.py` 自检断言） |
| Agent 运行失败明确返回 unavailable | 是 | ✅ 冻结题 12、新题 1/2/3/8 |

## 性能对比

| 场景 | 改前 P50 / P95 | 改后 P50 / P95 | 串行模型调用 |
| --- | --- | --- | --- |
| 简单题（activity/policy/service/career/other） | 29.1s / 36.4s | 24.5s / 37.5s（最终图抽样 15.0s / 22.4s） | 3 次（PE+QC+LLM）→ **2 次**（QC+LLM） |
| clarify / personal | 14.9s / 15.4s | **4.6s / 9.3s** | 3 次 → **1 次**（QC） |
| mixed → Agent | — | 19.6s / 40.4s | QC + PE + Agent |

简单题的 Ollama CPU 推理波动大（13.6–39.1s），模型调用次数减少是确定性收益。Token：简单题约 2.9k/次（真实 Service API `usage`：prompt 1934 + completion 1032）。

## Agent 节点（v2）接入实证

| 步骤 | 结果 | 证据 |
| --- | --- | --- |
| 图 sync 时写入 `agent_binding: {binding_type: roster_agent, agent_id}` | ✅ Dify 自动创建 `WorkflowAgentNodeBinding` | composer GET：`binding.id=01a25017…`，`soul_lock: roster_agent_shared_version` |
| `agent_task` 中的 `{{#pe_mixed.sub_questions#}}` 自动派生 `previous_node_output_refs` | ✅ | `node_job.previous_node_output_refs[0].selector = ["pe_mixed","sub_questions"]` |
| 运行时 Agent 收到子问题 | ✅ | Agent 日志 `query`：`Previous node outputs: pe_mixed.sub_questions: ['实习证明怎么开', '周五宣讲会在哪']` |
| Agent backend / 沙箱 | ✅ 连通 | `agent_backend.status: succeeded`，`session_snapshot_persisted: true`，`runtime_support` 全部 supported |
| glm-5.4 通过结构化输出校验 | ❌ | 最小探针（1 个 string 输出、不调工具）也 `Exceeded maximum output retries (1)`；改为零 declared outputs 后成功 |
| glm-5.4 发起工具调用 | ❌ | Agent `text`：`"…I'll actually issue tool call now."`——把 tool call **当文本写出来**，未真正调用 |

**结论**：Agent 节点、roster 绑定、沙箱、Workflow Tool 绑定、结构化输出层全部按 Dify 设计工作；唯一阻断是 **glm-5.4 没有原生 function calling**（Dify 文档明确警告 OpenAI-compatible 模型的这一限制）。接入支持工具调用的模型后，mixed 分支无需改图即可工作。

Agent 使用记录：`/console/api/agent/01a2500b…/logs` → 每次 mixed 运行 1 条，`source = workflow:7fd21722:…:agent`。

## 迭代过程中的失败与修复（本轮）

| 现象 | 根因 | 修复 |
| --- | --- | --- |
| `parse_outputs` 读不到 `version_id`（open-issues C4） | Dify 1.20.0 KR 结果把元数据放在 **`metadata.doc_metadata`** 下，`score` 在 `metadata` 里，不是顶层 | `STUDENT_FMT` / `RETRIEVAL_NORMALISE` 兼容两种形态；Chatflow 现在每条 evidence 带真实 `version_id` |
| Service API 响应 `data` 为 `null` | 1.20.0 blocking 响应不含 Answer 节点变量 | Answer 节点输出 envelope；`parse_outputs` 解析 `answer` |
| Agent 节点 `Exceeded maximum output retries (1)` | glm-5.4 无法通过 JSON Schema 结构化输出 | declared outputs 清零，下游 Code 从 `text` 解析 JSON |
| 澄清后补充「实习证明」误分 career | QC 无对话记忆；career 类描述含「实习」 | QC `memory` 开启（window 3）；service/career 描述明确边界 |
| `route` 字段是整句类名 | `fmt` 读 `qc.class_name` | 改读 `qc.class_label` |
| Workflow Tool `icon` 422 | 需要 `{background, content}` 对象 | 修正 |
| 新建 Workflow 时 `POST /workflows/draft` 400 | `SyncDraftWorkflowPayload` 不接受 `environment_variables` | 只发 `graph + features` |
| 第二次 sync 409 `draft_workflow_not_sync` | 需带最新 `hash` | GET draft 取 `hash` 后再 POST |
| `verified_sources` 用 `UUID()` 校验 bigint 主键 | PR #12 遗留；旧测试用假 UUID 掩盖 | `_platform_version_id()`：正整数 |
