// 盘面 · 龙虎榜：某天上榜的股票（上榜原因、榜上席位的净买额），点一只看买入、卖出前五的席位和它近一年上榜几次。
// 数据：GET /api/pulse/billboard?date=、/billboard/seats?date=&symbol=、/billboard/stock?symbol=（东方财富数据中心）。
// 宽屏（内容区 ≥ 1100）左边名单、右边席位；窄一些时席位在名单上面，点了滚过去。席位不贴「游资」之类的标签。

import { errorBox, footnotes, h, scrollToSection, skeleton, swap } from "../ui.js";
import { pulseApi } from "./api.js";
import { dateSelect, dayLabel, latest, metric, money, net, notices, panel, pct, stampLabel, stockLink, table, tag,
  word } from "./common.js";

const WIDE = 1100;

export class BillboardPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.date = null;
    this.symbol = null;
    this.data = null;
    this.meta = null;
    this.take = latest();
    this.takeSeat = latest();
    this.bar = h("div", { class: "pl-bar" });
    this.detail = h("div", { class: "pl-bb-detail" });
    this.list = h("div", { class: "pl-bb-list" }, skeleton("rows"));
    this.box = h("div", { class: "pl-stack" });
    this.el = h("div", { class: "pl-part" }, this.bar, this.box);
  }

  async show(sub, fresh) {
    const [d = "", s = ""] = (sub || "").split("/");
    const date = /^\d{4}-\d{2}-\d{2}$/.test(d) ? d : null;
    const symbol = s ? decodeURIComponent(s).slice(0, 20) : null;
    // 选"最近"时后端可能退到前一天：点名称以后路由里写的是真正的日子，那也算同一天，不重取名单
    const sameDay = Boolean(this.data) && (date === this.date || date === this.data.date);
    const sameStock = symbol === this.symbol;
    this.date = date;
    this.symbol = symbol;
    if (!this.meta) {
      try {
        this.meta = await this.ctx.meta();
      } catch (e) {
        swap(this.box, errorBox(e.message || String(e), () => this.show(sub, true)));
        return;
      }
    }
    if (!sameDay || fresh) {
      this.drawBar();
      this.load();
      return;
    }
    this.status();
    if (!sameStock) {
      this.markRow();
      this.loadSeats(true);
    }
  }

  hide() {}

  drawBar() {
    swap(this.bar, dateSelect(this.meta, this.date, (d) => this.ctx.go(d ? `billboard/${d}` : "billboard")),
      h("button", { class: "btn btn-small", type: "button", onClick: () => this.load() }, "刷新"),
      h("span", { class: "pl-stamp", "data-stamp": "" }));
  }

  load() {
    swap(this.box, skeleton("rows"));
    this.take(pulseApi.billboard(this.date), (d) => {
      this.data = d;
      this.render();
      this.loadSeats(false);
    }, (e) => {
      this.data = null;
      swap(this.box, errorBox(e.message || String(e), () => this.load()));
      this.ctx.setStatus("没取到");
    });
  }

  status() {
    const d = this.data;
    if (!d) return;
    const stamp = this.bar.querySelector("[data-stamp]");
    if (stamp) stamp.textContent = `${stampLabel(d.fetched_at)} 取的`;
    this.ctx.setStatus(`${dayLabel(d.date)} · 上榜 ${d.count} 只 · 东方财富`);
    this.ctx.changed();
  }

  /** 选哪只：路由里的代码；路由里的日子是"最近"而后端退到了前一天时，链接里写上真正的日子。 */
  pick(symbol) {
    const day = this.data ? this.data.date : this.date;
    this.ctx.go(`billboard/${day}/${encodeURIComponent(symbol)}`);
  }

  render() {
    const d = this.data;
    const items = d.items;
    const buyers = items.filter((x) => (x.net_buy || 0) > 0).length;
    const sellers = items.filter((x) => (x.net_buy || 0) < 0).length;
    const multi = items.filter((x) => x.multi_day).length;
    const notes = footnotes(this.meta.tabs.billboard.notes);
    const tableEl = items.length ? table([
      { label: "名称", cell: (x) => h("button", { class: "pl-pick", type: "button", "aria-label": `看 ${x.name} 的席位`,
        onClick: () => this.pick(x.symbol) }, h("b", {}, x.name), h("span", {}, x.symbol)) },
      { label: "涨跌幅", cell: (x) => pct(x.change_pct) },
      { label: word("净买额"), cell: (x) => h("span", { class: "pl-netcell" }, net(x.net_buy), x.multi_day ? tag("几天合计", true) : null) },
      { label: "买入", cell: (x) => money(x.buy), wide: true },
      { label: "卖出", cell: (x) => money(x.sell), wide: true },
      { label: "成交额", cell: (x) => money(x.amount), wide: true },
      { label: "上榜原因", cell: (x) => h("span", { class: "pl-reasons" }, x.reasons.join("；")), cls: "wrap" },
    ], items, { current: (x) => x.symbol === this.selected(), label: `${d.date} 龙虎榜` })
      : h("p", { class: "pl-empty" }, `${d.date} 没有龙虎榜记录`);
    const skipped = d.skipped && d.skipped.length ? `；另有 ${d.skipped.length} 条不是 A 股股票（${d.skipped.slice(0, 5).join("、")}），没列` : "";
    swap(this.list, panel(`${dayLabel(d.date)} 上榜的股票`, { aside: `按榜上席位的净买额从多到少，点名称看席位${skipped}` }, tableEl));
    swap(this.box, notices(d.notes),
      h("div", { class: "metrics pl-metrics" },
        metric(word("龙虎榜", "龙虎榜"), `${d.count} 只`, `${d.records} 条记录`, "num"),
        metric("净买额为正", `${buyers} 只`, null, "num"),
        metric("净买额为负", `${sellers} 只`, null, "num"),
        metric("只因几天合计的原因上榜", `${multi} 只`, null, "num")),
      h("div", { class: "pl-bb" }, this.detail, this.list),
      notes.list);
    this.status();
  }

  /** 路由里没写代码时，选净买额最多的那只（宽屏右边不空着）；窄屏不自动选。 */
  selected() {
    if (this.symbol) {
      const s = this.symbol.toUpperCase();
      const hit = this.data && this.data.items.find((x) => x.symbol === s || x.symbol.slice(0, 6) === s.slice(0, 6) || x.name === this.symbol);
      return hit ? hit.symbol : this.symbol;
    }
    if (this.data && this.data.items.length && this.ctx.width() >= WIDE) return this.data.items[0].symbol;
    return null;
  }

  markRow() {
    const sel = this.selected();
    for (const tr of this.list.querySelectorAll("tbody tr")) {
      const b = tr.querySelector(".pl-pick span");
      tr.setAttribute("aria-selected", String(Boolean(b && b.textContent === sel)));
    }
  }

  loadSeats(scroll) {
    const symbol = this.selected();
    if (!symbol || !this.data) {
      swap(this.detail);
      this.detail.hidden = true;
      return;
    }
    this.detail.hidden = false;
    const day = this.data.date;
    swap(this.detail, panel("席位", {}, skeleton("rows")));
    if (scroll && this.ctx.width() < WIDE) scrollToSection(this.detail);
    this.takeSeat(Promise.all([pulseApi.seats(day, symbol), pulseApi.stockBillboard(symbol).catch((e) => ({ error: e.message }))]),
      ([seats, year]) => this.drawSeats(seats, year),
      (e) => swap(this.detail, panel("席位", {}, errorBox(e.message || String(e), () => this.loadSeats(false)))));
  }

  drawSeats(s, year) {
    // 收起只在窄一些、席位排在名单上面时有用；宽屏右边总有一只（pulse.css 在 ≥ 1100 时把它藏起来，转屏、开关助手面板时跟着变）
    const close = h("button", { class: "btn btn-small btn-quiet pl-close", type: "button",
      onClick: () => this.ctx.go(`billboard/${this.data.date}`) }, "收起");
    const links = h("div", { class: "pl-links" },
      h("a", { class: "pl-link", href: `#/market/${encodeURIComponent(s.symbol)}` }, "行情"),
      h("a", { class: "pl-link", href: `#/pulse/flow/stock/${encodeURIComponent(s.symbol)}` }, "资金流向"));
    const yearEl = year && !year.error
      ? h("div", { class: "pl-year" },
        h("p", {}, `近一年（${year.since} 起）上榜 `, h("b", { class: "num" }, `${year.times_1y}`), ` 个交易日、${year.records_1y} 条记录`,
          year.last ? `，最近一次 ${year.last}` : ""),
        year.recent.length > 1 ? h("ol", { class: "pl-recent" }, ...year.recent.slice(0, 8).map((r) => h("li", {},
          h("span", { class: "num" }, r.date), net(r.net_buy),
          h("span", { class: "pl-reasons", title: r.reasons.join("；") }, r.reasons.join("；"))))) : null)
      : h("p", { class: "pl-year" }, `近一年上榜几次没取到${year && year.error ? `：${year.error}` : ""}`);
    const pctText = (v) => (v === null || v === undefined ? "--" : `${v.toFixed(2)}%`);
    const records = s.records.map((r) => {
      let totals = null;
      if (r.totals && r.by_investor) {
        // 列的是全部投资者，买入、卖出合计都等于成交额、净额是 0，只写成交额
        totals = h("p", { class: "pl-totals" }, "成交额 ", h("b", { class: "num" }, money(r.totals.amount)));
      } else if (r.totals) {
        totals = h("p", { class: "pl-totals" }, "买入 ", h("b", { class: "num" }, money(r.totals.buy)), " · 卖出 ",
          h("b", { class: "num" }, money(r.totals.sell)), " · 净买额 ", net(r.totals.net_buy), " · 成交额 ",
          h("b", { class: "num" }, money(r.totals.amount)));
      }
      const body = r.by_investor
        ? [h("div", { class: "pl-seats" }, h("h3", {}, "按投资者类别"), table([
          { label: "投资者类别", cell: (x) => (x.part_of ? h("span", { class: "pl-part-of" }, "其中 ", x.name) : x.name), cls: "text" },
          { label: "买入", cell: (x) => money(x.buy) },
          { label: "卖出", cell: (x) => money(x.sell) },
          { label: "净额", cell: (x) => net(x.net) },
          { label: "买入占成交", cell: (x) => pctText(x.buy_pct) },
          { label: "卖出占成交", cell: (x) => pctText(x.sell_pct) },
        ], r.investors, { label: "按投资者类别" }))]
        : [this.seatTable("买入前五", r.buy, "buy"), this.seatTable("卖出前五", r.sell, "sell")];
      return h("div", { class: "pl-record" },
        h("div", { class: "pl-record-head" }, ...r.reasons.map((x) => h("p", {}, x)), r.multi_day ? tag("几天合计", true) : null),
        totals, ...body);
    });
    const title = h("span", {}, `${s.name || year.name || ""} `, h("span", { class: "pl-code" }, s.symbol), ` · ${dayLabel(s.date)}`);
    swap(this.detail, panel(title, { tools: [links, close] }, notices(s.notes), yearEl, ...records));
  }

  seatTable(title, rows, side) {
    if (!rows.length) return h("p", { class: "pl-empty" }, `${title}：没有`);
    return h("div", { class: "pl-seats" }, h("h3", {}, title), table([
      { label: word("席位"), cell: (x) => x.name, cls: "wrap pl-seat" },
      { label: side === "buy" ? "买入" : "卖出", cell: (x) => money(side === "buy" ? x.buy : x.sell) },
      { label: side === "buy" ? "卖出" : "买入", cell: (x) => money(side === "buy" ? x.sell : x.buy) },
      { label: "净额", cell: (x) => net(x.net) },
      { label: "占成交", cell: (x) => {
        const v = side === "buy" ? x.buy_pct : x.sell_pct;
        return v === null || v === undefined ? "--" : `${v.toFixed(2)}%`;
      } },
    ], rows, { label: title }));
  }

  context() {
    const d = this.data;
    if (!d) return null;
    const sel = this.selected();
    const top = d.items.slice(0, 3).map((x) => `${x.name}（净买额 ${money(x.net_buy)}）`).join("、");
    return { label: `盘面：龙虎榜 ${d.date}`,
      text: `我在看「盘面 · 龙虎榜」${d.date}：上榜 ${d.count} 只${top ? `，榜上席位净买额最多的是 ${top}` : ""}`
        + `${sel ? `；正在看 ${sel} 的席位` : ""}。这些是已经发生的事实。` };
  }
}
