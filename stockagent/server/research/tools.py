"""研究模块给助手的工具（方案 8.10 的副作用标签，`server/agent_api/catalog.py` 的 EFFECTS）。

- 只读的标 ["read"]：股票池、运行记录、成果库。
- 按公式、模型算的因子评估、模型评估、组合回测：不改用户的东西，标 ["read"]，另记 saves_result——和共用的回测、
  选股工具一样，顺手记一次运行（研究页的「运行记录」里看得到完整报告；同一个策略试过几组参数照样记进 tries）。
  只用留出期以前的数据（和页面上一样）。
- 跑 Python 代码写的因子、策略的（research_code）带 code：代码在运行环境的工作进程里以用户的身份跑，没有沙箱，
  所以和运行环境的「跑一段 Python」一样标 code、write、delete、external——每次都先问用户，批准卡片上给代码全文
  （参数里的 code）。运行环境没打开时返回原因，不替用户打开。

不给助手的：留出期验证（每看一次都记下来，该用户自己决定什么时候看）、下载数据、存进 / 删掉成果库、删运行记录、
设留出期、导出到 Colab——都是用户在页面上点的。

外部 AI（MCP）调只读的这几个时，算出来的运行照样记（模块工具拿不到是谁在调，记在 docs/tx-quant-notes.md 第 8 节）。
"""

from __future__ import annotations

from .allocation import METHODS
from .common import CONCLUSION, DISCLAIMER, ResearchError
from .model import KINDS as MODELS
from .model import MAX_FEATURES, WINDOWS
from .runs import KIND_NAMES, headline

TOOL_WAIT = 90.0            # 秒：算得久的先回"还在算"，做完照样记成一次运行
MAX_NOTES = 10
MAX_RUNS = 30

POOL = {"type": "string", "description": "股票池的 id（research_pools 列出的，要先在研究页的数据仓里下载好）"}
DAY = {"type": "string", "description": "YYYY-MM-DD，可以不给"}
EVAL = {
    "horizon": {"type": "integer", "minimum": 1, "maximum": 60, "description": "看之后几天的收益，默认 5"},
    "groups": {"type": "integer", "minimum": 2, "maximum": 20, "description": "按打分分几层，默认 5"},
    "execution": {"type": "string", "enum": ["next_open", "close"], "description": "次日开盘成交（默认）或当天收盘成交"},
    "cost_bps": {"type": "number", "minimum": 0, "maximum": 500, "description": "单边成本，基点，默认 5"},
    "start": DAY, "end": DAY,
}
PARAMS = {"type": "object", "description": "公式或代码里用到的参数（名字 → 数），可以不给"}
BACKTEST = {
    "hold": {"type": "integer", "minimum": 1, "maximum": 200, "description": "每次持有分数最高的几只，默认 20"},
    "keep": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "已经持有的掉到第几名以外才换掉，默认和 hold 一样"},
    "rebalance": {"type": "integer", "minimum": 1, "maximum": 250, "description": "多少个交易日调一次仓，默认 20"},
    "weighting": {"type": "string", "enum": list(METHODS), "description": "权重办法，默认等权（equal）"},
    "execution": {"type": "string", "enum": ["next_open", "close"], "description": "次日开盘成交（默认）或当天收盘成交"},
    "capital": {"type": "number", "minimum": 10000, "description": "初始资金，默认 100 万"},
    "slippage_bps": {"type": "number", "minimum": 0, "maximum": 200, "description": "滑点，基点，默认 5"},
    "start": DAY, "end": DAY,
}


def _brief(run_id: str, kind: str, title: str, result: dict) -> dict:
    """给模型看的精简版：关键的数、说明和数据的来历；逐日的序列、成交明细在研究页的完整报告里。"""
    out = {"run": run_id, "kind": KIND_NAMES.get(kind, kind), "title": title, "figures": headline(kind, result)}
    if kind in ("factor", "model", "holdout") and isinstance(result.get("summary"), dict):
        out["summary"] = result["summary"]
        for k in ("years", "decay", "checks"):
            if k in result:
                out[k] = result[k]
        if isinstance(result.get("model"), dict):
            out["model"] = {k: v for k, v in result["model"].items() if k != "refits"}
    if kind in ("backtest",) and isinstance(result.get("summary"), dict):
        out["summary"] = result["summary"]
        out["yearly"] = (result.get("periods") or {}).get("yearly")
        out["costs"] = {k: v for k, v in (result.get("costs") or {}).items() if k != "capacity"}
        out["trades"] = (result.get("trades") or {}).get("stats")
        out["crisis"] = result.get("crisis")
        out["tries"] = result.get("tries")
    if kind == "rl_tune" and isinstance(result.get("tune"), dict):
        t = result["tune"]
        out["test_summary"] = t.get("test_summary")
        out["best"], out["first_best"] = t.get("best"), t.get("first_best")
        out["tries"] = result.get("tries")
    for k in ("lookahead", "holdout", "data", "place"):
        if k in result:
            out[k] = result[k]
    out["notes"] = [str(n) for n in (result.get("notes") or [])][:MAX_NOTES]
    out["reminder"] = DISCLAIMER + CONCLUSION
    return out


def make_tools(research) -> list[dict]:
    def wait(start: dict) -> dict:
        job = research.jobs.get(start["job"]["id"])
        if not job.wait(TOOL_WAIT):
            return {"run": job.id, "state": job.state, "title": job.title,
                    "text": f"还在算（超过 {TOOL_WAIT:.0f} 秒）。做完会记在研究页的「运行记录」里，用 research_run 按这个编号再看。"}
        if job.state != "done":
            raise ResearchError(job.error or "没算完")
        return _brief(job.id, job.kind, job.title, job.result)

    def no_code(body: dict, where: str) -> None:
        if isinstance(body, dict) and body.get("code") not in (None, ""):
            raise ResearchError(f"{where}只收公式；Python 代码写的用 research_code（会先问用户）")

    def pools(args: dict) -> dict:
        out = []
        for p in research.warehouse.status():
            ho = research.holdouts.get(p["id"]) or {}
            out.append({k: p.get(k) for k in ("id", "name", "market", "kind", "stored", "first", "last", "needs_update")}
                       | {"holdout_from": ho.get("start")} | ({"history": p["history"]} if p.get("history") else {}))
        return {"pools": out, "note": "留出期以后的数据平时的评估、回测都不用；要看留出期，用户在研究页里点「留出期验证」。"
                                      "kind 是 history 的池按当时的成分股算（名单的来源、从哪天起、查到哪天在 history 里）："
                                      "stored 是历史上进过名单、存了日线的股票数，每天参加排名和选股的只有当天名单里的；"
                                      "别的池用的是今天的名单，回测过去有幸存者偏差。"}

    def factor(args: dict) -> dict:
        no_code(args, "research_factor ")
        body = {k: args[k] for k in ("pool", "formula", "params", *EVAL) if k in args}
        return wait(research.start_signal(body, "factor"))

    def model(args: dict) -> dict:
        body = {k: args[k] for k in ("pool", "features", "params", "model", "window", "train_days", "retrain_every", "l2",
                                     *EVAL) if k in args}
        if body.get("model") == "mlp":
            raise ResearchError("深度学习模板只在 Colab 上跑：用户在研究页里选「在哪儿跑：Colab」导出")
        return wait(research.start_signal(body, "model"))

    def backtest(args: dict) -> dict:
        sig = args.get("signal")
        no_code(sig, "research_backtest 的打分")
        if isinstance(sig, dict) and sig.get("model") == "mlp":
            raise ResearchError("深度学习模板只在 Colab 上跑：用户在研究页里选「在哪儿跑：Colab」导出")
        body = {k: args[k] for k in ("pool", "signal", *BACKTEST) if k in args}
        return wait(research.start_backtest(body))

    def code(args: dict) -> dict:
        what = args.get("what") or "factor"
        sig = {k: args[k] for k in ("code", "params") if k in args}
        if what == "factor":
            return wait(research.start_signal(dict(sig, pool=args.get("pool"),
                                                   **{k: args[k] for k in EVAL if k in args}), "factor"))
        if what == "backtest":
            body = {"pool": args.get("pool"), "signal": dict(sig, kind="factor"),
                    **{k: args[k] for k in BACKTEST if k in args}}
            return wait(research.start_backtest(body))
        raise ResearchError("what 只能是 factor（评估因子）或 backtest（组合回测）")

    def runs(args: dict) -> dict:
        kind = args.get("kind") or None
        limit = max(1, min(int(args.get("limit") or 10), MAX_RUNS))
        rows = research.runs.list(kind=kind, limit=limit)
        return {"runs": [{k: r[k] for k in ("id", "kind_name", "title", "created_at", "place_name", "summary")}
                         for r in rows]}

    def run(args: dict) -> dict:
        rid = str(args.get("run") or "")[:32]
        try:
            got = research.runs.get(rid)
        except ResearchError:
            got = None
        if got is None:
            job = research.jobs.get(rid)
            if job is not None and job.state in ("queued", "running"):
                return {"run": rid, "state": job.state, "title": job.title, "text": "还在算"}
            raise ResearchError("没有这次运行（research_runs 列出最近的）")
        return _brief(got["id"], got["kind"], got["title"], got["result"])

    def library(args: dict) -> dict:
        items = research.library.items(args.get("kind") or None)
        return {"items": [{"name": i["name"], "kind": i["kind_name"], "updated_at": i["updated_at"],
                           "check": (i.get("check") or {}).get("text"), "figures": (i.get("latest") or {}).get("figures"),
                           "note": i["note"]} for i in items[:50]],
                "note": "存进、更新、删掉成果库里的项由用户在研究页里点。"}

    reminder = "只评估历史数据，不是推荐；策略是纪律，不是预测。"
    return [
        {"name": "research_pools", "title": "研究的股票池", "effects": ["read"],
         "description": "列出研究模块数据仓里下载好的股票池：id、名字、市场、几只、数据从哪天到哪天、留出期从哪天起。",
         "input_schema": {"type": "object", "properties": {}}, "handler": pools},
        {"name": "research_factor", "title": "评估因子", "effects": ["read"], "saves_result": True,
         "description": (
             "按公式算一个因子在股票池上的表现：IC（打分和之后收益的相关）及 t 值、分层收益（扣成本）、换手、衰减、逐年的数。"
             "公式里每天的值只用到那天及以前的数据；只用留出期以前的数据。算完记成一次运行（研究页的「运行记录」里有完整报告），"
             "返回关键的数和说明。例：-pct_change(close, 20) 表示过去 20 天跌得多的打分高。" + reminder),
         "input_schema": {"type": "object", "properties": {
             "pool": POOL, "formula": {"type": "string", "description": "因子公式"}, "params": PARAMS, **EVAL},
             "required": ["pool", "formula"]},
         "handler": factor},
        {"name": "research_model", "title": "评估模型", "effects": ["read"], "saves_result": True,
         "description": (
             "滚动训练一个线性模型（ridge 岭回归 / logistic 逻辑回归），把几个因子公式合成一个打分，再像因子一样评估；"
             "每次只用当时以前的数据训练，打分全是样本外的。深度学习模板只在 Colab 上跑，这里不收。" + reminder),
         "input_schema": {"type": "object", "properties": {
             "pool": POOL,
             "features": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_FEATURES,
                          "description": "特征：几个因子公式"},
             "model": {"type": "string", "enum": list(MODELS), "description": "默认 ridge"},
             "window": {"type": "string", "enum": list(WINDOWS), "description": "训练窗口：滚动（默认）或累积"},
             "train_days": {"type": "integer", "minimum": 60, "maximum": 3000, "description": "训练用的天数，默认 500"},
             "retrain_every": {"type": "integer", "minimum": 1, "maximum": 250, "description": "多少天重新训练一次，默认 20"},
             "params": PARAMS, **EVAL},
             "required": ["pool", "features"]},
         "handler": model},
        {"name": "research_backtest", "title": "组合回测", "effects": ["read"], "saves_result": True,
         "description": (
             "组合回测：按打分（因子公式或模型）每隔几天挑分数最高的几只，照 A 股 / 港股 / 美股的真实规矩撮合（整手、T+1、"
             "涨跌停、费用），和买入持有、等权比；返回收益、夏普、最大回撤、逐年、成本、危机时段和说明。只用留出期以前的数据。"
             "同一个策略试过几组参数会记下来（tries）：试得越多，最好的那组越可能只是运气。" + reminder),
         "input_schema": {"type": "object", "properties": {
             "pool": POOL,
             "signal": {"type": "object", "description": (
                 "打分：{\"kind\": \"factor\", \"formula\": \"…\", \"params\": {…}} 或 "
                 "{\"kind\": \"model\", \"features\": [\"…\"], \"model\": \"ridge\", \"train_days\": 500, …}")},
             **BACKTEST},
             "required": ["pool", "signal"]},
         "handler": backtest},
        {"name": "research_code", "title": "跑 Python 写的因子或策略", "effects": ["code", "write", "delete", "external"],
         "description": (
             "跑 Python 代码写的因子或策略：代码里定义 score(bars, params) 返回日期 × 股票的打分表（越大越想持有）；"
             "做组合回测时也可以定义 weights(bars, params) 直接给目标仓位。bars 只有留出期以前的数据。"
             "what=factor 评估因子，what=backtest 按它做组合回测；都会查偷看未来（截短数据重算，值要一样），结果里写明过没过。"
             "代码在运行环境的工作进程里以用户的身份和权限运行，没有沙箱，所以每次都会先问用户、给用户看代码全文。"
             "用户没有打开运行环境时返回原因，不要替用户打开。" + reminder),
         "input_schema": {"type": "object", "properties": {
             "what": {"type": "string", "enum": ["factor", "backtest"], "description": "默认 factor"},
             "pool": POOL, "code": {"type": "string", "description": "Python 源代码"}, "params": PARAMS,
             **{k: v for k, v in EVAL.items() if k in ("horizon", "groups", "cost_bps")}, **BACKTEST},
             "required": ["pool", "code"]},
         "handler": code},
        {"name": "research_runs", "title": "研究的运行记录", "effects": ["read"],
         "description": "列出最近的研究运行（因子、模型、回测、扫描、检查、留出期验证、Colab 上跑回来的）：编号、种类、名字、时间、在哪儿跑的、关键的数。",
         "input_schema": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": list(KIND_NAMES), "description": "只看这一种"},
             "limit": {"type": "integer", "minimum": 1, "maximum": MAX_RUNS, "description": "最多几条，默认 10"}}},
         "handler": runs},
        {"name": "research_run", "title": "读一次研究运行", "effects": ["read"],
         "description": "按编号读一次研究运行的关键的数和说明（逐日的序列、成交明细在研究页的完整报告里）。",
         "input_schema": {"type": "object", "properties": {"run": {"type": "string", "description": "运行编号"}},
                          "required": ["run"]},
         "handler": run},
        {"name": "research_library", "title": "研究的成果库", "effects": ["read"],
         "description": "列出成果库里存下的因子、模型、策略和结果：名字、种类、偷看未来的检查过没过、最近的关键数、备注。",
         "input_schema": {"type": "object", "properties": {
             "kind": {"type": "string", "enum": ["factor", "model", "strategy", "result"], "description": "只看这一种"}}},
         "handler": library},
    ]
