// 「从这里开始」：第一次打开时行情页顶上的几步（方案见 docs/ui-editions-plan.md 第 6 节）。
// 不讲产品，只带你做成第一件事：每步一个按钮，点了直接带到那里并填好例子；做过的打勾；能收起、能关掉；
// 必做的几步都做完就自己收走；设置里能重新打开。后端还没有的功能（/api/status 的 features 里没有）那一步不显示。
// 状态存在本机（localStorage 的 sa-guide），存不了的时候只在这次打开期间有效，不报错。

import { api } from "./api.js";
import { collapse, fill, h, icon, readPref, toast, writePref } from "./ui.js";

const KEY = "sa-guide";
const EXAMPLE = { symbol: "600519", name: "贵州茅台" };      // 回测那一步的例子：A 股里历史数据最全的几只之一

// done(app, state)：这一步算不算做过。optional 的那步做没做都不影响"全部做完"
const STEPS = [
  { id: "watch", title: "加一只自选股", text: "搜一只你关心的股票，在它的详情里点「加自选」。以后打开行情页，它就在列表里。",
    action: "搜一只股票", run: (app) => app.findStock("宁德时代"),
    done: (app, s) => Boolean(s.done.watch) },
  // 带到自选里第一只股票（没有就用例子）的「策略信号」一栏；那一栏算出来就算做过
  { id: "signals", needs: "signals", title: "看它的策略信号", text: "几种买卖规则按已经收盘的日 K，现在各是什么状态、从哪天开始，旁边是各自的历史回测。",
    action: "看信号", run: (app) => app.openSignals(EXAMPLE.symbol + ".SH"),
    done: (app, s) => Boolean(s.done.signals) },
  // 带到选股页，股票池和策略选好（沪深300、低估值）；选出结果就算做过，以前选过的也算
  { id: "screen", needs: "screen", title: "跑一次选股", text: "按一条写清楚的规则（已经替你选好：沪深300 里的低估值股票），挑出符合条件的股票；过几天回来，看它们后来的涨跌。",
    action: "去选股", run: (app) => app.screenWith("hs300", "value"),
    done: (app, s) => Boolean(s.done.screen) },
  { id: "backtest", title: "回测一个策略", text: `拿双均线在${EXAMPLE.name}近三年的行情上试一遍，看这条规则在过去会怎样。股票和策略都已经替你选好。`,
    action: "去回测", run: (app) => app.backtestSymbol(EXAMPLE.symbol, EXAMPLE.name, "ma_cross"),
    done: (app, s) => Boolean(s.done.backtest) },
  { id: "ai", optional: true, title: "接入 AI 助手（可选）", text: "在设置里填上你自己的 API，就能用大白话问行情、让它替你回测。不接也行，别的功能照常用。",
    action: "去设置", run: (app) => app.go("#/settings/ai"),
    done: (app) => Boolean(app.status && app.status.agent && app.status.agent.ready) },
];

function load() {
  try {
    const s = JSON.parse(readPref(KEY, "null"));
    if (s && typeof s === "object") return { done: s.done && typeof s.done === "object" ? s.done : {}, folded: Boolean(s.folded), closed: Boolean(s.closed) };
  } catch (e) { /* 存的东西坏了：当成没存过 */ }
  return { done: {}, folded: false, closed: false };
}

export class Guide {
  constructor(app) {
    this.app = app;
    this.state = load();
    this.box = null;
    this.checkedHistory = false;
  }

  save() {
    writePref(KEY, JSON.stringify(this.state));
  }

  steps() {
    return STEPS.filter((s) => !s.needs || this.app.has(s.needs));
  }

  /** 必做的几步是不是都做完了。 */
  finished() {
    return this.steps().every((s) => s.optional || s.done(this.app, this.state));
  }

  /** 引导现在该不该出现在行情页上。 */
  visible() {
    return !this.state.closed && !this.finished();
  }

  /** 某一步做到了（加了自选、回测跑完……）。最后一步做完时整块收起来。 */
  done(id) {
    if (this.state.done[id]) return;
    this.state.done[id] = true;
    this.save();
    if (this.box && this.box.isConnected && this.finished()) {
      collapse(this.box.firstChild).then(() => this.render());
      toast("「从这里开始」的几步都做完了");
      return;
    }
    this.render();
  }

  /** 设置里的「重新看一遍」：清掉打过的勾，重新展开。 */
  reset() {
    this.state = { done: {}, folded: false, closed: false };
    this.save();
    this.render();
  }

  /** 接入状态等外部的东西变了：重画一下。 */
  refresh() {
    this.render();
  }

  /** 行情页把放引导的位置交给这里。第一次放的时候查一下有没有回测记录、选股记录（以前做过，那一步就算做过）。 */
  mount(box) {
    this.box = box;
    this.render();
    if (this.checkedHistory || !this.visible()) return;
    this.checkedHistory = true;
    if (!this.state.done.backtest) {
      api.artifacts().then(({ items }) => {
        if (items && items.length) this.done("backtest");
      }).catch(() => { /* 查不到就按没做过算 */ });
    }
    if (!this.state.done.screen && this.app.has("screen")) {
      api.screenRuns(1).then(({ items }) => {
        if (items && items.length) this.done("screen");
      }).catch(() => {});
    }
  }

  render() {
    const box = this.box;
    if (!box) return;
    if (!this.visible()) {
      fill(box);
      box.hidden = true;
      return;
    }
    box.hidden = false;
    const steps = this.steps();
    const required = steps.filter((s) => !s.optional);
    const count = required.filter((s) => s.done(this.app, this.state)).length;
    const folded = this.state.folded;
    const open = (s) => !s.done(this.app, this.state);
    const focusId = (steps.find((s) => !s.optional && open(s)) || steps.find(open) || {}).id;
    const fold = h("button", { class: "btn btn-quiet btn-small", type: "button", "aria-expanded": String(!folded), "aria-controls": "guide-steps",
      onClick: () => { this.state.folded = !folded; this.save(); this.render(); } }, folded ? "展开" : "收起");
    const close = h("button", { class: "icon-btn", type: "button", "aria-label": "关掉「从这里开始」", onClick: () => {
      this.state.closed = true;
      this.save();
      collapse(box.firstChild).then(() => this.render());
      toast("已关掉，在设置里可以重新打开");
    } }, icon("close"));
    fill(box, h("section", { class: "guide", "aria-labelledby": "guide-title", dataset: { folded: String(folded) } },
      h("div", { class: "guide-head" },
        h("h2", { id: "guide-title" }, "从这里开始"),
        h("span", { class: "guide-count", "aria-label": `必做的 ${required.length} 步做完了 ${count} 步` }, `${count}/${required.length}`),
        h("span", { class: "grow" }), fold, close),
      folded ? null : h("ol", { class: "guide-steps", id: "guide-steps" }, ...steps.map((s, i) => {
        const ok = s.done(this.app, this.state);
        const focus = s.id === focusId;           // 还没做的第一步展开：说明 + 主按钮；其余一步一行
        return h("li", { class: "guide-step", dataset: { step: s.id, done: String(ok), focus: String(focus) } },
          h("span", { class: "guide-no", "aria-hidden": "true" }, ok ? icon("check", { width: "2" }) : String(i + 1)),
          h("div", {}, h("h3", {}, s.title, ok ? h("span", { class: "sr-only" }, "（已完成）") : null), focus ? h("p", {}, s.text) : null),
          ok ? null : focus
            ? h("button", { class: "btn btn-primary btn-small", type: "button", onClick: () => s.run(this.app) }, s.action)
            : h("button", { class: "text-btn", type: "button", onClick: () => s.run(this.app) }, s.action, icon("forward")));
      }))));
  }
}
