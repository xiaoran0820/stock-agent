// 研究 ·「策略回测」：一个打分（因子公式、Python 代码，或者几个因子合成的模型）→ 每隔几天挑打分最高的几只、按某种办法分权重
// → 按真实规矩撮合（整手、涨跌停、停牌、佣金税费和滑点），和两个基准（买入持有、等权，都不算成本）比。
// 报告 11 部分照后端（server/research/report.py）：概要、净值和回撤、分期收益、滚动指标、仓位、交易、委托、各只股票、
// 成本和容量、危机时段、设置。Python 代码也能直接给目标仓位（weights）。用模型打分的能导出到 Colab 训练（方案 8.9）。
// 后端：POST backtest/run（任务）、POST colab/export（what = backtest）。报告（backtestReport）运行记录、留出期也用。

import { emptyState, fill, h, icon, isNum, openMenu, segmented, swap, toc } from "../ui.js";
import { qa } from "./api.js";
import { bars, Charts, lineChart } from "./charts.js";
import { exportCard } from "./colabui.js";
import { attachRunning, compact, dateInput, errorView, field, fx, int, kv, lastRun, metrics, money, noPools, notes, numInput,
  openInNotebook, panel, pct, readNum, recall, remember, ret, rowsOf, saveToLibrary, selectInput, spct, table, TaskBox } from "./common.js";
import { EXECUTIONS, formatParams, ModelEditor, SignalEditor } from "./forms.js";
import { countText, dataLine, holdoutLine, KIND_NAMES, lookaheadBox, saveCsv } from "./results.js";

const SOURCES = [["factor", "因子"], ["model", "模型"]];
const BLOCKED = { limit_up: "涨停买不进", limit_down: "跌停卖不出", suspended: "停牌", unaffordable: "钱不够买一手" };
const SIDES = { buy: "买", sell: "卖" };
const CSV_PARTS = [["equity", "每天的净值"], ["monthly", "每月收益"], ["trades", "交易明细"], ["orders", "委托明细"], ["instruments", "各只股票"]];
const BENCH = ["strategy", "buy_hold", "equal_weight"];

/** 代码里定义的是 weights（直接给目标仓位）还是 score：和后端一样只看有没有这个函数。 */
const definesWeights = (code) => /^\s*def\s+weights\s*\(/m.test(code || "") && !/^\s*def\s+score\s*\(/m.test(code || "");

// ---------------------------------------------------------------- 表单 ----
/** 组合怎么搭（挑几只、留几名、多久调一次、怎么分权重）和怎么撮合。read() 返回交给后端的那几项，load(spec) 换成一份规格里的。 */
export class PortfolioSettings {
  constructor(ctx, key = "backtest") {
    this.key = key;
    const s = recall(`pf-${key}`, {}) || {};
    this.methods = (ctx.meta() || {}).allocation_methods || {};
    this.hold = numInput(s.hold ?? 20, { step: 1, min: 1, max: 200 });
    this.keep = numInput(s.keep ?? "", { step: 1, min: 1, max: 1000, placeholder: "同持有只数" });
    this.rebalance = numInput(s.rebalance ?? 20, { step: 1, min: 1, max: 250 });
    this.weighting = selectInput(Object.entries(this.methods).map(([id, m]) => [id, m.name]), s.weighting || "equal");
    this.lookback = numInput(s.lookback ?? 120, { step: 1, min: 20, max: 750 });
    this.maxWeight = numInput(isNum(s.max_weight) ? +(s.max_weight * 100).toFixed(4) : 100, { step: "any", min: 1, max: 100 });
    this.gamma = numInput(s.risk_aversion ?? 5, { step: "any", min: 0.1, max: 100 });
    this.execution = selectInput(EXECUTIONS, s.execution || "next_open");
    this.capital = numInput(s.capital ?? 1000000, { step: "any", min: 10000, max: 1e10 });
    this.slippage = numInput(s.slippage_bps ?? 5, { step: "any", min: 0, max: 200 });
    this.costMult = numInput(s.cost_multiple ?? 1, { step: "any", min: 0, max: 10 });
    this.minTrade = numInput(isNum(s.min_trade) ? +(s.min_trade * 100).toFixed(4) : 0.1, { step: "any", min: 0, max: 5 });
    this.start = dateInput(s.start || "");
    this.end = dateInput(s.end || "");
    this.methodHint = h("p", { class: "q-field-hint" });
    this.lookbackField = field("回看几天（算波动、协方差）", this.lookback);
    this.maxField = field("单只上限（%）", this.maxWeight);
    this.gammaField = field("风险厌恶系数 γ", this.gamma);
    this.directNote = h("p", { class: "hint", hidden: true },
      "代码直接给目标仓位：调仓日和权重由 weights() 定，持有只数、留下的名次、调仓间隔、权重办法都不用。");
    this.pickFields = h("div", { class: "q-fields" },
      field("持有只数", this.hold, "每次调仓买打分最高的这么多只"),
      field("留下的名次", this.keep, "手里的还排在前这么多名就先留着（少来回换），不小于持有只数"),
      field("隔几天调仓", this.rebalance, "交易日"),
      field("怎么分权重", this.weighting),
      this.lookbackField, this.maxField, this.gammaField);
    this.pick = h("div", { class: "q-sig-editor" }, this.directNote, this.pickFields, this.methodHint);
    this.trade = h("div", { class: "q-fields" },
      field("成交", this.execution), field("初始资金", this.capital), field("滑点（基点，单边）", this.slippage),
      field("成本倍数", this.costMult, "佣金、税费、滑点一起乘；2 = 都翻倍"),
      field("最小调整（占组合 %）", this.minTrade, "要买卖的金额不到组合的这个比例就不动；清仓不受限"),
      field("从（空着 = 最早）", this.start), field("到（空着 = 最新）", this.end));
    this.weighting.addEventListener("change", () => this.syncMethod());
    this.syncMethod();
  }

  syncMethod() {
    const id = this.weighting.value;
    this.methodHint.textContent = (this.methods[id] || {}).explain || "";
    this.lookbackField.hidden = id === "equal";
    this.maxField.hidden = id === "equal";
    this.gammaField.hidden = id !== "mean_variance";
  }

  /** Python 代码直接给目标仓位（weights）时，挑股票、分权重的几格都不用。 */
  setDirect(on) {
    this.directNote.hidden = !on;
    this.pickFields.hidden = on;
    this.methodHint.hidden = on;
  }

  read() {
    const mw = readNum(this.maxWeight);
    const mt = readNum(this.minTrade);
    const out = { hold: readNum(this.hold), keep: readNum(this.keep), rebalance: readNum(this.rebalance), weighting: this.weighting.value,
      lookback: readNum(this.lookback), max_weight: typeof mw === "number" ? mw / 100 : mw, risk_aversion: readNum(this.gamma),
      execution: this.execution.value, capital: readNum(this.capital), slippage_bps: readNum(this.slippage),
      cost_multiple: readNum(this.costMult), min_trade: typeof mt === "number" ? mt / 100 : mt,
      start: this.start.value || undefined, end: this.end.value || undefined };
    remember(`pf-${this.key}`, out);
    return out;
  }

  load(spec) {
    if (!spec) return;
    const set = (el, v) => { el.value = v === undefined || v === null ? "" : String(v); };
    set(this.hold, spec.hold);
    set(this.keep, spec.keep !== undefined && spec.keep !== spec.hold ? spec.keep : "");
    set(this.rebalance, spec.rebalance);
    if (spec.weighting) this.weighting.value = spec.weighting;
    set(this.lookback, spec.lookback);
    set(this.maxWeight, isNum(spec.max_weight) ? +(spec.max_weight * 100).toFixed(4) : "");
    set(this.gamma, spec.risk_aversion);
    if (spec.execution) this.execution.value = spec.execution;
    set(this.capital, spec.capital);
    set(this.slippage, spec.slippage_bps);
    set(this.costMult, spec.cost_multiple);
    set(this.minTrade, isNum(spec.min_trade) ? +(spec.min_trade * 100).toFixed(4) : "");
    this.start.value = spec.start || "";
    this.end.value = spec.end || "";
    this.syncMethod();
  }
}

// ---------------------------------------------------------------- 这一栏 ----
export class BacktestPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.result = null;
    this.runId = null;
    this.charts = null;
    this.source = recall("bt-source", "factor") === "model" ? "model" : "factor";
    this.where = recall("bt-where", "local") === "colab" ? "colab" : "local";
    this.picker = ctx.picker(() => fill(this.msg));
    this.signal = new SignalEditor(ctx, { use: "backtest", key: "backtest", onChange: () => this.syncDirect() });
    this.model = new ModelEditor(ctx, { key: "backtest", onModel: () => this.syncWhere() });
    this.horizon = numInput(recall("bt-horizon", 5), { step: 1, min: 1, max: 60 });
    this.modelBox = h("div", { class: "q-sig-editor" }, this.model.el,
      h("div", { class: "q-fields" }, field("模型预测之后几天的收益", this.horizon, "训练时的标签：从成交那天起持有这么多天")));
    this.settings = new PortfolioSettings(ctx, "backtest");
    this.sourceSeg = segmented(SOURCES, this.source, (v) => this.setSource(v), "打分来自");
    this.whereSeg = segmented([["local", "本机"], ["colab", "Colab"]], this.where, (v) => { this.where = v; remember("bt-where", v); this.syncWhere(); }, "模型在哪儿训练");
    this.whereRow = h("div", { class: "q-row q-where" }, h("span", { class: "q-sub" }, "模型在哪儿训练"), this.whereSeg.el);
    this.whereHint = h("p", { class: "q-field-hint" });
    this.sourceBody = h("div", { class: "q-sig" });
    this.runBtn = h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run() });
    this.task = new TaskBox({ onResult: (r, job) => this.showResult(r, job.id) });
    this.msg = h("div", { class: "q-slot" });
    this.resultSlot = h("div", { class: "q-slot q-result-slot" });
    this.form = panel("策略回测", { aside: "按规则挑股票、按真实规矩成交，和买入持有比" },
      h("div", { class: "q-form" }, field("股票池", this.picker.el),
        h("div", { class: "q-row q-sig-head" }, h("span", { class: "q-sub" }, "打分来自"), this.sourceSeg.el), this.sourceBody),
      h("div", { class: "q-form q-form-sep" }, h("span", { class: "q-sub" }, "怎么挑、怎么分"), this.settings.pick),
      h("div", { class: "q-form q-form-sep" }, h("span", { class: "q-sub" }, "怎么成交"), this.settings.trade,
        this.whereRow, this.whereHint, h("div", { class: "q-row" }, this.runBtn)),
      this.task.el, this.msg);
    this.none = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" }, this.none,
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.form), h("div", { class: "q-main" }, this.resultSlot)));
    this.setSource(this.source, true);
  }

  setSource(v, quiet = false) {
    this.source = v;
    this.sourceSeg.set(v);
    remember("bt-source", v);
    fill(this.sourceBody, v === "model" ? this.modelBox : this.signal.el);
    this.syncDirect();
    this.syncWhere();
    if (!quiet) fill(this.msg);
  }

  syncDirect() {
    this.settings.setDirect(this.source === "factor" && this.signal.mode === "code" && definesWeights(this.signal.code.value));
  }

  /** 用模型打分的才有"在哪儿训练"；深度学习模板只能 Colab。 */
  get toColab() { return this.source === "model" && (this.model.isDeep || this.where === "colab"); }

  syncWhere() {
    const isModel = this.source === "model";
    this.whereRow.hidden = !isModel;
    this.whereHint.hidden = !isModel;
    this.whereSeg.set(this.model.isDeep ? "colab" : this.where);
    fill(this.runBtn, icon("forward"), this.toColab ? "导出到 Colab" : "回测");
    this.whereHint.textContent = this.model.isDeep
      ? "深度学习模板只在 Colab 上跑：导出笔记本，在 Colab 上训练完把结果压缩包导回来，在这里回测、记成一次运行。"
      : this.where === "colab"
        ? "导出一个自带数据的笔记本，在 Colab 上训练模型；导回以后在这里回测，数和本机算的一样。"
        : "在这台电脑上滚动训练模型再回测，几只、几年的池子几秒到几十秒。";
  }

  show() {
    fill(this.none, this.ctx.stored().length ? null : noPools(this.ctx.go));
    if (!this.result) this.paintEmpty();
    else this.status();
    attachRunning(this.task, ["backtest"]);
  }

  paintEmpty() {
    const last = h("button", { class: "btn btn-small", type: "button", onClick: () => this.openLast() }, "看上一次的结果");
    fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({
      title: "还没有结果",
      text: "写好打分、定好挑几只和多久调一次，点「回测」。收盘后按当天以前的数据定目标，第二天开盘成交（可改成当天收盘），" +
        "整手、涨跌停、停牌、佣金税费和滑点都照真实规矩算。",
    }), h("div", { class: "q-pad q-center" }, last)));
  }

  async openLast() {
    try {
      const run = await lastRun("backtest", this.picker.value()) || await lastRun("backtest");
      if (!run) {
        fill(this.msg, h("p", { class: "hint q-pad" }, "还没有回测过。"));
        return;
      }
      const full = await qa.run(run.id);
      if (full.result) {
        this.loadSpec(full.spec);
        this.showResult(full.result, full.id);
      }
    } catch (e) {
      fill(this.msg, errorView(e));
    }
  }

  /** 换成一份规格（运行记录、成果库、别的栏"拿去回测"时用）。 */
  loadSpec(spec) {
    if (!spec) return;
    if (spec.pool) this.ctx.setPool(spec.pool);
    const sig = spec.signal || {};
    if (sig.kind === "model") {
      this.model.load(sig);
      if (sig.horizon !== undefined) this.horizon.value = sig.horizon;
      this.setSource("model", true);
    } else {
      this.signal.load(sig);
      this.setSource("factor", true);
    }
    this.settings.load(spec);
    this.syncDirect();
  }

  /** 照表单拼一份回测规格；填得不对抛出错误。扫描、稳健性检查、留出期验证拿它当底。 */
  readSpec() {
    const pool = this.picker.value();
    if (!pool) throw new Error("先选一个股票池（还没有的话去「数据仓」下载）");
    const pf = this.settings.read();
    let signal;
    if (this.source === "model") {
      const horizon = readNum(this.horizon);
      remember("bt-horizon", horizon);
      signal = { kind: "model", ...this.model.read(), horizon, execution: pf.execution };
    } else {
      signal = { kind: "factor", ...this.signal.read() };
    }
    return compact({ kind: "backtest", pool, signal, ...pf });
  }

  /** 给别的栏看的一句话：底的那组是什么。 */
  describe() {
    try {
      const spec = this.readSpec();
      const sig = spec.signal;
      const what = sig.kind === "model" ? `${(sig.features || []).length} 个特征的模型` : sig.code ? "Python 代码写的打分" : sig.formula;
      const pool = (this.ctx.stored().find((p) => p.id === spec.pool) || {}).name || spec.pool;
      return `${pool}：${what}，持有 ${spec.hold ?? 20} 只，每 ${spec.rebalance ?? 20} 天调仓`;
    } catch (e) {
      return `「策略回测」里还没填好：${e.message}`;
    }
  }

  async run() {
    fill(this.msg);
    let spec;
    try {
      spec = this.readSpec();
    } catch (e) {
      fill(this.msg, errorView(e));
      return;
    }
    if (this.toColab) {
      this.runBtn.disabled = true;
      fill(this.msg, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在打包笔记本和数据……"));
      try {
        const exp = await qa.colabExport("backtest", spec);
        this.clearResult();
        fill(this.msg);
        swap(this.resultSlot, exportCard(this.ctx, exp, { onImported: () => {} }));
      } catch (e) {
        fill(this.msg, errorView(e));
      }
      this.runBtn.disabled = false;
      return;
    }
    await this.task.run(() => qa.backtest(spec));
  }

  clearResult() {
    if (this.charts) this.charts.clear();
    this.charts = null;
    this.result = null;
  }

  showResult(result, runId) {
    this.clearResult();
    const { el, charts } = backtestReport(this.ctx, result, { runId });
    this.charts = charts;
    this.result = result;
    this.runId = runId;
    swap(this.resultSlot, el);
    this.status();
    this.ctx.changed();
  }

  status() {
    const s = ((this.result || {}).summary || {});
    const st = s.strategy || {};
    this.ctx.setStatus(`年化 ${spct(st.annual_return)} · 夏普 ${fx(st.sharpe, 2)} · 最大回撤 ${spct(st.max_drawdown)}` +
      ` · 买入持有夏普 ${fx((s.buy_hold || {}).sharpe, 2)}`);
  }

  context() {
    if (!this.result) return { label: "研究 · 策略回测", text: "研究 · 策略回测：还没有结果" };
    const r = this.result;
    const s = r.summary || {};
    const st = r.settings || {};
    const line = (k) => {
      const x = s[k] || {};
      return `${(r.names || {})[k] || k}：年化 ${fx((x.annual_return || 0) * 100, 1)}%，夏普 ${fx(x.sharpe, 2)}，最大回撤 ${fx((x.max_drawdown || 0) * 100, 1)}%`;
    };
    const text = `研究 · 组合回测（${(r.data || {}).pool}，${(st.signal || {}).text || ""}，持有 ${st.hold} 只，每 ${st.rebalance} 天调仓）：` +
      BENCH.filter((k) => s[k]).map(line).join("；") + `。试过 ${r.tries || 1} 组参数。按规则在历史数据上算的，不是推荐。`;
    return { label: "研究 · 组合回测", text: text.slice(0, 600) };
  }

  retheme() {
    if (this.charts) this.charts.redraw();
  }
}

// ---------------------------------------------------------------- 报告 ----
/** 结果的动作：存成策略、在笔记本中打开、导出 CSV、拿去扫描 / 检查 / 留出期验证、看这次运行。 */
function reportActions(ctx, r, runId) {
  const bad = r.lookahead && !r.lookahead.ok;
  const tools = [h("button", { class: "btn btn-small", type: "button", disabled: bad ? true : null,
    title: bad ? "没过偷看未来的检查，存不进去" : null,
    onClick: () => saveToLibrary(ctx.app, { kind: "strategy", spec: r.spec, name: ((r.settings || {}).signal || {}).text || "策略" }, KIND_NAMES) },
  icon("save"), "存成策略")];
  if (!runId) return tools;
  tools.push(h("button", { class: "btn btn-small", type: "button", onClick: () => openInNotebook(ctx.app, () => qa.runNotebook(runId)) },
    icon("panel"), "在笔记本中打开"));
  const handoff = async (path) => {
    const bt = ctx.load ? await ctx.load("backtest") : null;
    if (bt && r.spec) bt.loadSpec(r.spec);
    if (path === "holdout") {
      const ho = await ctx.load("holdout");
      if (ho && ho.pick) ho.pick("backtest");
    }
    ctx.go(path);
  };
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": "导出和更多" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    ...CSV_PARTS.map(([part, label]) => ({ label: `导出${label}（CSV）`, icon: "external",
      onClick: () => saveCsv(qa.jobCsvUrl(runId, part), `${part}-${runId}.csv`) })),
    { separator: true },
    ctx.has && ctx.has("check") && { label: "拿这组参数去扫描", icon: "board", onClick: () => handoff("check/sweep") },
    ctx.has && ctx.has("check") && { label: "做稳健性检查", icon: "check", onClick: () => handoff("check/robust") },
    ctx.has && ctx.has("holdout") && { label: "在留出期上验证", icon: "flag", onClick: () => handoff("holdout") },
    ctx.has && ctx.has("check") && { separator: true },
    { label: "存成结果（钉住这次运行）", icon: "save", disabled: bad, why: bad ? "没过偷看未来的检查" : null,
      onClick: () => saveToLibrary(ctx.app, { kind: "result", run: runId, name: `回测：${((r.settings || {}).signal || {}).text || ""}`.slice(0, 60) }, KIND_NAMES) },
    { label: "看这次运行的记录", icon: "history", onClick: () => ctx.go(`runs/${encodeURIComponent(runId)}`) },
  ], "回测结果的更多操作"));
  tools.push(more);
  return tools;
}

/** 组合回测的报告。返回 { el, charts }。opts.runId：任务编号（导出、笔记本、运行记录用）；opts.actions = false 时不带动作。 */
export function backtestReport(ctx, r, { runId = null, actions = true } = {}) {
  const charts = new Charts();
  const names = r.names || {};
  const sm = r.summary || {};
  const st = r.settings || {};
  const s = sm.strategy || {};
  const eq = r.equity || {};
  const dates = eq.dates || [];
  const benchKeys = BENCH.filter((k) => sm[k]);
  const sec = [];
  const add = (title, node) => { if (node) sec.push([node, title]); return node; };

  // 1 概要
  const sig = st.signal || {};
  const direct = sig.entry === "weights";
  const methodName = (((ctx.meta() || {}).allocation_methods || {})[st.weighting] || {}).name || st.weighting;
  const summary = add("概要", panel("组合回测", { aside: dataLine(r, ctx), tools: actions ? reportActions(ctx, r, runId) : [] },
    h("div", { class: "q-pad" },
      h("p", { class: "q-setting-line" }, [sig.text, direct ? "代码直接给目标仓位" : `持有 ${st.hold} 只 · 留前 ${st.keep} 名 · 每 ${st.rebalance} 天调仓 · ${methodName}`,
        st.execution].filter(Boolean).join(" · ")),
      isNum(r.tries) && r.tries > 1 ? h("p", { class: "hint" }, `这个策略一共试过 ${r.tries} 组参数（换参数、换区间都算一组）：试得越多，最好的那组越可能是碰巧。`) : null,
      holdoutLine(r.holdout)),
    lookaheadBox(r),
    table([
      { label: "", get: (k) => names[k] || k, cls: "text wrap" },
      { label: "总收益", get: (k) => ret(sm[k].total_return, 0) },
      { label: "年化", get: (k) => ret(sm[k].annual_return) },
      { label: "年化波动", get: (k) => pct(sm[k].annual_vol) },
      { label: "夏普", get: (k) => fx(sm[k].sharpe, 2) },
      { label: "索提诺", get: (k) => fx(sm[k].sortino, 2) },
      { label: "最大回撤", get: (k) => spct(sm[k].max_drawdown) },
      { label: "卡玛", get: (k) => fx(sm[k].calmar, 2), title: "年化收益 ÷ 最大回撤" },
      { label: "最长水下", get: (k) => (isNum(sm[k].longest_underwater_days) ? `${int(sm[k].longest_underwater_days)} 天` : "—"), title: "离开前高到回到前高最长多少个交易日" },
      { label: "上涨的日子", get: (k) => pct(sm[k].positive_days, 0) },
    ], benchKeys, { caption: "策略和两个基准" }),
    metrics([
      { k: "期末资金", v: money(s.final_equity), s: `初始 ${money(st.capital)}` },
      { k: "调仓", v: `${int(s.rebalances)} 次`, s: `${st.first_decision || ""} ~ ${st.last_decision || ""}` },
      { k: "委托 / 交易", v: `${int(s.orders)} / ${int(s.trades)}`, s: "一买一卖算一笔交易" },
      { k: "平均持有", v: `${fx(s.avg_holdings, 1)} 只`, s: `平均仓位 ${pct(s.avg_invested)}` },
      { k: "年换手", v: `${fx(s.turnover_annual, 1)} 倍`, s: "每年买卖的金额 ÷ 平均资金" },
      { k: "成本合计", v: money(s.cost_total), s: `每年拖累收益 ${pct(s.cost_drag_annual, 2)}` },
    ])));

  // 2 净值和回撤
  if (dates.length) {
    const lines = benchKeys.map((k, i) => ({ label: names[k] || k, values: eq[k], muted: i === 1, dash: i === 2 }));
    const dd = eq.drawdown || {};
    const ddLines = benchKeys.map((k, i) => ({ label: names[k] || k, values: dd[k], area: i === 0, muted: i === 1, dash: i === 2, thin: i > 0 }));
    const rec = s.max_drawdown_recovered ? `${s.max_drawdown_recovered} 回到前高` : "还没回到前高";
    add("净值和回撤", panel("净值和回撤", { aside: "策略扣了成本；两个基准不算成本" },
      h("div", { class: "q-pad" }, charts.add(lineChart({ dates, lines, scale: "mult", label: "策略和基准的净值" }))),
      h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, `回撤（离前高跌了多少）：策略最深 ${spct(s.max_drawdown)}，${s.max_drawdown_peak || "—"} 到 ${s.max_drawdown_trough || "—"}，${rec}`),
        charts.add(lineChart({ dates, lines: ddLines, scale: "frac", height: 180, label: "回撤" })))));
  }

  // 3 分期收益
  const per = r.periods || {};
  if ((per.monthly || []).length || (per.yearly || []).length) {
    const months = Array.from({ length: 12 }, (_, i) => i);
    add("分期收益", panel("分期收益", { aside: "策略每个月的收益；逐年和两个基准比" },
      per.monthly && per.monthly.length ? table([
        { label: "年份", get: (y) => String(y.year) },
        ...months.map((i) => ({ label: `${i + 1}月`, get: (y) => (isNum((y.months || [])[i]) ? ret(y.months[i], 1) : "") })),
        { label: "全年", get: (y) => ret(y.year_return, 1) },
      ], per.monthly.slice().reverse(), { caption: "每月收益" }) : null,
      per.yearly && per.yearly.length ? table([
        { label: "年份", get: (y) => `${y.year}${y.partial ? "（不满一年）" : ""}`, cls: "text" },
        ...benchKeys.map((k) => ({ label: names[k] || k, get: (y) => ret(y[k], 1) })),
        { label: "比买入持有", get: (y) => (isNum(y.strategy) && isNum(y.buy_hold) ? ret(y.strategy - y.buy_hold, 1) : "—") },
      ], per.yearly.slice().reverse(), { caption: "逐年收益" }) : null));
  }

  // 4 滚动指标
  const rl = r.rolling || {};
  if ((rl.sharpe || []).length && dates.length) {
    const n = rl.sharpe.length;
    const rd = dates.slice(dates.length - n);
    add("滚动指标", panel("滚动指标", { aside: `每天往回看 ${rl.window} 个交易日（约一年）算一次` },
      h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, "滚动夏普"),
        charts.add(lineChart({ dates: rd, lines: [{ label: "夏普", values: rl.sharpe }], scale: "num", zero: true, height: 180, label: "滚动夏普" }))),
      h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, "滚动一年的收益，和比买入持有多（少）的"),
        charts.add(lineChart({ dates: rd, scale: "frac", zero: true, height: 180, label: "滚动收益",
          lines: [{ label: "收益", values: rl.return }, { label: "比买入持有", values: rl.excess, dash: true }] }))),
      h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, "滚动波动（年化）"),
        charts.add(lineChart({ dates: rd, lines: [{ label: "波动", values: rl.vol }], scale: "frac", height: 150, label: "滚动波动" })))));
  }

  // 5 仓位
  const ex = r.exposure || {};
  if ((ex.invested || []).length && dates.length) {
    add("仓位", panel("仓位", { aside: `平均仓位 ${pct(s.avg_invested)}，平均持有 ${fx(s.avg_holdings, 1)} 只` },
      h("div", { class: "q-pad" }, charts.add(lineChart({ dates, height: 220, label: "仓位和持有只数",
        lines: [{ label: "仓位", values: ex.invested, scale: "frac" }, { label: "持有只数", values: ex.holdings, scale: "int", pane: 1, thin: true }] }))),
      ex.latest && ex.latest.length ? h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, `最后一天（${ex.latest_date}）拿着的`)) : null,
      ex.latest && ex.latest.length ? table([
        { label: "代码", get: (x) => x.symbol, cls: "text" },
        { label: "名称", get: (x) => x.name || "", cls: "text" },
        { label: "权重", get: (x) => pct(x.weight) },
      ], ex.latest, { limit: 30, caption: "最后一天的持仓" }) : null));
  }

  // 6 交易
  const tr = r.trades || {};
  const ts = tr.stats || {};
  if (isNum(ts.count)) {
    const rows = rowsOf(tr.rows).reverse();
    add("交易", panel("交易", { aside: "一买一卖算一笔；还拿着的按最后一天的收盘价算" },
      metrics([
        { k: "笔数", v: int(ts.count), s: `平了 ${int(ts.closed)} · 还拿着 ${int(ts.open)}` },
        { k: "胜率", v: pct(ts.win_rate, 0), s: `赚的平均 ${spct(ts.avg_win)} · 亏的平均 ${spct(ts.avg_loss)}` },
        { k: "盈亏比", v: fx(ts.profit_factor, 2), s: "赚的合计 ÷ 亏的合计" },
        { k: "平均拿", v: `${fx(ts.avg_days, 1)} 天`, s: `最好 ${spct(ts.best)} · 最差 ${spct(ts.worst)}` },
        { k: "合计盈亏", v: money(ts.total_pnl), s: `最好的五笔占 ${pct(ts.top5_share, 0)}` },
      ]),
      rows.length ? table([
        { label: "代码", get: (x) => x.symbol, cls: "text" },
        { label: "买入", get: (x) => x.entry_date },
        { label: "卖出", get: (x) => x.exit_date || "还拿着" },
        { label: "天数", get: (x) => int(x.days) },
        { label: "股数", get: (x) => int(x.shares) },
        { label: "买价", get: (x) => fx(x.entry_price, 3) },
        { label: "卖价", get: (x) => fx(x.exit_price, 3) },
        { label: "收益", get: (x) => ret(x.return, 1) },
        { label: "盈亏", get: (x) => money(x.pnl) },
        { label: "原因", get: (x) => x.reason || "", cls: "text" },
      ], rows, { limit: 30, caption: "交易明细，新的在上" }) : null,
      tr.rows_total > rows.length ? h("p", { class: "hint q-pad" }, `一共 ${int(tr.rows_total)} 笔，这里列了最近的 ${int(rows.length)} 笔；全部的用「导出交易明细」。`) : null));
  }

  // 7 委托
  const od = r.orders || {};
  if (isNum(od.count)) {
    const rows = rowsOf(od.rows).reverse();
    const blocked = od.blocked || {};
    const events = od.blocked_events || [];
    add("委托", panel("委托", { aside: "先卖后买、整手；涨停买不进、跌停卖不出、停牌的之后每天补单" },
      metrics([
        { k: "委托", v: int(od.count), s: `买 ${int(od.buys)} · 卖 ${int(od.sells)}` },
        { k: "补单", v: int(od.retries), s: "前一天没成交、当天再下的" },
        ...Object.entries(BLOCKED).map(([k, label]) => ({ k: label, v: `${int(blocked[k] || 0)} 次` })),
      ]),
      events.length ? table([
        { label: "日期", get: (x) => x.date },
        { label: "代码", get: (x) => x.symbol, cls: "text" },
        { label: "买卖", get: (x) => SIDES[x.side] || x.side, cls: "text" },
        { label: "为什么没成", get: (x) => BLOCKED[x.why] || x.why, cls: "text" },
      ], events.slice().reverse(), { limit: 10, caption: "没成交的委托" }) : null,
      rows.length ? table([
        { label: "日期", get: (x) => x.date },
        { label: "代码", get: (x) => x.symbol, cls: "text" },
        { label: "买卖", get: (x) => SIDES[x.side] || x.side, cls: "text" },
        { label: "价格", get: (x) => fx(x.raw_price, 3), title: "成交价（不复权，含滑点前）" },
        { label: "股数", get: (x) => int(x.shares) },
        { label: "金额", get: (x) => money(x.amount) },
        { label: "费用", get: (x) => fx(x.fee, 2) },
        { label: "占当天成交", get: (x) => pct(x.volume_share, 2), title: "这笔的金额 ÷ 那只股票当天的成交额" },
        { label: "原因", get: (x) => x.reason || "", cls: "text" },
      ], rows, { limit: 30, caption: "委托明细，新的在上" }) : null,
      od.rows_total > rows.length ? h("p", { class: "hint q-pad" }, `一共 ${int(od.rows_total)} 笔，这里列了最近的 ${int(rows.length)} 笔；全部的用「导出委托明细」。`) : null));
  }

  // 8 各只股票
  const ins = r.instruments || [];
  if (ins.length) {
    const byContrib = ins.slice().sort((a, b) => (b.contribution || 0) - (a.contribution || 0));
    const shown = byContrib.length > 24 ? [...byContrib.slice(0, 12), ...byContrib.slice(-12)] : byContrib;
    add("各只股票", panel("各只股票", { aside: "按股票合计盈亏；贡献 = 这只的盈亏 ÷ 平均资金" },
      h("div", { class: "q-pad" }, h("p", { class: "q-sub" }, byContrib.length > 24 ? "贡献最多、最少的各 12 只" : "各只的贡献"),
        bars(shown.map((x) => ({ label: String(x.symbol).replace(/\.(SH|SZ|BJ|HK|US)$/i, ""), value: x.contribution })), (v) => spct(v), { label: "各只股票的贡献" })),
      table([
        { label: "代码", get: (x) => x.symbol, cls: "text" },
        { label: "名称", get: (x) => x.name || "", cls: "text" },
        { label: "盈亏", get: (x) => money(x.pnl) },
        { label: "占净利润", get: (x) => pct(x.share, 0) },
        { label: "贡献", get: (x) => ret(x.contribution, 1) },
        { label: "交易", get: (x) => `${int(x.trades)} 笔` },
        { label: "拿着的天数", get: (x) => int(x.days) },
        { label: "费用", get: (x) => money(x.fees) },
        { label: "平均权重", get: (x) => pct(x.avg_weight) },
      ], byContrib, { limit: 30, caption: "各只股票" })));
  }

  // 9 成本和容量
  const c = r.costs || {};
  if (isNum(c.total)) {
    const cap = c.capacity || {};
    add("成本和容量", panel("成本和容量", { aside: `成本倍数 ${fx(st.cost_multiple, 1)} · 滑点 ${fx(st.slippage_bps, 1)} 基点` },
      metrics([
        { k: "佣金", v: money(c.commission) },
        { k: "印花税", v: money(c.duty) },
        { k: "其他费用", v: money(c.other), s: "过户费、交易所费用这类" },
        { k: "滑点", v: money(c.slippage) },
        { k: "合计", v: money(c.total), s: `每年 ${money(c.per_year)}` },
        { k: "每年拖累收益", v: pct(c.drag_annual, 2), s: `年换手 ${fx(c.turnover_annual, 1)} 倍` },
      ]),
      isNum(cap.median) ? h("div", { class: "q-pad" },
        h("p", { class: "q-sub" }, "容量：每笔委托占那只股票当天成交额的比例"),
        h("p", { class: "hint" }, "比例越大，真的下单时越难照回测的价格成交。按 95% 的委托不超过当天成交额的 5% / 10% 算，资金大约能放到右边那么多（只是量级，不是保证）。")) : null,
      isNum(cap.median) ? kv([
        ["委托笔数", int(cap.orders)],
        ["中位数", pct(cap.median, 3)],
        ["95% 分位", pct(cap.p95, 3)],
        ["最大", pct(cap.max, 2)],
        ["5% 的上限", isNum(cap.capital_at_5pct) ? `约 ${money(cap.capital_at_5pct)}` : "—"],
        ["10% 的上限", isNum(cap.capital_at_10pct) ? `约 ${money(cap.capital_at_10pct)}` : "—"],
      ]) : null,
      (st.rules || []).length ? h("div", { class: "q-pad" }, h("p", { class: "hint" }, `费用规则：${st.rules.join("；")}`)) : null));
  }

  // 10 危机时段
  const cr = r.crisis || [];
  if (cr.length) {
    add("危机时段", panel("危机时段", { aside: "有名的几次下跌（美股），和买入持有回撤最深的几段" },
      table([
        { label: "时段", get: (x) => x.name, cls: "text wrap" },
        { label: "从", get: (x) => x.from },
        { label: "到", get: (x) => x.to },
        ...benchKeys.map((k) => ({ label: names[k] || k, get: (x) => ret(x[k], 1) })),
        { label: "策略期间最深回撤", get: (x) => spct(x.strategy_drawdown) },
      ], cr, { caption: "危机时段" })));
  }

  // 11 设置
  add("设置", panel("设置", { aside: "这次回测用的全部设置；同样的设置、同样的数据算出来一样" },
    kv([
      ["股票池", `${(ctx.stored().find((p) => p.id === st.pool) || {}).name || st.pool || ""}（${countText(st) || "— 只"}）`],
      ["打分", sig.text],
      ["参数", Object.keys(sig.params || {}).length ? formatParams(sig.params) : null],
      ["持有只数", direct ? "（代码给目标仓位，不用）" : st.hold],
      ["留下的名次", direct ? null : st.keep],
      ["调仓间隔", direct ? null : `${st.rebalance} 个交易日`],
      ["权重办法", direct ? null : methodName],
      ["回看天数", direct || st.weighting === "equal" ? null : st.lookback],
      ["单只上限", direct || st.weighting === "equal" ? null : pct(st.max_weight, 0)],
      ["风险厌恶系数 γ", st.weighting === "mean_variance" && !direct ? st.risk_aversion : null],
      ["成交", st.execution],
      ["初始资金", money(st.capital)],
      ["滑点", `${fx(st.slippage_bps, 1)} 基点（单边）`],
      ["成本倍数", fx(st.cost_multiple, 2)],
      ["最小调整", pct(st.min_trade, 2)],
      ["涨跌停", st.price_limits ? "按涨跌停限制成交" : "这个市场没有涨跌停"],
      ["第一个、最后一个调仓日", st.first_decision ? `${st.first_decision} ~ ${st.last_decision}` : null],
    ], { long: true }),
    sig.code ? h("div", { class: "q-pad" }, h("details", { class: "q-doc" }, h("summary", {}, "代码全文"), h("pre", { class: "q-doc-text" }, sig.code))) : null));

  const foot = r.notes && r.notes.length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(r.notes))) : null;
  const nav = sec.length > 3 ? h("div", { class: "q-report-nav" }, toc(sec, "回测报告的几部分")) : null;
  const el = h("div", { class: "q-result" }, nav, ...sec.map(([node]) => node), foot);
  return { el, charts, summary };
}
