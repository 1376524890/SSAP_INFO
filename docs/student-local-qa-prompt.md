# 给本地 Agent 的动态联调指令

目标：验收智汇学工 PR #12 的学生端身份／历史、Dify 意图和检索、六种答复结果。Dify 节点配置遵循 `docs/dify-orchestration-design.md` 与 `docs/student-workflow.md`；本次只验学生意图 Workflow，不扩展教师研判和信息 Agent 后续工作流。以实际 PR head 为准，不直接改 main、修改生产、清理现有卷、合并或部署。先输出 `git rev-parse HEAD` 与测试环境，基于该提交使用临时工作区。仅用合成资料。缺本地已配置的 Key、模型或实例时，明确标记哪一项未运行；不要索要、回显、打印或提交任何密钥。

## 1. 环境和静态闸门

读取 `docs/dify-orchestration-design.md`、`docs/student-dialogue-design.md`、`docs/student-identity-history.md`、`docs/student-workflow.md`、`docs/knowledge-model.md`。在全新隔离 Compose 环境或隔离 PostgreSQL 准备测试库，并为 Dify 建独立 Classic Knowledge Base（高质量、已配 embedding）。浏览器用例默认 `localhost:8080`；若端口已供其他业务使用，不覆盖，隔离服务／端口后在测试工作区配置对应 URL。使用临时账号和库。依赖安装后执行：

```bash
python3 scripts/check_docs.py
python -m unittest discover -s tests/python -v
(cd web && npm ci --no-audit --no-fund && npm run typecheck && npm run build)
node --check tests/student-outcomes.spec.cjs
```

如宿主机 Python 未装依赖，可在测试容器逐个将测试文件送入 `docker compose exec -T app python -`，命令见现有 CI。浏览器使用项目的 Playwright 1.56.1 与 Chrome；如需替代浏览器用 `SSAP_TEST_CHROMIUM` 指向该机兼容 Chromium。

## 2. 四组动态验证

1. **没有 Dify 与生成模型。** 用 `./start.sh`（Windows 用 `start.cmd`）生成演示账号并启动。在可信的测试 .env 仅向本地测试进程导出必要环境。运行 `npx playwright test tests/demo.spec.cjs tests/student-outcomes.spec.cjs --workers=1`。核对登录即进入统一对话、同页补充事项、部分答复、同范围冲突及不同范围不是冲突、无依据、资料撤回。跨两个独立浏览器会话，验证本人能找回历史；别人即使拿到本人对话 ID，读、续问、删仍返回 404；兼任切换前一 Cookie 失效。不要把账号测试密码写入报告。
2. **开启真实 Dify 检索，先不开生成和路由。** 配置私有 `DIFY_KNOWLEDGE_*`、`DIFY_DATASET_ID`，按手册填配对的 `DIFY_RERANK_PROVIDER/MODEL`，重建测试 app。跑 `SSAP_TEST_DIFY=1 npx playwright test tests/knowledge.spec.cjs tests/student-outcomes.spec.cjs --workers=1`。每次新跑用新测试库，不提前导入重复样例。核对发布待索引、新版生效、旧链接 404、角色/岗位隔离；用 Dify 日志检查实际重排与元数据过滤。遇到英文或短文档召回差，记录问题、Top3 及来源，不调宽权限来让用例通过。故障演练只中断你拥有的隔离嵌入服务，传入 `SSAP_TEST_DIFY_OUTAGE/RESTORE` 后另跑索引失败用例；恢复后检查旧版到新版切换。
3. **开启真实意图 Workflow 和生成。** 按手册和 `docs/dify-orchestration-design.md` 第 5 节搭建并发布意图 Workflow：User Input → Question Classifier → 三个 Template → Variable Aggregator → Output。混合问题仍走 knowledge 通用检索，不添加 Parameter Extractor、Iteration、Knowledge Retrieval 或 Agent 节点。先独立验 `data.status=succeeded` 及三个合法 `intent`。平台启用 `DIFY_ROUTER_BASE_URL/WORKFLOW_KEY/APP_ID`；生成只选 `MODEL_*` 或单独回答 Workflow，二者不混。生成用例：`SSAP_TEST_DIFY=1 SSAP_TEST_GENERATION=1 npx playwright test tests/knowledge.spec.cjs --workers=1 --grep 合成`。再实际点学生问答：明确问题不打分类接口；难判问题才进入；超时、限流、无效标签回到通用检索；生成异常且有证据时保留审过的来源，检索故障时提示不可用。通过已脱敏的 Workflow 日志验证：同账号同应用标识稳定，不同账号或不同应用不同，轮换同应用 Key 不变，无实名认证字段。通过路由直接 API 得到正确标签不算平台端测试。
4. **A/B 对照。** 同一冻结题集、同一知识库/版本、同模型和重排配置，比较路由关闭与开启。题集至少覆盖：实习证明完整、缺项、同范围时限/材料冲突、境内外范围不同、澄清后只补事项、旧事项不污染新问题、无依据、无权、撤回、服务慢/断，以及「新生报到」「交换生申请」。普通问题和难判问题分别记录样本数、正确引用／引用分母、正确澄清/待核／分母、P50/P95、分类调用数及降级率。样本不足时不要宣称性能收益。上线硬门是测试集无越权、撤回及链接校验全通过、明确问题新增分类调用为零。按照试点同意的预算评估 P95；没有预算就只交报告，保持可选路由关闭。

## 3. 回报格式

逐项输出「通过 / 失败 / 未运行」、提交 SHA、所用 Dify/模型版本、配置模式（不含密钥）和可复验步骤。失败要给可复制的最小输入、期望与实际、归类（平台权限、索引、召回、分流、生成、前端），保留已脱敏证据。分清真实服务与模拟。若需要代码修复，从验证提交开单独分支，不合并、不发布；正式 SSO、数据留存和真实用户接入不在本地联调授权范围。
