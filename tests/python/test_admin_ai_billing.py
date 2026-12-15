from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import httpx
import campus_ai_billing as billing


PRICING = """<table>
<tr><td colspan=3>模型</td><td>deepseek-flash<sup>(1)</sup></td><td>deepseek-v4-pro</td></tr>
<tr><td rowspan=6>价格</td><td rowspan=2>百万tokens输入<br>（缓存命中）</td><td>空闲时段</td><td>0.02元</td><td>0.15元</td></tr>
<tr><td>高峰时段</td><td>0.04元</td><td>0.30元</td></tr>
<tr><td rowspan=2>百万tokens输入（缓存未命中）</td><td>空闲时段</td><td>1元</td><td>4.5元</td></tr>
<tr><td>高峰时段</td><td>2元</td><td>9元</td></tr>
<tr><td rowspan=2>百万tokens输出</td><td>空闲时段</td><td>4元</td><td>13.5元</td></tr>
<tr><td>高峰时段</td><td>8元</td><td>27元</td></tr></table>"""


class Billing(TestCase):
    def test_exact_first_party_paths(self):
        self.assertEqual(billing.provider_for("https://api.deepseek.com/v1/"), "DeepSeek")
        for addr in ("https://api.deepseek.com.example.com", "https://user@api.deepseek.com",
                     "http://api.deepseek.com", "https://api.deepseek.com/v1?x=1",
                     "https://open.bigmodel.cn/api/anthropic", "https://api.deepseek.com/other"):
            with self.subTest(addr=addr), self.assertRaises(ValueError):
                billing.provider_for(addr)

    def test_deepseek_catalog_and_balance(self):
        def request(url, *, headers, **kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            if url == billing.DEEP_PRICE:
                self.assertNotIn("Authorization", headers)
                return httpx.Response(200, text=PRICING, request=httpx.Request("GET", url))
            self.assertEqual(headers["Authorization"], "Bearer sample")
            payload = ({"data": [{"id":"deepseek-flash"}]} if url.endswith("/models") else
                       {"balance_infos": [{"currency":"CNY", "total_balance":"0.00",
                                           "topped_up_balance":"0", "granted_balance":"0"}]})
            return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
        with patch.object(httpx, "get", side_effect=request):
            out = billing.snapshot("DeepSeek", "sample")
        self.assertEqual(out["balance_state"], "ok")
        self.assertEqual(out["balances"][0]["cny"], "0")
        self.assertEqual(out["prices"]["deepseek-flash"]["peak"], {"input":"2", "output":"8", "cached":"0.04"})
        self.assertEqual(out["prices"]["deepseek-v4-pro"]["offpeak"]["output"], "13.5")
        self.assertNotIn("sample", repr(out))

    def test_openrouter_converts_usd_prices_and_distinguishes_cap(self):
        def request(url, *, headers, **kwargs):
            if url.endswith("/models"):
                self.assertNotIn("Authorization", headers)
                payload = {"data":[{"id":"test/model", "pricing":{"prompt":"0.000001","completion":"0.000002"}}]}
            elif url.endswith("/key"):
                payload = {"data":{"limit":12,"limit_remaining":3}}
            else:
                return httpx.Response(403, request=httpx.Request("GET", url))
            return httpx.Response(200, json=payload, request=httpx.Request("GET", url))
        with patch.object(httpx, "get", side_effect=request), patch.object(billing, "usd_to_cny", return_value=(Decimal("7.2"),"2026-12-15")):
            out = billing.snapshot("OpenRouter", "sample")
        self.assertEqual(out["prices"]["test/model"]["standard"]["output"], "14.4")
        self.assertEqual(out["balance_state"], "ok")
        self.assertEqual(out["account_balance_state"], "http_403")
        self.assertEqual(out["balances"], [{"label":"当前 Key 剩余额度（折算）", "cny":"21.6"}])

    def test_unavailable_not_zero(self):
        with patch.object(httpx, "get", side_effect=httpx.ReadTimeout("timeout")):
            out = billing.snapshot("DeepSeek", "sample")
        self.assertEqual(out["price_state"], "unavailable")
        self.assertEqual(out["balance_state"], "unavailable")
        self.assertEqual(out["prices"], {})
        self.assertEqual(out["balances"], [])

    def test_new_presets_use_fixed_compatibility_paths(self):
        expected = {
            "硅基流动": "https://api.siliconflow.cn/v1",
            "Kimi（月之暗面）": "https://api.moonshot.cn/v1",
            "火山方舟": "https://ark.cn-beijing.volces.com/api/v3",
            "OpenAI": "https://api.openai.com/v1",
            "Google Gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
            "Groq": "https://api.groq.com/openai/v1",
        }
        for provider, url in expected.items():
            with self.subTest(provider=provider):
                self.assertEqual(billing.provider_for(url + "/"), provider)
                self.assertEqual(billing.PROVIDERS[provider], (url, ""))
                req = httpx.Request("GET", url + "/models")
                with patch.object(httpx, "get", return_value=httpx.Response(200, request=req, json={"data":[{"id":"test-model"}]})) as call:
                    result = billing.snapshot(provider, "test-key")
                call.assert_called_once_with(url + "/models", headers={"Authorization": "Bearer test-key"},
                                             timeout=6, follow_redirects=False)
                self.assertEqual(result["models"], ["test-model"])
                self.assertEqual(result["balance_state"], "unsupported")
        self.assertEqual(billing.output_limit("OpenAI", 16), {"max_completion_tokens": 16})
        self.assertEqual(billing.output_limit("Groq", 16), {"max_completion_tokens": 16})
        self.assertEqual(billing.output_limit("DeepSeek", 16), {"max_tokens": 16})
