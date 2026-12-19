// 复盘页（#/review）：docs/qpan-plan.md 3.3。不用模型、不打分、不下结论。
//
// 地址：#/review（最近一个收完盘的交易日的复盘）、#/review/daily/<日期>（存下来的某一天）、#/review/history（以前的复盘）、
//       #/review/stock（个股体检，还没选股票）、#/review/<代码>（这只股票的体检）。代码里没有斜杠，也不会是
//       daily / history / stock 这几个小写词，所以不会撞上。
// 每日复盘第一次打开时现生成（要取指数、涨跌家数，逐只算自选股的 11 个策略信号，几十秒）；存过的直接给。
// 先后点得快的时候：每次取数领一个号，晚到的旧结果不盖掉新的。
// 「多空对照」：接入了模型、而且助手的技能里有开着的「多空对照」时才出现，点了把「/多空对照 代码」放进助手的输入框，
// 由用户确认发送（app.ask）。

import { symbolSearch } from "../cards.js";
import { copyText, emptyState, errorBox, fill, fmtAgo, h, icon, pageHead, skeleton, swap, tabRow, toast } from "../ui.js";
import { reviewApi, saveText } from "./api.js";
import { dailyBody } from "./daily.js";
import { weekday } from "./parts.js";
import { stockBody } from "./stock.js";

const TABS = [["daily", "每日复盘"], ["stock", "个股体检"], ["history", "以前的复盘"]];
// 体检空着的时候给三个例子，A 股、港股、美股各一只
const EXAMPLES = [{ symbol: "600519.SH", name: "贵州茅台" }, { symbol: "00700.HK", name: "腾讯控股" }, { symbol: "AAPL.US", name: "苹果" }];
const SKILL = "多空对照";
const SKILL_TTL = 60_000;

export default class ReviewView {
  constructor(app) {
    this.app = app;
    this.tab = "daily";
    this.daily = null;            // { report, markdown, notify_text, generated }
    this.dailyWant = null;        // 正在看的那一天：null = 最近一个收完盘的交易日
    this.dailyError = null;
    this.dailyBusy = false;
    this.stock = null;            // 体检的结果
    this.stockWant = null;        // 要看的股票代码
    this.stockError = null;
    this.stockBusy = false;
    this.history = null;
    this.seq = { daily: 0, stock: 0, history: 0 };
    this.stockHash = "#/review/stock";
    this.dailyHash = "#/review";
    this.skillOk = null;          // { ok, at }
    this.tabs = tabRow(TABS, this.tab, (t) => this.goTab(t), "复盘");
    this.head = pageHead({ title: "复盘", status: "按写明的规则汇总已经发生的事，不用模型", tabs: this.tabs.el });
    this.bar = h("div", { class: "rv-bar" });
    this.body = h("div", { class: "rv-body" });
    this.el = h("section", { class: "view view-review" }, this.head.bar, this.bar, this.body);
    document.addEventListener("agentchange", () => { this.skillOk = null; if (this.tab === "stock") this.renderStockBar(); });
  }

  // ---------------------------------------------------------------- 路由 ----
  show(arg) {
    const a = arg || "";
    if (a === "history") { this.setTab("history"); this.loadHistory(); return; }
    if (a === "stock") { this.setTab("stock"); this.openStock(null); return; }
    if (a === "" || a === "daily") { this.setTab("daily"); this.openDaily(null); return; }
    if (a.startsWith("daily/")) { this.setTab("daily"); this.openDaily(a.slice(6)); return; }
    this.setTab("stock");
    this.openStock(a);
  }

  hide() {}

  goTab(t) {
    this.app.go(t === "daily" ? this.dailyHash : t === "stock" ? this.stockHash : "#/review/history");
  }

  setTab(t) {
    this.tab = t;
    this.tabs.set(t);
    this.app.contextChanged();
  }

  // ---------------------------------------------------------------- 每日复盘 ----
  openDaily(date) {
    const want = date || null;
    this.dailyHash = want ? `#/review/daily/${want}` : "#/review";
    const have = this.daily && (want ? this.daily.report.date === want : this.daily.latest);
    if ((have && !this.dailyError) || (this.dailyBusy && this.dailyWant === want)) { this.renderDaily(); return; }
    this.loadDaily(want, false);
  }

  async loadDaily(want, refresh) {
    const mine = (this.seq.daily += 1);
    this.dailyWant = want;
    this.dailyBusy = true;
    this.dailyError = null;
    this.renderDaily();
    let data = null;
    try {
      data = want ? await reviewApi.day(want) : await reviewApi.latest(refresh);
    } catch (e) {
      if (mine !== this.seq.daily) return;
      this.dailyError = e;
    }
    if (mine !== this.seq.daily) return;
    this.dailyBusy = false;
    if (data) {
      this.daily = { ...data, latest: !want };
      if (refresh) toast(data.generated ? "重新生成好了" : "这一天的复盘已经是最新的");
    }
    this.renderDaily();
    this.app.contextChanged();
  }

  renderDaily() {
    if (this.tab !== "daily") return;
    const d = this.daily;
    const showing = d && (this.dailyWant ? d.report.date === this.dailyWant : d.latest) ? d : null;
    this.renderDailyBar(showing);
    if (!showing) {
      if (this.dailyBusy) {
        this.head.setStatus(this.dailyWant ? `正在取 ${this.dailyWant} 的复盘` : "正在生成最近一个收完盘的交易日的复盘：要取指数、涨跌家数，逐只算自选股的策略信号，第一次要几十秒");
        fill(this.body, skeleton("rows"));
        return;
      }
      const e = this.dailyError;
      this.head.setStatus("按写明的规则汇总已经发生的事，不用模型");
      // 没存那一天：只出空状态（「看最近的复盘」在上面那一条里已经有了，这里给去列表的路），不再另加一条错误
      if (e && e.status === 404) {
        fill(this.body, emptyState({ title: `没有 ${this.dailyWant} 的复盘`, text: "只存生成过的那几天。",
          action: { label: "看存下来的那几天", href: "#/review/history" } }));
        return;
      }
      fill(this.body, e ? errorBox(`复盘没出来：${e.message}`, () => this.loadDaily(this.dailyWant, false)) : null);
      return;
    }
    const r = showing.report;
    const when = String(r.generated_at || "").replace("T", " ").slice(5, 16);
    this.head.setStatus(`${r.date}（${weekday(r.date)}）的复盘 · ${when} 生成`);
    swap(this.body,
      this.dailyError ? errorBox(`重新生成没成：${this.dailyError.message}`, () => this.loadDaily(null, true)) : null,
      r.headline ? h("p", { class: "rv-headline" }, r.headline) : null,
      ...dailyBody(this.app, showing));
    this.body.classList.toggle("is-busy", this.dailyBusy);
  }

  renderDailyBar(d) {
    if (this.tab !== "daily") return;
    const latest = !this.dailyWant;
    const regen = latest ? h("button", { class: "btn btn-small", type: "button", disabled: this.dailyBusy,
      onClick: () => this.loadDaily(null, true) }, this.dailyBusy && d ? h("span", { class: "spinner" }) : null,
      this.dailyBusy && d ? "在重新生成" : "重新生成") : null;
    const copy = d ? h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => copyText(d.markdown, "复制了 Markdown") },
      icon("copy"), "复制 Markdown") : null;
    const save = d ? h("button", { class: "btn btn-small btn-quiet", type: "button",
      onClick: () => saveText(d.markdown, `daily-review-${d.report.date}.md`) }, "下载 .md") : null;
    const back = !latest ? h("a", { class: "text-btn", href: "#/review" }, "看最近的复盘") : null;
    fill(this.bar, h("div", { class: "rv-bar-row" },
      h("span", { class: "rv-bar-hint" }, latest ? "A 股最近一个收完盘的交易日（北京时间 15:35 以后才算收完）"
        : d ? `存下来的 ${d.report.date}` : this.dailyWant),
      h("span", { class: "grow" }), back, copy, save, regen));
  }

  // ---------------------------------------------------------------- 以前的复盘 ----
  async loadHistory() {
    const mine = (this.seq.history += 1);
    this.head.setStatus("每生成一份存一份，同一天重新生成就换成新的那份");
    fill(this.bar);
    if (!this.history) fill(this.body, skeleton("rows"));
    let data;
    try {
      data = await reviewApi.list(120);
    } catch (e) {
      if (mine !== this.seq.history || this.tab !== "history") return;
      fill(this.body, errorBox(`以前的复盘没取到：${e.message}`, () => this.loadHistory()));
      return;
    }
    if (mine !== this.seq.history || this.tab !== "history") return;
    this.history = data;
    const items = data.items || [];
    if (!items.length) {
      swap(this.body, emptyState({ title: "还没有存下来的复盘", text: "打开「每日复盘」就会生成最近一个收完盘的交易日的那份；在助手的定时任务里加「每日复盘」，每个交易日到点生成并发到你配好的通知渠道。",
        action: { label: "生成最近的复盘", href: "#/review" } }));
      return;
    }
    swap(this.body,
      h("ul", { class: "rv-days" }, ...items.map((it) => h("li", {},
        h("a", { href: `#/review/daily/${it.date}` },
          h("span", { class: "rv-day num" }, it.date, h("small", {}, weekday(it.date))),
          h("span", { class: "rv-day-line" }, it.headline || "（没有摘要）"),
          h("span", { class: "rv-dim" }, fmtAgo(it.generated_at)))))),
      data.total > items.length ? h("p", { class: "hint" }, `一共存了 ${data.total} 份，这里列最近的 ${items.length} 份。`) : null);
  }

  // ---------------------------------------------------------------- 个股体检 ----
  openStock(symbol) {
    if (!symbol) {
      this.seq.stock += 1;            // 还没回来的体检作废：回来了也不把空着的页面换掉
      this.stockHash = "#/review/stock";
      this.stockWant = null;
      this.stockBusy = false;
      this.stockError = null;
      this.renderStock();
      return;
    }
    this.stockHash = `#/review/${encodeURIComponent(symbol)}`;
    if (this.stockWant === symbol && ((this.currentStock() && !this.stockError) || this.stockBusy)) { this.renderStock(); return; }
    this.loadStock(symbol, false);
  }

  async loadStock(symbol, refresh) {
    const mine = (this.seq.stock += 1);
    this.stockWant = symbol;
    this.stockBusy = true;
    this.stockError = null;
    this.renderStock();
    let r = null;
    try {
      r = await reviewApi.stock(symbol, refresh);
    } catch (e) {
      if (mine !== this.seq.stock) return;
      this.stockError = e;
    }
    if (mine !== this.seq.stock) return;
    this.stockBusy = false;
    if (r) this.stock = r;
    this.renderStock();
    this.app.contextChanged();
  }

  currentStock() {
    const r = this.stock;
    if (!r || !this.stockWant) return null;
    const want = this.stockWant.toUpperCase();
    return r.symbol.toUpperCase() === want || r.symbol.split(".")[0] === want.split(".")[0] ? r : null;
  }

  renderStock() {
    if (this.tab !== "stock") return;
    this.renderStockBar();
    const r = this.currentStock();
    if (!this.stockWant) {
      this.head.setStatus("一只股票的事实汇到一页，加一张核对清单；不打分、不下结论");
      swap(this.body, this.stockEmpty());
      return;
    }
    if (!r) {
      if (this.stockBusy) {
        this.head.setStatus(`正在体检 ${this.stockWant}：要算 11 个策略的信号和回测、问价格行为模块、取财报和新闻，十几秒`);
        fill(this.body, skeleton("rows"));
        return;
      }
      this.head.setStatus("一只股票的事实汇到一页，加一张核对清单；不打分、不下结论");
      const e = this.stockError;
      fill(this.body, e ? errorBox(`体检没做成：${e.message}`, e.status && e.status < 500 ? null : () => this.loadStock(this.stockWant, false)) : null,
        this.stockEmpty());
      return;
    }
    this.head.setStatus(`${r.name} ${r.symbol} · 截至 ${r.as_of || "--"} 收盘 · ${String(r.generated_at || "").replace("T", " ").slice(11, 16)} 体检`);
    swap(this.body,
      this.stockError ? errorBox(`重新体检没成：${this.stockError.message}`, () => this.loadStock(this.stockWant, true)) : null,
      ...stockBody(this.app, r));
    this.body.classList.toggle("is-busy", this.stockBusy);
  }

  renderStockBar() {
    if (this.tab !== "stock") return;
    // 搜索框只建一次：正在输入时体检的结果回来了，也不换掉输入框、不改里面的字
    if (!this.search) this.search = symbolSearch({ placeholder: "搜索股票：名称、代码或拼音", onPick: (x) => this.app.go(`#/review/${encodeURIComponent(x.symbol)}`) });
    const search = this.search;
    const r = this.currentStock();
    if (document.activeElement !== search.input) search.input.value = r ? `${r.name} ${r.symbol}` : (this.stockWant || "");
    const again = r ? h("button", { class: "btn btn-small", type: "button", disabled: this.stockBusy, onClick: () => this.loadStock(r.symbol, true) },
      this.stockBusy ? h("span", { class: "spinner" }) : null, this.stockBusy ? "在体检" : "重新体检") : null;
    this.askSlot = h("span", { class: "rv-ask" });
    fill(this.bar, h("div", { class: "rv-bar-row" }, h("div", { class: "rv-pick" }, search.el), h("span", { class: "grow" }), this.askSlot, again));
    if (r) this.renderAsk(r);
  }

  /** 「多空对照」按钮：接入了模型、技能开着才有。点了把「/多空对照 代码」放进助手的输入框，由用户确认发送。 */
  async renderAsk(r) {
    const slot = this.askSlot;
    const agent = (this.app.status && this.app.status.agent) || {};
    if (!agent.ready || !this.app.has("agent")) { fill(slot); return; }
    if (!this.skillOk || Date.now() - this.skillOk.at > SKILL_TTL) {
      let ok = false;
      try {
        const data = await reviewApi.skills();
        ok = [...(data.skills || []), ...(data.builtin || [])].some((s) => s.name === SKILL && s.enabled);
      } catch (e) { ok = false; }
      this.skillOk = { ok, at: Date.now() };
    }
    if (slot !== this.askSlot || !slot.isConnected) return;
    fill(slot, this.skillOk.ok ? h("button", { class: "btn btn-small", type: "button", title: "让助手先取齐事实，再把支持看多、支持看空的事实分开摆出来；不给买卖结论",
      onClick: () => this.app.ask(`/${SKILL} ${r.name} ${r.symbol}`) }, icon("chat"), SKILL) : null);
  }

  stockEmpty() {
    const market = this.app.view("market");
    const current = market && market.symbol && market.quote ? [{ symbol: market.quote.symbol, name: market.quote.name, current: true }] : [];
    const examples = [...current, ...EXAMPLES.filter((x) => !current.some((c) => c.symbol === x.symbol))];
    return h("div", { class: "rv-empty" },
      emptyState({ title: "选一只股票，把它的事实汇到一页",
        text: "走势位置、11 个内置策略现在的信号和近 3 年回测、价格行为、估值和财报摘要、盘面、之后的财报分红解禁、最近的新闻标题，最后一张核对清单。"
          + "每条清单是写明的条件和取到的数，不打分，也不下结论。" }),
      h("div", { class: "rv-try" }, h("span", {}, "试一只："),
        ...examples.map((x) => h("a", { class: "chip", href: `#/review/${encodeURIComponent(x.symbol)}` },
          x.name, x.current ? h("small", {}, "（行情页正在看的）") : null))));
  }

  // ------------------------------------------------------------ 助手的上下文 ----
  context() {
    if (this.tab === "daily" && this.daily && (this.dailyWant ? this.daily.report.date === this.dailyWant : this.daily.latest)) {
      const r = this.daily.report;
      const label = `每日复盘 · ${r.date}`;
      const parts = [label, r.headline, (r.missing || []).length ? `没取到：${r.missing.map((m) => m.title).join("、")}` : null,
        "要细节可以用 review_daily 取这一天的 Markdown"];
      return { label, text: parts.filter(Boolean).join("；").slice(0, 600) };
    }
    const r = this.tab === "stock" ? this.currentStock() : null;
    if (!r) return null;
    const label = `体检 · ${r.name} ${r.symbol}`;
    const sig = r.sections.signals || {};
    const pa = r.sections.price_action || {};
    const parts = [label, `截至 ${r.as_of} 收盘`,
      sig.status === "ok" ? `策略信号：持有 ${sig.counts.hold} / 部分 ${sig.counts.partial} / 空仓 ${sig.counts.flat}${sig.changed.length ? `，最近一根变了：${sig.changed.join("、")}` : ""}` : null,
      pa.status === "ok" ? `价格行为：${pa.conclusion.action_text}` : null,
      (r.missing || []).length ? `没取到：${r.missing.map((m) => m.title).join("、")}` : null,
      "要细节可以用 review_stock 取这只股票的体检"];
    return { label, text: parts.filter(Boolean).join("；").slice(0, 600) };
  }
}
