// 7×24 财经快讯：财联社 + 东方财富，可按关键词筛选。

import { api } from "../api.js";
import { debounce, emptyState, errorBox, fill, h, pageHead, skeleton } from "../ui.js";

const KEYWORDS = ["美联储", "央行", "半导体", "人工智能", "新能源", "房地产", "港股", "美股"];

export class NewsView {
  constructor(app) {
    this.app = app;
    this.keyword = "";
    this.important = false;
    this.feed = h("div", { class: "feed" });
    this.chipEls = [];
    const chip = (label, onClick) => {
      const b = h("button", { class: "chip", type: "button", "aria-pressed": "false", onClick: () => onClick(b) }, label);
      this.chipEls.push(b);
      return b;
    };
    this.allChip = chip("全部", () => this.setFilter("", false));
    this.importantChip = chip("只看重要", () => this.setFilter("", true));
    this.input = h("input", { class: "input", type: "search", placeholder: "筛选关键词，如 降息、芯片", "aria-label": "筛选关键词",
      onInput: debounce(() => this.setFilter(this.input.value.trim(), false, true), 350) });
    this.head = pageHead({ title: "快讯", status: "财联社、东方财富的 7×24 快讯，每分钟自动更新" });
    this.el = h("section", { class: "view view-news" },
      this.head.bar, this.head.intro,
      h("div", { class: "filters" },
        h("div", { class: "chips" }, this.allChip, this.importantChip,
          ...KEYWORDS.map((k) => chip(k, () => this.setFilter(k, false)))),
        this.input),
      this.feed);
    this.paintChips();
  }

  paintChips() {
    for (const b of this.chipEls) {
      const t = b.textContent;
      const on = t === "全部" ? !this.keyword && !this.important : t === "只看重要" ? this.important : t === this.keyword;
      b.setAttribute("aria-pressed", String(on));
    }
  }

  setFilter(keyword, important, fromInput) {
    this.keyword = keyword;
    this.important = important;
    if (!fromInput) this.input.value = KEYWORDS.includes(keyword) ? "" : keyword;
    this.paintChips();
    this.load();
  }

  show() {
    if (!this.started) { this.started = true; fill(this.feed, skeleton("feed")); }
    this.load(true);
    clearInterval(this.timer);
    this.timer = setInterval(() => { if (!document.hidden && this.el.isConnected) this.load(true); }, 60000);
    if (!this.watchingVisibility) {
      this.watchingVisibility = true;
      // 页面重新露出来（手机从后台回来、电脑切回这个标签页）时马上刷一次，不等下一轮
      document.addEventListener("visibilitychange", () => { if (!document.hidden && this.el.isConnected) this.load(true); });
    }
  }

  hide() {
    clearInterval(this.timer);
  }

  /** 助手的上下文（registry.js 的约定）：筛的什么，最新的几条标题。 */
  context() {
    const label = `快讯${this.important ? " · 只看重要" : this.keyword ? ` · ${this.keyword}` : ""}`;
    const items = (this.items || []).slice(0, 6).map((it) => `${(it.time || "").slice(5, 16)} ${it.title}`);
    return { label, text: items.length ? `${label}；最新几条：${items.join("；")}` : `${label}；现在没有取到快讯` };
  }

  async load(quiet) {
    const ticket = (this.ticket = (this.ticket || 0) + 1);
    if (!quiet) this.feed.style.opacity = "0.5";
    try {
      const data = await api.marketNews(60, this.keyword || undefined, this.important);
      if (ticket !== this.ticket) return;
      this.render(data);
    } catch (e) {
      if (ticket === this.ticket && (!quiet || !this.feed.querySelector(".feed-item"))) {
        fill(this.feed, errorBox(e.message, () => this.load()));
      }
    } finally {
      this.feed.style.opacity = "";
    }
  }

  render(data) {
    this.items = data.items;
    this.app.contextChanged();
    // 筛选条件没变（自动刷新、回到这一页）时，上次没有的快讯算"新到的"，底色淡出一下；换了条件就不算
    const filter = `${this.keyword}|${this.important}`;
    const before = this.shownFilter === filter ? this.shownKeys : null;
    this.shownFilter = filter;
    this.shownKeys = new Set();
    if (!data.items.length) {
      this.head.setStatus("财联社、东方财富的 7×24 快讯，每分钟自动更新");
      fill(this.feed, this.keyword || this.important
        ? emptyState({ title: this.keyword ? `最近的快讯里没有提到「${this.keyword}」` : "最近没有标为重要的快讯",
          text: "筛选只在最近的一批快讯里找。换个关键词，或者看全部。",
          action: { label: "看全部快讯", onClick: () => this.setFilter("", false) }, primary: false })
        : emptyState({ title: "暂时没有取到快讯", text: "新闻源可能在限流或暂时连不上，过一分钟会自动再取一次。",
          action: { label: "现在重试", onClick: () => this.load() }, primary: false }));
      return;
    }
    const latest = (data.items[0].time || "").slice(11, 16);
    this.head.setStatus(`财联社、东方财富的 7×24 快讯，每分钟自动更新${latest ? ` · 最新一条 ${latest}` : ""}`);
    const open = new Set([...this.feed.querySelectorAll('.feed-item[data-open="1"]')].map((el) => el.dataset.key));
    const nodes = [];
    let day = "";
    for (const it of data.items) {
      const d = (it.time || "").slice(0, 10);
      if (d && d !== day) { day = d; nodes.push(h("div", { class: "feed-day num" }, d)); }
      const key = `${it.time}|${it.title}`;
      this.shownKeys.add(key);
      const fresh = before && !before.has(key) ? " is-new" : "";
      const summary = it.summary && it.summary !== it.title ? it.summary.replace(/^【.+?】/, "") : "";
      const item = h("article", { class: `feed-item${it.important ? " important" : ""}${fresh}`, dataset: { key, open: open.has(key) ? "1" : "0" } },
        h("time", {}, (it.time || "").slice(11, 16)),
        h("div", {}, h("h3", {}, it.title), summary ? h("p", {}, summary) : null,
          h("div", { class: "meta" }, h("span", {}, it.source), it.important ? h("span", { class: "tag" }, "重要") : null,
            summary.length > 90 ? h("button", { type: "button", onClick: (e) => {
              const openNow = item.dataset.open === "1";
              item.dataset.open = openNow ? "0" : "1";
              e.currentTarget.textContent = openNow ? "展开" : "收起";
            } }, open.has(key) ? "收起" : "展开") : null)));
      nodes.push(item);
    }
    if (data.failed_sources && data.failed_sources.length) {
      nodes.unshift(h("div", { class: "notice-box" }, "部分新闻源暂时连不上，当前显示的是其余来源的内容。"));
    }
    fill(this.feed, ...nodes);
  }
}
