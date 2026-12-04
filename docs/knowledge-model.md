# 知识库与模型问答

## 三项配置

先按项目入口启动，在宿主机私有 `.env` 填写：

```dotenv
MODEL_BASE_URL=https://your-provider.example/v1
MODEL_API_KEY=replace-with-your-key
MODEL_NAME=your-provider-model-id
```

Base URL 是模型服务给出的 OpenAI-compatible API 根地址（通常包含 `/v1`，不附加 `/chat/completions`）。模型 ID 与 Key 由服务方提供；服务须支持非流式 Chat Completions 文本回复。设置三项后运行 `docker compose up -d --wait --force-recreate app`，无需重建数据库或镜像。三项都移除可切回资料检索模式。若继续用 Dify Workflow，保留原 Dify 设置并移除这三项；两种回答生成方式不能混用，均可配合 Dify 知识检索。

FastAPI 按角色、院系、岗位和资料有效期过滤。启用 Dify 知识库时，按允许查看的版本执行混合检索与模型重排。配置模型后，只发送问题、已授权资料的标题、适用范围、编号及短片段。平台校验模型返回的引用序号，并在返回前复核会话与资料是否仍有效。下载原件时重新做权限校验。教师统计依旧来自平台自身，不由模型计算。

API Key 留在宿主机私有 `.env`，不用写进前端或 Git。校内正式资料接入外部模型前先确认学校授权、服务保留策略和可出域范围。未选获准模型前只使用虚构测试资料。

## Dify 知识检索和索引同步

在校内 Dify 中创建供本平台独立使用的普通文本知识库，使用高质量索引，配置已获准的嵌入和重排模型。使用支持 `/document/create-by-text`、`/documents/metadata` 和带元数据条件的 `/retrieve` 接口的版本。将知识库密钥写入宿主机私有 `.env`。

|配置项|填写内容|
|---|---|
|`DIFY_KNOWLEDGE_BASE_URL`|校内 Dify 知识库 API 基础地址，末尾包含 `/v1`|
|`DIFY_KNOWLEDGE_KEY`|Dify 知识库 API 密钥|
|`DIFY_DATASET_ID`|本平台专用知识库的 UUID|
|`DIFY_RERANK_PROVIDER`|Dify 中已安装并授权使用的重排模型提供方标识|
|`DIFY_RERANK_MODEL`|该提供方下的重排模型标识|

配置后重新创建应用容器。启用时，平台把当前有效的已发布政策、办事指引、活动和工作资料同步到该知识库。平台使用文本索引，Word 等文件的原件仍由系统按权限提供下载。确保这些已发布资料都获准进入该知识库。启用 Dify 检索后，回答生成仍可独立选择直连模型、Dify Workflow 或只展示带引用的依据。

- 发布命令登记发布请求。后台创建文档，等待索引完成，写入版本元数据，再实际调用混合检索和重排进行验证。验证成功后在 PostgreSQL 切换发布版本，旧版本此前继续提供服务。
- 每次检索都按当前账号可看版本提交元数据条件，返回片段须匹配本地记录的 Dify 文档编号和版本标记。生成前及返回前重新检查资料状态。Dify 检索异常时页面提示暂不可用。
- 撤回或停用来源时，平台先停止问答检索和引用访问。后台随后删除远端文档。重启后继续处理已登记的任务。索引任务记录保存在 PostgreSQL，密钥不写入记录。
- 用 `docker compose exec -T app python campus_operations.py --operator your-id dify-status` 查看版本、索引状态、下次尝试时间和最近错误。索引失败时保留发布请求，修复 Dify 配置后由后台重新尝试。知识库应由本平台管理文档及 `ssap_version` 字段。

## 实际点检

在**新的演示数据库**执行：

```sh
docker compose exec -T app python -m scripts.knowledge_seed /app/test-results/ssap-samples --load-demo
```

这会生成 8 份明确标记为虚构的样例并提交发布；不要在正式实例执行。使用启动时生成的 `student01` 登录，在问答输入「实习证明怎么申请」，确认答复包含示例材料、提供原文，并可下载 DOCX。再用学生身份询问「岗位督导」，不应该拿到教师文件；用 `teacher01` 在教师 Agent 查询同样的问题，可以检索受岗位授权的样例。样例发生冲突时不覆盖已有资料，需使用新演示实例。

## 导入自己的文件

1. 按[运行手册](operations.md)登记获准来源。在私有目录放原件和 UTF‑8 编码的 `manifest.json`，清单是 JSON 数组。每条记录使用现有资料元数据，增加相对路径 `file`，不需要 `body`。没有官方原文链接时省略 `original_url`；引用将提供按权限下载的原件。
2. 把目录复制到应用容器的临时目录并导入。新版本处于待审状态，不能被问答检索。
3. 审阅并发布。修订时使用新版本号；撤回之后，原链接和问答命中一起失效。

```json
[
  {
    "file": "实习证明.docx",
    "document": "internship-guide",
    "source": "approved-source",
    "version": "2026-01",
    "title": "实习证明办理说明",
    "category": "政策",
    "keywords": ["实习证明", "校外实习"],
    "publisher": "信息学院",
    "audience": "适用学生",
    "department": "信息学院",
    "audience_roles": ["student"],
    "effective_on": "2026-01-01"
  }
]
```

```sh
docker compose cp ./knowledge-private app:/app/ssap-import
docker compose exec -T app python campus_operations.py --operator your-id import-files /app/ssap-import/manifest.json
docker compose exec -T app python campus_operations.py --operator your-id review internship-guide
docker compose exec -T app python campus_operations.py --operator your-id publish internship-guide 2026-01
```

支持 PDF（须有文本层）、DOCX（段落及表格）、XLSX（可见工作表的值）、PPTX（主要文本及表格）、TXT、Markdown、CSV、JSON。未支持 OCR、旧版 Office、带密码文件或公式计算。每个文件最多 8 MiB、提取文本最多 5 万字符；每批最多 30 份、32 MiB。同一版本内容改变时需新版本号；批量导入出错回滚。运营人员从宿主机执行导入，不开放师生自行上传。


## 真实知识库验收

在独立演示数据库和独立 Dify 知识库运行。只配置 Dify 知识检索，由界面直接展示检索证据，可单独验证检索效果。启动服务后，在宿主机使用开发环境中安装的 Playwright 运行：

```sh
set -a
. ./.env
set +a
SSAP_TEST_DIFY=1 npx playwright test tests/knowledge.spec.cjs --workers=1
```

测试导入八种文件，等待各版本通过真实 Dify 混合检索验证并发布，检查学生与教师可见范围、原件下载和远端撤回。测试数据库应在每次运行前单独准备。还会提交同一资料的新版本，检查索引切换和旧引用失效。若要验收生成式回答的质量，须额外配置实际用于生成回答的模型。
