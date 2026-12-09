// 工具和调用记录 ·「外部 AI 接入」：支持 MCP 的程序（比如 Claude Code）怎么连上来、连上以后能调什么、最近调了什么。
// 地址、命令、说明都取后端（GET /api/tools 的 mcp，server/agent_api/api.py 的 mcp_info），设置页「外部 AI」那一组是同一份。
// 「能调什么」按外部 AI 能不能直接调分三种，点了去工具目录、筛好；「最近的调用」列外部 AI 的最近 5 条，点了去调用记录、筛好。
// 要批准的工具由助手模块弹批准卡片（server/agent 装了批准钩子）；这台的后端没有助手模块时没有地方批准，这里直说。

import { copyText, errorBox, fill, h, icon } from "../ui.js";
import { tc } from "./api.js";
import { accessTag, clock, dayKey, fmtMs, label, panel, parseAt, shortClient, stateOf, stateText } from "./common.js";

const RECENT = 5;

export class ConnectPart {
  constructor(ctx) {
    this.ctx = ctx;
    this.seq = 0;
    this.main = h("div", { class: "tc-part" });
    this.recent = h("div", { class: "tc-recent" });
    this.el = this.main;
  }

  show() {
    this.paint();
    this.loadRecent();
  }

  refresh() { this.show(); }

  paint() {
    const cat = this.ctx.cat();
    const mcp = cat.mcp || {};
    const labels = cat.labels || {};
    const counts = {};
    for (const t of cat.tools || []) counts[t.mcp] = (counts[t.mcp] || 0) + 1;
    const copy = (text, what) => h("button", { class: "icon-btn", type: "button", "aria-label": `复制${what}`, title: `复制${what}`,
      onClick: () => copyText(text, `已复制${what}`) }, icon("copy"));
    const versions = (mcp.protocol_versions || []).join("、");

    const connect = panel({ title: "怎么连", aside: mcp.auth === "bearer" ? "这台设了访问口令：连的时候要在请求头里带上它" : "没设访问口令：只有这台电脑上的程序能连" },
      h("dl", { class: "tc-connect" },
        h("dt", {}, "MCP 地址"),
        h("dd", {}, h("div", { class: "tc-copy" }, h("code", {}, mcp.url || ""), copy(mcp.url || "", "地址"))),
        h("dt", {}, "接入 Claude Code"),
        h("dd", {},
          h("div", { class: "tc-copy" }, h("code", {}, mcp.command || ""), copy(mcp.command || "", "命令")),
          h("p", { class: "tc-dim" }, mcp.auth === "bearer"
            ? "在终端里运行一次。先把命令里的「<你的访问口令>」换成这台设备的访问口令（不要放进网址）。"
            : "在终端里运行一次。别的支持 MCP 的程序，照它自己的说明填上面的地址。")),
        versions ? h("dt", {}, "协议版本") : null,
        versions ? h("dd", { class: "num" }, versions) : null),
      (mcp.notes || []).length ? h("ul", { class: "tc-notes" }, ...mcp.notes.map((t) => h("li", {}, t))) : null);

    const kinds = (labels.access || []).filter((a) => counts[a.id]);
    const noApprover = counts.approval && !this.ctx.app.has("agent");
    const reach = panel({ title: "连上以后能调什么", aside: `一共 ${(cat.tools || []).length} 个工具，和助手用的是同一份` },
      h("ul", { class: "tc-reach" }, ...kinds.map((a) => h("li", {},
        h("div", { class: "tc-reach-head" }, accessTag(labels, a.id), h("b", { class: "num" }, `${counts[a.id]} 个`),
          h("button", { class: "text-btn", type: "button", onClick: () => this.ctx.view.goCatalog({ access: a.id }) }, "看是哪些")),
        h("p", {}, a.note)))),
      noApprover ? h("div", { class: "tc-pad" }, h("div", { class: "notice-box" },
        `这台的助手模块没有起来，没有地方批准：标着「${label(labels, "access", "approval").name}」的工具，外部 AI 现在调不了，调了一律不执行。`)) : null);

    const recentPanel = panel({ title: "外部 AI 最近的调用", tools: [
      h("button", { class: "text-btn", type: "button", onClick: () => this.ctx.view.goCalls({ origin: "external" }) }, "看全部")] },
    this.recent);

    fill(this.main, connect, reach, recentPanel);
  }

  async loadRecent() {
    const seq = (this.seq += 1);
    if (!this.recent.firstChild) fill(this.recent, h("p", { class: "tc-pad tc-dim" }, "正在取……"));
    let res;
    try {
      res = await tc.calls({ limit: RECENT, origin: "external" });
    } catch (e) {
      if (seq !== this.seq) return;
      fill(this.recent, h("div", { class: "tc-pad" }, errorBox(`没取到：${e.message}`, () => this.loadRecent())));
      return;
    }
    if (seq !== this.seq) return;
    const rows = res.calls || [];
    if (!rows.length) {
      fill(this.recent, h("p", { class: "tc-pad tc-dim" }, "还没有外部 AI 调用过。照上面连上以后，它每调一次都记在这里。"));
      return;
    }
    const labels = this.ctx.cat().labels;
    const byName = this.ctx.byName();
    const today = dayKey(new Date());
    fill(this.recent, h("ul", { class: "tc-mini" }, ...rows.map((r) => {
      const d = parseAt(r.at);
      const t = byName.get(r.tool);
      const when = d ? (dayKey(d) === today ? clock(d) : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")} ${clock(d).slice(0, 5)}`) : "";
      return h("li", { class: `is-${stateOf(r)}` },
        h("span", { class: "tc-when num" }, when),
        h("span", { class: "tc-callee" }, t ? t.title || t.name : r.tool),
        stateText(labels, stateOf(r)),
        h("span", { class: "tc-ms num" }, fmtMs(r.ms)),
        h("span", { class: "tc-sum" }, [shortClient(r.client), r.summary].filter(Boolean).join(" · ")));
    })));
  }
}
