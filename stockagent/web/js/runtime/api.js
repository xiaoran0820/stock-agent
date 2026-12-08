// 运行环境的接口（后端 server/runtime/api.py，接口表在 docs/tx-runtime-notes.md 第 8 节）。
//
// 除了 /status，每个接口都要带运行口令（请求头 X-Runtime-Token，GET /api/runtime/token 领，12 小时有效，服务重启就作废）：
// 口令被拒（403，code = "token"）时重新领一次、再试一次。写操作还要带防跨站的请求头 X-Requested-With（和 ../api.js 一样）。
// 出错抛 RuntimeApiError：message 是给人看的中文，status 是状态码，code 是后端给的分类
// （off 没打开 / remote 别的设备 / origin 来源不对 / token 口令 / conflict 别处改过）。

import { ApiError } from "../api.js";

const TOKEN_HEADER = "X-Runtime-Token";
let tokenPromise = null;
let tokenValue = "";            // 领到的口令：关页面前同步发的那一次保存要用

export class RuntimeApiError extends ApiError {
  constructor(message, status, code, data = null) {
    super(message, status, data);
    this.code = code || "";
  }
}

function token() {
  if (!tokenPromise) {
    tokenPromise = send("GET", "/api/runtime/token", undefined, { auth: false })
      .then((d) => { tokenValue = d.token; return d.token; })
      .catch((e) => { tokenPromise = null; throw e; });
  }
  return tokenPromise;
}

async function send(method, path, body, { auth = true, signal, raw = false, blob } = {}) {
  const init = { method, credentials: "same-origin", signal, headers: { "X-Requested-With": "stockagent" } };
  if (auth) init.headers[TOKEN_HEADER] = await token();
  if (blob !== undefined) {                               // 请求体就是文件本身（导回 Colab 的结果、模块的 ZIP）
    init.headers["Content-Type"] = "application/zip";
    init.body = blob;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(path, init);
  } catch (e) {
    if (e && e.name === "AbortError") throw e;
    throw new RuntimeApiError("连不上服务，请确认服务还在运行", 0, "network");
  }
  if (raw && resp.ok) return resp;
  let data = null;
  try { data = await resp.json(); } catch (e) { /* 非 JSON 响应 */ }
  if (!resp.ok) {
    if (resp.status === 401) window.dispatchEvent(new Event("auth-required"));
    let message = data && data.error;
    if (!message && data && Array.isArray(data.detail)) message = "输入的内容不符合要求";
    throw new RuntimeApiError(message || `请求失败（${resp.status}）`, resp.status, data && data.code, data);
  }
  return data;
}

async function call(method, path, body, opts = {}) {
  try {
    return await send(method, path, body, opts);
  } catch (e) {
    if (e instanceof RuntimeApiError && e.code === "token" && opts.auth !== false) {
      tokenPromise = null;                       // 服务重启过：口令作废了，重新领一次再试
      return send(method, path, body, opts);
    }
    throw e;
  }
}

const nb = (id) => `/api/runtime/notebooks/${encodeURIComponent(id)}`;
const qs = (params) => new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null)).toString();

export const rt = {
  status: () => call("GET", "/api/runtime/status", undefined, { auth: false }),
  settings: (body) => call("POST", "/api/runtime/settings", body),

  notebooks: () => call("GET", "/api/runtime/notebooks"),
  create: (name, notebook) => call("POST", "/api/runtime/notebooks", { name, notebook: notebook || null }),
  read: (id) => call("GET", nb(id)),
  save: (id, notebook, version) => call("PUT", nb(id), { notebook, version }),
  remove: (id) => call("DELETE", nb(id)),
  rename: (id, name) => call("POST", `${nb(id)}/rename`, { name }),
  /** 下载 .ipynb：返回 Response（要带口令，所以不能直接用链接）。 */
  file: (id) => call("GET", `${nb(id)}/file`, undefined, { raw: true }),

  kernel: (id) => call("GET", `${nb(id)}/kernel`),
  execute: (id, cell, code) => call("POST", `${nb(id)}/kernel/execute`, { cell, code }),
  interrupt: (id) => call("POST", `${nb(id)}/kernel/interrupt`),
  restart: (id) => call("POST", `${nb(id)}/kernel/restart`),
  stop: (id) => call("POST", `${nb(id)}/kernel/stop`),
  input: (id, cell, value) => call("POST", `${nb(id)}/kernel/input`, { cell, value }),
  /** 长轮询：after 是看到的最后一个序号，epoch 是内核这一辈子的编号；wait 秒内没有新事件就空着回来。 */
  events: (id, after, epoch, wait, signal) =>
    call("GET", `${nb(id)}/kernel/events?${qs({ after, epoch, wait })}`, undefined, { signal }),
  variable: (id, name) => call("GET", `${nb(id)}/kernel/variables/${encodeURIComponent(name)}`),

  // 装包（后端 server/runtime/packages.py，说明在 docs/tx-runtime-notes.md 第 6 节）
  packages: () => call("GET", "/api/runtime/packages"),
  pkgInstall: (packages) => call("POST", "/api/runtime/packages/install", { packages }),
  pkgUninstall: (packages) => call("POST", "/api/runtime/packages/uninstall", { packages }),
  pkgCancel: () => call("POST", "/api/runtime/packages/cancel"),

  // Colab：导出、导回（后端 server/runtime/colab.py，说明在 docs/tx-runtime-notes.md 9.1）
  colabPlan: (id) => call("GET", `${nb(id)}/colab`),
  colabExport: (id, files) => call("POST", `${nb(id)}/colab`, { files }),
  colabList: () => call("GET", "/api/runtime/colab"),
  colabFile: (jobId, name) => call("GET", `/api/runtime/colab/${encodeURIComponent(jobId)}/files/${encodeURIComponent(name)}`,
    undefined, { raw: true }),
  colabDelete: (jobId) => call("DELETE", `/api/runtime/colab/${encodeURIComponent(jobId)}`),
  colabImport: (file) => call("POST", "/api/runtime/colab/import", undefined, { blob: file }),

  // 从文件装模块（后端 server/runtime/modules.py，说明在 docs/tx-runtime-notes.md 第 7 节）。列表不要口令
  modules: () => call("GET", "/api/runtime/modules", undefined, { auth: false }),
  /** zip 是 Blob / File（选的文件夹由 modules.js 先打成不压缩的 ZIP）；replace = 已经装了时换成这一份。 */
  modInstall: (zip, replace = false) => call("POST", `/api/runtime/modules/install${replace ? "?replace=true" : ""}`, undefined, { blob: zip }),
  modAction: (id, action) => call("POST", `/api/runtime/modules/${encodeURIComponent(id)}/${action}`),
  modUninstall: (id) => call("DELETE", `/api/runtime/modules/${encodeURIComponent(id)}`),
};

/** 关页面（刷新、关窗口）前最后存一次：页面马上就没了，等不到异步领口令，所以用已经领到的口令、keepalive 发出去。
 *  keepalive 的请求体最多 64 KB，大的笔记本发不出去，返回 false（这时页面会请浏览器先问一句"确定离开吗"）。 */
export function saveOnUnload(id, notebook, version) {
  if (!tokenValue) return false;
  const body = JSON.stringify({ notebook, version });
  if (body.length > 60000) return false;
  try {
    fetch(nb(id), { method: "PUT", keepalive: true, credentials: "same-origin", body,
      headers: { "X-Requested-With": "stockagent", [TOKEN_HEADER]: tokenValue, "Content-Type": "application/json" } });
    return true;
  } catch (e) {
    return false;
  }
}

/** 把一个 Response 存成文件（浏览器的下载）。 */
export async function download(resp, fallbackName) {
  const blob = await resp.blob();
  let name = fallbackName;
  const cd = resp.headers.get("Content-Disposition") || "";
  const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
  if (m) {
    try { name = decodeURIComponent(m[1]); } catch (e) { /* 用 fallbackName */ }
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30000);
}
