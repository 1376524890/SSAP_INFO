# 智汇学工 Dify 1.20.0

仓库中的 `apps/*.app.yaml` 是从当前画布代码生成的联调配置。工作室中的发布版本由部署端管理，发布历史见本文末尾及 `reports/`。

## WebUI 导入

在 Dify 工作室选择「创建 → 导入 DSL 文件」。逐个导入 `apps/` 中的 YAML。先在测试工作空间创建应用，使用合成资料验证。

| 应用文件 | 用途或依赖 |
| --- | --- |
| `student-retrieval.app.yaml` | 学生资料检索工具，绑定四类学生知识库，发布为 `student_material_retrieval` |
| `staff-retrieval.app.yaml` | 教师资料检索工具，绑定学校政策和教师资料知识库，发布为 `teacher_material_retrieval` |
| `staff-insights.app.yaml` | 匿名统计工具，发布为 `anonymous_insights_query` |
| `topic-analysis.app.yaml` | 专题研判工具，绑定态势研判 Agent，发布为 `topic_insights_analysis` |
| `student-qa.app.yaml` | 学生问答 Chatflow，绑定学生问答 Agent |
| `staff-assistant.app.yaml` | 教师问答 Chatflow，绑定教师问答 Agent |
| `ingest-review.app.yaml` | 资料入库审核，绑定信息 Agent，检查人工审核接收人 |
| `scheduled-insights.app.yaml` | 定期态势研判，绑定态势研判 Agent，检查定时触发器 |

教师与研判 Agent 在仓库绑定表中尚无实际 ID，导入后在工作室选择目标 Agent。学生与信息 Agent 引用的是原 QA 工作空间 ID，跨工作空间导入时重新绑定。四个 Agent 的系统提示词见 [Agent 配置](apps/agent-prompts.md)，七个可上传 Skill 位于 `skills/*.skill`。在 Dify 配置 `deepseek-flash`、嵌入模型 `bge-m3` 和排序模型 `bge-reranker-base`。

工作流环境变量留空供部署填写。 `SSAP_API_BASE_URL` 是 Dify 容器可达的 FastAPI 地址；`SSAP_DIFY_TOKEN` 填平台接受的 token 部分；`SSAP_DEPARTMENT` 填定期研判使用的授权院系。教师检索按角色、发布状态、院系和岗位进行精确匹配，使用真实资料前需检查元数据和权限规则。

`./start.sh` 启动平台与 PostgreSQL。Dify 工作室、模型实例、Agent、工具发布与密钥配置仍由目标 Dify 环境提供。现有 `scripts/dify_deploy.py` 依赖 QA 主机上的 `dify_admin.py`，当前仓库无法独立完成自动配置和联调。

## 生成和核对 DSL

安装 PyYAML 后运行：

```bash
python3 dify/apps/render_dsl.py
python3 dify/apps/render_dsl.py --check
```

旧模型的学生复杂问题 Agent YAML 已从导入目录移除。历史导出及 Skill 的旧规范化副本可从历史提交取得，源 Skill 与上传包仍保留。Dify 工作空间的应用清理须先确认替代应用已发布且旧应用没有调用方。

## 历史发布记录

| 应用 | ID | 版本 |
| --- | --- | --- |
| 智汇学工-学生统一问答 | `7fd21722-0c59-4523-ae47-f45584edf9f4` | `62e3b3af` / `2026-12-08 03:39:01`（切换前 `4b8fa250` / `2026-12-07 11:45:30`） |
| 智汇学工-学生资料检索工具 | `cdf30c8d-8ceb-4869-aa90-283fcf2b4f3a` | 已发布并发布为 Workflow Tool `student_material_retrieval`（不含模型，未改） |
| 智汇学工-学生复杂问题 Agent | `01a2500b-add2-7320-9bfe-58d35dd69973` | 快照 `01a253be`（v5；切换前 `01a25025`），API/Site 关闭，仅由学生 Chatflow 调用 |
| 智汇学工-教师工作助手 | `6c0acf4e-d20c-4ba4-a2a4-da87fbee0ce7` | `bc7d430f` / `2026-12-08 03:39:02` |
| 智汇学工-定期态势研判 | `df1653ab-d93e-40c7-8ea7-aa14e59501e0` | `68315d2f` / `2026-12-08 03:39:01` |
| 智汇学工-资料入库审核 | `6f31a960-f012-4d69-a7b0-73fbdf275bf2` | `7a3f568b` / `2026-12-08 03:39:02` |
| 智汇学工-校园信息 Agent | `01a24fc3-7fb5-7179-b8bc-92bb3e175fd0` | v5（快照 `01a253be`），受控内部（API/Site 关闭） |
