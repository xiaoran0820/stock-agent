// 新功能页（#/whatsnew）：这一页最像 Shopify Editions 本身——开场一句话加一个数，先列最要紧的几条，
// 再按章节列出全部，每条一句标题、两行说明、一个「去试试」。内容在 js/whatsnew.js，后端还没有的功能不列。

import { EDITION } from "../whatsnew.js";
import { fill, h, icon, pageHead, toc } from "../ui.js";

export class WhatsNewView {
  constructor(app) {
    this.app = app;
    this.el = h("section", { class: "view view-whatsnew" });
  }

  /** 这台设备上能看到的条目（needs 的功能后端还没有的藏起来）。 */
  chapters() {
    return EDITION.chapters
      .map((c) => ({ ...c, items: c.items.filter((it) => !it.needs || this.app.has(it.needs)) }))
      .filter((c) => c.items.length);
  }

  show() {
    const chapters = this.chapters();
    const all = chapters.flatMap((c) => c.items);
    const byId = new Map(all.map((it) => [it.id, it]));
    const top = EDITION.top.map((id) => byId.get(id)).filter(Boolean).slice(0, 3);
    const head = pageHead({ title: "新功能", status: `${EDITION.season} · ${EDITION.name}`,
      actions: [h("p", { class: "wn-count" }, h("span", { class: "num" }, String(all.length)), "项更新")] });

    const sections = chapters.map((c, i) => {
      const sec = h("section", { class: "wn-chapter", "aria-labelledby": `wn-${c.id}` },
        h("p", { class: "wn-num", "aria-hidden": "true" }, String(i + 1).padStart(2, "0")),
        h("h2", { id: `wn-${c.id}` }, c.title),
        h("ul", { class: "wn-items" }, ...c.items.map((it) => h("li", {},
          h("h3", {}, it.title), h("p", {}, it.text), this.tryButton(it, "btn-quiet")))));
      return [sec, c.title];
    });

    fill(this.el,
      head.bar, head.intro,
      h("div", { class: "wn-open" },
        h("p", { class: "lede" }, "策略是纪律，不是预测。", this.lede(), "有按钮的点一下就能过去试。")),
      top.length ? h("section", { class: "wn-top", "aria-labelledby": "wn-top" },
        h("h2", { id: "wn-top", class: "section-title" }, "先看这几条"),
        h("ol", {}, ...top.map((it, i) => h("li", {},
          h("span", { class: "wn-top-no", "aria-hidden": "true" }, String(i + 1).padStart(2, "0")),
          h("div", {}, h("h3", {}, it.title), h("p", {}, it.text), this.tryButton(it, "btn-line")))))) : null,
      sections.length > 1 ? toc(sections, "章节") : null,
      ...sections.map(([sec]) => sec));
    this.app.seeWhatsNew();
  }

  hide() {}

  /** 开场那句话：这一期加了什么（EDITION.lede 里后端已经有的功能），外加换了外壳、工作区和命令面板。
   *  工作区跟着后端的 workspace 功能说（iPhone 版的后端没有，手机上也用不到）。 */
  lede() {
    // 「和」后面接西文、数字开头的（Python 运行环境）留一个空格；「、」是全角标点，不用
    const and = (t) => (/^[A-Za-z0-9]/.test(t) ? `和 ${t}` : `和${t}`);
    const list = (a) => (a.length > 1 ? `${a.slice(0, -1).join("、")}${and(a[a.length - 1])}` : a[0] || "");
    const added = (EDITION.lede || []).filter(([need]) => this.app.has(need)).map(([, text]) => text);
    const shell = this.app.has("workspace") ? ["工作区", "命令面板"] : ["命令面板"];
    return `这一期${added.length ? `加了${list(added)}，` : ""}界面换成了终端式的外壳，加了${list(shell)}；`;
  }

  /** 「去试试」：带到那个功能（go），或者做一个动作（run）。没有地方可去的条目不放按钮。 */
  tryButton(it, kind) {
    if (!it.action || (!it.go && !it.run)) return null;
    const run = () => {
      if (it.run === "guide") { this.app.guide.reset(); this.app.go("#/market"); return; }
      if (it.run === "signals") { this.app.openSignals("600519.SH"); return; }
      if (it.run === "screen-custom") { this.app.openScreen({ custom: true }); return; }
      if (it.run === "screen-runs") { this.app.openScreen({ runs: true }); return; }
      if (it.run === "watch-signals") { this.app.openWatchSignals(); return; }
      if (it.run === "strategies") { this.app.backtestStrategy("chandelier", { symbol: "600519.SH", name: "贵州茅台" }); return; }
      if (it.run === "palette") { this.app.openPalette(); return; }
      if (it.run === "assist") { this.app.openAssist({ focus: true }); return; }
      this.app.go(it.go);
    };
    return h("button", { class: `btn btn-small ${kind}`, type: "button", onClick: run }, it.action, icon("forward"));
  }
}
