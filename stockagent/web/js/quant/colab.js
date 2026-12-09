// 研究 ·「Colab」：放到 Google Colab 上跑的（方案 8.9：要训练、要跑一阵的默认导出成笔记本，用户自己在 Colab 上跑，再把结果导回来）。
// 这一栏：怎么在 Colab 里打开、导回结果、导出过的每一份（下载、带了什么、指纹、导回了没有）、强化学习调参的两次（在这里导出）。
// 模型、用模型打分的回测在那两栏里导出（表单在那里），这里给去那两栏的入口。
// 说明全文取后端：GET colab 的 what（how、not_run_on_colab、各次调参的 notes），每份导出的 describe、warnings。
// 后端：GET colab、POST colab/export（rl_tune 是后台任务：先联网取行情，取完导出）、下载 /api/runtime/colab/{任务号}/files/{文件名}、
// 导回 POST /api/runtime/colab/import（docs/tx-quant-notes.md 第 5 节、docs/tx-runtime-notes.md 9.1）。地址：#/quant/colab。

import { emptyState, fill, h, icon, swap, toast } from "../ui.js";
import { qa } from "./api.js";
import { downloadButton, importButton, importedLine } from "./colabui.js";
import { errorView, kv, notes, panel, TaskBox, when } from "./common.js";

// 能导出的几样在哪儿导：模型、回测在那两栏（表单在那里），强化学习调参在这一栏
const WHERE = {
  model: { part: "model", label: "模型", how: "在哪儿训练选 Colab，再点「导出到 Colab」" },
  backtest: { part: "backtest", label: "策略回测", how: "打分用模型、模型在哪儿训练选 Colab，再点「导出到 Colab」" },
};

export class ColabPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.data = null;          // GET colab：{exports, what}
    this.fresh = null;         // 刚导出的那份的任务号（列表里标出来）
    this.seq = 0;
    this.tasks = {};           // 强化学习调参每一次一个进度块（第几次 → TaskBox）
    this.imp = importButton(ctx, () => this.load());
    this.howSlot = h("div", { class: "q-slot" });
    this.whatSlot = h("div", { class: "q-slot" });
    this.listSlot = h("div", { class: "q-slot" });
    this.roundsSlot = h("div", { class: "q-slot" });
    this.msg = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part" },
      h("div", { class: "q-split" },
        h("div", { class: "q-side" },
          panel("放到 Colab 上", { aside: "导出成笔记本，在 Colab 上从上到下跑，结果导回这里" },
            this.howSlot,
            h("div", { class: "q-pad q-colab" }, h("div", { class: "q-row" }, this.imp.el), this.imp.out)),
          panel("能导出的", {}, this.whatSlot)),
        h("div", { class: "q-main" }, this.msg, this.listSlot, this.roundsSlot)));
  }

  async show() {
    await this.load();
  }

  hide() {}

  async load() {
    const seq = (this.seq += 1);
    if (!this.data) fill(this.listSlot, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在读导出过的……"));
    try {
      const data = await qa.colab();
      if (seq !== this.seq) return;
      this.data = data;
      fill(this.msg);
    } catch (e) {
      if (seq !== this.seq) return;
      fill(this.msg, errorView(e, () => this.load()));
      fill(this.listSlot);
      return;
    }
    this.paint();
    this.attach();
  }

  what() {
    return (this.data && this.data.what) || {};
  }

  paint() {
    const w = this.what();
    fill(this.howSlot, h("div", { class: "q-pad q-colab" },
      (w.how || []).length ? h("ol", { class: "q-steps" }, ...w.how.map((s) => h("li", {}, s))) : null,
      w.not_run_on_colab ? h("p", { class: "hint" }, w.not_run_on_colab) : null));
    fill(this.whatSlot, h("ul", { class: "q-colab-what" }, ...(w.what || []).map((x) => {
      const where = WHERE[x.id];
      return h("li", {},
        h("div", { class: "q-colab-line" }, h("b", {}, x.name),
          where ? h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => this.ctx.go(where.part) }, icon("forward"), `去「${where.label}」`)
            : h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => this.roundsSlot.scrollIntoView({ block: "start" }) }, icon("forward"), "在这一栏导出")),
        h("p", { class: "hint" }, where ? `在「${where.label}」里${where.how}。` : "下面「强化学习调参」那块，每一次一个按钮。"));
    })));
    this.paintList();
    this.paintRounds();
    this.status();
    this.ctx.changed();
  }

  // ---------------------------------------------------------------- 导出过的 ----
  paintList() {
    const exps = ((this.data && this.data.exports) || []).slice().sort((a, b) => String(b.created || "").localeCompare(String(a.created || "")));
    if (!exps.length) {
      swap(this.listSlot, h("div", { class: "panel q-panel" }, emptyState({
        title: "还没有导出过",
        text: "模型、用模型打分的回测在那两栏里导出；强化学习调参在下面导出。导出以后在这里下载笔记本、导回结果。",
      })));
      return;
    }
    const kinds = this.what().kinds || {};
    const imported = exps.filter((x) => x.imported).length;
    swap(this.listSlot, panel("导出过的", { aside: `${exps.length} 份，导回过 ${imported} 份；新的在上` },
      h("div", { class: "q-colab-list" }, ...exps.map((exp) => this.exportItem(exp, kinds)))));
  }

  exportItem(exp, kinds) {
    const fp = exp.fingerprints || {};
    const sum = exp.imported && exp.imported.summary;
    return h("article", { class: `q-colab-item${exp.job_id === this.fresh ? " is-fresh" : ""}` },
      h("div", { class: "q-colab-line" }, h("b", { class: "q-colab-title" }, exp.title || exp.job_id),
        h("span", { class: "q-lib-meta" }, h("span", { class: "tag" }, kinds[exp.kind] || exp.kind),
          exp.imported ? h("span", { class: "tag tag-ok" }, "已经导回") : h("span", { class: "tag" }, "还没导回"),
          exp.job_id === this.fresh ? h("span", { class: "tag" }, "刚导出的") : null)),
      h("p", { class: "q-lib-sub" }, [`任务号 ${exp.job_id}`, exp.created ? `${when(exp.created)} 导出` : ""].filter(Boolean).join(" · ")),
      (exp.downloads || []).length ? h("div", { class: "q-row" }, ...exp.downloads.map((f) => downloadButton(exp.job_id, f))) : null,
      (exp.warnings || []).length ? h("div", { class: "notice-box" }, ...exp.warnings.map((t) => h("p", {}, t))) : null,
      (exp.describe || []).length ? h("details", { class: "q-doc" }, h("summary", {}, "带了什么、在 Colab 上做什么"), notes(exp.describe)) : null,
      h("p", { class: "hint q-mono-line" }, `指纹：代码 ${fp.code || "—"} · 参数 ${fp.params || "—"} · 数据 ${fp.data || "—"}（导回时逐个核对，对不上就拒收）`),
      sum ? importedLine(this.ctx, sum) : null);
  }

  // ---------------------------------------------------------------- 强化学习调参 ----
  paintRounds() {
    const w = this.what();
    const rounds = w.rl_tune_rounds || [];
    const item = (w.what || []).find((x) => x.id === "rl_tune");
    if (!rounds.length || !item) {
      fill(this.roundsSlot);
      return;
    }
    fill(this.roundsSlot, panel(item.name, { aside: `${rounds.length} 次，设置和 README 里调过的一样` },
      h("div", { class: "q-colab-list" }, ...rounds.map((rd) => this.roundCard(rd)))));
  }

  roundCard(rd) {
    const task = this.tasks[rd.round] || (this.tasks[rd.round] = new TaskBox({ onResult: (r) => this.exported(r) }));
    const total = (rd.tune || 0) + (rd.holdout || 0);
    const btn = h("button", { class: "btn btn-small", type: "button", disabled: task.busy ? true : null },
      icon("forward"), `导出第 ${rd.round} 次（先联网取 ${total} 只的日线）`);
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      await task.run(() => qa.colabExport("rl_tune", { round: rd.round }));
      btn.disabled = false;
    });
    return h("article", { class: "q-colab-item" },
      h("div", { class: "q-colab-line" }, h("b", { class: "q-colab-title" }, `第 ${rd.round} 次调参`), h("span", { class: "q-lib-sub" }, `行情截到 ${rd.end}`)),
      kv([
        ["从哪个方案出发", rd.base_title],
        ["股票", `调参用 ${rd.tune} 只、检验用 ${rd.holdout} 只`],
        ["怎么挑", `训练期里 ${rd.folds} 段滚动验证 × ${rd.seeds} 个随机种子打分`],
        ["测试期检验", `${rd.test_seeds} 个随机种子取平均`],
        ["调的旋钮", `${rd.knobs} 个`],
      ], { long: true }),
      (rd.notes || []).length ? notes(rd.notes) : null,
      h("div", { class: "q-row" }, btn),
      task.el);
  }

  /** 调参的导出做完了：任务的结果就是这份导出（带下载地址）。刷新列表，把它标成"刚导出的"。 */
  exported(exp) {
    if (!exp || !exp.job_id) return;
    this.fresh = exp.job_id;
    toast(`导出好了：${exp.title || exp.job_id}`);
    this.load();
  }

  /** 进来时，要是有正在跑的调参导出（刷新以前点的），接到那一次的进度块上。 */
  async attach() {
    try {
      const { jobs } = await qa.jobs("colab_export");
      for (const job of jobs || []) {
        const p = job.params || {};
        const task = this.tasks[p.round];
        if (p.what === "rl_tune" && task && !task.busy && (job.state === "running" || job.state === "queued")) {
          task.run(async () => ({ job }));
        }
      }
    } catch (e) { /* 拿不到就算了，任务照样在后台跑 */ }
  }

  status() {
    const exps = (this.data && this.data.exports) || [];
    this.ctx.setStatus(exps.length ? `导出过 ${exps.length} 份 · 导回过 ${exps.filter((x) => x.imported).length} 份` : null);
  }

  context() {
    const exps = (this.data && this.data.exports) || [];
    const w = this.what();
    const text = `研究 · Colab：导出过 ${exps.length} 份，导回过 ${exps.filter((x) => x.imported).length} 份。${w.not_run_on_colab || ""}`;
    return { label: "研究 · Colab", text: text.slice(0, 600) };
  }
}
