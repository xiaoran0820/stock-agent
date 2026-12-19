// 行情：今日要点、指数概览、自选股（行情 / 信号两种看法）、个股详情（K 线、技术指标、策略信号、新闻、公告）。
// #/market/{代码} 打开个股详情；#/market/{代码}/signals 打开时直接切到「策略信号」一栏（从选股、引导、对话卡片过来）。

import { api } from "../api.js";
import { klinePanel, newsList, quoteRow, symbolSearch, sweepCharts } from "../cards.js";
import { overviewAsOf, overviewCounts, overviewList, signalsView } from "../signals.js";
import { trackLine } from "../screening.js";
import { MARKET_NAME, collapse, currencyName, dirClass, edgeFade, emptyState, enter, errorBox, fadeIn, fmtBig, fmtPct, fmtPrice,
         fmtQuoteTime, fmtSigned, fill, footnotes, h, haptic, icon, isNum, loading, pageHead, readPref, scrollToSection, segmented, skeleton,
         slideMark, term, toast, writePref } from "../ui.js";

const SIGNAL_PREF = "sa-signal-strategy";      // 自选股信号视图选的策略（本机）
const NO_SIGNALS = new Set(["buy_hold", "grid", "custom"]);   // 不出信号的策略（后端 6.4 节：放进 skipped 的那三个）
const SIGNAL_FRESH = 5 * 60 * 1000;            // 个股信号、自选信号几分钟内不重复算（日 K 收盘后才变）
const TODAY_FRESH = 10 * 60 * 1000;            // 今日要点隔多久重新取一次
const PERIOD_NAME = { day: "日 K", week: "周 K", month: "月 K" };
const TAB_NAME = { tech: "技术指标", signals: "策略信号", news: "新闻", ann: "公告", table: "近期行情表" };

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
    this.watchMode = "quotes";      // 自选股怎么看："quotes" 行情 / "signals" 按一个策略的信号（每次打开都从行情开始：信号要逐只算）
    this.signalStrategies = null;   // 能出信号的策略 [{ name, title }]（/api/strategies 去掉不出信号的）
    this.overview = null;           // 自选股信号总览 { strategy, at, data }
    this.sigCache = new Map();      // 个股信号：代码 -> { at, data }
    this.todayAt = 0;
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
    this.watchSeg = app.has("signals") ? segmented([["quotes", "行情"], ["signals", "信号"]], this.watchMode,
      (v) => this.setWatchMode(v), "自选股怎么看") : null;
    this.watchTools = h("div", { class: "watch-tools", hidden: true });      // 信号视图：选策略、几只持有几只空仓
    this.detail = h("div", { class: "detail" });
    this.search = symbolSearch({ onPick: (r, input) => { input.value = ""; input.blur(); this.app.go(`#/market/${encodeURIComponent(r.symbol)}`); } });
    this.head = pageHead({ title: "行情", tools: [this.search.el] });
    this.guideBox = h("div", { class: "guide-slot", hidden: true });     // 「从这里开始」（guide.js）
    this.todayBox = h("div", { class: "today-slot", hidden: true });     // 今日要点：没有内容时整块不显示
    this.el = h("section", { class: "view view-market", dataset: { detail: "0" } },
      this.head.bar, this.head.intro, this.guideBox, this.todayBox,
      this.strip,
      h("div", { class: "market-cols" },
        h("div", { class: "panel watch", id: "watch-panel" },
          h("div", { class: "watch-head" }, h("h2", {}, "自选"), this.watchSeg ? this.watchSeg.el : null, this.editBtn),
          this.watchTools, this.watchList),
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
    if (!this.watchLoaded) return;                // 还没取到（或取的时候出错）：不能说"还没有自选股"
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
  async show(arg, fresh) {
    const seq = (this.showSeq = (this.showSeq || 0) + 1);
    const [symbol = null, tab = null] = arg ? arg.split("/") : [];
    const wide = this.app.stageWidth(this.el) >= 860;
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
      this.firstLoad = Promise.all([this.loadOverview(), this.loadWatch()]).finally(() => { this.firstLoad = null; });
    } else if (fresh) this.loadWatch(true);         // 从别的页回来：自选可能在选股页里加过
    // 第一次读指数和自选的时候又来了一次（比如这时点了一只股票）：都等它读完，只让最后一次往下走。
    // 不然先前那次会拿它自己的旧参数接着走，把刚打开的详情换成自选第一只、或者在窄屏上清空（查错记录 A9）
    if (this.firstLoad) {
      await this.firstLoad;
      if (seq !== this.showSeq) return;
    }
    if (!symbol) this.applySearch();
    const target = symbol || (wide && this.watch.length ? this.watch[0].symbol : null);
    if (target && target !== this.symbol) this.openDetail(target, tab);
    else if (target && tab && this.selectTab) this.selectTab(tab, true);
    if (!target) { this.symbol = null; this.quote = null; fill(this.detail); sweepCharts(); }
    this.renderWatch();
    this.app.contextChanged();
    this.schedule();
    this.loadToday();
    if (this.revealWatch && !symbol) {             // 从新功能页切到信号视图过来：自选列表滚到看得见的地方
      this.revealWatch = false;
      requestAnimationFrame(() => scrollToSection(this.watchList.closest(".watch")));
    }
  }

  hide() {
    clearTimeout(this.timer);
  }

  /** 助手输入框上方的小签和发消息时带上的那一段（registry.js 的约定）：看着一只股票时是它、K 线周期、现价和看的哪一栏；
   *  没打开股票时是自选列表。 */
  context() {
    const q = this.quote;
    const showing = this.symbol && q && q.symbol === this.symbol && (this.el.dataset.detail === "1" || this.app.stageWidth(this.el) >= 860);
    if (showing) {
      const label = `${q.name} ${q.symbol} · ${PERIOD_NAME[this.period] || "日 K"}`;
      const price = isNum(q.price) ? `；最新价 ${fmtPrice(q.price)}${isNum(q.change_pct) ? `，${fmtPct(q.change_pct)}` : ""}（${fmtQuoteTime(q.time, q.market)}）` : "";
      return { label, text: `${label}${price}；正在看「${TAB_NAME[this.detailTab] || "技术指标"}」` };
    }
    if (!this.watchLoaded || !this.watch.length) return null;
    const label = `行情 · 自选 ${this.watch.length} 只`;
    const items = this.watch.slice(0, 12).map((w) => {
      const c = w.quote && !w.quote.error && isNum(w.quote.change_pct) ? ` ${fmtPct(w.quote.change_pct)}` : "";
      return `${w.name} ${w.symbol}${c}`;
    });
    return { label, text: `${label}；${items.join("、")}${this.watch.length > 12 ? " 等" : ""}` };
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
        h("div", { class: "mkt" }, h("b", {}, h("i", { class: "live", "aria-hidden": "true", dataset: { open: String(Boolean(m.is_open)) } }), m.name),
          h("span", {}, m.phase)),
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
      this.watchLoaded = true;
      this.renderWatch();
      if (!this.symbol) this.app.contextChanged();
    } catch (e) {
      if (!quiet) fill(this.watchList, errorBox(e.message, () => this.loadWatch()));
    }
  }

  renderWatch() {
    if (this.watchMode === "signals") { this.renderStatus(); this.renderSignalWatch(); return; }
    // 自选还没取到：留着骨架或出错提示。以前这里会画成"还没有自选股"，取的时候出错（数据源超时）也是，像是自选被清空了
    if (!this.watchLoaded) return;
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
      this.watchLoaded = true;                                   // 返回的是整张自选表：一开始没取到的话，现在有了
      this.overview = null;                                      // 信号总览里的股票变了，下次重新算
      if (this.watchMode === "signals") this.loadWatchSignals();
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
  /** tab：一打开就切到哪一栏（"signals" 等），不给就是技术指标。 */
  async openDetail(symbol, tab) {
    this.symbol = symbol;
    this.selectTab = null;
    fill(this.detail, skeleton("detail"));
    sweepCharts();
    let q;
    try {
      q = (await api.quotes([symbol])).quotes[0];
    } catch (e) {
      if (this.symbol !== symbol) return;      // 读的时候已经换了别的股票：别拿这只的出错提示盖掉那只（A11）
      fill(this.detail, this.backBar(symbol), errorBox(e.message, () => this.openDetail(symbol)));
      return;
    }
    if (this.symbol !== symbol) return;
    if (!q || q.error) {
      fill(this.detail, this.backBar(symbol), errorBox((q && q.error) || "没有查到这只股票"));
      return;
    }
    this.symbol = q.symbol;                  // 归一成统一代码
    this.period = "day";
    this.quoteBox = h("div", {});
    this.factsBox = h("dl", { class: "facts" });
    this.watchBtn = h("button", { class: "btn btn-line btn-small star-btn", type: "button" });
    const panel = klinePanel(q.symbol, { onPeriod: (p) => { this.period = p; this.app.contextChanged(); } });
    const tabBody = h("div", {});
    const tabs = [["tech", "技术指标"]];
    if (this.app.has("signals") && q.kind !== "index") tabs.push(["signals", "策略信号"]);   // 指数不能直接交易，不出信号
    tabs.push(["news", "新闻"]);
    if (q.market === "CN" && q.kind === "stock") tabs.push(["ann", "公告"]);
    tabs.push(["table", "近期行情表"]);
    const buttons = tabs.map(([key, label]) => h("button", { type: "button", role: "tab", "aria-selected": "false",
      onClick: () => select(key) }, label));
    const tabList = h("div", { class: "tabs", role: "tablist" }, ...buttons);
    const placeMark = slideMark(tabList, (b) => b.getAttribute("aria-selected") === "true");   // 底线滑到选中的标签下
    // jump：从别处带着这一栏过来（#/market/{代码}/signals）：把这一栏滚到吸顶条下面，窄屏上不用自己往下找
    const select = (key, jump) => {
      if (!tabs.some(([k]) => k === key)) key = "tech";
      this.detailTab = key;              // 各栏读完时查：还是不是这一栏（A10）
      buttons.forEach((b, i) => b.setAttribute("aria-selected", String(tabs[i][0] === key)));
      placeMark();
      panel.table.hidden = key !== "table";
      tabBody.hidden = key === "table";
      if (key === "tech") this.loadTech(q.symbol, tabBody);
      if (key === "signals") this.loadSignals(q.symbol, tabBody);
      if (key === "news") this.loadNews(q.symbol, tabBody);
      if (key === "ann") this.loadAnnouncements(q.symbol, tabBody);
      if (jump) requestAnimationFrame(() => scrollToSection(tabList));
      this.app.contextChanged();
    };
    this.selectTab = select;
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
        this.app.has("pa") ? h("button", { class: "btn btn-line", type: "button",
          onClick: () => this.app.go(`#/pa/${encodeURIComponent(q.symbol)}`) }, icon("pa"), "价格行为分析") : null,
        this.app.has("review") ? h("button", { class: "btn btn-line", type: "button",
          onClick: () => this.app.go(`#/review/${encodeURIComponent(q.symbol)}`) }, icon("review"), "体检") : null,
        h("button", { class: "btn btn-line", type: "button",
          onClick: () => this.app.ask(`分析一下${q.name}（${q.symbol}）：最近的走势、技术面状态和值得注意的新闻`) }, icon("chat"), "问助手")),
      tabList, tabBody, panel.table);
    this.seen.delete(`detail:${q.symbol}`);       // 刚打开的这只不和很久以前看到的价格比
    this.renderQuote(q);
    this.updateWatchButton();
    this.renderWatch();
    select(tab || "tech", Boolean(tab));
  }

  backBar(symbol) {
    return h("div", { class: "detail-head" },
      h("button", { class: "icon-btn back", type: "button", "aria-label": "返回列表", onClick: () => this.app.go("#/market") }, icon("back")),
      h("div", { class: "detail-name" }, h("h2", {}, symbol)));
  }

  renderQuote(q) {
    this.quote = q;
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

  /** 下面那一栏读完的时候，还是不是要它的那只股票、那一栏：读的时候可能换了股票，也可能点了别的标签（A10）。 */
  stillOn(symbol, tab) {
    return this.symbol === symbol && this.detailTab === tab;
  }

  async loadTech(symbol, box) {
    fill(box, loading("计算指标"));
    try {
      const d = await api.indicators(symbol);
      if (!this.stillOn(symbol, "tech")) return;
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
      if (!this.stillOn(symbol, "tech")) return;
      fill(box, errorBox(e.message, () => this.loadTech(symbol, box)));
    }
  }

  /** 个股的策略信号：每个能出信号的内置策略一行（状态、从哪天开始、历史回测），点一行带着股票和策略去回测。 */
  async loadSignals(symbol, box) {
    const hit = this.sigCache.get(symbol);
    const show = (d) => {
      fill(box, signalsView(d, { onBacktest: (s) => this.app.backtestSymbol(d.symbol, d.name, s.name) }));
      this.app.guide.done("signals");
    };
    if (hit && Date.now() - hit.at < SIGNAL_FRESH) { show(hit.data); return; }
    fill(box, loading("按各个策略的规则计算（要取几年的日 K，几秒钟）"));
    try {
      const d = await api.signals(symbol);
      this.sigCache.set(symbol, { at: Date.now(), data: d });
      if (!this.stillOn(symbol, "signals") || !box.isConnected) return;
      show(d);
    } catch (e) {
      if (!this.stillOn(symbol, "signals")) return;
      fill(box, errorBox(e.message, () => this.loadSignals(symbol, box)));
    }
  }

  async loadNews(symbol, box) {
    fill(box, loading("读取新闻"));
    try {
      const d = await api.stockNews(symbol, 25);
      if (!this.stillOn(symbol, "news")) return;
      fill(box, d.items.length ? newsList(d.items) : h("div", { class: "empty" }, "暂时没有取到这只股票的新闻"));
    } catch (e) {
      if (!this.stillOn(symbol, "news")) return;
      fill(box, errorBox(e.message, () => this.loadNews(symbol, box)));
    }
  }

  async loadAnnouncements(symbol, box) {
    fill(box, loading("读取公告"));
    try {
      const d = await api.announcements(symbol);
      if (!this.stillOn(symbol, "ann")) return;
      fill(box, d.items.length
        ? newsList(d.items.map((a) => ({ title: a.title, url: a.url, time: a.time, source: a.category })))
        : h("div", { class: "empty" }, d.note || "近期没有公告"));
    } catch (e) {
      if (!this.stillOn(symbol, "ann")) return;
      fill(box, errorBox(e.message, () => this.loadAnnouncements(symbol, box)));
    }
  }

  // ------------------------------------------------------------ 自选：信号 ----
  /** 从新功能页过来：自选列表切到「信号」，下次显示时滚到自选列表（窄屏上它在今日要点下面）。 */
  showWatchSignals() {
    if (!this.watchSeg) return;
    if (this.watchMode !== "signals") this.setWatchMode("signals");
    this.revealWatch = true;
  }

  /** 自选股切换看法：行情（价格、涨跌）/ 信号（按一个策略，每只现在是什么状态）。 */
  setWatchMode(mode) {
    this.watchMode = mode;
    if (this.watchSeg) this.watchSeg.set(mode);
    this.editBtn.hidden = mode === "signals";               // 编辑（移出）只在行情视图里
    if (mode === "signals" && this.editing) { this.editing = false; this.editBtn.textContent = "编辑"; }
    this.watchTools.hidden = mode !== "signals";
    if (mode === "signals") this.loadWatchSignals();
    else { fill(this.watchTools); this.rowSymbols = null; this.renderWatch(); }
  }

  signalStrategy() {
    const saved = readPref(SIGNAL_PREF, "ma_cross");
    return this.signalStrategies && !this.signalStrategies.some((s) => s.name === saved) ? this.signalStrategies[0].name : saved;
  }

  async loadSignalStrategies() {
    if (this.signalStrategies) return;
    const { strategies } = await api.strategies();
    this.signalStrategies = strategies.filter((s) => !NO_SIGNALS.has(s.name)).map((s) => ({ name: s.name, title: s.title }));
  }

  /** 取自选股按所选策略的信号总览（逐只取日 K，有缓存）。force：不管几分钟内算没算过。 */
  async loadWatchSignals(force) {
    const strategy = this.signalStrategy();
    const o = this.overview;
    if (!force && o && o.strategy === strategy && Date.now() - o.at < SIGNAL_FRESH) { this.renderSignalWatch(); return; }
    this.overview = { strategy, at: 0, data: null, loading: true };
    this.renderSignalWatch();
    try {
      await this.loadSignalStrategies();
      const data = await api.signalsWatchlist(strategy);
      if (this.signalStrategy() !== strategy) return;
      this.overview = { strategy, at: Date.now(), data };
    } catch (e) {
      if (this.signalStrategy() !== strategy) return;
      this.overview = { strategy, at: 0, data: null, error: e.message };
    }
    if (this.watchMode === "signals") this.renderSignalWatch();
  }

  renderSignalWatch() {
    const o = this.overview || {};
    const strategy = this.signalStrategy();
    if (this.signalStrategies) {
      const select = h("select", { class: "select", "aria-label": "按哪个策略看", onChange: () => {
        writePref(SIGNAL_PREF, select.value);
        this.loadWatchSignals();
      } }, ...this.signalStrategies.map((s) => h("option", { value: s.name, selected: s.name === strategy }, s.title)));
      const was = this.watchTools.contains(document.activeElement);
      fill(this.watchTools, select, o.data ? h("p", { class: "hint" }, overviewCounts(o.data)) : null);
      if (was) select.focus();
    }
    if (!this.watchLoaded) return;                 // 自选还没取到（从别的页切到信号视图过来）：先留着骨架
    if (!this.watch.length) { fill(this.watchList, emptyState({ title: "还没有自选股", text: "加了自选股以后，这里按所选的策略列出每只现在的状态。" })); return; }
    if (o.error) { fill(this.watchList, errorBox(o.error, () => this.loadWatchSignals(true))); return; }
    if (!o.data) { fill(this.watchList, loading("按策略逐只计算")); return; }
    const d = o.data;
    const fn = footnotes([...(d.notes || []), d.disclaimer]);
    fill(this.watchList,
      overviewList(d, { current: this.symbol, onPick: (it) => this.app.go(`#/market/${encodeURIComponent(it.symbol)}/signals`) }),
      h("div", { class: "ov-notes" },
        h("p", {}, `${overviewAsOf(d)}，按「${d.strategy.description}」算出的仓位，不是买卖建议；策略是纪律，不是预测。`,
          fn.count ? h("span", { class: "fn-refs" }, ...Array.from({ length: fn.count }, (_, i) => fn.ref(i + 1))) : null),
        fn.list));
  }

  // ------------------------------------------------------------ 今日要点 ----
  /** 页面顶上最多 4 条，每条点了能过去：自选里最近一根日 K 信号变了的、自选里今天涨跌最大的、最近一次选股之后的涨跌、
   *  最新的重要快讯。一条都没有就整块不显示。每 10 分钟最多取一次（打开行情页时）。 */
  async loadToday() {
    if (Date.now() - this.todayAt < TODAY_FRESH) return;
    this.todayAt = Date.now();
    const stocks = this.watch.filter((w) => w.kind !== "index");
    const jobs = [
      this.app.has("signals") && stocks.length ? this.todaySignals() : null,
      this.app.has("screen") ? this.todayScreen() : null,
      this.todayNews(),
    ];
    const [signals, screen, news] = await Promise.all(jobs.map((j) => (j ? j.catch(() => null) : null)));
    const items = [signals, this.todayMover(), screen, news].filter(Boolean).slice(0, 4);
    this.renderToday(items);
  }

  async todaySignals() {
    await this.loadSignalStrategies();
    const strategy = this.signalStrategy();
    let o = this.overview;
    if (!(o && o.data && o.strategy === strategy && Date.now() - o.at < SIGNAL_FRESH)) {
      const data = await api.signalsWatchlist(strategy);
      o = this.overview = { strategy, at: Date.now(), data };
    }
    const changed = o.data.items.filter((it) => it.changed_on_last_bar);
    if (!changed.length) return null;
    const one = changed.length === 1 ? changed[0] : null;
    const title = o.data.strategy.title;
    return {
      kind: "信号",
      text: one ? `按「${title}」，${one.name}在最近一根日 K 上${one.last_change ? one.last_change.direction_text : `变成${one.state_text}`}`
        : `按「${title}」，${changed.slice(0, 3).map((it) => it.name).join("、")}${changed.length > 3 ? ` 等 ${changed.length} 只` : ""}在最近一根日 K 上变了`,
      go: one ? () => this.app.go(`#/market/${encodeURIComponent(one.symbol)}/signals`)
        : () => { this.setWatchMode("signals"); scrollToSection(this.watchList.closest(".watch")); },
    };
  }

  /** 自选里今天涨跌最大的一只（涨跌幅绝对值不到 2% 的不算"要点"）。 */
  todayMover() {
    const quoted = this.watch.filter((w) => w.kind !== "index" && w.quote && !w.quote.error && isNum(w.quote.change_pct));
    if (!quoted.length) return null;
    const top = quoted.reduce((a, b) => (Math.abs(b.quote.change_pct) > Math.abs(a.quote.change_pct) ? b : a));
    const c = top.quote.change_pct;
    if (Math.abs(c) < 2) return null;
    return { kind: "自选", text: [`${top.name} 今天 `, h("b", { class: `num ${dirClass(c)}` }, fmtPct(c)), "，自选里涨跌最大"],
      go: () => this.app.go(`#/market/${encodeURIComponent(top.symbol)}`) };
  }

  /** 最近一条能比的选股记录之后的涨跌。今天刚选的还不能比，往前再看两条
   *（还不能比的那几次只取现价，很快；能比的才会去核对除权除息）。 */
  async todayScreen() {
    const { items } = await api.screenRuns(3);
    let t = null;
    for (const it of items) {
      t = await api.screenTrack(it.id);
      if (t.comparable) break;
    }
    if (!t || !t.comparable) return null;
    return { kind: "选股", text: [`「${t.title}」`, ...[].concat(trackLine(t))],
      go: () => this.app.go(`#/screen/${encodeURIComponent(t.id)}`) };
  }

  /** 最新的一条重要快讯（一天以内的）。 */
  async todayNews() {
    const { items } = await api.marketNews(5, undefined, true);
    const first = (items || []).find((n) => n.time && Date.now() - new Date(n.time.replace(" ", "T") + "+08:00").getTime() < 86400e3);
    if (!first) return null;
    return { kind: "快讯", text: first.title, go: () => this.app.go("#/news") };
  }

  renderToday(items) {
    const box = this.todayBox;
    if (!items.length) { fill(box); box.hidden = true; return; }
    const first = box.hidden;
    box.hidden = false;
    fill(box, h("section", { class: "today", "aria-labelledby": "today-title" },
      h("h2", { id: "today-title" }, "今日要点"),
      h("ol", {}, ...items.map((it) => h("li", {}, h("button", { type: "button", onClick: it.go },
        h("span", { class: "today-kind" }, it.kind), h("span", { class: "today-text" }, it.text), icon("forward")))))));
    if (first) fadeIn(box);
  }
}
