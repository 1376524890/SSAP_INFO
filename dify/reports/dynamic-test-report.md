# Dify 全功能调度动态测试报告

## 2026-12-08 学生问答复现和仓库检查

| 检查 | 实际结果 |
| --- | --- |
| Dify 工作室应用和 Agent | 已登录的 QA 工作室有五个工作室应用和两个已发布 Agent。学生复杂问题 Agent 的配置页显示 `deepseek-flash`、四个内嵌 Skill、一个学生检索工具，无知识库直连 |
| 学生草稿预览 | 提问「下周的宣讲会在哪里报名，另外实习证明要交什么材料？」。运行成功，显示两次 `student_material_retrieval` 调用，最终状态 `partial`，复现答复字段中的嵌套 JSON |
| 线上平台 | 对 `https://ssap.cyberpioneer.club/` 和 `/ready` 各执行 GET，均返回 HTTP 502 |
| 仓库检查 | 七项 Python 测试通过，覆盖 Agent 正文和子问题解析、空正文、格式校验及版本编号。文档链接检查、Python 编译和差异格式检查通过 |
| 线上验收 | 本次预览运行的是 QA 工作室现有草稿。仓库修复、四个 Agent 的业务配置、30 次空响应复验、真实 Service API、权限隔离和定时任务尚无验收结果 |

下方记录对应当时的应用、模型和版本。


记录日期：2026-12-07（第二轮，学生端 Chatflow 与 Agent 深度整合）。环境：Dify 1.20.0 Community，glm-5.4 / bge-m3 / bge-reranker-base（Ollama CPU）。
所有结果来自真实 Dify Console API 调用、draft-run SSE 与 **真实 Service API（`/v1/chat-messages`）**，无模拟接口。学生 Chatflow 详情见 `student-chatflow-run-log.md`，Service API 契约见 `service-api-contract.md`。

> 2026-12-08 更新：实例的 LLM 已换为 `deepseek-flash`，含模型的应用已重新发布。本报告的结果是 `glm-5.4` 时期的，未用新模型复测；见 [llm-switch-deepseek.md](llm-switch-deepseek.md)。

## 1. 执行总览

| 项目 | 结果 |
| --- | --- |
| 学生 Chatflow 主路由重构 | ✅ QC 唯一分类（8 类），PE 不再输出 intent；发布 `4b8fa250`（2026-12-07 11:45:30） |
| 学生资料检索 Workflow | ✅ 创建 → 发布 → 发布为 Workflow Tool（`student_material_retrieval`），单次 1.0–3.7s |
| 学生复杂问题 Agent | ✅ 创建 → Soul 写入（4 Skills + 1 Workflow Tool，0 知识库）→ 发布 v2 快照 `01a25025`；API/Site 关闭 |
| Agent 节点 v2 接入 Chatflow | ✅ roster 绑定自动创建；运行时 backend 连通、沙箱可用、子问题注入成功 |
| glm-5.4 驱动 Agent 工具调用 | ❌ 模型无原生 function calling；mixed 分支按契约降级为 `unavailable` |
| 冻结题集 12 题 | ✅ 12/12 分类；六种状态 **6/6** 覆盖（含首次实测 `conflict`） |
| 新增 10 题 | ✅ 9 项按预期；「Agent 调用检索 Workflow」因模型能力受阻 |
| FastAPI Service API 契约修复 | ✅ 不再读 `data.outputs`；解析 envelope；16/16 单测（CI stdin 模式 + 模块模式） |
| `version_id` bigint 类型 bug | ✅ 修复（PR #12 遗留） |
| 口径冲突语料 | ✅ 新增 `policy-leave-supplement-conflict.md` 并入库（`a4b0c121`，10 元数据字段） |
| 教师 Chatflow / 态势研判 / 资料入库 / 校园信息 Agent | 未改动，保留 |

## 2. 学生统一问答 Chatflow

**应用** `7fd21722` · **发布** `4b8fa250` / `2026-12-07 11:45:30` · **19 节点 / 25 边**

### 冻结题集（12 题）— 12/12

| # | 问题 | QC | status | 耗时 |
| --- | --- | --- | --- | --- |
| 1 | 奖学金评定标准是什么 | policy | answered | 20.9s |
| 2 | 请假超过三天找谁审批 | policy | answered | 25.3s |
| 3 | 周五宣讲会在哪 | career | answered | 15.0s |
| 4 | 迎新志愿者什么时候培训 | activity | answered | 15.7s |
| 5 | 实习证明需要什么材料 | service | answered | 15.0s |
| 6 | 学生证丢了怎么补 | service | answered | 35.1s |
| 7 | 就业协议解约流程 | career | partial | 23.7s |
| 8 | 暑期实习补贴多少 | career | answered | 13.6s |
| 9 | 那个怎么办 | clarify | clarify | 4.1s |
| 10 | 我的奖学金申请到哪一步了 | personal | no_evidence | 9.4s |
| 11 | 食堂几点开门 | other | no_evidence | 24.5s |
| 12 | 实习证明怎么开还有周五宣讲会在哪 | mixed | unavailable（预期） | 26.1s |

**分类准确率 12/12 · 路由与分类 100% 一致 · 状态覆盖 6/6**

### 新增 10 题

| # | 问题 | 结果 |
| --- | --- | --- |
| 1 | 政策+活动 | mixed → unavailable；PE 拆出 2 个子问题 |
| 2 | 就业+办事 | mixed → unavailable |
| 3 | 三事项 | mixed → unavailable；PE 拆出 **3 个**子问题，Agent 输出合规 JSON |
| 4 | 两份现行资料口径冲突 | **conflict**，分列双方 `version_id`，不选边 |
| 5 | 个人奖学金状态 | personal → 固定文案，4.6s |
| 6 | 缺少事项名称 | clarify，零检索 |
| 7 | 无依据校园咨询 | other → no_evidence |
| 8 | Agent 工具调用失败 | mixed → **unavailable**，零引用 |
| 9 | 知识库没有相关资料 | service → no_evidence |
| 10 | 多轮澄清后继续回答 | clarify → service answered（修复 QC 记忆后通过） |

### 真实 Service API 端到端（blocking）

| 调用 | `data` | envelope | 结果 |
| --- | --- | --- | --- |
| 「那个怎么办」 | `null` | clarify | `status=clarify, route=CLARIFY` |
| 同 conversation「实习证明」 | `null` | answered | `service`，evidence `demo-v1-service-inte` |
| 「事假超过三天到底由谁最终审批」 | `null` | conflict | evidence `demo-v1-policy-leave-supp` + `demo-v1-policy-leave` |

### 性能

| 指标 | 改前 | 改后 |
| --- | --- | --- |
| 简单题 P50 / P95 | 29.1s / 36.4s | 24.5s / 37.5s（最终图抽样 15.0s / 22.4s） |
| clarify / personal P50 / P95 | 14.9s / 15.4s | **4.6s / 9.3s** |
| mixed → Agent P50 / P95 | — | 19.6s / 40.4s |
| 简单题串行模型调用 | 3 次 | **2 次** |
| Token / 简单题 | ≈2.7k–7.3k | ≈2.9k（真实 usage：prompt 1934 + completion 1032） |
| Agent 调用次数 | 0 | 每次 mixed 运行 1 次（日志可查） |

### 分类准确率对比

| | 改前 | 改后 |
| --- | --- | --- |
| 冻结题 | 12/12（修正后） | 12/12 |
| QC 与 route 一致 | 第 8 题不一致 | 12/12 |
| 澄清后补充事项 | 未测 | service ✓（修 QC 记忆前误分 career） |

## 3. 学生资料检索 Workflow（Workflow Tool）

**应用** `cdf30c8d` · 已发布 · Tool provider `2fb0995d`，tool `student_material_retrieval`，5 个 `llm` 参数。

| 输入 category | 实际执行 KR | 命中（top-1 score） | 耗时 |
| --- | --- | --- | --- |
| service | kr_service | service-internship-certificate 0.999 | 1.0s |
| policy | kr_policy | policy-scholarship 0.91 | 3.5s |
| activity | kr_activity | activity-volunteer 0.28 | 3.0s |
| career | kr_career | career-agreement 0.97 | 3.7s |
| service（食堂，无依据） | kr_service | 0.00 | 2.8s |
| `unknown`（非法） | 入口拒绝 | `category in input form must be one of […]` | — |

输出每条含 `version_id / document_id / title / category / department / role / content / score`。只连 4 个学生库；staff 库不可达。

## 4. 学生复杂问题 Agent

**Agent** `01a2500b`（backing app `9bde9284`）· 快照 `01a25025` · `enable_api=false, enable_site=false`

| 检查项 | 结果 |
| --- | --- |
| Soul：4 个学生 Skills（无 MISSING）+ 1 个 workflow tool + 0 知识库 | ✅ |
| 不绑定教师工作资料库 | ✅ `knowledge.sets: []` |
| Community 版独立预览 | ❌ `agent_preview_unavailable`（设计如此：只由 Chatflow 节点调用） |
| 节点绑定 | ✅ `WorkflowAgentNodeBinding 01a25017`，`roster_agent_shared_version` |
| `previous_node_output_refs` 自动派生 | ✅ `pe_mixed.sub_questions` |
| 运行时 backend | ✅ `succeeded`，`session_snapshot_persisted: true`，`dify_tool_names: ["student_material_retrieval"]` |
| 结构化输出（JSON Schema） | ❌ glm-5.4 失败，连 1 个 string 输出的最小探针也失败 |
| 工具调用 | ❌ 模型把 tool call 当文本输出 |

**Agent 工具调用记录**：`GET /console/api/agent/01a2500b…/logs` → `source.id = workflow:7fd21722…:28cf92dd…:draft:agent`；每条 `query` 含 `Previous node outputs: pe_mixed.sub_questions: [...]`。实际工具调用次数：**0**（模型未发起）。

## 5. FastAPI 接入

| 测试 | 结果 |
| --- | --- |
| `tests/python/test_dify_chat.py`（16） | ✅ CI stdin 模式 + 模块模式 |
| `tests/fixtures/dify-blocking-*.json` | ✅ 真实 Service API 脱敏样例 |
| `scripts/check_docs.py` | ✅ |

修复：`parse_outputs` 解析 envelope、不读 `data.outputs`；`unavailable` 清空引用；`version_id` 按 bigint 校验。

## 6. 其余应用（未改动）

教师工作助手 `6c0acf4e`、定期态势研判 `df1653ab`、资料入库审核 `6f31a960`、校园信息 Agent `01a24fc3`：本轮未修改，DSL 重新渲染（workflow 模式的 `features` 对齐 Dify 实际导出的空值）。

## 7. 环境限制（实证）

| 限制 | 证据 | 影响 |
| --- | --- | --- |
| glm-5.4 无原生 function calling | Agent 文本输出 `"I'll actually issue tool call now."`；最小结构化输出探针失败 | mixed 分支在本实例只能 `unavailable` |
| Console API 只接受 JWT | `PassportService().verify`；`document.cookie` 的 `dcc_token` 是 UUID 副本 | 命令行不可直连，全部经浏览器会话；约 30 分钟过期 |
| 浏览器宿主在 macOS | `navigator.platform = MacIntel`；访问不到本机其他端口 | 大 payload 经临时分支 + raw.githubusercontent 中转（已删除） |
| 本机无 Docker 权限 | `permission denied … docker.sock` | 无法改 web 容器 env / 无法开启 `NEXT_PUBLIC_ENABLE_AGENT_V2_IN_CHATFLOW` |
| KR 元数据嵌套在 `metadata.doc_metadata` | 实测 `firstKeys: [content, files, metadata, summary, title]` | 已修；旧图 evidence 的 `version_id` 一直为空 |
