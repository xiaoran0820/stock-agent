// 看板 · 总览（#/board/<cn|hk|us|global|crypto>）：一个市场一屏。数据从哪来、口径和局限见 docs/tx-market-notes.md。
// A 股 / 港股 / 美股：指数 → 分时 + 涨跌分布 → 热力图 → 涨跌榜。全球：几组报价表。加密货币：主要币种、K 线、成交额前 50。
//
// 刷新：指数和分时在这个市场交易时 30 秒自动刷一次（加密货币不休市，行情表也 30 秒一次）；切走、窗口藏起来就停。
// 涨跌分布、热力图、涨跌榜点「刷新」才重取：它们要把全市场翻一遍（全部 A 股 5000 多只），后端也按交易时段缓存，
// 自动刷只会白白多请求。先后点得快的时候（换市场、换板块）：每次渲染领一个号，晚到的旧结果不画。

import { klineChart } from "../charts.js";
import { renderReadout } from "../cards.js";
import { dirClass, emptyState, errorBox, fill, fmtBig, fmtNum, fmtPct, fmtPrice, fmtQuoteTime, fmtSigned, footnotes, h, icon,
         isNum, readPref, segmented, skeleton, writePref } from "../ui.js";
import { m2, shortTime, stockHref } from "./api.js";
import { heatLegend, heatmap } from "./heatmap.js";
import { intradayChart } from "./intraday.js";

export const MARKET_IDS = ["cn", "hk", "us", "global", "crypto"];
const MARKETS = [["cn", "A 股"], ["hk", "港股"], ["us", "美股"], ["global", "全球"], ["crypto", "加密货币"]];
const CODE = { cn: "CN", hk: "HK", us: "US" };
const CLOCK = { CN: "北京时间", HK: "香港时间", US: "美东时间" };
const PREF = { market: "sa-board-market", kind: "sa-board-heat-kind", size: "sa-board-heat-size", view: "sa-board-heat-view",
               interval: "sa-board-crypto-interval", movers: "sa-board-movers" };
// 板块分类的短名（分段按钮上）；全名取后端 meta 的 sector_kinds
const KIND_SHORT = { hy: "行业", hy2: "二级行业", gn: "概念", dy: "地域" };
const MOVERS = [["gainers", "涨幅榜"], ["losers", "跌幅榜"], ["active", "成交额榜"]];
const MOVERS_ROWS = 15;
const CONCEPT_MAX = 150;          // 概念板块有几百个、互相重叠，方块只画面积最大的这么多个（列表里是全部）
const REFRESH = 30000;
const CLOSED_REFRESH = 300000;
const CRYPTO_INTERVALS = [["1m", "1 分"], ["5m", "5 分"], ["15m", "15 分"], ["1h", "1 时"], ["4h", "4 时"], ["1d", "日"], ["1w", "周"]];
const CN_OFFSET = 8 * 3600;       // 加密货币的 K 线按北京时间画（图表库的时间轴按 UTC 显示，所以整体挪 8 小时）

/** 加密货币的价格显示几位小数：大约留 4 位有效数字（BTC 2 位，DOGE 4 位，PEPE 这种 0.00001 的 8 位）。 */
const cdigits = (p) => (isNum(p) && p > 0 ? Math.max(2, Math.min(8, Math.ceil(-Math.log10(p)) + 3)) : 2);

/** 面板：标题、右边的说明（取数时间、范围）、工具，下面是内容。 */
function panel(title, { tools = [], cls = "" } = {}) {
  const titleEl = h("h2", {}, title);
  const aside = h("span", { class: "m2-aside" });
  const body = h("div", { class: "m2-panel-body" });
  const el = h("section", { class: `panel m2-panel${cls ? ` ${cls}` : ""}` },
    h("div", { class: "m2-panel-head" }, titleEl, aside, tools.length ? h("div", { class: "m2-tools" }, ...tools) : null), body);
  return { el, body, aside, title: titleEl };
}

const notesOf = (...lists) => footnotes(lists.flat().filter(Boolean)).list;
const nameCell = (symbol, name) => h("td", { class: "text m2-name" },
  h("a", { href: stockHref(symbol) }, h("b", {}, name || symbol), h("span", {}, symbol)));
const pctCell = (v) => h("td", { class: `num ${dirClass(v)}` }, fmtPct(v));
const busy = (el, on) => el.classList.toggle("is-busy", on);

export class OverviewPart {
  constructor(ctx) {
    this.ctx = ctx;
    const saved = readPref(PREF.market);
    this.market = MARKET_IDS.includes(saved) ? saved : "cn";
    this.rendered = null;
    this.seq = 0;
    this.timer = 0;
    this.visible = false;
    this.handles = [];             // 图表、热力图：换市场、重画时销毁
    this.picked = {};              // 各市场选中的指数 / 币种（分时、K 线看哪一个）
    this.seen = new Map();         // 价格上次画的是多少：刷新时涨了闪红、跌了闪绿
    this.meta = null;
    this.kind = readPref(PREF.kind, "hy");
    this.size = readPref(PREF.size, "market_cap") === "amount" ? "amount" : "market_cap";
    this.view = readPref(PREF.view, "map") === "list" ? "list" : "map";
    this.interval = CRYPTO_INTERVALS.some(([v]) => v === readPref(PREF.interval)) ? readPref(PREF.interval) : "1h";
    this.moversShow = MOVERS.some(([v]) => v === readPref(PREF.movers)) ? readPref(PREF.movers) : "gainers";
    this.hkBreadth = false;        // 港股的涨跌家数点了才取

    this.seg = segmented(MARKETS, this.market, (v) => ctx.go(v), "市场");
    this.stamp = h("span", { class: "m2-stamp" });
    this.bar = h("div", { class: "m2-bar" }, this.seg.el, h("span", { class: "grow" }), this.stamp,
      h("button", { class: "btn btn-small", type: "button", onClick: () => this.refresh() }, "刷新"));
    this.body = h("div", { class: "m2-ov" });
    this.el = h("div", { class: "m2-part" }, this.bar, this.body);
    document.addEventListener("visibilitychange", () => { if (!document.hidden && this.visible) this.schedule(0); });
  }

  // ---------------------------------------------------------------- 路由 ----
  show(sub) {
    const id = MARKET_IDS.includes(sub) ? sub : this.market;
    this.visible = true;
    if (id !== this.rendered) {
      this.market = id;
      writePref(PREF.market, id);
      this.seg.set(id);
      this.render();
    } else {
      this.paintStatus();
      this.schedule();
    }
  }

  hide() {
    this.visible = false;
    clearTimeout(this.timer);
  }

  context() {
    if (this.market === "crypto" && this.crypto) {
      const lines = this.crypto.majors.slice(0, 6).map((x) => `${x.base} ${fmtPrice(x.price, cdigits(x.price))} USDT，24 小时 ${fmtPct(x.change_pct)}`);
      return { label: "看板：加密货币", text: `我在看「看板 · 加密货币」（币安现货）。${lines.join("；")}。` };
    }
    const b = this.board;
    if (!b || !b.indexes) return null;
    const lines = b.indexes.map((q) => `${q.name}（${q.symbol}）${fmtPrice(q.price, 2)}，${fmtPct(q.change_pct)}`);
    return { label: `看板：${b.name}`, text: `我在看「看板 · ${b.name}」，${b.status ? b.status.phase : ""}。指数：${lines.join("；")}。` };
  }

  /** 热力图、分时的颜色都是 CSS 变量，换主题自己跟着变；只有 K 线（图表库在创建时读颜色）要重画。 */
  retheme() {
    if (this.rendered === "crypto" && this.kHandle) this.loadKline();
  }

  render() {
    this.seq += 1;
    clearTimeout(this.timer);
    this.dispose();
    this.rendered = this.market;
    this.board = null;
    this.ctx.setStatus(null);
    this.stamp.textContent = "";
    if (this.market === "global") this.renderGlobal();
    else if (this.market === "crypto") this.renderCrypto();
    else this.renderStocks();
    this.ctx.changed();
  }

  dispose() {
    for (const x of this.handles) { try { x.destroy(); } catch (e) { /* 已经销毁 */ } }
    this.handles = [];
  }

  /** 「刷新」：已经画着的内容先调暗，新的到了再换上（不闪成骨架）。 */
  refresh() {
    if (this.market === "global") this.loadGlobal(true);
    else if (this.market === "crypto") { this.loadCrypto(true); this.loadKline(); }
    else {
      this.loadBoard(true);
      if (this.market !== "hk" || this.hkBreadth) this.loadBreadth(true);
      if (this.market !== "hk") this.loadHeat(true);
      this.loadMovers(true);
    }
  }

  /** 交易时 30 秒一刷指数和分时（加密货币一直 30 秒）；休市时 5 分钟看一次指数，好在开盘时接上。
   *  delay 给 0 是窗口刚回到前台。 */
  schedule(delay) {
    clearTimeout(this.timer);
    if (!this.visible || this.market === "global") return;
    const open = this.market === "crypto" || Boolean(this.board && this.board.status && this.board.status.is_open);
    if (delay === undefined) delay = open ? REFRESH : CLOSED_REFRESH;
    this.timer = setTimeout(async () => {
      if (!document.hidden && this.visible && this.el.isConnected) {
        if (this.market === "crypto") await this.loadCrypto(true, true);
        else await this.loadBoard(true, true);
      }
      this.schedule();
    }, delay);
  }

  /** 和这个位置上次画出来的价格比：涨了返回 " tick-up"，跌了 " tick-down"（闪一下底色），第一次或没变返回 ""。 */
  tick(key, price) {
    const before = this.seen.get(key);
    if (isNum(price)) this.seen.set(key, price);
    if (!isNum(before) || !isNum(price) || before === price) return "";
    return price > before ? " tick-up" : " tick-down";
  }

  setStamp(iso) {
    const t = shortTime(iso);
    this.stamp.textContent = t ? `更新于 ${t.slice(6)}` : "";
  }

  paintStatus() {
    const b = this.board;
    if (this.market === "global") { this.ctx.setStatus("外盘指数、汇率、商品期货和主要加密货币"); return; }
    if (this.market === "crypto") { this.ctx.setStatus(h("i", { class: "live", dataset: { open: "true" }, "aria-hidden": "true" }), "币安现货，对 USDT 计价，24 小时不休市"); return; }
    if (!b || !b.status) return;
    const s = b.status;
    this.ctx.setStatus(h("i", { class: "live", dataset: { open: String(Boolean(s.is_open)) }, "aria-hidden": "true" }),
      `${b.name} · ${s.phase} · ${CLOCK[b.market] || ""} ${s.local_time.slice(5)}`);
  }

  async loadMeta() {
    if (!this.meta) {
      try { this.meta = await m2.meta(); } catch (e) { this.meta = { sector_kinds: { hy: "申万一级行业", gn: "概念板块", dy: "地域板块" } }; }
    }
    return this.meta;
  }

  // ============================================================ A 股 / 港股 / 美股 ====
  renderStocks() {
    const code = CODE[this.market];
    this.tiles = h("div", { class: "m2-tiles", role: "group", "aria-label": "指数（点一个看它的分时）" }, skeleton("strip"));
    this.intra = panel("分时", { cls: "m2-intra-panel" });
    this.intraRead = h("div", { class: "m2-intra-read", "aria-live": "off" });
    this.breadthP = panel("涨跌分布", { cls: "m2-breadth" });
    const kinds = code === "CN" ? h("span", { class: "m2-kinds" }) : null;
    this.heatP = panel("热力图", { cls: "m2-heat-panel", tools: code === "HK" ? [] : [
      kinds,
      segmented([["market_cap", "市值"], ["amount", "成交额"]], this.size, (v) => {
        this.size = v; writePref(PREF.size, v); this.loadHeat();
      }, "方块的面积按").el,
      segmented([["map", "方块"], ["list", "列表"]], this.view, (v) => {
        this.view = v; writePref(PREF.view, v); this.paintHeat();
      }, "看法").el,
    ].filter(Boolean) });
    this.kindsHolder = kinds;
    this.heatData = null;
    this.memberData = null;
    const moversSeg = segmented(MOVERS, this.moversShow, (v) => {
      this.moversShow = v; writePref(PREF.movers, v); this.moversP.body.dataset.show = v;
    }, "看哪个榜");
    this.moversP = panel("涨跌榜", { cls: "m2-movers", tools: [h("span", { class: "m2-narrow-only" }, moversSeg.el)] });
    this.moversP.body.dataset.show = this.moversShow;
    this.drill = null;
    fill(this.body,
      this.tiles,
      h("div", { class: "m2-row" }, this.intra.el, this.breadthP.el),
      this.heatP.el,
      this.moversP.el,
      this.boardNotes = h("div"));
    this.loadBoard();
    this.loadBreadth();
    if (code === "HK") {
      fill(this.heatP.body, emptyState({ title: "港股还没有热力图",
        text: "没找到不要密钥、能用的港股行业分类接口，所以没做。港股的涨跌分布、涨跌榜照常有。" }));
    } else {
      if (kinds) this.loadMeta().then((meta) => this.paintKinds(meta));
      this.loadHeat();
    }
    this.loadMovers();
  }

  // ---------------------------------------------------------------- 指数 ----
  async loadBoard(quiet = false, auto = false) {
    const seq = this.seq;
    const id = this.market;
    if (quiet && !auto) busy(this.tiles, true);
    try {
      const b = await m2.board(id);
      if (seq !== this.seq) return;
      this.board = b;
      this.paintTiles();
      this.paintStatus();
      this.setStamp(b.fetched_at);
      fill(this.boardNotes, b.notes && b.notes.length ? notesOf(b.notes) : null);
      this.loadIntraday(quiet);
      this.ctx.changed();
    } catch (e) {
      if (seq !== this.seq) return;
      if (!auto) fill(this.tiles, errorBox(`指数没有取到：${e.message}`, () => this.loadBoard()));
    } finally {
      if (seq === this.seq) busy(this.tiles, false);
      if (seq === this.seq && !auto) this.schedule();
    }
  }

  pickedIndex() {
    const list = (this.board && this.board.indexes) || [];
    const want = this.picked[this.market];
    return list.find((q) => q.symbol === want) || list[0] || null;
  }

  paintTiles() {
    const b = this.board;
    const cur = this.pickedIndex();
    if (!b.indexes.length) {
      fill(this.tiles, emptyState({ title: "指数行情没有取到", text: "数据源这会儿没给数据，稍后点「刷新」再试。" }));
      return;
    }
    fill(this.tiles, ...b.indexes.map((q) => {
      const dir = dirClass(q.change_pct);
      return h("button", { class: "index-tile", type: "button", "aria-pressed": String(Boolean(cur && cur.symbol === q.symbol)),
        title: `看${q.name}的分时`, onClick: () => {
          if (cur && cur.symbol === q.symbol) return;
          this.picked[this.market] = q.symbol;
          this.paintTiles();
          this.loadIntraday();
        } },
        h("div", { class: "n" }, q.name),
        h("div", { class: `p ${dir}${this.tick(`idx:${q.symbol}`, q.price)}` }, fmtPrice(q.price, 2)),
        h("div", { class: `c ${dir}` }, `${fmtSigned(q.change, 2)}  ${fmtPct(q.change_pct)}`));
    }));
  }

  // ---------------------------------------------------------------- 分时 ----
  async loadIntraday(quiet = false) {
    const seq = this.seq;
    const q = this.pickedIndex();
    const p = this.intra;
    if (!q) return;
    fill(p.title, `${q.name} 分时`);
    fill(p.aside, h("a", { href: stockHref(q.symbol), class: "m2-link" }, "行情页", icon("forward")));
    if (this.market === "us") {
      fill(p.body, emptyState({ title: "美股指数画不出分时",
        text: "腾讯的美股指数分时只给最新的一个点（2026-12-08 实测），画不出走势；行情页里有它的日 K。" }));
      return;
    }
    const chartBox = h("div", { class: "m2-intra" });
    if (!quiet || !p.body.querySelector(".m2-intra")) fill(p.body, this.intraRead, h("div", { class: "m2-intra" }, skeleton("chart")));
    try {
      const data = await m2.minute(q.symbol);
      const now = this.pickedIndex();
      if (seq !== this.seq || !now || now.symbol !== q.symbol) return;
      const pts = data.points || [];
      if (!pts.length) {
        fill(p.body, emptyState({ title: "还没有分时数据", text: "今天还没开盘，或者数据源还没给。开盘以后这里每 30 秒更新一次。" }));
        return;
      }
      // 分时是哪一天的：开盘前、集合竞价时数据源可能还给着上一个交易日的，那时的昨收对不上，用当天第一个价做中线
      const day = String(data.date || "");
      const qDay = (q.time || "").slice(0, 10).replace(/-/g, "");
      const sameDay = !day || !qDay || day === qDay;
      const base = sameDay ? q.prev_close : null;
      const label = sameDay ? "昨收" : "开盘";
      const dayText = day.length === 8 ? `${day.slice(4, 6)}-${day.slice(6, 8)}` : "";
      for (const x of this.handles.filter((x) => x.kind === "intra")) x.destroy();
      this.handles = this.handles.filter((x) => x.kind !== "intra");
      fill(p.body, this.intraRead, chartBox);
      const handle = intradayChart(chartBox, { points: pts, prevClose: base, market: CODE[this.market], digits: 2,
        onReadout: (pt) => this.paintIntraRead(pt, isNum(base) ? base : pts[0].price, label, sameDay ? "" : dayText) });
      handle.kind = "intra";
      this.handles.push(handle);
    } catch (e) {
      if (seq !== this.seq) return;
      if (!quiet) fill(p.body, errorBox(`分时没有取到：${e.message}`, () => this.loadIntraday()));
    }
  }

  paintIntraRead(pt, base, label, day) {
    if (!pt) { fill(this.intraRead); return; }
    const chg = base ? ((pt.price - base) / base) * 100 : null;
    const dir = dirClass(chg);
    fill(this.intraRead,
      h("span", { class: "num" }, `${day ? `${day} ` : ""}${pt.time.slice(0, 2)}:${pt.time.slice(2, 4)}`),
      h("b", { class: `num ${dir}` }, fmtPrice(pt.price, 2)),
      h("b", { class: `num ${dir}` }, fmtPct(chg)),
      h("span", { class: "grow" }),
      h("span", { class: "muted" }, `${label} `, h("span", { class: "num" }, fmtPrice(base, 2))));
  }

  // ------------------------------------------------------------ 涨跌分布 ----
  async loadBreadth(quiet = false) {
    const seq = this.seq;
    const p = this.breadthP;
    const code = CODE[this.market];
    if (code === "HK" && !this.hkBreadth) {
      fill(p.body, emptyState({ title: "港股的涨跌家数要点了才统计",
        text: "港股的排行榜一页只给 20 只，统计一次要把主板翻完，大约要等十几秒。",
        action: { label: "统计涨跌家数", onClick: () => { this.hkBreadth = true; this.loadBreadth(); } }, primary: false }));
      return;
    }
    if (quiet) busy(p.body, true);
    else fill(p.body, h("div", { class: "m2-pad" }, skeleton("rows")));
    try {
      const b = await m2.breadth(code);
      if (seq !== this.seq) return;
      this.paintBreadth(b);
    } catch (e) {
      if (seq !== this.seq) return;
      fill(p.body, errorBox(`涨跌家数没有取到：${e.message}`, () => this.loadBreadth()));
    } finally {
      if (seq === this.seq) busy(p.body, false);
    }
  }

  paintBreadth(b) {
    const p = this.breadthP;
    fill(p.aside, `${b.universe} · ${shortTime(b.fetched_at).slice(6)}`);
    const total = b.up + b.down + b.flat;
    const share = (n) => (total ? (n / total) * 100 : 0);
    const count = (label, n, cls) => h("div", { class: `m2-count${cls ? ` ${cls}` : ""}` }, h("span", {}, label), h("b", { class: "num" }, fmtNum(n, 0)));
    const most = Math.max(1, ...b.buckets.map((x) => x.count));
    fill(p.body,
      h("div", { class: "m2-counts" },
        count("上涨", b.up, "up"), count("平盘", b.flat, "flat"), count("下跌", b.down, "down"),
        isNum(b.limit_up) ? count("涨停", b.limit_up, "up") : null,
        isNum(b.limit_down) ? count("跌停", b.limit_down, "down") : null,
        count("停牌或没成交", b.suspended, "flat")),
      h("div", { class: "m2-ratio", role: "img", "aria-label": `上涨 ${b.up} 只，平盘 ${b.flat} 只，下跌 ${b.down} 只` },
        h("i", { class: "up", style: { width: `${share(b.up)}%` } }), h("i", { class: "flat", style: { width: `${share(b.flat)}%` } }),
        h("i", { class: "down", style: { width: `${share(b.down)}%` } })),
      h("dl", { class: "m2-facts" },
        h("div", {}, h("dt", {}, "涨跌幅中位数"), h("dd", { class: dirClass(b.median_change_pct) }, fmtPct(b.median_change_pct))),
        h("div", {}, h("dt", {}, "成交额合计"), h("dd", {}, fmtBig(b.amount)))),
      h("div", { class: "m2-buckets", role: "list", "aria-label": "涨跌幅分布" },
        ...b.buckets.map((x) => {
          const cls = x.label === "平" ? "flat" : (x.lo !== null && x.lo >= 0) ? "up" : "down";
          return h("div", { class: "m2-bucket", role: "listitem" },
            h("span", { class: "lb num" }, x.label),
            h("span", { class: "bar" }, h("i", { class: cls, style: { width: `${(x.count / most) * 100}%` } })),
            h("span", { class: "n num" }, fmtNum(x.count, 0)));
        })),
      notesOf(b.notes));
  }

  // ---------------------------------------------------------------- 热力图 ----
  paintKinds(meta) {
    if (!this.kindsHolder) return;
    const kinds = Object.keys(meta.sector_kinds || {}).filter((k) => KIND_SHORT[k]);
    if (!kinds.includes(this.kind)) this.kind = "hy";
    fill(this.kindsHolder, segmented(kinds.map((k) => [k, KIND_SHORT[k]]), this.kind, (v) => {
      this.kind = v; writePref(PREF.kind, v); this.drill = null; this.loadHeat();
    }, "板块分类").el);
  }

  async loadHeat(quiet = false) {
    const seq = this.seq;
    const p = this.heatP;
    const code = CODE[this.market];
    if (this.drill) { this.loadMembers(quiet); return; }
    if (quiet || this.heatData) busy(p.body, true);
    else fill(p.body, h("div", { class: "m2-heat m2-heat-wait" }, skeleton("chart")));
    try {
      const d = await m2.heatmap(code, code === "CN" ? this.kind : "hy", this.size);
      if (seq !== this.seq) return;
      this.heatData = d;
      this.paintHeat();
    } catch (e) {
      if (seq !== this.seq) return;
      this.heatData = null;
      fill(p.body, errorBox(`热力图的数据没有取到：${e.message}`, () => this.loadHeat()));
    } finally {
      if (seq === this.seq) busy(p.body, false);
    }
  }

  async loadMembers(quiet = false) {
    const seq = this.seq;
    const p = this.heatP;
    const drill = this.drill;
    busy(p.body, true);
    try {
      const d = await m2.sectorMembers(drill.code);
      if (seq !== this.seq || this.drill !== drill) return;
      this.memberData = d;
      this.paintHeat();
    } catch (e) {
      if (seq !== this.seq || this.drill !== drill) return;
      if (quiet && this.memberData) return;
      fill(p.body, this.crumbs(), errorBox(`${drill.name}的成分股没有取到：${e.message}`, () => this.loadMembers()));
    } finally {
      if (seq === this.seq) busy(p.body, false);
    }
  }

  crumbs() {
    const kindName = (this.meta && this.meta.sector_kinds && this.meta.sector_kinds[this.kind]) || "板块";
    return h("div", { class: "m2-crumbs" },
      h("button", { class: "btn btn-small btn-quiet", type: "button", onClick: () => { this.drill = null; this.memberData = null; this.paintHeat(); } },
        icon("back"), kindName),
      h("span", { class: "sep", "aria-hidden": "true" }, "/"),
      h("b", {}, this.drill.name));
  }

  /** 热力图的数据 → 统一的格子：{ key, name, size, change_pct, group, raw }。 */
  heatItems() {
    if (this.drill) {
      const d = this.memberData;
      return d ? d.items.filter((r) => isNum(r.market_cap) && r.market_cap > 0 && isNum(r.change_pct) && !r.suspended)
        .map((r) => ({ key: r.symbol, name: r.name, size: r.market_cap, change_pct: r.change_pct, raw: r })) : [];
    }
    const d = this.heatData;
    if (!d) return [];
    const items = d.items.map((r) => ({ key: r.code, name: r.name, size: r.size, change_pct: r.change_pct, group: r.group || null, raw: r }));
    return d.kind === "gn" && this.view === "map" ? items.slice(0, CONCEPT_MAX) : items;
  }

  paintHeat() {
    const p = this.heatP;
    const d = this.drill ? this.memberData : this.heatData;
    for (const x of this.handles.filter((x) => x.kind === "heat")) x.destroy();
    this.handles = this.handles.filter((x) => x.kind !== "heat");
    if (!d) { if (this.drill) this.loadMembers(); return; }
    const items = this.heatItems();
    const cap = this.drill || this.market === "us" ? 5 : 3;
    const read = h("div", { class: "m2-heat-read", "aria-live": "off" });
    const summary = () => this.heatSummary(read, items);
    const pick = (it) => {
      if (this.drill || this.market === "us") { this.ctx.app.go(stockHref(it.key)); return; }
      this.drill = { code: it.key, name: it.name };
      this.memberData = null;
      fill(p.body, this.crumbs(), h("div", { class: "m2-heat m2-heat-wait" }, skeleton("chart")));
      this.loadMembers();
    };
    fill(p.aside, this.drill ? `成分股 ${d.total} 只 · 面积按总市值` : `${d.title} · ${this.size === "amount" ? "面积按成交额" : "面积按总市值"}`);
    const extra = [];
    if (!this.drill && d.kind === "gn" && this.view === "map" && d.items.length > CONCEPT_MAX) {
      extra.push(`概念板块有 ${d.items.length} 个、互相重叠，方块只画面积最大的 ${CONCEPT_MAX} 个；「列表」里是全部。`);
    }
    if (this.view === "list") {
      fill(p.body, this.drill ? this.crumbs() : null, read, this.heatTable(items, pick), notesOf(d.notes, extra));
    } else {
      const box = h("div", { class: "m2-heat", role: "group", "aria-label": "热力图：方块越大市值（或成交额）越大，颜色越深涨跌越多。用「列表」看全部数字" });
      fill(p.body, this.drill ? this.crumbs() : null, read, box,
        h("div", { class: "m2-heat-foot" }, heatLegend(cap)), notesOf(d.notes, extra));
      if (items.length) {
        const handle = heatmap(box, items, { cap, onPick: pick, onHover: (it) => (it ? this.heatRead(read, it) : summary()) });
        handle.kind = "heat";
        this.handles.push(handle);
      } else {
        fill(box, emptyState({ title: "没有能画的数据", text: "这一批里没有带市值（或成交额）和涨跌幅的项。" }));
      }
    }
    summary();
  }

  heatSummary(read, items) {
    const up = items.filter((x) => x.change_pct > 0).length;
    const down = items.filter((x) => x.change_pct < 0).length;
    const unit = this.drill || this.market === "us" ? "只" : "个";
    fill(read, h("span", {}, `${items.length} ${unit}`), h("span", { class: "up" }, `上涨 ${up}`), h("span", { class: "down" }, `下跌 ${down}`),
      this.drill && this.memberData && this.memberData.distribution
        ? h("span", {}, "中位数 ", h("b", { class: dirClass(this.memberData.distribution.median_change_pct) },
          fmtPct(this.memberData.distribution.median_change_pct))) : null);
  }

  heatRead(read, it) {
    const r = it.raw;
    const dir = dirClass(it.change_pct);
    const parts = [h("b", {}, it.name), h("b", { class: `num ${dir}` }, fmtPct(it.change_pct))];
    if (this.drill) {
      parts.push(h("span", {}, "现价 ", h("b", { class: "num" }, fmtPrice(r.price))), h("span", {}, "市值 ", h("b", { class: "num" }, fmtBig(r.market_cap))),
        h("span", {}, "成交额 ", h("b", { class: "num" }, fmtBig(r.amount))));
    } else if (this.market === "us") {
      parts.push(h("span", { class: "num muted" }, r.symbol), h("span", {}, "市值 ", h("b", { class: "num" }, fmtBig(r.market_cap))),
        h("span", {}, "成交额 ", h("b", { class: "num" }, fmtBig(r.amount))));
    } else {
      parts.push(h("span", {}, this.size === "amount" ? "成交额 " : "市值 ", h("b", { class: "num" }, fmtBig(it.size))));
      if (isNum(r.up_count) && isNum(r.member_count)) parts.push(h("span", {}, "上涨 ", h("b", { class: "num" }, `${r.up_count}/${r.member_count}`)));
      if (r.leader) parts.push(h("span", {}, "领涨 ", h("b", {}, r.leader.name), " ", h("b", { class: `num ${dirClass(r.leader.change_pct)}` }, fmtPct(r.leader.change_pct))));
    }
    fill(read, ...parts);
  }

  heatTable(items, pick) {
    const drill = Boolean(this.drill);
    const us = this.market === "us";
    const head = drill ? ["名称", "现价", "涨跌幅", "总市值", "成交额", "换手率"]
      : us ? ["名称", "涨跌幅", "总市值", "成交额"]
      : ["板块", "涨跌幅", this.size === "amount" ? "成交额" : "总市值", "上涨/成分", "领涨", "主力净流入"];
    const rows = items.map((it) => {
      const r = it.raw;
      if (drill) {
        return h("tr", {}, nameCell(r.symbol, r.name), h("td", { class: "num" }, fmtPrice(r.price)), pctCell(r.change_pct),
          h("td", { class: "num" }, fmtBig(r.market_cap)), h("td", { class: "num" }, fmtBig(r.amount)),
          h("td", { class: "num" }, isNum(r.turnover_pct) ? `${fmtNum(r.turnover_pct, 2)}%` : "--"));
      }
      if (us) {
        return h("tr", {}, nameCell(r.symbol, r.name), pctCell(r.change_pct), h("td", { class: "num" }, fmtBig(r.market_cap)),
          h("td", { class: "num" }, fmtBig(r.amount)));
      }
      return h("tr", {},
        h("td", { class: "text m2-name" }, h("button", { type: "button", class: "m2-rowlink", onClick: () => pick(it) },
          h("b", {}, r.name), h("span", {}, "成分股"))),
        pctCell(r.change_pct), h("td", { class: "num" }, fmtBig(it.size)),
        h("td", { class: "num" }, isNum(r.up_count) ? `${r.up_count}/${r.member_count}` : "--"),
        h("td", { class: "text" }, r.leader ? h("a", { href: stockHref(r.leader.symbol) }, r.leader.name, " ",
          h("span", { class: `num ${dirClass(r.leader.change_pct)}` }, fmtPct(r.leader.change_pct))) : "--"),
        h("td", { class: `num ${dirClass(r.main_net_inflow)}` }, isNum(r.main_net_inflow) ? (r.main_net_inflow > 0 ? "+" : "") + fmtBig(r.main_net_inflow) : "--"));
    });
    return h("div", { class: "table-wrap m2-heat-list" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ...head.map((x) => h("th", {}, x)))), h("tbody", {}, ...rows)));
  }

  // ---------------------------------------------------------------- 涨跌榜 ----
  async loadMovers(quiet = false) {
    const seq = this.seq;
    const p = this.moversP;
    const code = CODE[this.market];
    if (quiet) busy(p.body, true);
    else fill(p.body, ...MOVERS.map(([k]) => h("div", { class: "m2-mover", dataset: { kind: k } }, skeleton("rows"))));
    const got = await Promise.allSettled(MOVERS.map(([k]) => m2.movers(code, k, MOVERS_ROWS)));
    if (seq !== this.seq) return;
    busy(p.body, false);
    const notes = new Set();
    fill(p.body, ...got.map((r, i) => {
      const [kind, title] = MOVERS[i];
      const box = h("div", { class: "m2-mover", dataset: { kind } }, h("h3", { class: "m2-mover-title" }, title));
      if (r.status === "rejected") { box.append(errorBox(`${title}没有取到：${r.reason.message}`, () => this.loadMovers())); return box; }
      const d = r.value;
      for (const n of d.notes || []) notes.add(n);
      if (i === 0) fill(p.aside, `${d.universe} · ${shortTime(d.fetched_at).slice(6)}`);
      box.append(h("div", { class: "table-wrap" }, h("table", { class: "data" },
        h("thead", {}, h("tr", {}, h("th", {}, "名称"), h("th", {}, "现价"), h("th", {}, "涨跌幅"), h("th", {}, "成交额"))),
        h("tbody", {}, ...d.items.map((x) => h("tr", {}, nameCell(x.symbol, x.name),
          h("td", { class: "num" }, fmtPrice(x.price)), pctCell(x.change_pct), h("td", { class: "num" }, fmtBig(x.amount))))))));
      return box;
    }), notesOf([...notes]));
  }

  // ================================================================ 全球 ====
  renderGlobal() {
    this.globalBox = h("div", { class: "m2-global" }, h("div", { class: "m2-pad" }, skeleton("rows")));
    fill(this.body, this.globalBox);
    this.paintStatus();
    this.loadGlobal();
  }

  async loadGlobal(quiet = false) {
    const seq = this.seq;
    if (quiet) busy(this.globalBox, true);
    try {
      const g = await m2.board("global");
      if (seq !== this.seq) return;
      this.setStamp(g.fetched_at);
      const when = (it) => (it.symbol && it.symbol.endsWith(".US") ? fmtQuoteTime(it.time, "US") : shortTime(it.time));
      fill(this.globalBox,
        g.errors && g.errors.length ? h("div", { class: "notice-box m2-gap" },
          `有数据源没取到：${g.errors.map((x) => `${x.source}（${x.error}）`).join("；")}。其余的照常显示。`) : null,
        h("div", { class: "m2-groups" }, ...g.groups.map((grp) => {
          const p = panel(grp.name);
          fill(p.body, h("div", { class: "table-wrap" }, h("table", { class: "data" },
            h("thead", {}, h("tr", {}, ...["名称", "最新", "涨跌", "涨跌幅", "时间"].map((x) => h("th", {}, x)))),
            h("tbody", {}, ...grp.items.map((it) => it.error
              ? h("tr", {}, h("td", { class: "text" }, it.name), h("td", { class: "text muted", colspan: "4" }, it.error))
              : h("tr", {},
                it.symbol ? nameCell(it.symbol, it.name) : h("td", { class: "text m2-name" }, h("b", {}, it.name)),
                h("td", { class: "num" }, fmtPrice(it.price, it.price < 10 ? 4 : 2)),
                h("td", { class: `num ${dirClass(it.change)}` }, isNum(it.change) ? fmtSigned(it.change, it.price < 10 ? 4 : 2) : "--"),
                pctCell(it.change_pct),
                h("td", { class: "num muted" }, it.source === "binance" ? "24 小时" : when(it))))))));
          return p.el;
        })),
        notesOf(g.notes));
    } catch (e) {
      if (seq !== this.seq) return;
      fill(this.globalBox, errorBox(`全球行情没有取到：${e.message}`, () => this.loadGlobal()));
    } finally {
      if (seq === this.seq) busy(this.globalBox, false);
    }
  }

  // ============================================================ 加密货币 ====
  renderCrypto() {
    this.cTiles = h("div", { class: "m2-tiles", role: "group", "aria-label": "主要币种（点一个看它的 K 线）" }, skeleton("strip"));
    const seg = segmented(CRYPTO_INTERVALS, this.interval, (v) => { this.interval = v; writePref(PREF.interval, v); this.loadKline(); }, "K 线周期");
    this.kP = panel("K 线", { cls: "m2-kline-panel", tools: [seg.el] });
    this.cTable = panel("成交额前 50", { cls: "m2-crypto-table" });
    fill(this.body, this.cTiles, this.kP.el, this.cTable.el, this.cNotes = h("div"));
    this.paintStatus();
    this.loadCrypto();
  }

  pickedPair() {
    const c = this.crypto;
    const want = this.picked.crypto;
    if (!c) return want || "BTCUSDT";
    return (c.items.find((x) => x.symbol === want) || c.majors.find((x) => x.symbol === want) || c.majors[0] || c.items[0] || {}).symbol || "BTCUSDT";
  }

  async loadCrypto(quiet = false, auto = false) {
    const seq = this.seq;
    if (quiet && !auto) busy(this.cTable.body, true);
    try {
      const c = await m2.crypto(50);
      if (seq !== this.seq) return;
      const first = !this.crypto;
      this.crypto = c;
      this.setStamp(c.fetched_at);
      this.paintCrypto();
      fill(this.cNotes, notesOf([c.source ? `数据来自${c.source}。` : null], c.notes));
      if (first || !this.kHandle) this.loadKline();
    } catch (e) {
      if (seq !== this.seq) return;
      if (!auto) fill(this.cTable.body, errorBox(`加密货币行情没有取到：${e.message}`, () => this.loadCrypto()));
    } finally {
      if (seq === this.seq) busy(this.cTable.body, false);
      if (seq === this.seq && !auto) this.schedule();
    }
  }

  paintCrypto() {
    const c = this.crypto;
    const cur = this.pickedPair();
    const pick = (sym) => {
      if (sym === this.pickedPair()) return;
      this.picked.crypto = sym;
      this.paintCrypto();
      this.loadKline();
    };
    fill(this.cTiles, ...c.majors.map((x) => {
      const dir = dirClass(x.change_pct);
      return h("button", { class: "index-tile", type: "button", "aria-pressed": String(x.symbol === cur), title: `看 ${x.base} 的 K 线`,
        onClick: () => pick(x.symbol) },
        h("div", { class: "n" }, x.base),
        h("div", { class: `p ${dir}${this.tick(`c:${x.symbol}`, x.price)}` }, fmtPrice(x.price, cdigits(x.price))),
        h("div", { class: `c ${dir}` }, fmtPct(x.change_pct)));
    }));
    fill(this.cTable.aside, `共 ${c.total} 个交易对 · 按 24 小时成交额`);
    fill(this.cTable.body, h("div", { class: "table-wrap" }, h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ...["交易对", "最新价", "24 时涨跌", "24 时最高", "24 时最低", "24 时成交额"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...c.items.map((x) => {
        const d = cdigits(x.price);
        return h("tr", { "aria-selected": x.symbol === cur ? "true" : null },
          h("td", { class: "text m2-name" }, h("button", { type: "button", class: "m2-rowlink", onClick: () => pick(x.symbol) },
            h("b", {}, x.base), h("span", {}, "/USDT"))),
          h("td", { class: "num" }, fmtPrice(x.price, d)), pctCell(x.change_pct),
          h("td", { class: "num" }, fmtPrice(x.high, d)), h("td", { class: "num" }, fmtPrice(x.low, d)),
          h("td", { class: "num" }, fmtBig(x.quote_volume)));
      })))));
  }

  async loadKline() {
    const seq = this.seq;
    const sym = this.pickedPair();
    const p = this.kP;
    const iv = this.interval;
    const ticket = (this.kTicket = (this.kTicket || 0) + 1);
    fill(p.title, `${sym.replace(/USDT$/, "")} / USDT`);
    if (!this.kHandle) fill(p.body, h("div", { class: "m2-kline" }, skeleton("chart")));
    else busy(p.body, true);
    try {
      const d = await m2.cryptoKlines(sym, iv, 300);
      if (seq !== this.seq || ticket !== this.kTicket) return;
      const bars = d.bars.map((b) => [Math.floor(b[0] / 1000) + CN_OFFSET, b[1], b[2], b[3], b[4], b[5]]);
      if (this.kHandle) { this.kHandle.destroy(); this.handles = this.handles.filter((x) => x !== this.kHandle); this.kHandle = null; }
      const readout = h("div", { class: "readout", "aria-live": "off" });
      const box = h("div", { class: "m2-kline", role: "img", "aria-label": `${sym} K 线图` });
      fill(p.aside, d.last_closed ? "" : "最后一根还没走完");
      fill(p.body, readout, box, h("p", { class: "chart-note" }, "北京时间；阳线空心、阴线实心；成交量是币的个数。"));
      if (!bars.length) { fill(box, emptyState({ title: "没有 K 线", text: "币安这会儿没给这个交易对的 K 线。" })); return; }
      const intraday = !["1d", "1w"].includes(iv);
      const fmtT = (t) => {
        const dt = new Date(t * 1000);
        const pad = (n) => String(n).padStart(2, "0");
        const day = `${dt.getUTCFullYear()}-${pad(dt.getUTCMonth() + 1)}-${pad(dt.getUTCDate())}`;
        return intraday ? `${day} ${pad(dt.getUTCHours())}:${pad(dt.getUTCMinutes())}` : day;
      };
      // 小数位按价格的大小定（charts.js 默认只分 2 位、3 位，0.00001 这种价格会显示成 0.000）
      const cd = cdigits(bars[bars.length - 1][4]);
      const handle = klineChart(box, { bars, visible: 120,
        onReadout: (info) => renderReadout(readout, null, { ...info, digits: cd, date: fmtT(info.date) }) });
      if (cd !== handle.digits) handle.candles.applyOptions({ priceFormat: { type: "price", precision: cd, minMove: 1 / 10 ** cd } });
      if (intraday) handle.chart.applyOptions({ timeScale: { timeVisible: true, secondsVisible: false } });
      this.kHandle = handle;
      this.handles.push(handle);
    } catch (e) {
      if (seq !== this.seq || ticket !== this.kTicket) return;
      if (this.kHandle) { this.kHandle.destroy(); this.handles = this.handles.filter((x) => x !== this.kHandle); this.kHandle = null; }
      fill(p.body, errorBox(`K 线没有取到：${e.message}`, () => this.loadKline()));
    } finally {
      if (seq === this.seq && ticket === this.kTicket) busy(p.body, false);
    }
  }
}
