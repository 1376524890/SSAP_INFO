# 管理端：模型接入与人民币计费概览

输入供应商的官方 OpenAI 兼容 API 地址和 Key 后，页面自动读取模型和可用计费数据。已保存的配置在页面可见期间每分钟刷新，也可立即刷新。同步使用只读接口；只有显式点击连通性测试或「分析看板」才会调用文本生成。配置仅用于管理端模型，不修改 Dify 工作流。

| 服务 | 模型列表 | 单价 | 余量 |
| --- | --- | --- | --- |
| DeepSeek | 官方模型接口 | [官方人民币价目表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)；不混淆峰谷、缓存命中和未命中 | [账户余额](https://api-docs.deepseek.com/zh-cn/api/get-user-balance/) |
| OpenRouter | [官方目录](https://openrouter.ai/docs/api/api-reference/models/get-models) | 目录内美元单价按人民币展示 | [Key 额度](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key)；有权限时另显示[账户余额](https://openrouter.ai/docs/api/api-reference/credits/get-credits) |
| 通义千问、智谱 | 官方兼容接口；不返回列表时可填模型 ID | 暂无直接同步 | 暂无直接同步 |

美元按 Frankfurter 最近公布的 USD/CNY 参考汇率折算，显示汇率日期。历史美元用量同样按展示时的参考汇率估算，不能当作原结算额。接口不可用、缺失价格或缺少权限会独立标记，真实零元仍显示为零。手填单价仅用于本地用量估算，不覆盖上游目录。未识别的 URL 不发送 Key；所有带密钥的请求仅发往已适配的固定官方地址，不跟随重定向。
