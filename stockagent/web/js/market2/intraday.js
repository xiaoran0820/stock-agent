// 指数分时（看板总览）：自己画的 SVG。横轴按交易时段排，午休不占地方；纵轴以昨收为中线、上下对称，
// 一眼看出离昨收多远（和行情软件的分时图一样）。只画一条价格线、一条昨收虚线、十字线和读数。
// 不用 Lightweight Charts：它的横轴是连续时间，午休会留一段空白，昨收居中也要另算。
//
// 画法：SVG 的坐标就是"第几分钟 × 0~100"，preserveAspectRatio="none" 跟着容器拉伸，线条用 non-scaling-stroke
// 保持 1.5 像素；价位、时刻的字是叠在上面的 HTML（不跟着拉伸变形）。所以容器变宽变窄不用重画。

import { fmtPct, fmtPrice, h, isNum } from "../ui.js";

/** 各市场的连续交易时段（当地时间，"HHMM"）。港股 16:00~16:10 的收市竞价、时段外的零星点不画
 *  （2026-12-08 实测：恒生指数的分时末尾多一个 18:31 的点）。美股指数腾讯的分时只给一个点，不画（见 overview.js）。 */
export const SESSIONS = {
  CN: [["0930", "1130"], ["1300", "1500"]],
  HK: [["0930", "1200"], ["1300", "1600"]],
};

const SVG = "http://www.w3.org/2000/svg";
const mins = (hhmm) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(2, 4));
const clock = (hhmm) => `${hhmm.slice(0, 2)}:${hhmm.slice(2, 4)}`;

/** "HHMM" → 横轴上的位置（0 ~ 总分钟数）；不在时段里返回 null。午休两头（11:30 和 13:00）落在同一个位置。 */
export function slotOf(hhmm, sessions) {
  if (!/^\d{4}$/.test(hhmm || "")) return null;
  const t = mins(hhmm);
  let base = 0;
  for (const [a, b] of sessions) {
    const s = mins(a);
    const e = mins(b);
    if (t >= s && t <= e) return base + (t - s);
    base += e - s;
  }
  return null;
}

export const sessionLength = (sessions) => sessions.reduce((n, [a, b]) => n + mins(b) - mins(a), 0);

function svgEl(tag, attrs) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  return el;
}

/** 在 container 里画分时。points：[{ time: "0930", price }]（/api/minute 的格式）；prevClose：昨收（没有就用第一个点）。
 *  onReadout(point)：十字线指着的点；移开时给最后一个点。返回 { last, destroy }；时段外、没有价格的点不画。 */
export function intradayChart(container, { points, prevClose, market, digits = 2, onReadout }) {
  const sessions = SESSIONS[market];
  const total = sessionLength(sessions);
  const pts = [];
  for (const p of points || []) {
    const x = isNum(p.price) ? slotOf(p.time, sessions) : null;
    if (x !== null) pts.push({ time: p.time, price: p.price, x });
  }
  pts.sort((a, b) => a.x - b.x);
  const base = isNum(prevClose) && prevClose > 0 ? prevClose : (pts[0] ? pts[0].price : 0);
  // 上下对称：离昨收最远的那个点再留 8%；整天几乎不动时至少留 ±0.2%，免得一点点波动被放成满屏的锯齿
  const dev = pts.reduce((m, p) => Math.max(m, Math.abs(p.price - base)), 0);
  const range = Math.max(dev * 1.08, base * 0.002) || 1;
  const top = base + range;
  const y = (v) => ((top - v) / (2 * range)) * 100;

  const svg = svgEl("svg", { viewBox: `0 0 ${total} 100`, preserveAspectRatio: "none", class: "m2-intra-svg", "aria-hidden": "true" });
  for (const at of [25, 75]) svg.append(svgEl("line", { x1: 0, x2: total, y1: at, y2: at, class: "grid", "vector-effect": "non-scaling-stroke" }));
  // 午休的分界：一条竖的网格线
  let acc = 0;
  for (const [a, b] of sessions.slice(0, -1)) {
    acc += mins(b) - mins(a);
    svg.append(svgEl("line", { x1: acc, x2: acc, y1: 0, y2: 100, class: "grid", "vector-effect": "non-scaling-stroke" }));
  }
  svg.append(svgEl("line", { x1: 0, x2: total, y1: 50, y2: 50, class: "ref", "vector-effect": "non-scaling-stroke" }));
  if (pts.length) {
    const d = pts.map((p, i) => `${i ? "L" : "M"}${p.x} ${y(p.price).toFixed(3)}`).join("");
    svg.append(svgEl("path", { d, class: "line", "vector-effect": "non-scaling-stroke" }));
  }

  // 价位：左边是价格，右边是离昨收的百分比（上涨色在上、下跌色在下）
  const pctOf = (v) => (base ? ((v - base) / base) * 100 : 0);
  const label = (cls, text) => h("span", { class: cls }, text);
  const yLabels = h("div", { class: "m2-intra-y", "aria-hidden": "true" },
    label("l t", fmtPrice(top, digits)), label("l m", fmtPrice(base, digits)), label("l b", fmtPrice(base - range, digits)),
    label("r t up", fmtPct(pctOf(top))), label("r b down", fmtPct(pctOf(base - range))));
  // 时刻：开盘、每个午休的两头、收盘
  const marks = [];
  acc = 0;
  sessions.forEach(([a, b], i) => {
    if (i === 0) marks.push([0, clock(a)]);
    acc += mins(b) - mins(a);
    const next = sessions[i + 1];
    marks.push([acc, next ? `${clock(b)}/${clock(next[0])}` : clock(b)]);
  });
  const xLabels = h("div", { class: "m2-intra-x", "aria-hidden": "true" },
    ...marks.map(([at, text], i) => h("span", { style: { left: `${(at / total) * 100}%` },
      class: i === 0 ? "first" : i === marks.length - 1 ? "last" : null }, text)));

  const vline = h("i", { class: "m2-intra-vline", hidden: true });
  const dot = h("i", { class: "m2-intra-dot", hidden: true });
  const plot = h("div", { class: "m2-intra-plot" }, svg, yLabels, vline, dot);
  container.replaceChildren(plot, xLabels);

  const last = pts.length ? pts[pts.length - 1] : null;
  const show = (p) => {
    if (!p) { vline.hidden = true; dot.hidden = true; if (onReadout) onReadout(last); return; }
    const left = `${(p.x / total) * 100}%`;
    vline.style.left = left;
    dot.style.left = left;
    dot.style.top = `${y(p.price)}%`;
    vline.hidden = false;
    dot.hidden = false;
    if (onReadout) onReadout(p);
  };
  // 十字线：指着哪一分钟就读哪一分钟（没有那一分钟的点就读它前面最近的一个）
  const nearest = (clientX) => {
    const r = plot.getBoundingClientRect();
    if (!pts.length || r.width <= 0) return null;
    const at = Math.max(0, Math.min(total, ((clientX - r.left) / r.width) * total));
    let lo = 0;
    let hi = pts.length - 1;
    if (at <= pts[0].x) return pts[0];
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (pts[mid].x <= at) lo = mid; else hi = mid - 1;
    }
    return pts[lo];
  };
  const onMove = (e) => show(nearest(e.clientX));
  const onLeave = () => show(null);
  plot.addEventListener("pointermove", onMove);
  plot.addEventListener("pointerdown", onMove);
  plot.addEventListener("pointerleave", onLeave);
  if (onReadout) onReadout(last);
  return {
    last,
    count: pts.length,
    destroy() {
      plot.removeEventListener("pointermove", onMove);
      plot.removeEventListener("pointerdown", onMove);
      plot.removeEventListener("pointerleave", onLeave);
    },
  };
}
