# 学生对话编排与验收

> 本文是 PR #12 学生意图 Workflow 的实施手册。平台级应用划分、教师研判和信息 Agent 的后续边界见 [Dify 多场景调度设计](dify-orchestration-design.md)。

## 运行方式

学生仍从同一个对话入口进入。请求先验证会话。明确的活动、政策和限定事项走现有检索路线，明显缺少事项的提问先澄清，常见办事问法使用已有知识检索。只有本地难判断的问题才请求 Dify 的意图工作流：

```text
已认证提问
  ├─ 已知事项 / 明确类别 / 缺少事项 → 本地处理
  └─ 其余 → 可选 Dify 意图工作流 → 返回分类或降级为通用检索
  → 从当前账号有权查看的资料检索
  → 生成或显示依据，复核权限和现行版本 → 原对话展示答复与出处
```

工作流只接收当前问题，不接收资料、前文、账号、院系、岗位或会话凭据。分类只调整已检索结果的呈现或送给回答模型的顺序，不过滤授权候选、不改写问题、不添加第二次检索、不生成链接或执行动作。两类信号并存时保留通用检索。教师端不经过该流程。

意图工作流可不启用。单个意图请求最多等待 1.5 秒，每个应用进程最多 4 个在途请求，满载不等待；超时、网络异常、工作流失败或分类不合法时直接使用通用检索，没有重试。等待上限只算这一步，不是整条问答延迟承诺。对接 Dify 前先确认问题文本获准发送到该实例。

## 按官方文档搭建分流 Workflow

本节写的是下一阶段联调手册。先以自建实例 Studio 实际可选的节点和变量为准；旧的 Dify 1.20.0 知识库验收不能代替此次 Workflow 验收。

1. **建应用**：Studio 新建 **Workflow**，起点选 **User Input / 用户输入**，添加必填短文本 `question`，长度覆盖平台的 600 字上限。用变量选择器将它接到分类节点。不要选 Chatflow，也不要选定时/事件触发起点。
2. **原生画布方案（优先试）**：加 **Question Classifier**，配置已有的低延迟模型，输入选 `question`。创建三个互斥分类：活动时间、地点、报名 → `activity`；明确找政策原文、条款、生效口径 → `policy`；办事、就业、混合或不确定 → `knowledge`。每条分类分支各接一个 **Template** 节点，输出固定字符串，然后用 **Variable Aggregator** 将三个字符串接成一个变量。最后只接一个 **Output**，把聚合结果命名为 `intent`。Dify 当前文档规定：分类标题对应 `class_label`，分类描述对应 `class_name`。平台不直接依赖这两个字段，通过 Template 节点映射为固定标签。
> 多意图边界：本 Workflow 一次只输出一个标签。活动与政策混合的问题由平台映射到 knowledge 通用检索，保留完整的已授权候选资料集合。当前不增加 Parameter Extractor 或 Iteration，不拆分多次检索任务。

3. **兼容方案**：如果目标实例的分类节点或变量聚合不可用，就从 User Input 接单个 **LLM** 节点，让模型只输出上述三个标签之一，最后用 **Output** 的 `intent` 绑定 LLM 文本。平台会清理首尾空白并校验固定标签；额外说明、异常响应或超时按通用检索处理。两种画布都只需一次分类模型调用。
4. **发布和拿 Key**：先用合成问句测试三个分支，再 **Publish**。在该应用的 API Access / API 访问中创建 **应用 Key**。平台 .env 使用 `DIFY_ROUTER_BASE_URL`（以 `/v1` 结尾）、`DIFY_ROUTER_WORKFLOW_KEY`；两项留空关闭。地址须能从平台容器访问。新代码用 `docker compose up -d --build --wait app`，只换配置用 `docker compose up -d --wait --force-recreate app`；都保留数据库卷。

### 先验 API，再验页面

下面只在合成联调环境使用。设置环境变量时避免在 shell 历史和日志中写明文 Key。先调用应用的 `GET /info` 核对返回 `mode=workflow`，然后验证运行契约：

```bash
curl -fsS "${DIFY_ROUTER_BASE_URL%/}/workflows/run" \
  -H "Authorization: Bearer ${DIFY_ROUTER_WORKFLOW_KEY}" \
  -H 'Content-Type: application/json' \
  --data '{"inputs":{"question":"周五那场分享会在哪里"},"response_mode":"blocking","user":"ssap-design-check"}'
```

校验 `data.status == "succeeded"`，以及 `data.outputs.intent` 是期望标签，不仅看 HTTP 200。用 「周五那场分享会在哪里」「想找学校奖学金办法原文」「实习材料和活动通知一起问」验证三个分支。再到平台做开关对照，**不要把直接调用 Workflow 的例子当成平台一定会调用分类**：平台的常见问法会走本地快路径。调试时在 Dify Run History / Tracing 看节点输出和耗时；Dify 可能留存输入与输出，正式问题接入前须校方确认留存策略、访问和出域范围。

官方依据：[Start](https://docs.dify.ai/en/self-host/use-dify/nodes/start)、[Question Classifier](https://docs.dify.ai/en/self-host/use-dify/nodes/question-classifier)、[Template](https://docs.dify.ai/en/self-host/use-dify/nodes/template)、[Variable Aggregator](https://docs.dify.ai/en/self-host/use-dify/nodes/variable-aggregator)、[Output](https://docs.dify.ai/en/self-host/use-dify/nodes/output)、[Run Workflow](https://docs.dify.ai/en/api-reference/workflow-runs/run-workflow)。

## 其他两条链路怎么配

| 能力 | Dify 怎么建 | 平台契约 |
|---|---|---|
| 知识库 | 新建 **Classic Knowledge Base** 普通文本库，用高质量索引及嵌入模型。从知识库 Service API 获取 Key 和库 UUID | `DIFY_KNOWLEDGE_BASE_URL / KEY / DATASET_ID`；`POST /datasets/{dataset_id}/retrieve`。继续以平台授权、版本和 `ssap_version` 校验为准。不能拿画布默认检索替代；实际版本要验证元数据过滤是否生效 |
| 回答生成，可选 | 另建 **Workflow**：User Input 定义文本 `question` 与 JSON 字符串 `evidence`，LLM 只按该证据写答案，Output 映射 `answer` 字符串与 `citations` 整数数组（1 起编号，缺依据输出空数组）。若使用结构化输出，先确认模型支持并将两个字段分别映射，不要把整个 JSON 打包成一个文本输出 | `DIFY_BASE_URL` 和 `DIFY_WORKFLOW_KEY`；与 `MODEL_*` 直连生成二选一。若要验证检索，先不配生成。输出链接、权限和版本仍由平台校验 |
| 澄清、部分答复、口径冲突 | 不在 Dify 里暂停等待学生，也不引入 Agent 工具、循环或定时任务 | 下一步由平台同一对话管理这些状态。Dify 的 Human Input 用于暂停工作流等待人工处理，不是本项目的学生追问方式 |

参考：[Classic Knowledge Base API](https://docs.dify.ai/en/api-reference/guides/knowledge) · [召回测试接口](https://docs.dify.ai/en/api-reference/knowledge-bases/retrieve-chunks-from-a-knowledge-base-test-retrieval) · [LLM 与结构化输出](https://docs.dify.ai/en/self-host/use-dify/nodes/llm) · [Human Input](https://docs.dify.ai/en/self-host/use-dify/nodes/human-input)。

## 代码对齐事项（设计，未实施）

- [官方 End User Identity](https://docs.dify.ai/en/api-reference/guides/end-user-identity) 建议每应用保持每个最终用户稳定的 `user` 值；它不是鉴权。旧版 #12 路由使用共享字符串；本分支已改为[按账号与应用隔离的稳定随机标识](student-identity-history.md#4-dify-的-user-怎么生成)，不传原始学号、姓名、登录名、角色或会话令牌。平台权限不由这个字段决定；合同测试覆盖同账号稳定、不同账号不同、两个应用不复用及无法反推出原 ID。
- Dify 处理不当、丢失分类或超出 1.5 秒时，平台继续通用检索；1.5 秒是平台等待预算，不意味着 Dify 远端运行一定被取消。真实联调要实测两端延迟，不通过就保持关闭。
- 结构化回答、澄清及冲突样例需单独验收；当前代码只接受 `answer/citations` 和分类的 `intent`，不宣称业务新状态已实现。

## 验收

- 在新的测试库使用合成资料。先跑本地规则与 HTTP 契约：`python -m unittest discover -s tests/python -v`。这不需要 Dify Key；测试用本机 HTTP 端点模拟契约。
- 用 Dify 的测试运行查看节点输出，再从平台学生对话跑同题：明确问法不进入意图 Workflow；宽泛活动/政策问法有记录；故意返回非法标签或断开意图服务时，平台继续查询授权资料。旧版链接撤回仍返回 404。
- 真机比较关闭与打开意图 Workflow 的结果，使用同一批冻结合成题、同一套知识库与模型，逐题记录正确依据、拒答、错分、P50/P95 和额外工作流请求数。单独列普通问题和模糊问题，先确认普通路径没有额外工作流调用，再以实测决定是否启用；不要以模拟耗时当生产性能。
- 用[真实知识库测试](knowledge-model.md#真实知识库验收)检查八种导入、授权、换版与故障恢复。带事项标识的测试资料 v1/v2 均使用「办事指引」，合成政策生成用例仍使用「政策」。
