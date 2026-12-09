// 价格行为页左边的大图：分析用的那段 K 线 + 关键位 + 计划线（方案 4.4）。
// 日线、周线、月线和行情页取的是同一个接口（/api/history，和分析用的 ds.get_history 是同一份数据），只画到分析的那根（as_of）为止：
// 今天还没定下来的那根、这周 / 这个月还没过完的那根，分析里没有，图上也不画，线和 K 线才对得上。
// 分钟周期取 /api/market/minute-bars（final_only，和分析用的 ds.get_minute_bars 同一份），按"这根走完的时刻"对齐 as_of
// （后端分钟线的时刻标签就是走完的时刻，看盘软件的分钟 K 也这样标）。

import { api } from "../api.js";
import { renderReadout, zoomControls } from "../cards.js";
import { klineChart, levelLines, localStamp } from "../charts.js";
import { errorBox, fadeIn, fill, fmtPrice, h, skeleton } from "../ui.js";
import { pa } from "./api.js";
import { minutesOf, tfName } from "./result.js";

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
  const tf = tfName(meta, result.timeframe);
  const mins = minutesOf(meta, result.timeframe);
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
  let gone = false;
  let ticket = 0;

  const destroy = () => {
    if (overlay) { overlay.dispose(); overlay = null; }
    if (handle) { try { handle.destroy(); } catch (e) { /* 已经拆了 */ } handle = null; }
  };

  const sentence = (s) => (s && !/[。.！？]$/.test(s) ? `${s}。` : s || "");

  /** 日线、周线、月线：K 线的日期是 "YYYY-MM-DD"，画到 as_of 那根。 */
  async function loadDays() {
    const data = await api.history(result.symbol, PERIOD[result.timeframe] || "day", BARS);
    const adj = data.quality === "total_return" ? "价格为涨跌幅复权价（分红、拆股已折算）。"
      : data.kind === "index" ? "" : (data.note || "当前为未复权价格。");
    return { bars: data.bars.filter((b) => b[0] <= result.as_of),
             note: `${sentence(adj)}画到 ${result.as_of} 收盘为止，和分析用的是同一段 K 线。阳线空心、阴线实心。` };
  }

  /** 分钟周期：[开始, 走完, ts, 开, 高, 低, 收, 量] → [走完的时刻, 开, 高, 低, 收, 量]。时刻是 "YYYY-MM-DD HH:MM"，
   *  同样的写法直接比大小；接口的说明（哪家的、不复权、哪里的时间、港股是合成的）照原样放在图下面。
   *  结果带 intraday（后端 824dee0 起）时只画分析用的那一段（first ~ as_of）：这一段里有除权除息时后端只用除权那天起的
   *  （cut_from），更早的几根和分析对不上，不画。分钟 K 只取得到最近一段，打开旧记录时最早的几根可能已经取不到了，照实写；
   *  分析的那根也滚出去了（那一段一根都不剩）时 gone，图上说明画不出来。没有 intraday 的旧记录照原来画到 as_of。 */
  async function loadMinutes() {
    const data = await pa.minuteBars(result.symbol, mins);
    const iv = result.intraday || null;
    const from = (iv && iv.first) || "";
    const rows = data.bars.filter((b) => b[1] <= result.as_of && (!from || b[1] >= from));
    const src = sentence(data.note) || "分钟 K 是不复权价。";
    const cut = iv && iv.cut_from ? `（${iv.cut_from} 有除权除息，分析只用这一天起的）` : "";
    const span = !iv ? `画到 ${result.as_of} 走完的那根为止，和分析用的是同一份分钟 K；`
      : rows.length && rows[0][1] > from ? `分析用的是 ${from} ~ ${result.as_of} 的 ${iv.bars} 根${cut}，最早的那些现在已经取不到了，图从 ${rows[0][1]} 画起；`
      : `画的是分析用的那一段：${from} ~ ${result.as_of} 的 ${iv.bars} 根${cut}；`;
    return { bars: rows.map((b) => [localStamp(b[1]), b[3], b[4], b[5], b[6], b[7]]).filter((b) => Number.isFinite(b[0])),
             gone: Boolean(iv) && !rows.length,
             note: `${src}${span}横轴上是每根走完的时刻。阳线空心、阴线实心。` };
  }

  async function draw() {
    const mine = (ticket += 1);
    destroy();
    if (!bars) {
      fill(chartEl, skeleton("chart"));
      try {
        const got = await (mins ? loadMinutes() : loadDays());
        if (mine !== ticket) return;
        bars = got.bars;
        gone = Boolean(got.gone);
        note.textContent = gone ? "" : got.note;
      } catch (e) {
        if (mine !== ticket) return;
        fill(chartEl, errorBox(e.message, () => draw()));
        zoom.bind(null);
        return;
      }
    }
    if (!chartEl.isConnected) return;
    fill(chartEl);
    if (!bars.length) {
      // 分钟周期的旧记录：分析的那根已经滚出接口能取到的那一段（和事后跟踪的"跟踪不了"是同一回事），重试也一样，
      // 所以不放重试；要看图就按现在的行情重新分析（回放条上有这个按钮）。
      fill(chartEl, gone ? h("div", { class: "pa-chart-gone" }, h("p", { class: "hint" }, "分钟 K 只取得到最近一段，分析的那根（",
        h("span", { class: "nowrap" }, result.as_of), "）已经不在里面了，这次的图画不出来；要看图，按现在的行情重新分析一次。"))
        : errorBox("这段时间没有 K 线可画"));
      zoom.bind(null);
      return;
    }
    const narrow = chartEl.clientWidth < 520;
    handle = klineChart(chartEl, { bars, visible: narrow ? 70 : 120, include: () => lines.map((l) => l.price), intraday: Boolean(mins),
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
