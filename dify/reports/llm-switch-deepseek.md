# LLM 切换记录：glm-5.4 → deepseek-flash

记录日期：2026-12-08。实例：Dify 1.20.0 Community（本地 QA 栈）。按负责人要求，实例上**所有** LLM 调用（已有的和之后的）统一改走 DeepSeek，不再使用智谱。Embedding `bge-m3` 与 Rerank `bge-reranker-base` 不变（仍为 Ollama CPU）。

本文只记录真实执行过的操作和实测结果；没有复测的项目列在「未复测」一节。密钥只保存在实例所在主机的私有文件里，本文不含任何密钥。

## 1. 结论

| 项 | 结果 |
| --- | --- |
| 模型 | `deepseek-flash`，提供方 `langgenius/openai_api_compatible`，端点 `https://api.deepseek.com` |
| 实例内 LLM | 只剩这一个；`glm-5.4` 的凭据已删除，系统默认 LLM 已改为 `deepseek-flash` |
| 已发布应用 | 4 个含模型的应用已用新模型重新发布，Service API 实测可用 |
| Agent | 2 个 roster Agent 已发布第 5 版（仅改模型） |
| 仓库 | `apps/build_graphs.py` 的 `MODEL` 改为 `deepseek-flash`，5 个 DSL 重新渲染 |
| 原阻碍 N1（mixed 分支只能 `unavailable`） | 已消除：混合问题实测返回 `partial` 并带回两个事项的引用 |
| 新发现 | mixed 分支的 `answer` 是嵌套 JSON 字符串（见第 6 节，未修） |

## 2. 模型配置

| 配置 | 值 | 说明 |
| --- | --- | --- |
| `endpoint_url` / `mode` | `https://api.deepseek.com` / `chat` | 与原 `glm-5.4` 同一个提供方插件，只换端点和模型 |
| `context_size` / `max_tokens_to_sample` | 128000 / 8192 | |
| `function_calling_type` | `tool_call` | 端点返回标准 `tool_calls` |
| `structured_output_support` | `supported` | 端点接受 `response_format: json_schema` |
| `agent_thought_support` | `not_supported` | **关闭推理**，原因见第 3 节 |
| `compatibility_mode` | `extended` | 只有扩展模式才会把「关闭推理」的参数发给端点 |
| 节点参数 | `temperature: 0`、`max_tokens: 4096` | 与仓库 `MODEL.completion_params` 一致 |

### 为什么默认关闭推理

端点默认开启推理，推理 token 计入输出上限：

| 场景 | 输出上限 | 结果 |
| --- | --- | --- |
| 三选一分类，推理开启 | 512 | 512 个 token 全是推理，正文为空（`finish_reason=length`），4.8 s |
| 三选一分类，推理开启，重复 8 次 | 1024–4096 | 385–2884 个输出 token，4.9–29.8 s |
| 同一问题，推理关闭 | 512 | 11 个输出 token，1.5–2.1 s，直接给出 JSON |
| 同一问题，推理关闭 | 128 | 同样正常 |

所以模型登记为「始终关闭推理」：已有节点和之后新增的节点都不需要单独设置。经 Dify 的 LLM 节点实测（临时工作流，已删除）：4/4 成功，0.98–1.72 s，输出不含 `<think>`；推理开启时同一节点 4 次里有 3 次输出带 `<think>` 原文或被截断。

## 3. 实例上做了什么

| 对象 | 操作 | 之前 | 之后 |
| --- | --- | --- | --- |
| 智汇学工-学生统一问答 | 3 个节点改模型并重新发布 | `4b8fa250` / `2026-12-07 11:45:30` | `62e3b3af` / `2026-12-08 03:39:01` |
| 智汇学工-教师工作助手 | 2 个节点改模型并重新发布 | `2026-12-07 08:28:42` | `bc7d430f` / `2026-12-08 03:39:02` |
| 智汇学工-定期态势研判 | 1 个节点改模型并重新发布 | `2026-12-07 08:32:46` | `68315d2f` / `2026-12-08 03:39:01` |
| 智汇学工-资料入库审核 | 1 个节点改模型并重新发布 | `2026-12-07 08:35` | `7a3f568b` / `2026-12-08 03:39:02` |
| 智汇学工-学生资料检索工具 | 未改（不含模型） | `2026-12-07 11:55:45` | 同左 |
| 智汇学工-学生复杂问题 Agent | 草稿改模型，发布第 5 版 | 快照 `01a25025-4c95-7363-bb89-23101412961e` | `01a253be-ce5c-7e94-b10a-af825cada148` |
| 智汇学工-校园信息 Agent | 草稿改模型，发布第 5 版 | 快照 `01a24fc8-77c2-752f-aebf-bb0a86e1147a` | `01a253be-ceeb-7979-9a7a-9ba4d7b3a8f3` |

版本号时间戳为 UTC（与 Dify 版本字符串一致），对应北京时间 2026-12-08 11:39。

改动的 7 个节点：学生统一问答（问题分类、基于证据作答、拆分子问题）、教师工作助手（问题分类、基于证据与统计作答）、定期态势研判（生成态势研判报告）、资料入库审核（提取资料要素）。除 `model.name` 与 `completion_params.max_tokens` 外节点内容逐字段未变；连线、features、环境变量与发布前一致。重新发布前比较过草稿与上一发布版本，除模型外只有三类无害差异：HTTP 节点的 `retry_config`、序列化默认字段、学生问答 Agent 节点的 `agent_binding.current_snapshot_id` 标记。

roster 绑定的 Agent 节点运行时取 Agent 的**当前生效快照**（`core/workflow/nodes/agent_v2/binding_resolver.py`），所以 Agent 发布第 5 版后学生问答的 mixed 分支自动使用新模型，节点里保留的旧快照号只是标记。

## 4. 节点类型实测（真实 Dify，临时工作流，已删除）

| 节点类型 | 用例 | 结果 |
| --- | --- | --- |
| LLM | 两种输出上限 × 两种提示 | 4/4 成功，0.98–1.72 s |
| Question Classifier | 4 条问句 | 4/4 标签正确，每次完整运行 1.49–2.57 s |
| Parameter Extractor（本仓库「拆分子问题」「提取资料要素」的真实配置） | 3 条输入 × `prompt` 模式 | 3/3 `__is_success=1` |
| 同上 × `function_call` 模式 | 3 条输入 | 3/3 `__is_success=1` |
| Parameter Extractor（另写的含可选 number 参数的配置） | 4 条输入 × `prompt` 模式 | 1/4，可选数字参数缺失时校验失败 |
| 同上 × `function_call` 模式 | 4 条输入 | 4/4 |

结论：现有两个参数提取节点保持 `prompt` 模式可用；新增提取节点若含可选数字参数，用 `function_call` 模式。

## 5. 线上验证（真实 Service API，已发布版本）

`POST /v1/chat-messages`（blocking），学生统一问答的已发布版本 `62e3b3af`，临时应用 Key（已删除）。输入为仓库知识库里的合成语料。

| 问题 | HTTP | 耗时 | `status` | 说明 |
| --- | --- | --- | --- | --- |
| 实习证明要交什么材料？ | 200 | 3.75 s | `answered` | 引用「演示｜实习证明办理指引（合成测试资料）」 |
| 下周的宣讲会在哪里报名，另外实习证明要交什么材料？ | 200 | 9.39 s | `partial` | mixed 分支真实执行：拆出 2 个子问题，`evidence_refs` 为 `activity-jobfair.md`、`service-internship-certificate.md` |
| 体育馆周末几点开门？ | 200 | 8.54 s | `no_evidence` | 如实说明资料中没有 |

同三题另跑一遍分别为 5.35 s / 10.98 s / —，结论一致。服务器为共享 CPU 机器，耗时只作量级参考。

## 6. 新发现：mixed 分支的 `answer` 是嵌套 JSON

上面第二题的响应里，外层 envelope 的 `answer` 字段不是答复正文，而是 Agent 输出的整段 JSON 字符串（内含 `answer` / `status` / `evidence_refs` / `sub_questions`）。

原因在 `apps/build_graphs.py` 的 `AGENT_PARSE`：Code 节点把变量 `answer` 接到 `["agent", "text"]`，而 `agent.text` 本身就是那段 JSON；`ans = (answer or "").strip()` 因此先拿到整段 JSON，后面「声明输出为空则从文本解析」的分支只补了 `status` / `pending_fields` / `evidence`，没有替换 `ans`。`glm-5.4` 时期 mixed 分支总是落到 `unavailable`（`ans` 被固定文案覆盖），所以一直没暴露。

本次**未修改**这段编排代码。修复方向：`answer` 变量改为取解析后的 `d["answer"]`。已登记在 [open-issues.md](open-issues.md) 的 N7。

## 7. 未复测

以下结论仍然来自 `glm-5.4` 时期的记录，没有用 `deepseek-flash` 重跑：

- [student-chatflow-run-log.md](student-chatflow-run-log.md) 的 22 题分类与六种状态统计、性能对比。
- [dynamic-test-report.md](dynamic-test-report.md) 的全部用例。
- 教师工作助手、定期态势研判、资料入库审核的端到端运行（只验证了它们所用节点类型在新模型下可用）。
- Agent 节点的结构化输出层（`declared outputs` 仍为空，见 `student-complex-agent.md`）。
- Agent 独立对话（沙箱未配置，见 [agent-skills-ingest-report.md](agent-skills-ingest-report.md)）。

## 8. 需要知晓

1. **端点在校外。** 学生问题全文会发往 `api.deepseek.com`。按 [open-issues.md](open-issues.md) 的决定，出域评估放在开发结束后统一进行，这里只更新事实（A4）。
2. **端点偶发空响应。** 切换当天约 60 次直接调用中有 13 次返回 HTTP 200 但响应体为空，成批出现（三批），之后约 30 次未再复现；不是频率限制，也不是请求格式问题。Dify 会把这种响应当作成功且正文为空。正式接入前建议观察，必要时在节点上配置重试（N8）。
3. **`student-complex-agent.app.yaml` 是切换前的真实导出**（快照 `01a25025`、模型 `glm-5.4`），未重新导出；重新导出后 `student-complex-agent.md` 里的 sha256 需要同步更新。
4. **Studio 里打开着的画布需要刷新。** 4 个应用的草稿是经 API 保存的（`open-issues.md` B5），页面上的旧副本不要直接再保存。

## 9. 回滚

- 工作流：Dify 保留每个应用的全部版本，可在 Studio 的版本历史里恢复到上表「之前」一列的版本。
- Agent：第 1–4 版快照保留，可经 `POST /agent/{id}/versions/{version_id}/restore` 恢复。
- 模型：`glm-5.4` 凭据已删除，回滚时需要重新登记。
- 仓库：本记录所在的提交只改 `MODEL` 与文档，revert 该提交即可。
