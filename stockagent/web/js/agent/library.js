// 助手设置的「个性化」「知识库」「技能」三栏（#/agent/memory、#/agent/knowledge、#/agent/skills）。
// 后端是 server/agent/persona.py、memory.py、knowledge.py（docs/tx-agent-notes.md 第 11 节）。都只存在这台电脑上。
// 个性化：怎么称呼你、回答的风格、额外的要求（只管怎么称呼、怎么写，不能改软件的规则）；记忆：开关和记下的每一条。
// 知识库：文件夹和文档（粘贴或上传文本文件），助手回答时先在这里找；页面上可以直接搜。
// 技能：写好的做事方法，在输入框里打「/名字 要说的话」用。

import { fmtAgo, h, icon, openMenu, openSheet, toast } from "../ui.js";
import { agentApi, fileBase64 } from "./api.js";
import { busy, emptyRow, field, group, input, invalid, notes, row, select, sheetForm, textarea, toggle, twoStep } from "./forms.js";

// ------------------------------------------------------------ 个性化 ----
export async function memoryPage(view) {
  const [persona, mem] = await Promise.all([agentApi.persona(), agentApi.memories()]);
  return h("div", { class: "ag-tab" }, personaGroup(view, persona), memoryGroup(view, persona, mem));
}

function personaGroup(view, p) {
  const call = input(p.call, { maxlength: "20", placeholder: "不填就不特别称呼" });
  const style = select(p.styles.map((s) => [s.id, s.label]), p.style);
  const styleText = h("small", { class: "ag-help" });
  const syncStyle = () => { styleText.textContent = (p.styles.find((s) => s.id === style.value) || {}).text || "不加要求，照它平常的写法。"; };
  style.addEventListener("change", syncStyle);
  syncStyle();
  const extra = textarea(p.instructions, { rows: "4", maxlength: "2000", placeholder: "比如：数字都保留两位小数；港股的价格写上港元。" });
  const msg = h("span", { class: "hint", role: "status" });
  const save = h("button", { class: "btn btn-primary btn-small", type: "button" }, "保存");
  save.addEventListener("click", () => busy(save, async () => {
    await agentApi.savePersona({ call: call.value.trim(), style: style.value, instructions: extra.value.trim() });
    msg.textContent = "存好了，下一轮对话起生效";
  }));
  return group("称呼和风格", null,
    h("div", { class: "set-row ag-form" }, field("怎么称呼你", call), field("回答的风格", style, null), styleText,
      field("额外的要求", extra, "只管怎么称呼、怎么写：改不了软件的规则（不荐股、不预测价格、不就个人仓位给建议，权限和预算由软件管）；和你这次说的冲突时以这次说的为准。"),
      h("div", { class: "ag-actions" }, save, msg)));
}

function memoryGroup(view, persona, mem) {
  const add = input("", { maxlength: String(mem.limits.chars), placeholder: "让它记住的一件事，比如：我只做 A 股，不看港股美股" });
  const addBtn = h("button", { class: "btn btn-small", type: "button" }, "记下");
  const doAdd = () => busy(addBtn, async () => {
    if (!add.value.trim()) return;
    await agentApi.addMemory({ text: add.value.trim() });
    add.value = "";
    toast("记下了");
    view.refresh();
  });
  addBtn.addEventListener("click", doAdd);
  add.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); doAdd(); } });
  const filter = input("", { type: "search", placeholder: "在记忆里找", "aria-label": "在记忆里找" });
  const list = h("div", { class: "ag-mem-list" });
  const paint = () => {
    const q = filter.value.trim();
    const items = mem.memories.filter((m) => !q || m.text.includes(q));
    list.replaceChildren(...(items.length ? items.map((m) => memoryRow(view, m)) : [emptyRow(q ? "没有对得上的。" : "还没有记忆。对话里说「记住……」，或者在上面直接写一条。")]));
  };
  filter.addEventListener("input", paint);
  paint();
  return group("记忆", null,
    row("记住你说过的事", "开着时，助手在对话里记下你的习惯和偏好，回答时参考；关了不记、也不读。",
      toggle(persona.memory, "开着", async (on) => { await agentApi.savePersona({ memory: on }); view.refresh(); })),
    h("div", { class: "set-row ag-inline" }, add, addBtn),
    mem.memories.length > 6 ? h("div", { class: "set-row ag-inline" }, filter) : null,
    list,
    notes([`最多 ${mem.limits.count} 条，每条最多 ${mem.limits.chars} 字；置顶的每次都带上；其余的不放进提示词，助手觉得用得上时自己去查。`,
      "Bot 记的只给它自己用，标着是哪个 Bot 记的。"]));
}

function memoryRow(view, m) {
  const pin = h("button", { class: "text-btn", type: "button", "aria-pressed": String(m.pinned) }, m.pinned ? "取消置顶" : "置顶");
  pin.addEventListener("click", () => busy(pin, async () => { await agentApi.saveMemory(m.id, { pinned: !m.pinned }); view.refresh(); }));
  const edit = h("button", { class: "text-btn", type: "button" }, "改");
  edit.addEventListener("click", () => {
    const text = textarea(m.text, { rows: "4", maxlength: "500" });
    sheetForm("改这条记忆", [field("内容", text)], async () => {
      if (!text.value.trim()) invalid("内容不能是空的");
      await agentApi.saveMemory(m.id, { text: text.value.trim() });
      toast("存好了");
      view.refresh();
      return true;
    });
  });
  const drop = twoStep("删除", "再点一下删除", async () => { await agentApi.dropMemory(m.id); view.refresh(); }, "text-btn");
  const sub = [m.pinned ? "置顶" : "", m.bot_name ? `Bot「${m.bot_name}」记的` : m.source_text, fmtAgo(m.updated_at || m.created_at)].filter(Boolean).join(" · ");
  return h("div", { class: "set-row ag-item ag-mem" }, h("div", { class: "label" }, h("span", { class: "ag-mem-text" }, m.text), h("small", {}, sub)),
    h("div", { class: "ag-row-acts" }, pin, edit, drop));
}

// ------------------------------------------------------------ 知识库 ----
export async function knowledgePage(view) {
  const [kb, docs] = await Promise.all([agentApi.knowledge(), agentApi.docs()]);
  const sections = [];
  const addColl = h("button", { class: "btn btn-small", type: "button", onClick: () => editCollection(view, null) }, icon("plus"), "新建文件夹");
  sections.push(group("文件夹", { action: addColl },
    ...(kb.collections.length ? kb.collections.map((c) => collectionRow(view, c))
      : [emptyRow("还没有文件夹。先建一个（比如「研报摘要」「我的笔记」），再往里放文档。")])));

  if (kb.collections.length) {
    const addDoc = h("button", { class: "btn btn-small", type: "button", onClick: () => editDoc(view, kb, null) }, icon("plus"), "加一份文档");
    sections.push(group("文档", { action: addDoc },
      ...(docs.docs.length ? docs.docs.map((d) => docRow(view, kb, d)) : [emptyRow("还没有文档。可以粘贴一段文字，也可以上传 .txt、.md、.csv 这类文本文件。")])));
    sections.push(searchGroup(kb));
  }
  sections.push(h("div", { class: "set-group" }, h("div", { class: "panel" }, notes([
    `只收文字：粘贴的，或者按 UTF-8 读得出的文本文件（.txt、.md、.csv……），一份最多 ${Math.round(kb.limits.doc_chars / 10000)} 万字、文件最大 ${Math.round(kb.limits.file_bytes / 1e6)} MB；PDF、Word、图片现在不收。`,
    "助手回答时在开着的文件夹里按关键词找，引用时写明出自哪份文档的哪几行；关着的文件夹它查不到，这一页上的搜索照样查得到。",
    "文件夹设成「助手也能往里存」，它才能把整理好的东西存进去、删掉它自己存的；你放的文档它只能读。"]))));
  return h("div", { class: "ag-tab" }, ...sections);
}

function collectionRow(view, c) {
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${c.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "改", icon: "pencil", onClick: () => editCollection(view, c) },
    { separator: true },
    { label: "删除这个文件夹", icon: "trash", confirm: `再点一下删除（${c.docs} 份文档一起删）`,
      onClick: () => busy(null, async () => { await agentApi.dropCollection(c.id); toast(`删掉了「${c.name}」`); view.refresh(); }) },
  ], "文件夹的操作"));
  const sub = [c.note, `${c.docs} 份文档、${c.chars.toLocaleString("zh-CN")} 字`, c.writable ? "助手也能往里存" : "助手只能读"].filter(Boolean).join(" · ");
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name", type: "button", onClick: () => editCollection(view, c) }, c.name), h("small", {}, sub)),
    toggle(c.enabled, "开着", async (on) => { await agentApi.saveCollection(c.id, { enabled: on }); view.refresh(); }), more);
}

function editCollection(view, c) {
  const name = input(c ? c.name : "", { maxlength: "40", placeholder: "比如：研报摘要" });
  const note = input(c ? c.note : "", { maxlength: "200", placeholder: "一句话说明里面放的是什么（助手据此决定要不要来这里找）" });
  const writable = h("input", { type: "checkbox", checked: Boolean(c && c.writable) });
  sheetForm(c ? `改「${c.name}」` : "新建文件夹", [field("名字", name), field("说明", note),
    h("label", { class: "check" }, writable, "助手也能往里存（整理、复盘的结果），能删它自己存的"),
  ], async () => {
    if (!name.value.trim()) invalid("填一个名字");
    const body = { name: name.value.trim(), note: note.value.trim(), writable: writable.checked };
    if (c) await agentApi.saveCollection(c.id, body); else await agentApi.addCollection(body);
    toast(c ? "存好了" : `建好了「${body.name}」`);
    view.refresh();
    return true;
  }, c ? "保存" : "建好");
}

function docRow(view, kb, d) {
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${d.title}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "看全文", icon: "list", onClick: () => showDoc(d) },
    { label: "改", icon: "pencil", onClick: () => editDoc(view, kb, d) },
    { separator: true },
    { label: "删除这份文档", icon: "trash", confirm: "再点一下删除",
      onClick: () => busy(null, async () => { await agentApi.dropDoc(d.id); toast(`删掉了「${d.title}」`); view.refresh(); }) },
  ], "文档的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name", type: "button", onClick: () => showDoc(d) }, d.title),
      h("small", {}, [d.collection, `${d.chars.toLocaleString("zh-CN")} 字`, d.source_text, fmtAgo(d.updated_at || d.created_at)].filter(Boolean).join(" · "))),
    more);
}

async function showDoc(d, line) {
  const body = h("div", { class: "ag-doc" }, h("p", { class: "hint" }, "读取中…"));
  openSheet(d.title, body);
  try {
    const full = await agentApi.doc(d.id || d.doc_id);
    const lines = String(full.text).split("\n");
    body.replaceChildren(h("p", { class: "hint" }, `${full.collection} · ${full.lines} 行、${full.chars.toLocaleString("zh-CN")} 字 · ${full.source_text}`),
      h("ol", { class: "ag-doc-lines" }, ...lines.map((t, i) => h("li", { class: line && i + 1 >= line[0] && i + 1 <= line[1] ? "is-hit" : null }, t || " "))));
    const hit = body.querySelector(".is-hit");
    if (hit) hit.scrollIntoView({ block: "center" });
  } catch (e) {
    body.replaceChildren(h("p", { class: "error-box" }, `没读出来：${e.message}`));
  }
}

function editDoc(view, kb, d) {
  const coll = select(kb.collections.map((c) => [c.id, c.name]), d ? d.collection_id : kb.collections[0].id);
  const title = input(d ? d.title : "", { maxlength: "200", placeholder: "不填就用文件名或第一行" });
  const text = textarea("", { rows: "10", placeholder: "把文字粘贴到这里，或者在下面选一个文本文件" });
  const file = h("input", { type: "file", accept: ".txt,.md,.markdown,.csv,.tsv,.json,.log,text/*", class: "ag-file" });
  const fileNote = h("small", { class: "ag-help" }, "选了文件就用文件的内容（按 UTF-8 读）。");
  if (d) agentApi.doc(d.id).then((full) => { text.value = full.text; }).catch(() => {});
  const fields = [field("放在哪个文件夹", coll), field("标题", title), field("内容", text)];
  if (!d) fields.push(h("div", { class: "field ag-field" }, h("span", {}, "或者上传文件"), file, fileNote));
  sheetForm(d ? `改「${d.title}」` : "加一份文档", fields, async () => {
    const f = file.files && file.files[0];
    if (d) {
      if (!text.value.trim()) invalid("内容不能是空的");
      await agentApi.saveDoc(d.id, { collection_id: coll.value, title: title.value.trim() || d.title, text: text.value });
    } else if (f) {
      if (f.size > kb.limits.file_bytes) invalid(`文件太大：最大 ${Math.round(kb.limits.file_bytes / 1e6)} MB`);
      const fromName = f.name.replace(/\.[^.]+$/, "").slice(0, 100);
      await agentApi.addDoc({ collection_id: coll.value, title: title.value.trim() || fromName, name: f.name, data: await fileBase64(f) });
    } else {
      if (!text.value.trim()) invalid("粘贴一段文字，或者选一个文件");
      const firstLine = text.value.split("\n").map((t) => t.trim()).find(Boolean).slice(0, 100);   // 标题没填：用第一行（后端要标题）
      await agentApi.addDoc({ collection_id: coll.value, title: title.value.trim() || firstLine, text: text.value });
    }
    toast(d ? "存好了" : "放进去了");
    view.refresh();
    return true;
  }, d ? "保存" : "放进去");
}

function searchGroup(kb) {
  const q = input("", { type: "search", placeholder: "找关键词，比如：北向资金", "aria-label": "在知识库里找" });
  const where = select([["", "所有文件夹"], ...kb.collections.map((c) => [c.id, c.name])], "", { "aria-label": "在哪个文件夹里找" });
  const go = h("button", { class: "btn btn-small", type: "button" }, "找");
  const out = h("div", { class: "ag-kb-results" });
  const run = () => busy(go, async () => {
    if (!q.value.trim()) { out.replaceChildren(); return; }
    const res = await agentApi.searchKnowledge(q.value.trim(), where.value || undefined);
    out.replaceChildren(...(res.results.length ? res.results.map((r) => h("button", { class: "ag-kb-hit", type: "button",
      onClick: () => showDoc(r, [r.start_line, r.end_line]) },
      h("b", {}, r.title), h("span", { class: "ag-dim" }, ` · ${r.collection} · 第 ${r.lines} 行`), h("p", {}, r.snippet)))
      : [h("p", { class: "hint" }, "没找到。按词找：中文按两个字一组比，换个说法或少写几个字试试。")]));
  });
  go.addEventListener("click", run);
  q.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); run(); } });
  return group("在知识库里找", { hint: "和助手查的是同一套：按关键词，不是按意思。关着的文件夹这里也查。" },
    h("div", { class: "set-row ag-inline" }, q, where, go), h("div", { class: "set-row ag-kb-out" }, out));
}

// ---------------------------------------------------------------- 技能 ----
export async function skillsPage(view) {
  const data = await agentApi.skills();
  const add = h("button", { class: "btn btn-small", type: "button", "aria-haspopup": "menu" }, icon("plus"), "新建技能");
  add.addEventListener("click", () => openMenu(add, [
    { label: "从空白写", onClick: () => editSkill(view, null, null) },
    ...data.presets.map((p) => ({ label: `从「${p.name}」改起`, hint: null, onClick: () => editSkill(view, null, p) })),
    { separator: true },
    { label: "粘贴一份 SKILL.md", onClick: () => pasteSkill(view) },
  ], "新建技能"));
  return h("div", { class: "ag-tab" },
    group("技能", { action: add },
      ...(data.skills.length ? data.skills.map((s) => skillRow(view, s))
        : [emptyRow("还没有技能。把常做的事（复盘、盘前看什么）写成几步，以后在输入框里打「/名字」就照着做。")]),
      notes(["在输入框里打「/名字 要说的话」：这一轮带上这个技能的全文。打 / 会列出开着的技能。",
        "技能是你写好的做事方法：它不能替你批准任何操作，也改不了软件的规则（不荐股，权限由软件管）。",
        "关着的技能不出现在列表里，也叫不出来。"])),
    ...((data.builtin || []).length ? [group("自带的技能", {},
      ...data.builtin.map((s) => builtinRow(view, s)),
      notes(["自带的技能不能改、不能删，可以关掉。想按自己的习惯改，就照着它新建一份同名的，之后用的是你写的那个。",
        "它们要用的工具来自对应的模块，那个模块没装上时不出现。"]))] : []));
}

function builtinRow(view, s) {
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${s.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "照着它新建一份", icon: "pencil", onClick: () => editSkill(view, null, s) },
  ], "技能的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name ag-mono", type: "button", onClick: () => editSkill(view, null, s) }, `/${s.name}`),
      h("small", {}, [s.description, "软件自带", `${s.chars} 字`].filter(Boolean).join(" · "))),
    toggle(s.enabled, "开着", async (on) => { await agentApi.saveSkill(s.id, { enabled: on }); view.refresh(); }), more);
}

function skillRow(view, s) {
  const more = h("button", { class: "icon-btn", type: "button", "aria-label": `「${s.name}」的更多操作`, "aria-haspopup": "menu" }, icon("more"));
  more.addEventListener("click", () => openMenu(more, [
    { label: "改", icon: "pencil", onClick: () => editSkill(view, s, null) },
    { separator: true },
    { label: "删除这个技能", icon: "trash", confirm: "再点一下删除",
      onClick: () => busy(null, async () => { await agentApi.dropSkill(s.id); toast(`删掉了「/${s.name}」`); view.refresh(); }) },
  ], "技能的操作"));
  return h("div", { class: "set-row ag-item" },
    h("div", { class: "label" }, h("button", { class: "ag-name ag-mono", type: "button", onClick: () => editSkill(view, s, null) }, `/${s.name}`),
      h("small", {}, [s.description, `${s.chars} 字`].filter(Boolean).join(" · "))),
    toggle(s.enabled, "开着", async (on) => { await agentApi.saveSkill(s.id, { enabled: on }); view.refresh(); }), more);
}

function editSkill(view, s, preset) {
  const src = s || preset || { name: "", description: "", body: "" };
  const name = input(src.name, { maxlength: "40", placeholder: "比如：复盘（在输入框里打 /复盘 用）", spellcheck: "false" });
  const desc = input(src.description, { maxlength: "200", placeholder: "一句话：什么时候用它" });
  const body = textarea(src.body || "", { rows: "10", maxlength: "8000", placeholder: "照着做的几步。写清用哪些工具、写多长、哪些不做（不荐股、不预测涨跌）。" });
  sheetForm(s ? `改「/${s.name}」` : "新建技能", [field("名字", name, "不能有空格，也不能有 /、【】、[]。"), field("说明", desc), field("正文", body)], async () => {
    if (!name.value.trim()) invalid("填一个名字");
    if (/[\s/【】[\]]/.test(name.value.trim())) invalid("名字不能有空格，也不能有 /、【】、[]");
    if (!body.value.trim()) invalid("写一下照着做的几步");
    const payload = { name: name.value.trim(), description: desc.value.trim(), body: body.value.trim() };
    if (s) await agentApi.saveSkill(s.id, payload); else await agentApi.addSkill(payload);
    toast(s ? "存好了" : `建好了，输入框里打「/${payload.name}」用`);
    view.refresh();
    return true;
  }, s ? "保存" : "建好");
}

function pasteSkill(view) {
  const md = textarea("", { rows: "12", maxlength: "20000", spellcheck: "false", class: "textarea ag-code",
    placeholder: "---\nname: 复盘\ndescription: 收盘后按固定的几步复盘\n---\n\n1. …" });
  sheetForm("粘贴一份 SKILL.md", [field("SKILL.md 的全文", md, "开头 --- 之间的 name、description 当名字和说明，后面的当正文。")], async () => {
    if (!md.value.trim()) invalid("粘贴 SKILL.md 的全文");
    const res = await agentApi.addSkill({ markdown: md.value });
    toast(`建好了「/${res.name || "技能"}」`);
    view.refresh();
    return true;
  }, "建好");
}
