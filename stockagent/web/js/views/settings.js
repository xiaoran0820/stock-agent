// 设置：外观、涨跌配色、AI 接口（接入自己的 API）、新功能和上手引导、退出登录、关于。

import { api } from "../api.js";
import { copyText, fill, fmtAgo, h, icon, inApp, loading, pageHead, scrollToSection, segmented, toast } from "../ui.js";
import { EDITION } from "../whatsnew.js";
import { overrides, SCOPED } from "../workspace/settings.js";

// 密钥存在哪：电脑版存在运行它的电脑的 data 文件夹，iPhone 版存在 App 自己的存储里
const KEY_HOME = inApp ? "密钥只保存在这台 iPhone 上（看盘助手自己的存储里）" : "密钥保存在运行看盘助手的电脑上（data 文件夹）";

const LIST_ROWS = 200;       // 模型列表一次最多画多少行，再多就请用户筛选
const CALL_ROWS = 20;        // 外部 AI：最近的调用列几条
// 工具的副作用标签的中文名：和后端 server/agent_api/catalog.py 的 EFFECT_NAMES 一样（/api/tools 只给英文标签）
const EFFECT_NAMES = { read: "只读", write: "改数据", delete: "删数据", code: "跑代码", external: "往外发送", funds: "动用资金" };
const ACCESS_NAMES = { open: "外部 AI 直接能调", approval: "调用前要批准", closed: "不对外" };


function fmtSaved(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** 两个接口地址是不是同一个服务器（已保存的密钥只对原来的服务器有效）。 */
function sameServer(a, b) {
  try {
    const full = (u) => new URL(u.includes("://") ? u : `https://${u}`);
    return full(a).origin === full(b).origin;
  } catch (e) {
    return false;
  }
}

/** 本机或局域网里的地址：后端 `aiprofile.is_local_host` 对这类地址允许不填密钥（本机的模型服务一般不检查），这里只拿来换密钥框的
 *  占位字。只认后端也认的那几种（localhost、不带点的主机名、.local 这类后缀、回环 / 私有 / 链路本地的 IP），比后端窄不比它宽：
 *  页面说"可以不填"的，后端一定放行；能不能存仍由后端判断。 */
function localServer(u) {
  let host;
  try {
    host = new URL(u.includes("://") ? u : `https://${u}`).hostname;
  } catch (e) {
    return false;
  }
  host = host.replace(/^\[|\]$/g, "").toLowerCase().replace(/\.$/, "");
  if (!host) return false;
  if (host === "localhost" || /^[a-z0-9]([a-z0-9-]*[a-z0-9])?$/.test(host)) return true;     // 不带点的主机名只在本地网络里能解析
  if ([".localhost", ".local", ".lan", ".internal", ".home.arpa"].some((end) => host.endsWith(end))) return true;
  const v4 = host.match(/^(\d{1,3})\.(\d{1,3})\.\d{1,3}\.\d{1,3}$/);
  if (v4) {
    const [a, b] = [Number(v4[1]), Number(v4[2])];
    return a === 127 || a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 169 && b === 254);
  }
  return host.includes(":") && (host === "::1" || /^f[cd][0-9a-f]{0,2}:/.test(host) || /^fe[89ab][0-9a-f]?:/.test(host));
}

/** 「助手」一组：tx-agent 的「助手设置」页（#/agent/<栏>，registry 里 nav: false，不进导航）每栏一行。名字和那一页的标签一样
 *  （web/js/agent/view.js 的 TABS，那边改了这里跟着改）；小字照那一栏里分的几块写，现状不在这里重复（概况那栏的「各项」有）。 */
const AGENT_TABS = [
  ["", "概况", "接没接上、各栏的现状、新对话默认的权限档"],
  ["bots", "Bot", "定时或图表警报触发时醒来做事，还有群组"],
  ["tasks", "定时任务", "到点调只读工具、把结果发到渠道，不用模型"],
  ["notify", "通知", "渠道、订阅（什么事发到哪）、发送记录"],
  ["memory", "个性化", "称呼和风格、记忆"],
  ["knowledge", "知识库", "文件夹和文档，助手按关键词在里面查"],
  ["skills", "技能", "把常做的事写成几步，打「/名字」照着做"],
  ["search", "联网搜索", "接哪家搜索服务、搜索记录"],
  ["usage", "用量", "每月的请求、token 和花费，每月上限、价格"],
];

export class SettingsView {
  constructor(app) {
    this.app = app;
    this.el = h("section", { class: "view view-settings" });
    this.aiBox = h("div", { class: "panel" });
    this.ai = null;            // /api/ai 的结果：{ profile, presets, agent }
    this.busy = false;         // 正在测试连接
    this.dirty = false;        // 表单里有还没保存的改动
    // 显示（外观、涨跌颜色）：宽屏用着工作区时分全局、这个工作区两层，标题右边选改哪一层。这一组的节点一直留着、
    // 原地更新（分段选择的滑块才滑得起来），别处改了（命令面板、换工作区、保存、跨过 900）由 main.js 发 lookchange
    this.scope = "global";
    this.lookRows = {};
    this.lookScope = segmented([["global", "全局"], ["workspace", "这个工作区"]], "global",
      (v) => { this.scope = v; this.renderLook(); }, "改哪一层的设置");
    this.lookPanel = h("div", { class: "panel" });
    this.lookFoot = h("div", { class: "set-after", hidden: true });
    this.lookGroup = h("div", { class: "set-group set-look" },
      h("div", { class: "set-group-head" }, h("h2", {}, "显示"), this.lookScope.el), this.lookPanel, this.lookFoot);
    window.addEventListener("lookchange", () => { if (this.lookGroup.isConnected) this.renderLook(); });
    // 需要处理：没能启动的模块，只在有的时候出现（main.js 问过 /api/modules 以后发 modulestate）
    this.attnGroup = h("div", { class: "set-group set-attention", hidden: true });
    this.attnOpen = false;
    window.addEventListener("modulestate", () => { if (this.attnGroup.isConnected) this.renderAttention(); });
  }

  /** arg 为 "ai" 时（「从这里开始」的最后一步、助手页的「去设置里接入」）直接滚到 AI 接口；为 "look" 时（工作区菜单的
   *  「显示设置」）滚到显示，改的是这个工作区的。 */
  show(arg) {
    const { status } = this.app;
    // 每次打开从全局开始（Talyx 的设置也是），从工作区菜单来的除外
    this.scope = arg === "look" && this.app.look.workspace() ? "workspace" : "global";
    this.renderLook();
    this.attnOpen = false;
    this.renderAttention();
    if (this.app.refreshBackends) this.app.refreshBackends();         // 打开设置时再问一次，问到了会发 modulestate

    const head = pageHead({ title: "设置" });
    this.aiGroup = h("div", { class: "set-group" }, h("h2", {}, "AI 接口"), this.aiBox);
    // 外部 AI：只在后端有工具接口（features 里有 tools）时出现，iPhone 版的后端没有
    this.toolsBox = h("div", { class: "set-tools" });
    this.toolsGroup = this.app.has("tools") ? h("div", { class: "set-group" }, h("h2", {}, "外部 AI"), this.toolsBox) : null;
    // 助手：接在「AI 接口」后面（先接上接口，再定助手做什么）；后端没有 agent 这个功能（iPhone 版）时不出现
    const agentGroup = this.app.has("agent") ? h("div", { class: "set-group set-agent" }, h("h2", {}, "助手"),
      h("div", { class: "panel" }, ...AGENT_TABS.map(([tab, label, what]) =>
        h("a", { class: "set-row set-link", href: tab ? `#/agent/${tab}` : "#/agent" },
          h("div", { class: "label" }, label, h("small", {}, what)), icon("forward"))))) : null;
    fill(this.el,
      head.bar, head.intro,
      this.attnGroup,
      this.lookGroup,
      this.aiGroup,
      agentGroup,
      this.toolsGroup,
      h("div", { class: "set-group" }, h("h2", {}, "上手与更新"),
        h("div", { class: "panel" },
          h("a", { class: "set-row set-link", href: "#/whatsnew" },
            h("div", { class: "label" }, "新功能", h("small", {}, `${EDITION.season} · ${EDITION.name}`)),
            h("i", { class: "dot", "aria-hidden": "true" }), icon("forward")),
          h("div", { class: "set-row" },
            h("div", { class: "label" }, "从这里开始", h("small", {}, "行情页顶上的几步上手引导：加一只自选股、回测一个策略、接入助手")),
            h("button", { class: "btn btn-line btn-small", type: "button",
              onClick: () => { this.app.guide.reset(); this.app.go("#/market"); } }, "重新看一遍")))),
      status.auth_required ? h("div", { class: "set-group" }, h("h2", {}, "访问"),
        h("div", { class: "panel" }, h("div", { class: "set-row" }, h("div", { class: "label" }, "这台设备已登录"),
          h("button", { class: "btn btn-line btn-small", type: "button", onClick: async () => {
            try { await api.logout(); location.reload(); } catch (e) { toast(e.message); }
          } }, "退出登录")))) : null,
      h("div", { class: "set-group" }, h("h2", {}, "关于"),
        h("div", { class: "panel about" },
          h("p", {}, `看盘助手 ${status.version}。行情、K 线和新闻来自腾讯财经、东方财富、财联社等公开数据源，可能有延迟或差错，请以交易所和券商数据为准。`),
          h("p", {}, "这是一个研究工具：回测基于历史数据和简化的成交假设，AI 的分析可能出错。它不提供投资建议，也没有任何下单能力，买卖决定请自己做。"),
          // 图表库要求的署名（NOTICE 原文 + 官网链接）。图上不放它的 logo，所以放在这里，见 charts.js 的 attributionLogo
          h("p", {}, "图表使用 TradingView Lightweight Charts™（Copyright (c) 2025 TradingView, Inc.，Apache License 2.0），",
            h("a", { href: "https://www.tradingview.com/", target: "_blank", rel: "noopener noreferrer" }, "www.tradingview.com"), "。"))));
    this.loadAi();
    this.loadTools();
    if (arg === "ai") requestAnimationFrame(() => scrollToSection(this.aiGroup));
    if (arg === "look") requestAnimationFrame(() => scrollToSection(this.lookGroup));
    if (arg === "tools" && this.toolsGroup) requestAnimationFrame(() => scrollToSection(this.toolsGroup));
  }

  hide() {}

  // ------------------------------------------------------------ 需要处理 ----
  /** 没能启动的模块。照 Talyx 设置首页的 Needs attention：只在有的时候出现，先列一条，「还有 N 个」展开。
   *  说法和模块页里的一样（main.js 的 brokenView：「…」没能启动、原因、重启一次服务试试）。自带的模块能做的只有重启服务，
   *  这里给「复制原因」好告诉开发者；从文件装的去「运行环境 → 模块」（tx-runtime 的页面）重新加载、停用或卸载。 */
  renderAttention() {
    const items = this.app.attention ? this.app.attention() : [];
    // 重画会换掉里面的按钮：焦点在这一组里时（展开、收起，或者后台又问了一次），画完放回同一个模块的同一个按钮上，
    // 不然只用键盘的人会被甩回页面开头
    const was = this.attnGroup.contains(document.activeElement) ? document.activeElement : null;
    const back = was ? { module: was.closest("[data-module]")?.dataset.module, toggle: was.hasAttribute("aria-expanded") } : null;
    this.attnGroup.hidden = !items.length;
    if (!items.length) {
      this.attnGroup.replaceChildren();
      return;
    }
    const reason = (m) => (m.error ? `原因：${m.error}` : "原因没有记下来");
    const row = (m, i) => h("div", { class: "set-row set-row-stack", dataset: { module: m.id } },
      h("i", { class: "mod-warn", "aria-hidden": "true" }),
      h("div", { class: "label" }, `「${m.name}」没能启动`, h("small", {}, reason(m)),
        m.builtin ? h("small", {}, "重启一次服务试试；还是这样的话，把原因告诉开发者。") : null),
      m.builtin
        ? h("button", { class: "btn btn-line btn-small", type: "button",
          onClick: () => copyText(`看盘助手 ${this.app.status.version}：「${m.name}」（${m.id}）没能启动。${reason(m)}`, "已复制原因") }, "复制原因")
        : h("a", { class: "btn btn-line btn-small", href: "#/runtime/modules" }, "去处理"),
      i === 0 && items.length > 1
        ? h("button", { class: "btn btn-quiet btn-small", type: "button", "aria-expanded": String(this.attnOpen),
          onClick: () => { this.attnOpen = !this.attnOpen; this.renderAttention(); } },
        this.attnOpen ? "收起" : `还有 ${items.length - 1} 个`)
        : null);
    fill(this.attnGroup, h("h2", {}, "需要处理"),
      h("div", { class: "panel" }, ...(this.attnOpen ? items : items.slice(0, 1)).map(row)));
    if (back) {
      const rowEl = [...this.attnGroup.querySelectorAll("[data-module]")].find((r) => r.dataset.module === back.module);
      const target = (back.toggle && this.attnGroup.querySelector("[aria-expanded]"))
        || (rowEl && rowEl.querySelector("a, button:not([aria-expanded])")) || this.attnGroup.querySelector("a, button");
      if (target) target.focus({ preventScroll: true });
    }
  }

  // ---------------------------------------------------------------- 显示 ----
  /** 外观、涨跌颜色。宽屏用着工作区时分两层，照 Talyx 的设置（Apache-2.0，web/src/shell/DeclaredSettings.tsx）：
   *  「这个工作区」里每一项要么跟随全局，要么是它自己的值，旁边一个「恢复为全局」。比它多一条：在「全局」里，
   *  这个工作区单独设了的那一项也标出来（不然改了全局、眼前却不变，像是没生效），同样能一下恢复。
   *  窄屏一页一页地显示时没有工作区，只有全局的，不出现选哪一层。 */
  renderLook() {
    const look = this.app.look;
    const ws = look.workspace();
    const scope = ws ? this.scope : "global";
    this.lookScope.el.hidden = !ws;
    this.lookScope.set(scope);
    for (const [key, spec] of Object.entries(SCOPED)) {
      const own = Boolean(ws) && overrides(key, ws.settings);
      const value = look.value(key, scope === "global" ? "global" : undefined);
      let r = this.lookRows[key];
      if (!r) {
        r = { seg: segmented(spec.values.map((v) => [v, spec.names[v]]), value,
          (v) => look.set(key, v, look.workspace() ? this.scope : "global"), spec.label) };
        r.note = h("small", {});
        r.reset = h("button", { class: "btn btn-quiet btn-small", type: "button", onClick: () => look.clear(key) }, "恢复为全局");
        r.row = h("div", { class: "set-row", dataset: { setting: key } }, h("div", { class: "label" }, spec.label, r.note), r.reset, r.seg.el);
        this.lookRows[key] = r;
        this.lookPanel.append(r.row);
      } else r.seg.set(value);
      const hint = spec.hint || "";
      r.note.textContent = scope === "workspace" ? (own ? hint : "跟随全局")
        : own ? `工作区「${ws.name}」单独设成了${spec.names[ws.settings[key]]}，在那里以它为准` : hint;
      r.note.hidden = !r.note.textContent;
      r.reset.hidden = !own;
      r.row.dataset.source = own ? "workspace" : "global";
    }
    // 「这个工作区」：说清只改它、要保存；有没保存的改动时就在这儿给一个保存
    const foot = ws && scope === "workspace";
    this.lookFoot.hidden = !foot;
    if (foot) {
      fill(this.lookFoot,
        h("p", { class: "hint" }, `只改工作区「${ws.name}」。和面板的改动一样，保存以后才会留下。`),
        ws.dirty ? h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => look.save() }, "保存工作区") : null);
    }
  }

  // ------------------------------------------------------------ 外部 AI ----
  /** 外部 AI（终端版方案 5.8）：先是怎么接（MCP 地址、接入命令），再是最近谁调了什么，最后是工具目录（收起来）。只读。 */
  async loadTools() {
    if (!this.toolsGroup) return;
    const mine = (this.toolsSeq = (this.toolsSeq || 0) + 1);
    if (!this.toolsBox.firstChild) fill(this.toolsBox, h("div", { class: "panel" }, h("div", { class: "set-row" }, loading("读取工具目录"))));
    let cat;
    let calls;
    try {
      [cat, calls] = await Promise.all([api.tools(), api.calls(CALL_ROWS).catch((e) => ({ error: e.message }))]);
    } catch (e) {
      if (mine !== this.toolsSeq) return;
      fill(this.toolsBox, h("div", { class: "panel" }, h("div", { class: "set-row" },
        h("div", { class: "label" }, "工具目录没取到", h("small", {}, e.message)),
        h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => this.loadTools() }, "重试"))));
      return;
    }
    if (mine !== this.toolsSeq) return;
    this.renderTools(cat, calls);
  }

  renderTools(cat, calls) {
    const mcp = cat.mcp || {};
    const tools = cat.tools || [];
    const byName = new Map(tools.map((t) => [t.name, t]));
    // mcp：open = 外部 AI 直接能调（只读的）；approval = 列出来，调用前要批准；closed = 不对外（动用资金的）
    const access = (t) => (t.mcp === true ? "open" : t.mcp || "closed");
    const open = tools.filter((t) => access(t) === "open").length;
    const gated = tools.filter((t) => access(t) === "approval").length;
    const closed = tools.length - open - gated;
    const copy = (text, what) => h("button", { class: "icon-btn", type: "button", "aria-label": `复制${what}`, title: `复制${what}`,
      onClick: () => copyText(text, `已复制${what}`) }, icon("copy"));
    const connect = h("div", { class: "panel" },
      h("div", { class: "set-row" },
        h("div", { class: "label" }, "MCP 地址", h("small", {}, `支持 MCP 的程序（比如 Claude Code）连这个地址：只读的 ${open} 个工具直接能调`
          + `${gated ? `，会改东西的 ${gated} 个调用前要你批准` : ""}`)),
        h("div", { class: "set-copy" }, h("code", {}, mcp.url || ""), copy(mcp.url || "", "地址"))),
      h("div", { class: "set-row set-row-stack" },
        h("div", { class: "label" }, "接入 Claude Code", h("small", {}, mcp.auth === "bearer"
          ? "在终端里运行一次。先把命令里的「<你的访问口令>」换成这台设备的访问口令"
          : "在终端里运行一次")),
        h("div", { class: "set-copy set-cmd" }, h("code", {}, mcp.command || ""), copy(mcp.command || "", "命令"))),
      (mcp.notes || []).length ? h("ul", { class: "set-notes" }, ...mcp.notes.map((t) => h("li", {}, t))) : null);
    const list = calls && Array.isArray(calls.calls) ? calls.calls : [];
    const recent = h("div", { class: "panel" },
      h("div", { class: "set-row" },
        h("div", { class: "label" }, "最近的调用", h("small", {}, `助手和外部 AI 每调用一次工具记一条，留 ${(calls && calls.retention_days) || 30} 天`)),
        h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => this.loadTools() }, "刷新")),
      calls && calls.error ? h("p", { class: "set-empty" }, `调用记录没取到：${calls.error}`)
        : list.length ? h("ul", { class: "call-list" }, ...list.map((c) => callRow(c, byName)))
          : h("p", { class: "set-empty" }, "还没有调用。"));
    const catalog = h("details", { class: "panel set-catalog" },
      h("summary", { class: "set-row" }, h("div", { class: "label" }, "工具目录",
        h("small", {}, `${tools.length} 个工具：外部 AI 直接能调 ${open} 个，调用前要批准 ${gated} 个${closed ? `，不对外 ${closed} 个` : ""}；`
          + `每个回答最多 ${cat.limit_chars} 字符，超了会报错`))),
      h("ul", { class: "tool-list" }, ...tools.map((t) => h("li", {},
        h("div", { class: "tool-top" }, h("b", {}, t.title || t.name), t.title && t.title !== t.name ? h("code", {}, t.name) : null,
          ...(t.effects || []).map((e) => h("span", { class: "tag" }, EFFECT_NAMES[e] || e)),
          t.undoable && access(t) !== "open" ? h("span", { class: "tag" }, "能撤销") : null,
          h("span", { class: `tag ${{ open: "tag-ok", approval: "tag-watch" }[access(t)] || ""}` }, ACCESS_NAMES[access(t)])),
        t.description ? h("p", { title: t.description }, t.description) : null))));
    fill(this.toolsBox, connect, recent, catalog);
  }

  // ------------------------------------------------------------ AI 接口 ----
  async loadAi() {
    if (this.busy || this.dirty) return;        // 别把用户填到一半的表单冲掉
    if (!this.ai) fill(this.aiBox, h("div", { class: "set-row" }, loading("读取接口设置")));
    try {
      this.ai = await api.ai();
      this.app.setAgent(this.ai.agent);
      this.renderAi();
    } catch (e) {
      fill(this.aiBox, h("div", { class: "set-row" }, h("div", { class: "label" }, "读取接口设置失败", h("small", {}, e.message)),
        h("button", { class: "btn btn-line btn-small", type: "button", onClick: () => this.loadAi() }, "重试")));
    }
  }

  statusRow() {
    const { agent, profile } = this.ai;
    let state = "未接入";
    let detail = "助手对话是关闭的。行情、回测、快讯不需要接入模型，照常可用。";
    if (agent.mode === "demo") {
      state = "演示模式";
      detail = "没有连接大模型，回复由固定脚本生成。要接入真实的模型，先去掉 .env 里的 STOCKAGENT_FAKE_BRAIN 再重启。";
    } else if (agent.mode === "custom" && profile) {
      state = `已接入 · ${profile.provider_name}`;
      detail = `模型 ${profile.model}，密钥 ${profile.key_hint}，${fmtSaved(profile.saved_at)} 保存。请求发往 ${profile.base_url}`;
    } else if (agent.mode === "managed") {
      state = "已接入 · Claude Managed Agents";
      const budget = this.app.status.session_budget_usd;
      detail = `由项目的 .env 配置${budget > 0 ? `，单个对话花费上限 ${budget} 美元` : ""}。在下面填写自己的 API 后，会改用你填的接口。`;
    } else if (agent.managed_missing) {
      detail += ` .env 里配置过 Claude Managed Agents，但现在${agent.managed_missing.includes("credentials") ? "缺少 Anthropic 凭据" : "缺少 agent"}。`;
    }
    return h("div", { class: "set-row" },
      h("div", { class: "label" }, "状态", h("small", {}, detail)),
      h("span", { class: "state", dataset: { on: String(agent.ready) } }, state));
  }

  renderAi() {
    const { agent, profile, presets } = this.ai;
    this.dirty = false;
    const byId = new Map(presets.map((p) => [p.id, p]));
    const ignored = agent.ignored_env || [];

    const service = h("select", { class: "select", name: "provider" },
      ...presets.map((p) => h("option", { value: p.id }, p.name)));
    const address = h("input", { class: "input", name: "base_url", type: "text", inputmode: "url", autocomplete: "off",
      autocapitalize: "off", autocorrect: "off", spellcheck: "false" });
    const key = h("input", { class: "input", name: "api_key", type: "password", autocomplete: "off",
      autocapitalize: "off", autocorrect: "off", spellcheck: "false" });
    const model = h("input", { class: "input", id: "ai-model", name: "model", type: "text", autocomplete: "off",
      autocapitalize: "off", autocorrect: "off", spellcheck: "false" });
    const models = h("div", { class: "chips", role: "group", "aria-label": "常用模型" });
    // 从服务商读到的模型列表 { ids, note }。它只对读取时填的那个服务和地址有效，这两样一变就作废
    let listed = null;
    let listRun = 0;           // 每次读取（或作废）加一：晚到的旧结果对不上号，直接丢掉
    const listBtn = h("button", { class: "text-btn", type: "button" }, "读取模型列表");
    const listMsg = h("div", { class: "form-msg", role: "alert" });
    const listCap = h("div", { class: "cap" });
    const listFilter = h("input", { class: "input", type: "text", enterkeyhint: "done", placeholder: "筛选，例如 flash",
      autocomplete: "off", autocapitalize: "off", autocorrect: "off", spellcheck: "false", "aria-label": "筛选模型",
      onKeydown: (e) => { if (e.key === "Enter") e.preventDefault(); } });      // 回车不要触发"保存并测试连接"
    const listRows = h("div", { class: "model-opts", role: "group", "aria-label": "服务商提供的模型" });
    const listBox = h("div", { class: "model-list", hidden: true }, listCap, listFilter, listRows);
    const serviceHint = h("small", { class: "hint" });
    const addressHint = h("small", { class: "hint" });
    // "其他服务"没有固定的接口格式，由用户选；有预设的服务用预设的
    let format = profile && profile.provider === "other" ? profile.format : "openai";
    const formatPick = segmented([["openai", "OpenAI 兼容"], ["anthropic", "Anthropic"]], format,
      (v) => { format = v; this.dirty = true; dropList(); }, "接口格式");
    const formatField = h("div", { class: "field" }, h("span", {}, "接口格式"), formatPick.el,
      h("small", { class: "hint" }, "服务商文档里一般会写。拿不准就选 OpenAI 兼容，大多数服务都是这种。"));
    const message = h("div", { class: "form-msg", role: "alert" });
    const save = h("button", { class: "btn btn-primary", type: "submit" }, "保存并测试连接");

    const sendNote = h("p", { class: "hint" });
    const syncKeyHint = () => {
      // 只有接口地址没换时，才能沿用已保存的密钥
      const target = address.value.trim() || byId.get(service.value).base_url || "-";
      const reuse = profile && profile.key_hint !== "未填写" && sameServer(target, profile.base_url);
      const local = localServer(target);
      key.placeholder = reuse ? `已保存 ${profile.key_hint}，不换就留空`
        : local ? "本机或局域网的服务一般不用填" : "粘贴你的 API Key";
      // 本机、局域网里的模型：只说软件自己做的事（只发给这个地址）。那个地址上的程序会不会再转给云上的模型，软件管不着，不替它打包票
      sendNote.textContent = local
        ? `${KEY_HOME}，不会显示在页面里。接入后，你的提问和工具取回的行情、新闻只发给这个地址，不会另外发给别处。`
        : `${KEY_HOME}，不会显示在页面里。接入后，你的提问和工具取回的行情、新闻会发给这家服务商，费用由它向你收取。`;
    };
    const syncModels = () => {
      for (const b of models.children) b.setAttribute("aria-pressed", String(b.dataset.value === model.value.trim()));
      drawList();
    };
    const pick = (name) => { model.value = name; this.dirty = true; syncModels(); };

    const drawList = () => {
      if (!listed) return;
      const current = model.value.trim();
      const word = listFilter.value.trim();
      const hits = word ? listed.ids.filter((id) => id.toLowerCase().includes(word.toLowerCase())) : listed.ids;
      const shown = hits.slice(0, LIST_ROWS);
      fill(listCap, `读到 ${listed.ids.length} 个模型${listed.note ? `（${listed.note}）` : ""}，点一下就填进上面。`,
        current && !listed.ids.includes(current) ? h("span", { class: "miss" }, `现在填的 ${current} 不在这份列表里。`) : null);
      fill(listRows,
        shown.map((id) => h("button", { class: "model-opt", type: "button", "aria-pressed": String(id === current),
          onClick: () => {
            pick(id);                                       // 会重画这些行，原来那个按钮就不在了：把焦点交给新的那一行
            const now = listRows.querySelector('.model-opt[aria-pressed="true"]');
            if (now) now.focus({ preventScroll: true });
          } }, h("span", {}, id), id === current ? icon("check") : null)),
        hits.length ? null : h("div", { class: "none" }, `没有名称里带「${word}」的模型。`),
        hits.length > shown.length
          ? h("div", { class: "none" }, `还有 ${hits.length - shown.length} 个没有显示，在上面输入几个字缩小范围。`) : null);
    };
    const setListing = (on) => {
      listBtn.disabled = on || this.busy;
      fill(listBtn, on ? [h("span", { class: "spinner" }), "正在读取"] : (listed ? "重新读取" : "读取模型列表"));
    };
    const dropList = () => {
      listRun += 1;
      listed = null;
      listBox.hidden = true;
      listMsg.textContent = "";
      setListing(false);
    };
    const loadList = async () => {
      if (this.busy) return;
      const run = (listRun += 1);
      listMsg.textContent = "";
      setListing(true);
      try {
        // 用表单里现填的内容去问，不必先保存；密钥留空时沿用已保存的（规则和保存时一样，由后端把关）
        const got = await api.aiModels({ provider: service.value, base_url: address.value.trim(), api_key: key.value.trim(),
          format: byId.get(service.value).format ? "" : format });
        if (run !== listRun) return;
        listed = { ids: got.models || [], note: got.note || "" };
        listFilter.value = "";
        listFilter.hidden = listed.ids.length <= 12;      // 就几个模型时不用筛选
        listBox.hidden = false;
        drawList();
      } catch (err) {
        if (run !== listRun) return;
        listed = null;
        listBox.hidden = true;
        listMsg.className = "form-msg error";
        listMsg.textContent = err.message;
        if (err.status === 400 && err.message.includes("API Key")) key.focus();
      }
      if (run === listRun) setListing(false);
    };
    listBtn.addEventListener("click", loadList);
    listFilter.addEventListener("input", drawList);
    const applyPreset = (keepValues) => {
      const preset = byId.get(service.value);
      if (!keepValues) {
        address.value = preset.base_url;
        model.value = preset.models[0] || "";
      }
      address.placeholder = preset.base_url || "https://…";
      model.placeholder = preset.models[0] || "照服务商文档填写模型名称";
      serviceHint.textContent = preset.note || "";
      formatField.hidden = Boolean(preset.format);
      addressHint.textContent = preset.base_url
        ? "一般不用改。密钥只会发往这个地址。"
        : "照服务商文档里的 Base URL 填。密钥只会发往这个地址。";
      fill(models, ...preset.models.map((name) => {
        const chip = h("button", { class: "chip", type: "button", onClick: () => pick(name) }, name);
        chip.dataset.value = name;
        return chip;
      }));
      models.hidden = !preset.models.length;
      syncModels();
      syncKeyHint();
    };

    if (profile && byId.has(profile.provider)) {
      service.value = profile.provider;
      address.value = profile.base_url;
      model.value = profile.model;
      applyPreset(true);
    } else {
      applyPreset(false);
    }
    service.addEventListener("change", () => { message.textContent = ""; dropList(); applyPreset(false); });
    address.addEventListener("input", () => { dropList(); syncKeyHint(); });
    model.addEventListener("input", syncModels);

    const setBusy = (on) => {
      this.busy = on;
      if (on) listRun += 1;                       // 保存期间不再接收模型列表的结果
      for (const el of form.querySelectorAll("input, select, button")) el.disabled = on;
      fill(save, on ? [h("span", { class: "spinner" }), "正在测试连接"] : "保存并测试连接");
      if (on) fill(listBtn, listed ? "重新读取" : "读取模型列表");
    };
    const fail = (text) => {
      message.className = "form-msg error";
      message.textContent = text;
    };

    const form = h("form", { class: "ai-form", novalidate: true, onInput: () => { this.dirty = true; }, onSubmit: async (e) => {
      e.preventDefault();
      if (this.busy) return;
      message.textContent = "";
      if (!model.value.trim()) { fail("请填写模型名称。"); model.focus(); return; }
      const body = { provider: service.value, base_url: address.value.trim(), model: model.value.trim(), api_key: key.value.trim(),
        format: byId.get(service.value).format ? "" : format };
      setBusy(true);
      try {
        this.ai = await api.aiSave(body);
        this.busy = false;
        this.app.setAgent(this.ai.agent);
        this.renderAi();
        toast("已接入，助手可以用了");
      } catch (err) {
        setBusy(false);
        fail(err.message);
      }
    } },
      h("label", { class: "field" }, h("span", {}, "服务"), service, serviceHint),
      formatField,
      h("label", { class: "field" }, h("span", {}, "接口地址"), address, addressHint),
      h("label", { class: "field" }, h("span", {}, "API Key"), key),
      h("div", { class: "field" },
        h("div", { class: "field-head" }, h("label", { for: "ai-model" }, "模型"), listBtn),
        model),
      models,
      listMsg,
      listBox,
      sendNote,
      message,
      h("div", { class: "actions" }, save,
        profile ? h("button", { class: "btn btn-line", type: "button", onClick: async () => {
          if (this.busy) return;
          if (!window.confirm(`断开后，助手对话会关闭，保存的密钥会从${inApp ? "这台 iPhone" : "电脑"}上删除。要断开吗？`)) return;
          setBusy(true);
          try {
            this.ai = await api.aiClear();
            this.busy = false;
            this.app.setAgent(this.ai.agent);
            this.renderAi();
            toast("已断开");
          } catch (err) {
            setBusy(false);
            fail(err.message);
          }
        } }, "断开") : null));

    fill(this.aiBox,
      this.statusRow(),
      ignored.length ? h("div", { class: "set-row" }, h("div", { class: "label" }, "未采用的环境变量",
        h("small", {}, `${ignored.join("、")}。它们是这台电脑上别的工具的模型设置，看盘助手不会使用。`))) : null,
      form);
  }
}

/** 一条调用记录：什么时候、谁（助手 / 外部 AI 和它报的名字）、哪个工具、成没成、花了多久，下面一行是摘要。 */
function callRow(c, byName) {
  const t = byName.get(c.tool);
  const ts = Date.parse(c.at) / 1000;
  const who = c.origin === "assistant" ? "助手" : `外部 AI${c.client ? ` · ${c.client}` : ""}`;
  return h("li", { class: c.ok ? "" : "is-fail" },
    h("span", { class: "call-when num", title: c.at }, Number.isFinite(ts) ? fmtAgo(ts) : ""),
    h("span", { class: "call-who" }, who),
    h("span", { class: "call-tool" }, h("b", {}, t ? t.title : c.tool), t && t.title !== c.tool ? h("code", {}, c.tool) : null),
    h("span", { class: "call-ok" }, c.ok ? "成功" : "出错"),
    h("span", { class: "call-ms num" }, Number.isFinite(c.ms) ? `${Math.round(c.ms)} ms` : ""),
    c.summary ? h("p", { class: "call-sum" }, c.summary) : null);
}
