// 研究页用的接口：后端是 server/research（tx-quant），接口表在 docs/tx-quant-notes.md 第 1 节，路由都在 /api/research/ 下。
//
// · 写操作都带防跨站的请求头 X-Requested-With（和 ../api.js 一样，不带会被拒）。
// · 规格里有 Python 代码的请求、导出到 Colab、"在笔记本中打开"，要过运行环境的门槛：开关打开、本机、来源是这个页面、
//   带运行口令（请求头 X-Runtime-Token，GET /api/runtime/token 领，服务重启就作废）。所以这里一律带上口令：
//   口令被拒（403，code = "token"）时重新领一次、再试一次。没有运行环境模块（iPhone 版、模块没起来）时不带，公式照样能用。
// · 出错抛 QuantError：message 是给人看的中文（后端原话），status 是状态码，code 是运行环境门槛的分类
//   （off 没打开 / remote 别的设备 / origin 来源不对 / token 口令），detail 是 Python 代码出错时指到的行。
// · 耗时的事都是后台任务：接口马上回 {job}，watch() 隔一会儿问一次 GET jobs/{id}，直到做完、出错或叫停。

import { ApiError } from "../api.js";

const TOKEN_HEADER = "X-Runtime-Token";
let tokenPromise = null;

export class QuantError extends ApiError {
  constructor(message, status, data = null) {
    super(message, status, data);
    this.code = (data && data.code) || "";
    this.detail = (data && data.error_detail) || null;
  }
}

/** 领运行口令。领不到（运行环境没装、不是本机）返回 ""，请求照样发，由后端说清为什么不行。 */
function token() {
  if (!tokenPromise) {
    tokenPromise = fetch("/api/runtime/token", { credentials: "same-origin", headers: { "X-Requested-With": "stockagent" } })
      .then((r) => (r.ok ? r.json() : {}))
      .then((d) => (d && d.token) || "")
      .catch(() => "");
  }
  return tokenPromise;
}

async function send(method, path, body, { raw = false, blob, signal } = {}) {
  const headers = {};
  if (method !== "GET") headers["X-Requested-With"] = "stockagent";
  const t = await token();
  if (t) headers[TOKEN_HEADER] = t;
  const init = { method, headers, credentials: "same-origin", signal };
  if (blob !== undefined) {
    headers["Content-Type"] = "application/zip";
    init.body = blob;
  } else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(path, init);
  } catch (e) {
    if (e && e.name === "AbortError") throw e;
    throw new QuantError("连不上服务，请确认服务还在运行", 0);
  }
  if (raw && resp.ok) return resp;
  let data = null;
  try { data = await resp.json(); } catch (e) { /* 不是 JSON */ }
  if (!resp.ok) {
    if (resp.status === 401) window.dispatchEvent(new Event("auth-required"));
    let message = data && data.error;
    if (!message && data && Array.isArray(data.detail)) message = "输入的内容不符合要求";
    throw new QuantError(message || `请求失败（${resp.status}）`, resp.status, data);
  }
  return data;
}

async function call(method, path, body, opts = {}) {
  try {
    return await send(method, path, body, opts);
  } catch (e) {
    if (e instanceof QuantError && e.code === "token") {
      tokenPromise = null;                    // 服务重启过：口令作废了，重新领一次再试
      return send(method, path, body, opts);
    }
    throw e;
  }
}

const R = "/api/research";
const enc = encodeURIComponent;
const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : "";
};

export const qa = {
  meta: () => call("GET", `${R}/meta`),

  // 数据仓
  pools: () => call("GET", `${R}/pools`),
  download: (body) => call("POST", `${R}/pools/download`, body),          // {pool, start, name, symbols}
  poolSymbols: (id) => call("GET", `${R}/pools/${enc(id)}/symbols`),
  deletePool: (id) => call("DELETE", `${R}/pools/${enc(id)}`),
  barsCsvUrl: (symbol) => `${R}/export/bars${qs({ symbol })}`,
  panelCsvUrl: (pool, field) => `${R}/export/panel${qs({ pool, field })}`,

  // 因子、模型、配置、回测、扫描、滚动验证、稳健性检查（都是任务）
  checkFormula: (formula, params) => call("POST", `${R}/factor/check`, { formula, params }),
  checkCode: (code, params, use, run = false) => call("POST", `${R}/code/check`, { code, params, use, run }),
  factor: (spec) => call("POST", `${R}/factor/evaluate`, { spec }),
  model: (spec) => call("POST", `${R}/model/evaluate`, { spec }),
  allocation: (spec) => call("POST", `${R}/allocation/evaluate`, { spec }),
  backtest: (spec) => call("POST", `${R}/backtest/run`, { spec }),
  sweep: (spec) => call("POST", `${R}/sweep/run`, { spec }),
  walk: (spec) => call("POST", `${R}/walk/run`, { spec }),
  robust: (spec) => call("POST", `${R}/robust/run`, { spec }),
  snapshot: (spec, date) => call("POST", `${R}/snapshot`, { spec, date }),

  // 留出期
  holdout: (pool) => call("GET", `${R}/holdouts/${enc(pool)}`),
  setHoldout: (pool, start, reason) => call("POST", `${R}/holdouts/${enc(pool)}`, { start, reason }),
  validate: (kind, spec, purpose) => call("POST", `${R}/validate`, { kind, spec, purpose }),

  // 任务
  jobs: (kind) => call("GET", `${R}/jobs${qs({ kind })}`),
  job: (id, signal) => call("GET", `${R}/jobs/${enc(id)}`, undefined, { signal }),
  cancel: (id) => call("POST", `${R}/jobs/${enc(id)}/cancel`),
  jobCsvUrl: (id, part) => `${R}/jobs/${enc(id)}/export${qs({ part })}`,

  // 成果库
  library: (kind) => call("GET", `${R}/library${qs({ kind })}`),
  saveToLibrary: (body) => call("POST", `${R}/library`, body),               // {kind, name, note, run, spec}
  libraryItem: (id) => call("GET", `${R}/library/${enc(id)}`),
  updateItem: (id) => call("POST", `${R}/library/${enc(id)}/update`),
  editItem: (id, body) => call("POST", `${R}/library/${enc(id)}/edit`, body),   // {name, note, auto_update}
  deleteItem: (id) => call("DELETE", `${R}/library/${enc(id)}`),
  itemExportUrl: (id, format) => `${R}/library/${enc(id)}/export${qs({ format })}`,
  itemNotebook: (id) => call("GET", `${R}/library/${enc(id)}/notebook`),

  // 运行记录
  runs: (filters = {}) => call("GET", `${R}/runs${qs(filters)}`),            // {kind, pool, strategy_key, limit}
  run: (id) => call("GET", `${R}/runs/${enc(id)}`),
  runNotebook: (id) => call("GET", `${R}/runs/${enc(id)}/notebook`),

  // Colab（导出在这里；下载文件、导回走运行环境的接口，见 docs/tx-runtime-notes.md 9.1）
  colab: () => call("GET", `${R}/colab`),
  colabExport: (what, spec) => call("POST", `${R}/colab/export`, { what, spec }),
  colabFile: (jobId, name) => call("GET", `/api/runtime/colab/${enc(jobId)}/files/${enc(name)}`, undefined, { raw: true }),
  colabImport: (file) => call("POST", "/api/runtime/colab/import", undefined, { blob: file }),

  // 运行环境：开没开、"在笔记本中打开"（把 .ipynb 交给它导入）
  runtime: () => call("GET", "/api/runtime/status"),
  createNotebook: (name, notebook) => call("POST", "/api/runtime/notebooks", { name, notebook }),
};

/** 等一个任务做完：每隔一会儿问一次进度（先密后疏：0.4 秒起，最慢 2 秒一次），onProgress(job) 每次都调。
 *  返回最后的任务（state 是 done / error / cancelled）。signal 取消时不再问（任务本身不停，叫停要调 qa.cancel）。 */
export async function watch(id, onProgress, signal) {
  let wait = 400;
  for (;;) {
    const job = await qa.job(id, signal);
    if (onProgress) onProgress(job);
    if (job.state !== "queued" && job.state !== "running") return job;
    await new Promise((resolve, reject) => {
      const t = setTimeout(resolve, wait);
      if (signal) signal.addEventListener("abort", () => { clearTimeout(t); reject(new DOMException("aborted", "AbortError")); }, { once: true });
    });
    wait = Math.min(2000, Math.round(wait * 1.3));
  }
}

/** 下载一个导出的文件（CSV、JSON）：要带口令的走 fetch 再存，普通的直接用链接。 */
export async function downloadUrl(url, fallbackName) {
  const resp = await call("GET", url, undefined, { raw: true });
  return saveResponse(resp, fallbackName);
}

export async function saveResponse(resp, fallbackName) {
  const blob = await resp.blob();
  let name = fallbackName;
  const cd = resp.headers.get("Content-Disposition") || "";
  const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
  if (m) {
    try { name = decodeURIComponent(m[1]); } catch (e) { /* 用 fallbackName */ }
  }
  const href = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = href;
  a.download = name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(href), 30000);
}
