// 工作台里的一格图：一只股票、一个周期、一种图表类型，带指标、画线、标记、对比、回放、足迹图和热力图。
//
// 数据都从 POST /api/chart/series 取（K 线、换算好的图表类型、指标的值都由后端算，前端只画），画法：
// · 按时间的图：横轴是日期（分钟图是秒数，按交易所当地的钟点当 UTC，图上显示当地时间）；
// · 砖形、卡吉、点数、新价线、范围线：横轴是序号（第 i 块记成 (i+1)·86400），刻度和十字线上换成产生它的那根 K 线的日期；
// · 指标按后端给的位置画：price 叠在价格上，price_bottom 在价格区底部（自己的隐藏刻度，比如成交量），pane 单独一栏；
//   样式 line / dash / dots / step / step_dash / hist / hist_rise / volume / candle / value / hidden / td_up / td_down / div
//   （candle 画蜡烛，开高低取 <key>_open / _high / _low 三条；value 不画、只在图例的读数里按价格的位数显示；td_up、td_down
//   是神奇九转的数字，写在 K 线上下；div 是背离的连线，指标栏和价格区各画一半，见 layers.js 的 marksLayer、divergenceLayer）；
//   一目均衡表的先行线往右多画几根（加空白的时间）；筹码分布画在价格区右边（layers.js 的 drawChips）；
//   Delta、CVD 里推算出来的那几根颜色淡一些（est：0 逐笔 / 1 由小周期推 / 2 按这根自己的涨跌推）。
// · 图表的基本设置照 charts.js 的 baseOptions（那里没导出）：颜色取 app.css 的令牌，不放 TradingView 的 logo
//   （署名在「设置 → 关于」），滚轮留给页面滚动，按住 Ctrl / ⌘ 滚轮、双指捏合、缩放按钮才缩放。
// · 缩放的上下限照 charts.js 的 ZOOM：每根最窄 4 像素、最少留 20 根（boundedZoom 没导出，这里照它的规则写了一个简化的：
//   按钮一下直接到位，没有弹簧动画）。

import { zoomControls } from "../cards.js";
import { alpha, levelLines, tokens, ZOOM } from "../charts.js";
import { dirClass, fadeIn, fill, fmtBig, fmtPct, fmtPrice, h, icon, isNum } from "../ui.js";
import { chartApi, hasPython, isCrypto, recordable } from "./api.js";
import { colorOf, Drawings } from "./drawings.js";
import { divergenceLayer, FP, footprintLayer, heatColumns, heatmapLayer, kagiLayer, Layer, marksLayer, pnfLayer,
  profileLayer } from "./layers.js";

const L = () => window.LightweightCharts;
export const BRICKS = new Set(["renko", "kagi", "point_figure", "line_break", "range"]);
const MINUTE = new Set(["1m", "5m", "15m", "30m", "60m"]);
const OPENING_BARS = 120;           // 新打开一只股票时先看最后多少根
const EST_ALPHA = [1, 0.6, 0.35];   // Delta、CVD：逐笔 / 小周期推的 / 按本根推的
const NO_SERIES = new Set(["hidden", "value", "td_up", "td_down", "div"]);     // 不建线：不画，或者由自绘层画
const MARK_STYLES = new Set(["td_up", "td_down", "div"]);                      // 价格区的自绘层（marksLayer）画的
const WHEEL_NOTCH = Math.log(1.1) / 100;

export function defaultSpec(symbol = "600519.SH") {
  return { symbol, name: "", period: "day", chart_type: "candles", adjust: "qfq", count: null,
           indicators: [{ uid: "ma", id: "ma" }, { uid: "vol", id: "volume" }],
           compare: [], markers: ["dividend", "note"], signal: null, pa: false, heatmap: false, sample: false,
           footprint: { cluster: "bid_ask", ratio: 3, run: 3 }, chart_options: {} };
}

export function normalizeSpec(s) {
  const d = defaultSpec();
  const out = { ...d, ...(s || {}) };
  out.indicators = Array.isArray(out.indicators) ? out.indicators.slice(0, 24) : d.indicators;
  out.compare = Array.isArray(out.compare) ? out.compare.slice(0, 5) : [];
  out.markers = Array.isArray(out.markers) ? out.markers : d.markers;
  out.footprint = { ...d.footprint, ...(out.footprint || {}) };
  out.chart_options = out.chart_options && typeof out.chart_options === "object" ? out.chart_options : {};
  return out;
}

// 行情模块录的分笔：周期换成它的分钟数；只有 A 股有（港股、美股没有公开的分笔）
const MARKET_PERIOD = { "1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60, day: 1440 };
const BOOK_MAX = 1440;        // 行情模块一次最多给多少张盘口快照（server/market/orderflow.py 的 MAX_BOOKS，一分钟一张，一天）

/** 行情模块录的盘口快照（ts 是 unix 秒）归到 K 线，变成热力图要的 { time: K 线的日期键, bids, asks }。
 *  分钟线归到第一根结束时刻不早于它的那根（分钟线按结束的时刻，加密货币按 UTC）；日线以上归到第一根日期不早于那天（UTC）
 *  的那根（周线、月线的日期是这一段的最后一天；日线要正好是那天）。比最早那根早、比最后那根晚、落在空档里的丢掉。 */
export function booksToSnaps(items, bars, period) {
  const out = [];
  const d = bars?.d || [];
  if (!d.length) return out;
  const minute = Boolean(MARKET_PERIOD[period]) && period !== "day";
  const keys = minute ? bars.t : d;
  const span = minute ? MARKET_PERIOD[period] * 60 : 0;
  const num = (side) => (side || []).map(([p, q]) => [Number(p), Number(q)]);
  for (const it of items || []) {
    const k = minute ? it.ts : new Date(it.ts * 1000).toISOString().slice(0, 10);
    let lo = 0, hi = keys.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (keys[mid] < k) lo = mid + 1; else hi = mid; }
    if (lo >= keys.length) continue;
    if (minute ? keys[lo] - span >= k : period === "day" && keys[lo] !== k) continue;
    out.push({ time: d[lo], bids: num(it.bids), asks: num(it.asks) });
  }
  return out;
}

/** unix 秒 → "12-09 08:15（UTC）"（加密货币的图按 UTC 画）。 */
const utcStamp = (ts) => `${new Date(ts * 1000).toISOString().slice(5, 16).replace("T", " ")}（UTC）`;

/** 回放停在的那根，换成行情模块要的 end（unix 秒，北京时间）。 */
function untilSeconds(until, period, coin = false) {
  if (!until) return undefined;
  // 行情模块按结束的时刻给：A 股按北京时间、收盘 15:00；加密货币按 UTC、日线到当天 24 点
  const zone = coin ? "Z" : "+08:00";
  const iso = period === "day" ? `${until.slice(0, 10)}T${coin ? "23:59:59" : "15:00:00"}${zone}` : `${until.replace(" ", "T").slice(0, 16)}:00${zone}`;
  const t = Date.parse(iso);
  return Number.isFinite(t) ? Math.floor(t / 1000) : undefined;
}

/** 不小于 want 的"好看"的步长：同后端 orderflow.nice_step（Talyx 的取法）。 */
export function niceStep(base, want) {
  base = base > 0 ? base : 0.01;
  if (want <= base * (1 + 1e-9)) return base;
  const m = want / base;
  let mult;
  if (m <= 10) mult = [2, 3, 4, 5, 6, 8, 10].find((x) => m <= x);
  else {
    const e = Math.floor(Math.log10(m)), p = 10 ** e, norm = m / p;
    mult = Math.max(1, Math.round(([1, 2, 2.5, 4, 5].find((x) => norm <= x) || 10) * p));
    if (mult < m) mult = Math.ceil(m);
  }
  return Number((mult * base).toPrecision(10));
}

/** 指标、对比线的数字：大数用"万 / 亿"，小数按大小留位数。digits 只给叠在价格上的（和价格同样的位数）；
 *  别的（成交量、Delta 这类）过了一万就用"万"，和顶上那行的"量 8.45万"一个写法。 */
export function fmtVal(v, digits) {
  if (!isNum(v)) return "--";
  const a = Math.abs(v);
  if (digits !== undefined && a < 1e5) return fmtPrice(v, digits);
  if (a >= (digits !== undefined ? 1e5 : 1e4)) return fmtBig(v, 2);
  if (a >= 100) return v.toFixed(1);
  if (a >= 1) return v.toFixed(2);
  if (a === 0) return "0";
  return v.toFixed(4);
}

// 手机上图例一行放不下时能横着滑（chart.css 窄屏那段）：哪一头还有没露出来的，标在 data-fade 上让那一头淡出，和
// ui.edgeFade 同一个标法。图例跟着十字线一直重画，所以不挂 ResizeObserver：重画完量一次，滑的时候量一次。
function markFade(el) {
  const max = el.scrollWidth - el.clientWidth;
  const v = [el.scrollLeft > 2 ? "l" : "", el.scrollLeft < max - 2 ? "r" : ""].filter(Boolean).join(" ");
  if ((el.dataset.fade || "") !== v) el.dataset.fade = v;
}

function css(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** 往后补几个空白的时间（一目均衡表的先行线要画到最后一根以后）。 */
function futureTimes(last, k, period, index) {
  const out = [];
  if (index) {
    for (let j = 1; j <= k; j++) out.push(last + j * 86400);
    return out;
  }
  if (typeof last === "number") {                      // 分钟：按周期往后排（不管午休、收盘，只是留出位置）
    const step = { "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "60m": 3600 }[period] || 60;
    for (let j = 1; j <= k; j++) out.push(last + j * step);
    return out;
  }
  const d = new Date(`${last}T00:00:00Z`);
  for (let j = 0; j < k; j++) {
    if (period === "week") d.setUTCDate(d.getUTCDate() + 7);
    else if (period === "month") d.setUTCMonth(d.getUTCMonth() + 1);
    else {
      do d.setUTCDate(d.getUTCDate() + 1); while (d.getUTCDay() === 0 || d.getUTCDay() === 6);
    }
    out.push(d.toISOString().slice(0, 10));
  }
  return out;
}

/** 有上下限的缩放（规则同 charts.js 的 boundedZoom）：返回 { step(dir), onChange(fn), dispose() }，接 cards.js 的 zoomControls。 */
function boundZoom(chart, count) {
  const ts = chart.timeScale();
  const el = chart.chartElement();
  const listeners = new Set();
  let last = "", queued = false, disposed = false, pending = null;
  const limits = () => {
    const w = ts.width(), n = Math.max(1, count());
    return { min: Math.max(ZOOM.minSpacing, w / n), max: w / Math.min(ZOOM.minBars, n) };
  };
  const spacing = () => (pending ? pending.s : ts.options().barSpacing);
  const report = () => {
    const w = ts.width();
    if (!w) return;
    const { min, max } = limits(), s = spacing(), n = count();
    const state = { canIn: s < max - 0.01, canOut: s > min + 0.01, allVisible: w / n >= ZOOM.minSpacing, few: n <= ZOOM.minBars };
    const key = JSON.stringify(state);
    if (key === last) return;
    last = key;
    listeners.forEach((fn) => fn(state));
  };
  const enforce = () => {
    if (queued) return;
    queued = true;
    queueMicrotask(() => {
      queued = false;
      if (disposed || !ts.width()) return;
      const { min, max } = limits(), s = ts.options().barSpacing;
      if (s < min - 1e-3 || s > max + 1e-3) ts.applyOptions({ barSpacing: Math.min(max, Math.max(min, s)) });
      report();
    });
  };
  function zoomTo(next, x) {
    const { min, max } = limits();
    const cur = pending || { s: ts.options().barSpacing, offset: ts.scrollPosition() };
    next = Math.min(max, Math.max(min, next));
    if (Math.abs(next - cur.s) < 1e-4) return;
    const offset = x === undefined ? cur.offset : cur.offset + (ts.width() - 1 - x) * (1 / next - 1 / cur.s);
    ts.applyOptions({ barSpacing: next });
    if (offset !== cur.offset) ts.scrollToPosition(offset, false);
    if (!pending) requestAnimationFrame(() => { pending = null; report(); });
    pending = { s: next, offset };
  }
  const onWheel = (e) => {
    if (!(e.ctrlKey || e.metaKey)) return;               // 不按键的滚轮留给页面滚动
    e.preventDefault();
    const px = e.deltaY * (e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? 120 : 1);
    const x = Math.min(ts.width() - 1, Math.max(0, e.clientX - el.getBoundingClientRect().left));
    zoomTo(spacing() * Math.exp(-px * WHEEL_NOTCH), x);
  };
  el.addEventListener("wheel", onWheel, { passive: false });
  ts.subscribeSizeChange(enforce);
  ts.subscribeVisibleLogicalRangeChange(enforce);
  enforce();
  return {
    step(dir) { zoomTo(spacing() * ZOOM.step ** dir); },
    onChange(fn) { listeners.add(fn); last = ""; report(); },
    dispose() {
      disposed = true;
      listeners.clear();
      el.removeEventListener("wheel", onWheel);
      try { ts.unsubscribeSizeChange(enforce); ts.unsubscribeVisibleLogicalRangeChange(enforce); } catch (e) { /* 图已经拆了 */ }
    },
  };
}

/** 交易时段成交量分布的说明（图例上鼠标停留时显示）：用哪个周期摊的、哪些没画、哪些用 K 线自己摊。 */
const unitOf = (period) => (/m$/.test(period || "") ? "天" : "根");     // 分钟线的图一天一段，日线及以上一根一段

function profileNote(p, period) {
  if (p.kind !== "sessions") return "";
  const per = { "1m": "1 分钟", "5m": "5 分钟", "15m": "15 分钟", "30m": "30 分钟", "60m": "60 分钟" };
  const parts = [per[p.lower] ? `量按 ${per[p.lower]} K 线摊` : "量按图上的 K 线摊"];
  if (p.skipped) parts.push(`有 ${p.skipped} ${unitOf(period)}没有更小周期的 K 线（分钟线只有最近几百根），没画`);
  if (p.self_bars) parts.push(`有 ${p.self_bars} 根没有更小周期的 K 线，按那根 K 线自己摊`);
  return parts.join("；");
}

/** 筹码分布的图例：获利比例、平均成本、90% 成本区间和集中度；覆盖不够、流通股本怎么来的放在鼠标停留的说明里。 */
function chipsLegend(p, digits) {
  const pr = (v) => fmtPrice(v, digits);
  const tip = [`按最后一根（${p.end}）算，用了 ${p.bars} 根`, `70% 成本 ${pr(p.cost70[0])} ~ ${pr(p.cost70[1])}`,
    `覆盖了约 ${Math.round(p.coverage * 100)}% 的筹码`, p.note].filter(Boolean).join("；");
  return [h("span", { class: "ct-leg-sub", title: tip },
    `获利 ${(p.profit * 100).toFixed(1)}% · 均价 ${pr(p.avg)} · 90% 成本 ${pr(p.cost90[0])} ~ ${pr(p.cost90[1])}`
    + ` · 集中度 ${(p.conc90 * 100).toFixed(1)}%`)];
}

export class ChartCell {
  /** host：工作台（view.js），给工具、联动、提示、菜单。 */
  constructor(host, index, spec) {
    this.host = host;
    this.index = index;
    this.spec = normalizeSpec(spec);
    this.chart = null;
    this.main = null;
    this.data = null;
    this.bars = null;
    this.times = [];
    this.t = null;
    this.seq = 0;
    this.outputs = [];            // [{ series, res, out }]
    this.profiles = [];
    this.markerApi = null;
    this.markerText = new Map();  // K 线下标 → 这根上标记的说明（十字线读数里显示）
    this.compareSeries = [];
    this.compareNames = [];
    this.paLines = null;
    this.replay = null;           // { until }
    this.fpStep = null;
    this.fpOn = false;
    this.fpChangedAt = 0;
    this.heatRaw = null;
    this.heat = null;
    this.notes = [];
    this.extraNotes = [];
    this.hoverIndex = null;
    this.drawings = new Drawings(this, host);
    this.layers = {
      footprint: footprintLayer(() => ({ fp: this.data?.footprint, t: this.t, bars: this.bars })),
      heatmap: heatmapLayer(() => ({ ...(this.heat || {}), t: this.t })),
      kagi: kagiLayer(() => ({ bars: this.bars, kagi: this.data?.kagi, t: this.t })),
      pnf: pnfLayer(() => ({ bars: this.bars, box: this.data?.box?.size, t: this.t })),
      profile: profileLayer(() => ({ profiles: this.profiles, t: this.t })),
      marks: marksLayer(() => ({ items: this.markItems(), bars: this.bars, t: this.t })),
    };
    this.paneLayers = [];         // 背离在指标栏里的那一半，挂在各自那一栏的第一条线上

    this.titleBtn = h("button", { class: "ct-sym", type: "button", title: "换一只股票",
      onClick: () => host.pickSymbol(this) }, h("b", {}, "—"), h("span", { class: "code" }, ""));
    this.periodBtn = h("button", { class: "ct-chip", type: "button", title: "换周期",
      onClick: (e) => host.periodMenu(this, e.currentTarget) }, "");
    this.readout = h("div", { class: "ct-readout", "aria-live": "off" });
    this.badges = h("div", { class: "ct-badges" });
    this.zoom = zoomControls();
    this.menuBtn = h("button", { class: "icon-btn", type: "button", "aria-label": "这格图的设置",
      onClick: (e) => host.cellMenu(this, e.currentTarget) }, icon("more"));
    this.head = h("div", { class: "ct-cell-head" }, this.titleBtn, this.periodBtn, this.badges,
      h("span", { class: "grow" }), this.zoom.el, this.menuBtn);
    this.chartEl = h("div", { class: "ct-chart", role: "img", "aria-label": "K 线图" });
    this.legends = h("div", { class: "ct-legends" });
    this.legends.addEventListener("scroll", (e) => { if (e.target.classList?.contains("ct-legend")) markFade(e.target); },
      { capture: true, passive: true });
    this.selBar = h("div", { class: "ct-selbar", hidden: true });
    this.msg = h("div", { class: "ct-msg", hidden: true });
    this.box = h("div", { class: "ct-chart-box" }, this.chartEl, this.legends, this.selBar, this.msg);
    this.noteEl = h("p", { class: "ct-cell-note" });
    this.el = h("section", { class: "ct-cell", "aria-label": "图表" }, this.head, this.readout, this.box, this.noteEl);
    this.el.addEventListener("pointerdown", () => host.activate(this), true);
    this.drawings.bind(this.box);
    if ("ResizeObserver" in window) {
      let raf = 0;
      new ResizeObserver(() => {
        if (raf) return;
        raf = requestAnimationFrame(() => { raf = 0; this.placeLegends(); this.onRange(); });
      }).observe(this.chartEl);
    }
  }

  get bricks() { return BRICKS.has(this.spec.chart_type); }
  get minute() { return MINUTE.has(this.spec.period); }
  layerName() { return this.bricks ? `${this.spec.period}:${this.spec.chart_type}` : this.spec.period; }
  // 小数位跟最小变动价位走：股票 2 位、ETF 3 位，加密货币按币价（XRP 4 位、SHIB 8 位，后端 charttypes.min_tick）
  get digits() { const tick = this.data?.tick || 0.01; return Math.max(2, Math.min(8, Math.round(-Math.log10(tick)))); }

  // ------------------------------------------------------------ 坐标 ----
  /** 日期键（"2024-05-06" 或 "2024-05-06 10:30"）→ 第几根（逻辑下标）。不在这段里的往前后推（画线可能比这段早或晚）。 */
  indexOf(t) {
    const d = this.bars?.d;
    if (!d || !d.length || !t) return null;
    let key = t;
    if (d[0].length === 10 && key.length > 10) key = key.slice(0, 10);
    let lo = 0, hi = d.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (d[mid] < key) lo = mid + 1; else hi = mid; }
    if (lo < d.length) return lo;
    // 比最后一根还晚：按周期推
    const last = d[d.length - 1];
    const days = (Date.parse(key.slice(0, 10)) - Date.parse(last.slice(0, 10))) / 864e5;
    const per = { day: 7 / 5, week: 7, month: 30.4 }[this.spec.period];
    if (per) return d.length - 1 + Math.max(1, Math.round(days / per));
    const mins = (Date.parse(key.replace(" ", "T")) - Date.parse(last.replace(" ", "T"))) / 6e4;
    const pm = { "1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60 }[this.spec.period] || 1;
    return d.length - 1 + Math.max(1, Math.round(mins / pm));
  }

  geo() {
    if (!this.chart || !this.main) return null;
    const ts = this.chart.timeScale();
    const size = this.chart.paneSize(0);
    return { width: size.width, height: size.height, spacing: ts.options().barSpacing,
             x: (l) => ts.logicalToCoordinate(l), y: (p) => this.main.priceToCoordinate(p),
             price: (y) => this.main.coordinateToPrice(y), logical: (x) => ts.coordinateToLogical(x) };
  }

  /** 价格窗格（第一个窗格、不含价格轴）在屏幕上的位置。 */
  paneRect() {
    if (!this.chart) return null;
    const r = this.chartEl.getBoundingClientRect();
    const size = this.chart.paneSize(0);
    return { left: r.left, top: r.top, right: r.left + size.width, bottom: r.top + size.height };
  }

  // ------------------------------------------------------------ 取数 ----
  requestBody() {
    const s = this.spec;
    return { symbol: s.symbol, period: s.period, chart_type: s.chart_type, chart_options: s.chart_options,
             adjust: s.adjust, count: s.count || undefined, indicators: s.indicators,
             until: this.replay ? this.replay.until : undefined,
             footprint: { cluster: s.footprint.cluster, ratio: s.footprint.ratio, run: s.footprint.run,
                          step: this.fpStep || undefined, sample: s.sample },
             orderflow: { sample: s.sample }, visible: this.visibleDates() };
  }

  /** 足迹图、Delta、CVD 要用 A 股分笔时，先到行情模块取录下来的（按 K 线聚合好的），随请求带给图表后端：
   *  模块之间不互相 import（server/registry.py），所以由页面转一手。没开行情模块、不是 A 股、没录过、取不到时不带，
   *  后端照旧推算 Delta，足迹图退回蜡烛并说明原因。 */
  async withRecorded(body) {
    const p = MARKET_PERIOD[body.period];
    const fp = body.chart_type === "footprint";
    const wants = fp || (body.indicators || []).some((x) => x.id === "cvd" || x.id === "delta");
    if (!wants || !p || !recordable(body.symbol) || body.orderflow?.sample || !this.host.app.has("market")) return body;
    const q = { symbol: body.symbol, period: p, count: Math.min(2000, body.count || 500), end: untilSeconds(body.until, body.period, isCrypto(body.symbol)) };
    if (fp) {
      q.levels = "true";
      if (body.footprint?.step) q.step = body.footprint.step;
    }
    try {
      const recorded = await chartApi.recordedFlow(q);
      return { ...body, orderflow: { ...(body.orderflow || {}), recorded } };
    } catch (e) {
      return body;            // 行情模块回错（比如这只录不了）：照没有分笔的画，原因由后端写在图下
    }
  }

  visibleDates() {
    if (!this.chart || !this.bars || this.bricks) return undefined;
    const r = this.chart.timeScale().getVisibleLogicalRange();
    if (!r) return undefined;
    const n = this.bars.d.length;
    const a = Math.max(0, Math.min(n - 1, Math.ceil(r.from))), b = Math.max(0, Math.min(n - 1, Math.floor(r.to)));
    return { from: this.bars.d[a].slice(0, 10), to: this.bars.d[b].slice(0, 10) };
  }

  async load({ keep = true } = {}) {
    const spec = this.spec;
    const seq = ++this.seq;
    if (!spec.symbol) { this.showMsg("还没选股票：点上面的「选股票」。"); return; }
    this.el.dataset.loading = "1";
    try {
      const data = await this.fetchSeries();
      if (seq !== this.seq) return;
      this.hideMsg();
      this.render(data, keep);
      this.afterLoad(seq);
    } catch (e) {
      if (seq !== this.seq) return;
      if (!this.data) this.destroyChart();
      this.showMsg(e.message, () => this.load());
    } finally {
      if (seq === this.seq) delete this.el.dataset.loading;
    }
  }

  /** 取图。有 Python 指标而运行环境跑不了（没开、口令领不到）时，先把别的画出来，那几个指标在图例上说原因。 */
  async fetchSeries() {
    const body = await this.withRecorded(this.requestBody());
    const fm = this.host.formulaMap;
    if (!hasPython(body.indicators, fm)) return chartApi.series(body, false);
    try {
      return await chartApi.series(body, true);
    } catch (e) {
      const isPy = (x) => hasPython([x], fm);
      const py = body.indicators.filter(isPy);
      const data = await chartApi.series({ ...body, indicators: body.indicators.filter((x) => !isPy(x)) }, false);
      data.indicators = [...(data.indicators || []), ...py.map((x) => ({ uid: x.uid, error: `Python 指标没跑：${e.message}` }))];
      return data;
    }
  }

  afterLoad(seq) {
    const s = this.spec;
    this.drawings.load(s.symbol, this.layerName(), chartApi);
    if (this.markerKey !== this.markerSig()) this.loadMarkers(seq);
    else this.applyMarkers();
    this.loadCompare(seq);
    this.loadHeatmap(seq);
    this.loadPa(seq);
    this.host.cellLoaded(this);
  }

  // ------------------------------------------------------------ 画 ----
  signature(data) {
    return JSON.stringify([data.symbol, data.period, data.chart_type, data.time_axis, this.future(data),
      (data.indicators || []).map((r) => [r.uid, r.error ? "e" : "", r.profile ? "p" : "",
        (r.outputs || []).map((o) => o.key + o.style + o.placement)])]);
  }

  future(data) {
    let k = 0;
    for (const r of data.indicators || []) for (const o of r.outputs || []) if (o.offset > k) k = o.offset;
    return k;
  }

  render(data, keep) {
    const prev = this.data;
    const same = this.chart && prev && this.signature(prev) === this.signature(data);
    const sameView = prev && prev.symbol === data.symbol && prev.period === data.period && prev.chart_type === data.chart_type;
    let view = null;
    if (this.chart && keep && sameView) {
      const r = this.chart.timeScale().getVisibleLogicalRange();
      const n = prev.bars.t.length;
      if (r) view = { from: r.from - n, to: r.to - n };
    }
    this.data = data;
    this.bars = data.bars;
    this.loadedAt = Date.now();
    if (prev && (prev.symbol !== data.symbol || prev.period !== data.period)) this.fpStep = null;
    if (same) { this.relink(prev); this.updateData(); }
    else this.build();
    const n = this.bars.t.length;
    const ts = this.chart.timeScale();
    if (view) ts.setVisibleLogicalRange({ from: n + view.from, to: n + view.to });
    else if (!sameView || !prev) ts.setVisibleLogicalRange({ from: Math.max(-0.5, n - OPENING_BARS), to: n - 0.5 + this.future(data) });
    this.paintHead();
    this.paintNotes();
    this.showReadout(null);
    requestAnimationFrame(() => { this.placeLegends(); this.onRange(); });
  }

  /** 同样的指标重新取了一次（定时刷新、回放走一步、改了对比）：图上的线不重建，但要对到新取的数上，
   *  窗格号也带过去（图例按它分到各个窗格）。不然线停在旧的数上，图例也没了。 */
  relink(prev) {
    const fresh = new Map((this.data.indicators || []).map((r) => [r.uid, r]));
    for (const r of prev.indicators || []) {
      const n = fresh.get(r.uid);
      if (n && r.pane !== undefined) n.pane = r.pane;
    }
    this.outputs = this.outputs.map((o) => {
      const res = fresh.get(o.res.uid);
      const out = res && (res.outputs || []).find((x) => x.key === o.out.key);
      return res && out ? { series: o.series, res, out } : o;
    });
  }

  destroyChart() {
    if (this.paLines) { this.paLines.dispose(); this.paLines = null; }
    if (this.zoomHandle) { this.zoomHandle.dispose(); this.zoomHandle = null; this.zoom.bind(null); }
    if (this.chart) {
      // 先把自绘层从旧图上摘下来：拆图时图表库不通知它们，留着的 requestUpdate 会去更新已经拆掉的图
      // （换图表类型以后 redraw() 报 "Object is disposed"）
      for (const layer of [...Object.values(this.layers), ...this.paneLayers, this.drawings.layer]) {
        if (!layer.series) continue;
        try { layer.series.detachPrimitive(layer); } catch (e) { layer.detached(); }
      }
      this.paneLayers = [];
      this.chart.remove();
      this.chart = null;
    }
    this.main = null;
    this.outputs = [];
    this.compareSeries = [];
    this.markerApi = null;
    fill(this.legends);
  }

  build() {
    const lc = L();
    this.destroyChart();
    const t = this.t = { ...tokens(this.box), ember: css("--ember"), watch: css("--watch") };
    const data = this.data;
    const index = data.time_axis === "index";
    const keys = this.bars.d;
    const keyAt = (time) => keys[Math.round(time / 86400) - 1] || "";
    const opts = {
      autoSize: true,
      layout: { background: { type: lc.ColorType.Solid, color: t.surface }, textColor: t.ink2, fontSize: 11, fontFamily: t.fontUi,
                attributionLogo: false, panes: { separatorColor: t.line, separatorHoverColor: t.line, enableResize: true } },
      grid: { vertLines: { visible: false }, horzLines: { color: t.grid, style: lc.LineStyle.Solid } },
      // 这里的设置是每个窗格右边刻度的默认值：对比时只把主图换成百分比（下面建好指标栏以后单独设），指标栏照旧
      rightPriceScale: { borderVisible: false, mode: lc.PriceScaleMode.Normal },
      timeScale: { borderColor: t.line, minBarSpacing: 1, fixLeftEdge: true, fixRightEdge: true, timeVisible: this.minute,
                   secondsVisible: false,
                   tickMarkFormatter: index ? (time) => { const k = keyAt(time); return k.length > 10 ? k.slice(5, 16) : k.slice(2); } : undefined },
      crosshair: { mode: lc.CrosshairMode.Normal,
                   vertLine: { color: t.crosshair, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.crosshair },
                   horzLine: { color: t.crosshair, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.crosshair } },
      localization: { locale: "zh-CN", dateFormat: "yyyy-MM-dd",
                      timeFormatter: index ? (time) => `第 ${Math.round(time / 86400)} 块 · ${keyAt(time)}` : undefined },
      handleScroll: { vertTouchDrag: false, mouseWheel: false },
      handleScale: { mouseWheel: false, axisPressedMouseMove: { time: true, price: true } },
    };
    const chart = this.chart = lc.createChart(this.chartEl, opts);
    this.main = this.addMain(chart, t);
    this.main.attachPrimitive(this.layers.heatmap);
    this.main.attachPrimitive(this.layers.profile);
    this.main.attachPrimitive(this.layers.marks);
    if (data.chart_type === "kagi") this.main.attachPrimitive(this.layers.kagi);
    if (data.chart_type === "point_figure") this.main.attachPrimitive(this.layers.pnf);
    if (data.chart_type === "footprint") this.main.attachPrimitive(this.layers.footprint);
    this.main.attachPrimitive(this.drawings.layer);
    this.fpOn = false;
    this.addIndicators(chart, t);
    // 对比时主图换成百分比。要在指标栏都建好以后再设：图表库把这个设置同时记成整张图的默认值，之后新建的窗格会跟着变成百分比
    if (this.spec.compare.length && !index) this.main.priceScale().applyOptions({ mode: lc.PriceScaleMode.Percentage });
    this.updateData();
    const panes = chart.panes();
    if (panes.length > 1) {
      panes[0].setStretchFactor(Math.max(2, 4 - panes.length + 2));
      for (let k = 1; k < panes.length; k++) panes[k].setStretchFactor(1);
    }
    chart.subscribeCrosshairMove((p) => this.onCrosshair(p));
    chart.subscribeDblClick((p) => { if (p.point && p.logical !== undefined) this.host.noteAt(this, Math.round(p.logical)); });
    chart.subscribeClick((p) => { if (p.point && p.logical !== undefined) this.host.chartClicked(this, Math.round(p.logical)); });
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => this.onRange(true));
    this.zoomHandle = boundZoom(chart, () => this.times.length);
    this.zoom.bind({ zoom: this.zoomHandle });
    fadeIn(this.chartEl, 0.4, 240);
  }

  addMain(chart, t) {
    const lc = L();
    const type = this.data.chart_type;
    const fmt = { type: "price", precision: this.digits, minMove: this.data.tick || 0.01 };
    const common = { priceFormat: fmt, priceLineVisible: false, lastValueVisible: true };
    const candle = { upColor: t.surface, downColor: t.down, borderUpColor: t.up, borderDownColor: t.down,
                     wickUpColor: t.up, wickDownColor: t.down };
    switch (type) {
      case "bars": return chart.addSeries(lc.BarSeries, { ...common, upColor: t.up, downColor: t.down, thinBars: false });
      case "line": return chart.addSeries(lc.LineSeries, { ...common, color: t.series[0], lineWidth: 2 });
      case "line_markers": return chart.addSeries(lc.LineSeries, { ...common, color: t.series[0], lineWidth: 2, pointMarkersVisible: true, pointMarkersRadius: 2.5 });
      case "step": return chart.addSeries(lc.LineSeries, { ...common, color: t.series[0], lineWidth: 2, lineType: lc.LineType.WithSteps });
      case "area": return chart.addSeries(lc.AreaSeries, { ...common, lineColor: t.series[0], lineWidth: 2,
        topColor: alpha(t.series[0], 0.28), bottomColor: alpha(t.series[0], 0.02) });
      case "baseline": return chart.addSeries(lc.BaselineSeries, { ...common, baseValue: { type: "price", price: 0 },
        topLineColor: t.up, topFillColor1: alpha(t.up, 0.22), topFillColor2: alpha(t.up, 0.02),
        bottomLineColor: t.down, bottomFillColor1: alpha(t.down, 0.02), bottomFillColor2: alpha(t.down, 0.22) });
      case "columns": return chart.addSeries(lc.HistogramSeries, { ...common, color: t.series[0] });
      case "kagi": case "point_figure":           // 卡吉、点数由图层画，这条只用来定纵轴的范围
        return chart.addSeries(lc.BarSeries, { ...common, upColor: "rgba(0,0,0,0)", downColor: "rgba(0,0,0,0)", lastValueVisible: false });
      default: return chart.addSeries(lc.CandlestickSeries, { ...common, ...candle });
    }
  }

  mainData() {
    const B = this.bars, t = this.t, type = this.data.chart_type;
    const n = B.t.length;
    const out = new Array(n);
    // 足迹图画出格子时，有格子的那几根让出位置（透明，图层在左边另画细蜡烛）；没录到、录得太少的照常画蜡烛
    const fp = type === "footprint" && this.fpOn ? this.data.footprint : null;
    const hide = fp ? new Set(fp.bars.filter((b) => !b.partial).map((b) => b.i)) : null;
    const clear = "rgba(0,0,0,0)";
    for (let i = 0; i < n; i++) {
      const time = B.t[i], o = B.o[i], hi = B.h[i], lo = B.l[i], c = B.c[i];
      if (!isNum(c)) { out[i] = { time }; continue; }
      const prev = i > 0 && isNum(B.c[i - 1]) ? B.c[i - 1] : o;
      if (["line", "line_markers", "step", "area", "baseline"].includes(type)) out[i] = { time, value: c };
      else if (type === "columns") out[i] = { time, value: c, color: alpha(c >= prev ? t.up : t.down, 0.75) };
      else if (type === "hollow") {
        const color = c >= prev ? t.up : t.down;
        out[i] = { time, open: o, high: hi, low: lo, close: c, color: c > o ? t.surface : color, borderColor: color, wickColor: color };
      } else if (hide && hide.has(i)) out[i] = { time, open: o, high: hi, low: lo, close: c, color: clear, borderColor: clear, wickColor: clear };
      else out[i] = { time, open: o, high: hi, low: lo, close: c };
    }
    return out;
  }

  /** 主图那条的数据，连同右边留空的未来时间（this.times 里 K 线后面的那些）。 */
  setMain() {
    const extra = this.times.slice(this.bars.t.length);
    this.main.setData([...this.mainData(), ...extra.map((time) => ({ time }))]);
  }

  /** 价格区里要自绘的（九转的数字、背离连到最高最低价的那一半）。 */
  markItems() {
    return (this.data?.indicators || []).filter((r) => !r.error && (r.outputs || []).some((o) => MARK_STYLES.has(o.style)));
  }

  addIndicators(chart, t) {
    const lc = L();
    this.outputs = [];
    this.profiles = [];
    this.paneLayers = [];
    let pane = 0;
    for (const res of this.data.indicators || []) {
      if (res.error || res.profile) continue;
      let paneIndex = 0, scaleId = "right";
      if (res.placement === "pane") paneIndex = ++pane;
      else if (res.placement === "price_bottom") scaleId = `pb-${res.uid}`;
      res.pane = paneIndex;
      let first = null;
      for (const out of res.outputs) {
        if (NO_SERIES.has(out.style)) continue;
        const color = colorOf(out.color, t);
        const fmt = out.style === "volume" ? { type: "volume" } : { type: "custom", minMove: 0.0001, formatter: (v) => fmtVal(v) };
        const base = { priceScaleId: scaleId, priceLineVisible: false, lastValueVisible: false, priceFormat: fmt };
        let series;
        if (["hist", "hist_rise", "volume"].includes(out.style)) {
          series = chart.addSeries(lc.HistogramSeries, { ...base, color }, paneIndex);
        } else if (out.style === "candle") {          // 未平仓合约量（照 Talyx：和上一根的收盘比定颜色，见 setData）
          series = chart.addSeries(lc.CandlestickSeries, { ...base, upColor: t.surface, downColor: t.down,
            borderUpColor: t.up, borderDownColor: t.down, wickUpColor: t.up, wickDownColor: t.down }, paneIndex);
        } else {
          series = chart.addSeries(lc.LineSeries, { ...base, color, lineWidth: Math.max(1, out.width || 1),
            lineStyle: out.style === "dash" || out.style === "step_dash" ? lc.LineStyle.Dashed : lc.LineStyle.Solid,
            lineType: out.style === "step" || out.style === "step_dash" ? lc.LineType.WithSteps : lc.LineType.Simple,
            lineVisible: out.style !== "dots", pointMarkersVisible: out.style === "dots", pointMarkersRadius: 1.5,
            crosshairMarkerVisible: false }, paneIndex);
        }
        if (scaleId !== "right") series.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 }, visible: false });
        this.outputs.push({ series, res, out });
        if (!first) first = series;
      }
      if (first && res.levels?.length) {
        for (const lv of res.levels) first.createPriceLine({ price: lv, color: t.reference, lineWidth: 1,
          lineStyle: lc.LineStyle.Dashed, axisLabelVisible: false, title: "" });
      }
      if (first && res.placement === "pane" && res.outputs.some((o) => o.style === "div")) {
        const uid = res.uid;            // 定时刷新只换数不重建：每次画都按 uid 找最新的那份
        const layer = divergenceLayer(() => ({ res: (this.data?.indicators || []).find((r) => r.uid === uid), t: this.t }));
        first.attachPrimitive(layer);
        this.paneLayers.push(layer);
      }
    }
  }

  updateData() {
    const B = this.bars, t = this.t;
    const n = B.t.length;
    const index = this.data.time_axis === "index";
    const extra = n ? futureTimes(B.t[n - 1], this.future(this.data), this.spec.period, index) : [];
    this.times = [...B.t, ...extra];
    this.setMain();
    if (this.data.chart_type === "baseline") {
      const r = this.chart.timeScale().getVisibleLogicalRange();
      const at = r ? Math.max(0, Math.min(n - 1, Math.ceil(r.from))) : Math.max(0, n - OPENING_BARS);
      this.main.applyOptions({ baseValue: { type: "price", price: B.c[at] } });
    }
    if (this.data.chart_type === "kagi" || this.data.chart_type === "point_figure") {
      this.main.setData([...B.t.map((time, i) => ({ time, open: B.o[i], high: B.h[i], low: B.l[i], close: B.c[i] })),
        ...extra.map((time) => ({ time }))]);
    }
    this.profiles = (this.data.indicators || []).filter((r) => r.profile).map((r) => r.profile);
    for (const { series, res, out } of this.outputs) {
      const est = (res.id === "delta" || res.id === "cvd") ? (res.outputs.find((o) => o.key === "est") || {}).values : null;
      const ohl = out.style === "candle"
        ? ["open", "high", "low"].map((k) => (res.outputs.find((o) => o.key === `${out.key}_${k}`) || {}).values || [])
        : null;
      const off = out.offset || 0;
      const pts = [];
      for (let i = 0; i < out.values.length; i++) {
        const j = i + off;
        if (j < 0 || j >= this.times.length) continue;
        const v = out.values[i], time = this.times[j];
        if (!isNum(v)) { pts.push({ time }); continue; }
        if (ohl) {
          const pv = out.values[i - 1], up = !isNum(pv) || v >= pv;
          const [o, hi, lo] = ohl.map((a) => (isNum(a[i]) ? a[i] : v));
          pts.push({ time, open: o, high: Math.max(hi, o, v), low: Math.min(lo, o, v), close: v,
            color: up ? t.surface : t.down, borderColor: up ? t.up : t.down, wickColor: up ? t.up : t.down });
          continue;
        }
        const p = { time, value: v };
        const a = est && isNum(est[i]) ? EST_ALPHA[Math.max(0, Math.min(2, est[i]))] : 1;
        if (out.style === "hist") p.color = alpha(v >= 0 ? t.up : t.down, 0.75 * a);
        else if (out.style === "hist_rise") {
          const pv = out.values[i - 1];
          p.color = alpha(isNum(pv) && v < pv ? t.down : t.up, 0.75);
        } else if (out.style === "volume") {
          p.color = alpha(isNum(B.c[i]) && isNum(B.o[i]) && B.c[i] < B.o[i] ? t.down : t.up, 0.5);
        } else if (a < 1) p.color = alpha(colorOf(out.color, t), a);
        pts.push(p);
      }
      series.setData(pts);
    }
    this.layers.profile.redraw();
    this.layers.marks.redraw();
    for (const layer of this.paneLayers) layer.redraw();
    this.layers.footprint.redraw();
    this.layers.kagi.redraw();
    this.layers.pnf.redraw();
    this.drawings.layer.redraw();
  }

  // ------------------------------------------------------------ 图例、读数 ----
  paintHead() {
    const d = this.data, s = this.spec;
    s.name = d.name || s.name;
    fill(this.titleBtn, h("b", {}, d.name || d.symbol), h("span", { class: "code" }, d.symbol));
    const per = this.host.periodName(d.period);
    const typeName = this.host.typeName(d.chart_type);
    fill(this.periodBtn, `${per}${d.chart_type !== "candles" ? ` · ${typeName}` : ""}`);
    this.el.setAttribute("aria-label", `${d.name || d.symbol} ${per}图`);
    this.chartEl.setAttribute("aria-label", `${d.name || d.symbol} ${d.symbol} ${per} ${typeName}`);
    const tags = [];
    if (this.replay) tags.push(h("span", { class: "tag ct-tag-watch" }, `回放 · 截至 ${this.replay.until}`));
    if (d.forming && !this.replay) tags.push(h("span", { class: "tag", title: "最后一根还没走完，价格还会变" }, "未定"));
    if (s.sample) tags.push(h("span", { class: "tag ct-tag-watch", title: "订单流用的是示例数据，不是真实成交" }, "示例数据"));
    if (d.adjust === "none") tags.push(h("span", { class: "tag" }, "不复权"));
    fill(this.badges, ...tags);
  }

  paintNotes() {
    const notes = [...(this.data?.notes || []), ...this.extraNotes];
    const fp = this.data?.footprint;
    if (fp && fp.available && !fp.sample && fp.note) notes.push(fp.note);
    // 足迹图拿不出来的原因后端已经放进 notes；没录到分笔时在原因后面给一个去录的链接（看板的数据源页）
    const record = fp && !fp.available && fp.can_record && this.data.chart_type === "footprint" && this.host.app.has("market")
      ? h("a", { class: "text-btn", href: "#/board/sources" }, "去录制") : null;
    fill(this.noteEl, notes.join("；"), record ? " " : null, record);
    this.noteEl.hidden = !notes.length;
  }

  legendItems(paneIndex) {
    const items = [];
    for (const res of this.data?.indicators || []) {
      const pane = res.error || res.profile ? 0 : res.pane;
      if (pane !== paneIndex) continue;
      items.push(res);
    }
    return items;
  }

  /** 每个窗格左上角一行图例：指标名和参数、十字线那根（没有就是最后一根）的值；点名字改参数，× 去掉。 */
  placeLegends() {
    if (!this.chart || !this.data) { fill(this.legends); return; }
    const panes = this.chart.panes();
    // 右边让开价格轴（窄屏上轴的数字比固定的留白宽，图例会压上去）
    const axis = this.chart.priceScale("right").width();
    this.legends.style.right = `${Math.max(axis, 40) + 8}px`;
    let top = 0;
    const rows = [];
    const i = this.hoverIndex ?? this.bars.t.length - 1;
    panes.forEach((pane, k) => {
      const items = this.legendItems(k);
      if (k === 0) for (const c of this.compareNames) items.push({ compare: c });
      if (items.length) {
        rows.push(h("div", { class: "ct-legend", style: { transform: `translateY(${top}px)` } },
          ...items.map((res) => this.legendItem(res, i))));
      }
      top += pane.getHeight() + 1;
    });
    fill(this.legends, ...rows);
    rows.forEach(markFade);
  }

  legendItem(res, i) {
    if (res.compare) {
      const c = res.compare;
      return h("div", { class: "ct-leg" }, h("i", { style: { background: c.color } }), h("span", {}, c.name),
        h("b", {}, isNum(c.close[i]) ? fmtPrice(c.close[i], this.digits) : "--"),
        h("button", { class: "ct-leg-x", type: "button", "aria-label": `不再对比 ${c.name}`,
          onClick: () => this.host.removeCompare(this, c.symbol) }, icon("close")));
    }
    const name = res.error ? (this.host.indicatorName(res) || "指标") : `${res.short || res.name}${this.paramText(res)}`;
    const vals = res.error ? [h("span", { class: "ct-leg-err", title: res.error }, res.error)]
      : res.profile?.kind === "chips" ? chipsLegend(res.profile, this.digits)
      : res.profile ? [h("span", { class: "ct-leg-sub", title: profileNote(res.profile, this.data.period) || undefined },
        `${res.profile.start} ~ ${res.profile.end}${res.profile.skipped ? `（${res.profile.skipped} ${unitOf(this.data.period)}没画）` : ""}`)]
        : res.outputs.filter((o) => o.style !== "hidden").map((o) => {
          const idx = i - (o.offset || 0);
          const v = o.values[idx];
          if (o.style === "div") {        // 背离：只在确认的那一根上写一下
            return isNum(v) ? h("span", { class: "ct-leg-v" }, h("i", { style: { background: colorOf(o.color, this.t) } }), o.label) : null;
          }
          if (o.style === "td_up" || o.style === "td_down") {
            return h("span", { class: "ct-leg-v" }, h("i", { style: { background: colorOf(o.color, this.t) } }), `${o.label} `,
              h("b", {}, isNum(v) ? String(v) : "--"));
          }
          return h("span", { class: "ct-leg-v" },
            o.style === "value" ? null : h("i", { style: { background: colorOf(o.color, this.t) } }),      // 没画的不给色块
            o.label && o.label !== res.short ? `${o.label} ` : "",
            h("b", {}, o.style === "value" ? (isNum(v) ? fmtPrice(v, this.digits) : "--")
              : fmtVal(v, res.placement === "price" ? this.digits : undefined)));
        });
    return h("div", { class: `ct-leg${res.error ? " is-error" : ""}` },
      h("button", { class: "ct-leg-name", type: "button", title: "改参数", onClick: () => this.host.editIndicator(this, res.uid) }, name),
      ...vals,
      h("button", { class: "ct-leg-x", type: "button", "aria-label": `去掉 ${res.name || "这个指标"}`,
        onClick: () => this.host.removeIndicator(this, res.uid) }, icon("close")));
  }

  paramText(res) {
    const vals = Object.values(res.params || {}).filter((v) => typeof v === "number");
    return vals.length && vals.length <= 4 ? ` ${vals.join(" ")}` : "";
  }

  showReadout(i) {
    const B = this.bars;
    if (!B || !B.t.length) { fill(this.readout); return; }
    const n = B.t.length;
    const k = i === null || i === undefined || i < 0 || i >= n ? n - 1 : i;
    const p = (v) => (isNum(v) ? fmtPrice(v, this.digits) : "--");
    const prev = k > 0 ? B.c[k - 1] : null;
    const chg = isNum(prev) && prev ? ((B.c[k] - prev) / prev) * 100 : null;
    const dir = dirClass(chg);
    const raw = B.raw_c ? B.raw_c[k] : null;
    const marks = this.markerText.get(k);
    fill(this.readout,
      h("span", { class: "ct-r-date" }, this.bricks ? `第 ${k + 1} 块 · ${B.d[k]}` : B.d[k]),
      h("span", {}, "开", h("b", {}, p(B.o[k]))), h("span", {}, "高", h("b", {}, p(B.h[k]))),
      h("span", {}, "低", h("b", {}, p(B.l[k]))), h("span", {}, "收", h("b", { class: dir }, p(B.c[k]))),
      chg === null ? null : h("span", {}, h("b", { class: dir }, fmtPct(chg))),
      raw !== null && isNum(raw) ? h("span", { title: "平均 K 线的收盘是换算出来的，这是真实的收盘价" }, "实收", h("b", {}, p(raw))) : null,
      isNum(B.v?.[k]) ? h("span", {}, "量", h("b", {}, fmtBig(B.v[k]))) : null,
      marks ? h("span", { class: "ct-r-mark" }, marks.join("；")) : null);
  }

  onCrosshair(p) {
    const n = this.bars ? this.bars.t.length : 0;
    const i = p.point && p.logical !== undefined ? Math.round(p.logical) : null;
    const k = i !== null && i >= 0 && i < n ? i : null;
    if (k !== this.hoverIndex) {
      this.hoverIndex = k;
      this.showReadout(k);
      this.placeLegends();
    }
    if (p.sourceEvent) this.host.crosshair(this, k === null ? null : this.bars.d[k]);
  }

  /** 别的格子的十字线移到了 key 那根：这里也移到对应的那根（周期不同时落在包含它的那根上）。 */
  syncCrosshair(key) {
    if (!this.chart || !this.main || !this.bars) return;
    if (key === null) { this.chart.clearCrosshairPosition(); this.hoverIndex = null; this.showReadout(null); this.placeLegends(); return; }
    const i = this.indexOf(key);
    const n = this.bars.t.length;
    if (i === null || i < 0 || i >= n) { this.chart.clearCrosshairPosition(); return; }
    this.chart.setCrosshairPosition(this.bars.c[i], this.bars.t[i], this.main);
    this.hoverIndex = i;
    this.showReadout(i);
    this.placeLegends();
  }

  /** 看到的范围变了：联动别的格子、足迹图要不要画、步长要不要换、热力图重新归列。 */
  onRange(user = false) {
    if (!this.chart || !this.bars) return;
    const g = this.geo();
    if (!g) return;
    if (this.data.chart_type === "footprint") {
      const fp = this.data.footprint;
      const on = Boolean(fp && fp.available && fp.bars.length && g.spacing >= FP.minSpacing);
      if (on !== this.fpOn) {
        this.fpOn = on;
        this.setMain();
      }
      clearTimeout(this.fpTimer);
      this.fpTimer = setTimeout(() => this.checkFootprintStep(), 450);
    }
    if (this.heatRaw) {
      clearTimeout(this.heatTimer);
      this.heatTimer = setTimeout(() => this.rebuildHeat(), 200);
    }
    if (user && !this.applyingRange && !this.bricks) {
      const r = this.chart.timeScale().getVisibleLogicalRange();
      if (r) this.host.rangeChanged(this, r);
    }
    if (user && this.data.indicators?.some((x) => x.id === "vp_visible")) {
      clearTimeout(this.vpTimer);
      this.vpTimer = setTimeout(() => this.load(), 700);
    }
  }

  /** 别的格子看的范围变了：按日期换成这里的第几根。 */
  syncRange(fromKey, toKey, rightPad) {
    if (!this.chart || !this.bars || this.bricks) return;
    const a = this.indexOf(fromKey), b = this.indexOf(toKey);
    if (a === null || b === null) return;
    this.applyingRange = true;
    this.chart.timeScale().setVisibleLogicalRange({ from: a, to: b + rightPad });
    setTimeout(() => { this.applyingRange = false; }, 60);
  }

  checkFootprintStep() {
    const fp = this.data?.footprint;
    const g = this.geo();
    if (!fp || !fp.available || !g || g.spacing < FP.minSpacing) return;
    const ref = this.bars.c[this.bars.c.length - 1];
    const cellPx = Math.abs((g.y(ref) ?? 0) - (g.y(ref + fp.step) ?? 0));
    if (!cellPx) return;
    let want = null;
    if (cellPx < FP.minCellPx) want = fp.step * (FP.minCellPx / cellPx);
    else if (cellPx > FP.minCellPx * 2.6 && fp.step > fp.base_step * 1.0001) want = fp.step * (FP.minCellPx / cellPx);
    if (want === null) return;
    const next = niceStep(fp.base_step, want);
    if (Math.abs(next - fp.step) < fp.base_step * 1e-6 || Date.now() - this.fpChangedAt < 900) return;
    this.fpChangedAt = Date.now();
    this.fpStep = next;
    this.load();
  }

  // ------------------------------------------------------------ 标记、对比、热力图、计划线 ----
  markerSig() {
    const s = this.spec;
    return JSON.stringify([s.symbol, s.period, s.markers, s.signal, this.replay?.until, this.bars?.t.length]);
  }

  async loadMarkers(seq) {
    const s = this.spec;
    const kinds = [...s.markers.filter((k) => k !== "signal"), ...(s.signal ? ["signal"] : [])];
    this.markerKey = this.markerSig();
    if (!kinds.length || this.bricks) { this.markerItems = []; this.applyMarkers(); return; }
    try {
      const res = await chartApi.markers({ symbol: s.symbol, period: s.period, kinds: kinds.join(","), strategy: s.signal || undefined,
        count: this.bars ? Math.min(4000, Math.max(10, this.bars.t.length)) : undefined, adjust: s.adjust, until: this.replay?.until });
      if (seq !== this.seq) return;
      this.markerItems = res.items || [];
      this.markerNotes = res.notes || [];
    } catch (e) {
      if (seq !== this.seq) return;
      this.markerItems = [];
      this.markerNotes = [`标记没取到：${e.message}`];
    }
    this.applyMarkers();
  }

  applyMarkers() {
    if (!this.main) return;
    const t = this.t;
    const style = {
      dividend: { position: "belowBar", shape: "circle", color: t.watch, text: "除" },
      note: { position: "aboveBar", shape: "square", color: t.series[0], text: "记" },
      earnings: { position: "aboveBar", shape: "circle", color: t.series[2], text: "财" },
      lockup: { position: "aboveBar", shape: "circle", color: t.series[3], text: "解" },
    };
    const n = this.bars.t.length;
    const list = [];
    this.markerText = new Map();
    for (const it of this.markerItems || []) {
      const i = this.indexOf(it.t);
      if (i === null || i < 0 || i >= n) continue;
      let st = style[it.kind];
      if (it.kind === "signal") {
        const flat = /空仓/.test(it.text);
        st = { position: flat ? "aboveBar" : "belowBar", shape: flat ? "arrowDown" : "arrowUp", color: flat ? t.down : t.up,
               text: flat ? "空仓" : /部分/.test(it.text) ? "部分" : "持有" };
      }
      if (!st) continue;
      list.push({ time: this.bars.t[i], ...st });
      if (!this.markerText.has(i)) this.markerText.set(i, []);
      this.markerText.get(i).push(it.text);
    }
    list.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
    if (!this.markerApi) this.markerApi = L().createSeriesMarkers(this.main, list);
    else this.markerApi.setMarkers(list);
    this.extraNotes = (this.markerNotes || []).filter(Boolean);
    this.paintNotes();
  }

  async loadCompare(seq) {
    for (const s of this.compareSeries) { try { this.chart.removeSeries(s); } catch (e) { /* 图已经换了 */ } }
    this.compareSeries = [];
    this.compareNames = [];
    const s = this.spec;
    if (this.main && !this.bricks) {
      const mode = L().PriceScaleMode;
      this.main.priceScale().applyOptions({ mode: s.compare.length ? mode.Percentage : mode.Normal });
    }
    if (!s.compare.length || this.bricks || !this.chart) { this.placeLegends(); return; }
    try {
      const res = await chartApi.compare({ symbol: s.symbol, period: s.period, count: s.count || undefined, adjust: s.adjust,
        until: this.replay?.until, symbols: s.compare });
      if (seq !== this.seq || !this.chart) return;
      const lc = L();
      res.series.forEach((c, k) => {
        const color = this.t.series[(k + 1) % 8];
        const series = this.chart.addSeries(lc.LineSeries, { color, lineWidth: 2, priceLineVisible: false, lastValueVisible: true,
          crosshairMarkerVisible: false, title: c.name });
        series.setData(c.close.map((v, i) => (isNum(v) && this.bars.t[i] !== undefined ? { time: this.bars.t[i], value: v } : { time: this.bars.t[i] }))
          .filter((x) => x.time !== undefined));
        this.compareSeries.push(series);
        this.compareNames.push({ symbol: c.symbol, name: c.name, color, close: c.close });
      });
      if (res.errors?.length) this.host.say(res.errors.map((e) => `${e.symbol}：${e.error}`).join("；"));
    } catch (e) {
      if (seq === this.seq) this.host.say(`对比没取到：${e.message}`);
    }
    this.placeLegends();
  }

  async loadHeatmap(seq) {
    const s = this.spec;
    if (!s.heatmap || this.bricks) { this.heatRaw = null; this.heat = null; this.layers.heatmap.redraw(); return; }
    try {
      if (isCrypto(s.symbol) && !s.sample && this.host.app.has("market") && await this.loadBooks(seq)) {
        this.layers.heatmap.redraw();
        return;
      }
      const res = await chartApi.heatmap({ symbol: s.symbol, period: s.period, count: this.bars?.t.length || undefined,
        sample: s.sample ? "true" : undefined, until: this.replay?.until });
      if (seq !== this.seq) return;
      if (!res.available) {
        this.heatRaw = null;
        this.heat = null;
        this.extraNotes = [...this.extraNotes.filter((x) => !x.startsWith("热力图")), `热力图：${res.reason}`];
        this.paintNotes();
      } else {
        this.heatRaw = res.snapshots;
        this.rebuildHeat();
      }
    } catch (e) {
      if (seq === this.seq) this.host.say(`热力图没取到：${e.message}`);
    }
    this.layers.heatmap.redraw();
  }

  /** 加密货币的热力图：用行情模块录的盘口快照（币安深度前 50 档，每分钟一张）。模块之间不互相 import，由页面直接取
   *  （和足迹图转发录到的分笔一样）。取够这一段 K 线要的张数，最多一天。行情模块回了错返回 false，走图表后端那条路。 */
  async loadBooks(seq) {
    const s = this.spec;
    const per = MARKET_PERIOD[s.period] || BOOK_MAX;
    const count = Math.max(1, Math.min(BOOK_MAX, (this.bars?.t.length || 200) * per));
    let res;
    try {
      res = await chartApi.recordedBooks({ symbol: s.symbol, count, end: untilSeconds(this.replay?.until, s.period, true) });
    } catch (e) {
      return false;
    }
    if (seq !== this.seq) return true;
    const snaps = booksToSnaps(res.items, this.bars, s.period);
    const notes = this.extraNotes.filter((x) => !x.startsWith("热力图"));
    if (!snaps.length) {
      this.heatRaw = null;
      this.heat = null;
      notes.push(res.items?.length ? "热力图：录到的盘口快照不在这一段 K 线里"
        : "热力图：这个交易对还没录到盘口快照（在「看板 → 数据源」里录它，「加密货币连盘口一起录」要开着）");
    } else {
      this.heatRaw = snaps;
      this.rebuildHeat();
      const every = Math.round((res.every || 60) / 60);
      notes.push(`热力图：行情模块录的币安盘口，前 ${res.levels} 档、${every > 1 ? `每 ${every} 分钟` : "每分钟"}一张，`
        + `${utcStamp(res.items[0].ts)}起，之前的 K 线没有`);
    }
    this.extraNotes = notes;
    this.paintNotes();
    return true;
  }

  rebuildHeat() {
    if (!this.heatRaw || !this.bars) return;
    const g = this.geo();
    const keys = this.bars.d;
    const exact = new Map(keys.map((k, i) => [k, i]));
    this.heat = heatColumns(this.heatRaw, (k) => (exact.has(k) ? exact.get(k) : this.indexOf(k)), g ? g.spacing : 6);
    this.layers.heatmap.redraw();
  }

  async loadPa(seq) {
    if (this.paLines) { this.paLines.dispose(); this.paLines = null; }
    const s = this.spec;
    if (!s.pa || !this.host.app.has("pa") || !this.main) return;
    try {
      const rec = await chartApi.paLatest(s.symbol);
      if (seq !== this.seq || !this.main) return;
      const r = rec && (rec.result || rec);
      const p = r && (r.plan || r.draft);
      if (!p) { this.host.say("这只股票还没有价格行为的计划（在「价格行为」页分析一次才有）"); return; }
      const draft = !r.plan;
      const plan = [["entry", p.entry, "入场"], ["stop", p.stop_loss, "止损"], ["target", p.take_profit, "止盈"]]
        .filter(([, price]) => isNum(price) && price > 0)
        .map(([kind, price, label]) => ({ kind, price, draft, label: `${draft ? "草案" : "计划"}·${label}` }));
      this.paLines = levelLines({ chart: this.chart, candles: this.main }, this.chartEl, { plan });
    } catch (e) {
      if (seq === this.seq) this.host.say(`价格行为的计划没取到：${e.message}`);
    }
  }

  // ------------------------------------------------------------ 其他 ----
  showMsg(text, retry) {
    this.msg.hidden = false;
    fill(this.msg, h("p", {}, text), retry ? h("button", { class: "btn btn-small", type: "button", onClick: retry }, "重试") : null);
  }

  hideMsg() { this.msg.hidden = true; fill(this.msg); }

  /** 截图：图表库画好的那几层（含窗格里的画线、足迹图）拼成一张。 */
  snapshot() {
    return this.chart ? this.chart.takeScreenshot(true) : null;
  }

  retheme() {
    if (!this.data) return;
    this.build();
    this.applyMarkers();
    this.loadCompare(this.seq);
    this.loadPa(this.seq);
    this.paintHead();
    requestAnimationFrame(() => this.placeLegends());
  }

  dispose() {
    this.seq += 1;
    clearTimeout(this.fpTimer);
    clearTimeout(this.heatTimer);
    clearTimeout(this.vpTimer);
    this.destroyChart();
  }
}

export { Layer };
