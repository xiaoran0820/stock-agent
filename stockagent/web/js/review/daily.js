// 每日复盘的结果（后端 stockagent/server/review/daily.py 生成、存下来的那一份）。
//
// 排法：指数一整行；涨跌家数和行业涨跌并排；盘面一整行（涨跌停、龙虎榜、行业资金三块）；自选股一整行（宽表格）；
// 触发过的警报和之后 7 天的事件并排。内容区窄于 940 时排成一列。每段取不到的写「没取到」和原因，其余照常。
// 口径和局限做成脚注（后端给的 notes / note_keys），每段标题后面跟它的那几条注的编号。

import { emptyState, fmtNum, fmtPrice, footnotes, h, isNum } from "../ui.js";
import { card, missing, money, pct, refsFor, reused, sectionNotes, stockLink } from "./parts.js";

const LIMIT_TEXT = { up: "涨停", down: "跌停", broken: "炸板" };
const REFS = {
  indexes: ["date", "indexes"], breadth: ["snapshot", "breadth"], sectors: ["snapshot", "sectors"], pulse: ["pulse"],
  watchlist: ["watchlist", "signals", "signal_day"], alerts: ["alerts"], events: ["events"],
};

export function dailyBody(app, data) {
  const r = data.report;
  const s = r.sections;
  const t = r.titles;
  const fn = footnotes(r.notes || []);
  const refs = (k) => refsFor(fn, r.note_keys, REFS[k] || []);
  const section = (key, opts, render) => {
    const sec = s[key] || { status: "missing", reason: "这份复盘里没有这一段" };
    const body = sec.status === "missing" ? [missing(sec.reason)] : render(sec);
    return card(key, t[key], { refs: refs(key), ...opts }, reused(sec), ...body);
  };
  return [
    h("div", { class: "rv-grid" },
      section("indexes", { wide: true }, (sec) => indexes(sec, r)),
      section("breadth", {}, breadth),
      section("sectors", {}, sectors),
      section("pulse", { wide: true }, pulse),
      section("watchlist", { wide: true, aside: watchAside(s.watchlist) }, (sec) => watchlist(app, sec, r)),
      section("alerts", {}, (sec) => alerts(app, sec)),
      section("events", {}, (sec) => events(app, sec))),
    fn.list,
  ];
}

// ---------------------------------------------------------------- 指数 ----
function indexes(sec, r) {
  const tiles = sec.items.map((i) => h("div", { class: "rv-tile" },
    h("div", { class: "k" }, i.name),
    h("div", { class: "v num" }, fmtNum(i.close, 2)),
    h("div", { class: "s" }, pct(i.change_pct),
      i.date !== r.date ? h("span", { class: "rv-date num", title: "这个指数最近一个收完盘的交易日" }, i.date.slice(5)) : null)));
  return [h("div", { class: "rv-tiles" }, ...tiles), sectionNotes(sec.notes)];
}

// ---------------------------------------------------------------- 涨跌家数 ----
function breadth(sec) {
  const b = sec.data || {};
  const facts = [
    ["上涨", b.up, "up"], ["下跌", b.down, "down"], ["平", b.flat, ""], ["停牌", b.suspended, ""],
  ];
  const limits = isNum(b.limit_up) ? [["涨停", b.limit_up, "up"], ["跌停", b.limit_down, "down"]] : [];
  const buckets = (b.buckets || []).filter((x) => x && x.label);
  return [
    h("div", { class: "rv-counts" }, ...[...facts, ...limits].map(([k, v, cls]) => h("div", {},
      h("span", { class: "k" }, k), h("b", { class: `num ${cls}` }, isNum(v) ? String(v) : "--")))),
    h("p", { class: "rv-line" }, b.universe || "全部 A 股", isNum(b.median_change_pct) ? ["，涨跌幅中位数 ", pct(b.median_change_pct)] : null),
    buckets.length ? h("details", { class: "rv-more" }, h("summary", {}, "涨跌幅分布"), bucketTable(buckets)) : null,
    sectionNotes(sec.notes),
  ];
}

// 分布竖着排：十来档横着放要在半宽的卡里左右滚。每档一条横条，长短按家数（最多的那档占满），涨的档红、跌的档绿（这是涨跌方向）
function bucketTable(buckets) {
  const max = Math.max(1, ...buckets.map((x) => (isNum(x.count) ? x.count : 0)));
  const side = (x) => {
    if (isNum(x.lo) || isNum(x.hi) || x.lo === null || x.hi === null) {
      if (x.lo === 0 && x.hi === 0) return "";
      return (isNum(x.lo) && x.lo >= 0) ? "up" : "down";
    }
    return x.label === "平" ? "" : /^[-<−]/.test(String(x.label).trim()) ? "down" : "up";
  };
  return h("div", { class: "table-wrap" }, h("table", { class: "data rv-buckets" },
    h("thead", {}, h("tr", {}, h("th", { class: "text" }, "涨跌幅"), h("th", {}, "家数"), h("th", { class: "text", "aria-hidden": "true" }))),
    h("tbody", {}, ...buckets.map((x) => h("tr", {},
      h("td", { class: "text num" }, x.label),
      h("td", {}, isNum(x.count) ? String(x.count) : "--"),
      h("td", { class: "rv-bar-cell", "aria-hidden": "true" },
        isNum(x.count) ? h("span", { class: `rv-hbar ${side(x)}`, style: { "--w": String(x.count / max) } }) : null))))));
}

// ---------------------------------------------------------------- 行业 ----
function sectors(sec) {
  const side = (title, rows) => h("div", { class: "rv-side" }, h("h3", {}, title),
    h("ol", { class: "rv-rank" }, ...rows.map((x) => h("li", {},
      h("span", { class: "rv-rank-name" }, x.name),
      h("span", { class: "rv-dim num" }, isNum(x.up_count) && isNum(x.member_count) ? `${x.up_count}/${x.member_count} 涨` : ""),
      pct(x.change_pct)))));
  return [
    h("p", { class: "rv-line" }, sec.title || "行业"),
    h("div", { class: "rv-pair" }, side(`涨幅前 ${sec.top.length}`, sec.top), side(`跌幅前 ${sec.bottom.length}`, sec.bottom)),
    sectionNotes(sec.notes),
  ];
}

// ---------------------------------------------------------------- 盘面 ----
function pulse(sec) {
  const lim = sec.limit;
  const bb = sec.billboard;
  const flow = sec.flow;
  const blockMissing = (what) => h("p", { class: "rv-dim" }, `${what}没取到`);
  const limitBlock = lim ? [
    h("div", { class: "rv-counts" },
      ...[["涨停", lim.up, "up"], ["跌停", lim.down, "down"], ["炸板", lim.broken, ""], ["最高连板", lim.max_boards, ""]]
        .map(([k, v, cls]) => h("div", {}, h("span", { class: "k" }, k), h("b", { class: `num ${cls}` }, isNum(v) ? String(v) : "--")))),
    isNum(lim.broken_rate) ? h("p", { class: "rv-line" }, `炸板率 ${Math.round(lim.broken_rate * 100)}%`) : null,
    (lim.ladder || []).length ? h("ul", { class: "rv-ladder" }, ...lim.ladder.slice(0, 6).map((x) => h("li", {},
      h("b", { class: "num" }, `${x.boards} 板`), h("span", { class: "rv-dim" }, `${x.count} 只`),
      h("span", {}, (x.names || []).slice(0, 6).join("、") + ((x.names || []).length > 6 ? " 等" : ""))))) : null,
  ] : [blockMissing("涨停梯队")];
  const bbBlock = bb ? [
    h("p", { class: "rv-line" }, `上榜 ${isNum(bb.count) ? bb.count : "--"} 只`, (bb.top || []).length ? "，净买入最多的：" : ""),
    (bb.top || []).length ? h("ol", { class: "rv-rank is-plain" }, ...bb.top.slice(0, 5).map((x) => h("li", {},
      h("span", { class: "rv-rank-name", title: x.reason ? `${x.name || x.symbol}：${x.reason}` : null }, x.name || x.symbol, x.reason ? h("small", {}, x.reason) : null),
      h("span", { class: "num" }, money(x.net_buy, true))))) : null,
  ] : [blockMissing("龙虎榜")];
  const flowSide = (rows) => h("ol", { class: "rv-rank is-plain" }, ...(rows || []).map((x) => h("li", {},
    h("span", { class: "rv-rank-name" }, x.name), h("span", { class: "num" }, money(x.net, true)))));
  const flowBlock = flow ? [
    h("h4", {}, "净流入最多"), flowSide(flow.industry_top),
    h("h4", {}, "净流出最多"), flowSide(flow.industry_bottom),
  ] : [blockMissing("行业资金")];
  return [
    h("div", { class: "rv-three" },
      h("div", { class: "rv-side" }, h("h3", {}, "涨跌停"), ...limitBlock),
      h("div", { class: "rv-side" }, h("h3", {}, "龙虎榜"), ...bbBlock),
      h("div", { class: "rv-side" }, h("h3", {}, "行业主力资金"), ...flowBlock)),
    sectionNotes(sec.notes),
  ];
}

// ---------------------------------------------------------------- 自选股 ----
function watchAside(sec) {
  if (!sec || sec.status !== "ok") return null;
  return h("span", {}, `${sec.items.length} 只 · 信号变了 `, h("b", { class: "num" }, String(sec.changed || 0)), " 个");
}

function watchlist(app, sec, r) {
  if (sec.status === "empty") {
    return [emptyState({ title: "默认自选里还没有股票", text: sec.text || "在行情页把股票加进自选，下一份复盘就会列出它们当天的表现和信号有没有变。",
      action: { label: "去行情页", href: "#/market" }, primary: false })];
  }
  const rows = sec.items.map((it) => {
    const sig = it.signals || {};
    const changed = sig.changed || [];
    return h("tr", {},
      h("td", { class: "text" }, stockLink(app, it.symbol, it.name),
        it.limit && LIMIT_TEXT[it.limit] ? h("span", { class: "tag" }, LIMIT_TEXT[it.limit]) : null,
        it.note ? h("small", { class: "rv-row-note" }, it.note) : null),
      h("td", { class: it.as_of !== r.date ? "rv-off" : "" }, it.as_of.slice(5)),
      h("td", {}, fmtPrice(it.close)),
      h("td", {}, pct(it.change_pct)),
      h("td", {}, pct(it.change_5d_pct)),
      h("td", {}, isNum(it.volume_ratio) ? fmtNum(it.volume_ratio, 2) : "--"),
      h("td", {}, sig.total ? `${sig.hold} / ${sig.partial} / ${sig.flat}` : "--"),
      h("td", { class: "wrap" }, changed.length ? h("ul", { class: "rv-changed" }, ...changed.map((c) => h("li", {}, h("b", {}, c.title), " ", c.text)))
        : h("span", { class: "rv-dim" }, "没变")));
  });
  const errors = (sec.errors || []).map((e) => h("li", {}, `${e.name}：没取到（${e.error}）`));
  return [
    h("div", { class: "table-wrap rv-table" }, h("table", { class: "data rv-watch" },
      h("thead", {}, h("tr", {}, h("th", {}, "股票"), h("th", {}, "截至"), h("th", {}, "收盘"), h("th", {}, "涨跌幅"), h("th", {}, "5 日"),
        h("th", {}, "量比"), h("th", { title: "11 个内置策略里，按规则现在是持有 / 部分持有 / 空仓的各有几个" }, "持有 / 部分 / 空仓"),
        h("th", {}, "最近一根变了的信号"))),
      h("tbody", {}, ...rows))),
    errors.length ? h("ul", { class: "rv-notes" }, ...errors) : null,
    sectionNotes(sec.notes),
  ];
}

// ---------------------------------------------------------------- 警报 ----
function alerts(app, sec) {
  if (!sec.items.length) return [h("p", { class: "rv-dim" }, sec.text || "这段时间没有警报触发。"), sectionNotes(sec.notes)];
  return [
    h("ul", { class: "rv-feed" }, ...sec.items.map((f) => h("li", {},
      h("span", { class: "rv-when num" }, String(f.time || "").slice(0, 5), h("small", {}, String(f.time || "").slice(6))),
      h("div", {}, f.symbol ? stockLink(app, f.symbol, f.stock) : h("b", {}, f.stock || ""),
        h("p", {}, [f.alert, f.message].filter(Boolean).join("："), isNum(f.price) ? h("span", { class: "rv-dim num" }, ` · ${fmtPrice(f.price)}`) : null))))),
    sectionNotes(sec.notes),
  ];
}

// ---------------------------------------------------------------- 事件 ----
function events(app, sec) {
  if (!sec.items.length) return [h("p", { class: "rv-dim" }, sec.text || "没有登记的事件。"), sectionNotes(sec.notes)];
  return [
    h("ul", { class: "rv-feed" }, ...sec.items.map((e) => h("li", {},
      h("span", { class: "rv-when num" }, e.date.slice(5), e.time ? h("small", {}, e.time) : null),
      h("div", {}, e.symbol ? stockLink(app, e.symbol, e.name) : h("b", {}, e.name || ""), " ", h("span", { class: "tag" }, e.type_label),
        h("p", {}, e.title, e.detail ? h("span", { class: "rv-dim" }, `（${e.detail}）`) : null))))),
    sectionNotes(sec.notes),
  ];
}

