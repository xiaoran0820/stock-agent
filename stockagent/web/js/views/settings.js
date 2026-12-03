// 设置：外观、涨跌配色、AI 接口（接入自己的 API）、新功能和上手引导、退出登录、关于。

import { api } from "../api.js";
import { fill, h, icon, inApp, loading, pageHead, readPref, reducedMotion, scrollToSection, segmented, toast, writePref } from "../ui.js";
import { EDITION } from "../whatsnew.js";

// 密钥存在哪：电脑版存在运行它的电脑的 data 文件夹，iPhone 版存在 App 自己的存储里
const KEY_HOME = inApp ? "密钥只保存在这台 iPhone 上（看盘助手自己的存储里）" : "密钥保存在运行看盘助手的电脑上（data 文件夹）";

const LIST_ROWS = 200;       // 模型列表一次最多画多少行，再多就请用户筛选

const store = (key, value) => writePref(key, value);          // 隐私模式下可能不可写，忽略
const read = (key, fallback) => readPref(key) || fallback;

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

export class SettingsView {
  constructor(app) {
    this.app = app;
    this.el = h("section", { class: "view view-settings" });
    this.aiBox = h("div", { class: "panel" });
    this.ai = null;            // /api/ai 的结果：{ profile, presets, agent }
    this.busy = false;         // 正在测试连接
    this.dirty = false;        // 表单里有还没保存的改动
  }

  /** arg 为 "ai" 时（「从这里开始」的最后一步、助手页的「去设置里接入」）直接滚到 AI 接口。 */
  show(arg) {
    const { status } = this.app;
    const retheme = () => {
      const swap = () => { window.__applyTheme(); window.dispatchEvent(new Event("themechange")); };
      // 整页交叉淡化过去，而不是"啪"地一下全变（浏览器支持 View Transitions 才有）
      if (document.startViewTransition && !reducedMotion()) document.startViewTransition(swap);
      else swap();
    };
    const theme = segmented([["auto", "跟随系统"], ["light", "浅色"], ["dark", "深色"]], read("sa-theme", "auto"),
      (v) => { store("sa-theme", v); retheme(); }, "外观");
    const updown = segmented([["red-up", "红涨绿跌"], ["green-up", "绿涨红跌"]], read("sa-updown", "red-up"),
      (v) => { store("sa-updown", v); retheme(); }, "涨跌颜色");

    const head = pageHead({ title: "设置", gear: false });
    this.aiGroup = h("div", { class: "set-group" }, h("h2", {}, "AI 接口"), this.aiBox);
    fill(this.el,
      head.bar, head.intro,
      h("div", { class: "set-group" }, h("h2", {}, "显示"),
        h("div", { class: "panel" },
          h("div", { class: "set-row" }, h("div", { class: "label" }, "外观"), theme.el),
          h("div", { class: "set-row" }, h("div", { class: "label" }, "涨跌颜色", h("small", {}, "A 股、港股习惯红涨绿跌；美股习惯相反")), updown.el))),
      this.aiGroup,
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
    if (arg === "ai") requestAnimationFrame(() => scrollToSection(this.aiGroup));
  }

  hide() {}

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

    const syncKeyHint = () => {
      // 只有接口地址没换时，才能沿用已保存的密钥
      const target = address.value.trim() || byId.get(service.value).base_url || "-";
      const reuse = profile && profile.key_hint !== "未填写" && sameServer(target, profile.base_url);
      key.placeholder = reuse ? `已保存 ${profile.key_hint}，不换就留空` : "粘贴你的 API Key";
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
      h("p", { class: "hint" }, `${KEY_HOME}，不会显示在页面里。接入后，你的提问和工具取回的行情、新闻会发给这家服务商，费用由它向你收取。`),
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
