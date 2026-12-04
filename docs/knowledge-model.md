# 知识库与模型问答

## 三项配置

先按项目入口启动，在宿主机私有 `.env` 填写：

```dotenv
MODEL_BASE_URL=https://your-provider.example/v1
MODEL_API_KEY=replace-with-your-key
MODEL_NAME=your-provider-model-id
```

Base URL 是模型服务给出的 OpenAI-compatible API 根地址（通常包含 `/v1`，不附加 `/chat/completions`）。模型 ID 与 Key 由服务方提供；服务须支持非流式 Chat Completions 文本回复。设置三项后运行 `docker compose up -d --wait --force-recreate app`，无需重建数据库或镜像。三项都移除可切回资料检索模式。若继续用 Dify Workflow，保留原 Dify 设置并移除这三项；两种模式不能混用。

FastAPI 按角色、院系、岗位和资料有效期过滤，再根据标签和正文匹配片段。配置模型后，只发送问题、已授权资料的标题、适用范围、编号及短片段。平台校验模型返回的引用序号，并在返回前复核会话与资料是否仍有效。下载原件时重新做权限校验。教师统计依旧来自平台自身，不由模型计算。

API Key 留在宿主机私有 `.env`，不用写进前端或 Git。校内正式资料接入外部模型前先确认学校授权、服务保留策略和可出域范围。未选获准模型前只使用虚构测试资料。当前检索以标签和正文片段为基础，不等同于已开通 Dify 知识库的语义检索与重排。

## 实际点检

在**新的演示数据库**执行：

```sh
docker compose exec -T app python -m scripts.knowledge_seed /tmp/ssap-samples --load-demo
```

这会生成并发布 8 份明确标记为虚构的样例；不要在正式实例执行。使用启动时生成的 `student01` 登录，在问答输入「实习证明怎么申请」，确认答复包含示例材料、提供原文，并可下载 DOCX。再用学生身份询问「岗位督导」，不应该拿到教师文件；用 `teacher01` 在教师 Agent 查询同样的问题，可以检索受岗位授权的样例。样例发生冲突时不覆盖已有资料，需使用新演示实例。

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
docker compose cp ./knowledge-private app:/tmp/ssap-import
docker compose exec -T app python campus_operations.py --operator your-id import-files /tmp/ssap-import/manifest.json
docker compose exec -T app python campus_operations.py --operator your-id review internship-guide
docker compose exec -T app python campus_operations.py --operator your-id publish internship-guide 2026-01
```

支持 PDF（须有文本层）、DOCX（段落及表格）、XLSX（可见工作表的值）、PPTX（主要文本及表格）、TXT、Markdown、CSV、JSON。未支持 OCR、旧版 Office、带密码文件或公式计算。每个文件最多 8 MiB、提取文本最多 5 万字符；每批最多 30 份、32 MiB。同一版本内容改变时需新版本号；批量导入出错回滚。运营人员从宿主机执行导入，不开放师生自行上传。
