# 智汇学工 Dify 全功能调度架构

```mermaid
flowchart TB
  subgraph Vue["Vue 前端（自建）"]
    S["学生端 Ask.vue"]
    T["教师端 Staff.vue"]
  end

  subgraph FastAPI["FastAPI（身份 / 权限 / 业务 / 审计）"]
    AUTH["登录认证 · 院系岗位权限"]
    CONV["会话归属映射<br/>conversations / dify_end_users"]
    VER["资料版本 · 审核发布"]
    ANON["统计匿名化 / 小样本"]
    PROXY["Dify API 安全代理<br/>引用与权限复核"]
    AUDIT["审计记录 PostgreSQL"]
  end

  subgraph Dify["Dify 1.20.0（AI 调度中心）"]
    direction LR
    SC["学生统一问答<br/>Chatflow ✅ 已发布 7fd21722"]
    TC["教师工作助手<br/>Chatflow ✅ 已发布 6c0acf4e"]
    SA["定期态势研判<br/>Workflow + Trigger ✅ 已发布 df1653ab"]
    AG["资料入库审核 Workflow ✅ 6f31a960<br/>Agent ○ 待装策略插件<br/>Skills ✅ 7 个已导入"]
    KB1["学校政策 KB"]
    KB2["校园活动 KB"]
    KB3["校园办事 KB"]
    KB4["就业实习 KB"]
    KB5["教师工作资料 KB"]
    HI["Human Input v2<br/>Contacts ✅"]
  end

  subgraph Ext["外部依赖"]
    LLM["glm-5.4<br/>(OpenAI-compatible)"]
    EMB["bge-m3 / bge-reranker-base<br/>(Ollama CPU)"]
    BIZ["平台统计接口<br/>(匿名汇总)"]
  end

  S --> PROXY
  T --> PROXY
  AUTH --> PROXY
  CONV --> PROXY
  PROXY -->|chat-messages<br/>user=随机UUID| SC
  PROXY -->|chat-messages<br/>独立 app| TC
  SC --> KB1 & KB2 & KB3 & KB4
  TC --> KB1 & KB5
  TC -->|HTTP 工具| BIZ
  SA -->|Schedule / Webhook| BIZ
  AG -->|整理建议| HI
  HI -->|审核结果| VER
  VER -->|审核通过后索引| KB1 & KB2 & KB3 & KB4 & KB5
  SC & TC & SA & AG --> LLM
  KB1 & KB2 & KB3 & KB4 & KB5 --> EMB
  PROXY --> AUDIT
```

## 数据边界

| 数据 | 去向 | 不去向 |
| --- | --- | --- |
| 学生问题文本 | Dify Chatflow → glm-5.4 | 不传学号、姓名、会话令牌 |
| Dify `user` 字段 | 按账号+应用隔离的随机 UUID（`dify_end_users`） | 不用登录名哈希 |
| 检索结果 | 回到 FastAPI 做权限/版本复核后才展示 | 不直接信任 Dify 输出 |
| 教师统计数据 | 匿名汇总（单项 <5 合并） | 不传学生姓名、学号、个人对话 |
| 审核结果 | FastAPI → PostgreSQL | Dify 只发起审核建议 |

## 学生 Chatflow 内部（已发布 `7fd21722`）

```
start → Parameter Extractor (10 字段) → Question Classifier (5 类)
  → activity/policy/service/career: 各自 Knowledge Retrieval (hybrid + rerank, top_k=8)
  → fallback: If-Else → 混合/澄清/个人/其他 → Knowledge Retrieval (四库)
  → Variable Aggregator → LLM (六种 status, JSON 输出) → Code 解析 → Answer
Parameter Extractor → Code 推导路由 → LLM
```

## 应用清单

| 应用 | 类型 | 状态 | Dify ID | 仓库文件 |
| --- | --- | --- | --- | --- |
| 智汇学工-学生统一问答 | advanced-chat | ✅ 已发布 | `7fd21722-0c59-4523-ae47-f45584edf9f4` | `dify/apps/student-qa.app.yaml` |
| 智汇学工-教师工作助手 | advanced-chat | ✅ 已发布 | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` | `dify/apps/staff-assistant.app.yaml` |
| 智汇学工-定期态势研判 | workflow + trigger | ✅ 已发布；触发器已注册，执行待 Celery worker 确认 | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` | `dify/apps/scheduled-insights.app.yaml` |
| 智汇学工-资料入库审核 | workflow + human-input | ✅ 已发布 | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` | `dify/apps/ingest-review.app.yaml` |
| 智汇学工-校园信息 Agent | agent | ❌ 阻断：无 Agent Strategy 插件 | — | `dify/skills/*.skill`（7 个） |
| PR12 意图分流 router | workflow | ✅ 已有（PR #12 验收） | `1005971f-0d17-4256-9870-7b14987b716a` | — |
| PR12 回答生成 answer | workflow | ✅ 已有 | `a6839ed5-c733-4a5b-92c0-17e7bcf1534b` | — |
| PR12 非法标签 illegal-label | workflow | ✅ 已有 | `217c5a66-af35-4284-ba55-e7cd1042cee4` | — |

## 知识库清单

| 知识库 | Dify ID | 文档数 | 元数据字段 |
| --- | --- | --- | --- |
| 智汇学工-学校政策 | `ba7c938d-8738-4dd8-99c2-44ef36fe5204` | 2 | 10 |
| 智汇学工-校园活动 | `6d2453bd-5ced-4969-9824-56655d663986` | 2 | 10 |
| 智汇学工-校园办事 | `6f554a17-7e9c-4361-9b98-36c59b3049f1` | 2 | 10 |
| 智汇学工-就业实习 | `81b4a1ed-2066-495c-92cc-e562e26c8d40` | 3（含宣讲会交叉收录） | 10 |
| 智汇学工-教师工作资料 | `021a1139-0e01-40b6-bfb8-5a448ab29f7f` | 3 | 10 |
