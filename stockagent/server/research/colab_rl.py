"""强化学习的调参搜索放到 Colab 上跑（方案 8.9）：把 backtest/rl_tune.py 的一次调参（ROUNDS 里的设置）搬到 Colab 上重跑。

rl_tune.py 是只读的离线工具，这里一行不改它，只在外面包三件事：
- 本机导出（colab_jobs.py 调）：照 rl_tune.load 取每只股票截止那一次调参日期的 10 年日线，连同回测设置打成
  basket.npz（numpy 自己的格式，`allow_pickle=False` 就能读，不靠两边 numpy、pandas 的版本一致；pickle 不行）。
- Colab 上（run_tune，笔记本最后一格调它）：还原成 rl_tune 要的 {代码: (BacktestSpec, 准备好的行情)}；单项搜索、
  组合搜索按小段算、每段存进度（断了从上到下重跑接着算），再交给 rl_tune.search 汇总——算过的不再算，所以挑选的
  规矩就是 rl_tune 自己的；查一遍测试期有没有影响挑选；最后按网页上的完整流程在测试期上检验（rl_tune.final_test，
  按股票存进度）。返回的和 `python -m stockagent.backtest.rl_tune --out …` 写的 JSON 一样，外加查测试期的那一份。
- 本机导回（colab_jobs.py 调这里的 read_result）：结果当不可信的数据读，只留认得的字段、核对挑选和成绩表对得上；
  测试期上的汇总在本机用 rl_tune 的函数重算；查测试期的比较在本机做。

**没有在真的 Colab 上跑过**：测试里是在本机一个干净的进程里把导出的笔记本一格一格跑（google.colab 用替身），
用的是合成行情和缩小的设置。
"""

from __future__ import annotations

import dataclasses
import io
import json
import math
import os
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from ...backtest import rl, rl_tune
from ...data.service import History
from ...markets import Symbol, SymbolError, TradingRules, parse_symbol
from ..quant.engine import EngineConfig
from ..quant.runner import BacktestSpec, _Prepared
from .common import ResearchError

BASKET_FILE = "basket.npz"
FORMAT = 1
STEP = 4                    # 搜索时每算几组奖惩存一次进度
CHECK_SEED = 99             # 查测试期时改价格用的随机数
TAGS = ("default", "first_best", "best")
TAG_NAMES = {"default": "基准", "first_best": "单项冠军", "best": "组合冠军"}
PRICE_COLUMNS = ("open", "high", "low", "close", "raw_open", "raw_high", "raw_low", "raw_close")


# ---------------------------------------------------------------- 调参的设置 ----

def tune_round(no) -> rl_tune.Round:
    try:
        rd = rl_tune.ROUNDS.get(int(no))
    except (TypeError, ValueError):
        rd = None
    if rd is None:
        raise ResearchError("rl_tune 调过的是第 " + "、".join(str(k) for k in sorted(rl_tune.ROUNDS)) + " 次，没有这一次")
    return rd


def tune_params(rd: rl_tune.Round, episodes: int | None = None, monkeys: int | None = None, workers: int = 0) -> dict:
    """带到 Colab 上的参数：照 rl_tune.main 的设置。单项搜索的旋钮写成有顺序的表（挑选结果和顺序有关，JSON 的对象不保证顺序）。

    episodes / monkeys 只有测试会改小（导出总是用 rl_tune 里的常数）；workers 0 表示 Colab 上有几个 CPU 用几个进程。"""
    return {"round": rd.no, "end": rd.end, "base": rd.base, "tune": list(rd.tune), "holdout": list(rd.holdout),
            "folds": [list(f) for f in rd.folds], "seeds": list(rd.seeds), "test_seeds": list(rd.test_seeds),
            "sweep": [[k, list(v)] for k, v in rd.sweep.items()],
            "episodes": rl_tune.EPISODES if episodes is None else int(episodes),
            "monkeys": rl_tune.MONKEYS if monkeys is None else int(monkeys),
            "train_ratio": rl_tune.TRAIN_RATIO, "top_levels": rl_tune.TOP_LEVELS, "workers": int(workers)}


def _settings(params: dict) -> dict:
    try:
        st = {"round": int(params["round"]), "end": str(params["end"]), "base": str(params["base"]),
              "tune": [str(s) for s in params["tune"]], "holdout": [str(s) for s in params["holdout"]],
              "folds": tuple((float(a), float(b)) for a, b in params["folds"]),
              "seeds": tuple(int(x) for x in params["seeds"]), "test_seeds": tuple(int(x) for x in params["test_seeds"]),
              "sweep": {str(k): tuple(float(v) for v in levels) for k, levels in params["sweep"]},
              "episodes": int(params["episodes"]), "monkeys": int(params["monkeys"]),
              "workers": int(params.get("workers") or 0)}
        same = (float(params["train_ratio"]) == rl_tune.TRAIN_RATIO and int(params["top_levels"]) == rl_tune.TOP_LEVELS)
    except (KeyError, TypeError, ValueError):
        raise ResearchError("参数不全或者类型不对：笔记本里的参数格被改过？") from None
    if not same or st["base"] not in rl.PRESETS or not st["tune"] or not st["seeds"] or not st["test_seeds"]:
        raise ResearchError("参数和这份 rl_tune 的代码对不上（训练期比例、组合搜索取几档、基准方案）")
    return st


def rounds_view() -> list[dict]:
    """页面用：rl_tune 调过的几次。notes 是点导出之前要看到的话（导出以后的说明里也用其中两条，只写这一份）。"""
    return [{"round": rd.no, "end": rd.end, "base": rd.base, "base_title": rl.PRESETS[rd.base].title,
             "tune": len(rd.tune), "holdout": len(rd.holdout), "folds": len(rd.folds), "seeds": len(rd.seeds),
             "test_seeds": len(rd.test_seeds), "knobs": len(rd.sweep), "notes": round_notes(rd)}
            for rd in rl_tune.ROUNDS.values()]


def _is_a_share(code: str) -> bool:
    try:
        return parse_symbol(code).exchange in ("SH", "SZ", "BJ")
    except SymbolError:
        return False


def round_notes(rd) -> list[str]:
    """导出之前给人看的：要联网取多少行情、要跑多久、这是重跑不是新的检验。"""
    codes = list(dict.fromkeys(list(rd.tune) + list(rd.holdout)))
    a_shares = sum(_is_a_share(c) for c in codes)
    fetch = f"点导出以后先在后台联网取这 {len(codes)} 只股票截止 {rd.end} 的 10 年日线，取完才出笔记本。"
    if a_shares:
        fetch += (f"其中 {a_shares} 只是 A 股：腾讯的 A 股复权接口取得太密会暂时拒绝，有一只没取到复权数据就不导出"
                  "（会说是哪几只），过一会儿再导。")
    return [fetch, long_run_note(), rerun_note(rd)]


def long_run_note() -> str:
    return ("要跑很久：第二次调参在 M4 Pro 上用 12 个进程约半小时（rl_tune.py 的说明）；Colab 免费版一般只有 2 个 CPU，"
            "会慢很多（没有实测）。每算几组存一次进度，断了从上到下重跑会接着算；连上 Google 云端硬盘的话，换了机器也接得上。")


def rerun_note(rd) -> str:
    return (f"这是重跑：设置和 README「哪种奖惩最合适」里第 {rd.no} 次的一样，那时测试期已经看过，这次不是新的检验；"
            "行情是现在重新取的，前复权价会随之后的分红送转变，数和 README 里的可能有出入。")


# ---------------------------------------------------------------- 行情 ⇄ npz ----

def _plain(obj) -> dict:
    """dataclass → 只有 JSON 类型的 dict（日期写成 YYYY-MM-DD）。"""
    out = {}
    for f in dataclasses.fields(obj):
        v = getattr(obj, f.name)
        if dataclasses.is_dataclass(v):
            v = _plain(v)
        elif isinstance(v, date):
            v = v.isoformat()
        out[f.name] = v
    return out


def _json_default(o):
    if isinstance(o, np.generic):
        return o.item()
    raise TypeError(f"{type(o).__name__} 存不进 JSON")


def _fields(cls, d: dict, **override) -> dict:
    return {f.name: override[f.name] if f.name in override else d[f.name] for f in dataclasses.fields(cls)}


def _day(v):
    return None if v is None else date.fromisoformat(str(v)[:10])


def _symbol(d: dict) -> Symbol:
    return Symbol(str(d["code"]), str(d["exchange"]))


def _pack_frame(df: pd.DataFrame, k: int, arrays: dict) -> dict:
    cols = []
    for j, name in enumerate(df.columns):
        s = df[name]
        key = f"s{k}c{j}"
        if pd.api.types.is_datetime64_dtype(s.dtype):
            arrays[key] = s.to_numpy().astype("datetime64[ns]").astype("int64")
            kind = "datetime"
        elif s.dtype.kind in "biuf":
            arrays[key] = np.ascontiguousarray(s.to_numpy())
            kind = "number"
        else:
            raise ResearchError(f"行情表里的「{name}」一列不是数字或日期，打不进 Colab 的数据文件")
        cols.append({"name": str(name), "key": key, "kind": kind, "dtype": str(s.dtype)})
    idx = df.index
    if isinstance(idx, pd.RangeIndex) and idx.start == 0 and idx.step == 1:
        index = None
    elif idx.dtype.kind in "iu":
        index = f"s{k}i"
        arrays[index] = idx.to_numpy().astype("int64")
    else:
        raise ResearchError("行情表的行号不是整数，打不进 Colab 的数据文件")
    return {"columns": cols, "index": index, "rows": len(df)}


def _unpack_frame(z, info: dict) -> pd.DataFrame:
    data = {}
    for c in info["columns"]:
        a = z[c["key"]]
        if c["kind"] == "datetime":
            s = pd.Series(a.astype("datetime64[ns]"))
            if str(s.dtype) != c["dtype"]:
                try:
                    s = s.astype(c["dtype"])
                except (TypeError, ValueError):
                    pass                        # 这边的 pandas 不认那种精度：留纳秒，日期一样
        else:
            s = pd.Series(a)
        data[c["name"]] = s
    df = pd.DataFrame(data)
    if info.get("index"):
        df.index = pd.Index(z[info["index"]])
    if len(df) != int(info["rows"]):
        raise ResearchError("数据文件里的行情行数对不上")
    return df


def pack_basket(data: dict) -> bytes:
    """{代码: (BacktestSpec, 准备好的行情)}（rl_tune.load 的返回值）→ npz 的字节。"""
    arrays, stocks = {}, []
    for k, (code, (bt, prep)) in enumerate(data.items()):
        h = prep.hist
        stocks.append({
            "code": code, "spec": _plain(bt), "frame": _pack_frame(h.df, k, arrays),
            "prep": {"sym": _plain(prep.sym), "name": prep.name, "i0": int(prep.i0), "i1": int(prep.i1),
                     "cfg": _plain(prep.cfg), "capital_auto": bool(prep.capital_auto), "notes": list(prep.notes)},
            "hist": {"symbol": _plain(h.symbol), "quality": h.quality, "note": h.note, "events": list(h.events),
                     "fetched_at": float(h.fetched_at), "exhausted": bool(h.exhausted), "degraded": bool(h.degraded)},
        })
    info = json.dumps({"format": FORMAT, "stocks": stocks}, ensure_ascii=False, default=_json_default)
    arrays["info"] = np.frombuffer(info.encode("utf-8"), dtype=np.uint8)
    buf = io.BytesIO()
    np.savez_compressed(buf, **arrays)
    return buf.getvalue()


def unpack_basket(src) -> dict:
    """npz（路径、文件对象或字节）→ {代码: (BacktestSpec, 准备好的行情)}，和 rl_tune.load 给的一样。"""
    if isinstance(src, (bytes, bytearray)):
        src = io.BytesIO(src)
    out = {}
    with np.load(src, allow_pickle=False) as z:
        info = json.loads(bytes(z["info"]).decode("utf-8"))
        if info.get("format") != FORMAT:
            raise ResearchError("数据文件的格式和这份代码对不上")
        for st in info["stocks"]:
            h, p, sp = st["hist"], st["prep"], st["spec"]
            hist = History(symbol=_symbol(h["symbol"]), df=_unpack_frame(z, st["frame"]), quality=h["quality"],
                           note=h["note"], events=list(h["events"]), fetched_at=float(h["fetched_at"]),
                           exhausted=bool(h["exhausted"]), degraded=bool(h["degraded"]))
            cfg = p["cfg"]
            prep = _Prepared(sym=_symbol(p["sym"]), name=p["name"], hist=hist, i0=int(p["i0"]), i1=int(p["i1"]),
                             cfg=EngineConfig(**_fields(EngineConfig, cfg, rules=TradingRules(**_fields(TradingRules,
                                                                                                         cfg["rules"])))),
                             capital_auto=bool(p["capital_auto"]), notes=list(p["notes"]))
            bt = BacktestSpec(**_fields(BacktestSpec, sp, start=_day(sp["start"]), end=_day(sp["end"])))
            out[st["code"]] = (bt, prep)
    return out


def basket_info(data: dict) -> dict:
    """导出记录里给人看的：每只股票的名字、行情从哪天到哪天、多少根。"""
    out = {}
    for code, (_, prep) in data.items():
        d = prep.hist.df["date"]
        out[code] = {"name": str(prep.name), "first": str(d.iloc[prep.i0])[:10], "last": str(d.iloc[prep.i1])[:10],
                     "bars": int(prep.i1 - prep.i0 + 1)}
    return out


# ---------------------------------------------------------------- 在 Colab 上跑 ----

def _workers(n: int) -> int:
    return n if n > 0 else max(1, os.cpu_count() or 1)


@contextmanager
def _test_settings(st: dict):
    """final_test 的训练轮数和猴子数是 rl_tune 里的常数；只有测试用缩小的设置，那时在这个进程里临时改、算完改回。"""
    old = (rl_tune.EPISODES, rl_tune.MONKEYS)
    changed = old != (st["episodes"], st["monkeys"])
    if changed:
        rl_tune.EPISODES, rl_tune.MONKEYS = st["episodes"], st["monkeys"]
    try:
        yield changed
    finally:
        rl_tune.EPISODES, rl_tune.MONKEYS = old


def _fill(ev: dict, tune: dict, rewards: list[dict], stage: str, st: dict, workers: int, progress) -> None:
    """一批奖惩在所有验证段上的成绩，每 STEP 组存一次进度（和 rl_tune.search 里的 run() 同一个算法，只是分得更细）。"""
    todo = [r for r in rewards if rl_tune._key(r) not in ev["rows"]]
    print(f"{stage}：{len(rewards)} 组奖惩（{len(rewards) - len(todo)} 组前面算过）× {len(tune)} 只股票 × "
          f"{len(st['folds'])} 段验证 × {len(st['seeds'])} 个种子", flush=True)
    for i in range(0, len(todo), STEP):
        chunk = todo[i:i + STEP]
        part = progress.step(["evaluate", [list(rl_tune._key(r)) for r in chunk]], rl_tune.evaluate, tune, chunk,
                             workers, episodes=st["episodes"], monkeys=st["monkeys"], seeds=st["seeds"],
                             folds=st["folds"])
        ev["windows"], ev["bh"] = part["windows"], part["bh"]
        ev["rows"].update(part["rows"])
        print(f"  {stage}：{min(i + STEP, len(todo))}/{len(todo)} 组", flush=True)


def rewrite_test_period(prep, seed: int = CHECK_SEED):
    """把测试期（rl_tune 的切法）的价格整段乘一段随机走势、成交量倒过来，别的不动。"""
    split = rl.split_index(prep, rl_tune.TRAIN_RATIO)
    df = prep.hist.df.copy()
    n = len(df) - split
    scale = np.exp(np.cumsum(np.random.default_rng(seed).normal(0.01, 0.05, n)))
    for col in PRICE_COLUMNS:
        if col in df.columns:
            vals = df[col].to_numpy(dtype=float, copy=True)
            vals[split:] *= scale
            df[col] = vals
    if "volume" in df.columns:
        vol = df["volume"].to_numpy(copy=True)
        vol[split:] = vol[split:][::-1]
        df["volume"] = vol
    return dataclasses.replace(prep, hist=dataclasses.replace(prep.hist, df=df)), split


def check_test_period(tune: dict, ev: dict, rewards: list[dict], st: dict) -> dict:
    """挑选只看训练期：把第一只调参股票测试期的价格整段改掉，重算这几组奖惩在各段验证上的成绩，原样记下改前改后。
    比较在本机导回时做（read_result）。和 tests/test_rl_tune.py 的 test_tuning_never_sees_the_test_period 同一个办法。"""
    code = next(iter(tune))
    bt, prep = tune[code]
    changed, split = rewrite_test_period(prep)
    part = rl_tune.evaluate({code: (bt, changed)}, rewards, 1, episodes=st["episodes"], monkeys=st["monkeys"],
                            seeds=st["seeds"][:1], folds=st["folds"])
    where = {tuple(w): i for i, w in enumerate(ev["windows"])}
    rows = []
    for r in rewards:
        k = rl_tune._key(r)
        for j, w in enumerate(part["windows"]):
            i = where[tuple(w)]
            rows.append({"reward": dict(r), "window": list(w), "before": ev["rows"][k][i], "after": part["rows"][k][j]})
    bh = [{"window": list(w), "before": ev["bh"][where[tuple(w)]], "after": part["bh"][j]}
          for j, w in enumerate(part["windows"])]
    return {"symbol": code, "from": str(prep.hist.df["date"].iloc[split])[:10], "rewards": len(rewards),
            "windows": len(part["windows"]), "rows": rows, "bh": bh}


def _final(one: dict, cands: dict, workers: int, st: dict) -> dict:
    with _test_settings(st) as small:
        return rl_tune.final_test(one, cands, 1 if small else workers, st["test_seeds"])


def summaries(tests: dict, st: dict) -> tuple[dict, dict]:
    """测试期上的汇总（和 rl_tune.main 一样）；一组里一只能用的股票都没有时记 None。"""
    summary, versus = {}, {}
    for group, syms in (("tune", st["tune"]), ("holdout", st["holdout"])):
        ok = {tag: [s for s in syms if s in tests and "error" not in tests[s].get(tag, {"error": ""})] for tag in TAGS}
        summary[group] = {tag: rl_tune.test_summary(tests, ok[tag], tag) if ok[tag] else None for tag in TAGS}
        versus[group] = {}
        for tag in ("first_best", "best"):
            both = [s for s in ok[tag] if s in ok["default"]]
            versus[group][tag] = rl_tune.paired_test(tests, both, tag, "default") if both else None
    return summary, versus


def run_tune(params: dict, data_dir: Path, out_dir: Path, progress) -> dict:
    """Colab 上的入口：rl_tune 的一次调参，从头到尾。结果和 rl_tune 命令行写的 JSON 一样，外加 check（查测试期）。"""
    st = _settings(params)
    data = unpack_basket(Path(data_dir) / BASKET_FILE)
    missing = [s for s in st["tune"] + st["holdout"] if s not in data]
    if missing:
        raise ResearchError("数据文件里缺了这几只：" + "、".join(missing))
    tune = {s: data[s] for s in st["tune"]}
    workers = _workers(st["workers"])
    base = rl_tune.base_reward(st["base"])
    print(f"第 {st['round']} 次调参：从「{rl.PRESETS[st['base']].title}」出发，行情截止 {st['end']}；"
          f"{len(st['tune'])} 只股票调参、{len(st['holdout'])} 只检验；{workers} 个进程", flush=True)
    ev = {"windows": None, "bh": None, "rows": {}}
    first = rl_tune.sweep_rewards(base, st["sweep"])
    _fill(ev, tune, first, "单项搜索", st, workers, progress)
    levels = rl_tune.best_levels(ev, rl_tune.TOP_LEVELS, base, st["sweep"])
    second = rl_tune.grid_rewards(levels, base)
    _fill(ev, tune, second, "组合搜索", st, workers, progress)
    res = rl_tune.search(tune, workers, st["episodes"], st["monkeys"], state=ev, base=st["base"], sweep=st["sweep"],
                         folds=st["folds"], seeds=st["seeds"])         # 都算过了：这里只照 rl_tune 的规矩挑、汇总
    cands = {"default": base, "first_best": res["first_best"], "best": res["best"]}
    picked = list({rl_tune._key(r): r for r in cands.values()}.values())
    print("查测试期有没有影响挑选：改掉一只股票测试期的价格，重算 " + str(len(picked)) + " 组", flush=True)
    check = progress.step(["check", [list(rl_tune._key(r)) for r in picked]], check_test_period, tune, ev, picked, st)
    tests = {}
    codes = st["tune"] + st["holdout"]
    for i, code in enumerate(codes):
        print(f"测试期检验：{code}（{i + 1}/{len(codes)}）", flush=True)
        tests.update(progress.step(["final", code, [list(rl_tune._key(r)) for r in cands.values()]], _final,
                                   {code: data[code]}, cands, workers, st))
    summary, versus = summaries(tests, st)
    for group in ("tune", "holdout"):
        for tag in TAGS:
            t = summary[group][tag]
            if t:
                print(f"测试期 {group:7s} {TAG_NAMES[tag]}：夏普 {t['sharpe']:+.2f}（买入持有 {t['bh_sharpe']:+.2f}），"
                      f"夏普跑赢买入持有 {t['beat_bh_sharpe']}/{t['stocks']}", flush=True)
    return clean({
        "round": st["round"], "end": st["end"], "base": st["base"], "tune_symbols": st["tune"],
        "holdout_symbols": st["holdout"],
        "settings": {"folds": st["folds"], "seeds": st["seeds"], "test_seeds": st["test_seeds"],
                     "train_ratio": rl_tune.TRAIN_RATIO, "episodes": st["episodes"], "monkeys": st["monkeys"],
                     "sweep": [[k, list(v)] for k, v in st["sweep"].items()], "top_levels": rl_tune.TOP_LEVELS},
        "levels": res["levels"], "table": res["table"], "best": res["best"], "first_best": res["first_best"],
        "default": rl_tune.summarize(ev, base), "vs_default": res["vs_default"],
        "first_vs_default": res["first_vs_default"], "tried": {"first": len(first), "second": len(second)},
        "test": tests, "test_summary": summary, "test_vs_default": versus, "check": check})


def clean(obj):
    """存成 JSON 前：元组换成列表、numpy 的数换成 Python 的、不是有限数的换成 None。"""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


# ---------------------------------------------------------------- 导回时在本机读 ----
# 结果是从 Colab 拿回来的：当不可信的数据读，只留认得的字段；挑选的每一步（单项冠军、组合搜索取的档、组合冠军）
# 都拿成绩表里的分数照 rl_tune 的规矩重算一遍，对不上就拒收；测试期的汇总在本机重算。

EVAL_KEYS = ("sharpe", "return_pct", "mdd_pct", "exposure_pct", "switches", "beat_pct")
ROW_KEYS = ("score", "median_sharpe", "beat_bh_pct", "excess_return_pct", "mdd_pct", "exposure_pct", "switches",
            "beat_random_pct")
TEST_KEYS = ("return_pct", "bh_return_pct", "sharpe", "bh_sharpe", "mdd_pct", "bh_mdd_pct", "exposure_pct", "trades",
             "fees_pct", "train_return_pct", "beat_random_pct")
TEST_NEEDED = TEST_KEYS[:9]
MAX_TABLE = 5000
MAX_SEEDS = 50


class Bad(ValueError):
    """导回的结果不合规矩（原因写给人看）。"""


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _reward(raw) -> dict:
    if not isinstance(raw, dict) or set(raw) != set(rl.KNOB_KEYS):
        raise Bad("结果里的奖惩旋钮和这份代码对不上")
    out = {k: _num(raw[k]) for k in rl.KNOB_KEYS}
    if any(v is None for v in out.values()):
        raise Bad("结果里有一组奖惩的旋钮不是数")
    return out


def _table_row(raw) -> dict:
    if not isinstance(raw, dict):
        raise Bad("成绩表的格式不对")
    row = {"reward": _reward(raw.get("reward")), **{k: _num(raw.get(k)) for k in ROW_KEYS},
           "beat_random_windows": _int(raw.get("beat_random_windows"))}
    if row["score"] is None:
        raise Bad("成绩表里有一行没有分数")
    return row


def _pair(raw):
    if not isinstance(raw, dict):
        return None
    return {**{k: _num(raw.get(k)) for k in ("diff", "low", "high")},
            "stocks_better": _int(raw.get("stocks_better")), "stocks": _int(raw.get("stocks"))}


def _eval_row(raw) -> dict:
    if not isinstance(raw, dict):
        raise Bad("查测试期的记录格式不对")
    return {k: _num(raw.get(k)) for k in EVAL_KEYS}


def _period(raw):
    if not isinstance(raw, dict):
        return None
    return {"start": str(raw.get("start") or "")[:10], "end": str(raw.get("end") or "")[:10], "bars": _int(raw.get("bars"))}


def _test_row(raw, top: bool = True) -> dict:
    if not isinstance(raw, dict):
        raise Bad("测试期的成绩格式不对")
    if "error" in raw:
        return {"error": str(raw["error"])[:300]}
    row = {k: _num(raw.get(k)) for k in TEST_KEYS}
    row.update(name=str(raw.get("name") or "")[:40], test_period=_period(raw.get("test_period")))
    if any(row[k] is None for k in TEST_NEEDED):
        raise Bad("测试期的成绩缺了数")
    if top:
        seeds = raw.get("seeds") if isinstance(raw.get("seeds"), dict) else {}
        row["seeds"] = {str(k)[:12]: _test_row(v, False) for k, v in list(seeds.items())[:MAX_SEEDS]}
        row["seeds_never_bought"] = _int(raw.get("seeds_never_bought")) or 0
        if not row["seeds"]:
            raise Bad("测试期的成绩里没有各个种子的明细")
    return row


def read_result(result, meta: dict) -> dict:
    """Colab 上 run_tune 的返回值 → 核对过、只留认得的字段的结果（测试期的汇总是本机重算的）。不对就抛 Bad。"""
    if not isinstance(result, dict) or not isinstance(meta, dict) or not isinstance(meta.get("params"), dict):
        raise Bad("结果或导出记录不全")
    try:
        st = _settings(meta["params"])
    except ResearchError as exc:
        raise Bad(f"导出时的设置现在用不了了（{exc}）") from None
    if (result.get("round"), result.get("end"), result.get("base")) != (st["round"], st["end"], st["base"]):
        raise Bad("结果是哪一次调参，和导出时的对不上")
    if result.get("tune_symbols") != st["tune"] or result.get("holdout_symbols") != st["holdout"]:
        raise Bad("结果里的股票名单和导出时的对不上")
    raw = result.get("table")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_TABLE:
        raise Bad("结果里没有成绩表")
    table = [_table_row(r) for r in raw]
    keys = [rl_tune._key(r["reward"]) for r in table]
    by_key = dict(zip(keys, table))
    if len(by_key) != len(keys):
        raise Bad("成绩表里有重复的奖惩")
    scores = [r["score"] for r in table]
    if scores != sorted(scores, reverse=True):
        raise Bad("成绩表没有按验证期的平均夏普从高到低排")

    # 照 rl_tune.search 的规矩重算挑选：单项搜索 → 每个旋钮最好的几档 → 组合搜索 → 第一名
    base = rl_tune.base_reward(st["base"])
    first = rl_tune.sweep_rewards(base, st["sweep"])
    if any(rl_tune._key(r) not in by_key for r in first):
        raise Bad("单项搜索的奖惩没有都在成绩表里")
    levels = {}
    for k, lv in st["sweep"].items():
        scored = sorted(((by_key[rl_tune._key({**base, k: float(v)})]["score"], float(v)) for v in lv), reverse=True)
        levels[k] = sorted(v for _, v in scored[:rl_tune.TOP_LEVELS])
    grid = rl_tune.grid_rewards(levels, base)
    if set(keys) != {rl_tune._key(r) for r in first + grid}:
        raise Bad("成绩表里的奖惩和搜索的规矩对不上（单项搜索加组合搜索）")
    got_levels = result.get("levels") if isinstance(result.get("levels"), dict) else {}
    if {k: [_num(v) for v in (got_levels.get(k) or [])] for k in levels} != levels or set(got_levels) != set(levels):
        raise Bad("组合搜索取的档和单项搜索的成绩对不上")
    first_best = max((by_key[rl_tune._key(r)] for r in first), key=lambda r: r["score"])["reward"]
    if rl_tune._key(_reward(result.get("first_best"))) != rl_tune._key(first_best):
        raise Bad("单项冠军不是单项搜索里分数最高的那组")
    best = table[0]["reward"]
    if rl_tune._key(_reward(result.get("best"))) != keys[0]:
        raise Bad("组合冠军不是成绩表的第一名")
    default = _table_row(result.get("default"))
    if default != by_key[rl_tune._key(base)]:
        raise Bad("基准方案的成绩和成绩表里的对不上")

    raw_tests = result.get("test") if isinstance(result.get("test"), dict) else {}
    tests = {}
    for code in st["tune"] + st["holdout"]:
        rows = raw_tests.get(code)
        if not isinstance(rows, dict) or any(tag not in rows for tag in TAGS):
            raise Bad(f"测试期的成绩缺了 {code[:20]}")
        tests[code] = {tag: _test_row(rows[tag]) for tag in TAGS}
    summary, versus = summaries(tests, st)
    return {"round": st["round"], "end": st["end"], "base": st["base"], "tune_symbols": st["tune"],
            "holdout_symbols": st["holdout"],
            "settings": {"folds": [list(f) for f in st["folds"]], "seeds": list(st["seeds"]),
                         "test_seeds": list(st["test_seeds"]), "train_ratio": rl_tune.TRAIN_RATIO,
                         "episodes": st["episodes"], "monkeys": st["monkeys"],
                         "sweep": [[k, list(v)] for k, v in st["sweep"].items()], "top_levels": rl_tune.TOP_LEVELS},
            "levels": levels, "table": table, "best": best, "first_best": first_best, "default": default,
            "vs_default": _pair(result.get("vs_default")), "first_vs_default": _pair(result.get("first_vs_default")),
            "tried": {"first": len(first), "second": len(grid), "total": len(table)},
            "test": tests, "test_summary": summary, "test_vs_default": versus,
            "check": read_check(result.get("check"), st, [base, first_best, best])}


def read_check(raw, st: dict, cands: list[dict]) -> dict:
    """查测试期的那一份：改价格前后每一行都一样才算过。行数不对、格式不对都算没过（照样记下，说明里写清）。"""
    picked = list({rl_tune._key(r): r for r in cands}.values())
    want = len(picked) * len(st["folds"])
    out = {"ok": False, "symbol": st["tune"][0], "from": "", "rewards": len(picked), "windows": len(st["folds"]),
           "rows": 0, "differ": None}
    if not isinstance(raw, dict) or raw.get("symbol") != st["tune"][0]:
        out["text"] = "结果里没有查测试期的记录"
        return out
    out["from"] = str(raw.get("from") or "")[:10]
    rows = raw.get("rows") if isinstance(raw.get("rows"), list) else []
    bh = raw.get("bh") if isinstance(raw.get("bh"), list) else []
    try:
        pairs = [(_eval_row(r.get("before")), _eval_row(r.get("after"))) for r in rows[:want + 1]
                 if isinstance(r, dict) and rl_tune._key(_reward(r.get("reward"))) in {rl_tune._key(p) for p in picked}]
        pairs += [(_eval_row(r.get("before")), _eval_row(r.get("after"))) for r in bh[:len(st["folds"]) + 1]
                  if isinstance(r, dict)]
    except Bad:
        out["text"] = "查测试期的记录格式不对"
        return out
    out["rows"] = len(pairs)
    out["differ"] = sum(a != b for a, b in pairs)
    if len(rows) != want or len(bh) != len(st["folds"]) or len(pairs) != want + len(st["folds"]):
        out["text"] = f"查测试期的记录不全（要 {want} 行，结果里是 {len(rows)} 行）"
    elif out["differ"]:
        out["text"] = f"把测试期的价格改掉以后，验证期的成绩有 {out['differ']} 处变了：挑选用到了测试期的数据"
    else:
        out["ok"] = True
        out["text"] = (f"把 {out['symbol']} {out['from']} 以后（测试期）的价格整段改掉、重算 {len(picked)} 组奖惩在 "
                       f"{len(st['folds'])} 段验证上的成绩，和原来的一模一样：挑选只用了训练期")
    return out
