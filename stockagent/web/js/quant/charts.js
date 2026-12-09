// 研究页的图。时间序列用图表库（Lightweight Charts 5.3，和行情、回测页同一个），颜色、字体从 app.css 的令牌取
// （charts.js 的 tokens）；热力图、相关系数是 HTML 表格，格子的底色是一个数据色和卡片底色按比例混（color-mix）。
// 规矩和回测页的图一样：滚轮留给页面滚动，左右拖动平移，拖时间轴缩放；十字线移动时图上方的图例跟着报数。

import { alpha, tokens } from "../charts.js";
import { h } from "../ui.js";

const L = () => window.LightweightCharts;

function baseOptions(t, extra = {}) {
  const lc = L();
  return {
    autoSize: true,
    layout: {
      background: { type: lc.ColorType.Solid, color: t.surface },
      textColor: t.ink2, fontSize: 11, fontFamily: t.fontUi, attributionLogo: false,     // 署名在「设置 → 关于」，同 charts.js
      panes: { separatorColor: t.line, separatorHoverColor: t.line, enableResize: false },
    },
    grid: { vertLines: { visible: false }, horzLines: { color: t.grid, style: lc.LineStyle.Solid } },
    rightPriceScale: { borderVisible: false },
    timeScale: { borderColor: t.line, rightOffset: 1, minBarSpacing: 0.05, fixLeftEdge: true, fixRightEdge: true },
    crosshair: {
      mode: lc.CrosshairMode.Normal,
      vertLine: { color: t.crosshair, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.crosshair },
      horzLine: { color: t.crosshair, width: 1, style: lc.LineStyle.Solid, labelBackgroundColor: t.crosshair },
    },
    localization: { locale: "zh-CN", dateFormat: "yyyy-MM-dd" },
    handleScroll: { vertTouchDrag: false, mouseWheel: false },
    handleScale: { mouseWheel: false, axisPressedMouseMove: { time: true, price: false } },
    ...extra,
  };
}

const fmtPct = (v) => `${v.toFixed(Math.abs(v) >= 100 ? 0 : 1)}%`;
const fmtNum = (v) => (v === 0 ? "0" : v.toFixed(Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 10 ? 1 : Math.abs(v) >= 1 ? 2 : 3));
const FORMATS = {
  pct: { type: "custom", minMove: 0.01, formatter: fmtPct },
  num: { type: "custom", minMove: 0.0001, formatter: fmtNum },
  int: { type: "custom", minMove: 1, formatter: (v) => String(Math.round(v)) },        // 只数这类整数
};
const formatOf = (scale) => FORMATS[scale] || FORMATS.pct;

/** 一条线的值怎么换成画出来的数：mult 净值倍数 → 累计收益 %；frac 小数 → %；pct、num 原样。 */
function convert(scale) {
  if (scale === "mult") return (v) => (v - 1) * 100;
  if (scale === "frac") return (v) => v * 100;
  return (v) => v;
}

/** 多条线（同一条时间轴）。
 *  lines：[{ label, values, muted?, dash?, pane?, area?, scale? }]，values 和 dates 一一对应（null 不画）。
 *    muted 的（基准、对照）灰色虚线；其余按顺序取 --series-1~8；area 画成面积（回撤）；pane 1 放到下面的窗格。
 *  scale：整张图的默认换算（mult / frac / pct / num / int），每条线可以自己另给。zero：画一条 0 的参照线。
 *  返回 { el, destroy }：el 是图例 + 图，放进页面后图表库自己量尺寸（autoSize）。 */
export function lineChart({ dates, lines, scale = "num", zero = false, height = 260, label = "图" }) {
  const box = h("div", { class: "q-chart", style: `height:${height}px`, role: "img", "aria-label": label });
  const legend = h("div", { class: "q-legend" });
  const el = h("div", { class: "q-chart-block" }, legend, box);
  let chart = null;
  let disposed = false;
  const draw = () => {
    if (disposed || chart || !box.isConnected) return;
    const lc = L();
    if (!lc) return;
    const t = tokens(box);
    chart = lc.createChart(box, baseOptions(t));
    let k = 0;
    const rows = [];
    const panes = new Set();
    lines.forEach((ln) => {
      const color = ln.muted ? t.n2 : (k < 8 ? t.series[k] : t.n1);
      if (!ln.muted) k += 1;
      const conv = convert(ln.scale || scale);
      const fmt = formatOf(ln.scale || scale);
      const pane = ln.pane || 0;
      panes.add(pane);
      const common = { priceLineVisible: false, lastValueVisible: false, priceFormat: fmt, crosshairMarkerRadius: 3,
        crosshairMarkerBorderColor: t.surface, crosshairMarkerBorderWidth: 2 };
      const s = ln.area
        ? chart.addSeries(lc.AreaSeries, { ...common, lineColor: t.n1, lineWidth: 1, topColor: alpha(t.n1, 0.04),
          bottomColor: alpha(t.n1, 0.22), crosshairMarkerVisible: false }, pane)
        : chart.addSeries(lc.LineSeries, { ...common, color, lineWidth: ln.thin ? 1 : 2,
          lineStyle: ln.muted || ln.dash ? lc.LineStyle.Dashed : lc.LineStyle.Solid }, pane);
      const data = [];
      const vals = [];
      dates.forEach((d, i) => {
        const v = ln.values[i];
        const y = v === null || v === undefined || !Number.isFinite(v) ? null : conv(v);
        vals.push(y);
        if (y !== null) data.push({ time: d, value: y });
      });
      s.setData(data);
      if (zero && !ln.area) s.createPriceLine({ price: 0, color: t.reference, lineWidth: 1, lineStyle: lc.LineStyle.Dotted, axisLabelVisible: false });
      const swatch = h("i", { class: "q-swatch", style: `background:${ln.area ? t.n1 : color}` });
      if (ln.muted || ln.dash) swatch.classList.add("is-dash");
      const value = h("b", { class: "num" });
      legend.append(h("span", { class: "q-legend-item" }, swatch, ln.label, value));
      rows.push({ value, vals, fmt: fmt.formatter });
    });
    const ps = chart.panes();
    if (ps.length > 1) {
      ps[0].setStretchFactor(3);
      ps[1].setStretchFactor(1);
    }
    chart.timeScale().fitContent();
    const indexOf = new Map(dates.map((d, i) => [d, i]));
    const show = (i) => rows.forEach((r) => {
      const v = r.vals[i];
      r.value.textContent = v === null || v === undefined ? "—" : r.fmt(v);
    });
    if (dates.length) show(dates.length - 1);
    chart.subscribeCrosshairMove((param) => {
      const i = param.time !== undefined ? indexOf.get(param.time) : undefined;
      show(i === undefined ? dates.length - 1 : i);
    });
  };
  // 放进页面以后才画（图表库要量容器的大小、往上找底色）。画成了才停止观察：回调到的时候这一栏可能已经切走了
  // （整块从页面上拿下来，box 不在页面里，draw 直接返回），先停了观察的话切回来也不会再画，图一直是空的。
  const io = new IntersectionObserver((entries) => {
    if (!entries.some((e) => e.isIntersecting)) return;
    draw();
    if (chart || disposed) io.disconnect();
  });
  queueMicrotask(() => { if (!disposed) io.observe(box); });
  return {
    el,
    destroy() {
      disposed = true;
      io.disconnect();
      if (chart) chart.remove();
      chart = null;
    },
    redraw() {
      if (chart) chart.remove();
      chart = null;
      legend.textContent = "";
      draw();
      // 换深浅色时研究页的每一栏都重画，切走的那几栏不在页面上，画不出来：接着观察，放回页面、看得见了再画
      if (!chart && !disposed) io.observe(box);
    },
  };
}

/** 一组图：换深浅色时一起重画、离开时一起销毁。 */
export class Charts {
  constructor() { this.list = []; }
  add(c) { this.list.push(c); return c.el; }
  redraw() { for (const c of this.list) c.redraw(); }
  clear() { for (const c of this.list) c.destroy(); this.list = []; }
}

/** 热力图（参数扫描）：xs × ys 的格子，grid[y][x] 是数；值越大格子越深（只用一个数据色，不借涨跌色：
 *  夏普、回撤这些不是涨跌）。higherIsBetter 为 false 时（回撤）反过来。best = [x, y] 标出挑中的那一格。
 *  onPick(x, y) 点格子。返回表格（放进 .table-wrap 横着滚）。 */
export function heatmap({ xs, ys, grid, xName, yName, format, best = null, higherIsBetter = true, onPick = null, caption }) {
  const flat = grid.flat().filter((v) => v !== null && v !== undefined && Number.isFinite(v));
  const lo = Math.min(...flat);
  const hi = Math.max(...flat);
  const share = (v) => {
    if (!flat.length || hi === lo) return 0.5;
    const s = (v - lo) / (hi - lo);
    return higherIsBetter ? s : 1 - s;
  };
  // 两个轴的名字写在表格上面一行（放在左上角那格里会把整张表撑宽，手机上第三列就看不到了）
  const head = h("tr", {}, h("th", { scope: "col", class: "q-heat-corner" }, ""),
    ...xs.map((x) => h("th", { scope: "col" }, String(x))));
  const body = ys.map((y, yi) => h("tr", {}, h("th", { scope: "row" }, ys.length > 1 ? String(y) : "—"),
    ...xs.map((x, xi) => {
      const v = grid[yi] ? grid[yi][xi] : null;
      const ok = v !== null && v !== undefined && Number.isFinite(v);
      // 混色比例 8%~70%：最浅的格子也和底色分得开，最深的字还看得清（字一律正文色）
      const mix = ok ? Math.round(8 + share(v) * 62) : 0;
      const isBest = best && best[0] === xi && best[1] === yi;
      const attrs = { class: `q-heat-cell${isBest ? " is-best" : ""}${ok ? "" : " is-empty"}`,
        style: ok ? `--mix:${mix}%` : null, title: ok ? `${yName && ys.length > 1 ? `${yName} ${y}，` : ""}${xName} ${x}：${format(v)}` : "没算出来" };
      const text = ok ? format(v) : "—";
      return h("td", attrs, onPick && ok ? h("button", { type: "button", class: "q-heat-btn", onClick: () => onPick(xi, yi) }, text) : text);
    })));
  return h("div", { class: "q-heat-block" },
    h("p", { class: "q-heat-axes" }, ys.length > 1 ? `横着是${xName}，竖着是${yName}` : `横着是${xName}`),
    h("div", { class: "table-wrap q-heat-wrap" },
      h("table", { class: "q-heat" }, caption ? h("caption", { class: "sr-only" }, caption) : null, h("thead", {}, head), h("tbody", {}, ...body))));
}

/** 横条（衰减、分层的平均收益这类几个数的比较）：[{ label, value }]，正负分两边，0 在中间。不用涨跌色，用第一个数据色。 */
export function bars(items, format, { label = "条形图" } = {}) {
  const max = Math.max(1e-12, ...items.map((it) => Math.abs(it.value || 0)));
  const anyNeg = items.some((it) => (it.value || 0) < 0);
  return h("div", { class: `q-bars${anyNeg ? " has-neg" : ""}`, role: "list", "aria-label": label },
    ...items.map((it) => {
      const v = it.value || 0;
      const w = `${Math.round(Math.abs(v) / max * 100)}%`;
      return h("div", { class: "q-bar-row", role: "listitem" },
        h("span", { class: "q-bar-label" }, it.label),
        h("span", { class: "q-bar-track" }, h("span", { class: `q-bar${v < 0 ? " is-neg" : ""}`, style: `--w:${w}` })),
        h("span", { class: "q-bar-value num" }, format(it.value)));
    }));
}

/** 移动平均（换手这种一跳一跳的序列，画近一段的平均才看得出走势）。前 n−1 个是 null。 */
export function rolling(values, n) {
  const out = new Array(values.length).fill(null);
  let sum = 0;
  let cnt = 0;
  const q = [];
  for (let i = 0; i < values.length; i++) {
    const v = Number.isFinite(values[i]) ? values[i] : null;
    q.push(v);
    if (v !== null) { sum += v; cnt += 1; }
    if (q.length > n) {
      const old = q.shift();
      if (old !== null) { sum -= old; cnt -= 1; }
    }
    if (q.length === n && cnt) out[i] = sum / cnt;
  }
  return out;
}

/** 相关系数矩阵：正的混第一个数据色、负的混第四个（紫），深浅按绝对值；对角线留空。不借涨跌色。 */
export function corrTable(names, matrix, { caption = "相关系数" } = {}) {
  const short = (n) => String(n).replace(/\.(SH|SZ|BJ|HK|US)$/i, "");      // 表头只放代码的数字部分，全名在提示里
  const head = h("tr", {}, h("th", { scope: "col", class: "q-heat-corner" }, ""), ...names.map((n) => h("th", { scope: "col", title: n }, short(n))));
  const body = names.map((n, i) => h("tr", {}, h("th", { scope: "row", title: n }, short(n)), ...names.map((m, j) => {
    const v = (matrix[i] || [])[j];
    if (i === j || v === null || v === undefined || !Number.isFinite(v)) return h("td", { class: "q-heat-cell is-empty" }, i === j ? "" : "—");
    const mix = Math.round(Math.min(1, Math.abs(v)) * 62);
    const text = Math.abs(v) < 0.005 ? "0.00" : v.toFixed(2);
    return h("td", { class: `q-heat-cell${v < 0 ? " is-neg" : ""}`, style: `--mix:${mix}%`, title: `${n} 和 ${m}：${text}` }, text);
  })));
  return h("div", { class: "table-wrap q-heat-wrap" },
    h("table", { class: "q-heat q-corr" }, h("caption", { class: "sr-only" }, caption), h("thead", {}, head), h("tbody", {}, ...body)));
}
