// 图上画的线：画法、点选拖动、存取（后端 /api/chart/drawings，按股票 × 图层存，图层 = 周期，砖形图等另起一层）。
//
// 每次改动是一批操作（add / update / remove / clear），后端存之前把原来的整份压进撤销栈（最多 100 步），所以撤销、重做
// 都是后端换整份；拿着旧的版本号来改会得到 409 和最新的一份（两个窗口开着同一张图时不互相盖掉），这里换上最新的再提示一句。
// 先在本地改、马上重画，后端回来再以它为准；没存上就退回后端那一份。
//
// 交互（Talyx 和常见看盘软件的做法）：选了工具以后在图上按下开始画——两点的线可以按住拖到第二点松开，也可以点两下；
// 平行通道第三下定宽度。画完回到箭头并选中刚画的那条。点线选中，拖把手改一个点、拖线身整条挪；Delete 删除，Esc 取消。
// 吸附打开时，点落在 K 线的开高低收附近（12 像素内）就吸过去。
// 事件：在图表容器上抢先（捕获阶段）收 pointerdown；是画线的操作就拦下后面的 mousedown / touchstart，图表库不会跟着平移。

import { alpha } from "../charts.js";
import { fmtPct, fmtPrice } from "../ui.js";
import { drawProfile, Layer } from "./layers.js";

export const LINE_KINDS = new Set(["trendline", "ray", "extended", "hline", "hray", "channel", "rect", "fib"]);
export const FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
export const PALETTE = ["c1", "c2", "c3", "c4", "c5", "c6", "up", "down"];
const HIT = { mouse: 6, touch: 14 };
const HANDLE = { r: 4.5, hit: { mouse: 8, touch: 18 } };
const MAGNET_PX = 12;
const DRAG_PX = 5;

export function colorOf(name, t) {
  if (!name) return t.series[0];
  if (name.startsWith("#")) return name;
  if (/^c[1-6]$/.test(name)) return t.series[Number(name[1]) - 1];
  return { up: t.up, down: t.down, muted: t.ink3, accent: t.series[2] }[name] || t.series[0];
}

/** 一条线能不能当警报的条件，能的话有几条（通道、矩形两条，斐波那契每个档位一条）和各叫什么。 */
export function alertLines(item) {
  if (!LINE_KINDS.has(item.kind)) return [];
  if (item.kind === "channel") return ["通道的第一条边", "通道的第二条边"];
  if (item.kind === "rect") return ["矩形的上边", "矩形的下边"];
  if (item.kind === "fib") return (item.style?.levels || FIB_LEVELS).map((lv) => `${lv} 档`);
  return ["这条线"];
}

function distToSeg(px, py, x1, y1, x2, y2) {
  const dx = x2 - x1, dy = y2 - y1;
  const len = dx * dx + dy * dy;
  let k = len ? ((px - x1) * dx + (py - y1) * dy) / len : 0;
  k = Math.max(0, Math.min(1, k));
  return Math.hypot(px - (x1 + k * dx), py - (y1 + k * dy));
}

/** 过 a、b 两点的直线延长到窗格左右边（left / right 决定往哪头延长）。 */
function extend(a, b, width, left, right) {
  if (Math.abs(b.x - a.x) < 1e-6) return [a, b];
  const slope = (b.y - a.y) / (b.x - a.x);
  const at = (x) => ({ x, y: a.y + slope * (x - a.x) });
  const lo = a.x <= b.x ? a : b, hi = a.x <= b.x ? b : a;
  return [left ? at(Math.min(lo.x, -10)) : lo, right ? at(Math.max(hi.x, width + 10)) : hi];
}

export class Drawings {
  /** cell：pane.js 的 ChartCell（给坐标换算、K 线、颜色）；host：工作台（当前工具、吸附、隐藏、选中变了的通知）。 */
  constructor(cell, host) {
    this.cell = cell;
    this.host = host;
    this.state = { version: 0, items: [], undo: 0, redo: 0 };
    this.key = null;              // "股票|图层"
    this.selected = null;         // id
    this.hover = null;
    this.draft = null;            // 正在画的 { kind, points, stage }
    this.drag = null;             // { id, handle, start, orig }
    this.profiles = new Map();    // 「成交量分布（选定区间）」的数据：id → { key, data }
    this.layer = new Layer((ctx, g) => this.paint(ctx, g), "top");
    this.busy = Promise.resolve();
  }

  get items() { return this.state.items; }
  get kinds() { return this.host.kinds; }

  // ------------------------------------------------------------ 存取 ----
  async load(symbol, layer, api) {
    const key = `${symbol}|${layer}`;
    if (this.key === key) return;
    this.key = key;
    this.symbol = symbol;
    this.layerName = layer;
    this.api = api;
    this.selected = null;
    this.draft = null;
    this.state = { version: 0, items: [], undo: 0, redo: 0 };
    try {
      const s = await api.drawings(symbol, layer);
      if (this.key === key) this.setState(s);
    } catch (e) {
      if (this.key === key) this.host.say(`图上画的线没取到：${e.message}`);
    }
  }

  setState(s) {
    this.state = { version: s.version, items: s.items || [], undo: s.undo || 0, redo: s.redo || 0 };
    if (this.selected && !this.items.some((d) => d.id === this.selected)) this.selected = null;
    this.layer.redraw();
    this.host.changed(this.cell);
  }

  /** 一批改动：先本地改、重画，再存。 */
  commit(ops, local) {
    const key = this.key;
    const prev = this.state;
    if (local) this.setState({ ...prev, items: local, undo: prev.undo + 1, redo: 0 });
    this.busy = this.busy.then(async () => {
      try {
        const s = await this.api.applyDrawings(this.symbol, this.layerName, prev.version, ops);
        if (this.key === key) this.setState(s);
      } catch (e) {
        if (this.key !== key) return;
        if (e.status === 409 && e.current) {
          this.setState(e.current);
          this.host.say("图上的线在别的窗口里改过，已经换成最新的一份，刚才这一下没存");
        } else {
          this.setState(prev);
          this.host.say(`没存上：${e.message}`);
        }
      }
    });
    return this.busy;
  }

  async step(dir) {
    const key = this.key;
    if (!key) return;
    await this.busy;
    try {
      const s = dir === "undo" ? await this.api.undoDrawings(this.symbol, this.layerName)
        : await this.api.redoDrawings(this.symbol, this.layerName);
      if (this.key === key) this.setState(s);
    } catch (e) {
      this.host.say(`${dir === "undo" ? "撤销" : "重做"}没成功：${e.message}`);
    }
  }

  add(item) {
    return this.commit([{ op: "add", item }], [...this.items, item]);
  }

  update(item) {
    return this.commit([{ op: "update", id: item.id, item }], this.items.map((d) => (d.id === item.id ? item : d)));
  }

  remove(id) {
    if (this.selected === id) this.selected = null;
    return this.commit([{ op: "remove", id }], this.items.filter((d) => d.id !== id));
  }

  clear() {
    if (!this.items.length) return null;
    this.selected = null;
    return this.commit([{ op: "clear" }], []);
  }

  selectedItem() { return this.items.find((d) => d.id === this.selected) || null; }

  select(id) {
    this.selected = id;
    this.layer.redraw();
    this.host.selectionChanged(this.cell, this.selectedItem());
  }

  // ------------------------------------------------------------ 坐标 ----
  /** 点 {t, p} → 窗格里的像素。 */
  xy(p) {
    const g = this.cell.geo();
    if (!g) return null;
    const i = this.cell.indexOf(p.t);
    if (i === null) return null;
    const x = g.x(i), y = g.y(p.p);
    return x === null || y === null ? null : { x, y };
  }

  /** 像素 → 点 {t, p}：横向落到最近的一根 K 线上（存的是那根的日期）；吸附打开时价格吸到开高低收。 */
  pointAt(x, y) {
    const g = this.cell.geo();
    const bars = this.cell.bars;
    if (!g || !bars || !bars.t.length) return null;
    const n = bars.t.length;
    let i = Math.round(g.logical(x) ?? n - 1);
    i = Math.max(0, Math.min(n - 1, i));
    let p = g.price(y);
    if (p === null) return null;
    if (this.host.magnet()) {
      let best = null;
      for (const v of [bars.o[i], bars.h[i], bars.l[i], bars.c[i]]) {
        const vy = g.y(v);
        if (vy === null) continue;
        const d = Math.abs(vy - y);
        if (d <= MAGNET_PX && (!best || d < best.d)) best = { v, d };
      }
      if (best) p = best.v;
    }
    const digits = this.cell.digits || 2;
    return { t: bars.d[i], p: Number(p.toFixed(Math.min(8, digits + 2))) };
  }

  // ------------------------------------------------------------ 画 ----
  paint(ctx, g) {
    if (this.host.hidden()) return;
    const t = this.cell.t;
    if (!t) return;
    const list = this.draft ? [...this.items, { ...this.draft, id: "__draft", style: {} }] : this.items;
    for (const d of list) {
      if (d.style?.hidden) continue;
      this.paintOne(ctx, g, t, d, d.id === this.selected || d.id === "__draft", d.id === this.hover);
    }
  }

  pts(d, g) {
    return d.points.map((p) => {
      const i = this.cell.indexOf(p.t);
      if (i === null) return null;
      const x = g.x(i), y = g.y(p.p);
      return x === null || y === null ? null : { x, y, t: p.t, p: p.p, i };
    });
  }

  /** 一条线由哪些线段组成（画、点选都用）：[{a, b}]，另外 rects（填色的方块）、labels（字）。 */
  shape(d, g) {
    const P = this.pts(d, g);
    if (P.some((p) => p === null)) return null;
    const st = d.style || {};
    const out = { segs: [], rects: [], labels: [], handles: P };
    const W = g.width, H = g.height;
    switch (d.kind) {
      case "trendline": case "arrow": {
        const [a, b] = d.kind === "trendline" ? extend(P[0], P[1], W, st.extend_left, st.extend_right) : P;
        out.segs.push({ a, b, arrow: d.kind === "arrow" });
        break;
      }
      case "ray": {
        const forward = P[1].x >= P[0].x;
        const [a, b] = extend(P[0], P[1], W, !forward, forward);
        out.segs.push({ a, b });
        break;
      }
      case "extended": {
        const [a, b] = extend(P[0], P[1], W, true, true);
        out.segs.push({ a, b });
        break;
      }
      case "hline":
        out.segs.push({ a: { x: -10, y: P[0].y }, b: { x: W + 10, y: P[0].y } });
        out.labels.push({ x: W - 4, y: P[0].y - 3, text: fmtPrice(P[0].p, this.cell.digits), align: "right" });
        break;
      case "hray":
        out.segs.push({ a: P[0], b: { x: W + 10, y: P[0].y } });
        out.labels.push({ x: W - 4, y: P[0].y - 3, text: fmtPrice(P[0].p, this.cell.digits), align: "right" });
        break;
      case "vline":
        out.segs.push({ a: { x: P[0].x, y: -10 }, b: { x: P[0].x, y: H + 10 } });
        break;
      case "channel": {
        const [a, b] = extend(P[0], P[1], W, st.extend_left, st.extend_right);
        const slope = Math.abs(P[1].x - P[0].x) < 1e-6 ? 0 : (P[1].y - P[0].y) / (P[1].x - P[0].x);
        const dy = P[2].y - (P[0].y + slope * (P[2].x - P[0].x));
        out.segs.push({ a, b }, { a: { x: a.x, y: a.y + dy }, b: { x: b.x, y: b.y + dy } });
        out.fill = [a, b, { x: b.x, y: b.y + dy }, { x: a.x, y: a.y + dy }];
        break;
      }
      case "rect": {
        const x1 = Math.min(P[0].x, P[1].x), x2 = st.extend_right ? W + 10 : Math.max(P[0].x, P[1].x);
        const y1 = Math.min(P[0].y, P[1].y), y2 = Math.max(P[0].y, P[1].y);
        out.rects.push({ x: x1, y: y1, w: x2 - x1, h: y2 - y1 });
        out.segs.push({ a: { x: x1, y: y1 }, b: { x: x2, y: y1 } }, { a: { x: x1, y: y2 }, b: { x: x2, y: y2 } },
          { a: { x: x1, y: y1 }, b: { x: x1, y: y2 } }, { a: { x: x2, y: y1 }, b: { x: x2, y: y2 } });
        break;
      }
      case "fib": {
        const levels = st.levels || FIB_LEVELS;
        const x1 = Math.min(P[0].x, P[1].x);
        for (const lv of levels) {
          const price = P[1].p + (P[0].p - P[1].p) * lv;
          const y = g.y(price);
          if (y === null) continue;
          out.segs.push({ a: { x: x1, y }, b: { x: W + 10, y }, thin: true });
          out.labels.push({ x: x1 + 4, y: y - 3, text: `${lv}  ${fmtPrice(price, this.cell.digits)}`, align: "left" });
        }
        out.segs.push({ a: P[0], b: P[1], dash: true });
        break;
      }
      case "text":
        out.text = { x: P[0].x, y: P[0].y, text: d.text || "" };
        break;
      case "measure": {
        const x1 = Math.min(P[0].x, P[1].x), x2 = Math.max(P[0].x, P[1].x);
        const y1 = Math.min(P[0].y, P[1].y), y2 = Math.max(P[0].y, P[1].y);
        out.rects.push({ x: x1, y: y1, w: x2 - x1, h: y2 - y1, measure: P[1].p >= P[0].p ? "up" : "down" });
        out.segs.push({ a: P[0], b: P[1], dash: true });
        const dp = P[1].p - P[0].p;
        const pct = P[0].p ? (dp / P[0].p) * 100 : null;
        const bars = Math.abs(P[1].i - P[0].i);
        out.labels.push({ x: (x1 + x2) / 2, y: (P[1].p >= P[0].p ? y1 : y2 + 14) - 5, align: "center", box: true,
          text: `${dp >= 0 ? "+" : ""}${fmtPrice(dp, this.cell.digits)}（${pct === null ? "--" : fmtPct(pct)}）· ${bars} 根` });
        break;
      }
      case "vprofile": {
        const x1 = Math.min(P[0].x, P[1].x), x2 = Math.max(P[0].x, P[1].x);
        out.rects.push({ x: x1, y: 0, w: x2 - x1, h: H, ghost: true });
        out.profile = { x1, x2 };
        break;
      }
      default:
        return null;
    }
    return out;
  }

  paintOne(ctx, g, t, d, selected, hover) {
    const sh = this.shape(d, g);
    if (!sh) return;
    const st = d.style || {};
    const color = colorOf(st.color, t);
    const width = (st.width || 1) + (hover && !selected ? 0.5 : 0);
    ctx.lineWidth = width;
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    if (sh.fill) {
      ctx.fillStyle = alpha(color, 0.08);
      ctx.beginPath();
      sh.fill.forEach((p, k) => (k ? ctx.lineTo(p.x, p.y) : ctx.moveTo(p.x, p.y)));
      ctx.closePath();
      ctx.fill();
    }
    for (const r of sh.rects) {
      if (r.measure) ctx.fillStyle = alpha(r.measure === "up" ? t.up : t.down, 0.12);
      else ctx.fillStyle = alpha(color, r.ghost ? 0.04 : (st.fill === false ? 0 : 0.08));
      ctx.fillRect(r.x, r.y, r.w, r.h);
    }
    if (sh.profile) {
      const prof = this.profileFor(d);
      if (prof) drawProfile(ctx, g, t, prof, { anchor: sh.profile.x1, maxW: Math.max(8, sh.profile.x2 - sh.profile.x1) });
    }
    for (const s of sh.segs) {
      ctx.lineWidth = s.thin ? 1 : width;
      ctx.setLineDash(st.dash || s.dash ? [5, 4] : []);
      ctx.beginPath();
      ctx.moveTo(s.a.x, s.a.y);
      ctx.lineTo(s.b.x, s.b.y);
      ctx.stroke();
      if (s.arrow) {
        const ang = Math.atan2(s.b.y - s.a.y, s.b.x - s.a.x), L = 9 + width * 2;
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.moveTo(s.b.x, s.b.y);
        ctx.lineTo(s.b.x - L * Math.cos(ang - 0.45), s.b.y - L * Math.sin(ang - 0.45));
        ctx.moveTo(s.b.x, s.b.y);
        ctx.lineTo(s.b.x - L * Math.cos(ang + 0.45), s.b.y - L * Math.sin(ang + 0.45));
        ctx.stroke();
      }
    }
    ctx.setLineDash([]);
    ctx.font = `11px ${t.fontUi}`;
    for (const l of sh.labels) {
      ctx.textAlign = l.align;
      ctx.textBaseline = "alphabetic";
      if (l.box) {
        const w = ctx.measureText(l.text).width + 10;
        ctx.fillStyle = alpha(t.surface.startsWith("#") ? t.surface : "#000000", 0.85);
        ctx.fillRect(l.x - w / 2, l.y - 12, w, 16);
        ctx.fillStyle = t.ink;
      } else ctx.fillStyle = color;
      ctx.fillText(l.text, l.x, l.y);
    }
    if (sh.text) {
      ctx.font = `12px ${t.fontUi}`;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      const lines = sh.text.text.split("\n").slice(0, 6);
      const w = Math.max(...lines.map((s) => ctx.measureText(s).width)) + 12;
      const hgt = lines.length * 16 + 6;
      ctx.fillStyle = alpha(color, 0.14);
      ctx.fillRect(sh.text.x, sh.text.y - hgt / 2, w, hgt);
      ctx.strokeStyle = alpha(color, 0.6);
      ctx.lineWidth = 1;
      ctx.strokeRect(sh.text.x + 0.5, sh.text.y - hgt / 2 + 0.5, w - 1, hgt - 1);
      ctx.fillStyle = t.ink;
      lines.forEach((s, k) => ctx.fillText(s, sh.text.x + 6, sh.text.y - hgt / 2 + 11 + k * 16));
      sh.textBox = { x: sh.text.x, y: sh.text.y - hgt / 2, w, h: hgt };
    }
    if (selected) {                       // 选中：把手（橙色只用在选中上）
      ctx.fillStyle = t.surface;
      ctx.strokeStyle = t.ember;
      ctx.lineWidth = 1.5;
      for (const p of sh.handles) {
        if (!p) continue;
        ctx.beginPath();
        ctx.arc(p.x, p.y, HANDLE.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    }
  }

  profileFor(d) {
    const [a, b] = d.points;
    const from = a.t < b.t ? a.t : b.t, to = a.t < b.t ? b.t : a.t;
    const key = `${from}|${to}|${d.style?.rows || 24}`;
    const got = this.profiles.get(d.id);
    if (got && got.key === key) return got.data;
    if (!got || got.key !== key) {
      this.profiles.set(d.id, { key, data: got?.data || null });
      this.api.profile({ symbol: this.symbol, period: this.cell.spec.period, from: from.slice(0, 10), to: to.slice(0, 10),
        rows: d.style?.rows || 24, adjust: this.cell.spec.adjust || "qfq" })
        .then((data) => { const cur = this.profiles.get(d.id); if (cur && cur.key === key) { cur.data = data; this.layer.redraw(); } })
        .catch(() => {});
    }
    return got?.data || null;
  }

  // ------------------------------------------------------------ 点选 ----
  hit(x, y, touch) {
    const g = this.cell.geo();
    if (!g || this.host.hidden()) return null;
    const tol = touch ? HIT.touch : HIT.mouse;
    const htol = touch ? HANDLE.hit.touch : HANDLE.hit.mouse;
    const order = [...this.items].reverse();
    // 先看选中那条的把手
    const sel = this.selectedItem();
    if (sel) {
      const P = this.pts(sel, g);
      for (let k = 0; k < P.length; k++) if (P[k] && Math.hypot(P[k].x - x, P[k].y - y) <= htol) return { id: sel.id, handle: k };
    }
    for (const d of order) {
      if (d.style?.hidden) continue;
      const sh = this.shape(d, g);
      if (!sh) continue;
      if (sh.segs.some((s) => distToSeg(x, y, s.a.x, s.a.y, s.b.x, s.b.y) <= tol)) return { id: d.id, handle: null };
      if (sh.rects.some((r) => !r.ghost && x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h)) return { id: d.id, handle: null };
      if (sh.profile && x >= sh.profile.x1 && x <= sh.profile.x2) return { id: d.id, handle: null };
      if (d.kind === "text") {
        const p = sh.handles[0];
        const w = Math.max(40, (d.text || "").length * 12 + 12);
        if (x >= p.x - 4 && x <= p.x + w && Math.abs(y - p.y) <= 14) return { id: d.id, handle: null };
      }
    }
    return null;
  }

  // ------------------------------------------------------------ 事件 ----
  bind(el) {
    const local = (e) => {
      const r = this.cell.paneRect();
      return r ? { x: e.clientX - r.left, y: e.clientY - r.top, inside: e.clientX >= r.left && e.clientX <= r.right
        && e.clientY >= r.top && e.clientY <= r.bottom } : null;
    };
    let grabbing = false;
    const block = (e) => { if (grabbing) { e.stopPropagation(); if (e.cancelable) e.preventDefault(); } };
    for (const type of ["mousedown", "mousemove", "mouseup", "touchstart", "touchmove", "touchend"]) {
      el.addEventListener(type, block, { capture: true, passive: false });
    }

    el.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      const at = local(e);
      if (!at || !at.inside) return;
      const touch = e.pointerType !== "mouse";
      const tool = this.host.tool();
      this.host.activate(this.cell);
      if (tool && tool !== "cursor") {
        grabbing = true;
        e.stopPropagation();
        e.preventDefault();
        el.setPointerCapture?.(e.pointerId);
        this.startDraw(tool, at, e);
        return;
      }
      if (this.draft) return;
      const hit = this.hit(at.x, at.y, touch);
      if (!hit) {
        if (this.selected) this.select(null);
        return;
      }
      const item = this.items.find((d) => d.id === hit.id);
      if (this.selected !== hit.id) this.select(hit.id);
      if (!item || item.style?.locked) return;
      grabbing = true;
      e.stopPropagation();
      e.preventDefault();
      el.setPointerCapture?.(e.pointerId);
      this.drag = { id: hit.id, handle: hit.handle, start: at, orig: JSON.parse(JSON.stringify(item)), moved: false };
    }, { capture: true });

    el.addEventListener("pointermove", (e) => {
      const at = local(e);
      if (!at) return;
      if (this.draft) {
        if (this.draft.pressed || this.draft.waiting) this.moveDraft(at);
        return;
      }
      if (this.drag) {
        this.moveDrag(at);
        return;
      }
      if (e.pointerType === "mouse" && at.inside) {
        const tool = this.host.tool();
        const hit = tool && tool !== "cursor" ? null : this.hit(at.x, at.y, false);
        const hid = hit ? hit.id : null;
        if (hid !== this.hover) { this.hover = hid; this.layer.redraw(); }
        el.style.cursor = tool && tool !== "cursor" ? "crosshair" : hit ? (hit.handle !== null ? "grab" : "move") : "";
      }
    });

    const up = (e) => {
      const at = local(e);
      if (this.draft && at) this.upDraft(at, e);
      else if (this.drag) this.endDrag();
      grabbing = Boolean(this.draft && this.draft.pressed);
      if (!this.draft) grabbing = false;
      if (el.hasPointerCapture?.(e.pointerId)) el.releasePointerCapture(e.pointerId);
    };
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", () => {
      grabbing = false;
      if (this.drag) { this.restoreDrag(); }
      this.draft = null;
      this.layer.redraw();
    });
    el.addEventListener("pointerleave", () => { if (this.hover) { this.hover = null; this.layer.redraw(); } });
  }

  startDraw(kind, at) {
    const spec = this.kinds.get(kind);
    const p = this.pointAt(at.x, at.y);
    if (!spec || !p) return;
    if (this.draft && this.draft.kind === kind && this.draft.waiting) {      // 点第二下 / 第三下
      this.draft.points[this.draft.stage] = p;
      this.draft.pressed = true;
      this.draft.downAt = at;
      this.layer.redraw();
      return;
    }
    if (spec.points === 1) {
      this.finish({ kind, points: [p] });
      return;
    }
    this.draft = { kind, points: Array.from({ length: spec.points }, () => ({ ...p })), stage: 1, pressed: true, waiting: false, downAt: at };
    this.layer.redraw();
  }

  moveDraft(at) {
    const p = this.pointAt(at.x, at.y);
    if (!p) return;
    const d = this.draft;
    for (let k = d.stage; k < d.points.length; k++) d.points[k] = { ...p };
    this.layer.redraw();
  }

  upDraft(at) {
    const d = this.draft;
    const moved = d.downAt && Math.hypot(at.x - d.downAt.x, at.y - d.downAt.y) > DRAG_PX;
    d.pressed = false;
    if (!moved && d.stage === 1 && !d.waiting) {       // 点了一下：等第二下
      d.waiting = true;
      return;
    }
    const p = this.pointAt(at.x, at.y);
    if (p) d.points[d.stage] = p;
    if (d.stage + 1 < d.points.length) {
      d.stage += 1;
      d.waiting = true;
      for (let k = d.stage; k < d.points.length; k++) d.points[k] = { ...d.points[d.stage - 1] };
      this.layer.redraw();
      return;
    }
    this.finish({ kind: d.kind, points: d.points });
  }

  async finish({ kind, points }) {
    this.draft = null;
    let text = "";
    if (kind === "text") {
      text = await this.host.askText("写一段文字标注", "");
      if (!text) { this.layer.redraw(); this.host.toolDone(); return; }
    }
    const item = { id: newId(), kind, points: points.map((p) => ({ t: p.t, p: p.p })), style: { color: this.host.color() }, text };
    if (points.length === 2 && points[0].t === points[1].t && points[0].p === points[1].p && kind !== "vprofile") {
      this.layer.redraw();
      this.host.toolDone();
      return;                                           // 两点重合，什么也没画
    }
    this.selected = item.id;
    this.host.toolDone();
    await this.add(item);
    this.host.selectionChanged(this.cell, this.selectedItem());
  }

  cancelDraft() {
    if (!this.draft) return false;
    this.draft = null;
    this.layer.redraw();
    return true;
  }

  moveDrag(at) {
    const dr = this.drag;
    if (!dr.moved && Math.hypot(at.x - dr.start.x, at.y - dr.start.y) < DRAG_PX) return;
    dr.moved = true;
    const g = this.cell.geo();
    const bars = this.cell.bars;
    const item = this.items.find((d) => d.id === dr.id);
    if (!item || !g || !bars) return;
    if (dr.handle !== null) {
      const p = this.pointAt(at.x, at.y);
      if (p) item.points[dr.handle] = p;
    } else {
      const n = bars.t.length;
      const di = Math.round((g.logical(at.x) ?? 0) - (g.logical(dr.start.x) ?? 0));
      const p0 = g.price(dr.start.y), p1 = g.price(at.y);
      const dp = p0 === null || p1 === null ? 0 : p1 - p0;
      item.points = dr.orig.points.map((p) => {
        const i = this.cell.indexOf(p.t);
        const j = Math.max(0, Math.min(n - 1, Math.round(i) + di));
        return { t: bars.d[j], p: Number((p.p + dp).toFixed(Math.min(8, (this.cell.digits || 2) + 2))) };
      });
    }
    this.layer.redraw();
  }

  endDrag() {
    const dr = this.drag;
    this.drag = null;
    if (!dr || !dr.moved) return;
    const item = this.items.find((d) => d.id === dr.id);
    if (item) this.update({ ...item, points: item.points.map((p) => ({ t: p.t, p: p.p })) });
  }

  restoreDrag() {
    const dr = this.drag;
    this.drag = null;
    if (!dr) return;
    const at = this.items.findIndex((d) => d.id === dr.id);
    if (at >= 0) this.items[at] = dr.orig;
    this.layer.redraw();
  }
}

export function newId() {
  const a = new Uint8Array(9);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"[b % 62]).join("");
}
