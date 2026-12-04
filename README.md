# 智汇学工

## 启动双端框架 Demo

安装 Docker Compose 后，在仓库根目录运行 `docker compose up --build -d --wait`。学生手机布局入口为 `http://localhost:8080/`，教师电脑布局入口为 `http://localhost:8080/staff/`。应用默认只监听本机。运行 `docker compose down` 停止服务；反馈保存在数据库卷中。

学生阅读本项目开发方案中的真实页面说明并提交体验反馈，教师页面刷新后可查看提交总数及分类计数。此版本展示公开项目资料；校方政策问答、岗位认证和正式周报属于后续需求。体验环境限本机使用，请勿提交身份资料。

## 开发入口

- [开发方案与按需选用的专题提示词](docs/development.md)
- [单智能体启动、需求评估、开发测试及版本复核提示词](docs/agent-runbook.md)

文档验证使用 `python3 scripts/check_docs.py`。浏览器测试命令与依赖见 `.github/workflows/demo.yml`；测试需要已启动的 Demo。
