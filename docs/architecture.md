# 智绘学工架构与模块地图

本文说明仓库的运行拓扑、后端模块职责、前端与 Dify 的分工、数据和迁移方式，以及
测试与 CI 的入口。部署与运维口径、踩过的坑见根目录 [CLAUDE.md](../CLAUDE.md) 与
[运行手册](operations.md)；业务验收口径见 [开发方案](development.md)。

## 运行拓扑

```mermaid
flowchart LR
    B[浏览器<br/>学生端 / 教师端 / 管理端] -->|HTTP :8080| A[FastAPI 应用<br/>demo.py + 模块路由]
    A --> DB[(PostgreSQL 16<br/>ssap_app 运行 / demo 迁移)]
    A -->|Service API / Console API| D[Dify 1.20.0<br/>Chatflow + Workflow + 知识库]
    D -->|工具回调 /api/dify/*| A
    A -->|内部网络| OA[oa-reader<br/>Playwright 学校 OA]
    CW[校园墙采集服务<br/>独立 systemd 用户服务] -->|POST /api/intake/campus-wall| A
```

- **一个应用容器**：`demo.py` 是唯一 FastAPI 入口，静态文件由镜像内
  `web/` 的构建产物挂到 `/static`。启动时按环境配置创建后台任务（见
  `demo.lifespan`）：索引同步、网页采集、OA 登录监控、知识库维护、档案入档、
  成长画像刷新、待归置登记、有效期复核、校园墙分析与热点选题。
- **两个数据库角色**：应用只使用 `ssap_app`（`DATABASE_URL`），没有 DDL、超级用户
  或绕过行级安全的能力；迁移使用独立的 `SSAP_MIGRATION_URL`，只在 `campus_migrate`
  中使用。行级安全、签名密钥和事务内声明由 `campus_security` 与
  `migrations/001_profiles.sql` 负责。
- **Dify 负责理解与生成**：学生/教师问答、问题分流、资料整理、表格字段识别、
  成长画像等都在 Dify 工作流内完成；平台负责权限、签发的请求上下文、候选资料复核、
  工单和审计。工具工作流通过 `/api/dify/*` 回调平台，Dify 不直接以用户身份查询数据库。
- **oa-reader**：独立容器，仅做学校 OA 门户的浏览器读取与附件下载。平台通过
  `campus_oa` 调用；登录次数限制、单账号单会话规则由平台和 reader 两侧共同执行。
  默认不读取微信桌面；校园墙采集在宿主机独立运行，不进入 Compose。

## 后端模块地图

根目录只保留入口 `demo.py`、`identity.py` 和基础设施目录；平台业务模块集中在 `campus/` 包，
按领域划分，模块之间通过导入直接组合，没有独立的 service 层。现有代码以别名保留原有模块名
（例如 `import campus.store as campus_store`），可直接运行 `python -m campus.<module>`。
新增功能优先放入对应领域的模块；跨领域复用的数据库授权与查询放在 `campus/store.py`。

| 领域 | 模块 | 职责 |
|---|---|---|
| 入口与路由 | `demo.py` | FastAPI 应用、生命周期、登录/会话、问答与引用、附件、Dify 回调、采集与校园墙接口 |
| | `campus/admin.py` | `/api/admin/*` 与 `/api/staff/*` 的部分路由、个人中心、账号/名册导入、AI 用量与看板 |
| | `campus/records.py` | `/api/admin/record-intake/*`，学生成长记录清单的解析、比对、确认与写入 |
| | `campus/unplaced.py` | 待归置队列的管理端/教师端路由与后台消费 |
| | `campus/oa.py` | OA 任务路由、读卡器调用、登录次数与单会话协调 |
| 身份与安全 | `identity.py` | 本地凭据（scrypt）、角色与空间、会话签发/撤销、密码规则 |
| | `campus/security.py` | 事务内声明（`ssap_claim`）、`connect_as`、运行时权限自检 |
| | `campus/context.py` | Dify 每轮问答的一次性上下文句柄，绑定角色、院系与次数 |
| | `campus/audit.py` | 工具调用审计与完成结果 |
| | `campus/turn_budget.py` | 单轮问答回调阈值与停止回调的中间件/计数 |
| 知识库与资料 | `campus/store.py` | 资料可见性、版本授权、命中片段抽取、目录与归档检索 |
| | `campus/operations.py` | 命令行导入、资料版本登记/审核/发布/撤回、匿名事件导入 |
| | `campus/material_review.py` | 审核工单、来源归属、提交与审核决定、自动处理入口 |
| | `campus/version_governance.py` | 文本清洗、日期/字段变化、切片与相似度（同时嵌入 Dify Code 节点） |
| | `campus/version_payload.py` | 审核载荷与页面解析（同时嵌入 Dify Code 节点） |
| | `campus/files.py` / `campus/attachments.py` / `campus/workbook*.py` | 文件解析（Office/PDF/表格/OCR/压缩包）与工作簿目录提取 |
| | `campus/intake.py` / `campus/freshness.py` | 采集页面交给信息 Agent；时效、归档与过期知识库 |
| | `campus/validity_review.py` / `campus/validity_migration.py` | 有效期复核工作流消费与存量迁移 |
| | `campus/indexing.py` / `campus/maintenance.py` / `campus/checkpoints.py` | Dify 索引同步、知识库维护任务、回滚点 |
| | `campus/archives.py` / `campus/progress.py` | 压缩包安全展开；单问进度事件流 |
| 网页采集与任务 | `campus/crawler.py` / `campus/tasks.py` | 站点范围、robots、正文提取；任务队列、重启、取消、分卷入档 |
| | `oa/reader.py` / `oa/check.py` | 独立 OA 阅读容器及其检查工具 |
| | `campuswall/` | 微信桌面采集、AT-SPI 页面读取、守护与安装脚本；见 [campuswall/README.md](../campuswall/README.md) |
| 问答与会话 | `campus/dify_chat.py` / `campus/dify.py` | Dify Chatflow 流式代理与知识库 API |
| | `campus/history.py` / `campus/chat_files.py` | 会话归属与标题；临时对话附件和归档 |
| | `campus/profiles.py` | 账号画像、问答权限计划、记录导入与分流结果校验 |
| 学生档案与画像 | `campus/teacher_sql.py` / `campus/analysis.py` | 本次请求内存 SQLite 查数；教师表格版本与统计结果 |
| | `campus/portrait.py` / `campus/portrait_refresh.py` / `campus/growth_links.py` | 成长画像生成、缓存刷新与记录关联证据 |
| 校园墙 | `campus/wall.py` / `campus/wall_pipeline.py` / `campus/wall_semantics.py` / `campus/wall_details.py` / `campus/wall_questions.py` | 快照接收、证据整理与研判、议题明细、推荐问题 |
| 管理与观测 | `campus/ai_billing.py` / `campus/cohort.py` / `campus/insights.py` | 模型用量与计费元数据、匿名统计与学院周报 |
| | `campus/start_checks.py` / `campus/migrate.py` | 启动后只读验收；仅所有者可运行的迁移入口（`python -m campus.migrate`） |

## 数据与迁移

- `campus/schema.sql` 保存基础表、索引和幂等升级语句；`campus.migrate.migrate()` 先由
  `identity.initialize`、`campus_store.initialize` 等创建基础结构，再按顺序执行
  `migrations/001_profiles.sql`、`002_portrait_state.sql`、`003_portrait_activities.sql`。
- 迁移必须**在干净数据库上验证**（`tests/isolated/run.sh` 会执行）；`CREATE OR REPLACE
  FUNCTION` 不能改变返回类型，修改返回类型需先 `DROP`。
- 新建表/视图/函数时同时检查两处授权：`campus/schema.sql` 的建表语句与
  `migrations/001_profiles.sql` 末尾的 `GRANT`。新增/修改嵌入 Dify Code 节点的 Python
  代码后，运行 `dify/apps/render_dsl.py` 重新生成 DSL。
- **不要**在正式 app 容器里运行 `tests/python`；数据库用例直接写 `DATABASE_URL`，
  只在一次性数据库上运行（CI 或 `tests/isolated/run.sh`）。

## 前端

`web/` 是 Vue 3 + TypeScript + Vite 单页应用，构建入口为 `web/index.html`、
`web/staff/index.html`、`web/login/index.html`，由 `Portal.vue` 按登录身份与路由组织
学生端、教师工作台和管理端页面。`web/api.ts` 封装同源 API 请求；纯逻辑提取到
`answerMarkdown.ts`、`wallAssessment.ts`、`conversation-scroll.ts` 等模块并配有
`node --test` 单元测试。Dockerfile 的 `client` 阶段执行 `npm run typecheck && npm run build`，
产物复制到运行镜像的 `/app/static`。

## Dify 工作流

- `dify/apps/build_graphs.py` 用代码定义图与提示词；`dify/apps/render_dsl.py` 生成并
  核对 `*.app.yaml`（`--check` 校验全部应用）。`agent-binding.json` 由部署程序生成且不入库。
- `dify/deploy/` 管理自动部署配置、运行时补丁和 manifest；`scripts/dify_deploy.py`
  由 `./start.sh` 在配置了 `DIFY_DEPLOY_CONFIG` 时调用。
- 重点同步规则：修改提示词、图节点或嵌入的 Code 模块后重新渲染 DSL；`render_dsl.py --check`
  和文档工作流会拦住漏更新的 DSL。

## 测试与 CI/CD 速查

| 层 | 位置与命令 | 覆盖 |
|---|---|---|
| 文档与静态检查 | `python3 scripts/check_docs.py`；`python3 -m compileall -q ...`；`python3 dify/apps/render_dsl.py --check` | 提示词顺序、全部 Markdown 本地链接、Python 语法、DSL 与生成器一致 |
| 前端单元测试 | `cd web && npm test`；`npm run typecheck` | Markdown 渲染安全、校园墙研判分段、类型检查 |
| Python 单元/集成 | `python -m unittest discover -s tests/python` | 纯函数用例 + 需 `DATABASE_URL`/隔离库的 PostgreSQL 用例 |
| RLS 与隔离环境 | `tests/isolated/run.sh`（一次性的网络、PostgreSQL、应用容器）或 `tests/isolated/keep.sh` | 迁移、RLS、`rls_live.py`、对话标题与 Python 回归；顺序与 CI 一致 |
| 浏览器端到端 | Playwright（见 `.github/workflows/demo.yml`） | 登录、问答、知识库导入授权、教师审核、任务队列、数据口径、校园墙 |
| CI | `.github/workflows/documentation.yml`、`demo.yml`、`campuswall.yml` | PR 与 main push 自动执行；文档工作流同时跑前端单测与类型检查 |

本地浏览器测试需要已启动的应用与隔离测试数据库；`tests/demo.spec.cjs` 等用例依赖
`.env` 中的演示账号密码。采集器单元测试在 `campuswall/tests`，不需要显示器。
