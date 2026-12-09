// 助手设置的「用量」一栏（#/agent/usage）。后端是 server/agent/usage.py（docs/tx-agent-notes.md 第 4 节）。
// 先放这个月花了多少、离上限还有多少，再按模型、按对话、按天拆开；下面是上限、币种和价格。
// 价格由你自己填（每百万 token 多少钱，按「服务 + 模型」），软件里不写任何一家的价格；没填价格的只记 token、金额空着。

import { api } from "../api.js";
import { h, icon, toast } from "../ui.js";
import { agentApi } from "./api.js";
import { busy, emptyRow, field, group, input, invalid, money, notes, openConversation, row, select, sheetForm, tokens, twoStep } from "./forms.js";

export async function usagePage(view) {
  const month = view.usageMonth || undefined;
  // 服务的名字取 AI 接口那边的预设（17 家）；取不到就直接写 id。价格按「服务 id + 模型」记
  const [u, prices, ai] = await Promise.all([agentApi.usage(month), agentApi.prices(), api.ai().catch(() => null)]);
  const svc = services(ai);
  const sections = [];
  const cur = u.currency;
  const capSet = u.cap !== null && u.cap !== undefined;

  const pick = u.months.length > 1 ? select(u.months.map((m) => [m, m.replace("-", " 年 ") + " 月"]), u.month, { "aria-label": "看哪个月" }) : null;
  if (pick) pick.addEventListener("change", () => { view.usageMonth = pick.value; view.refresh(); });
  const over = capSet && u.left !== null && u.left <= 0;
  sections.push(group(u.month.replace("-", " 年 ") + " 月", { action: pick },
    h("div", { class: "set-row ag-stats" },
      stat("花了", money(u.spent, cur), capSet ? `上限 ${money(u.cap, cur)}，${over ? "到了：新的一轮不再开始" : `还剩 ${money(u.left, cur)}`}` : "没设上限", over),
      stat("请求", `${u.requests} 次`, u.unpriced_requests ? `${u.unpriced_requests} 次没填价格，没算进花费` : "都填了价格", Boolean(u.unpriced_requests)),
      stat("输入", tokens(u.input_tokens), "token"),
      stat("输出", tokens(u.output_tokens), "token"))));

  const unpricedModels = u.by_model.filter((m) => m.unpriced);
  sections.push(group("按模型", null, ...(u.by_model.length ? [table(["模型", "请求", "输入", "输出", "花费"], u.by_model.map((m) => [
    h("span", {}, m.model, h("span", { class: "ag-dim", title: m.provider }, ` · ${svc.name(m.provider)}`)), m.requests, num(m.input_tokens), num(m.output_tokens),
    m.unpriced && m.cost === null ? h("button", { class: "text-btn", type: "button", onClick: () => editPrice(view, cur, svc, { provider: m.provider, model: m.model }) }, "填价格")
      : money(m.cost, cur)]))] : [emptyRow("这个月还没有用过模型。")])));

  if (u.by_conversation.length) {
    sections.push(group("按对话和功能", { hint: "点名字打开那段对话。" }, table(["对话", "请求", "输入", "输出", "花费"], u.by_conversation.map((c) => [
      c.conversation_id ? h("button", { class: "text-btn ag-cell-link", type: "button", title: c.title || null, onClick: () => openConversation(c.conversation_id) },
        c.title || "（没有标题）", c.purpose && c.purpose !== "对话" && c.purpose !== c.title ? h("span", { class: "ag-dim" }, ` · ${c.purpose}`) : null)
        : h("span", {}, c.purpose || "其他"),
      c.requests, num(c.input_tokens), num(c.output_tokens), money(c.cost, cur)]))));
  }
  if (u.by_day.length) {
    sections.push(group("按天", null, table(["日期", "请求", "输入", "输出", "花费"], u.by_day.map((d) => [
      d.day.slice(5), d.requests, num(d.input_tokens), num(d.output_tokens), money(d.cost, cur)]))));
  }

  sections.push(capGroup(view, u));
  sections.push(pricesGroup(view, prices, unpricedModels, svc));
  sections.push(h("div", { class: "set-group" }, h("div", { class: "panel" }, notes([
    "金额按记账那一刻的价格算好存下，以后改价格不回头改旧账；服务商没报用量的那次不记。",
    "Anthropic 格式的输入 token 包括读缓存、写缓存的部分，一律按输入价算，用了缓存时会比服务商的账单高一些。",
    "联网搜索的费用不在这里，在搜索服务商的后台看。"]))));
  return h("div", { class: "ag-tab" }, ...sections);
}

/** 表里的 token 数写全（123,456），一列里好比大小；上面的四格才用「万」。 */
function num(n) {
  return (Number(n) || 0).toLocaleString("zh-CN");
}

function services(ai) {
  const presets = (ai && ai.presets) || [];
  const byId = new Map(presets.map((p) => [p.id, p]));
  return {
    presets,
    current: ai && ai.profile ? ai.profile.provider : "",
    name: (id) => (byId.get(id) || {}).name || id,
    models: (id) => (byId.get(id) || {}).models || [],
  };
}

function stat(label, value, sub, attention = false) {
  return h("div", { class: "ag-stat" }, h("span", { class: "ag-stat-k" }, label), h("b", { class: "ag-stat-v" }, value),
    h("small", { class: attention ? "ag-attn" : null }, sub));
}

function table(head, rows) {
  return h("div", { class: "table-wrap" }, h("table", { class: "data ag-usage" },
    h("thead", {}, h("tr", {}, ...head.map((t) => h("th", {}, t)))),
    h("tbody", {}, ...rows.map((r) => h("tr", {}, ...r.map((c, i) => h("td", { class: i === 0 ? "text" : null }, c)))))));
}

function capGroup(view, u) {
  const currency = select(Object.entries(u.currencies), u.currency, { "aria-label": "币种" });
  const cap = input(u.cap ?? "", { type: "number", min: "0", step: "1", inputmode: "decimal", placeholder: "不填 = 不设上限", "aria-label": "每月上限" });
  const save = h("button", { class: "btn btn-small", type: "button" }, "保存");
  save.addEventListener("click", () => busy(save, async () => {
    const body = { currency: currency.value };
    if (cap.value === "") body.clear_cap = true;
    else {
      const v = Number(cap.value);
      if (!(v >= 0)) throw new Error("上限要填不小于 0 的数");
      body.cap = v;
    }
    await agentApi.usageSettings(body);
    toast(cap.value === "" ? "存好了，没设上限" : "存好了");
    view.refresh();
  }));
  return group("每月上限", null,
    h("div", { class: "set-row ag-inline" }, field("币种", currency), field("每月最多花", cap), save),
    notes(["按本机时间的自然月算。到了上限，新的一轮不开始，正在进行的一轮在下一次调工具之前停下，Bot 也不再叫醒；已经拿到的回答照常显示。",
      "设了上限、而现在用的模型没填价格时也不开始：算不出要花多少，就没法保证不超。",
      "价格和上限都按同一种币种填，不做换算；换币种以后记得把价格也改过来。"]));
}

function pricesGroup(view, prices, unpricedModels, svc) {
  const add = h("button", { class: "btn btn-small", type: "button", onClick: () => editPrice(view, prices.currency, svc, null) }, icon("plus"), "加一个价格");
  const rows = prices.prices.map((p) => {
    const edit = h("button", { class: "text-btn", type: "button", onClick: () => editPrice(view, prices.currency, svc, p) }, "改");
    const drop = twoStep("删除", "再点一下删除", async () => { await agentApi.dropPrice(p.provider, p.model); view.refresh(); }, "text-btn");
    return row(h("span", {}, p.model, h("span", { class: "ag-dim", title: p.provider }, ` · ${svc.name(p.provider)}`)),
      `每百万 token：输入 ${money(p.input, prices.currency)}，输出 ${money(p.output, prices.currency)}`, h("div", { class: "ag-row-acts" }, edit, drop));
  });
  const missing = unpricedModels.filter((m) => !prices.prices.some((p) => p.provider === m.provider && p.model === m.model));
  return group("价格", { action: add, hint: "每百万 token 多少钱，输入、输出分开，照服务商的价目表填。软件里不写任何一家的价格。" },
    ...(rows.length ? rows : [emptyRow(missing.length ? `还没填价格：${missing.map((m) => m.model).join("、")} 用了 ${missing.reduce((n, m) => n + m.requests, 0)} 次，花费空着。` : "还没填价格。")]));
}

function editPrice(view, currency, svc, p) {
  // 服务从 AI 接口的预设里选（不用知道 id）；模型可以直接打，也可以从这家预设的几个里挑
  const picked = p ? p.provider : svc.current || (svc.presets[0] || {}).id || "";
  const options = svc.presets.map((x) => [x.id, x.name]);
  if (picked && !options.some(([id]) => id === picked)) options.push([picked, picked]);
  const provider = options.length ? select(options, picked) : input(picked, { maxlength: "120", spellcheck: "false" });
  const listId = `ag-price-models-${Date.now()}`;
  const suggestions = h("datalist", { id: listId });
  const fillSuggestions = () => suggestions.replaceChildren(...svc.models(provider.value).map((m) => h("option", { value: m })));
  provider.addEventListener("change", fillSuggestions);
  fillSuggestions();
  const model = input(p ? p.model : "", { maxlength: "120", spellcheck: "false", list: listId, placeholder: "和「按模型」里写的一样" });
  const unit = currency === "USD" ? "美元" : "元";
  const inPrice = input(p && p.input !== undefined ? p.input : "", { type: "number", min: "0", step: "0.01", inputmode: "decimal" });
  const outPrice = input(p && p.output !== undefined ? p.output : "", { type: "number", min: "0", step: "0.01", inputmode: "decimal" });
  sheetForm(p && p.input !== undefined ? `改「${p.model}」的价格` : "加一个价格", [
    h("div", { class: "ag-form-2" }, field("服务", provider), field("模型", model)), suggestions,
    h("div", { class: "ag-form-2" }, field(`输入（${unit} / 百万 token）`, inPrice), field(`输出（${unit} / 百万 token）`, outPrice)),
  ], async () => {
    if (!provider.value.trim() || !model.value.trim()) invalid("服务和模型都要填");
    const i = Number(inPrice.value);
    const o = Number(outPrice.value);
    if (inPrice.value === "" || outPrice.value === "" || !(i >= 0) || !(o >= 0)) invalid("输入、输出的价格都要填不小于 0 的数");
    await agentApi.setPrice({ provider: provider.value.trim(), model: model.value.trim(), input: i, output: o });
    toast("存好了；以后的请求按这个价算");
    view.refresh();
    return true;
  });
}
