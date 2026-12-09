# 智汇学工 Dify 全功能调度架构

```mermaid
flowchart TB
  subgraph Vue["Vue 前端（自建）"]
    S["学生端 Ask.vue"]
    T["教师端 Staff.vue"]
  end

  subgraph FastAPI["FastAPI（身份 / 权限 / 业务 / 审计 · 无本地 AI）"]
    AUTH["登录认证 · 院系岗位权限"]
    CONV["会话归属映射<br/>conversations / dify_end_users"]
    VER["资料版本 · 审核发布"]
    ANON["统计匿名化 / 小样本"]
    PROXY["Dify API 安全代理<br/>解析 envelope → 按 version_id 复核引用"]
    AUDIT["审计记录 PostgreSQL"]
  end

  subgraph Dify["Dify 1.20.0（AI 调度中心）"]
    direction LR
    SC["学生统一问答 Chatflow<br/>✅ 7fd21722 · 发布 4b8fa250"]
    RT["学生资料检索工具<br/>Workflow → Workflow Tool<br/>✅ cdf30c8d · student_material_retrieval"]
    SA["学生复杂问题 Agent<br/>roster · 4 Skills · 1 Tool · 0 KB<br/>✅ 01a2500b · API/Site 关闭"]
    TC["教师工作助手<br/>Chatflow ✅ 6c0acf4e"]
    SI["定期态势研判<br/>Workflow + Trigger ✅ df1653ab"]
    IR["资料入库审核<br/>Workflow + Human Input ✅ 6f31a960"]
    CA["校园信息 Agent<br/>roster · 7 Skills · 5 KB<br/>✅ 01a24fc3 · API/Site 关闭"]
    KB1["学校政策 KB"]
    KB2["校园活动 KB"]
    KB3["校园办事 KB"]
    KB4["就业实习 KB"]
    KB5["教师工作资料 KB"]
    HI["Human Input v2"]
  end

  subgraph Ext["外部依赖"]
    LLM["deepseek-flash<br/>(OpenAI-compatible · 关闭推理 · 支持工具调用)"]
    EMB["bge-m3 / bge-reranker-base<br/>(Ollama CPU)"]
    BIZ["平台统计接口<br/>(匿名汇总)"]
  end

  S --> PROXY
  T --> PROXY
  AUTH --> PROXY
  CONV --> PROXY
  PROXY -->|"chat-messages blocking<br/>user=随机UUID · answer=envelope"| SC
  PROXY -->|chat-messages 独立 app| TC
  SC -->|QC activity/policy/service/career/other| KB1 & KB2 & KB3 & KB4
  SC -->|"QC mixed → Agent 节点 v2<br/>(roster 绑定)"| SA
  SA -->|"Dify Workflow Tool<br/>query / category / role"| RT
  RT --> KB1 & KB2 & KB3 & KB4
  TC --> KB1 & KB5
  TC -->|HTTP 工具| BIZ
  SI -->|Schedule / Webhook| BIZ
  IR -.-> HI
  HI -->|审核结果| VER
  VER -->|审核通过后索引| KB1 & KB2 & KB3 & KB4 & KB5
  CA -.->|资料整理建议（内部）| IR
  SC & TC & SA & CA --> LLM
  KB1 & KB2 & KB3 & KB4 & KB5 --> EMB
  PROXY --> AUDIT
```

## 学生问答调度（唯一入口：学生 Chatflow）

```mermaid
flowchart LR
  Q["学生问题"] --> QC["Question Classifier<br/>唯一分类 · 8 类 · memory=3"]
  QC -->|activity| KRA["KR 活动库"] --> LLM
  QC -->|policy| KRP["KR 政策库"] --> LLM
  QC -->|service| KRS["KR 办事库"] --> LLM
  QC -->|career| KRC["KR 就业库"] --> LLM
  QC -->|other| KRO["KR 四库"] --> LLM
  LLM["LLM 基于证据作答"] --> ENV
  QC -->|mixed| PE["PE 只拆 sub_questions"] --> AG["Agent 节点 v2"]
  AG --> TOOL["学生资料检索工具<br/>(Workflow Tool)"]
  TOOL --> AG
  AG --> AP["Code 归一化<br/>无引用→no_evidence · 失败→unavailable"] --> ENV
  QC -->|clarify| FC["Code 固定澄清<br/>不检索不调模型"] --> ENV
  QC -->|personal| FP["Code 固定答复<br/>不检索不调模型"] --> ENV
  ENV["Answer：JSON envelope<br/>answer / status / route / pending_fields / evidence"] --> API["FastAPI 解析<br/>按 version_id 复核授权"]
```

串行模型调用：简单题 2 次（QC + LLM）；clarify / personal 1 次（QC）；mixed 为 QC + PE + Agent。

## 数据边界

| 数据 | 去向 | 不去向 |
| --- | --- | --- |
| 学生问题文本 | Dify Chatflow → `deepseek-flash`（端点 `api.deepseek.com`，在校外）；mixed 时子问题经 Workflow Tool | 不传学号、姓名、会话令牌 |
| Dify `user` 字段 | 按账号+应用隔离的随机 UUID（`dify_end_users`） | 不用登录名哈希 |
| 检索结果 | Answer envelope → FastAPI 按 `version_id`（bigint）复核授权后才展示 | 不直接信任 Dify 输出 |
| Agent 产出 | 只能引用 Workflow Tool 返回的 `version_id`；声称有依据但无引用 → 降 `no_evidence` | 不自行生成编号或政策内容 |
| 教师工作资料 KB | 只对教师 Chatflow 可达 | 学生 Chatflow 与检索工具均不连此库 |
| 教师统计数据 | 匿名汇总（单项 <5 合并） | 不传学生姓名、学号、个人对话 |
| 审核结果 | FastAPI → PostgreSQL | Dify 只发起审核建议 |

## Workflow 与 Agent 的结合（已实现）

学生 Chatflow 的 `mixed` 分支放入 **Agent 节点 v2**（`type: agent, version: "2", agent_node_kind: dify_agent`），通过节点数据里的 `agent_binding: {binding_type: roster_agent, agent_id}` 绑定 roster Agent「智汇学工-学生复杂问题 Agent」。draft sync 时 Dify 自动创建 `WorkflowAgentNodeBinding`；`agent_task` 中的 `{{#pe_mixed.sub_questions#}}` 自动派生 `previous_node_output_refs`。Agent 的检索能力**只**来自 Workflow Tool「学生资料检索工具」，不直连任何知识库，因此每条引用都带工具返回的 `version_id`。

资料入库 Workflow 的 Human Input 与校园信息 Agent 的结合仍为「未设计」，见 `reports/open-issues.md`。

## 应用清单

| 应用 | 类型 | 状态 | Dify ID | 仓库文件 |
| --- | --- | --- | --- | --- |
| 智汇学工-学生统一问答 | advanced-chat | ✅ 已发布 `62e3b3af`（2026-12-08 因 LLM 切换重新发布） | `7fd21722-0c59-4523-ae47-f45584edf9f4` | `dify/apps/student-qa.app.yaml` |
| 智汇学工-学生资料检索工具 | workflow + workflow tool | ✅ 已发布并发布为工具 | `cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a` | `dify/apps/student-retrieval.app.yaml` |
| 智汇学工-学生复杂问题 Agent | agent (roster) | ✅ 已发布快照 `01a253be`（v5）；`enable_api=false` `enable_site=false` | `01a2500b-add2-7320-9bfe-58d35dd69973` | `dify/apps/student-complex-agent.app.yaml`（切换前的真实导出）+ `student-complex-agent.md` |
| 智汇学工-教师工作助手 | advanced-chat | ✅ 已发布（2026-12-08 因 LLM 切换重新发布） | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` | `dify/apps/staff-assistant.app.yaml` |
| 智汇学工-定期态势研判 | workflow + trigger | ✅ 已发布（2026-12-08 因 LLM 切换重新发布）；执行待 Celery worker | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` | `dify/apps/scheduled-insights.app.yaml` |
| 智汇学工-资料入库审核 | workflow + human-input | ✅ 已发布（2026-12-08 因 LLM 切换重新发布） | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` | `dify/apps/ingest-review.app.yaml` |
| 智汇学工-校园信息 Agent | agent (roster) | ✅ 已发布 v5；API/Site 关闭 | `01a24fc3-7fb5-7179-b8bc-92bb3e175fd0` | `dify/skills/*.skill`（7 个） |

实例的 LLM 自 2026-12-08 起为 `deepseek-flash`（关闭推理），`glm-5.4` 已移除；上表 4 个含模型的应用与 2 个 Agent 随之重新发布，见 [reports/llm-switch-deepseek.md](reports/llm-switch-deepseek.md)。

## 知识库清单

| 知识库 | Dify ID | 文档数 | 被谁检索 |
| --- | --- | --- | --- |
| 智汇学工-学校政策 | `ba7c938d-8738-4dd8-99c2-44ef36fe5204` | 3（含口径冲突样本） | 学生 Chatflow、检索工具、教师 Chatflow |
| 智汇学工-校园活动 | `6d2453bd-5ced-4969-9824-56655d663986` | 2 | 学生 Chatflow、检索工具 |
| 智汇学工-校园办事 | `6f554a17-7e9c-4361-9b98-36c59b3049f1` | 2 | 学生 Chatflow、检索工具 |
| 智汇学工-就业实习 | `81b4a1ed-2066-495c-92cc-e562e26c8d40` | 3（含宣讲会交叉收录） | 学生 Chatflow、检索工具 |
| 智汇学工-教师工作资料 | `021a1139-0e01-40b6-bfb8-5a448ab29f7f` | 3 | **仅**教师 Chatflow（`role=teacher` 过滤）、校园信息 Agent |

## 元数据过滤与权限（实证）

Dify 1.20.0 Knowledge Retrieval 节点有三种 `metadata_filtering_mode`，在检索工具 `kr_service` 上实测：

| 测试 | 模式 / 条件 | 结果 | 结论 |
| --- | --- | --- | --- |
| A | `manual`：`role is student` | KR succeeded，8 条 | 过滤条件被真实应用 |
| B | `manual`：`department is nonexistent-dept` | KR succeeded，**0 条** | **不匹配的文档在检索时被排除**，不是事后过滤 |
| C | `automatic`：由 `glm-5.4` 推断条件 | 可选、可运行，8 条 | 模型推断——**禁止用作权限控制** |

测试后已恢复 `disabled` 并重新发布检索工具。

- **支持运行时传入平台确定的过滤条件**：`manual` 模式的 `conditions[].value` 可以引用工作流变量（如 `{{#start.department#}}`），FastAPI 通过 `chat-messages` 的 `inputs` 传入。
- **当前学生 Chatflow 与检索工具均为 `disabled`**：所有测试资料都是合成、单院系（信息学院）、`role=student`，没有可区分的多院系语料；开启过滤不会改变结果。FastAPI 现在发 `inputs: {}`，检索工具的 `department / position` 由 Agent 调用时填写（实测为空）。
- **真实多院系资料接入所需的平台授权检索接口**：FastAPI 在调用 Dify 前把 `department / position / role` 写入 `inputs`；Chatflow Start 节点声明这三个变量，各 KR 节点改为 `manual` 并引用它们（按 `department`、`role`、`publish_status=published` 过滤）；检索工具的 `department / position / role` 由 Agent 节点经 `previous_node_output_refs` 传入（Start 已声明这些输入，KR 节点需同样改为 `manual` 引用）。
- FastAPI 返回前对每个 `version_id` 的 `allowed_ids` 复核仍是最终防线，但它是**事后引用过滤，不等于检索时的权限控制**——两者都要有。
