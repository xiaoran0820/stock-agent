// 图表模块的接口（后端 server/chart/api.py）。一般的请求走 ../api.js 的 request（写操作带防跨站的请求头）。
//
// 请求里有 Python 写的指标时（取图、导出），还要带运行环境的口令：请求头 X-Runtime-Token，GET /api/runtime/token 领，
// 服务重启就作废（403 且 code = "token" 时重领一次再试），规矩见 docs/tx-runtime-notes.md 第 1 节。
// 运行环境的页面也有一份同样的领法（js/runtime/api.js）；模块之间不互相 import 前端代码，这里自己领。

import { ApiError, request } from "../api.js";

const TOKEN_HEADER = "X-Runtime-Token";

/** 加密货币交易对（币安现货、对 USDT 的，BTCUSDT 这样写）：后端 bars.crypto_symbol 同一个规矩（稳定币再由后端筛）。 */
export const isCrypto = (symbol) => /^[A-Z0-9]{2,15}USDT$/i.test(symbol || "");
/** 行情模块能录分笔的：A 股和加密货币（港股、美股没有公开的分笔，见 docs/tx-market-notes.md 5.1）。 */
export const recordable = (symbol) => /\.(SH|SZ|BJ)$/i.test(symbol || "") || isCrypto(symbol);
let tokenPromise = null;

function runtimeToken() {
  if (!tokenPromise) {
    tokenPromise = fetch("/api/runtime/token", { credentials: "same-origin" })
      .then(async (r) => {
        const d = await r.json().catch(() => null);
        if (!r.ok) throw new ApiError((d && d.error) || "运行环境没有给口令，跑不了 Python 指标", r.status);
        return d.token;
      })
      .catch((e) => { tokenPromise = null; throw e; });
  }
  return tokenPromise;
}

/** 发一个要带运行口令的请求。raw：成功时返回 Response（导出文件用）。optional：领不到口令也照发（导出 Parquet：本机有
 *  pyarrow 时不用运行环境，后端只在要借运行环境时才要口令）。 */
async function sendWithToken(method, path, body, raw, retried = false, optional = false) {
  let token = null;
  try {
    token = await runtimeToken();
  } catch (e) {
    if (!optional) throw e;
  }
  const headers = { "X-Requested-With": "stockagent", "Content-Type": "application/json", ...(token ? { [TOKEN_HEADER]: token } : {}) };
  let resp;
  try {
    resp = await fetch(path, { method, credentials: "same-origin", headers, body: JSON.stringify(body) });
  } catch (e) {
    throw new ApiError("连不上服务，请检查网络或确认服务还在运行", 0);
  }
  if (resp.ok && raw) return resp;
  const data = await resp.json().catch(() => null);
  if (!resp.ok) {
    if (resp.status === 403 && data && data.code === "token" && !retried) {
      tokenPromise = null;
      return sendWithToken(method, path, body, raw, true, optional);
    }
    if (resp.status === 401) window.dispatchEvent(new Event("auth-required"));
    throw new ApiError((data && data.error) || `请求失败（${resp.status}）`, resp.status, data);
  }
  return data;
}

const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  return u.toString();
};

/** 指标列表里有没有 Python 写的（直接写的，或者存下来的 Python 公式）。 */
export function hasPython(indicators, formulas) {
  return (indicators || []).some((x) => x.python !== undefined
    || (x.formula_id && formulas && (formulas.get(x.formula_id) || {}).lang === "python"));
}

/** 画线的接口：拿着旧版本号来改会得到 409，回应里带着最新的一份（current）。 */
async function drawingsPost(path, body) {
  const resp = await fetch(path, { method: "POST", credentials: "same-origin",
    headers: { "X-Requested-With": "stockagent", "Content-Type": "application/json" }, body: JSON.stringify(body) })
    .catch(() => { throw new ApiError("连不上服务，请检查网络或确认服务还在运行", 0); });
  const data = await resp.json().catch(() => null);
  if (resp.status === 409 && data && data.current) {
    const e = new ApiError(data.error || "图上的线在别处改过", 409);
    e.current = data.current;
    throw e;
  }
  if (!resp.ok) throw new ApiError((data && data.error) || `请求失败（${resp.status}）`, resp.status);
  return data;
}

export const chartApi = {
  meta: () => request("GET", "/api/chart/meta"),
  series: (body, python = false) => (python ? sendWithToken("POST", "/api/chart/series", body)
    : request("POST", "/api/chart/series", body)),

  drawings: (symbol, layer) => request("GET", `/api/chart/drawings?${qs({ symbol, layer })}`),
  applyDrawings: (symbol, layer, base, ops) => drawingsPost("/api/chart/drawings", { symbol, layer, base, ops }),
  undoDrawings: (symbol, layer) => drawingsPost("/api/chart/drawings/undo", { symbol, layer }),
  redoDrawings: (symbol, layer) => drawingsPost("/api/chart/drawings/redo", { symbol, layer }),

  /** 行情模块录的 A 股分笔，按 K 线聚合好的（字段见 docs/tx-market-notes.md 5.2）。 */
  recordedFlow: (params) => request("GET", `/api/market/orderflow/bars?${qs(params)}`),
  /** 行情模块录的加密货币盘口快照（币安深度前 50 档，每分钟一张，字段见 docs/tx-market-notes.md 5.3），给热力图。 */
  recordedBooks: (params) => request("GET", `/api/market/orderflow/books?${qs(params)}`),
  alerts: () => request("GET", "/api/chart/alerts"),
  // 条件里有 Python 指标：建、改、恢复警报和扫一遍都要带运行口令（和运行环境自己的接口一个门槛）
  createAlert: (body, python = false) => (python ? sendWithToken("POST", "/api/chart/alerts", body)
    : request("POST", "/api/chart/alerts", body)),
  updateAlert: (id, body, python = false) => (python ? sendWithToken("PUT", `/api/chart/alerts/${encodeURIComponent(id)}`, body)
    : request("PUT", `/api/chart/alerts/${encodeURIComponent(id)}`, body)),
  deleteAlert: (id) => request("DELETE", `/api/chart/alerts/${encodeURIComponent(id)}`),
  pauseAlert: (id) => request("POST", `/api/chart/alerts/${encodeURIComponent(id)}/pause`),
  resumeAlert: (id, python = false) => (python ? sendWithToken("POST", `/api/chart/alerts/${encodeURIComponent(id)}/resume`, {})
    : request("POST", `/api/chart/alerts/${encodeURIComponent(id)}/resume`)),
  alertLog: (after = 0, limit = 100) => request("GET", `/api/chart/alerts/log?${qs({ after, limit })}`),

  templates: () => request("GET", "/api/chart/templates"),
  saveTemplate: (name, payload, id) => request("POST", "/api/chart/templates", { name, payload, id }),
  deleteTemplate: (id) => request("DELETE", `/api/chart/templates/${encodeURIComponent(id)}`),

  formulas: () => request("GET", "/api/chart/formulas"),
  saveFormula: (body) => request("POST", "/api/chart/formulas", body),
  checkFormula: (body) => request("POST", "/api/chart/formulas/check", body),
  deleteFormula: (id) => request("DELETE", `/api/chart/formulas/${encodeURIComponent(id)}`),

  notes: (symbol) => request("GET", `/api/chart/notes?${qs({ symbol })}`),
  saveNote: (symbol, t, text, id) => request("POST", "/api/chart/notes", { symbol, t, text, id }),
  deleteNote: (id) => request("DELETE", `/api/chart/notes/${encodeURIComponent(id)}`),

  layout: () => request("GET", "/api/chart/layout"),
  saveLayout: (layout) => request("PUT", "/api/chart/layout", layout),
  /** 关页面时存布局：keepalive 让请求在页面关掉以后也发得出去，不等回应（布局只有几 KB，在 64 KB 的限制以内）。 */
  saveLayoutNow: (layout) => fetch("/api/chart/layout", { method: "PUT", credentials: "same-origin", keepalive: true,
    headers: { "X-Requested-With": "stockagent", "Content-Type": "application/json" }, body: JSON.stringify(layout) }).catch(() => null),

  compare: (body) => request("POST", "/api/chart/compare", body),
  markers: (params) => request("GET", `/api/chart/markers?${qs(params)}`),
  scan: (body, python = false) => (python ? sendWithToken("POST", "/api/chart/scan", body) : request("POST", "/api/chart/scan", body)),
  dom: (symbol) => request("GET", `/api/chart/dom?${qs({ symbol })}`),
  heatmap: (params) => request("GET", `/api/chart/heatmap?${qs(params)}`),
  profile: (body) => request("POST", "/api/chart/profile", body),

  /** 导出：返回 { blob, filename }。 */
  async exportFile(body, format, python = false) {
    const path = `/api/chart/export?${qs({ format })}`;
    let resp;
    if (python || format === "parquet") resp = await sendWithToken("POST", path, body, true, false, !python);
    else {
      resp = await fetch(path, { method: "POST", credentials: "same-origin",
        headers: { "X-Requested-With": "stockagent", "Content-Type": "application/json" }, body: JSON.stringify(body) })
        .catch(() => { throw new ApiError("连不上服务，请检查网络或确认服务还在运行", 0); });
      if (!resp.ok) {
        const d = await resp.json().catch(() => null);
        throw new ApiError((d && d.error) || `导出没成功（${resp.status}）`, resp.status, d);
      }
    }
    const cd = resp.headers.get("Content-Disposition") || "";
    const m = /filename="([^"]+)"/.exec(cd);
    return { blob: await resp.blob(), filename: m ? m[1] : `chart.${format}` };
  },

  /** 价格行为模块的最近一次分析（画计划线用）。没有这个模块或者没分析过时返回 null。 */
  async paLatest(symbol) {
    const list = await request("GET", `/api/pa/runs?${qs({ symbol, limit: 1 })}`);
    const row = (list.runs || [])[0];
    if (!row || !row.id) return null;
    return request("GET", `/api/pa/runs/${encodeURIComponent(row.id)}`);
  },
};

/** 把一个 Blob 存成文件（浏览器的下载）。 */
export function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}
