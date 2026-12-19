// 画在图表窗格里的几层（图表库的 series primitive，跟着缩放、平移一起重画）：
// 足迹图、流动性热力图、卡吉图、点数图、成交量分布、筹码分布、九转数字和背离连线，以及画线（drawings.js 给画法）。
//
// 足迹图、热力图的画法照 Talyx（modules/chart/frontend/engine 的 footprintPrimitive.ts、footprintLayout.ts、
// heatmapPrimitive.ts、orderFlowPrimitives.ts）的做法和常数写，代码是这里自己写的：
// · 每根 K 线宽过 18 像素才画足迹（MIN_FOOTPRINT_SPACING），窄了退回蜡烛；
// · 一格不到 7 像素只画色块，13 像素以上、半边宽 22 像素以上才写数字（MID_AUTO_CELL_PX、MIN_NUMBERED_*）；
//   价位步长自动放大到一格至少 15 像素（MIN_AUTO_CELL_PX，由 pane.js 换步长重新取数）；
// · 失衡的格子加底色、字加粗；连续失衡在格子外侧画一条竖线；POC 那格描边；价值区在左边画一条细线；
// · 热力图：一列最窄 2 像素，挤不下时同一根 K 线里的快照合并、每档留最大的那一个；颜色从冷到暖三段（深蓝 → 青 → 琥珀，
//   这里用数据色 series-1 → series-2 → series-3），越亮挂单越多。

import { alpha } from "../charts.js";
import { fmtBig } from "../ui.js";

export const FP = { minSpacing: 18, minCellPx: 15, midCellPx: 7, minHalfW: 22, minCellH: 13 };
const HEAT_MIN_COL = 2;

/** 一层：paint(ctx, geo) 在窗格的 CSS 像素坐标里画。zOrder："bottom" 画在 K 线下面，"top" 在上面。 */
export class Layer {
  constructor(paint, zOrder = "normal") {
    this.paint = paint;
    this.chart = null;
    this.series = null;
    this.request = null;
    const self = this;
    this.views = [{
      zOrder: () => zOrder,
      renderer: () => ({
        draw(target) {
          if (!self.chart || !self.series) return;
          target.useMediaCoordinateSpace(({ context, mediaSize }) => {
            context.save();
            try { self.paint(context, self.geo(mediaSize)); } finally { context.restore(); }
          });
        },
      }),
    }];
  }

  attached({ chart, series, requestUpdate }) { this.chart = chart; this.series = series; this.request = requestUpdate; }
  detached() { this.chart = null; this.series = null; this.request = null; }
  updateAllViews() {}
  paneViews() { return this.views; }
  redraw() { if (this.request) this.request(); }

  geo(size) {
    const ts = this.chart.timeScale();
    const series = this.series;
    const range = ts.getVisibleLogicalRange();
    return {
      width: size.width, height: size.height,
      x: (logical) => ts.logicalToCoordinate(logical),
      y: (price) => series.priceToCoordinate(price),
      price: (y) => series.coordinateToPrice(y),
      logical: (x) => ts.coordinateToLogical(x),
      spacing: ts.options().barSpacing,
      from: range ? Math.floor(range.from) - 1 : 0,
      to: range ? Math.ceil(range.to) + 1 : -1,
    };
  }
}

// ------------------------------------------------------------------ 数字 ----
/** 足迹格子里的量：一万以上写"1.2万"，小于 1（加密货币）留三位小数。 */
export function fmtQty(v) {
  const a = Math.abs(v);
  if (a >= 1e4) return fmtBig(v, 1);
  if (a >= 100) return String(Math.round(v));
  if (a >= 1) return (Math.round(v * 10) / 10).toString();
  if (a === 0) return "0";
  return v.toFixed(3).replace(/0+$/, "").replace(/\.$/, "");
}

// ---------------------------------------------------------------- 足迹图 ----
/** 足迹图的一层。get() 返回 { fp, t }：fp 是后端的 footprint，t 是 tokens()。 */
export function footprintLayer(get) {
  return new Layer((ctx, g) => {
    const { fp, t, bars, showCandle = true } = get() || {};
    if (!fp || !fp.available || !fp.bars.length || g.spacing < FP.minSpacing) return;
    const step = fp.step;
    const ref = fp.bars[fp.bars.length - 1].poc || bars?.c?.[bars.c.length - 1] || 1;
    const cellPx = Math.abs((g.y(ref) ?? 0) - (g.y(ref + step) ?? 0));
    const numbered = cellPx >= FP.minCellH;
    const full = g.spacing * 0.92;
    const candleW = showCandle ? Math.max(3, Math.min(6, g.spacing * 0.08)) : 0;
    const halfW = (full - candleW - 4) / 2;
    const showNums = numbered && halfW >= FP.minHalfW;
    const fontPx = Math.max(9, Math.min(11, Math.floor(cellPx - 3)));
    ctx.font = `${fontPx}px ${t.fontUi}`;
    ctx.textBaseline = "middle";
    const cluster = fp.cluster;
    for (const b of fp.bars) {
      if (b.i < g.from || b.i > g.to) continue;
      const xc = g.x(b.i);
      if (xc === null) continue;
      const left = xc - full / 2;
      const mid = left + candleW + 2 + halfW;
      if (b.partial) {            // 录到的太少：按蜡烛画（K 线本身已经在下面），只标一个小记号
        ctx.fillStyle = t.ink3;
        ctx.fillRect(xc - 1, g.height - 6, 2, 2);
        continue;
      }
      if (candleW && bars) {               // 左边一根细蜡烛（showCandle）：K 线本身这时是透明的
        const o = bars.o[b.i], hi = bars.h[b.i], lo = bars.l[b.i], c = bars.c[b.i];
        const yh = g.y(hi), yl = g.y(lo), yo = g.y(o), yc = g.y(c);
        if ([yh, yl, yo, yc].every((v) => v !== null)) {
          const color = c >= o ? t.up : t.down;
          const cx = left + candleW / 2;
          ctx.fillStyle = color;
          ctx.fillRect(Math.round(cx) - 0.5, Math.min(yh, yl), 1, Math.abs(yl - yh));
          ctx.fillRect(left, Math.min(yo, yc), candleW, Math.max(1, Math.abs(yc - yo)));
        }
      }
      let maxVol = 0, maxAbs = 0;
      // 每格 [价, 主动买, 主动卖, 失衡标记, 中性量（A 股分笔里分不出买卖的，有才带）]：中性量只算进成交量分布
      for (const [, buy, sell, , neutral = 0] of b.levels) { maxVol = Math.max(maxVol, buy + sell + neutral); maxAbs = Math.max(maxAbs, Math.abs(buy - sell)); }
      // 价值区：格子左边一条细线
      if (b.val !== null && b.vah !== null) {
        const y1 = g.y(b.vah + step), y2 = g.y(b.val);
        if (y1 !== null && y2 !== null) {
          ctx.fillStyle = t.ink3;
          ctx.fillRect(left + candleW + 0.5, Math.min(y1, y2), 1, Math.abs(y2 - y1));
        }
      }
      for (const [price, buy, sell, flags, neutral = 0] of b.levels) {
        const yTop = g.y(price + step), yBot = g.y(price);
        if (yTop === null || yBot === null) continue;
        const top = Math.min(yTop, yBot) + 0.5, h = Math.max(1, Math.abs(yBot - yTop) - 1);
        if (top > g.height || top + h < 0) continue;
        const delta = buy - sell;
        if (cluster === "volume" || cluster === "delta_profile") {
          const width = cluster === "volume" ? ((buy + sell + neutral) / (maxVol || 1)) * (full - candleW - 2)
            : (Math.abs(delta) / (maxAbs || 1)) * (full - candleW - 2);
          ctx.fillStyle = alpha(cluster === "volume" ? t.series[0] : (delta >= 0 ? t.up : t.down), price === b.poc ? 0.75 : 0.42);
          ctx.fillRect(left + candleW + 2, top, Math.max(1, width), h);
          if (showNums) {
            ctx.fillStyle = t.ink;
            ctx.textAlign = "left";
            ctx.fillText(fmtQty(cluster === "volume" ? buy + sell + neutral : delta), left + candleW + 5, top + h / 2);
          }
        } else if (cluster === "delta") {
          const k = Math.abs(delta) / (maxAbs || 1);
          ctx.fillStyle = alpha(delta >= 0 ? t.up : t.down, 0.12 + 0.5 * k);
          ctx.fillRect(left + candleW + 2, top, full - candleW - 2, h);
          if (showNums) {
            ctx.fillStyle = t.ink;
            ctx.textAlign = "center";
            ctx.fillText(fmtQty(delta), left + candleW + 2 + (full - candleW - 2) / 2, top + h / 2);
          }
        } else {                  // 买 × 卖：左边卖（内盘 / 主动卖），右边买（外盘 / 主动买）
          const sellK = sell / (maxVol || 1), buyK = buy / (maxVol || 1);
          ctx.fillStyle = alpha(t.down, (flags & 2) ? 0.55 : 0.08 + 0.3 * sellK);
          ctx.fillRect(mid - halfW, top, halfW - 0.5, h);
          ctx.fillStyle = alpha(t.up, (flags & 1) ? 0.55 : 0.08 + 0.3 * buyK);
          ctx.fillRect(mid + 0.5, top, halfW - 0.5, h);
          if (showNums) {
            ctx.fillStyle = t.ink;
            ctx.font = `${(flags & 2) ? "600 " : ""}${fontPx}px ${t.fontUi}`;
            ctx.textAlign = "right";
            ctx.fillText(fmtQty(sell), mid - 3, top + h / 2);
            ctx.font = `${(flags & 1) ? "600 " : ""}${fontPx}px ${t.fontUi}`;
            ctx.textAlign = "left";
            ctx.fillText(fmtQty(buy), mid + 3, top + h / 2);
          }
        }
        if (price === b.poc) {            // POC：描边
          ctx.strokeStyle = t.ink2;
          ctx.lineWidth = 1;
          ctx.strokeRect(left + candleW + 2.5, top, full - candleW - 3, h);
        }
      }
      // 连续失衡：主动买的段在右边外侧，主动卖的在左边外侧
      for (const [side, runs] of [["buy", b.buy_runs], ["sell", b.sell_runs]]) {
        for (const [p1, p2] of runs || []) {
          const ya = g.y(Math.max(p1, p2) + step), yb = g.y(Math.min(p1, p2));
          if (ya === null || yb === null) continue;
          ctx.fillStyle = side === "buy" ? t.up : t.down;
          ctx.fillRect(side === "buy" ? left + full + 1 : left + candleW, Math.min(ya, yb), 2, Math.abs(yb - ya));
        }
      }
    }
  }, "top");
}

// ---------------------------------------------------------------- 热力图 ----
function rampColor(t, k) {
  // 冷 → 暖三段：series-1 → series-2 → series-3
  const stops = [t.series[0], t.series[1], t.series[2]];
  const seg = k < 0.5 ? 0 : 1;
  const local = seg === 0 ? k / 0.5 : (k - 0.5) / 0.5;
  const a = hexRgb(stops[seg]), b = hexRgb(stops[seg + 1]);
  if (!a || !b) return stops[2];
  const mix = a.map((v, i) => Math.round(v + (b[i] - v) * local));
  return `rgba(${mix[0]}, ${mix[1]}, ${mix[2]}, ${(0.12 + 0.78 * k).toFixed(3)})`;
}

function hexRgb(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex).trim());
  if (!m) return null;
  const n = parseInt(m[1], 16);
  return [n >> 16, (n >> 8) & 255, n & 255];
}

/** 流动性热力图：get() 返回 { cols, t }，cols 是 [{ i, levels: [[价, 量]] }]（pane.js 已经按 K 线归好、合并好）。 */
export function heatmapLayer(get) {
  return new Layer((ctx, g) => {
    const { cols, t, top } = get() || {};
    if (!cols || !cols.length || !top) return;
    for (const col of cols) {
      if (col.i < g.from || col.i > g.to) continue;
      const xc = g.x(col.i);
      if (xc === null) continue;
      const parts = col.parts;
      const w = Math.max(HEAT_MIN_COL, g.spacing / parts.length);
      parts.forEach((levels, j) => {
        const x = xc - g.spacing / 2 + j * w;
        for (let k = 0; k < levels.length; k++) {
          const [price, qty, half] = levels[k];
          const y1 = g.y(price + half), y2 = g.y(price - half);
          if (y1 === null || y2 === null) continue;
          ctx.fillStyle = rampColor(t, Math.min(1, Math.pow(qty / top, 0.6)));
          ctx.fillRect(x, Math.min(y1, y2), w, Math.max(1, Math.abs(y2 - y1)));
        }
      });
    }
  }, "bottom");
}

/** 把快照按 K 线归好：snaps 是 [{ time: K 线的日期键, bids, asks }]，indexOf(key) 给 K 线下标。返回 { cols, top }。
 *  同一根 K 线里的快照挤不下（每列不到 2 像素）时，相邻几张合并，每档留量最大的那一个（Talyx 的 keep peak）。 */
export function heatColumns(snaps, indexOf, spacing) {
  const byBar = new Map();
  for (const s of snaps || []) {
    const i = indexOf(s.time);
    if (i === null || i < 0) continue;
    if (!byBar.has(i)) byBar.set(i, []);
    byBar.get(i).push(s);
  }
  const all = [];
  const cols = [];
  for (const [i, list] of byBar) {
    const fit = Math.max(1, Math.floor(Math.max(spacing, HEAT_MIN_COL) / HEAT_MIN_COL));
    const per = Math.ceil(list.length / fit);
    const parts = [];
    for (let a = 0; a < list.length; a += per) {
      const merged = new Map();
      for (const s of list.slice(a, a + per)) {
        for (const [p, q] of [...(s.bids || []), ...(s.asks || [])]) merged.set(p, Math.max(merged.get(p) || 0, q));
      }
      const prices = [...merged.keys()].sort((x, y) => x - y);
      let gap = Infinity;
      for (let k = 1; k < prices.length; k++) gap = Math.min(gap, prices[k] - prices[k - 1]);
      const half = Number.isFinite(gap) ? gap / 2 : 0;
      parts.push(prices.map((p) => { all.push(merged.get(p)); return [p, merged.get(p), half]; }));
    }
    cols.push({ i, parts });
  }
  all.sort((x, y) => x - y);
  const top = all.length ? all[Math.min(all.length - 1, Math.floor(all.length * 0.98))] : 0;   // 98 分位：一两张大单不把别的都压暗
  return { cols, top };
}

// ------------------------------------------------------------- 卡吉、点数 ----
/** 卡吉图：每一笔是一根竖线，前后两笔在转折价位上用横线连起来；粗线（阳）用涨的颜色，细线（阴）用跌的颜色，
 *  越过前一个肩变粗、跌破前一个腰变细（styles 里的 switch 价位）。 */
export function kagiLayer(get) {
  return new Layer((ctx, g) => {
    const { bars, kagi, t } = get() || {};
    if (!bars || !kagi) return;
    const n = bars.o.length;
    const thick = 3, thin = 1.2;
    ctx.lineCap = "square";
    const seg = (x1, y1, x2, y2, yang) => {
      ctx.strokeStyle = yang ? t.up : t.down;
      ctx.lineWidth = yang ? thick : thin;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    };
    for (let i = Math.max(0, g.from); i < Math.min(n, g.to + 1); i++) {
      const x = g.x(i);
      if (x === null) continue;
      const st = kagi[i] || { yang: true, switch: null, yang_end: true };
      const yo = g.y(bars.o[i]), yc = g.y(bars.c[i]);
      if (yo === null || yc === null) continue;
      if (i > 0) {
        const xp = g.x(i - 1);
        if (xp !== null) seg(xp, yo, x, yo, st.yang);
      }
      if (st.switch !== null && st.switch !== undefined) {
        const ys = g.y(st.switch);
        seg(x, yo, x, ys, st.yang);
        seg(x, ys, x, yc, st.yang_end);
      } else {
        seg(x, yo, x, yc, st.yang);
      }
    }
  }, "top");
}

/** 点数图：每一列从低到高按格子画 X（涨）或 O（跌）。 */
export function pnfLayer(get) {
  return new Layer((ctx, g) => {
    const { bars, box, t } = get() || {};
    if (!bars || !box) return;
    const n = bars.o.length;
    const boxPx = Math.abs((g.y(0) || 0) - (g.y(box) || 0));
    const size = Math.max(3, Math.min(g.spacing * 0.8, boxPx * 0.85));
    ctx.lineWidth = 1.3;
    for (let i = Math.max(0, g.from); i < Math.min(n, g.to + 1); i++) {
      const x = g.x(i);
      if (x === null) continue;
      const up = bars.dir[i] > 0;
      const lo = bars.l[i], hi = bars.h[i];
      const count = Number.isFinite(bars.boxes?.[i]) && bars.boxes[i] > 0 ? bars.boxes[i] : Math.max(1, Math.round((hi - lo) / box));
      ctx.strokeStyle = up ? t.up : t.down;
      for (let k = 0; k < count; k++) {
        const y = g.y(lo + box * (k + 0.5));
        if (y === null || y < -size || y > g.height + size) continue;
        const r = size / 2;
        ctx.beginPath();
        if (up) {
          ctx.moveTo(x - r, y - r); ctx.lineTo(x + r, y + r);
          ctx.moveTo(x + r, y - r); ctx.lineTo(x - r, y + r);
        } else {
          ctx.arc(x, y, r * 0.9, 0, Math.PI * 2);
        }
        ctx.stroke();
      }
    }
  }, "top");
}

// ------------------------------------------------------------ 成交量分布 ----
/** 成交量分布（指标「可见范围 / 固定范围」，和画线里的「选定区间」共用）：横条从 anchor 往右长，最长 maxW 像素。
 *  profile：后端的 { rows: [{ lo, hi, volume, up, down }], poc, val, vah }。 */
export function drawProfile(ctx, g, t, profile, { anchor, maxW, align = "left" }) {
  if (!profile || !profile.rows || !profile.rows.length) return;
  const top = Math.max(...profile.rows.map((r) => r.volume)) || 1;
  for (const r of profile.rows) {
    const y1 = g.y(r.hi), y2 = g.y(r.lo);
    if (y1 === null || y2 === null) continue;
    const y = Math.min(y1, y2) + 0.5, h = Math.max(1, Math.abs(y2 - y1) - 1);
    const inVa = r.lo >= profile.val - 1e-9 && r.hi <= profile.vah + 1e-9;
    const wUp = (r.up / top) * maxW, wDown = (r.down / top) * maxW;
    const a = inVa ? 0.42 : 0.2;
    const x0 = align === "left" ? anchor : anchor - wUp - wDown;
    ctx.fillStyle = alpha(t.up, a);
    ctx.fillRect(x0, y, wUp, h);
    ctx.fillStyle = alpha(t.down, a);
    ctx.fillRect(x0 + wUp, y, wDown, h);
  }
  const yp = g.y(profile.poc);
  if (yp !== null) {
    ctx.strokeStyle = t.ink2;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(align === "left" ? anchor : anchor - maxW, Math.round(yp) + 0.5);
    ctx.lineTo(align === "left" ? anchor + maxW : anchor, Math.round(yp) + 0.5);
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

/** 交易时段成交量分布（指标 SVP）：照 Talyx 的 session_volume_profile.py，每个交易日一个分布，从这一天第一根 K 线的
 *  左边画起，最长占这一天宽度的 70%，阳线量在前、阴线量接着；价值区里的格子颜色深一些（透明度和上面的分布一样，
 *  0.42 / 0.2）；控制点画一条横贯这一天的虚线。日线及以上每根 K 线自己一段。
 *  profile：后端的 { kind: "sessions", sessions: [{ i0, i1, lo, step, up: [], down: [], poc, a, b }] }，i0、i1 是图上第几根。 */
export function drawSessions(ctx, g, t, profile) {
  const half = g.spacing / 2;
  for (const s of profile.sessions || []) {
    if (s.i1 < g.from || s.i0 > g.to) continue;
    const xa = g.x(s.i0), xb = g.x(s.i1);
    if (xa === null || xb === null) continue;
    const left = xa - half, span = xb + half - left;
    const maxW = span * 0.7;
    const rows = s.up.length;
    let top = 0;
    for (let k = 0; k < rows; k++) top = Math.max(top, s.up[k] + s.down[k]);
    if (!(top > 0) || maxW < 1) continue;
    for (let k = 0; k < rows; k++) {
      const y1 = g.y(s.lo + (k + 1) * s.step), y2 = g.y(s.lo + k * s.step);
      if (y1 === null || y2 === null) continue;
      const y = Math.min(y1, y2) + 0.5, h = Math.max(1, Math.abs(y2 - y1) - 1);
      const a = k >= s.a && k <= s.b ? 0.42 : 0.2;
      const wUp = (s.up[k] / top) * maxW, wDown = (s.down[k] / top) * maxW;
      if (wUp > 0) { ctx.fillStyle = alpha(t.up, a); ctx.fillRect(left, y, wUp, h); }
      if (wDown > 0) { ctx.fillStyle = alpha(t.down, a); ctx.fillRect(left + wUp, y, wDown, h); }
    }
    const yp = g.y(s.poc);
    if (yp !== null) {
      ctx.strokeStyle = t.ink2;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(left, Math.round(yp) + 0.5);
      ctx.lineTo(left + span, Math.round(yp) + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }
}

/** 指标里的成交量分布：贴着价格轴（右边），最长占窗格宽的 28%；交易时段的那种画在各自的日子里；筹码分布见 drawChips。
 *  get() 返回 { profiles: [profile], t }。 */
export function profileLayer(get) {
  return new Layer((ctx, g) => {
    const { profiles, t } = get() || {};
    for (const p of profiles || []) {
      if (p.kind === "sessions") drawSessions(ctx, g, t, p);
      else if (p.kind === "chips") drawChips(ctx, g, t, p);
      else drawProfile(ctx, g, t, p, { anchor: g.width - 2, maxW: g.width * 0.28, align: "right" });
    }
  }, "bottom");
}

// ------------------------------------------------------- 九转数字、背离连线 ----
/** 神奇九转的计数（输出的样式 td_up / td_down）：写在 K 线最高价上方、最低价下方，数到头的那个（count，默认 9）
 *  字大一号、加粗；K 线挤在一起（每根不到 9 像素）时只写数到头的那个。
 *  背离（样式 div）在价格区的那一半：连两处的最高价（顶背离）或最低价（底背离），在后一个转折点旁边写「顶」「底」。
 *  get() 返回 { items: [指标的结果], bars, t }。 */
export function marksLayer(get) {
  return new Layer((ctx, g) => {
    const { items, bars, t } = get() || {};
    if (!bars || !items || !items.length) return;
    for (const res of items) {
      for (const out of res.outputs || []) {
        if (out.style === "td_up" || out.style === "td_down") drawCounts(ctx, g, t, bars, out, res.params?.count ?? 9);
        else if (out.style === "div") drawDivergence(ctx, g, t, res, out, out.key === "top" ? bars.h : bars.l, true);
      }
    }
  }, "top");
}

function drawCounts(ctx, g, t, bars, out, last) {
  const above = out.style === "td_up";
  const all = g.spacing >= 9;
  const small = Math.max(9, Math.min(11, Math.floor(g.spacing * 0.8)));
  ctx.textAlign = "center";
  ctx.textBaseline = above ? "bottom" : "top";
  ctx.fillStyle = above ? t.up : t.down;
  const vals = out.values;
  for (let i = Math.max(0, g.from); i <= Math.min(vals.length - 1, g.to); i++) {
    const v = vals[i];
    if (!Number.isFinite(v) || (!all && v !== last)) continue;
    const x = g.x(i), y = g.y(above ? bars.h[i] : bars.l[i]);
    if (x === null || y === null) continue;
    const end = v === last;
    ctx.font = `${end ? "600 " : ""}${end ? small + 2 : small}px ${t.fontUi}`;
    ctx.fillText(String(v), x, above ? y - 3 : y + 3);
  }
}

/** 一条背离的连线。onPrice：画在价格区（连最高价 / 最低价），否则画在指标栏里，连 ref 那条线上的两点。
 *  值 = 确认那一根往回数到前一个转折点的根数，<key>_end = 往回数到后一个转折点的根数（library.py 的 divergences）。 */
export function drawDivergence(ctx, g, t, res, out, src, onPrice) {
  const ends = (res.outputs.find((o) => o.key === `${out.key}_end`) || {}).values || [];
  const line = onPrice ? src : (res.outputs.find((o) => o.key === out.ref) || {}).values;
  if (!line) return;
  const top = out.key === "top";
  const color = top ? t.down : t.up;
  const vals = out.values;
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = 1.5;
  ctx.font = `600 11px ${t.fontUi}`;
  ctx.textAlign = "center";
  ctx.textBaseline = top ? "bottom" : "top";
  for (let c = 0; c < vals.length; c++) {
    const back = vals[c];
    if (!Number.isFinite(back) || !Number.isFinite(ends[c])) continue;
    const p1 = c - back, p2 = c - ends[c];
    if (p1 < 0 || p2 < g.from || p1 > g.to) continue;          // 前一个转折点在图上第一根以前的不画
    const x1 = g.x(p1), x2 = g.x(p2), y1 = g.y(line[p1]), y2 = g.y(line[p2]);
    if ([x1, x2, y1, y2].some((v) => v === null)) continue;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    for (const [x, y] of [[x1, y1], [x2, y2]]) {
      ctx.beginPath();
      ctx.arc(x, y, 2.5, 0, Math.PI * 2);
      ctx.fill();
    }
    if (onPrice || g.spacing >= 4) ctx.fillText(top ? "顶" : "底", x2, top ? y2 - 5 : y2 + 5);
  }
}

/** 背离在指标栏里的那一半：挂在那一栏的第一条线上（同一个刻度）。get() 返回 { res, t }。 */
export function divergenceLayer(get) {
  return new Layer((ctx, g) => {
    const { res, t } = get() || {};
    if (!res || !res.outputs) return;
    for (const out of res.outputs) if (out.style === "div") drawDivergence(ctx, g, t, res, out, null, false);
  }, "top");
}

// ------------------------------------------------------------ 筹码分布 ----
/** 筹码分布（指标「筹码分布」，后端 kind = "chips"）：贴着价格轴往左长，最长占窗格宽的 28%；成本低于最后一根收盘价的
 *  格子用涨的颜色（获利），高于的用跌的颜色（套牢），收盘价落在格子中间时按中点分；虚线是平均成本。
 *  p：{ lo, step, rows: [占比], close, avg }。 */
export function drawChips(ctx, g, t, p) {
  const rows = p.rows || [];
  if (!rows.length) return;
  const anchor = g.width - 2, maxW = g.width * 0.28;
  let top = 0;
  for (const v of rows) top = Math.max(top, v);
  if (!(top > 0)) return;
  for (let k = 0; k < rows.length; k++) {
    const lo = p.lo + k * p.step, hi = lo + p.step;
    const y1 = g.y(hi), y2 = g.y(lo);
    if (y1 === null || y2 === null) continue;
    const y = Math.min(y1, y2), hgt = Math.abs(y2 - y1);
    if (y > g.height || y + hgt < 0) continue;
    const w = (rows[k] / top) * maxW;
    if (w < 0.5) continue;
    ctx.fillStyle = alpha((lo + hi) / 2 <= p.close ? t.up : t.down, 0.5);
    ctx.fillRect(anchor - w, y + (hgt > 3 ? 0.5 : 0), w, Math.max(1, hgt - (hgt > 3 ? 1 : 0)));
  }
  const ya = g.y(p.avg);
  if (ya !== null) {
    ctx.strokeStyle = t.ink2;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(anchor - maxW, Math.round(ya) + 0.5);
    ctx.lineTo(anchor, Math.round(ya) + 0.5);
    ctx.stroke();
    ctx.setLineDash([]);
  }
}
