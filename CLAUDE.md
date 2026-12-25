# 智绘学工 · 项目记忆

本文件是给后续开发轮次（含 AI 代理）看的运维手册。只写**踩过坑、验证过**的事实。每条附证据或来源。

## 账号登录规则（硬性，2026-12-20 用户口径）

学校统一身份认证账号（OA 校园账号）的登录必须同时满足：

1. **不允许同时登录多个账号**：同一时间只能有一个学校账号处于登录/已登录状态，不同账号的登录请求一律拒绝。
2. **单个账号不允许超过三次登录尝试**：每个学校账号在 15 分钟内最多尝试登录 3 次（自动登录与手动认证合计）；达到上限后平台停止登录，等 15 分钟窗口过去或人工处理。

**无论是 Agent 还是平台本身都不允许违反**：Agent 不得为了排查或测试反复调用统一身份认证登录、不得写脚本重新登录、不得并行使用多个账号；平台代码（自动登录、手动认证弹窗、采集任务、脚本）也必须受这两个限制。需要登录时等用户明确说可以开始。唯一例外：人在手动认证弹窗里遇到次数上限后，可点击「忽略限制，继续登录」按钮（请求带 `override: true`，后端 `campus_oa` 与 `oa/reader.py` 均只放行该手动请求，仍会记录一次尝试）。

平台侧实现：`campus_oa.LOGIN_LIMIT = 3` / `LOGIN_WINDOW_MINUTES = 15` 与 `campus_login_attempts` 表记录每次尝试（`campus_oa._try_login`、`/api/staff/oa` 的 `login` 动作检查并写入）；`oa/reader.py` 的 `login()` 再次检查多账号冲突与 3 次上限。个人中心的 OA 账号管理显示近 15 分钟已用尝试次数。

**OA 采集会话与一次取全（2026-12-25，`fix/oa-session-and-batch-fetch`）**：reader 句柄改为按学校账号（`campus_oa.session_handle`），同一账号的所有采集任务共用一个登录会话；一次登录恢复该账号全部等待任务，取消单个任务不再关掉其他任务在用的会话。读取公告时 reader 在同一个页面缓存正文和 `attsdata` 里的全部非图片附件，平台的 `attachments`/`attachment` 改为调用 reader 的 `attachments`/`download` 动作（浏览器上下文内下载），彻底去掉平台侧复制 cookie 的 httpx 请求——2026-12-25 05:06 实测就是 `attachments()` 用 cookie GET 公告页收到「被迫下线」，登录成功仅 15 秒。自动登录每个账号每轮只试一次，已有有效会话时直接复用不消耗登录次数；失败或会话掉线后的重试退避为 5 分钟、15 分钟（仍是 15 分钟最多 3 次，Auto + 手动合计）。reader 的 `read`/`refresh_links`/`download` 都把「被迫下线」页判成 409 登录失效，不再当成 502 页面失败。`oa/reader.py` 改了要重建 `oa-reader` 镜像（`./start.sh`）。

**登录容易掉的原因与处理（2026-12-20 排查）**：`campus_oa._SALT` 原本是每个 app 进程随机生成，每次部署/重启 app 后 reader 里的已登录会话键（`job_key`）就对不上，下一请求报「本次认证已结束」、任务暂停，看起来像登录掉了；现改为从 `SSAP_DB_SIGNING_KEY` 派生的稳定值，不要再改回随机值。另外 app 重启、重新登录会在 reader 留下旧的已登录浏览器上下文：同一账号再次登录时，reader 会先关闭该账号的旧会话（`oa/reader.py` `login()`），任务收到登录失效时也会 `campus_oa.release` 关闭 reader 会话，避免同一账号多个 OA 会话互相「被迫下线」。`_session_lost` / `_login_address` 日志会写明是“被迫下线页面”还是“跳转到登录地址”。2026-12-20 12:37–12:39 又一次：开启自动登录后，每次登录成功约 30 秒就收到「被迫下线」页；与后台每 30 秒一次的状态探活（`_probe_accounts` → reader `status probe` → `context.request.get(INDEX)`）时间吻合。已去掉对 OA 的探活请求：`_session_state` 只向 reader 查询本地是否持有已绑定会话，`reader` 的 `status` 动作也不再访问 OA；不要再加后台 OA 探活。自动登录遇到尝试窗口已满时不消耗 `login_retries`，等窗口过去后自动继续。注意：登录尝试 3 次/15 分钟的上限对人工和自动合计，诊断期间已经用掉的次数不会因部署重置。

## 0. 开工前先做的事

1. **读上一轮怎么做的**。QA 栈目录 `/home/marktom/ssap-qa-dify/scripts/` 里有现成的工具（`dify_admin.py` 命令行登录、`dify_probe_retrieve.py` 检索探针）。先 `ls` 这个目录再动手。本轮最大的时间浪费就是没读它，自己造了一条"浏览器传 JSON"的路。
2. **分析超过 3 轮还没定位 → 停下来加日志/找现成工具**，不要继续在同一个方向上重试。

## 1. 环境 topology（2026-12-08 核实）

| 项 | 值 |
|---|---|
| Dify | 1.20.0 Community，Studio `http://127.0.0.1:18090`，Console API `/console/api`，Service API `/v1` |
| Dify Compose 项目 | `/home/marktom/ssap-qa-dify/deploy/`，项目名 `ssap_qa_dify`（**不是**目录名 `deploy`），`.env` 在 `deploy/.env` |
| FastAPI Compose 项目 | 仓库根目录，项目名 `ssap_info`，`.env` 在仓库根（gitignored，0600） |
| 公网 | `https://ssap.cyberpioneer.club` 经 cloudflared 隧道转到 `127.0.0.1:8080`，即 `ssap_info` 这套栈本身（2026-12-14 核实）。app 容器要带 `FORWARDED_ALLOW_IPS=172.18.0.1`（写在 `.env`，由 `compose.yaml` 传入），否则带来源校验的写接口一律返回 403「审核请求必须来自智绘学工页面」 |
| Docker | 需要 `sudo -n docker`（socket 权限） |

**两个 Compose 网络互不相通**：`ssap_info_default` 与 `ssap_qa_dify_default` 是独立 bridge。FastAPI 容器要调 Dify、Dify 的 HTTP 节点要回调 FastAPI，app 容器必须同时在两个网络里。

- **带 `DIFY_DEPLOY_CONFIG` 时，平台只用 `./start.sh` 启动或更新**（2026-12-09 实测）。`scripts/dify_deploy.py` 自己生成 compose override，把 app 容器接入 Dify 网络，并通过环境变量传入 DIFY_* 配置。
- **不要用裸 `docker compose up` 重建 app**：那样只有 `compose.yaml` + `.env`，网络要手工重连；而且 `.env` 里的 `DIFY_DATASETS`、`DIFY_DATASET_ID` 一旦与知识库 Key 的授权范围对不上，索引循环每次同步都报 `Dify GET /documents: HTTP 403`（2026-12-09 实测：两小时 2073 行；已发布的资料不受影响，但新审核通过的资料会一直停在待生效，因为 `activate_version` 只在同步成功时执行）。判断方法：`docker inspect` 的 `com.docker.compose.project.config_files` 标签里应有 `.state.json.compose.json`。
- 只有确实用裸 compose 启动过，才需要手工接入网络：
  ```bash
  sudo docker network connect ssap_qa_dify_default ssap_info-app-1
  ```
- FastAPI 在 Dify 网络里的 IP 固定为 `172.31.250.17`（只要不换子网）。
- Dify 的 HTTP 节点走 `ssrf_proxy`，私有网段默认被拒。要把 FastAPI IP 加进白名单：
  ```bash
  sudo docker exec ssap_qa_dify-ssrf_proxy-1 sh -c 'sed -i "s|^acl dify_allowed_private_networks dst .*|acl dify_allowed_private_networks dst 172.31.250.1 172.31.250.17|" /etc/squid/dify_allow_private.conf && squid -k reconfigure'
  ```
  同时改 `deploy/.env` 的 `SSRF_PROXY_ALLOW_PRIVATE_IPS` 让重建后仍生效。
- **不要**对 Dify Compose 用错项目名（`docker compose -f docker-compose.yaml` 不带 `-p ssap_qa_dify` 会创建 `deploy-*` 容器并把原 ssrf_proxy 停掉）。
- 宿主机 `127.0.0.1:8080` 只有本机能访问；**浏览器（远程桌面）访问不到 8080**，只能访问 18090。

## 2. Dify 学生端自动部署

配置见 [Dify 使用说明](dify/README.md)。`./start.sh` 按 `DIFY_DEPLOY_CONFIG` 调用 `scripts/dify_deploy.py`，并使用目标工作区的项目资源 ID。此前 QA 主机私有脚本支持的人工命令，记录在提交 `e3914fe`。

## 3. Dify 1.20.0 已验证的行为（源码级证据）

| 行为 | 证据 | 影响 |
|---|---|---|
| blocking `chat-messages` 返回 `data: null`，Answer 节点变量不进响应 | `tests/fixtures/dify-blocking-*.json` | 结构化字段必须走 **streaming** 的 `node_finished.outputs`（已验证可取到 Code 节点全部 outputs） |
| Agent Node v2 **不对空正文重试** | `graphon/nodes/base/node.py:277` `retry` 恒 False；`agent_v2/agent_node.py` 只在 declared outputs 类型校验失败时重试 | 空正文只能靠 declared outputs（`required: true`）让 backend 的 `final_output` 工具兜底；pydantic-ai 默认 `max_output_retries=1` |
| Agent 节点 `retry_config` 不能为 `null` | sync 校验报 `Input should be a valid RetryConfig` | 传 `{"max_retries":0,"retry_enabled":False,...}`（虽然不生效） |
| Workflow Tool 提供者**固定绑定创建时的 workflow 版本** | `tool_workflow_providers.version` 列 | 重新发布 workflow 后**必须**再调 `workflow/update`，否则工具仍跑旧图 |
| Secret 环境变量存空串 | 旧 DSL `value: ''` → 三个应用的 `SSAP_DIFY_TOKEN` 实际解密为 `''` | 由自动部署程序写入工作流的秘密环境变量；`Workflow.environment_variables` 属性解密后 `len` 应 > 0 |
| `environment_variable_patch` 可随 draft sync 一起发 | `SyncDraftWorkflowPayload` 字段 | 不需要单独的 env 接口 |
| KR 节点元数据在 `metadata.doc_metadata` 下 | 实测 | Code 节点兼容顶层和嵌套两种 |
| `metadata_filtering_mode: manual` 的 `value` 可引用 `{{#scope.role#}}` | 实测（检索工具） | 检索时过滤，不是事后过滤 |
| Studio 画布**不显示** Chatflow 里的 Agent 节点 | 页面 `data-enable-agent-v2-in-chatflow="false"` | 只是前端 flag；API 发布和运行都正常。改它要改 web 容器 env 并重建 |
| Dify 网络 `api` 容器的别名是 `api`，**不是** `dify-api` | `docker inspect ... Aliases` | FastAPI 的 `DIFY_CHAT_BASE_URL=http://api:5001/v1` |
| 发布 roster Agent 后 `enable_api/enable_site` 自动变 true | 实测 | 每次发布后 `POST /agent/{id}/api-enable {"enable_api": false}` |

## 4. FastAPI 侧要点

- **`campus/schema.sql` 的顺序陷阱**：`campus_versions` 的 CHECK 迁移（`DO $$ ... ALTER TABLE`）必须放在 `CREATE TABLE campus_versions` **之后**。放在前面 → 干净 DB（CI）上表不存在直接崩（`exited (3)`），本地已有表的库却测不出来。**任何 schema 改动都要用干净库验一次**：`sudo docker compose down -v && sudo docker compose up -d`（只在测试实例上这样做；正式实例的 `ssap_info_feedback` 卷不能删）。
- 改了 `build_graphs.py` 之后**必须重新渲染 DSL**：`cd dify/apps && python3 render_dsl.py`，否则 `.app.yaml` 和图脱节。

- `.env` 由 `compose.yaml` 的 `${VAR:-}` 读取；**改 `.env` 后必须重建容器**才生效，热重启不够。带 `DIFY_DEPLOY_CONFIG` 时用 `./start.sh`（它会按新配置重建 app）。
- **镜像构建的 apt 源**：`APT_MIRROR`（同 `PIP_INDEX_URL`，写在 `.env`，`compose.yaml` 传给 Dockerfile，默认 `deb.debian.org`）。tesseract 那 34.7 MB 从 Debian 官方源只有 ~19 kB/s，**1833 秒**（2026-12-10 实测）；设为 `mirrors.tuna.tsinghua.edu.cn` 后整层 61 秒（下载本身 3 秒，其余是语言包解压）。服务器 `.env` 已设。
- **`./start.sh` 在 `Container ssap_info-app-1 Starting` 处报 `failed to set up container networking: Address already in use`**：`172.31.250.17` 当时并没有被任何容器占用，是 host 上 `warp-svc` 在网桥上残留的邻居表项撞上了固定 IP 的分配，属偶发（2026-12-11 连续两次，手工 `docker start ssap_info-app-1` 立即成功）。处理：`docker start` 该容器，再手工补跑冒烟（`exec app python scripts/register_fixtures.py --student-smoke` + 一次 `/api/questions`）。
- **`scripts/register_fixtures.py` 的合成资料日期已固定为 `date(2026, 11, 9)`**（此前是 `date.today() - 30`）。`stage()` 逐字段比对已存在的 v1，日期每天漂移会让**任何非登记当天的 `./start.sh`** 在冒烟处报 `同一版本的内容已变化`（2026-12-10 踩到）。
- **镜像构建的 pip 源**：`PIP_INDEX_URL`（写在 `.env`，默认 PyPI，`compose.yaml` 传给 Dockerfile）。这台机器直连 PyPI 很慢：Pillow 的索引页 1.9 MB 要 43 秒，`requirements.txt` 一变、pip 层缓存失效，构建就以 `No matching distribution found for Pillow` 失败（2026-12-09 实测，262 秒后失败）；7897 代理更慢。设为 `https://pypi.tuna.tsinghua.edu.cn/simple` 后同一层 20 秒装完（同日实测）。Docker 构建内部无法从外部注入 pip 配置，所以只能走构建参数。
- **不要在正式的 app 容器里跑 `tests/python`**：其中的数据库用例直接写 `DATABASE_URL` 指向的库，靠 CI 用一次性数据库兜底。2026-12-09 在正式容器里跑过一次：数据行随事务回滚了，但 `accounts`、`campus_versions` 的自增序列被占用（跳号，无害）。要本地跑就指向一次性数据库。
- `DIFY_CHAT_BASE_URL` 有值但 `DIFY_*_CHAT_KEY` 为空 → 启动直接报错（设计如此）。CI 故意不配置。
- `DEMO_ACCOUNTS_ENABLED=true` 是 CI/本机专用开关；`/api/dev/*` 端点只在它为 true 时存在。
- 演示账号 `student01` / `teacher01`，密码在 `.env`（`scripts/init_accounts.py` 生成，≥12 位）。
- 索引循环 `campus_indexing.run` 每秒轮询；每次失败 `next_attempt` 推后 60s。重启后前几次"连接失败"是网络还没连上，正常。
- **目录采集不限制内网与公网地址**（2026-12-14 按用户要求去掉了「仅允许访问公网地址」的保护）：学校的公开网站在校内解析成私有地址，例如 `ie.cufe.edu.cn` → `proxy.cufe.edu.cn` → `10.13.60.4`，容器可以直连。采集器仍只走 80/443、同一目录，并遵守 robots.txt。
- **采集器的正文识别**（2026-12-15，`campus_crawler.extract`，规则见 `docs/web-collection-tasks.md`）：先认内容系统标记的正文容器，没有标记时按自有文字的分布找主区域。两个踩过的坑：① 清理规则曾整体删除 `<form>`，而 VSB 9 把新闻正文包在投票表单里，`ie.cufe.edu.cn` 一个任务 100 页有 53 页因此被删光正文；② 旧回退规则是「整页链接数 > 段落数即目录页」，模板不在选择器表里的站点全部中招（VSB 9 的正文 id 带编号，`#vsb_content` 对不上）。
- **BeautifulSoup 4.13 的元素相等和哈希按内容算**：两个内容相同的 `<p>x</p>` 相等且同哈希。`Tag` 对象做字典键或集合成员时，每次查找都会序列化整棵子树，5000 段的页面要 40 秒以上。一律按 `id(tag)` 作键。
- `Knowledge` 是 frozen dataclass 且有 `@lru_cache` 方法 → **所有字段必须可哈希**；`datasets: dict` 用 `field(compare=False, hash=False)`。
- **密码规则**（2026-12-21 用户口径：8 位以上，字母、特殊字符和数字，不用过于复杂）：用户自己设置的密码 8–256 个字符，字母、数字、特殊字符各至少一个，**仅此而已**（不分大小写、不查常见密码，不要再加严）。判定只在 `identity.password_problem` 一处，`/api/password`（`campus_admin.password`）和 `identity.py password` 都调它，不合规时 422 带中文原因；个人信息页只写提示和 `minlength`。空格不算特殊字符。体验账号和 `SSAP_ADMIN_PASSWORD` 是部署方写在 `.env` 里的，仍是 ≥12 / ≥16。

## 5. 合成语料 → 平台版本（让真实引用通过校验）

Agent 返回的 `version_id` 必须是平台 `campus_versions.id`（bigint），否则 Code 校验节点剔除、降为 `no_evidence`。流程：

```bash
sudo docker exec ssap_info-app-1 python scripts/register_fixtures.py              # 登记 12 份 + 发布
sudo docker exec ssap_info-app-1 python scripts/register_fixtures.py --status     # 看 ready 状态
```

- `campus_indexing` 把它们写进 5 个分类知识库（`DIFY_DATASETS` 按类别映射），元数据 `ssap_version`（marker，用于权限检索）+ `ssap_version_id`（平台 bigint，检索工具返回它）。
- 手建的旧知识库（带无元数据的 `service-internship-certificate.md` 之类旧合成文档）已于 2026-12-09 清理；现在只有部署脚本管理的 5 个库，里面都是带元数据的 `ssap-<marker>` 文档。
- 平台类别新增了 `就业实习`（`campus/schema.sql` 用 `DO $$ ... ALTER TABLE` 幂等放宽 CHECK）。

## 5a. 目录采集的类别口径与审核阈值（2026-12-15 实测）

整站采集（`web_collections`）会把学院简介、师资页、书目全部送进审核队列：`ie.cufe.edu.cn` 一次 299 页 → 164 条工单。四个类别的边界必须分清（第一版混了，110 条介绍性页面被整批拒绝；第二版又把它们全塞进学工数据——用户再次纠正；2026-12-15 晚校官网主站 `www.cufe.edu.cn` 一次 219 张，一百多张采购招标公示又被归进学工数据——用户第三次纠正）：

| 类别 | 含义 | Dify 库 | 谁能看 |
|---|---|---|---|
| **学工数据** | 与学生发展**直接相关**，学生需要据此办理或参与：政策、通知、新闻、办事指引、活动、招生就业、讲座论坛 | `affairs` | 学生可检索 |
| **通用知识** | 学校其他相关信息：学院概况、院系机构、师资与领导介绍、专业与课程、科研项目、著作书目、合作院校 | `general` | 学生可检索 |
| **工作资料** | 学校**行政运转**和教师内部工作的信息，与学生发展无关：采购与招标、基建后勤、人事管理（编制外用工、人才引进计划、拟录用人选公示）、信息公开工作报告、内部安排、会议纪要 | `faculty` | 仅教师 |
| **学生信息** | 学生个人成长档案：名册、成绩、评优、谈话记录 | `records` | 仅教师（`Material.check_scope` 强制） |

学生问答检索 **学工数据 + 新闻政策 + 通用知识** 三个库；教师六个库全查。只有完全没有读者的页面才拒绝。

**判断看内容与谁有关，不看标题和文号**：采购公告即使由学校正式发文，也是工作资料，不是政策或学工数据；反过来，面向社会发布的招聘启事是就业实习，即使用人部门叫「采购与招标管理中心」。此前口径里没有行政运转信息的去处，「工作资料」只写了辅导员手册、内部安排、会议纪要，Agent 在工单备注里写「采购结果公示不属于学工数据/通用知识/学生信息口径……请教师核对是否应另设类别」，只好挑「最接近的候选」。

口径写在 prompt 里，平台另有一条**不依赖 Agent 用词的规则**兜底：`campus_version_payload.work_information(title)`，标题属于采购招标或人事管理的页面一律归工作资料、适用对象教师、判定 core（整理中断的除外）；招聘启事、招收简章不适用。该模块的源码嵌在资料整理工作流的 Code 节点里，**改它必须重新渲染 DSL 并 `./start.sh`**。

信息 Agent 的 prompt（`build_graphs.py: INFO_AGENT_PROMPT`）写明这个分法，并输出 `relevance`：`core`（值得师生检索，按口径归通用知识、学工数据或工作资料）/ `off_topic`（与学生和教师的工作都无关）/ `related`（无法判断）。`ticket_payload` 把它写进 `material_review_tickets.relevance` 并给 `off_topic`/`related` 各加一条 flag；待审队列按它排序，core 在前。

**发布日期与采集日期分开**：`comparison()` 把正文"发文日期"（`submit_page` 拼进正文的，来自 `web_pages.issued`）作为 `effective_on`，有显式"生效日期"标签仍优先；都没有的用 `LONG_EFFECTIVE = 0001-01-01`（`campus_version_payload`），表示长期有效、立即可见，**不再拿采集当天兜底**。`decide()` 对 `extraction_ok=false` 只要求类别和适用对象，不再要日期。

三个运维脚本（都走正规路径、默认只打印计划，2026-12-15 起随镜像打包）：
- `scripts/auto_approve_reviews.py`：采集网页的自动处理、按分类规则重新归类、改为全校可检索、知识库回滚点，见 5b。
- `scripts/decide_pending_reviews.py`：批量决定待审工单，`--reopen` 把此前批量拒绝的恢复为待审再按新口径决定。
- `scripts/recategorize_materials.py`：把已入库版本在类别间迁移。**只改 `category`**，其余交给索引循环：`campus_indexing.synchronize` 发现某行所在库 ≠ 版本类别对应的库，就按撤回处理（删远端文档+行），`next_job` 下一轮登记进新库。**不要用 `cancel_publication` 做迁移**——它按 document 清空所有版本的索引请求，同一份资料若有待生效版本会连坐。

改了 `INFO_FIELDS`、prompt 或 `manifest.yml` 的 datasets **必须 `./start.sh`**（会建新库、重发 Agent 和检索工具）。启动检查的学生问答接受 `answered` / `no_evidence` / `partial`——检查目的是确认 Agent 调了检索工具，学工数据库还在填充时 `partial` 是正确回答。

## 5b. 采集网页的自动处理、可见范围与知识库回滚点（2026-12-15/16 实测）

采集网页的工单在提单末尾由平台处理（`campus_intake.submit` → `campus_material_review.settle_automatically`），走审核页 `decide` 的同一条流程，提交人记为审核人，通过的工单标 `auto_approved`。

**标签和自动处理同出一个判定**（`campus_material_review.suggestion`，队列列表每行返回 `suggestion`）。第一版队列显示的是 Agent 的 `relevance`、拦下工单的却是平台自己的条件（已过期、疑似重复），于是出现「建议通过却没有通过」的工单，被用户指出。现在标签写什么，平台就做什么：

| 判定 | 依据 | 处理 |
|---|---|---|
| approve | Agent 判定 `core`；首次收录；运行完整结束；有摘要；未过期；库里没有重复 | 自动通过 |
| reject | Agent 判定 `off_topic`；失效日期早于今天（平台本来就不允许通过）；正文与已入库资料几乎相同，或已有标题相同的一份（同一篇文章挂在多个栏目） | 自动拒绝，意见以「自动拒绝：」开头 |
| review | 修订（会替换已审核的现行版本）；`related` 或没有判定；运行未完整结束；测试资料；**教师手动提交的资料** | 留给人，flag 前缀「待人工审核：」 |

- **只对采集网页**（`collected=True`，或工单挂在 `web_pages` / `web_revisions` 上）。教师手动上传、粘贴、按网址提交的资料一律「请核对 · 教师提交的资料，确认后入库」，平台不替提交人决定——上传的可能是内部文件。要放开是一行的事。
- `SSAP_REVIEW_AUTO_APPROVE=off` 关闭自动处理。自动处理在保存点里执行，出错只记日志、工单保留待审，不会中断采集。
- **整理中断的页面自动重读一次**：提单时运行超时或中断，先 `review.discard` 移除没有判定的工单（否则工作流会把自己的版本判成重复，走退回分支），再读一遍。此前留下的用 `scripts/auto_approve_reviews.py refile --apply`（`campus_tasks.refile`）。
- **自动拒绝可以恢复**：`reopen <工单号> --apply --operator …`（`reopen_rejected`），审核页没有撤销拒绝的入口。

**可见范围：只有学生信息分学院，其余资料全校可检索**（用户 2026-12-16 明确）。第一版里校官网主站的 219 张页面挂在 `web-ie-cufe-edu-cn`（信息学院）来源下，只有信息学院能检索，被指出不符合预期。

- 读者可见的学院**只看资料自己的 `campus_versions.department`**。来源的学院（`campus_sources.department`）只决定谁能在该来源下登记、采集、审核，不再限制读者（已从 `VISIBLE_VERSION_SQL`、`replacement_history`、`/api/staff/material-catalog` 去掉；核对过库里没有任何版本只靠来源的学院来限制）。学生端在 Dify 检索时本来就不按学院过滤，学院过滤只在平台授权这一步。
- 入库时（`decide` → `reader_college`）：`学生信息` 取登记来源的学院，来源不分学院时取审核人的学院；其余类别一律空（全校）。**工单的 `material.department` 保留登记时的学院**，那是审核范围，回滚后工单还能被原审核人看到。
- 管理端「可见学院」可以把学院来源下的资料改成留空（全校），但不能改成另一个学院。
- 此前入库的 370 份用 `school-wide --apply` 改为全校（`review.school_wide`），同时把索引行标回未就绪，索引循环重新打 `department=public` 并逐个核对可检索，370 份用了约 16 分钟（01:12–01:28），0 错误。

**实测**：任务 4 的 219 张 → 207 张自动通过、0 失败；第一轮留下的 12 张里 9 张自动拒绝（4 张已过期、5 张与库里页面正文相似度 0.96–0.996 或标题相同）、3 张整理中断的重读后通过（工单 421–423）。**待审核队列清空。** 207 份首次入库用了约 17 分钟，索引循环 0 错误。

**真实问答核对**：信息学院的学生问四六级考试封楼通告 → 从新入库的页面答出（引用 `/api/citations/1040`）；**经济学院的学生**问同一问题 → 同样答出、同一条引用；学生问采购中标公示 → `no_evidence`、无引用，工作资料的引用链接对学生是 404；信息学院的教师问采购公示 → 引用工作资料（见下面的检索路由）。**经济学院的教师**（临时账号）问采购公示 → 同样答出、6 条工作资料；问四六级封楼通告 → 答出；问那份只归信息学院的学生名册 → `no_evidence`。按平台规则逐条核对也是这样：经济学院的学生能读 265 份、教师能读 370 份，与信息学院相同，唯一差别是那份学生信息只归信息学院的教师。Dify 里的范围标记核对过 374 份：266 份 `public`/student、107 份 `public`/teacher、1 份 `信息学院`/teacher。

**检索路由要跟着分类口径走**：教师资料检索工具一次调用只查一个库，库由教师问答 Agent 给的 `category` 决定（`staff` = 教师工作库）。分类口径改了之后，教师问答的提示词还写着「教师工作用 staff」，Agent 把它理解成教师自己的工作——教师问「最近有哪些采购项目中标公示」时三次检索都落在别的库，答「没有收录」。提示词改为「教师工作资料用 staff（…以及采购招标、基建后勤、人事管理等学校行政运转信息）」后才答出来（1 次检索、8 条、全是工作资料）。**以后调整类别含义，要同时核对使用该类别的检索路由提示词。**

**回滚点**（`knowledge_checkpoints`）：记录当时知识库里的全部资料版本（已发布和已通过待发布）。登记采集任务时自动记一条（`campus_tasks.create`）；`apply` 在有工单要通过之前记一条。回滚只撤销**回滚点没有包含的自动通过**：`campus_checkpoints.restore` 在索引锁内移除 Dify 文档、删除资料版本、工单回到待审核；人工的通过、修改、撤回不受影响。版本是删除而不是撤回，这样工单可以重新审核。回滚点 #1 = 2026-12-15 20:39，272 个版本，即未接入校官网主站数据的状态；#1 之后的自动通过（含重读的 3 张）都在它的撤销范围内。

```bash
docker exec -it ssap_info-app-1 python scripts/auto_approve_reviews.py plan                       # 只打印：每张会被怎样处理
docker exec -it ssap_info-app-1 python scripts/auto_approve_reviews.py checkpoints                # 回滚点及其后的自动通过、各库篇数
docker exec -it ssap_info-app-1 python scripts/auto_approve_reviews.py restore 1                  # 回滚计划
docker exec -it ssap_info-app-1 python scripts/auto_approve_reviews.py restore 1 --apply --operator 实际操作人
```

`restore --apply` 只在一次性库上用模拟的知识库验证过，没有在正式环境执行。

**试跑信息 Agent 而不落工单**：工作流不能对已有的资料版本重跑（`compare` 节点把自己的版本判成重复，直接走退回分支）。把请求里的 `document` 换成属于另一来源的资料编号，Agent 照常运行，平台在写入前以 409「资料编号已归属另一来源」拒绝；从流式事件的 `node_finished`（`ssap_material_information`）读 Agent 的原始输出。改 prompt 后用这个办法核对，12 个页面约 1 分钟。

**用另一个学院的身份核对可见范围**：正式库只有信息学院的账号。建一个临时账号（`accounts` + `campus_access`），走 `/api/login` → `/api/questions` 问一次，再删掉它在该问里写下的行（`dify_tool_invocations`、`request_contexts`、`conversations`、`dify_end_users`、`sessions`、`campus_access`，以及 `campus_audit` 里 operator 等于该账号的行），否则管理端首页的活跃统计会多出一个不存在的学生。

**测试夹具里的网址不要带数字**：`uuid4().hex` 做的随机网址约每几百个页面出现一次连续 11 位数字，命中「个人手机号码」规则而 422（同一库上连跑 6 次失败 2 次）。`tests/python/test_review_relevance.py` 等既有用例仍是这种写法，偶发失败时先看是不是它。

`campus_tasks.create` 在未选来源时调用 `site_source`，而它在账户已有可用来源时直接沿用那个来源，不会按站点另建——所以校官网主站（`https://www.cufe.edu.cn/`，任务 4）的页面登记在信息学院站的来源 `web-ie-cufe-edu-cn` 下。这只影响谁能在该来源下登记和审核，不再影响读者；采集别的站点时仍应在表单里选对来源。

## 5c. 有效期标记、历史资料与过期知识库（2026-12-17 设计，用户口径）

**口径**：`expires_on` 是资料**仍有指导作用的最后一天**，粒度到天。报名/提交/申报的截止日就是它（「16 日前报名」→ 16 号）；有场次的活动（讲座、研讨会、考试、招聘、开会）填举行那天（六级 12 号考 → 12 号，13 号过期）；两者都有时以活动日期为准。当天仍现行，**次日凌晨**归档。规定、指引、介绍、师资书目等长期资料留空（长期有效）。

**存量问题**：此前 1210 张已通过工单里 `expires_on` 和 `usefulness` **一张都没有**——信息 Agent 按 prompt「没有明确依据留空」，而 `event_window()` 只认「讲座时间：」这类带标签的行，`会期：2026年9月22日` 对不上。所以「第九届龙马会计与财务学术研讨会」(版本 1051) `freshness_due=9999-12-31`，永远不会归档。published 669 份里 666 份没有失效日期。

**两套机制，各管一段**：

| 对象 | 做法 |
|---|---|
| 新资料 | 信息 Agent 的 prompt（`INFO_AGENT_PROMPT`）和 `INFO_FIELDS.expires_on` 改为上面的口径；`event_window()` 新认「会期/考试时间/举行时间/举办时间/活动时间/会议时间/日程」。`ticket_payload` 本来就读 Agent 的 `expires_on`。只有日期没有钟点的场次，`_apply` 把 `event_cutoff` 定在当天 23:59:59（北京时间），不再定在零点 |
| 存量资料 | 一次性运维脚本 `scripts/review_validity.py` 调 Dify `validity-review`（智绘学工-资料有效期复核，LLM 节点 + Code 节点整 JSON）。平台只接受**正文里确实出现**的日期（`accepted()` 用 `parse_date` 逐行核对）、不早于发文日期、不晚于今天、且该版本原本没有失效日期。写入 `expires_on`、`deadline_reviewed=true`、`validity_reviewed_on/basis/confidence`，并把索引行标 `validity_tagged=false`。没给出日期的也标 `deadline_reviewed`（`confidence='none'`），否则同一批会反复复核 |

**2026-12-17 放宽（用户口径：评估不要太死板）**。第一版只把带年份的完整日期交给模型，于是「征文截止日期为9月1日」这种没写年份的日期根本没送进去；「本学期」「2027 届毕业实习」这类只在一段期间内适用的通知一律长期有效、永不归档。现行 557 份「无日期」里有 70 份带这种月日。现在 `accepted()` 接受三种依据：

| 依据 | 平台核对 |
|---|---|
| 正文里的完整日期 | 和原来一样：逐行 `parse_date` 相等、不早于发文日期、不晚于今天 |
| 只有月日、没写年份 | 月日必须在正文出现（`year_less`）；年份取发文日期（`effective_on` 为 `0001-01-01` 时取登记日期 `filed_on`）的那一年或下一年 |
| 适用期间（模型给 `scope`，`end` 留空） | 词必须在标题或正文出现。`term`（本学期）：9–12 月登记 → 次年 3 月 31 日，1 月 → 当年 3 月 31 日，2–8 月 → 当年 8 月 31 日。`year`（本学年 / 某届）：标题有「20XX届」→ 那年 6 月 30 日；否则 7–12 月 → 次年 6 月 30 日，1–6 月 → 当年 6 月 30 日 |

提示词在 `build_graphs.py` 的 `VALIDITY_INSTRUCTIONS`，Code 节点把 `scope` 限定为 `term` / `year`。按新规则重读已判「无日期」的现行资料用 `reopen`（只挑正文有不带年份的月日、或学期学年字样的；先不加 `--apply` 看数量，后台循环随后分批重读）：

```bash
docker exec -it ssap_info-app-1 python scripts/review_validity.py status
docker exec -it ssap_info-app-1 python scripts/review_validity.py run --batch 20            # 只打印
docker exec -it ssap_info-app-1 python scripts/review_validity.py drain --apply --operator 实际操作人
docker exec -it ssap_info-app-1 python scripts/review_validity.py reopen [--apply]
```

后台也有一个循环（`campus_validity_review.run`，`demo.py` 启动）每批 20 份清存量，`DIFY_VALIDITY_REVIEW_KEY` 由 `dify_deploy.py` 注入。**夜间整理只读标记，不重跑分析**：`campus_freshness.refresh` 对 `deadline_reviewed=true` 的行跳过正文推导，只按 `expires_on`/`event_cutoff` 判归档。

**状态与去处分三层**（`campus_versions.state`）：

| 状态 | 触发 | 去处 |
|---|---|---|
| published | 现行 | 各类别知识库 |
| **archived**（历史资料） | `expires_on` 次日 / `event_cutoff` 已过 / 时效性标题满 5 年 | 从原库删除，**写入「过期资料」知识库**（manifest 的 `archive` 数据集，`DIFY_DATASETS` 里 `过期资料=<id>`）**保留一年**（`archived_on` 起，当天算），同时进平台目录 `campus_archive`（`archive_terms` 二字索引）。检索工具常规库 0 结果时：`old_kr` 检索过期库 → `old_candidates` → 平台 `dify_retrieval_authorize(archive=True)` 把 Dify 候选 **∪** 目录候选 `archive_candidates()` 一起按 `state='archived'` + 受众校验。引用带 `reference_notice`「已过期，仅供参考」 |
| withdrawn | 失效满 10 年 | 退出检索，只留审核记录 |

一年到期后 `campus_indexing.wanted()` 返回 False，`synchronize` 删 Dify 文档、删索引行；此后只能从目录按需检索。`archived_on` 由 `_apply` 写入，存量 378 份用 `campus/schema.sql` 从 `campus_audit` 的 `expire` 记录回填（没有记录的取迁移当天）。过期库里的文档 `publish_status='archived'`，检索不带日期条件。

**对话里的「今天」**：`campus_profiles.context()` 每轮把 `本轮日期`（`2026-12-17 星期四 11:54`，北京时间）放进身份 JSON；学生/教师 Agent 的任务写明「今天/最近/本周按它算；历史里更早的轮次各有当时的本轮日期」。Dify 的会话记忆带的是历史轮次自己的日期，多天连续对话不会串。

**改了这些必须 `./start.sh`**：`INFO_AGENT_PROMPT`、`event_window`（嵌在 Code 节点里）、检索工具图、`manifest.yml` 的 datasets（新建过期库）、`campus/schema.sql`（新列）。

## 5d. 问答死循环与单轮调用上限（2026-12-17 实测）

**现象**：教师问「本学院有哪些同学得了奖学金」，问答 Agent 自己编了不存在的指标名（`scholarship_award_count` 等）反复调用授权查数，被 422 拒绝后继续。两次运行 446 次 / 202 次调用，1896 万 / 561 万 token，23 分钟 / 10 分钟，都没有答出来。浏览器早就断了，平台线程仍在读流，`dify_turn` 审计行要等运行结束才写入，所以当时能看到的只有日志里一串 `GET /api/dify/authorized-data … 422`。

**同类事故**：12-09 资料入库审核 4 次运行（每次约 2840 万 token）、12-11 校园墙信息整理 2 次（2100–2300 万），分别带来了信息 Agent 和校园墙 Agent 的轮次上限。Dify 1.20.0 的 Agent 节点默认 **500 次模型请求 / 60 分钟**（`dify_agent/runtime/runner.py`），运行时补丁只对 `ssap_material_information` 和 `wall_agent` 设限。**问答 Agent 的硬上限还没加**：加在 `dify/deploy/agent-runtime/patch_runtime.py`，改了这个文件 `./start.sh` 会自动重建镜像并重启 Dify 的 `agent_backend`、`api`、`worker`（`scripts/start_services.py` 按 `fingerprint()` 判断）。

**平台侧**（`campus/turn_budget.py`，阈值可用 `SSAP_CHAT_MAX_*` 调整）：每轮问答统计带本轮 `request_context_id` 的 `/api/dify/` 回调，接受与拒绝都算。同一个被拒调用连续 3 次、连续被拒 12 次、回调共 40 次、用时 180 秒，任一满足即由守护线程调 `POST /v1/chat-messages/{task_id}/stop`（按应用 Key 和本轮匿名用户校验归属，停不了别人的运行）。平台放弃本轮（读超时等）时同样停止。实测触发后 0.3 秒 Dify 侧即 `stopped`，读流随即结束。阈值依据：此前 414 轮真实问答里最重的一轮是 10 次工具调用（13 次回调）、9.2 万 token、113 秒。

- 是否被截断看 `campus_audit` 的 `dify_turn` 行有没有 `budget` 字段（规则、回调数、被拒数、`stopped`）。
- Agent 节点不在流里发逐次工具事件，平台只能数自己的回调；不经过平台工具的循环只受 180 秒时限约束。Dify 停止接口不可用时退回 Dify 默认的 500 轮 / 60 分钟——这是还没加运行时硬上限的残余风险。
- 停止接口要的 `task_id` 在流式事件顶层（`workflow_started` 起就有）。手工停一次运行：在 app 容器内用教师 Key 调 stop 接口，`task_id` 取 Dify 库 `workflow_runs.task_id`，`user` 取平台库 `request_contexts.alias`。
- 授权查数工具的 `metric` 是自由文本参数，模型会猜指标名。参数说明和被拒提示（`AUTHORIZED_DATA_HINT`）里写明合法取值后，同一个问题 7 秒返回且调用合法；**改工具参数说明后要重新渲染 DSL 并 `./start.sh`**。

## 5e. 检索命中片段、内嵌文档页面与大小限制（2026-12-17 实测）

**检索命中片段**。教师问「马艺萌有没有获得奖学金」，检索工具在「学生信息」库的第 1 名就是含这一行的片段（0.946），Agent 却回答「未出现该姓名」：工具只把资料编号交给平台（`RETRIEVAL_CANDIDATES`），平台 `/api/dify/retrieval/authorize` 返回的是每份正文**开头 1500 字**，一份两万多字、几百行的名单只给了前 27 行。现在：

- 工具把每个命中的文本随编号交给平台（`candidates[].texts` → `AUTHORIZE_BODY` 的 `passages`）。
- `campus_store.excerpt(body, passages)` 先核对片段确实出现在平台自己存的正文里（忽略空白比较，整段对不上时按行定位），再返回**开头 500 字 + 【命中片段】**（命中处按整行、前后各带一行，合计仍不超过 1500 字）；对不上就退回开头 1500 字。Agent 读到的永远是平台正文里的文字。
- 这一段逻辑在检索工具的 Code 节点里，**改了必须 `python3 dify/apps/render_dsl.py` 并 `./start.sh`**。新旧版本可以交错：旧工具不发 `passages`，新平台退回开头；新工具发 `passages`，旧平台的请求模型忽略它。

**空统计不覆盖答复**。Agent 同时调了授权查数而结果为空时，平台此前按「用了结构化指标就以平台核验的统计为准」把整段答复换成「奖学金记录数。期间未标注，缺少数据或分母。」。现在统计为空且本轮有已授权的资料引用时保留 Agent 的答复，末尾加「（授权查数：X暂无可用的统计数据。）」（`demo.py` 的 `empty_statistic`）。没有资料引用时照旧显示统计文字。

**发布排队**。审核通过到可检索要等 13–20 分钟：索引循环单线程，每轮只做一步，已入库存量资料的定期复查和新资料发布抢同一个循环，而已归档资料（567 行）在排序里与新发布同级、`next_attempt` 更早，排在前面。实测 45 秒 37 轮里 30 轮在复查。`campus_indexing.next_job` 现在分两类：

- **复查**（排最后）：已就绪、没有发布请求、来源有效，并且仍被平台需要——现行有效的版本，或归档不满一年的版本。每 300 秒一轮。
- **待处理**（排在所有复查之前）：发布请求、还在 Dify 建索引的行、要清理的行（过期、被替换、来源停用、满一年的归档）。

两类内部都按 `next_attempt` 先到先做。**每一轮都会把被处理行的 `next_attempt` 往后推**，所以正在等 Dify 的行（每 5 秒查一次状态）占不住循环。上线当天踩过的两个错：① 只把「现行有效」当复查，归档版本的 `expires_on` 都在过去，仍被算作待处理，照样垄断循环；② 待处理按 `version_id` 排序想做到先来先做，结果编号小的 58 行（迁入过期库、每 5 秒轮询）排在新发布前面，近 20 分钟没有发布任何一份。判断办法：看 `campus_audit` 里 `publish` 行有没有新增，再看队列头（把 `next_job` 的查询去掉 `LIMIT 1` 直接跑）。紧急缓解：把归档行的 `next_attempt` 推后（`UPDATE campus_dify_index … WHERE i.ready AND v.state='archived'`），循环随即去处理发布。SQL 的 `ORDER BY` 里 `CASE` 两个分支类型要一致（`next_attempt` 是时间、`version_id` 是整数），所以用 `extract(epoch …)`。单元测试覆盖不到排队顺序（要有正式库那样的数据分布），改动后要在正式库副本或线上核对队列头。

**正文是内嵌文档的页面**。`https://jwc.cufe.edu.cn/info/1076/3806.htm`（本科专业目录）的工单是「暂无摘要、类别未能识别、信息 Agent 达到轮次上限」：网页正文只有 PDF 阅读器的提示，文件在 `showVsbpdfIframe("…pdf")` 里。采集器此前把提示当正文提单，教务处站一次采集就有 14 张这样的工单，8 张被自动通过进了知识库（标题是真的文件名，正文是提示）。

- `campus_crawler.extract` 先从 `script/iframe/object/embed` 里找文档地址（`embedded_files`）；VSB 的 `/system/_content/download.jsp?…wbfileid=…` 不带文件名，也按附件处理（`linked_file`，名字暂用链接文字加 `.bin`）。这个地址带 referer 才给文件；返回 47 字节网页的是文件已不存在。
- 页面只有阅读器或下载提示（`presents_only_attachments`，空文本不算）且只对应一份文档时，`campus_tasks.file_document` 把页面按这份文档提单：资料编号仍是页面网址，标题和发文日期取自页面，正文开头是「附件：文件名 / 附件地址」，以后同一页面换文件就是新版本。其余附件仍各排一行。正文什么都没有的页面（列表页）不算，照旧「发现 N 份附件」。
- 下载超过 4 MiB 的附件要按附件取（上限 100 MiB，下载时限 120 秒）；按网页取只有 4 MiB、25 秒。

**存量恢复**（在 app 容器里，默认只打印计划，`--apply --operator <执行人>` 才写入）：

```bash
python scripts/auto_approve_reviews.py notices     # 移除只有阅读器提示的工单及其入库的版本，页面重新排队
python scripts/auto_approve_reviews.py retry       # 重新排队「失败 · …」的页面
```

`retry` 不处理 404、`.rar` 和「下载地址返回网页」。2026-12-17 线上的失败：HTML 页 194 张 422（绝大多数是采购公告里的手机号）、附件 69 份（手机号 34、姓名或证件字段 12、扫描 PDF 7、超过 5 万字 2、超过 100 页 1、超过 20 MiB 3、控制字符 1、文件损坏 3、临时故障 4）。采集页现在把正文里的手机号和证件号遮蔽后入库（`campus_intake.mask_personal`，工单「需核对」里写处数）；带「姓名：」「学号：」的名单仍拒绝。平台在发起整理前先对全文做同一检查。采集失败的原因现在写进 `web_pages.stage`（如「失败 · 正文或整理结果不符合要求：正文疑似含个人信息」）；此前只有状态码，要在容器里对单个文件跑一遍才知道。
`notices` 只挑「去掉三行抬头后全是阅读器或下载提示」的工单（`campus_crawler.presents_only_attachments`）。只按关键词匹配会误伤正文里提到「下载此 PDF 文件」的正常新闻。

**大小限制**（用户口径：Dify 侧的限制由平台切分后放宽，平台自己的直接放宽）：

| 限制 | 原来 | 现在 | 做法 |
|---|---|---|---|
| 正文长度 | 50,000 字 | 300,000 字 | 5 万字来自 Dify 工作流的输入变量（paragraph，62,000 字符）。平台把全文存在 `material_originals.body_text`，交给工作流的是开头加结尾 4000 字、中间用 `\n……\n` 隔开，序列化后不超过 60,000 字符（`campus_intake.workflow_text`）。两个回调（`/api/dify/ingest/check`、`/tickets`）从 `ssap_upload_scope` 取全文；`check` 给工作流的旧版本正文裁成同样的形状，所以未变化的长资料仍判未变化、结尾改了仍判新版本 |
| 文件 | 20 MiB | 100 MiB | `campus_files.MAX_FILE`，`campus/schema.sql` 里三处 CHECK（`material_originals`、`campus_attachments`、`chat_attachments`）同步改；`chat_attachments` 的 DO 块必须在它的 `CREATE TABLE` 之后 |
| PDF 页数 | 100 | 400 | `MAX_PAGES` |
| 表格 | 2000 行 / 100 列（工作簿路径 20001 行 / 80 列） | 50,000 行 / 256 列 | 文本上限同时起作用 |
| 成长记录导入 | 1000 行 / 5 MB | 20,000 行 / 100 MiB | `campus_profiles.MAX_RECORDS` |

- 工作流本身没有改（DSL 不变）。`OMISSION` 常量放在 `campus/files.py`：`campus/version_payload.py` 和 `campus/version_governance.py` 的全文会嵌进 Dify 的 Code 节点，改它们要重新渲染 DSL。
- 扫描件 PDF：`pypdfium2` 渲染页面后用 tesseract 识别（`campus_attachments.ocr_pages`）。有文字层的页仍由 pypdf 取文字（换提取器会让已入库资料被判成修订）。教师上传时单份最多 30 页、90 秒，采集时最多 `MAX_PAGES` 页；没识别的页在正文开头注明。教务处的作息时间表、校历就是扫描件。`pdf_pages` 里用别名导入 `ocr_pages`：`from campus.attachments import ocr_pages` 会把同名参数覆盖成函数，第一版因此让所有扫描件报「无法提取文件正文」，而单元测试没有扫描件样本，直到线上四个页面失败才发现（现在 `tests/python/test_collection_attachments.py` 用 PIL 生成一页图片 PDF 跑真实 tesseract）。
- 文件按内容而不是扩展名选解析方式（`campus_files.kind_of`）：`.doc` 实为 HTML、`.xlsx` 实为 docx、`.doc` 实为 RTF 都能读；旧版 PPT 仍不支持并明确提示。**旧版 Excel（`.xls`，Excel 97-2003）2026-12-19 起能读**（xlrd，`campus_files.xls_sheets`）：资料正文、档案入库的清单、教师上传表格、上传页的表格分类都认；**账号名册导入、对话里的表格分析仍只收 xlsx/csv**。读法与 xlsx 一致（可见工作表、整数的学号不带 `.0`、合并单元格在档案清单里补齐）。起因：教务处站 54 份、学生处站 6 份 `.xls` 附件被拒为「文件实际是旧版 Excel 文件」，名单（拟转专业学名单、大创项目表）因此不在库里；`auto_approve_reviews.py retry` 现在会重读这类失败。拿这 60 份真实文件核对过：52 份读出正文，8 份是全校总课表、选课手册，超过 30 万字符的平台上限。文字里的控制字符去掉而不是拒绝整份文件；python-docx 读不了的表格退回直接读 XML。

**查采集问题的入手点**：`web_pages.stage` 以「失败 · 」开头的行和原因；工单正文 `material->>'body'` 匹配「无法在线浏览」的就是阅读器提示；附件的真实原因要在容器里对单个文件跑 `campus_intake.read_upload` 和 `campus_version_governance.scan` 才看得到（访问日志里只有 422）。

## 5f. 学生档案入库、账号去重与隔离测试（2026-12-18 实测）

**账号按学号或工号去重，不重复建立**（`campus_admin.append_account`、`campus_profiles.import_accounts`）。登录名是一个人：单个添加遇到已有账号时，身份一致且姓名、学院不与已登记的矛盾，就把账号里还空着的字段补上（姓名、学院是独立的列，不在 `info` 里），已有的值保留并在答复里列成「已有值保留」；身份、姓名、学院任一矛盾返回 409，不写入。名册导入同理，另外同一张表里同一学号的多行合成一条（互补的字段各自补上，同一字段两种写法拒绝并给出两个行号；后一行空着的姓名、学院继承前一行）。`student01` 这类演示账号没有姓名和学院，名册第一次导入时由名册补全——旧规则把「已有姓名为空」也当成冲突，整批 409。

- **补上学院或班级会让该账号的会话失效**（`ssap_scope` 的快照含 `department` 和 `class_name`，`ssap_principal()` 要求快照与当前一致）。这是既有设计，防止换单位、换班后沿用旧授权；写测试时不要指望补全班级后原会话还能用。
- **档案入库一个工作簿的每个可读工作表各成一份清单**（`campus_records.read_sheets`，一次最多 20 个；信息 Agent 最多被问 5 个工作表的表头），读不出的工作表连同原因放在 `unread` 里返回。`parse_workbook` 是取第一个的包装，`tests/python/test_records.py` 用它。
- **读不成文本表格的文档**（2026-12-21 起）：单元格表格由程序抄，其余文字交给信息 Agent 读（5i）。此前的「档案提取」工作流和 `agent_rows` 仍是删掉的：让 Agent 逐行抄长表不可靠（5i）。此前工作区里的未提交改动删了函数却留着调用点，`NameError` 会让循环每 30 秒报一次。
- **线上镜像 `pr55-f371681` 带着一处回归**：资料整理运行超时时保留工单的路径引用了已删除的变量（`campus_intake.submit` 的 `whole`，PR #55 CI 的 2 个 error 就是它）。修复在 `feat/student-record-intake`，部署该分支即消除。

**任务中心的「索引入库」**（`campus_tasks.indexing`）：按资料版本汇总 `campus_dify_index`——`ready` 全真为「已可检索」；有 `last_error` 且未就绪为「索引失败」（带原因和 `next_attempt`）；有 `document_id` 未就绪为「建立索引中」；否则「排队中」。没有索引行的版本只在审核通过后 24 小时内显示（刚通过的资料要能看见它走完），已就绪的也是。教师按 `material_review_grants` 的审核范围看。`queue()` 的 profile 从 `campus_store.profile` 来才有 `insights`，测试里直接传字典时用 `.get`。

**按用户的 token 用量**：`ai_usage` 增加账号列（`account_id/login/role/kind/app`），`record_usage(..., account=, kind=, app=)`；问答每轮在 `demo.answer_question` 里记到提问的账号，`/api/admin/ai/usage` 的 `users` 按账号汇总。只覆盖问答主运行；工具工作流、对话命名、信息 Agent 的用量是 Dify 侧另外的运行，没有记到人。

**无人值守入库的连接没有会话**（2026-12-18 修）：`campus_record_imports` / `campus_record_rows` 只有管理员能读，后台循环生成清单后自己去 `SELECT id …` 只会得到空集和 `None`（首个候选出现时每轮抛 TypeError，清单永远停在待确认）。现在循环只传 `{automatic: true}`，`ssap_apply_records` 在自动模式下自己取清单的全部行；显式传 rows 仍然只给管理员用。

**教师查档按学院默认授权**（2026-12-18 用户口径）：`ssap_students` = 本学院全部学生 × 全部字段（含受限三类和 activities），学院为空的教师没有默认授权；`campus_profile_grants` 只表示外学院的额外授权（`department` 填外学院，`class_name` 留空为整个学院）。`save_account` 对与本学院相同的授权行直接跳过；管理端教师表单的「额外授权」要填学院。`ssap_record_lists()` 对有学院的教师恒真。写测试时不要再假设「同学院另一个班看不见」。

**问答分流是「规则 ∪ 语义」**（`demo.combined_plan`）：规则（`query_plan`）决定能不能问、问到谁，拒绝不让步；语义计划来自 `question-router` 工作流（`campus_profiles.semantic_plan`，只送问题文本和来源目录），只能增加来源和字段。只有语义认出对象时 `plan["quiet"]=True`、字段取全部可读类别，`lookup` 只报有记录的。知识库在语义要、词表命中、要统计、或结构化不完整时读；答复末尾有「已查/未查」一行（`compose_answer`）。`DIFY_QUESTION_ROUTER_KEY` 由 `dify_deploy.py` 注入；没有配置时语义计划为空，退回纯规则。

**不构建镜像、不起第二套栈跑 CI 的 Python 检查**：`tests/isolated/run.sh [镜像]` 把工作区挂进已有镜像（依赖和已构建的前端都在里面），起一次性网络和 PostgreSQL，按 CI 顺序跑迁移、`render_dsl --check`、`compileall`、`check_docs`、`tests/rls_live.py`、容器内起应用后的 `tests/python`，退出时删掉容器和网络。`tests/isolated/keep.sh up|run|down` 是同一环境的常驻版本，供反复迭代（源码树用 rsync 同步到 `~/ssap-qa-work/record-intake-src`）。踩过的坑：`pg_isready -U demo` 走 unix socket，在入口脚本的初始化阶段就返回就绪，要加 `-h 127.0.0.1` 等 TCP；`SSAP_MIGRATION_URL=postgresql://demo@db/demo` 依赖 `PGPASSWORD`；`DOCKER="sudo -n docker"` 要拆成数组再展开；`tests/python` 用 `unittest discover -s tests/python` 跑（`fixture_session` 在那个目录里），且像 CI 一样用 `DATABASE_URL=postgresql://demo@db/demo` 的所有者连接。RLS 套件里 `/api/questions` 对他人档案的 403 不依赖 Dify。cyber1080 根分区 98%（2026-12-18，1.9G 可用），再构建镜像前先看 `docker system df`。

## 5g. 成长画像、问答分流与名单入档（2026-12-19 实测，用户口径）

**画像由分流 Agent 认，不由词表认**。`question-router` 的输出多了 `portrait / chart / association / focus`；`demo.answer_question` 先问它，再跑规则计划（`query_plan(..., routed=…)` 此时不再按词判画像），`campus_portrait.routed` 把它的读法变成画像计划。词表（`INTENT` 等）只在路由 Agent 不可用时兜底。起因：「成长档案」「帮我分析一下他这几学期的经历」词表认不出，而「成长档案怎么写」被词表截成画像。**谁能查谁仍由规则决定**（学生只查本人；教师的授权在读档时核对）。

**Dify 1.20.0 的 Agent 节点只把工作流变量的前 2003 个字符交给模型**（`workflow_node_executions.inputs` 里量的），模型的单次输出上限 4096 token。表头识别链路（`agent_schema` → 智绘学工-表格字段识别）此前从没通过：13 种记录类型的完整定义排在表头前面，Agent 看不到表头，要么答「没有表头」，要么追问到 110 秒超时。现在表头放最前、类别只列角色名。**给 Agent 的输入把要紧的放前面，并控制在 2000 字符内。**

**让 Agent 报「第几行是什么」不可靠**（行号错位、越过给定内容推算、后续段落直接空答）；**让它原样抄写内容、平台再逐项核对确实在原文里**才稳。`campus_records.flat_table` 据此读 PDF 抽成文字的名单（一条记录一行，合并的获奖等级单独一行）：分段抄写、按顺序核对、未覆盖的行补读一次、合并单元格下延、只答类别不抄记录时重问。创新创业大赛获奖名单 98 条（18/36/44，与通知一致）、新文科 48 条，连读 3 次一致。

**去掉的阻断**（用户：不要让这些影响流程）：学生问本人画像的「礼貌用语」白名单和冒号检查；分析里出现一个词就整份报错（现在只丢那一段）；带附件问画像被拒；画像只给条数不给名称（现在每条记录的名称、结果和记录自带的属性值都交给模型）；困难认定、资助、发放须管理员确认（老师对本学院有最高数据权限，直接写入）。名单只有姓名时，**名单自己注明学院且学院内同名唯一的直接写入**，没写学院的仍留待确认。

**改了 `build_graphs.py` 里的提示词（表头识别、分流、画像）必须重新渲染 DSL**（`cd dify/apps && python3 render_dsl.py`）再 `./start.sh`。

## 5h. 教师查本院数据：Agent 分步查询后写成答复（2026-12-19 实测，用户口径）

**用户口径**：要的是「Agent 理解需求 → 相应地查找资料 → 总结、理清逻辑关系 → 格式美观地展示」，不是按预设规则死板作答；做法是给 Dify 里的 Agent 写指导性 prompt，**非必要不用正则**；测试**直接在线上系统问真实问题，不要构造数据**（试验用的快照库和临时 Dify 应用被叫停）。

**链路**：`demo.answer_question` → 分流 Agent 判 `college_query` → `campus_teacher_sql.answer`。

1. `snapshot()`：把本院名册、成长记录、联系方式、月度业务表从 PostgreSQL 读进**本次请求的内存 SQLite**。模型写的 SQL 只在这个副本上跑（`query()`：只读授权、3 秒时限、至多 301 行、必须读到真实表），不碰 PostgreSQL。流程不读原始文件。
2. `catalog()`：**数据库自己说明自己**，每次查询都重新生成（信息学院约 1.1 万字）：每张表的名称、行数、一行代表什么、怎么关联；每个字段的中文名；类别字段的实际取值和条数（`记录类别` 下各类的项目名称、结果取值、属性键和取值；名册各字段的取值；`年级概况`）。超过 16000 字符时按 30/12/5 逐级收紧。指向个人的列只给中文名、不列取值（姓名、学号、电话、邮箱、QQ、出生日期、毕业中学）。
3. 循环（至多 10 次调用、6 条查询）：Agent 每次输出三选一——`purpose` + `sql`（平台执行，结果至多 25 行放回 `steps`，并告诉它共几行）、`answer` + `basis`（作答）、`clarify`（追问）。
4. 答复：Agent 写 Markdown；`【表N】` 由平台换成第 N 次查询的**完整结果表**，不由模型抄写；答复里的数字必须出现在查询结果或库的条数里（按数值比较），否则退回一次让它用 SQL 算，仍对不上标 `partial` 并在末尾注明。没有等到答复时，按查询目的原样列出已查到的表。
5. 点名学生：Agent 把姓名或学号抄进 `target`，平台核对它与问题一致，且 SQL 里用了它（或用了前面结果里出现过的学生编号、学号）；不一致不执行，三次后请教师确认。

**线上实测**（教师账号、真实数据）：「23届获得奖项和荣誉称号情况」约 9 秒直接作答——39 人、65 条，各奖项分布表、评定等级分布表，末尾注明按 2023 级统计；「各年级获奖情况对比」给出各年级记录数、人数、人均、覆盖率，比例由 SQL 算出；「刘馨月获得过哪些奖，和她同班同学相比怎么样」先查本人、再查全班、作对比；「三好学生有哪些人」如实说明库里没有这类记录；「王小明的获奖情况」追问确认姓名。

**踩过的坑**：
- 第一版让模型一次输出 `sql` / `basis` / `clarify`：它把口径说明写进 `clarify`，平台见 `clarify` 就丢掉查询，教师看到的是「需要补充」。有查询就答，追问只在没有查询时成立。
- 数字按字符串核对，会把查询里的 `0.5` 和答复里的 `0.50` 判成不一致；按数值比较。
- 强制「先查询才能作答」，它在没有数据时会去查 `sqlite_master`（被只读授权拒绝），多绕四次调用；库里没有这类数据时允许直接说明。
- 模型抄姓名会走样（「王小明」写成了 `'王明'`），所以有 `target` 核对；但用前面查到的学生编号关联也是对的，不能误拦。
- 提醒（`feedback`）被照做之后要清掉，否则后面每次调用都带着过时的提醒。
- 从标准输入跑 `python -` 时 `sys.path[0]` 是当前目录，`PYTHONPATH` 里排在前面的同名模块会被工作目录里的盖掉；要让另一份模块生效加 `-P`。
- 分流工作流的输入变量上限从 20000 提到 40000（说明约 1.1 万字，另加 `steps` 和问题）。

**还没做**：图表（答复里只有表格和文字）；追问不带上下文（每个问题独立，「和他同班同学相比」要写全）；只覆盖本院的结构化数据，政策与公开资料仍走知识库那一路。

改了 `QUESTION_ROUTER_INSTRUCTIONS` 要 `python3 dify/apps/render_dsl.py` 再 `./start.sh`；改了 `campus/teacher_sql.py` 随镜像，同样要 `./start.sh`。

## 5i. 点名学生的资料入档、团队表、合并单元格与调度（2026-12-21 实测，用户口径）

**用户口径**：判断交给 Agent，平台只给指导，不写关键词规则替它研判（「实际符合但是没有写在规则里面的会被错误拒绝」）；不要过度测试，直接上线用真实数据测。读法据此定成「表格由程序抄、文字由 Agent 读」。

**调度**。Dify「成长档案更新调度」自 12-19 建立起 40 次全败（`HttpRequestNodeData.params Field required`）：`portrait_schedule_graph()` 的 HTTP 节点缺 `params`，导入和 `render_dsl --check` 都不报，只有运行时才败。补 `params=""` 后 13:00 整点运行成功。定时运行的记录在 Dify 库 `workflow_trigger_logs`，不在 `workflow_runs`。

**信息 Agent 在这类任务上的实测行为（都踩过）**：
- 密集的一段让它的最终工具调用超过模型单次 4096 token → 节点走 fail-branch，**一次 20–34 万 token**（内部反复重试）；第一份名单 11 次运行烧了 129 万。段要小，答不出就一分为二，再答不出就停。
- 段一大它**只答队长、不答成员，不报错**；每行带行号让它报「写到第几行」仍会跳行。**长表不要让 Agent 逐行抄。**
- 只看表头问它各列是什么，回答不稳：同一表头一次答对、一次答 unknown / general，有一次 110 秒超时；多加一句指导后单次 token 从 7 千翻到 1.5 万；还把「人员类别」认成结果列。所以规则先认列，Agent 只补规则没认出的列（`filled_in`），规则已认出的列不能被它改。
- 引用依据时常抄半句、把小标题抄在前头 → 逐片核对，结果须在姓名同一行或下一行（名单常把姓名写一行、结果写下一行，不能落到前一个人身上）。
- 相邻两段重叠处，同一件事会写成措辞不同的两行 → `remember` 合并。
- 「这份资料值不值得读」它判断得又快又稳（一次调用约 2 秒、7 千 token）：教学简报、教师简介都被判为不值得读并给出理由。

**现行读法**（`campus/records.py`）：
- 候选：`ssap_record_candidates`（正文有学号等）之外，`ssap_record_named` 再给出**正文提到本院学生姓名**的资料。姓名只定范围，内容由 Agent 判断。每次启动后全量扫一次（约 2 秒），之后只看上次空扫描之后审核通过的；手工删标记重开，要重启才生效。审核时间早于 cutoff 的旧资料不是候选，要显式调 `stage_material` 读。
- 文本：有单元格表格（`|`）→ `spread_table` 由程序抄全表（`cover` 记下占用的行）；其余文字 → `prose_rows` 交给 Agent（`table-schema` 工作流，`mode=prose`）。短文本（≤ 2600 字）整篇读；长文本**按位置读**（`passages`，2026-12-21 下午定）：名册里的姓名、学号、能对上学的掩码（`洛***`、`张*三`、`2023****82`）命中处带前文 900 字、后文 400 字，每个片段连同「名册在这些行里找到的本院学生」发给 Agent，它只为这些人记；三字以上姓名的学生没被记到时针对他追问一次（`again=true`）。此前的 `glance` 先研判再逐段读已去掉：教学简报、学院新闻按位置读每份通常 1 次调用，12 份长资料约 16 次调用、11 万 token（原估 100 万）。「值不值得读」不再单独问，候选本身就是点名了本院学生的资料。
- 认列：竞赛类 `item` 增认 项目名称 / 作品名称 / 团队名称 / 队名，`value` 增认 奖项 / 获奖名称；`identify(…, prefer=标题所指的类别)`；表头只有「团队成员 / 队员 / 组员」时它就是学生列（`member_column`），单元格里的成员（顿号、逗号或空格分隔，可带学号）各成一行、角色「成员」，负责人 / 队长所在行的角色取自表头。
- 合并单元格：文本里奖项名称为空的行沿用上一行的项目（`rows_of_sheet`，依据里注明「上一行合并的单元格」）；`campus_files.extract` 对声明到 XFD 列的 xlsx 按有值的宽度判断（此前 6 份被拒为「超过 256 列」）。
- 匹配与写入：有学号按学号；只有姓名时，「学院自己的网站（`ssap_college_sites`）且自述我院」或「名单注明学院」且学院内同名唯一的直接写（直接写要求文本自己说明了学生身份：有年级专业或角色；名单直接写了学院名的除外），其余留「请确认」。依据对不上的行留「请核对」，不丢。
- **按姓名匹配上的行必须走到比对**（`stage`，2026-12-21 两次事故的根因）。13:29 和 15:35 各有一次把林源卿的「国家级」项目记录改成「成果」、属性只剩 `{学院, 角色}`。根因不是「没读已有记录」：13:30 加的 `if person_id not in ids:` 补读分支是对的，但**不可达**——`if not person:` 块里「名单注明学院、同名唯一 → 直接写」那一支给 `person` 赋了值后，落到块末那句无条件 `continue`，整行带着 `state=new` 进了清单，比对整段跳过；`ssap_apply_records` 对 `new` 行是 `INSERT … ON CONFLICT DO UPDATE`，于是覆盖值和属性。修法：`continue` 只留在没匹配到人的 `else` 里。线上核对：同一行现在是 `conflict`、`old_value=国家级`、值和四个属性都在；无人值守对 `conflict` 不写。回归用例 `tests/python/test_named_row.py`（修复前 2 失败，修复后 3 通过）。查同类：`campus_record_changes c JOIN campus_record_rows r … WHERE c.action='update' AND r.old_value IS NULL AND r.state='applied' AND r.message LIKE '没有学号%'`——12-21 核对只有林源卿一份记录中过。**以后给 `stage` 的 `if not person:` 块加分支，匹配成功的路径必须落到下面的比对，不能靠块末的 `continue`。**
- 类别为「新闻」的资料，文字部分只由 Agent 读。

**实测**：学院三篇新闻 10 条记录直接写入（刘馨月、庞钰欣、张泽凯、刘庭佳的职业规划大赛奖项；王慧婷、丁宇、马月慧的全国密码技术竞赛二等奖；冯宗林、徐守正、赵启成的 WSDM 论文），画像随之重生成；「创新大赛北京赛区」157 行、「财经院校创新创业大赛」34 行、iCAN 35 行，本院 10 人的行留待确认；社会性奖助基金获奖名单 837 行 0 无效。

**运维**：
- `refile` 现在也处理附件：丢弃中断的工单，把页面在其任务上重新排队并唤醒任务。`retry --jobs 9,22` 只重排指定任务的页面。
- 待归置：页面后来被读到时 `ssap_unplaced_forget(job, url)` 删去它的失败项；任务 restart / cancel 时清掉该任务的。此前 1406 条待处理里只有 205 条是真的。
- 以 `ssap_app` 身份、没有会话时看不到 `campus_record_rows`（行级安全）：核对清单的行要用库所有者身份（`docker exec … psql -U demo`）。`campus_record_rows` 的 `id` 与 `row_no` 不是一回事。
- OA：任务 22 的会话在学校那边过期后，任务停在「等待学校统一身份认证」，不消耗登录尝试；reader 日志有 `OA action=read status=409 reason=…`，平台侧 `campus_oa.retrieve` 把所有错误并成一句话。
- 改了这些要 `./start.sh`：`campus/records.py`、`campus/files.py`、`campus/tasks.py`、`migrations/001_profiles.sql`（每次启动重跑）、`build_graphs.py`（先 `render_dsl.py`）。
- **`detail()` 里的 `_candidates(db, [key])` 在 58ba5c6 引入时就没定义 `key`**（参数名是 `import_id`），教师上传工作簿（`POST /api/records/workbook`）、按资料入档、确认、逐行处理的接口都会 500。12-18 之后没有教师上传过，所以线上没触发；RLS 套件 `test_record_intake` 自那以后一直是 error。2026-12-21 修为 `_candidates(db, [import_id]).get(UUID(str(import_id)), 0)`（`_candidates` 的键是 uuid 对象，`listing()` 也按 uuid 取，不要改成 str）。**部署前先跑 `tests/isolated/run.sh`**，这个错误 CI 不显现（CI 跑的是提交，这段当时没提交）。

- `./start.sh` 在 migrate 一步 `DeadlockDetected` 时按设计停下，旧容器继续服务：与线上的资料整理回调或问答撞锁（`sessions` 与 `request_contexts`）。13:35 实测一次（任务 9 重读附件的回调正在进来），回调结束后重跑即过。

**教学简报里有学生的竞赛结果**。教务处《本科教学工作简报》被信息 Agent 读到的三期里，有计算机设计大赛全国三等奖（冯宗林等 7 人）、全国大学生信息安全竞赛全国二等奖（马艺萌等 4 人）、全国大学生文学作品大赛二等奖，都在「请确认」里。其余几期是 `glance` 只看开头（目录）就判了不值得读，还有一期 7 万字只读了前 4.3 万字，里面有没有同类结果**没有核对**：一期的后半部分要几十次调用，先问过用户再读。

**没做 / 待定**：团队奖的成员是否也记（同一张表里既有团体奖也有个人奖学金，成员目前只带角色）；全校名单里只有姓名的行要人逐条确认（约 50 人）；PDF 名单（`flat_table`）里 Agent 把赛题当成了结果；OA 16 条公告等重新认证后重读；教师问「某某获得过什么奖」只查 `awards`，竞赛记录在 `competitions` 里，要问「比赛 / 竞赛」或看画像才读到。

## 5j. OA 采集的附件：下载校验、旧版 Office 兜底、超长附件分档（2026-12-22 实测）

**报错要看 reader 日志，不看平台的 stage 文字。** 平台把 reader 的 422/502 一律写成「学校公告读取失败，请检查下载权限及学校服务」，真正的原因只在 `ssap_info-oa-reader-1` 的日志里（`OA action=read status=422 reason=…` / `error=TimeoutError`）。查任务状态用 `web_pages.stage` 按 `checked` 分桶：**某个时刻之后跨所有类型全部失败，是会话/下载端的问题，不是文件坏**——12-20 13:50 前 71 个附件全部成功，之后 131 个 Office「已损坏」、55 个 PDF「无法读取」、38 个 .doc「不是 OLE」、11 个 .xls 读不出，全是学校返回的页面/空内容。

- **下载校验**（`campus_oa.file_like`）：二进制扩展名必须有二进制文件头，空内容或网页都不算文件 → `DownloadBroken`，与 `LoginRequired` 同样处理（释放会话、任务暂停等待认证、页面留待重读）。此前 `_session_lost` 只认「被迫下线」标记页。**不要把学校的答复当成坏文件入档。**
- **`.doc`/`.xls` 读不出时用 LibreOffice 兜底**（`campus_files.libreoffice`，镜像里 `libreoffice-writer-nogui` + `libreoffice-calc-nogui`，约 200 秒一层）：antiword/xlrd 失败后转换再读；都失败仍给平台原来的「无法读取旧版 Word/Excel 文件」。线上核对：xlsx↔xls、docx→doc→antiword/LibreOffice 都读出中文；一次转换约 1 秒。**Writer 不能把 Calc 文档转成 .doc**，拿 xlsx 试 .doc 路径会报「source file could not be loaded」，那是测试文件的问题。
- **超长附件分档**（`campus_files.extract(volumes=…)` + `campus_tasks.file_volumes`）：抽取文本超过 30 万字的附件按上限切卷，每卷重复标题行和表头，各卷作为独立资料入库（「（第 k 部分，共 n 部分）」），页面记第一卷的工单；文档键 `sha(source\nurl\n第k部分)`（`Material.document` 只允许 ASCII）。教师上传路径不分卷，仍是「请先分档」。
- **reader 的第三条路**（`oa/reader.py` `original_document`）：公告正文是内嵌 Office 查看器、没有打印入口（11/15），或两个入口都没出现（4/15）时，从页面 `attsdata` 取正文文件，用同一浏览器会话下载返回（`context.request.get`）；content-type 只能是平台认的四种。仍取不到时记 `OA read without a known control` 日志（可见控件、iframe、正文开头）。**这部分改了要重建 oa-reader 镜像**（`oa/Dockerfile` 层，随 `./start.sh`）。
- **`process()` 里 `filename` 不是「这是附件」的标志**：OA 公告分支会把 `filename` 赋成原件的归档名（`oa-<id>.pdf`）。判断「分卷入库」只能看附件分支自己设的 `volumes`。2026-12-22 两版都用了 `filename`/`texts`，结果所有通知页和所有 OA 公告页各撞一次 `UnboundLocalError`，被 `step()` 的兜底 `except Exception` 接成「处理异常，请检查服务日志」，三个采集任务各暂停一次。这种 bug 的回归用例在 `tests/python/test_collection_queue.py`（一张读到的通知页、一张 OA 公告页都必须走到信息整理的调用）。
- **大表分卷后的第一个真坑：重复检查对每个候选版本重建三元组**（2026-12-22）。29 万字的卷在 `/api/dify/ingest/check` 里要和来源下 1756 份已发布版本各比一次，`similarity()` 每次 ≈70 ms 重建这份正文的 25.8 万个三元组 → 一轮 123 秒，超过信息整理的 110 秒截止；Dify 停掉运行后平台线程仍算完，然后 Dify 按超时路径重跑，**每 6 分钟一轮、永远进不了库**，而且它持有的 `campus_versions` 共享锁让**每次部署的迁移都 `DeadlockDetected`**（两次重跑都失败）。现在 `shingles()` 只算一次（`similarity(known=)`），同一份卷 4.4 秒。判断办法：`pg_stat_activity` 里 `idle in transaction` 且 `query LIKE '%material_similarity_candidates%'` 持续几分钟；Dify 运行记录一串 `stopped 110s 0 token`。遇到时：先暂停该任务、`docker restart ssap_info-app-1` 清掉残留事务，再部署。
- **「处理异常，请检查服务日志」= `step()` 的兜底分支**，traceback 只在 app 容器的日志里（json-file，随下一次部署的容器消失）；排查先看 `web_pages` 里 stage 停在「读取网页/信息整理」且 `checked IS NULL` 的那一页，再用 `NoCommit` 代理 + 把 `campus_intake.run_workflow` 换成哨兵，在回滚事务里对那一页跑一遍 `process()`，不碰 Dify 就能复现平台一侧的异常。
- **重读失败页**：`scripts/auto_approve_reviews.py retry --jobs 21,22 --apply --operator …` 按 stage 前缀挑（「正文或整理结果不符合要求」「学校公告读取失败」等），**不处理「不支持的文件类型」**——那 19 页（.zip/.rar/.mp4/.xlsm/.wps）是 12-20 旧构建记下的，现在的代码都认，手工 `UPDATE … stage='queued', checked=NULL`。重读需要学校会话：**一个账号同一时间只能一个会话**，两个任务各认证一次，前一个跑完再认证下一个（reader 在下一次登录时会关掉旧会话）。
- **agent 不得自行登录学校账号**（硬规则）：诊断时可以问 reader 的 `status`（本地，不发 OA 请求）；学校返回「被迫下线」页就说明会话已被踢，本地 `alive: True` 不可信。下载原件做诊断要走 `campus_oa.attachment`（现成会话），登录只能由人在任务页完成。

## 5k. 教师手动编辑学生成长档案（2026-12-25）

**用户口径**：教师端「学生画像」栏目增加学生档案编辑；教师可手动增删改学生档案，**本学院教师有权限修改本学院学生成长档案**；操作直接改后端数据库；注意缓存等机制避免 bug。

- 入口在 `web/StudentPortraits.vue`（每条学生记录与个人画像处的「编辑档案」），接口 `campus/record_edit.py`（`/api/staff/portraits/records`，GET/POST/PUT/DELETE），写库统一经 `ssap_teacher_record_edit`（`migrations/004_record_edit.sql`）。
- 权限在数据库函数内核对：教师必须有学院且目标学生 `campus_access.department` 等于教师当前身份的 `department`；外学院教师即使持有 `campus_profile_grants` 字段授权也拒绝（可读不可写）。管理员可写任意在校生；学生调接口 403。可编辑类别为 `campus_student_records` 的全部 12 类（含处分、困难认定、资助申请与审核、实际发放）；联系方式、活动安排不在其中。
- 每次写操作以「教师手动编辑」批（`campus_profile_batches`）写入并在 `campus_record_changes` 留痕：`action` 扩展为 `insert/update/delete`、`new_value` 可空、`import_id` 可空、新增 `old_field/old_term/old_item`（改键时保留原键）。管理员端 `campus/records.history()` 改为 LEFT JOIN，人工记录的来源显示「教师手动编辑」。
- **缓存**：复用 `campus_student_records` 上 002 迁移的 `portrait_change` 触发器（INSERT/UPDATE/DELETE 都会 `ssap_mark_student`：`data_version+1`、清空 `portrait`、`pg_notify('ssap_portrait_dirty')`）；跨分区改 `field` 用一条 `UPDATE` 原地移动也会触发行级触发器（已测）。前端保存/删除后重新拉名册，并把当前学生的旧画像结果清掉、提示「重新查看画像」。不要另写绕开触发器的写库路径。
- 改了 `campus/record_edit.py`、`migrations/004_record_edit.sql` 要 `./start.sh`（迁移每次启动重跑）。回归用例：`tests/rls_live.py::test_record_editing`（增删改、改键/跨分区、外学院拒绝、缓存失效、历史）。

## 5l. 采集任务 24 大面积「资料整理服务不可用」（2026-12-25/26）

- 现象：任务 #24 在 21:58–22:55 有 842 页 `失败 · 资料整理服务不可用`，并非网站抓取失败。
- 根因：21:58 启动的上一版 app 容器没有接入 `ssap_qa_dify_default`（无固定 IP 172.31.250.17）。证据：Dify 在该时段没有任何「资料入库审核」运行，22:00 的成长档案调度回调平台也 503；用 `./start.sh` 重新部署后 22:56 起 Dify 运行与新增恢复。**不要用裸 `docker compose up` 重建 app**（见第 1 节）；重建后核对 `docker inspect ssap_info-app-1` 三个网络和 `172.31.250.17`。
- 处理：`python scripts/auto_approve_reviews.py retry --jobs 24 --apply --operator admin` 重新排队 842 页（`资料整理服务不可用` 在 `AGAIN` 里），成功读取后待归置的失败项自动清除。
- 防护：`campus_tasks.service_outage()` 识别连接层 503（连接失败/未配置/提前关闭/工单回执无法核对等）；`step` 捕获后把任务置 `paused` 并保留当前分析页在 `web_analysis_queue`（阶段回到「等待分析」），不再逐页标记失败。单个文档导致的「资料整理服务未能完成工作流」仍按单页失败处理。
- 顺手修复：`campus/records.spread_table` 的 `|` 表格分支缺少 `continue`，导致后台档案入库循环报 `UnboundLocalError: serial` 每 30 秒重复一次（6adb2ad 引入）；已补 `continue` 与 `places.append`，回归 `tests/python/test_records.py::PipeTables`。

## 6. 验证链路（真实 Dify）

```bash
# 1. 签发 context（在 app 容器里）
sudo docker exec ssap_info-app-1 python -c "
import identity
import campus.context as campus_context
with identity.connect() as db:
    r = db.execute(\"SELECT id, role FROM accounts WHERE login='student01' AND role='student'\").fetchone()
    print(campus_context.issue(db, user={'account_id': r[0], 'role': r[1]}, app='student_chat', alias='x'))"
# 2. 用上面的 context 调 Service API（streaming），看 node_finished 里「最终答复」的 outputs
# 3. 工具单独跑：POST /v1/workflows/run  cdf30c8d  inputs={query, category, request_context_id}
```

- FastAPI 侧结果日志：`logger.info("dify_turn role=... route=... status=... agent=... elapsed=...")` + `campus_audit` 表 `dify_turn` 行。**不含问题文本**。
- Agent 节点失败走 `fail-branch` → Code 节点输出 `unavailable`，不会整轮崩。

## 7. 当前状态与未完成（2026-12-09）

- PR #12、#17、#18、#19 已合并。`./start.sh` 的部署脚本按 `dify/deploy/manifest.yml` 创建并维护 5 个知识库、15 个 Skill、4 个 Roster Agent（学生问答 / 教师问答 / 态势研判 / 信息）、8 个应用和 4 个 Workflow Tool——教师问答、信息、态势研判三个 Agent 都已在 Dify 上创建。工作区与清单一一对应；手建的旧知识库和同名旧 Skill 已在 2026-12-09 清理。
- **信息 Agent 的轮次上限要手工打 Dify 运行时补丁，`./start.sh` 不做这一步。** 说明见 `dify/reports/material-version-governance.md`。这台机器上已于 2026-12-09 23:54 打上（`deploy/.env` 里有 `SSAP_DIFY_RUNTIME_DIR`）：

  ```bash
  cd /home/marktom/ssap-qa-dify/deploy
  sudo docker compose -p ssap_qa_dify -f docker-compose.yaml -f compose.qa.yaml \
    -f "$SSAP_DIFY_RUNTIME_DIR/compose.yaml" --env-file .env \
    up -d --no-deps --wait agent_backend api worker
  ```

  - 必须带 `-p ssap_qa_dify`（否则建出 `deploy-*` 容器）和 `--no-deps`（只重建这三个容器，不碰 ssrf_proxy、数据库等）。
  - 之后若在这个目录用**不带** `agent-runtime/compose.yaml` 的命令 `up`，这三个容器会被官方镜像重建，补丁悄悄丢失。回滚同理：去掉第三个 `-f`，加 `--force-recreate`。
  - `api` 的入口脚本先跑数据库迁移，约 70 秒后才开始监听，而健康检查的宽限期只有 30 秒，所以 `--wait` 可能报一次 unhealthy，等下一个检查周期即恢复（2026-12-09 实测）。
- 打上后实测（2026-12-10）：教师提交一份改版资料，工单的运行记录显示「轮次数 3 · 模型调用 3 次 · 18.3 秒」，打补丁前这几项是「未报告」。**未验证**：真实运行达到轮次上限或超时的路径。
- PR #19 自带测试的两处环境敏感问题（CI 里不显现）：`tests/python/test_material_version_governance.py` 的两个数据库用例在 `SSAP_STUDENT_DEPLOYMENT=1` 时失败（用例构造的 `Knowledge` 没有知识库映射）；`tests/teacher-review-live.spec.cjs` 的第二个用例假设发布是瞬时的，真实环境里要等索引校验（约 15 秒）。
- **在真实环境（配了 `DIFY_KNOWLEDGE_*`）跑 `tests/python` 会有 3 个数据库用例失败**，同理：`campus_operations.publish()` 在有知识库配置时走 `queue_index()` 异步索引，版本不会立刻变 `published`，而用例假设同步生效。涉及 `test_table_ingestion`、`test_campus_analysis`、`test_wall_pipeline` 各一个（2026-12-11 实测：在无 Dify 配置的一次性容器里 6/6 通过）。判断依据是「CI 绿、真实环境红、且失败点是发布状态」，不是产品缺陷。
- `tests/demo.spec.cjs` 的 `beforeAll` 用 `register-source` 无条件插入 `project-ci`，**对已有数据库不幂等**：第二次在同一库上跑会 `duplicate key violates unique constraint "campus_sources_pkey"`，整个文件失败在钩子上。CI 用一次性库所以从不触发。要重跑就清掉该行，或用一次性库。
- `tests/teacher-chat.spec.cjs` 的「周报与趋势」用例断言一个瞬时加载提示，偶发失败（CLAUDE.md 2026-12-09 已记）；「教师附件上传…」用例要等真实 Dify 回答，首跑也可能偶发，单独重跑即过（2026-12-11 实测）。

## 8. 校园墙链路（2026-12-11 实测跑通）

采集端是独立 systemd 用户服务 `~/apps/wechat/campuswall`（`campuswallctl status|run|health`），不进 Compose。平台侧三步：`POST /api/intake/campus-wall/observations` 落库 → 后台循环 `campus_wall_pipeline.process_one` 调 Dify「信息整理」写目录 → 调「态势研判」写 `result` → `/api/staff/campus-wall/dashboard` 展示。实测两个榜单各 150 条，从采集结束到研判结果落库约 1 分钟。

- **平台凭据 `CAMPUS_WALL_TOKENS` 是 `token:范围` 格式**（如 `xxx:全校`），与采集端 `config/campuswall.toml` 的 `token`/`scope` 必须对上。2026-12-11 前两处都是空的，采集成功但上报全 401；现已生成并写入两处。**它不在 `./start.sh` 的自动配置里**，换环境要手工配。
- 改了 `.env` 里的 `CAMPUS_WALL_TOKENS` 必须重建 app 容器才生效。
- 采集「榜单没有帖子列表」的根因是打开小程序前没有 AT-SPI 客户端注册（Chromium 只在有读屏客户端时才发布页面树）；修法是在 `runner.py` 开采集前先触发 `self.wechat.bus`（PR #27）。2026-12-11 之前它以未提交改动的形式留在 `~/SSAP_INFO` 工作区、并经 `install.sh` 同步到了运行目录，实测有效（续作后两榜各 150 条）。
- **议题分类是接收时的关键词匹配，不是 Dify 做的**：`campus_store.TOPICS` 只有 16 个词，且是按平台资料类别（实习证明/就业签约/学院活动/政策与办事）设计的。真实校友圈内容（考研、考试、食堂、宿舍、情绪）几乎不命中：实测 300 条里 296 条进「其他议题」，`实习` 出现 25 次但因不是「实习证明」不命中。看板因此只有一个议题。这是**议题口径的产品问题**，不是链路故障；调整 `TOPICS` 需同步评估 `MIN_EVENTS=10` 的展示门槛。
- 旧的 `/api/staff/campus-wall`（议题看板，按周聚合）与新的 `/api/staff/campus-wall/dashboard`（校园议题观察）是两套数据：前者的周期全部 `missing`，因为采集端按新契约上报，不填旧表。

### 8.1 问答页的推荐问题跟着榜单走（2026-12-22，用户口径）

学生端和教师端问答页欢迎卡片不再是写死的示例：每发布一份新快照，热点选题 Agent（`agents.suggestions`，只绑 `hot-question-writing` Skill）读这份快照的议题归纳和帖子，为两种身份各写几条问题，**落脚到具体事件**（「举报老师划重点之后，教务处会统一说明考试范围吗」），不要宽泛议题（「学业压力」）。设计与核对规则见 [docs/wall-question-suggestions.md](docs/wall-question-suggestions.md)。平台侧是 `campus/wall_questions.py`（表 `campus_question_suggestions`，接口 `GET /api/questions/suggestions`，`demo.lifespan` 起循环），Dify 侧是 `question-suggestions` 工作流（Start → Agent → Code → End），`DIFY_QUESTION_SUGGESTIONS_KEY` 由 `dify_deploy.py` 注入、`compose.yaml` 透传。

- **判断交给 Agent，平台只核对依据**：每条问题的 `rank` 必须是该议题自己的帖子、`topic` 必须是平台算出的展示议题、不含阿拉伯数字、`details.clean` 之后没有「（已脱敏）」标记、6–40 字一行。核对不过的丢掉不重问。**不能用 `clean(text)==text` 判断「没有个人信息」**：`clean` 做 NFKC，把全角「，」「？」变成半角，正常中文问题全被丢掉（隔离库里跑出来的）。
- **Agent 节点的任务文本不能塞整份快照**（2026-12-22 线上实测）：8 个议题 64 条帖子 1.2 万+ 字符一次交给 agent_backend，它建好运行后一次模型都不调，150 秒后被截止时间停掉，三次都 0 token、运行记录 `stopped`；同一应用拿 2 千字符的单议题输入 4.6 秒答完。所以平台**按议题分片、一个议题一次运行**（`slices`，≤2400 字符），研判段落不发。这与 `wall_analysis_graph` 的 ≤1900 字符分片同一道理；再给 Agent 节点加大输入先按这个上限切。
- `campus_intake.stream_workflow(wall=True)` 按 `intake["phase"]` 查**截止时间字典**：新加 phase 必须同时加进那个字典，否则 `KeyError`。
- 新表的 `GRANT … TO ssap_app` 在 `migrations/001_profiles.sql` 末尾那一条长 `GRANT` 里，表本身建在 `campus/schema.sql`（`campus_store.initialize` 先于 001 跑）；**两边都要加**，只加一边是权限错误。
- 失败的快照把 `next_attempt` 推后一小时，上一份集合继续用；不要让它在循环里每几秒重试。
- 改了 `SUGGESTIONS_AGENT_PROMPT`、Skill 或图：`python3 dify/apps/render_dsl.py` 再 `./start.sh`。`dify/apps/agent-prompts.md` 是提示词的镜像文档，没有程序核对，改提示词时手工同步。
- **问答 Agent 的运行时硬上限仍未加**（见 5d）：热点选题工作流的 Agent 节点每运行只有一次输出，受平台 150 秒截止约束，但没有打 `patch_runtime.py` 的按节点上限。
