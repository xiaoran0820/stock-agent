// 笔记本格子的输出（nbformat 4 的 stream / display_data / execute_result / error）。
//
// 显示的东西取最丰富的那种：自带的图（application/vnd.kanpan.chart+json，worker.py 的 chart()）→ 表格
// （application/vnd.kanpan.table+json，DataFrame、Series、数组）→ 图片（image/png，matplotlib）→ 文字（text/plain）。
// 不显示 HTML（导入的笔记本里可能有别人写的 HTML 输出，这里一律当文字）；文字一律 textContent。
// 自带的图用 SVG 画，不加依赖；颜色取 app.css 的数据色 --series-1~8，深浅两套跟着主题走。

import { append, fmtBig, h } from "../ui.js";

export const MIME = { table: "application/vnd.kanpan.table+json", chart: "application/vnd.kanpan.chart+json" };
const SVG_NS = "http://www.w3.org/2000/svg";
const ANSI = /\x1b\[[0-9;?]*[A-Za-z]/g;

/** 终端控制符：颜色去掉；\r（进度条）只留最后一次写的那段，和 Jupyter 一样。 */
export function cleanText(text) {
  const s = String(text == null ? "" : text).replace(ANSI, "");
  if (!s.includes("\r")) return s;
  return s.split("\n").map((line) => {
    const body = line.endsWith("\r") ? line.slice(0, -1) : line;
    const i = body.lastIndexOf("\r");
    return i < 0 ? body : body.slice(i + 1);
  }).join("\n");
}

const joinText = (v) => (Array.isArray(v) ? v.join("") : String(v == null ? "" : v));

export function renderOutput(out) {
  const kind = out && out.output_type;
  if (kind === "stream") {
    return h("pre", { class: `rt-out rt-stream${out.name === "stderr" ? " is-stderr" : ""}` }, cleanText(joinText(out.text)));
  }
  if (kind === "error") return renderError(out);
  if (kind === "display_data" || kind === "execute_result") return renderData(out.data || {});
  return h("pre", { class: "rt-out rt-stream is-stderr" }, "（这条输出的格式不认识）");
}

function renderError(out) {
  const interrupted = out.ename === "KeyboardInterrupt";
  const lines = (out.traceback || []).map((l) => cleanText(l));
  const head = interrupted ? "被中断了" : `${out.ename || "错误"}${out.evalue ? `: ${cleanText(out.evalue)}` : ""}`;
  // 调用栈最后一行通常就是"类型: 说明"，和标题重复了就不再列（中断的标题是"被中断了"，最后一行是 KeyboardInterrupt）
  const last = lines.length ? lines[lines.length - 1].trim() : "";
  if (last && (last === head.trim() || (interrupted && last.startsWith("KeyboardInterrupt")))) lines.pop();
  return h("div", { class: `rt-out rt-error${interrupted ? " is-interrupt" : ""}` },
    h("div", { class: "rt-error-head" }, head),
    lines.length ? h("pre", { class: "rt-trace" }, lines.join("\n")) : null);
}

function renderData(data) {
  if (data[MIME.chart]) {
    try { return renderChart(data[MIME.chart]); } catch (e) { /* 坏的图退回文字 */ }
  }
  if (data[MIME.table]) {
    try { return renderTable(data[MIME.table]); } catch (e) { /* 退回文字 */ }
  }
  const png = data["image/png"];
  if (typeof png === "string" && /^[A-Za-z0-9+/=\s]+$/.test(png)) {
    return h("div", { class: "rt-out rt-figure" }, h("img", { src: `data:image/png;base64,${png.replace(/\s+/g, "")}`, alt: "图" }));
  }
  if (data["text/plain"] !== undefined) return h("pre", { class: "rt-out rt-text" }, cleanText(joinText(data["text/plain"])));
  const kinds = Object.keys(data).join("、") || "空的";
  return h("pre", { class: "rt-out rt-stream is-stderr" }, `（这种输出这里显示不了：${kinds}）`);
}

// ---------------------------------------------------------------- 表格 ----
const TYPE_NAME = { int: "整数", float: "小数", bool: "是 / 否", date: "日期时间", text: "文字" };
const MISSING = { float: "NaN", date: "NaT", int: "NaN", bool: "None", text: "None" };

function fmtCell(v, type) {
  if (v === null || v === undefined) return h("span", { class: "rt-na" }, MISSING[type] || "None");
  if (typeof v === "boolean") return v ? "True" : "False";
  if (typeof v === "number") {
    if (!Number.isFinite(v)) return String(v);
    if (Number.isInteger(v)) return type === "float" && Math.abs(v) < 1e15 ? v.toFixed(1) : String(v);   // 小数列的 10 写成 10.0，和 pandas 一样
    const a = Math.abs(v);
    if (a >= 1e15 || a < 1e-4) return v.toExponential(4);
    return String(Number(v.toFixed(6)));
  }
  if (type === "date" && typeof v === "string") {
    if (/T00:00:00(\.0+)?Z?$/.test(v)) return v.slice(0, 10);
    return v.replace("T", " ").replace(/\.0+(?=Z?$)/, "");
  }
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

export function renderTable(t, { caption = true } = {}) {
  const [nrows, ncols] = t.shape || [t.rows.length, t.columns.length];
  const cols = t.columns || [];
  const table = h("table", { class: "data rt-table" },
    h("thead", {}, h("tr", {}, h("th", { class: "rt-rowno", "aria-label": "行号" }, ""),
      ...cols.map((c) => h("th", { class: c.type === "text" || c.type === "date" ? "is-text" : null,
        title: `${TYPE_NAME[c.type] || c.type}${c.missing ? `，缺 ${c.missing} 个` : ""}` }, c.name)))),
    h("tbody", {}, ...(t.rows || []).map((row, i) => h("tr", {}, h("td", { class: "rt-rowno" }, String(i)),
      ...row.map((v, j) => {
        const type = (cols[j] || {}).type;
        const text = type === "text" || type === "date";
        return h("td", { class: text ? "text" : null, title: text && typeof v === "string" && v.length > 40 ? v : null }, fmtCell(v, type));
      })))));
  const note = caption ? h("div", { class: "rt-caption" },
    `${nrows.toLocaleString()} 行 × ${ncols.toLocaleString()} 列`,
    t.truncated ? `，只显示前 ${(t.rows || []).length} 行` : "") : null;
  return h("div", { class: "rt-out rt-tablebox" }, h("div", { class: "table-wrap" }, table), note);
}

// ------------------------------------------------------------ 自带的图 ----
const PAD = { top: 10, right: 14, bottom: 26, left: 56 };
const HEIGHT = 260;

function svg(tag, attrs = {}) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== null && v !== undefined) el.setAttribute(k, String(v));
  return el;
}

/** 刻度：取 1、2、5 × 10^n 里离 (max - min) / 目标格数 最近的那个步长（Heckbert，Graphics Gems「Nice numbers for graph labels」）。 */
function niceTicks(min, max, count = 4) {
  if (!(max > min)) { const d = Math.abs(min) || 1; min -= d / 2; max += d / 2; }
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const f = raw / mag;
  const step = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * mag;
  const lo = Math.floor(min / step) * step;
  const hi = Math.ceil(max / step) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Math.abs(v) < step / 1e6 ? 0 : v);
  return { lo, hi, ticks, step };
}

function fmtAxis(v, step) {
  if (Math.abs(v) >= 1e4) return fmtBig(v, Math.abs(step) >= 1e4 ? 0 : 1).replace(/\.0(?=[万亿])/, "");
  const digits = step >= 1 ? 0 : Math.min(6, Math.ceil(-Math.log10(step)));
  return v.toFixed(digits);
}

function fmtValue(v) {
  if (v === null || v === undefined) return "—";
  const a = Math.abs(v);
  if (a >= 1e4) return fmtBig(v, 2);
  if (a !== 0 && a < 1e-4) return v.toExponential(3);
  return String(Number(v.toPrecision(6)));
}

export function renderChart(spec) {
  const series = (spec.series || []).slice(0, 8);
  const xs = spec.x || [];
  const n = Math.max(xs.length, ...series.map((s) => s.values.length));
  const wrap = h("div", { class: "rt-out rt-chart", role: "img",
    "aria-label": `${spec.title || (spec.kind === "bar" ? "柱状图" : "折线图")}：${series.map((s) => s.name).join("、")}` });
  if (!n || !series.length) {
    wrap.append(h("p", { class: "rt-caption" }, "没有可以画的数"));
    return wrap;
  }
  const legendItems = series.map((s, i) => {
    const value = h("span", { class: "num rt-legend-value" });
    return { el: h("span", { class: `rt-legend-item rt-c${i + 1}` }, h("i", { "aria-hidden": "true" }), s.name, value), value };
  });
  const xLabel = h("span", { class: "num rt-legend-x" });
  const legend = h("div", { class: "rt-legend" }, xLabel, ...legendItems.map((it) => it.el));
  const plot = h("div", { class: "rt-plot" });
  append(wrap, [spec.title ? h("div", { class: "rt-chart-title" }, spec.title) : null, legend, plot,
    spec.sampled ? h("div", { class: "rt-caption" }, `一共 ${spec.points.toLocaleString()} 个点，等间隔取了 ${n.toLocaleString()} 个画`) : null]);

  let all = [];
  for (const s of series) for (const v of s.values) if (typeof v === "number") all.push(v);
  let min = Math.min(...all);
  let max = Math.max(...all);
  if (spec.kind === "bar") { min = Math.min(0, min); max = Math.max(0, max); }
  if (!all.length) { min = 0; max = 1; }
  all = null;
  const y = niceTicks(min, max);

  const show = (i) => {
    const k = Math.max(0, Math.min(n - 1, i));
    xLabel.textContent = xs[k] === undefined || xs[k] === null ? "" : String(xs[k]);
    legendItems.forEach((it, j) => { it.value.textContent = fmtValue(series[j].values[k]); });
  };
  show(n - 1);

  let width = 0;
  const draw = () => {
    const w = Math.max(240, Math.round(plot.clientWidth));
    if (!plot.clientWidth || w === width) return;
    width = w;
    const pw = w - PAD.left - PAD.right;
    const ph = HEIGHT - PAD.top - PAD.bottom;
    const band = pw / n;
    const xAt = (i) => (spec.kind === "bar" ? PAD.left + band * (i + 0.5) : PAD.left + (n === 1 ? pw / 2 : (pw * i) / (n - 1)));
    const yAt = (v) => PAD.top + ph * (1 - (v - y.lo) / (y.hi - y.lo));
    const root = svg("svg", { width: w, height: HEIGHT, viewBox: `0 0 ${w} ${HEIGHT}`, "aria-hidden": "true" });
    for (const t of y.ticks) {
      const yy = Math.round(yAt(t)) + 0.5;
      root.append(svg("line", { class: t === 0 && y.lo < 0 ? "rt-zero" : "rt-grid", x1: PAD.left, x2: w - PAD.right, y1: yy, y2: yy }));
      const label = svg("text", { class: "rt-tick", x: PAD.left - 6, y: yy + 3.5, "text-anchor": "end" });
      label.textContent = fmtAxis(t, y.step);
      root.append(label);
    }
    // 横轴标签：两头各一个，中间按宽度再放几个（每个至少留 96 像素）
    const slots = Math.max(2, Math.min(6, Math.floor(pw / 96)));
    const picks = n === 1 ? [0] : [...new Set(Array.from({ length: slots }, (_, k) => Math.round((k * (n - 1)) / (slots - 1))))];
    picks.forEach((i, k) => {
      const label = svg("text", { class: "rt-tick", x: xAt(i), y: HEIGHT - 8,
        "text-anchor": picks.length === 1 ? "middle" : k === 0 ? "start" : k === picks.length - 1 ? "end" : "middle" });
      label.textContent = xs[i] === undefined || xs[i] === null ? "" : String(xs[i]);
      root.append(label);
    });
    if (spec.kind === "bar") {
      const gap = Math.min(2, band * 0.15);
      const bw = Math.max(1, (band - gap * 2) / series.length);
      series.forEach((s, j) => {
        const g = svg("g", { class: `rt-bars rt-c${j + 1}` });
        s.values.forEach((v, i) => {
          if (typeof v !== "number") return;
          const y0 = yAt(0);
          const y1 = yAt(v);
          g.append(svg("rect", { x: PAD.left + band * i + gap + bw * j, y: Math.min(y0, y1), width: bw, height: Math.max(0.5, Math.abs(y1 - y0)) }));
        });
        root.append(g);
      });
    } else {
      series.forEach((s, j) => {
        let d = "";
        let pen = false;
        s.values.forEach((v, i) => {
          if (typeof v !== "number") { pen = false; return; }
          d += `${pen ? "L" : "M"}${xAt(i).toFixed(1)} ${yAt(v).toFixed(1)}`;
          pen = true;
        });
        root.append(svg("path", { class: `rt-line rt-c${j + 1}`, d }));
      });
    }
    // 鼠标、手指移到哪一根，图例就显示那一根的数；离开时回到最后一根
    const cursor = svg("line", { class: "rt-cursor", x1: 0, x2: 0, y1: PAD.top, y2: HEIGHT - PAD.bottom, visibility: "hidden" });
    root.append(cursor);
    const at = (e) => {
      const r = root.getBoundingClientRect();
      const x = e.clientX - r.left;
      const i = spec.kind === "bar" ? Math.floor((x - PAD.left) / band) : Math.round(((x - PAD.left) / pw) * (n - 1));
      return Math.max(0, Math.min(n - 1, i));
    };
    root.addEventListener("pointermove", (e) => {
      const i = at(e);
      cursor.setAttribute("x1", xAt(i));
      cursor.setAttribute("x2", xAt(i));
      cursor.setAttribute("visibility", "visible");
      show(i);
    });
    root.addEventListener("pointerleave", () => { cursor.setAttribute("visibility", "hidden"); show(n - 1); });
    plot.replaceChildren(root);
  };
  if ("ResizeObserver" in window) new ResizeObserver(() => draw()).observe(plot);
  requestAnimationFrame(draw);
  return wrap;
}
