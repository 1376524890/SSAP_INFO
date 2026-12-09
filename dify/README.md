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
| `ingest-review.app.yaml` | 整理资料并建立平台审核工单，绑定信息 Agent |
| `scheduled-insights.app.yaml` | 定期态势研判，绑定态势研判 Agent，检查定时触发器 |

教师与研判 Agent 在仓库绑定表中尚无实际 ID，导入后在工作室选择目标 Agent。学生与信息 Agent 引用的是原 QA 工作空间 ID，跨工作空间导入时重新绑定。四个 Agent 的系统提示词见 [Agent 配置](apps/agent-prompts.md)，七个可上传 Skill 位于 `skills/*.skill`。在 Dify 配置 `deepseek-flash`、嵌入模型 `bge-m3` 和排序模型 `bge-reranker-base`。

工作流环境变量留空供部署填写。 `SSAP_API_BASE_URL` 是 Dify 容器可达的 FastAPI 地址；`SSAP_DIFY_TOKEN` 填平台接受的 token 部分；`SSAP_DEPARTMENT` 填定期研判使用的授权院系。教师检索按角色、发布状态、院系和岗位进行精确匹配，使用真实资料前需检查元数据和权限规则。

## 学生端自动部署与验收

测试服务器使用 Dify 1.20.0 工作区，提前启用 Agent Backend 和 Sandbox，配置 `deepseek-flash`、`bge-m3`、`bge-reranker-base`。准备该工作区的 Owner 或 Admin 登录凭据。工作区登录凭据由部署脚本使用，生成的应用和知识库 Key 由平台容器使用。

在仓库外创建权限为 `0600` 的私有 JSON 文件：

```json
{
  "console_url": "https://dify-test.example.org",
  "workspace_id": "<目标工作区 UUID>",
  "email": "<部署账号>",
  "password": "<部署账号密码>",
  "service_url": "http://dify-api:5001",
  "platform_url": "http://ssap-app:8080",
  "platform_test_url": "http://localhost:8080",
  "network": {"name": "ssap_qa_dify_default", "ipv4_address": "172.31.250.17"}
}
```

`console_url` 从运行 `start.sh` 的服务器可达。 `service_url` 从平台容器可达，可省略以使用 `console_url`。 `platform_url` 从 Dify Workflow 的 HTTP 节点可达。如 Dify 与平台属于独立 Compose 项目，可用可选的 `network` 把应用容器接入现有 Dify 网络。网络已互通时省略此项。Dify 的 HTTP 节点还需允许访问所填的 FastAPI 地址。验收需要平台的 `student01` 演示账号及其默认信息学院权限；启用 HTTPS Cookie 时，`platform_test_url` 使用测试平台的 HTTPS 地址。

在项目私有 `.env` 中加入 `DIFY_DEPLOY_CONFIG=/绝对路径/ssap-dify-deploy.json` 后，使用原有启动命令：

```bash
git pull && ./start.sh
```

部署脚本先确认工作区、版本与模型，再准备四个学生知识库和四个 Skill，发布检索工具和学生 Agent，绑定并发布学生 Chatflow。应用、Agent、知识库、Skill 及 Key 的部署记录保存在私有 JSON 旁边的 `*.state.json`。升级保留这份记录；重复启动复用远端对象和 Key。工作区已有的全局知识库 Key 或其他授权范围的 Key 不会影响初始化。已有一个仅绑定本次四个知识库的 Key 时，脚本使用私有部署记录中的原凭据。同名 Skill 的已发布内容一致时直接复用；内容不同或尚未发布时，学生端使用 `ssap-student-` 开头的独立 Skill。检测到其他同名资源冲突或工作室草稿外部修改时暂停并报告。启动流程不删除旧对象。

升级已有部署时，自动部署先启动独立的索引检查容器。它补写当前有效资料的日期字段，并分别按现有检索条件和新版日期条件检查对应版本。检查成功后才发布新版检索工作流。整个切换期间，现有平台仍可响应检索，后台索引任务暂时等待，直到新版平台启动。检查失败时会输出具体资料编号和版本，修复后可重新运行 `./start.sh`。

平台启动后自动发布两份合成资料并等待索引，再验证学生端实际工具调用、两项答复和引用附件。脚本遇到任何阶段失败时返回非零状态。部署同时发布资料整理工作流；自动启动验收仍覆盖学生端。资料审核的部署和操作见 [教师资料审核联调说明](../docs/teacher-material-review-contract.md)。未设置 `DIFY_DEPLOY_CONFIG` 时沿用现有平台启动配置。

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
