// 回测：单个策略、多策略对比、参数寻优、强化学习。表单由后端的策略清单动态生成。

import { api } from "../api.js";
import { backtestView, compareView, optimizeView, rlView, sweepCharts, symbolSearch } from "../cards.js";
import { emptyState, errorBox, fmtAgo, fmtPct, fill, h, haptic, isNum, loading, pageHead, reducedMotion, swap, tabRow, toast } from "../ui.js";

const RANGES = [["1", "近 1 年"], ["3", "近 3 年"], ["5", "近 5 年"], ["10", "近 10 年"], ["custom", "自定义"]];
const KIND_NAME = { backtest: "回测", compare: "对比", optimize: "寻优", rl: "强化学习" };
const MODE_NAME = { single: "单个策略", compare: "策略对比", optimize: "参数寻优", rl: "强化学习" };
const TEST_SHARE = [["0.8", "最后 20%"], ["0.7", "最后 30%"], ["0.6", "最后 40%"]];

function isoYearsAgo(years) {
  const d = new Date();
  d.setFullYear(d.getFullYear() - years);
  return d.toISOString().slice(0, 10);
}

export class BacktestView {
  constructor(app) {
    this.app = app;
    this.mode = "single";
    this.symbol = "";
    this.symbolName = "";
    this.strategies = [];
    this.strategy = "ma_cross";
    this.range = "3";
    this.rlRange = "10";          // 强化学习需要更长的训练样本
    this.rlPreset = null;         // 没选过就用后端标了 default 的方案
    this.rlPresets = [];
    this.rlCustom = null;         // 自定义奖惩：旋钮的说明和范围
    this.rlReward = null;         // 自定义奖惩：当前填的值
    this.rlBase = null;           // 自定义奖惩是从哪个方案的数值出发的
    this.shownId = null;

    this.form = h("form", { class: "panel bt-form", onSubmit: (e) => { e.preventDefault(); this.run(); } });
    this.result = h("div", { class: "bt-result" });
    this.recent = h("div", {});
    const modes = tabRow(Object.entries(MODE_NAME), this.mode, (m) => { this.mode = m; this.renderForm(); this.app.contextChanged(); }, "回测方式");
    this.modeSeg = modes;
    const head = pageHead({ title: "回测", tabs: modes.el });
    head.intro.append(h("p", { class: "lede" }, "策略是纪律，不是预测：回测只说明一条规则放在过去的行情里会怎样，不代表以后。"));
    this.el = h("section", { class: "view view-backtest" },
      head.bar, head.intro,
      h("div", { class: "bt-cols" }, this.form, h("div", {}, this.result, this.recent)));
  }

  async show(artifactId) {
    if (!this.strategies.length) {
      fill(this.form, loading());
      try {
        const data = await api.strategies();
        this.strategies = data.strategies;
        this.exprHelp = data.expression_help;
        this.rlPresets = data.rl_presets || [];
        this.rlCustom = data.rl_custom || null;
      } catch (e) {
        fill(this.form, errorBox(e.message, () => this.show(artifactId)));
        return;
      }
      this.renderForm();
    }
    if (artifactId && artifactId !== this.shownId) {
      if (await this.openArtifact(artifactId)) this.revealResult(false);
    } else if (!artifactId && !this.shownId) this.renderIntro();
    this.loadRecent();
  }

  hide() {}

  /** 助手的上下文（registry.js 的约定）：打开着结果时是这次结果的要点和编号；还没有结果时是表单上选的股票和方式。 */
  context() {
    const d = this.data;
    if (!d) {
      if (!this.symbol) return null;
      const spec = this.mode === "rl" ? null : this.spec(this.strategy);
      const label = `回测 · ${this.symbolName || this.symbol}`;
      return { label, text: `${label}；还没算，表单上选的是「${MODE_NAME[this.mode]}」${spec ? `、策略「${spec.title}」` : ""}` };
    }
    const kind = d.type || d.artifact_kind;
    const pct = (v) => (isNum(v) ? fmtPct(v) : "--");
    const who = d.name ? `${d.name} ${d.symbol}` : d.symbol || (d.rows && d.rows[0] ? `${d.rows[0].name || ""} ${d.rows[0].symbol || ""}`.trim() : "");
    const span = (p) => (p ? `${p.start} 至 ${p.end}` : null);
    let label;
    let facts = [];
    if (kind === "rl") {
      label = `强化学习 · ${who}${d.preset ? ` · ${d.preset.title}` : ""}`;
      const te = d.vote && d.vote.test;
      facts = [span(d.test_period) && `测试期 ${span(d.test_period)}`,
        te && `测试期收益 ${pct(te.total_return_pct)}（买入持有 ${pct(te.benchmark_return_pct)}）`,
        d.random && isNum(d.random.beat_pct) && `跑赢 ${d.random.beat_pct}% 的随机猴子`];
    } else if (kind === "compare") {
      label = `策略对比 · ${who}`;
      facts = [span(d.period), ...(d.rows || []).slice(0, 8).map((r) => `${r.label} 总收益 ${pct(r.total_return_pct)}、最大回撤 ${isNum(r.max_drawdown_pct) ? `${r.max_drawdown_pct}%` : "--"}`)];
    } else if (kind === "optimize") {
      label = `参数寻优 · ${who}${d.strategy && d.strategy.title ? ` · ${d.strategy.title}` : ""}`;
      const best = (d.rows || [])[0];
      facts = [span(d.in_sample_period) && `样本内 ${span(d.in_sample_period)}`, span(d.out_of_sample_period) && `样本外 ${span(d.out_of_sample_period)}`,
        best && `排第一的参数 ${Object.entries(best.params).map(([k, v]) => `${k}=${v}`).join("，")}：样本内 ${pct(best.in_sample.total_return_pct)}，样本外 ${pct(best.out_of_sample.total_return_pct)}`];
    } else {
      const m = d.metrics || {};
      label = `回测 · ${who}${d.label ? ` · ${d.label}` : ""}`;
      facts = [span(d.period), `总收益 ${pct(m.total_return_pct)}（买入持有 ${pct(m.benchmark && m.benchmark.total_return_pct)}）`,
        isNum(m.max_drawdown_pct) && `最大回撤 ${m.max_drawdown_pct}%`, isNum(m.sharpe) && `夏普 ${m.sharpe.toFixed(2)}`,
        isNum(m.trades) && `交易 ${m.trades} 次`];
    }
    return { label, text: [label, ...facts.filter(Boolean), d.id ? `结果编号 ${d.id}` : null].filter(Boolean).join("；") };
  }

  /** 从别处带着股票（和策略）过来：行情详情的「回测这只股票」、「从这里开始」。 */
  prefill(symbol, name, strategy) {
    this.symbol = symbol;
    this.symbolName = name || symbol;
    if (strategy) this.strategy = strategy;
    this.mode = "single";
    this.modeSeg.set("single");
    if (this.strategies.length) this.renderForm();
  }

  spec(name) {
    return this.strategies.find((s) => s.name === name);
  }

  // ---------------------------------------------------------------- 表单 ----
  renderForm() {
    const search = symbolSearch({ placeholder: "股票：名称、代码或拼音", value: this.symbolName,
      onPick: (r, input) => { this.symbol = r.symbol; this.symbolName = r.typed ? r.symbol : `${r.name} ${r.symbol}`; input.value = this.symbolName; } });
    search.input.addEventListener("input", () => { this.symbol = search.input.value.trim(); this.symbolName = this.symbol; });
    search.el.style.maxWidth = "none";
    const parts = [h("label", { class: "field" }, h("span", {}, "标的"), search.el)];
    if (this.mode === "rl") {
      this.renderRlForm(parts);
      return;
    }

    const selectable = this.strategies.filter((s) => this.mode !== "optimize" || !["buy_hold", "custom"].includes(s.name));
    if (!selectable.some((s) => s.name === this.strategy)) this.strategy = selectable[0].name;

    if (this.mode === "compare") {
      this.variantBoxes = this.strategies.filter((s) => s.name !== "custom").map((s) => {
        const box = h("input", { type: "checkbox", value: s.name, checked: ["buy_hold", "ma_cross", "macd", "rsi"].includes(s.name) });
        return h("label", { class: "check" }, box, s.title);
      });
      parts.push(h("fieldset", {}, h("legend", {}, "要对比的策略（都用默认参数）"), h("div", { class: "variant-list" }, ...this.variantBoxes)),
        h("p", { class: "hint" }, "想对比不同参数或自定义条件，可以直接告诉助手，例如「对比茅台的 5/20 和 10/60 双均线」。"));
    } else {
      const select = h("select", { class: "select", "aria-label": "策略", onChange: () => { this.strategy = select.value; this.renderForm(); } },
        ...selectable.map((s) => h("option", { value: s.name, selected: s.name === this.strategy }, s.title)));
      const spec = this.spec(this.strategy);
      parts.push(h("label", { class: "field" }, h("span", {}, "策略"), select), h("p", { class: "strategy-desc" }, spec.summary));
      this.paramInputs = {};
      const fields = spec.params.map((p) => this.paramField(p));
      if (fields.length) parts.push(h("div", { class: spec.name === "custom" ? "" : "row2", style: spec.name === "custom" ? { display: "grid", gap: "10px" } : null }, ...fields));
      if (spec.name === "custom" && this.exprHelp) {
        parts.push(h("details", {}, h("summary", {}, "条件怎么写"),
          h("pre", { class: "hint", style: { whiteSpace: "pre-wrap", margin: 0, fontFamily: "inherit" } }, this.exprHelp)));
      }
      if (this.mode === "optimize") {
        parts.push(h("p", { class: "hint" }, "每个参数填几个候选值，用逗号隔开。会先用前 70% 的时间挑参数，再用后 30% 检验。"));
      }
    }

    const start = h("input", { class: "input", type: "date", value: isoYearsAgo(3), "aria-label": "开始日期" });
    const end = h("input", { class: "input", type: "date", value: new Date().toISOString().slice(0, 10), "aria-label": "结束日期" });
    const custom = h("div", { class: "row2", hidden: this.range !== "custom" }, start, end);
    const rangeSel = h("select", { class: "select", "aria-label": "回测区间", onChange: () => { this.range = rangeSel.value; custom.hidden = this.range !== "custom"; } },
      ...RANGES.map(([v, t]) => h("option", { value: v, selected: v === this.range }, t)));
    this.dates = { start, end };
    parts.push(h("label", { class: "field" }, h("span", {}, "回测区间"), rangeSel), custom);

    const num = (ph) => h("input", { class: "input", type: "number", inputmode: "decimal", step: "any", min: "0", placeholder: ph });
    this.extra = { capital: num("自动（约 10 手）"), stop: num("不设"), take: num("不设"), trail: num("不设"), slip: num("0.05"),
      exec: h("select", { class: "select" }, h("option", { value: "next_open" }, "信号次日开盘价"), h("option", { value: "close" }, "信号当日收盘价")) };
    parts.push(h("details", {}, h("summary", {}, "资金、成交与风控"),
      h("div", { style: { display: "grid", gap: "10px" } },
        h("label", { class: "field" }, h("span", {}, "初始资金（该市场本币）"), this.extra.capital),
        h("label", { class: "field" }, h("span", {}, "成交价"), this.extra.exec),
        h("div", { class: "row2" },
          h("label", { class: "field" }, h("span", {}, "止损 %"), this.extra.stop),
          h("label", { class: "field" }, h("span", {}, "止盈 %"), this.extra.take)),
        h("div", { class: "row2" },
          h("label", { class: "field" }, h("span", {}, "移动止损 %"), this.extra.trail),
          h("label", { class: "field" }, h("span", {}, "滑点 %"), this.extra.slip)))));

    this.submitBtn = h("button", { class: "btn btn-primary btn-block", type: "submit" },
      { single: "开始回测", compare: "开始对比", optimize: "开始寻优" }[this.mode]);
    parts.push(this.submitBtn);
    fill(this.form, ...parts);
  }

  /** 强化学习：选奖惩方案（或自己调旋钮）、区间和测试期占比；训练轮数等放在折叠里。 */
  renderRlForm(parts) {
    const presets = this.rlPresets;
    const customSpec = this.rlCustom;
    const options = customSpec ? [...presets, customSpec] : presets;
    const fallback = presets.find((p) => p.default) || presets[0];
    if (!options.some((p) => p.id === this.rlPreset)) this.rlPreset = fallback ? fallback.id : "cyber";
    const desc = h("p", { class: "strategy-desc" });
    const knobBox = h("div", { class: "rl-knobs" });
    this.knobInputs = {};
    const showKnobs = () => {
      const base = presets.find((p) => p.id === this.rlBase);
      const fields = customSpec.knobs.map((k) => {
        const input = k.choices
          ? h("select", { class: "select", "aria-label": k.name, onChange: () => { this.rlReward[k.key] = input.value; } },
            ...k.choices.map(([v, t]) => h("option", { value: String(v), selected: Number(this.rlReward[k.key]) === v }, t)))
          : h("input", { class: "input", type: "number", inputmode: "decimal", step: String(k.step),
            min: String(k.min), max: String(k.max), value: String(this.rlReward[k.key]), "aria-label": k.name,
            onInput: () => { this.rlReward[k.key] = input.value; } });
        this.knobInputs[k.key] = { input, knob: k };
        return h("label", { class: "field" }, h("span", {}, k.name), input);
      });
      fill(knobBox,
        h("div", { class: "rl-knob-grid" }, ...fields),
        h("details", {}, h("summary", {}, "每个旋钮是什么意思"),
          h("dl", { class: "rl-knob-help" }, ...customSpec.knobs.flatMap((k) => [h("dt", {}, k.name), h("dd", {}, k.help)]))),
        base ? h("p", { class: "hint" }, `已按「${base.title}」的数值填好，在这个基础上改。`) : null);
    };
    const showDesc = () => {
      const isCustom = this.rlPreset === "custom";
      knobBox.hidden = !isCustom;
      if (isCustom) {
        fill(desc, "自己定奖惩：赚 1% 奖 1 分是基准，下面几个旋钮决定怎么罚。", h("span", { class: "lesson" }, customSpec.lesson));
        showKnobs();
        return;
      }
      const p = presets.find((x) => x.id === this.rlPreset);
      fill(desc, p ? [p.summary, h("span", { class: "lesson" }, p.lesson)] : "");
    };
    const presetSel = h("select", { class: "select", "aria-label": "训练方案",
      onChange: () => {
        const from = presets.find((p) => p.id === this.rlPreset);
        this.rlPreset = presetSel.value;
        if (this.rlPreset === "custom") {             // 从刚才那个方案的数值出发（只在卖出时结算的规则不能用旋钮表达）
          const base = from && !from.realized ? from : fallback;
          this.rlBase = base.id;
          this.rlReward = { ...base.reward };
        }
        showDesc();
      } },
      ...options.map((p) => h("option", { value: p.id, selected: p.id === this.rlPreset }, p.title)));
    if (this.rlPreset === "custom" && !this.rlReward) {
      this.rlBase = fallback.id;
      this.rlReward = { ...fallback.reward };
    }
    showDesc();

    const start = h("input", { class: "input", type: "date", value: isoYearsAgo(10), "aria-label": "开始日期" });
    const end = h("input", { class: "input", type: "date", value: new Date().toISOString().slice(0, 10), "aria-label": "结束日期" });
    const custom = h("div", { class: "row2", hidden: this.rlRange !== "custom" }, start, end);
    const rangeSel = h("select", { class: "select", "aria-label": "回测区间",
      onChange: () => { this.rlRange = rangeSel.value; custom.hidden = this.rlRange !== "custom"; } },
      ...RANGES.filter(([v]) => v !== "1").map(([v, t]) => h("option", { value: v, selected: v === this.rlRange }, t)));
    const testSel = h("select", { class: "select", "aria-label": "测试期" },
      ...TEST_SHARE.map(([v, t]) => h("option", { value: v, selected: v === "0.7" }, t)));
    const num = (value, attrs = {}) => h("input", { class: "input", type: "number", inputmode: "numeric", step: "1", value, ...attrs });
    this.rl = {
      start, end, test: testSel,
      episodes: num("150", { min: "10", max: "1000" }), monkeys: num("5", { min: "1", max: "15" }), seed: num("7", { min: "0" }),
      capital: h("input", { class: "input", type: "number", inputmode: "decimal", step: "any", min: "0", placeholder: "自动（约 10 手）" }),
      slip: h("input", { class: "input", type: "number", inputmode: "decimal", step: "any", min: "0", placeholder: "0.05" }),
      exec: h("select", { class: "select" }, h("option", { value: "next_open" }, "信号次日开盘价"), h("option", { value: "close" }, "信号当日收盘价")),
    };
    parts.push(
      h("label", { class: "field" }, h("span", {}, "训练方案（怎么奖、怎么罚）"), presetSel), desc, knobBox,
      h("div", { class: "row2" },
        h("label", { class: "field" }, h("span", {}, "回测区间"), rangeSel),
        h("label", { class: "field" }, h("span", {}, "留作测试"), testSel)),
      custom,
      h("p", { class: "hint" }, "猴子在前一段行情里反复练，最后一段它没见过的行情只用来检验。区间越长越好，建议 5 年以上；训练一般几秒钟。"),
      h("details", {}, h("summary", {}, "训练设置"),
        h("div", { style: { display: "grid", gap: "10px" } },
          h("div", { class: "row2" },
            h("label", { class: "field" }, h("span", {}, "训练轮数"), this.rl.episodes),
            h("label", { class: "field" }, h("span", {}, "猴子数量"), this.rl.monkeys)),
          h("label", { class: "field" }, h("span", {}, "随机种子（换一个看结果稳不稳）"), this.rl.seed))),
      h("details", {}, h("summary", {}, "资金与成交"),
        h("div", { style: { display: "grid", gap: "10px" } },
          h("label", { class: "field" }, h("span", {}, "初始资金（该市场本币）"), this.rl.capital),
          h("div", { class: "row2" },
            h("label", { class: "field" }, h("span", {}, "成交价"), this.rl.exec),
            h("label", { class: "field" }, h("span", {}, "滑点 %"), this.rl.slip)))));
    this.submitBtn = h("button", { class: "btn btn-primary btn-block", type: "submit" }, "开始训练");
    parts.push(this.submitBtn);
    fill(this.form, ...parts);
  }

  rlArgs() {
    const n = (el) => (el.value.trim() === "" ? undefined : Number(el.value));
    const a = { preset: this.rlPreset, train_ratio: Number(this.rl.test.value), episodes: n(this.rl.episodes),
      monkeys: n(this.rl.monkeys), seed: n(this.rl.seed), initial_capital: n(this.rl.capital),
      execution: this.rl.exec.value, slippage_pct: n(this.rl.slip) };
    if (this.rlRange === "custom") { a.start = this.rl.start.value; a.end = this.rl.end.value; }
    else a.start = isoYearsAgo(Number(this.rlRange));
    for (const k of ["episodes", "monkeys", "seed"]) {
      if (a[k] !== undefined && !Number.isInteger(a[k])) throw new Error("训练轮数、猴子数量和随机种子要填整数");
    }
    if (this.rlPreset === "custom") {
      a.reward = {};
      for (const [key, { input, knob }] of Object.entries(this.knobInputs)) {
        const v = Number(input.value);
        if (input.value.trim() === "" || !Number.isFinite(v)) throw new Error(`「${knob.name}」要填数字`);
        if (v < knob.min || v > knob.max) throw new Error(`「${knob.name}」应在 ${knob.min} ~ ${knob.max} 之间`);
        a.reward[key] = v;
      }
    }
    return Object.fromEntries(Object.entries(a).filter(([, v]) => v !== undefined && v !== ""));
  }

  paramField(p) {
    let input;
    if (this.mode === "optimize" && (p.type === "int" || p.type === "float")) {
      const d = Number(p.default);
      const guess = p.type === "int" ? [Math.max(p.min ?? 1, Math.round(d / 2)), d, Math.min(p.max ?? d * 2, d * 2)] : [d];
      input = h("input", { class: "input", type: "text", inputmode: "decimal", value: [...new Set(guess)].join(", "), "aria-label": p.label });
    } else if (p.type === "choice") {
      input = h("select", { class: "select" }, ...p.choices.map((c) => h("option", { value: c, selected: c === p.default }, c)));
    } else if (p.type === "bool") {
      input = h("select", { class: "select" }, h("option", { value: "false" }, "否"), h("option", { value: "true", selected: p.default === true }, "是"));
    } else if (p.type === "expr") {
      input = h("textarea", { placeholder: p.help || "", spellcheck: "false", "aria-label": p.label });
    } else {
      input = h("input", { class: "input", type: "number", inputmode: "decimal", step: p.type === "int" ? "1" : "any",
        min: p.min ?? null, max: p.max ?? null, value: p.default });
    }
    this.paramInputs[p.name] = { input, spec: p };
    return h("label", { class: "field", title: p.help || null }, h("span", {}, p.label), input);
  }

  readParams() {
    const out = {};
    for (const [name, { input, spec }] of Object.entries(this.paramInputs || {})) {
      const raw = input.value.trim();
      if (spec.type === "bool") out[name] = raw === "true";
      else if (spec.type === "int" || spec.type === "float") { if (raw !== "") out[name] = Number(raw); }
      else if (raw !== "") out[name] = raw;
    }
    return out;
  }

  readGrid() {
    const grid = {};
    const fixed = {};
    for (const [name, { input, spec }] of Object.entries(this.paramInputs || {})) {
      const raw = input.value.trim();
      if (spec.type === "int" || spec.type === "float") {
        const values = raw.split(/[,，\s]+/).filter(Boolean).map(Number);
        if (values.some((v) => !Number.isFinite(v))) throw new Error(`「${spec.label}」的候选值里有不是数字的内容`);
        if (values.length > 1) grid[name] = values;
        else if (values.length === 1) fixed[name] = values[0];
      } else if (spec.type === "bool") fixed[name] = raw === "true";
      else if (raw) fixed[name] = raw;
    }
    if (!Object.keys(grid).length) throw new Error("至少给一个参数填两个以上的候选值");
    return { grid, fixed };
  }

  common() {
    const n = (el) => (el.value.trim() === "" ? undefined : Number(el.value));
    const c = { execution: this.extra.exec.value, initial_capital: n(this.extra.capital), stop_loss_pct: n(this.extra.stop),
      take_profit_pct: n(this.extra.take), trailing_stop_pct: n(this.extra.trail) };
    if (n(this.extra.slip) !== undefined) c.slippage_pct = n(this.extra.slip);
    if (this.range === "custom") { c.start = this.dates.start.value; c.end = this.dates.end.value; }
    else c.start = isoYearsAgo(Number(this.range));
    return Object.fromEntries(Object.entries(c).filter(([, v]) => v !== undefined && v !== ""));
  }

  // ---------------------------------------------------------------- 运行 ----
  async run() {
    if (!this.symbol) { toast("先选一只股票"); return; }
    let call;
    try {
      if (this.mode === "rl") {
        const args = this.rlArgs();
        call = () => api.rl({ symbol: this.symbol, ...args });
      } else if (this.mode === "single") {
        const common = this.common();
        call = () => api.backtest({ symbol: this.symbol, strategy: this.strategy, params: this.readParams(), ...common });
      } else if (this.mode === "compare") {
        const common = this.common();
        const variants = this.variantBoxes.map((l) => l.querySelector("input")).filter((b) => b.checked).map((b) => ({ strategy: b.value }));
        if (variants.length < 2) throw new Error("至少勾选两个策略");
        call = () => api.compare({ symbols: [this.symbol], variants, ...common });
      } else {
        const common = this.common();
        const { grid, fixed } = this.readGrid();
        call = () => api.optimize({ symbol: this.symbol, strategy: this.strategy, grid, fixed_params: fixed, ...common });
      }
    } catch (e) {
      toast(e.message);
      return;
    }
    const label = this.submitBtn.textContent;
    this.submitBtn.disabled = true;
    fill(this.submitBtn, h("span", { class: "spinner" }), this.mode === "rl" ? "训练中" : "计算中");
    this.result.style.opacity = "0.5";
    try {
      const data = await call();
      this.shownId = data.id;
      // 算的时候切到了别的页：不改地址，不然地址成了 #/backtest/…，页面却还在那一页（A12）。回来时结果还在
      if (this.el.isConnected) history.replaceState(null, "", `#/backtest/${data.id}`);
      this.renderResult(data, true);
      this.loadRecent();
      this.revealResult(true);
      haptic("success");
      this.app.guide.done("backtest");
    } catch (e) {
      // 失败的原因和「重试」放在结果区；窄屏上结果区在长表单下面，滚过去才看得见
      fill(this.result, errorBox(e.message, () => this.run()));
      this.revealResult(true);
      haptic("error");
    } finally {
      this.result.style.opacity = "";
      this.submitBtn.disabled = false;
      this.submitBtn.textContent = label;
    }
  }

  /** reveal：刚算出来的结果，几个指标依次浮现（打开历史结果、换主题重画时不放）。 */
  renderResult(data, reveal) {
    const kind = data.type || data.artifact_kind;
    if (kind === "rl" && this.mode !== "rl") {       // 打开强化学习的结果时，表单也切过去，方便换个方案再练
      this.mode = "rl";
      this.modeSeg.set("rl");
      if (data.preset) this.rlPreset = data.preset.id;
      if (data.preset && data.preset.id === "custom" && data.preset.reward) {
        this.rlReward = { ...data.preset.reward };
        this.rlBase = null;
      }
      this.symbol = data.symbol;
      this.symbolName = `${data.name} ${data.symbol}`;
      this.renderForm();
    }
    const view = kind === "compare" ? compareView(data) : kind === "optimize" ? optimizeView(data)
      : kind === "rl" ? rlView(data) : backtestView(data);
    if (reveal) view.querySelector(".metrics")?.classList.add("reveal");
    swap(this.result, view);
    sweepCharts();
    this.data = data;
    this.app.contextChanged();
  }

  /** 还没有结果时：说清这一块会出现什么、是怎么算的（表单就在旁边，不另放按钮）。 */
  renderIntro() {
    fill(this.result, h("div", { class: "panel" }, emptyState({
      title: "结果会出现在这里",
      text: "选一只股票和一个策略，回测会按当时的真实规则模拟成交：信号次日开盘价成交、按手取整、扣除佣金印花税和滑点；"
        + "A 股 T+1、涨跌停买不进卖不出；价格用涨跌幅复权，分红相当于再投资。",
    })));
  }

  /** 返回是否打开成功。 */
  async openArtifact(id) {
    fill(this.result, loading("读取结果"));
    try {
      const data = await api.artifact(id);
      this.shownId = id;
      this.renderResult(data);
      return true;
    } catch (e) {
      this.shownId = null;
      fill(this.result, errorBox(e.message));
      return false;
    }
  }

  /** 窄屏上表单和结果上下排，结果在长表单的下面：滚到结果处，并让开顶上吸附着的标题栏。 */
  revealResult(smooth) {
    const stage = this.el.closest(".stage");
    if (!stage || this.app.stageWidth(this.el) >= 940) return;     // 宽屏时左右排，结果本来就在眼前（断点同 app.css 的 .bt-cols）
    const head = this.el.querySelector(".view-head");
    const top = this.result.getBoundingClientRect().top - stage.getBoundingClientRect().top + stage.scrollTop
      - (head ? head.offsetHeight : 0) - 8;
    stage.scrollTo({ top: Math.max(0, top), behavior: smooth && !reducedMotion() ? "smooth" : "auto" });
  }

  async loadRecent() {
    try {
      const { items } = await api.artifacts();
      if (!items.length) { fill(this.recent, ); return; }
      fill(this.recent, h("h3", { class: "section-title" }, "最近的结果"),
        h("ul", { class: "panel recent", style: { padding: "2px 14px" } }, ...items.slice(0, 12).map((a) => h("li", {},
          h("button", { type: "button", onClick: () => this.app.go(`#/backtest/${a.id}`) },
            h("span", { class: "kind" }, KIND_NAME[a.kind] || a.kind), h("span", {}, a.title), h("span", { class: "when" }, fmtAgo(a.created_at)))))));
    } catch (e) { /* 列表取不到不影响主流程 */ }
  }
}
