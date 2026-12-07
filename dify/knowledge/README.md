# 智汇学工 Dify 知识库配置清单

本文件是 Dify 知识库的**声明式配置**，与 `fixtures/` 下的合成语料一起使用。
所有语料均为虚构（含「演示｜」前缀），不对应任何真实学校。正式资料须经平台审核后发布，见仓库 `docs/knowledge-model.md`。

## 知识分类

| 知识库 | Dify 名称 | 用途 | 可见角色 |
| --- | --- | --- | --- |
| 学校政策 | `智汇学工-学校政策` | 奖助、学籍、请假等校级/院级政策 | student, teacher |
| 校园活动 | `智汇学工-校园活动` | 讲座、宣讲、招募、活动安排 | student, teacher |
| 校园办事 | `智汇学工-校园办事` | 办事指引、材料清单、办理时限 | student, teacher |
| 就业实习 | `智汇学工-就业实习` | 就业协议、实习项目、招聘宣讲 | student, teacher |
| 教师工作资料 | `智汇学工-教师工作资料` | 辅导员规范、应急手册、报表模板 | teacher（仅授权岗位） |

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

### Agent Knowledge Base vs Classic 评估

| 维度 | Classic KB（选用） | Agent KB / Knowledge Pipeline |
| --- | --- | --- |
| 1.20.0 实例可用性 | ✅ 已有库运行中，17 文档已索引 | ⚠️ `POST /rag/pipeline/empty-dataset` 可建空库，但 Pipeline 画布 / draft 路由未验证 |
| 元数据过滤 | ✅ `metadata_filtering_conditions` 在 Knowledge Retrieval 节点和 `/datasets/{id}/retrieve` 均可用 | 文档声称支持，未实测 |
| 与现有平台代码兼容 | ✅ `campus_dify.py` 走 `/datasets/{id}/retrieve` + `ssap_version` 标记 | 需重写索引同步链路 |
| 多步清洗 / 元数据自动提取 | ❌ 需平台侧预处理（现有 `campus_indexing.py` 已做） | ✅ 节点化 |

**结论**：正式资料库选用 **Classic**。理由：实例已验证、平台代码已兼容、元数据过滤已实测。Knowledge Pipeline 作为后续升级项，待实例路由核实后再评估。

## 元数据字段（每个知识库）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `source_id` | string | 是 | 平台资料 ID（`campus_documents.source` + 标识） |
| `document_id` | string | 是 | 平台文档 ID |
| `version_id` | string | 是 | 平台版本 UUID，与 `campus_dify_index.version_id` 一致 |
| `department` | string | 是 | 发布院系，权限复核用 |
| `audience` | string | 是 | 适用对象描述 |
| `role` | string | 是 | `student` / `teacher` |
| `effective_on` | string | 是 | 生效日期 `YYYY-MM-DD` |
| `expires_on` | string | 否 | 失效日期 `YYYY-MM-DD`，空表示长期 |
| `publish_status` | string | 是 | `published` / `draft` / `withdrawn` |

保留 `ssap_version`（string）用于与现有 `campus_dify.py` 兼容。

## 语料映射

| 文件 | 知识库 | department | role | effective_on |
| --- | --- | --- | --- | --- |
| `policy-scholarship.md` | 学校政策 | 信息学院 | student | 2026-09-01 |
| `policy-leave.md` | 学校政策 | 信息学院 | student | 2026-09-01 |
| `policy-leave-supplement-conflict.md` | 学校政策 | 信息学院 | student | 2026-10-01 |
| `activity-jobfair.md` | 校园活动 | 信息学院 | student | 2026-11-01 |
| `activity-volunteer.md` | 校园活动 | 信息学院 | student | 2026-08-01 |
| `service-internship-certificate.md` | 校园办事 | 信息学院 | student | 2026-09-01 |
| `service-student-id.md` | 校园办事 | 信息学院 | student | 2026-09-01 |
| `career-agreement.md` | 就业实习 | 信息学院 | student | 2026-03-01 |
| `career-summer-internship.md` | 就业实习 | 信息学院 | student | 2026-05-01 |
| `staff-counselor-talk.md` | 教师工作资料 | 信息学院 | teacher | 2026-09-01 |
| `staff-emergency-handbook.md` | 教师工作资料 | 信息学院 | teacher | 2026-09-01 |
| `staff-funding-report.md` | 教师工作资料 | 信息学院 | teacher | 2026-09-01 |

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
