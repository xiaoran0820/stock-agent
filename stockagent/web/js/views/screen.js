// 选股（#/screen）：骨架。只有 /api/status 的 features 里有 "screen" 时 main.js 才会建这一页、导航里才有「选股」。
// 第二阶段按 docs/strategy-plan.md 第 6 节的接口接上：策略（重点一个 + 其余紧凑排）、股票池、结果表、选股记录和事后跟踪。
// 给人看的策略文字（说明、规则、局限）全部来自后端的 meta，这里不自己编。

import { emptyState, fill, h, pageHead } from "../ui.js";

export class ScreenView {
  constructor(app) {
    this.app = app;
    this.el = h("section", { class: "view view-screen" });
  }

  show() {
    const head = pageHead({ title: "选股", status: "按一条写清楚的规则，从股票池里挑出符合条件的股票" });
    head.intro.append(h("p", { class: "lede" }, "策略是纪律，不是预测：选出来的只是「符合这条规则」，不代表会涨。"));
    fill(this.el, head.bar, head.intro,
      h("div", { class: "panel" }, emptyState({
        title: "选股页还在做",
        text: "选股的数据和规则已经准备好，界面做好后就在这里按规则选股、看事后跟踪。",
        action: { label: "先去回测一个策略", href: "#/backtest" }, primary: false,
      })));
  }

  hide() {}
}
