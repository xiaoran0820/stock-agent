// 图表（基于 TradingView Lightweight Charts）。颜色全部取自 app.css 的令牌（Talyx 的图表色：灰度的网格和十字线、
// 数据色 series-1~5），深浅主题各自一套；涨跌色跟着设置里的「红涨绿跌 / 绿涨红跌」走。
//
// 编码约定：
// · K 线：阳线空心、阴线实心（颜色之外的第二重区分）；成交量在下方独立窗格，不与价格共用纵轴
// · 均线：MA5 用数据色 1（蓝），MA20 / MA60 用中性灰（实线 / 虚线）——红绿留给涨跌，线条不与之抢颜色
// · 净值图：策略是数据色 1 的实线，买入持有是灰线；回撤在独立窗格，用中性色（红色在这里表示"涨"，不能拿来表示亏损）
// · 多策略对比：按固定顺序取色，最多 8 种，超出的用灰色并靠图例和表格区分
// · 坐标轴的字用第二级文字色（第三级在面板上只有 3.75:1，轴上的价格是要读的）；数字用等宽字体

import { fmtBig, reducedMotion } from "./ui.js";

const L = () => window.LightweightCharts;

/** 图表要用的颜色。container 给了的话，底色取它所在的那块面板的底色（行情详情是面板、对话里的卡片是卡片色），
 *  空心阳线的"空心"就是这个底色，要和外面一样才看得出是空的。 */
export function tokens(container) {
  const cs = getComputedStyle(document.documentElement);
  const g = (name) => cs.getPropertyValue(name).trim();
  return {
    surface: surfaceOf(container) || g("--panel"), ink: g("--text"), ink2: g("--text-2"), ink3: g("--text-3"),
    line: g("--line-2"), grid: g("--chart-grid"), up: g("--up"), down: g("--down"),
    crosshair: g("--chart-crosshair"), reference: g("--chart-reference"),
    n1: g("--text-2"), n2: g("--text-3"), fontUi: g("--font-mono"),
    series: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => g(`--series-${i}`)),
    order: [1, 2, 3, 4].map((i) => g(`--chart-order-${i}`)),
  };
}

/** 往上找第一个不透明的底色（rgb(...)，或者不透明度不为 0 的 rgba(...)）。还没放进页面时找不到，返回 null。 */
function surfaceOf(el) {
  for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
    const bg = getComputedStyle(n).backgroundColor;
    if (bg && bg !== "transparent" && !/^rgba\(.*,\s*0\)$/.test(bg)) return bg;
  }
  return null;
}

export function alpha(hex, a) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return hex;
  const n = parseInt(m[1], 16);
  return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}

function baseOptions(t, extra = {}) {
  const lc = L();
  return {
    autoSize: true,
    layout: {
      background: { type: lc.ColorType.Solid, color: t.surface },
      // 不在图上放 TradingView 的 logo：它压在左下角的 K 线和成交量上，挡视线。图表库的 README 要求在用户看得到的页面上
      // 放 NOTICE 里的署名和 tradingview.com 的链接，logo 只是满足要求的一种办法；这里改放在「设置 → 关于」（settings.js）
      textColor: t.ink2, fontSize: 11, fontFamily: t.fontUi, attributionLogo: false,
      panes: { separatorColor: t.line, separatorHoverColor: t.line, enableResize: false },
    },
    grid: { vertLines: { visible: false }, horzLines: { color: t.grid, style: lc.LineStyle.Solid } },
    rightPriceScale: { borderVisible: false },
    // 左右两头都锁住：拖到第一根 / 最后一根 K 线就停，缩小也最多缩到正好放下全部 K 线。
    // 不锁右边的话，图表库允许一直拖到只剩两根 K 线，右边全是空白（fixRightEdge 时右侧留白固定为 0）
    timeScale: { borderColor: t.line, minBarSpacing: 1.2, fixLeftEdge: true, fixRightEdge: true },
    // 十字线：Talyx 的 chart-crosshair（第三级文字色）；轴上的标签垫同一个颜色，字由图表库按底色挑黑或白
    crosshair: {
      mode: lc.CrosshairMode.Normal,
      vertLine: { color: t.crosshair, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.crosshair },
      horzLine: { color: t.crosshair, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.crosshair },
    },
    localization: { locale: "zh-CN", dateFormat: "yyyy-MM-dd" },
    // 滚轮和上下滑动留给页面滚动；图表用左右拖动平移、双指或拖动时间轴缩放
    // （K 线图另外可以按住 Ctrl / ⌘ 滚动缩放，还有缩放按钮，见下面的 boundedZoom）
    handleScroll: { vertTouchDrag: false, mouseWheel: false },
    handleScale: { mouseWheel: false, axisPressedMouseMove: { time: true, price: false } },
    ...extra,
  };
}

function movingAverage(values, n) {
  const out = new Array(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= n) sum -= values[i - n];
    if (i >= n - 1) out[i] = sum / n;
  }
  return out;
}

export const MA_SPEC = [
  { n: 5, key: "ma5", label: "MA5", color: (t) => t.series[0], dash: false },
  { n: 20, key: "ma20", label: "MA20", color: (t) => t.n1, dash: false },
  { n: 60, key: "ma60", label: "MA60", color: (t) => t.n2, dash: true },
];

/** 分钟 K 的时刻（"YYYY-MM-DD HH:MM"，当地时间）⇄ 图表库的时间。图表库不认时区、一律按 UTC 显示，所以把当地的年月日时分
 *  当成 UTC 算成秒（"假的 UTC"），横轴和十字线上显示的就是当地的时刻。 */
export function localStamp(label) {
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(String(label));
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) / 1000 : NaN;
}
export function stampLabel(sec) {
  return new Date(sec * 1000).toISOString().slice(0, 16).replace("T", " ");
}

/** K 线图。bars: [[date, open, high, low, close, volume], ...]；onReadout(info) 在十字线移动时回调。
 *  include：() => [价格]，纵轴自动缩放时把这些价格也放进来（价格行为页的入场、止损、止盈线离现价远时也看得到）。
 *  intraday：分钟 K，bars 的第一项是 localStamp 算出来的秒；横轴显示时分，十字线和读数里的时刻写成 "YYYY-MM-DD HH:MM"。
 *  返回 { destroy, chart, zoom, candles, digits }：candles 是 K 线那个系列，画价位线（levelLines）用。 */
export function klineChart(container, { bars, visible = 100, onReadout, volume = true, include = null, intraday = false }) {
  const lc = L();
  const t = tokens(container);
  const chart = lc.createChart(container, baseOptions(t));
  if (intraday) chart.applyOptions({ timeScale: { timeVisible: true, secondsVisible: false }, localization: { timeFormatter: stampLabel } });
  const closes = bars.map((b) => b[4]);
  const digits = closes.length && closes[closes.length - 1] < 20 ? 3 : 2;   // 低价股、ETF 需要 3 位小数
  const priceFormat = { type: "price", precision: digits, minMove: 1 / 10 ** digits };

  const candles = chart.addSeries(lc.CandlestickSeries, {
    upColor: t.surface, downColor: t.down, borderVisible: true,
    borderUpColor: t.up, borderDownColor: t.down, wickUpColor: t.up, wickDownColor: t.down,
    priceLineVisible: false, priceFormat,
    autoscaleInfoProvider: include ? (base) => {
      const r = base();
      const extra = include().filter((p) => Number.isFinite(p) && p > 0);
      if (!r || !extra.length) return r;
      return { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, ...extra), maxValue: Math.max(r.priceRange.maxValue, ...extra) } };
    } : undefined,
  });
  candles.setData(bars.map((b) => ({ time: b[0], open: b[1], high: b[2], low: b[3], close: b[4] })));

  const mas = MA_SPEC.map((spec) => {
    const values = movingAverage(closes, spec.n);
    const series = chart.addSeries(lc.LineSeries, {
      color: spec.color(t), lineWidth: 1, lineStyle: spec.dash ? lc.LineStyle.Dashed : lc.LineStyle.Solid,
      priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, priceFormat,
    });
    series.setData(bars.map((b, i) => (values[i] === null ? { time: b[0] } : { time: b[0], value: values[i] })));
    return { ...spec, values };
  });

  if (volume) {
    const vol = chart.addSeries(lc.HistogramSeries, {
      priceLineVisible: false, lastValueVisible: false,
      priceFormat: { type: "custom", minMove: 1, formatter: (v) => fmtBig(v, v >= 1e8 ? 1 : 0) },
    }, 1);
    vol.setData(bars.map((b) => ({ time: b[0], value: b[5], color: alpha(b[4] >= b[1] ? t.up : t.down, 0.55) })));
    const panes = chart.panes();
    panes[0].setStretchFactor(4);
    if (panes[1]) panes[1].setStretchFactor(1);
  }

  const n = bars.length;
  chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - visible) - 0.5, to: n - 0.5 });   // 最后一根贴着右边
  const zoom = boundedZoom(chart, n);           // 放不下 visible 根时（窄的图），按最窄 4 像素一根，少放几根

  const indexOf = new Map(bars.map((b, i) => [b[0], i]));
  const info = (i) => {
    const b = bars[i];
    const prev = i > 0 ? bars[i - 1][4] : null;
    return {
      date: intraday ? stampLabel(b[0]) : b[0], open: b[1], high: b[2], low: b[3], close: b[4], volume: b[5], digits,
      changePct: prev ? (b[4] / prev - 1) * 100 : null,
      ma: Object.fromEntries(mas.map((m) => [m.key, m.values[i]])),
    };
  };
  if (onReadout && n) {
    onReadout(info(n - 1), false);
    chart.subscribeCrosshairMove((param) => {
      const i = param.time !== undefined ? indexOf.get(param.time) : undefined;
      onReadout(info(i === undefined ? n - 1 : i), i !== undefined);
    });
  }
  return { destroy: () => { zoom.dispose(); chart.remove(); }, chart, zoom, candles, digits };
}

// ------------------------------------------------------------- 价位线 ----
// 价格行为页（js/pa/）在 K 线上画两种横线：
// · 关键位（前高、前低、整数关口、均线）：第三级文字色的细虚线，名字写在图的左边（标签用 --chart-legend 的半透明底，
//   压在早先的 K 线上也读得出）。几条挨得近时，标签上下推开、不叠在一起（间隔至少 LABEL_GAP），线还在原来的价位。
//   不在纵轴上放价格标签：关键位常有十几条，纵轴上的标签会叠成一摞；价格在页面右边的关键位表里。
// · 计划线（入场、止损、止盈）：Talyx 的挂单线颜色 --chart-order-1 / 2 / 4（蓝、紫、黄），不和涨跌的红绿撞；
//   纵轴上标价格和名字（图表库的 price line）。成立的计划画实线，草案（没成立，只有「极度激进」给）画虚线。
// 标签的位置跟着图走：拖动、缩放（可见范围变了）、图的大小变了、纵轴重新缩放以后，下一帧按新的坐标重排。
const LABEL_GAP = 15;           // 两个标签的最小间隔：标签高 14（11px 字 + 上下各 1.5）再留 1

/** 在 K 线图上画价位线。handle：klineChart 的返回值；levels：[{ price, label }]；plan：[{ price, kind: "entry" | "stop" | "target",
 *  label, draft }]。返回 { dispose() }。 */
export function levelLines(handle, container, { levels = [], plan = [] }) {
  const lc = L();
  const t = tokens(container);
  const { chart, candles } = handle;
  const color = { entry: t.order[0], stop: t.order[1], target: t.order[3] };
  const lines = [
    ...levels.map((lv) => candles.createPriceLine({ price: lv.price, color: t.ink3, lineWidth: 1, lineStyle: lc.LineStyle.Dashed,
                                                   axisLabelVisible: false, title: "" })),
    ...plan.map((p) => candles.createPriceLine({ price: p.price, color: color[p.kind], lineWidth: p.draft ? 1 : 2,
                                                lineStyle: p.draft ? lc.LineStyle.Dashed : lc.LineStyle.Solid,
                                                axisLabelVisible: true, title: p.label })),
  ];

  const layer = document.createElement("div");
  layer.className = "level-labels";
  layer.setAttribute("aria-hidden", "true");       // 同样的内容在关键位表里，读屏念那张表
  const tags = levels.map((lv) => {
    const tag = document.createElement("span");
    tag.textContent = lv.label;
    layer.append(tag);
    return tag;
  });
  container.style.position = "relative";
  container.append(layer);

  let raf = 0;
  let disposed = false;
  const place = () => {
    raf = 0;
    if (disposed) return;
    const paneH = chart.panes()[0] ? chart.panes()[0].getHeight() : container.clientHeight;
    const items = levels.map((lv, i) => ({ i, y: candles.priceToCoordinate(lv.price) }))
      .filter((it) => it.y !== null && it.y >= 0 && it.y <= paneH)
      .sort((a, b) => a.y - b.y);
    tags.forEach((tag) => { tag.hidden = true; });
    // 从上往下排：每个标签的中线放在自己的价位上，和上一个挨得太近就往下推；推出了窗格的不放（线还在）
    let prev = -Infinity;
    for (const it of items) {
      const y = Math.max(it.y, prev + LABEL_GAP);
      if (y > paneH - LABEL_GAP / 2) continue;
      prev = y;
      const tag = tags[it.i];
      tag.hidden = false;
      tag.style.transform = `translateY(${Math.round(y - LABEL_GAP / 2)}px)`;
    }
  };
  const schedule = () => { if (!raf && !disposed) raf = requestAnimationFrame(() => requestAnimationFrame(place)); };   // 等图表库这一帧排完版
  chart.timeScale().subscribeVisibleLogicalRangeChange(schedule);
  chart.timeScale().subscribeSizeChange(schedule);
  const ro = "ResizeObserver" in window ? new ResizeObserver(schedule) : null;
  if (ro) ro.observe(container);
  schedule();
  return {
    dispose() {
      disposed = true;
      cancelAnimationFrame(raf);
      if (ro) ro.disconnect();
      try {
        chart.timeScale().unsubscribeVisibleLogicalRangeChange(schedule);
        chart.timeScale().unsubscribeSizeChange(schedule);
        for (const l of lines) candles.removePriceLine(l);
      } catch (e) { /* 图已经拆了 */ }
      layer.remove();
    },
  };
}

// --------------------------------------------------------------- K 线缩放 ----
// 电脑上：缩放按钮（cards.js 的 K 线面板）、按住 Ctrl（Mac 上 ⌘）滚动滚轮、触控板双指捏合、拖动底下的时间轴；
// 手机上双指捏合。不按键的滚轮照旧滚动页面：行情页本身要上下滚，图表不能把滚轮吞掉。网页里嵌地图也是这个做法，
// Google 地图把它叫 cooperative 手势（gestureHandling: "cooperative"：滚轮滚页面，按住 Ctrl / ⌘ 滚轮才缩放地图）。
//
// 上下限：
// · 每根最窄 4 像素。图表库画 K 线时，间距在 2.5～4 像素之间一律画 3 像素宽，再窄就只剩 1～2 像素的竖线。
//   4 像素 = 3 像素的 K 线加 1 像素空隙：空心阳线还看得出是空心的，相邻两根也不会粘在一起。
//   图表库在左右两头都锁住时不认 minBarSpacing（直接用"宽度 ÷ 根数"），所以这个下限由这里自己守。
//   K 线少、每根宽过 4 像素就能全部放下的，缩到正好全部放下为止。
// · 最多放大到只剩 20 根：放到最大时，屏幕上至少还有一段 MA20 那么长的行情（日 K 约一个月），均线和形态才看得出来。
//   图表库默认能放大到只剩两根。不到 20 根的，以正好铺满为限。
// 步长：按钮一下 1.5 倍，从最小到最大四到六下（看图有多宽）；滚轮一格 10%，和图表库自带的滚轮缩放一样；
// 双指捏合跟着手指走（见下面的 PINCH）。
export const ZOOM = { minSpacing: 4, minBars: 20, step: 1.5 };
const SPRING = 25;      // 按钮缩放的弹簧（临界阻尼，ω = 25/s）：约 190 ms 走完 95%，在 app.css 的 --thumb（180ms）这一档

// Chromium、Firefox 把触控板双指捏合报成"按着 Ctrl 的滚轮"，可手并没有按 Ctrl。记下 Ctrl 是不是真按着，好分开：
// 真按着 Ctrl / ⌘ 滚滚轮，每 100 像素 10%；捏合时 Chromium 报的增量是 −100 × ln(缩放比)，照它换算就跟着手指走。
// 两种都按增量成比例算、不设单次上限：浏览器忙的时候会把排队的滚轮事件并成一个、增量相加，截掉就丢了
let ctrlHeld = false;
for (const type of ["keydown", "keyup"]) window.addEventListener(type, (e) => { ctrlHeld = e.ctrlKey; }, true);
window.addEventListener("blur", () => { ctrlHeld = false; });
const WHEEL_NOTCH = Math.log(1.1) / 100;      // 滚轮：每 100 像素 10%，和图表库自带的滚轮缩放一样
const PINCH = 1 / 100;                         // 捏合

/** 给 K 线图加上有上下限的缩放。count：K 线根数。返回 {step(dir), onChange(fn), dispose()}，dir 为 1 放大、-1 缩小；
 *  onChange(fn) 在能不能再放大 / 缩小变了的时候回调 fn({canIn, canOut, allVisible, few})，登记时先回调一次。
 *  allVisible：缩到最小时全部 K 线都在屏幕上；few：一共不到 20 根，铺满就是最大。 */
function boundedZoom(chart, count) {
  if (!count) return { step() {}, onChange() {}, dispose() {} };
  const ts = chart.timeScale();
  const el = chart.chartElement();
  const spacing = () => ts.options().barSpacing;           // 当前每根 K 线占的宽度（像素），缩放时跟着变
  const limits = () => {
    const w = ts.width();
    return { min: Math.max(ZOOM.minSpacing, w / count), max: w / Math.min(ZOOM.minBars, count) };
  };

  const listeners = new Set();
  let last = "";
  const report = () => {
    const w = ts.width();
    if (!w) return;
    const { min, max } = limits();
    const s = spacing();
    const state = { canIn: s < max - 0.01, canOut: s > min + 0.01, allVisible: w / count >= ZOOM.minSpacing,
                    few: count <= ZOOM.minBars };
    const key = JSON.stringify(state);
    if (key === last) return;
    last = key;
    listeners.forEach((fn) => fn(state));
  };
  // 双指捏合、拖时间轴是图表库自己在缩放，缩过了头就拉回来（排在下一帧画之前，看不到越界的那一帧）。
  // 不用图表库的 maxBarSpacing：设它时图表库会把当时的间距重新排进队列，压掉还没生效的可见范围（开场那 120 根）。
  // 拉回要等图表库这一轮跑完（微任务）：可见范围变了的回调可能是它在画这一帧、应用别的改动时发出来的，这时排进去的
  // 改动会被它当场合并，而合并后它这一帧原有的改动排在后面、又套一遍，把拉回盖掉（手机上开场的 70 根就盖掉过）
  let queued = false, disposed = false;
  const enforce = () => {
    if (queued) return;
    queued = true;
    queueMicrotask(() => {
      queued = false;
      if (disposed || !ts.width()) return;                  // 图已经拆了，或者还没排版、量不到宽度
      const { min, max } = limits();
      const s = spacing();
      if (s < min - 1e-3 || s > max + 1e-3) ts.applyOptions({ barSpacing: Math.min(max, Math.max(min, s)) });
      report();
    });
  };

  // 把间距改成 next（夹在上下限之间），x 处的那根 K 线留在原地，同图表库自己的滚轮缩放；不给 x 就是右边不动。
  // 图表库的公开接口改间距、改滚动位置，要等下一帧画之前才生效，改完马上读回来还是旧的；同一帧里接连来的
  // 滚轮、捏合事件要接着上一个的结果算，所以记下还没生效的值（pending），这一帧画完再以图表库的为准。
  // 锚点用图表库的坐标换算：第 i 根在 宽 − (基准 + 右侧留白 − i + 0.5) × 间距 − 1，换间距时让 x 处的 i 不变，
  // 右侧留白就要加上 (宽 − 1 − x) × (1 ÷ 新间距 − 1 ÷ 旧间距)
  let pending = null;
  const current = () => pending || { s: spacing(), offset: ts.scrollPosition() };
  function zoomTo(next, x) {
    const { min, max } = limits();
    const cur = current();
    next = Math.min(max, Math.max(min, next));
    if (Math.abs(next - cur.s) < 1e-4) return;
    const offset = x === undefined ? cur.offset : cur.offset + (ts.width() - 1 - x) * (1 / next - 1 / cur.s);
    ts.applyOptions({ barSpacing: next });
    if (offset !== cur.offset) ts.scrollToPosition(offset, false);
    if (!pending) requestAnimationFrame(() => { pending = null; });   // 排在图表库这一帧的重画后面
    pending = { s: next, offset };
  }

  // 按钮：在对数刻度上用临界阻尼的弹簧走过去（不回弹，免得冲过上下限）。没走完又点，就从当时的位置和速度
  // 接着走向新的终点，所以连点两下是两步
  let raf = 0, goal = 0, pos = 0, vel = 0, prev = 0;
  const stop = () => { cancelAnimationFrame(raf); raf = 0; vel = 0; };
  function frame(now) {
    const dt = Math.max(0, Math.min(0.05, (now - prev) / 1000));
    prev = now;
    const d = pos - goal, c = vel + SPRING * d, e = Math.exp(-SPRING * dt);
    pos = goal + (d + c * dt) * e;
    vel = (vel - SPRING * c * dt) * e;
    const done = Math.abs(pos - goal) < 1e-3 && Math.abs(vel) < 0.05;
    zoomTo(Math.exp(done ? goal : pos));
    if (done) stop(); else raf = requestAnimationFrame(frame);
  }
  function step(dir) {
    const { min, max } = limits();
    const target = Math.min(max, Math.max(min, (raf ? Math.exp(goal) : current().s) * ZOOM.step ** dir));
    if (reducedMotion()) { stop(); zoomTo(target); return; }
    goal = Math.log(target);
    if (raf) return;                                         // 弹簧在走：只换终点
    pos = Math.log(current().s);
    prev = performance.now();
    raf = requestAnimationFrame(frame);
  }

  // 按住 Ctrl / ⌘ 的滚轮，以及 Chrome、Edge、Firefox 把触控板双指捏合也报成按着 Ctrl 的滚轮
  const at = (clientX) => Math.min(ts.width() - 1, Math.max(0, clientX - el.getBoundingClientRect().left));
  let pinching = false, scale = 1, touches = 0, pointerX;
  el.addEventListener("wheel", (e) => {
    if (!(e.ctrlKey || e.metaKey) || pinching) return;     // 不按键的滚轮留给页面滚动
    e.preventDefault();                                     // 也挡住浏览器自己的整页缩放
    stop();
    const px = e.deltaY * (e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? 120 : 1);   // 一行算 32、一页算 120，同图表库
    // 捏合：按着 Ctrl 而手没按 Ctrl。单个事件增量到了 50（一下缩放 65%）的不会是捏合，是没收到按键的鼠标滚轮
    const pinch = e.ctrlKey && !e.metaKey && !ctrlHeld && Math.abs(px) < 50;
    zoomTo(current().s * Math.exp(-px * (pinch ? PINCH : WHEEL_NOTCH)), at(e.clientX));
  }, { passive: false });
  // Safari 和 Mac 版窗口（WKWebView）的触控板捏合是 gesture 事件。iPhone、iPad 上双指在屏幕上捏合也会发它，
  // 那种由图表库按触摸处理，这里跳过（有手指按在屏幕上就不管）
  el.addEventListener("gesturestart", (e) => {
    if (touches) return;
    e.preventDefault();
    stop();
    pinching = true;
    scale = 1;
  }, { passive: false });
  el.addEventListener("gesturechange", (e) => {
    if (!pinching) return;
    e.preventDefault();
    const x = typeof e.clientX === "number" ? at(e.clientX) : pointerX;
    zoomTo(current().s * (e.scale / scale), x);
    scale = e.scale;
  }, { passive: false });
  el.addEventListener("gestureend", (e) => {
    if (pinching) e.preventDefault();
    pinching = false;
  }, { passive: false });
  const onTouch = (e) => { touches = e.touches.length; if (touches) stop(); };
  for (const type of ["touchstart", "touchend", "touchcancel"]) el.addEventListener(type, onTouch, { passive: true });
  el.addEventListener("pointermove", (e) => { pointerX = at(e.clientX); }, { passive: true });
  el.addEventListener("pointerdown", stop, { passive: true });   // 开始拖动、捏合时，按钮的动画让路

  ts.subscribeSizeChange(enforce);                          // 图变窄时上限（宽 ÷ 20）跟着变小
  ts.subscribeVisibleLogicalRangeChange(enforce);
  enforce();
  return {
    step,
    onChange(fn) { listeners.add(fn); last = ""; report(); },
    dispose() { disposed = true; stop(); listeners.clear(); },
  };
}

const moneyFormat = { type: "custom", minMove: 0.01, formatter: (v) => fmtBig(v, Math.abs(v) >= 1e8 ? 2 : 1) };
const pctFormat = { type: "custom", minMove: 0.01, formatter: (v) => `${v.toFixed(Math.abs(v) >= 100 ? 0 : 1)}%` };

/** 回测净值图：策略 vs 买入持有 + 买卖点；下方窗格是回撤。 */
export function equityChart(container, { series, fills = [], onReadout, drawdown = true, initial }) {
  const lc = L();
  const t = tokens(container);
  const chart = lc.createChart(container, baseOptions(t, { timeScale: { borderColor: t.line, rightOffset: 1, minBarSpacing: 0.05, fixLeftEdge: true, fixRightEdge: true } }));
  const { dates, equity, benchmark, drawdown_pct: dd } = series;

  const bench = chart.addSeries(lc.LineSeries, {
    color: t.n2, lineWidth: 2, priceLineVisible: false, title: "买入持有", priceFormat: moneyFormat,
    crosshairMarkerRadius: 4, crosshairMarkerBorderColor: t.surface, crosshairMarkerBorderWidth: 2,
  });
  bench.setData(dates.map((d, i) => ({ time: d, value: benchmark[i] })));
  const strat = chart.addSeries(lc.LineSeries, {
    color: t.series[0], lineWidth: 2, priceLineVisible: false, title: "策略", priceFormat: moneyFormat,
    crosshairMarkerRadius: 4, crosshairMarkerBorderColor: t.surface, crosshairMarkerBorderWidth: 2,
  });
  strat.setData(dates.map((d, i) => ({ time: d, value: equity[i] })));

  if (fills.length && fills.length <= 80) {          // 交易太多时只看表格，标记会糊成一片
    const withText = fills.length <= 24;
    lc.createSeriesMarkers(strat, fills.map((f) => f.side === "buy"
      ? { time: f.date, position: "belowBar", shape: "arrowUp", color: t.up, text: withText ? "买" : undefined, size: 1 }
      : { time: f.date, position: "aboveBar", shape: "arrowDown", color: t.down, text: withText ? "卖" : undefined, size: 1 }));
  }

  if (drawdown && dd) {
    const area = chart.addSeries(lc.AreaSeries, {
      lineColor: t.n1, lineWidth: 1, topColor: alpha(t.n1, 0.04), bottomColor: alpha(t.n1, 0.22),
      priceLineVisible: false, lastValueVisible: false, priceFormat: pctFormat, crosshairMarkerVisible: false,
    }, 1);
    area.setData(dates.map((d, i) => ({ time: d, value: dd[i] })));
    const panes = chart.panes();
    panes[0].setStretchFactor(3);
    if (panes[1]) panes[1].setStretchFactor(1);
  }
  chart.timeScale().fitContent();

  const indexOf = new Map(dates.map((d, i) => [d, i]));
  const base = initial || equity[0];
  const info = (i) => ({
    date: dates[i], equity: equity[i], benchmark: benchmark[i], drawdown: dd ? dd[i] : null,
    returnPct: (equity[i] / base - 1) * 100, benchmarkPct: (benchmark[i] / base - 1) * 100,
  });
  if (onReadout && dates.length) {
    onReadout(info(dates.length - 1), false);
    chart.subscribeCrosshairMove((param) => {
      const i = param.time !== undefined ? indexOf.get(param.time) : undefined;
      onReadout(info(i === undefined ? dates.length - 1 : i), i !== undefined);
    });
  }
  return { destroy: () => chart.remove(), chart };
}

/** 强化学习的学习曲线：横轴是训练轮数，纵轴是累计收益率（%）。
 *  训练期收益常常是测试期的几十倍，挤在一根纵轴上会把测试期压成一条直线，所以分上下两个窗格、
 *  共用横轴和十字线：上面训练期（灰色虚线），下面测试期（主色实线），各自从 0% 画一条细点线作参照。 */
export function learningChart(container, { episodes, train, test, onReadout }) {
  const lc = L();
  const t = tokens(container);
  const chart = lc.createChart(container, baseOptions(t, {
    timeScale: { borderColor: t.line, rightOffset: 1, minBarSpacing: 0.5, fixLeftEdge: true, fixRightEdge: true,
                 tickMarkFormatter: (time) => String(time) },
    localization: { locale: "zh-CN", timeFormatter: (time) => `第 ${time} 轮` },
  }));
  const marker = { crosshairMarkerRadius: 4, crosshairMarkerBorderColor: t.surface, crosshairMarkerBorderWidth: 2 };
  const zero = { price: 0, color: t.reference, lineWidth: 1, lineStyle: lc.LineStyle.Dotted, axisLabelVisible: false };
  const trainLine = chart.addSeries(lc.LineSeries, {
    color: t.n2, lineWidth: 2, lineStyle: lc.LineStyle.Dashed, priceLineVisible: false, title: "训练期",
    priceFormat: pctFormat, ...marker,
  });
  trainLine.setData(episodes.map((e, i) => ({ time: e, value: train[i] })));
  trainLine.createPriceLine(zero);
  const testLine = chart.addSeries(lc.LineSeries, {
    color: t.series[0], lineWidth: 2, priceLineVisible: false, title: "测试期", priceFormat: pctFormat, ...marker,
  }, 1);
  testLine.setData(episodes.map((e, i) => ({ time: e, value: test[i] })));
  testLine.createPriceLine(zero);
  const panes = chart.panes();
  panes[0].setStretchFactor(1);
  if (panes[1]) panes[1].setStretchFactor(1);
  chart.timeScale().fitContent();
  const indexOf = new Map(episodes.map((e, i) => [e, i]));
  if (onReadout && episodes.length) {
    const emit = (i) => onReadout({ episode: episodes[i], train: train[i], test: test[i] });
    emit(episodes.length - 1);
    chart.subscribeCrosshairMove((param) => {
      const i = param.time !== undefined ? indexOf.get(param.time) : undefined;
      emit(i === undefined ? episodes.length - 1 : i);
    });
  }
  return { destroy: () => chart.remove(), chart };
}

/** 对比图里每条曲线的颜色和线型：基准灰色虚线，其余按固定顺序取色。 */
export function curveStyles(curves) {
  const t = tokens();
  let k = 0;
  return curves.map((c) => {
    if (c.benchmark) return { color: t.n2, dash: true };
    const style = { color: k < 8 ? t.series[k] : t.n1, dash: false };
    k += 1;
    return style;
  });
}

/** 多策略对比：纵轴是累计收益率（%），所有曲线同一条轴。 */
export function compareChart(container, { dates, curves, onReadout }) {
  const lc = L();
  const t = tokens(container);
  const chart = lc.createChart(container, baseOptions(t, { timeScale: { borderColor: t.line, rightOffset: 1, minBarSpacing: 0.05, fixLeftEdge: true, fixRightEdge: true } }));
  const styles = curveStyles(curves);
  const pct = curves.map((c) => c.values.map((v) => (v - 1) * 100));
  curves.forEach((c, k) => {
    const s = chart.addSeries(lc.LineSeries, {
      color: styles[k].color, lineWidth: 2, lineStyle: styles[k].dash ? lc.LineStyle.Dashed : lc.LineStyle.Solid,
      priceLineVisible: false, lastValueVisible: curves.length <= 4, priceFormat: pctFormat,
      crosshairMarkerRadius: 4, crosshairMarkerBorderColor: t.surface, crosshairMarkerBorderWidth: 2,
    });
    s.setData(dates.map((d, i) => ({ time: d, value: pct[k][i] })));
  });
  chart.timeScale().fitContent();
  const indexOf = new Map(dates.map((d, i) => [d, i]));
  if (onReadout && dates.length) {
    const emit = (i, hovering) => onReadout({ date: dates[i], values: pct.map((p) => p[i]) }, hovering);
    emit(dates.length - 1, false);
    chart.subscribeCrosshairMove((param) => {
      const i = param.time !== undefined ? indexOf.get(param.time) : undefined;
      emit(i === undefined ? dates.length - 1 : i, i !== undefined);
    });
  }
  return { destroy: () => chart.remove(), chart, styles };
}
