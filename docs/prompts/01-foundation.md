# 01 · 工程基础与持续集成

## 执行提示词

你是本项目唯一的开发智能体。读取[总体开发方案](../development.md)与[分支、测试和合并要求](../agent-runbook.md)。检查当前双端平台并复用现有认证和部署实现。本次负责工程基础与持续集成。从最新 main 为本次需求创建或继续独立分支（命名前缀可参考 `chore/foundation-ci`）。仅实现本轮选中的验收场景。

### 实现范围

建立 apps/student-web、apps/staff-web、services/api、packages/contracts、tests/e2e 和部署目录。固定 Python、Node、PostgreSQL 版本并提交依赖锁文件。创建两个 Vue 3 入口和 FastAPI 健康接口，数据库就绪检查须实际执行查询。

### 自动测试与实测

为全新数据库执行迁移并再次启动；连通两个正式构建产物与 API。提供 make check、make integration、make e2e 命令并在 PR 工作流逐一运行。覆盖格式、类型、pytest、前端构建、数据库迁移和两个页面的浏览器访问。

### 交付与合并

PR 检查与 main 复测工作流、环境变量示例、启动命令、健康检查结果。设置稳定的必需检查名称；具备管理权限时配置 main 的合并请求与必需检查规则，读取配置验证；否则记录待配置事项。 在 PR 中附上测试命令、真实结果与对应提交编号。按公共执行说明完成检查、合并和 main 复测。
