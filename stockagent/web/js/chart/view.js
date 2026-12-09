// 图表工作台（#/chart）：照 Talyx 的图表模块（modules/chart 的说明）做的看盘工作台。
//
// 地址：#/chart（上次的布局）、#/chart/<代码>（当前这格换成这只股票）、#/chart/alert（打开警报，一次性的：
// 打开以后地址换回 #/chart，见 show()）。
// 宽屏工作区里几页同时在屏幕上（docs/terminal-ui-notes.md 1.3）：量宽度传 this.el、快捷键先问 app.isFocused、
// 高度用 --stage-h；看不见的标签调 hide()（停定时刷新），回来调 show(上次的参数, true)。
// 布局：上面一条工具栏（股票、周期、图表类型、指标、对比、警报、回放、布局、模板、更多），左边一列画线工具，
// 中间 1~8 格图，可选右边的盘口梯，底下是时间范围的快捷键和回放的控制条。内容区窄于 860 时格子竖着排、画线工具横着放。
// 多图联动（布局菜单里开关）：同步股票（换股票时几格一起换）、同步十字线（按日期对到各格的那一根）、同步时间范围。
// 布局、每格的设置存在后端（/api/chart/layout），画线、警报、模板、笔记、公式也都在后端（chart.db），换浏览器还在。
// 只是看盘和提醒的工具：没有任何下单的能力，图上也不能下单（Talyx 的图表也没有）。

import { symbolSearch } from "../cards.js";
import { debounce, edgeFade, fill, fmtPrice, footnotes, h, icon, openMenu, pageHead, toast } from "../ui.js";
import { chartApi, hasPython, isCrypto, saveBlob } from "./api.js";
import { alertLines, LINE_KINDS, PALETTE, colorOf } from "./drawings.js";
import { cicon, layoutIcon } from "./icons.js";
import * as P from "./panels.js";
import { BRICKS, ChartCell, defaultSpec, normalizeSpec } from "./pane.js";

const LAYOUTS = [[1, 1, 1], [2, 2, 1], [3, 3, 1], [4, 2, 2], [6, 3, 2], [8, 4, 2]];      // 格数、列、行
const TOOLS = ["cursor", "trendline", "ray", "extended", "hline", "hray", "vline", "channel", "rect", "fib", "text", "measure",
  "vprofile", "arrow"];
const NEW_PERIODS = ["day", "week", "60m", "month", "15m", "5m", "30m", "1m"];
const RANGES = { day: [["1M", "1 月"], ["3M", "3 月"], ["6M", "6 月"], ["YTD", "今年"], ["1Y", "1 年"], ["3Y", "3 年"], ["5Y", "5 年"], ["ALL", "全部"]],
                 minute: [["1D", "1 天"], ["3D", "3 天"], ["5D", "5 天"], ["10D", "10 天"], ["ALL", "全部"]] };
const MONTHS = { "1M": 1, "3M": 3, "6M": 6, "1Y": 12, "3Y": 36, "5Y": 60 };
const BARS_PER_YEAR = { day: 250, week: 52, month: 12 };
const MINUTES_PER_DAY = { "1m": 240, "5m": 48, "15m": 16, "30m": 8, "60m": 4 };
const LOG_POLL = 15000;
const DOM_POLL = 3000;
const SPEEDS = [1, 2, 4];

function beep() {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    const ctx = beep.ctx || (beep.ctx = new AC());
    if (ctx.state === "suspended") ctx.resume();
    const now = ctx.currentTime;
    for (const [f, t0] of [[880, 0], [1320, 0.16]]) {
      const o = ctx.createOscillator(), g = ctx.createGain();
      o.type = "sine";
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, now + t0);
      g.gain.exponentialRampToValueAtTime(0.16, now + t0 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, now + t0 + 0.14);
      o.connect(g).connect(ctx.destination);
      o.start(now + t0);
      o.stop(now + t0 + 0.16);
    }
  } catch (e) { /* 没有声音也不影响提醒 */ }
}

function typing(e) {
  const el = e.target;
  return el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
}

export default class ChartView {
  constructor(app) {
    this.app = app;
    this.meta = null;
    this.formulas = [];
    this.formulaMap = new Map();
    this.kinds = new Map();
    this.cells = [];
    this.active = null;
    this.layoutN = 1;
    this.link = { symbol: true, crosshair: true, range: false };
    this.toolId = "cursor";
    this.magnetOn = false;
    this.hideAll = false;
    this.drawColor = "c1";
    this.domOn = false;
    this.lastLogId = null;
    this.unseen = 0;
    this.alertCount = 0;
    this.replayPick = null;
    this.playing = false;
    this.speed = 1;
    // 布局改了 0.8 秒后存；还没存就关页面、换到别的页时马上存（不然刚改完就关窗口，这次改动就丢了）
    this.layoutDirty = false;
    const later = debounce(() => { if (this.layoutDirty) this.persist(); }, 800);
    this.saveLayout = () => { this.layoutDirty = true; later(); };
    window.addEventListener("pagehide", () => { if (this.layoutDirty) this.persist(true); });

    this.alertBtn = h("button", { class: "btn btn-small", type: "button", onClick: () => this.openAlerts() },
      cicon("bell"), h("span", {}, "警报"), h("span", { class: "ct-count", hidden: true }));
    this.head = pageHead({ title: "图表", status: "按写明的规则画图、算指标、设提醒", actions: [this.alertBtn] });

    this.search = symbolSearch({ placeholder: "股票名称、代码、拼音或 BTCUSDT", onPick: (r, input) => {
      input.value = "";
      input.blur();
      this.setSymbol(r.symbol, r.name);
    } });
    // 加密货币交易对（BTCUSDT）在股票搜索里搜不到：回车时直接换过去。挂在外层的捕获阶段，赶在搜索框自己处理回车以前
    this.search.el.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
      const v = this.search.input.value.trim().toUpperCase();
      if (!isCrypto(v)) return;
      e.preventDefault();
      e.stopPropagation();
      this.search.input.value = "";
      this.search.input.blur();
      this.setSymbol(v, `${v.slice(0, -4)}/USDT`);
    }, true);
    this.search.el.classList.add("ct-search");
    this.periodBtn = this.toolButton("range", "日 K", "周期", (e) => this.periodMenu(this.active, e.currentTarget));
    this.typeBtn = this.toolButton("candles", "蜡烛图", "图表类型", (e) => this.typeMenu(e.currentTarget));
    this.tools = h("div", { class: "ct-tools" },
      this.periodBtn, this.typeBtn,
      this.toolButton("indicator", "指标", "指标", () => P.indicatorSheet(this, this.active)),
      this.toolButton("compare", "对比", "叠加别的股票对比", () => P.compareSheet(this, this.active)),
      this.toolButton("replay", "回放", "从过去某一根开始一根一根往后看", () => this.startReplay()),
      this.layoutBtn = this.toolButton("layout", "布局", "几格图、联动", (e) => this.layoutMenu(e.currentTarget)),
      this.toolButton("template", "模板", "指标和图表类型存成模板", () => P.templatesSheet(this, this.active)),
      this.toolButton("book", "盘口", "右边显示盘口梯", () => this.toggleDom()),
      this.toolButton("scan", "扫一遍", "在自选股上按条件扫一遍", () => P.scanSheet(this)),
      this.toolButton("camera", "截图", "把这几格图存成 PNG", () => this.screenshot()),
      this.toolButton("download", "导出", "导出 K 线和指标", (e) => this.exportMenu(e.currentTarget)));
    this.toolsScroll = h("div", { class: "ct-tools-scroll" }, this.tools);
    edgeFade(this.toolsScroll);
    this.toolbar = h("div", { class: "ct-toolbar", role: "toolbar", "aria-label": "图表工具" }, this.search.el, this.toolsScroll);

    this.rail = h("div", { class: "ct-rail", role: "toolbar", "aria-label": "画线工具" });
    this.railFade = edgeFade(this.rail);              // 窄屏上画线工具横着排、能滑：哪头还有就淡出哪头（同工具栏）
    this.grid = h("div", { class: "ct-grid" });
    this.side = h("aside", { class: "ct-side", hidden: true, "aria-label": "盘口梯" });
    this.work = h("div", { class: "ct-work" }, this.rail, this.grid, this.side);
    this.rangeRow = h("div", { class: "ct-ranges", role: "group", "aria-label": "时间范围" });
    this.rangeFade = edgeFade(this.rangeRow);
    this.replayBar = h("div", { class: "ct-replay", hidden: true, role: "group", "aria-label": "回放" });
    this.foot = h("div", { class: "ct-foot" }, this.rangeRow, this.replayBar);
    this.frame = h("div", { class: "ct-frame" }, this.head.bar, this.toolbar, this.work, this.foot);
    this.notesEl = h("div", { class: "ct-notes" });
    this.el = h("section", { class: "view view-chart" }, this.frame, this.notesEl);

    document.addEventListener("keydown", (e) => this.onKey(e));
  }

  toolButton(iconName, label, title, onClick) {
    return h("button", { class: "ct-tool", type: "button", title, onClick }, cicon(iconName), h("span", {}, label));
  }

  // ------------------------------------------------------------ 路由 ----
  async show(arg) {
    if (!this.meta && !(await this.init())) return;
    this.visible = true;
    if (arg === "alert") {
      // 「打开警报」是一次性的动作：只在地址就是它的时候打开，打开后把地址换回 #/chart（replace，不多一条历史、
      // 后退不会又弹出来）。不然宽屏工作区把 alert 记成这个面板的参数，每次切回这个标签、重开软件都会再弹一次；
      // 后台面板带着旧的 alert 参数显示出来时（地址是别的面板的），不弹、也不动地址。
      if (location.hash.replace(/^#\/?/, "") === "chart/alert") {
        this.openAlerts(true);
        location.replace("#/chart");
      }
    } else if (arg && arg !== this.lastArg) {
      this.setSymbol(arg);
    }
    this.lastArg = arg;
    for (const c of this.cells) if (!c.data && !c.el.dataset.loading) c.load();
    this.startTimers();
  }

  hide() {
    this.visible = false;
    this.stopTimers();
    this.pause();
    if (this.layoutDirty) this.persist();
  }

  async init() {
    fill(this.grid, h("div", { class: "ct-boot" }, "正在准备图表…"));
    let layout = null;
    try {
      const [meta, formulas, saved] = await Promise.all([chartApi.meta(), chartApi.formulas(), chartApi.layout().catch(() => null)]);
      this.meta = meta;
      this.setFormulas(formulas.items || []);
      layout = saved && saved.layout;
    } catch (e) {
      fill(this.grid, h("div", { class: "ct-boot" }, h("p", {}, `图表没准备好：${e.message}`),
        h("button", { class: "btn btn-small", type: "button", onClick: () => this.show() }, "重试")));
      return false;
    }
    for (const k of this.meta.drawings.kinds) this.kinds.set(k.id, k);
    this.periodNames = new Map(this.meta.periods.map((p) => [p.id, p.name]));
    this.typeNames = new Map(this.meta.chart_types.map((t) => [t.id, t.name]));
    this.paintRail();
    const specs = layout && Array.isArray(layout.cells) && layout.cells.length ? layout.cells : [this.firstSpec()];
    this.layoutN = LAYOUTS.some((l) => l[0] === layout?.n) ? layout.n : Math.min(8, specs.length) || 1;
    if (layout && layout.link) this.link = { ...this.link, ...layout.link };
    this.cells = specs.slice(0, this.layoutN).map((s, i) => new ChartCell(this, i, normalizeSpec(s)));
    while (this.cells.length < this.layoutN) this.cells.push(new ChartCell(this, this.cells.length, this.newSpec(this.cells.length)));
    this.active = this.cells[Math.min(this.cells.length - 1, Math.max(0, layout?.active || 0))];
    this.paintGrid();
    this.paintNotes();
    this.pollAlerts();
    this.logTimer = setInterval(() => this.pollAlerts(), LOG_POLL);
    this.refreshAlertCount();
    return true;
  }

  /** 第一次打开、没有存过布局：从行情页正在看的那只开始，没有就贵州茅台。 */
  firstSpec() {
    const m = this.app.view("market");
    return defaultSpec(m && m.symbol ? m.symbol : "600519.SH");
  }

  newSpec(i) {
    const base = this.active ? this.active.spec : this.cells[0]?.spec || defaultSpec();
    const used = new Set(this.cells.map((c) => c.spec.period));
    const periods = NEW_PERIODS.filter((p) => this.meta.minutes_ready || !p.endsWith("m"));
    const period = periods.find((p) => !used.has(p)) || periods[i % periods.length];
    return normalizeSpec({ ...JSON.parse(JSON.stringify(base)), period, compare: [], chart_type: BRICKS.has(base.chart_type) ? "candles" : base.chart_type });
  }

  setFormulas(items) {
    this.formulas = items;
    this.formulaMap = new Map(items.map((f) => [f.id, f]));
  }

  // ------------------------------------------------------------ 布局 ----
  paintGrid() {
    const [n, cols, rows] = LAYOUTS.find((l) => l[0] === this.layoutN) || LAYOUTS[0];
    this.grid.style.setProperty("--cols", cols);
    this.grid.style.setProperty("--rows", rows);
    this.grid.dataset.n = n;
    fill(this.grid, ...this.cells.map((c) => c.el));
    this.markActive();
    this.paintToolbar();
  }

  setLayout(n) {
    if (n === this.layoutN) return;
    if (n < this.cells.length) {
      const keep = this.cells.slice(0, n);
      if (!keep.includes(this.active)) keep[n - 1] = this.active;
      for (const c of this.cells) if (!keep.includes(c)) c.dispose();
      this.cells = keep;
    } else {
      while (this.cells.length < n) this.cells.push(new ChartCell(this, this.cells.length, this.newSpec(this.cells.length)));
    }
    this.cells.forEach((c, i) => { c.index = i; });
    this.layoutN = n;
    this.paintGrid();
    for (const c of this.cells) if (!c.data) c.load();
    this.saveLayout();
  }

  layoutMenu(anchor) {
    const items = LAYOUTS.map(([n]) => ({ label: `${n} 格`, current: n === this.layoutN, onClick: () => this.setLayout(n) }));
    const toggle = (key, label) => ({ label, icon: this.link[key] ? "check" : "blank",
      onClick: () => { this.link[key] = !this.link[key]; this.saveLayout(); if (key === "symbol" && this.link.symbol) this.setSymbol(this.active.spec.symbol); } });
    openMenu(anchor, [...items, toggle("symbol", "同步股票"), toggle("crosshair", "同步十字线"), toggle("range", "同步时间范围")], "布局");
  }

  activate(cell) {
    if (this.active === cell) return;
    this.active = cell;
    this.markActive();
    this.paintToolbar();
    this.paintReplay();
    if (this.domOn) this.loadDom();
    this.app.contextChanged();
    this.saveLayout();
  }

  markActive() {
    for (const c of this.cells) c.el.toggleAttribute("data-active", c === this.active && this.cells.length > 1);
  }

  persist(closing = false) {
    this.layoutDirty = false;
    const state = { v: 1, n: this.layoutN, link: this.link, active: this.cells.indexOf(this.active),
                    cells: this.cells.map((c) => ({ ...c.spec })) };
    if (closing) { chartApi.saveLayoutNow(state); return; }
    chartApi.saveLayout(state).catch(() => { /* 存不上下次打开就是默认的，不打扰 */ });
  }

  // ------------------------------------------------------------ 工具栏 ----
  paintToolbar() {
    const c = this.active;
    if (!c) return;
    const s = c.spec;
    fill(this.periodBtn.querySelector("span"), this.periodName(s.period));
    fill(this.typeBtn.querySelector("span"), this.typeName(s.chart_type));
    this.layoutBtn.querySelector("svg").replaceWith(layoutIcon(...(LAYOUTS.find((l) => l[0] === this.layoutN) || LAYOUTS[0]).slice(1)));
    this.paintRanges();
    this.paintStatus();
  }

  paintStatus() {
    const c = this.active;
    if (!c || !c.data) { this.head.setStatus("按写明的规则画图、算指标、设提醒"); return; }
    const d = c.data;
    const last = d.bars.d[d.bars.d.length - 1];
    const parts = [`${d.name || d.symbol} ${d.symbol}`, this.periodName(d.period), this.typeName(d.chart_type)];
    if (last) parts.push(`${c.replay ? "回放到" : "截至"} ${last}`);
    if (this.cells.length > 1) parts.push(`${this.cells.length} 格`);
    // 每一段自己不折行（窄屏上日期会被折成"2026-12-"和"08"两行），要折就在点号那里折
    this.head.setStatus(...parts.flatMap((p, i) => [i ? " · " : "", h("span", { class: "ct-nowrap" }, p)]));
  }

  periodName(p) { return this.periodNames?.get(p) || p; }
  typeName(t) { return this.typeNames?.get(t) || t; }

  indicatorName(res) {
    const spec = this.active && this.cells.flatMap((c) => c.spec.indicators).find((x) => x.uid === res.uid);
    if (!spec) return "";
    if (spec.id) return (this.meta.indicators.find((x) => x.id === spec.id) || {}).name || spec.id;
    if (spec.formula_id) return (this.formulaMap.get(spec.formula_id) || {}).name || "自己写的";
    return spec.name || "Python 指标";
  }

  periodMenu(cell, anchor) {
    if (!cell) return;
    this.activate(cell);
    const items = this.meta.periods.map((p) => {
      const off = p.minute && !this.meta.minutes_ready;
      return { label: off ? `${p.name}（分钟 K 线还没接进来）` : p.name, current: p.id === cell.spec.period,
        onClick: () => { if (off) { toast("分钟 K 线还没接进数据层（行情模块在做），现在只有日线、周线、月线"); return; } this.setPeriod(cell, p.id); } };
    });
    openMenu(anchor, items, "周期");
  }

  setPeriod(cell, period) {
    if (cell.spec.period === period) return;
    cell.spec.period = period;
    cell.spec.count = null;
    cell.replay = null;
    if (period !== "day" && !period.endsWith("m") && cell.spec.chart_type === "footprint") {
      toast("足迹图只有日线和分钟线，这一格换回蜡烛图");
      cell.spec.chart_type = "candles";
    }
    cell.load({ keep: false });
    this.paintToolbar();
    this.saveLayout();
  }

  typeMenu(anchor) {
    const cell = this.active;
    if (!cell) return;
    const items = this.meta.chart_types.map((t) => ({ label: `${t.name}${t.group !== "按时间" ? `（${t.group}）` : ""}`,
      current: t.id === cell.spec.chart_type, onClick: () => this.setType(cell, t.id) }));
    openMenu(anchor, items, "图表类型");
  }

  setType(cell, type) {
    if (cell.spec.chart_type === type) return;
    if (type === "footprint" && !["day", ...["1m", "5m", "15m", "30m", "60m"]].includes(cell.spec.period)) {
      toast("足迹图只有日线和分钟线（周线、月线一根里的成交太多）：先换到日线或分钟线");
      return;
    }
    cell.spec.chart_type = type;
    cell.fpStep = null;
    cell.load({ keep: false });
    this.paintToolbar();
    this.saveLayout();
    if (type === "footprint") P.footprintHint(this, cell);
  }

  /** 换股票：同步股票打开时几格一起换。 */
  setSymbol(symbol, name = "") {
    if (!this.cells.length) return;
    const targets = this.link.symbol ? this.cells : [this.active];
    for (const c of targets) {
      if (c.spec.symbol === symbol) continue;
      c.spec.symbol = symbol;
      c.spec.name = name;
      c.spec.compare = c.spec.compare.filter((x) => x !== symbol);
      c.replay = null;
      c.fpStep = null;
      c.load({ keep: false });
    }
    this.saveLayout();
    this.app.contextChanged();
    if (this.domOn) this.loadDom();
  }

  pickSymbol(cell) {
    this.activate(cell);
    this.search.input.focus();
  }

  exportMenu(anchor) {
    const cell = this.active;
    if (!cell) return;
    openMenu(anchor, [
      { label: "导出 CSV（K 线 + 指标）", icon: "copy", onClick: () => this.exportData("csv") },
      { label: "导出 JSON", icon: "copy", onClick: () => this.exportData("json") },
      { label: "导出 Parquet（要 pyarrow）", icon: "copy", onClick: () => this.exportData("parquet") },
    ], "导出");
  }

  async exportData(fmt) {
    const cell = this.active;
    if (!cell || !cell.spec.symbol) return;
    const body = await cell.withRecorded({ ...cell.requestBody() });
    delete body.visible;
    try {
      const { blob, filename } = await chartApi.exportFile(body, fmt, hasPython(cell.spec.indicators, this.formulaMap));
      saveBlob(blob, filename);
      toast(`已导出 ${filename}（只含已经定下来的 K 线）`);
    } catch (e) {
      if (e.data && e.data.code === "pyarrow") P.parquetHelp(this, e.message, e.data.link);
      else toast(`导出没成功：${e.message}`);
    }
  }

  // ------------------------------------------------------------ 每格的菜单 ----
  cellMenu(cell, anchor) {
    this.activate(cell);
    const s = cell.spec;
    const has = (k) => s.markers.includes(k);
    const flip = (k) => () => {
      s.markers = has(k) ? s.markers.filter((x) => x !== k) : [...s.markers, k];
      cell.markerKey = null;
      cell.loadMarkers(cell.seq);
      this.saveLayout();
    };
    const items = [
      { label: "标记：除权除息", icon: has("dividend") ? "check" : "blank", onClick: flip("dividend") },
      { label: "标记：笔记", icon: has("note") ? "check" : "blank", onClick: flip("note") },
      { label: "标记：财报日", icon: has("earnings") ? "check" : "blank", onClick: flip("earnings") },
      { label: "标记：解禁日", icon: has("lockup") ? "check" : "blank", onClick: flip("lockup") },
      { label: s.signal ? `策略信号：${this.strategyName(s.signal)}` : "策略信号…", icon: s.signal ? "check" : "blank",
        onClick: () => P.signalSheet(this, cell) },
    ];
    if (this.app.has("pa")) {
      items.push({ label: "价格行为的计划线", icon: s.pa ? "check" : "blank",
        onClick: () => { s.pa = !s.pa; cell.loadPa(cell.seq); this.saveLayout(); } });
    }
    if (cell.bricks) items.push({ label: `${this.typeName(s.chart_type)}的格子…`, icon: "blank", onClick: () => P.brickSheet(this, cell) });
    items.push(
      { label: "订单流：足迹图、热力图…", icon: "blank", onClick: () => P.orderflowSheet(this, cell) },
      { label: s.adjust === "none" ? "改成前复权" : "改成不复权", icon: "blank",
        onClick: () => { s.adjust = s.adjust === "none" ? "qfq" : "none"; cell.load(); this.saveLayout(); } },
      { label: "给十字线那根记一笔（双击 K 线也行）", icon: "blank", onClick: () => this.noteAt(cell, cell.hoverIndex ?? (cell.bars ? cell.bars.t.length - 1 : 0)) },
      { label: "这只股票的笔记…", icon: "blank", onClick: () => P.notesSheet(this, cell) },
      { label: "给这只股票设警报…", icon: "blank", onClick: () => P.alertEditor(this, null, { symbol: s.symbol, period: s.period }) },
    );
    openMenu(anchor, items, "这格图");
  }

  strategyName(id) {
    return (this.meta.markers.strategies.find((x) => x.id === id) || {}).name || id;
  }

  // ------------------------------------------------------------ 指标 ----
  editIndicator(cell, uid) { this.activate(cell); P.indicatorSheet(this, cell, uid); }

  removeIndicator(cell, uid) {
    cell.spec.indicators = cell.spec.indicators.filter((x) => x.uid !== uid);
    cell.load();
    this.saveLayout();
  }

  removeCompare(cell, symbol) {
    cell.spec.compare = cell.spec.compare.filter((x) => x !== symbol);
    cell.load({ keep: false });
    this.saveLayout();
  }

  // ------------------------------------------------------------ 画线 ----
  paintRail() {
    const btn = (id, label, onClick, pressed) => h("button", { class: "ct-rail-btn", type: "button", title: label, "aria-label": label,
      "aria-pressed": pressed === undefined ? null : String(pressed), dataset: { tool: id }, onClick }, cicon(id === "cursor" ? "cursor" : id));
    const tools = TOOLS.map((id) => btn(id, id === "cursor" ? "箭头（选中、拖动）" : this.kinds.get(id)?.name || id,
      () => this.setTool(id), this.toolId === id));
    this.magnetBtn = btn("magnet", "吸附到开高低收", () => { this.magnetOn = !this.magnetOn; this.magnetBtn.setAttribute("aria-pressed", String(this.magnetOn)); }, this.magnetOn);
    this.hideBtn = h("button", { class: "ct-rail-btn", type: "button", title: "隐藏 / 显示画的线", "aria-label": "隐藏画的线",
      "aria-pressed": String(this.hideAll), onClick: () => this.toggleHide() }, cicon(this.hideAll ? "eyeOff" : "eye"));
    this.undoBtn = h("button", { class: "ct-rail-btn", type: "button", title: "撤销（⌘/Ctrl + Z）", "aria-label": "撤销",
      onClick: () => this.active?.drawings.step("undo") }, cicon("undo"));
    this.redoBtn = h("button", { class: "ct-rail-btn", type: "button", title: "重做（⌘/Ctrl + Shift + Z）", "aria-label": "重做",
      onClick: () => this.active?.drawings.step("redo") }, cicon("redo"));
    let armed = 0;
    this.clearBtn = h("button", { class: "ct-rail-btn", type: "button", title: "清掉这格图上的线", "aria-label": "清掉画的线",
      onClick: () => {
        const d = this.active?.drawings;
        if (!d || !d.items.length) { toast("这格图上还没有画线"); return; }
        if (Date.now() - armed > 3000) { armed = Date.now(); toast(`再点一下清掉这格图上的 ${d.items.length} 条线（能撤销）`); return; }
        armed = 0;
        d.clear();
      } }, icon("trash"));
    fill(this.rail, ...tools, h("span", { class: "ct-rail-sep", "aria-hidden": "true" }), this.magnetBtn, this.hideBtn,
      this.undoBtn, this.redoBtn, this.clearBtn);
    this.railFade();
    this.paintUndo();
  }

  setTool(id) {
    if (this.toolId !== id && this.active) this.active.drawings.cancelDraft();
    this.toolId = id;
    for (const b of this.rail.querySelectorAll("[data-tool]")) {
      if (TOOLS.includes(b.dataset.tool)) b.setAttribute("aria-pressed", String(b.dataset.tool === id));
    }
    for (const c of this.cells) c.box.style.cursor = id === "cursor" ? "" : "crosshair";
  }

  toolDone() { this.setTool("cursor"); }
  tool() { return this.toolId; }
  magnet() { return this.magnetOn; }
  hidden() { return this.hideAll; }
  color() { return this.drawColor; }

  toggleHide() {
    this.hideAll = !this.hideAll;
    fill(this.hideBtn, cicon(this.hideAll ? "eyeOff" : "eye"));
    this.hideBtn.setAttribute("aria-pressed", String(this.hideAll));
    for (const c of this.cells) c.drawings.layer.redraw();
  }

  changed(cell) {
    if (cell === this.active) this.paintUndo();
    this.selectionChanged(cell, cell.drawings.selectedItem());
  }

  paintUndo() {
    const st = this.active?.drawings.state || { undo: 0, redo: 0 };
    this.undoBtn?.toggleAttribute("disabled", !st.undo);
    this.redoBtn?.toggleAttribute("disabled", !st.redo);
  }

  /** 选中一条线：格子上面一条小工具（颜色、粗细、虚线、延长、锁定、设警报、删除）。 */
  selectionChanged(cell, item) {
    const bar = cell.selBar;
    if (!item) { bar.hidden = true; fill(bar); return; }
    const kind = this.kinds.get(item.kind);
    const st = item.style || {};
    const upd = (patch) => {
      const next = { ...item, style: { ...st, ...patch } };
      if (patch.color) this.drawColor = patch.color;
      cell.drawings.update(next);
    };
    const flag = (key, label) => h("button", { class: "ct-sel-btn", type: "button", "aria-pressed": String(Boolean(st[key])),
      onClick: () => upd({ [key]: !st[key] }) }, label);
    const parts = [h("span", { class: "ct-sel-name" }, kind ? kind.name : item.kind)];
    parts.push(h("span", { class: "ct-swatches", role: "group", "aria-label": "颜色" },
      ...PALETTE.map((c) => h("button", { class: "ct-swatch", type: "button", "aria-label": `颜色 ${c}`,
        "aria-pressed": String((st.color || "c1") === c), style: { background: colorOf(c, cell.t || {}) }, onClick: () => upd({ color: c }) }))));
    if (!["text", "vprofile"].includes(item.kind)) {
      parts.push(h("button", { class: "ct-sel-btn", type: "button", title: "线宽", onClick: () => upd({ width: ((st.width || 1) % 3) + 1 }) },
        `粗细 ${st.width || 1}`), flag("dash", "虚线"));
    }
    if (["trendline", "channel"].includes(item.kind)) parts.push(flag("extend_left", "往左延"), flag("extend_right", "往右延"));
    if (item.kind === "rect") parts.push(flag("extend_right", "往右延"));
    if (item.kind === "text") {
      parts.push(h("button", { class: "ct-sel-btn", type: "button", onClick: async () => {
        const text = await P.askText("改文字", item.text || "");
        if (text) cell.drawings.update({ ...item, text });
      } }, "改文字"));
    }
    parts.push(flag("locked", st.locked ? "已锁定" : "锁定"));
    if (LINE_KINDS.has(item.kind)) {
      parts.push(h("button", { class: "ct-sel-btn", type: "button", title: "价格碰到这条线时提醒",
        onClick: () => P.alertEditor(this, null, { symbol: cell.spec.symbol, period: cell.spec.period, drawing: item,
          lines: alertLines(item) }) }, cicon("bell"), "设警报"));
    }
    parts.push(h("button", { class: "ct-sel-btn is-danger", type: "button", onClick: () => cell.drawings.remove(item.id) }, icon("trash"), "删除"));
    fill(bar, ...parts);
    bar.hidden = false;
  }

  askText(title, init) { return P.askText(title, init); }

  // ------------------------------------------------------------ 联动 ----
  crosshair(cell, key) {
    if (!this.link.crosshair || this.cells.length < 2) return;
    for (const c of this.cells) if (c !== cell) c.syncCrosshair(key);
  }

  rangeChanged(cell, r) {
    if (!this.link.range || this.cells.length < 2 || !cell.bars) return;
    const d = cell.bars.d, n = d.length;
    const a = d[Math.max(0, Math.min(n - 1, Math.ceil(r.from)))];
    const b = d[Math.max(0, Math.min(n - 1, Math.floor(r.to)))];
    const pad = Math.max(0, r.to - (n - 1));
    cancelAnimationFrame(this.rangeRaf);
    this.rangeRaf = requestAnimationFrame(() => { for (const c of this.cells) if (c !== cell) c.syncRange(a, b, pad); });
  }

  cellLoaded(cell) {
    if (cell === this.active) { this.paintToolbar(); this.paintReplay(); this.app.contextChanged(); }
    this.paintNotes();
  }

  say(text) { toast(text); }

  // ------------------------------------------------------------ 笔记 ----
  async noteAt(cell, i) {
    if (!cell.bars || i < 0 || i >= cell.bars.d.length || cell.bricks) return;
    const key = cell.bars.d[i];
    const text = await P.askText(`给 ${key} 这根记一笔`, "", { multiline: true });
    if (!text) return;
    try {
      await chartApi.saveNote(cell.spec.symbol, key, text);
      if (!cell.spec.markers.includes("note")) cell.spec.markers.push("note");
      cell.markerKey = null;
      cell.loadMarkers(cell.seq);
      toast("记下了，图上这根标了「记」");
    } catch (e) {
      toast(`没记上：${e.message}`);
    }
  }

  // ------------------------------------------------------------ 时间范围 ----
  paintRanges() {
    const c = this.active;
    const minute = c && c.minute;
    const list = minute ? RANGES.minute : RANGES.day;
    fill(this.rangeRow, ...list.map(([code, label]) => h("button", { class: "ct-range", type: "button", onClick: () => this.setRange(code) }, label)),
      h("button", { class: "ct-range", type: "button", title: "回到最新的一根", onClick: () => {
        const cc = this.active;
        if (cc?.chart) cc.chart.timeScale().scrollToRealTime();
      } }, "最新"));
    this.rangeRow.hidden = Boolean(c && c.bricks);
    this.rangeFade();
  }

  async setRange(code) {
    const cell = this.active;
    if (!cell || !cell.bars || cell.bricks) return;
    const period = cell.spec.period;
    const pinfo = this.meta.periods.find((p) => p.id === period) || { max_count: 4000 };
    const d = cell.bars.d;
    const last = d[d.length - 1].slice(0, 10);
    let from = null, need = pinfo.max_count;
    if (code.endsWith("D")) {
      const days = Number(code.slice(0, -1));
      need = Math.min(pinfo.max_count, days * (MINUTES_PER_DAY[period] || 48) + 10);
      const keys = [...new Set(d.map((k) => k.slice(0, 10)))];
      from = keys[Math.max(0, keys.length - days)];
    } else if (code === "YTD") {
      from = `${last.slice(0, 4)}-01-01`;
      need = Math.min(pinfo.max_count, Math.ceil((BARS_PER_YEAR[period] || 250) * 1.1) + 10);
    } else if (MONTHS[code]) {
      const dt = new Date(`${last}T00:00:00Z`);
      dt.setUTCMonth(dt.getUTCMonth() - MONTHS[code]);
      from = dt.toISOString().slice(0, 10);
      need = Math.min(pinfo.max_count, Math.ceil(((BARS_PER_YEAR[period] || 250) * MONTHS[code]) / 12) + 10);
    }
    const short = from ? d[0].slice(0, 10) > from : d.length < pinfo.max_count;
    if (short && d.length < need) {
      cell.spec.count = need;
      await cell.load();
      this.saveLayout();
    }
    const n = cell.bars.d.length;
    const i = from ? Math.max(0, cell.indexOf(from)) : 0;
    cell.chart.timeScale().setVisibleLogicalRange({ from: i - 0.5, to: n - 0.5 });
  }

  // ------------------------------------------------------------ 回放 ----
  startReplay() {
    const cell = this.active;
    if (!cell || !cell.bars) return;
    if (cell.replay) { this.paintReplay(); return; }
    this.replayPick = cell;
    this.setTool("cursor");
    cell.box.style.cursor = "crosshair";
    toast("在图上点一下要从哪一根开始回放（Esc 取消）");
    this.paintReplay();
  }

  chartClicked(cell, i) {
    if (this.replayPick !== cell || !cell.bars) return;
    this.replayPick = null;
    cell.box.style.cursor = "";
    const n = cell.bars.d.length;
    const k = Math.max(1, Math.min(n - 2, i));
    cell.replay = { until: cell.bars.d[k] };
    cell.load();
    this.paintReplay();
  }

  async stepReplay(dir) {
    const cell = this.active;
    if (!cell || !cell.replay || !cell.data || this.stepping) return false;
    let next;
    if (dir > 0) next = cell.data.replay?.next;
    else next = cell.bars.d.length > 2 ? cell.bars.d[cell.bars.d.length - 2] : null;
    if (!next) {
      if (dir > 0) toast("已经放到最新的一根了");
      this.pause();
      return false;
    }
    this.stepping = true;
    cell.replay = { until: next };
    try { await cell.load(); } finally { this.stepping = false; }
    this.paintReplay();
    return true;
  }

  play() {
    if (this.playing) return;
    this.playing = true;
    this.paintReplay();
    const tick = async () => {
      if (!this.playing) return;
      const ok = await this.stepReplay(1);
      if (ok && this.playing) this.playTimer = setTimeout(tick, 1000 / this.speed);
    };
    this.playTimer = setTimeout(tick, 200);
  }

  pause() {
    this.playing = false;
    clearTimeout(this.playTimer);
    this.paintReplay();
  }

  endReplay() {
    const cell = this.active;
    this.pause();
    this.replayPick = null;
    if (cell && cell.replay) { cell.replay = null; cell.load(); }
    this.paintReplay();
  }

  paintReplay() {
    const cell = this.active;
    const on = Boolean(cell && (cell.replay || this.replayPick === cell));
    this.replayBar.hidden = !on;
    this.rangeRow.hidden = on || Boolean(cell && cell.bricks);
    if (!on) { fill(this.replayBar); return; }
    if (!cell.replay) {
      fill(this.replayBar, h("span", { class: "ct-replay-text" }, "在图上点一下要从哪一根开始回放"),
        h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => this.endReplay() }, "取消"));
      return;
    }
    const left = cell.data?.replay?.left;
    fill(this.replayBar,
      h("span", { class: "ct-replay-text" }, `回放 · 截至 ${cell.replay.until}`,
        Number.isFinite(left) ? h("span", { class: "ct-replay-sub" }, `（往后还有 ${left} 根）`) : null),
      h("button", { class: "icon-btn", type: "button", "aria-label": "后退一根", title: "后退一根（←）", onClick: () => this.stepReplay(-1) }, cicon("stepBack")),
      h("button", { class: "icon-btn", type: "button", "aria-label": this.playing ? "暂停" : "播放", title: "播放 / 暂停（空格）",
        onClick: () => (this.playing ? this.pause() : this.play()) }, cicon(this.playing ? "pause" : "play")),
      h("button", { class: "icon-btn", type: "button", "aria-label": "前进一根", title: "前进一根（→）", onClick: () => this.stepReplay(1) }, cicon("stepFwd")),
      h("button", { class: "ct-chip", type: "button", title: "播放速度", onClick: () => {
        this.speed = SPEEDS[(SPEEDS.indexOf(this.speed) + 1) % SPEEDS.length];
        this.paintReplay();
      } }, `${this.speed}×`),
      h("button", { class: "btn btn-small", type: "button", onClick: () => this.endReplay() }, "结束回放"));
  }

  // ------------------------------------------------------------ 盘口梯 ----
  toggleDom() {
    this.domOn = !this.domOn;
    this.side.hidden = !this.domOn;
    this.work.toggleAttribute("data-side", this.domOn);
    if (this.domOn) this.loadDom();
    else clearTimeout(this.domTimer);
  }

  async loadDom() {
    clearTimeout(this.domTimer);
    const cell = this.active;
    if (!this.domOn || !cell) return;
    const symbol = cell.spec.symbol;
    try {
      const res = await chartApi.dom(symbol);
      if (cell !== this.active || symbol !== cell.spec.symbol) return;
      P.paintDom(this.side, res, cell);
    } catch (e) {
      fill(this.side, h("div", { class: "ct-side-head" }, h("b", {}, "盘口")), h("p", { class: "ct-side-note" }, `盘口没取到：${e.message}`));
    }
    if (this.visible && this.domOn && !document.hidden) this.domTimer = setTimeout(() => this.loadDom(), DOM_POLL);
  }

  // ------------------------------------------------------------ 警报 ----
  openAlerts(fromRoute = false) {
    this.unseen = 0;
    this.paintBell();
    P.alertsSheet(this, fromRoute ? null : undefined);
  }

  async refreshAlertCount() {
    try {
      const res = await chartApi.alerts();
      this.alertCount = res.alerts.filter((a) => a.status === "active").length;
    } catch (e) { /* 数字不对不影响别的 */ }
    this.paintBell();
  }

  paintBell() {
    const badge = this.alertBtn.querySelector(".ct-count");
    const n = this.unseen || this.alertCount;
    badge.hidden = !n;
    badge.textContent = this.unseen ? `${this.unseen} 条新提醒` : String(this.alertCount);
    badge.classList.toggle("is-new", Boolean(this.unseen));
    this.alertBtn.title = this.unseen ? "有新触发的警报，点开看" : `生效中的警报 ${this.alertCount} 条`;
  }

  async pollAlerts() {
    try {
      if (this.lastLogId === null) {
        const res = await chartApi.alertLog(0, 1);
        this.lastLogId = res.last_id || 0;
        return;
      }
      const res = await chartApi.alertLog(this.lastLogId, 50);
      const fresh = (res.items || []).filter((x) => x.id > this.lastLogId).sort((a, b) => a.id - b.id);
      this.lastLogId = Math.max(this.lastLogId, res.last_id || 0);
      if (!fresh.length) return;
      this.unseen += fresh.length;
      const it = fresh[fresh.length - 1];
      const name = it.alert ? `「${it.alert}」` : "";
      const notes = it.notes?.length ? `（${it.notes.join("；")}）` : "";        // 比如 Delta 是推算的
      toast(`警报${name}：${it.stock || it.symbol}（${it.symbol}）${it.message}${notes}，现价 ${fmtPrice(it.price)}${fresh.length > 1 ? `，另有 ${fresh.length - 1} 条` : ""}`);
      if (fresh.some((x) => x.sound !== false)) beep();
      this.refreshAlertCount();
    } catch (e) { /* 下一轮再取 */ }
  }

  // ------------------------------------------------------------ 定时刷新 ----
  startTimers() {
    this.stopTimers();
    this.refreshTimer = setInterval(() => {
      if (document.hidden || !this.visible) return;
      const now = Date.now();
      for (const c of this.cells) {
        if (!c.data || c.replay || c.el.dataset.loading || c.drawings.draft || c.drawings.drag) continue;
        const every = c.minute ? 30000 : c.data.forming ? 60000 : 0;
        if (every && now - (c.loadedAt || 0) >= every) { c.loadedAt = now; c.load(); }
      }
    }, 5000);
    if (this.domOn) this.loadDom();
  }

  stopTimers() {
    clearInterval(this.refreshTimer);
    clearTimeout(this.domTimer);
  }

  // ------------------------------------------------------------ 截图 ----
  async screenshot() {
    const shots = this.cells.map((c) => ({ c, canvas: c.snapshot() })).filter((x) => x.canvas);
    if (!shots.length) { toast("图还没画好"); return; }
    const narrow = this.app.stageWidth(this.el) < 860;     // 传自己的根节点：宽屏几个面板并排时量自己那一块
    const [, cols0] = LAYOUTS.find((l) => l[0] === this.layoutN) || LAYOUTS[0];
    const cols = narrow ? 1 : Math.min(cols0, shots.length);
    const rows = Math.ceil(shots.length / cols);
    const dpr = window.devicePixelRatio || 1;
    const headH = Math.round(26 * dpr);
    const cw = Math.max(...shots.map((s) => s.canvas.width)), ch = Math.max(...shots.map((s) => s.canvas.height)) + headH;
    const out = document.createElement("canvas");
    out.width = cw * cols;
    out.height = ch * rows;
    const ctx = out.getContext("2d");
    const t = shots[0].c.t;
    ctx.fillStyle = t.surface;
    ctx.fillRect(0, 0, out.width, out.height);
    shots.forEach(({ c, canvas }, k) => {
      const x = (k % cols) * cw, y = Math.floor(k / cols) * ch;
      ctx.fillStyle = t.ink;
      ctx.font = `${Math.round(12 * dpr)}px ${t.fontUi}`;
      ctx.textBaseline = "middle";
      const d = c.data;
      const last = d ? d.bars.d[d.bars.d.length - 1] : "";
      ctx.fillText(d ? `${d.name || d.symbol} ${d.symbol} · ${this.periodName(d.period)} · ${this.typeName(d.chart_type)} · ${c.replay ? "回放到" : "截至"} ${last}` : "",
        x + 8 * dpr, y + headH / 2);
      ctx.drawImage(canvas, x, y + headH);
    });
    const c0 = this.active?.data;
    const name = `${(c0?.symbol || "chart").replace(/[^A-Za-z0-9.]/g, "")}_${c0?.period || ""}_${new Date().toISOString().slice(0, 10).replace(/-/g, "")}.png`;
    out.toBlob((blob) => { if (blob) { saveBlob(blob, name); toast(`已存成 ${name}`); } else toast("截图没成功"); }, "image/png");
  }

  // ------------------------------------------------------------ 键盘 ----
  onKey(e) {
    if (!this.visible || !this.el.isConnected || typing(e) || document.querySelector(".overlay")) return;
    // 宽屏几个面板同时在屏幕上时（外壳有 isFocused 的话），只有得到焦点的那一组接快捷键，免得同时动了旁边的面板
    if (this.app.isFocused && !this.app.isFocused(this.el)) return;
    const cell = this.active;
    const mod = e.metaKey || e.ctrlKey;
    if (e.key === "Escape") {
      if (this.replayPick) { this.endReplay(); return; }
      if (cell && cell.drawings.cancelDraft()) return;
      if (this.toolId !== "cursor") { this.setTool("cursor"); return; }
      if (cell && cell.drawings.selected) cell.drawings.select(null);
      return;
    }
    if (!cell) return;
    if ((e.key === "Delete" || e.key === "Backspace") && cell.drawings.selected) {
      e.preventDefault();
      cell.drawings.remove(cell.drawings.selected);
      return;
    }
    if (mod && (e.key === "z" || e.key === "Z")) {
      e.preventDefault();
      cell.drawings.step(e.shiftKey ? "redo" : "undo");
      return;
    }
    if (mod && (e.key === "y" || e.key === "Y")) { e.preventDefault(); cell.drawings.step("redo"); return; }
    if (cell.replay && !mod) {
      if (e.key === "ArrowRight") { e.preventDefault(); this.stepReplay(1); }
      else if (e.key === "ArrowLeft") { e.preventDefault(); this.stepReplay(-1); }
      else if (e.key === " ") { e.preventDefault(); if (this.playing) this.pause(); else this.play(); }
    }
  }

  // ------------------------------------------------------------ 其他 ----
  paintNotes() {
    if (!this.meta) return;
    const sample = this.cells.some((c) => c.spec.sample);
    const fn = footnotes([
      this.meta.disclaimer,
      "画的线、警报、模板、笔记、自己写的公式存在本机的数据目录（chart.db），换浏览器、重开软件都还在。",
      `警报每 ${this.meta.alerts.check_seconds} 秒查一次，只在软件开着的时候查，关着的那段不补；"穿过"类的条件要先记下一次的值，刚建好或刚打开软件的第一次检查不提醒。`,
      sample ? this.meta.orderflow.sample_note : null,
      this.meta.export.note,
    ]);
    fill(this.notesEl, fn.list);
  }

  context() {
    const c = this.active;
    if (!c || !c.data) return null;
    const d = c.data;
    const label = `${d.name || d.symbol} ${d.symbol} · ${this.periodName(d.period)}`;
    const inds = (d.indicators || []).filter((x) => !x.error).map((x) => x.short || x.name).join("、");
    const last = d.bars.d[d.bars.d.length - 1];
    const text = `${label}；图表类型 ${this.typeName(d.chart_type)}；${c.replay ? "回放到" : "截至"} ${last}`
      + `${inds ? `；指标：${inds}` : ""}${c.drawings.items.length ? `；图上画了 ${c.drawings.items.length} 条线` : ""}`;
    return { label, text: text.slice(0, 600) };
  }

  retheme() {
    for (const c of this.cells) c.retheme();
    for (const c of this.cells) if (c.drawings.selected) this.selectionChanged(c, c.drawings.selectedItem());
  }
}
