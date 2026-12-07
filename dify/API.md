# Dify API 接入说明

## 一、平台 → Dify：Chatflow 代理

### 配置

| 环境变量 | 必填 | 说明 |
| --- | --- | --- |
| `DIFY_CHAT_BASE_URL` | 是 | 以 `/v1` 结尾的 Dify Service API 地址，如 `http://dify-api:5001/v1` |
| `DIFY_STUDENT_CHAT_KEY` | 学生端必填 | 应用 `智汇学工-学生统一问答` 的 API Key |
| `DIFY_TEACHER_CHAT_KEY` | 教师端必填 | 应用 `智汇学工-教师工作助手` 的 API Key |
| `DIFY_STUDENT_CHAT_APP_ID` | 否 | 逻辑应用标识，换 Key 时保持不变；默认 `default` |
| `DIFY_TEACHER_CHAT_APP_ID` | 否 | 同上 |
| `DIFY_INSIGHTS_TOKENS` | 否 | Dify 调平台统计接口的凭据，格式 `token:院系,token2:院系2` |

**必填**（生产）。缺少配置时问答接口返回 `unavailable`，本地不再有分流或生成路径；CI 环境故意不配置。

### 获取 API Key

Dify Studio → 应用 → **访问 API**（或 **API Access**）→ 创建密钥。**不要**把 Key 提交到仓库。

### 请求链路

```
Vue → POST /api/questions
  → ask_via_dify()
      1. locked_session + profile（会话、权限）
      2. campus_history.dify_conversation()（取 Dify 会话 ID 映射）
      3. campus_dify_chat.chat()
           user = dify_end_users.alias（按账号+应用隔离的随机 UUID）
           POST {DIFY_CHAT_BASE_URL}/chat-messages
                {inputs:{}, query, response_mode:"blocking", conversation_id, user}
      4. parse_outputs()：status / answer / route / pending_fields / citations
      5. verified_sources()：按 citations 的 version_id 反查 allowed_ids，剔除无权引用
      6. 复核：status=answered 但 sources 为空 → 降为 no_evidence
      7. campus_history.append(..., dify_conversation_id=...)（历史落库）
      8. campus_events（匿名统计事件，不带账号和正文）
```

旧的 `campus_router.py`（本地意图分流）和 `campus_ai.py`（本地生成）已删除。

### Dify 请求体里的 `user`

`campus_history.provider_user(db, user, "student_chat")` 返回 `dify_end_users.alias`（UUID）。同一账号、同一应用、换设备/改名/换 Key 都不变；不同账号或不同应用必然不同。不含学号、姓名、登录名、角色。

### 平台返回给前端的结构

| 字段 | 来源 | 说明 |
| --- | --- | --- |
| `mode` | 映射自 `status` | `generated` / `unanswered` / `unavailable` |
| `status` | Dify Answer 节点 | `answered` / `clarify` / `partial` / `conflict` / `no_evidence` / `unavailable` |
| `answer` | Dify `answer` | 纯文本 |
| `route` | Dify Answer 节点 | 分支标签，用于审计 |
| `pending_fields` | Dify Answer 节点 | 待核实要点 |
| `sources[]` | **平台复核后** | 只含当前账号有权查看的版本；`citation_url` 指向 `/api/citations/{version_id}` |
| `conversation_id` | 平台 | 本地会话 UUID |

### Dify 答复的 Answer 节点须输出的变量

Chatflow 的 Answer 节点除 `answer` 外，须在 `variables` 中暴露：

| 变量 | 类型 | 用途 |
| --- | --- | --- |
| `status` | string | 六种状态之一 |
| `route` | string | 分支标签 |
| `pending_fields` | array[string] | 待核实要点 |
| `evidence` | array[object] | Knowledge Retrieval 的 `result`（含 `doc_metadata`） |

`evidence` 是平台做引用复核的**唯一依据**。缺失时平台把 `status=answered` 的答复降为 `no_evidence`。

### 已发布的 Dify 应用 ID

| 应用 | 模式 | ID |
| --- | --- | --- |
| 智汇学工-学生统一问答 | advanced-chat | `7fd21722-0c59-4523-ae47-f45584edf9f4` |
| 智汇学工-教师工作助手 | advanced-chat | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` |
| 智汇学工-定期态势研判 | workflow | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` |
| 智汇学工-资料入库审核 | workflow | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` |

## 二、Dify → 平台：只读统计接口

```
GET /api/dify/insights?department=信息学院
Authorization: Bearer <token>
```

- 鉴权：`DIFY_INSIGHTS_TOKENS` 中的 token；`token:院系` 格式限定该 token 只能读指定院系
- 返回：`{"reports": [...4 周], "threshold": 10, "definitions": [...]}`，与 `/api/staff/insights` 同源
- **不含**账号、学生身份、对话内容；`campus_insights` 已做 `MIN_EVENTS=10` 小样本合并和来源差分防推断

Dify 侧配置（应用环境变量）：

| 变量 | 类型 | 值 |
| --- | --- | --- |
| `SSAP_API_BASE_URL` | string | 平台对外地址（Dify 容器可达） |
| `SSAP_DIFY_TOKEN` | secret | 上述 token |
| `SSAP_DEPARTMENT` | string | 院系名 |

## 三、Dify → 平台：资料入库回调

资料入库 Workflow 的 webhook 由**平台主动调用**：

```
POST {DIFY}/triggers/webhook/8jcHL_OG-Sf1XrgWiWz2VxtP
{"document_text": "...", "source_id": "...", "proposed_title": "..."}
```

审核结果通过 `GET /console/api/apps/{id}/workflow-runs/{run_id}`（或 webhook 同步响应，`async_mode: false`）读取 `outputs.decision`，平台写入 PostgreSQL 审核记录后才触发索引。**Dify 不直接写知识库**。

## 四、边界（不可逾越）

| FastAPI 负责 | Dify 负责 |
| --- | --- |
| 学校登录、学生/教师身份 | 问题分类（Question Classifier） |
| 院系、岗位、资料权限 | 参数提取（Parameter Extractor） |
| 资料版本、审核发布 | 向量检索 + 重排（Knowledge Retrieval） |
| 个人业务状态授权查询 | 答案生成（LLM） |
| 统计匿名化、小样本 | 多轮上下文（Dify conversation） |
| Dify API 安全代理 | 工作流执行、日志 |
| **最终引用和权限验证** | |
| 审计记录（PostgreSQL） | |

## 五、Compose 配置示例

```yaml
app:
  environment:
    DIFY_CHAT_BASE_URL: ${DIFY_CHAT_BASE_URL:-}
    DIFY_STUDENT_CHAT_KEY: ${DIFY_STUDENT_CHAT_KEY:-}
    DIFY_TEACHER_CHAT_KEY: ${DIFY_TEACHER_CHAT_KEY:-}
    DIFY_STUDENT_CHAT_APP_ID: ${DIFY_STUDENT_CHAT_APP_ID:-}
    DIFY_TEACHER_CHAT_APP_ID: ${DIFY_TEACHER_CHAT_APP_ID:-}
    DIFY_INSIGHTS_TOKENS: ${DIFY_INSIGHTS_TOKENS:-}
```
