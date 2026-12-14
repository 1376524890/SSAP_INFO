# 智慧学工知识库

`dify/deploy/manifest.yml` 定义五个 Dify 知识库。PostgreSQL 保存原始数据、权限、资料版本和审核记录。资料类别和知识库名称分别管理。

| 知识库 | 接收的资料 | 学生问答 | 教师问答参数 |
| --- | --- | --- | --- |
| 学工数据 | 活动、就业实习、办事指引、官方入口、学工数据、业务表格目录 | 按受众授权 | `affairs` |
| 新闻政策 | 新闻、政策 | 按受众授权 | `policy` |
| 学生信息 | 学生信息资料、名册目录 | 禁止 | `records` |
| 校园热点 | 校园墙目录及议题明细 | 禁止 | `campus` |
| 教师工作 | 教师工作资料 | 禁止 | `staff` |

学生每次检索同时搜索学工数据和新闻政策。教师按问题选择知识库，合并全校和当前学院的候选资料。检索工具只提交候选版本编号，平台核验当前账号、资料有效期、来源、学院、岗位及研判权限后返回可引用内容。表格仅同步目录和统计口径，原始表格由平台管理，数值来自授权查数工具。

## 部署和验收

在原服务器保留现有部署配置和状态文件，运行 `./start.sh`。脚本创建新库，按原应用及 Agent 标识更新名称，验证已发布且有效的资料在新库可以检索，再发布检索工具、技能和工作流。已批准的待发布和定时任务保留申请人。原知识库保留，新的检索节点只绑定上表中的五个库。新平台通过启动验收后，脚本注销已替换的旧知识库密钥。

1. 检查启动报告中的应用、知识库和工具数量，核对工作资料库的版本与索引状态。
2. 使用学生账号查询活动和政策，检查引用，再询问校园墙明细和内部工作资料，确认不会返回内部内容。
3. 使用信息学院教师账号检查全校政策、学院工作资料、名册统计和校园墙明细。核对引用日期、快照编号和权限。学院、岗位或研判权限变化后重新打开旧引用，验证受限资料无法读取。
4. 使用已发布的日榜和周榜，切换日期、柱形分段、饼图、关键词和全部议题，核对展示占比、明细、研判和证据。缺失日期及口径变更应显示原因。

## 索引配置（每个知识库相同）

| 项 | 值 | 依据 |
| --- | --- | --- |
| 类型 | Classic Knowledge Base（`provider: vendor`，`runtime_mode: general`） | 1.20.0 实例 `/rag/pipelines` 列表路由 404，Pipeline 画布待人工验证；Classic 已在 PR #6/#12 验收通过 |
| 索引技术 | `high_quality` | 向量 + 全文混合 |
| Embedding | `bge-m3` / `langgenius/ollama/ollama` | 实例唯一可用 embedding |
| Rerank | `bge-reranker-base` / `langgenius/ollama/ollama` | PR #6 验收报告认可 |
| 检索模式 | `hybrid_search` | 中文全文需 Weaviate GSE 分词，见 `docs/dify-acceptance-report.md` |
| top_k | 8 | 单库 2–3 份文档，8 足够 |
| score_threshold | 关闭（由平台 `DIFY_MIN_SCORE` 复核） | 重排分值范围随模型变化，不在 Dify 侧硬编码 |

## 索引元数据

`category` 保存资料类别，`role`、`department`、`position` 和 `publish_status` 用于权限及发布范围。全校资料的学院元数据为 `public`。`ssap_version` 是索引标记，`ssap_version_id` 指向平台版本。`effective_on`、`expires_on` 保存日期，检索节点按 `ssap_effective_day` 和 `ssap_expires_day` 过滤。

## 语料映射

| 文件 | 知识库 | department | role | effective_on |
| --- | --- | --- | --- | --- |
| `policy-scholarship.md` | 新闻政策 | 信息学院 | student | 2026-09-01 |
| `policy-leave.md` | 新闻政策 | 信息学院 | student | 2026-09-01 |
| `policy-leave-supplement-conflict.md` | 新闻政策 | 信息学院 | student | 2026-10-01 |
| `activity-jobfair.md` | 学工数据 | 信息学院 | student | 2026-11-01 |
| `activity-volunteer.md` | 学工数据 | 信息学院 | student | 2026-08-01 |
| `service-internship-certificate.md` | 学工数据 | 信息学院 | student | 2026-09-01 |
| `service-student-id.md` | 学工数据 | 信息学院 | student | 2026-09-01 |
| `career-agreement.md` | 学工数据 | 信息学院 | student | 2026-03-01 |
| `career-summer-internship.md` | 学工数据 | 信息学院 | student | 2026-05-01 |
| `staff-counselor-talk.md` | 教师工作 | 信息学院 | teacher | 2026-09-01 |
| `staff-emergency-handbook.md` | 教师工作 | 信息学院 | teacher | 2026-09-01 |
| `staff-funding-report.md` | 教师工作 | 信息学院 | teacher | 2026-09-01 |

所有条目 `publish_status: published`，`expires_on: ""`。

## 检索验收用例

| 问题 | 期望库 | 期望命中 |
| --- | --- | --- |
| 奖学金评定标准是什么 | 学校政策 | policy-scholarship |
| 请假超过三天找谁审批 | 学校政策 | policy-leave |
| 周五宣讲会在哪 | 校园活动 | activity-jobfair |
| 迎新志愿者什么时候培训 | 校园活动 | activity-volunteer |
| 实习证明需要什么材料 | 校园办事 | service-internship-certificate |
| 学生证丢了怎么补 | 校园办事 | service-student-id |
| 就业协议解约流程 | 就业实习 | career-agreement |
| 暑期实习补贴多少 | 就业实习 | career-summer-internship |
| 谈心谈话记录几天内录入 | 教师工作资料 | staff-counselor-talk |
| 食堂几点开门 | （无） | 无命中，重排分 < 0.1 |
| 事假超过三天到底谁审批 | 学校政策 | policy-leave 与 policy-leave-supplement-conflict **同范围口径冲突**（审批人不同），期望 `conflict` |

## 口径冲突样本

`policy-leave-supplement-conflict.md` 与 `policy-leave.md` 适用对象相同（演示大学全体全日制在校学生）、都为 `published`、都现行，但对「事假超过 3 天的最终审批人」给出不同口径（学院教学负责人 vs 教务处）。用途：验证 `conflict` 状态——系统须分列双方依据，不替学生选边。这是 PR #12 `open-issues.md` C3 一直缺失的语料。
