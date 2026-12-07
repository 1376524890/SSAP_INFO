# 未解决问题清单

记录日期：2026-12-07。每条附证据与所需操作。**等待确认，不自行用重复 AI 功能代替 Dify。**

## 0. 需要先裁决的设计冲突

`docs/dify-orchestration-design.md`（远端 `d780f21`，本分支）与本次任务要求方向相反：

| 议题 | 编排设计文档（`docs/dify-orchestration-design.md`） | 本次任务要求（第十一章） | 本次实现 |
| --- | --- | --- | --- |
| 问答应用类型 | Workflow（User Input 起点），「不在 PR #12 引入 Chatflow」 | 「Dify Chatflow 管理对话上下文和消息历史」 | **Chatflow**（学生 `7fd21722`、教师 `6c0acf4e`） |
| 对话历史归属 | FastAPI + PostgreSQL 为准，Dify 不持有会话状态 | Dify 管理对话上下文；FastAPI 保留会话归属映射 | **两者并存**：FastAPI 存归属与审计，Dify `conversation_id` 映射到 `conversations.dify_conversation_id` |
| 定时任务归属 | 「定时任务由平台控制，平台先取得授权数据再提交 Dify」 | 「使用 Schedule Trigger 和 Webhook Trigger」 | **Dify 触发器**（`df1653ab`），但执行依赖 Celery worker |
| 学生意图标签 | 只有 `activity / policy / knowledge` 三值，「不要增加 personal、teacher、insight」 | 覆盖「活动、政策、办事、就业实习、校园服务、个人业务状态及其他」 | **8 类**（含 personal / mixed / clarify） |
| 教师端 | 「PR #12 不修改教师工作台，也不增加教师意图 Workflow」 | 「创建教师 Chatflow」「创建教师态势研判 Workflow」 | **已建**（`6c0acf4e`、`df1653ab`） |

**两种方案都能跑**。编排设计文档的 Workflow 方案已保留在 `campus_router.py` / `campus_ai.py`，无 Chat 配置时自动走它；本次新增的 Chatflow 方案通过 `DIFY_CHAT_*` 开关启用。

**需要决定**：PR #12 是合并为「双方案并存 + 开关」，还是只保留其一。若保留编排设计文档的边界，本次 4 个 Dify 应用应移出 PR #12 另开 PR。

## A. 需要用户授权或操作

| # | 问题 | 影响 | 证据 | 所需操作 |
| --- | --- | --- | --- | --- |
| A1 | 无 Agent Strategy 插件 | 「校园信息 Agent」无法实例化 | `GET /workspaces/current/agent-providers` → `[]` | 在 Marketplace 安装 `langgenius/agent` 等策略插件（本地 daemon 运行，不出域） |
| A2 | 无网页搜索工具 | 「官方来源核验」Skill 只能比对平台登记，不能做真实网页核验 | 内置工具仅 `audio/code/time/webscraper` | 安装搜索插件会把**查询词**发到搜索服务商；需确认可接受的搜索源（校内 / Tavily / Bing） |
| A3 | 无 vision / OCR | 扫描件 PDF 无法解析 | `/models/model-types/vision` → 400；无 OCR 插件 | 安装 OCR 插件或 vision 模型 |
| A4 | LLM `glm-5.4` 端点归属未确认 | 学生问题全文发往该端点 | `openai_api_compatible` provider | 确认端点在校内；若在外部，这是最大的数据出口 |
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
| C7 | Ollama CPU 推理，单次问答 15–45s | 记录 P50/P95 | GPU 推理或换更快模型 |
| C8 | 知识库语料全为合成「演示｜」资料 | 冻结题集基于此 | 正式资料须经平台审核后索引入库 |

## D. 代码层面待办

| # | 项目 | 说明 |
| --- | --- | --- |
| D1 | 本地 `.venv` Python 3.14 无 `psycopg-binary==3.2.9` wheel | 单元测试跳过 DB；CI 用项目 Dockerfile 的 Python 版本 |
| D2 | `campus_router.py` / `campus_ai.py` 旧路径保留 | 作为无 Dify Chat 配置时的回退；配置 Dify Chat 后不再调用 |
| D3 | Playwright E2E 未跑 | 需 Docker 环境；本次只跑了 Python 单元测试（24/24） |
| D4 | `dify/knowledge/README.md` 中「Knowledge Pipeline 待验证」 | Pipeline 画布路由 `/rag/pipelines/{id}/workflows/draft` 未实测 |

## E. 未完成的工作

- 「校园信息 Agent」实例（阻断于 A1）
- 网页搜索 / OCR 真实核验（阻断于 A2/A3）
- 触发器端到端运行（阻断于 A6）
- Human Input 真实投递（阻断于 A8）
- 正式资料入库（需平台审核流程 + 真实资料）
- 脱敏截图（浏览器在 macOS，截图工具在本会话不可用；已用 API 响应替代）
