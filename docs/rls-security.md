# 智绘学工个人档案安全验收与升级说明

2026 年 12 月 17 日，基线 main 7adff57，功能分支 feat/principal-rls。

**生产导入暂缓。** 本地隔离数据库通过 11 项安全与迁移测试、16 项原有回归。生产账号权限、实际数据、Docker Compose 启动、线上 Dify 应用和 GitHub CI 需要分别验收。没有连接生产库。

## 身份和数据流

原部署使用 PostgreSQL 16，Compose 的 demo 初始化账号同时建表和提供应用查询。个人档案是 accounts 与 campus_access 的关联视图。成长记录按类别分成五张分区表。历史系统通过后端的条件查询限制读取。生产实例实际所有者、角色属性和额外授权尚未读取。

新部署由独立迁移容器连接现有初始化账号。应用和索引检查使用 ssap_app。迁移账号需要管理数据库角色和创建受控函数的权限，当前脚本限定使用独立集群的初始化超级用户。这个账号和签名密钥属于可信边界，不能交给 Dify、浏览器或任务输入。数据库超级用户可以绕过 RLS，应用启动时会拒绝这种连接。

1. 登录时后端校验密码。数据库触发器将当前角色、学院、岗位、班级、研判权限和首次改密状态记入会话。历史会话缺少该快照，需要重新登录。身份切换需要已有身份空间授权。
2. 后端用会话摘要、操作类型和当前事务编号生成 HMAC-SHA256 签名。数据库用独立受限表中的密钥材料验证签名，重新核对有效会话、当前账号和所属单位。事务完成后局部变量失效，旧签名无法在新事务使用。数据库备份包含密钥材料，按密钥级别保护。应用主机或签名密钥失陷超出本次防护范围。
**2026-12-18 更新（教师查档按学院）**：`ssap_students` 对有所属学院的教师返回本学院全部学生与全部字段（含困难认定、资助、发放和活动安排），名单查询同样默认可用；`campus_profile_grants` 只表示外学院的额外授权（按学院、可再限定班级、按字段）。学院为空的教师没有默认授权。学生只能读本人记录这一条不变。
3. 学生只能读取自己的基础资料和五类成长记录。本人联系方式由固定函数更新。教师通过学号或姓名查档，数据库只返回当前教师在本学院、指定班级、已授权字段对应的学生编号和字段。一次查询多个字段时，只读取并返回获授权的字段，答复分别标明未授权项和已授权但未找到记录的项；请求字段全部未授权时不返回档案。授权范围内有同名学生时先按学号消歧，不按字段筛选猜测查询对象。教师不能直接读取学生账号详情。
4. 管理员沿用现有全平台账号管理范围。批次变更记录和授权写入限管理员。普通用户只能读取与可见记录相关的批次编号和来源。五张分区表均单独强制 RLS，并撤销应用直接访问权限。档案视图使用调用者权限。受控函数固定对象查找范围，避免授权策略循环查询。
5. Dify 档案工作流只接收 request_context_id。数据库凭据、身份、SQL 和档案正文均由后端控制。回调重新核对会话、应用、有效期、权限和使用次数，只返回一次性回执。兑换时重新校验会话和授权。常规问答工具仍允许同一轮有限次数调用。知识库仅登记字段目录。
6. 教师在工作资料库的“共享原件与版本索引”中查询和下载本学院普通原件，包含待审核文件。查看无需审核或研判授权。学生信息、业务明细、隐藏工作表及岗位受限资料保留相应权限。表格统计仍按学院与研判授权执行。自由文本中的个人信息无法保证全部识别，学生档案应通过专用导入页面处理。
7. 上传时记录登录教师所属学院。信息 Agent 提供分类与提取可信度，平台结合来源及全校适用文字建议发布范围，由审核人员确认。全校发布生效后所有学院教师可以下载。跨学院提交同一份可共享文件时核对 SHA-256 和完整字节，复用工单并登记提交学院和教师，重复提交不会增加版本。新增学院只能查看这一份原件，无法审核原工单。不同内容、受限资料以及未提交同一文件的其他学院不会自动获得权限。旧文件优先使用工单原学院，缺失时使用上传账号现有学院，保留已发布版本的原有范围。
8. campus/intake.py、campus/workbook.py、campus/workbook_intake.py、campus/tasks.py 分离教师上传、表格检查与目录采集。campus/material_review.py 和 web/MaterialReview.vue、web/materialReview.ts 处理发布范围。migrations/001_profiles.sql、campus/security.py、campus/store.py 与 demo.py 核验原件和引用权限。web/Staff.vue、web/MaterialCatalog.vue 与 web/MaterialSubmit.vue 提供共享列表、下载及重复上传回执。tests/rls_live.py 的 test_college_review 使用三个学院验证原件访问、重复提交、审核隔离及全校发布。
7. 采集、索引和定时维护不绑定管理员。它们通过有限元数据视图检查院系、工作人员资格、资料关联及撤回状态，没有读取成长记录的权限。

## 文件与修改原因

| 文件 | 变更 |
| --- | --- |
| campus/security.py | 统一事务绑定、读取身份、验证签名及检查运行账号 |
| campus/migrate.py、migrations/001_profiles.sql、campus/schema.sql | 迁移入口、账号隔离、会话快照、强制 RLS、分区和视图安全、索引及维护视图 |
| identity.py、demo.py、campus/admin.py | 登录、切换身份、改密、个人资料、账号管理、批量导入与问答入口绑定 |
| campus/profiles.py、campus/context.py、campus/dify_chat.py | 学生查询意图、教师授权、一次性凭据及独立连接的重新绑定 |
| campus/store.py、campus/freshness.py、campus/history.py、campus/maintenance.py、campus/checkpoints.py、campus/validity_review.py、scripts/review_validity.py | 只使用资料关联元数据，避免未授权读取明细或错误判断资料已失效 |
| campus/wall.py、campus/wall_pipeline.py、campus/tasks.py、campus/material_review.py | 学院检查、任务资格、审核授权和锁定 |
| campus/start_checks.py、scripts/register_fixtures.py、scripts/auto_approve_reviews.py、scripts/decide_pending_reviews.py、scripts/recategorize_materials.py | 验收和维护仅访问所需的账号元数据 |
| Dockerfile、compose.yaml、scripts/init_accounts.py、scripts/start.py、campus/validity_migration.py | 独立迁移、密钥配置、启动失败立即终止、索引检查移除建表操作 |
| tests/rls_live.py、.github/workflows/demo.yml | 独立测试数据库、真实账号、HTTP 接口、直连 SQL、执行计划和 CI |
| tests/python/fixture_session.py、tests/python/test_profiles.py、tests/python/test_context.py、tests/python/test_authorized_data_live.py | 使用真实测试会话并核验平台回调 |
| tests/demo.spec.cjs、tests/teacher-review-live.spec.cjs | 隔离测试建号和授权命令，应用容器不持有迁移密码 |
| docs/rls-security.md | 验收记录、部署限制、操作说明 |

start.sh 仍调用 scripts/start.py。已检查 scripts/dify_deploy.py，保留原工作流发布、索引切换及双端验收流程。工作流接口没有变化。

## 本地实测

PostgreSQL 16.2，SCRAM-SHA-256 密码认证，Python 3.12，psycopg 3.2.9。安全测试单独创建数据库，先建立原表结构并写入既有师生、密码、授权和成绩，迁移后通过真实登录、改密及 Excel 预览确认导入新增三名学生、两名教师、两个学院、多个班级和五类记录。再次执行迁移后核对历史密码摘要及查档结果。

| 检查 | 结果 |
| --- | --- |
| 学生无条件查询、本人学分成绩、他人学号姓名和处分、伪造请求字段及提示词 | 通过。本人五条记录，其他学生零条 |
| 教师跨学院、班级、字段、撤销授权和伪造身份 | 通过。仅返回一条获授权记录，撤权后旧会话零条 |
| 管理员批量导入、普通账号写入、停用、会话过期、身份及学院变化、注销和身份切换 | 通过 |
| 事务提交和异常退出、连接复用、签名重放、五张分区直读、切换迁移角色、关闭 RLS、读取密钥和原表视图 | 通过。越权请求被拒绝或返回零条 |
| 双端档案回调、一次性回执、统计授权回调、请求上下文和历史 | 通过。真实平台回调，不包含远程模型生成 |
| 启动检查 | 受限账号正常启动，超级用户被拒绝，未迁移的空库启动失败 |
| 三份 Dify 应用定义、Python 编译、项目文档链接、Compose 与 CI YAML 解析 | 通过。未在本地执行 Docker 或浏览器测试 |

安全套件 11 项用时 13.112 秒，原有回归 16 项用时 4.787 秒。原有回归需要直接创建测试数据，通过独立测试进程运行。安全结论依据 ssap_app 的真实连接，应用服务始终使用受限账号。

### 查询性能

测试库共 10,016 条成长记录，含 10,000 条其他学生成绩。执行 ANALYZE 后每条 SQL 使用 EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) 执行七次，取数据库执行时间中位数。未关闭 RLS。未测生产并发、网络、模型耗时或无 RLS 基准。

| 查询 | 学生 | 教师 |
| --- | ---: | ---: |
| 学生编号、成绩、学期及批次来源 | 3.521 ms | 4.559 ms |
| 无条件查询全部成长记录 | 3.527 ms | 2.752 ms |
| 授权函数按学号查询 | 1.177 ms，零条 | 0.928 ms，一条 |

单条查询使用 campus_student_grades_pkey 和 campus_profile_batches_pkey。无条件查询使用分区顺序扫描。教师授权由函数扫描返回，授权表主键覆盖 teacher_id、department、class_name、field。原成长记录主键覆盖 person_id、field、term、item。新增学院及批次索引。当前样本侧重记录数量，不能推断大量班级与教师授权的性能。

## 测试复现

仅在无生产数据的独立 PostgreSQL 集群执行。配置下节变量。测试会创建独立数据库并保留数据。应用根目录需有已构建的 static/assets，CI 由 Dockerfile 构建。

```bash
python -m pip install -r requirements.txt
python -m campus.migrate
PYTHONPATH=. SSAP_ISOLATED_TEST=yes python tests/rls_live.py
python dify/apps/render_dsl.py --check profile-query student-qa staff-assistant
python scripts/check_docs.py
python -m compileall -q *.py scripts tests/rls_live.py
```

测试专用 SSAP_OWNER_NAME 填写真实迁移账号，SSAP_TEST_DATA_TOKEN 与 DIFY_INSIGHTS_TOKENS 中信息学院的测试凭据一致。原有回归由另一个进程运行，先用受限账号启动 Uvicorn 服务，再给独立测试进程设置测试库的初始化连接及演示账号密码。

```bash
python -m uvicorn demo:app --port 8080 --no-access-log
# 在独立测试终端执行
DATABASE_URL="$SSAP_MIGRATION_URL" PYTHONPATH=.:tests/python python -m unittest test_profiles test_context test_authorized_data_live
```

## 生产升级步骤与启动兼容性

1. 由数据库负责人核对 PostgreSQL 版本、表所有者、角色成员和现有密码配置，确认使用独立集群。脚本要求 PostgreSQL 15 或以上，Compose 固定 16。备份当前数据库、角色和私密配置，完成隔离恢复验证。任何已知默认数据库口令都需要由负责人单独处理，本次没有修改任何已有密码。
2. 现有部署在项目根目录 .env 中补齐下表前三项，限制文件访问权限。新建演示环境首次运行自动生成随机值。已有 .env 缺少配置时启动失败。不要把这些变量放入 Dify 配置、Git 或日志。

| 变量 | 用途 |
| --- | --- |
| SSAP_MIGRATION_PASSWORD | 当前 demo 数据库初始化账号的实际密码，保持原值，仅传给数据库与迁移服务 |
| SSAP_APP_PASSWORD | 独立 ssap_app 密码。新建时可使用 openssl rand -hex 32 生成，已有账号须填写原值。Compose URL 需要安全字符 |
| SSAP_DB_SIGNING_KEY | 另外独立执行 openssl rand -hex 32 生成，保留 64 位十六进制值。已有密钥不一致时拒绝覆盖 |
| SSAP_MIGRATION_URL | Compose 仅向 migrate 提供 postgresql://demo@db/demo，通过 PGPASSWORD 认证。独立运行时明确指定 |
| DATABASE_URL | 应用连接，由 Compose 使用 ssap_app 拼装。禁止写入初始化账号 |

3. 在恢复副本验证账号、授权、导入和工作流。生产切换前停止旧应用及其后台进程，避免旧进程继续使用超级用户连接。确认待部署版本已经审核批准后执行原启动命令。

```bash
git pull && ./start.sh
```

4. 启动顺序为数据库就绪、独立 migrate、受限连接检查、原有 Dify 装配或平台启动、应用再次检查权限。旧会话需要重新登录。迁移事务失败自动撤销该事务，提交后的启动核验失败会停止启动，已提交的迁移仍保留。保持旧应用停止，检查配置和迁移日志，修复后重新执行。不要清空卷或重新使用超级用户启动应用。
5. 管理员日常操作使用管理端。原来直接维护账号和身份空间的命令仅限受控运维终端，例如 docker compose run --rm --no-deps -e DATABASE_URL=postgresql://demo@db/demo migrate python identity.py list。该命令使用迁移权限，不得配置为定时任务。
6. 在目标环境使用专用测试账号复核双端登录、查档、撤权、回执重放、批量预览与确认、知识库仅含字段目录、任务队列和原件审核。确认 CI、真实 Dify 问答、启动和身份核验通过后再批准生产导入。

**待解决风险**：原系统批量创建的学生和教师账号沿用学号或工号作为初始密码。强制改密无法独立证明首次登录者身份。真实名册开放登录前需要完成可信的首次激活或学校统一身份认证。签名密钥应独立备份，当前脚本不会自动轮换。现有库若另有自定义授权、视图或高权限函数，需要纳入部署前审查。


## 学生名册扩展字段

管理端「账号管理 → 添加账号 → Excel 批量导入」支持每批最多 5,000 条数据、128 列、文件 20 MiB。
名册先识别表头并预览，全表参与校验，页面展示前 100 条；确认后导入所有识别记录。
专业名称沿用基础档案；手机号和邮箱沿用账户联系方式。性别、校区、专业代码、班号、学制、
招生与培养信息、出生／入学／预计毕业日期、民族、政治面貌、生源地、学生标记、
入学方式、外语类别、毕业中学、QQ 号码和考生来源写入单独的名册扩展表，关联既有账户。
学生和教师不会通过问答、自助账户或已有档案查询授权看到扩展字段，Dify 也不接收这些字段。
重导按账号更新非空值，保留未填字段、现有密码与授权；班号独立于作为权限依据的班级，招生学院也不会替代当前学院。
编号建议设为文本；日期支持 Excel 日期和常用书写格式，缺日或月时保留原有精度。
请在管理员会话下操作，不要把原始名册上传到通用知识库。
