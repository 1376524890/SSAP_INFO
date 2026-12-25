# 未解决问题清单

记录日期：2026-12-07（第二轮更新：学生端 Chatflow 与 Agent 深度整合）。每条附证据与所需操作。**等待确认，不自行用重复 AI 功能代替 Dify。**

## 0. 本轮已解决（2026-12-07 第二轮）

| 原编号 | 问题 | 解决方式 | 证据 |
| --- | --- | --- | --- |
| C1 | 学生 Chatflow 两套路由标签（PE intent 与 QC class） | QC 成为唯一分类（8 类），PE 只在 mixed 分支拆 `sub_questions`，不再输出 intent | `student-chatflow-run-log.md`：冻结题 12/12，QC 与 route 100% 一致 |
| C2 | 混合问题单 KR 四库，`sub_questions` 未消费 | mixed → PE 拆分 → Agent 节点 v2（roster 绑定）→ Workflow Tool | Agent 日志：`Previous node outputs: pe_mixed.sub_questions: [...]` |
| C3 | `conflict` 状态未触发 | 新增同范围口径冲突语料 `policy-leave-supplement-conflict.md` | 新题 4：`conflict`，分列两份 `version_id` |
| C4 | `retriever_resources` 为空、evidence 无 `version_id` | 根因是 KR 元数据在 `metadata.doc_metadata` 下；已修提取；Answer 节点输出 envelope | `service-api-contract.md`；evidence 带真实 `version_id` |
| 「待设计」3 | 学生 Chatflow 是否引入 Agent 节点 | 已引入，仅在 mixed 分支 | 发布 `4b8fa250` |
| 「待设计」4 | roster Agent 能否被 Workflow 内部调用 | 能：`WorkflowAgentNodeBinding` + `workflow_callable_active_snapshot_filter`；API/Site 保持关闭 | `agent-skills-ingest-report.md` 第二轮 |
| 「未完成」1 | Agent 沙箱未通过运行验收 | 通过：backend `succeeded`，`session_snapshot_persisted: true` | 同上 |

**实证补充（Dify 1.20.0 行为）**：

| # | 现象 | 处理 |
| --- | --- | --- |
| B7 | KR 节点结果结构是 `{content, title, metadata:{doc_metadata, score, document_name, …}}`，不是顶层 `doc_metadata` | 两个规范化 Code 节点兼容两种形态 |
| B8 | blocking `chat-messages` 的 `data` 为 `null`，Answer 节点 `variables` 不进响应 | Answer 输出 envelope；`parse_outputs` 不读 `data.outputs` |
| B9 | 图 sync 时 `agent_binding: {binding_type: roster_agent, agent_id}` 自动创建 DB 绑定；`agent_task` 内 `{{#node.output#}}` 自动派生 `previous_node_output_refs` | 不需要 composer API |
| B10 | 发布 Agent 后 `enable_api/enable_site` 自动变 true | 每次发布后显式关闭 |
| B11 | `SyncDraftWorkflowPayload` 不接受 `environment_variables`；再次 sync 需带最新 `hash` | 只发 `graph + features`；先 GET 再 POST |
| B12 | 新建 Workflow Tool 时 `icon` 须为 `{background, content}`；`category` 为 `select` 时非法值在入口被拒 | — |
| B13 | Question Classifier 默认无对话记忆：澄清后补充「实习证明」误分 career | QC `memory` 开启（window 3）+ 修正 service/career 边界 |
| B14 | Console API 只接受 JWT；`document.cookie` 的 `dcc_token` 是 UUID 副本 | 命令行不可直连，经浏览器会话；约 30 分钟过期，刷新 `/apps` 续期 |

## 0.1 本轮新发现

| # | 问题 | 影响 | 证据 | 所需操作 |
| --- | --- | --- | --- | --- |
| ~~N1~~ | ✅ 2026-12-08 已解决：LLM 由 `glm-5.4` 换为 `deepseek-flash`（关闭推理，支持工具调用）；图与 Agent 未改 | mixed 分支不再只能 `unavailable` | 真实 Service API：混合问题返回 `partial`，`evidence_refs` 两条 | 见 `llm-switch-deepseek.md`。原「Agent 结构化输出失败」的结论未用新模型复测，`declared outputs` 仍为空 |
| N2 | `NEXT_PUBLIC_ENABLE_AGENT_V2_IN_CHATFLOW` 未确认 | Studio 画布可能不显示 Chatflow 内的 Agent 节点（不影响 API 与运行） | 本机 `docker.sock` 权限拒绝 | 在远端主机设置 web 容器 env 并重建 |
| N3 | `verified_sources` 原用 `UUID()` 校验，而 `campus_versions.id` 是 bigint | PR #12 遗留：真实资料引用会被全部过滤 | `campus/schema.sql:26`；旧测试用假 UUID | **已修**：`_platform_version_id()` 接受正整数 |
| N4 | 合成语料 `version_id = demo-v1-…` 无 `campus_versions` 行 | 真实 FastAPI 流程中合成资料答复会降为 `no_evidence` | `test_real_synthetic_fixture_never_passes_authorization` | 预期行为；正式资料接入时由 `campus_indexing` 写入真实 id |
| N5 | 教师图 `INSIGHTS_FMT` 同样读顶层 `doc_metadata` | 教师 Chatflow 的 evidence `version_id` 为空（与 C4 同根因） | `build_graphs.py` `INSIGHTS_FMT` | 教师端本轮不改动；下一轮同样修正 |
| N6 | Dify 导入 Skill 时规范化 SKILL.md（去 `metadata.display-name`、改标题、精简描述） | 仓库 `.skill` 与导出 zip 的 sha256 不同 | 4 个 skill zip 字节数一致、hash 不同 | `dify/skills/exported/` 保存规范化版本；对应关系见 `student-complex-agent.md` |
| N7 | mixed 分支 envelope 的 `answer` 是 Agent 输出的整段 JSON 字符串（嵌套 JSON） | 平台或前端若按纯文本展示，学生会看到 JSON 原文；N1 解决后才会出现 | `llm-switch-deepseek.md` 第 6 节：外层 `status=partial`，`answer` 里又含 `answer` / `status` / `evidence_refs` / `sub_questions` | 2026-12-08 已在工作室复现，Agent 实际调用两次检索工具。仓库中的 `AGENT_PARSE` 已解析正文及结构化字段，学生 DSL 已重新生成，等待发布与 Service API 联调 |
| N8 | DeepSeek 端点偶发 HTTP 200 空响应 | Dify 视为成功且正文为空 | 切换当天约 60 次直接调用中 13 次，成批出现，之后约 30 次未复现 | 仓库已将空正文标记为 `unavailable`。Agent Node v2 对空响应的有限重试仍待实证，30 次真实复验尚未完成 |

## 0. 设计冲突已裁决

`docs/dify-orchestration-design.md` 原主张「不在 PR #12 引入 Chatflow」。按 2026-12-07 决定：**以本次任务要求为准**，Chatflow 为唯一问答路径。已执行：

- 删除 `campus/router.py`、`campus/ai.py`（本地分流与生成）及其测试
- 删除 Dify 上的 3 个 PR12 验收 Workflow（router / answer / illegal-label）
- 删除 `docs/student-workflow.md`、`docs/student-local-qa-prompt.md`（旧 Workflow 操作手册）
- 重写 `docs/dify-orchestration-design.md` 为 Chatflow 方案
- 应用启动时若无 `DIFY_CHAT_*` 配置直接报错，不再回退本地

## 隐私保护：开发阶段暂不评估

按 2026-12-07 决定：当前为开发阶段，隐私保护（出域、脱敏、日志留存）**先不管**，有需要就直接用（已安装 Agent 策略插件）。开发结束后再统一评估隐私设计，对应补充脱敏与出域控制。以下 A 节的 A2–A4 保留为届时评估的输入，当前不作为阻碍。

## 待设计：Workflow 与 Agent 的结合

**现状**：两者**没有结合**。资料入库 Workflow（`6f31a960`）里没有 Agent 节点（`grep '"type": "agent"' dify/apps/ingest-review.app.yaml` → 0），分类/提取/校验由 Parameter Extractor + Code 完成；校园信息 Agent（`01a24fc3`）是独立 roster 实例，没有任何 Workflow 引用它。`dify/ARCHITECTURE.md` 里 `AG → HI` 只是示意。

**Dify 1.20.0 原生支持这个结合**（源码 `core/workflow/nodes/agent_v2/binding_resolver.py`）：

| 机制 | 说明 |
|---|---|
| Workflow 画布 `agent` 节点 | `DifyAgentNodeData`（`agent_node_kind: dify_agent`），可绑定 roster Agent（`ROSTER_AGENT`，须已发布的 active snapshot）或 inline Soul |
| `copy-from-roster` | `POST /apps/{id}/workflows/draft/nodes/{node}/agent-composer/copy-from-roster`，把 roster Agent 的 Soul 复制进节点 |
| 节点任务 | `WorkflowNodeJobConfig`：`workflow_prompt` + `previous_node_output_refs`（把上游节点输出喂给 Agent）+ `declared_outputs`（Agent 输出映射为工作流变量）+ `output_routes` |

**没有设计，不自行设计。** 需要决定的问题（留给下一轮）：

1. 资料入库 Workflow 的「LLM 分类与摘要」是否替换为 Agent 节点，让 7 个 Skill（尤其 `document-quality-review`）在审核前生效？
2. Agent 的 `document-quality-review` 输出是否进 Human Input 表单，作为审核员参考？
3. 学生/教师 Chatflow 是否引入 Agent 节点（目前是纯 KR + LLM，无 Agent 循环）？
4. `ROSTER_AGENT` 绑定要求 Agent 已发布——校园信息 Agent 当前 API/Site 关闭但已发布 v3，满足条件；是否允许它被 Workflow 调用（内部）而不对外开放？

实例上未实测 `agent` 节点在 draft sync 下的数据结构和运行时行为，下一步需先用一个最小 Workflow 验证。

## A. 需要用户授权或操作

| # | 问题 | 影响 | 证据 | 所需操作 |
| --- | --- | --- | --- | --- |
| ~~A1~~ | ✅ 已解决：安装 `langgenius/agent@0.0.52` | 校园信息 Agent 已创建并发布（`01a24fc3`，API/Site 关闭） | `agent-providers` → FunctionCalling + ReAct | — |
| A2 | 无网页搜索工具 | 「官方来源核验」Skill 只能比对平台登记，不能做真实网页核验 | 内置工具仅 `audio/code/time/webscraper` | 安装搜索插件会把**查询词**发到搜索服务商；需确认可接受的搜索源（校内 / Tavily / Bing） |
| A3 | 无 vision / OCR | 扫描件 PDF 无法解析 | `/models/model-types/vision` → 400；无 OCR 插件 | 安装 OCR 插件或 vision 模型 |
| A4 | LLM 端点在校外：2026-12-08 起为 `api.deepseek.com`（此前 `glm-5.4` 的端点归属未确认） | 学生问题全文发往该端点 | `openai_api_compatible` provider；`llm-switch-deepseek.md` | 按上方决定，开发结束后统一评估出域 |
| A5 | Service API Key 无法通过 Console API 读取 | FastAPI 接入需明文 Key | Console 只能列出 Key 元数据 | 在 Studio 为 4 个应用各创建 Key，填入 `.env` / `compose.yaml` |
| A6 | 触发器执行依赖 Celery worker | Webhook 返回 200 但 `workflow-runs` 为 0 | `POST /triggers/webhook/{id}` → success；`workflow-runs/count` → `total: 0` | 在远端主机 `docker compose ps` 确认 `worker` / `worker-beat` 运行；`celery inspect active_queues` 确认队列 |
| A7 | `TRIGGER_URL` 未配 | webhook_url 前缀是 `http://localhost` | `webhook_url: "http://localhost/triggers/webhook/..."` | 设置为实例公网/校内地址 |
| A8 | Human Input 邮件投递需 SMTP | 审核表单无法真发 | `debug_mode.channels: ["email"]`；`is_email_setup: false` | 配置 SMTP 或 IM 通道 |

## B. Dify 1.20.0 行为限制（已规避，需知晓）

| # | 现象 | 规避方式 |
| --- | --- | --- |
| B1 | 未执行分支的变量 `not found`（不是空值） | 所有分支都有出口到 aggregator；空值用 template + Code 转数组 |
| B2 | 变量作用域 = 边可达前驱 | PE 与 QC 保持串行，If-Else 可读 PE 输出 |
| B3 | If-Else 比较符用后端格式（`not empty`、`is not`） | `build_graphs.py` 直接用后端格式 |
| B4 | Prompt 系统变量写法 `{{#sys.query#}}` | 已修正 |
| B5 | Draft sync 可能被 Studio 页面 autosave 覆盖 | API 改 draft 前关闭该应用画布页 |
| B6 | 发布 warning 对 aggregator 下游误报 | 已记录，运行时通过 B1 规避 |

## C. 设计层面的已知限制

| # | 限制 | 当前处理 | 建议 |
| --- | --- | --- | --- |
| C1 | 学生 Chatflow 有两套路由标签（PE `intent` 与 QC `class`），可能不一致 | KR 走 QC 分支，LLM 拒答逻辑走 `route`（PE）；结果仍正确 | 统一为一套：If-Else 直接读 QC `class_name` |
| C2 | 混合问题首版用单 KR 检索四库，未用 Iteration 并行拆子问题 | `pe.sub_questions` 已提取未消费 | 用 Iteration 节点按 `sub_questions` 并行检索后合并 |
| C3 | `conflict` 状态未在冻结题集中触发 | 需两份资料对同一事项口径冲突的语料 | 增加「同一事项两个版本要求不同」的合成资料 |
| C4 | `retriever_resources` 在 `message_end` 中为空 | Answer 节点已加 `evidence` 变量；平台用 `evidence` 做复核 | 验证 Service API `chat-messages` 响应中 `retriever_resources` 是否填充 |
| C5 | 个人业务状态分支无真实平台接口 | 输出固定「请前往官方入口」 | 平台提供授权查询接口后，用 HTTP 节点接入 |
| C6 | 态势研判 end 节点直接读 `parse_report` 变量，走空分支时为空 | 平台按 `report_md` 判断 | 改为全部走 aggregator |
| C7 | Ollama CPU 推理，单次问答 15–45s（`glm-5.4` 时期） | 记录 P50/P95。换 `deepseek-flash` 后三类问题实测 3.8–9.4 s（`llm-switch-deepseek.md`） | GPU 推理或换更快模型 |
| C8 | 知识库语料全为合成「演示｜」资料 | 冻结题集基于此 | 正式资料须经平台审核后索引入库 |

## D. 代码层面待办

| # | 项目 | 说明 |
| --- | --- | --- |
| D1 | 本地 `.venv` Python 3.14 无 `psycopg-binary==3.2.9` wheel | 单元测试跳过 DB；CI 用项目 Dockerfile 的 Python 版本 |
| ~~D2~~ | ✅ 已删除 | — |
| D3 | Playwright E2E 未跑 | 需 Docker 环境；本次只跑了 Python 单元测试（24/24） |
| D4 | `dify/knowledge/README.md` 中「Knowledge Pipeline 待验证」 | Pipeline 画布路由 `/rag/pipelines/{id}/workflows/draft` 未实测 |

## E. 未完成的工作

- 网页搜索 / OCR 真实核验（阻断于 A2/A3）
- 触发器端到端运行（阻断于 A6）
- Human Input 真实投递（阻断于 A8）
- 正式资料入库（需平台审核流程 + 真实资料）
- 脱敏截图（浏览器在 macOS，截图工具在本会话不可用；已用 API 响应替代）
