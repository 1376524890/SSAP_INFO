# 智绘学工运行手册

## 身份和入口

运行项目根目录的启动脚本后访问登录页。内置学生和教师体验账号来自 `.env` 对应的初始密码。当前教师体验账号的院系为信息学院、岗位为辅导员，拥有本院研判权限。新建账号由管理员以实际校内身份授予院系和岗位：

```sh
docker compose exec app python identity.py create actual-login teacher
docker compose exec -T app python -m campus.operations --operator actual-operator grant actual-login 信息学院 --position 辅导员 --insights
```

授予学生院系时使用学生账号并省略岗位和研判参数。变更授权后账号需要重新登录。账号暂停、密码修改和角色调整仍由 `identity.py` 管理。部署账号应填写审计所用的实际操作人标识。用户自己设置的新密码须为 8 至 256 个字符，并包含字母、数字和特殊字符。

## 来源、资料和更新

以下命令以管理员取得的实际业务 JSON 文件作为输入。导入后执行 `review` 检查版本、原文和适用范围，归口审核通过后执行 `publish`。相同资料编号和版本内容重复导入时复用原记录，修改资料需登记新的版本。

```sh
docker compose exec -T app python -m campus.operations --operator actual-operator register-source < source.json
docker compose exec -T app python -m campus.operations --operator actual-operator stage < material.json
docker compose exec -T app python -m campus.operations --operator actual-operator review document-key
docker compose exec -T app python -m campus.operations --operator actual-operator publish document-key version
docker compose exec -T app python -m campus.operations --operator actual-operator withdraw document-key
```

|文件|字段和要求|
|---|---|
|来源登记| `key`、`name`、`kind`、`owner`、`homepage`、`department`、`cadence`。来源编号由小写字母、数字、连字符或下划线组成。类型为学校政策、部门新闻、官方数据、人工补充、校园墙、匿名反馈或匿名问卷。院系为空仅用于已授权的跨院系来源。|
|资料入库| `document`、`source`、`version`、`title`、`category`、`keywords`、`publisher`、`audience`、`department`、`audience_roles`、`original_url`、`body`、`effective_on`。可选 `position`、`official_url`、`expires_on`。活动须有带时区的 `activity_at`、`location`，并可填写 `activity_end_at`。工作资料限教师角色。链接使用原始 HTTP 或 HTTPS 地址。|
|匿名事件导入| `department`、`source` 和 `events`。每条事件提供来源内稳定 UUID `external_id`、`topic`、`day`，可选 `unanswered`。主题为实习证明、就业签约、学院活动、政策与办事或其他议题。仅接受获准匿名来源或按事件口径授权的官方数据。|

可见学院（`department`）只有**学生信息**需要：学生名册、成绩等归学院，其余资料留空即为全校可检索，与它登记在哪个学院的来源下无关。

停用整个来源使用 `disable-source`。恢复之前已审核且仍有效的替代版本时，审核人员复核有效期限和适用范围后以已有版本号重新执行 `publish`。测试仅导入项目公开说明，应用启动时不填入假设的校方制度、活动或统计值。

## 匿名研判和周报

在部署主机配置获批的导入或校验任务。按学校批准的报表周期调度周报导出，并在校内受控目录保存输出。工作台会按当前数据重新计算。

```sh
docker compose exec -T app python -m campus.operations --operator actual-operator import-events < anonymous-events.json
docker compose exec -T app python -m campus.operations --operator actual-operator weekly 信息学院
```

校园墙仅在校方及平台方批准后登记。导入文件使用获准来源的主题事件编号、标准日期及主题，移除账号、联系方式、原帖、咨询原文和其他可识别字段。不同渠道独立去重，事件总数仅用于解释使用和咨询情况。

自动采集见[云上校友圈榜单采集服务](../campuswall/README.md)：它在微信小程序里读取校友圈的今日、本周两个榜单，按采集契约在每次运行后逐榜单向平台上报。采集服务独立于 Docker 平台运行，不在启动脚本里启动；需要人工处理时通过 noVNC 进入微信窗口。

## Dify 和校内服务

Dify 知识库、重排模型和索引状态的配置见[知识库与模型问答](knowledge-model.md)。

问答由 Dify Chatflow 承担。设置 `DIFY_CHAT_BASE_URL`（以 `/v1` 结尾）、`DIFY_STUDENT_CHAT_KEY` 和 `DIFY_TEACHER_CHAT_KEY`（在 Dify Studio 为两个 Chatflow 应用分别创建），写入宿主机私有 `.env`。学生与教师使用独立应用，Dify `user` 为按账号与应用隔离的随机 UUID。服务端解析 Chatflow 输出的 `status` / `evidence`，对每个引用的 `version_id` 按当前授权复核；Dify 声称已答但引用全部无权时降为无依据。本地不再有分流或生成路径。接入步骤与环境变量见 `dify/API.md`。

校内工作流需设置为只处理提交的证据，不连接混合权限的未过滤资料库。模型日志与留存需经校方批准。接入 Dify 后须用校内真实 Workflow 进行验收，包含问答质量、多岗位授权、版本更新、撤回和模型不可用。部署仍需确认学校统一认证、真实官方门户、来源、权限及统计数据。

### 单轮问答的调用上限

Dify 1.20.0 的 Agent 节点默认可运行 500 次模型请求或一小时。智能体反复重复同一个被拒绝的工具调用时，平台在每轮问答内统计它收到的工具回调（带本轮 `request_context_id` 的 `/api/dify/` 请求，无论接受还是拒绝），满足任一条件即通过 Dify 的停止接口结束本轮运行，答复为「服务暂不可用」并说明原因：

|条件|默认值|`.env` 变量|
|---|---|---|
|同一个被拒绝的调用连续出现|3 次|固定|
|连续被拒绝的回调|12 次|`SSAP_CHAT_MAX_REJECTED`|
|回调总数（一次检索算两次）|40 次|`SSAP_CHAT_MAX_CALLBACKS`|
|本轮用时|180 秒|`SSAP_CHAT_MAX_SECONDS`|

平台因为读超时等原因放弃本轮时，同样停止仍在运行的 Dify 任务。阈值按 2026-12-17 之前 414 轮真实问答确定：正常轮次最多 10 次工具调用、9.2 万 token、113 秒；当天两次死循环分别为 202 次和 446 次调用、561 万和 1896 万 token。改了 `.env` 里的变量后需要重建 app 容器。每轮被停止的记录在 `campus_audit` 的 `dify_turn` 行（`budget` 字段：规则、回调数、被拒数、是否已停止），不含问题文本。
