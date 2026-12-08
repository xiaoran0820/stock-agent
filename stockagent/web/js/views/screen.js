// 选股（#/screen）：按一条写清楚的规则，从股票池里挑出符合条件的股票。接口见 docs/strategy-plan.md 第 6 节。
// 只有 /api/status 的 features 里有 "screen" 时 main.js 才会建这一页、导航里才有「选股」。
// 左边是表单：股票池、选股方式（现成的策略 / 自己搭条件）、剔除和只数、「开始选股」。右边没有结果时是选中的策略的
// 「重点」（规则、为什么有人这么选、局限），选完是结果；下面是选股记录，每条带之后的涨跌。#/screen/{记录 id} 打开一条记录。
// 给人看的策略文字（说明、规则、逻辑、局限、字段的口径）全部来自后端的 meta，这里不自己编。

import { api } from "../api.js";
import { conclusion, dataTime, defineFieldTerms, moneyUnit, screenResult, trackLine } from "../screening.js";
import { emptyState, errorBox, fill, fmtAgo, footnotes, h, haptic, icon, isNum, loading, pageHead, reducedMotion, scrollToSection, segmented, swap, toast } from "../ui.js";

const TRACK_FRESH = 5 * 60 * 1000;     // 列表里"之后的涨跌"几分钟内不重复取（每条要取一次这批股票的现价）
const TRACKS_IN_LIST = 5;              // 列表里只给最近几条取之后的涨跌，点开的记录总会取

export class ScreenView {
  constructor(app) {
    this.app = app;
    this.meta = null;
    this.universe = "hs300";
    this.mode = "preset";
    this.preset = "value";
    this.values = {};            // 各策略填过的参数 { 策略: { 参数: 填的字 } }：换来换去不丢
    this.conditions = null;      // 自己搭的条件 [{ field, op, value, value2 }]：金额按"亿"填，发出去时换成元
    this.seededFrom = null;      // 自己搭的条件是从哪个策略的条件填好的
    this.sort = { field: "market_cap", direction: "desc" };
    this.tech = "";
    this.exclude = null;
    this.limit = null;
    this.extraOpen = false;
    this.shown = null;           // 右边现在是什么：{ kind: "featured" } 或 { kind: "result", id }（id 为 null：没存成记录）
    this.watchSet = new Set();
    this.tracks = new Map();     // 记录 id -> { p: 之后的涨跌（Promise）, at: 开始取的时间 }

    this.form = h("form", { class: "panel bt-form screen-form", "aria-label": "选股条件",
      onSubmit: (e) => { e.preventDefault(); this.run(); } });
    this.main = h("div", { class: "screen-main" });
    this.runsBox = h("div", { class: "screen-runs" });
    this.head = pageHead({ title: "选股" });
    this.head.intro.append(h("p", { class: "lede" }, "策略是纪律，不是预测：选出来的只是「符合这条规则」，不代表会涨。"));
    this.el = h("section", { class: "view view-screen" }, this.head.bar, this.head.intro,
      h("div", { class: "bt-cols" }, this.form, h("div", {}, this.main, this.runsBox)));
  }

  async show(id) {
    if (!this.meta && !(await this.loadMeta(id))) return;
    if (id && !(this.shown && this.shown.id === id)) this.openRun(id);
    else if (!id && !this.shown) this.renderFeatured();      // 从别的页回来：结果还在，和回测页一样
    this.loadRuns();
    this.loadWatch();
  }

  hide() {}

  /** 从新功能页过来：custom 切到"自己搭条件"（条件按现在的策略填好），runs 在记录列表画好后滚过去。 */
  prepare({ custom, runs }) {
    if (custom && this.mode !== "custom") {
      this.mode = "custom";
      if (this.meta) {
        this.fixSelection();
        this.renderForm();
      }
    }
    if (custom && !(this.shown && this.shown.kind === "result")) this.shown = null;     // 右边换成"自己搭条件"的说明
    this.revealRuns = Boolean(runs);
  }

  /** 从别处带着股票池和策略过来（「从这里开始」）。 */
  prefill(universe, preset) {
    this.universe = universe;
    this.mode = "preset";
    this.preset = preset;
    this.shown = null;
    if (!this.meta) return;
    this.fixSelection();
    this.renderForm();
    this.renderFeatured();
  }

  async loadMeta(id) {
    fill(this.form, loading());
    fill(this.main);
    try {
      this.meta = await api.screenMeta();
    } catch (e) {
      fill(this.form, errorBox(e.message, () => this.show(id)));
      return false;
    }
    const m = this.meta;
    defineFieldTerms(m.fields);
    this.limit = String(m.limits.default_limit);
    this.exclude = new Set(m.exclusions.filter((x) => x.default).map((x) => x.id));
    this.fixSelection();
    this.renderForm();
    return true;
  }

  uni() {
    return this.meta.universes.find((u) => u.id === this.universe);
  }

  presetSpec() {
    return this.meta.presets.find((p) => p.id === this.preset);
  }

  presetsFor(uni) {
    return this.meta.presets.filter((p) => uni.presets.includes(p.id));
  }

  fieldsFor(uni) {
    return this.meta.fields.filter((f) => uni.fields.includes(f.key));
  }

  /** 换了股票池以后：策略、条件、排序里这个池用不了的换掉。 */
  fixSelection() {
    if (!this.uni()) this.universe = this.meta.universes[0].id;
    const uni = this.uni();
    const presets = this.presetsFor(uni);
    if (!presets.some((p) => p.id === this.preset)) this.preset = presets[0].id;
    if (this.conditions) {
      this.conditions = this.conditions.filter((c) => uni.fields.includes(c.field));
      if (!this.conditions.length) this.conditions = null;
    }
    if (this.mode === "custom" && !this.conditions) this.seedConditions();
    if (!uni.fields.includes(this.sort.field)) this.sort = { field: "market_cap", direction: "desc" };
  }

  /** 第一次切到"自己搭条件"：按现在选的策略（默认参数）把条件和排序填好，在这个基础上改。 */
  seedConditions() {
    const uni = this.uni();
    const p = this.presetSpec();
    const plan = p && p.plans[uni.market];
    const kind = new Map(this.meta.fields.map((f) => [f.key, f.kind]));
    const show = (key, v) => (!isNum(v) ? "" : String(kind.get(key) === "money" ? +(v / 1e8).toFixed(4) : v));
    if (plan) {
      this.conditions = plan.conditions.map((c) => (Array.isArray(c.value)
        ? { field: c.field, op: c.op, value: show(c.field, c.value[0]), value2: show(c.field, c.value[1]) }
        : { field: c.field, op: c.op, value: show(c.field, c.value), value2: "" }));
      this.sort = { ...plan.sort };
      this.seededFrom = p.title;
    } else {
      this.conditions = [{ field: "market_cap", op: ">=", value: "100", value2: "" }];
      this.seededFrom = null;
    }
  }

  // ---------------------------------------------------------------- 表单 ----
  /** 整个表单按现在的选择重画。焦点在表单里的话，重画后还给同一个控件（读屏和键盘不会被甩回页首）。 */
  renderForm() {
    const active = this.form.contains(document.activeElement) ? document.activeElement : null;
    const seg = active && active.closest(".seg");
    const focusId = active && active.id;
    const m = this.meta;
    const uni = this.uni();
    const uniSel = h("select", { class: "select", id: "sc-universe", onChange: () => {
      this.universe = uniSel.value;
      this.fixSelection();
      this.renderForm();
      this.renderFeatured();
    } }, ...m.universes.map((u) => h("option", { value: u.id, selected: u.id === this.universe },
      u.approx_size ? `${u.name}（约 ${u.approx_size} 只）` : u.name)));
    const modes = segmented([["preset", "现成的策略"], ["custom", "自己搭条件"]], this.mode, (v) => {
      this.mode = v;
      if (v === "custom" && !this.conditions) this.seedConditions();
      this.renderForm();
      this.renderFeatured();
    }, "选股方式");
    this.submitBtn = h("button", { class: "btn btn-primary btn-block", type: "submit", id: "sc-submit" }, "开始选股");
    fill(this.form,
      h("label", { class: "field" }, h("span", {}, "股票池"), uniSel),
      h("p", { class: "strategy-desc" }, uni.help),
      h("div", { class: "field" }, h("span", {}, "选股方式"), modes.el),
      ...(this.mode === "custom" ? this.customFields(uni) : this.presetFields(uni)),
      this.extraFields(),
      this.submitBtn);
    if (seg) modes.el.querySelector('[aria-pressed="true"]')?.focus();
    else if (focusId) document.getElementById(focusId)?.focus();
  }

  /** 现成的策略：一排策略名（紧凑），选中的那个展开成一句话的说明和它的参数。 */
  presetFields(uni) {
    const presets = this.presetsFor(uni);
    const p = this.presetSpec();
    const vals = this.values[p.id] || (this.values[p.id] = {});
    const chips = h("div", { class: "chips", role: "group", "aria-labelledby": "sc-presets-label" },
      ...presets.map((x) => h("button", { class: "chip", type: "button", id: `sc-preset-${x.id}`, "aria-pressed": String(x.id === p.id),
        onClick: () => {
          if (x.id === this.preset) return;
          this.preset = x.id;
          this.renderForm();
          this.renderFeatured();
        } }, x.title)));
    const params = p.params.map((q) => {
      const input = h("input", { class: "input", type: "number", inputmode: "decimal", step: "any", id: `sc-param-${q.name}`,
        min: q.min ?? null, max: q.max ?? null, value: vals[q.name] ?? String(q.default),
        onInput: () => { vals[q.name] = input.value; } });
      return h("label", { class: "field", title: q.help || null }, h("span", {}, q.label), input);
    });
    const left = this.meta.presets.length - presets.length;
    return [
      h("div", { class: "field" }, h("span", { id: "sc-presets-label" }, "策略"), chips),
      h("p", { class: "strategy-desc" }, p.summary),
      params.length ? h("div", { class: "row2" }, ...params) : null,
      left ? h("p", { class: "hint" }, `共 ${this.meta.presets.length} 种策略，这个股票池能用其中 ${presets.length} 种。`) : null,
    ];
  }

  /** 自己搭条件：几行"数据 比较 数值"，同时满足才算；排序；一条可选的技术条件。 */
  customFields(uni) {
    const m = this.meta;
    const fields = this.fieldsFor(uni);
    const seen = new Set();
    const rows = this.conditions.map((c, i) => {
      const row = this.conditionRow(c, i, fields, uni.market, !seen.has(c.field));
      seen.add(c.field);
      return row;
    });
    const sortField = h("select", { class: "select", id: "sc-sort-field", "aria-label": "按哪一项排",
      onChange: () => { this.sort.field = sortField.value; } },
      ...fields.map((f) => h("option", { value: f.key, selected: f.key === this.sort.field }, f.label)));
    const sortDir = h("select", { class: "select", id: "sc-sort-dir", "aria-label": "排序方向",
      onChange: () => { this.sort.direction = sortDir.value; } },
      ...m.directions.map((d) => h("option", { value: d.direction, selected: d.direction === this.sort.direction }, d.label)));
    const tech = h("textarea", { id: "sc-tech", spellcheck: "false", rows: "2", maxlength: String(m.limits.tech_max_len),
      placeholder: "比如 close > ma(close, 60)", onInput: () => { this.tech = tech.value; } });
    tech.value = this.tech;
    const full = this.conditions.length >= m.limits.max_conditions;
    return [
      h("fieldset", { class: "conds" }, h("legend", {}, "条件（同时满足）"), ...rows,
        full ? h("p", { class: "hint" }, `最多 ${m.limits.max_conditions} 个条件`)
          : h("button", { class: "text-btn add-cond", type: "button", id: "sc-add-cond", onClick: () => {
            this.conditions.push({ field: fields[0].key, op: ">", value: "", value2: "" });
            this.renderForm();
            document.getElementById(`sc-c${this.conditions.length - 1}-field`)?.focus();
          } }, icon("plus"), "加一个条件")),
      this.seededFrom ? h("p", { class: "hint" }, `已按「${this.seededFrom}」（默认参数）的条件填好，在这个基础上改。`) : null,
      h("div", { class: "field" }, h("span", {}, "排序"), h("div", { class: "row2" }, sortField, sortDir)),
      h("label", { class: "field" }, h("span", {}, `技术条件（可选，只对排在前 ${m.limits.tech_limit} 只的逐只检查）`), tech),
      h("details", {}, h("summary", {}, "技术条件怎么写"), h("pre", { class: "expr-help" }, m.expression_help)),
    ];
  }

  /** 一个条件：数据（下拉）、去掉（按钮）；比较、数值（"在"时是两个）、单位；下面一行小字是这项数据的口径（同一项只写一次）。 */
  conditionRow(c, i, fields, market, withHelp) {
    const f = fields.find((x) => x.key === c.field) || fields[0];
    c.field = f.key;
    const n = i + 1;
    const unit = f.kind === "money" ? (market === "MIXED" ? "亿（本币）" : `亿${moneyUnit(market)}`)
      : f.kind === "price" ? moneyUnit(market) : f.unit;
    const field = h("select", { class: "select", id: `sc-c${i}-field`, "aria-label": `第 ${n} 个条件：数据`,
      onChange: () => { c.field = field.value; c.value = ""; c.value2 = ""; this.renderForm(); } },
      ...fields.map((x) => h("option", { value: x.key, selected: x.key === f.key }, x.label)));
    const op = h("select", { class: "select", id: `sc-c${i}-op`, "aria-label": `第 ${n} 个条件：比较`,
      onChange: () => { c.op = op.value; this.renderForm(); } },
      ...this.meta.ops.map((o) => h("option", { value: o.op, selected: o.op === c.op }, o.label)));
    const num = (key, label) => {
      const el = h("input", { class: "input", type: "number", inputmode: "decimal", step: "any", id: `sc-c${i}-${key}`,
        "aria-label": label, value: c[key] ?? "", onInput: () => { c[key] = el.value; } });
      return el;
    };
    const between = c.op === "between";
    const only = this.conditions.length === 1;
    return h("div", { class: "cond" },
      field,
      h("button", { class: "icon-btn", type: "button", id: `sc-c${i}-rm`, "aria-label": `去掉第 ${n} 个条件`,
        title: only ? "至少要有一个条件" : null, disabled: only,
        onClick: () => {
          this.conditions.splice(i, 1);
          this.renderForm();
          document.getElementById(`sc-c${Math.min(i, this.conditions.length - 1)}-field`)?.focus();
        } }, icon("close")),
      h("div", { class: "cond-rest", dataset: { between: String(between) } },
        op, num("value", between ? `第 ${n} 个条件：从` : `第 ${n} 个条件：数值`),
        between ? [h("span", { class: "cond-to", "aria-hidden": "true" }, "到"), num("value2", `第 ${n} 个条件：到`)] : null,
        h("span", { class: "cond-unit" }, unit)),
      withHelp && f.help ? h("p", { class: "cond-help" }, f.help) : null);
  }

  /** 剔除哪些股票、最多列出几只：大多数时候不用动，收在折叠里。 */
  extraFields() {
    const m = this.meta;
    const boxes = m.exclusions.map((x) => {
      const box = h("input", { type: "checkbox", id: `sc-ex-${x.id}`, checked: this.exclude.has(x.id),
        onChange: () => { if (box.checked) this.exclude.add(x.id); else this.exclude.delete(x.id); } });
      return h("div", { class: "ex-item" }, h("label", { class: "check" }, box, x.label), h("p", { class: "hint" }, x.help));
    });
    const limit = h("input", { class: "input", type: "number", inputmode: "numeric", step: "1", min: "1", max: String(m.limits.max_limit),
      id: "sc-limit", value: this.limit, onInput: () => { this.limit = limit.value; } });
    const box = h("details", { open: this.extraOpen, onToggle: () => { this.extraOpen = box.open; } },
      h("summary", {}, "剔除和只数"),
      h("div", { style: { display: "grid", gap: "10px" } }, ...boxes,
        h("label", { class: "field" }, h("span", {}, `最多列出几只（1~${m.limits.max_limit}）`), limit)));
    return box;
  }

  /** 按表单拼出 POST /api/screen 的请求；填得不对时抛出能直接给人看的话。 */
  request() {
    const m = this.meta;
    const limit = Number(this.limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > m.limits.max_limit) throw new Error(`最多列出几只：要填 1~${m.limits.max_limit} 的整数`);
    const body = { universe: this.universe, limit, exclude: [...this.exclude], save: true };
    if (this.mode === "preset") {
      const p = this.presetSpec();
      const vals = this.values[p.id] || {};
      body.preset = p.id;
      body.params = {};
      for (const q of p.params) {
        const raw = String(vals[q.name] ?? q.default).trim();
        const v = Number(raw);
        if (raw === "" || !Number.isFinite(v)) throw new Error(`「${q.label}」要填数字`);
        if ((isNum(q.min) && v < q.min) || (isNum(q.max) && v > q.max)) throw new Error(`「${q.label}」应在 ${q.min} ~ ${q.max} 之间`);
        body.params[q.name] = v;
      }
      return body;
    }
    const spec = new Map(m.fields.map((f) => [f.key, f]));
    body.conditions = this.conditions.map((c, i) => {
      const f = spec.get(c.field);
      const num = (raw, what) => {
        const s = String(raw ?? "").trim();
        const v = Number(s);
        if (s === "" || !Number.isFinite(v)) throw new Error(`第 ${i + 1} 个条件（${f.label}）还没填${what}`);
        return f.kind === "money" ? Math.round(v * 1e8) : v;        // 金额按亿填，接口按元比
      };
      if (c.op === "between") return { field: c.field, op: c.op, value: [num(c.value, "从多少"), num(c.value2, "到多少")] };
      return { field: c.field, op: c.op, value: num(c.value, "数值") };
    });
    body.sort = { ...this.sort };
    if (this.tech.trim()) body.tech = this.tech.trim();
    return body;
  }

  // ------------------------------------------------------------ 右边：说明 ----
  /** 还没选（或刚换了选择）时，右边是选中的策略的「重点」：一句话、逐条的规则、为什么有人这么选，局限是脚注。
   *  自己搭条件时，列出这个股票池能用的数据和各自的口径。 */
  /** 助手的上下文（registry.js 的约定）：有结果时是结论、数据时间、记录编号和前几只；还没选时是正在看的策略和规则。 */
  context() {
    if (!this.meta) return null;
    const r = this.shown && this.shown.kind === "result" ? this.data : null;
    if (r) {
      const label = `选股 · ${r.preset ? r.preset.title : "自己搭的条件"} · ${r.universe.name}`;
      const names = (r.items || []).slice(0, 10).map((it) => `${it.name} ${it.symbol}`);
      return { label, text: [label, conclusion(r), `数据时间 ${dataTime(r)}`, r.id ? `记录编号 ${r.id}` : null,
        names.length ? `排在前面的：${names.join("、")}` : null].filter(Boolean).join("；") };
    }
    const uni = this.uni();
    if (!uni) return null;
    if (this.mode === "custom") {
      const label = `选股 · 自己搭条件 · ${uni.name}`;
      return { label, text: `${label}；还没选` };
    }
    const p = this.presetSpec();
    if (!p) return null;
    const label = `选股 · ${p.title} · ${uni.name}`;
    const rules = (p.plans[uni.market] || {}).rules || [];
    return { label, text: `${label}；还没选，正在看这个策略的说明${rules.length ? `；规则：${rules.join("，")}` : ""}` };
  }

  renderFeatured() {
    this.shown = { kind: "featured" };
    this.data = null;
    this.app.contextChanged();
    if (/^#\/screen\/./.test(location.hash)) history.replaceState(null, "", "#/screen");
    const uni = this.uni();
    if (this.mode === "custom") {
      const fn = footnotes([this.meta.disclaimer]);
      fill(this.main, h("article", { class: "screen-featured", "aria-labelledby": "sc-feat-title" },
        h("p", { class: "eyebrow" }, uni.name),
        h("h2", { id: "sc-feat-title" }, "自己搭条件"),
        h("p", { class: "lede" }, "在左边挑几项数据、写上界限，同时满足的才算符合；还可以加一条按日 K 判断的技术条件。", fn.ref(1)),
        h("h3", { class: "section-title" }, `${uni.name}能用的数据`),
        h("dl", { class: "field-list" }, ...this.fieldsFor(uni).flatMap((f) => [h("dt", {}, f.label), h("dd", {}, f.help)])),
        fn.list));
      return;
    }
    const p = this.presetSpec();
    const plan = p.plans[uni.market] || {};
    const lim = p.limitations || [];
    const fn = footnotes([this.meta.disclaimer, ...lim]);       // 按在正文里出现的先后编号
    fill(this.main, h("article", { class: "screen-featured", "aria-labelledby": "sc-feat-title" },
      h("p", { class: "eyebrow" }, `${uni.name} · 现成的策略`),
      h("h2", { id: "sc-feat-title" }, p.title),
      h("p", { class: "lede" }, p.summary, fn.ref(1)),
      h("h3", { class: "section-title" }, "规则（默认参数）"),
      h("ol", { class: "sc-rules" }, ...(plan.rules || []).map((x) => h("li", {}, x))),
      p.logic ? [h("h3", { class: "section-title" }, "为什么有人这么选"),
        h("p", { class: "sc-logic" }, p.logic, lim.length
          ? [" ", h("span", { class: "fn-label" }, "局限"), h("span", { class: "fn-refs" }, ...lim.map((_, i) => fn.ref(i + 2)))] : null)] : null,
      fn.list));
  }

  // ---------------------------------------------------------------- 选股 ----
  async run() {
    let body;
    try {
      body = this.request();
    } catch (e) {
      toast(e.message);
      return;
    }
    this.submitBtn.disabled = true;
    fill(this.submitBtn, h("span", { class: "spinner" }), "选股中");
    if (this.main.querySelector(".screen-result")) this.main.style.opacity = "0.5";
    else fill(this.main, h("div", { class: "panel panel-pad" }, loading("正在取股票池的行情：第一次取全部 A 股、港股主板要几秒到十几秒")));
    try {
      const r = await api.screen(body);
      if (r.id) this.tracks.delete(r.id);       // 同一天同样的选股，后端更新原来那条（id 不变）：之前取的之后的涨跌作废
      this.shown = { kind: "result", id: r.id || null };
      // 选的时候切到了别的页：不改地址（和回测页的 A12 一样）。回来时结果还在
      if (this.el.isConnected) history.replaceState(null, "", r.id ? `#/screen/${encodeURIComponent(r.id)}` : "#/screen");
      this.renderResult(r, null);
      this.revealResult(true);
      haptic("success");
      this.app.guide.done("screen");
      if (r.id) this.loadRuns();
    } catch (e) {
      this.shown = { kind: "result", id: null };
      fill(this.main, errorBox(e.message, () => this.run()));
      this.revealResult(true);
      haptic("error");
    } finally {
      this.main.style.opacity = "";
      this.submitBtn.disabled = false;
      this.submitBtn.textContent = "开始选股";
    }
  }

  /** 某条记录之后的涨跌：几分钟内取过的直接用，正在取的不重复取（列表和打开的记录可能同时要）。 */
  trackOf(id, force) {
    const hit = this.tracks.get(id);
    if (!force && hit && Date.now() - hit.at < TRACK_FRESH) return hit.p;
    const p = api.screenTrack(id);
    this.tracks.set(id, { p, at: Date.now() });
    p.catch(() => this.tracks.delete(id));        // 失败的不留着
    return p;
  }

  /** 打开一条选股记录：先画当时的结果，之后的涨跌（要取这批股票现在的价格）取到了再补上。 */
  async openRun(id, force) {
    this.shown = { kind: "result", id };
    fill(this.main, h("div", { class: "panel panel-pad" }, loading("读取选股记录")));
    const tracking = this.trackOf(id, force).then((t) => t, (e) => ({ error: e.message }));
    let r;
    try {
      r = await api.screenRun(id);
    } catch (e) {
      if (!this.shown || this.shown.id !== id) return;
      fill(this.main, errorBox(e.message, e.status === 404 ? null : () => this.openRun(id)),
        h("p", { class: "hint", style: { marginTop: "8px" } }, h("a", { href: "#/screen" }, "回到选股")));
      return;
    }
    if (!this.shown || this.shown.id !== id) return;
    this.renderResult(r, h("div", { class: "track" }, loading("取这批股票现在的价格，算之后的涨跌")));
    this.revealResult(false);     // 窄屏上结果在表单下面：从记录列表点进来、或者直接打开链接，都直接看到结果
    const track = await tracking;
    if (!this.shown || this.shown.id !== id) return;
    // 整块重画：键盘用户的焦点要是在结果里（比如表格里的「加自选」），放回同一个位置的控件上
    const controls = () => [...this.main.querySelectorAll("button, a[href], input, select")];
    const at = this.main.contains(document.activeElement) ? controls().indexOf(document.activeElement) : -1;
    this.renderResult(r, track);
    if (at >= 0) controls()[at + (track.error && at > 0 ? 1 : 0)]?.focus({ preventScroll: true });   // 取不到时上面多了「重试」
  }

  /** track 为 null：刚选完（还不能比）；是元素：还在取；有数据（或 { error }）：打开的是记录。 */
  renderResult(r, track) {
    const act = {
      inWatch: (s) => this.watchSet.has(s),
      watch: (it, btn) => this.toggleWatch(it, btn),
      signals: this.app.has("signals") ? (it) => this.app.go(`#/market/${encodeURIComponent(it.symbol)}/signals`) : null,
      backtest: (it) => this.app.backtestSymbol(it.symbol, it.name),
    };
    const failed = track && !(track instanceof Node) && track.error;
    const view = screenResult(r, { track: track && !failed ? track : null, act, exclusions: this.meta.exclusions,
      onPick: (s) => this.app.go(`#/market/${encodeURIComponent(s)}`) });
    const top = r.id ? this.recordBar(r, !track) : null;
    swap(this.main, top, failed ? errorBox(`之后的涨跌暂时取不到：${track.error}`, () => this.openRun(r.id, true)) : null, view);
    this.data = r;
    this.app.contextChanged();
  }

  /** 记录的头：什么时候存的；删除要点两下（回不了头的操作）。 */
  /** 结果上面的一条：刚选完的说"已经记下了"，打开的记录说存于什么时候；都能删掉这条记录。 */
  recordBar(r, fresh) {
    const del = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => this.removeRun(r.id, del) },
      icon("trash"), "删除这条记录");
    const d = r.created_at ? new Date(r.created_at * 1000) : null;
    const two = (n) => String(n).padStart(2, "0");
    const when = d ? `，存于 ${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}` : "";
    return h("div", { class: "record-bar" },
      h("span", {}, fresh ? "已记进选股记录：过几天回来，能看到这批股票后来的涨跌" : `选股记录${when}`),
      h("span", { class: "grow" }), del);
  }

  async removeRun(id, btn) {
    if (btn.dataset.armed !== "true") {
      btn.dataset.armed = "true";
      fill(btn, icon("trash"), "再点一下删除");
      clearTimeout(this.armTimer);
      this.armTimer = setTimeout(() => {
        if (!btn.isConnected) return;
        btn.dataset.armed = "";
        fill(btn, icon("trash"), "删除这条记录");
      }, 4000);
      return;
    }
    clearTimeout(this.armTimer);
    btn.disabled = true;
    try {
      await api.screenDelete(id);
    } catch (e) {
      btn.disabled = false;
      toast(e.message);
      return;
    }
    toast("已删除这条选股记录");
    this.tracks.delete(id);
    this.shown = null;
    if (location.hash === "#/screen") this.show(null);
    else this.app.go("#/screen");
  }

  /** 窄屏上表单和结果上下排：结果出来后滚过去，让开顶上的吸顶条（断点同 app.css 的 .bt-cols）。 */
  revealResult(smooth) {
    const stage = this.el.closest(".stage");
    if (!stage || this.app.stageWidth(this.el) >= 940) return;
    const head = this.el.querySelector(".view-head");
    const top = this.main.getBoundingClientRect().top - stage.getBoundingClientRect().top + stage.scrollTop
      - (head ? head.offsetHeight : 0) - 8;
    stage.scrollTo({ top: Math.max(0, top), behavior: smooth && !reducedMotion() ? "smooth" : "auto" });
  }

  // ------------------------------------------------------------ 选股记录 ----
  async loadRuns() {
    let items;
    try {
      ({ items } = await api.screenRuns(30));
    } catch (e) {
      fill(this.runsBox, h("h3", { class: "section-title" }, "选股记录"), errorBox(e.message, () => this.loadRuns()));
      return;
    }
    this.head.setStatus(items.length ? `选股记录 ${items.length} 条，最近一次选股：${fmtAgo(items[0].created_at)}` : "还没有选过股");
    if (!items.length) {
      fill(this.runsBox, h("h3", { class: "section-title" }, "选股记录"), h("div", { class: "panel" }, emptyState({
        title: "还没有选股记录", text: "每次选股都会记在这里，过几天回来，能看到这批股票后来的涨跌。",
        action: { label: "开始选股", onClick: () => this.run() }, primary: false })));
      this.maybeRevealRuns();
      return;
    }
    const current = this.shown && this.shown.id;
    fill(this.runsBox, h("h3", { class: "section-title" }, "选股记录"),
      h("ul", { class: "panel runs" }, ...items.map((it, i) => {
        const line = h("span", { class: "run-track" });
        if (i < TRACKS_IN_LIST) this.fillTrack(it.id, line);
        const hash = `#/screen/${encodeURIComponent(it.id)}`;
        return h("li", {}, h("button", { type: "button", "aria-current": it.id === current ? "true" : null,
          onClick: () => (location.hash === hash ? this.openRun(it.id) : this.app.go(hash)) },     // 刚选完的那条：点了换成记录的样子
          h("span", { class: "run-title" }, it.title), h("span", { class: "when" }, fmtAgo(it.created_at)),
          h("span", { class: "run-meta" }, `符合 ${it.matched} 只 · 列出 ${it.shown} 只`), line));
      })));
    this.maybeRevealRuns();
  }

  maybeRevealRuns() {
    if (!this.revealRuns) return;
    this.revealRuns = false;
    requestAnimationFrame(() => scrollToSection(this.runsBox));
  }

  async fillTrack(id, el) {
    let t;
    try {
      t = await this.trackOf(id);
    } catch (e) {
      return;             // 列表里的小字取不到就不写，点开记录时会说清楚
    }
    if (el.isConnected) fill(el, trackLine(t));
  }

  // ---------------------------------------------------------------- 自选 ----
  async loadWatch() {
    try {
      const { items } = await api.watchlist();
      this.watchSet = new Set(items.map((w) => w.symbol));
      for (const btn of this.main.querySelectorAll(".sc-acts [aria-pressed]")) {
        const sym = btn.closest("tr").querySelector(".sc-link .code").textContent;
        btn.setAttribute("aria-pressed", String(this.watchSet.has(sym)));
        btn.textContent = this.watchSet.has(sym) ? "已自选" : "加自选";
      }
    } catch (e) { /* 取不到时按钮都显示"加自选"，点了照常加 */ }
  }

  async toggleWatch(it, btn) {
    // 请求期间用 aria-disabled 挡住连点，不用 disabled：按钮一 disabled 焦点就掉回页面开头，用键盘的人在表里就找不到位置了
    if (btn.getAttribute("aria-disabled") === "true") return;
    const inList = this.watchSet.has(it.symbol);
    btn.setAttribute("aria-disabled", "true");
    try {
      const data = inList ? await api.watchRemove(it.symbol) : await api.watchAdd(it.symbol);
      this.watchSet = new Set(data.items.map((w) => w.symbol));
      haptic("light");
      toast(inList ? `已把${it.name}移出自选` : `已把${it.name}加入自选`);
      if (!inList) this.app.guide.done("watch");
    } catch (e) {
      toast(e.message);
    } finally {
      const now = this.watchSet.has(it.symbol);
      btn.removeAttribute("aria-disabled");
      btn.setAttribute("aria-pressed", String(now));
      btn.textContent = now ? "已自选" : "加自选";
    }
  }
}
