"""笔记本里的入口：`import stockagent.server.research.qapi as q`（运行环境的内核启动时自动 import 成 `q`）。

照 Talyx 的 `talyx_quant`（`modules/quant/README.md` 的 Notebooks 一节），按这个项目有的东西做：

    q.pools()                                   存下的股票池
    q.data(pool=…) / q.data(symbols=[…])        K 线：.close、.open……是日期 × 股票的表（复权价），.annualization 一年几根
    q.factor("公式", pool=…, horizon=5)         因子评估（IC、分层……），记成一次运行
    q.evaluate({规格})                           因子或模型评估（规格和研究页一样）
    q.backtest({规格})                           组合回测，记成这个策略的一次运行（标"笔记本"），不改研究页里的东西
    q.backtest(pool=…, formula="…", hold=20)    同上，简写
    q.backtest(pool=…, score=表, name="…")      用自己算的打分表回测
    q.validate({规格}, purpose="为了什么")       在留出期验证（每看一次都登记）
    q.run(编号)、q.runs()                        读运行记录（研究页、笔记本、Colab 跑的都在）
    q.library.list() / .read(名字) / .save(名字, run=编号)   成果库

规矩：
- import 时不联网、不做重活、不读 `config.get_settings()`（那会读项目的 .env）；数据目录读环境变量 `STOCKAGENT_DATA_DIR`
  （运行环境的工作进程里设好了）。第一次用到时才打开研究模块的库，和服务共用同一个库和数据仓。
- 只读数据仓里已经存下的行情，不去下载（下载在研究页的数据仓里点）。
- **留出期以后的数据不给**：`q.data`、`q.backtest` 这些都只用留出期以前的；要看留出期只有 `q.validate`，每看一次都登记。
  （笔记本里的代码什么都能做，自己去读数据文件当然拦不住；这是帮人守规矩，不是防人。）
- 自己给的打分表（`score=`）没法查偷看未来（不知道它是怎么算的），结果只能当参考，也不能存成成果库里的策略。
- 只做研究：没有下单的能力；结果只说"按规则 / 历史回测"。策略是纪律，不是预测。
"""

from __future__ import annotations

import os
import threading
import uuid
from pathlib import Path

__all__ = ["pools", "data", "factor", "evaluate", "backtest", "validate", "run", "runs", "library", "Bars", "RunView"]

_research = None
_lock = threading.Lock()


def data_dir() -> Path:
    d = os.environ.get("STOCKAGENT_DATA_DIR", "").strip()
    if not d:
        raise RuntimeError("没有设环境变量 STOCKAGENT_DATA_DIR：q 不知道数据在哪（在 QPan金融终端的笔记本里会自动设好）")
    return Path(d)


def _r():
    """研究模块的服务（第一次用到时才建）。"""
    global _research
    with _lock:
        if _research is None:
            from . import pycode
            from .service import Research
            # 规格里的 Python 代码在内核这个进程里跑：内核本来就是跑你代码的地方，不再另起工作进程
            _research = Research(data_dir(), runtime=pycode.LocalRuntime)
        return _research


def _reset() -> None:
    """关掉并忘掉现在的服务（测试换数据目录时用）。"""
    global _research
    with _lock:
        if _research is not None:
            _research.close()
        _research = None


# ---------------------------------------------------------------- 数据 ----

class Bars:
    """`q.data(...)` 的结果。.open .high .low .close 是复权价（相当于分红再投资），.volume 成交量（股），
    .factor 复权因子，.raw_close 当时的真实股价，都是日期 × 股票的表，没有行情的格子是 NaN；
    .names、.lots（每手股数）、.market、.pool、.annualization（一年几根）、.notes；.long() 是长表。
    .member：按当时的成分股的池才有（别的池是 None），日期 × 股票的真假表——那天在不在名单里。
    这种池里放的是历史上进过名单的全部股票，自己做排名、选股时先用它筛，例如 `bars.close.where(bars.member)`。"""

    def __init__(self, panel, notes: list[str]) -> None:
        import pandas as pd

        from .factor import periods_per_year
        idx = pd.DatetimeIndex(panel.dates, name="date")
        cols = pd.Index(list(panel.symbols), name="symbol")
        self.panel = panel
        for k in ("open", "high", "low", "close", "volume", "factor"):
            setattr(self, k, pd.DataFrame(getattr(panel, k), index=idx, columns=cols))
        self.raw_close = pd.DataFrame(panel.raw_close, index=idx, columns=cols)
        member = getattr(panel, "member", None)
        self.member = None if member is None else pd.DataFrame(member, index=idx, columns=cols).astype(bool)
        self.names = dict(zip(panel.symbols, panel.names))
        self.lots = {s: int(n) for s, n in zip(panel.symbols, panel.lots)}
        self.market, self.pool = panel.market, panel.pool
        self.annualization = periods_per_year(panel.market)
        self.notes = list(notes) + list(panel.notes)

    @property
    def symbols(self) -> list[str]:
        return list(self.panel.symbols)

    def long(self):
        """长表：date, symbol, open, high, low, close, volume（没有行情的那天不出现）。"""
        import numpy as np
        import pandas as pd
        p = self.panel
        ii, jj = np.nonzero(np.isfinite(p.close))
        frame = {"date": pd.DatetimeIndex(p.dates[ii]), "symbol": np.asarray(p.symbols, dtype=object)[jj]}
        for k in ("open", "high", "low", "close", "volume"):
            frame[k] = getattr(p, k)[ii, jj]
        return pd.DataFrame(frame)

    def __repr__(self) -> str:
        p = self.panel
        size = f"{len(p.symbols)} 只"
        if self.member is not None:
            per_day = self.member.sum(axis=1)
            size = f"进过名单的 {len(p.symbols)} 只（每天名单里约 {int(per_day[per_day > 0].median()) if (per_day > 0).any() else 0} 只，见 .member）"
        head = (f"{p.pool}：{size}，{str(p.dates[0])[:10]} ~ {str(p.dates[-1])[:10]}，{len(p.dates)} 个交易日"
                f"（复权价；一年按 {self.annualization} 根算）")
        return "\n".join([head] + [f"· {n}" for n in self.notes])


def pools():
    """存下的股票池：id、名字、市场、几只、下载的起始日期、留出期起点。"""
    import pandas as pd
    r = _r()
    rows = []
    for p in r.warehouse.pools():
        ho = r.holdouts.start(p["id"])
        rows.append({"id": p["id"], "name": p.get("name"), "market": p.get("market"), "members": len(p.get("members") or []),
                     "start": p.get("start"), "holdout": ho.isoformat() if ho else None})
    return pd.DataFrame(rows, columns=["id", "name", "market", "members", "start", "holdout"])


def _pick(panel, wanted: list[str]):
    """面板里挑几只。"""
    from dataclasses import replace

    from .common import ResearchError
    from .warehouse import parse_custom
    codes, _ = parse_custom(list(wanted))
    missing = [c for c in codes if c not in panel.symbols]
    if missing:
        raise ResearchError("这个股票池里没有：" + "、".join(missing))
    idx = [panel.symbols.index(c) for c in codes]
    cut = {k: getattr(panel, k)[:, idx] for k in ("open", "high", "low", "close", "volume", "factor",
                                                  "up_open", "dn_open", "up_close", "dn_close")}
    if panel.member is not None:
        cut["member"] = panel.member[:, idx]
    return replace(panel, symbols=codes, names=[panel.names[j] for j in idx], lots=panel.lots[idx], **cut)


def _symbols_panel(wanted: list[str], end=None):
    """几只股票（日线要已经存在数据仓里）拼成一个面板。它们在哪个股票池里设了留出期，就截在最早的那个起点以前。"""
    from .common import ResearchError, digest, parse_day
    from .holdout import cut_before
    from .warehouse import parse_custom
    r = _r()
    codes, market = parse_custom(list(wanted))
    every = r.warehouse.pools()
    names: dict[str, str] = {}
    for p in every:
        names.update({s: n for s, n in (p.get("names") or {}).items() if s in codes})
    pool = {"id": "symbols-" + digest(sorted(codes), 8), "market": market, "members": codes, "names": names}
    panel = r.warehouse._build_panel(pool, r.warehouse.data_version(pool))
    notes, stop = [], None
    held = sorted((ho, p["id"]) for p in every if set(codes) & set(p.get("members") or [])
                  for ho in [r.holdouts.start(p["id"])] if ho is not None)
    if held:
        first, pid = held[0]
        stop = cut_before(first)
        notes.append(f"这些股票在股票池 {pid} 里设了留出期（{first.isoformat()} 起），只给它以前的数据")
    if end is not None:
        e = parse_day(end, "结束日期")
        stop = e if stop is None or e < stop else stop
    if stop is not None:
        panel = panel.until(stop)
    if len(panel.dates) < 2:
        raise ResearchError("这些股票在这个日期以前没有数据")
    return panel, notes


def data(pool: str | None = None, symbols: list[str] | None = None, start=None, end=None) -> Bars:
    """K 线（只读数据仓里存下的；留出期以后的不给）。pool= 一个存下的股票池（含指数成分），symbols= 几只股票，
    两个都给就是池里的这几只。start、end 写成 "2020-01-31"。"""
    from .common import ResearchError
    r = _r()
    if pool:
        panel, notes = r.sample(pool, str(end) if end is not None else None)
        if symbols:
            panel = _pick(panel, symbols)
    elif symbols:
        panel, notes = _symbols_panel(symbols, end)
    else:
        have = [p["id"] for p in r.warehouse.pools()]
        raise ResearchError("要给 pool=（股票池）或 symbols=[代码…]。存下的股票池："
                            + ("、".join(have) if have else "还没有，先在研究页的数据仓里下载"))
    if start is not None:
        i0 = panel.first_on_or_after(start)
        if i0 >= len(panel.dates):
            raise ResearchError(f"{start} 以后没有数据")
        panel = panel.slice(i0, len(panel.dates) - 1)
    return Bars(panel, notes)


# ---------------------------------------------------------------- 运行 ----

class RunView:
    """一次运行：.id .kind .place .result（完整结果）.spec .notes .program（是哪个程序算的，一句话）；
    回测有 .summary .equity .trades .orders，因子 / 模型有 .summary .ic .groups。显示出来是一行关键数。"""

    def __init__(self, run_id: str, kind: str, result: dict, place: str = "notebook", program: str = "") -> None:
        self.id, self.kind, self.result, self.place, self.program = run_id, kind, result, place, program

    @property
    def spec(self) -> dict:
        return self.result.get("spec") or {}

    @property
    def notes(self) -> list[str]:
        return list(self.result.get("notes") or [])

    @property
    def summary(self):
        import pandas as pd
        s = self.result.get("summary") or {}
        if "strategy" in s:
            names = self.result.get("names") or {}
            return pd.DataFrame({names.get(k, k): v for k, v in s.items() if isinstance(v, dict)}).T
        if s:
            return pd.DataFrame([{k: v for k, v in s.items() if not isinstance(v, (dict, list))}])
        from .runs import headline
        return pd.DataFrame([{k: v for k, v in headline(self.kind, self.result).items() if not isinstance(v, (dict, list))}])

    @property
    def equity(self):
        import pandas as pd
        eq = self.result.get("equity")
        if not isinstance(eq, dict) or "dates" not in eq:
            raise AttributeError("这次运行没有净值")
        cols = {k: eq[k] for k in ("strategy", "buy_hold", "equal_weight") if k in eq}
        return pd.DataFrame(cols, index=pd.DatetimeIndex(eq["dates"], name="date"))

    def _table(self, part: str):
        import pandas as pd
        full = (self.result.get("_full") or {}).get(part)
        cols = full if full is not None else (self.result.get(part) or {}).get("rows")
        if cols is None:
            raise AttributeError(f"这次运行没有 {part}")
        return pd.DataFrame(cols)

    @property
    def trades(self):
        return self._table("trades")

    @property
    def orders(self):
        return self._table("orders")

    @property
    def ic(self):
        import pandas as pd
        ic = self.result.get("ic")
        if not ic:
            raise AttributeError("这次运行没有 IC")
        return pd.DataFrame({"ic": ic["values"], "cumulative": ic["cumulative"]}, index=pd.DatetimeIndex(ic["dates"], name="date"))

    @property
    def groups(self):
        import pandas as pd
        g = self.result.get("groups")
        if not g:
            raise AttributeError("这次运行没有分层收益")
        cols = {f"group_{k + 1}": v for k, v in enumerate(g["equity"])}
        cols["long_short"] = g["long_short"]
        return pd.DataFrame(cols, index=pd.DatetimeIndex(g["dates"], name="date"))

    def line(self) -> str:
        from .runs import KIND_NAMES, WHERE, headline
        h = headline(self.kind, self.result)

        def pct(v):
            return "—" if v is None else f"{v:.1%}"
        bits = []
        if "sharpe" in h:
            bits.append(f"夏普 {h['sharpe']}，总收益 {pct(h.get('total_return'))}，最大回撤 {pct(h.get('max_drawdown'))}，"
                        f"同期买入持有 {pct(h.get('buy_hold_return'))}")
        elif "ic_mean" in h:
            bits.append(f"平均 IC {h['ic_mean']}，t = {h.get('t')}，多空净收益（年化）{pct(h.get('long_short_net_annual'))}")
        elif h:
            bits.append("，".join(f"{k} {v}" for k, v in h.items()))
        if self.result.get("tries"):
            bits.append(f"这个策略一共试过 {self.result['tries']} 组参数")
        look = self.result.get("look") or {}
        hold = self.result.get("holdout") or {}
        if look:
            bits.append(f"样本外：这是这个股票池第 {look.get('number')} 次看留出期"
                        + ("" if look.get("recorded") else "（同样的已经看过，没另记）"))
        elif hold.get("set"):
            bits.append(f"样本内：留出期 {hold['start']} 起没用到（这个池看过留出期 {hold.get('pool_looks', 0)} 次）")
        elif hold:
            bits.append("样本内：这个股票池没设留出期")
        return f"运行 {self.id}（{KIND_NAMES.get(self.kind, self.kind)}，{WHERE.get(self.place, self.place)}）：" + "；".join(bits)

    def __repr__(self) -> str:
        return (self.line() + (f"\n程序：{self.program}" if self.program else "")
                + "\n（历史回测，策略是纪律，不是预测；口径和局限在 .notes）")


def _view(got: dict) -> RunView:
    return RunView(got["id"], got["kind"], got["result"], got["place"], got.get("program_text") or "")


def _record(kind: str, title: str, out: dict) -> RunView:
    r = _r()
    run_id = uuid.uuid4().hex[:12]
    r.runs.save(run_id, kind, title, dict(out, place="notebook"), place="notebook", pinned=r._pinned())
    return _view(r.runs.get(run_id))


def evaluate(spec: dict) -> RunView:
    """因子或模型评估（规格和研究页一样：pool，formula、code 或 features，horizon、groups……），记成一次运行。"""
    from . import specs
    s = specs.signal_spec(dict(spec))
    out = _r().run_signal(None, s)
    return _record(s["kind"], f"笔记本：{specs.signal_text(s)[:40]}", out)


def factor(formula: str | None = None, pool: str | None = None, params: dict | None = None, *, code: str | None = None,
           **settings) -> RunView:
    """因子评估的简写：q.factor("-pct_change(close, 20)", pool="hs300", horizon=5)；
    Python 代码写的：q.factor(code=源码, pool="hs300", params={"n": 20})（代码里定义 score(bars, params)）。"""
    body = dict(settings, kind="factor", pool=pool, params=params or {})
    body.update({"code": code} if code is not None else {"formula": formula})
    return evaluate(body)


TABLE_SOURCE = "notebook-table"        # 打分来自笔记本里给的表：成果库认这个标记，不让它存成策略


def _table_score(panel, score):
    """自己给的打分表（日期 × 股票）对齐到面板：面板以外的日期、股票不要；对不上的格子、无穷大是 NaN。"""
    import pandas as pd

    from . import pycode
    from .common import ResearchError
    if not isinstance(score, pd.DataFrame):
        raise ResearchError("score= 要是日期 × 股票的表（pandas DataFrame）")
    return pycode.align_frame(panel, score, "打分表")


def backtest(spec: dict | None = None, *, pool: str | None = None, formula: str | None = None, params: dict | None = None,
             score=None, name: str | None = None, code: str | None = None, **settings) -> RunView:
    """组合回测，记成这个策略的一次运行（标"笔记本"）。四种写法：
        q.backtest({规格})                       规格和研究页一样
        q.backtest(pool="hs300", formula="-pct_change(close, {n})", params={"n": 20}, hold=20, rebalance=20)
        q.backtest(pool="hs300", code=源码, params={"n": 20}, hold=20)    代码里定义 score() 或 weights()，会查偷看未来
        q.backtest(pool="hs300", score=表, name="我的打分", hold=20)
    表是自己算的打分（日期 × 股票，越大越想持有；某一天的值只能用那天及以前的数据——这一条没法替你查）。
    同一个 name 算同一个策略（"试过几组参数"按它数）；不给 name 就按表的内容区分。"""
    import hashlib

    import numpy as np

    from . import specs
    from . import strategy as strategy_mod
    from .common import ResearchError
    from .runs import fingerprint
    from .service import add_note, tries_note
    r = _r()
    if spec is None and not pool:
        raise ResearchError("要给 pool=（股票池）")
    if spec is None and (formula is not None or code is not None):
        sig = {"kind": "factor", "params": params or {}}
        sig.update({"code": code} if code is not None else {"formula": formula})
        spec = dict(settings, pool=pool, signal=sig)
    if spec is not None:
        s = specs.backtest_spec(dict(spec))
        out = r.run_backtest(None, s)
        how = "weights() 给仓位" if s["signal"].get("entry") == "weights" else f"持有 {s['hold']} 只"
        return _record("backtest", f"笔记本：{specs.signal_text(s['signal'])[:40]}，{how}", out)
    if score is None:
        raise ResearchError("要给 formula=（公式）、code=（Python 代码）或 score=（自己算的打分表）")
    s = specs.backtest_spec(dict(settings, pool=pool, signal={"kind": "factor", "formula": "close"}))
    panel, notes = r.sample(pool, s["end"])
    table = _table_score(panel, score)
    h = hashlib.sha256(np.nan_to_num(table, nan=-1.7e308).tobytes()).hexdigest()[:12]
    label = (name or "").strip()[:40]
    s["signal"] = {"kind": "factor", "formula": f"笔记本里给的打分表「{label}」" if label else f"笔记本里给的打分表 {h}",
                   "params": {}, "source": TABLE_SOURCE, "table_digest": h}
    out = strategy_mod.run(panel, table, 0, s)
    out["notes"] = notes + ["打分是笔记本里给的表：不知道它是怎么算的，没法查偷看未来（某一天的值是不是只用了那天及以前的数据），"
                            "结果只能当参考；要存进成果库，写成公式或 Python 代码。"] + out["notes"]
    skey = specs.strategy_key(s)
    r.tries.record(skey, specs.try_key(s), out["summary"]["strategy"]["sharpe"])
    out["tries"] = r.tries.count(skey)
    if out["tries"] > 1:
        add_note(out["notes"], tries_note(out["tries"]))
    out["holdout"] = r.holdouts.counts(pool, specs.spec_key(s))
    out["spec"] = s
    out["data"] = fingerprint(panel)
    return _record("backtest", f"笔记本：{s['signal']['formula'][:40]}，持有 {s['hold']} 只", out)


def validate(spec: dict, purpose: str, kind: str = "backtest") -> RunView:
    """在留出期验证（kind 是 backtest / factor / model；要写为了什么，每看一次都登记；同样的东西、同样的数据再看不另记）。"""
    r = _r()
    v = r.validate_spec({"kind": kind, "spec": spec, "purpose": purpose})
    out = r.run_validate(None, v)
    return _record("holdout", f"笔记本：在留出期验证——{v['purpose'][:30]}", out)


def run(run_id: str) -> RunView:
    """读一次运行（研究页、笔记本、Colab 跑的都行）。编号在研究页的运行列表里，或者 q.runs()。"""
    from .common import ResearchError
    got = _r().runs.get(str(run_id).strip())
    if got is None:
        raise ResearchError(f"没有运行 {run_id}（最多留最近 300 次，成果库引用着的一直留着）")
    return _view(got)


def runs(kind: str | None = None, limit: int = 20):
    """最近的运行：编号、类型、标题、时间、在哪儿跑的、关键数。"""
    import pandas as pd
    rows = [{"id": x["id"], "kind": x["kind_name"], "title": x["title"], "created_at": x["created_at"], "place": x["place_name"],
             **{k: v for k, v in (x["summary"] or {}).items() if not isinstance(v, (dict, list))}}
            for x in _r().runs.list(kind, limit=limit)]
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 成果库 ----

class _Library:
    def list(self):
        """成果库里的各项：名字、类型、更新时间、偷看未来的检查过没过、是否自动更新、关键数。"""
        import pandas as pd
        rows = []
        for it in _r().library.items():
            figs = (it["latest"] or {}).get("figures") or {}
            rows.append({"name": it["name"], "kind": it["kind_name"], "updated_at": it["updated_at"],
                         "check": (it["check"] or {}).get("ok"), "auto_update": it["auto_update"],
                         **{k: v for k, v in figs.items() if not isinstance(v, (dict, list))}})
        return pd.DataFrame(rows)

    def read(self, name: str, start=None, end=None, symbols: list[str] | None = None, value: str | None = None):
        """读一项存下的值，返回日期 × 股票的表：因子、模型是打分；策略默认是每个调仓日的目标权重（value="score" 读打分）。
        「结果」类返回那次运行的关键数（完整的用 q.run(表.attrs["run"])）。表的 attrs 里有名字、类型、检查结果、数据指纹。"""
        import pandas as pd

        from .common import ResearchError
        r = _r()
        item = r.library.find(name)
        latest = item["latest"] or {}
        info = {"name": item["name"], "kind": item["kind"], "updated_at": item["updated_at"], "check": item["check"],
                "data": latest.get("data"), "run": latest.get("run")}
        if item["kind"] == "result":
            got = r.runs.get(info["run"]) if info["run"] else None
            if got is None:
                raise ResearchError("钉住的那次运行不在了")
            frame = RunView(got["id"], got["kind"], got["result"], got["place"]).summary
            frame.attrs.update(info)
            return frame
        v = r.library.values(item["id"])
        key = value or ("weights" if item["kind"] == "strategy" else "score")
        if key not in v:
            raise ResearchError("这一项存的值只有：" + "、".join(k for k in ("score", "weights") if k in v))
        frame = pd.DataFrame(v[key], index=pd.DatetimeIndex(v["dates"], name="date"), columns=pd.Index(v["symbols"], name="symbol"))
        if key == "weights":
            frame = frame.dropna(how="all")
        if start is not None:
            frame = frame[frame.index >= pd.Timestamp(str(start))]
        if end is not None:
            frame = frame[frame.index <= pd.Timestamp(str(end))]
        if symbols:
            missing = [s for s in symbols if s not in frame.columns]
            if missing:
                raise ResearchError("这一项里没有：" + "、".join(missing))
            frame = frame[list(symbols)]
        frame.attrs.update(info)
        return frame

    def save(self, name: str, run: str | None = None, spec: dict | None = None, kind: str | None = None, note: str = "") -> dict:
        """存进成果库（照样先查偷看未来，没过就不存并说明原因）：q.library.save("名字", run="运行编号")，
        或者 q.library.save("名字", spec={规格}, kind="factor" / "model" / "strategy")。"""
        lib = _r().library
        req = lib.save_request({"name": name, "run": run, "spec": spec, "kind": kind, "note": note})
        return lib.run_save(None, req)

    def __repr__(self) -> str:
        return "成果库：q.library.list()、q.library.read(名字)、q.library.save(名字, run=编号)"


library = _Library()


# ---------------------------------------------------------------- 在笔记本中打开 ----

def _cell(kind: str, cell_id: str, source: str) -> dict:
    cell = {"cell_type": kind, "id": cell_id, "metadata": {}, "source": source}
    if kind == "code":
        cell.update(execution_count=None, outputs=[])
    return cell


def _notebook(name: str, cells: list[dict], meta: dict) -> dict:
    return {"nbformat": 4, "nbformat_minor": 5, "cells": cells,
            "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
                         "language_info": {"name": "python"}, "kanpan": dict(meta, name=name[:80])}}


FOOT = ("`q` 是研究模块的入口（`q.data`、`q.backtest`、`q.run`、`q.library.read`……）。要画图先在运行环境里装 matplotlib，"
        "再用 `r.equity.plot()` 这样的写法。只做研究，不下单；策略是纪律，不是预测。")


def notebook_for_run(run: dict) -> dict:
    """「在笔记本中打开」一次运行：标准的 .ipynb（nbformat 4.5），开头写明是哪次运行、数据从哪天到哪天，第一格读好这次运行。"""
    rid = run["id"]
    data = run.get("data") or {}
    head = (f"# {run.get('title') or rid}\n\n"
            f"运行 `{rid}`（{run.get('kind_name', run.get('kind'))}，{run.get('place_name', run.get('place'))}，"
            f"{str(run.get('created_at', ''))[:16]}）。数据：股票池 `{data.get('pool', run.get('pool', ''))}`，"
            f"{data.get('first', '?')} ~ {data.get('last', '?')}，指纹 `{data.get('digest', '?')}`。\n\n" + FOOT)
    cells = [_cell("markdown", "intro", head), _cell("code", "load-run", f'r = q.run("{rid}")\nr')]
    more: list[str] = []
    if run.get("kind") in ("backtest", "holdout"):
        more = ["r.summary", "r.equity.tail()", "r.trades.tail(20)"]
    elif run.get("kind") in ("factor", "model"):
        more = ["r.summary", "r.ic.tail()", "r.groups.tail()"]
    else:
        more = ["r.summary", "r.notes"]
    if run.get("code"):
        more.append(f"# 这次用的公式 / 代码\nprint({run['code']!r})")
    cells += [_cell("code", f"look-{k + 1}", src) for k, src in enumerate(more)]
    return _notebook(f"运行 {rid}：{run.get('title') or ''}", cells, {"run": rid})


def notebook_for_item(item: dict) -> dict:
    """「在笔记本中打开」成果库的一项：读出存下的值。"""
    name = item["name"]
    check = item.get("check") or {}
    head = (f"# 成果库：{name}\n\n{item.get('kind_name', item.get('kind'))}，更新于 {str(item.get('updated_at', ''))[:16]}。"
            f"偷看未来的检查：{'过了' if check.get('ok') else check.get('text') or '—'}\n\n" + FOOT)
    cells = [_cell("markdown", "intro", head), _cell("code", "read", f"v = q.library.read({name!r})\nv.tail()")]
    if item.get("kind") != "result":
        cells.append(_cell("code", "attrs", "v.attrs"))
    return _notebook(f"成果库：{name}", cells, {"library": item.get("id")})
