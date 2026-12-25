# 智绘学工

## 启动学生端和教师工作台

本机需要 Python 3.10 或更高版本和正在运行的 Docker。Windows、macOS 可使用自带 Compose 的 Docker Desktop，Linux 需要 Docker Engine 和 Compose V2。Compose 须支持 `up --wait`。

在项目根目录执行对应命令。

| 系统 | 命令 |
| --- | --- |
| Windows（PowerShell 或命令提示符） | `.\start.cmd` |
| macOS / Linux | `./start.sh` |

脚本检查 Python、Docker 和 Compose，按需创建 `.venv`，生成初始密码，构建镜像并等待应用与数据库通过健康检查。应用所需的 Python 和 Node.js 依赖由镜像构建过程安装。Python 依赖默认从 PyPI 安装；PyPI 访问缓慢时，在 `.env` 中把 `PIP_INDEX_URL` 设为镜像地址（如 `https://pypi.tuna.tsinghua.edu.cn/simple`）后重新运行启动脚本。启动成功后访问 `http://localhost:8080/login`，登录后进入学生端或教师端。应用默认只监听本机。

重复运行启动脚本会使用已有的 `.env` 和数据库卷。运行 `docker compose down` 停止服务，数据库卷继续保存账号、资料和统计。

学生端包含政策问答、学院活动和办事指引。教师工作台包含议题看板、专题详情、教师 Agent 问答、工作资料库、周报与趋势、数据口径。首次启动需要管理员导入已获准的来源、资料及匿名数据。具体命令见[运行手册](docs/operations.md)。

## 接入 Dify 并试跑知识库

已启用自动部署的服务器继续使用 `git pull && ./start.sh`。脚本根据 `DIFY_DEPLOY_CONFIG` 检查现有 Dify 服务、更新运行时和工作流，执行双端验收。运行时管理的识别条件、一次性配置和启动报告见 [Dify 自动部署](dify/README.md#双端自动部署与验收)。

手动接入时，在宿主机私有 `.env` 填入 Dify Chatflow 的 API 地址与学生、教师两个应用的 Key，重建 app 容器即可。问题分类、检索、重排和生成全部在 Dify 内完成，平台只做权限与引用复核。未配置时问答接口返回「暂不可用」。

[Chatflow 配置、文件导入与八格式演示](docs/knowledge-model.md) · [Dify 应用清单与 DSL](dify/README.md)

## 登录与身份管理

访问 `http://localhost:8080/login`。学生账号为 `student01`，教师账号为 `teacher01`。初始密码分别保存在本机项目根目录私有文件 `.env` 的 `STUDENT_DEMO_PASSWORD` 和 `TEACHER_DEMO_PASSWORD` 中。首次启动时将账号写入数据库；重启保留密码和启用状态。升级已有部署时保留原数据库卷，执行同一个启动脚本。已有自定义 `.env` 时，请确认包含两个初始密码字段。

学生只能查本人可见知识和服务。教师可查岗位资料，取得研判授权后可查询本院趋势。访问其他角色页面时返回本人入口。业务接口对未登录请求返回 401，对无权访问的账号返回 403。会话有效期为八小时。部署到 HTTPS 环境时设置 `COOKIE_SECURE=true`；应用经 cloudflared、nginx 等反向代理对外提供服务时，还要把 `FORWARDED_ALLOW_IPS` 设为容器看到的代理地址（Docker 发布端口时是 Compose 网络的网关，例如 `172.18.0.1`），否则浏览器带来的 `Origin` 与应用认定的 `http` 地址不一致，带来源校验的写接口会返回 403。

部署管理员运行 `docker compose exec app python identity.py list` 可查看账号、角色和状态。以下命令接在 `docker compose exec app python identity.py` 后执行。

|命令|用途|
|---|---|
|`create 学号 student` 或 `create 工号 teacher`|创建账号，交互输入密码|
|`role 账号 teacher`|设为教师角色；学生角色使用 student|
|`disable 账号` / `enable 账号`|停用或恢复账号|
|`password 账号`|交互输入新密码|

变更密码、角色或启用状态时，数据库同时撤销该账号已有会话。管理员通过部署主机命令行操作。

### 学校统一认证接入

本地凭据验证由 `identity.authenticate` 完成。未来学校认证回调验证成功后，通过预留的 `identity_links(issuer, subject, account_id)` 查找经管理员确认关联的有效内部账号，复用 `issue_session` 创建会话。业务权限继续由内部角色决定。学校协议和回调需在获得校方配置后接入。

## 开发入口

- [架构与模块地图](docs/architecture.md)
- [开发方案与按需选用的专题提示词](docs/development.md)
- [单智能体启动、需求评估、开发测试及版本复核提示词](docs/agent-runbook.md)
- [测试入口与约定](tests/README.md)
- [云上校友圈榜单采集服务：微信自动化、页面文字读取与守护](campuswall/README.md)
- [Dify 应用清单与自动部署](dify/README.md)

文档与静态检查使用 `python3 scripts/check_docs.py`、`python3 dify/apps/render_dsl.py --check`；
前端单元测试在 `web/` 运行 `npm test`。Python 与浏览器测试的本地隔离运行方式见
[tests/README.md](tests/README.md)，浏览器测试命令与依赖见 `.github/workflows/demo.yml`；浏览器测试需要已启动的应用和隔离测试数据库。
