# 问答页的推荐问题跟着校园墙走

学生端和教师端问答页的欢迎卡片原来是写死在两个 Vue 文件里的几条固定问题（「我的成长画像」「议题事件数是怎么算出来的？」）。2026-12-22 起它们跟着校友圈榜单：每发布一份新的快照，热点选题 Agent 读这份快照的议题归纳和帖子，为学生和教师各写几条「现在值得问」的问题，落脚到榜单里具体的那件事，点一下就能交给问答助手作答。

口径（用户 2026-12-22）：**要到具体事件层面，不要宽泛的议题**。「学业压力太大怎么办」不行，「举报老师划重点之后，教务处会统一说明考试范围吗」才行。判断交给 Agent，平台只核对依据。

## 链路

```mermaid
flowchart LR
  A["采集端上报观测"] --> B["campus_wall_pipeline 分类、归纳、研判并发布"]
  B --> C["campus_wall_questions.refresh：发现该榜单最新快照还没有问题集"]
  C --> D["Dify 热点选题工作流：热点选题 Agent + hot-question-writing Skill"]
  D --> E["平台逐条核对：rank、议题、字数、无数字、无个人信息"]
  E --> F["campus_question_suggestions：该榜单两份身份的问题集整体替换"]
  F --> G["GET /api/questions/suggestions → Ask.vue / TeacherAsk.vue"]
  G --> H["学生或教师点一条 → POST /api/questions，照常检索与授权"]
```

| 项 | 位置 |
|---|---|
| Agent | `manifest.yml` 的 `agents.suggestions`（智绘学工-热点选题 Agent），只绑定 Skill，没有工具 |
| Skill | `dify/skills/hot-question-writing/SKILL.md` |
| 工作流 | `dify/apps/question-suggestions.app.yaml`：Start → Agent 节点 → Code 整理 → End；平台经 Service API 调用，`DIFY_QUESTION_SUGGESTIONS_KEY` 由 `dify_deploy.py` 注入 |
| 平台 | `campus/wall_questions.py`：`material` 组证据、`validated` 核对、`store` 落库、`refresh` 后台循环（`demo.lifespan` 启动） |
| 表 | `campus_question_suggestions`（`campus/schema.sql`；`001_profiles.sql` 授权） |
| 接口 | `GET /api/questions/suggestions` → `{board, questions: [{question, topic}]}`，按登录身份取集合 |
| 前端 | `web/api.ts` 的 `suggestions()`；`Ask.vue` 的欢迎 chips、`TeacherAsk.vue` 的示例卡片，取到集合就替换，取不到保留原示例 |

## 给 Agent 的证据（`material` → `slices`）

与教师看板同一来源：每个展示议题的「证据归纳」(`semantic_state.findings`) 和该议题的帖子——名次、摘要、正文开头 160 字、互动合计为热度，每个议题最多八条，按名次排。帖子经 `campus_wall_details.clean` 脱敏（联系方式、账号、姓名、宿舍门牌都换成「（已脱敏）」）。没有个人身份字段，Agent 不看整段正文。

**平台按议题分次交付，一个议题一次运行**（`slices`，每片 ≤ 2400 字符，最热的议题在前；超了先去掉正文片段、再减帖子）。原因（2026-12-22 线上实测）：把整个快照（8 个议题 64 条帖子，1.2 万–3.5 万字符）一次塞进 Agent 节点的任务文本，agent_backend 建好运行后**一次模型都没调**，150 秒后被平台的截止时间停掉，三次都是 0 token；同一个应用、同一个 Agent 拿 2 千字符的单议题输入 4.6 秒就答出来了。这与 `wall_analysis_graph` 把证据拆成 ≤1900 字符分片的做法一致。议题的「研判」段落不发给它——它复述证据归纳，只增加体积。一次快照约 6–8 次运行、十余万 token，每天一次。

## 平台核对（`validated`）

Agent 提议，平台决定保留什么。一条问题要同时满足：

- `audience` 是 `student` 或 `teacher`；`topic` 是这次快照里平台算出的展示议题
- `rank` 是整数，且属于**该议题自己的帖子**（不能借别的议题的名次）
- 一个问句、6–40 字、可打印；**不含任何阿拉伯数字**（日期、人数、名次、金额都像是平台没核对过的事实）
- 经 `details.clean` 之后没有「（已脱敏）」标记（没有联系方式或身份线索；`clean` 还会做 NFKC 把全角标点变半角，所以不能拿它做相等比较）
- 跨身份去重；结尾补「？」。页面每种身份取最新 4 条（`PER_AUDIENCE`）

核对失败的条目丢掉，不重问。某次运行没有返回 `{questions: [...]}` 时该议题跳过，其他议题照常。

## 何时重写

- `generate()`：对每个议题分片各调一次工作流；某个议题失败只记日志、跳过，其他议题的问题照常入库；全部失败才算这次快照失败。`campus_audit` 的 `run:` 后面是逗号分隔的多个运行编号。
- `due()`：每个榜单**最新发布的快照**若还没有在它发布之后写入的问题集，就要写一次。新快照发布后几秒内后台循环（5 秒一查）处理；空闲时每 2 分钟巡一次。采集安静时，一份集合最多用 14 天（`KEEP_DAYS`），过期页面回到原示例。
- 失败（模型忙、超时、格式不对）：把该快照的 `next_attempt` 推后一小时（`hold_back`），上一份好集合继续用；不会每几秒重试一次烧额度。
- 每次写入一条 `campus_audit`（`wall-questions`，`board:snapshot`，`run:<Dify 运行编号>`）。

## 与问答的衔接

问题只是入口。学生点一条，走的仍是 `/api/questions` → 分流 → 学生检索工具（学工数据、新闻政策、通用知识）；教师点一条，教师问答 Agent 按 `WALL_QUERY` 规则检索校园热点库（`category=campus`），引用带榜单与快照。**学生看不到帖子原文**：学生检索不含校园热点库，所以推荐问题给学生的是「这件事该怎么办」的问题，答的是政策与办事依据；帖子与研判只给教师。没有依据时照旧 `no_evidence`，不把帖子当事实。

## 验收

```bash
# 在 app 容器里：该榜单最新快照的问题集
docker exec -i ssap_info-app-1 python - <<'EOF'
from campus import wall_questions as q
from identity import connect
with connect() as db:
    for audience in ("student", "teacher"):
        print(audience, q.current(db, audience))
    print("due:", (q.due(db) or {}).get("id"))
EOF
```

线上核对：学生和教师各自登录，欢迎卡片是校园墙今天议论的具体事项，卡片上带议题标签；点一条，答复来自知识库而不是帖子；`campus_audit` 有 `wall-questions` 行；Dify 里 `question-suggestions` 应用的运行记录是每个议题一条、每条一次模型调用。改动 `SUGGESTIONS_AGENT_PROMPT`、Skill 或图之后要 `python3 dify/apps/render_dsl.py` 并 `./start.sh`（会建 Agent、Skill 和应用并注入 Key）。
