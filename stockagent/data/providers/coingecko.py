"""CoinGecko（不要密钥，可以填免费的 Demo 密钥）：加密货币的价格、市值、24 小时涨跌、市值排名，每天的市值历史。

照 CoinGecko 官方文档（docs.coingecko.com，2026-12-09 查）：不带密钥的公共接口和 Demo 密钥都用
`https://api.coingecko.com/api/v3`，Demo 密钥放在请求头 `x-cg-demo-api-key`；公共接口每分钟只许几次，Demo 每分钟 30 次。
用到的接口：/simple/price、/coins/markets、/coins/{id}/market_chart、/ping，看板加密货币页还用 /global（总市值、
比特币占比）和 /coins/categories（板块）。用它的数据要注明 "Data provided by CoinGecko"（TalyxTerminal 的 CoinGecko 源
开头也这样写）。/global、/coins/categories 的字段名照文档；2026-12-09 不带密钥各取到过一次（样例在 tests/market2_samples/）。

币用 CoinGecko 的 id（bitcoin、ethereum），因为代码（BTC、ETH）会重名；填代码的，在市值前 250 名里找同代码市值最大的那个。
CoinGecko 不给 K 线（OHLC 接口的周期是它自己定的：1~2 天 30 分钟、3~30 天 4 小时、更长 4 天），这里不提供 K 线，
K 线看看板加密货币页（币安）。2026-12-09 从这台电脑取到过真实数据（样例在 tests/market2_samples/）。
"""

from __future__ import annotations

import re
import threading
import time

from .base import Config, Field, Provider, ProviderError, Quote, raw_code

ATTRIBUTION = "Data provided by CoinGecko"
TOP_TTL = 360.0
TOP_SIZE = 250
SERIES_MAX_DAYS = 365
QUOTE_MAX = 50
_ID = re.compile(r"^[a-z0-9][a-z0-9\-]{0,79}$")

# 看板加密货币页用的总市值和板块：多久取一次、板块列哪些，照 TalyxTerminal（Apache-2.0）的 CoinGecko 源
GLOBAL_TTL = 360.0                 # 总市值、比特币占比：6 分钟取一次
CATEGORIES_TTL = 480.0             # 板块：8 分钟取一次
CATEGORY_MIN_CAP = 5e7             # 市值不到 5000 万美元、24 小时成交额不到 100 万美元的板块不列
CATEGORY_MIN_VOLUME = 1e6
# 只列主流板块：政治、地域、监管、投资组合、稳定币、交易所持仓这类标签不要。id 是 Talyx 那 22 个；2026-12-09 对照
# CoinGecko 的返回，NFT 和流动性质押现在的 id 是 non-fungible-tokens-nft、liquid-staking，一起列上；id 再变的话
# 按 CoinGecko 给的名字再认一次（Talyx 也这样）。中文名是自己起的；同一个中文名只留市值大的那个。
CATEGORIES = {
    "layer-1": "公链（L1）", "layer-2": "二层网络（L2）", "decentralized-finance-defi": "DeFi", "artificial-intelligence": "AI",
    "meme-token": "Meme 币", "real-world-assets-rwa": "现实资产（RWA）", "gaming": "游戏（GameFi）", "depin": "DePIN",
    "storage": "存储", "centralized-exchange-token-cex": "交易所币", "decentralized-exchange": "去中心化交易所",
    "privacy-coins": "隐私币", "infrastructure": "基础设施", "liquid-staking-tokens": "流动性质押",
    "liquid-staking": "流动性质押", "oracle": "预言机", "zero-knowledge-zk": "零知识证明", "modular-blockchain": "模块化区块链",
    "restaking": "再质押", "cross-chain-communication": "跨链", "nft": "NFT", "non-fungible-tokens-nft": "NFT",
    "metaverse": "元宇宙", "payment-solutions": "支付",
}
CATEGORY_NAMES = {
    "layer 1 (l1)": "公链（L1）", "layer 1": "公链（L1）", "layer 2 (l2)": "二层网络（L2）", "layer 2": "二层网络（L2）",
    "decentralized finance (defi)": "DeFi", "defi": "DeFi", "artificial intelligence (ai)": "AI", "ai": "AI",
    "meme": "Meme 币", "real world assets (rwa)": "现实资产（RWA）", "rwa": "现实资产（RWA）", "gaming (gamefi)": "游戏（GameFi）",
    "gaming": "游戏（GameFi）", "depin": "DePIN", "storage": "存储", "centralized exchange (cex) token": "交易所币",
    "exchange-based tokens": "交易所币", "decentralized exchange (dex)": "去中心化交易所", "privacy coins": "隐私币",
    "infrastructure": "基础设施", "liquid staking": "流动性质押", "liquid staking tokens": "流动性质押", "oracle": "预言机",
    "zero knowledge (zk)": "零知识证明", "modular blockchain": "模块化区块链", "restaking": "再质押",
    "cross-chain communication": "跨链", "nft": "NFT", "metaverse": "元宇宙", "payment solutions": "支付",
}


def category_label(cat_id, name) -> str | None:
    """CoinGecko 的板块 → 中文名；不在主流板块里的给 None。先认 id，再认名字。"""
    label = CATEGORIES.get(str(cat_id or "").strip().lower())
    return label or CATEGORY_NAMES.get(str(name or "").strip().lower())


class CoinGecko(Provider):
    id = "coingecko"
    name = "CoinGecko"
    vendor = "CoinGecko"
    kind = "public"
    markets = ("CRYPTO",)
    provides = ("加密货币的价格、市值、24 小时涨跌、市值排名（前 250）", "每天的价格、市值、成交额历史（不带密钥最多一年）",
                "加密货币的总市值、比特币占比，主流板块的市值和 24 小时涨跌")
    intervals = ()
    quotes = True
    base = "https://api.coingecko.com/api/v3"
    hosts = ("api.coingecko.com",)
    docs = "https://docs.coingecko.com/"
    verified = "2026-12-09 从这台电脑不带密钥取到过价格和市值排名；Demo 密钥没有试过（没有真实密钥）"
    uses = ("看板加密货币页：总市值、比特币占比、主流板块，表格里的市值和市值排名", "数据源页「试一下」：报价、市值前 20",
            "助手的「从登记的数据源查报价」工具")
    limits = ("不带密钥每分钟只许几次，所以排名、总市值每 6 分钟才取一次，板块每 8 分钟；不提供 K 线；"
              "用它的数据要注明 Data provided by CoinGecko")
    min_interval = 6.0
    code_help = "CoinGecko 的 id（bitcoin、ethereum），也可以填代码（BTC），按市值前 250 名里同代码最大的算"
    fields = (Field("demo_key", "Demo 密钥（可以不填）", kind="secret",
                    help="CoinGecko 官网免费申请的 Demo 密钥，填了每分钟能多取几次；不填也能用", max_length=100),)

    def __init__(self):
        super().__init__()
        self._top: tuple[float, list[dict]] | None = None
        self._top_lock = threading.Lock()
        self._memos: dict[str, tuple[float, dict]] = {}
        self._memo_lock = threading.Lock()

    def rpm(self, cfg: Config) -> float:
        # 不带密钥每分钟只许几次（按 10 次算，6 秒一次）；Demo 密钥每分钟 30 次（2 秒一次）
        return min(2.0, self.min_interval) if cfg.has_secret("demo_key") else self.min_interval

    def _get(self, cfg: Config, path: str, params: dict | None = None) -> object:
        headers = {"x-cg-demo-api-key": cfg.secret("demo_key")} if cfg.has_secret("demo_key") else None
        resp = self.request(cfg, "GET", f"{self.base}{path}", params=params, headers=headers, timeout=20)
        try:
            return resp.json()
        except ValueError:
            raise self.upstream("CoinGecko 回的不是 JSON") from None

    def http_error(self, resp) -> str:
        msg = super().http_error(resp)
        try:
            body = resp.json()
            detail = (body.get("status") or {}).get("error_message") or body.get("error")
        except (ValueError, AttributeError):
            detail = None
        return f"{msg}：{str(detail)[:120]}" if detail else msg

    # ------------------------------------------------------------ 排名 ----
    def top(self, cfg: Config, limit: int = 100) -> dict:
        """市值前 N 名（最多 250）。6 分钟内取过就用上次的。"""
        limit = max(1, min(int(limit), TOP_SIZE))
        with self._top_lock:
            cached = self._top
        if not cached or time.monotonic() - cached[0] > TOP_TTL:
            data = self._get(cfg, "/coins/markets", {"vs_currency": "usd", "order": "market_cap_desc",
                                                     "per_page": TOP_SIZE, "page": 1})
            if not isinstance(data, list):
                raise self.upstream("CoinGecko 的市值排名格式不对")
            rows = [_coin(x) for x in data if isinstance(x, dict) and x.get("id")]
            cached = (time.monotonic(), rows)
            with self._top_lock:
                self._top = cached
        return {"source": self.id, "attribution": ATTRIBUTION, "fetched_ago": round(time.monotonic() - cached[0]),
                "coins": cached[1][:limit]}

    def _memo(self, key: str, ttl: float, load) -> tuple[float, dict]:
        """ttl 秒内取过就用上次的（取的时刻, 内容）。取不到不记，下次再取。"""
        with self._memo_lock:
            hit = self._memos.get(key)
        if hit and time.monotonic() - hit[0] <= ttl:
            return hit
        hit = (time.monotonic(), load())
        with self._memo_lock:
            self._memos[key] = hit
        return hit

    def global_stats(self, cfg: Config) -> dict:
        """加密货币的总市值（美元）、24 小时变化、比特币和以太坊的市值占比（/global）。6 分钟内取过就用上次的。"""
        def load() -> dict:
            data = self._get(cfg, "/global")
            d = data.get("data") if isinstance(data, dict) else None
            if not isinstance(d, dict):
                raise self.upstream("CoinGecko 的总市值格式不对")
            share = d.get("market_cap_percentage") or {}
            cap = _num((d.get("total_market_cap") or {}).get("usd"))
            if cap is None:
                raise self.upstream("CoinGecko 没给美元计的总市值")
            return {"total_market_cap": cap, "change_24h_pct": _round(d.get("market_cap_change_percentage_24h_usd"), 2),
                    "btc_dominance": _round(share.get("btc"), 2), "eth_dominance": _round(share.get("eth"), 2),
                    "updated": d.get("updated_at") if isinstance(d.get("updated_at"), (int, float)) else None}
        at, value = self._memo("global", GLOBAL_TTL, load)
        return {"source": self.id, "attribution": ATTRIBUTION, "fetched_ago": round(time.monotonic() - at), **value}

    def categories(self, cfg: Config) -> dict:
        """主流板块（白名单见 CATEGORIES）的市值、24 小时涨跌、成交额，按市值从大到小。8 分钟内取过就用上次的。"""
        def load() -> dict:
            data = self._get(cfg, "/coins/categories", {"order": "market_cap_desc"})
            if not isinstance(data, list):
                raise self.upstream("CoinGecko 的板块格式不对")
            found = []
            for x in data:
                if not isinstance(x, dict):
                    continue
                label = category_label(x.get("id"), x.get("name"))
                cap, vol = _num(x.get("market_cap")), _num(x.get("volume_24h"))
                if label is None or cap is None or vol is None or cap < CATEGORY_MIN_CAP or vol < CATEGORY_MIN_VOLUME:
                    continue
                found.append({"id": str(x.get("id")), "name": str(x.get("name") or ""), "label": label, "market_cap": cap,
                              "change_24h_pct": _round(x.get("market_cap_change_24h"), 2), "volume_24h": vol,
                              "top_coins": [str(c) for c in (x.get("top_3_coins_id") or [])[:3]]})
            found.sort(key=lambda r: -r["market_cap"])
            rows, seen = [], set()
            for r in found:
                if r["label"] not in seen:
                    seen.add(r["label"])
                    rows.append(r)
            return {"categories": rows, "total": len(data)}
        at, value = self._memo("categories", CATEGORIES_TTL, load)
        return {"source": self.id, "attribution": ATTRIBUTION, "fetched_ago": round(time.monotonic() - at), **value}

    def resolve(self, cfg: Config, text: str) -> str:
        t = raw_code(text).lower()
        if _ID.match(t) and len(t) > 5:
            return t
        rows = self.top(cfg, TOP_SIZE)["coins"]
        if any(r["id"] == t for r in rows):
            return t
        same = [r for r in rows if r["symbol"].lower() == t]
        if same:
            return min(same, key=lambda r: r["rank"] or 10 ** 9)["id"]
        if _ID.match(t):
            return t
        raise ProviderError(f"CoinGecko 里找不到「{text}」：填它的 id（比如 bitcoin）")

    # ------------------------------------------------------------ 报价 ----
    def quote(self, cfg: Config, symbols: list[str]) -> list[dict]:
        if len(symbols) > QUOTE_MAX:
            raise ProviderError(f"CoinGecko 一次最多查 {QUOTE_MAX} 个")
        ids = {text: self.resolve(cfg, text) for text in symbols}
        data = self._get(cfg, "/simple/price", {"ids": ",".join(sorted(set(ids.values()))), "vs_currencies": "usd",
                                                "include_market_cap": "true", "include_24hr_vol": "true",
                                                "include_24hr_change": "true", "include_last_updated_at": "true"})
        if not isinstance(data, dict):
            raise self.upstream("CoinGecko 的报价格式不对")
        ranks = {r["id"]: r for r in (self._top[1] if self._top else [])}
        out = []
        for text, cid in ids.items():
            d = data.get(cid)
            if not isinstance(d, dict) or d.get("usd") is None:
                out.append({"symbol": text, "code": cid, "price": None, "error": f"CoinGecko 没有 {cid} 的价格"})
                continue
            known = ranks.get(cid) or {}
            out.append(Quote(symbol=text, code=cid, price=float(d["usd"]),
                             change_pct=_round(d.get("usd_24h_change"), 2), time=d.get("last_updated_at"),
                             currency="USD", name=known.get("name", ""),
                             extra={"market_cap": d.get("usd_market_cap"), "volume_24h": d.get("usd_24h_vol"),
                                    "rank": known.get("rank"), "change_basis": "24 小时",
                                    "attribution": ATTRIBUTION}).view())
        return out

    # ------------------------------------------------------------ 历史 ----
    def series(self, cfg: Config, symbol: str, days: int = 90) -> dict:
        """每天一条：价格、市值、成交额（CoinGecko 的 market_chart，interval=daily）。"""
        days = max(1, min(int(days), SERIES_MAX_DAYS))
        cid = self.resolve(cfg, symbol)
        data = self._get(cfg, f"/coins/{cid}/market_chart", {"vs_currency": "usd", "days": days, "interval": "daily"})
        if not isinstance(data, dict) or not isinstance(data.get("prices"), list):
            raise self.upstream(f"CoinGecko 没给 {cid} 的历史")
        caps = {int(t // 1000): v for t, v in data.get("market_caps") or [] if t is not None}
        vols = {int(t // 1000): v for t, v in data.get("total_volumes") or [] if t is not None}
        rows = []
        for t, price in data["prices"]:
            if t is None or price is None:
                continue
            ts = int(t // 1000)
            rows.append([ts, float(price), caps.get(ts), vols.get(ts)])
        return {"source": self.id, "symbol": symbol, "code": cid, "timezone": "UTC",
                "columns": ["ts", "price", "market_cap", "volume"], "rows": rows, "attribution": ATTRIBUTION,
                "notes": ["每天一条，时间是 UTC 0 点；最后一条是现在的价格", "不带密钥最多取一年"]}

    def test(self, cfg: Config) -> dict:
        t0 = time.monotonic()
        data = self._get(cfg, "/simple/price", {"ids": "bitcoin", "vs_currencies": "usd"})
        price = ((data or {}).get("bitcoin") or {}).get("usd") if isinstance(data, dict) else None
        if price is None:
            raise ProviderError("CoinGecko 回了，但里面没有比特币的价格")
        ms = int((time.monotonic() - t0) * 1000)
        key = "（用了 Demo 密钥）" if cfg.has_secret("demo_key") else "（没用密钥）"
        return {"ok": True, "message": f"能用{key}，比特币 {price:,.0f} 美元，用了 {ms} 毫秒"}


def _coin(x: dict) -> dict:
    return {"id": str(x.get("id")), "symbol": str(x.get("symbol") or "").upper(), "name": str(x.get("name") or ""),
            "rank": x.get("market_cap_rank"), "price": x.get("current_price"), "market_cap": x.get("market_cap"),
            "volume_24h": x.get("total_volume"), "change_24h_pct": _round(x.get("price_change_percentage_24h"), 2),
            "updated": x.get("last_updated")}


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and out not in (float("inf"), float("-inf")) else None


def _round(value, digits: int):
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None
