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
| 公网 | `https://ssap.cyberpioneer.club` 当前 502 —— 公网实例**没有部署运行**，不是故障。验收一律在本机真实环境做，公网结果单独记 |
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

- **`campus.sql` 的顺序陷阱**：`campus_versions` 的 CHECK 迁移（`DO $$ ... ALTER TABLE`）必须放在 `CREATE TABLE campus_versions` **之后**。放在前面 → 干净 DB（CI）上表不存在直接崩（`exited (3)`），本地已有表的库却测不出来。**任何 schema 改动都要用干净库验一次**：`sudo docker compose down -v && sudo docker compose up -d`（只在测试实例上这样做；正式实例的 `ssap_info_feedback` 卷不能删）。
- 改了 `build_graphs.py` 之后**必须重新渲染 DSL**：`cd dify/apps && python3 render_dsl.py`，否则 `.app.yaml` 和图脱节。

- `.env` 由 `compose.yaml` 的 `${VAR:-}` 读取；**改 `.env` 后必须重建容器**才生效，热重启不够。带 `DIFY_DEPLOY_CONFIG` 时用 `./start.sh`（它会按新配置重建 app）。
- **镜像构建的 pip 源**：`PIP_INDEX_URL`（写在 `.env`，默认 PyPI，`compose.yaml` 传给 Dockerfile）。这台机器直连 PyPI 很慢：Pillow 的索引页 1.9 MB 要 43 秒，`requirements.txt` 一变、pip 层缓存失效，构建就以 `No matching distribution found for Pillow` 失败（2026-12-09 实测，262 秒后失败）；7897 代理更慢。设为 `https://pypi.tuna.tsinghua.edu.cn/simple` 后同一层 20 秒装完（同日实测）。Docker 构建内部无法从外部注入 pip 配置，所以只能走构建参数。
- **不要在正式的 app 容器里跑 `tests/python`**：其中的数据库用例直接写 `DATABASE_URL` 指向的库，靠 CI 用一次性数据库兜底。2026-12-09 在正式容器里跑过一次：数据行随事务回滚了，但 `accounts`、`campus_versions` 的自增序列被占用（跳号，无害）。要本地跑就指向一次性数据库。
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
- 手建的旧知识库（带无元数据的 `service-internship-certificate.md` 之类旧合成文档）已于 2026-12-09 清理；现在只有部署脚本管理的 5 个库，里面都是带元数据的 `ssap-<marker>` 文档。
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
