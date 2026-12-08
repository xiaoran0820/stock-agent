// 看板（行情模块，tx-market）：总览（A 股 / 港股 / 美股 / 全球 / 加密货币）、事件日历、多个自选表、公式选股、数据源。
// 登记在 js/registry.js（id "board"，要后端有 "market" 这个功能）。约定见 docs/terminal-ui-notes.md 第 1 节，
// 这个模块自己的说明、数据从哪来、验了什么在 docs/tx-market-notes.md。原来的行情页（#/market，个股详情）不动，
// 这里各处的股票名称都链到它。
//
// 路由：#/board/<市场>（cn、hk、us、global、crypto，总览）、#/board/events[/watch[/<自选表>]]、#/board/lists[/<自选表>]、
// #/board/formula[/<记录> | /list/<自选表>]、#/board/sources。页内的位置都写进路由，能直接链接、刷新后还在。
// 每一栏是一个"部分"（part）：{ el, show(sub, fresh), hide(), context(), retheme() }，第一次打开时才造，切走时留着（回来时不重取）。

import { enter, fill, h, pageHead, tabRow } from "../ui.js";
import { EventsPart } from "./events.js";
import { FormulaPart } from "./formula.js";
import { ListsPart } from "./lists.js";
import { MARKET_IDS, OverviewPart } from "./overview.js";
import { SourcesPart } from "./sources.js";

const TABS = [["overview", "总览"], ["events", "事件"], ["lists", "自选表"], ["formula", "公式选股"], ["sources", "数据源"]];
const PARTS = { overview: OverviewPart, events: EventsPart, lists: ListsPart, formula: FormulaPart, sources: SourcesPart };

export default class BoardView {
  constructor(app) {
    this.app = app;
    this.parts = {};
    this.current = null;
    this.tab = null;
    this.tabs = tabRow(TABS, "overview", (v) => this.app.go(v === "overview" ? `#/board/${this.part("overview").market}` : `#/board/${v}`),
      "看板里的几栏");
    this.head = pageHead({ title: "看板", tabs: this.tabs.el });
    this.body = h("div", { class: "m2-body" });
    this.el = h("section", { class: "view view-board" }, this.head.bar, this.head.intro, this.body);
  }

  /** 部分共用的东西：改面板头的状态句（只有当前那一栏能改）、上下文变了告诉外壳、在本模块里换地址。 */
  ctx(id) {
    return {
      app: this.app,
      setStatus: (...parts) => { if (this.tab === id) this.head.setStatus(...parts); },
      changed: () => { if (this.tab === id) this.app.contextChanged(); },
      go: (path) => this.app.go(`#/board/${path}`),
    };
  }

  part(id) {
    if (!this.parts[id]) this.parts[id] = new PARTS[id](this.ctx(id));
    return this.parts[id];
  }

  show(arg, fresh) {
    const [first = "", ...rest] = (arg || "").split("/");
    let tab = "overview";
    let sub = rest.join("/") || null;
    if (PARTS[first] && first !== "overview") tab = first;
    else if (MARKET_IDS.includes(first)) sub = first;
    else sub = null;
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

  retheme() {
    for (const p of Object.values(this.parts)) if (p.retheme) p.retheme();
  }
}
