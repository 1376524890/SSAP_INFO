# 资料版本治理验收

## Dify 1.20.0

Roster Agent 使用后端的 Pydantic AI 请求上限。Dify 1.20.0 的
`dify-agent/src/dify_agent/runtime/runner.py` 将上限设为 500，工作流节点没有对应字段。
`dify/deploy/agent-runtime` 为这个版本提供 API 和 Agent 后端的构建配置。配置启用后，信息 Agent 每次运行最多
12 轮，后端运行期限 95 秒，平台工作流请求期限 110 秒，资料入库工作流期限 120 秒。平台超时会尝试停止本次
Dify 任务，并生成待人工补充的工单。

在 Dify 的 Compose 目录中，将 `SSAP_DIFY_RUNTIME_DIR` 设置为本仓库
`dify/deploy/agent-runtime` 的绝对路径，沿用已有的 Compose 项目名及环境配置：

```bash
docker compose -f docker-compose.yaml -f "$SSAP_DIFY_RUNTIME_DIR/compose.yaml" up -d --build agent_backend api worker
```

随后按现有部署流程运行 `./start.sh`，发布新版工作流、检索工具和 Skill。索引任务会为已有可查版本补写
`ssap_effective_day` 与 `ssap_expires_day` 两个数值字段。部署检索工具后，需要等这些字段补写完成才能搜索到旧索引中的资料。
阈值 `SSAP_MATERIAL_DUPLICATE_SIMILARITY` 和 `SSAP_MATERIAL_RELATED_SIMILARITY` 的默认值为 0.98 和 0.70。

## 验收记录要求

| 场景 | 验收证据 |
| --- | --- |
| 成绩单指引 v4 和 v5 的地点不同 | 代码字段清单保留新旧地点及原文，工单显示关系、置信度和比对版本 |
| 重复提交 v4 | 接口返回 `duplicate_material`，工单数量没有增加 |
| 提交未来生效的 v6 | 教师选择定时生效。生效前 v5 可查，生效日 v6 索引验证后 v5 停止检索 |
| 学生查询现行及已替代资料 | 答复包含版本和生效日期。涉及已替代版本时展示有授权的替代记录 |
| Dify 中仍有已过期文档 | 元数据查询按北京时间日期过滤。平台根据当前发布状态和有效期再次核对 |
| 运行超时或达到轮次上限 | 教师可打开已生成的工单，查看低置信度提示并补充资料，超时响应返回 `workflow_timeout` |
| 统计模型调用 | 工单显示后端报告的模型轮次和调用次数。未返回运行指标时显示未报告 |

在连接应用数据库的环境中运行 `python dify/reports/ingest_runtime.py --since YYYY-MM-DD`，
查看分布、P95、缺失指标数量、运行超时及降级率。轮次来自 Pydantic AI 的请求计数，模型调用次数来自后端
适配器调用 Dify 模型网关的计数。报告覆盖创建了工单的运行。

当前记录基于代码及可脱离本地 Dify 的验收。Dify 发布、真实 DeepSeek 请求、数值元数据写入以及多轮采样仍待本地验收。
