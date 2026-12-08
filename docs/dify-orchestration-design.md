# 智汇学工 Dify 多场景调度设计

> 本文定义智汇学工各类 Dify 应用的职责、调度边界和验收要求。所有应用已在 Dify 1.20.0 实例上创建、测试并发布，DSL 见 `dify/apps/`，运行记录见 `dify/reports/`。

## 1. 设计目标与系统边界

Dify 是 AI 调度中心：问题分类、参数提取、向量检索、重排、答案生成、Agent 循环全部在 Dify 内完成。FastAPI 不重复实现任何 Dify 已提供的 AI 能力。

| 系统部分 | 负责 | 不负责 |
|---|---|---|
| Vue 前端 | 学生统一对话、教师工作台、历史、来源和原文入口 | 任何 AI 逻辑 |
| FastAPI | 登录认证、身份空间、院系岗位权限、会话归属映射、资料版本与审核发布、个人业务状态授权查询、统计匿名化、Dify API 安全代理、**最终引用与权限复核**、审计记录 | 分类、检索、重排、生成、Agent 循环 |
| PostgreSQL | 账号、权限、会话（含 Dify conversation 映射）、资料版本、来源、审核记录、匿名统计事件 | 知识向量 |
| Dify Chatflow | 学生问答、教师问答：多轮对话上下文、分类、检索、生成 | 身份、授权、资料发布 |
| Dify Workflow | 定时态势研判、资料入库审核（含 Human Input） | 直接写知识库、直接发布 |
| Dify Agent | 校园信息整理与审核建议（受控内部任务） | 对外服务 |
| Dify Knowledge Base | 5 个分类知识库，元数据过滤，hybrid + rerank | 平台授权判定 |

必须遵守的边界：

1. FastAPI 在调用 Dify 前确认当前账号、身份空间、院系、岗位和资料有效期；Dify 返回后**再次**按当前授权复核引用。
2. Dify 的 `user` 字段是按账号与应用隔离的随机 UUID（`dify_end_users.alias`），不传学号、姓名、登录名、角色或会话令牌。
3. 学生与教师使用**独立 Dify 应用**，防止跨身份共享对话上下文。
4. 对话历史以 FastAPI + PostgreSQL 为准；Dify 的 `conversation_id` 映射到 `conversations.dify_conversation_id`，用于让 Dify 维持多轮上下文。
5. 资料审核、发布、撤回和版本切换由平台执行；Dify 的任何输出都是待审核建议。
6. 教师研判只使用平台已匿名化、已做小样本处理的数据；不向 Dify 发送学生姓名、学号、个人对话或可识别明细。
7. 新 Agents Beta 只用于受控内部任务；`enable_site` 和 `enable_api` 默认关闭。

## 2. Dify 应用划分

| 名称 | 类型 | 输入 | 输出 | Dify ID |
|---|---|---|---|---|
| 智汇学工-学生统一问答 | Chatflow (advanced-chat) | `sys.query`（学生问题） | Answer 节点输出 JSON envelope：answer + status / route / pending_fields / evidence | `7fd21722` |
| 智汇学工-学生资料检索工具 | Workflow → Workflow Tool | query / category / department / position / role | items（每条 version_id / document_id / title / score…） | `cdf30c8d` |
| 智汇学工-学生复杂问题 Agent | Agent (roster) + 4 Skills + 1 Workflow Tool | Chatflow `agent` 节点的任务与 `sub_questions` | text（JSON：answer / status / pending_fields / evidence_refs） | `01a2500b` |
| 智汇学工-教师工作助手 | Chatflow (advanced-chat) | `sys.query` | answer + status / citations / metrics / evidence | `6c0acf4e` |
| 智汇学工-定期态势研判 | Workflow，schedule + webhook trigger | 平台匿名统计（HTTP） | report_md / trends / to_verify / suggestions / metrics_used | `df1653ab` |
| 智汇学工-资料入库审核 | Workflow，webhook trigger + Human Input v2 | document_text / source_id | decision / reviewer_note / 元数据建议 | `6f31a960` |
| 智汇学工-校园信息 Agent | Agent (roster) + 7 Skills + 5 KB | 资料正文（内部） | 整理 / 核验 / 审核建议 | `01a24fc3` |

知识库（Classic，bge-m3 + bge-reranker-base，hybrid_search，top_k 8）：学校政策、校园活动、校园办事、就业实习、教师工作资料。每库 10 个元数据字段：`source_id` `document_id` `version_id` `department` `audience` `role` `effective_on` `expires_on` `publish_status` `ssap_version`。

### 为什么问答使用 Chatflow

学生和教师的多轮追问需要上下文（「那个怎么办」→ 澄清 → 用户补充事项名称 → 回答）。Chatflow 由 Dify 维护对话上下文和消息历史；FastAPI 只保存归属映射和审计。这避免平台自行拼接历史再喂给模型。

Workflow 用于无对话状态的后台任务（态势研判、资料审核）。两者通过 Dify 原生能力分工，不在 FastAPI 里重复实现。

## 3. 平台总调度流程

~~~mermaid
flowchart TD
    A["学生或教师提交问题"] --> B["FastAPI：登录会话和身份空间校验"]
    B --> C["FastAPI：取 dify_end_users 别名 + dify_conversation_id 映射"]
    C --> D{"身份"}
    D -->|学生| E["Dify 学生 Chatflow"]
    D -->|教师| F["Dify 教师 Chatflow"]
    E --> G["QC 唯一分类 → 分支 KR → LLM；mixed → Agent 节点 → Workflow Tool；clarify / personal 固定答复"]
    F --> H["QC 分类 → 政策/工作资料 KR 或 HTTP 统计 → LLM → Answer"]
    G --> I["FastAPI：解析 status / citations"]
    H --> I
    I --> J["FastAPI：按 allowed_ids 复核每个 version_id"]
    J -->|全部无权| K["降为 no_evidence"]
    J -->|有授权引用| L["保留授权 sources"]
    K --> M["PostgreSQL 保存历史 + dify_conversation_id"]
    L --> M
    M --> N["返回前端"]
~~~

## 4. 学生统一问答 Chatflow

Question Classifier 是**唯一**路由来源；Parameter Extractor 只在 `mixed` 分支运行，只拆 `sub_questions`，不输出意图。发布版本 `4b8fa250`（2026-12-07 11:45:30）。

### 4.1 图结构（19 节点 / 25 边）

~~~mermaid
flowchart LR
    S[start] --> QC[Question Classifier<br/>8 类 · memory=3]
    QC -->|activity| KRA[KR 活动库]
    QC -->|policy| KRP[KR 政策库]
    QC -->|service| KRS[KR 办事库]
    QC -->|career| KRC[KR 就业库]
    QC -->|other| KRO[KR 四库]
    KRA & KRP & KRS & KRC & KRO --> AGGK[合并检索] --> FMT[Code 格式化证据] --> LLM[LLM 基于证据作答] --> P[Code 解析]
    QC -->|mixed| PE[PE 只拆 sub_questions] --> AG[Agent 节点 v2<br/>roster：学生复杂问题 Agent] --> AP[Code 归一化]
    AG -.->|Workflow Tool| RT[学生资料检索工具] -.-> AG
    QC -->|clarify| FC[Code 固定澄清]
    QC -->|personal| FP[Code 固定答复]
    P & AP & FC & FP --> AGGF[Variable Aggregator<br/>string] --> FIN[Code 最终答复] --> ANS[Answer<br/>JSON envelope]
~~~

### 4.2 分类与分支

| 分支 | 触发 | 处理 | 答复状态 |
|---|---|---|---|
| activity / policy / service / career | QC | 检索对应单库 → LLM | answered / partial / conflict / no_evidence |
| other | QC | 四库通用检索 → LLM，只有证据明确支持才 answered | answered / no_evidence |
| mixed | QC | PE 拆 ≤3 个子问题 → Agent 节点（roster）→ Workflow Tool 逐个检索 → 归一化 | answered / partial / conflict / no_evidence / unavailable |
| clarify | QC | 固定追问事项名称，**不检索、不调模型** | clarify |
| personal | QC | 固定引导官方入口，**不检索、不调模型**，不推测状态 | no_evidence |
| 模型 / Agent 失败 | Code 兜底 | — | unavailable |

`route` 取 `qc.class_label`，全图没有第二套路由信号。Agent 归一化规则：声称 answered / partial / conflict 但 `evidence_refs` 为空 → `no_evidence`；`unavailable` → 清空引用。

六种状态固定：answered / clarify / partial / conflict / no_evidence / unavailable，本轮 22 题全部实测覆盖。

### 4.3 实测结果（22 题）

冻结 12 题 + 新增 10 题：分类 12/12（冻结题），六种状态 6/6，`conflict` 由同范围口径冲突语料触发，多轮澄清后补充事项可正确分类。详见 `dify/reports/student-chatflow-run-log.md`。

**模型**：实例的 LLM 于 2026-12-08 由 `glm-5.4` 换为 `deepseek-flash`（关闭推理，支持工具调用）。换模型前 Agent 节点无法实际调用 Workflow Tool，mixed 分支按契约返回 `unavailable`（零引用、固定文案）；换模型后经真实 Service API 实测，混合问题返回 `partial` 并带回两个事项的引用。切换前 Agent 节点、roster 绑定、沙箱、工具绑定、结构化输出层均已验证可用，图未改动。本节其余实测数字是 `glm-5.4` 时期的结果，尚未用新模型复测；切换配置与实测见 [LLM 切换记录](../dify/reports/llm-switch-deepseek.md)。

### 4.4 已实证的 Dify 1.20.0 行为

| 行为 | 应对 |
|---|---|
| 未执行分支的变量 `not found`（不是空值） | 所有分支都有出口到 aggregator |
| 变量作用域 = 边可达前驱 | PE 与 QC 保持串行，If-Else 才能读 PE 输出 |
| If-Else 比较符用后端格式 | `not empty`、`is not`，不是前端 camelCase |
| Prompt 系统变量写法 | `{{#sys.query#}}`，不是 `{{#start.sys.query#}}` |
| 发布 warning 对 aggregator 下游误报 | 已记录，运行时由第一条规避 |

## 5. 教师工作助手 Chatflow

QC 四类：policy（检索政策库）、staff（检索教师工作资料，元数据过滤 `role=teacher` 且 `publish_status=published`）、insights（HTTP 调平台 `/api/dify/insights`，Bearer token 限院系）、other。

输出 `metrics` 字段记录 LLM 引用了哪些统计字段，平台可据此复核数字来源。统计数字只能来自平台匿名汇总，Dify 不推算。

## 6. 定期态势研判 Workflow

双触发器：`trigger-schedule`（每周一 07:00 Asia/Shanghai）和 `trigger-webhook`。流程：HTTP 取匿名统计 → Code 解析 → If-Else 判断有无数据 → LLM 生成报告（统计周期 / 主要趋势 / 变化情况 / 热点议题 / 来源覆盖 / 待核查问题 / 工作参考建议）→ Output。

**已知阻碍**：触发器分发依赖 Celery worker + beat。实例上 webhook 接收返回 200 但 `workflow-runs` 为 0，需在远端主机确认 worker 在线。

## 7. 资料入库审核 Workflow

Webhook（平台提交 `document_text` + `source_id`）→ Parameter Extractor（10 个入库字段）→ Code 字段校验（必填 / 日期格式 / 摘要长度 / 敏感信息）→ If-Else → Human Input v2（表单 + 三动作：同意入库 / 需修改 / 不通过，3 天超时，发给 workspace contacts）→ Code 归一结论 → Output。

**边界**：只输出审核建议。平台消费输出后写 PostgreSQL 审核记录，通过后才索引和发布。Dify 不直接写知识库。

## 8. 校园信息 Agent

Agent roster 实例，Agent Soul 配置：受控 system_prompt、7 个 Skill（`dify/skills/`）、5 个知识库绑定（hybrid + rerank）。策略插件 `langgenius/agent@0.0.52`（FunctionCalling / ReAct）。

`enable_api: false`，`enable_site: false`。仅供内部资料管理员在受控任务中使用；不向学生或教师开放。

## 9. 身份标识与 Key

| 配置 | 用途 |
|---|---|
| `DIFY_CHAT_BASE_URL` | Service API 地址（以 `/v1` 结尾） |
| `DIFY_STUDENT_CHAT_KEY` / `DIFY_TEACHER_CHAT_KEY` | 两个 Chatflow 的 API Key（Studio 手动创建） |
| `DIFY_STUDENT_CHAT_APP_ID` / `DIFY_TEACHER_CHAT_APP_ID` | 逻辑应用标识，换 Key 不换值 |
| `DIFY_INSIGHTS_TOKENS` | Dify 调平台统计接口的 token，`token:院系` 限院系 |
| `DIFY_KNOWLEDGE_BASE_URL` / `_KEY` / `DIFY_DATASET_ID` | 平台发布 → 索引同步链路 |

**没有本地 AI 回退**：缺少 Chat 配置时问答返回 `unavailable`。分类、检索、生成只在 Dify 里做。

## 10. 失败处理与监控

| 场景 | 处理 |
|---|---|
| Dify chat-messages 连接失败 / 非 200 | `status=unavailable`，提示前往官方入口 |
| Dify 返回 answered 但引用全部无权 | 降为 `no_evidence` |
| 复核期间资料被撤回 | `资料已更新，请重新查询` |
| 触发器未执行 | 检查 Celery worker；见 `dify/reports/insights-workflow-run-log.md` |
| 单次问答耗时 | Ollama CPU 推理 P50≈25s，P95≈44s；生产需 GPU |

监控用 Dify 原生 Dashboard / Logs / Run History；平台侧 `conversations` + `conversation_turns` 保存审计。

## 11. 验收

- 学生冻结题集 12/12 路由正确（`dify/reports/dynamic-test-report.md`）
- 教师 3/3；`role=teacher` 元数据过滤生效
- FastAPI 单测 24/24（`tests/python/`）
- 态势研判 / 资料入库：触发器注册成功，执行待 worker 确认
- Agent：发布成功，API/Site 关闭

## 12. 参考文件

- 架构图与清单：`dify/ARCHITECTURE.md`
- API 接入：`dify/API.md`
- DSL：`dify/apps/*.app.yaml`（由 `build_graphs.py` 生成）
- 运行记录：`dify/reports/`
- 未解决问题：`dify/reports/open-issues.md`
