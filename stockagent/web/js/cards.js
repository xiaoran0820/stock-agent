// 可复用的内容块：行情行、K 线面板、新闻列表、回测 / 对比 / 寻优结果。
// 对话里的"结果卡片"和各功能页面共用这里的渲染函数。

import { api } from "./api.js";
import { MA_SPEC, ZOOM, compareChart, curveStyles, equityChart, klineChart, learningChart } from "./charts.js";
import { screenResult } from "./screening.js";
import { NOT_ADVICE, overviewAsOf, overviewList, signalsView } from "./signals.js";
import { MARKET_NAME, currencyName, dirClass, errorBox, fadeIn, fmtBig, fmtNum, fmtPct, fmtPrice, fmtQuoteTime,
         fill, footnotes, h, icon, isNum, loading, segmented, skeleton, term } from "./ui.js";

// ------------------------------------------------------------ 图表生命周期 ----
const live = new Set();          // {el, handle}

/** 登记一张刚画好的图表（好在离开页面后销毁），并让它淡入。from：起始不透明度（重新取数时从调暗的程度亮起来）。 */
function track(el, handle, from = 0) {
  live.add({ el, handle });
  fadeIn(el, from);
  return handle;
}

/** 销毁已经不在页面上的图表（切换页面、重绘之后调用）。 */
export function sweepCharts() {
  for (const item of [...live]) {
    if (!item.el.isConnected) {
      try { item.handle.destroy(); } catch (e) { /* 已销毁 */ }
      live.delete(item);
    }
  }
}

/** 等元素滚动到可见区域再执行（对话里可能有很多图表，按需创建）。 */
function whenVisible(el, fn) {
  if (!("IntersectionObserver" in window)) { fn(); return; }
  const io = new IntersectionObserver((entries) => {
    if (entries.some((e) => e.isIntersecting)) {
      io.disconnect();
      fn();
    }
  }, { rootMargin: "200px" });
  io.observe(el);
}

const go = (hash) => { location.hash = hash; };

// ---------------------------------------------------------------- 行情行 ----
/** tick：这次刷新价格涨了还是跌了（" tick-up" / " tick-down"，拼在价格的 class 后面闪一下），由调用方比较得出。 */
export function quoteRow(q, { onPick, current, action, tick = "" } = {}) {
  const pick = () => (onPick ? onPick(q.symbol) : go(`#/market/${encodeURIComponent(q.symbol)}`));
  if (q.error || !isNum(q.price)) {
    return h("div", { class: "qt-row" },
      h("div", { class: "qt-name" }, h("b", {}, q.name || q.symbol), h("span", {}, q.symbol)),
      h("span", { class: "qt-err" }, q.error || "暂无行情"), action || h("span"));
  }
  const dir = dirClass(q.change_pct);
  const row = h("button", { class: "qt-row", type: "button", "aria-current": current ? "true" : null, onClick: pick },
    h("div", { class: "qt-name" }, h("b", {}, q.name), h("span", {}, q.symbol)),
    h("span", { class: `qt-price ${dir}${tick}` }, fmtPrice(q.price)),
    h("span", { class: `pct ${dir}` }, fmtPct(q.change_pct)));
  if (!action) return row;
  return h("div", { class: "conv-row" }, row, action);
}

// --------------------------------------------------------------- K 线面板 ----
const MOD_KEY = /Mac|iPhone|iPad|iPod/.test(navigator.platform || "") ? "⌘" : "Ctrl";   // 缩放提示里写哪个键

/** K 线的缩放按钮：只在有鼠标的设备上出现（触屏用双指捏合，见 app.css 的 .zoom-ctl）。缩不动的那头变灰，
 *  鼠标放上去说为什么；用 aria-disabled 而不是 disabled，好让它还能聚焦、还能显示提示。
 *  返回 { el, bind(handle) }：画好一张图（klineChart 的返回值）就 bind 上去；bind(null) 表示没有图可缩。 */
export function zoomControls() {
  let handle = null;
  const zoomButton = (dir) => {
    const b = h("button", { class: "icon-btn", type: "button", "aria-label": dir > 0 ? "放大 K 线" : "缩小 K 线",
      "aria-disabled": "true", onClick: () => { if (b.getAttribute("aria-disabled") !== "true") handle?.zoom.step(dir); } },
      icon(dir > 0 ? "plus" : "minus"));
    return b;
  };
  const zoomOut = zoomButton(-1);
  const zoomIn = zoomButton(1);
  const setZoom = (b, on, tip) => { b.setAttribute("aria-disabled", String(!on)); b.title = tip; };
  const syncZoom = ({ canIn, canOut, allVisible, few }) => {
    setZoom(zoomIn, canIn, canIn ? `放大（${MOD_KEY} + 滚轮）`
      : few ? `K 线不到 ${ZOOM.minBars} 根，已经铺满了` : `已经放到最大：至少留 ${ZOOM.minBars} 根 K 线`);
    setZoom(zoomOut, canOut, canOut ? `缩小（${MOD_KEY} + 滚轮）`
      : allVisible ? "已经能看到全部 K 线" : "已经缩到最小：再小 K 线就挤在一起了");
  };
  const el = h("div", { class: "zoom-ctl", role: "group", "aria-label": "缩放 K 线" }, zoomOut, zoomIn);
  return {
    el,
    bind(next) {
      handle = next;
      if (next) next.zoom.onChange(syncZoom);
      else for (const b of [zoomIn, zoomOut]) setZoom(b, false, "");
    },
  };
}

/** 十字线读数（日期、开高低收、涨跌、量）和均线图例：K 线面板、价格行为页共用。 */
export function renderReadout(readout, legend, info) {
  const dir = dirClass(info.changePct);
  const p = (v) => fmtPrice(v, info.digits);
  fill(readout,
    h("span", {}, info.date),
    h("span", {}, "开", h("b", {}, p(info.open))), h("span", {}, "高", h("b", {}, p(info.high))),
    h("span", {}, "低", h("b", {}, p(info.low))), h("span", {}, "收", h("b", { class: dir }, p(info.close))),
    info.changePct === null ? null : h("span", {}, "涨跌", h("b", { class: dir }, fmtPct(info.changePct))),
    h("span", {}, "量", h("b", {}, fmtBig(info.volume))));
  if (legend) fill(legend, ...MA_SPEC.map((m) => h("span", {},
    h("i", { class: m.dash ? "dash" : "", style: { borderTopColor: m.dash ? "var(--text-3)" : (m.n === 5 ? "var(--series-1)" : "var(--text-2)") } }),
    m.label, h("b", {}, isNum(info.ma[m.key]) ? p(info.ma[m.key]) : "--"))));
}

/** 带图例和十字线读数的 K 线。返回 { el, table }（近期行情表，调用方决定放哪）。onPeriod(p)：换了日 / 周 / 月 K 时调。 */
export function klinePanel(symbol, { compact = false, period = "day", onPeriod = null } = {}) {
  const readout = h("div", { class: "readout", "aria-live": "off" });
  const legend = h("div", { class: "legend" });
  const chartEl = h("div", { class: `chart ${compact ? "small" : ""}`, role: "img", "aria-label": `${symbol} K 线图` });
  const note = h("p", { class: "chart-note" });
  const tableHolder = h("div", { hidden: true });
  let handle = null;
  let bars = [];
  const seg = segmented([["day", "日K"], ["week", "周K"], ["month", "月K"]], period, (p) => load(p), "K 线周期");
  const zoom = zoomControls();
  const el = h("div", { class: compact ? "" : "panel chart-panel" },
    compact ? null : h("div", { class: "chart-top" }, h("div", { class: "chart-tools" }, seg.el, legend), zoom.el),
    readout, chartEl, compact ? legend : null, note);      // 数据表由调用方决定放在哪里（见返回值的 table）

  const onReadout = (info) => renderReadout(readout, legend, info);

  async function load(p) {
    if (p !== period && onPeriod) onPeriod(p);
    period = p;
    chartEl.style.opacity = "0.45";              // 重新取数时保留上一帧、调暗（有过渡），不闪烁
    try {
      const data = await api.history(symbol, p, compact ? 160 : 520);
      bars = data.bars;
      const reload = Boolean(handle);
      if (handle) { handle.destroy(); live.forEach((x) => { if (x.handle === handle) live.delete(x); }); }
      fill(chartEl, );
      handle = track(chartEl, klineChart(chartEl, { bars, visible: compact ? 60 : (window.innerWidth < 700 ? 70 : 120),
                                                    onReadout }), reload ? 0.45 : 0);
      if (!compact) zoom.bind(handle);
      const adj = data.quality === "total_return" ? "价格为涨跌幅复权价（分红、拆股已折算，最新价不变）。"
        : data.kind === "index" ? "" : (data.note || "当前为未复权价格。");
      note.textContent = adj + (compact ? "" : " 阳线空心、阴线实心。");
      if (!compact) renderTable();
    } catch (e) {
      fill(chartEl, errorBox(e.message, () => load(period)));
      zoom.bind(null);                                               // 没有图可缩
    } finally {
      chartEl.style.opacity = "";
    }
  }

  function renderTable() {
    const recent = bars.slice(-30).reverse();
    fill(tableHolder, h("div", { class: "table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ...["日期", "开盘", "最高", "最低", "收盘", "涨跌幅", "成交量"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...recent.map((b, i) => {
        const prev = bars[bars.length - 2 - i];
        const chg = prev ? (b[4] / prev[4] - 1) * 100 : null;
        return h("tr", {}, h("td", { class: "num" }, b[0]), ...[b[1], b[2], b[3], b[4]].map((v) => h("td", { class: "num" }, fmtPrice(v))),
          h("td", { class: `num ${dirClass(chg)}` }, chg === null ? "--" : fmtPct(chg)), h("td", { class: "num" }, fmtBig(b[5])));
      })))));
  }

  fill(chartEl, skeleton("chart"));
  whenVisible(chartEl, () => load(period));
  return { el, table: tableHolder };
}

// ---------------------------------------------------------------- 新闻列表 ----
/** 数据源给的链接只认 http、https 开头的完整地址，别的（javascript:、data:、相对地址）当文字。
 *  CSP（script-src 'self'）和 iPhone 外壳本来也会拦，这里再挡一道。 */
function webUrl(url) {
  try {
    const u = new URL(String(url));
    return u.protocol === "https:" || u.protocol === "http:" ? u.href : null;
  } catch (e) {
    return null;     // 不是完整地址
  }
}

export function newsList(items, limit = 0) {
  const shown = limit ? items.slice(0, limit) : items;
  const list = h("ul", { class: "news-list" }, ...shown.map((n) => {
    const url = n.url ? webUrl(n.url) : null;
    return h("li", {},
      url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, n.title) : h("span", {}, n.title),
      h("div", { class: "meta" }, h("span", { class: "num" }, (n.time || "").slice(5, 16)), h("span", {}, n.source || "")));
  }));
  if (!limit || items.length <= limit) return list;
  const more = h("button", { class: "more", type: "button", onClick: () => fill(wrap, newsList(items)) },
    `展开全部 ${items.length} 条`);
  const wrap = h("div", {}, list, more);
  return wrap;
}

// ------------------------------------------------------------ 回测结果视图 ----
function metric(k, v, cls, sub) {
  return h("div", { class: "metric" }, h("div", { class: "k" }, k), h("div", { class: `v ${cls || ""}` }, v),
    sub ? h("div", { class: "s" }, sub) : null);
}
const val = (v, f) => (isNum(v) ? f(v) : "--");
/** 这次计算的记录（后端 server/quant/records.py 给的 provenance）：程序版本、行情摘要、试过几组、折算夏普，
 *  再加"怎么记的"几条口径，每句一条脚注。以前存的结果后端给一句"没有记录"；连这一段都没有（更早的后端）就什么都不加。 */
function recordNotes(r) {
  const p = r && r.provenance;
  if (!p || typeof p !== "object") return [];
  const texts = (a) => (Array.isArray(a) ? a.filter((x) => typeof x === "string" && x) : []);
  return [...texts(p.lines), ...texts(p.notes)];
}
/** 正文里一串脚注号 [1][2]…（局限和口径都在结果末尾）。 */
// 一组脚注编号排在一起、不在中间折行（窄屏上 [1] 留在行尾、[2][3] 掉到下一行不好认）
const allRefs = (fn) => fn.count ? [h("span", { class: "fn-refs" }, ...Array.from({ length: fn.count }, (_, i) => fn.ref(i + 1)))] : [];

export function backtestView(r, { embedded = false } = {}) {
  const m = r.metrics;
  const cur = currencyName(r.settings.currency);
  const readout = h("div", { class: "readout" });
  const chartEl = h("div", { class: "chart tall", role: "img", "aria-label": "策略净值与买入持有对比图" });
  whenVisible(chartEl, () => track(chartEl, equityChart(chartEl, {
    series: r.series, fills: r.fills, initial: r.settings.initial_capital,
    onReadout: (i) => fill(readout, 
      h("span", {}, i.date),
      h("span", {}, "策略", h("b", {}, fmtBig(i.equity)), h("b", { class: dirClass(i.returnPct) }, fmtPct(i.returnPct))),
      h("span", {}, "买入持有", h("b", {}, fmtBig(i.benchmark)), h("b", { class: dirClass(i.benchmarkPct) }, fmtPct(i.benchmarkPct))),
      isNum(i.drawdown) ? h("span", {}, "回撤", h("b", {}, `${i.drawdown.toFixed(1)}%`)) : null),
  })));

  const s = r.settings;
  const risk = [s.stop_loss_pct ? `止损 ${s.stop_loss_pct}%` : "", s.take_profit_pct ? `止盈 ${s.take_profit_pct}%` : "",
                s.trailing_stop_pct ? `移动止损 ${s.trailing_stop_pct}%` : ""].filter(Boolean);
  const settingsText = [`初始资金 ${fmtNum(s.initial_capital, 0)} ${cur}`, s.execution_text, `滑点 ${s.slippage_pct}%`,
                        ...risk, s.rules].join("；");
  const eventsText = r.events && r.events.length
    ? `区间内有 ${r.events.length} 次分红或拆股，已按涨跌幅复权处理（相当于分红再投资）。` : null;
  // 局限、口径做成脚注排在末尾（对话里的卡片地方小，照旧放在图下面）；要用户动手改的（资金不够买一手、整段没成交）
  // 不是口径，照旧显眼地放在最前面
  const urgent = (n) => n.includes("请调高初始资金");
  const fn = embedded ? null : footnotes([...r.notes.filter((n) => !urgent(n)), `成交设置：${settingsText}。`, eventsText,
    ...recordNotes(r), "回测基于历史数据和简化的成交假设（日线撮合、固定滑点），不代表未来收益。策略是纪律，不是预测。"]);
  const bh = term("买入持有");

  return h("div", {},
    embedded ? null : h("div", { class: "result-head" }, h("h2", {}, r.name), h("span", { class: "tag" }, r.symbol), h("span", {}, r.label)),
    embedded ? null : h("p", { class: "sub hint" }, `${r.period.start} 至 ${r.period.end}，共 ${r.period.bars} 个交易日 `, ...allRefs(fn)),
    !embedded && r.notes.some(urgent) ? h("div", { class: "notes" }, ...r.notes.filter(urgent).map((n) => h("div", { class: "notice-box" }, n))) : null,
    embedded ? null : h("div", { class: "metrics" },
      metric(term("总收益"), val(m.total_return_pct, fmtPct), dirClass(m.total_return_pct),
        [bh, " ", h("b", {}, val(m.benchmark.total_return_pct, fmtPct))]),
      metric(term("年化收益"), val(m.annual_return_pct, fmtPct), dirClass(m.annual_return_pct),
        [term("年化波动"), " ", h("b", {}, val(m.annual_volatility_pct, (v) => `${v}%`))]),
      metric(term("最大回撤"), val(m.max_drawdown_pct, (v) => `${v}%`), "",
        ["买入持有 ", h("b", {}, val(m.benchmark.max_drawdown_pct, (v) => `${v}%`))]),
      metric(term("夏普比率"), val(m.sharpe, (v) => v.toFixed(2)), "", ["买入持有 ", h("b", {}, val(m.benchmark.sharpe, (v) => v.toFixed(2)))]),
      metric(term("交易次数"), String(m.trades), "", [term("胜率"), " ", h("b", {}, val(m.win_rate_pct, (v) => `${v}%`))]),
      metric(term("盈亏比"), val(m.payoff_ratio, (v) => v.toFixed(2)), "", ["平均持有 ", h("b", {}, val(m.avg_bars_held, (v) => `${v} 天`))]),
      metric(term("持仓时间"), val(m.exposure_pct, (v) => `${v}%`), "", ["手续费 ", h("b", {}, fmtNum(r.fees, 0))]),
      metric(term("期末资产"), fmtBig(m.final_equity), "", cur)),
    h("div", { class: "panel chart-panel" },
      h("div", { class: "chart-top" }, h("div", { class: "legend" },
        h("span", {}, h("i", { style: { borderTopColor: "var(--series-1)" } }), "策略"),
        h("span", {}, h("i", { style: { borderTopColor: "var(--text-3)" } }), "买入持有（不计费用）"),
        h("span", {}, h("i", { style: { borderTopColor: "var(--text-2)" } }), "下方：策略回撤"))),
      readout, chartEl),
    embedded ? h("p", { class: "settings-line" }, settingsText) : null,
    embedded && eventsText ? h("p", { class: "settings-line" }, eventsText) : null,

    h("h3", { class: "section-title" }, "逐年收益"),
    h("div", { class: "panel table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ...["年份", "策略", "买入持有", "超额"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...r.yearly.map((y) => {
        const ex = isNum(y.strategy_pct) && isNum(y.benchmark_pct) ? y.strategy_pct - y.benchmark_pct : null;
        return h("tr", {}, h("td", { class: "num" }, y.year),
          h("td", { class: `num ${dirClass(y.strategy_pct)}` }, val(y.strategy_pct, fmtPct)),
          h("td", { class: `num ${dirClass(y.benchmark_pct)}` }, val(y.benchmark_pct, fmtPct)),
          h("td", { class: `num ${dirClass(ex)}` }, val(ex, fmtPct)));
      })))),

    h("h3", { class: "section-title" }, `交易明细（${r.trades.length} 笔）`),
    r.trades.length ? h("div", { class: "panel table-wrap trades-wrap" }, h("table", { class: "data trades" }, // 窄屏上每笔排成两行，见 app.css
      h("thead", {}, h("tr", {}, ...["买入日", "卖出日", "买入价", "卖出价", "收益率", "持有", "盈亏", "离场原因"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...r.trades.map((t) => h("tr", {}, h("td", { class: "num" }, t.entry_date),
        h("td", { class: "num" }, t.open ? "持仓中" : t.exit_date), h("td", { class: "num" }, fmtPrice(t.entry_price)),
        h("td", { class: "num" }, fmtPrice(t.exit_price)), h("td", { class: `num ${dirClass(t.return_pct)}` }, fmtPct(t.return_pct)),
        h("td", { class: "num" }, `${t.bars} 天`), h("td", { class: `num ${dirClass(t.pnl)}` }, fmtNum(t.pnl, 0)),
        h("td", {}, t.exit_reason)))))) : h("div", { class: "empty panel" }, "这段时间内没有成交"),
    fn ? fn.list : null);
}

const CMP_COLS = [["total_return_pct", "总收益", fmtPct, true], ["annual_return_pct", "年化", fmtPct, true],
  ["max_drawdown_pct", "最大回撤", (v) => `${v}%`, false], ["sharpe", "夏普", (v) => v.toFixed(2), false],
  ["trades", "交易", (v) => String(v), false], ["win_rate_pct", "胜率", (v) => `${v}%`, false],
  ["exposure_pct", "持仓时间", (v) => `${v}%`, false]];

export function compareView(r, { compact = false } = {}) {
  const cols = compact ? CMP_COLS.slice(0, 4) : CMP_COLS;
  const multiSymbol = new Set(r.rows.map((x) => x.symbol)).size > 1;
  const curves = r.series ? r.series.curves : [];
  const styles = curves.length ? curveStyles(curves) : [];
  const styleOf = (label) => { const k = curves.findIndex((c) => c.label === label); return k >= 0 ? styles[k] : null; };
  const key = (st) => (st ? h("i", { class: st.dash ? "dash" : "", style: { borderTopColor: st.color } }) : null);

  const table = h("div", { class: compact ? "table-wrap" : "panel table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {}, h("th", {}, "方案"), ...cols.map((c) => h("th", {}, c[1])))),
    h("tbody", {}, ...r.rows.map((row) => h("tr", {},
      h("td", { class: "wrap" }, h("span", { class: "legend" }, h("span", {}, key(styleOf(row.label)),
        multiSymbol ? `${row.name} ` : "", row.label))),
      ...cols.map((c) => h("td", { class: `num ${c[3] ? dirClass(row[c[0]]) : ""}` }, val(row[c[0]], c[2]))))))));

  let chartBlock = null;
  if (curves.length) {
    const readout = h("div", { class: "readout" });
    const chartEl = h("div", { class: `chart ${compact ? "" : "tall"}`, role: "img", "aria-label": "各方案累计收益对比图" });
    whenVisible(chartEl, () => track(chartEl, compareChart(chartEl, { dates: r.series.dates, curves,
      onReadout: (i) => fill(readout, h("span", {}, i.date),
        ...curves.map((c, k) => h("span", { class: "legend" }, h("span", {}, key(styles[k]), c.label,
          h("b", { class: dirClass(i.values[k]) }, fmtPct(i.values[k])))))) })));
    chartBlock = h("div", { class: compact ? "" : "panel chart-panel" }, readout, chartEl,
      h("p", { class: "chart-note" }, "纵轴是累计收益率；各方案同一起点、同一资金。"));
  }
  const errors = (r.errors || []).map((e) => h("div", { class: "notice-box" }, `${e.strategy || ""} 没有跑成：${e.error}`));
  if (compact) return h("div", {}, chartBlock, table, ...errors);
  const first = r.rows[0];
  const fn = footnotes(["在同一段历史上挑出表现最好的方案有事后选择的成分，不代表它以后也最好。",
    "各方案都用默认参数、同一起点、同一笔资金，按相同的成交规则撮合。", ...recordNotes(r)]);
  return h("div", {},
    h("div", { class: "result-head" }, h("h2", {}, multiSymbol ? "多只股票对比" : first.name),
      multiSymbol ? null : h("span", { class: "tag" }, first.symbol), h("span", {}, `${r.rows.length} 个方案`)),
    h("p", { class: "sub hint" }, r.period ? `${r.period.start} 至 ${r.period.end} ` : "", ...allRefs(fn)),
    ...errors, h("div", { style: { height: "12px" } }), chartBlock, h("div", { style: { height: "14px" } }), table,
    fn.list);
}

export function optimizeView(r, { compact = false } = {}) {
  const head = ["参数", "样本内收益", "样本内回撤", "样本内夏普", "样本外收益", "样本外回撤", "样本外夏普", "样本外交易"];
  const keep = compact ? [0, 1, 3, 4, 6] : head.map((_, i) => i);
  const cells = (row) => [
    h("td", { class: "wrap" }, Object.entries(row.params).map(([k, v]) => `${k}=${v}`).join("，")),
    h("td", { class: `num ${dirClass(row.in_sample.total_return_pct)}` }, val(row.in_sample.total_return_pct, fmtPct)),
    h("td", { class: "num" }, val(row.in_sample.max_drawdown_pct, (v) => `${v}%`)),
    h("td", { class: "num" }, val(row.in_sample.sharpe, (v) => v.toFixed(2))),
    h("td", { class: `num ${dirClass(row.out_of_sample.total_return_pct)}` }, val(row.out_of_sample.total_return_pct, fmtPct)),
    h("td", { class: "num" }, val(row.out_of_sample.max_drawdown_pct, (v) => `${v}%`)),
    h("td", { class: "num" }, val(row.out_of_sample.sharpe, (v) => v.toFixed(2))),
    h("td", { class: "num" }, val(row.out_of_sample.trades, String))];
  const table = h("div", { class: compact ? "table-wrap" : "panel table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {}, ...keep.map((i) => h("th", {}, head[i])))),
    h("tbody", {}, ...r.top.map((row) => { const c = cells(row); return h("tr", {}, ...keep.map((i) => c[i])); }))));
  const periods = h("p", { class: "hint" },
    `样本内 ${r.in_sample_period.start} 至 ${r.in_sample_period.end}（用来挑参数）；` +
    `样本外 ${r.out_of_sample_period.start} 至 ${r.out_of_sample_period.end}（用来检验）。` +
    `同期买入持有：样本内 ${val(r.buy_hold.in_sample_return_pct, fmtPct)}，样本外 ${val(r.buy_hold.out_of_sample_return_pct, fmtPct)}。`);
  if (compact) return h("div", {}, periods, table);
  const fn = footnotes([...r.notes, ...recordNotes(r)]);
  return h("div", {},
    h("div", { class: "result-head" }, h("h2", {}, r.name), h("span", { class: "tag" }, r.symbol), h("span", {}, "参数寻优"),
      ...allRefs(fn)),
    periods, h("div", { style: { height: "12px" } }), table, fn.list);
}

// ------------------------------------------------------------ 强化学习结果 ----
const legendKey = (st) => h("i", { class: st.dash ? "dash" : "", style: { borderTopColor: st.color } });

/** 多条累计收益曲线 + 跟着十字线走的读数（读数里带图例）。 */
function curvesBlock(series, { tall = false, label }) {
  const curves = series.curves;
  const styles = curveStyles(curves);
  const readout = h("div", { class: "readout" });
  const chartEl = h("div", { class: `chart ${tall ? "tall" : ""}`, role: "img", "aria-label": label });
  whenVisible(chartEl, () => track(chartEl, compareChart(chartEl, { dates: series.dates, curves,
    onReadout: (i) => fill(readout, h("span", {}, i.date),
      ...curves.map((c, k) => h("span", { class: "legend" }, h("span", {}, legendKey(styles[k]), c.label,
        h("b", { class: dirClass(i.values[k]) }, fmtPct(i.values[k])))))) })));
  return [readout, chartEl];
}

const ACTION_TEXT = [["不买", "买入"], ["卖出", "拿着"], ["卖出", "拿着"], ["卖出", "拿着"]];

export function rlView(r) {
  const tr = r.vote.train;
  const te = r.vote.test;
  const rnd = r.random;
  const cur = currencyName(r.settings.currency);
  const rets = r.monkeys.map((m) => m.test_return_pct).filter(isNum);
  const spread = rets.length ? `${fmtPct(Math.min(...rets), 1)} ~ ${fmtPct(Math.max(...rets), 1)}` : "--";

  const lreadout = h("div", { class: "readout" });
  const lchart = h("div", { class: "chart tall", role: "img", "aria-label": "学习曲线：训练轮数和收益" });
  whenVisible(lchart, () => track(lchart, learningChart(lchart, {
    episodes: r.curve.episodes, train: r.curve.train_return_pct, test: r.curve.test_return_pct,
    onReadout: (i) => fill(lreadout, h("span", {}, `第 ${i.episode} 轮`),
      h("span", { class: "legend" }, h("span", {}, legendKey({ color: "var(--series-1)" }), "测试期",
        h("b", { class: dirClass(i.test) }, fmtPct(i.test)))),
      h("span", { class: "legend" }, h("span", {}, legendKey({ color: "var(--text-3)", dash: true }), "训练期",
        h("b", { class: dirClass(i.train) }, fmtPct(i.train))))),
  })));

  const pol = r.policy;
  const monkeys = r.monkeys.length;
  const policyTable = h("div", { class: "table-wrap" }, h("table", { class: "data" },
    h("thead", {}, h("tr", {}, h("th", {}, "行情"), h("th", {}, "训练期天数"), ...pol.pos_states.map((x) => h("th", {}, x)))),
    h("tbody", {}, ...pol.rows.map((row) => h("tr", { class: row.train_days < 5 ? "rare" : null },
      h("td", {}, row.label), h("td", { class: "num" }, String(row.train_days)),
      ...row.actions.map((a, col) => h("td", { class: a ? "act-on" : "act-off",
        title: `${row.votes[col]}/${monkeys} 只猴子选了「${ACTION_TEXT[col][1]}」` }, ACTION_TEXT[col][a])))))));

  // 后端给的几句是对这次结果的解读（过拟合没有、跑没跑赢买入持有和随机猴子、学出了什么习惯），是正文，不做脚注；
  // 它最后那句"以上都是对历史的模拟……"和下面这条脚注说的是一回事，不重复
  const readings = r.notes.filter((n) => n !== "以上都是对历史的模拟，不代表未来，也不是买卖建议。");
  const fn = footnotes([...recordNotes(r), "强化学习的结果是对一段历史的模拟：它学到的规则只对这段行情成立，不代表未来，也不是买卖建议。"]);
  return h("div", {},
    h("div", { class: "result-head" }, h("h2", {}, r.name), h("span", { class: "tag" }, r.symbol), h("span", {}, r.label)),
    h("p", { class: "sub hint" },
      `训练期 ${r.train_period.start} 至 ${r.train_period.end}（猴子反复练了 ${r.params.episodes} 轮）；`,
      `测试期 ${r.test_period.start} 至 ${r.test_period.end}（猴子没见过，用来检验）。`, ...allRefs(fn)),
    h("div", { class: "panel panel-pad rl-preset" },
      h("div", { class: "k" }, "奖惩规则"), h("p", {}, r.preset.summary),
      h("div", { class: "k" }, "看点"), h("p", {}, r.preset.lesson)),
    h("div", { class: "metrics" },
      metric("测试期收益", val(te.total_return_pct, fmtPct), dirClass(te.total_return_pct),
        ["买入持有 ", h("b", {}, val(te.benchmark_return_pct, fmtPct))]),
      metric("跑赢随机猴子", val(rnd.beat_pct, (v) => `${v}%`), "",
        rnd.beat_pct == null ? "一笔没买，不比" : ["随机猴子中位 ", h("b", {}, val(rnd.median_pct, fmtPct))]),
      metric("训练期收益", val(tr.total_return_pct, fmtPct), dirClass(tr.total_return_pct), "猴子见过的行情"),
      metric("测试期最大回撤", val(te.max_drawdown_pct, (v) => `${v}%`), "",
        ["买入持有 ", h("b", {}, val(te.benchmark_max_drawdown_pct, (v) => `${v}%`))]),
      metric("测试期夏普", val(te.sharpe, (v) => v.toFixed(2)), "",
        ["买入持有 ", h("b", {}, val(te.benchmark_sharpe, (v) => v.toFixed(2)))]),
      metric("测试期交易", String(te.trades ?? "--"), "", ["胜率 ", h("b", {}, val(te.win_rate_pct, (v) => `${v}%`))]),
      metric("持仓时间", val(te.exposure_pct, (v) => `${v}%`), "", ["手续费 ", h("b", {}, fmtNum(r.test.fees, 0)), ` ${cur}`]),
      metric("每只猴子", spread, "", "测试期收益范围")),
    ...(readings.length ? [h("h3", { class: "section-title" }, "怎么看这次的结果"),
      h("ul", { class: "readings" }, ...readings.map((n) => h("li", {}, n)))] : []),
    h("h3", { class: "section-title" }, "测试期：猴群 vs 随机猴子 vs 买入持有"),
    h("div", { class: "panel chart-panel" }, ...curvesBlock(r.series, { tall: true, label: "测试期累计收益对比图" }),
      h("p", { class: "chart-note" }, `纵轴是累计收益率。随机猴子共 ${rnd.count} 只，持仓时间和买卖频率跟猴群差不多，买卖时机全凭运气；`,
        `图里画的是收益排在中间的那只，它们的收益中间 80% 落在 ${fmtPct(rnd.p10_pct)} ~ ${fmtPct(rnd.p90_pct)}。`)),
    h("h3", { class: "section-title" }, "学习曲线"),
    h("div", { class: "panel chart-panel" }, lreadout, lchart,
      h("p", { class: "chart-note" }, "上面是训练期（见过的行情），下面是测试期（没见过），两边纵轴各自独立。",
        "每个点是猴子们练到这一轮时学到的规则（不再随机乱按）在这段行情上的平均收益，已扣手续费和滑点。",
        "训练期越练越高、测试期却上不去，就是过拟合。测试期这条线只是画给你看，训练时猴子看不到这段行情。")),
    h("h3", { class: "section-title" }, `每只猴子（${monkeys} 只，多数表决出上面的猴群）`),
    h("div", { class: "panel table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ...["猴子", "训练期收益", "测试期收益", "测试期交易", "持仓时间"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...r.monkeys.map((m) => h("tr", {}, h("td", {}, m.name),
        h("td", { class: `num ${dirClass(m.train_return_pct)}` }, val(m.train_return_pct, fmtPct)),
        h("td", { class: `num ${dirClass(m.test_return_pct)}` }, val(m.test_return_pct, fmtPct)),
        h("td", { class: "num" }, String(m.test_trades)),
        h("td", { class: "num" }, val(m.test_exposure_pct, (v) => `${v}%`))))))),
    h("details", { class: "panel rl-policy" }, h("summary", {}, "猴子学到了什么"),
      h("ul", {}, ...pol.summary.map((x) => h("li", {}, x))),
      h("p", { class: "hint" }, "它看的三样东西，各按训练期的数据分成三档："),
      h("ul", { class: "hint" }, ...r.features.map((f) => h("li", {}, f.text))),
      policyTable,
      h("p", { class: "hint" }, pol.note)),
    h("h3", { class: "section-title" }, "测试期回测明细"),
    backtestView(r.test, { embedded: true }),
    fn.list);
}

// ------------------------------------------------------- 对话里的结果卡片 ----
function cardShell(title, sub, body, foot) {
  return h("div", { class: "card" },
    h("div", { class: "card-head" }, h("h3", {}, title), sub ? h("span", { class: "sub num" }, sub) : null),
    body, foot || null);
}

function artifactBody(id, render) {
  const body = h("div", { class: "card-body" }, loading("读取结果"));
  whenVisible(body, async () => {
    try {
      fill(body, render(await api.artifact(id)));
    } catch (e) {
      fill(body, h("p", { class: "hint" }, e.message));
    }
  });
  return body;
}

const openFull = (id) => h("div", { class: "card-foot" },
  h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => go(`#/backtest/${id}`) }, "查看完整结果"));

export function renderCard(card) {
  if (!card || !card.type) return null;
  if (card.type === "quotes") {
    return cardShell(card.title || "实时行情", "", h("div", { class: "card-body flush" }, ...card.items.map((q) => quoteRow(q))));
  }
  if (card.type === "kline") {
    const panel = klinePanel(card.symbol, { compact: true, period: card.period || "day" });
    return cardShell(card.name || card.symbol, card.symbol, h("div", { class: "card-body" }, panel.el),
      h("div", { class: "card-foot" }, h("button", { class: "btn btn-line btn-small", type: "button",
        onClick: () => go(`#/market/${encodeURIComponent(card.symbol)}`) }, "查看详情")));
  }
  if (card.type === "news") {
    return cardShell(card.title || "新闻", `${card.items.length} 条`,
      h("div", { class: "card-body" }, card.items.length ? newsList(card.items, 5) : h("p", { class: "hint" }, "没有取到新闻")));
  }
  if (card.type === "backtest") {
    const m = card.headline || {};
    const body = h("div", { class: "card-body" },
      h("div", { class: "mini-metrics" },
        h("div", {}, h("div", { class: "k" }, "总收益"), h("div", { class: `v ${dirClass(m.total_return_pct)}` }, val(m.total_return_pct, fmtPct))),
        h("div", {}, h("div", { class: "k" }, "买入持有"), h("div", { class: `v ${dirClass(m.benchmark_return_pct)}` }, val(m.benchmark_return_pct, fmtPct))),
        h("div", {}, h("div", { class: "k" }, "最大回撤"), h("div", { class: "v" }, val(m.max_drawdown_pct, (v) => `${v}%`))),
        h("div", {}, h("div", { class: "k" }, "夏普"), h("div", { class: "v" }, val(m.sharpe, (v) => v.toFixed(2))))));
    const chartEl = h("div", { class: "chart", role: "img", "aria-label": "策略净值图" });
    body.append(chartEl);
    whenVisible(chartEl, async () => {
      try {
        const r = await api.artifact(card.artifact_id);
        track(chartEl, equityChart(chartEl, { series: r.series, fills: r.fills, drawdown: false, initial: r.settings.initial_capital }));
      } catch (e) {
        fill(chartEl, h("p", { class: "hint" }, e.message));
      }
    });
    const sub = card.period ? `${card.period.start} 至 ${card.period.end}` : "";
    return cardShell(card.title, sub, body, openFull(card.artifact_id));
  }
  if (card.type === "compare") {
    return cardShell(card.title, "", artifactBody(card.artifact_id, (r) => compareView(r, { compact: true })), openFull(card.artifact_id));
  }
  if (card.type === "rl") {
    const m = card.headline || {};
    const cell = (k, v) => h("div", {}, h("div", { class: "k" }, k), h("div", { class: `v ${dirClass(v)}` }, val(v, fmtPct)));
    const body = h("div", { class: "card-body" },
      h("div", { class: "mini-metrics" }, cell("测试期", m.test_return_pct), cell("买入持有", m.benchmark_return_pct),
        cell("随机猴子", m.random_median_pct), cell("训练期", m.train_return_pct)));
    const holder = h("div", {});
    body.append(holder);
    whenVisible(holder, async () => {
      try {
        const r = await api.artifact(card.artifact_id);
        fill(holder, ...curvesBlock(r.series, { label: "测试期累计收益对比图" }));
      } catch (e) {
        fill(holder, h("p", { class: "hint" }, e.message));
      }
    });
    const sub = card.test_period ? `测试期 ${card.test_period.start} 至 ${card.test_period.end}` : "";
    return cardShell(card.title, sub, body, openFull(card.artifact_id));
  }
  if (card.type === "optimize") {
    return cardShell(card.title, "", artifactBody(card.artifact_id, (r) => optimizeView(r, { compact: true })), openFull(card.artifact_id));
  }
  // 选股、策略信号（助手的 screen_stocks、get_strategy_signals，卡片就是对应接口的返回，见 docs/strategy-plan.md 7.1）
  if (card.type === "screen") {
    const body = h("div", { class: "card-body" }, screenResult(card, { compact: true, onPick: (s) => go(`#/market/${encodeURIComponent(s)}`) }));
    const foot = card.id ? h("div", { class: "card-foot" }, h("button", { class: "btn btn-line btn-small", type: "button",
      onClick: () => go(`#/screen/${encodeURIComponent(card.id)}`) }, "打开这次选股")) : null;
    return cardShell(card.title, "", body, foot);
  }
  if (card.type === "signals") {
    return cardShell(`${card.name}的策略信号`, card.symbol, h("div", { class: "card-body" }, signalsView(card, { compact: true })),
      h("div", { class: "card-foot" }, h("button", { class: "btn btn-line btn-small", type: "button",
        onClick: () => go(`#/market/${encodeURIComponent(card.symbol)}/signals`) }, "看历史回测")));
  }
  if (card.type === "signal_overview") {
    return cardShell(`自选股 · ${card.strategy.title}`, overviewAsOf(card), h("div", { class: "card-body flush" },
      overviewList(card, { onPick: (it) => go(`#/market/${encodeURIComponent(it.symbol)}/signals`) }),
      h("p", { class: "hint ov-card-note" }, NOT_ADVICE)));
  }
  return null;
}

/** 股票搜索框：输入名称/代码/拼音，下拉选择。onPick(result) */
export function symbolSearch({ placeholder = "搜索股票：名称、代码或拼音", onPick, value = "" }) {
  const input = h("input", { class: "input", type: "search", placeholder, value, autocomplete: "off",
    "aria-label": placeholder, enterkeyhint: "search", spellcheck: "false" });
  const results = h("div", { class: "search-results", role: "listbox", hidden: true });
  let items = [];
  let active = -1;
  let ticket = 0;
  let timer;
  const close = () => { results.hidden = true; active = -1; ticket += 1; clearTimeout(timer); };   // 关闭时作废还没回来的搜索
  const choose = (r) => { close(); onPick(r, input); };
  const hintRow = (text) => { fill(results, h("div", { class: "search-hint" }, text)); results.hidden = false; };
  const paint = () => {
    fill(results, ...items.map((r, i) => h("button", { type: "button", role: "option",
      "aria-selected": String(i === active), onMousedown: (e) => { e.preventDefault(); choose(r); } },
      h("span", {}, r.name), h("span", { class: "code" }, r.symbol), h("span", { class: "grow" }),
      h("span", { class: "tag" }, r.kind === "index" ? "指数" : r.kind === "etf" ? "ETF" : (r.market_name || MARKET_NAME[r.market])))));
    results.hidden = items.length === 0;
  };
  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    items = [];
    active = -1;
    if (!q) { close(); return; }
    const mine = ++ticket;
    hintRow("搜索中…");
    timer = setTimeout(async () => {
      try {
        const data = await api.search(q);
        if (mine !== ticket) return;
        items = data.results;
        active = items.length ? 0 : -1;
        if (items.length) paint();
        else hintRow("没有找到匹配的股票。如果输入的是代码，可以直接按回车。");
      } catch (e) {
        if (mine === ticket) hintRow("搜索暂时不可用。如果输入的是代码，可以直接按回车。");
      }
    }, 220);
  });
  input.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;      // 输入法还在组字（比如用拼音打"茅台"时按回车确认），不当成选择
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!items.length) return;
      e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      paint();
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (active >= 0 && items[active]) choose(items[active]);
      else if (input.value.trim()) choose({ symbol: input.value.trim(), name: input.value.trim(), typed: true });
    } else if (e.key === "Escape") close();
  });
  input.addEventListener("blur", () => setTimeout(close, 120));
  const el = h("div", { class: "search" }, icon("search"), input, results);
  return { el, input };
}

export { fmtQuoteTime };
