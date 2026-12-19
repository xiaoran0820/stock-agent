// 盘面 · 涨停梯队：按连板数分组的涨停股（含首板）、炸板、跌停，上一个交易日涨停的这一天怎么样。
// 数据：GET /api/pulse/limit?date=（东方财富的四个池子，只给最近两三周）。盘中每分钟自己刷新一次，切走就停。

import { errorBox, footnotes, h, skeleton, swap } from "../ui.js";
import { pulseApi } from "./api.js";
import { dateSelect, dayLabel, latest, metric, money, notices, panel, pct, ratio, stampLabel, stockLink, table, tag,
  word } from "./common.js";

const REFRESH_MS = 60_000;
const TODAY = { up: "涨停", broken: "炸板", down: "跌停" };

const boardsName = (n) => (n === 1 ? "首板" : `${n} 连板`);
const hm = (t) => (t ? t.slice(0, 5) : "--");

export class LimitPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.date = null;
    this.data = null;
    this.meta = null;
    this.timer = 0;
    this.take = latest();
    this.bar = h("div", { class: "pl-bar" });
    this.box = h("div", { class: "pl-stack" }, skeleton("rows"));
    this.el = h("div", { class: "pl-part" }, this.bar, this.box);
  }

  async show(sub, fresh) {
    const date = /^\d{4}-\d{2}-\d{2}$/.test(sub || "") ? sub : null;
    const same = this.data && date === this.date;
    this.date = date;
    if (!this.meta) {
      try {
        this.meta = await this.ctx.meta();
      } catch (e) {
        this.fail(e, () => this.show(sub, true));
        return;
      }
    }
    this.drawBar();
    if (same && !fresh) {
      this.status();
      this.schedule();
      return;
    }
    this.load(false);
  }

  hide() {
    clearTimeout(this.timer);
    this.timer = 0;
  }

  fail(e, retry) {
    swap(this.box, errorBox(e.message || String(e), retry));
    this.ctx.setStatus("没取到");
  }

  drawBar() {
    const refresh = h("button", { class: "btn btn-small", type: "button", onClick: () => this.load(false) }, "刷新");
    swap(this.bar, dateSelect(this.meta, this.date, (d) => this.ctx.go(d ? `limit/${d}` : "limit")),
      refresh, h("span", { class: "pl-stamp", "data-stamp": "" }));
  }

  /** quiet：自己刷新时不先换成骨架，取到了再换，没取到就留着原来的。 */
  load(quiet) {
    clearTimeout(this.timer);
    if (!quiet) swap(this.box, skeleton("rows"));
    this.take(pulseApi.limit(this.date), (d) => {
      this.data = d;
      this.render();
      this.schedule();
    }, (e) => {
      if (quiet && this.data) { this.schedule(); return; }
      this.data = null;
      this.fail(e, () => this.load(false));
    });
  }

  schedule() {
    clearTimeout(this.timer);
    if (this.data && this.data.pending) {
      this.timer = setTimeout(() => { if (this.ctx.visible()) this.load(true); else this.schedule(); }, REFRESH_MS);
    }
  }

  status() {
    const d = this.data;
    if (!d) return;
    const stamp = this.bar.querySelector("[data-stamp]");
    if (stamp) stamp.textContent = `${stampLabel(d.fetched_at)} 取的`;
    this.ctx.setStatus(`${dayLabel(d.date)}${d.pending ? " · 盘中，还会变" : ""} · 东方财富`);
    this.ctx.changed();
  }

  render() {
    const d = this.data;
    const s = d.summary;
    const notes = footnotes(this.meta.tabs.limit.notes);
    const y = s.yesterday;
    const parts = [notices(d.notes)];
    parts.push(h("div", { class: "metrics pl-metrics" },
      metric("涨停", s.up ?? "--", d.pending ? tag("盘中", true) : null, "num"),
      metric("跌停", s.down ?? "--", null, "num"),
      metric(word("炸板"), s.broken ?? "--", null, "num"),
      metric(word("炸板率"), ratio(s.broken_rate), s.broken_rate === null ? null : "炸板 ÷（涨停 + 炸板）", "num"),
      metric(h("span", {}, "最高", word("连板")), s.max_boards ? boardsName(s.max_boards) : "--", null, "num"),
      metric(word("晋级率"), y ? ratio(y.again_rate) : "--", y ? `昨日涨停 ${y.count} 只，接着涨停 ${y.again} 只` : null, "num"),
      metric("昨日涨停今天", y ? pct(y.avg_change) : "--", y ? `涨 ${y.rise} 跌 ${y.fall}（平均涨跌幅）` : null)));
    if (d.available) {
      parts.push(this.ladder(d.ladder), h("div", { class: "pl-pair" }, this.broken(d.broken), this.down(d.down)));
      if (d.yesterday) parts.push(this.yesterday(d.yesterday));
    }
    parts.push(notes.list);
    swap(this.box, ...parts);
    this.status();
  }

  ladder(groups) {
    const rungs = groups.map((g) => h("div", { class: "pl-rung" },
      h("div", { class: "pl-rung-head" }, h("b", { class: "num" }, g.boards === 1 ? "首板" : `${g.boards}`),
        h("span", {}, g.boards === 1 ? `${g.count} 只` : `连板 · ${g.count} 只`)),
      h("ul", { class: "pl-rung-items" }, ...g.items.map((r) => h("li", { class: "pl-limit-item" },
        stockLink(r.symbol, r.name),
        h("span", { class: "pl-meta" },
          h("span", { title: `首次封板 ${r.first_seal || "--"}，最后封板 ${r.last_seal || "--"}` }, `首封 ${hm(r.first_seal)}`),
          r.opened ? h("span", { class: "pl-opened" }, `开板 ${r.opened} 次`) : null,
          h("span", { title: "封板资金" }, `封单 ${money(r.seal_fund)}`),
          r.industry ? h("span", { class: "pl-ind" }, r.industry) : null))))));
    return panel(h("span", {}, word("连板"), "梯队"), { aside: "同一组按首次封板的时间排" },
      groups.length ? h("div", { class: "pl-ladder" }, ...rungs) : h("p", { class: "pl-empty" }, "这一天没有涨停的股票"));
  }

  broken(rows) {
    const body = rows.length ? table([
      { label: "名称", cell: (r) => stockLink(r.symbol, r.name) },
      { label: "涨跌幅", cell: (r) => pct(r.change_pct) },
      { label: "首次封板", cell: (r) => hm(r.first_seal) },
      { label: "开板次数", cell: (r) => r.opened ?? "--" },
      { label: "振幅", cell: (r) => (r.amplitude_pct === null ? "--" : `${r.amplitude_pct.toFixed(2)}%`), wide: true },
      { label: "成交额", cell: (r) => money(r.amount), wide: true },
      { label: "行业", cell: (r) => r.industry || "--", cls: "text", wide: true },
    ], rows, { label: "炸板的股票" }) : h("p", { class: "pl-empty" }, "这一天没有炸板的股票");
    return panel(h("span", {}, word("炸板"), ` · ${rows.length} 只`), { aside: "碰过涨停价、收盘没封住" }, body);
  }

  down(rows) {
    const body = rows.length ? table([
      { label: "名称", cell: (r) => stockLink(r.symbol, r.name) },
      { label: "涨跌幅", cell: (r) => pct(r.change_pct) },
      { label: "连续跌停", cell: (r) => (r.days ? `${r.days} 天` : "--") },
      { label: "封单资金", cell: (r) => money(r.seal_fund) },
      { label: "开板次数", cell: (r) => r.opened ?? "--", wide: true },
      { label: "成交额", cell: (r) => money(r.amount), wide: true },
      { label: "行业", cell: (r) => r.industry || "--", cls: "text", wide: true },
    ], rows, { label: "跌停的股票" }) : h("p", { class: "pl-empty" }, "这一天没有跌停的股票");
    return panel(`跌停 · ${rows.length} 只`, { aside: "收盘封在跌停价上" }, body);
  }

  yesterday(y) {
    const st = y.stats;
    const groups = table([
      { label: "昨日", cell: (g) => boardsName(g.boards) },
      { label: "只数", cell: (g) => g.count },
      { label: "接着涨停", cell: (g) => g.again },
      { label: "晋级率", cell: (g) => ratio(g.rate) },
      { label: "平均涨跌幅", cell: (g) => pct(g.avg_change) },
    ], y.by_boards, { label: "按上一个交易日的连板数分组" });
    const list = table([
      { label: "名称", cell: (r) => stockLink(r.symbol, r.name) },
      { label: "昨日", cell: (r) => boardsName(r.y_boards || 1) },
      { label: "今天涨跌幅", cell: (r) => pct(r.change_pct) },
      { label: "今天", cell: (r) => (r.today ? h("span", { class: `tag${r.today === "up" ? " tag-ok" : ""}` }, TODAY[r.today]) : "—") },
      { label: "成交额", cell: (r) => money(r.amount), wide: true },
      { label: "行业", cell: (r) => r.industry || "--", cls: "text", wide: true },
    ], y.items, { label: "上一个交易日涨停的股票，这一天的表现" });
    const how = st.by_pool ? "「接着涨停」按这一天的涨停池认" : "涨停池没取到：「接着涨停」按现价是不是到了涨停价认";
    return panel(`昨日涨停 · ${st.count} 只`, { aside: how },
      h("div", { class: "pl-y" }, h("div", { class: "pl-y-groups" }, groups), h("div", { class: "pl-y-list" }, list)));
  }

  context() {
    const d = this.data;
    if (!d || !d.summary) return null;
    const s = d.summary;
    const top = d.ladder && d.ladder[0] ? `${boardsName(d.ladder[0].boards)}：${d.ladder[0].items.map((r) => r.name).join("、")}` : "";
    return { label: `盘面：涨停梯队 ${d.date}`,
      text: `我在看「盘面 · 涨停梯队」${d.date}${d.pending ? "（盘中）" : ""}：涨停 ${s.up ?? "--"} 只、跌停 ${s.down ?? "--"} 只、`
        + `炸板 ${s.broken ?? "--"} 只（炸板率 ${ratio(s.broken_rate)}）${top ? `，最高 ${top}` : ""}。这些是已经发生的事实。` };
  }
}
