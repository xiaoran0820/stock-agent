// 工具和调用记录 ·「调用记录」：助手和外部 AI 每调一次工具记一条，留 30 天（后端 server/agent_api/calls.py）。
// 一行：什么时候、谁调的、哪个工具、结果（成功 / 出错 / 没执行）、用时，下面一行是结果摘要；按天分组，最近的在前。
// 能按谁调的、结果、工具筛。工具写进地址（#/tools/calls/<工具名>），工具目录里点「看调用记录」过来就是这样；
// 谁调的、结果两样只在这一页里记着（别的栏要带着它们过来，用 view.goCalls）。
// 一次列 100 条，「再看 100 条」接着往前翻（后端按上一页最后一条的 id 给更早的），翻出来的接在后面，展开着的不收起。
// 点一行展开：工具（点了去工具目录里那一条）、标签、完整的结果摘要、参数、客户端、记录编号。展开的内容在第一次点开时才画，
// 画在打开之前（summary 的 click 比展开早），这样展开的高度过渡照常有。

import { copyText, emptyState, errorBox, fill, h, segmented, swap } from "../ui.js";
import { tc } from "./api.js";
import {
  callsHref, catalogHref, clock, dayKey, dayLabel, effectTag, fmtMs, fullTime, label, panel, parseAt, shortClient, stateOf, stateText,
  whoCalled,
} from "./common.js";

const PAGE = 100;               // 一次取多少条（后端一次最多给 500）

/** 参数原样是一段紧凑的 JSON（后端只留前 300 个字，超了末尾是"…"）：解得开就排成多行，解不开（被截了）照原样。 */
function prettyArgs(raw) {
  if (!raw) return null;
  try {
    return { text: JSON.stringify(JSON.parse(raw), null, 2), clipped: false };
  } catch (e) {
    return { text: raw, clipped: raw.endsWith("…") };
  }
}

export class CallsPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.origin = "";
    this.state = "";
    this.tool = "";
    this.rows = [];
    this.more = false;
    this.loaded = false;
    this.lastDay = null;
    this.seq = 0;
    const labels = ctx.cat().labels || {};
    this.originSeg = segmented([["", "全部"], ...(labels.origins || []).map((o) => [o.id, o.name])], "",
      (v) => { this.origin = v; this.load(); }, "谁调的");
    this.stateSeg = segmented([["", "全部"], ...(labels.states || []).map((s) => [s.id, s.name])], "",
      (v) => { this.state = v; this.load(); }, "结果");
    this.toolSel = h("select", { class: "select tc-tool-select", "aria-label": "工具" });
    this.toolSel.addEventListener("change", () => this.ctx.go(this.toolSel.value ? `calls/${encodeURIComponent(this.toolSel.value)}` : "calls"));
    this.count = h("p", { class: "tc-count", "aria-live": "polite" });
    this.list = h("div", { class: "tc-calls" });
    this.foot = h("div", { class: "tc-foot" });
    const filter = (name, control) => h("div", { class: "tc-filter" }, h("span", { class: "tc-filter-name" }, name), control);
    this.el = h("div", { class: "tc-part" },
      panel({ cls: "tc-calls-panel" },
        h("div", { class: "tc-filters" }, filter("谁调的", this.originSeg.el), filter("结果", this.stateSeg.el),
          filter("工具", this.toolSel), this.count),
        this.list, this.foot));
  }

  show(sub, fresh) {
    const tool = sub || "";
    const changed = tool !== this.tool;
    this.tool = tool;
    this.paintTools();
    if (changed || fresh || !this.loaded) this.load();
  }

  /** 别的栏带着筛选过来（外部 AI 接入里的「看全部」）：下次 show 时按这个重取。 */
  setFilter({ origin = "", state = "" } = {}) {
    this.origin = origin;
    this.state = state;
    this.originSeg.set(origin);
    this.stateSeg.set(state);
    this.loaded = false;
  }

  refresh() {
    this.paintTools();
    this.load();
  }

  /** 工具的下拉框：按来源分组，和工具目录一样的顺序；目录里已经没有、记录里还有的（模块停用了、删了）另放一组。 */
  paintTools() {
    const cat = this.ctx.cat();
    const groups = new Map();
    for (const t of cat.tools || []) {
      const g = t.source_name || t.source;
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(t);
    }
    const known = new Set((cat.tools || []).map((t) => t.name));
    const gone = [...this.ctx.stats().keys()].filter((n) => !known.has(n));
    if (this.tool && !known.has(this.tool) && !gone.includes(this.tool)) gone.push(this.tool);
    fill(this.toolSel, h("option", { value: "" }, "全部工具"),
      ...[...groups].map(([g, list]) => h("optgroup", { label: g }, ...list.map((t) => h("option", { value: t.name }, t.title || t.name)))),
      gone.length ? h("optgroup", { label: "工具目录里已经没有的" }, ...gone.map((n) => h("option", { value: n }, n))) : null);
    this.toolSel.value = this.tool;
  }

  async load() {
    const seq = (this.seq += 1);
    this.list.classList.add("is-busy");
    try {
      const res = await tc.calls({ limit: PAGE, origin: this.origin, state: this.state, tool: this.tool });
      if (seq !== this.seq) return;
      this.rows = res.calls || [];
      this.more = Boolean(res.more);
      this.loaded = true;
      this.paint();
    } catch (e) {
      if (seq !== this.seq) return;
      swap(this.list, h("div", { class: "tc-pad" }, errorBox(`调用记录没取到：${e.message}`, () => this.load())));
      fill(this.foot);
      this.count.textContent = "";
    } finally {
      if (seq === this.seq) this.list.classList.remove("is-busy");
    }
    this.ctx.changed();
  }

  async loadMore(btn) {
    const last = this.rows[this.rows.length - 1];
    if (!last) return;
    const seq = this.seq;
    btn.disabled = true;
    btn.textContent = "正在取……";
    try {
      const res = await tc.calls({ limit: PAGE, origin: this.origin, state: this.state, tool: this.tool, before: last.id });
      if (seq !== this.seq) return;                   // 这期间换了筛选：这一页不要了
      const rows = res.calls || [];
      this.rows = this.rows.concat(rows);
      this.more = Boolean(res.more);
      this.list.append(...this.rowsFor(rows));
      this.paintFoot();
      this.ctx.changed();                             // 带给助手的那段里有「列出几条」
    } catch (e) {
      if (seq !== this.seq) return;
      btn.disabled = false;
      btn.textContent = `再看 ${PAGE} 条`;
      fill(this.foot, btn, h("span", { class: "tc-foot-error", role: "alert" }, `没取到：${e.message}`));
    }
  }

  paint() {
    if (!this.rows.length) {
      swap(this.list, this.filtered()
        ? emptyState({ title: "这个条件下没有记录", text: `留着的这 30 天里，没有${this.describe()}的调用。`,
          action: { label: "清掉筛选", onClick: () => this.clear() }, primary: false })
        : emptyState({ title: "还没有调用", text: "助手在对话里用工具、外部 AI 经 MCP 调工具，每调一次都记在这里，留 30 天。",
          action: { label: "看外部 AI 怎么接", href: "#/tools/mcp" }, primary: false }));
      fill(this.foot);
      this.count.textContent = "";
      return;
    }
    this.lastDay = null;
    swap(this.list, ...this.rowsFor(this.rows));
    this.paintFoot();
  }

  paintFoot() {
    this.count.textContent = `列出 ${this.rows.length} 条${this.more ? "，还有更早的" : ""}`;
    if (this.more) {
      const btn = h("button", { class: "btn btn-small", type: "button" }, `再看 ${PAGE} 条`);
      btn.addEventListener("click", () => this.loadMore(btn));
      fill(this.foot, btn);
    } else {
      fill(this.foot, h("p", { class: "tc-end" }, "到头了：调用记录只留最近 30 天。"));
    }
  }

  /** 一组记录画成行，换天的地方插一个小标题（接着上一页的最后一天往下）。 */
  rowsFor(rows) {
    const byName = this.ctx.byName();
    const out = [];
    for (const r of rows) {
      const d = parseAt(r.at);
      const k = d ? dayKey(d) : "";
      if (k !== this.lastDay) {
        this.lastDay = k;
        out.push(h("h3", { class: "tc-day" }, d ? dayLabel(d) : "时间不明"));
      }
      out.push(this.row(r, d, byName.get(r.tool)));
    }
    return out;
  }

  row(r, d, t) {
    const labels = this.ctx.cat().labels;
    const st = stateOf(r);
    const client = r.origin === "external" ? shortClient(r.client) : "";
    const summary = h("summary", {},
      h("span", { class: "tc-when num", title: d ? fullTime(d) : r.at }, d ? clock(d) : ""),
      h("span", { class: "tc-who", title: r.client || null }, label(labels, "origins", r.origin).name, client ? h("small", {}, client) : null),
      h("span", { class: "tc-callee" }, t ? t.title || t.name : r.tool),
      stateText(labels, st),
      h("span", { class: "tc-ms num" }, fmtMs(r.ms)),
      r.summary ? h("span", { class: "tc-sum" }, r.summary) : null);
    const det = h("details", { class: `tc-call is-${st}` }, summary);
    const fillMore = () => {
      if (det.dataset.filled) return;
      det.dataset.filled = "1";
      det.append(this.detail(r, d, t));
    };
    summary.addEventListener("click", fillMore);
    det.addEventListener("toggle", () => { if (det.open) fillMore(); });
    return det;
  }

  detail(r, d, t) {
    const labels = this.ctx.cat().labels;
    const kv = (k, ...v) => [h("dt", {}, k), h("dd", {}, ...v)];
    const args = prettyArgs(r.args);
    const st = stateOf(r);
    return h("div", { class: "tc-call-more" },
      h("dl", { class: "tc-kv" },
        ...kv("工具", t ? h("a", { class: "tc-link", href: catalogHref(r.tool) }, t.title || t.name) : r.tool,
          t ? h("code", {}, r.tool) : h("span", { class: "tc-dim" }, "（工具目录里已经没有它了）")),
        ...kv("标签", h("span", { class: "tc-tags" }, ...(r.effects || []).map((e) => effectTag(labels, e)))),
        ...kv("结果", stateText(labels, st), r.summary ? h("span", { class: "tc-result" }, r.summary) : null),
        ...kv("参数", args ? h("pre", { class: "tc-args" }, args.text) : "没有参数",
          args && args.clipped ? h("small", { class: "tc-dim" }, "参数太长，记录里只留了前 300 个字") : null),
        ...(r.client ? kv("客户端", r.client) : []),
        ...kv("时间", d ? fullTime(d) : r.at, `，用时 ${fmtMs(r.ms)}`),
        ...kv("记录编号", h("code", {}, r.id))),
      h("div", { class: "tc-actions" },
        this.tool !== r.tool ? h("a", { class: "btn btn-small", href: callsHref(r.tool) }, "只看这个工具的调用") : null,
        r.args ? h("button", { class: "btn btn-small", type: "button", onClick: () => copyText(r.args, "已复制参数") }, "复制参数") : null));
  }

  filtered() { return Boolean(this.origin || this.state || this.tool); }

  /** 现在的筛选说成一句话：「外部 AI 调「回测」、结果是「出错」」这样。 */
  describe() {
    const labels = this.ctx.cat().labels;
    const t = this.tool ? this.ctx.byName().get(this.tool) : null;
    const who = this.origin ? whoCalled(labels, this.origin) : "";
    const what = this.tool ? `「${t ? t.title || t.name : this.tool}」` : "";
    const how = this.state ? `结果是「${label(labels, "states", this.state).name}」` : "";
    return [who + what, how].filter(Boolean).join("、");
  }

  clear() {
    this.origin = "";
    this.state = "";
    this.originSeg.set("");
    this.stateSeg.set("");
    if (this.tool) this.ctx.go("calls");
    else this.load();
  }

  context() {
    if (!this.loaded) return null;
    const labels = this.ctx.cat().labels;
    const byName = this.ctx.byName();
    const head = this.filtered() ? `调用记录（${this.describe()}）` : "调用记录";
    const lines = this.rows.slice(0, 5).map((r) => {
      const t = byName.get(r.tool);
      const d = parseAt(r.at);
      return `${d ? fullTime(d) : r.at} ${whoCalled(labels, r.origin)}「${t ? t.title || t.name : r.tool}」，`
        + `${label(labels, "states", stateOf(r)).name}${r.summary ? `：${r.summary}` : ""}`;
    });
    const text = `${head}；列出 ${this.rows.length} 条${lines.length ? `；最近几条：${lines.join("；")}` : ""}`;
    return { label: head, text: text.length > 600 ? `${text.slice(0, 599)}…` : text };
  }
}
