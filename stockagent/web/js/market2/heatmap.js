// 热力图（看板总览）：自己写的 squarified treemap，面积 = 市值或成交额，颜色 = 涨跌幅。
//
// 排法照 Bruls、Huizing、van Wijk（2000）的 "Squarified Treemaps"：按面积从大到小，一行一行沿着剩下那块的短边排，
// 一行里的块加到"再加一块就让这一行里最扁的那块更扁"为止，这样块都尽量接近正方形，大小好比。
// 颜色：涨跌色和卡片底色按比例混（color-mix），涨跌幅从 0 到 cap（板块 3%、个股 5%）混入 12% → 55%，再大不加深。
// 最多 55% 的依据：格子上的字用 --text，2026-12-09 按 app.css 的色值算过对比度：深色主题的绿色混 55% 时是 5.34，
// 混 65% 就掉到 4.25（低于 WCAG AA 的 4.5）；深色的红、浅色的红绿混 55% 时都在 6.9 以上。平盘用 --raised。
// 分组（美股按 GICS 行业）：先把各组当成一块排，组里再排一次；组的左上角留一行写组名（放得下才写）。
//
// 格子是按钮，但不进 Tab 键的顺序（几百个格子挨个按 Tab 没法用）：键盘和读屏用「列表」那一种看法（overview.js）。

import { fmtPct, h, isNum } from "../ui.js";

/** values 从大到小排好、都大于 0；在 (x, y, w, h) 里排开，返回和 values 一一对应的 { x, y, w, h }。 */
export function squarify(values, x, y, w, hgt) {
  const out = new Array(values.length);
  const total = values.reduce((a, b) => a + b, 0);
  if (!values.length || total <= 0 || w <= 0 || hgt <= 0) return values.map(() => ({ x, y, w: 0, h: 0 }));
  const scale = (w * hgt) / total;
  const area = values.map((v) => v * scale);
  // 一行的面积和是 sum、最大最小的块是 big / small、沿着长度为 side 的边排时，最扁的那块的长宽比
  const worst = (big, small, sum, side) => {
    const s2 = sum * sum;
    const w2 = side * side;
    return Math.max((w2 * big) / s2, s2 / (w2 * small));
  };
  let i = 0;
  let rx = x;
  let ry = y;
  let rw = w;
  let rh = hgt;
  while (i < area.length) {
    const side = Math.min(rw, rh);
    let j = i + 1;
    let sum = area[i];
    let ratio = worst(area[i], area[i], sum, side);
    while (j < area.length) {
      const next = worst(area[i], area[j], sum + area[j], side);
      if (next > ratio) break;
      sum += area[j];
      ratio = next;
      j += 1;
    }
    if (j >= area.length) sum = area.slice(i).reduce((a, b) => a + b, 0);
    if (rw >= rh) {                       // 竖着排一列，贴左边
      const cw = Math.min(rw, sum / rh);
      let cy = ry;
      for (let k = i; k < j; k += 1) {
        const hh = k === j - 1 ? ry + rh - cy : area[k] / cw;
        out[k] = { x: rx, y: cy, w: cw, h: hh };
        cy += hh;
      }
      rx += cw;
      rw -= cw;
    } else {                              // 横着排一行，贴上边
      const ch = Math.min(rh, sum / rw);
      let cx = rx;
      for (let k = i; k < j; k += 1) {
        const ww = k === j - 1 ? rx + rw - cx : area[k] / ch;
        out[k] = { x: cx, y: ry, w: ww, h: ch };
        cx += ww;
      }
      ry += ch;
      rh -= ch;
    }
    i = j;
  }
  return out;
}

/** 涨跌幅 → 格子的底色（CSS 值）。 */
export function heatColor(pct, cap) {
  if (!isNum(pct) || pct === 0) return "var(--raised)";
  const k = Math.min(Math.abs(pct) / cap, 1);
  return `color-mix(in srgb, var(${pct > 0 ? "--up" : "--down"}) ${Math.round(12 + 43 * k)}%, var(--card))`;
}

/** 图例：从跌到涨 7 格，两头和中间写数。 */
export function heatLegend(cap) {
  const steps = [-1, -2 / 3, -1 / 3, 0, 1 / 3, 2 / 3, 1];
  return h("div", { class: "m2-legend", "aria-label": `颜色：跌 ${cap}% 及以上最深，涨 ${cap}% 及以上最深` },
    h("span", { class: "m2-legend-end" }, `-${cap}%`),
    h("span", { class: "m2-legend-bar" }, ...steps.map((s) => h("i", { style: { background: heatColor(s * cap, cap) } }))),
    h("span", { class: "m2-legend-end" }, `+${cap}%`));
}

const GROUP_HEAD = 18;      // 组名那一行的高度（11 号字 + 上下各 3）

/** 在 box 里画热力图。items：[{ key, name, size, change_pct, group? }]，size 都大于 0。
 *  opts：cap（颜色最深的涨跌幅）、onPick(item)（鼠标点一下；触屏第一下先选中、看读数，再点一下才算）、
 *  onHover(item | null)。box 的宽高由样式定；宽度变了自己重排。返回 { select(key), destroy() }。 */
export function heatmap(box, items, { cap = 3, onPick, onHover } = {}) {
  let selected = null;
  let pointer = "mouse";
  let lastWidth = 0;
  const tiles = new Map();          // key -> 按钮

  const grouped = items.some((it) => it.group);
  const layout = () => {
    const W = box.clientWidth;
    const H = box.clientHeight;
    if (!W || !H) return;
    lastWidth = W;
    tiles.clear();
    const nodes = [];
    const place = (list, x, y, w, hh) => {
      const rects = squarify(list.map((it) => it.size), x, y, w, hh);
      list.forEach((it, k) => nodes.push(tile(it, rects[k])));
    };
    if (grouped) {
      const groups = new Map();
      for (const it of items) {
        const g = it.group || "其他";
        if (!groups.has(g)) groups.set(g, { name: g, items: [], size: 0 });
        const e = groups.get(g);
        e.items.push(it);
        e.size += it.size;
      }
      const list = [...groups.values()].sort((a, b) => b.size - a.size);
      const rects = squarify(list.map((g) => g.size), 0, 0, W, H);
      list.forEach((g, k) => {
        const r = rects[k];
        const head = r.w >= 64 && r.h >= 48 ? GROUP_HEAD : 0;
        if (head) {
          nodes.push(h("div", { class: "m2-heat-group", style: { left: `${r.x}px`, top: `${r.y}px`, width: `${Math.max(0, r.w - 1)}px` } },
            g.name));
        }
        place(g.items, r.x, r.y + head, r.w, r.h - head);
      });
    } else {
      place(items, 0, 0, W, H);
    }
    box.replaceChildren(...nodes);
    if (selected && tiles.has(selected)) tiles.get(selected).classList.add("is-on");
  };

  const tile = (it, r) => {
    const w = Math.max(0, r.w - 1);
    const hh = Math.max(0, r.h - 1);
    const size = w >= 120 && hh >= 60 ? "l" : w >= 52 && hh >= 32 ? "m" : w >= 34 && hh >= 16 ? "s" : "";
    const b = h("button", { type: "button", class: `m2-tile${size ? ` t-${size}` : ""}`, tabindex: "-1",
      "aria-label": `${it.name} ${fmtPct(it.change_pct)}`,
      style: { left: `${r.x}px`, top: `${r.y}px`, width: `${w}px`, height: `${hh}px`, background: heatColor(it.change_pct, cap) },
      onPointerenter: (e) => { if (e.pointerType === "mouse" && onHover) onHover(it); },
      onClick: () => {
        if (pointer !== "mouse" && selected !== it.key) { select(it.key); if (onHover) onHover(it); return; }
        if (onPick) onPick(it);
      } },
      size ? h("span", { class: "nm" }, it.name) : null,
      size && size !== "s" ? h("span", { class: "pc" }, fmtPct(it.change_pct)) : null);
    tiles.set(it.key, b);
    return b;
  };

  const select = (key) => {
    if (selected && tiles.has(selected)) tiles.get(selected).classList.remove("is-on");
    selected = key;
    if (key && tiles.has(key)) tiles.get(key).classList.add("is-on");
  };

  const onDown = (e) => { pointer = e.pointerType || "mouse"; };
  const onLeave = (e) => { if (e.pointerType === "mouse" && onHover) onHover(null); };
  box.addEventListener("pointerdown", onDown, true);
  box.addEventListener("pointerleave", onLeave);
  let frame = 0;
  const ro = new ResizeObserver(() => {
    if (Math.abs(box.clientWidth - lastWidth) < 2) return;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(layout);
  });
  ro.observe(box);
  layout();
  return {
    select,
    destroy() {
      ro.disconnect();
      cancelAnimationFrame(frame);
      box.removeEventListener("pointerdown", onDown, true);
      box.removeEventListener("pointerleave", onLeave);
    },
  };
}
