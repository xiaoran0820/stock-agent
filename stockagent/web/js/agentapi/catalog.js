// 工具和调用记录 ·「工具目录」：助手和外部 AI 用的是同一份工具（后端 server/agent_api/catalog.py）。
// 每个工具一行：名字、副作用标签、外部 AI 能不能直接调、说明（先露两行）；点开看完整的说明、参数，和这 30 天调了几次（点了去调用记录）。
// 按来源分组：共用工具在前，各模块按注册的顺序，组名点了去那个模块的页面（有页面、这台的后端有那个功能时）。
// 能搜名字和说明，能按「外部 AI 能不能调」和副作用标签筛；筛选时展开着的不收起。
// 地址 #/tools/catalog/<工具名>：展开那一个、滚到看得见的地方、底色闪一下（调用记录里点工具名过来就是这样）。
// 最下面是标签的意思，文字都取后端的 labels。

import { debounce, emptyState, fill, fmtAgo, h, reveal, segmented, swap } from "../ui.js";
import { MODULES } from "../registry.js";
import { accessTag, callsHref, effectTag, label, panel, parseAt } from "./common.js";

const TYPE_NAMES = { string: "文字", integer: "整数", number: "数字", boolean: "是 / 否", array: "列表", object: "一组字段" };

/** 参数的类型说成人话：「文字」「整数的列表」「选一个」。 */
function typeName(p) {
  const t = Array.isArray(p.type) ? p.type.find((x) => x !== "null") : p.type;
  if (Array.isArray(p.enum) && !t) return "选一个";
  if (t === "array" && p.items && p.items.type) return `${TYPE_NAMES[p.items.type] || p.items.type}的列表`;
  return TYPE_NAMES[t] || t || "任意";
}

/** 参数的说明：工具自己写的那句，加上能选哪几个、默认值、范围（都是 input_schema 里写着的）。 */
function paramNote(p) {
  const bits = [];
  if (p.description) bits.push(String(p.description));
  const choices = Array.isArray(p.enum) ? p.enum : p.items && Array.isArray(p.items.enum) ? p.items.enum : null;
  if (choices) bits.push(`可选：${choices.map((x) => String(x)).join("、")}`);
  if (p.default !== undefined) bits.push(`不填时是 ${JSON.stringify(p.default)}`);
  const lo = p.minimum ?? p.exclusiveMinimum;
  const hi = p.maximum ?? p.exclusiveMaximum;
  if (lo !== undefined && hi !== undefined) bits.push(`范围 ${lo} ~ ${hi}`);
  else if (lo !== undefined) bits.push(`不小于 ${lo}`);
  else if (hi !== undefined) bits.push(`不大于 ${hi}`);
  if (p.maxItems !== undefined) bits.push(`最多 ${p.maxItems} 个`);
  return bits.join("；");
}

function paramList(schema) {
  const props = (schema && schema.properties) || {};
  const required = new Set((schema && schema.required) || []);
  const names = Object.keys(props);
  if (!names.length) return h("p", { class: "tc-dim" }, "不用参数。");
  return h("ul", { class: "tc-params", "aria-label": "参数" }, ...names.map((n) => {
    const p = props[n] || {};
    const note = paramNote(p);
    return h("li", {},
      h("div", { class: "tc-param-head" }, h("code", {}, n), h("span", { class: "tc-dim" }, typeName(p)),
        required.has(n) ? h("span", { class: "tc-required" }, "必填") : null),
      note ? h("p", {}, note) : null);
  }));
}

/** 后端模块 id → 这个模块的页面（registry.js 里登记了 backend 的那一行）；没有页面、这台后端没有那个功能时是 null。 */
function pageOf(app, source) {
  if (!source || !source.startsWith("module:")) return null;
  const id = source.slice(7);
  const m = MODULES.find((x) => x.backend === id);
  if (!m || (m.need && !app.has(m.need))) return null;
  return m;
}

export class CatalogPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.q = "";
    this.access = "";
    this.effect = "";
    this.focus = null;               // 地址里点名的那个工具
    this.revealed = null;            // 已经滚到、闪过的那个（重画时不再滚）
    this.opened = new Set();         // 展开着的：筛选、刷新重画时照样展开
    const cat = ctx.cat();
    const labels = cat.labels || {};
    const tools = cat.tools || [];
    this.search = h("input", { class: "input tc-search", type: "search", placeholder: "搜工具的名字、说明", "aria-label": "搜工具",
      autocomplete: "off", spellcheck: "false" });
    this.search.addEventListener("input", debounce(() => { this.q = this.search.value.trim(); this.paint(); }, 120));
    // 外部 AI 能不能调：只列目录里有的几种（现在没有「不对外」的工具，就不放这一项）
    const present = (labels.access || []).filter((a) => tools.some((t) => t.mcp === a.id));
    this.accessSeg = segmented([["", "全部"], ...present.map((a) => [a.id, a.name])], "", (v) => { this.access = v; this.paint(); },
      "外部 AI 能不能调");
    // 副作用标签：只列有工具带着的，后面是几个工具；点一下只看这一种，再点一下取消
    const effects = (labels.effects || []).map((e) => [e, tools.filter((t) => (t.effects || []).includes(e.id)).length]).filter(([, n]) => n);
    this.chips = h("div", { class: "chips tc-chips", role: "group", "aria-label": "副作用标签" }, ...effects.map(([e, n]) => {
      const b = h("button", { class: "chip", type: "button", "aria-pressed": "false", title: e.note || null, dataset: { id: e.id } },
        e.name, h("span", { class: "tc-chip-n num" }, String(n)));
      b.addEventListener("click", () => this.setEffect(this.effect === e.id ? "" : e.id));
      return b;
    }));
    this.count = h("p", { class: "tc-count", "aria-live": "polite" });
    this.list = h("div", { class: "tc-groups" });
    this.legend = h("div", {});
    const filter = (name, control) => h("div", { class: "tc-filter" }, h("span", { class: "tc-filter-name" }, name), control);
    this.el = h("div", { class: "tc-part" },
      panel({ cls: "tc-catalog-panel" },
        h("div", { class: "tc-filters" }, this.search, filter(label(labels, "origins", "external").name, this.accessSeg.el), filter("标签", this.chips), this.count),
        this.list),
      this.legend);
  }

  show(sub, fresh) {
    this.focus = sub || null;
    if (this.focus !== this.revealed) this.revealed = null;
    if (this.focus) this.opened.add(this.focus);
    this.paint();
    this.paintLegend();
  }

  refresh() { this.paint(); this.paintLegend(); }

  /** 别的栏带着筛选过来（外部 AI 接入里的「看是哪些」）。 */
  setFilter({ access = "", effect = "" } = {}) {
    this.access = access;
    this.accessSeg.set(access);
    this.setEffect(effect, false);
    this.q = "";
    this.search.value = "";
  }

  setEffect(id, repaint = true) {
    this.effect = id;
    for (const b of this.chips.children) b.setAttribute("aria-pressed", String(b.dataset.id === id));
    if (repaint) this.paint();
  }

  matches(t) {
    const q = this.q.toLowerCase();
    return (!this.access || t.mcp === this.access)
      && (!this.effect || (t.effects || []).includes(this.effect))
      && (!q || [t.name, t.title, t.description].some((s) => String(s || "").toLowerCase().includes(q)));
  }

  paint() {
    const tools = this.ctx.cat().tools || [];
    // 地址里点名的工具被筛掉了：先把筛选清掉，免得点过来什么也看不见
    if (this.focus && this.revealed !== this.focus && tools.some((t) => t.name === this.focus && !this.matches(t))) {
      this.setFilter({});
    }
    const shown = tools.filter((t) => this.matches(t));
    this.count.textContent = shown.length === tools.length ? `${tools.length} 个工具` : `${shown.length} / ${tools.length} 个工具`;
    if (!shown.length) {
      swap(this.list, emptyState({ title: "没有对得上的工具", text: "换个词，或者把筛选清掉。",
        action: { label: "清掉筛选", onClick: () => { this.setFilter({}); this.paint(); } }, primary: false }));
      return;
    }
    const groups = new Map();
    for (const t of shown) {
      const key = t.source || "";
      if (!groups.has(key)) groups.set(key, { name: t.source_name || t.source, source: t.source, builtin: t.builtin !== false, tools: [] });
      groups.get(key).tools.push(t);
    }
    swap(this.list, ...[...groups.values()].map((g) => this.group(g)));
    if (this.focus && this.revealed !== this.focus) {
      const el = [...this.list.querySelectorAll(".tc-tool")].find((x) => x.dataset.name === this.focus);
      if (el) {
        this.revealed = this.focus;
        requestAnimationFrame(() => reveal(el));
      }
    }
  }

  group(g) {
    const labels = this.ctx.cat().labels || {};
    const page = pageOf(this.ctx.app, g.source);
    return h("section", { class: "tc-group" },
      h("div", { class: "tc-group-head" },
        h("h3", {}, g.name), h("span", { class: "tc-dim num" }, `${g.tools.length} 个`),
        page ? h("a", { class: "tc-link", href: `#/${page.id}` }, `打开${page.label}`) : null,
        g.builtin ? null : h("p", { class: "tc-group-note" }, labels.installed || "")),
      ...g.tools.map((t) => this.tool(t)));
  }

  tool(t) {
    const labels = this.ctx.cat().labels || {};
    const summary = h("summary", {},
      h("span", { class: "tc-tool-name" }, h("b", {}, t.title || t.name), t.title && t.title !== t.name ? h("code", {}, t.name) : null),
      h("span", { class: "tc-tags" },
        ...(t.effects || []).map((e) => effectTag(labels, e)),
        t.saves_result ? h("span", { class: "tag", title: labels.saves_result || null }, "会存结果") : null,
        t.undoable ? h("span", { class: "tag", title: labels.undoable || null }, "能撤销") : null,
        t.builtin === false ? h("span", { class: "tag", title: labels.installed || null }, "你装的模块") : null,
        accessTag(labels, t.mcp)),
      t.description ? h("span", { class: "tc-desc" }, t.description) : null);
    // details 上别加 tabindex="-1"：它是 shadow host，负的 tabindex 会把里面的 summary 一起从 Tab 顺序里拿掉，键盘就进不去了
    const det = h("details", { class: "tc-tool", dataset: { name: t.name } }, summary);
    const fillMore = () => {
      if (det.dataset.filled) return;
      det.dataset.filled = "1";
      det.append(this.more(t));
    };
    summary.addEventListener("click", fillMore);
    det.addEventListener("toggle", () => {
      if (det.open) { fillMore(); this.opened.add(t.name); } else this.opened.delete(t.name);
    });
    if (this.opened.has(t.name)) {
      fillMore();
      det.open = true;
    }
    return det;
  }

  /** 展开的部分：参数、这 30 天调了几次（点了去调用记录）。 */
  more(t) {
    const stat = this.ctx.stats().get(t.name);
    let usage;
    if (stat && stat.calls) {
      const bad = [stat.error ? `出错 ${stat.error} 次` : "", stat.not_run ? `没执行 ${stat.not_run} 次` : ""].filter(Boolean).join("、");
      const last = parseAt(stat.last);
      usage = h("p", { class: "tc-usage" }, `这 30 天调了 ${stat.calls} 次${bad ? `（${bad}）` : ""}`,
        last ? `，最近一次 ${fmtAgo(last.getTime() / 1000)}` : "", "。",
        // 上面的次数不分谁调的、结果如何：去调用记录时把那边的「谁调的」「结果」两样筛选清掉，列出来的条数才对得上
        h("a", { class: "tc-link", href: callsHref(t.name),
          onClick: (e) => { e.preventDefault(); this.ctx.view.goCalls({ tool: t.name }); } }, "看调用记录"));
    } else {
      usage = h("p", { class: "tc-usage tc-dim" }, "这 30 天没有调用过。");
    }
    return h("div", { class: "tc-tool-more" }, h("h4", {}, "参数"), paramList(t.input_schema), usage);
  }

  paintLegend() {
    const labels = this.ctx.cat().labels || {};
    const row = (tag, note) => h("div", { class: "tc-legend-row" }, h("dt", {}, tag), h("dd", {}, note));
    const flags = [["会存结果", labels.saves_result], ["能撤销", labels.undoable], ["你装的模块", labels.installed]].filter(([, n]) => n);
    const agentPage = MODULES.find((m) => m.backend === "agent");
    const canOpenAgent = agentPage && (!agentPage.need || this.ctx.app.has(agentPage.need));
    fill(this.legend, panel({ title: "标签的意思", aside: "助手和外部 AI 用的是同一套标签" },
      h("dl", { class: "tc-legend" },
        ...(labels.effects || []).map((e) => row(effectTag(labels, e.id), e.note)),
        ...(labels.access || []).map((a) => row(accessTag(labels, a.id), a.note)),
        ...flags.map(([name, note]) => row(h("span", { class: "tag" }, name), note))),
      labels.assistant ? h("p", { class: "tc-legend-foot" }, labels.assistant,
        canOpenAgent ? h("a", { class: "tc-link", href: `#/${agentPage.id}` }, `打开${agentPage.label}`) : null) : null));
  }

  context() {
    if (!this.focus) return null;
    const t = this.ctx.byName().get(this.focus);
    if (!t) return null;
    const labels = this.ctx.cat().labels;
    const effects = (t.effects || []).map((e) => label(labels, "effects", e).name).join("、");
    const text = `工具目录里的「${t.title || t.name}」（${t.name}）：副作用 ${effects}；外部 AI ${label(labels, "access", t.mcp).name}；`
      + `来自${t.source_name || t.source}。${t.description || ""}`;
    return { label: `工具 · ${t.title || t.name}`, text: text.length > 600 ? `${text.slice(0, 599)}…` : text };
  }
}
