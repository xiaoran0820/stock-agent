// 图表（基于 TradingView Lightweight Charts）。颜色全部取自 CSS 变量，深浅主题各自一套。
//
// 编码约定：
// · K 线：阳线空心、阴线实心（颜色之外的第二重区分）；成交量在下方独立窗格，不与价格共用纵轴
// · 均线：MA5 用蓝色，MA20 / MA60 用中性灰（实线 / 虚线）——红绿留给涨跌，线条不与之抢颜色
// · 净值图：策略是蓝色实线，买入持有是灰线；回撤在独立窗格，用中性色（红色在这里表示"涨"，不能拿来表示亏损）
// · 多策略对比：按固定顺序取色，最多 8 种，超出的用灰色并靠图例和表格区分

import { fmtBig } from "./ui.js";

const L = () => window.LightweightCharts;

export function tokens() {
  const cs = getComputedStyle(document.documentElement);
  const g = (name) => cs.getPropertyValue(name).trim();
  return {
    surface: g("--surface"), ink: g("--ink"), ink2: g("--ink-2"), ink3: g("--ink-3"),
    line: g("--line"), grid: g("--grid"), up: g("--up"), down: g("--down"),
    n1: g("--n1"), n2: g("--n2"), fontUi: g("--font-ui"),
    series: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => g(`--s${i}`)),
  };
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
      textColor: t.ink3, fontSize: 11, fontFamily: t.fontUi, attributionLogo: false,
      panes: { separatorColor: t.line, separatorHoverColor: t.line, enableResize: false },
    },
    grid: { vertLines: { visible: false }, horzLines: { color: t.grid, style: lc.LineStyle.Solid } },
    rightPriceScale: { borderVisible: false },
    // 左右两头都锁住：拖到第一根 / 最后一根 K 线就停，缩小也最多缩到正好放下全部 K 线。
    // 不锁右边的话，图表库允许一直拖到只剩两根 K 线，右边全是空白（fixRightEdge 时右侧留白固定为 0）
    timeScale: { borderColor: t.line, minBarSpacing: 1.2, fixLeftEdge: true, fixRightEdge: true },
    crosshair: {
      mode: lc.CrosshairMode.Normal,
      vertLine: { color: t.ink3, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.ink2 },
      horzLine: { color: t.ink3, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.ink2 },
    },
    localization: { locale: "zh-CN", dateFormat: "yyyy-MM-dd" },
    // 滚轮和上下滑动留给页面滚动；图表用左右拖动平移、双指或拖动时间轴缩放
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

/** K 线图。bars: [[date, open, high, low, close, volume], ...]；onReadout(info) 在十字线移动时回调。 */
export function klineChart(container, { bars, visible = 100, onReadout, volume = true }) {
  const lc = L();
  const t = tokens();
  const chart = lc.createChart(container, baseOptions(t));
  const closes = bars.map((b) => b[4]);
  const digits = closes.length && closes[closes.length - 1] < 20 ? 3 : 2;   // 低价股、ETF 需要 3 位小数
  const priceFormat = { type: "price", precision: digits, minMove: 1 / 10 ** digits };

  const candles = chart.addSeries(lc.CandlestickSeries, {
    upColor: t.surface, downColor: t.down, borderVisible: true,
    borderUpColor: t.up, borderDownColor: t.down, wickUpColor: t.up, wickDownColor: t.down,
    priceLineVisible: false, priceFormat,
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

  const indexOf = new Map(bars.map((b, i) => [b[0], i]));
  const info = (i) => {
    const b = bars[i];
    const prev = i > 0 ? bars[i - 1][4] : null;
    return {
      date: b[0], open: b[1], high: b[2], low: b[3], close: b[4], volume: b[5], digits,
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
  return { destroy: () => chart.remove(), chart };
}

const moneyFormat = { type: "custom", minMove: 0.01, formatter: (v) => fmtBig(v, Math.abs(v) >= 1e8 ? 2 : 1) };
const pctFormat = { type: "custom", minMove: 0.01, formatter: (v) => `${v.toFixed(Math.abs(v) >= 100 ? 0 : 1)}%` };

/** 回测净值图：策略 vs 买入持有 + 买卖点；下方窗格是回撤。 */
export function equityChart(container, { series, fills = [], onReadout, drawdown = true, initial }) {
  const lc = L();
  const t = tokens();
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
  const t = tokens();
  const chart = lc.createChart(container, baseOptions(t, {
    timeScale: { borderColor: t.line, rightOffset: 1, minBarSpacing: 0.5, fixLeftEdge: true, fixRightEdge: true,
                 tickMarkFormatter: (time) => String(time) },
    localization: { locale: "zh-CN", timeFormatter: (time) => `第 ${time} 轮` },
  }));
  const marker = { crosshairMarkerRadius: 4, crosshairMarkerBorderColor: t.surface, crosshairMarkerBorderWidth: 2 };
  const zero = { price: 0, color: t.ink3, lineWidth: 1, lineStyle: lc.LineStyle.Dotted, axisLabelVisible: false };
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
  const t = tokens();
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
