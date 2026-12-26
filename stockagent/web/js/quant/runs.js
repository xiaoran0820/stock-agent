// 研究 ·「运行记录」：每个做完的研究任务记成一次运行（规格、代码、数据指纹、关键数、在哪儿跑的：本机 / 笔记本 / Colab、是哪个程序算的），
// 最多 300 次，成果库引用着的一直留着。这里按种类、股票池、同一个策略筛；点一次看完整的结果，画法和各栏一样（共用那几栏的函数），
// 能拿去再算（规格填回那一栏的表单）、存成结果、在笔记本中打开、导出 CSV。
// 后端：GET runs、GET runs/{编号}、GET runs/{编号}/notebook、GET jobs/{编号}/export（docs/tx-quant-notes.md 2.10）。
// 地址：#/quant/runs[/<编号>]。

import { emptyState, fill, h, icon, isNum, openMenu, swap } from "../ui.js";
import { qa } from "./api.js";
import { allocResult } from "./alloc.js";
import { backtestReport } from "./backtest.js";
import { errorView, field, fx, kv, listDetail, notes, openInNotebook, panel, saveToLibrary, selectInput, when } from "./common.js";
import { holdoutResult } from "./holdout.js";
import { KIND_NAMES, runLine, saveCsv, signalResult } from "./results.js";

const LIMIT = 300;            // 后端最多留 300 次（成果库引用着的另算）
const PAGE = 60;              // 列表一次画多少条

// 拿去再算：运行的种类 → 哪一栏（holdout 看规格里的 kind；扫描、滚动验证、稳健性检查回「扫描与验证」的那个子栏）
const PART_OF = { factor: "factor", model: "model", backtest: "backtest", allocation: "alloc" };
const PART_NAMES = { factor: "因子", model: "模型", backtest: "策略回测", alloc: "资产配置", check: "扫描与验证", holdout: "留出期" };
const CHECK_KINDS = new Set(["sweep", "walk", "robust"]);
// 能导出 CSV 的部分（后端 export_part）：回测那一类、因子模型那一类
const CSV_BACKTEST = [["equity", "每天的净值"], ["monthly", "每月收益"], ["trades", "交易明细"], ["orders", "委托明细"], ["instruments", "各只股票"]];
const CSV_SIGNAL = [["ic", "每天的 IC"], ["groups", "分层净值"]];

/** 规格里的打分（扫描、滚动验证的在 base 里，回测的在 signal 里）：Python 代码只说"在下面"、全文放折叠块；公式、特征公式就地显示。 */
function scoring(spec) {
  const base = (spec && (spec.base || spec)) || {};
  const sig = base.signal && typeof base.signal === "object" ? base.signal : base;
  if (sig.code) return { label: "打分", inline: "Python 代码（在下面）", code: String(sig.code) };
  if (sig.formula) return { label: "公式", inline: String(sig.formula), code: "" };
  if (Array.isArray(sig.features) && sig.features.length) return { label: "特征公式", inline: sig.features.join("；"), code: "" };
  return null;
}

/** 这次运行的种类该回哪一栏再算：{part, label}；回不去的（强化学习调参）是 null。 */
function reuseTarget(run) {
  if (PART_OF[run.kind]) return { part: PART_OF[run.kind], label: PART_NAMES[PART_OF[run.kind]] };
  if (CHECK_KINDS.has(run.kind)) return { part: "check", label: PART_NAMES.check };
  if (run.kind === "holdout" && run.spec && PART_OF[run.spec.kind]) return { part: "holdout", label: PART_NAMES.holdout };
  return null;
}

export class RunsPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.runs = [];
    this.kind = "";
    this.pool = "";
    this.strategy = "";
    this.shown = PAGE;
    this.runId = null;
    this.run = null;
    this.charts = null;
    this.seq = 0;
    this.listSeq = 0;
    this.kindSel = selectInput([["", "全部"]], "");
    this.poolSel = selectInput([["", "全部"]], "");
    this.kindSel.addEventListener("change", () => { this.kind = this.kindSel.value; this.shown = PAGE; this.paintList(); });
    this.poolSel.addEventListener("change", () => { this.pool = this.poolSel.value; this.shown = PAGE; this.paintList(); });
    this.strategyBox = h("div", { class: "q-slot" });
    this.list = h("nav", { class: "q-lib-list", "aria-label": "运行记录" });
    this.listMsg = h("div", { class: "q-slot" });
    this.moreSlot = h("div", { class: "q-slot" });
    this.side = panel("运行记录", { aside: `最近 ${LIMIT} 次，成果库引用着的一直留着` },
      h("div", { class: "q-form" }, h("div", { class: "q-filters" }, field("种类", this.kindSel), field("股票池", this.poolSel)), this.strategyBox),
      this.listMsg, this.list, this.moreSlot);
    this.detail = h("div", { class: "q-slot q-result-slot" });
    this.el = h("div", { class: "q-part" },
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.side), h("div", { class: "q-main" },
        h("a", { class: "btn btn-quiet btn-small q-back", href: "#/quant/runs" }, icon("back"), "全部运行"), this.detail)));
  }

  async show(sub) {
    this.runId = sub ? decodeURIComponent(sub) : null;
    listDetail(this, Boolean(this.runId), this.ctx.app);
    await this.loadList();
    if (this.runId) this.openRun(this.runId);
    else this.paintNone();
  }

  hide() {}

  // ---------------------------------------------------------------- 列表 ----
  async loadList() {
    const seq = (this.listSeq += 1);
    try {
      const { runs } = await qa.runs({ limit: LIMIT });
      if (seq !== this.listSeq) return;
      this.runs = runs || [];
      fill(this.listMsg);
    } catch (e) {
      if (seq !== this.listSeq) return;
      fill(this.listMsg, errorView(e, () => this.loadList()));
    }
    this.paintFilters();
    this.paintList();
  }

  /** 种类、股票池的下拉框只列记录里有的（种类的名字用后端给的 kind_name）。 */
  paintFilters() {
    const kinds = new Map();
    const pools = new Map();
    for (const r of this.runs) {
      if (!kinds.has(r.kind)) kinds.set(r.kind, r.kind_name || r.kind);
      if (r.pool && !pools.has(r.pool)) pools.set(r.pool, (this.ctx.stored().find((p) => p.id === r.pool) || {}).name || r.pool);
    }
    fill(this.kindSel, h("option", { value: "" }, "全部"), ...[...kinds].map(([k, n]) => h("option", { value: k }, n)));
    fill(this.poolSel, h("option", { value: "" }, "全部"), ...[...pools].map(([k, n]) => h("option", { value: k }, n)));
    if (!kinds.has(this.kind)) this.kind = "";
    if (!pools.has(this.pool)) this.pool = "";
    this.kindSel.value = this.kind;
    this.poolSel.value = this.pool;
  }

  filtered() {
    return this.runs.filter((r) => (!this.kind || r.kind === this.kind) && (!this.pool || r.pool === this.pool)
      && (!this.strategy || r.strategy_key === this.strategy));
  }

  paintList() {
    const rows = this.filtered();
    fill(this.strategyBox, this.strategy ? h("div", { class: "q-row" },
      h("span", { class: "hint" }, `只看同一个策略的运行（${rows.length} 次）`),
      h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => { this.strategy = ""; this.paintList(); } }, "看全部")) : null);
    if (!this.runs.length) {
      fill(this.list, h("div", { class: "q-pad" }, h("p", { class: "hint" }, "还没有运行记录。")));
      fill(this.moreSlot);
      return;
    }
    if (!rows.length) {
      fill(this.list, h("div", { class: "q-pad" }, h("p", { class: "hint" }, "没有符合这几个条件的运行。")));
      fill(this.moreSlot);
      return;
    }
    const names = (id) => (this.ctx.stored().find((p) => p.id === id) || {}).name || id;
    fill(this.list, ...rows.slice(0, this.shown).map((r) => h("a", {
      class: "q-lib-item", href: `#/quant/runs/${encodeURIComponent(r.id)}`, "aria-current": r.id === this.runId ? "true" : null,
    },
    h("span", { class: "q-lib-name" }, r.title),
    h("span", { class: "q-lib-meta" }, h("span", { class: "tag" }, r.kind_name || r.kind), r.place !== "local" ? h("span", { class: "tag" }, r.place_name || r.place) : null),
    h("span", { class: "q-lib-sub" }, [when(r.created_at), r.pool ? names(r.pool) : "", runLine(r)].filter(Boolean).join(" · ")))));
    fill(this.moreSlot, rows.length > this.shown ? h("div", { class: "q-lib-more" },
      h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => { this.shown += PAGE; this.paintList(); } },
        `再显示 ${Math.min(PAGE, rows.length - this.shown)} 条（还有 ${rows.length - this.shown} 条）`)) : null);
  }

  paintNone() {
    if (this.charts) this.charts.clear();
    this.charts = null;
    this.run = null;
    this.ctx.setStatus(this.runs.length ? `${this.runs.length} 次` : null);
    fill(this.detail, h("div", { class: "panel q-panel" }, emptyState(this.runs.length ? {
      title: "选一次看",
      text: "左边点一次运行，看它完整的结果（和当时那一栏里看到的一样）、规格、代码和数据指纹；可以拿去那一栏再算、存成结果、在笔记本中打开。",
    } : {
      title: "还没有运行记录",
      text: "因子、模型、资产配置、策略回测、扫描与验证、留出期验证，每做完一次就记成一次运行；从 Colab 导回的、笔记本里跑的也记在这里。",
    })));
    this.ctx.changed();
  }

  // ---------------------------------------------------------------- 一次 ----
  async openRun(id) {
    const seq = (this.seq += 1);
    this.paintList();
    if (!this.run || this.run.id !== id) fill(this.detail, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在读这次运行……"));
    try {
      const run = await qa.run(id);
      if (seq !== this.seq) return;
      await this.paintRun(run);
    } catch (e) {
      if (seq !== this.seq) return;
      this.run = null;
      fill(this.detail, errorView(e, () => this.openRun(id)));
    }
  }

  async paintRun(run) {
    const r = run.result;
    const kind = run.kind;
    let view = null;
    try {
      if (!r) view = null;
      else if (kind === "factor" || kind === "model") view = signalResult(this.ctx, r, { runId: run.id, kind, snapshot: true, tools: true });
      else if (kind === "backtest") view = backtestReport(this.ctx, r, { runId: run.id, actions: true });
      else if (kind === "allocation") view = allocResult(this.ctx, r);
      else if (CHECK_KINDS.has(kind)) view = await (await this.ctx.load("check")).viewFor(kind, r);
      else if (kind === "holdout") view = holdoutResult(this.ctx, r, null);
      else view = { el: genericResult(run), charts: null };
    } catch (e) {
      view = { el: errorView(new Error(`这次运行的结果没画出来：${e.message}`)), charts: null };
    }
    if (this.charts) this.charts.clear();
    this.charts = view ? view.charts : null;
    this.run = run;
    swap(this.detail, h("div", { class: "q-result" }, this.headPanel(run),
      view ? view.el : panel("结果", {}, h("div", { class: "q-pad" }, h("p", { class: "hint" }, "这次运行没有存完整的结果，只有上面的关键数。")))));
    this.status();
    this.ctx.changed();
  }

  /** 这次运行的身份：什么时候、在哪儿跑的、用的数据、代码；拿去再算、在笔记本中打开、存成结果、导出。 */
  headPanel(run) {
    const d = run.data || {};
    const pool = (this.ctx.stored().find((p) => p.id === run.pool) || {}).name || run.pool;
    const same = run.strategy_key ? this.runs.filter((x) => x.strategy_key === run.strategy_key).length : 0;
    const target = reuseTarget(run);
    const ownTools = run.kind === "factor" || run.kind === "model" || run.kind === "backtest";     // 结果自己带存、导出、笔记本
    const tools = [];
    if (target) {
      tools.push(h("button", { class: "btn btn-small", type: "button", onClick: () => this.reuse(run, target) },
        icon("forward"), `拿去「${target.label}」再算`));
    }
    if (!ownTools) {
      tools.push(h("button", { class: "btn btn-small", type: "button", onClick: () => openInNotebook(this.ctx.app, () => qa.runNotebook(run.id)) },
        icon("panel"), "在笔记本中打开"));
      const inner = run.kind === "holdout" ? (run.spec || {}).kind : null;
      const parts = inner === "backtest" ? CSV_BACKTEST : inner ? CSV_SIGNAL : [];
      const more = h("button", { class: "icon-btn", type: "button", "aria-label": "导出和更多" }, icon("more"));
      more.addEventListener("click", () => openMenu(more, [
        ...parts.map(([part, label]) => ({ label: `导出${label}（CSV）`, icon: "external",
          onClick: () => saveCsv(qa.jobCsvUrl(run.id, part), `${part}-${run.id}.csv`) })),
        parts.length ? { separator: true } : null,
        { label: "存成结果（钉住这次运行）", icon: "save",
          onClick: () => saveToLibrary(this.ctx.app, { kind: "result", run: run.id, name: run.title.slice(0, 60) }, KIND_NAMES) },
      ], "这次运行的更多操作"));
      tools.push(more);
    }
    const sc = scoring(run.spec);
    return panel("这次运行", { aside: [run.kind_name, run.place_name, when(run.created_at)].filter(Boolean).join(" · "), tools },
      kv([
        ["编号", run.id],
        ["标题", run.title],
        ["股票池", pool],
        ["数据", [d.first && d.last ? `${d.first} ~ ${d.last}` : "", isNum(d.symbols) ? `${d.symbols} 只` : "", d.digest ? `指纹 ${d.digest}` : ""].filter(Boolean).join(" · ")],
        ["在哪儿跑的", run.place_name],
        ["程序", run.program_text],                                   // 后端拼好的一句；以前的运行是"没有记录"
        sc ? [sc.label, sc.inline] : ["打分", null],
        ["同一个策略", same > 1 ? h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => this.sameStrategy(run.strategy_key) },
          `一共 ${same} 次，只看这些`) : null],
      ], { long: true }),
      sc && sc.code ? h("details", { class: "q-doc q-pad" }, h("summary", {}, `Python 代码（${sc.code.split("\n").length} 行，当时的全文）`),
        h("pre", { class: "q-code-view" }, sc.code)) : null);
  }

  sameStrategy(key) {
    this.strategy = key;
    this.kind = "";
    this.pool = "";
    this.kindSel.value = "";
    this.poolSel.value = "";
    this.shown = PAGE;
    this.paintList();
  }

  /** 拿去再算：规格填回那一栏的表单（那一栏没打开过的先造出来，不显示），再跳过去。 */
  async reuse(run, target) {
    const spec = run.spec || {};
    if (target.part === "check") {
      const check = await this.ctx.load("check");
      await check.loadRun(run.kind, spec, run.result || {});
      this.ctx.go(`check/${run.kind}`);
      return;
    }
    if (target.part === "holdout") {
      const part = await this.ctx.load(PART_OF[spec.kind]);
      if (part && part.loadSpec) part.loadSpec(spec);
      const ho = await this.ctx.load("holdout");
      if (ho && ho.pick) ho.pick(spec.kind);
      this.ctx.go("holdout");
      return;
    }
    const part = await this.ctx.load(target.part);
    if (part && part.loadSpec) part.loadSpec(spec);
    this.ctx.go(target.part);
  }

  status() {
    const run = this.run;
    if (!run) return;
    this.ctx.setStatus([run.kind_name, run.place_name, when(run.created_at), runLine(run)].filter(Boolean).join(" · "));
  }

  context() {
    const run = this.run;
    if (!run) return { label: "研究 · 运行记录", text: `研究 · 运行记录：最近 ${this.runs.length} 次运行。` };
    const text = `研究 · 运行记录「${run.title}」（${run.kind_name}，${run.place_name}，${when(run.created_at)}）：${runLine(run)}。按规则在历史数据上算的，不是推荐。`;
    return { label: "研究 · 运行记录", text: text.slice(0, 600) };
  }

  retheme() {
    if (this.charts) this.charts.redraw();
  }
}

/** 没有专门画法的运行（强化学习调参这类）：关键数和说明。 */
function genericResult(run) {
  const r = run.result || {};
  const s = run.summary || {};
  const pairs = Object.entries(s).filter(([, v]) => v !== null && typeof v !== "object").map(([k, v]) => [k, isNum(v) ? fx(v, 4) : String(v)]);
  return h("div", { class: "q-result" },
    pairs.length ? panel("关键数", { aside: "这一类运行在这里只列关键数和说明" }, kv(pairs, { long: true })) : null,
    (r.notes || []).length ? panel("说明", {}, h("div", { class: "q-pad" }, notes(r.notes))) : null);
}
