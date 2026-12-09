// 研究页（量化研究模块的前端）：数据仓、因子、模型、资产配置、策略回测、扫描与验证（参数扫描、滚动验证、稳健性检查）、
// 留出期、成果库、运行记录、Colab。后端是 server/research（tx-quant），接口表在 docs/tx-quant-notes.md；
// 页面归后端会话（terminal-server），记录在 docs/terminal-server-notes.md「研究页」。登记在 js/registry.js（id "quant"，要后端有
// "research" 这个功能；iPhone 版的后端没有）。约定见 docs/terminal-ui-notes.md 第 1 节。
//
// 路由：#/quant/<栏>[/<参数>]：data[/<股票池>]、factor、model、alloc、backtest、check[/sweep|walk|robust]、holdout[/<股票池>]、
// library[/<编号>]、runs[/<编号>]、colab。页内的位置都写进路由，能直接链接、刷新后还在。
// 每一栏是一个"部分"（part）：{ el, show(sub, fresh), hide(), context(), retheme() }，第一次打开时才造，切走时留着
// （回来时不重取，跑着的任务接着跟）。各栏共用：meta（说明文字都从这里取）、存下的股票池、当前选的股票池。

import { edgeFade, enter, errorBox, fill, h, pageHead, tabRow } from "../ui.js";
import { qa } from "./api.js";
import { discipline, recall, remember } from "./common.js";
import { DataPart } from "./data.js";

// 各栏的代码按需加载（第一次打开那一栏时才 import）：数据仓是入口，直接带上
const LOADERS = {
  data: async () => DataPart,
  factor: async () => (await import("./factor.js")).FactorPart,
  model: async () => (await import("./model.js")).ModelPart,
  alloc: async () => (await import("./alloc.js")).AllocPart,
  backtest: async () => (await import("./backtest.js")).BacktestPart,
  check: async () => (await import("./check.js")).CheckPart,
  holdout: async () => (await import("./holdout.js")).HoldoutPart,
  library: async () => (await import("./library.js")).LibraryPart,
  runs: async () => (await import("./runs.js")).RunsPart,
  colab: async () => (await import("./colab.js")).ColabPart,
};
const TABS = [["data", "数据仓"], ["factor", "因子"], ["model", "模型"], ["alloc", "资产配置"], ["backtest", "策略回测"],
  ["check", "扫描与验证"], ["holdout", "留出期"], ["library", "成果库"], ["runs", "运行记录"], ["colab", "Colab"]].filter(([id]) => LOADERS[id]);
const TAB_NAMES = Object.fromEntries(TABS);

export default class QuantView {
  constructor(app) {
    this.app = app;
    this.meta = null;
    this.stored = null;                    // 数据仓里存下的股票池（GET pools 的 stored）
    this.poolId = recall("pool", null);    // 当前选的股票池：各栏默认用它
    this.parts = {};
    this.current = null;
    this.tab = null;
    this.pickers = new Set();              // 各栏的股票池下拉框：池子变了一起重画
    this.seq = 0;
    this.tabs = tabRow(TABS, "data", (v) => this.app.go(`#/quant/${v}`), "研究模块里的几栏");
    edgeFade(this.tabs.el);
    this.head = pageHead({ title: "研究", tabs: this.tabs.el });
    this.body = h("div", { class: "q-body" });
    this.el = h("section", { class: "view view-quant" }, this.head.bar, this.head.intro, this.body);
  }

  /** 部分共用的东西（ctx）：meta、股票池、改面板头的状态句、上下文变了告诉外壳、在本模块里换地址。 */
  ctx(id) {
    return {
      app: this.app,
      view: this,
      meta: () => this.meta,
      stored: () => this.stored || [],
      pool: () => this.currentPool(),
      setPool: (pid) => this.setPool(pid),
      refreshPools: () => this.loadPools(),
      picker: (onChange) => this.picker(onChange),
      part: (pid) => this.parts[pid] || null,
      load: (pid) => this.ensure(pid),
      has: (pid) => Boolean(LOADERS[pid]),
      setStatus: (...parts) => { if (this.tab === id) this.head.setStatus(...parts); },
      changed: () => { if (this.tab === id) this.app.contextChanged(); },
      go: (path) => this.app.go(`#/quant/${path}`),
      isCurrent: () => this.tab === id,
    };
  }

  /** 别的栏要用这一栏的东西（扫描拿「策略回测」里填的那组当底、运行记录"拿去回测"）：还没打开过就先造出来，不显示。 */
  async ensure(pid) {
    if (this.parts[pid]) return this.parts[pid];
    if (!LOADERS[pid]) return null;
    const Part = await LOADERS[pid]();
    this.parts[pid] = this.parts[pid] || new Part(this.ctx(pid));
    return this.parts[pid];
  }

  currentPool() {
    const list = this.stored || [];
    return list.find((p) => p.id === this.poolId) || list[0] || null;
  }

  setPool(pid) {
    if (!pid || pid === this.poolId) return;
    this.poolId = pid;
    remember("pool", pid);
    for (const p of this.pickers) p.sync();
  }

  /** 股票池的下拉框（只列存下了数据的池）。返回 {el, value(), sync()}；换了池子调 onChange(id)，也改成各栏共用的当前池。 */
  picker(onChange) {
    const el = h("select", { class: "select q-pool-select", "aria-label": "股票池" });
    const sync = () => {
      const list = this.stored || [];
      const cur = this.currentPool();
      fill(el, ...list.map((p) => h("option", { value: p.id }, `${p.name}（${p.stored}/${p.members} 只）`)));
      if (!list.length) el.append(h("option", { value: "" }, "还没有存下的股票池"));
      el.disabled = !list.length;
      if (cur) el.value = cur.id;
    };
    el.addEventListener("change", () => {
      this.setPool(el.value);
      if (onChange) onChange(el.value);
    });
    const handle = { el, value: () => el.value || (this.currentPool() || {}).id || "", sync };
    this.pickers.add(handle);
    sync();
    return handle;
  }

  async loadMeta() {
    if (this.meta) return this.meta;
    this.meta = await qa.meta();
    fill(this.head.intro, discipline(this.meta));
    return this.meta;
  }

  async loadPools() {
    const res = await qa.pools();
    this.stored = res.stored || [];
    if (!this.currentPool() || this.currentPool().id !== this.poolId) {
      const cur = this.currentPool();
      if (cur) this.poolId = cur.id;
    }
    for (const p of this.pickers) p.sync();
    return this.stored;
  }

  async show(arg, fresh) {
    const [first = "", ...rest] = (arg || "").split("/");
    const tab = LOADERS[first] ? first : "data";
    const sub = rest.join("/") || null;
    const seq = (this.seq += 1);
    this.tabs.set(tab);
    if (!this.meta) {
      fill(this.body, h("div", { class: "q-loading" }, h("span", { class: "spinner" }), "正在读研究模块的说明……"));
      try {
        await Promise.all([this.loadMeta(), this.loadPools()]);
      } catch (e) {
        if (seq !== this.seq) return;
        fill(this.body, errorBox(`研究模块没有回应：${e.message}`, () => this.show(arg, fresh)));
        return;
      }
      if (seq !== this.seq) return;
    }
    let part = this.parts[tab];
    if (!part) {
      try {
        const Part = await LOADERS[tab]();
        if (seq !== this.seq) return;
        part = this.parts[tab] || new Part(this.ctx(tab));
        this.parts[tab] = part;
      } catch (e) {
        if (seq !== this.seq) return;
        fill(this.body, errorBox(`这一栏的页面没载进来：${e.message}`, () => this.show(arg, fresh)));
        return;
      }
    }
    if (this.current !== part) {
      if (this.current && this.current.hide) this.current.hide();
      this.current = part;
      this.tab = tab;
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
    if (!this.current) return null;
    const own = this.current.context ? this.current.context() : null;
    if (own) return own;
    const label = `研究 · ${TAB_NAMES[this.tab] || ""}`;
    return { label, text: `${label}（量化研究模块：只按写明的规则在历史数据上算，不下单）` };
  }

  retheme() {
    for (const p of Object.values(this.parts)) if (p.retheme) p.retheme();
  }
}
