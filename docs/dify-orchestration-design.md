# 智汇学工 Dify 多场景调度设计

> 本文定义智汇学工各类 Dify 应用的职责、调度边界、节点配置和验收要求。PR #12 当前只实现学生问答的可选意图分流、身份与历史隔离及学生答复状态；信息处理和教师研判工作流属于后续独立建设范围，不计入 PR #12 的完成范围。

## 1. 设计目标与系统边界

调度流程需要覆盖学生咨询、教师工作查询、知识资料处理和态势研判，同时保持身份、权限、资料版本和业务数据由智汇学工平台统一管理。

| 系统部分 | 负责内容 |
|---|---|
| Vue 前端 | 学生统一对话、教师工作台、历史展示、来源和原文入口 |
| FastAPI | 登录认证、身份空间、权限判断、对话历史、问题预判、业务数据查询、资料有效性检查、答复状态和引用校验 |
| PostgreSQL | 账号、权限、会话、资料版本、来源、审核发布记录、匿名统计事件 |
| Dify Workflow | 意图分类、依据约束下的答案生成、后续资料元数据辅助提取、后续匿名统计报告文字整理 |
| Dify Classic Knowledge Base API | 已发布资料的混合检索、元数据过滤和重排 |
| 本地模型服务 | 可选的答案生成；与 Dify 答案 Workflow 二选一 |

必须遵守以下边界：

1. FastAPI 在检索前确认当前账号、身份空间、院系、岗位和资料有效期。
2. Dify 只处理平台明确传入的内容。学生意图 Workflow 只接收当前问题；答案 Workflow 只接收问题和已经授权的证据。
3. Dify 的 user 字段用于区分 API 终端用户，不承担登录认证和业务授权。
4. 对话历史以 FastAPI 和 PostgreSQL 为准。学生追问、澄清和历史恢复由平台管理。
5. Dify 的分类结果不能扩大或缩小授权资料范围，不能直接生成可执行的业务操作。
6. 资料审核、发布、撤回和版本切换由平台执行，Dify 生成的内容只能作为待审核建议。
7. 教师研判只使用经过平台匿名化和小样本处理的数据，不向 Dify 发送学生个人对话或身份信息。

## 2. Dify 应用划分

平台采用多个职责单一的应用和一个独立知识库。各应用分别配置 API Key 和稳定的逻辑应用标识。

| 名称 | Dify 类型 | 输入 | 输出 | 当前状态 |
|---|---|---|---|---|
| 校园知识库 | Classic Knowledge Base | 问题、平台计算的元数据过滤条件 | 候选知识片段及检索信息 | 已接入，真实实例验收按知识库报告执行 |
| 学生意图分流 | Workflow，User Input | 当前问题 | activity / policy / knowledge | PR #12 已实现可选调用，真实 Workflow 联调待完成 |
| 答案生成 | Workflow，User Input | 当前问题、已授权证据 JSON | answer、citations | 现有可选能力，真实模型和引用验收待完成 |
| 信息资料辅助整理 | Workflow，User Input | 平台解析后的资料文本、来源元数据 | 候选分类、关键词、适用范围和审核提示 | 后续建设 |
| 教师态势研判文字整理 | Workflow，User Input | 平台计算的匿名汇总数据 | 趋势说明、待核问题和工作参考 | 后续建设 |

教师问答继续使用平台现有教师身份和资料权限。教师统计问题由平台的 campus_insights 计算；后续可以增加独立的研判文字 Workflow。PR #12 不修改教师工作台，也不增加教师意图 Workflow。

### 为什么问答使用 Workflow

学生和教师的会话历史已经由平台保存。Dify 只需要执行一次明确的任务并返回结构化结果，因此问答辅助任务采用 Workflow 的 User Input 起点，通过 Workflow API 调用。

Chatflow 适用于需要由 Dify 自身维护多轮对话上下文的场景。当前平台不把会话状态交给 Dify，因此不在 PR #12 引入 Chatflow。

后台资料处理和研判也采用由 FastAPI 调用的 Workflow。定时任务由平台控制，平台先取得授权数据，再把最小化后的输入提交给 Dify。

## 3. 平台总调度流程

~~~mermaid
flowchart TD
    A["学生或教师提交问题"] --> B["FastAPI：登录会话和身份空间校验"]
    B --> C["FastAPI：确定院系、岗位和授权范围"]
    C --> D{"当前用户身份"}
    D -->|学生| E["本地问题预判"]
    D -->|教师| F["教师问题预判"]
    E --> G{"是否需要澄清"}
    G -->|是| H["同一对话返回澄清"]
    G -->|否| I{"是否需要 Dify 意图分流"}
    I -->|否| J["使用本地确定的检索类别"]
    I -->|是| K["学生意图 Workflow"]
    K --> L["校验固定标签；失败则通用检索"]
    L --> J
    F --> M{"是否为统计或研判问题"}
    M -->|是| N["campus_insights：平台计算匿名统计"]
    M -->|否| O["教师授权资料查询"]
    J --> P["FastAPI 构造已授权资料集合"]
    O --> P
    N --> Q["教师统计结果"]
    P --> R["Dify Classic Knowledge Base API 或本地检索"]
    R --> S["校验文档编号、版本和当前权限"]
    S --> T["结构化答复状态判断"]
    T --> U{"是否启用答案生成"}
    U -->|否| V["展示已审核依据"]
    U -->|是| W["答案 Workflow 或直连模型"]
    W --> X["校验引用序号和资料有效性"]
    X --> Y["PostgreSQL 保存历史"]
    V --> Y
    Q --> Y
    Y --> Z["返回前端"]
    H --> Y
~~~

## 4. 学生端场景识别与调度规则

学生问题先由平台现有规则处理。只有本地规则无法判断、且问题属于未识别议题时，才调用 Dify 意图 Workflow。

### 4.1 场景决策表

| 场景 | 示例 | 平台处理 | 是否调用 Dify 意图 Workflow |
|---|---|---|---|
| 缺少事项 | “要交什么？”“怎么办？” | 返回一个必要澄清问题 | 否 |
| 已选事项追问 | 在某份办事指引中继续问“还要盖章吗？” | 限定当前已选事项和授权资料 | 否 |
| 明确活动 | “学院活动怎么报名？”“讲座在哪里举行？” | 活动类别优先检索 | 否 |
| 明确政策 | “奖学金管理办法原文在哪里？” | 政策类别优先检索 | 否 |
| 办事与就业 | “实习证明怎么开？”“三方协议怎么办？” | 使用办事和就业相关知识检索 | 通常否 |
| 活动与政策混合 | “报告会的管理规定是什么？” | 使用全部当前有权资料进行通用检索 | 否 |
| 已知主题 | 实习证明、就业签约、学院活动、政策与办事 | 使用平台现有主题规则 | 否 |
| 未识别的校园议题 | “周五那场分享会在哪里？” | 调用 Dify 判断 activity / policy / knowledge | 是 |
| 个人业务状态 | “我的奖学金申请到哪一步了？” | 当前版本没有个人申请状态 API；没有已审核依据时说明无法查询并提供已核实渠道 | 不允许让 Dify 猜测个人状态 |
| 无依据或服务异常 | 找不到适用资料、知识服务不可用 | 返回无依据或服务暂不可用状态 | 不通过重复调用 Dify 掩盖异常 |

当前代码的具体判定条件以 campus_router.py 和 campus_store.py 为准。混合问题进入 knowledge 通用检索，保留完整的已授权候选资料集合。Dify 推断出的类别只用于调整检索结果顺序。

### 4.2 Dify 分类标签定义

Dify Workflow 只允许输出三个固定值。

| 固定输出 | 分类描述 | 典型问题 |
|---|---|---|
| activity | 问题明确询问校园活动、讲座、宣讲会、报告会的时间、地点、报名或参与条件 | “周五分享会在哪里？”“讲座怎么报名？” |
| policy | 问题明确要求学校或部门正式政策、规章制度、原文、具体条款或生效口径 | “奖学金办法原文是什么？”“学籍管理规定在哪里？” |
| knowledge | 办事流程、就业实习、校园服务、混合问题、语义不明确的问题以及其他未覆盖咨询 | “实习证明怎么开？”“报告会的管理规定是什么？” |

分类描述需要明确边界。活动安排归入 activity；正式政策条款归入 policy；办事、就业、混合和不确定问题归入 knowledge。不要增加 personal、teacher、insight 等标签到学生意图 Workflow。

### 4.3 多意图问题的处理

PR #12 采用“一次问题、一次分类、一次授权检索”的方式。

例如“报告会的管理规定是什么”同时涉及活动和政策。平台将其作为 mixed 问题，使用 knowledge 通用检索，保留当前账号有权查看的完整资料集合，再按需要组织答案。

当前不使用 Parameter Extractor 将一个学生问题拆成多个检索任务，也不使用 Iteration 对多个知识库并行发起检索。这样可以保持一次检索的权限范围、请求次数和延迟预算。将来若要支持真正的多任务拆解，需要单独设计任务级权限、证据合并、冲突处理和请求预算，不能直接扩展 PR #12 的三个标签。

## 5. PR #12 学生意图 Workflow 节点配置

### 5.1 画布结构

~~~mermaid
flowchart LR
    A["User Input<br/>question"] --> B["Question Classifier"]
    B --> C["Template<br/>activity"]
    B --> D["Template<br/>policy"]
    B --> E["Template<br/>knowledge"]
    C --> F["Variable Aggregator"]
    D --> F
    E --> F
    F --> G["Output<br/>intent"]
~~~

### 5.2 节点配置

| 顺序 | 节点 | 配置 |
|---|---|---|
| 1 | Start / User Input | 创建必填文本变量 question，最大长度覆盖平台 600 字输入上限 |
| 2 | Question Classifier | 输入变量选择 question；选择低延迟分类模型；建立 activity、policy、knowledge 三个互斥分类 |
| 3 | Template × 3 | 每条分类分支输出固定字符串 activity、policy 或 knowledge |
| 4 | Variable Aggregator | 合并三个互斥分支的同类型字符串输出 |
| 5 | Output | 输出变量名 intent，类型 string，来源为聚合结果 |

Dify 当前文档说明，Question Classifier 的分类标题输出为 class_label，分类描述输出为 class_name。平台不直接依赖这两个可变字段，通过三个 Template 节点映射成固定标签。

Variable Aggregator 只用于互斥分支合并。当前分类器每次只执行一条分支，符合该节点用途。Output 节点需要明确配置 intent；没有 Output 的执行分支不会向 API 调用方返回所需结果。

本 Workflow 不增加 Knowledge Retrieval、HTTP Request、Agent、Human Input、Parameter Extractor 或 Iteration 节点。它只完成分类。

### 5.3 API 输入与输出契约

平台调用已发布 Workflow：

~~~json
{
  "inputs": {
    "question": "周五那场分享会在哪里？"
  },
  "response_mode": "blocking",
  "user": "平台为当前账号和该应用生成的稳定随机匿名标识"
}
~~~

请求地址为配置的 Dify API 基础地址加 /workflows/run。Authorization Key 只保存在 FastAPI 服务端。

平台只检查以下响应：

~~~json
{
  "data": {
    "status": "succeeded",
    "outputs": {
      "intent": "activity"
    }
  }
}
~~~

必须同时满足：

- data.status 等于 succeeded。
- data.outputs.intent 是字符串。
- intent 去除首尾空白后严格属于 activity、policy、knowledge。
- 不接受额外说明、数组、空字符串或其他标签。

### 5.4 调用限制与故障降级

| 项目 | 固定要求 |
|---|---|
| 调用条件 | 本地预判为 knowledge，且现有主题分类结果为“其他议题” |
| 单次等待上限 | 1.5 秒 |
| 在途请求上限 | 每个应用进程最多 4 个 |
| 满载行为 | 不排队，直接使用 knowledge 通用检索 |
| 超时或网络错误 | 直接使用 knowledge 通用检索 |
| Dify 执行失败 | 直接使用 knowledge 通用检索 |
| 非法输出 | 直接使用 knowledge 通用检索 |
| 自动重试 | 不重试 |
| 检索次数 | 意图 Workflow 不增加第二次知识检索 |
| 分类结果作用 | 只调整已授权结果的排序，不改变候选集合 |

1.5 秒是平台等待分类结果的上限。客户端超时不代表 Dify 服务端任务一定已经停止，因此需要在 Dify Run History 中观察超时后的任务和资源消耗。

## 6. 知识检索和答案生成

### 6.1 知识检索由平台控制

知识检索使用独立的 Dify Classic Knowledge Base API。学生意图 Workflow 不连接知识库，也不直接执行检索。

执行顺序：

1. FastAPI 根据当前身份、院系、岗位、角色和有效期限构造 eligible 资料集合。
2. 配置 Dify 知识库时，平台提交问题和元数据过滤条件，执行混合检索。
3. 配置了重排模型时，使用 Dify 中已安装并获准的 Rerank 模型重新排序。
4. 平台核对 Dify 返回的文档编号和版本标记，剔除本地记录不存在或已失效的资料。
5. 生成答案前和返回前重新检查资料权限及版本。
6. 知识检索失败时返回服务暂不可用状态，不将失败伪装成没有依据。

知识库采用 High Quality 索引，启用关键词与向量混合检索，并配置重排模型。重排模型缺失时属于联调模式，不能作为混合检索与重排验收通过的依据。具体配置和索引同步规则见[知识库与模型问答](knowledge-model.md)。

### 6.2 答案生成 Workflow

答案生成是独立的 Workflow，输入仅包含：

- question：当前问题。
- evidence：JSON 字符串，包含已授权资料的引用序号、标题、适用范围和短文本片段。

输出固定为：

| 字段 | 类型 | 规则 |
|---|---|---|
| answer | string | 中文答复 |
| citations | array[number] | 从 1 开始的整数序号，只能引用输入 evidence 中的项目 |

LLM 节点只依据 evidence 组织答复，不连接其他知识库，不调用个人数据接口，不自行生成官方链接。FastAPI 校验引用序号范围，再从本地已授权资料记录生成引用信息。

当前项目允许使用直连模型或 Dify 答案 Workflow，二者不能同时配置。生成失败且已有经过重新校验的有效证据时，平台可以展示证据；检索失败时不展示过期或未经检索确认的内容。

## 7. 教师端调度

PR #12 保持教师工作台界面和现有查询路径不变。

| 教师问题 | 当前执行方式 | 后续 Dify 使用范围 |
|---|---|---|
| 查询教师工作资料 | FastAPI 按教师角色、院系和岗位筛选 | 可复用受证据约束的答案生成 Workflow |
| 查询本院政策和办事材料 | 平台授权资料检索 | 可复用知识库和答案生成能力 |
| 查询议题数量、趋势和统计口径 | campus_insights 在平台计算 | 仅可将匿名汇总结果交给研判文字 Workflow |
| 查询学生个人对话或身份 | 当前权限规则拒绝 | 不向 Dify 提供此类数据 |
| 查询其他院系数据 | 按院系权限拒绝 | Dify 不参与授权裁决 |

当前 campus_insights 的统计门槛为每个主题至少 10 个事件。小样本来源明细会合并或隐藏。Dify 后续只能解释平台已经计算好的统计结果，不能重新计算事件数量、推断未提供的数据或替教师作出学生个体判断。

## 8. 信息 Agent：资料辅助整理工作流

该工作流属于后续建设，不能改变现有资料审核和发布流程。

~~~mermaid
flowchart TD
    A["管理人员登记来源和资料"] --> B["FastAPI：解析文件、校验来源、建立待审核版本"]
    B --> C["检查数据是否获准提交模型"]
    C -->|未获准| D["只使用平台本地解析和人工整理"]
    C -->|获准| E["Dify 信息整理 Workflow"]
    E --> F["Parameter Extractor：提取候选元数据"]
    F --> G["Code：检查字段类型和允许值"]
    G --> H["Output：返回候选元数据和审核提示"]
    D --> I["平台审核"]
    H --> I
    I --> J{"审核通过"}
    J -->|否| K["保留待审核状态并记录原因"]
    J -->|是| L["FastAPI：同步知识库并等待索引完成"]
    L --> M["检索测试"]
    M --> N{"验收通过"}
    N -->|否| O["不切换正式版本"]
    N -->|是| P["平台发布新版本"]
~~~

建议输入字段：

- document_text：平台已解析的正文。
- source_metadata_json：来源类型、发布单位、原始链接等已有信息。
- document_key：平台资料编号，用于回写任务关联。

建议输出字段：

- suggested_category：候选资料类别。
- suggested_keywords：候选关键词数组。
- suggested_audience：候选适用对象。
- suggested_effective_on：候选生效日期。
- suggested_expires_on：候选失效日期。
- summary：资料摘要。
- review_flags：需要人工核对的事项数组。

以上字段均为候选值。缺失或无法从原文确认的日期、发布单位和适用范围应保持空值，并要求人工核对。模型不能自行补全学校名称、部门名称、政策效力或适用条件。

平台负责审核、版本登记、Dify 文档创建、索引状态轮询、混合检索与重排验收、发布切换和撤回。首期不使用 Dify Human Input 代替平台审核，避免形成两套审核记录。

## 9. 态势研判 Agent：匿名统计文字整理工作流

该工作流属于后续建设。统计计算和隐私处理继续由 FastAPI 完成。

~~~mermaid
flowchart TD
    A["平台定时任务或教师请求"] --> B["检查教师研判授权"]
    B --> C["campus_insights 计算统计窗口"]
    C --> D["应用小样本门槛和匿名化规则"]
    D --> E["生成最小化统计 JSON"]
    E --> F["Dify 研判 Workflow"]
    F --> G["LLM 整理趋势、变化和待核问题"]
    G --> H["Code：检查输出结构"]
    H --> I["Output：研判文字和指标引用"]
    I --> J["平台保存报告"]
    J --> K["教师按院系和研判权限查看"]
~~~

输入只允许包含平台计算后的汇总指标、统计周期、来源覆盖情况和统计口径。禁止传入学生账号、姓名、学号、原始提问、聊天记录、联系方式或可识别个人的明细。

Dify 输出可以包括：

- trend_summary：对已提供指标变化的文字说明。
- observations：需要教师进一步核实的现象。
- follow_up_questions：建议教师核实的问题。
- work_references：可供教师参考的工作方向。
- metric_refs：引用的输入指标编号。

Dify 不生成输入中没有的数字，不将相关性描述为因果关系，不自动给学生分类或作出评价。教师审核后，平台才保存和展示研判报告。

## 10. 身份标识、权限与历史隔离

### 10.1 Dify user

Dify API 要求调用方提供 user 字段。平台通过 dify_end_users 表，为每个账号和逻辑应用分配稳定随机 UUID。

| 要求 | 处理方式 |
|---|---|
| 同一账号、同一应用 | 始终使用同一匿名标识 |
| 不同账号 | 使用不同匿名标识 |
| 同一账号、不同 Dify 应用 | 使用不同匿名标识 |
| API Key 轮换 | 保持原匿名标识 |
| 学号、工号、姓名 | 不放入 Dify user 或 Workflow inputs |
| 登录权限 | 只由 FastAPI 认证和校验 |
| 历史会话 | 保存在 PostgreSQL，不使用 Dify 会话代替 |

Dify 的 user 字段不是鉴权凭据。即使匿名标识有效，FastAPI 仍必须独立检查当前登录会话和业务权限。

### 10.2 API Key 与输入范围

- Dify 应用 Key 和知识库 Key 只保存在服务端私有 .env。
- 前端不接触 Dify Key。
- 学生意图 Workflow 的 inputs 只包含 question。
- 答案 Workflow 的 inputs 只包含 question 和 evidence。
- 后续信息整理 Workflow 只接收获准提交的资料正文及必要来源元数据。
- 后续研判 Workflow 只接收匿名汇总数据。
- Dify 日志留存、访问范围和数据出域策略须经学校审批。

## 11. 失败处理与监控

| 故障位置 | 平台行为 | 监控记录 |
|---|---|---|
| 意图 Workflow 超时 | knowledge 通用检索 | 等待耗时、降级原因、Workflow Run ID |
| 意图 Workflow 返回非法标签 | knowledge 通用检索 | 非法输出类型，不记录原始敏感内容 |
| 意图服务满载 | 不排队，knowledge 通用检索 | 在途请求数量和饱和次数 |
| 知识库检索失败 | 返回服务暂不可用 | Dify 错误类别、请求耗时 |
| 索引未完成 | 保留旧版本继续服务 | 文档编号、批次、索引状态 |
| 新版本检索验收失败 | 不切换正式版本 | 失败用例和候选版本 |
| 答案生成失败 | 有效证据仍可展示 | 生成失败类别和引用校验状态 |
| 引用序号非法 | 拒绝该生成结果 | Workflow Run ID 和校验失败类型 |
| 权限或资料版本发生变化 | 隐藏失效答复和引用 | 资料版本与权限复核结果 |

Dify Run History 用于观察节点输入输出和耗时。正式问题接入前，必须确认实例日志保留期限、可查看人员和数据出域范围。测试阶段使用合成资料。

## 12. 验收测试矩阵

| 类别 | 测试场景 | 硬性通过条件 |
|---|---|---|
| 本地分流 | 明确活动、政策、办事、就业问题 | 已知问题不额外调用意图 Workflow |
| 混合问题 | 活动与政策同时出现 | 使用通用检索，不缩小授权候选集合 |
| 模糊分流 | 未识别议题 | 只返回三个固定标签之一 |
| 澄清 | 缺少事项名称 | 不调用 Dify，返回一个必要问题 |
| 已选事项追问 | 在办事指引中继续提问 | 只查当前已选事项 |
| 故障降级 | 超时、断网、满载、非法输出 | 按规定回到通用检索 |
| 请求契约 | Workflow API 输入和输出 | 输入字段和输出类型严格符合契约 |
| 检索权限 | 学生、教师、不同院系和岗位 | 越权资料返回数量为零 |
| 版本管理 | 新版发布、旧版撤回 | 旧版本不能继续作为依据 |
| 答案引用 | 有效引用、空引用、越界序号 | 只接受输入 evidence 中的有效整数序号 |
| 用户隔离 | 不同账号和不同应用 | Dify 匿名标识及平台历史互相隔离 |
| 信息整理 | 日期缺失、来源不明、范围冲突 | 模型只能给候选值，发布前必须人工审核 |
| 态势研判 | 小样本、来源变化、匿名汇总 | 不暴露个人数据，不生成输入以外的统计值 |

质量指标至少记录分类准确率、错误分流率、正确引用率、无依据问题的拒答情况、检索 P50/P95、意图 Workflow P50/P95、每题 Dify 调用次数和降级率。测试前冻结题集和判定标准，报告区分真实 Dify、真实模型与模拟接口结果。

权限泄漏、撤回资料继续引用、跨用户历史访问均为零容忍项。明确问题新增分类调用数必须为零。检索质量和延迟目标在真实测试实例、模型版本及题集确定后冻结，不能用模拟数据宣称生产效果。

## 13. 实施顺序与交付边界

| 阶段 | 工作内容 | 交付 |
|---|---|---|
| 当前 PR #12 | 完成学生意图 Workflow 画布配置说明、固定输入输出契约、场景矩阵和平台故障降级 | 本文、学生工作流手册、自动化契约测试 |
| 真实 Dify 联调 | 在目标实例确认版本、模型和节点配置，发布 Workflow，执行 API 与平台端对照测试 | 脱敏运行记录、节点截图、延迟和分类质量报告 |
| 答案生成验收 | 使用合成证据验证 answer/citations 结构和引用校验 | 答案 Workflow 验收报告 |
| 信息 Agent | 增加资料元数据辅助提取，保持平台人工审核和发布 | 独立设计、独立 PR、检索和发布测试 |
| 态势研判 Agent | 增加匿名统计文字整理，保持平台统计和权限控制 | 独立设计、独立 PR、隐私和质量测试 |

当前无法从 GitHub 远程开发环境访问用户本机 Dify 控制台。因此本次先提交可审查的节点级设计、变量契约和验收要求，不伪造 Dify DSL 导出文件。待本机实例版本、模型提供方和节点实际配置确认后，从 Dify 控制台导出真实 DSL，并将导出文件及运行记录提交到对应 PR。

## 14. Dify 官方文档

- [Start Node：User Input 与 Trigger](https://docs.dify.ai/en/self-host/use-dify/nodes/start)
- [Question Classifier](https://docs.dify.ai/en/self-host/use-dify/nodes/question-classifier)
- [Template](https://docs.dify.ai/en/self-host/use-dify/nodes/template)
- [Variable Aggregator](https://docs.dify.ai/en/self-host/use-dify/nodes/variable-aggregator)
- [Output](https://docs.dify.ai/en/self-host/use-dify/nodes/output)
- [Parameter Extractor](https://docs.dify.ai/en/self-host/use-dify/nodes/parameter-extractor)
- [Code](https://docs.dify.ai/en/self-host/use-dify/nodes/code)
- [Human Input](https://docs.dify.ai/en/self-host/use-dify/nodes/human-input)
- [Run Workflow API](https://docs.dify.ai/en/api-reference/workflow-runs/run-workflow)
- [End User Identity](https://docs.dify.ai/en/api-reference/guides/end-user-identity)
- [Classic Knowledge Base API](https://docs.dify.ai/en/api-reference/guides/knowledge)
- [知识库与模型问答](knowledge-model.md)
- [学生对话编排与验收](student-workflow.md)
- [账号、权限组与对话历史隔离](student-identity-history.md)
