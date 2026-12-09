// 助手模块（后端 server/agent，iPhone 版的后端没有）的接口。路由和返回的样子在 docs/tx-agent-notes.md 各节。
// 写操作都经 api.js 的 request，自动带防跨站的请求头。

import { request } from "../api.js";

const enc = encodeURIComponent;
const conv = (cid, rest = "") => `/api/agent/conversations/${enc(cid)}${rest}`;
const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : "";
};

export const agentApi = {
  // ---- 对话里的：权限档、批准、计划、撤销、从这里改、分叉、附件、引用、命令（第 2、3 节）
  meta: () => request("GET", "/api/agent/meta"),
  setDefault: (permission) => request("PUT", "/api/agent/defaults", { permission }),
  tools: () => request("GET", "/api/agent/tools"),
  view: (cid) => request("GET", conv(cid)),
  patch: (cid, body) => request("PATCH", conv(cid), body),
  revoke: (cid, aid) => request("DELETE", conv(cid, `/allowances/${enc(aid)}`)),
  approvals: (cid) => request("GET", `/api/agent/approvals${qs({ conversation_id: cid })}`),
  decide: (aid, decision) => request("POST", `/api/agent/approvals/${enc(aid)}`, { decision }),
  undo: (cid, turnId) => request("POST", conv(cid, `/turns/${enc(turnId)}/undo`)),
  redo: (cid, turnId) => request("POST", conv(cid, `/turns/${enc(turnId)}/redo`)),
  edit: (cid, messageId, text, undoChanges) => request("POST", conv(cid, "/edit"),
    { message_id: messageId, text, undo_changes: undoChanges }),
  fork: (cid, messageId) => request("POST", conv(cid, "/fork"), { message_id: messageId }),
  plan: (cid, accept, instruction = "") => request("POST", conv(cid, "/plan"), { accept, instruction }),
  send: (cid, text, attachments, refs) => request("POST", conv(cid, "/send"), { text, attachments, refs }),
  commands: () => request("GET", "/api/agent/commands"),
  refs: (q) => request("GET", `/api/agent/refs${qs({ q })}`),
  upload: (cid, name, data) => request("POST", conv(cid, "/attachments"), { name, data }),
  dropAttachment: (cid, aid) => request("DELETE", conv(cid, `/attachments/${enc(aid)}`)),
  attachmentUrl: (aid) => `/api/agent/attachments/${enc(aid)}/raw`,

  // ---- 用量（第 4 节）
  usage: (month) => request("GET", `/api/agent/usage${qs({ month })}`),
  usageSettings: (body) => request("PUT", "/api/agent/usage/settings", body),
  prices: () => request("GET", "/api/agent/usage/prices"),
  setPrice: (body) => request("PUT", "/api/agent/usage/prices", body),
  dropPrice: (provider, model) => request("DELETE", `/api/agent/usage/prices${qs({ provider, model })}`),

  // ---- 通知（第 9 节）
  notifyKinds: () => request("GET", "/api/agent/notify/kinds"),
  channels: () => request("GET", "/api/agent/notify/channels"),
  addChannel: (body) => request("POST", "/api/agent/notify/channels", body),
  saveChannel: (id, body) => request("PUT", `/api/agent/notify/channels/${enc(id)}`, body),
  dropChannel: (id) => request("DELETE", `/api/agent/notify/channels/${enc(id)}`),
  testChannel: (id) => request("POST", `/api/agent/notify/channels/${enc(id)}/test`),
  notifyLog: (limit = 30) => request("GET", `/api/agent/notify/log${qs({ limit })}`),
  subs: () => request("GET", "/api/agent/notify/subscriptions"),
  addSub: (body) => request("POST", "/api/agent/notify/subscriptions", body),
  saveSub: (id, body) => request("PATCH", `/api/agent/notify/subscriptions/${enc(id)}`, body),
  dropSub: (id) => request("DELETE", `/api/agent/notify/subscriptions/${enc(id)}`),

  // ---- Bot、群组、定时任务（第 10 节）
  botsMeta: () => request("GET", "/api/agent/bots/meta"),
  bots: () => request("GET", "/api/agent/bots"),
  addBot: (body) => request("POST", "/api/agent/bots", body),
  saveBot: (id, body) => request("PATCH", `/api/agent/bots/${enc(id)}`, body),
  dropBot: (id) => request("DELETE", `/api/agent/bots/${enc(id)}`),
  runBot: (id, note = "") => request("POST", `/api/agent/bots/${enc(id)}/run`, { note }),
  groups: () => request("GET", "/api/agent/bot-groups"),
  addGroup: (body) => request("POST", "/api/agent/bot-groups", body),
  saveGroup: (id, body) => request("PATCH", `/api/agent/bot-groups/${enc(id)}`, body),
  dropGroup: (id) => request("DELETE", `/api/agent/bot-groups/${enc(id)}`),
  runGroup: (id, note = "") => request("POST", `/api/agent/bot-groups/${enc(id)}/run`, { note }),
  tasks: () => request("GET", "/api/agent/tasks"),
  addTask: (body) => request("POST", "/api/agent/tasks", body),
  saveTask: (id, body) => request("PATCH", `/api/agent/tasks/${enc(id)}`, body),
  dropTask: (id) => request("DELETE", `/api/agent/tasks/${enc(id)}`),
  runTask: (id, note = "") => request("POST", `/api/agent/tasks/${enc(id)}/run`, { note }),
  runs: (params = {}) => request("GET", `/api/agent/bot-runs${qs(params)}`),

  // ---- 个性化、记忆、知识库、技能（第 11 节）
  persona: () => request("GET", "/api/agent/persona"),
  savePersona: (body) => request("PUT", "/api/agent/persona", body),
  memories: (q) => request("GET", `/api/agent/memories${qs({ q })}`),
  addMemory: (body) => request("POST", "/api/agent/memories", body),
  saveMemory: (id, body) => request("PATCH", `/api/agent/memories/${enc(id)}`, body),
  dropMemory: (id) => request("DELETE", `/api/agent/memories/${enc(id)}`),
  knowledge: () => request("GET", "/api/agent/knowledge"),
  addCollection: (body) => request("POST", "/api/agent/knowledge/collections", body),
  saveCollection: (id, body) => request("PATCH", `/api/agent/knowledge/collections/${enc(id)}`, body),
  dropCollection: (id) => request("DELETE", `/api/agent/knowledge/collections/${enc(id)}`),
  docs: (collectionId) => request("GET", `/api/agent/knowledge/docs${qs({ collection_id: collectionId })}`),
  doc: (id) => request("GET", `/api/agent/knowledge/docs/${enc(id)}`),
  addDoc: (body) => request("POST", "/api/agent/knowledge/docs", body),
  saveDoc: (id, body) => request("PATCH", `/api/agent/knowledge/docs/${enc(id)}`, body),
  dropDoc: (id) => request("DELETE", `/api/agent/knowledge/docs/${enc(id)}`),
  searchKnowledge: (q, collectionId) => request("GET", `/api/agent/knowledge/search${qs({ q, collection_id: collectionId, limit: 10 })}`),
  skills: () => request("GET", "/api/agent/skills"),
  addSkill: (body) => request("POST", "/api/agent/skills", body),
  saveSkill: (id, body) => request("PATCH", `/api/agent/skills/${enc(id)}`, body),
  dropSkill: (id) => request("DELETE", `/api/agent/skills/${enc(id)}`),

  // ---- 联网搜索（第 13 节）
  search: () => request("GET", "/api/agent/search"),
  saveSearch: (body) => request("PUT", "/api/agent/search", body),
  clearSearch: () => request("DELETE", "/api/agent/search"),
  testSearch: (query) => request("POST", "/api/agent/search/test", { query }),
};

/** 读一个文件成 base64（不带 data: 前缀），上传附件、知识库文档用。 */
export function fileBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(new Error("读不出这个文件"));
    reader.readAsDataURL(blob);
  });
}
