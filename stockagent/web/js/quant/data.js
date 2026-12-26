// 研究页 ·「数据仓」：存下的股票池（几只、日期、占多大、要不要更新）、下载一个股票池（目录里的指数池、标普500，或者自己列几只）、
// 下载的进度和叫停、一个池里每只的状态、导出 CSV、删掉。后端 warehouse.py：不复权价 + 复权因子分开存，下载能续传、能停。
// 池子的说明（成分股从哪来、幸存者偏差）都取 meta 和接口给的原话。

import { emptyState, fill, h, icon, openMenu, toast } from "../ui.js";
import { qa, downloadUrl } from "./api.js";
import { TaskBox, bytes, dateInput, errorView, field, int, notes, panel, table, textInput, when } from "./common.js";

const MARKETS = { CN: "A股", HK: "港股", US: "美股" };

export class DataPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.detailId = null;
    this.pick = null;                            // 目录里选中的池（下载用）
    this.task = new TaskBox({ onResult: (r) => this.downloaded(r), onEnd: () => this.refresh() });
    this.listSlot = h("div", { class: "q-slot" });
    this.detailSlot = h("div", { class: "q-slot" });
    this.formSlot = h("div", { class: "q-slot" });
    this.resultSlot = h("div", { class: "q-slot" });
    this.el = h("div", { class: "q-part q-data" }, this.listSlot, this.detailSlot,
      panel("下载一个股票池", { aside: "日线存在这台电脑上；下载能停、下次接着下" }, this.formSlot, this.task.el, this.resultSlot));
    this.buildForm();
  }

  async show(sub) {
    this.detailId = sub ? decodeURIComponent(sub) : null;
    this.paintList();
    this.paintDetail();
    this.attachRunning();
  }

  context() {
    const list = this.ctx.stored();
    const text = list.length
      ? `研究 · 数据仓：存下的股票池 ${list.map((p) => `${p.name}（${p.stored}/${p.members} 只，${p.first || "?"}~${p.last || "?"}）`).join("；")}`
      : "研究 · 数据仓：还没有存下的股票池";
    return { label: "研究 · 数据仓", text: text.slice(0, 600) };
  }

  /** 进来时，要是有正在下载的任务（别的地方点的、刷新以前点的），接着跟它的进度。 */
  async attachRunning() {
    if (this.task.busy) return;
    try {
      const { jobs } = await qa.jobs("download");
      const running = (jobs || []).find((j) => j.state === "running" || j.state === "queued");
      if (running && !this.task.busy) this.task.run(async () => ({ job: running }));
    } catch (e) { /* 拿不到就算了，下载照样在后台跑 */ }
  }

  async refresh() {
    try {
      await this.ctx.refreshPools();
    } catch (e) { /* 列表留着旧的 */ }
    this.paintList();
    if (this.detailId) this.paintDetail();
  }

  // ---------------------------------------------------------------- 存下的 ----
  paintList() {
    const list = this.ctx.stored();
    const total = list.reduce((n, p) => n + (p.stored || 0), 0);
    this.ctx.setStatus(list.length ? `${list.length} 个股票池 · ${total} 只的日线 · ${bytes(list.reduce((n, p) => n + (p.size || 0), 0))}`
      : "还没有存下的股票池");
    if (!list.length) {
      fill(this.listSlot, panel("存下的股票池", {}, emptyState({ title: "还没有存下的股票池",
        text: "在下面选一个股票池下载它的日线（或者自己列几只）。因子、模型、回测都在存下的数据上算，不联网。", primary: false })));
      return;
    }
    const rows = list.map((p) => {
      const state = p.errors ? h("span", { class: "tag tag-watch" }, `${p.errors} 只没取到`)
        : p.needs_update ? h("span", { class: "tag tag-watch" }, "有更新") : h("span", { class: "tag tag-ok" }, "最新");
      const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${p.name}」的操作`, "aria-haspopup": "menu",
        onClick: () => openMenu(more, [
          { label: "看每只的状态", icon: "list", onClick: () => this.ctx.go(`data/${encodeURIComponent(p.id)}`) },
          { label: p.needs_update || p.errors ? "更新（只取不是最新的）" : "再取一遍名单和最新的", icon: "history", onClick: () => this.start({ pool: p.id }) },
          { label: "导出收盘价（CSV）", icon: "external", onClick: () => this.exportPanel(p.id, "close") },
          { separator: true },
          { label: "删掉这个池", icon: "trash", confirm: "再点一下删掉（只属于它的数据文件一起删）", onClick: () => this.remove(p) },
        ], "股票池的操作") }, icon("more"));
      return { p, state, more };
    });
    fill(this.listSlot, panel("存下的股票池", { aside: "点名字看每只；研究的各栏都从这里取数" },
      table([
        { label: "股票池", get: (r) => h("a", { class: "q-link", href: `#/quant/data/${encodeURIComponent(r.p.id)}` }, r.p.name), cls: "text" },
        { label: "市场", get: (r) => MARKETS[r.p.market] || r.p.market, cls: "text" },
        { label: "存下 / 名单", get: (r) => `${r.p.stored} / ${r.p.members}` },
        { label: "从", get: (r) => r.p.first || "—" },
        { label: "到", get: (r) => r.p.last || "—" },
        { label: "日 K", get: (r) => int(r.p.bars) },
        { label: "占用", get: (r) => bytes(r.p.size) },
        { label: "状态", get: (r) => r.state, cls: "text" },
        { label: "", get: (r) => r.more, cls: "q-cell-btn" },
      ], rows, { rowAttrs: (r) => (r.p.id === this.detailId ? { "aria-selected": "true" } : {}) })));
  }

  async exportPanel(poolId, fieldName) {
    try {
      await downloadUrl(qa.panelCsvUrl(poolId, fieldName), `${poolId}-${fieldName}.csv`);
    } catch (e) {
      toast(`没导出来：${e.message}`);
    }
  }

  async remove(p) {
    try {
      const r = await qa.deletePool(p.id);
      toast(`删掉了「${p.name}」，删了 ${r.removed_files} 个数据文件（别的池也用到的留着）`);
      if (this.detailId === p.id) this.ctx.go("data");
    } catch (e) {
      toast(`没删掉：${e.message}`);
    }
    this.refresh();
  }

  // ---------------------------------------------------------------- 一个池 ----
  async paintDetail() {
    const id = this.detailId;
    if (!id) { fill(this.detailSlot); return; }
    fill(this.detailSlot, panel("每只的状态", {}, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在读……")));
    let view;
    try {
      view = await qa.poolSymbols(id);
    } catch (e) {
      if (this.detailId !== id) return;
      fill(this.detailSlot, panel("每只的状态", {}, errorView(e)));
      return;
    }
    if (this.detailId !== id) return;
    const pool = view.pool || {};
    const names = Object.assign({}, (this.ctx.meta() || {}).fields, { factor: "复权因子" });
    const fieldSel = h("select", { class: "select", "aria-label": "导出哪一项" },
      ...["close", "open", "high", "low", "volume", "factor"].map((f) => h("option", { value: f }, names[f] || f)));
    const exportBtn = h("button", { class: "btn btn-small", type: "button", onClick: () => this.exportPanel(id, fieldSel.value) }, icon("external"), "导出");
    const close = h("a", { class: "btn btn-quiet btn-small", href: "#/quant/data" }, icon("close"), "收起");
    const hist = pool.history;               // 按当时的成分股的池：名单调整过几次、进过名单的和现在名单里的各几只
    const src = [pool.members_source, pool.members_at ? `名单取于 ${when(pool.members_at)}` : "", pool.start ? `从 ${pool.start} 起` : "",
      hist ? `其间调整 ${hist.changes} 次，进过名单的 ${hist.ever} 只，现在名单里 ${hist.now} 只` : "",
      pool.missing ? `名单翻页漏了 ${pool.missing} 只` : ""].filter(Boolean).join(" · ");
    const syms = view.symbols || [];
    fill(this.detailSlot, panel(`${pool.name || id} · 每只的状态`, { aside: src, tools: [h("span", { class: "q-inline" }, "整个池导出", fieldSel), exportBtn, close] },
      table([
        { label: "代码", get: (s) => s.symbol, cls: "text" },
        { label: "名称", get: (s) => s.name || "", cls: "text" },
        { label: "从", get: (s) => s.first || "—" },
        { label: "到", get: (s) => s.last || "—" },
        { label: "日 K", get: (s) => int(s.bars) },
        { label: "来源", get: (s) => s.source || "", cls: "text" },
        // 很久没有行情的（退市、换了代码、长期停牌）不写"最新"：它的日线到某一天就停了，隔一个月才再查一次
        { label: "状态", get: (s) => (s.error ? h("span", { class: "tag tag-watch", title: s.error }, "没取到")
          : s.ended ? h("span", { title: "很久没有新的日线了（多半是退市或者换了代码），隔一个月再查一次" }, "已没有行情")
            : s.fresh ? "最新" : (s.bars ? "要更新" : "没下载")), cls: "text" },
        { label: "", get: (s) => (s.bars ? h("button", { class: "btn btn-quiet btn-small", type: "button", "aria-label": `导出 ${s.symbol} 的日线`,
          onClick: () => downloadUrl(qa.barsCsvUrl(s.symbol), `${s.symbol}.csv`).catch((e) => toast(`没导出来：${e.message}`)) }, "CSV") : null), cls: "q-cell-btn" },
      ], syms, { limit: 60 }),
      syms.some((s) => s.error) ? h("div", { class: "q-pad" }, h("p", { class: "hint" }, "没取到的原因（鼠标放在「没取到」上看全文）：",
        syms.filter((s) => s.error).slice(0, 5).map((s) => `${s.symbol} ${s.error}`).join("；"))) : null,
      h("div", { class: "q-pad" }, notes(view.notes))));
  }

  // ---------------------------------------------------------------- 下载 ----
  buildForm() {
    const meta = this.ctx.meta() || {};
    const catalog = meta.pools || [];
    this.pick = this.pick || (catalog[0] && catalog[0].id) || null;
    const start = dateInput(meta.default_start || "");
    const choices = h("div", { class: "q-choices", role: "radiogroup", "aria-label": "股票池" }, ...catalog.map((p) => {
      const radio = h("input", { type: "radio", name: "q-pool-pick", value: p.id, checked: p.id === this.pick,
        onChange: () => { this.pick = p.id; } });
      return h("label", { class: "q-choice" }, radio,
        h("span", { class: "q-choice-text" }, h("b", {}, p.name, h("span", { class: "q-choice-market" }, MARKETS[p.market] || p.market)),
          h("span", { class: "hint" }, p.help)));
    }));
    const goCatalog = h("button", { class: "btn btn-primary btn-small", type: "button",
      onClick: () => this.start({ pool: this.pick, start: start.value }) }, icon("plus"), "下载这个池");
    const name = textInput("", { placeholder: "比如：我关心的几只", maxlength: 40 });
    const codes = h("textarea", { class: "input q-textarea", rows: 3, placeholder: "代码，用空格、逗号或换行隔开：600519 000858 或 AAPL MSFT（同一个市场）" });
    const start2 = dateInput(meta.default_start || "");
    const msg = h("span", { class: "q-row-msg", role: "status" });
    codes.addEventListener("input", () => { msg.textContent = ""; });
    const goCustom = h("button", { class: "btn btn-small", type: "button", onClick: () => {
      const symbols = codes.value.split(/[\s,，、;；]+/).map((s) => s.trim()).filter(Boolean);
      if (!symbols.length) {
        msg.textContent = "先在「代码」里填几只";
        codes.focus();
        return;
      }
      this.start({ name: name.value.trim(), symbols, start: start2.value });
    } }, icon("plus"), "下载自己列的");
    fill(this.formSlot,
      h("div", { class: "q-form" },
        h("h3", { class: "q-sub" }, "目录里的"), choices,
        h("div", { class: "q-row" }, field("从哪天起", start), goCatalog)),
      h("div", { class: "q-form q-form-sep" },
        h("h3", { class: "q-sub" }, "自己列几只"),
        h("div", { class: "q-fields" }, field("名字", name), field("从哪天起", start2)),
        field("代码", codes),
        h("div", { class: "q-row" }, goCustom, msg)));
  }

  async start(body) {
    fill(this.resultSlot);
    let estimate = null;
    const res = await this.task.run(async () => {
      const r = await qa.download(body);
      estimate = r.estimate;
      if (r.pool) this.ctx.setPool(r.pool.id);
      if (estimate) {
        fill(this.resultSlot, h("p", { class: "hint q-pad-y" }, `${r.pool ? r.pool.name : ""}：约 ${estimate.symbols} 只 × ${estimate.years} 年，`,
          `估计占 ${bytes(estimate.bytes)}（这台电脑还剩 ${bytes(estimate.free_bytes)}）。每只之间停一会儿，免得取得太密被数据源限流。`));
      }
      this.refresh();
      return r;
    });
    return res;
  }

  downloaded(r) {
    if (!r) return;
    const failed = Object.entries(r.failed || {});
    fill(this.resultSlot,
      h("div", { class: failed.length ? "notice-box" : "q-done" },
        h("p", {}, `下载好了：取了 ${r.fetched} 只，${r.skipped} 只本来就是最新的`, failed.length ? `，${failed.length} 只没取到（再点一次「更新」会重试）。` : "。"),
        failed.length ? h("p", { class: "hint" }, failed.slice(0, 6).map(([s, m]) => `${s}：${m}`).join("；")) : null,
        notes(r.notes)));
    toast("下载好了");
  }
}
