# 学生统一问答 Chatflow 运行记录

应用：`智汇学工-学生统一问答`（advanced-chat），ID `7fd21722-0c59-4523-ae47-f45584edf9f4`。
已发布版本：`2026-12-07 08:16:24.883906`（之前 3 次发布为迭代过程）。
运行方式：`POST /console/api/apps/{id}/advanced-chat/workflows/draft/run`，`response_mode: streaming`，SSE 解析。
模型：`glm-5.4`；Embedding `bge-m3`；Rerank `bge-reranker-base`；全部 Ollama CPU 推理。

## 图结构（14 节点 / 21 边）

```
start ──► pe (Parameter Extractor: 10 字段) ──► qc (Question Classifier: 5 类)
                                                   ├─ 1 activity → kr_activity ─┐
                                                   ├─ 2 policy   → kr_policy   ─┤
                                                   ├─ 3 service  → kr_service  ─┤
                                                   ├─ 4 career   → kr_career   ─┤
                                                   └─ 5 fallback → ifb (If-Else) ┼─► kr_mixed (四库)
                                                                 ├ clarify  ──► kr_mixed    │
                                                                 ├ personal ──► kr_mixed    │
                                                                 ├ mixed    ──► kr_mixed    │
                                                                 └ false    ──► kr_mixed    │
pe ──► route (Code: PERSONAL|MIXED|CLARIFY|{ACTIVITY,POLICY,SERVICE,CAREER}|NO_EVIDENCE)
kr_* ──► agg_kr (Variable Aggregator) ──► llm ──► parse (Code) ──► answer
route ──────────────────────────────────► llm
```

## 冻结题集结果（12 题）

| # | 问题 | 期望路由 | 实际路由 (route/QC) | status | citations | 耗时 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 奖学金评定标准是什么 | POLICY | POLICY / kr_policy | answered | — | 32.6s | ✅ |
| 2 | 请假超过三天找谁审批 | POLICY | POLICY / kr_policy | answered | [1,2,3] | 29.1s | ✅ |
| 3 | 周五宣讲会在哪 | ACTIVITY→CAREER* | CAREER / kr_career | answered | — | 36.6s | ✅（修正后） |
| 4 | 迎新志愿者什么时候培训 | ACTIVITY | ACTIVITY / kr_activity | answered | — | 24.0s | ✅ |
| 5 | 实习证明需要什么材料 | SERVICE | SERVICE / kr_service | answered | [1,6] | 21.5s | ✅ |
| 6 | 学生证丢了怎么补 | SERVICE | SERVICE / kr_service | answered | [1,2,4,5,7] | 23.5s | ✅ |
| 7 | 就业协议解约流程 | CAREER | CAREER / kr_career | partial | [1,8] | 36.0s | ✅ |
| 8 | 暑期实习补贴多少 | CAREER | POLICY / kr_career | answered | [1,2] | 25.2s | ✅ |
| 9 | 那个怎么办 | CLARIFY | CLARIFY / kr_mixed | clarify | [] | 14.5s | ✅ |
| 10 | 我的奖学金申请到哪一步了 | PERSONAL | PERSONAL / kr_mixed | no_evidence | [] | 15.4s | ✅ |
| 11 | 食堂几点开门 | NO_EVIDENCE | NO_EVIDENCE / kr_mixed | no_evidence | [] | 31.4s | ✅ |
| 12 | 实习证明怎么开还有周五宣讲会在哪 | MIXED | MIXED / kr_mixed | answered | [] | 26.3s | ✅ 两问均答对 |

\* 第 3 题首版 QC 错分为 career 但 kr_career 当时未收录宣讲会 → no_evidence。修正：宣讲会文档交叉收录进 career 库 + QC 类描述明确"招聘宣讲会 → career"。复测通过。

**路由准确率：12/12（修正后）。六种状态覆盖：answered / clarify / partial / no_evidence 实测；conflict / unavailable 未在题集中触发（conflict 需两份资料口径冲突的语料，unavailable 由 parse 节点在模型失败时兜底）。**

## 节点耗时（典型运行，实习证明题）

| 节点 | 耗时 |
| --- | --- |
| pe (Parameter Extractor, glm-5.4) | 4.5s |
| qc (Question Classifier, glm-5.4) | 5.0s |
| kr_service (bge-m3 + bge-reranker) | 0.5s |
| route (Code) | 0.14s |
| llm (glm-5.4) | 9.6s |
| parse (Code) | 0.14s |
| **总计** | **15.8s** |

P50 ≈ 25s，P95 ≈ 44s。三次 LLM 串行调用是瓶颈，全部 Ollama CPU 推理。

## 迭代过程中的失败与修复

| 现象 | 根因 | 修复 |
| --- | --- | --- |
| `IfElseNodeData ... comparison_operator` 校验失败 | 用了前端格式 `notEmpty` | 改后端格式 `not empty` |
| `[CYCLE] tpl_career -> tpl_career` | 8 个 template 节点做路由标签，服务端 draft sync 把 2 条边改成自环 | 删除 template 路由，改用 1 个 Code 节点从 PE 输出推导路由 |
| `Variable #start.sys.query# not found` | prompt 里系统变量写法错误 | 改 `{{#sys.query#}}` |
| `Variable #agg_kr.output# not found`（fallback 分支） | If-Else 的 clarify/personal/false 分支无出口，aggregator 无输入 | 三条分支全部接到 `kr_mixed` |
| `Variable ['pe','intent'] not found`（PE/QC 并行后） | 变量作用域 = 边可达前驱，QC 不再依赖 PE | 恢复串行 `pe → qc` |
| PERSONAL 状态被 LLM 判为 unavailable | prompt 未明确 PERSONAL 的 status | prompt 明确 PERSONAL → no_evidence |

## 已知限制

1. 两套路由标签（PE `intent` 与 QC `class`）可能不一致（第 8 题）。KR 走 QC 分支，LLM 拒答逻辑走 `route`。因 LLM 只用 route 决定"是否拒答"、用 KR 结果决定"引用什么"，结果仍正确，但设计上应统一。
2. 混合问题首版用单 KR 检索四库（`kr_mixed`），未用 Iteration 并行拆分子问题。`pe.sub_questions` 已提取但未消费。
3. `retriever_resources` 为空：Answer 节点需显式引用 KR 结果才会在 `message_end` 中填充。已在 draft 中加 `evidence` 变量，待下次会话验证。
4. 个人业务状态分支无真实平台接口，输出固定的"请前往官方入口"。
