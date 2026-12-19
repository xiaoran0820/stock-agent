"""数据源的健康状况：每个来源用在哪、最近一次成功和失败的时间、失败的原话、有没有被限流。

为什么有这一层（2026-12-08，终端版的数据源页）：这个软件只用公开接口，它们会限流、改版、偶尔连不上；
出了问题，用户该能一眼看到是哪一家、什么时候、怎么说的，而不是只看到某个页面空着。做法取自 TalyxTerminal
（Apache-2.0）的数据源页"出问题的来源排在最上面，带着原因"，没有用它的代码。

怎么记：
- `http.get` / `get_json` 每次请求结束按网址记一笔（成功、失败、状态码、耗时），见 `record`。
  一个网址归哪个来源看 `SOURCES` 里的（主机, 路径前缀），前缀最长的那条胜出；认不出的按主机单独记。
- 接口本身回"成功"、内容却不对（返回码不对、字段变了、说访问太频繁）的，由解析它的代码调 `report` 另记。
- 只在内存里；行情模块（server/market）定时把 `dump()` 存进 market.db，重启后 `load()` 回来接着显示。

被限流的判断（照实写，只认这几种）：HTTP 429（请求太多）、418（Binance 封 IP 前的警告）、
腾讯 A 股复权 K 线的 HTTP 501（取得太密时回这个，见 CLAUDE.md），以及解析代码明确报告的。
HTTP 403 / 451 记成"拒绝访问"（多半是地区限制或被封），不算限流。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    provider: str
    match: tuple[tuple[str, str], ...]      # (主机, 路径前缀)；路径前缀为空表示这台主机上的全部
    used_for: tuple[str, ...]               # 这个软件里哪些地方用它
    limits: str                             # 已知的限流规矩和注意事项（没查到的照实说没查到）
    key: bool = False                       # 要不要密钥（这里的全都不要）


SOURCES: tuple[Source, ...] = (
    Source("tencent_quote", "腾讯行情（单只 / 批量）", "腾讯财经", (("qt.gtimg.cn", ""),),
           ("行情页的报价和自选股", "指数看板", "选股第二段的 52 周高低点", "标普 500 成分股的涨跌（美股看板）"),
           "没有公开文档；一次最多 60 只（这里的分批上限）。没见过限流，但别密集刷。"),
    Source("tencent_kline", "腾讯日 K 与分时", "腾讯财经", (("web.ifzq.gtimg.cn", ""),),
           ("日 K（不复权）、除权标注", "当日分时、五日分时（港股分钟线由它拼出）"),
           "没有公开文档；不复权接口没见过限流。"),
    Source("tencent_fqkline", "腾讯 A 股复权日 K", "腾讯财经", (("web.ifzq.gtimg.cn", "/appstock/app/fqkline"),),
           ("A 股复权日 K（回测、信号、图表、价格行为）",),
           "取得太密会回 HTTP 501（2026-12-04 约 200 次 / 15 分钟后出现），以前记过一封一个多小时；"
           "这时软件退到不复权价接着算并提示。港股、美股的复权接口不受影响。"),
    Source("tencent_mkline", "腾讯分钟 K 线", "腾讯财经", (("ifzq.gtimg.cn", "/appstock/app/kline/mkline"),),
           ("A 股 5 / 15 / 30 / 60 分钟 K 线",),
           "没有公开文档；一次最多 320 根（2026-12-08 实测），港股、美股回 param error。"),
    Source("tencent_detail", "腾讯分笔成交", "腾讯财经", (("stock.gtimg.cn", "/data/index.php"),),
           ("A 股分笔成交的录制（订单流、足迹图）",),
           "没有公开文档；每页 70 笔、按页取全天，只有当天（休市时是最近一个交易日）；港股、美股不给（2026-12-08 实测）。"),
    Source("tencent_rank", "腾讯排行榜和板块", "腾讯财经", (("proxy.finance.qq.com", "/cgi/cgi-bin/rank"),),
           ("全部 A 股、港股主板快照（选股、涨跌家数）", "涨幅榜 / 跌幅榜 / 成交额榜", "行业、概念、地域板块和热力图",
            "盘面：板块主力资金排行"),
           "没有公开文档；A 股一页最多 200 只、港股 20 只，创业板板块一页超过 50 只报错（规矩写在 data/tencent.py 的 rank_page）。"),
    Source("tencent_search", "腾讯代码搜索", "腾讯财经",
           (("smartbox.gtimg.cn", ""), ("proxy.finance.qq.com", "/cgi/cgi-bin/smartbox")),
           ("搜索股票、ETF、指数",), "没有公开文档。"),
    Source("tencent_news", "腾讯个股新闻", "腾讯财经", (("proxy.finance.qq.com", "/ifzqgtimg/appstock/news"),),
           ("个股新闻（东方财富不够 5 条时补）",), "没有公开文档。"),
    Source("eastmoney_news", "东方财富资讯和快讯", "东方财富",
           (("np-listapi.eastmoney.com", ""), ("np-weblist.eastmoney.com", "")),
           ("个股新闻", "7×24 快讯"), "没有公开文档。"),
    Source("eastmoney_notice", "东方财富公告", "东方财富", (("np-anotice-stock.eastmoney.com", ""),),
           ("A 股公司公告",), "没有公开文档。"),
    Source("eastmoney_article", "东方财富文章正文", "东方财富",
           tuple((h, "") for h in ("finance.eastmoney.com", "stock.eastmoney.com", "hk.eastmoney.com",
                                   "global.eastmoney.com", "fund.eastmoney.com", "wap.eastmoney.com")),
           ("助手读新闻正文（只限这几个站点）",), "没有公开文档。"),
    Source("eastmoney_datacenter", "东方财富数据中心", "东方财富", (("datacenter-web.eastmoney.com", ""),),
           ("事件日历：分红送转除权、财报预约披露、限售解禁", "盘面：龙虎榜和席位", "复盘：体检的财务摘要", "离线研究工具的财报和估值"),
           "没有公开文档；TalyxTerminal 的经验是每秒不超过 1 次，这里的事件日历照这个节奏取。"),
    Source("eastmoney_pool", "东方财富涨停板行情", "东方财富", (("push2ex.eastmoney.com", ""),),
           ("盘面：涨停池、炸板池、跌停池、昨日涨停池",),
           "没有公开文档；只给最近两三周的交易日。2026-12-19 没见过被拒。"),
    Source("eastmoney_fflow", "东方财富个股资金流向", "东方财富", (("push2his.eastmoney.com", ""),),
           ("盘面：个股资金流向（体检里的盘面一段也用）",),
           "没有公开文档；2026-12-19 下午取了十次左右以后连上就断开、什么都不回（不是 HTTP 错误码），多久恢复没查到。"),
    Source("cls", "财联社电报", "财联社", (("www.cls.cn", ""),), ("7×24 快讯",), "没有公开文档。"),
    Source("sina_flash", "新浪财经直播", "新浪财经", (("zhibo.sina.com.cn", ""),), ("7×24 快讯（前两家都连不上时）",),
           "没有公开文档。"),
    Source("sina_quote", "新浪全球行情", "新浪财经", (("hq.sinajs.cn", ""),),
           ("全球看板：日经、韩国、欧洲指数，汇率，黄金白银原油铜",),
           "没有公开文档；要带 Referer 头（finance.sina.com.cn），否则拒绝。外汇是新浪自己算的价，期货是主力连续合约。"),
    Source("sina_us_mink", "新浪美股分钟 K 线", "新浪财经", (("stock.finance.sina.com.cn", "/usstock/api"),),
           ("美股 5 / 15 / 30 / 60 分钟 K 线",), "没有公开文档；一次给最近约 1000 根（2026-12-08 实测）。"),
    Source("sina_history", "新浪复权因子", "新浪财经", (("finance.sina.com.cn", ""),),
           ("离线研究工具的 A 股复权因子",), "没有公开文档。"),
    Source("nasdaq", "Nasdaq 财报日历", "Nasdaq", (("api.nasdaq.com", ""),),
           ("事件日历：美股财报日期",), "没有公开文档；要带浏览器的请求头。这里每秒最多 1 次。"),
    Source("wscn", "华尔街见闻财经日历", "华尔街见闻", (("api-one-wscn.awtmt.com", ""),),
           ("事件日历：宏观数据和央行",), "没有公开文档；几天的数据一次要几秒。"),
    Source("binance", "Binance 公开行情", "Binance", (("data-api.binance.vision", ""),),
           ("加密货币行情和 K 线", "加密货币成交、盘口的录制（订单流）"),
           "官方文档里的行情专用地址，不要密钥、没有账户接口；按权重限流（每分钟 6000），全部交易对的 24 小时行情一次算 80。"),
    Source("binance_futures", "Binance 合约公开行情", "Binance", (("fapi.binance.com", ""),),
           ("图表的资金费率、未平仓合约量、期现基差（U 本位永续）",),
           "官方的公开行情接口，不要密钥，只用行情、不碰账户；未平仓合约量只有最近 30 天。"),
)

_BY_ID = {s.id: s for s in SOURCES}

_LIMIT_STATUS = {429: "请求太频繁（HTTP 429）", 418: "被限制访问（HTTP 418，Binance 封 IP 前的警告）"}
_REFUSED_STATUS = {403: "拒绝访问（HTTP 403）", 451: "因法律原因拒绝访问（HTTP 451，多半是地区限制）"}


@dataclass
class _State:
    ok_count: int = 0
    fail_count: int = 0
    last_ok_at: float | None = None
    last_fail_at: float | None = None
    last_error: str = ""
    last_status: int | None = None
    last_limited_at: float | None = None
    last_limited_note: str = ""
    last_ms: int | None = None


_lock = threading.Lock()
_states: dict[str, _State] = {}
_dirty = False


def source_of(url: str) -> str:
    """网址归哪个来源：(主机, 路径前缀) 里前缀最长的那条；认不出的返回 `host:<主机>`。"""
    try:
        parts = urlsplit(url)
        host, path = (parts.hostname or "").lower(), parts.path or "/"
    except ValueError:
        return "host:?"
    best, best_len = None, -1
    for s in SOURCES:
        for h, prefix in s.match:
            if host == h and path.startswith(prefix) and len(prefix) > best_len:
                best, best_len = s.id, len(prefix)
    return best or f"host:{host or '?'}"


def _limited_by(source: str, status: int | None) -> str:
    if status in _LIMIT_STATUS:
        return _LIMIT_STATUS[status]
    if status == 501 and source == "tencent_fqkline":
        return "复权 K 线取得太密，腾讯回了 HTTP 501（会封一段时间）"
    return ""


def record(url: str, ok: bool, status: int | None = None, error: str = "", ms: float | None = None,
           now: float | None = None) -> None:
    """http 层每次请求结束调一次。"""
    _note(source_of(url), ok, status, error, ms, _limited_by(source_of(url), status), now)


def report(source: str, ok: bool, error: str = "", limited: bool = False, now: float | None = None) -> None:
    """解析接口返回的代码另报：请求本身成功了，内容却不对（返回码、字段、"访问太频繁"）。source 是 SOURCES 里的 id。"""
    _note(source, ok, None, error, None, (error or "数据源说请求太频繁") if limited else "", now)


def _note(source: str, ok: bool, status: int | None, error: str, ms: float | None, limited: str,
          now: float | None) -> None:
    global _dirty
    t = time.time() if now is None else now
    with _lock:
        st = _states.setdefault(source, _State())
        if ok:
            st.ok_count += 1
            st.last_ok_at = t
        else:
            st.fail_count += 1
            st.last_fail_at = t
            st.last_error = (error or (_REFUSED_STATUS.get(status or 0) or (f"HTTP {status}" if status else "失败")))[:300]
        if status is not None:
            st.last_status = status
        if ms is not None:
            st.last_ms = int(ms)
        if limited:
            st.last_limited_at = t
            st.last_limited_note = limited[:300]
        _dirty = True


def _state_name(st: _State | None) -> str:
    if st is None or (st.last_ok_at is None and st.last_fail_at is None):
        return "unused"
    last_ok = st.last_ok_at or 0.0
    if st.last_limited_at is not None and st.last_limited_at >= last_ok:
        return "limited"
    if st.last_fail_at is not None and st.last_fail_at > last_ok:
        return "failing"
    return "ok"


STATE_LABELS = {"ok": "正常", "failing": "最近一次失败", "limited": "被限流", "unused": "这次启动以来还没用过"}


def snapshot() -> list[dict]:
    """全部来源的现状。出问题的（被限流、最近一次失败）排在最前面，其余照 SOURCES 的顺序；认不出的主机放最后。"""
    with _lock:
        states = {k: _State(**vars(v)) for k, v in _states.items()}
    rows = []
    for i, s in enumerate(SOURCES):
        rows.append(_row(s.id, s.name, s.provider, [h + p for h, p in s.match], list(s.used_for), s.limits,
                         states.get(s.id), i))
    extra = sorted(k for k in states if k not in _BY_ID)
    for j, k in enumerate(extra):
        host = k.split(":", 1)[1]
        rows.append(_row(k, host, "其他", [host], [], "不在已知来源的表里（新加的接口忘了登记，或者跳转到了别的主机）。",
                         states[k], len(SOURCES) + j))
    order = {"limited": 0, "failing": 1, "ok": 2, "unused": 3}
    rows.sort(key=lambda r: (order[r["state"]], r["_i"]))
    for r in rows:
        r.pop("_i")
    return rows


def _row(sid, name, provider, endpoints, used_for, limits, st: _State | None, i: int) -> dict:
    state = _state_name(st)
    st = st or _State()
    return {"id": sid, "name": name, "provider": provider, "endpoints": endpoints, "used_for": used_for,
            "limits": limits, "key_required": False, "state": state, "state_label": STATE_LABELS[state],
            "ok_count": st.ok_count, "fail_count": st.fail_count, "last_ok_at": st.last_ok_at,
            "last_fail_at": st.last_fail_at, "last_error": st.last_error or None, "last_status": st.last_status,
            "last_limited_at": st.last_limited_at, "last_limited_note": st.last_limited_note or None,
            "last_ms": st.last_ms, "_i": i}


def get(source: str) -> dict | None:
    """一个来源的现状（snapshot 里的一行）；没有这个来源返回 None。"""
    return next((r for r in snapshot() if r["id"] == source), None)


def dump() -> dict:
    """存盘用：{来源: 各项}。"""
    with _lock:
        return {k: dict(vars(v)) for k, v in _states.items()}


def load(data: dict) -> None:
    """把存下来的合进来：计数相加不合适（那是上一次启动的），只补时间和原话——两边都有时取较新的。"""
    global _dirty
    if not isinstance(data, dict):
        return
    with _lock:
        for sid, saved in data.items():
            if not isinstance(saved, dict) or not isinstance(sid, str):
                continue
            st = _states.setdefault(sid, _State())
            for at, extra in (("last_ok_at", ()), ("last_fail_at", ("last_error",)),
                              ("last_limited_at", ("last_limited_note",))):
                when = saved.get(at)
                if isinstance(when, (int, float)) and (getattr(st, at) is None or when > getattr(st, at)):
                    setattr(st, at, float(when))
                    for name in extra:
                        if isinstance(saved.get(name), str):
                            setattr(st, name, saved[name][:300])
            if st.last_status is None and isinstance(saved.get("last_status"), int):
                st.last_status = saved["last_status"]
            if st.last_ms is None and isinstance(saved.get("last_ms"), int):
                st.last_ms = saved["last_ms"]
        _dirty = True


def take_dirty() -> bool:
    """有没有新记录（取完清掉）。定时存盘用，没变化就不写。"""
    global _dirty
    with _lock:
        was, _dirty = _dirty, False
        return was


def reset() -> None:
    """测试用：清空。"""
    global _dirty
    with _lock:
        _states.clear()
        _dirty = False
