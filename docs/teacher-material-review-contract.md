# 教师端资料审核联调

入口为教师工作台 → 工作资料库 → 待审核（`/staff/materials?view=review`）。页面使用智慧学工会话。Dify 工作流整理资料并提交工单，教师在平台提交审核决定。

## 平台接口

三个接口均走现有平台会话，返回 JSON 和 `Cache-Control: no-store`。仅允许具有资料审核授权且符合工单所辖院系、岗位或校级范围的教师。研判权限 `profile.insights` 不等于审核权限。

| 方法 | 路径 | 约定 |
|---|---|---|
| GET | `/api/staff/material-reviews?status=pending&limit=30&cursor=...` | 状态可为 pending / approved / needs_edit / rejected / all。返回 `{"items":[...],"next_cursor":null}`；仅列表字段，按提交时间和 ID 稳定排序，首请求无 cursor。 |
| GET | `/api/staff/material-reviews/{id}` | 返回详情。后端按当前会话计算 `can_decide`。 |
| POST | `/api/staff/material-reviews/{id}/decision` | JSON：`{"expected_revision":3,"decision":"needs_edit","reviewer_note":"请核对生效日期"}`。成功返回更新后的完整详情（状态和 revision 已变更）。退回或拒绝必须填写理由，最多 2000 字符。 |

精确类型见 `web/materialReview.ts`。列表返回 `id,title,category,source_name,submitted_at,status,relevance,extraction_ok,auto_approved`，待审核的工单另有 `suggestion`（`action` 为 approve / reject / review，`reason` 为依据），时间戳使用带时区的 ISO 8601。详情在此基础上返回 `revision,department,audience,effective_on,expires_on,source_url,summary,document_text,version_note,quality_flags,reviewer_note,can_decide,publication_status`；可空字段按类型返回 null，集合无数据返回 []。来源链接使用 http(s)，不传带凭据或 Dify 表单 token 的 URL。

401 会话过期；403 不具备权限；404 工单不可见或不存在；409 版本过期或已被处理；422 审核输入无效。会话、权限、记录归属、审批状态和修订号在同一事务锁内核对，校验同源请求并防止重复审核。不要采信浏览器提交的资料正文、院系、来源、Agent 结论或审阅人标识。

## 部署、授权与提单

1. 在隔离环境配置 `DIFY_DEPLOY_CONFIG`，执行 `./start.sh`。部署脚本发布信息 Agent 和资料整理 Workflow，在私有部署状态文件保存工作流 API Key。Dify 回调使用独立的 `SSAP_INGEST_TOKEN`，平台端读取 `DIFY_INGEST_TOKENS`。格式为 `token:院系`；`token:*` 允许工作区处理已登记的全校来源。
2. 使用平台运维命令为教师授权。指定 `--department` 限制院系，再指定 `--position` 可限制岗位。省略两项表示全校审核。权限变更记录执行人的审计标识。

   ```bash
   docker compose exec -T app python campus_operations.py --operator QA grant-material-review teacher01 --department 信息学院
   ```

3. 使用既有 `register-source` 命令登记合成资料的来源。准备一个 JSON 文件，填写 `source_id`、`document`、`version`、`source_url`、`document_text`。合成资料填写 `"is_synthetic": true`；活动还须提交 `activity_at`、`location`，可填写 `activity_end_at`。如资料仅允许指定岗位查阅，填写 `position`。原文路径须位于登记的来源域名下。资料正文由采集方提供并保留在工单中。
4. 执行 `.venv/bin/python scripts/submit_material_review.py --config "$DIFY_DEPLOY_CONFIG" "$INTAKE_JSON"`。命令调用部署后的 Dify Workflow，成功时输出工单编号、创建标记和运行 ID。工作流查询已登记来源和已发布版本，调用信息 Agent 整理，校验结果，再通过 `POST /api/dify/ingest/tickets` 建立工单。旧 `POST /api/dify/ingest/review` 返回 410，历史记录留存。
5. 同一资料和版本以原文和登记信息验证重复提交。相同投递返回已有编号；原文、来源或其他受控输入发生变化时返回冲突。退回后使用同一资料编号和新的版本编号再提交。

## 审核与索引验证

教师在平台同意、退回或拒绝。通过后在同一个数据库事务登记决定、审计记录及待发布的资料版本。索引服务从该记录接手，在匹配的知识库中同步并验证检索，再把版本切换为已发布。经教师工单审批的官方入口进入办事指引知识库。新版本完成前，原有效版本继续可用。未配置匹配的知识库或索引出错时，详情显示索引同步失败；修复配置或服务后，平台恢复同步。教师可以在工单详情刷新发布状态。退回或拒绝保留意见，不写入待发布资料表。

目录采集读到的网页不在这里等人：平台按一个判定处理（`suggestion`），队列标签显示的就是它——值得收录的按同一条审核流程自动通过（工单标为「自动通过，未经人工审核」），与学生和教师的工作都无关、已过期、与已入库资料重复的自动拒绝，修订版本和整理后仍无法判断的留在待审核并写明原因。教师手动提交的资料一律进入待审核。每次批量自动通过之前记录知识库回滚点，可整体撤回。判定、可见范围与命令见[教师端目录采集与任务队列](web-collection-tasks.md)。

`tests/teacher-review-live.spec.cjs` 通过真实平台接口和 PostgreSQL 创建测试工单，经 Chromium 操作退回和同意，并验证缺少索引配置时不能发布。真实 Dify 验收需使用独立工作区，验证连续两次部署、真实 Agent 提单、同意后发布、拒绝和退回不检索、两位教师同时审核、跨院系工单权限、索引中断后恢复，以及学生问答引用和原文访问。使用独有关键词、有效的测试来源 URL 和能打开的合成原文；记录工单 ID、Dify 运行 ID、版本 ID 与索引状态。

## 看板数据

现用 `GET /api/staff/insights`，不新增统计接口。同期图取本期已展示事件数，且仅在后端提供 `change` 时用 `count - change` 显示可比的上周同期；空值不是 0。「展示占比」分母是当前窗口纳入展示的事件总数，不是人数、不含隐藏小样本。跨周折线留在「周报与趋势」，不连缺失点。

## 历史前端用例

前端构建或预览启动后，设置 `SSAP_UI_URL` 为本地 URL，从仓库根运行：
`npx playwright test tests/teacher-review-ui.spec.cjs --workers=1`。
使用仓库配置的 Chrome，或通过 `SSAP_TEST_CHROMIUM` 指向本机 Chromium。
该套用例在浏览器层模拟会话、统计和审核接口，不代表真实鉴权、数据库、Dify 或索引联调结果。
