// 研究 ·「模型」：几个因子公式当特征，岭回归 / 逻辑回归滚动训练成一个打分，打分全是样本外的；评估和因子一样
// （IC、分层、换手、衰减、及格线），另有每次训练的记录。深度学习模板（多层感知机）只在 Colab 上跑；岭回归、逻辑回归也能放到
// Colab 上训练（方案 8.9：要跑一阵的默认导出到 Colab），导回以后的数和本机算的一样。后端：POST model/evaluate、POST colab/export。

import { emptyState, fill, h, icon, segmented, swap } from "../ui.js";
import { qa } from "./api.js";
import { attachRunning, compact, errorView, field, fx, lastRun, noPools, panel, recall, remember, TaskBox } from "./common.js";
import { exportCard } from "./colabui.js";
import { EvalSettings, ModelEditor } from "./forms.js";
import { signalResult } from "./results.js";

export class ModelPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.result = null;
    this.runId = null;
    this.charts = null;
    this.where = recall("model-where", "local") === "colab" ? "colab" : "local";
    this.picker = ctx.picker(() => fill(this.msg));
    this.editor = new ModelEditor(ctx, { key: "model", onModel: () => this.syncWhere() });
    this.settings = new EvalSettings("model");
    this.task = new TaskBox({ onResult: (r, job) => this.showResult(r, job.id) });
    this.msg = h("div", { class: "q-slot" });
    this.resultSlot = h("div", { class: "q-slot q-result-slot" });
    this.whereSeg = segmented([["local", "本机"], ["colab", "Colab"]], this.where, (v) => { this.where = v; remember("model-where", v); this.syncWhere(); }, "在哪儿训练");
    this.whereHint = h("p", { class: "q-field-hint" });
    this.runBtn = h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run() });
    this.form = panel("模型", { aside: "几个因子合成一个打分，滚动训练，只看样本外" },
      h("div", { class: "q-form" }, field("股票池", this.picker.el), this.editor.el),
      h("div", { class: "q-form q-form-sep" }, h("span", { class: "q-sub" }, "怎么评估"), this.settings.el,
        h("div", { class: "q-row q-where" }, h("span", { class: "q-sub" }, "在哪儿训练"), this.whereSeg.el), this.whereHint,
        h("div", { class: "q-row" }, this.runBtn)),
      this.task.el, this.msg);
    this.none = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" }, this.none,
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.form), h("div", { class: "q-main" }, this.resultSlot)));
    this.syncWhere();
  }

  /** 深度学习模板只能在 Colab 上；按钮的字跟着"在哪儿"变。 */
  syncWhere() {
    const deep = this.editor.isDeep;
    const where = deep ? "colab" : this.where;
    this.whereSeg.set(where);
    fill(this.runBtn, icon("forward"), where === "colab" ? "导出到 Colab" : "训练并评估");
    this.whereHint.textContent = deep
      ? "深度学习模板只在 Colab 上跑：导出一个笔记本，在 Colab 上训练完把结果压缩包导回来，在这里评估、记成一次运行。"
      : where === "colab"
        ? "导出一个自带数据的笔记本，在 Colab 上训练；导回以后在这里评估，数和本机算的一样（同一段代码）。"
        : "在这台电脑上训练：每隔几天重训一次，几只、几年的池子几秒到几十秒。";
  }

  show() {
    fill(this.none, this.ctx.stored().length ? null : noPools(this.ctx.go));
    if (!this.result) this.paintEmpty();
    else this.status();
    attachRunning(this.task, ["model"]);
  }

  paintEmpty() {
    const last = h("button", { class: "btn btn-small", type: "button", onClick: () => this.openLast() }, "看上一次的结果");
    fill(this.resultSlot, h("div", { class: "panel q-panel" }, emptyState({
      title: "还没有结果",
      text: "写几个特征、选好模型，点「训练并评估」。第 t 天的打分只用 t 天以前已经揭晓的样本训练，所以下面的 IC 都是样本外的。",
    }), h("div", { class: "q-pad q-center" }, last)));
  }

  async openLast() {
    try {
      const run = await lastRun("model", this.picker.value()) || await lastRun("model");
      if (!run) {
        fill(this.msg, h("p", { class: "hint q-pad" }, "还没有训练过模型。"));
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

  /** 照表单拼一份模型规格；填得不对抛出错误。留出期验证拿它当底。 */
  readSpec() {
    const pool = this.picker.value();
    if (!pool) throw new Error("先选一个股票池（还没有的话去「数据仓」下载）");
    return compact({ kind: "model", pool, ...this.editor.read(), ...this.settings.read() });
  }

  /** 换成一份规格（运行记录"再算一遍"、留出期页"去「模型」改"时用）。 */
  loadSpec(spec) {
    if (!spec) return;
    if (spec.pool) this.ctx.setPool(spec.pool);
    this.editor.load(spec);
    this.settings.load(spec);
    this.syncWhere();
  }

  /** 一句话说表单里的这个模型（留出期页顶上用）。 */
  describe() {
    try {
      const spec = this.readSpec();
      const pool = (this.ctx.stored().find((p) => p.id === spec.pool) || {}).name || spec.pool;
      const name = String(((this.ctx.meta() || {}).models || {})[spec.model] || spec.model).replace(/（.*）$/, "");
      return `${pool}：${name}，${(spec.features || []).length} 个特征，持有 ${spec.horizon ?? 5} 天`;
    } catch (e) {
      return `「模型」里还没填好：${e.message}`;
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
    if (this.editor.isDeep || this.where === "colab") {
      this.runBtn.disabled = true;
      fill(this.msg, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在打包笔记本和数据……"));
      try {
        const exp = await qa.colabExport("model", spec);
        if (this.charts) this.charts.clear();
        this.charts = null;
        this.result = null;
        fill(this.msg);
        swap(this.resultSlot, exportCard(this.ctx, exp, { onImported: () => {} }));
      } catch (e) {
        fill(this.msg, errorView(e));
      }
      this.runBtn.disabled = false;
      return;
    }
    await this.task.run(() => qa.model(spec));
  }

  showResult(result, runId) {
    if (this.charts) this.charts.clear();
    const { el, charts } = signalResult(this.ctx, result, { runId, kind: "model" });
    this.charts = charts;
    this.result = result;
    this.runId = runId;
    swap(this.resultSlot, el);
    this.status();
    this.ctx.changed();
  }

  status() {
    const s = (this.result || {}).summary || {};
    const m = (this.result || {}).model || {};
    this.ctx.setStatus(`样本外 IC ${fx(s.ic_mean, 4)} · 训练时 ${fx(m.train_ic, 4)} · t ${fx(s.t, 2)}`);
  }

  context() {
    if (!this.result) return { label: "研究 · 模型", text: "研究 · 模型：还没有结果" };
    const r = this.result;
    const s = r.summary || {};
    const m = r.model || {};
    const text = `研究 · 模型评估（${(r.data || {}).pool}，${m.kind_name || m.kind}，特征：${(m.features || []).join("；")}）：` +
      `样本外 IC 均值 ${fx(s.ic_mean, 4)}，t ${fx(s.t, 2)}，训练时 IC ${fx(m.train_ic, 4)}；多空夏普 ${fx(s.long_short_sharpe, 2)}。按规则在历史数据上算的，不是推荐。`;
    return { label: "研究 · 模型评估", text: text.slice(0, 600) };
  }

  retheme() {
    if (this.charts) this.charts.redraw();
  }
}
