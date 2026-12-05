# 知识库与模型问答

## 三项配置

先按项目入口启动，在宿主机私有 `.env` 填写：

```dotenv
MODEL_BASE_URL=https://your-provider.example/v1
MODEL_API_KEY=replace-with-your-key
MODEL_NAME=your-provider-model-id
```

Base URL 是模型服务给出的 OpenAI-compatible API 根地址（通常包含 `/v1`，不附加 `/chat/completions`）。模型 ID 与 Key 由服务方提供；服务须支持非流式 Chat Completions 文本回复。设置三项后运行 `docker compose up -d --wait --force-recreate app`，无需重建数据库或镜像。三项都移除可切回资料检索模式。若继续用 Dify Workflow，保留原 Dify 设置并移除这三项；两种回答生成方式不能混用，均可配合 Dify 知识检索。

FastAPI 按角色、院系、岗位和资料有效期过滤。启用 Dify 知识库时，按允许查看的版本执行混合检索，配置了重排模型时再由模型重排。配置模型后，只发送问题、已授权资料的标题、适用范围、编号及短片段。平台校验模型返回的引用序号，并在返回前复核会话与资料是否仍有效。下载原件时重新做权限校验。教师统计依旧来自平台自身，不由模型计算。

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

配置后重新创建应用容器。启用时，平台把当前有效的已发布政策、办事指引、活动和工作资料同步到该知识库。平台使用文本索引，Word 等文件的原件仍由系统按权限提供下载。确保这些已发布资料都获准进入该知识库。启用 Dify 检索后，回答生成仍可独立选择直连模型、Dify Workflow 或只展示带引用的依据。

重排模型是预留的接口。两项都填写时按模型重排，这是正式运行的方式。都留空时属于联调模式：平台改用 Dify 的加权混合得分排序，向量相似度占 0.7、关键词相似度占 0.3，嵌入模型取自该知识库自身的设置，应用启动时记录一条警告日志。联调模式只用于打通流程，不能作为「关键词加语义检索、再重排」的验收依据。之后在 Dify 中配置好获准的重排模型，填上这两项并重新创建应用容器即可，无需改动代码。

向量检索总会返回最接近的若干片段。不设最低得分时，与问题无关的提问也会列出最相近的资料。`DIFY_MIN_SCORE` 的量纲取决于 Dify 的排序方式，须按实际配置的得分分布填写。8 份样例的实测结果：

|检索配置|相关资料|无关资料|本次取值|
|---|---|---|---|
|联调模式，Weaviate 默认分词|0.45 以上|0.35 以下|0.4|
|联调模式，启用 GSE 中文分词|1.3 以上，两条同义或宽泛问法低于下限|0.53 至 1.43，并随知识库内容变化|1.3，仅够通过用例|
|重排模型，本地 `bge-reranker-base`，8 份演示样例|0.44 至 0.999，两条同义问法排序变差|0.03 以下|0.1|
|重排模型，本地 `bge-reranker-base`，65 份虚构评测资料|0.23 以上|0.09 以下，最高的是与问题同主题的岗位资料|0.1；开发集上 0.10 至 0.20 结果相同|

联调模式的得分含 BM25 原始分，可以超过 1，无关资料与相关资料的区间重叠，无法用固定下限稳定区分。原因是 Dify 计算加权得分时，把全文检索的原始 BM25 分当作向量相似度使用。重排模型的得分在 0 到 1 之间，区分明显。下限须按实际配置的模型和资料重新测定，见下文的检索质量评测。

### 排序、摘录和交给模型的内容

Dify 返回片段后，平台只对当前账号可看的资料做三步处理：

- 近似资料：配置了重排模型时，重排得分与最高分相差不超过 0.05 的资料里，问题中直接出现其检索关键词的排到前面。不足 3 个字符的关键词不算，避免「考试」「宿舍」这类通用词把无关资料提前。联调模式的得分不在同一量纲，不做这一步。因此检索关键词要填资料的通用叫法，非中文资料同时填写中文叫法。
- 摘录：每份资料最多两段，按片段的重排得分选取。较长的资料在 Dify 中会把标题单独分成一段，这一段常拿到最高分，摘录却只有标题；有正文片段时不取它。它仍参与资料的排名。
- 交给回答模型：排在首位的资料不超过 6000 字符时整篇发送，其余资料和更长的首位资料只发检索片段。片段按重排得分挑选，跨语言时并不可靠：中文问题检索一份英文指引，实测「后续步骤」片段 0.56，含成绩单和推荐信的片段只有 0.0009，只发片段时模型回答无法确认要交什么。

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
- Dify 1.20.0 默认的 Weaviate 全文索引按词切分，无法匹配没有空格的中文，混合检索的全文一半对中文不起作用。`semitechnologies/weaviate:1.39.13` 镜像不带 GSE 分词的词典，需要把 `github.com/go-ego/gse v0.80.3` 的词典文件挂载到容器内同名的相对路径（工作目录为 `/`），否则词典加载失败，全文检索返回空。设置后新建的知识库才生效。有两种词典：
  - 日语词典：Dify 的 `.env` 设 `WEAVIATE_ENABLE_TOKENIZER_GSE=true`、`WEAVIATE_TOKENIZATION=gse`，挂载 `data/dict/jp/dict.txt`。实测它把中文切成单字、英文切成单个字母，全文检索只能按单字命中，「材料」这类通用字也能命中。
  - 中文词典：Weaviate 1.39.13 自带 `gse_ch`。Dify 1.20.0 没有对应的环境变量映射，要在 Weaviate 服务上直接设 `ENABLE_TOKENIZER_GSE_CH=true`，`.env` 设 `WEAVIATE_TOKENIZATION=gse_ch`，挂载 `data/dict/zh/s_1.txt` 和 `data/dict/zh/t_1.txt`。实测中文按词切分（实习／证明／办理），英文仍是单字母。
  - 65 份评测资料上，两种词典的最终名次和拒答结果相差不超过一题，排序主要靠向量检索和重排模型。中文词典下，口语化的单字提问（去盖个章）会失去全文命中。是否换用由部署方决定，换词典后只对新建的知识库生效，不要把旧索引和新配置混用。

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


## 不依赖密钥的回归

平台自身的检索和授权逻辑用脚本化的 Dify 与模型接口做固定回归，只需要 Compose 里的 PostgreSQL：

```sh
docker compose exec -T app python -m unittest discover -s tests/python -v
```

检查发给 Dify 的权限标记只含当前账号可看的版本、标记不符即拒绝、交给回答模型的依据不含岗位资料、近似资料的排序、阈值拒答、换版、撤回、超过 50 份时的分批合并，以及索引失败时旧版继续服务。接口是模拟的，通过只说明平台逻辑正确，不代表真实 Dify 或真实模型通过。

## 检索质量评测

评测集在 `tests/retrieval/`，全部是虚构资料和问题，在开发修复之前冻结：`corpus.json` 是青禾大学的 65 份资料，学生可见 60 份（超过一次请求 50 份的上限），含同词不同主题、主题近似、非中文资料和三类岗位资料；`questions_dev.json` 18 题只用于调整，`questions_holdout.json` 15 题只在方案定稿后运行。在隔离实例的应用容器里执行：

```sh
python scripts/retrieval_eval.py load tests/retrieval/corpus.json --phase 1
python scripts/retrieval_eval.py ask tests/retrieval/questions_dev.json --out /tmp/dev.jsonl --repeat 3
python scripts/retrieval_eval.py crossbatch tests/retrieval/questions_dev.json
python3 scripts/retrieval_report.py /tmp/dev.jsonl --labels 开发集
```

`ask` 逐题记录关键词、向量、候选池、加权和重排各阶段的名次与得分、平台最终引用、延迟和 Dify 请求数；加 `--generation` 时同时调用已配置的回答模型并检查要点。Dify 接口一次只返回一种检索配置的最终得分，所以各阶段是分别请求得到的对照测量，分数不同量纲，不能相互比较。`--phase 2` 登记第二版资料后复问，检查引用的是新版。样本很小，报告只给分子和分母。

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
