// 研究 ·「扫描与验证」：拿「策略回测」里填的那组当底——
//   参数扫描：一两个参数各取几个值，每组完整回测，按一个指标画成热力图（点一格看那组、拿去回测、拿去做稳健性检查）；
//   滚动验证：每段在训练段里挑最好的一组，拿到紧接着的检验段上跑，接起来的净值全是样本外的；效率 = 检验段 ÷ 挑的时候；
//   稳健性检查：八项，及格线事先定好（meta.robust_checks，照 Talyx），只给过 / 没过 / 没跑和数值。
// 后端：POST sweep/run、walk/run、robust/run（都是任务）。能扫的参数和指标的名字取 meta.sweep_axes、meta.sweep_metrics。

import { emptyState, fill, h, icon, isNum, segmented, swap } from "../ui.js";
import { qa } from "./api.js";
import { Charts, heatmap, lineChart } from "./charts.js";
import { attachRunning, checksTable, errorView, field, fx, int, kv, lastRun, metrics, noPools, notes, numInput, panel, pct, readNum, recall,
  remember, ret, selectInput, spct, table, TaskBox } from "./common.js";
import { dataLine, holdoutLine, lookaheadBox } from "./results.js";

const SUBS = [["sweep", "参数扫描"], ["walk", "滚动验证"], ["robust", "稳健性检查"]];
const LIMITS = { sweep: 100, walk: 49, robust: 49 };
const PARAM_AXIS = /^params\.([A-Za-z_][A-Za-z0-9_]{0,30})$/;
// 规格里没写的项，后端用的默认值（specs.py）：算"当前值上下各一档"时要用
const DEFAULTS = { hold: 20, rebalance: 20, lookback: 120, max_weight: 1, risk_aversion: 5,
  "signal.train_days": 500, "signal.retrain_every": 20, "signal.l2": 0.01, "signal.horizon": 5 };
const NOT_FOR_WEIGHTS = new Set(["hold", "keep", "rebalance", "lookback", "max_weight", "risk_aversion"]);
const PCT_METRICS = new Set(["annual_return", "total_return", "max_drawdown"]);

const fmtMetric = (metric) => (v) => (PCT_METRICS.has(metric) ? spct(v) : fx(v, 2));

function axisLabel(meta, name, spec) {
  const m = PARAM_AXIS.exec(name);
  if (m) return spec && spec.signal && spec.signal.code ? `参数 ${m[1]}` : `公式里的 {${m[1]}}`;
  return ((meta || {}).sweep_axes || {})[name] || name;
}

function currentValue(spec, name) {
  const sig = spec.signal || {};
  const m = PARAM_AXIS.exec(name);
  if (m) return (sig.params || {})[m[1]];
  if (name.startsWith("signal.")) return sig[name.slice(7)] ?? DEFAULTS[name];
  if (name === "keep") return spec.keep ?? spec.hold ?? DEFAULTS.hold;
  return spec[name] ?? DEFAULTS[name];
}

/** 规格上把一个参数换成 value（和后端 sweep.with_value 一样：持有只数调大时留下的名次跟着不小于它）。 */
export function withValue(spec, name, value) {
  const s = JSON.parse(JSON.stringify(spec));
  const m = PARAM_AXIS.exec(name);
  if (m) s.signal.params = { ...(s.signal.params || {}), [m[1]]: value };
  else if (name.startsWith("signal.")) s.signal[name.slice(7)] = value;
  else {
    s[name] = value;
    if (name === "hold" && isNum(s.keep) && s.keep < value) s.keep = value;
  }
  return s;
}

/** 当前值上下各一档（× 2/3、× 1、× 3/2），整数取整、不小于 1。 */
function around(v) {
  if (!isNum(v)) return [];
  if (Number.isInteger(v)) return [...new Set([Math.max(1, Math.round(v * 2 / 3)), v, Math.round(v * 1.5)])].sort((a, b) => a - b);
  return [...new Set([v * 2 / 3, v, v * 1.5].map((x) => +x.toPrecision(4)))].sort((a, b) => a - b);
}

/** 这份底能扫哪些参数：代码直接给仓位时挑股票、分权重的不能扫；模型的几项只在用模型打分时有；权重办法用不到的不列。 */
function axisOptions(meta, spec) {
  const sig = spec.signal || {};
  const direct = sig.code && /^\s*def\s+weights\s*\(/m.test(sig.code) && !/^\s*def\s+score\s*\(/m.test(sig.code);
  const out = [];
  for (const k of Object.keys(sig.params || {})) if (isNum(sig.params[k])) out.push([`params.${k}`, axisLabel(meta, `params.${k}`, spec)]);
  for (const [name, label] of Object.entries((meta || {}).sweep_axes || {})) {
    if (direct && NOT_FOR_WEIGHTS.has(name)) continue;
    if (name.startsWith("signal.") && sig.kind !== "model") continue;
    const w = spec.weighting || "equal";
    if ((name === "lookback" || name === "max_weight") && w === "equal") continue;
    if (name === "risk_aversion" && w !== "mean_variance") continue;
    out.push([name, label]);
  }
  return out;
}

function parseValues(text, label) {
  const parts = String(text || "").split(/[\s,，、]+/).filter(Boolean);
  if (!parts.length) throw new Error(`${label}：写几个值，用逗号或空格隔开`);
  const vals = parts.map(Number);
  if (vals.some((v) => !Number.isFinite(v))) throw new Error(`${label}：值要是数`);
  return [...new Set(vals)].sort((a, b) => a - b);
}

/** 扫哪几个参数（最多两个），每个写几个值。底换了调 setBase(spec)。read() 返回 [{name, values}]。 */
class AxesEditor {
  constructor(ctx, { key, optional = false, limit = 100, onChange = null }) {
    this.ctx = ctx;
    this.key = key;
    this.optional = optional;
    this.limit = limit;
    this.onChange = onChange;
    this.saved = recall(`axes-${key}`, null);
    this.rows = [];
    this.base = null;
    this.options = [];
    this.list = h("div", { class: "q-axes" });
    this.addBtn = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => { this.add(); this.sync(); } }, icon("plus"), "加一个参数");
    this.count = h("p", { class: "q-field-hint" });
    this.el = h("div", { class: "q-sig-editor" }, this.list, h("div", { class: "q-row" }, this.addBtn), this.count);
  }

  setBase(spec) {
    this.base = spec;
    this.options = axisOptions(this.ctx.meta(), spec);
    const known = (n) => this.options.some(([o]) => o === n);
    if (!this.rows.length && !this.started) {
      this.started = true;
      const sig = spec.signal || {};
      const fallback = this.options.filter(([n]) => n === "hold" || n === "rebalance").map(([n]) => ({ name: n }));
      const firstParam = this.options.find(([n]) => PARAM_AXIS.test(n));
      const init = (this.saved && this.saved.length ? this.saved : (fallback.length ? fallback : (firstParam ? [{ name: firstParam[0] }] : [])))
        .filter((a) => known(a.name));
      if (sig && !this.optional && !init.length && this.options.length) init.push({ name: this.options[0][0] });
      init.forEach((a) => this.add(a.name, a.values ? a.values.join(", ") : null));
    }
    for (const r of this.rows) r.setOptions(this.options);
    this.sync();
  }

  /** 换成给定的底和几个轴（从扫描的一格去做稳健性检查时，用那次扫描的范围）。 */
  setAxes(spec, axes) {
    this.started = true;
    this.base = spec;
    this.options = axisOptions(this.ctx.meta(), spec);
    this.rows.forEach((r) => r.el.remove());
    this.rows = [];
    axes.forEach((a) => this.add(a.name, a.values.join(", ")));
    this.sync();
  }

  add(name = null, values = null) {
    if (this.rows.length >= 2) return;
    const taken = new Set(this.rows.map((r) => r.select.value));
    const pickName = name || (this.options.find(([n]) => !taken.has(n)) || [])[0];
    if (!pickName) return;
    const select = selectInput(this.options, pickName);
    const input = h("input", { class: "input q-mono", type: "text", inputmode: "decimal", spellcheck: "false", autocomplete: "off", "aria-label": "取哪几个值" });
    const row = { select, input };
    const fillAround = () => { input.value = around(currentValue(this.base || {}, select.value)).join(", "); };
    input.value = values || "";
    if (!input.value) fillAround();
    const del = h("button", { class: "icon-btn", type: "button", "aria-label": "去掉这个参数", onClick: () => {
      this.rows = this.rows.filter((r) => r !== row);
      row.el.remove();
      this.sync();
    } }, icon("close"));
    const hint = h("span", { class: "q-axis-now hint" });
    row.hint = hint;
    row.setOptions = (opts) => {
      const cur = select.value;
      fill(select, ...opts.map(([v, t]) => h("option", { value: v }, t)));
      if (opts.some(([v]) => v === cur)) select.value = cur;
    };
    select.addEventListener("change", () => { fillAround(); this.sync(); });
    input.addEventListener("input", () => this.sync());
    row.el = h("div", { class: "q-axis" }, h("span", { class: "q-axis-k hint" }, this.rows.length === 0 ? "横轴" : "纵轴"), select, input, del, hint);
    this.rows.push(row);
    this.list.append(row.el);
  }

  sync() {
    this.rows.forEach((r, i) => {
      r.el.querySelector(".q-axis-k").textContent = i === 0 ? "横轴" : "纵轴";
      const now = this.base ? currentValue(this.base, r.select.value) : undefined;
      r.hint.textContent = isNum(now) ? `现在是 ${now}` : "";
    });
    this.addBtn.hidden = this.rows.length >= 2 || this.rows.length >= this.options.length;
    let n = 1;
    let bad = false;
    for (const r of this.rows) {
      try { n *= parseValues(r.input.value, "").length; } catch (e) { bad = true; }
    }
    this.count.textContent = !this.rows.length
      ? (this.optional ? "没给参数：只用当前这组" : "至少加一个参数")
      : bad ? "有的值写得不对（要是数，用逗号隔开）" : `一共 ${n} 组（最多 ${this.limit} 组）`;
    this.count.classList.toggle("q-row-msg", bad || n > this.limit);
    if (this.onChange) this.onChange();
  }

  read() {
    const out = this.rows.map((r) => ({ name: r.select.value, values: parseValues(r.input.value, axisLabel(this.ctx.meta(), r.select.value, this.base)) }));
    if (out.length === 2 && out[0].name === out[1].name) throw new Error("两个轴不能是同一个参数");
    remember(`axes-${this.key}`, out);
    return out;
  }
}

// ---------------------------------------------------------------- 这一栏 ----
export class CheckPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.sub = "sweep";
    this.bt = null;
    this.baseSpec = null;
    this.baseText = h("p", { class: "q-base-text" });
    this.baseMsg = h("div", { class: "q-slot" });
    this.subSeg = segmented(SUBS, this.sub, (v) => ctx.go(`check/${v}`), "扫描与验证");
    this.forms = {};
    this.results = {};
    this.views = {};                         // 每个子栏画好的结果（切回来直接换上）
    this.charts = {};
    this.stale = new Set();                  // 换过深浅色、还没重画图的子栏
    this.runIds = {};
    this.tasks = {};
    for (const [id] of SUBS) {
      this.tasks[id] = new TaskBox({ onResult: (r, job) => this.showResult(id, r, job.id) });
      this.results[id] = null;
    }
    this.metric = selectInput(Object.entries((ctx.meta() || {}).sweep_metrics || { sharpe: "夏普" }), recall("check-metric", "sharpe"));
    this.walkMetric = selectInput(Object.entries((ctx.meta() || {}).sweep_metrics || { sharpe: "夏普" }), recall("walk-metric", "sharpe"));
    const w = recall("walk-days", {}) || {};
    this.train = numInput(w.train_days ?? 500, { step: 1, min: 60, max: 3000 });
    this.test = numInput(w.test_days ?? 120, { step: 1, min: 20, max: 1000 });
    this.anchored = h("input", { type: "checkbox", checked: Boolean(w.anchored) });
    const r = recall("robust-days", {}) || {};
    this.rTrain = numInput(r.train_days ?? "", { step: 1, min: 60, max: 3000, placeholder: "500" });
    this.rTest = numInput(r.test_days ?? "", { step: 1, min: 20, max: 1000, placeholder: "自动" });
    this.axes = {
      sweep: new AxesEditor(ctx, { key: "sweep", limit: LIMITS.sweep }),
      walk: new AxesEditor(ctx, { key: "walk", optional: true, limit: LIMITS.walk }),
      robust: new AxesEditor(ctx, { key: "robust", optional: true, limit: LIMITS.robust }),
    };
    const runBtn = (id, label) => h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run(id) }, icon("forward"), label);
    this.forms.sweep = h("div", { class: "q-form q-form-sep" },
      h("span", { class: "q-sub" }, "扫哪几个参数"), this.axes.sweep.el,
      h("div", { class: "q-fields" }, field("按什么指标画", this.metric)),
      h("p", { class: "hint" }, "每一组都完整回测一遍（同样的成本、规矩、区间），每一组都记进这个策略「试过的组数」。最好的那格是在同一段数据上挑的，要知道它在没挑过的数据上怎样，看滚动验证或者留出期。"),
      h("div", { class: "q-row" }, runBtn("sweep", "扫描")));
    this.forms.walk = h("div", { class: "q-form q-form-sep" },
      h("span", { class: "q-sub" }, "每段在哪几组里挑（不加 = 只用当前这组）"), this.axes.walk.el,
      h("div", { class: "q-fields" }, field("按什么挑", this.walkMetric), field("训练段（交易日）", this.train), field("检验段（交易日）", this.test)),
      h("label", { class: "check" }, this.anchored, "训练段起点不动（越来越长），不勾就整段往后挪"),
      h("div", { class: "q-row" }, runBtn("walk", "滚动验证")));
    this.forms.robust = h("div", { class: "q-form q-form-sep" },
      h("span", { class: "q-sub" }, "扫描范围（不加 = 以当前值为中心上下各一档；要包含当前这组）"), this.axes.robust.el,
      h("div", { class: "q-fields" }, field("训练段（交易日）", this.rTrain), field("检验段（交易日）", this.rTest, "空着 = 120 和调仓间隔两倍里大的那个")),
      this.rulesBox(),
      h("div", { class: "q-row" }, runBtn("robust", "检查")));
    this.formSlot = h("div", { class: "q-slot" });
    this.taskSlot = h("div", { class: "q-slot" });
    this.msg = h("div", { class: "q-slot" });
    this.resultSlot = h("div", { class: "q-slot q-result-slot" });
    const edit = h("button", { class: "btn btn-small", type: "button", onClick: () => ctx.go("backtest") }, icon("pencil"), "去「策略回测」改");
    this.form = panel("扫描与验证", { aside: "拿「策略回测」里填的那组当底" },
      h("div", { class: "q-form" }, h("div", { class: "q-base" }, h("span", { class: "q-sub" }, "底的那组"), this.baseText, h("div", { class: "q-row" }, edit)), this.baseMsg,
        h("div", { class: "q-row" }, this.subSeg.el)),
      this.formSlot, this.taskSlot, this.msg);
    this.none = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" }, this.none,
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.form), h("div", { class: "q-main" }, this.resultSlot)));
  }

  /** 稳健性检查的八项及格线（meta.robust_checks），跑之前就列出来。 */
  rulesBox() {
    const rules = (this.ctx.meta() || {}).robust_checks || {};
    const items = Object.values(rules);
    if (!items.length) return null;
    return h("details", { class: "q-doc" }, h("summary", {}, `八项及格线（事先定好，照 Talyx）`),
      h("ul", { class: "q-explain q-rules" }, ...items.map((c) => h("li", {}, h("b", {}, c.name), `：${c.need}。${c.meaning}`))));
  }

  async show(sub) {
    this.sub = SUBS.some(([id]) => id === sub) ? sub : "sweep";
    this.subSeg.set(this.sub);
    fill(this.none, this.ctx.stored().length ? null : noPools(this.ctx.go));
    fill(this.formSlot, this.forms[this.sub]);
    fill(this.taskSlot, this.tasks[this.sub].el);
    fill(this.msg);
    await this.readBase();
    this.paintResult();
    attachRunning(this.tasks[this.sub], [this.sub]);
  }

  async readBase() {
    fill(this.baseMsg);
    try {
      this.bt = this.bt || await this.ctx.load("backtest");
      this.baseSpec = this.bt.readSpec();
      this.baseText.textContent = this.bt.describe();
      for (const ed of Object.values(this.axes)) ed.setBase(this.baseSpec);
    } catch (e) {
      this.baseSpec = null;
      this.baseText.textContent = "「策略回测」里还没填好。";
      fill(this.baseMsg, errorView(e));
    }
  }

  paintResult() {
    const view = this.views[this.sub];
    if (view) {
      swap(this.resultSlot, view);
      if (this.stale.delete(this.sub) && this.charts[this.sub]) this.charts[this.sub].redraw();
      this.status();
      return;
    }
    const r = this.results[this.sub];
    if (!r) {
      fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({
        title: "还没有结果",
        text: {
          sweep: "选一两个参数、每个写几个值，点「扫描」。每一格是一组参数的完整回测，颜色越深这个指标越好；点一格看那组的数，或者拿它去回测、做稳健性检查。",
          walk: "把整段切成「训练段 + 检验段」往后挪：每段在训练段里挑最好的一组，拿到检验段上跑。检验段的数都是挑参数时没看过的。",
          robust: "八项检查：留出期、滚动验证、邻近参数、不在边上、成本翻倍、打乱交易顺序、最好的五只、按试过的组数折算夏普。及格线事先定好，只给过没过和数值。",
        }[this.sub],
        action: { label: "看上一次的结果", onClick: () => this.openLast() },
      })));
      this.ctx.setStatus(null);
      return;
    }
    this.status();
  }

  /** 这个子页最近的一次（运行记录里，先找同一个池的）：底、范围、设置填回表单（loadRun），结果画出来。和别的栏"看上一次的结果"一样。 */
  async openLast() {
    const kind = this.sub;
    try {
      const cur = this.ctx.pool ? this.ctx.pool() : null;      // 当前的股票池（对象）
      const run = (cur && await lastRun(kind, cur.id)) || await lastRun(kind);
      if (!run) {
        if (kind === this.sub && !this.results[kind]) {
          fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({ title: "还没有做过这一项", text: "运行记录里还没有这一类。" })));
        }
        return;
      }
      const full = await qa.run(run.id);
      if (!full.result) return;
      await this.loadRun(kind, full.spec, full.result);
      this.showResult(kind, full.result, full.id);
    } catch (e) {
      if (kind === this.sub) fill(this.resultSlot, errorView(e, () => this.openLast()));
    }
  }

  async run(id) {
    fill(this.msg);
    await this.readBase();
    if (!this.baseSpec) return;
    let body;
    try {
      const axes = this.axes[id].read();
      if (id === "sweep") {
        if (!axes.length) throw new Error("至少加一个参数");
        remember("check-metric", this.metric.value);
        body = { base: this.baseSpec, axes, metric: this.metric.value };
      } else if (id === "walk") {
        const days = { train_days: readNum(this.train), test_days: readNum(this.test), anchored: this.anchored.checked };
        remember("walk-days", days);
        remember("walk-metric", this.walkMetric.value);
        body = { base: this.baseSpec, axes, metric: this.walkMetric.value, ...days };
      } else {
        const days = { train_days: readNum(this.rTrain), test_days: readNum(this.rTest) };
        remember("robust-days", days);
        body = { base: this.baseSpec, ...(axes.length ? { axes } : {}), ...days };
      }
    } catch (e) {
      fill(this.msg, errorView(e));
      return;
    }
    for (const k of Object.keys(body)) if (body[k] === undefined) delete body[k];
    await this.tasks[id].run(() => qa[id](body));
  }

  /** 从扫描的一格去做稳健性检查：底换成那一格的参数，扫描范围用这次扫描的。 */
  robustFrom(spec, axes) {
    this.bt.loadSpec(spec);
    this.axes.robust.setAxes(spec, axes);
    this.ctx.go("check/robust");
  }

  /** 运行记录里看一次扫描、滚动验证、稳健性检查：画法和这里一样，图另起一组（不碰这一栏自己的）。返回 { el, charts }。 */
  async viewFor(kind, r) {
    this.bt = this.bt || await this.ctx.load("backtest");
    const charts = new Charts();
    const el = kind === "sweep" ? this.sweepView(r) : kind === "walk" ? this.walkView(r, charts) : this.robustView(r, charts);
    return { el, charts };
  }

  /** 换成一次运行的规格（运行记录"拿去再算"）：底填回「策略回测」，范围和设置填回那个子栏。
   *  扫描、滚动验证的规格是 {base, axes, metric, …}；稳健性检查的规格就是底，范围看结果里的 axes（given_axes 时才是给过的）。 */
  async loadRun(kind, spec, result = {}) {
    this.bt = this.bt || await this.ctx.load("backtest");
    const base = kind === "robust" ? spec : spec.base;
    if (base) this.bt.loadSpec(base);
    let now = base;
    try { now = this.bt.readSpec(); } catch (e) { /* 表单没填好时按原来的规格算"现在是" */ }
    const axes = kind === "robust" ? (result.given_axes ? result.axes : null) : spec.axes;
    if (axes && axes.length) this.axes[kind].setAxes(now, axes.map((a) => ({ name: a.name, values: a.values })));
    if (kind === "sweep" && spec.metric) this.metric.value = spec.metric;
    if (kind === "walk") {
      if (spec.metric) this.walkMetric.value = spec.metric;
      if (spec.train_days) this.train.value = spec.train_days;
      if (spec.test_days) this.test.value = spec.test_days;
      this.anchored.checked = Boolean(spec.anchored);
    }
  }

  showResult(id, r, runId) {
    if (this.charts[id]) this.charts[id].clear();
    this.charts[id] = new Charts();
    this.results[id] = r;
    this.runIds[id] = runId;
    this.stale.delete(id);
    this.views[id] = id === "sweep" ? this.sweepView(r) : id === "walk" ? this.walkView(r, this.charts[id]) : this.robustView(r, this.charts[id]);
    if (id !== this.sub) return;
    swap(this.resultSlot, this.views[id]);
    this.status();
    this.ctx.changed();
  }

  sweepView(r) {
    const meta = this.ctx.meta();
    const spec = r.spec || {};
    const base = spec.base || {};
    const axes = r.axes || [];
    const xs = axes[0] ? axes[0].values : [];
    const ys = axes[1] ? axes[1].values : [""];
    const fmt = fmtMetric(r.metric);
    const cellAt = (x, y) => (r.cells || []).find((c) => c.pos[0] === x && (axes[1] ? c.pos[1] === y : true));
    const detail = h("div", { class: "q-slot" });
    const pick = (x, y) => {
      const c = cellAt(x, y);
      if (!c) return;
      let s = base;
      for (const [k, v] of Object.entries(c.values || {})) s = withValue(s, k, v);
      const m = c.metrics || {};
      const what = Object.entries(c.values || {}).map(([k, v]) => `${axisLabel(meta, k, base)} ${v}`).join("、");
      fill(detail, panel(`这一格：${what}`, { aside: c.error ? "这一组没算出来" : "完整回测的几个数" },
        c.error ? h("div", { class: "error-box" }, h("p", {}, c.error)) : metrics([
          { k: "夏普", v: fx(m.sharpe, 2), s: `索提诺 ${fx(m.sortino, 2)}` },
          { k: "年化", v: ret(m.annual_return), s: `总收益 ${spct(m.total_return, 0)}` },
          { k: "最大回撤", v: spct(m.max_drawdown), s: `卡玛 ${fx(m.calmar, 2)}` },
          { k: "委托 / 交易", v: `${int(m.orders)} / ${int(m.trades)}` },
        ]),
        h("div", { class: "q-pad q-row" },
          h("button", { class: "btn btn-small", type: "button", onClick: () => { this.bt.loadSpec(s); this.ctx.go("backtest"); } }, icon("backtest"), "用这组回测"),
          h("button", { class: "btn btn-small", type: "button", onClick: () => this.robustFrom(s, axes) }, icon("check"), "拿这组做稳健性检查（用这次的扫描范围）"))));
    };
    const best = r.best || null;
    const grid = (r.grid || []).length ? r.grid : [[]];
    const head = panel(`参数扫描：${r.metric_name || r.metric}`, { aside: dataLine(r, this.ctx) },
      h("div", { class: "q-pad" },
        h("p", { class: "q-setting-line" }, `${(r.cells || []).length} 组 · ${axes.map((a) => `${a.label} ${a.values.join(" / ")}`).join(" × ")}`),
        best ? h("p", { class: "hint" }, `最好的一格：${Object.entries(best.values || {}).map(([k, v]) => `${axisLabel(meta, k, base)} ${v}`).join("、")}，${r.metric_name} ${fmt(best.value)}（描橙线的那格）。点格子看那一组。`) : null,
        holdoutLine(r.holdout)),
      lookaheadBox(r),
      h("div", { class: "q-pad" }, heatmap({ xs, ys, grid, xName: axes[0] ? axes[0].label : "", yName: axes[1] ? axes[1].label : "",
        format: fmt, best: best ? [best.pos[0], axes[1] ? best.pos[1] : 0] : null, higherIsBetter: true,
        onPick: (x, y) => pick(x, y), caption: "参数扫描的热力图" })));
    const foot = r.notes && r.notes.length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(r.notes))) : null;
    return h("div", { class: "q-result" }, head, detail, foot);
  }

  walkView(r, charts) {
    const meta = this.ctx.meta();
    const base = (r.spec || {}).base || {};
    const rule = ((meta || {}).robust_checks || {}).walk || {};
    const o = r.oos_summary || {};
    const b = r.bench_summary || {};
    const oos = r.oos || {};
    const pickedText = (p) => Object.entries(p || {}).map(([k, v]) => `${axisLabel(meta, k, base)} ${v}`).join("、") || "当前这组";
    const head = panel("滚动验证", { aside: dataLine(r, this.ctx) },
      h("div", { class: "q-pad" },
        h("p", { class: "q-setting-line" }, `${(r.folds || []).length} 段 · 训练 ${(r.spec || {}).train_days} 天、检验 ${(r.spec || {}).test_days} 天 · ${(r.spec || {}).anchored ? "训练段起点不动" : "整段往后挪"}`),
        holdoutLine(r.holdout)),
      lookaheadBox(r),
      metrics([
        { k: "效率", v: fx(r.efficiency, 2), s: rule.need ? `及格线：${rule.need}` : "检验段 ÷ 挑的时候", cls: isNum(r.efficiency) && isNum(rule.value) && r.efficiency < rule.value ? "is-watch" : "" },
        { k: "挑的时候（训练段）", v: fx(r.mean_picked, 2), s: "挑中那组在训练段的平均" },
        { k: "检验段", v: fx(r.mean_oos, 2), s: "同一组拿到检验段上的平均" },
        { k: "样本外年化", v: ret(o.annual_return), s: `买入持有 ${spct(b.annual_return)}` },
        { k: "样本外夏普", v: fx(o.sharpe, 2), s: `买入持有 ${fx(b.sharpe, 2)}` },
        { k: "样本外最大回撤", v: spct(o.max_drawdown), s: `买入持有 ${spct(b.max_drawdown)}` },
      ]),
      r.picked_fail ? h("div", { class: "notice-box" }, h("p", {}, "挑的时候平均夏普不大于 0：在训练段里就没有像样的一组，效率没有意义。")) : null);
    const chart = (oos.dates || []).length ? panel("接起来的样本外净值", { aside: "只由检验段组成；每段从现金开始，基准是每段开头买入持有" },
      h("div", { class: "q-pad" }, charts.add(lineChart({ dates: oos.dates, scale: "mult", label: "样本外净值",
        lines: [{ label: "策略（样本外）", values: oos.strategy }, { label: "买入持有", values: oos.buy_hold, muted: true }] })))) : null;
    const folds = (r.folds || []).length ? panel("每一段", { aside: "挑中的那组、它在训练段和检验段的夏普" },
      table([
        { label: "训练段", get: (f) => `${f.train[0]} ~ ${f.train[1]}`, cls: "text" },
        { label: "检验段", get: (f) => `${f.test[0]} ~ ${f.test[1]}`, cls: "text" },
        { label: "挑中", get: (f) => pickedText(f.picked), cls: "text" },
        { label: "训练段夏普", get: (f) => fx(f.sharpe_picked, 2) },
        { label: "检验段夏普", get: (f) => fx(f.sharpe_oos, 2) },
        { label: "检验段收益", get: (f) => ret(f.return_oos, 1) },
        { label: "买入持有", get: (f) => ret(f.bench_oos, 1) },
        { label: "交易", get: (f) => int(f.trades_oos) },
      ], r.folds.slice().reverse(), { limit: 12, caption: "每一段，新的在上" })) : null;
    const foot = r.notes && r.notes.length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(r.notes))) : null;
    return h("div", { class: "q-result" }, head, chart, folds, foot);
  }

  robustView(r, charts) {
    const t = r.tally || {};
    const base = r.base || {};
    const head = panel("稳健性检查", { aside: dataLine(r, this.ctx) },
      h("div", { class: "q-pad" },
        h("p", { class: "q-setting-line" }, `过 ${t.pass || 0} 项 · 没过 ${t.fail || 0} 项 · 没跑 ${t.notrun || 0} 项`),
        h("p", { class: "hint" }, "及格线是事先定好的；都过了也只说明在这几项上没露出毛病，不说明以后能赚钱。"),
        holdoutLine(r.holdout)),
      lookaheadBox(r),
      checksTable(r.checks || []),
      metrics([
        { k: "这组的夏普", v: fx(base.sharpe, 2), s: `年化 ${spct(base.annual_return)}` },
        { k: "最大回撤", v: spct(base.max_drawdown), s: `卡玛 ${fx(base.calmar, 2)}` },
        { k: "委托 / 交易", v: `${int(base.orders)} / ${int(base.trades)}` },
      ]));
    const sw = r.sweep;
    const sweep = sw && (sw.axes || []).length ? panel("扫描（检查用的范围）", { aside: r.given_axes ? "用的是你给的范围；描橙线的是这组" : "没给范围：以当前值为中心上下各一档；描橙线的是这组" },
      h("div", { class: "q-pad" }, heatmap({ xs: sw.axes[0].values, ys: sw.axes[1] ? sw.axes[1].values : [""], grid: (sw.grid || []).length ? sw.grid : [[]],
        xName: sw.axes[0].label, yName: sw.axes[1] ? sw.axes[1].label : "", format: fmtMetric(sw.metric),
        best: r.pos ? [r.pos[0], sw.axes[1] ? r.pos[1] : 0] : null, caption: "检查用的扫描" }))) : null;
    const wk = r.walk || {};
    const walk = (wk.oos || {}).dates ? panel("滚动验证（检查用的）", { aside: `效率 ${fx(wk.efficiency, 2)} · 检验段平均夏普 ${fx(wk.mean_oos, 2)}，挑的时候 ${fx(wk.mean_picked, 2)}` },
      h("div", { class: "q-pad" }, charts.add(lineChart({ dates: wk.oos.dates, scale: "mult", height: 200, label: "样本外净值",
        lines: [{ label: "策略（样本外）", values: wk.oos.strategy }, { label: "买入持有", values: wk.oos.buy_hold, muted: true }] })))) : null;
    const c = r.costs || {};
    const s = r.shuffle || {};
    const tp = r.top || {};
    const d = r.deflated || {};
    const numbers = panel("几项的数", { aside: "每一项是怎么算的写在上面各项的小字里" },
      kv([
        ["成本翻倍后的夏普", isNum(c.doubled) ? `${fx(c.doubled, 2)}（原来 ${fx(c.base, 2)}）` : null],
        ["实际顺序的回撤", isNum(s.actual) ? spct(s.actual) : null],
        ["打乱 95% 不超过", isNum(s.p95) ? `${spct(s.p95)}（${s.shuffles} 次，种子 ${s.seed}，${s.trades} 笔）` : null],
        ["最好五只占净利润", isNum(tp.by_name) ? `${pct(tp.by_name, 0)}（按单笔 ${pct(tp.by_trade, 0)}，共 ${tp.names} 只）` : null],
        ["真实夏普大于 0 的概率", isNum(d.probability) ? `${pct(d.probability, 0)}（试过 ${d.tries} 组）` : null],
        ["每期夏普 / 偏度 / 峰度", isNum(d.per_period) ? `${fx(d.per_period, 4)} / ${fx(d.skew, 2)} / ${fx(d.kurtosis, 2)}` : null],
      ], { long: true }));
    const foot = r.notes && r.notes.length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(r.notes))) : null;
    return h("div", { class: "q-result" }, head, sweep, walk, numbers, foot);
  }

  status() {
    const r = this.results[this.sub];
    if (!r) return;
    if (this.sub === "sweep") {
      const b = r.best || {};
      this.ctx.setStatus(`${(r.cells || []).length} 组 · 最好的 ${r.metric_name} ${fmtMetric(r.metric)(b.value)}`);
    } else if (this.sub === "walk") {
      this.ctx.setStatus(`效率 ${fx(r.efficiency, 2)} · 检验段夏普 ${fx(r.mean_oos, 2)} · 样本外年化 ${spct((r.oos_summary || {}).annual_return)}`);
    } else {
      const t = r.tally || {};
      this.ctx.setStatus(`过 ${t.pass || 0} · 没过 ${t.fail || 0} · 没跑 ${t.notrun || 0}`);
    }
  }

  context() {
    const r = this.results[this.sub];
    const name = (SUBS.find(([id]) => id === this.sub) || [])[1];
    if (!r) return { label: `研究 · ${name}`, text: `研究 · ${name}：还没有结果` };
    let text;
    if (this.sub === "sweep") {
      const b = r.best || {};
      text = `研究 · 参数扫描（${(r.data || {}).pool}，${(r.cells || []).length} 组，指标 ${r.metric_name}）：最好的一格 ` +
        `${Object.entries(b.values || {}).map(([k, v]) => `${k}=${v}`).join("、")}，${r.metric_name} ${fmtMetric(r.metric)(b.value)}；在同一段数据上挑出来的，不代表以后。`;
    } else if (this.sub === "walk") {
      text = `研究 · 滚动验证（${(r.data || {}).pool}，${(r.folds || []).length} 段）：效率 ${fx(r.efficiency, 2)}，检验段平均夏普 ${fx(r.mean_oos, 2)}，` +
        `挑的时候 ${fx(r.mean_picked, 2)}；样本外夏普 ${fx((r.oos_summary || {}).sharpe, 2)}，买入持有 ${fx((r.bench_summary || {}).sharpe, 2)}。`;
    } else {
      text = `研究 · 稳健性检查（${(r.data || {}).pool}）：` + (r.checks || []).map((c) => `${c.name}${{ pass: "过", fail: "没过", notrun: "没跑" }[c.state] || ""}`).join("、") + "。";
    }
    return { label: `研究 · ${name}`, text: `${text}按规则在历史数据上算的，不是推荐。`.slice(0, 600) };
  }

  /** 换深浅色：眼前这个子栏的图马上重画，别的切回来时再画（不在页面上的图画不出来）。 */
  retheme() {
    for (const id of Object.keys(this.charts)) {
      if (id === this.sub) this.charts[id].redraw();
      else this.stale.add(id);
    }
  }
}
