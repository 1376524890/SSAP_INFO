# 管理端：模型接入与人民币计费概览

输入供应商的官方 OpenAI 兼容 API 地址和 Key 后，页面自动读取模型和可用计费数据。已保存的配置在页面可见期间每分钟刷新，也可立即刷新。同步使用只读接口；只有显式点击连通性测试或「分析看板」才会调用文本生成。配置仅用于管理端模型，不修改 Dify 工作流。

| 服务 | 模型列表 | 单价 | 余量 |
| --- | --- | --- | --- |
| DeepSeek | 官方模型接口 | [官方人民币价目表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)；不混淆峰谷、缓存命中和未命中 | [账户余额](https://api-docs.deepseek.com/zh-cn/api/get-user-balance/) |
| OpenRouter | [官方目录](https://openrouter.ai/docs/api/api-reference/models/get-models) | 目录内美元单价按人民币展示 | [Key 额度](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key)；有权限时另显示[账户余额](https://openrouter.ai/docs/api/api-reference/credits/get-credits) |
| 通义千问、智谱 | 官方兼容接口；不返回列表时可填模型 ID | 暂无直接同步 | 暂无直接同步 |

美元按 Frankfurter 最近公布的 USD/CNY 参考汇率折算，显示汇率日期。历史美元用量同样按展示时的参考汇率估算，不能当作原结算额。接口不可用、缺失价格或缺少权限会独立标记，真实零元仍显示为零。手填单价仅用于本地用量估算，不覆盖上游目录。未识别的 URL 不发送 Key；所有带密钥的请求仅发往已适配的固定官方地址，不跟随重定向。

## 官方 Base URL 预设

[Models.dev](https://models.dev/) 用于发现候选服务商；运行时地址由后端固定配置，并按以下官方文档校验。填到版本或兼容 API 根路径即可，不拼接 `/models` 或 `/chat/completions`。切换服务商时会清空未保存的 Key，不使用上一个服务商的 Key 访问新地址。

| 服务商 | Base URL | 官方文档 |
| --- | --- | --- |
| DeepSeek | `https://api.deepseek.com`（也接受 `/v1`） | [首次调用 API](https://api-docs.deepseek.com/zh-cn/) |
| 通义千问（北京共享） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | [阿里云地址与地域](https://www.alibabacloud.com/help/en/model-studio/base-url) |
| 智谱 | `https://open.bigmodel.cn/api/paas/v4` | [智谱 OpenAI 兼容示例](https://docs.bigmodel.cn/cn/best-practice/case/ai-search-engine) |
| OpenRouter | `https://openrouter.ai/api/v1` | [OpenRouter 模型目录接口](https://openrouter.ai/docs/api/api-reference/models/get-models) |
| 硅基流动（中国站） | `https://api.siliconflow.cn/v1` | [硅基流动快速上手](https://docs.siliconflow.cn/docs/userguide/quickstart) |
| Kimi（月之暗面，中国站） | `https://api.moonshot.cn/v1` | [Kimi API 快速上手](https://platform.kimi.com/blog/posts/kimi-api-quick-start-guide) |
| 火山方舟（北京推理） | `https://ark.cn-beijing.volces.com/api/v3` | [方舟 Base URL 与鉴权](https://docs.volcengine.com/docs/ark/base-url-and-authentication?lang=en) |
| OpenAI | `https://api.openai.com/v1` | [OpenAI 模型列表接口](https://developers.openai.com/api/reference/resources/models/methods/list) |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | [Gemini 的 OpenAI 兼容接口](https://ai.google.dev/gemini-api/docs/openai) |
| Groq | `https://api.groq.com/openai/v1` | [Groq 的 OpenAI 兼容接口](https://console.groq.com/docs/openai) |

新增的六家服务商默认只接模型发现与手动生成测试，不假定模型 Key 同时具备财务权限。国内/国际站、工作空间专属域名、Coding Plan 和原生 Anthropic 接口地址不混用。火山方舟部分账户需要使用控制台的推理接入点 ID，可在模型框手填。
