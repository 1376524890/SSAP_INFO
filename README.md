# 智绘学工（SSAP_INFO）

智绘学工是一个面向高校学生工作场景的智能平台。它把政策文件、通知公告、学院活动和学生成长记录收进一个有权限、有出处、可追溯的数据底座，再通过**学生端问答**、**教师工作台**和**管理端**把这些资料真正用起来。

平台本身负责账号、权限、资料版本、审核流程和审计；理解问题、检索资料、整理文档和生成回答交给 Dify 里的工作流和 Agent 完成。

- 学生通过对话查政策、看活动、办事情，答复附官方出处。
- 教师查看本院议题看板、专题研判、工作资料库和学生成长画像，也能直接向教师 Agent 提问本院数据。
- 管理员维护账号与名册、审核入库资料、管理采集任务和查看 AI 用量。

## 主要功能

| 入口 | 能做什么 |
| --- | --- |
| 学生端 `/` | 政策与办事问答、学院活动与官方入口推荐、答复引用与原文跳转、历史会话与附件。 |
| 教师工作台 `/staff/` | 议题看板与专题研判、周报与趋势、数据口径、工作资料库（按岗位授权）、教师 Agent 问答、学生成长画像与档案入库。 |
| 管理端 `/admin/` | 账号与名册管理、教师授权、来源与资料管理、待审队列与自动审核、网页/OA 采集任务、知识库维护与回滚点、AI 用量与计费。 |
| 后台循环 | 知识库索引同步、网页目录采集、OA 公告采集、资料整理与自动审核、有效期复核与归档、学生档案入档、成长画像刷新、校园墙信息研判、热点推荐问题生成。 |

## 技术栈

| 层次 | 选型 |
| --- | --- |
| 后端 | Python 3.12（本机启动要求 3.10+）、FastAPI、Uvicorn、psycopg 3 |
| 数据库 | PostgreSQL 16，运行时使用低权限角色 `ssap_app` 并开启行级安全（RLS） |
| 前端 | Vue 3、TypeScript、Vite、ECharts |
| AI 编排 | Dify 1.20.0（Chatflow / Workflow / Agent / 知识库），模型与重排服务由 Dify 侧配置 |
| 网页与 OA 读取 | BeautifulSoup 正文提取；`oa-reader` 容器内用 Playwright 读取学校 OA 门户 |
| 文件解析 | python-docx、openpyxl、xlrd、python-pptx、pypdf、pypdfium2 + Tesseract OCR、LibreOffice 兜底 |
| 测试与交付 | unittest、Playwright、Node 内置测试、GitHub Actions、Docker Compose |

## 系统架构

```mermaid
flowchart LR
    B[浏览器<br/>学生端 / 教师端 / 管理端] -->|HTTP :8080| A[FastAPI 应用<br/>demo.py + campus 模块]
    A --> DB[(PostgreSQL 16<br/>ssap_app 运行 / demo 迁移)]
    A -->|Service API / Console API| D[Dify 1.20.0<br/>Chatflow + Workflow + 知识库]
    D -->|工具回调 /api/dify/*| A
    A -->|内部网络| OA[oa-reader<br/>Playwright 读取学校 OA]
    CW[校园墙采集服务<br/>独立 systemd 用户服务] -->|POST /api/intake/campus-wall| A
```

几条关键分工：

- **一个 FastAPI 应用**：`demo.py` 是唯一入口，业务代码按领域放在 `campus/` 包里。静态页面由镜像内构建好的 `web/` 产物提供。
- **两种数据库身份**：应用只用 `ssap_app`（没有建表权限，受行级安全约束）；数据库迁移用 `SSAP_MIGRATION_URL` 指定的高权限连接，只在迁移时使用。
- **Dify 负责理解与生成**：问答、分流、资料整理、表格识别、成长画像等工作流都在 Dify 内执行；它们通过 `/api/dify/*` 回调平台，由平台做权限校验、候选资料复核和审计。
- **`oa-reader` 独立容器**：只负责登录学校 OA、读取公告和下载附件，不对宿主机暴露端口。
- **校园墙采集独立运行**：不在 Compose 里，也不由 `./start.sh` 启动，需要单独安装和守护。

更细的模块职责见 [架构与模块地图](docs/architecture.md)。

## 目录结构

```text
.
├── demo.py              # FastAPI 唯一入口：登录会话、问答代理、Dify 回调、采集与页面接口
├── identity.py          # 本地账号、角色、会话与密码规则，也可当作命令行工具使用
├── campus/              # 平台业务模块，按领域划分（新增功能优先放这里）
│   ├── schema.sql       # 基础表、索引与幂等升级语句
│   ├── crawler.py       # 网页目录采集与正文提取
│   ├── tasks.py         # 采集任务队列、暂停/恢复/重启与附件分卷入档
│   ├── oa.py            # OA 任务、登录次数限制与 reader 调用
│   ├── records.py       # 学生成长记录清单解析、比对与入库
│   ├── store.py         # 资料可见性、版本授权与检索
│   └── ...              # 审核、索引、问答、画像、校园墙、管理端等模块
├── oa/                  # 学校 OA 阅读容器与检查工具（oa/reader.py、oa/check.py）
├── campuswall/          # 校园墙榜单采集服务（微信桌面自动化），独立运行
├── dify/                # Dify 工作流源码、提示词、Skill 与自动部署配置
├── web/                 # Vue 3 + TypeScript 前端（学生端、教师端、管理端）
├── migrations/          # 增量 SQL 迁移，按编号顺序执行
├── scripts/             # 启动、Dify 部署、资料审核、有效期复核等运维脚本
├── docs/                # 建设方案、架构、运行手册、专题提示词与验收记录
├── tests/               # Python 单元/集成、RLS、Playwright 与隔离测试环境
├── compose.yaml         # 平台编排：db / app / oa-reader / migrate / validity-check
├── Dockerfile           # 多阶段构建：先构建前端，再组装 Python 运行镜像
├── start.sh / start.cmd # 一键启动脚本（Linux/macOS 与 Windows）
├── requirements.txt     # 后端 Python 依赖
└── CLAUDE.md            # 项目记忆与运维踩坑记录（给后续开发者和 AI 代理看）
```

## 快速开始

### 环境要求

- Python 3.10 或更高版本（只用来执行启动脚本）
- 正在运行的 Docker 和 Docker Compose V2（需要支持 `docker compose up --wait`）
- Linux 上需要 Docker Engine 和 Compose V2；Windows、macOS 可以用 Docker Desktop
- 首次构建需要能访问 PyPI 和 Debian 软件源（慢的话在 `.env` 里配置镜像，见下文）

### 启动

在项目根目录执行：

| 系统 | 命令 |
| --- | --- |
| Windows（PowerShell 或命令提示符） | `.\start.cmd` |
| macOS / Linux | `./start.sh` |

启动脚本会依次完成这些事：

1. 检查 Python、Docker 和 Compose；
2. 按需创建 `.venv`，生成或补充 `.env` 里的初始密码；
3. 构建镜像，启动数据库，执行数据库迁移和行级权限检查；
4. 如果 `.env` 里配置了 `DIFY_DEPLOY_CONFIG`，自动部署 Dify 工作流并执行双端验收；
5. 等待应用和数据库通过健康检查。

启动成功后访问 `http://localhost:8080/login`。应用默认只监听本机。

重复运行启动脚本会继续使用已有的 `.env` 和数据库卷，不会丢数据。停止服务用 `docker compose down`（数据库卷会保留）。

> 不要随意执行 `docker compose down -v`：这会删除数据库卷。正式实例的 `ssap_info_feedback` 卷里存着全部账号、资料和审核记录。

### 默认账号

| 角色 | 账号 | 初始密码所在位置 |
| --- | --- | --- |
| 学生 | `student01` | 项目根目录 `.env` 的 `STUDENT_DEMO_PASSWORD` |
| 教师 | `teacher01` | 项目根目录 `.env` 的 `TEACHER_DEMO_PASSWORD` |

默认教师账号属于信息学院、岗位为辅导员，拥有本院研判权限。首次启动时账号和初始密码会写入数据库，之后重启不会重置密码。

首次部署还需要管理员导入已获准的来源和资料，具体命令见 [运行手册](docs/operations.md)；合成演示资料可以用 `docker compose exec app python scripts/register_fixtures.py` 登记并发布。

## 配置说明

所有配置都写在项目根目录的私有文件 `.env` 中（不进入 Git）。改完 `.env` 后需要**重建容器**才会生效，单纯重启不会重新读取。

| 分组 | 常用变量 | 说明 |
| --- | --- | --- |
| 数据库与安全 | `SSAP_APP_PASSWORD`、`SSAP_MIGRATION_PASSWORD`、`SSAP_DB_SIGNING_KEY` | 应用与迁移的数据库密码、事务签名密钥；`SSAP_DB_SIGNING_KEY` 同时用于派生稳定的会话签名，改它会立即使已有登录状态和 OA 会话失效。 |
| 演示账号 | `STUDENT_DEMO_PASSWORD`、`TEACHER_DEMO_PASSWORD`、`SSAP_ADMIN_PASSWORD` | 初始演示账号和管理端密码，由启动脚本生成或由部署方填写。 |
| Dify 接入 | `DIFY_DEPLOY_CONFIG`、`DIFY_CHAT_BASE_URL`、`DIFY_STUDENT_CHAT_KEY`、`DIFY_TEACHER_CHAT_KEY`、`DIFY_KNOWLEDGE_*`、`DIFY_DATASETS` | 配置 `DIFY_DEPLOY_CONFIG` 后由 `./start.sh` 自动部署并回填各工作流 Key；手动接入时按 [Dify 使用说明](dify/README.md) 填写。未配置时问答接口返回「暂不可用」。 |
| 反向代理与 HTTPS | `COOKIE_SECURE`、`FORWARDED_ALLOW_IPS` | 部署到 HTTPS 时打开 `COOKIE_SECURE`；经过 cloudflared、nginx 等代理时要正确设置 `FORWARDED_ALLOW_IPS`，否则带来源校验的写接口会返回 403。 |
| 问答调用上限 | `SSAP_CHAT_MAX_CALLBACKS`、`SSAP_CHAT_MAX_REJECTED`、`SSAP_CHAT_MAX_SECONDS` | 单轮问答允许的工具回调次数、连续被拒次数和总时长，超过后平台主动停止 Dify 运行。详见 [运行手册](docs/operations.md#单轮问答的调用上限)。 |
| 采集与回调凭据 | `CAMPUS_WALL_TOKENS`、`DIFY_INSIGHTS_TOKENS`、`DIFY_INGEST_TOKENS` | 校园墙上报、研判数据导入、资料整理回调使用的 `token:范围` 凭据。 |
| 构建加速 | `PIP_INDEX_URL`、`APT_MIRROR` | PyPI 和 Debian 源较慢时改成国内镜像，例如 `https://pypi.tuna.tsinghua.edu.cn/simple`、`mirrors.tuna.tsinghua.edu.cn`。 |

完整的变量清单和默认值可以直接看 [compose.yaml](compose.yaml)；知识库与模型接入见 [知识库与模型问答](docs/knowledge-model.md)。

## 常用操作

### 账号管理

管理员在部署主机上通过 `identity.py` 操作：

```sh
docker compose exec app python identity.py list
docker compose exec app python identity.py create 20230001 student
docker compose exec app python identity.py role 20230001 teacher
docker compose exec app python identity.py disable 20230001
docker compose exec app python identity.py password 20230001
```

给账号授予院系、岗位和研判权限：

```sh
docker compose exec -T app python -m campus.operations --operator 实际操作人 grant 20230001 信息学院 --position 辅导员 --insights
```

变更密码、角色或启用状态后，该账号已有的登录会话会被撤销，需要重新登录。用户自行设置的密码要求 8–256 位，包含字母、数字和特殊字符各至少一个。

### 资料审核与发布

来源登记、资料入库、审核、发布、撤回和匿名事件导入都通过 `campus.operations` 完成，默认只做检查，确认后再执行。完整字段说明和示例见 [运行手册](docs/operations.md)。常用的采集后处理脚本：

| 脚本 | 用途 |
| --- | --- |
| `scripts/auto_approve_reviews.py` | 查看/执行采集网页的自动处理、重读失败页、恢复误拒工单、查看知识库回滚点。 |
| `scripts/decide_pending_reviews.py` | 批量处理待审工单，支持按新口径重新打开此前批量拒绝的工单。 |
| `scripts/recategorize_materials.py` | 把已入库资料在类别之间迁移。 |
| `scripts/review_validity.py` | 复核资料的有效期和归档状态。 |

这些脚本默认只打印计划，加 `--apply --operator <实际操作人>` 才会真正写入。

### 数据库迁移

```sh
docker compose --profile maintenance run --rm migrate
```

迁移入口是 `python -m campus.migrate`。涉及表结构或函数的改动必须同时在干净数据库上验证一次（`tests/isolated/run.sh` 会自动做）；`CREATE OR REPLACE FUNCTION` 不能改变返回类型，需要先 `DROP` 再建。

### 查看日志

```sh
docker compose logs -f app           # 应用日志
docker compose logs -f oa-reader     # OA 读取失败的真实原因看这里
```

## 数据采集与来源

平台支持三类来源，入库后的审核、版本、权限和引用规则一致：

| 来源 | 入口 | 说明 |
| --- | --- | --- |
| 网页目录采集 | 管理端任务 / `campus/crawler.py`、`campus/tasks.py` | 按站点范围和目录抓取页面、提取正文、下载附件，交给信息 Agent 整理成待审资料。规则见 [网页采集任务](docs/web-collection-tasks.md)。 |
| 学校 OA 公告 | `oa-reader` 容器 / `campus/oa.py` | 用已登录的学校账号读取 OA 公告和附件。**同一时间只允许一个学校账号登录，单个账号 15 分钟内最多尝试登录 3 次**；自动登录与人工登录合计。同一账号的多个采集任务共用一个登录会话，一次登录后一起恢复；读取公告时同时取回正文和全部附件清单，下载也在该会话内完成，避免反复登录触发风控。 |
| 校园墙榜单 | `campuswall/`，独立 systemd 服务 | 读取微信小程序「云上校友圈」的今日榜和本周榜，按契约上报到 `/api/intake/campus-wall`。安装、配置和排障见 [采集服务说明](campuswall/README.md)。 |

资料按类别进入不同知识库：**学工数据**、**通用知识**、**工作资料**和**学生信息**按内容判定谁能看；过期资料会进入「过期资料」知识库保留一年，检索不到新资料时可作为旧参考返回并标注「已过期，仅供参考」。

附件支持 Word、Excel（含旧版 `.xls`）、PowerPoint、PDF（含扫描件 OCR）、RTF、压缩包等格式，单文件上限 100 MiB，正文上限 30 万字；超长附件会自动分卷入库。

## 测试与质量检查

| 层次 | 命令 | 说明 |
| --- | --- | --- |
| 文档与静态检查 | `python3 scripts/check_docs.py` | 检查专题提示词顺序和全部 Markdown 本地链接。 |
| 语法检查 | `python3 -m compileall -q demo.py identity.py campus scripts oa campuswall tests/python` | 编译全部 Python 模块。 |
| Dify DSL 一致性 | `python3 dify/apps/render_dsl.py --check` | 确认 `dify/apps/*.app.yaml` 与生成器一致；改了图或提示词要先运行 `render_dsl.py` 重新生成。 |
| 前端单测与类型检查 | `cd web && npm test && npm run typecheck` | 需要 Node 22，覆盖 Markdown 渲染安全、研判分段等纯逻辑。 |
| Python 单元/集成测试 | `python -m unittest discover -s tests/python` | 部分用例需要 `DATABASE_URL`，本地建议在隔离环境里跑。 |
| RLS 与隔离回归 | `tests/isolated/run.sh [镜像]` | 在一次性 Docker 网络和 PostgreSQL 上按 CI 顺序跑迁移、DSL、文档、RLS 和 Python 测试，不碰正式环境。`tests/isolated/keep.sh up\|run\|down` 是常驻版本。 |
| 采集器测试 | `python3 -m unittest discover -s campuswall/tests -t campuswall` | 不需要显示器和平台。 |
| 浏览器端到端 | 见 `.github/workflows/demo.yml` | 需要已启动的应用和隔离测试数据库。 |

更多约定见 [测试入口与约定](tests/README.md)。**不要在正式 app 容器里运行 `tests/python`**，数据库用例会直接写入 `DATABASE_URL` 指向的库。

## 开发流程与约定

- 从最新 `main` 建功能分支开发，改动包括页面、服务、迁移、测试和文档；运行相关回归测试后再提交 PR。
- 合并到 `main` 前，CI 会执行文档检查、编译、DSL 检查、前端单测与类型检查、Python 测试、RLS 和浏览器流程。
- 修改 `dify/apps/build_graphs.py`、提示词或嵌入 Dify Code 节点的模块（如 `campus/version_payload.py`、`campus/version_governance.py`）后，必须运行 `python3 dify/apps/render_dsl.py` 重新生成 DSL。
- 修改表、视图或函数时，同时检查 `campus/schema.sql` 和 `migrations/001_profiles.sql` 末尾的 `GRANT`，两边都要有。
- 改了 `.env`、镜像内文件或 Python 依赖后，用 `./start.sh` 重建；在配置了 `DIFY_DEPLOY_CONFIG` 的机器上**不要**裸跑 `docker compose up` 重建应用容器，否则会丢失 Dify 网络和部署配置。
- 数据库迁移、问答和资料处理踩过的坑都记在 [CLAUDE.md](CLAUDE.md)，动手前值得先扫一眼。

## 安全与权限

- **账号与角色**：账号分学生、教师、管理员；会话有效期 8 小时，密码、角色或启用状态变化会立即撤销已有会话。
- **行级安全（RLS）**：应用以 `ssap_app` 身份运行，数据库事务内通过 `ssap_claim` 声明当前身份，查询结果自动按角色、院系和岗位裁剪。详见 [行级安全设计](docs/rls-security.md)。
- **资料访问**：学生信息按学院隔离；其余资料默认全校可检索。工作资料仅教师可查；学生向工作资料发起的引用会返回 404。
- **引用复核**：AI 返回的每条引用都会由平台按当前身份重新校验，无权或已失效的引用会被剔除，不会直接展示给用户。
- **OA 登录限制**：平台与 `oa-reader` 两侧共同执行「单账号单会话、15 分钟内最多 3 次登录尝试」，开发、排查或脚本都不得绕过。
- **单轮问答保护**：单轮问答的回调次数、连续拒绝次数和时长都有上限，触发后平台会通过 Dify 接口停止运行，防止 Agent 循环消耗。

## 接入真实校内环境还需准备

当前仓库完成的是平台能力和自动化验收。要在学校正式环境运行，还需要校方确认并提供：统一身份认证接入、真实 OA 门户与账号、获准的资料来源和归口审核人员、Dify 与校内模型服务、校园墙采集授权，以及数据留存和模型日志的审批。详细验收口径见 [开发方案](docs/development.md)。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [架构与模块地图](docs/architecture.md) | 运行拓扑、后端模块职责、数据与迁移、测试与 CI。 |
| [运行手册](docs/operations.md) | 账号授权、来源与资料导入、研判导出、Dify 接入、问答调用上限。 |
| [开发方案](docs/development.md) | 需求依据、页面与验收、服务关系、试点验收。 |
| [知识库与模型问答](docs/knowledge-model.md) | 有效期与历史资料、Dify 检索与索引同步、文件导入、多场景调度。 |
| [行级安全设计](docs/rls-security.md) | 数据库角色、事务内声明和权限自检。 |
| [网页采集任务](docs/web-collection-tasks.md) | 目录采集范围、正文提取规则和附件处理。 |
| [教师资料审核契约](docs/teacher-material-review-contract.md) | 资料提交、自动审核、回滚点与审核页面约定。 |
| [学生档案入库](docs/student-records.md) | 成长记录、名册与档案入库流程。 |
| [教师数据分析](docs/teacher-data-analysis.md) | 教师查询本院数据的授权、SQL 快照与答复规则。 |
| [校园墙榜单采集服务](campuswall/README.md) | 微信自动化、页面文字读取、安装配置与排障。 |
| [Dify 使用说明](dify/README.md) | 工作流导入、双端自动部署与验收、DSL 生成与核对。 |
| [测试入口与约定](tests/README.md) | 各层测试怎么跑、隔离环境与测试约定。 |
| [开发提示词](docs/prompts/01-foundation.md) | 按专题拆分的实现提示词，从工程基础到试点验收共 10 篇。 |
| [单个开发智能体执行说明](docs/agent-runbook.md) | 需求评估、实现、测试合并和交付流程。 |

项目早期的建设方案与需求文档在 `docs/` 目录下（如 `docs/智汇学工-智能学工平台建设方案（学生端简化版）.docx`）。
