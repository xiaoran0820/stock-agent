// 研究 ·「成果库」：存下来的因子、模型、策略（规格、代码、算出来的值、数据指纹、关键数）和结果（钉住一次运行）。
// 存之前后端截短数据重算几遍查偷看未来；一键更新是同一个规格用新数据重算、再查一遍，过了才换，每次记一行历史；可选每天自动更新。
// 后端：GET library、GET / POST / DELETE library/{id}、…/update（任务）、…/edit、…/export、…/notebook（docs/tx-quant-notes.md 2.9）。
// 地址：#/quant/library[/<编号>]。存进来的入口在各栏结果上（common.saveToLibrary），这里只看、改、更新、导出、删。

import { emptyState, fill, h, icon, isNum, openMenu, openSheet, segmented, swap, toast } from "../ui.js";
import { qa } from "./api.js";
import { errorView, field, fx, int, kv, listDetail, notes, openInNotebook, panel, pct, ret, spct, table, TaskBox, when } from "./common.js";
import { formatParams } from "./forms.js";
import { holdoutLine, KIND_NAMES, runLine, saveCsv } from "./results.js";

const FILTERS = [["", "全部"], ["factor", "因子"], ["model", "模型"], ["strategy", "策略"], ["result", "结果"]];
// 拿去再算：成果库的种类 → 哪一栏
const PART_OF = { factor: "factor", model: "model", strategy: "backtest" };
const PART_NAMES = { factor: "因子", model: "模型", backtest: "策略回测" };

/** 关键数（latest.figures）里认得的几样，按种类挑着写。 */
function figureItems(kind, f) {
  if (!f) return [];
  if (kind === "factor" || kind === "model" || isNum(f.ic_mean)) {
    return [
      { k: "IC 均值", v: fx(f.ic_mean, 4), s: isNum(f.t) ? `t = ${fx(f.t, 2)}` : null },
      isNum(f.icir) ? { k: "ICIR", v: fx(f.icir, 3) } : null,
      isNum(f.long_short_net_annual) ? { k: "多空年化（扣成本）", v: ret(f.long_short_net_annual) } : null,
      isNum(f.days) ? { k: "天数", v: int(f.days) } : null,
    ];
  }
  return [
    isNum(f.sharpe) ? { k: "夏普", v: fx(f.sharpe, 2), s: isNum(f.tries) && f.tries > 1 ? `试过 ${f.tries} 组参数` : null } : null,
    isNum(f.annual_return) ? { k: "年化", v: ret(f.annual_return), s: isNum(f.total_return) ? `总收益 ${spct(f.total_return, 0)}` : null } : null,
    isNum(f.max_drawdown) ? { k: "最大回撤", v: spct(f.max_drawdown) } : null,
    isNum(f.buy_hold_return) ? { k: "同期买入持有", v: ret(f.buy_hold_return, 0), s: "总收益，不算成本" } : null,
    isNum(f.orders) ? { k: "委托", v: int(f.orders) } : null,
  ];
}

/** 列表里一行的小字：关键数挑一两样。 */
function figureLine(item) {
  const f = (item.latest || {}).figures || {};
  if (isNum(f.ic_mean)) return `IC ${fx(f.ic_mean, 4)} · t ${fx(f.t, 2)}`;
  if (isNum(f.sharpe)) return `夏普 ${fx(f.sharpe, 2)} · 年化 ${spct(f.annual_return)}`;
  return "";
}

/** 偷看未来的检查：过 / 没过 / 不查（结果不重算）。 */
function checkTag(check) {
  if (!check || check.ok === null || check.ok === undefined) return h("span", { class: "tag" }, "不查");
  return h("span", { class: `tag ${check.ok ? "tag-ok" : "tag-watch"}` }, check.ok ? "检查过了" : "没过检查");
}

/** 规格一行一项（存下的是什么）。 */
function specPairs(ctx, item) {
  const s = item.spec || {};
  const pool = (ctx.stored().find((p) => p.id === s.pool) || {}).name || s.pool;
  const sig = s.signal || s;
  const what = sig.code ? "Python 代码（在下面）" : sig.formula || (sig.features ? sig.features.join("；") : null);
  const models = (ctx.meta() || {}).models || {};
  const pairs = [["股票池", pool]];
  if (item.kind === "result") {
    const latest = item.latest || {};
    // 运行的标题、种类的中文名到运行记录里查（LibraryPart.pinned），先放编号
    return [...pairs, ["钉住的运行", latest.run ? h("span", { "data-role": "pinned" }, latest.run) : null]];
  }
  pairs.push([sig.features ? "特征" : "打分", what]);
  pairs.push(["参数", Object.keys(sig.params || {}).length ? formatParams(sig.params) : null]);
  if (sig.model) pairs.push(["模型", String(models[sig.model] || sig.model)]);
  if (sig.train_days) pairs.push(["训练窗口", `${sig.window === "expanding" ? "扩张" : "滚动"} ${sig.train_days} 天，每 ${sig.retrain_every} 天重训`]);
  if (item.kind === "strategy") {
    pairs.push(["持有只数", s.hold], ["调仓间隔", isNum(s.rebalance) ? `${s.rebalance} 个交易日` : null],
      ["权重办法", (((ctx.meta() || {}).allocation_methods || {})[s.weighting] || {}).name || s.weighting]);
  } else {
    pairs.push(["持有几天", s.horizon], ["分几层", s.groups], ["单边成本", isNum(s.cost_bps) ? `${fx(s.cost_bps, 1)} 基点` : null]);
  }
  pairs.push(["区间", s.start || s.end ? `${s.start || "最早"} ~ ${s.end || "最新"}` : "全段（设了留出期的到它以前）"]);
  return pairs;
}

export class LibraryPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.items = [];
    this.filter = "";
    this.itemId = null;
    this.item = null;
    this.seq = 0;
    this.listSeq = 0;
    this.filterSeg = segmented(FILTERS, this.filter, (v) => { this.filter = v; this.paintList(); }, "看哪一种");
    this.list = h("nav", { class: "q-lib-list", "aria-label": "成果库里的项" });
    this.listMsg = h("div", { class: "q-slot" });
    this.side = panel("成果库", { aside: "存下来的因子、模型、策略和结果" },
      h("div", { class: "q-form" }, h("div", { class: "q-row" }, this.filterSeg.el)), this.listMsg, this.list);
    this.task = new TaskBox({ onResult: (r) => this.updated(r) });
    this.detail = h("div", { class: "q-slot q-result-slot" });
    this.el = h("div", { class: "q-part" },
      h("div", { class: "q-split" }, h("div", { class: "q-side" }, this.side), h("div", { class: "q-main" },
        h("a", { class: "btn btn-quiet btn-small q-back", href: "#/quant/library" }, icon("back"), "成果库里的全部"), this.detail)));
  }

  async show(sub) {
    this.itemId = sub ? decodeURIComponent(sub) : null;
    listDetail(this, Boolean(this.itemId), this.ctx.app);
    await this.loadList();
    if (this.itemId) this.openItem(this.itemId);
    else this.paintNone();
  }

  hide() {}

  // ---------------------------------------------------------------- 列表 ----
  async loadList() {
    const seq = (this.listSeq += 1);
    try {
      const { items } = await qa.library();
      if (seq !== this.listSeq) return;
      this.items = items || [];
      fill(this.listMsg);
    } catch (e) {
      if (seq !== this.listSeq) return;
      fill(this.listMsg, errorView(e, () => this.loadList()));
    }
    this.paintList();
  }

  paintList() {
    const shown = this.items.filter((it) => !this.filter || it.kind === this.filter);
    if (!this.items.length) {
      fill(this.list, h("div", { class: "q-pad" }, h("p", { class: "hint" }, "还是空的。")));
      return;
    }
    if (!shown.length) {
      fill(this.list, h("div", { class: "q-pad" }, h("p", { class: "hint" }, `没有「${(FILTERS.find(([v]) => v === this.filter) || [])[1]}」。`)));
      return;
    }
    fill(this.list, ...shown.map((it) => h("a", {
      class: "q-lib-item", href: `#/quant/library/${encodeURIComponent(it.id)}`,
      "aria-current": it.id === this.itemId ? "true" : null,
    },
    h("span", { class: "q-lib-name" }, it.name),
    h("span", { class: "q-lib-meta" }, h("span", { class: "tag" }, it.kind_name || KIND_NAMES[it.kind] || it.kind), checkTag(it.check),
      it.auto_update ? h("span", { class: "tag" }, "自动更新") : null),
    h("span", { class: "q-lib-sub" }, [figureLine(it), `更新于 ${when(it.updated_at)}`].filter(Boolean).join(" · ")))));
  }

  paintNone() {
    this.item = null;
    this.ctx.setStatus(this.items.length ? `${this.items.length} 项` : null);
    fill(this.detail, h("div", { class: "panel q-panel" }, emptyState(this.items.length ? {
      title: "选一项看",
      text: "左边点一项，看它存下的规格、偷看未来的检查、关键数和每次更新的记录；可以一键用新数据更新、导出算出来的值、在笔记本中打开。",
    } : {
      title: "成果库是空的",
      text: "在因子、模型的结果上点「存进成果库」，回测结果上点「存成策略」，或者在回测结果的更多菜单里「存成结果」（钉住那次运行）。存之前会截短数据重算几遍，查会不会偷看未来，没过的存不进来。",
    })));
    this.ctx.changed();
  }

  // ---------------------------------------------------------------- 一项 ----
  async openItem(id) {
    const seq = (this.seq += 1);
    this.paintList();
    if (!this.item || this.item.id !== id) fill(this.detail, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在读……"));
    try {
      const item = await qa.libraryItem(id);
      if (seq !== this.seq) return;
      this.item = item;
      this.paintItem();
    } catch (e) {
      if (seq !== this.seq) return;
      this.item = null;
      fill(this.detail, errorView(e, () => this.openItem(id)));
    }
  }

  paintItem() {
    const it = this.item;
    const latest = it.latest || {};
    const d = latest.data || {};
    const f = latest.figures || {};
    const isResult = it.kind === "result";
    const partId = PART_OF[it.kind];
    const tools = [];
    if (!isResult) {
      tools.push(h("button", { class: "btn btn-small", type: "button", disabled: this.task.busy ? true : null, onClick: () => this.update() },
        icon("history"), "用新数据更新"));
    }
    const notebook = () => openInNotebook(this.ctx.app, () => qa.itemNotebook(it.id));
    // 窄屏（< 600）三个按钮会折成三行、「更多」单独一行：这时「在笔记本中打开」收进「更多」里（样式 .q-wide-only）
    tools.push(h("button", { class: "btn btn-small q-wide-only", type: "button", onClick: notebook }, icon("panel"), "在笔记本中打开"));
    const more = h("button", { class: "icon-btn", type: "button", "aria-label": "导出和更多" }, icon("more"));
    more.addEventListener("click", () => openMenu(more, [
      this.ctx.app.stageWidth(this.el) < 600 && { label: "在笔记本中打开", icon: "panel", onClick: notebook },
      partId && { label: `拿去「${PART_NAMES[partId]}」再算`, icon: "forward", onClick: () => this.reuse(partId) },
      isResult && latest.run && { label: "看钉住的那次运行", icon: "history", onClick: () => this.ctx.go(`runs/${encodeURIComponent(latest.run)}`) },
      { separator: true },
      !isResult && it.has_values && { label: "导出算出来的值（CSV）", icon: "external", onClick: () => saveCsv(qa.itemExportUrl(it.id, "csv"), `${it.name}.csv`) },
      { label: isResult ? "导出这次运行（JSON）" : "导出规格和值（JSON）", icon: "external", onClick: () => saveCsv(qa.itemExportUrl(it.id, "json"), `${it.name}.json`) },
      { separator: true },
      { label: "改名字和备注", icon: "pencil", onClick: () => this.edit() },
      { label: "删掉", icon: "trash", confirm: "再点一下删掉（存下的值和历史一起删，运行记录还在）", onClick: () => this.remove() },
    ], "成果库这一项的更多操作"));
    tools.push(more);

    const auto = h("input", { type: "checkbox", checked: Boolean(it.auto_update), disabled: isResult ? true : null });
    auto.addEventListener("change", () => this.setAuto(auto));
    const head = panel(it.name, { aside: [it.kind_name || KIND_NAMES[it.kind], `更新于 ${when(it.updated_at)}`, `存于 ${when(it.created_at)}`].join(" · "), tools },
      h("div", { class: "q-pad" },
        it.note ? h("p", { class: "q-base-text" }, it.note) : null,
        h("p", { class: "q-setting-line" }, [d.first && d.last ? `数据 ${d.first} ~ ${d.last}` : "", isNum(d.symbols) ? `${d.symbols} 只` : "",
          d.digest ? `数据指纹 ${d.digest.slice(0, 8)}` : "", latest.place === "colab" ? "在 Colab 上算的" : ""].filter(Boolean).join(" · ")),
        holdoutLine(f.holdout),
        isResult ? h("p", { class: "hint" }, "「结果」钉住的是一次做完的运行，不再重算，也不能更新；要新的就重新跑一次再存。")
          : h("label", { class: "check" }, auto, "每天用新数据自动更新（重算以后再查一遍偷看未来，过了才换）")),
      this.task.el,
      h("div", { class: "q-slot", "data-role": "update-msg" }));
    this.updateMsg = head.querySelector("[data-role=update-msg]");

    const check = it.check || {};
    const checkPanel = panel("偷看未来的检查", { aside: isResult ? "结果不重算，不查" : "截短数据重算几遍，截断点以前的值要一样" },
      h("div", { class: "q-pad" },
        h("div", { class: check.ok === false ? "notice-box q-warn" : check.ok ? "q-done" : "" }, h("p", {}, check.text || "—"))),
      (check.points || []).length ? table([
        { label: "截在", get: (p) => p.cutoff, cls: "text" },
        { label: "位置", get: (p) => pct(p.point, 0) },
        { label: "比了几个值", get: (p) => int(p.compared) },
      ], check.points, { caption: "截断点和比过的值" }) : null,
      isNum(check.rtol) ? h("p", { class: "hint q-pad" }, `一样的意思：相对差不超过 ${check.rtol}、绝对差不超过 ${check.atol}；有值的变成没值也算变。`) : null);

    const figs = figureItems(it.kind, f).filter(Boolean);
    const figures = figs.length ? panel("关键数", { aside: "最近一次算的（存进来或更新时）；历史回测，不代表以后" },
      h("div", { class: "metrics q-metrics" }, ...figs.map((x) => h("div", { class: "metric" }, h("div", { class: "k" }, x.k),
        h("div", { class: "v" }, x.v), x.s ? h("div", { class: "s" }, x.s) : null))),
      (latest.notes || []).length ? h("div", { class: "q-pad" }, notes(latest.notes)) : null)
      : isResult ? h("div", { class: "q-slot", "data-role": "pinned-figs" }) : null;

    const sig = (it.spec || {}).signal || it.spec || {};
    const spec = panel("存下的规格", { aside: "同样的规格、同样的数据算出来一样" },
      kv(specPairs(this.ctx, it), { long: true }),
      sig.code ? h("details", { class: "q-doc q-pad" }, h("summary", {}, "Python 代码"), h("pre", { class: "q-code-view" }, sig.code)) : null);

    const history = (it.history || []).slice();
    const hist = history.length ? panel("每次的记录", { aside: "存进来、每次更新（没过检查的也记，值留着上一次的）" },
      table([
        { label: "时间", get: (x) => when(x.at) },
        { label: "事件", get: (x) => (x.summary || {}).event || "", cls: "text" },
        { label: "数据到", get: (x) => x.data_end || "—" },
        { label: "检查", get: (x) => { const c = (x.summary || {}).check; return c === true || (c && c.ok) ? "过" : c === false || (c && c.ok === false) ? "没过" : "—"; }, cls: "text" },
        { label: "关键数", get: (x) => figureLine({ latest: { figures: (x.summary || {}).figures } }) || "—", cls: "text" },
      ], history, { limit: 20, caption: "这一项的历史，新的在上" })) : null;

    swap(this.detail, h("div", { class: "q-result" }, head, checkPanel, figures, spec, hist));
    this.status();
    this.ctx.changed();
    if (isResult && latest.run) this.pinned(it, latest.run, latest.run_kind);
  }

  /** 钉住的那次运行：标题、种类的中文名、关键数到运行记录里查（成果库引用着的运行一直留着）。
   *  扫描、滚动验证、稳健性检查、资产配置这几类，成果库不另算关键数（latest.figures 是空的），用运行记录的。 */
  async pinned(it, runId, runKind) {
    let run = null;
    try {
      const { runs } = await qa.runs({ kind: runKind, limit: 500 });
      run = (runs || []).find((r) => r.id === runId) || null;
    } catch (e) { /* 查不到就留着编号 */ }
    if (!run || this.item !== it) return;
    const slot = this.detail.querySelector("[data-role=pinned]");
    if (slot) {
      fill(slot, h("a", { href: `#/quant/runs/${encodeURIComponent(run.id)}` }, run.title),
        h("span", { class: "hint" }, `（${[run.kind_name, run.place_name, when(run.created_at)].filter(Boolean).join(" · ")}）`));
    }
    const figs = this.detail.querySelector("[data-role=pinned-figs]");
    const line = runLine(run);
    if (figs && line) {
      fill(figs, panel("关键数", { aside: `钉住的那次${run.kind_name}算出来的；历史回测，不代表以后` },
        h("div", { class: "q-pad" }, h("p", { class: "q-setting-line" }, line))));
    }
  }

  // ---------------------------------------------------------------- 动作 ----
  async update() {
    if (!this.item) return;
    fill(this.updateMsg);
    await this.task.run(() => qa.updateItem(this.item.id));
  }

  /** 更新任务做完：{updated, item, notes}。没过检查时 updated 是 false，值留着上一次的。 */
  async updated(r) {
    if (!r) return;
    if (r.item) this.item = r.item;
    await this.loadList();
    this.paintItem();
    fill(this.updateMsg, h("div", { class: r.updated ? "q-done" : "notice-box q-warn" }, ...(r.notes || []).map((t) => h("p", {}, t))));
  }

  async setAuto(box) {
    try {
      this.item = await qa.editItem(this.item.id, { auto_update: box.checked });
      toast(box.checked ? "打开了自动更新" : "关掉了自动更新");
      this.loadList();
    } catch (e) {
      box.checked = !box.checked;
      toast(`没改成：${e.message}`);
    }
  }

  edit() {
    const it = this.item;
    const name = h("input", { class: "input", type: "text", maxlength: 60, value: it.name || "" });
    const note = h("textarea", { class: "input q-textarea", rows: 3, maxlength: 500 }, it.note || "");
    const err = h("div", { class: "q-sheet-slot" });
    const go = h("button", { class: "btn btn-primary btn-small", type: "button" }, "改好了");
    const body = h("div", { class: "q-sheet" }, field("名字", name), field("备注（可以不写）", note), err,
      h("div", { class: "q-sheet-actions" }, h("button", { class: "btn btn-small", type: "button", onClick: () => close() }, "不改了"), go));
    const close = openSheet("改名字和备注", body);
    go.addEventListener("click", async () => {
      fill(err);
      go.disabled = true;
      try {
        this.item = await qa.editItem(it.id, { name: name.value.trim(), note: note.value.trim() });
        close();
        toast("改好了");
        await this.loadList();
        this.paintItem();
      } catch (e) {
        fill(err, errorView(e));
      }
      go.disabled = false;
    });
    name.focus();
  }

  async remove() {
    const it = this.item;
    try {
      await qa.deleteItem(it.id);
      toast(`删掉了「${it.name}」`);
      this.item = null;
      this.ctx.go("library");
    } catch (e) {
      toast(`没删掉：${e.message}`);
    }
  }

  /** 拿去再算：规格填回那一栏的表单，跳过去（那一栏没打开过的先造出来）。 */
  async reuse(partId) {
    const part = await this.ctx.load(partId);
    if (part && part.loadSpec) part.loadSpec(this.item.spec);
    this.ctx.go(partId);
  }

  status() {
    const it = this.item;
    if (!it) return;
    const c = it.check || {};
    this.ctx.setStatus(`${it.kind_name || KIND_NAMES[it.kind]} · ${c.ok === true ? "检查过了" : c.ok === false ? "没过检查" : "不重算"} · 更新于 ${when(it.updated_at)}`);
  }

  context() {
    const it = this.item;
    if (!it) return { label: "研究 · 成果库", text: `研究 · 成果库：${this.items.length} 项（${this.items.map((x) => `${x.kind_name}「${x.name}」`).slice(0, 12).join("、")}）` };
    const f = (it.latest || {}).figures || {};
    const nums = figureItems(it.kind, f).filter(Boolean).map((x) => `${x.k} ${typeof x.v === "string" ? x.v : x.v.textContent}`).join("，");
    const text = `研究 · 成果库「${it.name}」（${it.kind_name}，${(it.check || {}).text || ""}）：${nums}。按规则在历史数据上算的，不是推荐。`;
    return { label: `研究 · 成果库「${it.name}」`.slice(0, 40), text: text.slice(0, 600) };
  }

  retheme() {}
}
