// 盘面（docs/qfin-plan.md 3.2，后端 server/pulse）：A 股的涨停梯队、龙虎榜、资金流向。只摆已经发生的事实。
// 登记在 js/registry.js（id "pulse"，要后端有 "pulse" 这个功能）；约定见 docs/terminal-ui-notes.md 第 1 节，
// 这个模块的说明、数据从哪来、验了什么在 docs/qfin-pulse-notes.md。
//
// 路由：#/pulse/limit[/<日期>]、#/pulse/billboard[/<日期>[/<代码>]]、#/pulse/flow[/<板块>[/<代码>]]（板块 hy / hy2 / gn；
// 代码前面写 stock 表示板块不变）。页内的位置都写进路由，能直接链接、刷新后还在。
// 每一栏是一个"部分"：{ el, show(sub, fresh), hide(), context() }，第一次打开时才造，切走时留着（回来时不重取）。

import { defineTerms } from "../glossary.js";
import { enter, fill, h, pageHead, tabRow } from "../ui.js";
import { pulseApi } from "./api.js";
import { BillboardPart } from "./billboard.js";
import { FlowPart } from "./flow.js";
import { LimitPart } from "./limit.js";

const TABS = [["limit", "涨停梯队"], ["billboard", "龙虎榜"], ["flow", "资金流向"]];
const PARTS = { limit: LimitPart, billboard: BillboardPart, flow: FlowPart };

export default class PulseView {
  constructor(app) {
    this.app = app;
    this.parts = {};
    this.current = null;
    this.tab = null;
    this.metaPromise = null;
    this.tabs = tabRow(TABS, "limit", (v) => this.app.go(`#/pulse/${v}`), "盘面里的几栏");
    this.head = pageHead({ title: "盘面", tabs: this.tabs.el });
    this.body = h("div", { class: "pl-body" });
    this.el = h("section", { class: "view view-pulse" }, this.head.bar, this.head.intro, this.body);
  }

  /** 交易日、各栏的脚注、名词解释（只取一次；出错下次再取）。 */
  meta(force = false) {
    if (!this.metaPromise || force) {
      this.metaPromise = pulseApi.meta().then((m) => {
        defineTerms(Object.fromEntries(Object.entries(m.terms || {}).map(([k, v]) => [`pulse:${k}`, v])));
        return m;
      });
      this.metaPromise.catch(() => { this.metaPromise = null; });
    }
    return this.metaPromise;
  }

  /** 部分共用的东西：改面板头的状态句（只有当前那一栏能改）、上下文变了告诉外壳、在本模块里换地址。 */
  ctx(id) {
    return {
      app: this.app,
      meta: (force) => this.meta(force),
      setStatus: (...parts) => { if (this.tab === id) this.head.setStatus(...parts); },
      changed: () => { if (this.tab === id) this.app.contextChanged(); },
      go: (path) => this.app.go(`#/pulse/${path}`),
      visible: () => this.tab === id && this.el.isConnected && document.visibilityState === "visible",
      width: () => this.app.stageWidth(this.el),
    };
  }

  part(id) {
    if (!this.parts[id]) this.parts[id] = new PARTS[id](this.ctx(id));
    return this.parts[id];
  }

  show(arg, fresh) {
    const [first = "", ...rest] = (arg || "").split("/");
    const tab = PARTS[first] ? first : "limit";
    const sub = PARTS[first] ? rest.join("/") : "";
    const part = this.part(tab);
    if (this.current !== part) {
      if (this.current && this.current.hide) this.current.hide();
      this.current = part;
      this.tab = tab;
      this.tabs.set(tab);
      this.head.setStatus(null);
      fill(this.body, part.el);
      if (!fresh) enter(part.el, "view", 200);
    }
    part.show(sub, fresh);
    this.app.contextChanged();
  }

  hide() {
    if (this.current && this.current.hide) this.current.hide();
  }

  context() {
    return this.current && this.current.context ? this.current.context() : null;
  }
}
