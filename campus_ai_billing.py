"""Read-only metadata adapters. Credentials are sent only to fixed, first-party API roots,
or to the administrator's own OpenAI-compatible endpoint (CUSTOM)."""
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

BEIJING = timezone(timedelta(hours=8))

DEEP_PRICE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
ROUTER_DOC = "https://openrouter.ai/docs/api/api-reference/models/get-models"
FX_URL = "https://api.frankfurter.dev/v1/latest"
# Any OpenAI-compatible endpoint the administrator runs themselves (gateway, One-API, vLLM, Ollama…).
# It has no fixed address and no price/balance adapter; the URL is stored per row in admin_ai.api_url.
CUSTOM = "自定义"
PROVIDERS = {
    "DeepSeek": ("https://api.deepseek.com", "deepseek-flash"),
    "通义千问": ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    "智谱": ("https://open.bigmodel.cn/api/paas/v4", "glm-4-plus"),
    "OpenRouter": ("https://openrouter.ai/api/v1", ""),
    "硅基流动": ("https://api.siliconflow.cn/v1", ""),
    "Kimi（月之暗面）": ("https://api.moonshot.cn/v1", ""),
    "火山方舟": ("https://ark.cn-beijing.volces.com/api/v3", ""),
    "OpenAI": ("https://api.openai.com/v1", ""),
    "Google Gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", ""),
    "Groq": ("https://api.groq.com/openai/v1", ""),
    CUSTOM: ("", ""),
}
URLS = {value[0]: name for name, value in PROVIDERS.items() if value[0]}
URLS["https://api.deepseek.com/v1"] = "DeepSeek"
HOSTS = {urlsplit(value[0]).hostname.lower(): name for name, value in PROVIDERS.items() if value[0]}
# Registrable domains behind the presets. A custom endpoint may not *imitate* one of them:
# `api.deepseek.com.example.com` would otherwise pass as a gateway and receive a DeepSeek key.
OFFICIAL_DOMAINS = tuple(sorted({host.split(".", 1)[1] for host in HOSTS if "." in host}))
# Peak windows are Beijing wall-clock HH:MM; a request inside [peak_start, peak_end) takes the peak tier.
PEAK_WINDOW = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def output_limit(provider, maximum):
    return {"max_completion_tokens" if provider in ("OpenAI", "Groq") else "max_tokens": maximum}


def canonical(address):
    """Normalize an API root to scheme://host/path without a trailing slash; reject anything with a query."""
    v = urlsplit(address.strip())
    if v.query or v.fragment or v.username or v.password or "?" in address or "#" in address:
        raise ValueError("请输入不含参数和凭据的 API 地址")
    if v.scheme not in ("http", "https") or not v.netloc:
        raise ValueError("API 地址须为 http(s) 地址")
    return f"{v.scheme}://{v.netloc.lower()}{v.path.rstrip('/')}"


def provider_for(address):
    """Match a first-party root exactly; any other well-formed http(s) root is a 自定义 endpoint.
    An official host on an odd path (`api.deepseek.com/beta`, a port suffix, a full `/chat/completions`
    URL) is therefore a custom endpoint too — the admin may legitimately use a vendor's alternate entry.
    Only a lookalike of an official host is refused, because that is where a key could leak."""
    clean = canonical(address)
    provider = URLS.get(clean)
    if provider:
        return provider
    # hostname (no port): an official host with a port or on an odd path is still that vendor's own box.
    parts = urlsplit(clean)
    host = (parts.hostname or "").lower()
    if host in HOSTS:
        # Vendors are HTTPS-only; a plaintext URL to them is a typo that would send the key in the clear.
        if parts.scheme != "https":
            raise ValueError("官方服务商地址须使用 https")
        return CUSTOM
    if any(official in host for official in OFFICIAL_DOMAINS):
        raise ValueError("该地址疑似仿冒官方服务商域名，请核对后改用预设")
    return CUSTOM


def peak_tier(peak_start, peak_end, at):
    """Which tier a request falls into: 'standard' when no window is configured, else 'peak' or 'offpeak'.
    Times are Beijing wall-clock HH:MM; a window may wrap midnight (e.g. 22:00–06:00)."""
    if not (peak_start and peak_end):
        return "standard"
    local = at.astimezone(BEIJING).strftime("%H:%M")
    inside = peak_start <= local < peak_end if peak_start <= peak_end else local >= peak_start or local < peak_end
    return "peak" if inside else "offpeak"


def number(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("missing number")
    try:
        parsed = Decimal(str(value))
    except InvalidOperation as e:
        raise ValueError("invalid number") from e
    if not parsed.is_finite() or abs(parsed) > 10**12:
        raise ValueError("out of range")
    return parsed


def money(value):
    return format(value.normalize(), "f")


def deepseek_rates(html):
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("sup"):
        tag.decompose()
    for table in soup.find_all("table"):
        grid = {}
        for i, row in enumerate(table.find_all("tr")):
            col = 0
            for cell in row.find_all(["td", "th"], recursive=False):
                while (i, col) in grid:
                    col += 1
                w, h = (int(cell.get(a, "1")) for a in ("colspan", "rowspan"))
                if not 1 <= w <= 20 or not 1 <= h <= 100:
                    raise ValueError("unexpected rowspan")
                val = "".join(cell.stripped_strings)
                for dy in range(h):
                    for dx in range(w):
                        grid[i+dy, col+dx] = val
                col += w
        ids = {j: m for (i, j), m in grid.items() if i == 0 and re.fullmatch(r"deepseek-[a-z0-9.-]+", m)}
        if grid.get((0, 0)) != "模型" or not ids:
            continue
        result = {m: {} for m in ids.values()}
        for i in sorted({i for i, _ in grid}):
            if grid.get((i, 0)) != "价格":
                continue
            category = grid.get((i, 1), "")
            field = ("cached" if "缓存命中" in category else "input" if "缓存未命中" in category
                     else "output" if "输出" in category else None)
            if not field or "百万" not in category:
                continue
            tier = {"高峰时段": "peak", "空闲时段": "offpeak"}.get(grid.get((i, 2)), "standard")
            for j, model in ids.items():
                raw = grid.get((i, j), "")
                if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?元", raw):
                    result[model].setdefault(tier, {})[field] = money(number(raw[:-1]))
        return {model: {tier: fields for tier, fields in rows.items() if {"input", "output"} <= fields.keys()}
                for model, rows in result.items()}
    raise ValueError("price table missing")


def get(url, key=None, **kwargs):
    headers = {"Authorization": "Bearer " + key} if key else {}
    response = httpx.get(url, headers=headers, timeout=6, follow_redirects=False, **kwargs)
    response.raise_for_status()
    return response


def status(fn):
    try:
        return "ok", fn()
    except httpx.HTTPStatusError as e:
        return f"http_{e.response.status_code}", None
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        return "unavailable", None


def usd_to_cny():
    data = get(FX_URL, params={"base": "USD", "symbols": "CNY"}).json()
    rate = number(data["rates"]["CNY"])
    stamp = datetime.strptime(data["date"], "%Y-%m-%d").date()
    age = (datetime.now(timezone.utc).date() - stamp).days
    if not 0 <= age <= 10 or not 0 < rate < 100:
        raise ValueError("stale exchange rate")
    return rate, stamp.isoformat()


def snapshot(provider, key, api_url=""):
    # CUSTOM endpoints carry their own root; every other provider has a fixed first-party address.
    url = canonical(api_url) if provider == CUSTOM else PROVIDERS[provider][0]
    # OpenRouter catalog is public; validate the key through /key separately.
    models_state, rows = status(lambda: get(url + "/models", None if provider == "OpenRouter" else key).json()["data"])
    if not isinstance(rows, list):
        if models_state == "ok":
            models_state = "unavailable"
        rows = []
    rows = {r["id"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)
            and re.fullmatch(r"[a-zA-Z0-9._:/-]{1,120}", r["id"])}
    model_ids = sorted(rows)[:1000]
    result = dict(provider=provider, models=model_ids, models_state=models_state, price_state="unsupported",
                  balance_state="unsupported", price_source=None, prices={}, balances=[],
                  fetched_at=datetime.now(timezone.utc).isoformat(), fx=None)
    if provider == CUSTOM:
        # Nothing to read: the admin supplies rates by hand and checks balance in the vendor console.
        result["api_url"] = url
        return result
    fx = None
    def convert(value, currency):
        nonlocal fx
        amount = number(value)
        if currency == "CNY":
            return money(amount)
        if currency != "USD":
            raise ValueError("unsupported currency")
        if fx is None:
            fx = usd_to_cny()
            result["fx"] = {"date": fx[1], "source": "Frankfurter", "rate": money(fx[0])}
        return money(amount * fx[0])

    if provider == "DeepSeek":
        def rates():
            prices = deepseek_rates(get(DEEP_PRICE).text)
            if not any(prices.values()):
                raise ValueError("no rates")
            return prices

        def balance():
            values = get(url + "/user/balance", key).json()["balance_infos"]
            out = []
            for v in values:
                for field, label in (("total_balance", "总余额"), ("topped_up_balance", "充值余额"), ("granted_balance", "赠金余额")):
                    if v.get(field) is not None:
                        out.append(dict(label=label + ("（折算）" if v["currency"] == "USD" else ""),
                                        cny=convert(v[field], v["currency"])))
            if not out:
                raise ValueError("no balance")
            return out
        result["price_source"] = DEEP_PRICE
    elif provider == "OpenRouter":
        def rates():
            prices = {}
            for model in model_ids:
                p = rows[model].get("pricing")
                if not isinstance(p, dict):
                    continue
                fields = {}
                for field, source in (("input", "prompt"), ("output", "completion"), ("cached", "input_cache_read")):
                    try:
                        rate = number(p.get(source))
                    except ValueError:
                        continue
                    if rate >= 0:
                        fields[field] = convert(rate * 1_000_000, "USD")
                if {"input", "output"} <= fields.keys():
                    prices[model] = {"standard": fields}
            if not prices:
                raise ValueError("no rates")
            return prices

        def balance():
            current = get(url + "/key", key).json()["data"]
            out = []
            # Account balance is distinct from this key's self-imposed spending limit.
            def credits():
                data = get(url + "/credits", key).json()["data"]
                return convert(number(data["total_credits"]) - number(data["total_usage"]), "USD")
            account_state, remaining = status(credits)
            result["account_balance_state"] = account_state
            if remaining is not None:
                out.append({"label": "账户余额（折算）", "cny": remaining})
            if current.get("limit") is not None:
                out.append({"label": "当前 Key 剩余额度（折算）", "cny": convert(current["limit_remaining"], "USD")})
            else:
                result["key_unlimited"] = True
            return out
        result["price_source"] = ROUTER_DOC
    else:
        return result
    result["price_state"], priced = status(rates)
    result["prices"] = priced or {}
    result["balance_state"], balances = status(balance)
    result["balances"] = balances or []
    result["fetched_at"] = datetime.now(timezone.utc).isoformat()
    return result
