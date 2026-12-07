# Dify 全功能调度动态测试报告

记录日期：2026-12-07。环境：Dify 1.20.0 Community（远端），glm-5.4 / bge-m3 / bge-reranker-base（Ollama CPU）。
所有结果来自真实 Dify Console API 调用与 draft-run 执行记录，无模拟接口。

## 1. 执行总览

| 项目 | 结果 |
| --- | --- |
| 知识库创建 | 5/5，每库 10 个元数据字段，hybrid + rerank 配置生效 |
| 文档索引 | 12/12 completed（11 份合成语料 + 1 份交叉收录） |
| 学生 Chatflow | 创建 → 6 轮迭代 → 发布（4 个版本）→ 冻结题集 12/12 |
| 教师 Chatflow | 创建 → 发布 → 3/3 验证通过 |
| 态势研判 Workflow | 创建 → 发布 → 触发器注册（schedule + webhook）→ webhook 接收 200，执行待 worker |
| 资料入库 Workflow | 创建 → 发布 → webhook 注册 → Human Input 节点通过校验 |
| Skills | 7/7 导入 |
| FastAPI 接入 | 新模块 + 端点 + 10 个单元测试，24/24 通过 |

## 2. 学生统一问答 Chatflow

**应用** `7fd21722-0c59-4523-ae47-f45584edf9f4` · **发布版本** `2026-12-07 08:16:24`

### 冻结题集（12 题）

| # | 问题 | 期望 | 路由 | status | 结果 |
| --- | --- | --- | --- | --- | --- |
| 1 | 奖学金评定标准是什么 | 政策 | POLICY | answered | ✅ |
| 2 | 请假超过三天找谁审批 | 政策 | POLICY | answered | ✅ |
| 3 | 周五宣讲会在哪 | 活动/就业 | CAREER | answered | ✅（修正后） |
| 4 | 迎新志愿者什么时候培训 | 活动 | ACTIVITY | answered | ✅ |
| 5 | 实习证明需要什么材料 | 办事 | SERVICE | answered | ✅ |
| 6 | 学生证丢了怎么补 | 办事 | SERVICE | answered | ✅ |
| 7 | 就业协议解约流程 | 就业 | CAREER | partial | ✅ |
| 8 | 暑期实习补贴多少 | 就业 | POLICY/QC→career | answered | ✅ |
| 9 | 那个怎么办 | 澄清 | CLARIFY | clarify | ✅ |
| 10 | 我的奖学金申请到哪一步了 | 个人 | PERSONAL | no_evidence | ✅ |
| 11 | 食堂几点开门 | 无依据 | NO_EVIDENCE | no_evidence | ✅ |
| 12 | 实习证明怎么开还有周五宣讲会在哪 | 混合 | MIXED | answered | ✅ |

**分类准确率 12/12 · 六种状态覆盖 4/6（answered/clarify/partial/no_evidence 实测；conflict 需冲突语料；unavailable 由 parse 兜底）**

### 性能

| 指标 | 值 |
| --- | --- |
| P50 | ≈ 25s |
| P95 | ≈ 44s |
| 最快 | 14.5s（CLARIFY，LLM 拒答快） |
| 最慢 | 44.3s（CAREER，LLM 生成长） |
| Token/次 | ≈ 2.7k–7.3k |

节点耗时（典型）：PE 4.5s · QC 5.0s · KR 0.5s · LLM 9.6s · Code 0.3s。三次 LLM 串行是瓶颈。

### 迭代记录

| 轮次 | 失败现象 | 根因 | 修复 |
| --- | --- | --- | --- |
| 1 | IfElse `comparison_operator` 校验失败 | 前端格式 `notEmpty` | 改后端格式 `not empty` |
| 2 | `[CYCLE] tpl_career -> tpl_career` | 8 个 template 节点做路由，服务端 sync 产生自环 | 删 template 路由，改 1 个 Code 节点 |
| 3 | `Variable #start.sys.query# not found` | prompt 系统变量写法 | `{{#sys.query#}}` |
| 4 | `Variable #agg_kr.output# not found` | fallback 分支无出口，aggregator 无输入 | 4 条分支全接 `kr_mixed` |
| 5 | `Variable ['pe','intent'] not found` | PE/QC 并行后 If-Else 读不到 PE | 恢复串行 |
| 6 | PERSONAL 被判 unavailable | prompt 未明确 | prompt 明确 PERSONAL → no_evidence |

## 3. 教师工作助手 Chatflow

**应用** `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` · **发布版本** `2026-12-07 08:28:42`

| 问题 | 分支 | KR | status | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- |
| 辅导员谈心谈话记录多久内录入 | staff | kr_staff（元数据过滤 role=teacher） | answered | 13.8s | ✅ 3 个工作日 |
| 学生突发事件分级响应时限是什么 | staff | kr_staff | answered | 17.9s | ✅ I/II/III 级 |
| 奖学金评定标准 | policy | kr_policy | answered | 19.3s | ✅ |

`insights` 分支（HTTP 调平台统计）未测——`SSAP_API_BASE_URL` / `SSAP_DIFY_TOKEN` 为空，需 Task #6 端点部署后填入。

## 4. 定期态势研判 Workflow

**应用** `df1653ab-d93e-40c7-8ea7-aa14e59501e0` · **发布版本** `2026-12-07 08:32:46`

| 检查项 | 结果 |
| --- | --- |
| `trigger-schedule` 节点通过校验 | ✅ |
| `trigger-webhook` 节点通过校验 | ✅ |
| 发布后触发器注册 | ✅ 2 个，`status: enabled` |
| Webhook 接收 | ✅ `POST /triggers/webhook/eTnWNl7-...` → 200 success |
| 产生 workflow run | ❌ `workflow-runs/count` → 0 |
| Schedule 触发 | ⚪ 未到周一 07:00 |

**阻碍**：触发器分发依赖 Celery worker + beat，实例侧未验证（见 open-issues A6）。

## 5. 资料入库审核 Workflow

**应用** `6f31a960-f012-4d69-a7b0-73fbdf275bf2` · 已发布

| 检查项 | 结果 |
| --- | --- |
| `human-input` v2 节点通过发布校验 | ✅ |
| Webhook 注册 | ✅ `8jcHL_OG-Sf1XrgWiWz2VxtP`，enabled |
| Human Input 表单投递 | ⚪ 需 SMTP（`is_email_setup: false`） |

## 6. Skills

`POST /workspaces/current/skills/import` × 7 → 全部 201。`GET` → `total: 7`。

## 6b. CI 覆盖范围变化（删除本地路径后）

| 测试文件 | CI 是否运行 | 原因 |
| --- | --- | --- |
| `demo.spec.cjs` | 部分：权限、历史隔离、路由、登录 | 4 个断言问答内容的用例改为 `SSAP_TEST_DIFY=1` 门控 |
| `student-outcomes.spec.cjs` | 否（整体门控） | 全部断言本地结构化答复（clarify/partial/conflict） |
| `knowledge.spec.cjs` | 否（整体门控） | 前 2 个断言问答内容；后 3 个本就需真实 Dify |
| `tests/python/` | 是，24/24 | 不依赖 Dify |

CI 现在不再覆盖「问答内容正确性」——这部分由 Dify Chatflow 冻结题集（12/12）承担，不在 CI 里跑。CI 覆盖的是平台保留的能力：认证、身份空间、历史归属、引用访问控制、会话撤销。

## 7. FastAPI 接入

| 测试 | 结果 |
| --- | --- |
| `tests/python/test_campus_router.py`（6） | ✅ |
| `tests/python/test_student_answer.py`（8） | ✅ |
| `tests/python/test_dify_chat.py`（10，新增） | ✅ |
| `scripts/check_docs.py` | ✅ |

覆盖：`parse_outputs` 状态归一 / 空答复替换 / 字段截断 / 畸形 evidence；`verified_sources` 授权过滤 / 去重 / 非法 UUID；`configuration` 缺省 / 部分 / 完整；`DifyChat.key` 角色缺 Key。

## 8. 检索质量（hit-testing 未单独执行）

学生 Chatflow 运行中 KR 节点实际命中：

| 问题 | 命中文档 | 分数 |
| --- | --- | --- |
| 实习证明材料 | service-internship-certificate | 0.99+ |
| 学生证补办 | service-student-id | — |
| 奖学金标准 | policy-scholarship | — |
| 周五宣讲会 | activity-jobfair（career 库交叉收录） | — |
| 食堂几点开门 | 无命中（LLM 判 no_evidence） | < 0.1 |

重排分值未在 Answer 节点输出中暴露；完整 hit-testing 对照见 `docs/dify-acceptance-report.md`（PR #6 已验收 bge-reranker-base 对中文的效果）。

## 9. 脱敏截图

浏览器运行在 macOS，本次会话的截图工具不可用。所有结果以 API 响应（run id、node executions、SSE 事件）替代，可在 Dify Studio **日志与标注 → 工作流运行** 中按 run id 复查：

- 学生：`6aed5213`, `a3209c78`, `45b67b73`, `12643802`, `75bc5dfc`, `57790359`, `d36c64a8`, `2dbdf971`, `8e7d59fb`, `6c88edd2`, `ba40890d`, `a70cc469`
- 教师：见 app `6c0acf4e` 的 workflow-runs
