// 看板 · 数据源（#/board/sources）：软件从哪些地方取数、现在通不通，可以自己登记的数据源（providers.js），订单流在录哪几个。
// 照 Talyx 的数据源页：先说现在的状况（有没有出问题的），再给能做的事（测一下、开始 / 停止录制）。
//
// 公开接口（腾讯、东方财富、新浪……）的状况来自后端每次请求的记录（data/health.py），不是定时去探：
// 「测一下」才真的发一个最小的请求，同一个来源 60 秒内只能测一次（后端也拦着），「全部测一遍」一个接一个地测，
// 免得一下子打到同一家的限流。订单流录制的字段和限制见 docs/tx-market-notes.md 第 5 节；录制在后台线程里跑，
// 这一栏开着时每 10 秒看一眼进度（只问本机的服务，不碰数据源）。

import { symbolSearch } from "../cards.js";
import { emptyState, errorBox, fill, fmtAgo, fmtBig, fmtNum, footnotes, h, icon, openSheet, skeleton, toast } from "../ui.js";
import { around, m2, stockHref } from "./api.js";
import { ProvidersBox } from "./providers.js";

const POLL = 10000;
const STATE_TAG = { ok: "tag tag-ok", failing: "tag tag-watch", limited: "tag tag-watch", unused: "tag" };
const REC_TAG = { running: "tag tag-ok", starting: "tag", waiting: "tag", failing: "tag tag-watch", stopped: "tag" };

/** 字节数 → "12.3 MB"。 */
function fmtBytes(n) {
  if (!(n >= 0)) return "--";
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)} GB`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} MB`;
  if (n >= 1e3) return `${Math.round(n / 1e3)} KB`;
  return `${n} B`;
}

/** 秒数 → "3 小时 12 分"。 */
function fmtSpan(sec) {
  if (!(sec > 0)) return "0 分";
  const d = Math.floor(sec / 86400);
  const hh = Math.floor((sec % 86400) / 3600);
  const mm = Math.floor((sec % 3600) / 60);
  if (d) return `${d} 天 ${hh} 小时`;
  if (hh) return `${hh} 小时 ${mm} 分`;
  return `${Math.max(1, mm)} 分`;
}

export class SourcesPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.data = null;
    this.rec = null;
    this.visible = false;
    this.timer = 0;
    this.testing = false;
    this.tested = new Map();       // id -> 最近一次「测一下」的结果 { ok, error, ms, at }
    this.recBox = h("section", { class: "m2-sec" });
    this.providers = new ProvidersBox(ctx);                             // 可以登记、填密钥的数据源
    this.extraBox = this.providers.el;
    this.healthBox = h("section", { class: "m2-sec" });
    this.el = h("div", { class: "m2-part m2-sources" }, this.healthBox, this.extraBox, this.recBox);
    document.addEventListener("visibilitychange", () => { if (!document.hidden && this.visible) this.schedule(0); });
  }

  show(sub) {
    this.visible = true;
    if (!this.data) this.loadHealth();
    else this.paintStatus();
    this.providers.show(sub);
    this.loadRecordings();
  }

  hide() {
    this.visible = false;
    clearTimeout(this.timer);
  }

  context() {
    if (!this.data) return null;
    const bad = this.data.sources.filter((s) => s.state === "failing" || s.state === "limited");
    return { label: "数据源", text: (bad.length ? `数据源里有 ${bad.length} 个出问题：${bad.map((s) => `${s.name}（${s.state_label}：${s.last_error || s.last_limited_note || ""}）`).join("；")}。`
      : "数据源都正常。") + this.providers.summary() };
  }

  paintStatus() {
    const d = this.data;
    if (!d) { this.ctx.setStatus("软件从哪些地方取数、现在通不通"); return; }
    const used = d.sources.filter((s) => s.state !== "unused").length;
    this.ctx.setStatus(d.problems ? `${d.problems} 个来源出问题` : "用到的来源都正常", ` · 共 ${d.sources.length} 个公开接口，这次用过 ${used} 个`);
  }

  schedule(delay = POLL) {
    clearTimeout(this.timer);
    if (!this.visible) return;
    this.timer = setTimeout(async () => {
      if (!document.hidden && this.visible && this.el.isConnected) await this.loadRecordings(true);
      this.schedule();
    }, delay);
  }

  // ================================================================ 公开接口 ====
  async loadHealth() {
    if (!this.data) fill(this.healthBox, skeleton("rows"));
    try {
      this.data = await m2.sources();
      this.paintHealth();
      this.paintStatus();
      this.ctx.changed();
    } catch (e) {
      fill(this.healthBox, errorBox(`数据源的状况没取到：${e.message}`, () => this.loadHealth()));
    }
  }

  paintHealth() {
    const d = this.data;
    const all = h("button", { class: "btn btn-small", type: "button", "aria-disabled": this.testing ? "true" : null,
      onClick: () => this.testAll(all) }, this.testing ? "正在测…" : "全部测一遍");
    const fn = footnotes(d.notes);
    fill(this.healthBox,
      h("div", { class: "m2-sec-head" }, h("h2", {}, "公开接口"), h("span", { class: "m2-aside" },
        d.problems ? `${d.problems} 个出问题，排在最前面` : "不要密钥；状况是这次启动以来每次请求的结果", fn.ref(1)), h("span", { class: "grow" }), all),
      h("div", { class: "panel m2-src-list", role: "list" }, ...d.sources.map((s) => this.sourceRow(s))),
      fn.list);
  }

  sourceRow(s) {
    const t = this.tested.get(s.id);
    const last = s.state === "limited" ? (s.last_limited_note || "数据源限流")
      : s.state === "failing" ? (s.last_error || "最近一次请求失败")
      : s.last_ok_at ? `${fmtAgo(s.last_ok_at)}取过${s.last_ms ? `，${fmtNum(s.last_ms, 0)} 毫秒` : ""}` : "还没用过";
    const test = s.testable ? h("button", { class: "btn btn-small btn-quiet", type: "button", "aria-label": around("测一下", s.name),
      onClick: (e) => this.testOne(s, e.currentTarget) }, "测一下") : null;
    const result = t ? h("span", { class: `m2-src-test ${t.ok ? "ok" : "bad"}`, role: "status" },
      icon(t.ok ? "check" : "alert"), t.ok ? `通的，${fmtNum(t.ms, 0)} 毫秒` : t.error) : null;
    return h("details", { class: "m2-src", role: "listitem", open: s.state === "failing" || s.state === "limited" ? true : null },
      h("summary", {},
        h("span", { class: "m2-src-name" }, h("b", {}, s.name), h("span", {}, s.provider)),
        h("span", { class: STATE_TAG[s.state] || "tag" }, s.state_label),
        h("span", { class: "m2-src-last" }, last),
        test),
      result,
      h("dl", { class: "m2-src-facts" },
        s.used_for && s.used_for.length ? h("div", {}, h("dt", {}, "用在"), h("dd", {}, s.used_for.join("、"))) : null,
        s.limits ? h("div", {}, h("dt", {}, "限制"), h("dd", {}, s.limits)) : null,
        h("div", {}, h("dt", {}, "这次的次数"), h("dd", {}, `成功 ${s.ok_count} · 失败 ${s.fail_count}`,
          // 不带 last_status：那是最后一次请求（多半是成功的那次）的状态码，跟在失败后面会让人以为失败时回了 200
          s.last_fail_at ? `（最近一次失败 ${fmtAgo(s.last_fail_at)}）` : "")),
        s.last_error && s.state !== "failing" ? h("div", {}, h("dt", {}, "上一次的错"), h("dd", {}, s.last_error)) : null,
        h("div", {}, h("dt", {}, "地址"), h("dd", { class: "m2-mono" }, s.endpoints.join("  "))),
        !s.testable && s.not_tested_reason ? h("div", {}, h("dt", {}, "测试"), h("dd", {}, `不在这里测：${s.not_tested_reason}`)) : null));
  }

  async testOne(s, btn, quiet = false) {
    if (btn && btn.getAttribute("aria-disabled") === "true") return null;
    if (btn) { btn.setAttribute("aria-disabled", "true"); fill(btn, h("span", { class: "spinner" }), "测"); }
    let res;
    try {
      res = await m2.testSource(s.id);
      this.tested.set(s.id, { ok: res.ok, error: res.error, ms: res.ms });
      if (res.source) Object.assign(s, res.source, { testable: s.testable, not_tested_reason: s.not_tested_reason });
    } catch (e) {
      if (!quiet) toast(e.message);
      // 400 是"刚测过、在冷却"或"这个不在这里测"：不是数据源不通，不记成不通
      if (e.status === 400) res = { skipped: true };
      else { this.tested.set(s.id, { ok: false, error: e.message, ms: 0 }); res = null; }
    }
    await this.loadHealth();
    return res;
  }

  /** 一个接一个地测（不并发），测完一个才发下一个；测过的都有 60 秒的冷却。 */
  async testAll(btn) {
    if (this.testing) return;
    this.testing = true;
    const list = this.data.sources.filter((s) => s.testable);
    let ok = 0;
    let bad = 0;
    let skipped = 0;
    for (let i = 0; i < list.length; i += 1) {
      if (!this.el.isConnected) break;
      fill(btn, h("span", { class: "spinner" }), `正在测 ${i + 1} / ${list.length}`);
      const r = await this.testOne(list[i], null, true);
      if (r && r.skipped) skipped += 1; else if (r && r.ok) ok += 1; else bad += 1;
      btn = this.healthBox.querySelector(".m2-sec-head .btn") || btn;
    }
    this.testing = false;
    this.paintHealth();
    const rest = skipped ? `，${skipped} 个刚测过、这次跳过（一分钟内不重复测）` : "";
    toast(bad ? `测完了：${ok} 个通，${bad} 个不通${rest}` : `测完了：${ok} 个都通${rest}`);
  }

  // ================================================================ 订单流录制 ====
  async loadRecordings(quiet = false) {
    if (!quiet && !this.rec) fill(this.recBox, skeleton("rows"));
    try {
      this.rec = await m2.recordings();
      this.paintRecordings();
    } catch (e) {
      if (!quiet || !this.rec) fill(this.recBox, errorBox(`录制的状况没取到：${e.message}`, () => this.loadRecordings()));
    } finally {
      if (!quiet) this.schedule();
    }
  }

  paintRecordings() {
    const r = this.rec;
    const L = r.limits;
    const cn = r.items.filter((x) => x.market === "CN" && x.running).length;
    const cr = r.items.filter((x) => x.market !== "CN" && x.running).length;
    let book = true;
    const bookChip = h("button", { class: "chip", type: "button", "aria-pressed": "true", title: `加密货币每 ${L.book_every} 秒存一次前 ${L.book_levels} 档盘口；A 股不录盘口`,
      onClick: (e) => { book = !book; e.currentTarget.setAttribute("aria-pressed", String(book)); } }, "加密货币连盘口一起录");
    const search = symbolSearch({ placeholder: "A 股代码或名称，或者币安的交易对（BTCUSDT）", onPick: async (pick, input) => {
      try {
        this.rec = await m2.startRecording(pick.symbol, book, pick.typed ? "" : (pick.name || ""));
        input.value = "";
        toast(around("开始录", pick.typed ? pick.symbol : pick.name || pick.symbol));
        this.paintRecordings();
      } catch (err) { toast(err.message); }
    } });
    const fn = footnotes(r.notes);
    fill(this.recBox,
      h("div", { class: "m2-sec-head" }, h("h2", {}, "订单流录制"),
        h("span", { class: "m2-aside" }, `A 股 ${cn} / ${L.cn} 只，加密货币 ${cr} / ${L.crypto} 个 · 文件 ${fmtBytes(r.file_bytes)}`, fn.ref(1))),
      h("div", { class: "m2-rec-add" }, search.el, bookChip),
      r.items.length ? h("div", { class: "panel m2-rec-list", role: "list" }, ...r.items.map((x) => this.recRow(x)))
        : emptyState({ title: "还没有在录的",
          text: `订单流（足迹图、累计成交量差）要从开始录的那一刻起才有：A 股录腾讯的分笔（${L.cn_poll} 秒一轮，开盘后能补回当天更早的），加密货币录币安的逐笔成交（${L.crypto_poll} 秒一轮）。在上面的框里选一只开始。` }),
      fn.list);
  }

  recRow(x) {
    const crypto = x.market !== "CN";
    const span = crypto ? (x.first_minute ? `${fmtSpan(x.covered_seconds)}` : "还没有数据")
      : x.days ? `${x.days} 天（${x.first_day} ~ ${x.last_day}）` : "还没有数据";
    const amount = crypto ? `${fmtBig(x.trades)} 笔成交${x.book ? ` · ${fmtNum(x.books, 0)} 张盘口` : ""}` : `${fmtBig(x.rows)} 笔分笔`;
    const stop = h("button", { class: "btn btn-small", type: "button", onClick: async () => {
      try { this.rec = await m2.stopRecording(x.symbol); this.paintRecordings(); toast(`${around("已停止录", x.name || x.symbol)}，录到的留着`); }
      catch (e) { toast(e.message); }
    } }, "停止");
    const start = h("button", { class: "btn btn-small", type: "button", onClick: async () => {
      try { this.rec = await m2.startRecording(x.symbol, x.book, x.name || ""); this.paintRecordings(); }
      catch (e) { toast(e.message); }
    } }, "接着录");
    const del = h("button", { class: "btn btn-small btn-quiet", type: "button", "aria-label": around("删除", x.name || x.symbol, "录到的数据"),
      onClick: () => this.confirmDelete(x) }, icon("trash"), "删除");
    const err = x.errors && x.errors.length ? x.errors.map((e) => `${e.job}：${e.message}`).join("；")
      : !x.running && x.last_error ? `上次的错：${x.last_error}` : null;
    return h("div", { class: "m2-rec", role: "listitem" },
      h("div", { class: "m2-rec-main" },
        h("span", { class: "m2-src-name" },
          crypto ? h("b", {}, x.symbol) : h("a", { href: stockHref(x.symbol) }, h("b", {}, x.name || x.symbol)),
          h("span", {}, crypto ? "币安" : x.symbol)),
        h("span", { class: REC_TAG[x.state] || "tag" }, x.state_label),
        h("span", { class: "m2-rec-what" }, x.what),
        h("span", { class: "grow" }),
        x.running ? stop : start, del),
      h("div", { class: "m2-rec-facts" },
        h("span", {}, "录到 ", h("b", {}, span)), h("span", {}, h("b", {}, amount)), h("span", {}, "约 ", h("b", {}, fmtBytes(x.bytes))),
        x.last_ok_at ? h("span", {}, `${fmtAgo(x.last_ok_at)}取过`) : null),
      err ? h("p", { class: "m2-rec-err" }, icon("alert"), err) : null);
  }

  /** 删掉录到的数据回不了头：浮层里说清删掉什么、多大，再点按钮才删。 */
  confirmDelete(x) {
    let close = null;
    const go = async (e) => {
      e.currentTarget.setAttribute("aria-disabled", "true");
      try {
        await m2.deleteRecording(x.symbol);
        close();
        toast(around("已删除", x.name || x.symbol, "录到的数据"));
        this.loadRecordings(true);
      } catch (err) { toast(err.message); e.currentTarget.removeAttribute("aria-disabled"); }
    };
    close = openSheet(around("删除", x.name || x.symbol, "录到的数据"), h("div", { class: "m2-form" },
      h("p", {}, `会停止录制，并删掉录到的全部数据（约 ${fmtBytes(x.bytes)}）。这些数据是当时录下来的，数据源不给历史，删了就找不回来了。`),
      h("div", { class: "m2-row-btns" },
        h("button", { class: "btn btn-primary", type: "button", onClick: go }, "删除"),
        h("button", { class: "btn btn-quiet", type: "button", onClick: () => close() }, "不删了"))));
  }
}
