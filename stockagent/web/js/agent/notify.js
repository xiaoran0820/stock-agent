// 助手设置的「通知」一栏（#/agent/notify）。后端是 server/agent/notify.py（docs/tx-agent-notes.md 第 9 节）。
// 渠道：Telegram、飞书、Discord、PushPlus、钉钉、企业微信、邮件（SMTP），每家要填的项由后端给（notify/kinds 的 fields），
// 这里照着画表单，不另写一份；带 choices 的项画成下拉框（邮件的加密方式），标了 hidden 的选项只在已经是它时才列出来。
// 密钥类的项存过以后不再回显：表单里留空 = 不改，要清掉就点「清掉」。
// 订阅：哪些事发到哪个渠道（图表警报触发了、Bot 和群组跑完了、定时任务跑完了）；发送记录：最近发了什么、发没发出去。

import { fmtAgo, h, icon, openMenu, toast } from "../ui.js";
import { agentApi } from "./api.js";
import { busy, emptyRow, field, group, input, invalid, notes, row, select, sheetForm, stamp, toggle } from "./forms.js";

const UNTESTED = "这几家的接口照各自的官方文档写，只对本机的模拟服务验证过：没有连过真的 Telegram、飞书、Discord、PushPlus、钉钉、企业微信，也没有往真的邮箱发过信。";

export async function notifyPage(view) {
  const [kinds, channels, subs, log, bots, groups, tasks] = await Promise.all([agentApi.notifyKinds(), agentApi.channels(),
    agentApi.subs(), agentApi.notifyLog(30), agentApi.bots(), agentApi.groups(), agentApi.tasks()]);
  const owners = { bot: [...bots.bots.map((b) => [b.id, `Bot「${b.name}」`]), ...groups.groups.map((g) => [g.id, `群组「${g.name}」`])],
    task: tasks.tasks.map((t) => [t.id, `「${t.name}」`]) };
  const sections = [];

  const add = h("button", { class: "btn btn-small", type: "button", "aria-haspopup": "menu" }, icon("plus"), "加一个渠道");
  add.addEventListener("click", () => openMenu(add, kinds.kinds.map((k) => ({ label: k.label, onClick: () => editChannel(view, kinds.kinds, k, null) })), "渠道的种类"));
  sections.push(group("渠道", { action: add },
    ...(channels.channels.length ? channels.channels.map((c) => channelRow(view, kinds.kinds, c))
      : [emptyRow("还没有渠道。加一个以后，Bot 能用它给你发消息，定时任务把结果发到这里，也可以订阅警报。")]),
    notes([UNTESTED, "密钥类的项（令牌、webhook 地址、邮箱的密码或授权码）只存在这台电脑上，只发往那一家的地址；存过以后页面上不再显示原文。"])));

  const addSub = h("button", { class: "btn btn-small", type: "button", disabled: !channels.channels.length,
    title: channels.channels.length ? null : "先加一个渠道", onClick: () => editSub(view, subs, channels.channels, owners, null) }, icon("plus"), "加一条订阅");
  sections.push(group("订阅", { action: addSub, hint: "哪些事发到哪个渠道。Bot 要发消息不用订阅，它自己会用渠道发。" },
    ...(subs.subscriptions.length ? subs.subscriptions.map((s) => subRow(view, subs, channels.channels, owners, s))
      : [emptyRow(channels.channels.length ? "还没有订阅。比如：图表警报一触发就发到 Telegram；定时任务没做成时提醒一下。" : "先加一个渠道。")])));

  sections.push(group("发送记录", { hint: "最近 30 条。「发出去了」是那一家的接口回了成功；PushPlus 这类送没送到还要在它自己的记录里看。" },
    ...(log.log.length ? [h("div", { class: "table-wrap" }, h("table", { class: "data ag-log" },
      h("thead", {}, h("tr", {}, h("th", {}, "时间"), h("th", {}, "渠道"), h("th", {}, "内容"), h("th", {}, "结果"))),
      h("tbody", {}, ...log.log.map((r) => h("tr", {},
        h("td", { title: stamp(r.at) }, fmtAgo(r.at)), h("td", { class: "text" }, r.channel_name),
        h("td", { class: "wrap" }, r.title || `${r.chars} 字`),
        h("td", { class: `wrap${r.ok ? "" : " ag-bad"}` }, r.ok ? "发出去了" : `没发出去：${r.detail}`))))))]
      : [emptyRow("还没发过。加好渠道以后点「试发一条」看看收不收得到。")])));
  return h("div", { class: "ag-tab" }, ...sections);
}

function channelRow(view, kinds, c) {
  const kind = kinds.find((k) => k.kind === c.kind) || { label: c.kind_label, fields: [] };
  const last = c.last ? (c.last.ok ? `最近一次 ${stamp(c.last.at)} 发出去了` : `最近一次 ${stamp(c.last.at)} 没发出去：${c.last.detail}`) : "还没发过";
  const test = h("button", { class: "btn btn-small", type: "button", disabled: !c.enabled, title: c.enabled ? null : "先打开它" }, "试发一条");
  test.addEventListener("click", () => busy(test, async () => {
    const res = await agentApi.testChannel(c.id);
    toast(res.ok ? `发出去了，去「${c.name}」看看收到没有` : `没发出去：${res.detail}`);
    view.refresh();
  }));
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${c.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "改", icon: "pencil", onClick: () => editChannel(view, kinds, kind, c) },
    { separator: true },
    { label: "删除这个渠道", icon: "trash", confirm: "再点一下删除（订阅一起删）",
      onClick: () => busy(null, async () => { await agentApi.dropChannel(c.id); toast(`删掉了「${c.name}」`); view.refresh(); }) },
  ], "渠道的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name", type: "button", onClick: () => editChannel(view, kinds, kind, c) }, c.name),
      h("small", { class: c.last && !c.last.ok ? "ag-attn" : null }, `${c.kind_label} · ${last}`)),
    toggle(c.enabled, "开着", async (on) => { await agentApi.saveChannel(c.id, { enabled: on }); view.refresh(); }), test, more);
}

/** 加或改一个渠道：字段照后端给的画；密钥类的存过以后留空 = 不改，旁边一个「清掉」。 */
function editChannel(view, kinds, kind, c) {
  const name = input(c ? c.name : kind.label, { maxlength: "40" });
  const controls = {};
  const cleared = new Set();
  const fields = [field("名字", name, "自己认得出就行，比如「我的 Telegram」。")];
  for (const f of kind.fields) {
    const has = c && c.secrets_set && c.secrets_set[f.key];
    if (f.choices) {                                     // 只能从几个里选：下拉框，没有「可以不填」
      const now = c ? c.fields[f.key] ?? f.default : f.default;
      const options = f.choices.filter((o) => !o.hidden || o.value === now).map((o) => [o.value, o.label]);
      if (now && !options.some(([v]) => v === now)) options.push([now, `${now}（现在的设置）`]);
      controls[f.key] = select(options, now);
      fields.push(field(f.label, controls[f.key], f.help));
      continue;
    }
    const ctl = input(f.secret ? "" : (c ? c.fields[f.key] ?? "" : f.default || ""), {
      type: f.secret ? "password" : "text", autocomplete: "off", spellcheck: "false", maxlength: "500",
      placeholder: f.secret && has ? "已经填过；不改就留空" : f.required ? "" : f.default ? `不填 = ${f.default}` : "可以不填" });
    controls[f.key] = ctl;
    let label = f.label + (f.required ? "" : "（可以不填）");
    if (f.secret && has && !f.required) {
      const clear = h("button", { class: "text-btn", type: "button" }, "清掉");
      clear.addEventListener("click", () => { cleared.add(f.key); ctl.value = ""; ctl.placeholder = "存的时候清掉"; clear.disabled = true; });
      ctl.setAttribute("aria-label", f.label);        // 这一项外面是 div（里面还有「清掉」按钮），名字要另给
      fields.push(h("div", { class: "field ag-field" }, h("span", { class: "ag-field-head" }, label, clear), ctl, h("small", { class: "ag-help" }, f.help)));
      continue;
    }
    if (f.secret && has) label += "（已经填过）";
    fields.push(field(label, ctl, f.help));
  }
  fields.push(notes([kind.note, `这一家每分钟最多发 ${kind.per_minute} 条（软件自己限的，免得被它封掉）。`]));
  sheetForm(c ? `改「${c.name}」` : `加一个渠道：${kind.label}`, fields, async () => {
    if (!name.value.trim()) invalid("填一个名字");
    const values = {};
    for (const f of kind.fields) {
      const v = controls[f.key].value.trim();
      const has = c && c.secrets_set && c.secrets_set[f.key];
      if (f.secret) {
        if (v) values[f.key] = v;
        else if (cleared.has(f.key)) values[f.key] = "";
        else if (!has) { if (f.required) invalid(`填上「${f.label}」`); }
        else values[f.key] = null;                       // 不改
      } else {
        if (f.required && !v) invalid(`填上「${f.label}」`);
        values[f.key] = v;
      }
    }
    const body = { kind: kind.kind, name: name.value.trim(), values };
    if (c) await agentApi.saveChannel(c.id, body); else await agentApi.addChannel(body);
    toast(c ? "存好了" : `加好了「${body.name}」，可以点「试发一条」看看`);
    view.refresh();
    return true;
  }, c ? "保存" : "加好");
}

// ---------------------------------------------------------------- 订阅 ----
function subRow(view, subs, channels, owners, s) {
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": "这条订阅的更多操作", "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "改", icon: "pencil", onClick: () => editSub(view, subs, channels, owners, s) },
    { separator: true },
    { label: "删除这条订阅", icon: "trash", confirm: "再点一下删除",
      onClick: () => busy(null, async () => { await agentApi.dropSub(s.id); toast("删掉了"); view.refresh(); }) },
  ], "订阅的操作"));
  return row(s.text, `发到「${s.channel_name || "渠道已删"}」`,
    toggle(s.enabled, "开着", async (on) => { await agentApi.saveSub(s.id, { enabled: on }); view.refresh(); }), more);
}

function editSub(view, subs, channels, owners, s) {
  const channel = select(channels.map((c) => [c.id, `${c.name}（${c.kind_label}）`]), s ? s.channel_id : channels[0].id);
  const kind = select(subs.kinds.map((k) => [k.kind, k.label]), s ? s.kind : subs.kinds[0].kind);
  const kindHelp = h("small", { class: "ag-help" });
  const symbol = input(s && s.filters.symbol ? s.filters.symbol : "", { maxlength: "20", placeholder: "不填 = 所有警报，比如 600519.SH" });
  const owner = select([["", "全部"]], "");
  const states = new Set(s && s.filters.states ? s.filters.states : ["done", "failed", "stopped"]);
  const stateBtns = subs.states.map((st) => {
    const b = h("button", { class: "chip", type: "button", "aria-pressed": String(states.has(st.state)) }, st.label);
    b.addEventListener("click", () => {
      if (states.has(st.state)) states.delete(st.state); else states.add(st.state);
      b.setAttribute("aria-pressed", String(states.has(st.state)));
    });
    return b;
  });
  const alertPart = field("只看这只股票", symbol);
  const runPart = h("div", { class: "ag-sheet-form" }, field("哪一个", owner),
    h("div", { class: "field ag-field" }, h("span", {}, "哪几种结果"), h("div", { class: "chips" }, ...stateBtns),
      h("small", { class: "ag-help" }, "「没运行」是没接 AI、预算花完、关着时到点跳过的那次；默认不发，不然没接 AI 时每次到点都发。")));
  const sync = (first) => {
    const k = subs.kinds.find((x) => x.kind === kind.value);
    kindHelp.textContent = k ? k.help : "";
    alertPart.hidden = kind.value !== "alert";
    runPart.hidden = kind.value === "alert";
    const list = owners[kind.value] || [];
    owner.replaceChildren(h("option", { value: "" }, "全部"), ...list.map(([v, t]) => h("option", { value: v }, t)));
    owner.value = first && s && s.filters.owner_id ? s.filters.owner_id : "";
  };
  kind.addEventListener("change", () => sync(false));
  sync(true);
  sheetForm(s ? "改订阅" : "加一条订阅", [field("发到", channel), field("什么事", kind), kindHelp, alertPart, runPart], async () => {
    let filters = {};
    if (kind.value === "alert") {
      if (symbol.value.trim()) filters.symbol = symbol.value.trim().toUpperCase();
    } else {
      if (!states.size) invalid("至少选一种结果");
      filters = { states: [...states] };
      if (owner.value) filters.owner_id = owner.value;
    }
    const body = { channel_id: channel.value, kind: kind.value, filters };
    if (s) await agentApi.saveSub(s.id, body); else await agentApi.addSub(body);
    toast(s ? "存好了" : "订好了");
    view.refresh();
    return true;
  }, s ? "保存" : "订好");
}
