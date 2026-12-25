# Dify Chatflow Service API 契约实测记录

记录日期：2026-12-07。实例：Dify 1.20.0 Community（`127.0.0.1:18090`）。应用：`智绘学工-学生统一问答`（已发布 `4b8fa250-62df-4300-983c-302a75c70b13`，2026-12-07 11:45:30）。

## 结论

| 事实 | 证据 |
| --- | --- |
| blocking `chat-messages` 的 `data` 字段为 **`null`** | `tests/fixtures/dify-blocking-plain.json`（真实响应，`"data": null`） |
| Answer 节点 `variables` 暴露的 `status / route / evidence` **不在** Service API 响应里 | 同上；`metadata` 只有 `annotation_reply / retriever_resources / usage / reasoning` |
| `metadata.retriever_resources` 在本图为 `[]` | envelope 发布前后两次真实调用均为 `rr: 0`；Answer 节点 `answer` 只引用 `final.*`，不直接引用 KR 输出 |
| **Answer 节点把 JSON envelope 作为 `answer` 文本输出**后，平台可从 `answer` 解析全部字段 | `tests/fixtures/dify-blocking-envelope.json`；`parse_outputs()` 对该样例返回 `status=answered, route=service, 3 citations（version_id=demo-v1-service-inte）` |
| 多轮对话在同一 `conversation_id` 下保持上下文 | 真实 Service API：第 1 轮「那个怎么办」→ `clarify`；第 2 轮「实习证明」（带 `conversation_id`）→ `service / answered` |

## 真实响应结构（脱敏）

```
POST /v1/chat-messages  {inputs:{}, query, response_mode:"blocking", conversation_id, user}
200 →
{ "event":"message", "task_id", "id", "message_id", "conversation_id", "mode":"advanced-chat",
  "answer": "<envelope JSON 字符串>",
  "metadata": { "annotation_reply": null, "retriever_resources": [], "usage": {...}, "reasoning": {} },
  "created_at }
```

`answer` 的内容（由 Answer 节点 `{{#final.envelope#}}` 生成）：

```json
{"answer":"…","status":"answered","route":"service","pending_fields":[],
 "evidence":[{"citation":1,"title":"service-internship-certificate.md","version_id":"demo-v1-service-inte",
              "department":"信息学院","role":"student","content":"…"}]}
```

## 平台侧解析（`campus_dify_chat.parse_outputs`）

1. `answer` 能解析为含 `answer` 字符串的 JSON 对象 → envelope 路径：读 `status / answer / route / pending_fields / evidence`。
2. 否则 → 纯文本路径：`status=answered`，无引用（兼容旧图或模型未按契约输出）。
3. `status=unavailable` → 强制清空引用、替换为平台文案。
4. envelope 无 `evidence` 且 `metadata.retriever_resources` 非空 → 用后者（为将来改图留的通道）。
5. **不读 `data.outputs`**；`test_data_outputs_are_never_read` 固化这一点。

## version_id 的真实类型

平台 `campus_versions.id` 是 **bigint**（`campus/schema.sql:26`）。旧代码用 `UUID()` 校验，bigint 永远过不了——这是 PR #12 遗留 bug，旧测试用假 UUID 掩盖了它。现改为 `_platform_version_id()`：正整数才有效。

当前 Dify 知识库里是合成语料（`version_id = demo-v1-…`），没有 `campus_versions` 行，所以在真实 FastAPI 流程中**必然**被 `verified_sources()` 全部过滤并降为 `no_evidence`。这是预期行为。`test_real_synthetic_fixture_never_passes_authorization` 固化这一点。正式资料接入时须由 `campus_indexing` 写入真实 `version_id`。

## 未验证 / 限制

- **`NEXT_PUBLIC_ENABLE_AGENT_V2_IN_CHATFLOW` 未确认**：它只影响 Studio 画布是否显示 Chatflow 里的 Agent 节点。后端对 advanced-chat 的 Agent 节点完整支持（draft sync 创建 binding、发布、运行均通过 API 完成）。开启需改 web 容器环境变量并重建，本机无 Docker 权限（`permission denied … docker.sock`）。
- Console API 只接受 JWT（`PassportService().verify`），浏览器 `document.cookie` 里的 `dcc_token` 是 UUID 副本；命令行无法直连，所有 Console 操作经浏览器会话完成。会话约 30 分钟过期，刷新 `/apps` 可续期。
