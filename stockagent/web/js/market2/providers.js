// 看板 · 数据源 · 可以登记的数据源（照 Talyx 的「数据源和密钥」：每个源有启用开关、密钥和设置、测试、提供的数据、行情模块里的用途）。
// 后端在 stockagent/server/market/providers.py 和 stockagent/data/providers/。
//
// 先说现在的状况（开着没有、缺什么、上次测试的结果），点开再给设置和操作。默认都关着：打开以后才会去取（测试除外，测试是自己点的）。
// 密钥框保存以后是空的（后端不回密钥，只说填没填）；空着保存 = 不改，要删用「清除」。
// 「试一下」只在打开了、设置齐了的时候能点，取到的东西直接列在浮层里（K 线最后 12 根、报价）。

import { errorBox, fill, fmtAgo, fmtBig, fmtNum, footnotes, h, icon, openSheet, reveal, segmented, skeleton, toast } from "../ui.js";
import { around, m2 } from "./api.js";

const MARKET = { US: "美股", HK: "港股", CN: "A 股", INDEX: "指数", FX: "汇率", FUTURES: "期货", RATES: "利率",
  METAL: "贵金属", CRYPTO: "加密货币", OPTIONS: "期权", CFD: "差价合约" };
const GROUP_NOTE = {
  public: "不要密钥，打开就能用",
  key: "要在那一家注册、拿自己的密钥；只发往那一家的主机",
  local: "连这台电脑上开着的程序，只读行情，不下单",
};
const TRY_CODE = { yahoo: "AAPL", precious: "XAUUSD", coingecko: "bitcoin", tushare: "600519.SH", mt5: "XAUUSD",
  ib: "AAPL", futu: "00700.HK" };
const INTERVAL_NAME = { "1m": "1 分", "5m": "5 分", "15m": "15 分", "1h": "1 小时", "1d": "日" };

/** 名字以西文、数字结尾时，后面接中文空一格（「CoinGecko 打开了」「贵金属现货打开了」）。 */
const sp = (name) => (/[A-Za-z0-9]$/.test(name) ? `${name} ` : name);

/** 涨跌幅 → "+1.23%"；四舍五入后是 0 的不带负号。 */
function fmtChg(v) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "--";
  if (Math.abs(v) < 0.005) return "0.00%";
  return `${v > 0 ? "+" : ""}${fmtNum(v, 2)}%`;
}

/** 价格的小数位：小的多给几位。 */
function fmtPrice(v) {
  if (typeof v !== "number" || !Number.isFinite(v)) return "--";
  const a = Math.abs(v);
  return fmtNum(v, a >= 1000 ? 2 : a >= 1 ? 3 : 6);
}

/** unix 秒 → 本机时间 "2026-12-08 21:30"（日线只要日期）。 */
function fmtTs(ts, daily) {
  const d = new Date(ts * 1000);
  const p = (n) => String(n).padStart(2, "0");
  const day = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  return daily ? day : `${day} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function stateOf(p) {
  if (p.unavailable) return ["这台电脑上用不了", "tag tag-watch"];
  if (!p.enabled) return ["关着", "tag"];
  if (p.missing.length) return ["缺密钥", "tag tag-watch"];
  const st = p.status || {};
  if (st.last_fail_at && (!st.last_ok_at || st.last_fail_at > st.last_ok_at)) return ["开着 · 上次失败", "tag tag-watch"];
  if (p.last_test && !p.last_test.ok) return ["开着 · 测试没通过", "tag tag-watch"];
  return ["开着", "tag tag-ok"];
}

/** 行上那一句：[哪一种, 文字]。是测试结果的，点开后正文里不再重复写一遍。 */
function lastLine(p) {
  if (p.unavailable) return ["unavailable", p.unavailable];
  const st = p.status || {};
  if (st.last_fail_at && (!st.last_ok_at || st.last_fail_at > st.last_ok_at)) return ["fail", `${fmtAgo(st.last_fail_at)}失败：${st.last_error || ""}`];
  if (p.last_test) return ["test", `${fmtAgo(p.last_test.at)}测过：${p.last_test.message}`];
  if (st.last_ok_at) return ["ok", `${fmtAgo(st.last_ok_at)}取过${st.last_ms ? `，${fmtNum(st.last_ms, 0)} 毫秒` : ""}`];
  return ["about", p.provides[0] || ""];
}

export class ProvidersBox {
  constructor(ctx) {
    this.ctx = ctx;
    this.data = null;
    this.opened = new Set();               // 点开着的那几行：重画时保持
    this.busy = new Set();                 // 正在测试、保存的
    this.el = h("section", { class: "m2-sec m2-prov" });
  }

  /** focus：从看板别处点过来要看的那一家（#/board/sources/<id>）——点开那张卡，滚过去闪一下。 */
  show(focus) {
    this.focus = focus && /^[a-z0-9_-]{1,40}$/.test(focus) ? focus : null;
    if (this.focus) this.opened.add(this.focus);
    if (!this.data) this.load();
    else this.revealFocus();
  }

  revealFocus() {
    const id = this.focus;
    this.focus = null;
    const el = id && this.el.querySelector(`[data-prov="${CSS.escape(id)}"]`);
    if (!el) return;
    el.open = true;
    requestAnimationFrame(() => reveal(el));
  }

  /** 给助手的上下文：打开了哪几家。 */
  summary() {
    if (!this.data) return "";
    const on = this.data.providers.filter((p) => p.enabled);
    return on.length ? `登记的数据源打开了 ${on.length} 个：${on.map((p) => `${p.name}（${stateOf(p)[0]}）`).join("、")}。`
      : "登记的数据源（Yahoo Finance、贵金属现货、CoinGecko 等）都没打开。";
  }

  async load() {
    if (!this.data) fill(this.el, skeleton("rows"));
    try {
      this.data = await m2.providers();
      this.paint();
      this.revealFocus();
      this.ctx.changed();
    } catch (e) {
      fill(this.el, errorBox(`登记的数据源没取到：${e.message}`, () => this.load()));
    }
  }

  paint() {
    const d = this.data;
    const fn = footnotes([d.note,
      "要密钥的几家（Tushare Pro、Alpaca、Sharadar、Databento）和本机程序（MT5、IB Gateway、富途 OpenD）只用本机的模拟服务、替身验证过，没有用真实的密钥和程序试过；每一家点开后「验证过」一行照实写着。",
      "这里取到的数现在只用在看板的几处（每一家写着「用在」），个股页、回测、选股照旧用腾讯等公开接口。"]);
    const on = d.providers.filter((p) => p.enabled).length;
    const groups = Object.keys(d.kinds).map((kind) => [kind, d.providers.filter((p) => p.kind === kind)])
      .filter(([, list]) => list.length);
    fill(this.el,
      h("div", { class: "m2-sec-head" }, h("h2", {}, "可以登记的数据源"),
        h("span", { class: "m2-aside" }, on ? `打开了 ${on} 个，共 ${d.providers.length} 个` : `共 ${d.providers.length} 个，默认都关着`, fn.ref(1))),
      ...groups.map(([kind, list]) => h("div", { class: "m2-prov-group" },
        h("h3", {}, d.kinds[kind], h("span", {}, GROUP_NOTE[kind] || "")),
        h("div", { class: "panel m2-src-list", role: "list" }, ...list.map((p) => this.row(p))))),
      fn.list);
  }

  replace(p) {
    const i = this.data.providers.findIndex((x) => x.id === p.id);
    if (i >= 0) this.data.providers[i] = p;
    const old = this.el.querySelector(`[data-prov="${CSS.escape(p.id)}"]`);
    if (old) old.replaceWith(this.row(p));
    const on = this.data.providers.filter((x) => x.enabled).length;
    const aside = this.el.querySelector(".m2-sec-head .m2-aside");
    if (aside && aside.firstChild && aside.firstChild.nodeType === Node.TEXT_NODE) {
      aside.firstChild.textContent = on ? `打开了 ${on} 个，共 ${this.data.providers.length} 个` : `共 ${this.data.providers.length} 个，默认都关着`;
    }
    this.ctx.changed();
  }

  row(p) {
    const [label, cls] = stateOf(p);
    const el = h("details", { class: "m2-src m2-prov-row", role: "listitem", "data-prov": p.id, open: this.opened.has(p.id) ? true : null },
      h("summary", {},
        h("span", { class: "m2-src-name" }, h("b", {}, p.name), h("span", {}, p.vendor)),
        h("span", { class: cls }, label),
        h("span", { class: "m2-src-last" }, lastLine(p)[1])),
      this.body(p));
    el.addEventListener("toggle", () => { if (el.open) this.opened.add(p.id); else this.opened.delete(p.id); });
    return el;
  }

  body(p) {
    const busy = this.busy.has(p.id);
    const toggle = h("button", { class: `btn btn-small${p.enabled ? "" : " btn-primary"}`, type: "button",
      "aria-disabled": busy || (!p.enabled && p.unavailable) ? "true" : null,
      title: !p.enabled && p.unavailable ? `用不了：${p.unavailable}` : null,
      onClick: () => this.setEnabled(p, !p.enabled) }, p.enabled ? "关掉" : "打开");
    const lacking = p.missing.length ? `先填「${p.missing.join("」「")}」并保存，再测试` : null;
    const test = h("button", { class: "btn btn-small", type: "button",
      "aria-disabled": busy || p.unavailable || lacking ? "true" : null,
      title: p.unavailable ? `用不了：${p.unavailable}` : lacking || "发一个最小的请求，看通不通（不用先打开）",
      onClick: () => this.test(p) }, busy ? h("span", { class: "spinner" }) : null, busy ? "正在测" : "测试");
    const why = !p.enabled ? "先打开它才会去取" : p.missing.length ? `还缺「${p.missing.join("」「")}」` : p.unavailable;
    const tryBtn = h("button", { class: "btn btn-small btn-quiet", type: "button", "aria-disabled": p.ready ? null : "true",
      title: p.ready ? null : why, onClick: () => { if (p.ready) this.tryIt(p); else toast(why); } }, "试一下");
    const lt = p.last_test;
    const result = lt && lastLine(p)[0] !== "test" ? h("p", { class: `m2-src-test ${lt.ok ? "ok" : "bad"}`, role: "status" },
      icon(lt.ok ? "check" : "alert"), `${fmtAgo(lt.at)}测试：${lt.message}`) : null;
    const st = p.status || {};
    const facts = [
      ["提供", p.provides.join("；")],
      ["市场", p.markets.map((m) => MARKET[m] || m).join("、")],
      ["K 线", p.intervals.length ? p.intervals.map((i) => INTERVAL_NAME[i] || i).join("、") : "不提供"],
      ["报价", p.quotes ? "有" : "不提供"],
      ["用在", p.uses.join("；")],
      ["限制", p.limits],
      ["验证过", p.verified],
      ["代码写法", p.code_help],
      ["只发往", p.hosts.join("  "), "m2-mono"],
      ["这次的次数", st.ok_count || st.fail_count ? `成功 ${st.ok_count} · 失败 ${st.fail_count}${st.last_error ? `（上一次的错：${st.last_error}）` : ""}` : "这次启动以来还没取过"],
    ];
    return h("div", { class: "m2-prov-body" },
      p.unavailable && p.install ? h("p", { class: "m2-prov-install" }, icon("alert"), `${p.unavailable}。${p.install}`) : null,
      h("div", { class: "m2-row-btns" }, toggle, test, tryBtn),
      result,
      p.fields.length ? this.form(p) : null,
      h("dl", { class: "m2-src-facts" },
        ...facts.filter(([, v]) => v).map(([k, v, c]) => h("div", {}, h("dt", {}, k), h("dd", { class: c || null }, v))),
        p.docs ? h("div", {}, h("dt", {}, "文档"), h("dd", {}, /^https:\/\//.test(p.docs)
          ? h("a", { href: p.docs, target: "_blank", rel: "noopener noreferrer" }, p.docs) : p.docs)) : null));
  }

  /** 设置和密钥。密钥框是 password，保存后清空；填过的写着"已填，留空不改"，旁边有「清除」。 */
  form(p) {
    const inputs = new Map();
    const err = h("p", { class: "m2-form-err", role: "alert" });
    const fields = p.fields.map((f) => {
      const id = `prov-${p.id}-${f.id}`;
      let input;
      if (f.kind === "select") {
        input = h("select", { class: "select", id }, ...f.options.map((o) => h("option", { value: o.value,
          selected: String(p.settings[f.id] ?? f.default) === o.value ? true : null }, o.label)));
      } else if (f.kind === "bool") {
        input = h("input", { type: "checkbox", id, checked: (p.settings[f.id] ?? f.default) ? true : null });
        inputs.set(f, input);
        return h("label", { class: "check m2-prov-field" }, input, f.label, f.help ? h("span", { class: "m2-prov-help" }, f.help) : null);
      } else if (f.kind === "secret") {
        const set = p.secrets_set[f.id];
        input = h("input", { class: "input", id, type: "password", autocomplete: "off", spellcheck: "false",
          placeholder: set ? "已填，留空不改" : f.required ? "必填" : "可以不填", maxlength: String(f.max_length) });
      } else {
        const v = p.settings[f.id] ?? f.default ?? "";
        input = h("input", { class: "input", id, type: f.kind === "number" ? "number" : "text", value: String(v),
          min: f.min ?? null, max: f.max ?? null, step: f.kind === "number" ? "any" : null, autocomplete: "off",
          spellcheck: "false", maxlength: f.kind === "text" ? String(f.max_length) : null });
      }
      inputs.set(f, input);
      const clear = f.kind === "secret" && p.secrets_set[f.id] ? h("button", { class: "btn btn-small btn-quiet", type: "button",
        onClick: () => this.save(p, { clear: [f.id] }, err, `已清除「${f.label}」`) }, "清除") : null;
      return h("div", { class: "m2-prov-field" },
        h("label", { for: id }, f.label, f.required ? h("span", { class: "m2-prov-req" }, "必填") : null),
        clear ? h("div", { class: "m2-prov-secret" }, input, clear) : input,
        f.help ? h("span", { class: "m2-prov-help" }, f.help) : null);
    });
    const save = h("button", { class: "btn btn-small btn-primary", type: "submit" }, "保存设置");
    const form = h("form", { class: "m2-prov-form", autocomplete: "off", onSubmit: (e) => {
      e.preventDefault();
      const settings = {};
      const secrets = {};
      for (const [f, input] of inputs) {
        if (f.kind === "secret") { if (input.value.trim()) secrets[f.id] = input.value.trim(); }
        else if (f.kind === "bool") settings[f.id] = input.checked;
        else if (f.kind === "number") settings[f.id] = input.value === "" ? (f.default ?? 0) : Number(input.value);
        else settings[f.id] = input.value;
      }
      this.save(p, { settings, secrets }, err, Object.keys(secrets).length ? "已保存，密钥不再显示" : "已保存");
    } }, h("div", { class: "m2-prov-fields" }, ...fields), err, h("div", { class: "m2-row-btns" }, save));
    return form;
  }

  async save(p, patch, err, done) {
    if (this.busy.has(p.id)) return;
    this.busy.add(p.id);
    if (err) err.textContent = "";
    try {
      const next = await m2.updateProvider(p.id, patch);
      this.busy.delete(p.id);
      this.replace(next);
      toast(done);
    } catch (e) {
      this.busy.delete(p.id);
      if (err) err.textContent = e.message; else toast(e.message);
    }
  }

  async setEnabled(p, enabled) {
    if (this.busy.has(p.id) || (enabled && p.unavailable)) return;
    this.busy.add(p.id);
    try {
      const next = await m2.updateProvider(p.id, { enabled });
      this.busy.delete(p.id);
      this.replace(next);
      toast(!enabled ? `${sp(p.name)}关掉了，不再去取` : next.missing.length ? `${sp(p.name)}打开了，但还缺「${next.missing.join("」「")}」` : `${sp(p.name)}打开了`);
    } catch (e) {
      this.busy.delete(p.id);
      toast(e.message);
    }
  }

  async test(p) {
    if (this.busy.has(p.id) || p.unavailable) return;
    if (p.missing.length) { toast(`先填「${p.missing.join("」「")}」并保存，再测试`); return; }
    this.busy.add(p.id);
    this.replace(p);                                       // 按钮换成"正在测"
    try {
      const res = await m2.testProvider(p.id);
      this.busy.delete(p.id);
      this.replace(res.provider);
      // 结果写在这一行上（留着）；这里再报一声给读屏和没盯着这一行的人
      toast(res.ok ? `${sp(p.name)}测试通过` : res.partial ? `${sp(p.name)}部分能用，详情写在这一行上` : `${sp(p.name)}测试没通过，原因写在这一行上`);
    } catch (e) {
      this.busy.delete(p.id);
      this.replace(p);
      toast(e.message);
    }
  }

  // ================================================================ 试一下 ====
  tryIt(p) {
    const out = h("div", { class: "m2-try-out", "aria-live": "polite" });
    const code = h("input", { class: "input", type: "text", value: TRY_CODE[p.id] || "AAPL", autocomplete: "off",
      spellcheck: "false", "aria-label": "代码", maxlength: "40" });
    let interval = p.intervals.includes("1d") ? "1d" : p.intervals[0];
    const seg = p.intervals.length > 1 ? segmented(p.intervals.map((i) => [i, INTERVAL_NAME[i] || i]), interval,
      (v) => { interval = v; }, "K 线周期") : null;
    const run = async (btn, fn) => {
      if (btn.getAttribute("aria-disabled") === "true") return;
      btn.setAttribute("aria-disabled", "true");
      fill(out, skeleton("rows"));
      try { fill(out, await fn()); } catch (e) { fill(out, errorBox(e.message)); }
      btn.removeAttribute("aria-disabled");
    };
    const btns = [];
    if (p.intervals.length) {
      btns.push(h("button", { class: "btn btn-small btn-primary", type: "button",
        onClick: (e) => run(e.currentTarget, async () => this.barsTable(await m2.providerBars(p.id, code.value.trim(), interval, 300))) }, "取 K 线"));
    }
    if (p.quotes) {
      btns.push(h("button", { class: `btn btn-small${p.intervals.length ? "" : " btn-primary"}`, type: "button",
        onClick: (e) => run(e.currentTarget, async () => this.quoteTable(await m2.providerQuote(p.id, code.value.split(/[,，\s]+/).filter(Boolean)))) }, "查报价"));
    }
    if (p.id === "coingecko") {
      btns.push(h("button", { class: "btn btn-small", type: "button",
        onClick: (e) => run(e.currentTarget, async () => this.topTable(await m2.coingeckoTop(20))) }, "市值前 20"));
    }
    openSheet(around("试一下", p.name), h("div", { class: "m2-form m2-try" },
      h("p", {}, p.code_help),
      code, seg ? seg.el : null,
      h("div", { class: "m2-row-btns" }, ...btns),
      out));
    code.focus();
  }

  barsTable(r) {
    const daily = r.interval === "1d";
    const last = r.bars.slice(-12).reverse();
    const fn = footnotes(r.notes || []);
    if (!r.bars.length) return h("div", {}, h("p", {}, "这段时间没有 K 线。"), fn.list);
    return h("div", {},
      h("p", { class: "m2-try-head" }, `${r.code} · ${INTERVAL_NAME[r.interval] || r.interval} K 线 ${r.bars.length} 根，`,
        `${fmtTs(r.bars[0][0], daily)} ~ ${fmtTs(r.bars[r.bars.length - 1][0], daily)}（本机时间），下面是最后 12 根`, fn.ref(1)),
      h("div", { class: "table-wrap" }, h("table", { class: "data" },
        h("thead", {}, h("tr", {}, ...["时间", "开", "高", "低", "收", "量"].map((t) => h("th", {}, t)))),
        h("tbody", {}, ...last.map((b) => h("tr", {}, h("td", {}, fmtTs(b[0], daily)),
          ...b.slice(1, 5).map((v) => h("td", {}, fmtPrice(v))), h("td", {}, fmtBig(b[5]))))))),
      fn.list);
  }

  quoteTable(r) {
    const rows = r.quotes || [];
    const attribution = rows.find((q) => q.attribution)?.attribution;
    return h("div", {},
      h("div", { class: "table-wrap" }, h("table", { class: "data" },
        h("thead", {}, h("tr", {}, ...["代码", "价格", "涨跌", "买 / 卖", "时间"].map((t) => h("th", {}, t)))),
        h("tbody", {}, ...rows.map((q) => q.error
          ? h("tr", {}, h("td", {}, q.code || q.symbol), h("td", { class: "wrap", colspan: "4" }, q.error))
          : h("tr", {},
            h("td", {}, q.name ? `${q.name}（${q.code}）` : q.code),
            h("td", {}, fmtPrice(q.price)),
            h("td", {}, typeof q.change_pct === "number" ? `${fmtChg(q.change_pct)}${q.change_basis ? `（${q.change_basis}）` : ""}` : "--"),
            h("td", {}, q.bid != null ? `${fmtPrice(q.bid)} / ${fmtPrice(q.ask)}` : "--"),
            h("td", {}, q.time ? fmtTs(q.time, false) : "--")))))),
      attribution ? h("p", { class: "m2-try-head" }, attribution) : null);
  }

  topTable(r) {
    return h("div", {},
      h("div", { class: "table-wrap" }, h("table", { class: "data" },
        h("thead", {}, h("tr", {}, h("th", {}, "排名"), h("th", { class: "m2-txt" }, "币"),
          ...["价格（美元）", "市值（美元）", "24 小时"].map((t) => h("th", {}, t)))),
        h("tbody", {}, ...r.coins.map((c) => h("tr", {}, h("td", {}, String(c.rank ?? "--")),
          h("td", { class: "m2-txt" }, `${c.name}（${c.symbol}）`), h("td", {}, fmtPrice(c.price)), h("td", {}, fmtBig(c.market_cap)),
          h("td", {}, fmtChg(c.change_24h_pct))))))),
      h("p", { class: "m2-try-head" }, r.attribution));
  }
}
