// 看板 · 事件（#/board/events、#/board/events/watch[/<自选表>]）：财报、分红送转、限售解禁、宏观数据和财经事件。
// 两种看法：按日期（一段日子里全市场的事件，按天分组）；按自选表（表里每只股票最近 30 天和接下来 90 天的事件，
// 下一件排最前）。数据从哪来、各家接口的限制见 docs/tx-market-notes.md「事件日历」。
//
// 按日期一次最多 31 天；美股财报一天一次请求（纳斯达克的接口 1 秒 1 次），所以选了美股、天数又多时要等十几秒，
// 后端会缓存。一天的事件太多时（财报季 A 股一天几百家预约）先显示前 200 条，点了再显示全部；上面的筛选框按名称、代码过滤。

import { debounce, emptyState, errorBox, fill, footnotes, h, readPref, segmented, skeleton, writePref } from "../ui.js";
import { m2, stockHref } from "./api.js";

const PREF = { types: "sa-board-ev-types", markets: "sa-board-ev-markets", days: "sa-board-ev-days", imp: "sa-board-ev-imp" };
const TYPE_ORDER = ["earnings", "dividend", "lockup", "macro"];
const MARKETS = [["CN", "A 股"], ["US", "美股"], ["MACRO", "宏观"]];
const DAYS = [["1", "1 天"], ["7", "7 天"], ["14", "14 天"], ["31", "31 天"]];
const IMPORTANCE = [["1", "全部"], ["2", "较重要"], ["3", "重要"]];
const WEEK = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
const DAY_CAP = 200;

const pad = (n) => String(n).padStart(2, "0");
const isoDay = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const addDays = (iso, n) => { const d = new Date(`${iso}T00:00:00`); d.setDate(d.getDate() + n); return isoDay(d); };
const readList = (key, all) => {
  const v = (readPref(key) || "").split(",").filter((x) => all.includes(x));
  return v.length ? v : all.slice();
};

/** 数据源给的链接只认 http、https 开头的完整地址（和 cards.js 的新闻链接一样），别的当文字。 */
function webUrl(url) {
  try {
    const u = new URL(String(url || ""));
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch (e) {
    return null;
  }
}

/** 一天的标题：12-09 周三（今天）。 */
function dayTitle(iso, today) {
  const d = new Date(`${iso}T00:00:00`);
  const rel = iso === today ? "今天" : iso === addDays(today, 1) ? "明天" : iso === addDays(today, -1) ? "昨天" : "";
  return `${iso.slice(5)} ${WEEK[d.getDay()]}${rel ? `（${rel}）` : ""}`;
}

/** 一条事件：时刻 | 类型 | 名称（能点到个股页）+ 标题 + 细节。 */
function eventRow(e, { showDate = false } = {}) {
  const who = e.symbol ? h("a", { href: stockHref(e.symbol), class: "m2-ev-who" }, h("b", {}, e.name || e.symbol), h("span", {}, e.symbol))
    : e.name ? h("span", { class: "m2-ev-who" }, h("b", {}, e.name)) : null;
  const tagCls = e.type === "action" ? "tag" : e.importance >= 3 ? "tag tag-watch" : "tag";
  // 宏观数据的标题以国家开头、美股财报的以公司名开头（"韩国 三季度GDP…"），上一行已经粗体写了名字，这里不再重复
  const title = who && e.name && e.title.startsWith(`${e.name} `) ? e.title.slice(e.name.length + 1) : e.title;
  return h("div", { class: "m2-ev", role: "listitem" },
    // 宏观和财经事件没有时刻的，是数据源说时间未定（见 data/wscn.py 的说明）
    h("span", { class: "m2-ev-time num" }, showDate ? e.date.slice(5) : (e.time || (e.type === "macro" ? "待定" : "--"))),
    h("span", { class: "m2-ev-type" }, h("span", { class: tagCls }, e.type_label), e.importance >= 3 && e.type === "macro" ? h("span", { class: "tag tag-watch" }, "重要") : null),
    h("div", { class: "m2-ev-body" },
      who,
      h("div", { class: "m2-ev-title" }, webUrl(e.url) ? h("a", { href: webUrl(e.url), target: "_blank", rel: "noopener noreferrer" }, title) : title),
      e.detail ? h("div", { class: "m2-ev-detail" }, e.detail) : null));
}

export class EventsPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.mode = "date";
    this.seq = 0;
    this.listId = 0;
    this.today = isoDay(new Date());
    this.start = this.today;
    this.days = DAYS.some(([v]) => v === readPref(PREF.days)) ? readPref(PREF.days) : "7";
    this.types = readList(PREF.types, TYPE_ORDER);
    this.markets = readList(PREF.markets, MARKETS.map(([v]) => v));
    this.imp = IMPORTANCE.some(([v]) => v === readPref(PREF.imp)) ? readPref(PREF.imp) : "2";
    this.query = "";
    this.data = null;
    this.watch = null;

    this.modeSeg = segmented([["date", "按日期"], ["watch", "按自选表"]], this.mode, (v) => ctx.go(v === "date" ? "events" : `events/watch/${this.listId}`), "看法");
    this.tools = h("div", { class: "m2-ev-tools" });
    this.body = h("div", { class: "m2-ev-list" });
    this.el = h("div", { class: "m2-part" }, h("div", { class: "m2-bar" }, this.modeSeg.el, this.tools), this.body);
  }

  show(sub) {
    const parts = (sub || "").split("/");
    const mode = parts[0] === "watch" ? "watch" : "date";
    const id = Number(parts[1]);
    const listId = parts[0] === "watch" && Number.isInteger(id) && id >= 0 ? id : (mode === "watch" ? this.listId : null);
    const changed = mode !== this.mode || (mode === "watch" && listId !== this.listId) || !(mode === "date" ? this.data : this.watch);
    this.mode = mode;
    this.modeSeg.set(mode);
    if (mode === "watch") this.listId = listId;
    if (changed) this.render();
    else this.paintStatus();
  }

  hide() {}

  context() {
    if (this.mode === "date" && this.data) {
      const top = this.data.events.slice(0, 30).map((e) => `${e.date} ${e.time || ""} ${e.type_label}：${e.title}`);
      return { label: `事件：${this.data.start} ~ ${this.data.end}`, text: `我在看事件日历（${this.data.start} ~ ${this.data.end}），前几条：\n${top.join("\n")}` };
    }
    if (this.mode === "watch" && this.watch) {
      const lines = this.watch.items.filter((x) => x.next).slice(0, 30).map((x) => `${x.name}（${x.symbol}）：${x.next.date} ${x.next.title}`);
      return { label: `事件：${this.watch.list ? this.watch.list.name : "自选表"}`, text: `我在看自选表里股票的事件，接下来的：\n${lines.join("\n")}` };
    }
    return null;
  }

  render() {
    this.seq += 1;
    if (this.mode === "date") { this.renderDateTools(); this.loadDate(); }
    else { this.renderWatchTools(); this.loadWatch(); }
  }

  paintStatus() {
    if (this.mode === "date" && this.data) {
      const c = this.data.counts || {};
      const parts = TYPE_ORDER.filter((t) => c[t]).map((t) => `${this.data.types[t]} ${c[t]}`);
      this.ctx.setStatus(`${this.data.start.slice(5)} ~ ${this.data.end.slice(5)}`, parts.length ? ` · ${parts.join(" · ")}` : " · 没有事件");
    } else if (this.mode === "watch" && this.watch) {
      const n = this.watch.items.filter((x) => x.next).length;
      this.ctx.setStatus(`${this.watch.list ? this.watch.list.name : "自选表"} · ${this.watch.items.length} 只 · ${n} 只接下来有事件`);
    } else this.ctx.setStatus("财报、分红送转、限售解禁、宏观数据和财经事件");
  }

  // ---------------------------------------------------------------- 按日期 ----
  renderDateTools() {
    const date = h("input", { class: "input m2-date", type: "date", value: this.start, "aria-label": "从哪天开始",
      onChange: (e) => { if (/^\d{4}-\d{2}-\d{2}$/.test(e.target.value)) { this.start = e.target.value; this.loadDate(); } } });
    const step = (dir) => h("button", { class: "icon-btn", type: "button", "aria-label": dir < 0 ? "往前" : "往后",
      title: dir < 0 ? `往前 ${this.days} 天` : `往后 ${this.days} 天`,
      onClick: () => { this.start = addDays(this.start, dir * Number(this.days)); date.value = this.start; this.loadDate(); } },
      h("span", { "aria-hidden": "true" }, dir < 0 ? "‹" : "›"));
    const chip = (val, label, list, key) => h("button", { class: "chip", type: "button", "aria-pressed": String(list.includes(val)),
      onClick: (e) => {
        const on = list.includes(val);
        if (on && list.length === 1) return;              // 至少留一个
        if (on) list.splice(list.indexOf(val), 1); else list.push(val);
        e.currentTarget.setAttribute("aria-pressed", String(!on));
        writePref(key, list.join(","));
        this.loadDate();
      } }, label);
    const search = h("input", { class: "input m2-ev-search", type: "search", placeholder: "筛选：名称或代码", value: this.query,
      "aria-label": "按名称或代码筛选事件", onInput: debounce((e) => { this.query = e.target.value.trim(); this.paintDate(); }, 150) });
    fill(this.tools,
      h("div", { class: "m2-ev-range" }, step(-1), date, step(1),
        segmented(DAYS, this.days, (v) => { this.days = v; writePref(PREF.days, v); this.loadDate(); }, "看几天").el,
        h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => { this.start = this.today; date.value = this.today; this.loadDate(); } }, "回到今天")),
      h("div", { class: "m2-ev-filters" },
        h("div", { class: "chips", role: "group", "aria-label": "事件类型" },
          ...TYPE_ORDER.map((t) => chip(t, { earnings: "财报", dividend: "分红送转", lockup: "限售解禁", macro: "宏观和财经事件" }[t], this.types, PREF.types))),
        h("div", { class: "chips", role: "group", "aria-label": "市场" }, ...MARKETS.map(([v, l]) => chip(v, l, this.markets, PREF.markets))),
        h("label", { class: "m2-inline" }, h("span", {}, "宏观"),
          segmented(IMPORTANCE, this.imp, (v) => { this.imp = v; writePref(PREF.imp, v); this.loadDate(); }, "宏观数据和财经事件的重要程度").el),
        search));
  }

  async loadDate() {
    const seq = ++this.seq;
    const slow = this.markets.includes("US") && this.types.includes("earnings") && Number(this.days) > 1;
    if (this.data) this.body.classList.add("is-busy");
    else fill(this.body, skeleton("feed"));
    if (slow && !this.data) this.body.prepend(h("p", { class: "hint m2-gap" }, "美股财报一天要查一次（纳斯达克的接口 1 秒 1 次），第一次看要等几秒到十几秒。"));
    try {
      const d = await m2.events({ start: this.start, days: Number(this.days), types: this.types, markets: this.markets, importance: Number(this.imp) });
      if (seq !== this.seq) return;
      this.data = d;
      this.showAll = new Set();
      this.paintDate();
      this.ctx.changed();
    } catch (e) {
      if (seq !== this.seq) return;
      this.data = null;
      fill(this.body, errorBox(`事件没有取到：${e.message}`, () => this.loadDate()));
    } finally {
      if (seq === this.seq) this.body.classList.remove("is-busy");
    }
  }

  paintDate() {
    const d = this.data;
    if (!d) return;
    this.paintStatus();
    const q = this.query.toLowerCase();
    const match = (e) => !q || `${e.name || ""} ${e.symbol || ""} ${e.title || ""}`.toLowerCase().includes(q);
    const byDay = new Map();
    for (const e of d.events) {
      if (!match(e)) continue;
      if (!byDay.has(e.date)) byDay.set(e.date, []);
      byDay.get(e.date).push(e);
    }
    const errors = d.errors && d.errors.length ? h("div", { class: "notice-box m2-gap" },
      `有 ${d.errors.length} 个来源没取到，其余照常显示：`, h("ul", { class: "m2-errs" }, ...d.errors.map((x) => h("li", {}, `${x.source}：${x.error}`)))) : null;
    if (!byDay.size) {
      fill(this.body, errors, emptyState({ title: q ? "没有符合筛选的事件" : "这段日子里没有事件",
        text: q ? "换个名称或代码试试，或者清空筛选框。" : "可以多看几天、往后翻，或者在上面多选几种事件类型、市场。" }),
        footnotes(d.notes).list);
      return;
    }
    const days = [...byDay.keys()].sort();
    fill(this.body, errors, ...days.map((day) => {
      const list = byDay.get(day);
      const all = this.showAll.has(day) || list.length <= DAY_CAP;
      const sec = h("section", { class: "panel m2-day" },
        h("div", { class: "m2-panel-head" }, h("h2", {}, dayTitle(day, this.today)), h("span", { class: "m2-aside" }, `${list.length} 条`)),
        h("div", { class: "m2-ev-rows", role: "list" }, ...(all ? list : list.slice(0, DAY_CAP)).map((e) => eventRow(e))),
        all ? null : h("div", { class: "m2-more" }, h("button", { class: "btn btn-small", type: "button",
          onClick: () => { this.showAll.add(day); this.paintDate(); } }, `显示这一天的全部 ${list.length} 条`)));
      return sec;
    }), footnotes(d.notes).list);
  }

  // ---------------------------------------------------------------- 按自选表 ----
  async renderWatchTools() {
    const seq = this.seq;
    const select = h("select", { class: "select", "aria-label": "哪个自选表", onChange: (e) => this.ctx.go(`events/watch/${e.target.value}`) });
    fill(this.tools, h("label", { class: "m2-inline" }, h("span", {}, "自选表"), select),
      h("span", { class: "hint" }, "最近 30 天和接下来 90 天"));
    try {
      const got = await m2.lists();
      if (seq !== this.seq) return;
      fill(select, ...got.lists.map((l) => h("option", { value: String(l.id), selected: l.id === this.listId }, `${l.name}（${l.count}）`)));
    } catch (e) {
      fill(select, h("option", { value: String(this.listId) }, "自选表"));
    }
  }

  async loadWatch() {
    const seq = this.seq;
    fill(this.body, h("p", { class: "hint m2-gap" }, "逐只查表里股票的事件，股票多时要等一会儿。"), skeleton("feed"));
    try {
      const d = await m2.watchEvents(this.listId);
      if (seq !== this.seq) return;
      this.watch = d;
      this.paintWatch();
      this.ctx.changed();
    } catch (e) {
      if (seq !== this.seq) return;
      this.watch = null;
      fill(this.body, errorBox(`事件没有取到：${e.message}`, () => this.loadWatch()),
        h("p", { class: "m2-gap" }, h("a", { href: "#/board/lists" }, "去自选表看看")));
    }
  }

  paintWatch() {
    const d = this.watch;
    this.paintStatus();
    if (!d.items.length) {
      fill(this.body, emptyState({ title: "这个自选表里没有股票", text: "指数没有事件；先在自选表里加几只股票。",
        action: { label: "去自选表", href: `#/board/lists/${this.listId}` } }));
      return;
    }
    const withEvents = d.items.filter((x) => x.events.length);
    const without = d.items.filter((x) => !x.events.length);
    const errors = d.errors && d.errors.length ? h("div", { class: "notice-box m2-gap" },
      `有 ${d.errors.length} 处没取到，其余照常显示：`, h("ul", { class: "m2-errs" }, ...d.errors.map((x) => h("li", {}, `${x.source}：${x.error}`)))) : null;
    fill(this.body, errors,
      ...withEvents.map((x) => {
        const later = x.events.filter((e) => e.date >= d.today);
        const past = x.events.filter((e) => e.date < d.today).reverse();
        return h("section", { class: "panel m2-day" },
          h("div", { class: "m2-panel-head" },
            h("h2", {}, h("a", { href: stockHref(x.symbol) }, x.name), " ", h("span", { class: "num muted" }, x.symbol)),
            h("span", { class: "m2-aside" }, x.next ? `下一件：${x.next.date.slice(5)} ${x.next.type_label}` : "接下来 90 天没有")),
          later.length ? h("div", { class: "m2-ev-rows", role: "list", "aria-label": "接下来" }, ...later.map((e) => eventRow(e, { showDate: true }))) : null,
          past.length ? h("details", { class: "m2-past" }, h("summary", {}, `最近 30 天 ${past.length} 件`),
            h("div", { class: "m2-ev-rows", role: "list" }, ...past.map((e) => eventRow(e, { showDate: true })))) : null);
      }),
      without.length ? h("p", { class: "hint m2-gap" }, `这段时间没找到事件的 ${without.length} 只：`,
        ...without.map((x, i) => [i ? "、" : "", h("a", { href: stockHref(x.symbol) }, x.name)])) : null,
      footnotes(d.notes).list);
  }
}
