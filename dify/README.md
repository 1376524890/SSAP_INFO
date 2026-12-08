# 智汇学工 · Dify 调度中心交付物

所有应用在 Dify 1.20.0 实例上**真实创建、测试、发布**。DSL 由 `apps/build_graphs.py` 生成，可 diff、可重新导入。

## 目录

| 路径 | 内容 |
| --- | --- |
| `ARCHITECTURE.md` | 完整架构图、数据边界、应用与知识库清单 |
| `API.md` | FastAPI ↔ Dify 接入说明（配置、请求链路、接口契约、边界） |
| `apps/build_graphs.py` | 5 个应用的图定义 + Agent Soul 构建器（唯一真相源） |
| `apps/render_dsl.py` | 从 build_graphs 渲染 `app.yaml`（Dify DSL 0.7.0） |
| `apps/*.app.yaml` | 已发布应用的 DSL；`student-complex-agent.app.yaml` 是 Dify **真实导出**（sha256 与 manifest 一致） |
| `apps/agent-binding.json` | 学生 Chatflow 的 Agent 节点 roster 绑定（渲染 DSL 时注入） |
| `apps/student-complex-agent.md` | Agent 的 Skills / 工具对应关系与导入步骤 |
| `knowledge/README.md` | 知识库配置、元数据字段、语料映射、检索验收用例 |
| `knowledge/fixtures/*.md` | 12 份合成语料（全虚构，「演示｜」前缀；含 1 份口径冲突样本） |
| `skills/*/SKILL.md` + `*.skill` | 7 个可复用 Skill（Anthropic Skills 规范，已导入 Dify） |
| `skills/exported/*/SKILL.md` | Dify 导入时规范化后的版本（与 Agent 导出包一致） |
| `reports/dify-environment-capability.md` | Dify 1.20.0 功能清单与可用性（附 API/源码证据） |
| `reports/dynamic-test-report.md` | 动态测试报告（冻结题集、性能、迭代记录） |
| `reports/student-chatflow-run-log.md` | 学生 Chatflow 运行记录（12 冻结题 + 10 新题，性能对比） |
| `reports/service-api-contract.md` | Chatflow Service API 真实响应结构与 FastAPI 解析契约 |
| `reports/insights-workflow-run-log.md` | 态势研判 Workflow 运行记录 |
| `reports/agent-skills-ingest-report.md` | Agent / Skills / 资料入库验证报告 |
| `reports/open-issues.md` | 未解决问题清单（含所需操作） |
| `reports/llm-switch-deepseek.md` | LLM 切换记录（glm-5.4 → deepseek-flash，2026-12-08）：配置、实测、线上验证、未复测项 |

实例的 LLM 自 2026-12-08 起只有 `deepseek-flash`（关闭推理），`glm-5.4` 已移除。下表版本号为切换后的现行版本，时间戳为 UTC。

## 已发布应用

| 应用 | ID | 版本 |
| --- | --- | --- |
| 智汇学工-学生统一问答 | `7fd21722-0c59-4523-ae47-f45584edf9f4` | `62e3b3af` / `2026-12-08 03:39:01`（切换前 `4b8fa250` / `2026-12-07 11:45:30`） |
| 智汇学工-学生资料检索工具 | `cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a` | 已发布并发布为 Workflow Tool `student_material_retrieval`（不含模型，未改） |
| 智汇学工-学生复杂问题 Agent | `01a2500b-add2-7320-9bfe-58d35dd69973` | 快照 `01a253be`（v5；切换前 `01a25025`），API/Site 关闭，仅由学生 Chatflow 调用 |
| 智汇学工-教师工作助手 | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` | `bc7d430f` / `2026-12-08 03:39:02` |
| 智汇学工-定期态势研判 | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` | `68315d2f` / `2026-12-08 03:39:01` |
| 智汇学工-资料入库审核 | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` | `7a3f568b` / `2026-12-08 03:39:02` |
| 智汇学工-校园信息 Agent | `01a24fc3-7fb5-7179-b8bc-92bb3e175fd0` | v5（快照 `01a253be`），受控内部（API/Site 关闭） |

## 重新生成 DSL

```bash
python3 dify/apps/render_dsl.py            # 全部
python3 dify/apps/render_dsl.py student-qa # 单个（自动注入 agent-binding.json）
```

依赖：`pyyaml`。导入 Dify：Studio → 导入 DSL → 选择 `.app.yaml`，或 `POST /console/api/apps/imports`。

## 本地 AI 路径已删除

`campus_router.py`、`campus_ai.py` 及其测试已移除。FastAPI 不再做分类、检索、生成；无 `DIFY_CHAT_*` 配置时问答返回 unavailable（CI 环境即如此）。

## 剩余阻碍

见 `reports/open-issues.md`。隐私保护按决定在开发结束后统一评估。

1. **LLM 已是 `deepseek-flash`（2026-12-08）** → 原「`glm-5.4` 无原生 function calling，mixed 分支只能 `unavailable`」已消除，混合问题实测返回 `partial` 并带引用；但 mixed 分支的 `answer` 是嵌套 JSON 字符串（`open-issues.md` N7），且 `glm-5.4` 时期的测试记录尚未用新模型复测，见 `reports/llm-switch-deepseek.md`
2. **`NEXT_PUBLIC_ENABLE_AGENT_V2_IN_CHATFLOW` 未确认** → 只影响 Studio 画布显示，不影响 API 与运行
3. **触发器执行依赖 Celery worker** → webhook 返回 200 但无 run 记录
4. Human Input 邮件投递需 SMTP
