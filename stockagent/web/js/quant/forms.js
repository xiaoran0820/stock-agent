// 研究页几栏共用的表单件：打分怎么写（公式 / Python 代码）、评估设置（持有天数、分层、成交方式、成本、区间）。
// 给人看的说明（公式里能用的字段和函数、代码模板、运行环境的提醒）都取后端：meta.formula_doc、meta.code、GET /api/runtime/status。

import { fill, h, icon, segmented } from "../ui.js";
import { qa } from "./api.js";
import { codeError, dateInput, errorView, field, numInput, readNum, recall, remember, selectInput } from "./common.js";

export const EXECUTIONS = [["next_open", "次日开盘"], ["close", "当天收盘"]];
export const EXECUTION_NAMES = Object.fromEntries(EXECUTIONS);
const PLACEHOLDER = /\{([A-Za-z_][A-Za-z0-9_]{0,30})\}/g;     // 和 server/research/formula.py 的 _PLACEHOLDER 一样

/** 公式里的参数占位（{n}），按出现的顺序、不重复。 */
export function placeholders(text) {
  return [...new Set([...String(text || "").matchAll(PLACEHOLDER)].map((m) => m[1]))];
}

/** 代码的参数写成一行：n=20 every=5 name=abc flag=true（空格或逗号隔开）。值是数、真假或字符串。 */
export function parseParams(text) {
  const out = {};
  for (const part of String(text || "").split(/[\s,，;；]+/).filter(Boolean)) {
    const m = /^([A-Za-z_]\w*)\s*[=:：]\s*(.*)$/.exec(part);
    if (!m) throw new Error(`参数「${part}」要写成 名字=值，比如 n=20`);
    const raw = m[2];
    out[m[1]] = raw === "true" ? true : raw === "false" ? false : (raw !== "" && Number.isFinite(Number(raw)) ? Number(raw) : raw);
  }
  return out;
}
export const formatParams = (params) => Object.entries(params || {}).map(([k, v]) => `${k}=${v}`).join(" ");

/** 公式参数的数字框：公式改了就跟着增减，填过的值留着。 */
class FormulaParams {
  constructor(values) {
    this.values = { ...(values || {}) };
    this.inputs = new Map();
    this.el = h("div", { class: "q-fields q-params" });
  }

  sync(names) {
    for (const [k, input] of this.inputs) {
      const v = readNum(input);
      if (v !== undefined) this.values[k] = v;
    }
    this.inputs.clear();
    fill(this.el, ...names.map((k) => {
      const input = numInput(this.values[k], { placeholder: "要填" });
      this.inputs.set(k, input);
      return field(`参数 {${k}}`, input);
    }));
  }

  read() {
    const out = {};
    for (const [k, input] of this.inputs) {
      const v = readNum(input);
      if (v === undefined) {
        input.focus();
        throw new Error(`公式里的参数 {${k}} 还没填`);
      }
      out[k] = v;
      this.values[k] = v;
    }
    return out;
  }

  set(values) {
    this.values = { ...this.values, ...(values || {}) };
    for (const [k, input] of this.inputs) input.value = this.values[k] === undefined ? "" : String(this.values[k]);
  }
}

/** 文本框里按 Tab 缩进四格（写 Python 要用），Shift+Tab 不管（交给浏览器移焦点，免得键盘用户出不去）。 */
function tabIndents(area) {
  area.addEventListener("keydown", (e) => {
    if (e.key !== "Tab" || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    const { selectionStart: a, selectionEnd: b, value } = area;
    area.value = `${value.slice(0, a)}    ${value.slice(b)}`;
    area.selectionStart = area.selectionEnd = a + 4;
  });
}

/** 打分的写法：公式或 Python 代码。
 *  use：factor（因子评估：代码只能定义 score）或 backtest（组合回测：还能直接给目标仓位 weights）。key：本机记住写过的内容。
 *  read() 返回 { formula, params } 或 { code, params }；填得不对抛出错误（说清是哪一格）。load(sig) 换成一份规格里的写法。 */
export class SignalEditor {
  constructor(ctx, { use = "factor", key = use, onChange = null } = {}) {
    this.ctx = ctx;
    this.use = use;
    this.key = key;
    this.onChange = onChange;
    const meta = ctx.meta() || {};
    const code = meta.code || {};
    const saved = recall(`sig-${key}`, {}) || {};
    this.mode = saved.mode === "code" ? "code" : "formula";

    // ---- 公式
    this.formula = h("textarea", { class: "input q-code q-formula", rows: 2, spellcheck: "false", autocapitalize: "off",
      autocomplete: "off", placeholder: "比如：-pct_change(close,{n})", "aria-label": "因子公式" }, saved.formula || "-pct_change(close,{n})");
    this.params = new FormulaParams(saved.params || { n: 20 });
    this.formulaMsg = h("div", { class: "q-check-msg", "aria-live": "polite" });
    this.formula.addEventListener("input", () => { this.params.sync(placeholders(this.formula.value)); fill(this.formulaMsg); this.changed(); });
    const checkFormula = h("button", { class: "btn btn-small", type: "button", onClick: () => this.checkFormula() }, icon("check"), "检查公式");
    const doc = meta.formula_doc ? h("details", { class: "q-doc" }, h("summary", {}, "公式里能用什么"), h("pre", { class: "q-doc-text" }, meta.formula_doc)) : null;
    this.formulaBox = h("div", { class: "q-sig-body" }, field("公式", this.formula), this.params.el,
      h("div", { class: "q-row" }, checkFormula), this.formulaMsg, doc);
    this.params.sync(placeholders(this.formula.value));

    // ---- Python 代码
    const entries = use === "factor" ? ["score"] : Object.keys(code.entries || { score: 1 });
    this.templates = code.templates || {};
    this.code = h("textarea", { class: "input q-code q-editor", rows: 14, spellcheck: "false", autocapitalize: "off", autocomplete: "off",
      wrap: "off", "aria-label": "Python 代码" }, saved.code || this.templates.score || "");
    tabIndents(this.code);
    this.codeParams = h("input", { class: "input q-mono", type: "text", spellcheck: "false", autocapitalize: "off", autocomplete: "off",
      placeholder: "n=20 every=5", value: saved.codeParams !== undefined ? saved.codeParams : "n=20" });
    this.codeMsg = h("div", { class: "q-check-msg", "aria-live": "polite" });
    this.code.addEventListener("input", () => { fill(this.codeMsg); this.changed(); });
    this.codeParams.addEventListener("input", () => this.changed());
    const templateBtns = entries.filter((e) => this.templates[e]).map((e) => h("button", { class: "btn btn-quiet btn-small", type: "button",
      onClick: () => { this.code.value = this.templates[e]; fill(this.codeMsg); this.changed(); } },
      `换成${(code.entries || {})[e] || e}模板`));
    this.runtimeNote = h("div", { class: "q-runtime-note" });
    this.codeBox = h("div", { class: "q-sig-body" }, this.runtimeNote,
      field(use === "factor" ? "代码（定义 score(bars, params)）" : "代码（定义 score 打分，或 weights 直接给目标仓位）", this.code),
      field("参数（名字=值，空格隔开；代码里用 params.get(\"n\") 取）", this.codeParams),
      h("div", { class: "q-row" },
        h("button", { class: "btn btn-small", type: "button", onClick: () => this.checkCode(false) }, icon("check"), "检查写法"),
        h("button", { class: "btn btn-small", type: "button", onClick: () => this.checkCode(true) }, icon("forward"), "在合成数据上试跑"),
        ...templateBtns),
      this.codeMsg);

    this.seg = segmented([["formula", "公式"], ["code", "Python 代码"]], this.mode, (v) => this.setMode(v), "打分怎么写");
    this.body = h("div", { class: "q-sig" });
    this.el = h("div", { class: "q-sig-editor" }, h("div", { class: "q-row q-sig-head" }, h("span", { class: "q-sub" }, "打分怎么写"), this.seg.el), this.body);
    this.setMode(this.mode, true);
  }

  setMode(mode, quiet = false) {
    this.mode = mode;
    this.seg.set(mode);
    fill(this.body, mode === "code" ? this.codeBox : this.formulaBox);
    if (mode === "code") this.paintRuntime();
    if (!quiet) this.changed();
  }

  changed() {
    remember(`sig-${this.key}`, { mode: this.mode, formula: this.formula.value, params: this.params.values,
      code: this.code.value, codeParams: this.codeParams.value });
    if (this.onChange) this.onChange();
  }

  /** 代码要在运行环境里跑：没打开时说清楚、给去打开的链接，和后端的提醒（没有沙箱）原样显示。 */
  async paintRuntime() {
    let st;
    try {
      st = await qa.runtime();
    } catch (e) {
      fill(this.runtimeNote, h("p", { class: "hint" }, `读不到运行环境的状态：${e.message}`));
      return;
    }
    fill(this.runtimeNote, st.available
      ? h("p", { class: "hint" }, `代码在「运行环境」的工作进程里跑（Python ${st.python || ""}），每算一次换一个新进程。`, st.warning || "")
      : h("div", { class: "notice-box" }, h("p", {}, st.why || "运行环境没有打开，跑不了代码。"),
        st.warning ? h("p", { class: "hint" }, st.warning) : null,
        h("div", {}, h("a", { class: "btn btn-small", href: "#/runtime/settings" }, "去「运行环境 → 设置」"))));
  }

  async checkFormula() {
    fill(this.formulaMsg, h("span", { class: "hint" }, "检查中……"));
    let params = {};
    try {
      params = this.params.read();
    } catch (e) { /* 参数没填完也能先查写法 */ }
    try {
      const r = await qa.checkFormula(this.formula.value, params);
      fill(this.formulaMsg, h("p", { class: "q-ok" }, icon("check"), "写法没问题，也没有往后看",
        r.longest_window ? `；最长往回看 ${r.longest_window} 天` : "", r.params && r.params.length ? `；参数：${r.params.join("、")}` : "", "。"));
    } catch (e) {
      fill(this.formulaMsg, errorView(e));
    }
  }

  async checkCode(run) {
    fill(this.codeMsg, h("span", { class: "hint" }, run ? "在合成数据上试跑……（每次起一个新进程，要几秒）" : "检查中……"));
    let params;
    try {
      params = parseParams(this.codeParams.value);
    } catch (e) {
      fill(this.codeMsg, errorView(e));
      return;
    }
    try {
      const r = await qa.checkCode(this.code.value, params, this.use, run);
      if (r.ok === false) {
        fill(this.codeMsg, codeError(r.error, r.error_detail));
        return;
      }
      const look = r.lookahead;
      fill(this.codeMsg,
        h("p", { class: "q-ok" }, icon("check"), `写法没问题：定义了 ${r.entry}（${r.entry_name}）`,
          Object.keys(r.params || {}).length ? `，参数 ${formatParams(r.params)}` : "", "。"),
        r.ran ? h("p", { class: "hint" }, r.note || "") : null,
        look ? h("div", { class: look.ok ? "q-done" : "notice-box" }, h("p", {}, look.ok ? "偷看未来的检查过了：" : "没过偷看未来的检查：", look.text)) : null,
        r.stdout ? h("details", {}, h("summary", {}, "代码打印的东西"), h("pre", { class: "q-trace" }, r.stdout)) : null);
    } catch (e) {
      fill(this.codeMsg, errorView(e));
    }
  }

  /** 交给后端的写法。 */
  read() {
    if (this.mode === "code") {
      const code = this.code.value;
      if (!code.trim()) throw new Error("代码是空的");
      return { code, params: parseParams(this.codeParams.value) };
    }
    const formula = this.formula.value.trim();
    if (!formula) throw new Error("公式是空的");
    return { formula, params: this.params.read() };
  }

  /** 换成一份规格里的写法（从成果库、运行记录"再算一遍"时用）。 */
  load(sig) {
    if (!sig) return;
    if (sig.code) {
      this.code.value = sig.code;
      this.codeParams.value = formatParams(sig.params);
      this.setMode("code", true);
    } else if (sig.formula !== undefined) {
      this.formula.value = sig.formula;
      this.params.sync(placeholders(sig.formula));
      this.params.set(sig.params);
      this.setMode("formula", true);
    }
    this.changed();
  }

  /** 一句话说这个打分（结果的标题、存进成果库的默认名字）。 */
  describe() {
    if (this.mode === "code") return "Python 代码写的打分";
    return this.formula.value.trim();
  }
}

/** 评估设置（因子、模型共用）：持有天数、分几层、成交方式、成本、区间。key：本机记住填过的。 */
export class EvalSettings {
  constructor(key) {
    this.key = key;
    const s = recall(`eval-${key}`, {}) || {};
    this.horizon = numInput(s.horizon ?? 5, { step: 1, min: 1, max: 60 });
    this.groups = numInput(s.groups ?? 5, { step: 1, min: 2, max: 20 });
    this.execution = selectInput(EXECUTIONS, s.execution || "next_open");
    this.cost = numInput(s.cost_bps ?? 5, { step: "any", min: 0, max: 500 });
    this.start = dateInput(s.start || "");
    this.end = dateInput(s.end || "");
    this.el = h("div", { class: "q-fields" },
      field("持有几天", this.horizon), field("分几层", this.groups), field("成交", this.execution),
      field("单边成本（基点）", this.cost), field("从（空着 = 最早）", this.start), field("到（空着 = 最新）", this.end));
  }

  read() {
    const out = { horizon: readNum(this.horizon), groups: readNum(this.groups), execution: this.execution.value,
      cost_bps: readNum(this.cost), start: this.start.value || undefined, end: this.end.value || undefined };
    remember(`eval-${this.key}`, out);
    return out;
  }

  load(spec) {
    if (!spec) return;
    if (spec.horizon !== undefined) this.horizon.value = spec.horizon;
    if (spec.groups !== undefined) this.groups.value = spec.groups;
    if (spec.execution) this.execution.value = spec.execution;
    if (spec.cost_bps !== undefined) this.cost.value = spec.cost_bps;
    this.start.value = spec.start || "";
    this.end.value = spec.end || "";
  }
}

const WINDOWS = [["rolling", "滚动（只用最近这么多天）"], ["expanding", "扩张（从头一直用到当天）"]];
const ENGINES = [["torch", "PyTorch（Colab 上有）"], ["numpy", "numpy 手写（慢，核对流程用）"]];

/** 模型的写法：特征（几个因子公式）、模型、训练窗口、多久重训、正则；深度学习模板另有网络的设置（只在 Colab 上跑）。
 *  模型评估、用模型打分的组合回测共用。read() 返回交给后端的那几项；load(spec) 换成一份规格里的。 */
export class ModelEditor {
  constructor(ctx, { key = "model", onModel = null } = {}) {
    this.ctx = ctx;
    this.key = key;
    this.onModel = onModel;
    const meta = ctx.meta() || {};
    const s = recall(`model-${key}`, {}) || {};
    this.list = h("div", { class: "q-features" });
    this.rows = [];
    this.params = new FormulaParams(s.params || { n: 20 });
    for (const f of (s.features && s.features.length ? s.features : ["-pct_change(close,{n})", "std(ret,20)"])) this.addRow(f, true);
    const add = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => { this.addRow("", false); this.rows[this.rows.length - 1].input.focus(); } },
      icon("plus"), "加一个特征");
    this.model = selectInput(Object.entries(meta.models || { ridge: "岭回归", logistic: "逻辑回归" }), s.model || "ridge");
    this.window = selectInput(WINDOWS, s.window || "rolling");
    this.trainDays = numInput(s.train_days ?? 500, { step: 1, min: 60, max: 3000 });
    this.every = numInput(s.retrain_every ?? 20, { step: 1, min: 1, max: 250 });
    this.l2 = numInput(s.l2 ?? 0.01, { step: "any", min: 0, max: 100 });
    const n = s.net || {};
    this.hidden = h("input", { class: "input q-mono", type: "text", value: (n.hidden || [32, 16]).join(", "), placeholder: "32, 16" });
    this.epochs = numInput(n.epochs ?? 10, { step: 1, min: 1, max: 200 });
    this.batch = numInput(n.batch ?? 1024, { step: 1, min: 32, max: 8192 });
    this.lr = numInput(n.lr ?? 0.001, { step: "any", min: 0.00001, max: 1 });
    this.decay = numInput(n.weight_decay ?? 0.0001, { step: "any", min: 0, max: 1 });
    this.seed = numInput(n.seed ?? 0, { step: 1, min: 0 });
    this.engine = selectInput(ENGINES, n.engine || "torch");
    this.l2Field = field("正则强度（L2）", this.l2);
    this.netBox = h("div", { class: "q-net" }, h("p", { class: "hint" }, "深度学习模板（多层感知机）只在 Colab 上跑：导出笔记本，在 Colab 上训练，再把结果导回来。"),
      h("div", { class: "q-fields" }, field("隐藏层（每层几个，逗号隔开）", this.hidden), field("训练轮数", this.epochs), field("每批多少行", this.batch),
        field("学习率", this.lr), field("权重衰减", this.decay), field("随机种子", this.seed), field("算法实现", this.engine)));
    this.model.addEventListener("change", () => this.modelChanged());
    this.el = h("div", { class: "q-sig-editor" },
      h("span", { class: "q-sub" }, "特征（每个是一个因子公式，模型把它们合成一个打分）"), this.list, h("div", { class: "q-row" }, add), this.params.el,
      h("div", { class: "q-fields" }, field("模型", this.model), field("训练窗口", this.window), field("训练用几天", this.trainDays),
        field("隔几天重训一次", this.every), this.l2Field),
      this.netBox);
    this.syncParams();
    this.modelChanged(true);
  }

  addRow(text, quiet) {
    const input = h("input", { class: "input q-mono", type: "text", spellcheck: "false", autocapitalize: "off", autocomplete: "off",
      value: text, placeholder: "比如：std(ret,20)", "aria-label": "特征公式" });
    const row = { input };
    const del = h("button", { class: "icon-btn", type: "button", "aria-label": "去掉这个特征", onClick: () => {
      if (this.rows.length <= 1) return;
      this.rows = this.rows.filter((r) => r !== row);
      row.el.remove();
      this.syncParams();
    } }, icon("close"));
    row.el = h("div", { class: "q-feature" }, input, del);
    input.addEventListener("input", () => this.syncParams());
    this.rows.push(row);
    this.list.append(row.el);
    if (!quiet) this.syncParams();
  }

  syncParams() {
    this.params.sync(placeholders(this.rows.map((r) => r.input.value).join("\n")));
  }

  get isDeep() { return this.model.value === "mlp"; }

  modelChanged(quiet = false) {
    this.netBox.hidden = !this.isDeep;
    this.l2Field.hidden = this.isDeep;
    if (!quiet && this.onModel) this.onModel(this.model.value);
  }

  read() {
    const features = this.rows.map((r) => r.input.value.trim()).filter(Boolean);
    if (!features.length) throw new Error("至少要有一个特征");
    const out = { features, params: this.params.read(), model: this.model.value, window: this.window.value,
      train_days: readNum(this.trainDays), retrain_every: readNum(this.every) };
    if (this.isDeep) {
      const hidden = this.hidden.value.split(/[\s,，]+/).filter(Boolean).map(Number);
      if (!hidden.length || hidden.some((x) => !Number.isInteger(x))) throw new Error("隐藏层要写成几个整数，比如 32, 16");
      out.net = { net: "mlp", hidden, epochs: readNum(this.epochs), batch: readNum(this.batch), lr: readNum(this.lr),
        weight_decay: readNum(this.decay), seed: readNum(this.seed), engine: this.engine.value };
    } else {
      out.l2 = readNum(this.l2);
    }
    remember(`model-${this.key}`, { ...out, params: this.params.values });
    return out;
  }

  load(spec) {
    if (!spec || !spec.features) return;
    this.rows.forEach((r) => r.el.remove());
    this.rows = [];
    spec.features.forEach((f) => this.addRow(f, true));
    this.syncParams();
    this.params.set(spec.params);
    if (spec.model) this.model.value = spec.model;
    if (spec.window) this.window.value = spec.window;
    if (spec.train_days !== undefined) this.trainDays.value = spec.train_days;
    if (spec.retrain_every !== undefined) this.every.value = spec.retrain_every;
    if (spec.l2 !== undefined) this.l2.value = spec.l2;
    if (spec.net) {
      this.hidden.value = (spec.net.hidden || []).join(", ");
      for (const [k, el] of [["epochs", this.epochs], ["batch", this.batch], ["lr", this.lr], ["weight_decay", this.decay], ["seed", this.seed]]) {
        if (spec.net[k] !== undefined) el.value = spec.net[k];
      }
      if (spec.net.engine) this.engine.value = spec.net.engine;
    }
    this.modelChanged();
  }
}
