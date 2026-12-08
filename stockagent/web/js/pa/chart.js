// 价格行为页左边的大图：分析用的那段 K 线 + 关键位 + 计划线（方案 4.4）。
// K 线和行情页取的是同一个接口（/api/history，和分析用的 ds.get_history 是同一份数据），只画到分析的那根（as_of）为止：
// 今天还没定下来的那根、这周 / 这个月还没过完的那根，分析里没有，图上也不画，线和 K 线才对得上。

import { api } from "../api.js";
import { renderReadout, zoomControls } from "../cards.js";
import { klineChart, levelLines } from "../charts.js";
import { errorBox, fadeIn, fill, fmtPrice, h, skeleton } from "../ui.js";

export const PERIOD = { "1d": "day", "1w": "week", "1M": "month" };
const BARS = 520;                 // 取多少根：日 K 约两年，和行情页的 K 线面板一样
const NEAREST = 6;                // 图上画离收盘最近的几条关键位（后端按远近排好了）；全部的在右边的关键位表里
export const PLAN_NAME = { entry: "入场", stop: "止损", target: "止盈" };

/** 图上关键位的名字：前高、前低去掉日期（日期在关键位表里），均线、整数关口用后端给的名字。 */
function levelName(lv, labels) {
  if (lv.kind === "prev_high" || lv.kind === "prev_low") return labels.level_kind[lv.kind];
  return lv.label || labels.level_kind[lv.kind] || "";
}

/** 计划或草案的三条线。没有计划也没有草案时是空的（方案 4.4：只在计划成立或观察时画）。 */
export function planLines(result) {
  const p = result.plan || result.draft;
  if (!p) return [];
  const draft = !result.plan;
  return [["entry", p.entry], ["stop", p.stop_loss], ["target", p.take_profit]]
    .filter(([, price]) => Number.isFinite(price) && price > 0)
    .map(([kind, price]) => ({ kind, price, label: PLAN_NAME[kind], draft }));
}

/** 造一块图表面板。result：分析结果；meta：/api/pa/meta。返回 { el, draw(), destroy() }：el 放进页面以后再 draw()
 *  （图表的底色取它所在面板的颜色，没放进页面时取不到）。换了深浅色时再 draw() 一次。 */
export function paChart(result, meta) {
  const labels = meta.labels;
  const readout = h("div", { class: "readout", "aria-live": "off" });
  const legend = h("div", { class: "legend" });
  const chartEl = h("div", { class: "chart pa-chart", role: "img",
    "aria-label": `${result.name} ${result.symbol} K 线图，画了关键位${(result.plan || result.draft) ? "和计划线" : ""}` });
  const note = h("p", { class: "chart-note" });
  const zoom = zoomControls();
  const tf = (meta.timeframes.find((t) => t.id === result.timeframe) || {}).label || result.timeframe;
  const lines = planLines(result);
  const key = h("div", { class: "legend pa-keys" },
    h("span", {}, h("i", { class: "dash", style: { borderTopColor: "var(--text-3)" } }), "关键位"),
    ...lines.map((l) => h("span", {}, h("i", { class: l.draft ? "dash" : "", style: { borderTopColor: `var(--chart-order-${{ entry: 1, stop: 2, target: 4 }[l.kind]})` } }),
      l.label)));
  const el = h("div", { class: "panel chart-panel pa-chart-panel" },
    h("div", { class: "chart-top" },
      h("div", { class: "chart-tools" }, h("b", { class: "pa-chart-title" }, `${tf} K`), key),
      zoom.el),
    readout, chartEl, legend, note);

  let handle = null;
  let overlay = null;
  let bars = null;
  let ticket = 0;

  const destroy = () => {
    if (overlay) { overlay.dispose(); overlay = null; }
    if (handle) { try { handle.destroy(); } catch (e) { /* 已经拆了 */ } handle = null; }
  };

  async function draw() {
    const mine = (ticket += 1);
    destroy();
    if (!bars) {
      fill(chartEl, skeleton("chart"));
      try {
        const data = await api.history(result.symbol, PERIOD[result.timeframe] || "day", BARS);
        if (mine !== ticket) return;
        bars = data.bars.filter((b) => b[0] <= result.as_of);
        const adj = data.quality === "total_return" ? "价格为涨跌幅复权价（分红、拆股已折算）。"
          : data.kind === "index" ? "" : (data.note || "当前为未复权价格。");
        const lead = adj && !/[。.！？]$/.test(adj) ? `${adj}。` : adj;
        note.textContent = `${lead}画到 ${result.as_of} 收盘为止，和分析用的是同一段 K 线。阳线空心、阴线实心。`;
      } catch (e) {
        if (mine !== ticket) return;
        fill(chartEl, errorBox(e.message, () => draw()));
        zoom.bind(null);
        return;
      }
    }
    if (!chartEl.isConnected) return;
    fill(chartEl);
    if (!bars.length) { fill(chartEl, errorBox("这段时间没有 K 线可画")); zoom.bind(null); return; }
    const narrow = chartEl.clientWidth < 520;
    handle = klineChart(chartEl, { bars, visible: narrow ? 70 : 120, include: () => lines.map((l) => l.price),
                                   onReadout: (info) => renderReadout(readout, legend, info) });
    overlay = levelLines(handle, chartEl, {
      levels: result.levels.slice(0, NEAREST).map((lv) => ({ price: lv.price, label: `${levelName(lv, labels)} ${fmtPrice(lv.price, handle.digits)}` })),
      plan: lines,
    });
    zoom.bind(handle);
    fadeIn(chartEl);
  }

  return { el, draw, destroy };
}
