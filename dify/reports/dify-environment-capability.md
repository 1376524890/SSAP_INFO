# Dify 1.20.0 环境功能清单与可用性报告

记录日期：2026-12-07。实例：`http://127.0.0.1:18090`（远端主机，Cloudflare Tunnel 入口；本机无 Docker、无 Ollama）。
Workspace：`ssap-qa-admin's Workspace`（`98873227-d4d9-4fb9-8669-e672ae548d7a`），Community 版。

每条结论附 Console API 路由或源码位置。源码对照版本：`langgenius/dify` tag `1.20.0`。

## 1. 基础环境

| 项目 | 实测值 | 证据 |
| --- | --- | --- |
| Dify 版本 | **1.20.0** Community | `GET /console/api/version?current_version=0.0.0` → `{"version":"1.20.0"}` |
| 部署形态 | 远端 Docker Compose（本机不可达） | `docker ps` 本机为空；`127.0.0.1:11434` 无 Ollama |
| Marketplace | 启用，安装权限 `all` | `/console/api/system-features` → `enable_marketplace:true`, `plugin_installation_scope:"all"` |
| RBAC | 关闭 | 同上 `rbac_enabled:false` |

## 2. 模型提供方（`/workspaces/current/models/model-types/{type}`）

| 类型 | Provider | 模型 | 状态 |
| --- | --- | --- | --- |
| LLM | `langgenius/openai_api_compatible` | `deepseek-flash`（2026-12-08 起，关闭推理；原 `glm-5.4` 已移除，见 `llm-switch-deepseek.md`） | active |
| text-embedding | `langgenius/ollama` | `bge-m3` | active |
| rerank | `langgenius/ollama` | `bge-reranker-base`, `bge-reranker-v2-m3` | active |
| vision / moderation / tts / speech2text | — | **无** | 空 |

## 3. 已安装插件（`/workspaces/current/plugin/list`，total=2）

| 插件 | 版本 | 类别 | `runtime_type` |
| --- | --- | --- | --- |
| `langgenius/openai_api_compatible` | 0.0.87 | model | local |
| `langgenius/ollama` | 1.0.4 | model | local |
| `langgenius/agent` | **0.0.52** | agent_strategy（2026-12-07 安装） | local |

**插件出域结论**（源码 `api/core/plugin/impl/tool.py:106`）：工具调用走 `plugin/{tenant}/dispatch/tool/invoke` → 本地 `plugin_daemon` 容器执行。Marketplace（`core/helper/marketplace.py`）仅用于下载插件包，运行时不参与。**安装插件本身不出域；出域取决于插件运行时把数据发到哪。**

## 4. 工作流节点（前端注册表 `web/app/components/workflow/nodes/`）

| 节点 | 可用 | 本次使用 |
| --- | --- | --- |
| start / end / answer | ✅ | ✅ |
| llm | ✅ | ✅ |
| knowledge-retrieval | ✅ 含 `metadata_filtering_conditions` | ✅ |
| question-classifier | ✅ | ✅ |
| parameter-extractor | ✅ | ✅ |
| if-else | ✅ | ✅ |
| code (python3 / javascript) | ✅ | ✅ |
| template-transform | ✅ | — |
| variable-aggregator / variable-assigner | ✅ | ✅ |
| http-request | ✅ | 教师 Chatflow 待用 |
| iteration / loop | ✅ | 混合问题首版未用（见 §8） |
| document-extractor | ✅ | — |
| **trigger-schedule / trigger-webhook / trigger-plugin** | ✅ 源码存在 | 待实测 |
| **human-input / human-input-v2** | ✅ 路由可用 | 待实测 |
| **agent / agent-v2** | ✅ 源码存在 | 无 Agent Strategy 插件，不可运行 |
| knowledge-index / datasource | ✅ 源码存在 | Pipeline 画布待验证 |

## 5. 关键能力的真实状态

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| Chatflow (advanced-chat) | ✅ 已发布运行 | app `7fd21722-0c59-4523-ae47-f45584edf9f4` |
| Workflow (standard) | ✅ 已有 3 个 PR12 应用 | `/console/api/apps` |
| Knowledge Retrieval 节点 | ✅ 实际检索命中 | 运行记录 `kr_service` 0.5s |
| 混合检索 + Rerank | ✅ | 5 个知识库 `retrieval_model_dict` 均为 `hybrid_search` + `bge-reranker-base` |
| 元数据字段 | ✅ | 每库 10 个字段创建成功 |
| **Human Input v2 Contacts** | ✅ 路由可用 | `GET /workspaces/current/human-input/v2/contacts` → 200，1 个 contact |
| Agent roster | ✅ 1 个已发布 | `智汇学工-校园信息 Agent` `01a24fc3`，API/Site 关闭 |
| **Skills** | ✅ 路由存在 | `GET /workspaces/current/skills` → 200，0 个；`ENABLE_SKILL` 默认 true |
| Agent Strategy 插件 | ✅ `function_calling` + `ReAct` | `GET /workspaces/current/agent-providers`（安装 `langgenius/agent@0.0.52` 后） |
| **Schedule 触发器** | ✅ 路由存在 | `GET /apps/{id}/triggers` → 200；`ENABLE_WORKFLOW_SCHEDULE_POLLER_TASK` 默认 true |
| **Webhook 触发器** | ✅ 路由存在 | `/apps/{id}/workflows/triggers/webhook` |
| **Knowledge Pipeline (RAG)** | ⚠️ 部分可用 | `POST /rag/pipeline/empty-dataset` → 201 可建空库；`GET /rag/pipelines` → 404；Pipeline 画布路由 `/rag/pipelines/{id}/workflows/draft` 存在于源码但未实测 |
| **MCP 工具** | ✅ 框架存在 | `GET /workspaces/current/tool-provider/mcp` → 405（需 POST） |
| **网页搜索** | ❌ **无** | 内置工具仅 `audio / code / time / webscraper` |
| **OCR** | ❌ 无 | 无 vision 模型、无 OCR 插件 |
| Dashboard / Logs / Annotation | ✅ 路由存在 | `/apps/{id}/workflow-runs`, `/apps/{id}/annotations` |
| Classic KB vs Agent KB | Classic 已验证 | 见 `dify/knowledge/README.md` |

## 6. DSL 导出格式

1.20.0 导出为 **ZIP 包**（`GET /apps/{id}/export?include_secret=false`），含：

```
manifest.yaml   # format: dify.app, format_version: 2, 含 app.yaml 的 sha256
app.yaml        # version: 0.7.0, kind: app, app/site/dependencies/workflow
```

`app.yaml` 内 `workflow.graph` 的节点结构与 `POST /apps/{id}/workflows/draft` 的 `graph` 字段一致。导入用 `POST /apps/imports`。

## 7. 环境限制（需要用户确认或操作）

| 限制 | 影响 | 所需操作 |
| --- | --- | --- |
| 无网页搜索工具 | 「官方来源核验」Skill 无法执行 | 安装搜索插件会向搜索服务商发送查询词；或改用校内可访问的搜索源 |
| 无 vision / OCR | 扫描件 PDF 无法解析 | 安装 OCR 插件或 vision 模型 |
| LLM 端点在校外（2026-12-08 起为 `api.deepseek.com`；此前 `glm-5.4` 端点归属未确认） | 学生问题全文发往该端点 | 按决定在开发结束后统一评估出域（`open-issues.md` A4） |
| Service API Key 无法通过 Console API 读取 | FastAPI 接入需明文 Key | 在 Studio 手动为每个应用创建 Key，或提供 Workspace PAT |
| Console 会话有时效 | 浏览器会话过期后需重新登录 | 本次会话在 2026-12-07 08:20 左右过期 |
| Ollama CPU 推理 | 单次问答 15–45s（`glm-5.4` 时期）；换 `deepseek-flash` 后三类问题实测 3.8–9.4 s | 生产需 GPU 或换更快模型 |

## 8. 实证发现（Dify 1.20.0 行为，影响后续设计）

1. **If-Else 比较符用空格版本**：后端校验接受 `'not empty'`、`'is not'`，不是前端的 `notEmpty`。前端保存时做了映射，直接调 API 必须用后端格式。证据：`IfElseNodeData` 校验错误消息。
2. **变量作用域 = 边可达的前驱**：若 If-Else 的入边来自 QC，而 QC 不再依赖 PE，则 If-Else 读不到 PE 的输出（`Variable ['pe','intent'] not found`）。PE 与 QC 不能并行，除非 If-Else 也从 PE 接入边。
3. **未执行分支的变量不存在**：Variable Aggregator 的某个上游分支未执行时，读它的 `output` 报 `not found`（不是空值）。所有分支都必须有出口到 aggregator。
4. **Prompt 中系统变量写法**：`{{#sys.query#}}`，不是 `{{#start.sys.query#}}`。证据：`core/prompt/advanced_prompt_transform.py:205`。
5. **Draft sync 可能被 Studio 页面 autosave 覆盖**：用 API 改 draft 前应关闭该应用的 Studio 画布页，或 sync 后立即 GET 确认持久化。
6. **发布 warning 可忽略但有据可查**：`variable references may read a skipped branch output` 对 Variable Aggregator 的下游是误报，但真实运行中已通过 §8.3 的方式规避。
