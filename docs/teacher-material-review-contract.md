# 教师端资料审核联调

入口：教师工作台 → 工作资料库 → 待审核（`/staff/materials?view=review`）。本次交付 Vue 页面和 API 客户端，后端路由**尚未实现**，不改变 PR #12 现有的 Dify DSL、鉴权、部署或数据库。未接入时页面会说明，不注入演示工单、不模拟提交成功。页面不保存 Dify 凭据、不链接 Studio。

## 平台接口

三个接口均走现有平台会话，返回 JSON 和 `Cache-Control: no-store`。仅允许具有资料审核授权且符合工单所辖院系、岗位或校级范围的教师。研判权限 `profile.insights` 不等于审核权限。

| 方法 | 路径 | 约定 |
|---|---|---|
| GET | `/api/staff/material-reviews?status=pending&limit=30&cursor=...` | 状态可为 pending / approved / needs_edit / rejected / all。返回 `{"items":[...],"next_cursor":null}`；仅列表字段，按提交时间和 ID 稳定排序，首请求无 cursor。 |
| GET | `/api/staff/material-reviews/{id}` | 返回详情。后端按当前会话计算 `can_decide`。 |
| POST | `/api/staff/material-reviews/{id}/decision` | JSON：`{"expected_revision":3,"decision":"needs_edit","reviewer_note":"请核对生效日期"}`。成功返回更新后的完整详情（状态和 revision 已变更）。退回或拒绝必须填写理由，最多 2000 字符。 |

精确类型见 `web/materialReview.ts`。列表返回 `id,title,category,source_name,submitted_at,status`，时间戳使用带时区的 ISO 8601。详情在此基础上返回 `revision,department,audience,effective_on,expires_on,source_url,summary,document_text,version_note,quality_flags,reviewer_note,can_decide,publication_status`；可空字段按类型返回 null，集合无数据返回 []。来源链接使用 http(s)，不传带凭据或 Dify 表单 token 的 URL。

401 会话过期；403 不具备权限；404 工单不可见或不存在；409 版本过期或已被处理；422 审核输入无效。会话、权限、记录归属、审批状态和修订号在同一事务锁内核对，校验同源请求并防止重复审核。不要采信浏览器提交的资料正文、院系、来源、Agent 结论或审阅人标识。

## 后端本地 Agent：接入顺序

1. 从本前端分支继续开发。复用 PR #12 的资料准备、来源去重及审计能力；将原来 Dify Human Input 暂停之前的输出改为 Dify 调用平台内部工单创建接口。按稳定资料版本/运行标识幂等创建，保留来源、校验结果、版本差异和运行 ID。平台验证服务身份与资料来源。Dify 完成整理即结束，不等待 Studio 人工输入；凭据与跟踪数据不下发浏览器。
2. 实现列表、详情和决策。授权教师在平台提交，同意后原子登记审批记录并进入既有发布流程；退回或拒绝保留意见且不发布。待审批或被拒版本不可检索。不要让浏览器直接调用现有 `POST /api/dify/ingest/review`：它不是工单状态机，也不提供详情/并发控制。
3. 将审核状态与发布/索引状态分开：`not_published`、`indexing`、`published`、`index_failed`。只有正式发布且同步成功才返回 published；失败可由平台后台重试，不重复创建版本。若学校要求审批与发布分权，由另有权限的老师在 WebUI 发布，补平台入口；不要把待发布任务留给 Studio。生产启用这条替代链路后，旧 Human Input 不再是用户操作步骤。
4. 用一份标记为合成的资料做验收：Agent 提单 → 教师 WebUI 看到待审 → 退回/拒绝不会进入检索；用新版本再提并审批 → 核对发布及索引状态 → 学生问答确认只能引用有权查看的已发布版本并可打开原文。再测跨院系读写 403/404、双人审批 409、索引错误和重复投递。全程不用 Studio 完成业务操作；Studio 可选看 Trace。若基线 CI 仍报 `No module named 'yaml'`，补测试容器依赖，不跳过原回归。

## 看板数据

现用 `GET /api/staff/insights`，不新增统计接口。同期图取本期已展示事件数，且仅在后端提供 `change` 时用 `count - change` 显示可比的上周同期；空值不是 0。「展示占比」分母是当前窗口纳入展示的事件总数，不是人数、不含隐藏小样本。跨周折线留在「周报与趋势」，不连缺失点。

## 仅前端回归

前端构建或预览启动后，设置 `SSAP_UI_URL` 为本地 URL，从仓库根运行：
`npx playwright test tests/teacher-review-ui.spec.cjs --workers=1`。
使用仓库配置的 Chrome，或通过 `SSAP_TEST_CHROMIUM` 指向本机 Chromium。
该套用例在浏览器层模拟会话、统计和审核接口，不代表真实鉴权、数据库、Dify 或索引联调结果。
