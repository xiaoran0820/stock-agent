// 行情：指数概览、自选股、个股详情（K 线、技术指标、新闻、公告）。

import { api } from "../api.js";
import { klinePanel, newsList, quoteRow, symbolSearch, sweepCharts } from "../cards.js";
import { MARKET_NAME, collapse, currencyName, dirClass, edgeFade, emptyState, enter, errorBox, fmtBig, fmtPct, fmtPrice,
         fmtQuoteTime, fmtSigned, fill, h, haptic, icon, isNum, loading, pageHead, skeleton, slideMark, term, toast } from "../ui.js";

export class MarketView {
  constructor(app) {
    this.app = app;
    this.symbol = null;
    this.watch = [];
    this.editing = false;
    this.anyOpen = false;
    this.seen = new Map();          // "位置:代码" -> 上次画出来的价格：自动刷新后和它比，涨了跌了闪一下
    this.rowEls = new Map();        // 自选列表里每只股票的那一行（移出时先把它收起来）
    this.rowSymbols = null;         // 上次画出来的自选股；第一次画之前是 null（那时没有"新加的"）
    // 页面重新露出来（手机从后台回来、电脑切回这个标签页）时马上刷一次，不等下一轮
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && this.el.isConnected && this.started) this.schedule(0);
    });

    this.strip = h("div", { class: "index-strip", "aria-label": "主要指数" });
    this.fadeStrip = edgeFade(this.strip);
    this.watchList = h("div", {});
    this.editBtn = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => {
      this.editing = !this.editing;
      this.editBtn.textContent = this.editing ? "完成" : "编辑";
      this.renderWatch();
    } }, "编辑");
    this.detail = h("div", { class: "detail" });
    this.search = symbolSearch({ onPick: (r, input) => { input.value = ""; input.blur(); this.app.go(`#/market/${encodeURIComponent(r.symbol)}`); } });
    this.head = pageHead({ title: "行情", tools: [this.search.el] });
    this.guideBox = h("div", { class: "guide-slot", hidden: true });     // 「从这里开始」（guide.js）
    this.el = h("section", { class: "view view-market", dataset: { detail: "0" } },
      this.head.bar, this.head.intro, this.guideBox,
      this.strip,
      h("div", { class: "market-cols" },
        h("div", { class: "panel watch" }, h("div", { class: "watch-head" }, h("h2", {}, "自选"), this.editBtn), this.watchList),
        this.detail));
  }

  /** 把例子填进搜索框并展开结果（「从这里开始」的第一步、自选为空时的按钮）。页面还没放上去时，等 show() 再填。 */
  focusSearch(text = "") {
    this.pendingSearch = text;
    if (this.el.isConnected && this.el.dataset.detail === "0") this.applySearch();
  }

  applySearch() {
    if (this.pendingSearch === undefined) return;
    const { input } = this.search;
    input.value = this.pendingSearch;
    this.pendingSearch = undefined;
    input.focus();
    if (input.value) input.dispatchEvent(new Event("input"));
  }

  /** 标题下面的一句话：自选股今天几涨几跌（市场开没开在下面的指数条里，不重复）。 */
  renderStatus() {
    const quoted = this.watch.map((w) => w.quote).filter((q) => q && !q.error && isNum(q.change_pct));
    if (!this.watch.length) { this.head.setStatus("还没有自选股"); return; }
    if (!quoted.length) { this.head.setStatus(`自选 ${this.watch.length} 只`); return; }
    const up = quoted.filter((q) => q.change_pct > 0).length;
    const down = quoted.filter((q) => q.change_pct < 0).length;
    const flat = quoted.length - up - down;
    this.head.setStatus(`自选 ${this.watch.length} 只：`,
      h("span", { class: "up" }, `${up} 涨`), " · ", h("span", { class: "down" }, `${down} 跌`), flat ? ` · ${flat} 平` : "");
  }

  // 进入页面 / 路由变化。fresh：是不是刚从别的页面切过来（那时整页有自己的进场过渡）
  async show(symbol, fresh) {
    const wide = this.app.stageWidth() >= 860;
    const now = symbol ? "1" : "0";
    const swap = !wide && !fresh && this.started && this.el.dataset.detail !== now;     // 窄屏上列表 ⇄ 详情换屏
    const stage = this.el.closest(".stage");
    if (swap && symbol && stage) this.listScroll = stage.scrollTop;     // 换屏之前量：列表一藏起来，滚动位置就被压成 0 了
    this.el.dataset.detail = now;
    if (swap) this.slide(Boolean(symbol));
    this.app.guide.mount(this.guideBox);
    if (!this.started) {
      this.started = true;
      fill(this.strip, skeleton("strip"));
      fill(this.watchList, skeleton("rows"));
      await Promise.all([this.loadOverview(), this.loadWatch()]);
    }
    if (!symbol) this.applySearch();
    const target = symbol || (wide && this.watch.length ? this.watch[0].symbol : null);
    if (target && target !== this.symbol) this.openDetail(target);
    if (!target) { this.symbol = null; fill(this.detail, ); sweepCharts(); }
    this.renderWatch();
    this.schedule();
  }

  hide() {
    clearTimeout(this.timer);
  }

  /** 窄屏上列表和详情是一前一后两屏：进详情时从右边推进来、从顶上看起；回列表时退回来，回到刚才滚到的位置
   *  （位置由 show() 在换屏之前记下）。 */
  slide(intoDetail) {
    const stage = this.el.closest(".stage");
    if (stage) stage.scrollTop = intoDetail ? 0 : this.listScroll || 0;
    enter(intoDetail ? this.detail : this.el, intoDetail ? "push" : "pop", 260);
  }

  /** 和这个位置上次画出来的价格比：涨了返回 " tick-up"，跌了返回 " tick-down"（拼在 class 后面闪一下），
   *  第一次画或没变返回 ""。where 区分指数条、自选列表、详情，同一只股票在三处各比各的。 */
  tick(where, symbol, price) {
    const key = `${where}:${symbol}`;
    const before = this.seen.get(key);
    if (isNum(price)) this.seen.set(key, price);
    if (!isNum(before) || !isNum(price) || before === price) return "";
    return price > before ? " tick-up" : " tick-down";
  }

  /** delay 不给时按节奏来：有市场在交易时 5 秒一刷，否则 1 分钟。 */
  schedule(delay = this.anyOpen ? 5000 : 60000) {
    clearTimeout(this.timer);
    this.timer = setTimeout(async () => {
      if (!document.hidden && this.el.isConnected) {
        await Promise.all([this.loadOverview(true), this.loadWatch(true), this.refreshQuote()]);
      }
      if (this.el.isConnected) this.schedule();
    }, delay);
  }

  // ---------------------------------------------------------------- 指数 ----
  async loadOverview(quiet) {
    try {
      const ov = await api.overview();
      this.anyOpen = ov.markets.some((m) => m.is_open);
      fill(this.strip, ...ov.markets.map((m) => h("div", { class: "index-group" },
        h("div", { class: "mkt" }, h("i", { class: "live", "aria-hidden": "true", dataset: { open: String(Boolean(m.is_open)) } }),
          h("b", {}, m.name), ` ${m.phase}`),
        ...m.indexes.map((q) => {
          const dir = dirClass(q.change_pct);
          return h("button", { class: "index-tile", type: "button", onClick: () => this.app.go(`#/market/${encodeURIComponent(q.symbol)}`) },
            h("div", { class: "n" }, q.name), h("div", { class: `p ${dir}${this.tick("index", q.symbol, q.price)}` }, fmtPrice(q.price, 2)),
            h("div", { class: `c ${dir}` }, `${fmtSigned(q.change, 2)}  ${fmtPct(q.change_pct)}`));
        }))));
      this.fadeStrip();
    } catch (e) {
      if (!quiet) fill(this.strip, errorBox(e.message, () => this.loadOverview()));
    }
  }

  // ---------------------------------------------------------------- 自选 ----
  async loadWatch(quiet) {
    try {
      const data = await api.watchlist();
      this.watch = data.items;
      this.renderWatch();
    } catch (e) {
      if (!quiet) fill(this.watchList, errorBox(e.message, () => this.loadWatch()));
    }
  }

  renderWatch() {
    const before = this.rowSymbols;
    this.rowSymbols = new Set(this.watch.map((w) => w.symbol));
    this.rowEls.clear();
    this.renderStatus();
    if (!this.watch.length) {
      fill(this.watchList, emptyState({ title: "还没有自选股",
        text: "搜到想关注的股票，在它的详情里点「加自选」。以后打开这一页，它们的价格和涨跌都在这里。",
        action: { label: "搜一只股票", onClick: () => this.focusSearch("") } }));
      return;
    }
    fill(this.watchList, ...this.watch.map((item) => {
      const q = item.quote || { symbol: item.symbol, name: item.name, error: "暂无行情" };
      const action = this.editing ? h("button", { class: "icon-btn qt-remove", type: "button", "aria-label": `移出自选：${item.name}`,
        onClick: () => this.toggleWatch(item.symbol, true) }, icon("trash")) : null;
      const row = quoteRow({ ...q, name: q.name || item.name }, { current: item.symbol === this.symbol, action,
        tick: this.tick("watch", item.symbol, q.price), onPick: (s) => this.app.go(`#/market/${encodeURIComponent(s)}`) });
      if (before && !before.has(item.symbol)) row.classList.add("row-in");        // 新加进来的那一行滑进来
      this.rowEls.set(item.symbol, row);
      return row;
    }));
  }

  async toggleWatch(symbol, inList) {
    try {
      const data = inList ? await api.watchRemove(symbol) : await api.watchAdd(symbol);
      haptic("light");
      if (inList) await collapse(this.rowEls.get(symbol));      // 被移出的那一行先收起来，再重画列表
      this.watch = data.items;
      this.renderWatch();
      this.updateWatchButton(true);
      toast(inList ? "已移出自选" : "已加入自选");
      if (!inList) this.app.guide.done("watch");                // 放在提示后面：引导因此做完时，它那句提示盖掉这句
    } catch (e) {
      toast(e.message);
    }
  }

  /** animate：刚点过加自选 / 移出自选，状态变了的话星星弹一下。 */
  updateWatchButton(animate) {
    if (!this.watchBtn || !this.symbol) return;
    const inList = this.watch.some((w) => w.symbol === this.symbol);
    const star = icon("star");
    if (animate && this.watchBtn.getAttribute("aria-pressed") !== String(inList)) star.classList.add("pop");
    fill(this.watchBtn, star, inList ? "已自选" : "加自选");
    this.watchBtn.setAttribute("aria-pressed", String(inList));
    this.watchBtn.onclick = () => this.toggleWatch(this.symbol, inList);
  }

  // ---------------------------------------------------------------- 详情 ----
  async openDetail(symbol) {
    this.symbol = symbol;
    fill(this.detail, skeleton("detail"));
    sweepCharts();
    let q;
    try {
      q = (await api.quotes([symbol])).quotes[0];
    } catch (e) {
      fill(this.detail, this.backBar(symbol), errorBox(e.message, () => this.openDetail(symbol)));
      return;
    }
    if (this.symbol !== symbol) return;
    if (!q || q.error) {
      fill(this.detail, this.backBar(symbol), errorBox((q && q.error) || "没有查到这只股票"));
      return;
    }
    this.symbol = q.symbol;                  // 归一成统一代码
    this.quoteBox = h("div", {});
    this.factsBox = h("dl", { class: "facts" });
    this.watchBtn = h("button", { class: "btn btn-line btn-small star-btn", type: "button" });
    const panel = klinePanel(q.symbol);
    const tabBody = h("div", {});
    const tabs = [["tech", "技术指标"], ["news", "新闻"]];
    if (q.market === "CN" && q.kind === "stock") tabs.push(["ann", "公告"]);
    tabs.push(["table", "近期行情表"]);
    const buttons = tabs.map(([key, label]) => h("button", { type: "button", role: "tab", "aria-selected": "false",
      onClick: () => select(key) }, label));
    const tabList = h("div", { class: "tabs", role: "tablist" }, ...buttons);
    const placeMark = slideMark(tabList, (b) => b.getAttribute("aria-selected") === "true");   // 底线滑到选中的标签下
    const select = (key) => {
      buttons.forEach((b, i) => b.setAttribute("aria-selected", String(tabs[i][0] === key)));
      placeMark();
      panel.table.hidden = key !== "table";
      tabBody.hidden = key === "table";
      if (key === "tech") this.loadTech(q.symbol, tabBody);
      if (key === "news") this.loadNews(q.symbol, tabBody);
      if (key === "ann") this.loadAnnouncements(q.symbol, tabBody);
    };
    const isIndex = q.kind === "index";
    fill(this.detail, 
      h("div", { class: "detail-head" },
        h("button", { class: "icon-btn back", type: "button", "aria-label": "返回列表", onClick: () => this.app.go("#/market") }, icon("back")),
        h("div", { class: "detail-name" }, h("h2", {}, q.name), h("span", { class: "code" }, q.symbol),
          h("span", { class: "tag" }, isIndex ? "指数" : q.kind === "etf" ? "ETF" : MARKET_NAME[q.market])),
        this.watchBtn),
      this.quoteBox, this.factsBox, panel.el,
      isIndex ? null : h("div", { class: "quick" },
        h("button", { class: "btn btn-line", type: "button", onClick: () => this.app.backtestSymbol(q.symbol, q.name) }, icon("backtest"), "回测这只股票"),
        h("button", { class: "btn btn-line", type: "button",
          onClick: () => this.app.ask(`分析一下${q.name}（${q.symbol}）：最近的走势、技术面状态和值得注意的新闻`) }, icon("chat"), "问助手")),
      tabList, tabBody, panel.table);
    this.seen.delete(`detail:${q.symbol}`);       // 刚打开的这只不和很久以前看到的价格比
    this.renderQuote(q);
    this.updateWatchButton();
    this.renderWatch();
    select("tech");
  }

  backBar(symbol) {
    return h("div", { class: "detail-head" },
      h("button", { class: "icon-btn back", type: "button", "aria-label": "返回列表", onClick: () => this.app.go("#/market") }, icon("back")),
      h("div", { class: "detail-name" }, h("h2", {}, symbol)));
  }

  renderQuote(q) {
    const dir = dirClass(q.change_pct);
    fill(this.quoteBox, h("div", { class: "detail-quote" },
      h("span", { class: `price ${dir}${this.tick("detail", q.symbol, q.price)}` }, fmtPrice(q.price)),
      h("span", { class: `chg ${dir}` }, `${fmtSigned(q.change)}  ${fmtPct(q.change_pct)}`),
      h("span", { class: "when" }, `${fmtQuoteTime(q.time, q.market)} ${currencyName(q.currency)}`)));
    const fact = (k, v) => (v === null || v === undefined || v === "--" ? null : h("div", {}, h("dt", {}, term(k)), h("dd", {}, v)));
    const p = (v) => (isNum(v) ? fmtPrice(v) : null);
    fill(this.factsBox, ...[
      fact("今开", p(q.open)), fact("最高", p(q.high)), fact("最低", p(q.low)), fact("昨收", p(q.prev_close)),
      fact("成交额", isNum(q.amount) ? fmtBig(q.amount) : null), fact("换手率", isNum(q.turnover_pct) ? `${q.turnover_pct}%` : null),
      fact("市盈率TTM", isNum(q.pe_ttm) ? q.pe_ttm.toFixed(2) : null), fact("市净率", isNum(q.pb) ? q.pb.toFixed(2) : null),
      fact("总市值", isNum(q.market_cap) ? fmtBig(q.market_cap) : null),
      fact("52周最高", p(q.high_52w)), fact("52周最低", p(q.low_52w)),
      fact("股息率", isNum(q.dividend_yield_pct) ? `${q.dividend_yield_pct}%` : null),
      fact("涨停", p(q.limit_up)), fact("跌停", p(q.limit_down)),
    ].filter(Boolean));
  }

  async refreshQuote() {
    if (!this.symbol || !this.quoteBox || !this.quoteBox.isConnected) return;
    try {
      const q = (await api.quotes([this.symbol])).quotes[0];
      if (q && !q.error && q.symbol === this.symbol) this.renderQuote(q);
    } catch (e) { /* 自动刷新失败不打扰用户，下一轮再试 */ }
  }

  async loadTech(symbol, box) {
    fill(box, loading("计算指标"));
    try {
      const d = await api.indicators(symbol);
      if (this.symbol !== symbol) return;
      // 指标名可以点开解释：MACD DIF → MACD，RSI6 → RSI，布林上轨 → 布林带
      const explain = (k) => term(k, /^MACD/.test(k) ? "MACD" : /^RSI/.test(k) ? "RSI" : /^KDJ/.test(k) ? "KDJ"
        : /^布林/.test(k) ? "布林带" : k === "量/5日均量" ? "量比" : /年化波动/.test(k) ? "年化波动" : k);
      const kv = (k, v) => (isNum(v) ? h("div", {}, h("dt", {}, explain(k)), h("dd", {}, String(v))) : null);
      const r = d.returns_pct || {};
      fill(box, 
        h("ul", { class: "states" }, ...d.states.map((s) => h("li", {}, s))),
        h("dl", { class: "kv" },
          ...Object.entries(d.ma || {}).map(([k, v]) => kv(k.toUpperCase(), v)),
          kv("MACD DIF", d.macd.dif), kv("MACD DEA", d.macd.dea), kv("MACD 柱", d.macd.hist),
          ...Object.entries(d.rsi || {}).map(([k, v]) => kv(k.toUpperCase(), v)),
          kv("KDJ K", d.kdj.k), kv("KDJ D", d.kdj.d), kv("KDJ J", d.kdj.j),
          d.boll ? kv("布林上轨", d.boll.upper) : null, d.boll ? kv("布林下轨", d.boll.lower) : null,
          kv("ATR14", d.atr14), kv("量/5日均量", d.volume_vs_5d_avg),
          ...[["5d", "5日涨跌%"], ["20d", "20日涨跌%"], ["60d", "60日涨跌%"], ["250d", "250日涨跌%"]].map(([k, label]) => kv(label, r[k])),
          kv("20日年化波动%", d.volatility_20d_annualized_pct)),
        h("p", { class: "hint", style: { marginTop: "10px" } }, `按 ${d.as_of} 的日线复权价计算，是对指标状态的客观描述，不是买卖建议。`));
    } catch (e) {
      fill(box, errorBox(e.message, () => this.loadTech(symbol, box)));
    }
  }

  async loadNews(symbol, box) {
    fill(box, loading("读取新闻"));
    try {
      const d = await api.stockNews(symbol, 25);
      if (this.symbol !== symbol) return;
      fill(box, d.items.length ? newsList(d.items) : h("div", { class: "empty" }, "暂时没有取到这只股票的新闻"));
    } catch (e) {
      fill(box, errorBox(e.message, () => this.loadNews(symbol, box)));
    }
  }

  async loadAnnouncements(symbol, box) {
    fill(box, loading("读取公告"));
    try {
      const d = await api.announcements(symbol);
      if (this.symbol !== symbol) return;
      fill(box, d.items.length
        ? newsList(d.items.map((a) => ({ title: a.title, url: a.url, time: a.time, source: a.category })))
        : h("div", { class: "empty" }, d.note || "近期没有公告"));
    } catch (e) {
      fill(box, errorBox(e.message, () => this.loadAnnouncements(symbol, box)));
    }
  }
}
