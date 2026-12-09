// 助手设置的「联网搜索」一栏（#/agent/search）。后端是 server/agent/search.py（docs/tx-agent-notes.md 第 13 节）。
// 可选：用 Exa 或 Tavily，地址和密钥自己填；密钥只发往填的那台主机、不跟随跳转，换服务或换地址要重填密钥（后端把关）。
// 没有连过真实的 Exa、Tavily：后端给的说明（note）原样放在最上面。

import { fmtAgo, h, segmented, toast } from "../ui.js";
import { agentApi } from "./api.js";
import { busy, emptyRow, field, group, input, notes, row, stamp, state, twoStep } from "./forms.js";

export async function searchPage(view) {
  const data = await agentApi.search();
  const s = data.settings;
  // 「现在」和「搜索记录」两块在「试一下」之后要换成新的（试的那次也记进记录、算进本月次数）
  const parts = { now: nowGroup(data), log: logGroup(data.log) };
  const refresh = async () => {
    const fresh = await agentApi.search();
    for (const [k, el] of [["now", nowGroup(fresh)], ["log", logGroup(fresh.log)]]) { parts[k].replaceWith(el); parts[k] = el; }
  };
  const sections = [h("p", { class: "notice-box ag-notice" }, data.note), parts.now, settingsGroup(view, data)];
  if (s.key_set) sections.push(tryGroup(data, refresh));
  sections.push(parts.log);
  return h("div", { class: "ag-tab" }, ...sections);
}

function nowGroup(data) {
  const s = data.settings;
  return group("现在", null,
    row("联网搜索", s.ready ? `${s.provider_label} · 每次最多 ${s.max_results} 条 · 本月搜了 ${data.month.ok} 次${data.month.failed ? `、没成 ${data.month.failed} 次` : ""}`
      : s.key_set ? `${s.provider_label} 的密钥填过了，开关关着：助手看不到搜索工具。` : "没设置：助手看不到搜索工具，也不会往外发任何搜索词。",
    state(s.ready ? "开着" : s.key_set ? "关着" : "没设置", s.ready)));
}

function logGroup(log) {
  return group("搜索记录", { hint: "最近 20 次：谁搜的（对话、Bot、这一页的「试一下」）、搜了什么、结果。" },
    ...(log.length ? [h("div", { class: "table-wrap" }, h("table", { class: "data ag-log" },
      h("thead", {}, h("tr", {}, h("th", {}, "时间"), h("th", {}, "谁搜的"), h("th", {}, "搜什么"), h("th", {}, "结果"))),
      h("tbody", {}, ...log.slice(0, 20).map((r) => h("tr", {},
        h("td", { title: stamp(r.at) }, fmtAgo(r.at)), h("td", { class: "wrap" }, r.origin || ""), h("td", { class: "wrap" }, r.query),
        h("td", { class: `wrap${r.ok ? "" : " ag-bad"}` }, r.ok ? `${r.count} 条` : r.detail))))))]
      : [emptyRow("还没搜过。")]));
}

function settingsGroup(view, data) {
  const s = data.settings;
  let provider = s.provider || data.providers[0].id;
  const info = (id) => data.providers.find((p) => p.id === id) || data.providers[0];
  const help = h("small", { class: "ag-help" });
  const base = input(s.base_url || info(provider).base_url, { spellcheck: "false", autocomplete: "off", maxlength: "300" });
  const key = input("", { type: "password", autocomplete: "off", spellcheck: "false", maxlength: "200", "aria-label": "密钥" });
  const keyNote = h("small", { class: "ag-help" });
  const max = input(String(s.max_results || 5), { type: "number", min: "1", max: String(data.limits.max_results), step: "1", inputmode: "numeric" });
  const on = h("input", { type: "checkbox", checked: s.key_set ? s.enabled : true });
  const msg = h("p", { class: "form-msg error ag-form-msg", role: "alert", hidden: true });
  // 换了服务或地址：原来的密钥不能跟过去（它只发往填它时的那个地址），要重填
  const sync = () => {
    const p = info(provider);
    help.replaceChildren(p.help, " ", h("a", { href: p.site, target: "_blank", rel: "noopener noreferrer" }, `${p.label} 的网站`));
    const same = s.key_set && s.provider === provider && s.base_url === base.value.trim();
    key.placeholder = same ? `已经填过（${s.api_key}）；不改就留空` : "填你在它后台建的密钥";
    keyNote.textContent = s.key_set && !same ? "换了服务或接口地址，密钥要重新填：密钥只发往填它时的那个地址。" : "";
  };
  const seg = segmented(data.providers.map((p) => [p.id, p.label]), provider, (id) => {
    if (base.value.trim() === info(provider).base_url || !base.value.trim()) base.value = info(id).base_url;
    provider = id;
    sync();
  }, "搜索服务");
  base.addEventListener("input", sync);
  sync();
  const save = h("button", { class: "btn btn-primary btn-small", type: "button" }, "保存");
  save.addEventListener("click", async () => {
    msg.hidden = true;
    save.disabled = true;
    try {
      const n = Number(max.value);
      if (!Number.isInteger(n) || n < 1 || n > data.limits.max_results) throw new Error(`每次几条要填 1 到 ${data.limits.max_results} 的整数`);
      await agentApi.saveSearch({ provider, base_url: base.value.trim(), api_key: key.value.trim() || null, max_results: n, enabled: on.checked });
      toast(on.checked ? "存好了，助手可以联网搜索了" : "存好了，开关关着");
      view.refresh();
    } catch (e) {
      msg.textContent = e.message;
      msg.hidden = false;
    }
    if (save.isConnected) save.disabled = false;
  });
  const clear = s.key_set ? twoStep("清掉设置", "再点一下：清掉地址和密钥", async () => {
    await agentApi.clearSearch();
    toast("清掉了");
    view.refresh();
  }) : null;
  return group("搜索服务", null,
    h("div", { class: "set-row ag-form" },
      h("div", { class: "field ag-field" }, h("span", {}, "用哪一家"), seg.el, help),
      field("接口地址", base, "一般不用改；密钥只发往这台主机，不跟随跳转。"),
      h("div", { class: "field ag-field" }, h("span", {}, "密钥"), key, keyNote),
      field("每次最多几条", max),
      h("label", { class: "check" }, on, "开着（关了以后助手看不到搜索工具）"),
      msg, h("div", { class: "ag-actions" }, save, clear)),
    notes([data.cost_note, `每分钟最多搜 ${data.limits.per_minute} 次（软件自己限的）。只回标题、网址、日期和摘要；没有打开任意网址的工具。`]));
}

function tryGroup(data, refresh) {
  const q = input("", { type: "search", placeholder: "比如：贵州茅台 最新公告", "aria-label": "试着搜一下" });
  const go = h("button", { class: "btn btn-small", type: "button" }, "搜一下");
  const out = h("div", { class: "ag-kb-results" });
  const run = () => busy(go, async () => {
    if (!q.value.trim()) return;
    const res = await agentApi.testSearch(q.value.trim());
    out.replaceChildren(h("p", { class: `hint${res.ok ? "" : " ag-bad"}` }, res.ok ? res.detail : `没搜成：${res.detail}`),
      ...res.results.map((r) => h("div", { class: "ag-kb-hit" },
        h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer" }, r.title),
        h("span", { class: "ag-dim" }, ` · ${r.published || "没有日期"}`), h("p", {}, r.snippet))));
    refresh().catch(() => {});          // 只是把记录刷新一下；没刷成，结果照样在上面
  });
  go.addEventListener("click", run);
  q.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); run(); } });
  return group("试一下", { hint: `用存好的设置真的搜一次（会算一次 ${data.settings.provider_label} 的费用），看看通不通。` },
    h("div", { class: "set-row ag-inline" }, q, go), h("div", { class: "set-row ag-kb-out" }, out));
}
