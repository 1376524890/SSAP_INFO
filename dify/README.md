# 智汇学工 · Dify 调度中心交付物

所有应用在 Dify 1.20.0 实例上**真实创建、测试、发布**。DSL 由 `apps/build_graphs.py` 生成，可 diff、可重新导入。

## 目录

| 路径 | 内容 |
| --- | --- |
| `ARCHITECTURE.md` | 完整架构图、数据边界、应用与知识库清单 |
| `API.md` | FastAPI ↔ Dify 接入说明（配置、请求链路、接口契约、边界） |
| `apps/build_graphs.py` | 4 个应用的图定义（唯一真相源） |
| `apps/render_dsl.py` | 从 build_graphs 渲染 `app.yaml`（Dify DSL 0.7.0） |
| `apps/*.app.yaml` | 已发布应用的 DSL |
| `knowledge/README.md` | 知识库配置、元数据字段、语料映射、检索验收用例 |
| `knowledge/fixtures/*.md` | 11 份合成语料（全虚构，「演示｜」前缀） |
| `skills/*/SKILL.md` + `*.skill` | 7 个可复用 Skill（Anthropic Skills 规范，已导入 Dify） |
| `reports/dify-environment-capability.md` | Dify 1.20.0 功能清单与可用性（附 API/源码证据） |
| `reports/dynamic-test-report.md` | 动态测试报告（冻结题集、性能、迭代记录） |
| `reports/student-chatflow-run-log.md` | 学生 Chatflow 运行记录 |
| `reports/insights-workflow-run-log.md` | 态势研判 Workflow 运行记录 |
| `reports/agent-skills-ingest-report.md` | Agent / Skills / 资料入库验证报告 |
| `reports/open-issues.md` | 未解决问题清单（含所需操作） |

## 已发布应用

| 应用 | ID | 版本 |
| --- | --- | --- |
| 智汇学工-学生统一问答 | `7fd21722-0c59-4523-ae47-f45584edf9f4` | `2026-12-07 08:16:24` |
| 智汇学工-教师工作助手 | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` | `2026-12-07 08:28:42` |
| 智汇学工-定期态势研判 | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` | `2026-12-07 08:32:46` |
| 智汇学工-资料入库审核 | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` | `2026-12-07 08:35` |
| 智汇学工-校园信息 Agent | `01a24fc3-7fb5-7179-b8bc-92bb3e175fd0` | v3，受控内部（API/Site 关闭） |

## 重新生成 DSL

```bash
python3 dify/apps/render_dsl.py            # 全部
python3 dify/apps/render_dsl.py student-qa # 单个
```

依赖：`pyyaml`。导入 Dify：Studio → 导入 DSL → 选择 `.app.yaml`，或 `POST /console/api/apps/imports`。

## 本地 AI 路径已删除

`campus_router.py`、`campus_ai.py` 及其测试已移除。FastAPI 不再做分类、检索、生成；无 `DIFY_CHAT_*` 配置时问答返回 unavailable（CI 环境即如此）。

## 剩余阻碍

见 `reports/open-issues.md`。隐私保护按决定在开发结束后统一评估。

1. **Service API Key 需在 Studio 手动创建** → FastAPI 接入才能联调
2. **触发器执行依赖 Celery worker** → webhook 返回 200 但无 run 记录
3. Human Input 邮件投递需 SMTP
