# 校园墙批次交付

采集分支通过 HTTPS POST `/api/intake/campus-wall/batches` 提交 UTF-8 JSON。请求头使用 `Authorization: Bearer <token>` 和 `Content-Type: application/json`。平台通过 `CAMPUS_WALL_TOKENS=token:学院` 配置凭据，学院名称使用平台目录中的原值。每个学院可配置不同凭据，重复条目用英文逗号隔开。

| 字段 | 约定 |
| --- | --- |
| schema_version | 固定整数 1 |
| batch_id | 批次 UUID，重试时保持 UUID 和全部内容一致 |
| department | 获授权的学院名称 |
| start、end | 北京时间日期，start 为周一，end 为统计截止日，包含首尾两日；已结束的统计周交付完整七天 |
| revision | 同一学院同一统计周递增的正整数 |
| status | complete 表示指定日期范围已经收齐，可包含零条记录；partial 表示覆盖不完整；failed 表示交付失败，posts 为空 |
| posts | 每个元素提供 external_id、event_day、text。external_id 是稳定的来源事件编号，event_day 是北京时间日期，text 是移除联系方式和帐号等身份信息后的正文 |

每个批次采用完整快照语义。新增数据、补发缺漏或修正内容时使用新的 UUID 和更高的修订号。平台读取最高修订号，旧重试无法盖过新状态。请求体上限 4 MiB，每批最多 2000 条，正文每条最多 2000 字符。

同一 UUID 和同一内容重试返回 HTTP 200 及 `duplicate: true`。复用批次编号或修订号提交不同内容返回 409。未知凭据返回 401，学院与授权不符返回 403，字段校验失败返回 422。

平台按来源编号和规范化正文去重，沿用现有的议题分类与小样本展示门槛。数据库保存接收凭证、摘要和议题计数，教师接口及页面只提供汇总。成功空批次显示「本期无热点」，尚无批次显示「本期没收到数据」，交付不完整和失败周期在趋势中保留空值。
