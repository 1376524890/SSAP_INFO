# 智汇学工 · 项目记忆

本文件是给后续开发轮次（含 AI 代理）看的运维手册。只写**踩过坑、验证过**的事实。每条附证据或来源。

## 0. 开工前先做的事

1. **读上一轮怎么做的**。QA 栈目录 `/home/marktom/ssap-qa-dify/scripts/` 里有现成的工具（`dify_admin.py` 命令行登录、`dify_probe_retrieve.py` 检索探针）。先 `ls` 这个目录再动手。本轮最大的时间浪费就是没读它，自己造了一条"浏览器传 JSON"的路。
2. **分析超过 3 轮还没定位 → 停下来加日志/找现成工具**，不要继续在同一个方向上重试。

## 1. 环境 topology（2026-12-08 核实）

| 项 | 值 |
|---|---|
| Dify | 1.20.0 Community，Studio `http://127.0.0.1:18090`，Console API `/console/api`，Service API `/v1` |
| Dify Compose 项目 | `/home/marktom/ssap-qa-dify/deploy/`，项目名 `ssap_qa_dify`（**不是**目录名 `deploy`），`.env` 在 `deploy/.env` |
| FastAPI Compose 项目 | 仓库根目录，项目名 `ssap_info`，`.env` 在仓库根（gitignored，0600） |
| 公网 | `https://ssap.cyberpioneer.club` 首页与 `/health/ready` 均 **502**（12-07、12-08 两次核实） |
| Docker | 需要 `sudo -n docker`（socket 权限） |

**两个 Compose 网络互不相通**：`ssap_info_default` 与 `ssap_qa_dify_default` 是独立 bridge。FastAPI 容器要调 Dify、Dify 的 HTTP 节点要回调 FastAPI，必须：

```bash
sudo docker network connect ssap_qa_dify_default ssap_info-app-1
```

- **每次 `docker compose up -d --build app` 后都要重做这一步**（容器重建会丢网络）。
- FastAPI 在 Dify 网络里的 IP 固定为 `172.31.250.17`（只要不换子网）。
- Dify 的 HTTP 节点走 `ssrf_proxy`，私有网段默认被拒。要把 FastAPI IP 加进白名单：
  ```bash
  sudo docker exec ssap_qa_dify-ssrf_proxy-1 sh -c 'sed -i "s|^acl dify_allowed_private_networks dst .*|acl dify_allowed_private_networks dst 172.31.250.1 172.31.250.17|" /etc/squid/dify_allow_private.conf && squid -k reconfigure'
  ```
  同时改 `deploy/.env` 的 `SSRF_PROXY_ALLOW_PRIVATE_IPS` 让重建后仍生效。
- **不要**对 Dify Compose 用错项目名（`docker compose -f docker-compose.yaml` 不带 `-p ssap_qa_dify` 会创建 `deploy-*` 容器并把原 ssrf_proxy 停掉）。
- 宿主机 `127.0.0.1:8080` 只有本机能访问；**浏览器（远程桌面）访问不到 8080**，只能访问 18090。

## 2. Dify Console API：命令行通道（首选）

**不要**用浏览器标签页传 JSON。用 `scripts/dify_deploy.py`（复用 `dify_admin.py` 的登录）：

```bash
python3 scripts/dify_deploy.py graphs student staff student-retrieval   # sync + publish
python3 scripts/dify_deploy.py tool cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a   # 重新同步工具提供者
python3 scripts/dify_deploy.py env <app_id>                              # 写 SSAP_* 环境变量
python3 scripts/dify_deploy.py soul student                              # 写 Agent Soul + 发布
python3 scripts/dify_deploy.py agents / status <app_id> / publish <app_id>
```

- 登录凭据在 `/home/marktom/ssap-qa-dify/.dify-admin.env`（0600），cookie 在 `.dify-cookies.txt`。
- Console API 需要 `X-CSRF-Token` 头（从 cookie `csrf_token` 读）；会话约 30 分钟过期，`ensure_login()` 自动续。
- 应用 ID、Agent ID 见 `dify/ARCHITECTURE.md` 和 `dify/apps/agent-binding.json`。

## 3. Dify 1.20.0 已验证的行为（源码级证据）

| 行为 | 证据 | 影响 |
|---|---|---|
| blocking `chat-messages` 返回 `data: null`，Answer 节点变量不进响应 | `tests/fixtures/dify-blocking-*.json` | 结构化字段必须走 **streaming** 的 `node_finished.outputs`（已验证可取到 Code 节点全部 outputs） |
| Agent Node v2 **不对空正文重试** | `graphon/nodes/base/node.py:277` `retry` 恒 False；`agent_v2/agent_node.py` 只在 declared outputs 类型校验失败时重试 | 空正文只能靠 declared outputs（`required: true`）让 backend 的 `final_output` 工具兜底；pydantic-ai 默认 `max_output_retries=1` |
| Agent 节点 `retry_config` 不能为 `null` | sync 校验报 `Input should be a valid RetryConfig` | 传 `{"max_retries":0,"retry_enabled":False,...}`（虽然不生效） |
| Workflow Tool 提供者**固定绑定创建时的 workflow 版本** | `tool_workflow_providers.version` 列 | 重新发布 workflow 后**必须**再调 `workflow/update`，否则工具仍跑旧图 |
| Secret 环境变量存空串 | 旧 DSL `value: ''` → 三个应用的 `SSAP_DIFY_TOKEN` 实际解密为 `''` | 用 `dify_deploy.py env` 写真实值；`Workflow.environment_variables` 属性解密后 `len` 应 > 0 |
| `environment_variable_patch` 可随 draft sync 一起发 | `SyncDraftWorkflowPayload` 字段 | 不需要单独的 env 接口 |
| KR 节点元数据在 `metadata.doc_metadata` 下 | 实测 | Code 节点兼容顶层和嵌套两种 |
| `metadata_filtering_mode: manual` 的 `value` 可引用 `{{#scope.role#}}` | 实测（检索工具） | 检索时过滤，不是事后过滤 |
| Studio 画布**不显示** Chatflow 里的 Agent 节点 | 页面 `data-enable-agent-v2-in-chatflow="false"` | 只是前端 flag；API 发布和运行都正常。改它要改 web 容器 env 并重建 |
| Dify 网络 `api` 容器的别名是 `api`，**不是** `dify-api` | `docker inspect ... Aliases` | FastAPI 的 `DIFY_CHAT_BASE_URL=http://api:5001/v1` |
| 发布 roster Agent 后 `enable_api/enable_site` 自动变 true | 实测 | 每次发布后 `POST /agent/{id}/api-enable {"enable_api": false}` |

## 4. FastAPI 侧要点

- **`campus.sql` 的顺序陷阱**：`campus_versions` 的 CHECK 迁移（`DO $$ ... ALTER TABLE`）必须放在 `CREATE TABLE campus_versions` **之后**。放在前面 → 干净 DB（CI）上表不存在直接崩（`exited (3)`），本地已有表的库却测不出来。**任何 schema 改动都要用干净库验一次**：`sudo docker compose down -v && sudo docker compose up -d`。
- 改了 `build_graphs.py` 之后**必须重新渲染 DSL**：`cd dify/apps && python3 render_dsl.py`，否则 `.app.yaml` 和图脱节。

- `.env` 由 `compose.yaml` 的 `${VAR:-}` 读取；**改 `.env` 后必须 `docker compose up -d app`**（重建容器）才生效，热重启不够。
- `DIFY_CHAT_BASE_URL` 有值但 `DIFY_*_CHAT_KEY` 为空 → 启动直接报错（设计如此）。CI 故意不配置。
- `DEMO_ACCOUNTS_ENABLED=true` 是 CI/本机专用开关；`/api/dev/*` 端点只在它为 true 时存在。
- 演示账号 `student01` / `teacher01`，密码在 `.env`（`scripts/init_accounts.py` 生成，≥12 位）。
- 索引循环 `campus_indexing.run` 每秒轮询；每次失败 `next_attempt` 推后 60s。重启后前几次"连接失败"是网络还没连上，正常。
- `Knowledge` 是 frozen dataclass 且有 `@lru_cache` 方法 → **所有字段必须可哈希**；`datasets: dict` 用 `field(compare=False, hash=False)`。

## 5. 合成语料 → 平台版本（让真实引用通过校验）

Agent 返回的 `version_id` 必须是平台 `campus_versions.id`（bigint），否则 Code 校验节点剔除、降为 `no_evidence`。流程：

```bash
sudo docker exec ssap_info-app-1 python scripts/register_fixtures.py              # 登记 12 份 + 发布
sudo docker exec ssap_info-app-1 python scripts/register_fixtures.py --status     # 看 ready 状态
```

- `campus_indexing` 把它们写进 5 个分类知识库（`DIFY_DATASETS` 按类别映射），元数据 `ssap_version`（marker，用于权限检索）+ `ssap_version_id`（平台 bigint，检索工具返回它）。
- 知识库里**同时存在**旧的合成文档（`service-internship-certificate.md`，无元数据）和新索引文档（`ssap-<marker>`）。旧的 `version_id` 为空会被校验节点丢弃；可以清理但不影响正确性。
- 平台类别新增了 `就业实习`（`campus.sql` 用 `DO $$ ... ALTER TABLE` 幂等放宽 CHECK）。

## 6. 验证链路（真实 Dify）

```bash
# 1. 签发 context（在 app 容器里）
sudo docker exec ssap_info-app-1 python -c "
import identity, campus_context
with identity.connect() as db:
    r = db.execute(\"SELECT id, role FROM accounts WHERE login='student01' AND role='student'\").fetchone()
    print(campus_context.issue(db, user={'account_id': r[0], 'role': r[1]}, app='student_chat', alias='x'))"
# 2. 用上面的 context 调 Service API（streaming），看 node_finished 里「最终答复」的 outputs
# 3. 工具单独跑：POST /v1/workflows/run  cdf30c8d  inputs={query, category, request_context_id}
```

- FastAPI 侧结果日志：`logger.info("dify_turn role=... route=... status=... agent=... elapsed=...")` + `campus_audit` 表 `dify_turn` 行。**不含问题文本**。
- Agent 节点失败走 `fail-branch` → Code 节点输出 `unavailable`，不会整轮崩。

## 7. 已知未完成（PR #12 Draft）

- 教师问答 Agent、信息 Agent、态势研判 Agent 及其工具：图在 `build_graphs.py`，**未在 Dify 上创建**。
- 30 次真实 DeepSeek 请求、四条业务链路端到端、DSL 导出、文档刷新。
- 公网 502。
