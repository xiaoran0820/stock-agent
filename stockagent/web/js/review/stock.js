// 个股体检的结果（后端 stockagent/server/review/stock.py）。不打分、不下结论：每段摆取到的数，最后一张核对清单，
// 每条是写明的条件、取到的数和「是 / 否 / 没取到」。
//
// 排法：走势位置、策略信号一整行；价格行为和估值财务并排；盘面和之后的事件并排；新闻一整行；核对清单一整行。
// 内容区窄于 940 时排成一列。上面一行目录，点了滚到那一段。口径和局限做成脚注。

import { newsList } from "../cards.js";
import { sinceText, stateMark } from "../signals.js";
import { fmtNum, fmtPct, footnotes, h, icon, isNum, term, toc } from "../ui.js";
import { card, missing, money, pct, px, refsFor, sectionNotes } from "./parts.js";

const REFS = {
  trend: ["bars", "range52", "ma", "volatility"], signals: ["signals"], price_action: ["price_action"], valuation: ["valuation"],
  pulse: ["pulse"], events: ["events"], news: ["news"], checklist: ["checklist"],
};
const LIMIT_TEXT = { up: "涨停", down: "跌停", broken: "炸板" };
const RESULT_CLASS = { yes: "is-yes", no: "is-no", unknown: "is-unknown", na: "is-na" };

export function stockBody(app, r) {
  const s = r.sections;
  const t = r.titles;
  const fn = footnotes(r.notes || []);
  const refs = (k) => refsFor(fn, r.note_keys, REFS[k] || []);
  const section = (key, opts, render) => {
    const sec = s[key] || { status: "missing", reason: "这次体检里没有这一段" };
    const body = sec.status === "missing" ? [missing(sec.reason)]
      : sec.status === "unsupported" ? [h("p", { class: "rv-dim" }, sec.reason || "这只没有这一段")] : render(sec);
    return card(key, t[key], { refs: refs(key), ...opts }, ...body);
  };
  const cards = {
    trend: section("trend", { wide: true }, (sec) => trend(sec, r)),
    signals: section("signals", { wide: true, aside: signalAside(s.signals) }, (sec) => signals(sec)),
    price_action: section("price_action", { aside: app.has("pa") ? h("a", { class: "text-btn", href: `#/pa/${encodeURIComponent(r.symbol)}` }, "去价格行为页") : null },
      (sec) => priceAction(sec)),
    valuation: section("valuation", {}, (sec) => valuation(sec, r)),
    pulse: section("pulse", {}, (sec) => pulse(sec)),
    events: section("events", {}, (sec) => events(sec)),
    news: section("news", { wide: true }, (sec) => news(sec)),
    checklist: card("checklist", t.checklist, { refs: refs("checklist"), wide: true }, checklist(r.checklist || [])),
  };
  const order = ["trend", "signals", "price_action", "valuation", "pulse", "events", "news", "checklist"];
  const nav = toc(order.map((k) => [cards[k], t[k]]), "体检的各段");
  return [nav, h("div", { class: "rv-grid" }, ...order.map((k) => cards[k])), fn.list];
}

// ---------------------------------------------------------------- 走势位置 ----
function trend(sec, r) {
  const r52 = sec.range52 || {};
  const v = sec.volatility || {};
  const ret = sec.returns || {};
  const day = sec.day || {};
  const tiles = [
    ["收盘", px(sec.close), day.change_pct !== undefined ? pct(day.change_pct) : null],
    [term("52 周位置"), isNum(r52.position_pct) ? `${fmtNum(r52.position_pct, 1)}%` : "--",
      h("span", { class: "rv-dim" }, `${px(r52.low)} ~ ${px(r52.high)}`)],
    ["离 52 周最高", isNum(r52.from_high_pct) ? fmtPct(r52.from_high_pct) : "--", h("span", { class: "rv-dim num" }, r52.high_date || "")],
    [term("均线排列"), sec.alignment_text || "--", null],
    [term("量比"), isNum(day.volume_ratio) ? fmtNum(day.volume_ratio, 2) : "--", day.limit && LIMIT_TEXT[day.limit] ? h("span", { class: "tag" }, LIMIT_TEXT[day.limit]) : null],
    [term("20 日年化波动", "年化波动"), isNum(v.d20) ? `${fmtNum(v.d20, 1)}%` : "--", isNum(v.d250) ? h("span", { class: "rv-dim" }, `250 日 ${fmtNum(v.d250, 1)}%`) : null],
    [term("ATR(14)", "ATR14"), px(v.atr14), isNum(v.atr_pct) ? h("span", { class: "rv-dim" }, `收盘的 ${fmtNum(v.atr_pct, 2)}%`) : null],
    ["52 周最大回撤", isNum(v.max_drawdown_pct) ? fmtPct(v.max_drawdown_pct) : "--", null],
  ];
  const mas = Object.values(sec.ma || {});
  const retCols = [["d5", "5 日"], ["d20", "20 日"], ["d60", "60 日"], ["d120", "120 日"], ["d250", "250 日"], ["ytd", "年初至今"]];
  return [
    range52Bar(r52, sec.close),
    h("div", { class: "rv-tiles" }, ...tiles.map(([k, val, sub]) => h("div", { class: "rv-tile" },
      h("div", { class: "k" }, k), h("div", { class: "v num" }, val), sub ? h("div", { class: "s" }, sub) : null))),
    h("div", { class: "rv-pair" },
      h("div", { class: "rv-side" }, h("h3", {}, "均线"),
        h("div", { class: "table-wrap" }, h("table", { class: "data rv-mini" },
          h("thead", {}, h("tr", {}, h("th", {}, "均线"), h("th", {}, "数值"), h("th", {}, "收盘离它"))),
          h("tbody", {}, ...mas.map((m) => h("tr", {}, h("td", {}, `MA${m.period}`), h("td", {}, isNum(m.value) ? px(m.value) : "根数不够"),
            h("td", {}, isNum(m.distance_pct) ? pct(m.distance_pct) : "--"))))))),
      h("div", { class: "rv-side" }, h("h3", {}, "涨跌幅"),
        h("div", { class: "table-wrap" }, h("table", { class: "data rv-mini" },
          h("thead", {}, h("tr", {}, h("th", {}, "区间"), h("th", {}, "涨跌幅"))),
          h("tbody", {}, ...retCols.map(([k, label]) => h("tr", {}, h("td", {}, label), h("td", {}, isNum(ret[k]) ? pct(ret[k]) : "--")))))))),
    h("p", { class: "rv-line rv-dim" }, `截至 ${sec.as_of} 收盘，共 ${sec.bars} 根日 K`, sec.dropped_today ? "；今天这根还没定下来，没算" : "",
      r.market !== "CN" ? "（当地时间）" : ""),
    sectionNotes(sec.notes),
  ];
}

/** 52 周的高低和现在的位置：一条细轨，一个刻度。只是位置的示意，数值在旁边的格子里。 */
function range52Bar(r52, close) {
  if (!isNum(r52.position_pct)) return null;
  const at = Math.min(100, Math.max(0, r52.position_pct));
  return h("div", { class: "rv-range", role: "img", "aria-label": `52 周区间 ${px(r52.low)} 到 ${px(r52.high)}，收盘 ${px(close)} 在 ${fmtNum(at, 1)}% 的位置` },
    h("span", { class: "rv-range-end num" }, px(r52.low)),
    h("span", { class: "rv-range-track" }, h("i", { style: { left: `${at}%` } })),
    h("span", { class: "rv-range-end num" }, px(r52.high)));
}

// ---------------------------------------------------------------- 策略信号 ----
function signalAside(sec) {
  if (!sec || sec.status !== "ok") return null;
  const c = sec.counts || {};
  return h("span", {}, `截至 ${sec.as_of} · 持有 ${c.hold || 0} / 部分 ${c.partial || 0} / 空仓 ${c.flat || 0}`);
}

function signals(sec) {
  const rows = sec.strategies.map((x) => {
    const bt = x.backtest || {};
    const ch = x.last_change;
    return h("tr", { class: x.changed_on_last_bar ? "is-changed" : "" },
      h("td", { class: "text" }, h("span", { title: x.description || "" }, x.title)),
      h("td", { class: "text" }, stateMark(x)),
      h("td", { class: "text" }, sinceText(x) || "--"),
      h("td", { class: "text" }, ch ? `${ch.date} ${ch.direction_text}` : "--"),
      h("td", {}, isNum(bt.total_return_pct) ? pct(bt.total_return_pct, 1) : "--"),
      h("td", {}, isNum(bt.buy_hold_return_pct) ? pct(bt.buy_hold_return_pct, 1) : "--"),
      h("td", {}, isNum(bt.max_drawdown_pct) ? fmtPct(bt.max_drawdown_pct, 1) : "--"),
      h("td", {}, isNum(bt.trades) ? String(bt.trades) : "--"));
  });
  const errors = (sec.errors || []).map((e) => `${e.title}：${e.error}`);
  const skipped = (sec.skipped || []).map((x) => `${x.title}没有信号：${x.reason}`);
  return [
    h("div", { class: "table-wrap rv-table" }, h("table", { class: "data rv-signals" },
      h("thead", {}, h("tr", {}, h("th", {}, "策略"), h("th", {}, "按规则现在"), h("th", {}, "从哪天起"), h("th", {}, "最近一次变化"),
        h("th", { title: `近 3 年回测：${sec.period ? `${sec.period.start} ~ ${sec.period.end}` : ""}` }, "回测收益"),
        h("th", {}, "买入持有"), h("th", {}, "最大回撤"), h("th", {}, "交易次数"))),
      h("tbody", {}, ...rows))),
    sectionNotes([...errors, ...skipped, ...(sec.notes || [])]),
    sec.disclaimer ? h("p", { class: "rv-disclaimer" }, sec.disclaimer) : null,
  ];
}

// ---------------------------------------------------------------- 价格行为 ----
function priceAction(sec) {
  const c = sec.conclusion || {};
  const d = sec.diagnosis || {};
  return [
    h("p", { class: "rv-verdict", dataset: { action: c.action || "" } }, h("b", {}, c.action_text || c.action || "--"),
      sec.stance ? h("span", { class: "tag" }, sec.stance) : null, sec.as_of ? h("span", { class: "rv-dim num" }, `截至 ${String(sec.as_of).slice(0, 10)}`) : null),
    c.reason ? h("p", { class: "rv-reason" }, c.reason) : null,
    h("dl", { class: "rv-dl" },
      row("趋势", `${d.trend_text || "--"}`),
      row("周期位置", d.cycle_text || "--"),
      row("把握度", isNum(d.confidence) ? fmtNum(d.confidence, 2) : "--"),
      ...(d.answers || []).map((a) => row(a.question, a.answer))),
    (sec.gates || []).length ? h("ul", { class: "rv-gates" }, ...sec.gates.map((g) => h("li", { class: g.passed ? "is-pass" : "is-fail" },
      icon(g.passed ? "check" : "close"), h("span", {}, h("b", {}, g.title), g.note ? ` ${g.note}` : ""),
      h("span", { class: "sr-only" }, g.passed ? "（过了）" : "（没过）")))) : null,
    (sec.key_levels || []).length ? h("div", { class: "table-wrap" }, h("table", { class: "data rv-mini rv-levels" },
      h("thead", {}, h("tr", {}, h("th", {}, "关键位"), h("th", {}, "价格"), h("th", {}, "作用"), h("th", {}, "距离"), h("th", {}, "ATR"))),
      h("tbody", {}, ...sec.key_levels.map((lv) => h("tr", {}, h("td", {}, lv.label || ""), h("td", {}, px(lv.price)),
        h("td", { class: "text" }, lv.role_text || ""), h("td", {}, isNum(lv.distance_pct) ? pct(lv.distance_pct) : "--"),
        h("td", {}, isNum(lv.distance_atr) ? fmtNum(Math.abs(lv.distance_atr), 1) : "--")))))) : null,
    sectionNotes([...(sec.checks_failed || []).map((x) => `一致性检查没过：${x}`), ...(sec.notes || [])]),
  ];
}

function row(k, v) {
  return h("div", { class: "rv-row" }, h("dt", {}, k), h("dd", {}, v));
}

// ---------------------------------------------------------------- 估值和财务 ----
function valuation(sec, r) {
  const q = sec.quote || {};
  const f = sec.financials || {};
  const periods = f.periods || [];
  const tiles = q && Object.keys(q).length ? [
    [term("市盈率（TTM）", "市盈率TTM"), isNum(q.pe_ttm) ? fmtNum(q.pe_ttm, 2) : "--"],
    [term("市净率"), isNum(q.pb) ? fmtNum(q.pb, 2) : "--"],
    [term("总市值"), money(q.market_cap)],
    ["流通市值", money(q.float_market_cap)],
    ...(isNum(q.dividend_yield_pct) ? [["股息率", `${fmtNum(q.dividend_yield_pct, 2)}%`]] : []),
    ...(isNum(q.turnover_pct) ? [["换手率", `${fmtNum(q.turnover_pct, 2)}%`]] : []),
  ] : [];
  const unit = { CNY: "元", HKD: "港元", USD: "美元" }[f.currency] || f.currency || "";
  const fin = periods.length ? h("div", { class: "table-wrap" }, h("table", { class: "data rv-mini rv-fin" },
    h("thead", {}, h("tr", {}, h("th", {}, f.basis ? `${f.basis}口径` : ""), ...periods.map((p) => h("th", {}, p.label)))),
    h("tbody", {},
      finRow("营业收入", periods, (p) => money(p.revenue)),
      finRow("　同比", periods, (p) => (isNum(p.revenue_yoy_pct) ? pct(p.revenue_yoy_pct) : "--")),
      finRow("归母净利润", periods, (p) => money(p.profit)),
      finRow("　同比", periods, (p) => (isNum(p.profit_yoy_pct) ? pct(p.profit_yoy_pct) : "--")),
      finRow("每股收益", periods, (p) => (isNum(p.eps) ? fmtNum(p.eps, Math.abs(p.eps) < 1 ? 3 : 2) : "--")),
      periods.some((p) => isNum(p.bps)) ? finRow("每股净资产", periods, (p) => (isNum(p.bps) ? fmtNum(p.bps, 2) : "--")) : null,
      finRow("ROE", periods, (p) => (isNum(p.roe_pct) ? `${fmtNum(p.roe_pct, 2)}%` : "--")),
      finRow("毛利率", periods, (p) => (isNum(p.gross_margin_pct) ? `${fmtNum(p.gross_margin_pct, 2)}%` : "--"))))) : null;
  return [
    tiles.length ? h("div", { class: "rv-tiles rv-tiles-tight" }, ...tiles.map(([k, val]) => h("div", { class: "rv-tile" },
      h("div", { class: "k" }, k), h("div", { class: "v num" }, val)))) : null,
    fin,
    fin && unit ? h("p", { class: "rv-line rv-dim" }, `金额单位：${unit}${periods[0].notice_date ? `；最近一期 ${periods[0].notice_date} 公告` : ""}`) : null,
    sectionNotes(sec.notes),
  ];
}

function finRow(label, periods, cell) {
  return h("tr", {}, h("td", {}, label), ...periods.map((p) => h("td", {}, cell(p))));
}

// ---------------------------------------------------------------- 盘面 ----
function pulse(sec) {
  const lim = sec.limit;
  const bb = sec.billboard;
  const flow = sec.flow;
  return [
    h("dl", { class: "rv-dl" },
      row("最近一个交易日", lim ? (LIMIT_TEXT[lim.state] || "没有涨停、跌停或炸板") + (lim.state === "up" && isNum(lim.boards) && lim.boards > 1 ? `（${lim.boards} 连板）` : "") : "没取到"),
      row("近一年上龙虎榜", bb ? `${isNum(bb.times_1y) ? bb.times_1y : "--"} 次${bb.last ? `，最近一次 ${bb.last}` : ""}` : "没取到"),
      row("主力净额（今天）", flow ? money(flow.today, true) : "没取到"),
      row("主力净额（近 5 天）", flow ? money(flow.d5, true) : "没取到")),
    sectionNotes(sec.notes),
  ];
}

// ---------------------------------------------------------------- 事件 ----
function events(sec) {
  if (!sec.items.length) {
    const w = sec.window || [];
    return [h("p", { class: "rv-dim" }, w.length ? `${w[0]} 到 ${w[1]} 之间没有登记的事件。` : "没有登记的事件。")];
  }
  return [h("ul", { class: "rv-feed" }, ...sec.items.map((e) => h("li", {},
    h("span", { class: "rv-when num" }, e.date.slice(5), e.time ? h("small", {}, e.time) : null),
    h("div", {}, h("span", { class: "tag" }, e.type_label), " ", h("b", {}, e.title),
      e.detail ? h("p", { class: "rv-dim" }, e.detail) : null))))];
}

// ---------------------------------------------------------------- 新闻 ----
function news(sec) {
  if (!sec.items.length) return [h("p", { class: "rv-dim" }, "没有取到这只股票的新闻。"), sectionNotes(sec.notes)];
  return [newsList(sec.items), sectionNotes(sec.notes)];
}

// ---------------------------------------------------------------- 核对清单 ----
function checklist(items) {
  const groups = [];
  for (const it of items) {
    let g = groups.find((x) => x.name === it.group);
    if (!g) { g = { name: it.group, items: [] }; groups.push(g); }
    g.items.push(it);
  }
  return h("div", { class: "table-wrap rv-table" }, h("table", { class: "data rv-check" },
    h("thead", {}, h("tr", {}, h("th", { class: "text" }, "条件"), h("th", { class: "text" }, "结果"), h("th", {}, "取到的数"))),
    ...groups.map((g) => h("tbody", {},
      h("tr", { class: "rv-group" }, h("th", { colspan: "3", scope: "colgroup" }, g.name)),
      ...g.items.map((it) => h("tr", {},
        h("td", { class: "wrap" }, it.condition),
        h("td", { class: `text ${RESULT_CLASS[it.result] || ""}` }, it.result_text),
        h("td", { class: "wrap rv-basis" }, it.basis || "")))))));
}
