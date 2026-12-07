# 定期态势研判 Workflow 运行记录

应用：`智汇学工-定期态势研判`（workflow），ID `df1653ab-d93e-40c7-8ea7-aa14e59501e0`。
已发布版本：`2026-12-07 08:32:46`（`result: success`）。

## 触发器实测结果（Dify 1.20.0）

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| `trigger-schedule` 节点通过 draft 校验 | ✅ | draft sync 200，10 节点持久化 |
| `trigger-webhook` 节点通过 draft 校验 | ✅ | 同上 |
| 发布后自动注册触发器 | ✅ | `GET /apps/{id}/triggers` → 2 条，`status: enabled` |
| Webhook ID 分配 | ✅ | `eTnWNl7-py2Wh7HzsG8ABinK` |
| 公开 Webhook 接收请求 | ✅ HTTP 200 | `POST /triggers/webhook/{id}` → `{"status":"success","message":"Webhook processed successfully"}` |
| Webhook 触发后产生 workflow run | ❌ **未产生** | `GET /apps/{id}/workflow-runs/count` → `total: 0`；triggers `last_run: null` |
| Schedule 定时触发 | ⚪ 未到触发时间 | 每周一 07:00 Asia/Shanghai |

## 根因分析（源码证据，实例侧未验证）

`services/trigger/endpoint_gateway.py:90` 用 `dispatch_triggered_workflows_async.delay()` 把触发事件送入 Celery；`services/trigger/schedule_gateway.py:18` 用 `run_schedule_trigger` Celery 任务。两者都要求实例运行 **Celery worker**（消费队列）和 **worker-beat**（调度 poller）。

`docker/docker-compose.yaml` 中 `worker`、`worker-beat` 是独立服务。Webhook 返回 200 说明 API 进程已入队，但 `workflow-runs` 为空说明**没有 worker 消费该队列**，或 worker 消费的队列名与 trigger 任务投递的队列不一致（`workflow_dispatch_service.py:301` `self._queues.get_queue(tenant_id)` 按 tenant 选队列）。

### 需要在远端主机确认

```bash
docker compose ps                      # worker / worker-beat 是否 Up
docker compose logs worker --tail 100  # 是否有 dispatch_triggered_workflows_async / run_schedule_trigger 任务
docker compose exec worker celery -A app.celery inspect active_queues
grep -E "ENABLE_WORKFLOW_SCHEDULE_POLLER_TASK|TRIGGER_URL|CELERY_BROKER_URL" docker/.env
```

## 已知配置项

| 配置 | 当前值（从响应推断） | 应设为 |
| --- | --- | --- |
| `TRIGGER_URL` | `http://localhost`（webhook_url 前缀） | 实例公网/校内地址 |
| `SSAP_API_BASE_URL` | 空（Dify 环境变量） | 平台 API 地址，Task #6 实现 `/api/dify/insights` 后填入 |
| `SSAP_DIFY_TOKEN` | 空 | 平台签发的只读 token |
| `SSAP_DEPARTMENT` | 空 | 院系名 |

## 图结构（10 节点 / 10 边）

```
trigger_schedule ─┐
                  ├─► http_insights ─► parse_insights ─► guard ─┬─ has_data ─► llm ─► parse_report ─┐
trigger_webhook ──┘                                                      └─ false ────► empty_report ─────┴─► agg_report ─► end
```

输出：`report_md`、`summary`（平台原始摘要）、`total`、`to_verify`、`suggestions`、`metrics_used`。

## 发布 warning

`"输出报告" ← "解析报告"`：end 节点直接读 `parse_report.to_verify` 等变量，当走 `empty_report` 分支时该节点未执行。**首版接受此 warning**（无数据时 end 节点的这几个字段会为空，平台侧按 `report_md` 判断）。后续可改为全部走 aggregator。
