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
      4. parse_outputs()：解析 answer 中的机器可读 envelope → status / answer / route / pending_fields / citations
      5. verified_sources()：按 citations 的 version_id 反查 allowed_ids，剔除无权引用
      6. 复核：status=answered 但 sources 为空 → 降为 no_evidence
      7. campus_history.append(..., dify_conversation_id=...)（历史落库）
      8. campus_events（匿名统计事件，不带账号和正文）
```

旧的 `campus_router.py`（本地意图分流）和 `campus_ai.py`（本地生成）已删除。

### Dify Chatflow Blocking 响应的真实结构（Dify 1.20.0 实测）

`POST /v1/chat-messages`（`response_mode: "blocking"`）返回：

```
{ event, task_id, id, message_id, conversation_id, mode, answer,
  metadata: { annotation_reply, retriever_resources, usage, reasoning },
  created_at }
```

**`data` 字段为 `null`**，Answer 节点在 `variables` 中暴露的 `status / route / evidence` **不在响应里**；`metadata.retriever_resources` 也只在 Answer 节点直接引用检索结果时才填充（本图不走这条路，实测为 `[]`）。脱敏原始样例见 `tests/fixtures/dify-blocking-envelope.json`（当前图）与 `dify-blocking-plain.json`（旧图、纯文本）。

因此 Answer 节点把 **机器可读 envelope 作为 `answer` 文本输出**：

```json
{"answer":"…","status":"answered","route":"service","pending_fields":[],"evidence":[{"version_id":"…","title":"…","department":"…","role":"student","content":"…"}]}
```

`parse_outputs()` 只解析 `answer`，**不读 `data.outputs`**。纯文本 `answer`（旧图或模型未按契约输出）按 `answered` 处理且不带引用；`status=unavailable` 时强制清空引用并替换为平台文案。

### 学生 Chatflow 内部（已发布 `c06df99f`）

```
start → Question Classifier（唯一分类，8 类）
  ├ activity / policy / service / career → 各自 Knowledge Retrieval → 合并 → LLM → 解析 ─┐
  ├ other → 通用检索（四库）→ 同一条 LLM 链                                            │
  ├ mixed → Parameter Extractor（只拆 sub_questions，不输出 intent）→ Agent 节点 v2    │
  │          （绑定 roster Agent「智汇学工-学生复杂问题 Agent」）→ 归一化 ─────────────────┤
  ├ clarify → 固定答复（不检索、不调模型）                                              │
  └ personal → 固定答复（不检索、不调模型）                                             │
                                                              合并 → 最终答复 → Answer（envelope）
```

简单问题 2 次串行模型调用（QC + LLM）；clarify / personal 只有 1 次（QC）。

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

### Answer 节点的契约

Answer 节点的 `answer` 必须是 `final.envelope`（上面的 JSON），这是平台读取 `status / route / pending_fields / evidence` 的**唯一依据**。`variables` 里保留的同名字段只用于 Studio 运行检查。

`evidence[]` 每项须含 `version_id`、`title`、`department`、`role`、`content`；平台按 `version_id` 对照当前授权复核，无 `version_id` 的条目在 `parse_outputs()` 直接丢弃。

**`version_id` 的类型是平台的 `campus_versions.id`（bigint）**，由索引器写入 Dify 文档元数据；`verified_sources()` 只接受正整数，其他形态（合成资料的 `demo-v1-…` 标记、UUID、空串）一律视为无平台记录而丢弃。因此当前实例里只用合成语料跑出的答复，在真实 FastAPI 流程中会被降为 `no_evidence`——这是预期行为：没有平台登记与审核记录的资料不应展示。正式资料接入时须由 `campus_indexing` 写入真实 `version_id`。

### 学生资料检索工具（Workflow Tool）

`智汇学工-学生资料检索工具`（Workflow `cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a`，已发布并发布为工具 `student_material_retrieval`）只被 Agent 调用：

| 输入 | 说明 |
| --- | --- |
| `query` | 子问题原文 |
| `category` | `activity / policy / service / career`（select，非法值在入口被拒） |
| `department` / `position` | 平台身份上下文；Agent 调用时留空 |
| `role` | 固定 `student` |

输出 `items`（JSON 数组字符串，每项 `version_id / document_id / title / category / department / role / content / score`）与 `count`。**Dify 1.20.0 的 KR 结果把元数据放在 `metadata.doc_metadata` 下**，`score` 在 `metadata` 里——节点代码已按此提取，兼容顶层 `doc_metadata`。

### 已发布的 Dify 应用 ID

| 应用 | 模式 | ID |
| --- | --- | --- |
| 智汇学工-学生统一问答 | advanced-chat | `7fd21722-0c59-4523-ae47-f45584edf9f4` |
| 智汇学工-学生资料检索工具 | workflow + workflow tool | `cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a` |
| 智汇学工-学生复杂问题 Agent | agent (roster) | `01a2500b-add2-7320-9bfe-58d35dd69973`（API/Site 关闭） |
| 智汇学工-教师工作助手 | advanced-chat | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` |
| 智汇学工-定期态势研判 | workflow | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` |
| 智汇学工-资料入库审核 | workflow | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` |
| 智汇学工-校园信息 Agent | agent (roster) | `01a24fc3-7fb5-7179-b8bc-92bb3e175fd0`（API/Site 关闭） |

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
