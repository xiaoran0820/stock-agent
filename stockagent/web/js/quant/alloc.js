// 研究 ·「资产配置」：同一批股票，几种分配权重的办法（等权、波动率倒数、风险平价、最小方差、带约束的均值方差）
// 在历史上按同样的节奏调整，比较收益、波动、回撤、换手；再看最近一次调整的权重、各自的风险贡献和相关系数。
// 办法的名字和说明取 meta.allocation_methods。后端：POST allocation/evaluate（任务，不算成本，组合回测里才算）。

import { emptyState, fill, h, icon, swap } from "../ui.js";
import { qa } from "./api.js";
import { Charts, corrTable, lineChart } from "./charts.js";
import { attachRunning, compact, dateInput, errorView, field, fx, lastRun, metrics, noPools, notes, numInput, panel, pct, readNum, recall,
  remember, ret, selectInput, spct, table, TaskBox } from "./common.js";
import { countText, dataLine, holdoutLine } from "./results.js";

const SHRINKS = [["ledoit_wolf", "Ledoit–Wolf 收缩"], ["none", "不收缩（样本协方差）"]];

export class AllocPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.result = null;
    this.charts = null;
    this.members = [];                       // 当前池子里的股票（选哪几只）
    const s = recall("alloc", {}) || {};
    this.picked = new Set(s.symbols || []);
    this.picker = ctx.picker(() => { this.picked.clear(); this.loadMembers(); });
    const meta = ctx.meta() || {};
    const methods = meta.allocation_methods || {};
    const chosen = new Set(s.methods && s.methods.length ? s.methods : Object.keys(methods));
    this.methodBoxes = Object.entries(methods).map(([id, m]) => {
      const box = h("input", { type: "checkbox", value: id, checked: chosen.has(id) });
      return { id, box, el: h("label", { class: "q-choice q-choice-check" }, box,
        h("span", { class: "q-choice-text" }, h("b", {}, m.name), h("span", { class: "hint" }, m.explain))) };
    });
    this.filter = h("input", { class: "input", type: "search", placeholder: "筛选代码或名字", "aria-label": "筛选股票" });
    this.filter.addEventListener("input", () => this.paintMembers());
    this.memberBox = h("div", { class: "q-members", role: "group", "aria-label": "参加配置的股票" });
    this.memberCount = h("span", { class: "q-field-hint" });
    this.lookback = numInput(s.lookback ?? 120, { step: 1, min: 20, max: 750 });
    this.rebalance = numInput(s.rebalance ?? 20, { step: 1, min: 1, max: 250 });
    this.maxWeight = numInput(s.max_weight !== undefined ? s.max_weight * 100 : 100, { step: "any", min: 1, max: 100 });
    this.gamma = numInput(s.risk_aversion ?? 5, { step: "any", min: 0.1, max: 100 });
    this.shrink = selectInput(SHRINKS, s.shrink || "ledoit_wolf");
    this.start = dateInput(s.start || "");
    this.end = dateInput(s.end || "");
    this.task = new TaskBox({ onResult: (r, job) => this.showResult(r, job.id) });
    this.msg = h("div", { class: "q-slot" });
    this.resultSlot = h("div", { class: "q-slot q-result-slot" });
    const run = h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run() }, icon("forward"), "比较这几种配置");
    const all = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => { this.visible().forEach((m) => this.picked.add(m.symbol)); this.paintMembers(); } }, "全选看得到的");
    const none = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => { this.picked.clear(); this.paintMembers(); } }, "清空");
    this.form = panel("资产配置", { aside: "同一批股票，几种分权重的办法比一比" },
      h("div", { class: "q-form" }, field("股票池", this.picker.el),
        h("div", { class: "field q-field" }, h("label", {}, "参加的股票（不选 = 整个池，最多 100 只）"),
          h("div", { class: "q-row" }, this.filter, all, none), this.memberBox, this.memberCount)),
      h("div", { class: "q-form q-form-sep" }, h("span", { class: "q-sub" }, "办法"), h("div", { class: "q-choices q-choices-1" }, ...this.methodBoxes.map((m) => m.el))),
      h("div", { class: "q-form q-form-sep" }, h("span", { class: "q-sub" }, "设置"),
        h("div", { class: "q-fields" }, field("回看几天", this.lookback), field("隔几天调整一次", this.rebalance),
          field("单只上限（%）", this.maxWeight), field("风险厌恶系数 γ（均值方差用）", this.gamma), field("协方差", this.shrink),
          field("从（空着 = 最早）", this.start), field("到（空着 = 最新）", this.end)),
        h("div", { class: "q-row" }, run)),
      this.task.el, this.msg);
    this.none = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" }, this.none,
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.form), h("div", { class: "q-main" }, this.resultSlot)));
  }

  show() {
    fill(this.none, this.ctx.stored().length ? null : noPools(this.ctx.go));
    if (!this.members.length) this.loadMembers();
    if (!this.result) this.paintEmpty();
    attachRunning(this.task, ["allocation"]);
  }

  async loadMembers() {
    const pool = this.picker.value();
    if (!pool) { fill(this.memberBox); return; }
    fill(this.memberBox, h("span", { class: "hint" }, "正在读……"));
    try {
      const view = await qa.poolSymbols(pool);
      this.members = (view.symbols || []).filter((s) => s.bars);
      for (const p of [...this.picked]) if (!this.members.some((m) => m.symbol === p)) this.picked.delete(p);
      this.paintMembers();
    } catch (e) {
      fill(this.memberBox, errorView(e));
    }
  }

  visible() {
    const q = this.filter.value.trim().toUpperCase();
    return q ? this.members.filter((m) => m.symbol.toUpperCase().includes(q) || (m.name || "").toUpperCase().includes(q)) : this.members;
  }

  paintMembers() {
    fill(this.memberBox, ...this.visible().map((m) => {
      const box = h("input", { type: "checkbox", checked: this.picked.has(m.symbol) });
      box.addEventListener("change", () => { if (box.checked) this.picked.add(m.symbol); else this.picked.delete(m.symbol); this.count(); });
      return h("label", { class: "check q-member" }, box, h("span", { class: "num" }, m.symbol), h("span", { class: "hint" }, m.name || ""));
    }));
    this.count();
  }

  count() {
    const n = this.picked.size;
    this.memberCount.textContent = n ? `选了 ${n} 只` : `没选：用整个池（${this.members.length} 只）`;
  }

  paintEmpty() {
    const last = h("button", { class: "btn btn-small", type: "button", onClick: () => this.openLast() }, "看上一次的结果");
    fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({
      title: "还没有结果",
      text: "选几只股票和几种办法，点「比较这几种配置」。每隔几天用回看窗口里的数据重新算一次权重，按当天收盘价调整，不算成本。",
    }), h("div", { class: "q-pad q-center" }, last)));
  }

  async openLast() {
    try {
      const run = await lastRun("allocation", this.picker.value()) || await lastRun("allocation");
      if (!run) { fill(this.msg, h("p", { class: "hint q-pad" }, "还没有算过资产配置。")); return; }
      const full = await qa.run(run.id);
      if (full.result) {
        this.loadSpec(full.spec);
        this.showResult(full.result, full.id);
      }
    } catch (e) {
      fill(this.msg, errorView(e));
    }
  }

  /** 换成一份规格（"看上一次的结果"、运行记录"拿去再算"时用）：池子、选的股票、办法、设置。 */
  loadSpec(spec) {
    if (!spec) return;
    if (spec.pool && spec.pool !== this.picker.value()) {
      this.ctx.setPool(spec.pool);
      this.members = [];
    }
    this.picked = new Set(spec.symbols || []);
    if (spec.methods && spec.methods.length) for (const m of this.methodBoxes) m.box.checked = spec.methods.includes(m.id);
    if (spec.lookback !== undefined) this.lookback.value = spec.lookback;
    if (spec.rebalance !== undefined) this.rebalance.value = spec.rebalance;
    if (spec.max_weight !== undefined) this.maxWeight.value = Math.round(spec.max_weight * 1000) / 10;
    if (spec.risk_aversion !== undefined) this.gamma.value = spec.risk_aversion;
    if (spec.shrink) this.shrink.value = spec.shrink;
    this.start.value = spec.start || "";
    this.end.value = spec.end || "";
    if (this.members.length) this.paintMembers();
    else this.loadMembers();
  }

  async run() {
    fill(this.msg);
    const pool = this.picker.value();
    if (!pool) { fill(this.msg, errorView(new Error("先选一个股票池（还没有的话去「数据仓」下载）"))); return; }
    const methods = this.methodBoxes.filter((m) => m.box.checked).map((m) => m.id);
    if (!methods.length) { fill(this.msg, errorView(new Error("至少选一种办法"))); return; }
    const mw = readNum(this.maxWeight);
    const body = compact({ kind: "allocation", pool, symbols: [...this.picked], methods, lookback: readNum(this.lookback),
      rebalance: readNum(this.rebalance), max_weight: typeof mw === "number" ? mw / 100 : mw, risk_aversion: readNum(this.gamma),
      shrink: this.shrink.value, start: this.start.value || undefined, end: this.end.value || undefined });
    if (!body.symbols.length) delete body.symbols;
    remember("alloc", body);
    await this.task.run(() => qa.allocation(body));
  }

  showResult(r, runId) {
    if (this.charts) this.charts.clear();
    const view = allocResult(this.ctx, r);
    this.charts = view.charts;
    this.result = r;
    this.runId = runId;
    swap(this.resultSlot, view.el);
    const ms = r.methods || [];
    const best = ms.slice().sort((a, b) => (b.summary.sharpe || -9) - (a.summary.sharpe || -9))[0];
    this.ctx.setStatus(`${ms.length} 种办法 · ${countText(r.settings)}${best ? ` · 夏普最高的是${best.name}（${fx(best.summary.sharpe, 2)}）` : ""}`);
    this.ctx.changed();
  }

  context() {
    if (!this.result) return { label: "研究 · 资产配置", text: "研究 · 资产配置：还没有结果" };
    const r = this.result;
    const text = `研究 · 资产配置（${(r.data || {}).pool}，${countText(r.settings)}）：` + (r.methods || []).map((m) =>
      `${m.name} 年化 ${fx((m.summary.annual_return || 0) * 100, 1)}%、波动 ${fx((m.summary.annual_vol || 0) * 100, 1)}%、夏普 ${fx(m.summary.sharpe, 2)}、最大回撤 ${fx((m.summary.max_drawdown || 0) * 100, 1)}%`).join("；") +
      "。历史上按规则算的，没算成本，不是推荐。";
    return { label: "研究 · 资产配置", text: text.slice(0, 600) };
  }

  retheme() {
    if (this.charts) this.charts.redraw();
  }
}

/** 资产配置的结果（这一栏和运行记录共用）。返回 { el, charts }。 */
export function allocResult(ctx, r) {
  const charts = new Charts();
  const st = r.settings || {};
  const ms = r.methods || [];
  const head = panel("资产配置", { aside: dataLine(r, ctx) },
    h("div", { class: "q-pad" },
      h("p", { class: "q-setting-line" }, `${countText(st)} · 回看 ${st.lookback} 天 · 每 ${st.rebalance} 天调整 · 单只上限 ${pct(st.max_weight, 0)} · γ = ${st.risk_aversion} · ${st.shrink === "none" ? "不收缩" : "Ledoit–Wolf 收缩"}`),
      holdoutLine(r.holdout)),
    table([
      { label: "办法", get: (m) => m.name, title: "", cls: "text" },
      { label: "年化收益", get: (m) => ret(m.summary.annual_return) },
      { label: "年化波动", get: (m) => pct(m.summary.annual_vol) },
      { label: "夏普", get: (m) => fx(m.summary.sharpe, 2) },
      { label: "最大回撤", get: (m) => spct(m.summary.max_drawdown) },
      { label: "总收益", get: (m) => ret(m.summary.total_return, 0) },
      { label: "年换手", get: (m) => pct(m.summary.annual_turnover, 0) },
      { label: "有效只数", get: (m) => fx(m.summary.effective_n, 1), title: "1 / Σ权重²：权重越集中越小" },
      { label: "最大权重", get: (m) => pct(m.summary.max_weight, 0) },
    ], ms, { caption: "各办法的结果" }),
    h("div", { class: "q-pad" }, h("ul", { class: "q-explain" }, ...ms.map((m) => h("li", {}, h("b", {}, m.name), "：", m.explain)))));
  const equity = r.dates && r.dates.length ? panel("净值", { aside: "按当天收盘价调整，没算成本" },
    h("div", { class: "q-pad" }, charts.add(lineChart({ dates: r.dates, scale: "mult", label: "各办法的净值",
      lines: ms.map((m) => ({ label: m.name, values: m.equity })) })))) : null;
  const dd = r.dates && r.dates.length ? panel("回撤", { aside: "离前高跌了多少" },
    h("div", { class: "q-pad" }, charts.add(lineChart({ dates: r.dates, scale: "frac", height: 180, label: "各办法的回撤",
      lines: ms.map((m) => ({ label: m.name, values: m.drawdown, thin: true })) })))) : null;
  const latest = r.latest || {};
  const lm = latest.methods || [];
  const weights = latest.rows && latest.rows.length ? panel(`最近一次调整的权重（${latest.date}）`, { aside: "括号里是对组合波动的贡献（风险贡献）" },
    table([
      { label: "代码", get: (x) => x.symbol, cls: "text" },
      { label: "名称", get: (x) => x.name || "", cls: "text" },
      { label: "年化波动", get: (x) => pct(x.vol) },
      { label: "回看期平均收益（年化）", get: (x) => spct(x.mean_return) },
      ...lm.map((m) => ({ label: m.name, get: (x) => (x[m.id] ? h("span", {}, pct(x[m.id].weight), h("span", { class: "q-risk" }, `（${pct(x[m.id].risk, 0)}）`)) : "—") })),
    ], latest.rows, { limit: 30, caption: "最近一次调整的权重" }),
    metrics(lm.map((m) => ({ k: m.name, v: pct(m.vol), s: `预估年化波动 · 有效 ${fx(m.effective_n, 1)} 只` })))) : null;
  const corr = latest.correlation && latest.correlation.length ? panel("相关系数（最近的回看窗口）", { aside: "越深越相关；紫色是负相关" },
    h("div", { class: "q-pad" }, corrTable((latest.rows || []).map((x) => x.symbol), latest.correlation))) : null;
  const foot = r.notes && r.notes.length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(r.notes))) : null;
  return { el: h("div", { class: "q-result" }, head, equity, dd, weights, corr, foot), charts };
}
