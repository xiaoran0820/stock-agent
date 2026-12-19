// 助手的设置（#/agent/<栏>）：概况、Bot、定时任务、通知、个性化、知识库、技能、联网搜索、用量。
// 后端是 server/agent（各项的接口和规矩在 docs/tx-agent-notes.md 第 4、9~13 节）；对话里的批准卡片、计划、撤销、附件
// 在 views/chat.js 和 agent/chat-parts.js。
//
// 按「打开它的人想知道什么」排：概况把各处现在的样子摆在一起（接没接上、几个 Bot、下一次什么时候跑、渠道最近一次发没发出去、
// 这个月花了多少），一行一项，点进对应的栏；各栏先列现有的，「新建」「加一个」在标题右边，说明和局限放在卡片底下。
// 样子照「设置」页（小标题 + 卡片 + 一行一项），宽度和设置页一样最宽 1040，卡片内容最宽 760（agent.css）。

import { errorBox, fill, h, icon, pageHead, segmented, skeleton, swap, tabRow, toast } from "../ui.js";
import { agentApi } from "./api.js";
import { botsPage, tasksPage } from "./bots.js";
import { group, money, notes, row, stamp, state } from "./forms.js";
import { knowledgePage, memoryPage, skillsPage } from "./library.js";
import { notifyPage } from "./notify.js";
import { searchPage } from "./search.js";
import { usagePage } from "./usage.js";

const TABS = [["overview", "概况"], ["bots", "Bot"], ["tasks", "定时任务"], ["notify", "通知"], ["memory", "个性化"],
  ["knowledge", "知识库"], ["skills", "技能"], ["search", "联网搜索"], ["usage", "用量"]];
const PAGES = { overview: overviewPage, bots: botsPage, tasks: tasksPage, notify: notifyPage, memory: memoryPage,
  knowledge: knowledgePage, skills: skillsPage, search: searchPage, usage: usagePage };

export default class AgentView {
  constructor(app) {
    this.app = app;
    this.tab = "overview";
    this.seq = 0;
    this.meta = null;
    this.tabs = tabRow(TABS, this.tab, (t) => this.app.go(t === "overview" ? "#/agent" : `#/agent/${t}`), "助手的设置");
    this.head = pageHead({ title: "助手", tabs: this.tabs.el });
    this.body = h("div", { class: "ag-page" });
    this.el = h("section", { class: "view view-agent" }, this.head.bar, this.body);
  }

  show(arg) {
    const tab = PAGES[String(arg || "").split("/")[0]] ? String(arg).split("/")[0] : "overview";
    const fresh = tab !== this.tab || !this.body.firstChild;
    this.tab = tab;
    this.tabs.set(tab);
    requestAnimationFrame(() => revealTab(this.tabs.el));     // 窄屏九个标签排不下：把当前这个滚到看得见的地方
    if (fresh) fill(this.body, skeleton("rows"));
    return this.render(!fresh);
  }

  hide() {
    this.seq += 1;                 // 还在路上的请求回来了也不画
  }

  context() {
    return null;
  }

  /** 画当前这一栏。keep：原地重画（存完、删完以后），先按原来的高度撑住，滚动位置不跳（ui.swap）。 */
  async render(keep = false) {
    const seq = (this.seq += 1);
    let node;
    try {
      if (!this.meta) this.meta = await agentApi.meta();
      node = await PAGES[this.tab](this);
    } catch (e) {
      node = errorBox(`这一栏没读出来：${e.message}`, () => this.render());
    }
    if (seq !== this.seq) return;
    if (keep) swap(this.body, node); else fill(this.body, node);
  }

  refresh() {
    return this.render(true);
  }

  /** 接入状态：页面一打开时 main.js 取的 /api/status，接入、断开以后它会更新（app.setAgent）。 */
  agentStatus() {
    return (this.app.status && this.app.status.agent) || { ready: false, mode: "off" };
  }

  /** 这条路上权限档、批准、计划模式、撤销才生效（Managed Agents 和演示模式不经这里）。 */
  directPath() {
    const mode = this.agentStatus().mode;
    return !mode || mode === "custom" || mode === "off";
  }
}

// ---------------------------------------------------------------- 概况 ----
const MODE_TEXT = {
  custom: (s) => [s.provider, s.model].filter(Boolean).join(" · ") || "设置页里接入的模型",
  managed: () => "Claude Managed Agents（.env 里配的）",
  demo: () => "演示模式：照固定的脚本回答，不接任何模型",
};

async function overviewPage(view) {
  const st = view.agentStatus();
  const tools = view.app.has("tools");
  const settled = await Promise.allSettled([agentApi.bots(), agentApi.groups(), agentApi.tasks(), agentApi.channels(),
    agentApi.notifyLog(1), agentApi.memories(), agentApi.knowledge(), agentApi.skills(), agentApi.search(), agentApi.usage(),
    tools ? agentApi.approvals("external") : Promise.resolve({ waiting: [] }), agentApi.persona()]);
  const [bots, groups, tasks, channels, log, mem, kb, skills, search, usage, asks, persona] = settled.map((r) => (r.status === "fulfilled" ? r.value : null));

  const sections = [];
  const connected = Boolean(st.ready);
  sections.push(group("接入", null,
    row("AI 接口", connected ? (MODE_TEXT[st.mode] || MODE_TEXT.custom)(st)
      : "还没接入：对话和 Bot 显示「未接入」。定时任务、通知不用模型，照常能用。",
    state(connected ? "接上了" : "没接入", connected),
    h("a", { class: "btn btn-line btn-small", href: "#/settings" }, connected ? "改接入" : "去接入")),
    !view.directPath() ? h("div", { class: "set-row" }, h("p", { class: "hint" },
      "权限档、批准卡片、计划模式、撤销只对「设置 → AI 接口」里接入的模型生效；现在用的这一种不经过它们。")) : null));

  if (asks && asks.waiting && asks.waiting.length) sections.push(externalGroup(view, asks.waiting));
  sections.push(permissionGroup(view));

  const link = (tab, title, sub, attention = false) => h("a", { class: "set-row set-link", href: `#/agent/${tab}` },
    h("div", { class: "label" }, title, h("small", { class: attention ? "ag-attn" : null }, sub)), icon("forward"));
  const rows = [];
  if (bots && groups) {
    const busy = bots.bots.filter((b) => b.busy).map((b) => b.name);
    const next = [...bots.bots, ...groups.groups].filter((b) => b.enabled)
      .flatMap((b) => (b.schedules || []).map((s) => ({ at: s.next_due, name: b.name }))).filter((x) => x.at).sort((a, b) => a.at - b.at)[0];
    const parts = [bots.bots.length || groups.groups.length ? `${bots.bots.length} 个 Bot${groups.groups.length ? `、${groups.groups.length} 个群组` : ""}`
      : "还没有：Bot 按你写的职责定时醒来，或在图表警报触发时醒来"];
    if (busy.length) parts.push(`正在跑：${busy.join("、")}`);
    else if (next) parts.push(`下一次 ${stamp(next.at)}「${next.name}」`);
    rows.push(link("bots", "Bot 和群组", parts.join(" · ")));
  }
  if (tasks) {
    const list = tasks.tasks;
    const next = list.filter((t) => t.enabled).flatMap((t) => (t.schedules || []).map((s) => ({ at: s.next_due, name: t.name })))
      .filter((x) => x.at).sort((a, b) => a.at - b.at)[0];
    rows.push(link("tasks", "定时任务", list.length ? `${list.length} 个${next ? ` · 下一次 ${stamp(next.at)}「${next.name}」` : ""}`
      : "还没有：到点调一个只读工具，把结果发到你的渠道，不用模型"));
  }
  if (channels) {
    const last = log && log.log[0];
    const lastText = last ? `最近一条 ${stamp(last.at)} ${last.ok ? "发出去了" : `没发出去：${last.detail}`}` : "";
    rows.push(link("notify", "通知", channels.channels.length
      ? [`${channels.channels.length} 个渠道`, lastText].filter(Boolean).join(" · ")
      : "还没有渠道：Telegram、飞书、Discord、PushPlus、钉钉、企业微信、邮件", Boolean(last && !last.ok)));
  }
  if (mem && persona) {
    const call = persona.call ? `称呼你「${persona.call}」` : "";
    rows.push(link("memory", "个性化和记忆", [call, mem.enabled ? `记忆开着，${mem.memories.length} 条` : "记忆关着"].filter(Boolean).join(" · ")));
  }
  if (kb) {
    const docs = kb.collections.reduce((n, c) => n + c.docs, 0);
    rows.push(link("knowledge", "知识库", kb.collections.length ? `${kb.collections.length} 个文件夹、${docs} 份文档` : "还没有：放进研报、笔记，助手回答时先在这里找"));
  }
  if (skills) {
    const on = skills.skills.filter((s) => s.enabled).length;
    rows.push(link("skills", "技能", skills.skills.length ? `${skills.skills.length} 个，开着 ${on} 个；输入框里打 / 用` : "还没有：把常做的事写成一段说明，用「/名字」叫出来"));
  }
  if (search) {
    const s = search.settings;
    rows.push(link("search", "联网搜索", s.ready ? `${s.provider_label}，开着 · 本月搜了 ${search.month.ok} 次` : s.key_set ? `${s.provider_label}，关着` : "没设置：要用 Exa 或 Tavily，自己填地址和密钥"));
  }
  if (usage) {
    const cap = usage.cap !== null && usage.cap !== undefined ? ` / 上限 ${money(usage.cap, usage.currency)}` : "";
    const unpriced = usage.unpriced_requests ? `，${usage.unpriced_requests} 次没填价格` : "";
    rows.push(link("usage", "用量", `${usage.month.replace("-", " 年 ")} 月 ${money(usage.spent, usage.currency)}${cap} · ${usage.requests} 次请求${unpriced}`,
      usage.cap !== null && usage.cap !== undefined && usage.left !== null && usage.left <= 0));
  }
  sections.push(group("各项", null, ...rows));
  const failed = settled.filter((r) => r.status === "rejected");
  if (failed.length) sections.push(h("p", { class: "hint" }, `有 ${failed.length} 项没读出来：${failed[0].reason.message}`));
  return h("div", { class: "ag-tab" }, ...sections);
}

/** 默认的权限档：新对话用这一档（每段对话可以在输入框下面单独改）。 */
function permissionGroup(view) {
  const meta = view.meta;
  const hint = h("small", {}, "");
  const describe = (id) => {
    const level = meta.levels.find((l) => l.id === id);
    hint.textContent = level ? level.hint : "";
  };
  const seg = segmented(meta.levels.map((l) => [l.id, l.label]), meta.default_permission, async (id) => {
    const before = meta.default_permission;
    describe(id);
    try {
      const res = await agentApi.setDefault(id);
      meta.default_permission = res.default_permission || id;
      toast(`新对话默认「${meta.levels.find((l) => l.id === id).label}」`);
    } catch (e) {
      seg.set(before);
      describe(before);
      toast(`没改成：${e.message}`);
    }
  }, "新对话默认的权限档");
  describe(meta.default_permission);
  return group("新对话默认的权限档", null,
    h("div", { class: "set-row" }, h("div", { class: "label" }, "权限档", hint), seg.el),
    notes(["每段对话可以在输入框下面的权限按钮里单独改；Bot 用它自己设的那一档。",
      "「动用资金」的操作任何一档都不做：这个软件没有交易能力。"]));
}

/** 外部 AI（经 MCP 接入）要改东西时在这里等你点；对话面板上方也会出现同一条。 */
function externalGroup(view, waiting) {
  const risks = view.meta.risks || {};
  return group("外部 AI 等你批准", { hint: "外部 AI（「设置 → 外部 AI」里接入的）要调会改东西的工具；10 分钟没人点就不做。" },
    ...waiting.map((a) => {
      const allow = h("button", { class: "btn btn-primary btn-small", type: "button" }, "批准这一次");
      const deny = h("button", { class: "btn btn-quiet btn-small", type: "button" }, "拒绝");
      const decide = async (decision) => {
        allow.disabled = true;
        deny.disabled = true;
        try {
          await agentApi.decide(a.id, decision);
          toast(decision === "deny" ? "拒绝了" : "批准了这一次");
        } catch (e) {
          toast(`没做成：${e.message}`);
        }
        view.refresh();
      };
      allow.addEventListener("click", () => decide("allow"));
      deny.addEventListener("click", () => decide("deny"));
      return row(a.title || a.tool, `这一步会：${(a.risks || []).map((r) => risks[r] || r).join("、")} · ${stamp(a.created_at)}`, allow, deny);
    }));
}

/** 标签行横向排不下时（手机上九个标签），把选中的那个挪到中间；只动这一行的横向滚动，不动页面。 */
function revealTab(tabsEl) {
  const on = tabsEl.querySelector('[aria-selected="true"]');
  if (!on || tabsEl.scrollWidth <= tabsEl.clientWidth) return;
  tabsEl.scrollLeft = Math.max(0, on.offsetLeft - (tabsEl.clientWidth - on.offsetWidth) / 2);
}
