// 研究 ·「因子」：写一个打分（公式，或者 Python 代码），在一个股票池上看它和之后的收益有没有关系——
// IC、分层、换手、衰减、逐年，四项及格线；能看某一天的排名、存进成果库、在笔记本中打开、导出 CSV。
// 后端：POST factor/evaluate（任务），结果见 results.js。Python 代码要过运行环境的门槛（api.js 自动带口令）。

import { emptyState, fill, h, icon, swap } from "../ui.js";
import { qa } from "./api.js";
import { attachRunning, compact, errorView, field, fx, lastRun, noPools, panel, TaskBox } from "./common.js";
import { EvalSettings, SignalEditor } from "./forms.js";
import { signalResult } from "./results.js";

export class FactorPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.result = null;
    this.runId = null;
    this.charts = null;
    this.picker = ctx.picker(() => fill(this.msg));
    this.editor = new SignalEditor(ctx, { use: "factor", key: "factor" });
    this.settings = new EvalSettings("factor");
    this.task = new TaskBox({ onResult: (r, job) => this.showResult(r, job.id) });
    this.msg = h("div", { class: "q-slot" });
    this.resultSlot = h("div", { class: "q-slot q-result-slot" });
    const run = h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run() }, icon("forward"), "评估这个因子");
    this.form = panel("因子", { aside: "看打分高的之后是不是涨得多" },
      h("div", { class: "q-form" }, field("股票池", this.picker.el), this.editor.el),
      h("div", { class: "q-form q-form-sep" }, h("span", { class: "q-sub" }, "怎么评估"), this.settings.el, h("div", { class: "q-row" }, run)),
      this.task.el, this.msg);
    this.none = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" }, this.none,
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.form), h("div", { class: "q-main" }, this.resultSlot)));
  }

  show() {
    const has = this.ctx.stored().length > 0;
    fill(this.none, has ? null : noPools(this.ctx.go));
    if (!this.result) this.paintEmpty();
    else this.status();
    attachRunning(this.task, ["factor"]);
  }

  paintEmpty() {
    const last = h("button", { class: "btn btn-small", type: "button", onClick: () => this.openLast() }, "看上一次的结果");
    fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({
      title: "还没有结果",
      text: "写好打分、选好股票池，点「评估这个因子」。算的是每天按打分排名、和之后几天的收益排名的相关（IC），再分层看收益、换手和成本。",
    }), h("div", { class: "q-pad q-center" }, last)));
  }

  async openLast() {
    try {
      const pool = this.picker.value();
      const run = await lastRun("factor", pool) || await lastRun("factor");
      if (!run) {
        fill(this.msg, h("p", { class: "hint q-pad" }, "还没有算过因子。"));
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

  /** 照表单拼一份因子规格；填得不对抛出错误。留出期验证拿它当底。 */
  readSpec() {
    const pool = this.picker.value();
    if (!pool) throw new Error("先选一个股票池（还没有的话去「数据仓」下载）");
    return compact({ kind: "factor", pool, ...this.editor.read(), ...this.settings.read() });
  }

  /** 换成一份规格（运行记录"再算一遍"、留出期页"去「因子」改"时用）。 */
  loadSpec(spec) {
    if (!spec) return;
    if (spec.pool) this.ctx.setPool(spec.pool);
    this.editor.load(spec);
    this.settings.load(spec);
  }

  /** 一句话说表单里的这个因子（留出期页顶上用）。 */
  describe() {
    try {
      const spec = this.readSpec();
      const pool = (this.ctx.stored().find((p) => p.id === spec.pool) || {}).name || spec.pool;
      return `${pool}：${spec.code ? "Python 代码写的打分" : spec.formula}，持有 ${spec.horizon ?? 5} 天`;
    } catch (e) {
      return `「因子」里还没填好：${e.message}`;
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
    await this.task.run(() => qa.factor(spec));
  }

  showResult(result, runId) {
    if (this.charts) this.charts.clear();
    const { el, charts } = signalResult(this.ctx, result, { runId, kind: "factor" });
    this.charts = charts;
    this.result = result;
    this.runId = runId;
    swap(this.resultSlot, el);
    this.status();
    this.ctx.changed();
  }

  status() {
    const s = (this.result || {}).summary || {};
    this.ctx.setStatus(`IC 均值 ${fx(s.ic_mean, 4)} · t ${fx(s.t, 2)} · 多空夏普 ${fx(s.long_short_sharpe, 2)}`);
  }

  hide() {}

  context() {
    if (!this.result) return { label: "研究 · 因子", text: "研究 · 因子：还没有结果" };
    const r = this.result;
    const s = r.summary || {};
    const spec = r.spec || {};
    const what = spec.code ? "Python 代码写的打分" : `公式 ${spec.formula}`;
    const checks = (r.checks || []).map((c) => `${c.name}${c.passed ? "过" : "没过"}`).join("、");
    const text = `研究 · 因子评估（${(r.data || {}).pool}，${what}，持有 ${spec.horizon} 天）：IC 均值 ${fx(s.ic_mean, 4)}，t ${fx(s.t, 2)}，` +
      `多空年化扣成本 ${fx((s.long_short_net_annual || 0) * 100, 1)}%，多空夏普 ${fx(s.long_short_sharpe, 2)}；及格线：${checks}。按规则在历史数据上算的，不是推荐。`;
    return { label: "研究 · 因子评估", text: text.slice(0, 600) };
  }

  retheme() {
    if (this.charts) this.charts.redraw();
  }
}
