# 知识库与模型问答

自动部署使用[六个知识库](../dify/knowledge/README.md)：五个按资料类别划分，加一个「过期资料」库。`DIFY_DATASETS` 由部署清单按资料类别生成。下文的单库配置仅适用于独立接口测试。

## 有效期与历史资料

每份资料的 `expires_on` 是它仍有指导作用的最后一天，粒度到天：报名截止日或有场次活动的举行日，两者都有时以活动日期为准。当天仍现行，次日凌晨的整理把它归档（`state='archived'`）。规定、指引和介绍类资料没有失效日期，长期有效。

归档的资料离开原来的知识库，进入「过期资料」库保留一年，同时进入平台自己的历史目录（标题、关键词、摘要的二字索引）。问答检索工具在常规库没有结果时才查过期库，平台把过期库的候选与目录的候选一并按归档状态和适用对象校验后返回，引用标明「已过期，仅供参考」。一年后资料从过期库删除，只能通过目录按需检索；失效满十年后退出检索，只保留审核记录。运维手册见 `CLAUDE.md` 5c。

## 问答配置

问答的分类、检索和生成全部在 Dify Chatflow 内完成，平台不再直连模型。在宿主机私有 `.env` 填写 `DIFY_CHAT_BASE_URL`、`DIFY_STUDENT_CHAT_KEY`、`DIFY_TEACHER_CHAT_KEY`（见 `dify/API.md`）。

FastAPI 按角色、资料自己的院系、岗位和资料有效期过滤资料（只有学生信息带院系，其余资料全校可读），并把当前有效的已发布资料同步到 Dify 知识库（见下节）。Chatflow 返回后，平台对每个引用的 `version_id` 按当前授权复核，在返回前再次校验会话与资料是否仍有效。下载原件时重新做权限校验。教师统计依旧来自平台自身，不由模型计算。

API Key 留在宿主机私有 `.env`，不用写进前端或 Git。校内正式资料接入外部模型前先确认学校授权、服务保留策略和可出域范围。未选获准模型前只使用虚构测试资料。

## Dify 知识检索和索引同步

在校内 Dify 中创建供本平台独立使用的普通文本知识库，使用高质量索引并配置已获准的嵌入模型。使用支持 `/document/create-by-text`、`/documents/metadata` 和带元数据条件的 `/retrieve` 接口的版本。将知识库密钥写入宿主机私有 `.env`。

|配置项|填写内容|
|---|---|
|`DIFY_KNOWLEDGE_BASE_URL`|校内 Dify 知识库 API 基础地址，末尾包含 `/v1`|
|`DIFY_KNOWLEDGE_KEY`|Dify 知识库 API 密钥|
|`DIFY_DATASET_ID`|本平台专用知识库的 UUID|
|`DIFY_RERANK_PROVIDER`|可选。Dify 中已安装并授权使用的重排模型提供方标识|
|`DIFY_RERANK_MODEL`|可选。该提供方下的重排模型标识，与提供方同时填写|
|`DIFY_MIN_SCORE`|可选。Dify 结果的最低相关度得分，不小于 0；低于该值的片段不作为依据|

配置后重新创建应用容器。启用时，平台把当前有效的已发布政策、办事指引、活动和工作资料同步到该知识库。平台使用文本索引，Word 等文件的原件仍由系统按权限提供下载。确保这些已发布资料都获准进入该知识库。启用 Dify 检索后，回答由 Dify Chatflow 生成，平台只做引用复核。

重排模型是预留的接口。两项都填写时按模型重排，这是正式运行的方式。都留空时属于联调模式：平台改用 Dify 的加权混合得分排序，向量相似度占 0.7、关键词相似度占 0.3，嵌入模型取自该知识库自身的设置，应用启动时记录一条警告日志。联调模式只用于打通流程，不能作为「关键词加语义检索、再重排」的验收依据。之后在 Dify 中配置好获准的重排模型，填上这两项并重新创建应用容器即可，无需改动代码。

向量检索总会返回最接近的若干片段。不设最低得分时，与问题无关的提问也会列出最相近的资料。`DIFY_MIN_SCORE` 的量纲取决于 Dify 的排序方式，须按实际配置的得分分布填写。8 份样例的实测结果：

|检索配置|相关资料|无关资料|本次取值|
|---|---|---|---|
|联调模式，Weaviate 默认分词|0.45 以上|0.35 以下|0.4|
|联调模式，启用 GSE 中文分词|1.3 以上，两条同义或宽泛问法低于下限|0.53 至 1.43，并随知识库内容变化|1.3，仅够通过用例|
|重排模型，本地 `bge-reranker-base`|0.44 至 0.999，两条同义问法排序变差|0.03 以下|0.1|

联调模式的得分含 BM25 原始分，可以超过 1，无关资料与相关资料的区间重叠，无法用固定下限稳定区分。重排模型的得分在 0 到 1 之间，区分明显。

- 发布命令登记发布请求。后台创建文档，等待索引完成，写入版本元数据，再实际调用混合检索和已配置的重排进行验证。验证成功后在 PostgreSQL 切换发布版本，旧版本此前继续提供服务。
- 每次检索都按当前账号可看版本提交元数据条件，返回片段须匹配本地记录的 Dify 文档编号和版本标记。生成前及返回前重新检查资料状态。Dify 检索异常时页面提示暂不可用。
- 撤回或停用来源时，平台先停止问答检索和引用访问。后台随后删除远端文档。重启后继续处理已登记的任务。索引任务记录保存在 PostgreSQL，密钥不写入记录。
- 用 `docker compose exec -T app python campus_operations.py --operator your-id dify-status` 查看版本、索引状态、下次尝试时间和最近错误。索引失败时保留发布请求，修复 Dify 配置后由后台重新尝试。知识库应由本平台管理文档及 `ssap_version` 字段。

### 本地联调：Dify 加 Ollama

没有校内模型服务时，可以用本机 Ollama 的嵌入模型先打通流程，只使用虚构测试资料。

1. 用 Dify 官方 Compose 启动一套独立实例，只发布到宿主机回环地址。
2. 在 Dify 的 Marketplace 安装 Ollama 插件，执行 `ollama pull bge-m3`，在 Ollama 提供方下添加同名的 Text Embedding 模型并设为默认。Base URL 填 Dify 容器能访问到的 Ollama 地址。
3. 新建普通文本知识库，索引方式选高质量，嵌入模型选 `bge-m3`，再创建知识库 API 密钥。
4. 按上表填写三项连接配置，重排两项留空，`DIFY_MIN_SCORE` 按上表取值，重新创建应用容器。

- Ollama 不提供重排接口，所以联调时重排两项留空。需要验证重排链路时，Dify 的 Ollama 插件可以把 Rerank 模型的 Base URL 指向兼容的外部重排服务：地址以 `/rerank` 结尾，返回 `results[].relevance_score`。联调可以使用本地开源重排模型；正式运行接入的模型须经校方获准，并按同一组用例复测排序。
- 容器内的 `127.0.0.1` 不是宿主机。Ollama 运行在宿主机时，把它绑定到 Dify 所在 Docker 网桥的网关地址，在 Dify 的 `SSRF_PROXY_ALLOW_PRIVATE_IPS` 中放行该地址，并在宿主机防火墙上只对这个网桥放行 Ollama 端口。不要让 Ollama 监听 `0.0.0.0`。
- Dify 1.20.0 默认的 Weaviate 全文索引按词切分，无法匹配没有空格的中文，混合检索的全文一半对中文不起作用。在 Dify 的 `.env` 设置 `WEAVIATE_ENABLE_TOKENIZER_GSE=true` 和 `WEAVIATE_TOKENIZATION=gse` 可启用 GSE 分词。`semitechnologies/weaviate:1.39.13` 镜像缺少 GSE 的日语词典：把 `github.com/go-ego/gse v0.80.3` 的 `data/dict/jp/dict.txt` 挂载到容器内同名的相对路径（工作目录为 `/`），否则词典加载失败，全文检索返回空。设置后新建的知识库才生效。

## Dify 多场景调度

平台级 Dify 应用划分、学生与教师 Chatflow、研判与审核 Workflow、信息 Agent 的职责边界见 [Dify 多场景调度设计](dify-orchestration-design.md)。四个应用已发布，DSL 与运行记录在 `dify/` 目录。知识库由平台索引同步，分类、检索和生成在 Dify 内完成；权限及资料版本仍由平台在返回前复核。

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

支持 PDF（有文字层的页直接取文字，没有的页做文字识别）、DOCX（段落及表格）、XLSX 与 XLS（Excel 97-2003；可见工作表的值）、PPTX（主要文本及表格）、TXT、Markdown、CSV、JSON，以及以别的扩展名保存的 HTML、RTF 和旧版 Word（经 antiword）；按文件内容而不是扩展名选择解析方式。未支持旧版 PPT、加密文件或公式计算。每个文件最多 100 MiB、提取文本最多 30 万字符（2026-12-17 由 20 MiB、5 万字符放宽）；每批最多 30 份、256 MiB。同一版本内容改变时需新版本号；批量导入出错回滚。运营人员从宿主机执行导入，不开放师生自行上传。


## 真实知识库验收

在独立演示数据库和独立 Dify 知识库运行。只配置 Dify 知识检索，由界面直接展示检索证据，可单独验证检索效果。启动服务后，在宿主机使用开发环境中安装的 Playwright 运行：

```sh
set -a
. ./.env
set +a
SSAP_TEST_DIFY=1 npx playwright test tests/knowledge.spec.cjs --workers=1
```

测试导入八种文件，等待各版本通过真实 Dify 混合检索验证并发布，检查学生与教师可见范围、原件下载和远端撤回。测试数据库应在每次运行前单独准备。还会提交同一资料的新版本，检查索引切换和旧引用失效。未配置重排模型时用例同样适用，但属于联调模式，重排效果须另配重排模型后单独记录。

另有两个用例默认跳过，按需开启：

- 索引失败与恢复：用 `SSAP_TEST_DIFY_OUTAGE` 和 `SSAP_TEST_DIFY_RESTORE` 指定中断、恢复嵌入服务的命令。用例在中断期间提交新版本，确认失败信息可查、旧版继续生效且原件可访问，恢复后新版本自动完成索引。
- 生成式回答：应用配置了生成模型后，设置 `SSAP_TEST_GENERATION=1`。用例导入一份合成政策和一份合成岗位资料，学校名称和条款均为虚构，确认回答带引用、原件链接可用，并在新版生效后引用新版；岗位资料只对教师生效。演示样例带有「演示」标注，部分模型不引用，所以这一项使用不带标注的合成资料。前三个用例要求未配置生成模型，需分开运行。

```sh
# 联调模式或已配置重排模型，未配置生成模型
SSAP_TEST_DIFY=1 npx playwright test tests/knowledge.spec.cjs --workers=1
# 已配置生成模型
SSAP_TEST_DIFY=1 SSAP_TEST_GENERATION=1 npx playwright test tests/knowledge.spec.cjs --workers=1 --grep 合成
# 中断与恢复命令由测试环境提供
SSAP_TEST_DIFY=1 SSAP_TEST_DIFY_OUTAGE='…' SSAP_TEST_DIFY_RESTORE='…' \
  npx playwright test tests/knowledge.spec.cjs --workers=1 --grep 索引失败
```
