"""回测页的实验记录（单次、对比、寻优、强化学习；做法和理由在 docs/qpan-records-notes.md）。每次计算的结果都带一段
`provenance`：

- program：是哪个程序算的（stockagent/program.py；iPhone 版写 App 的版本号和构建号）；
- data：用的是哪份行情，每只一份：代码、来源、复权办法、起止日期、几根、内容的摘要（`fingerprint`）；
- tries：这只股票的这个策略到现在试过几组、这只股票上各种策略一共试过几组（这本账在 Store 的 backtest_tries 表里，
  不随 artifacts 的清理丢）；
- deflated：按组数折算以后的夏普（deflate.py，和研究页同一个算法）；
- lines / notes：给人看的几句（动态的那几句两边各自拼，固定的说明在 TEXTS，导出给 iPhone 版用）。

计算的那一步（runner.py、backtest/rl.py）只算不存：在 provenance 里放 data、trials（这次算过的每一组）、
targets（要折算夏普的那几组的每期收益的矩）；接口和助手的工具拿到结果以后调 `attach` 记账、补齐其余几项，再存结果。

"试过一组"的意思照研究页（research/specs.py 的 strategy_key / try_key）：
- 策略本身（strategy_key）：股票、策略、成交方式，加上自定义条件的表达式（改了表达式是另一个策略，和研究页"公式是策略本身"一样）；
- 一组（try_key）：再加上全部参数、请求里的区间（没填的就是没填：每天重跑同一个默认区间不算新的一组）、资金和费用设置；
  寻优的样本内、样本外各算各的（part）。同一组重复算只记一次。
折算按这只股票上各种策略的总组数（same_symbol），不只按这个策略的：换策略、改表达式也是在同一段行情上多挑了一次。
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime

import numpy as np

from ... import program
from .deflate import deflated_sharpe, moments, tries_variance

SOURCE = "tencent_day"
SOURCE_NAMES = {SOURCE: "腾讯财经日 K"}
ADJUST_NAMES = {"total_return": "涨跌幅复权，由数据源的前复权价推导", "vendor": "数据源的前复权价", "raw": "未复权价"}
FINGERPRINT_TAG = "kanpan-bars-v1"
KINDS = ("backtest", "compare", "optimize", "rl")
RL_TITLE = "强化学习"

# 给人看的固定说明：网页、iPhone 版都取后端给的（iPhone 版经 ios/shared_data.py 导出）
TEXTS = {
    "data": "行情摘要按回测区间里每一根日 K 的日期、未复权的开高低收、成交量和复权因子算：同一份行情得到同一个摘要；"
            "后来分红送转使复权价整体变了、数据源改了历史，摘要就变。指标预热用的更早几根不算在内。",
    "tries": "试过几组：同一只股票同一个策略，参数或区间不一样就算多试了一组（换一段区间看也算）；寻优网格里算过的每一组都算"
             "（不只是摆出来的前几名，样本外检验的几组另算），对比里每只 × 每个方案算一组，强化学习每换一种奖惩、区间、种子算一组；"
             "同一组重复算只记一次。这本账单独存，回测结果被清理了它也还在。",
    "deflate": "折算夏普（Bailey 和 López de Prado 的 Deflated Sharpe，和研究页稳健性检查同一个算法）：按试过的组数和各组夏普"
               "散得多开，扣掉「试这么多次碰巧最好」的部分，算真实夏普大于 0 的概率。按这只股票上各种策略一共试过的组数折算，"
               "不只按这个策略的：换策略、改自定义条件也是在同一段行情上多挑了一次。试得越多，最好的那组越可能只是运气。",
    "since": "这本账从 {since} 起记，以前跑过的没有算进去。",
    "since_none": "账上还没有记录。",
    "readonly": "这次是外部 AI 经 MCP 调用的，只读：没有记进本机的账；上面的组数是账上已有的加上这一次的，外部调用之间不互相累计。",
    "missing": "程序版本、行情摘要、试过几组：没有记录（这条结果是加上这几项以前存的）。",
    "no_deflate": "没法算（天数太少，或者收益没有波动）",
}


# ---------------------------------------------------------------- 摘要 ----

def canon(v):
    """算摘要前把数规整一下：整数值的小数写成整数（5.0 和 5 是同一组），iPhone 版同样处理。"""
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, (int, np.integer)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        x = float(v)
        return int(x) if math.isfinite(x) and x == int(x) and abs(x) < 1e15 else x
    if isinstance(v, dict):
        return {str(k): canon(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [canon(x) for x in v]
    return str(v)


def digest(obj) -> str:
    """键排序后的 JSON 的 sha1 前 16 位（和选股记录的 record_key 同一种写法，iPhone 版逐字一样）。"""
    text = json.dumps(canon(obj), sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def _day12(x: float) -> float:
    return float(format(float(x), ".12g"))


def fingerprint(prep, i0: int | None = None, i1: int | None = None) -> dict:
    """这次用的行情：回测区间 [i0, i1] 里每一根的日期、未复权开高低收、成交量、复权因子（取 12 位有效数字：
    两边浮点运算顺序不同时末位可能差一点，不影响结果）按 float64 小端排好取 SHA-256。前面加上代码和复权办法。"""
    a = prep.i0 if i0 is None else i0
    b = prep.i1 if i1 is None else i1
    part = prep.hist.df.iloc[a:b + 1]
    n = len(part)

    def col(k: str) -> np.ndarray:                 # 测试里造的行情可能缺几列：当缺的值算，不让回测失败
        return part[k].to_numpy(dtype=float) if k in part else np.full(n, np.nan)
    days = part["date"].to_numpy().astype("datetime64[D]").astype("int64").astype(float)
    factor = np.array([_day12(x) for x in col("factor")], dtype=float)
    mat = np.column_stack([days, *(col(k) for k in ("raw_open", "raw_high", "raw_low", "raw_close", "volume")), factor])
    mat = np.where(np.isfinite(mat), mat, -1.0) + 0.0         # 缺的值、-0.0 写成固定的样子
    h = hashlib.sha256(f"{FINGERPRINT_TAG}\n{prep.sym.canonical}\n{prep.hist.quality}\n".encode("utf-8"))
    h.update(np.ascontiguousarray(mat, dtype="<f8").tobytes())
    dates = part["date"].dt.strftime("%Y-%m-%d").tolist()
    return {"symbol": prep.sym.canonical, "source": SOURCE, "adjust": prep.hist.quality, "first": dates[0],
            "last": dates[-1], "bars": len(dates), "digest": h.hexdigest()[:16]}


# ---------------------------------------------------------------- 一组 ----

def iso_day(v) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return date.fromisoformat(str(v)[:10]).isoformat()


def _num(v) -> float | None:
    return None if v is None or v == "" else float(v)


def _pct(v) -> float | None:
    x = _num(v)
    return x if x else None                       # 0 和不填一样：不设（runner._pct_arg）


def settings_key(spec) -> dict:
    """一次回测请求里除了策略和参数以外影响结果的设置（请求里写的，没填的就是 None）。spec 是 runner.BacktestSpec。"""
    return {"start": iso_day(spec.start), "end": iso_day(spec.end), "execution": str(spec.execution),
            "initial_capital": _num(spec.initial_capital), "stop_loss_pct": _pct(spec.stop_loss_pct),
            "take_profit_pct": _pct(spec.take_profit_pct), "trailing_stop_pct": _pct(spec.trailing_stop_pct),
            "slippage_pct": float(spec.slippage_pct or 0), "commission_rate_pct": _num(spec.commission_rate_pct),
            "lot_size": _num(spec.lot_size), "risk_free_pct": float(spec.risk_free_pct)}


def strategy_key(symbol: str, strategy: str, execution: str, texts: dict | None = None) -> str:
    return digest({"symbol": symbol, "strategy": strategy, "execution": execution, "texts": texts or {}})


def trial(symbol: str, name: str, strategy: str, title: str, texts: dict, params: dict, settings: dict,
          sharpe, part: str | None = None, ratio: float | None = None) -> dict:
    """算过的一组。texts：算策略本身的那几个参数（自定义条件的表达式）。"""
    key = {"symbol": symbol, "strategy": strategy, "params": params, **settings, "part": part, "train_ratio": ratio}
    return {"symbol": symbol, "name": name, "strategy": strategy, "title": title,
            "strategy_key": strategy_key(symbol, strategy, settings["execution"], texts), "try_key": digest(key),
            "sharpe": None if sharpe is None or not math.isfinite(sharpe) else float(sharpe)}


def excess_moments(equity, initial: float, ppy: int, risk_free: float) -> dict:
    """每天的超额收益（扣掉无风险利率，和页面上的夏普同一个口径，metrics.curve_stats）的矩。"""
    full = np.concatenate([[float(initial)], np.asarray(equity, dtype=float)])
    return moments(full[1:] / full[:-1] - 1.0 - risk_free / ppy)


def target(t: dict, label: str, equity, initial: float, ppy: int, risk_free: float) -> dict:
    """要折算夏普的一组：t 是 trial() 的结果，label 是给人看的主语（单次回测是空的）。"""
    return {"label": label, "symbol": t["symbol"], "try_key": t["try_key"], "sharpe": t["sharpe"], "ppy": int(ppy),
            **excess_moments(equity, initial, ppy, risk_free)}


# ---------------------------------------------------------------- 记账 ----

def _r(x, digits: int):
    return None if x is None or not math.isfinite(x) else round(float(x), digits)


def attach(result: dict, store, program_info: dict | None = None) -> dict:
    """记账（store.save_tries；外部 AI 经 MCP 调用时那是只读的库，返回 None，就不记），补齐 provenance。返回 result。"""
    prov = result.setdefault("provenance", {})
    trials = prov.pop("trials", None) or []
    targets = prov.pop("targets", None) or []
    uniq: dict[str, dict] = {}
    for t in trials:
        uniq.setdefault(t["try_key"], t)
    known = store.tries_known(list(uniq))
    new = [t for k, t in uniq.items() if k not in known]
    saved = store.save_tries(list(uniq.values())) if uniq else 0
    recorded = saved is not None
    new_by_symbol: dict[str, list[dict]] = {}
    for t in new:
        new_by_symbol.setdefault(t["symbol"], []).append(t)
    groups: dict[tuple[str, str], dict] = {}
    for t in uniq.values():
        g = groups.setdefault((t["symbol"], t["strategy_key"]), {
            "symbol": t["symbol"], "name": t["name"], "strategy": t["strategy"], "title": t["title"],
            "this_run": 0, "added": 0})
        g["this_run"] += 1
        g["added"] += t["try_key"] not in known
    totals: dict[str, int] = {}
    items = []
    for (sym, skey), g in groups.items():
        if sym not in totals:
            totals[sym] = store.tries_count(symbol=sym) + (0 if recorded else len(new_by_symbol.get(sym, [])))
        same = store.tries_count(strategy_key=skey) + (0 if recorded else g["added"])
        items.append({**g, "same_strategy": same, "same_symbol": totals[sym]})
    deflated = []
    for tg in targets:
        sym = tg["symbol"]
        if sym not in totals:
            totals[sym] = store.tries_count(symbol=sym) + (0 if recorded else len(new_by_symbol.get(sym, [])))
        sharpes = store.tries_sharpes(sym) + ([] if recorded else [t["sharpe"] for t in new_by_symbol.get(sym, [])
                                                                   if t["sharpe"] is not None])
        var = tries_variance(sharpes, tg["ppy"])
        ds = deflated_sharpe(tg["per_period"], tg["observations"], tg["skew"], tg["kurtosis"], totals[sym], var)
        deflated.append({"label": tg["label"], "symbol": sym, "sharpe": tg["sharpe"], "tries": totals[sym],
                         "sharpes": len(sharpes), "variance": _r(var, 10), "probability": _r(ds["probability"], 4),
                         "expected_max": _r(ds["expected_max"], 6), "observations": tg["observations"],
                         "per_period": _r(tg["per_period"], 6), "skew": _r(tg["skew"], 4),
                         "kurtosis": _r(tg["kurtosis"], 4)})
    prov["program"] = program_info if program_info is not None else program.info()
    prov["tries"] = {"recorded": recorded, "since": store.tries_since(), "items": items}
    prov["deflated"] = deflated
    prov["lines"] = lines(prov)
    prov["notes"] = notes(prov)
    return result


def missing() -> dict:
    """以前存的结果没有这一段：重新打开时给页面的（GET /api/artifacts/{id}）。"""
    return {"missing": True, "lines": [TEXTS["missing"]], "notes": []}


# ---------------------------------------------------------------- 几句话 ----

def _pct_text(p) -> str:
    return TEXTS["no_deflate"] if p is None else f"{p * 100:.0f}%"


def _sharpe_text(s) -> str:
    return "夏普没算出来" if s is None else f"夏普 {s:.2f}"


def data_text(d: dict) -> str:
    return (f"{d['symbol']}，{SOURCE_NAMES.get(d['source'], d['source'])}（{ADJUST_NAMES.get(d['adjust'], d['adjust'])}），"
            f"{d['first']} ~ {d['last']}，{d['bars']} 根，摘要 {d['digest']}")


def lines(prov: dict) -> list[str]:
    """这次结果的几句（程序、行情、试过几组、折算夏普）。iPhone 版在 Records.swift 里照这个拼。"""
    out = ["程序：" + program.describe(prov.get("program"))]
    data = prov.get("data") or []
    if data:
        out.append("行情：" + "；".join(data_text(d) for d in data))
    items = (prov.get("tries") or {}).get("items") or []
    by_symbol: dict[str, list[dict]] = {}
    for it in items:
        by_symbol.setdefault(it["symbol"], []).append(it)
    for sym, group in by_symbol.items():
        added = sum(it["added"] for it in group)
        tail = f"这次新添了 {added} 组" if added else "这次算的以前都算过，没有新添"
        if len(group) == 1:
            it = group[0]
            out.append(f"试过几组：{it['name']}的「{it['title']}」到现在试过 {it['same_strategy']} 组，"
                       f"这只股票上各种策略一共试过 {it['same_symbol']} 组（{tail}）")
        else:
            each = "、".join(f"「{it['title']}」{it['same_strategy']} 组" for it in group)
            out.append(f"试过几组：{group[0]['name']}上各种策略一共试过 {group[0]['same_symbol']} 组；"
                       f"这次的几个策略各自到现在试过：{each}（{tail}）")
    deflated = prov.get("deflated") or []
    if len(deflated) == 1:
        ds = deflated[0]
        if ds["probability"] is None:
            out.append(f"折算夏普：{ds['label']}{_sharpe_text(ds['sharpe'])}，{TEXTS['no_deflate']}")
        else:
            out.append(f"折算夏普：{ds['label']}{_sharpe_text(ds['sharpe'])}，按这只股票上试过的 {ds['tries']} 组折算以后，"
                       f"真实夏普大于 0 的概率 {_pct_text(ds['probability'])}")
    elif deflated:
        out.append("折算夏普（按各自那只股票上试过的组数折算以后，真实夏普大于 0 的概率）："
                   + "、".join(f"{ds['label']} {_pct_text(ds['probability'])}" for ds in deflated))
    return out


def notes(prov: dict) -> list[str]:
    t = prov.get("tries") or {}
    since = TEXTS["since"].format(since=t["since"]) if t.get("since") else TEXTS["since_none"]
    out = [TEXTS["data"], TEXTS["tries"] + since, TEXTS["deflate"]]
    if not t.get("recorded", True):
        out.append(TEXTS["readonly"])
    return out


def brief(result: dict) -> dict:
    """给大模型看的那一小段：试过几组、折算夏普、记没记账（不带程序和行情的细节）。"""
    prov = result.get("provenance") or {}
    t = prov.get("tries") or {}
    out = {"tries": [{k: it[k] for k in ("symbol", "strategy", "same_strategy", "same_symbol", "added")}
                     for it in t.get("items") or []],
           "deflated_sharpe": [{k: ds[k] for k in ("label", "symbol", "sharpe", "tries", "probability")}
                               for ds in prov.get("deflated") or []],
           "recorded": bool(t.get("recorded", False))}
    if not out["recorded"]:
        out["note"] = TEXTS["readonly"]
    return out
