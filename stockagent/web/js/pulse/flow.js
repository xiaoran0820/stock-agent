// 盘面 · 资金流向：板块主力净流入排行（腾讯财经的板块排行：申万一级、二级、概念），一只股票按日的四档资金流向（东方财富）。
// 数据：GET /api/pulse/flow/sectors?kind=&limit=、/api/pulse/flow/stock?symbol=&days=。
// 「主力资金」是数据方按成交金额大小分档估的，不知道到底是谁在买：脚注第一条就写这个，面板标题旁边也提一句。

import { errorBox, footnotes, h, segmented, skeleton, swap } from "../ui.js";
import { pulseApi } from "./api.js";
import { latest, metric, money, net, notices, panel, pct, stampLabel, stockLink, table, tag, word } from "./common.js";

const KINDS = [["hy", "申万一级"], ["hy2", "申万二级"], ["gn", "概念"]];
const KIND_IDS = KINDS.map(([k]) => k);
const TOP = 20;                 // 板块多于 40 个时，先给最多、最少的各 20 个
const DAYS = [[20, "近 20 天"], [60, "近 60 天"], [120, "近 120 天"]];
const REFRESH_MS = 120_000;
const SVG = "http://www.w3.org/2000/svg";

function svg(tag, attrs, ...kids) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, String(v));
  for (const c of kids) el.append(c);
  return el;
}

/** 每天主力净流入的柱子：零线上面是流入、下面是流出，颜色用涨跌色（另有正负号写在鼠标提示和下面的表里）。 */
function flowChart(rows) {
  const W = 600;
  const H = 120;
  const mid = H / 2;
  const vals = rows.map((r) => (typeof r.main === "number" ? r.main : 0));
  const max = Math.max(1, ...vals.map((v) => Math.abs(v)));
  const bw = W / Math.max(1, rows.length);
  const gap = Math.min(2, bw * 0.15);
  const bars = rows.map((r, i) => {
    const v = vals[i];
    const hgt = (Math.abs(v) / max) * (mid - 2);
    const title = svg("title", {});
    title.textContent = `${r.date} 主力净流入 ${v > 0 ? "+" : ""}${money(v)}`;
    return svg("rect", { x: (i * bw + gap).toFixed(2), width: Math.max(0.5, bw - 2 * gap).toFixed(2),
      y: (v >= 0 ? mid - hgt : mid).toFixed(2), height: Math.max(0.5, hgt).toFixed(2), class: v >= 0 ? "up" : "down" }, title);
  });
  const chart = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", class: "pl-chart", role: "img",
    "aria-label": `最近 ${rows.length} 个交易日每天的主力净流入` },
  svg("line", { x1: 0, x2: W, y1: mid, y2: mid, class: "pl-zero" }), ...bars);
  return h("figure", { class: "pl-figure" }, chart,
    h("figcaption", {}, h("span", { class: "num" }, rows.length ? shortDay(rows[0].date) : ""), h("span", {}, "每天的主力净流入（零线上面是流入）"),
      h("span", { class: "num" }, rows.length ? shortDay(rows[rows.length - 1].date) : "")));
}

/** 「2026-12-18」：窄屏上年份藏起来（pulse.css 的 .pl-yr），只剩「12-18」，表格和图的横轴就排得下。 */
function shortDay(iso) {
  const s = String(iso || "");
  return /^\d{4}-/.test(s) ? h("span", { class: "pl-day" }, h("span", { class: "pl-yr" }, s.slice(0, 5)), s.slice(5)) : s;
}

export class FlowPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.kind = "hy";
    this.symbol = null;
    this.days = 20;
    this.all = false;
    this.sectors = null;
    this.stock = null;
    this.meta = null;
    this.timer = 0;
    this.takeSector = latest();
    this.takeStock = latest();
    this.kinds = segmented(KINDS, this.kind, (k) => this.ctx.go(this.symbol ? `flow/${k}/${encodeURIComponent(this.symbol)}` : `flow/${k}`),
      "板块的分类");
    this.sectorBox = h("div", { class: "pl-sector-box" }, skeleton("rows"));
    this.sectorAside = h("span", {});
    this.input = h("input", { class: "input pl-input", type: "search", maxlength: "20", placeholder: "代码或名称，如 600519、贵州茅台",
      "aria-label": "股票代码或名称", enterkeyhint: "search" });
    this.form = h("form", { class: "pl-form", onSubmit: (e) => {
      e.preventDefault();
      const text = this.input.value.trim();
      if (text) this.ctx.go(`flow/${this.kind}/${encodeURIComponent(text)}`);
    } }, this.input, h("button", { class: "btn btn-small", type: "submit" }, "查"));
    this.daysSeg = segmented(DAYS, this.days, (n) => { this.days = n; this.loadStock(); }, "看最近多少天");
    this.stockBox = h("div", { class: "pl-stock-box" });
    this.notesBox = h("div", {});
    this.el = h("div", { class: "pl-part" },
      panel(h("span", {}, "板块", word("主力资金", "主力资金"), "净流入"), { aside: this.sectorAside, tools: [this.kinds.el] }, this.sectorBox),
      panel("个股资金流向", { aside: "超大单、大单、中单、小单四档，东方财富按成交金额分的", tools: [this.form] }, this.stockBox),
      this.notesBox);
  }

  async show(sub, fresh) {
    const [k = "", ...rest] = (sub || "").split("/");
    const kind = KIND_IDS.includes(k) ? k : this.kind;
    const raw = rest.join("/") || (k && !KIND_IDS.includes(k) && k !== "stock" ? k : "");
    const symbol = raw ? decodeURIComponent(raw).slice(0, 20) : null;
    if (!this.meta) {
      try {
        this.meta = await this.ctx.meta();
        swap(this.notesBox, footnotes(this.meta.tabs.flow.notes).list);
      } catch (e) {
        swap(this.sectorBox, errorBox(e.message || String(e), () => this.show(sub, true)));
        return;
      }
    }
    const kindChanged = kind !== this.kind;
    this.kind = kind;
    this.kinds.set(kind);
    if (kindChanged) this.all = false;
    if (!this.sectors || kindChanged || fresh || this.sectors.kind !== kind) this.loadSectors(false);
    else { this.status(); this.schedule(); }
    if (symbol !== this.symbol || (fresh && symbol)) {
      this.symbol = symbol;
      this.input.value = symbol || "";
      if (symbol) this.loadStock();
      else swap(this.stockBox, h("p", { class: "pl-empty" }, "输入代码或名称，看一只 A 股每天的主力、超大单、大单、中单、小单净流入。"));
    } else if (!symbol && !this.stockBox.firstChild) {
      swap(this.stockBox, h("p", { class: "pl-empty" }, "输入代码或名称，看一只 A 股每天的主力、超大单、大单、中单、小单净流入。"));
    }
  }

  hide() {
    clearTimeout(this.timer);
    this.timer = 0;
  }

  schedule() {
    clearTimeout(this.timer);
    if (this.sectors && this.sectors.pending) {
      this.timer = setTimeout(() => { if (this.ctx.visible()) this.loadSectors(true); else this.schedule(); }, REFRESH_MS);
    }
  }

  loadSectors(quiet) {
    clearTimeout(this.timer);
    if (!quiet) swap(this.sectorBox, skeleton("rows"));
    const kind = this.kind;
    this.takeSector(pulseApi.sectors(kind, this.all ? 0 : TOP), (d) => {
      this.sectors = d;
      this.drawSectors();
      this.schedule();
    }, (e) => {
      if (quiet && this.sectors) { this.schedule(); return; }
      this.sectors = null;
      swap(this.sectorBox, errorBox(e.message || String(e), () => this.loadSectors(false)));
      this.sectorAside.textContent = "";
    });
  }

  status() {
    const d = this.sectors;
    if (!d) return;
    this.sectorAside.replaceChildren(`${d.kind_name} ${d.total} 个 · ${stampLabel(d.fetched_at)} 取的 · 腾讯财经`,
      d.pending ? tag("盘中，还会变", true) : "");
    this.ctx.setStatus(`${d.date}${d.pending ? " · 盘中，还会变" : ""} · 板块：腾讯财经 · 个股：东方财富`);
    this.ctx.changed();
  }

  /** rank(i)：第 i 行的名次（净流出最多的那张表从最后一名倒着数）。 */
  sectorTable(rows, label, rank = (i) => i + 1) {
    const ranked = rows.map((r, i) => ({ ...r, rank: rank(i) }));
    return table([
      { label: "#", cell: (r) => h("span", { class: "pl-rank" }, r.rank) },
      { label: "板块", cell: (r) => h("span", { class: "pl-sector-name" }, r.name), cls: "text" },
      { label: "主力净流入", cell: (r) => net(r.main) },
      { label: word("净占比", "主力净占比"), cell: (r) => (typeof r.main_pct === "number" ? `${r.main_pct.toFixed(2)}%` : "--") },
      { label: "涨跌幅", cell: (r) => pct(r.change_pct) },
      { label: "近 5 日", cell: (r) => net(r.main_5d), wide: true },
      { label: "领涨股", cell: (r) => (r.leader ? h("span", { class: "pl-leader" }, stockLink(r.leader.symbol, r.leader.name), pct(r.leader.change_pct)) : "--"),
        cls: "text", wide: true },
    ], ranked, { label });
  }

  drawSectors() {
    const d = this.sectors;
    const button = (text, all) => h("div", { class: "pl-more" }, h("button", { class: "btn btn-small", type: "button",
      onClick: () => { this.all = all; this.loadSectors(false); } }, text));
    let body;
    if (d.total <= 2 * TOP) {
      // 前后各 20 个已经把全部盖住了：合起来按主力净流入从多到少排成一张
      const seen = new Map([...d.items, ...d.bottom].map((r) => [r.code, r]));
      const all = [...seen.values()].sort((a, b) => (b.main ?? -Infinity) - (a.main ?? -Infinity));
      body = [this.sectorTable(all, `${d.kind_name}，按主力净流入从多到少`)];
    } else if (this.all && d.items.length >= d.total) {
      body = [this.sectorTable(d.items, `${d.kind_name}，按主力净流入从多到少`), button(`只看最多、最少的各 ${TOP} 个`, false)];
    } else {
      body = [h("div", { class: "pl-pair pl-pair-tight" },
        h("div", { class: "pl-col" }, h("h3", { class: "pl-sub" }, `净流入最多的 ${TOP} 个`), this.sectorTable(d.items, `净流入最多的 ${TOP} 个`)),
        h("div", { class: "pl-col" }, h("h3", { class: "pl-sub" }, `净流出最多的 ${TOP} 个`),
          this.sectorTable(d.bottom, `净流出最多的 ${TOP} 个`, (i) => d.total - i))),
      button(`看全部 ${d.total} 个（从多到少）`, true)];
    }
    swap(this.sectorBox, notices(d.notes), ...body);
    this.status();
  }

  loadStock() {
    if (!this.symbol) return;
    swap(this.stockBox, skeleton("rows"));
    const asked = this.symbol;
    this.takeStock(pulseApi.stockFlow(this.symbol, this.days), (d) => {
      this.stock = d;
      // 输的是名称时，地址换成查到的代码（刷新、转发都稳）；还在这一栏、地址还是这次查的才换，用 replaceState，不多一条历史
      if (d.symbol && d.symbol !== asked) {
        const now = decodeURIComponent(location.hash);
        this.symbol = d.symbol;
        if (this.ctx.visible() && now.startsWith("#/pulse/flow/") && now.endsWith(`/${asked}`)) {
          history.replaceState(null, "", `#/pulse/flow/${this.kind}/${encodeURIComponent(d.symbol)}`);
        }
      }
      this.drawStock();
      this.ctx.changed();
    }, (e) => {
      this.stock = null;
      swap(this.stockBox, errorBox(e.message || String(e), () => this.loadStock()));
    });
  }

  drawStock() {
    const d = this.stock;
    const rows = d.rows;
    const last = rows[rows.length - 1];
    const sum = (k) => (d.sums[k] ? d.sums[k].main : null);
    const sumsTable = table([
      { label: "", cell: (r) => r.label, cls: "text" },
      { label: "主力", cell: (r) => net(r.main) },
      { label: "超大单", cell: (r) => net(r.super) },
      { label: "大单", cell: (r) => net(r.large) },
      { label: "中单", cell: (r) => net(r.medium) },
      { label: "小单", cell: (r) => net(r.small) },
    ], ["1", "5", "10", "20", "60"].filter((k) => d.sums[k]).map((k) => ({ label: k === "1" ? shortDay(d.date) : `近 ${d.sums[k].days} 日合计`, ...d.sums[k] })),
    { label: "几段时间的净流入合计" });
    const daily = table([
      { label: "日期", cell: (r) => shortDay(r.date) },
      { label: "收盘", cell: (r) => (typeof r.close === "number" ? r.close.toFixed(2) : "--"), wide: true },
      { label: "涨跌幅", cell: (r) => pct(r.change_pct) },
      { label: "主力", cell: (r) => net(r.main) },
      { label: "净占比", cell: (r) => (typeof r.main_pct === "number" ? `${r.main_pct.toFixed(2)}%` : "--") },
      // 四档在窄屏上也留着（横着滚、日期钉在左边），每天分四档是这一块要看的东西
      { label: "超大单", cell: (r) => net(r.super) },
      { label: "大单", cell: (r) => net(r.large) },
      { label: "中单", cell: (r) => net(r.medium) },
      { label: "小单", cell: (r) => net(r.small) },
    ], [...rows].reverse(), { label: "每天的资金流向，新的在上面" });
    swap(this.stockBox,
      h("div", { class: "pl-stock-head" }, stockLink(d.symbol, d.name), d.pending ? tag("当天还会变", true) : null,
        h("span", { class: "pl-grow" }), this.daysSeg.el),
      notices(d.notes),
      last ? h("div", { class: "metrics pl-metrics" },
        metric(`${d.date} 主力`, net(last.main), `净占比 ${typeof last.main_pct === "number" ? last.main_pct.toFixed(2) : "--"}%`),
        metric("近 5 日主力", net(sum("5"))),
        metric("近 20 日主力", net(sum("20"))),
        metric("近 60 日主力", net(sum("60")))) : null,
      rows.length ? flowChart(rows) : null,
      h("h3", { class: "pl-sub" }, "合计"), sumsTable,
      h("h3", { class: "pl-sub" }, "每天"), daily);
  }

  context() {
    const d = this.sectors;
    const s = this.stock;
    const parts = [];
    if (d && d.items.length) {
      const top = d.items.slice(0, 3).map((r) => `${r.name}（${money(r.main)}）`).join("、");
      parts.push(`${d.kind_name}主力净流入最多的是 ${top}`);
    }
    if (s && s.rows.length) parts.push(`正在看 ${s.name || s.symbol}（${s.symbol}）：${s.date} 主力净流入 ${money(s.rows[s.rows.length - 1].main)}`);
    if (!parts.length) return null;
    return { label: "盘面：资金流向", text: `我在看「盘面 · 资金流向」：${parts.join("；")}。主力资金是数据方按成交金额分档估的，这些是已经发生的事实。` };
  }
}
