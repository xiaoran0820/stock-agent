// 看板 · 公式选股（#/board/formula、#/board/formula/<记录>、#/board/formula/list/<自选表>）：照 Talyx 的公式选股，
// 用一句公式在股票池里筛：「0 < 市盈率 < 20 and 总市值 > 100亿」。字段、函数、例子、限制都来自后端的 meta
// （GET /api/market/formula/meta），这里不另写；公式怎么解析、为什么安全见 docs/tx-market-notes.md「公式的安全」。
//
// 边写边检查（停 300 毫秒发 /check）：写错了在框下面说是第几个字、什么错，点一下光标跳过去。
// 「按公式选股」每次都存成一条记录（同一天、同样的条件只留一条），记录列在下面，点开能看当时的结果、接着改公式再选。
// 结果表和原来的选股页共用一套画法（screening.js 的 screenTable）；说法只用"符合条件 / 按规则"，不出现推荐。

import { defineFieldTerms, screenTable } from "../screening.js";
import { debounce, errorBox, fill, fmtQuoteTime, footnotes, h, haptic, icon, readPref, segmented, skeleton, swap, toast,
         writePref } from "../ui.js";
import { around, m2, stockHref } from "./api.js";

const PREF = { universe: "sa-board-fx-universe", formula: "sa-board-fx-formula", exclude: "sa-board-fx-exclude" };
const PALETTE = [["fields", "字段"], ["functions", "函数"], ["examples", "例子"]];

export class FormulaPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.meta = null;
    this.result = null;
    this.runs = null;
    this.busy = false;
    this.seq = 0;
    this.checkSeq = 0;
    this.listId = 0;
    this.lists = null;
    this.palette = "fields";
    this.inWatch = new Set();
    this.checkSoon = debounce(() => this.check(), 300);
    this.form = h("div", { class: "m2-fx-form" });
    this.out = h("div", { class: "m2-fx-out" });
    this.el = h("div", { class: "m2-part m2-fx" }, this.form, this.out);
  }

  async show(sub) {
    if (!this.meta && !(await this.loadMeta())) return;
    const parts = (sub || "").split("/");
    if (parts[0] === "list") {
      const id = Number(parts[1]);
      this.universe = "watchlist";
      this.listId = Number.isInteger(id) && id >= 0 ? id : 0;
      this.renderForm();
      this.paintStatus();
      return;
    }
    if (sub && sub !== (this.result && this.result.record_key)) { this.openRecord(sub); return; }
    this.paintStatus();
  }

  hide() {}

  context() {
    const r = this.result;
    if (!r) return null;
    const names = r.items.slice(0, 30).map((it) => `${it.name}（${it.symbol}）`).join("、");
    return { label: `公式选股：${r.universe.name}`,
      text: `我在「${r.universe.name}」里用公式「${r.formula}」选股，${r.counts.matched} 只符合，前几只：${names}。（这是按规则算出来的，不是推荐。）` };
  }

  paintStatus() {
    const r = this.result;
    if (r) this.ctx.setStatus(`${r.universe.name} · ${r.counts.matched} 只符合 · 数据时间 ${fmtQuoteTime(r.as_of || r.fetched_at)}`);
    else this.ctx.setStatus("用一句公式在股票池里筛：按写明的规则算，不是推荐");
  }

  // ---------------------------------------------------------------- 说明 ----
  async loadMeta() {
    fill(this.form, skeleton("rows"));
    try {
      this.meta = await m2.formulaMeta();
    } catch (e) {
      fill(this.form, errorBox(`公式选股的说明没取到：${e.message}`, () => this.show()));
      return false;
    }
    const m = this.meta;
    defineFieldTerms(m.fields);
    const ids = m.universes.map((u) => u.id);
    this.universe = ids.includes(readPref(PREF.universe)) ? readPref(PREF.universe) : ids[0];
    this.formula = readPref(PREF.formula, m.examples[0] ? m.examples[0].formula : "");
    const savedEx = readPref(PREF.exclude);
    this.exclude = new Set(savedEx === null ? m.exclusions.filter((e) => e.default).map((e) => e.id)
      : savedEx.split(",").filter((x) => m.exclusions.some((e) => e.id === x)));
    this.sortField = "market_cap";
    this.sortDir = "desc";
    this.limit = 30;
    this.renderForm();
    this.loadRuns();
    this.loadWatchSet();
    return true;
  }

  uni() { return this.meta.universes.find((u) => u.id === this.universe) || this.meta.universes[0]; }
  field(key) { return this.meta.fields.find((f) => f.key === key); }

  // ---------------------------------------------------------------- 表单 ----
  renderForm() {
    const m = this.meta;
    const u = this.uni();
    if (!u.fields.includes(this.sortField)) this.sortField = u.fields.includes("market_cap") ? "market_cap" : u.fields[0];
    const universe = h("select", { class: "select", "aria-label": "股票池", onChange: (e) => {
      this.universe = e.target.value; writePref(PREF.universe, this.universe); this.renderForm(); this.check();
    } }, ...m.universes.map((x) => h("option", { value: x.id, selected: x.id === this.universe }, x.name)));
    const listPick = h("select", { class: "select", "aria-label": "哪个自选表", hidden: this.universe !== "watchlist",
      onChange: (e) => { this.listId = Number(e.target.value); } }, h("option", { value: String(this.listId) }, "自选表"));
    if (this.universe === "watchlist") this.fillLists(listPick);
    const sort = h("select", { class: "select", "aria-label": "排序字段", onChange: (e) => { this.sortField = e.target.value; } },
      ...u.fields.map((k) => h("option", { value: k, selected: k === this.sortField }, (this.field(k) || { label: k }).label)));
    const dir = segmented([["desc", "从大到小"], ["asc", "从小到大"]], this.sortDir, (v) => { this.sortDir = v; }, "排序方向");
    const limit = h("input", { class: "input m2-fx-limit", type: "number", inputmode: "numeric", min: "1", max: String(m.limits.max_limit),
      value: String(this.limit), "aria-label": `最多列几只（1~${m.limits.max_limit}）`,
      onChange: (e) => { const n = Math.round(Number(e.target.value)); this.limit = Math.min(m.limits.max_limit, Math.max(1, n || 30)); e.target.value = String(this.limit); } });

    this.area = h("textarea", { class: "textarea m2-fx-area", rows: "3", maxlength: String(m.limits.max_len), spellcheck: "false",
      "aria-label": "公式", placeholder: "比如：0 < 市盈率 < 20 and 总市值 > 100亿", "aria-describedby": "m2-fx-check" }, this.formula);
    this.area.addEventListener("input", () => { this.formula = this.area.value; writePref(PREF.formula, this.formula); this.checkSoon(); });
    this.area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); this.run(); }
    });
    this.checkLine = h("div", { class: "m2-fx-check", id: "m2-fx-check", "aria-live": "polite" });
    this.paletteBox = h("div", { class: "m2-fx-palette" });
    const paletteSeg = segmented(PALETTE, this.palette, (v) => { this.palette = v; this.paintPalette(); }, "插入");
    this.runBtn = h("button", { class: "btn btn-primary", type: "button", onClick: () => this.run() }, "按公式选股");
    const excl = h("div", { class: "chips", role: "group", "aria-label": "剔除" }, ...m.exclusions.map((x) => h("button", {
      class: "chip", type: "button", "aria-pressed": String(this.exclude.has(x.id)), title: x.help,
      onClick: (e) => {
        if (this.exclude.has(x.id)) this.exclude.delete(x.id); else this.exclude.add(x.id);
        e.currentTarget.setAttribute("aria-pressed", String(this.exclude.has(x.id)));
        writePref(PREF.exclude, [...this.exclude].join(","));
      } }, x.label)));

    fill(this.form, h("section", { class: "panel m2-fx-panel" },
      h("div", { class: "m2-fx-row" },
        h("label", { class: "m2-inline" }, h("span", {}, "股票池"), universe), listPick,
        h("span", { class: "m2-aside" }, `${u.fields.length} 个字段可用`)),
      this.area,
      this.checkLine,
      h("div", { class: "m2-fx-row m2-fx-pal-head" }, paletteSeg.el, h("span", { class: "hint" }, `金额可以写「亿」「万」，比如 总市值 > 100亿；最长 ${m.limits.max_len} 个字`)),
      this.paletteBox,
      h("div", { class: "m2-fx-row" }, h("span", { class: "m2-label" }, "剔除"), excl),
      h("div", { class: "m2-fx-row" },
        h("label", { class: "m2-inline" }, h("span", {}, "按"), sort), dir.el,
        h("label", { class: "m2-inline" }, h("span", {}, "排，列前"), limit, h("span", {}, "只")),
        h("span", { class: "grow" }), this.runBtn)),
      this.runsBox = this.runsBox || h("div", { class: "m2-fx-runs" }));
    this.paintPalette();
    this.check();
    this.paintRuns();
  }

  async fillLists(select) {
    try {
      if (!this.lists) this.lists = (await m2.lists()).lists;
      fill(select, ...this.lists.map((l) => h("option", { value: String(l.id), selected: l.id === this.listId }, `${l.name}（${l.count}）`)));
    } catch (e) { /* 取不到就用默认自选 */ }
  }

  /** 字段、函数、例子：点了插到光标处（例子是换掉整句）。当前股票池没有的字段变灰，说为什么。 */
  paintPalette() {
    const m = this.meta;
    const u = this.uni();
    let items;
    if (this.palette === "fields") {
      items = m.fields.map((f) => {
        const ok = u.fields.includes(f.key);
        const tip = `${f.label}${f.unit ? `（${f.unit}）` : ""}：${f.help}${ok ? "" : `\n${around("", u.name, "没有这个字段")}`}`;
        return h("button", { class: "chip", type: "button", title: tip, "aria-disabled": ok ? null : "true",
          onClick: () => { if (!ok) { toast(`${around("", u.name, "没有")}「${f.label}」这个字段`); return; } this.insert(f.names[f.names.length - 1] || f.label); } }, f.label);
      });
    } else if (this.palette === "functions") {
      items = m.functions.map((f) => h("button", { class: "chip m2-mono", type: "button", title: f.help,
        onClick: () => this.insert(`${f.name}()`, -1) }, `${f.name}()`));
      items.push(h("span", { class: "hint m2-fx-ops" }, `运算：${m.operators.join("  ")}`));
    } else {
      items = m.examples.map((x) => h("button", { class: "m2-fx-example", type: "button", onClick: () => {
        this.area.value = x.formula; this.formula = x.formula; writePref(PREF.formula, x.formula); this.check(); this.area.focus();
      } }, h("code", {}, x.formula), h("span", {}, x.help)));
    }
    fill(this.paletteBox, ...items);
  }

  /** 在光标处插入一段字；back 是插完以后光标往回退几个字（函数的括号里）。 */
  insert(text, back = 0) {
    const a = this.area;
    const s = a.selectionStart ?? a.value.length;
    const e = a.selectionEnd ?? a.value.length;
    const before = a.value.slice(0, s);
    const pad = before && !/[\s(]$/.test(before) ? " " : "";
    a.value = before + pad + text + a.value.slice(e);
    const at = s + pad.length + text.length + back;
    a.focus();
    a.setSelectionRange(at, at);
    this.formula = a.value;
    writePref(PREF.formula, this.formula);
    this.checkSoon();
  }

  async check() {
    const text = (this.area ? this.area.value : this.formula || "").trim();
    const seq = ++this.checkSeq;
    if (!text) { fill(this.checkLine, h("span", { class: "muted" }, "写一句公式，或者从下面的「例子」里挑一句改")); return null; }
    try {
      const r = await m2.formulaCheck(text, this.universe);
      if (seq !== this.checkSeq) return null;
      if (r.ok) {
        fill(this.checkLine, h("span", { class: "m2-ok" }, icon("check"), "能算"), r.fields.length ? ` · 用到：${r.fields.map((f) => f.label).join("、")}` : "");
      } else {
        this.paintError(r.error, r.pos);
      }
      return r;
    } catch (e) {
      if (seq === this.checkSeq) fill(this.checkLine, h("span", { class: "muted" }, `检查没做成：${e.message}`));
      return null;
    }
  }

  /** 出错的位置：把那一段原文摘出来、出错的字标出来；点一下光标跳过去。 */
  paintError(message, pos) {
    const text = this.area.value;
    const has = Number.isInteger(pos) && pos >= 0;
    const at = has ? Math.min(pos, text.length) : 0;
    const from = Math.max(0, at - 14);
    const to = Math.min(text.length, at + 14);
    fill(this.checkLine, h("span", { class: "m2-bad" }, icon("alert"), message),
      has ? h("button", { class: "m2-fx-where", type: "button", title: "把光标放到出错的地方",
        onClick: () => { this.area.focus(); this.area.setSelectionRange(at, Math.min(at + 1, text.length)); } },
        `第 ${at + 1} 个字：`, h("code", {}, from > 0 ? "…" : "", text.slice(from, at), h("mark", {}, text.slice(at, at + 1) || " "),
          text.slice(at + 1, to), to < text.length ? "…" : "")) : null);
  }

  // ---------------------------------------------------------------- 选股 ----
  async run() {
    if (this.busy) return;
    const text = this.area.value.trim();
    if (!text) { this.area.focus(); return; }
    const seq = ++this.seq;
    this.busy = true;
    this.runBtn.setAttribute("aria-disabled", "true");
    fill(this.runBtn, h("span", { class: "spinner" }), "正在选");
    if (this.result) this.out.classList.add("is-busy");
    else fill(this.out, h("div", { class: "panel m2-pad" }, skeleton("rows")));
    try {
      const r = await m2.formulaRun({ universe: this.universe, formula: text, sort: { field: this.sortField, direction: this.sortDir },
        limit: this.limit, exclude: [...this.exclude], list_id: this.universe === "watchlist" ? this.listId : null, save: true });
      if (seq !== this.seq) return;
      haptic("success");
      this.showResult(r, true);
      // 还在这一栏时才改地址（不多一条历史）：刷新、分享这个地址都能打开这次的结果
      if (r.record_key && this.el.isConnected && location.hash.startsWith("#/board/formula")) {
        history.replaceState(null, "", `#/board/formula/${encodeURIComponent(r.record_key)}`);
      }
      this.loadRuns();
    } catch (e) {
      if (seq !== this.seq) return;
      haptic("error");
      const c = e.status === 400 ? await this.check() : null;     // 公式的错：/check 能给出是第几个字
      if (!c || c.ok) fill(this.out, errorBox(e.message, e.status === 400 ? null : () => this.run()));
      else fill(this.out, errorBox(`公式有错：${c.error}（框下面标出了位置）`));
    } finally {
      if (seq === this.seq) {
        this.busy = false;
        this.runBtn.removeAttribute("aria-disabled");
        fill(this.runBtn, "按公式选股");
        this.out.classList.remove("is-busy");
      }
    }
  }

  async openRecord(key) {
    const seq = ++this.seq;
    fill(this.out, h("div", { class: "panel m2-pad" }, skeleton("rows")));
    try {
      const r = await m2.formulaRecord(key);
      if (seq !== this.seq) return;
      r.record_key = key;
      // 表单换成那次的条件，接着改
      this.universe = r.universe.id;
      if (r.universe.list_id !== null && r.universe.list_id !== undefined) this.listId = r.universe.list_id;
      this.formula = r.formula;
      this.sortField = r.sort.field;
      this.sortDir = r.sort.direction;
      this.limit = r.limit;
      this.exclude = new Set(r.exclude);
      this.renderForm();
      this.showResult(r, false);
    } catch (e) {
      if (seq !== this.seq) return;
      fill(this.out, errorBox(`这条记录打不开：${e.message}`), h("p", { class: "m2-gap" }, h("a", { href: "#/board/formula" }, "回到公式选股")));
    }
  }

  showResult(r, fresh) {
    this.result = r;
    defineFieldTerms(r.columns);
    const c = r.counts;
    const excluded = Object.entries(c.excluded || {}).filter(([, n]) => n > 0);
    const labels = Object.fromEntries(this.meta.exclusions.map((x) => [x.id, x.label]));
    const fn = footnotes([r.disclaimer, ...(r.notes || [])]);
    const act = {
      inWatch: (s) => this.inWatch.has(s),
      watch: (it, btn) => this.toggleWatch(it, btn),
      signals: this.ctx.app.has && this.ctx.app.has("signals") ? (it) => this.ctx.app.go(`${stockHref(it.symbol)}/signals`) : null,
      backtest: (it) => this.ctx.app.backtestSymbol(it.symbol, it.name),
    };
    const when = fmtQuoteTime(r.as_of || r.fetched_at);
    swap(this.out,
      fresh ? null : h("div", { class: "record-bar" }, h("span", {}, `公式选股记录：${r.title}`), h("span", { class: "grow" }),
        h("a", { class: "btn btn-small btn-quiet", href: "#/board/formula" }, "新选一次")),
      h("div", { class: "screen-result" },
        h("div", { class: "result-head" }, h("h2", { class: "sc-line" },
          `${around("", r.universe.name, "的")} ${c.pool} 只里，${c.matched ? `${c.matched} 只符合这句公式` : "没有符合这句公式的股票"}`,
          fn.ref(1))),
        h("p", { class: "sc-sub" }, h("code", { class: "m2-fx-code" }, r.formula)),
        h("p", { class: "sc-sub" }, ...[c.matched > c.shown ? `列出前 ${c.shown} 只` : null, when ? `数据时间 ${when}` : null,
          `用时 ${(r.elapsed_ms / 1000).toFixed(1)} 秒`].filter(Boolean).flatMap((s, i) => (i ? [" · ", s] : [s])),
          r.intraday ? [" · ", h("span", { class: "nowrap" }, "今天的数据", h("b", {}, "还没定下来"), "，之后还会变")] : null),
        r.items.length ? screenTable(r, { act, onPick: (s) => this.ctx.app.go(stockHref(s)) })
          : h("div", { class: "notice-box" }, "一只都没有选出来：公式可能太严了。放宽一点、换一个股票池，或者关掉几项剔除再试。"),
        h("h3", { class: "section-title" }, "规则"),
        h("ol", { class: "sc-rules" }, ...r.rules.map((x) => h("li", {}, x)),
          excluded.length ? h("li", {}, `这次剔除了：${excluded.map(([k, n]) => `${labels[k] || k} ${n} 只`).join("、")}`) : null,
          c.unknown ? h("li", {}, `${c.unknown} 只缺数据、按不符合处理`) : null),
        h("h3", { class: "section-title" }, "局限"),
        h("ul", { class: "readings sc-custom-lim" }, ...(r.limitations || []).map((x) => h("li", {}, x))),
        fn.list));
    this.paintStatus();
    this.ctx.changed();
  }

  // ---------------------------------------------------------------- 加自选 ----
  async loadWatchSet() {
    try {
      const v = await m2.list(0);
      this.inWatch = new Set([...v.groups.flatMap((g) => g.items), ...v.ungrouped].map((x) => x.symbol));
    } catch (e) { /* 取不到时按钮都显示「加自选」，点了再说 */ }
  }

  async toggleWatch(it, btn) {
    if (btn.getAttribute("aria-disabled") === "true") return;
    const had = this.inWatch.has(it.symbol);
    btn.setAttribute("aria-disabled", "true");
    try {
      const v = had ? await m2.removeItem(0, it.symbol) : (await m2.addItems(0, [it.symbol])).view;
      this.inWatch = new Set([...v.groups.flatMap((g) => g.items), ...v.ungrouped].map((x) => x.symbol));
      haptic("light");
      toast(had ? around("已把", it.name, "移出默认自选") : around("已把", it.name, "加入默认自选"));
    } catch (e) {
      toast(e.message);
    } finally {
      const now = this.inWatch.has(it.symbol);
      btn.removeAttribute("aria-disabled");
      btn.setAttribute("aria-pressed", String(now));
      btn.textContent = now ? "已自选" : "加自选";
    }
  }

  // ---------------------------------------------------------------- 记录 ----
  async loadRuns() {
    try {
      this.runs = (await m2.formulaRuns(30)).runs;
    } catch (e) {
      this.runs = null;
      this.runsError = e.message;
    }
    this.paintRuns();
  }

  paintRuns() {
    if (!this.runsBox) return;
    if (!this.runs) {
      fill(this.runsBox, this.runsError ? h("p", { class: "hint" }, `记录没取到：${this.runsError}`) : null);
      return;
    }
    if (!this.runs.length) { fill(this.runsBox); return; }
    const cur = this.result && this.result.record_key;
    fill(this.runsBox, h("details", { class: "panel m2-fx-records", open: this.runs.length <= 5 ? true : null },
      h("summary", {}, `最近的记录（${this.runs.length}）`),
      h("div", { class: "m2-fx-record-list", role: "list" }, ...this.runs.map((x) => h("a", {
        class: "m2-fx-record", role: "listitem", href: `#/board/formula/${encodeURIComponent(x.key)}`, "aria-current": x.key === cur ? "true" : null },
        h("code", {}, x.formula),
        h("span", { class: "m2-aside" }, `${x.universe ? x.universe.name : ""} · ${x.matched ?? 0} 只 · ${fmtLocal(x.created_at)}`))))));
  }
}

/** 记录的时间（秒）→ 本机时间的"12-08 19:23"。 */
function fmtLocal(sec) {
  const d = new Date(sec * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
