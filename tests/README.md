# 测试入口与约定

| 层 | 文件 | 怎么跑 | 说明 |
|---|---|---|---|
| 文档与 DSL | `scripts/check_docs.py`、`dify/apps/render_dsl.py` | `python3 scripts/check_docs.py`；`python3 dify/apps/render_dsl.py --check` | 不需要数据库 |
| 前端单元测试 | `web/*.test.mjs` | `cd web && npm test` | Node 22（`node --test`），不需要构建 |
| 前端类型与构建 | `web/` | `cd web && npm run typecheck && npm run build` | 与 Dockerfile 的 client 阶段一致 |
| Python 单元/集成 | `tests/python/test_*.py` | 在隔离环境内 `python -m unittest discover -s tests/python` | 部分用例无数据库也会跳过；数据库用例需要 `DATABASE_URL`（CI 用所有者连接） |
| RLS | `tests/rls_live.py` | `tests/isolated/run.sh` | 验证 `ssap_app` 运行时角色与隔离测试账号 |
| 采集器 | `campuswall/tests/` | `python3 -m unittest discover -s campuswall/tests -t campuswall` | 无需显示器；CI 用 `xvfb-run` |
| 浏览器 | `tests/*.spec.cjs` | 按 `.github/workflows/demo.yml` 的命令 | 需要已启动的应用；`SSAP_TEST_DIFY=1` 才跑真实 Dify 用例 |

## 本地回归

`tests/isolated/run.sh [镜像]` 复用已有应用镜像、挂载当前工作区，在一次性 Docker 网络和
PostgreSQL 上按 CI 顺序执行迁移、`render_dsl --check`、`compileall`、`check_docs`、
`tests/rls_live.py`、对话标题检查、`tests/python`。它不会触碰正式实例的容器、网络或数据库。
`tests/isolated/keep.sh up|run|down` 是常驻版本，便于反复迭代。

## 约定

- 纯函数用例应能脱离数据库运行；需要数据库的用例用 `@unittest.skipUnless(os.getenv("DATABASE_URL"), ...)` 跳过。
- 用例清理自己创建的数据库行（注意外键，例如 `campus_record_changes` 先于 `campus_record_imports` 删除）。
- 浏览器用例默认在一次性数据库上运行；`tests/demo.spec.cjs` 的 `project-ci` 来源对已有库不幂等，重跑前清库。
- 不要对正式 app 容器运行 `tests/python`；用 `tests/isolated/run.sh` 或 `keep.sh`。
- 新增 `tests/python/test_*.py` 会被 `unittest discover` 自动发现，无需登记。
