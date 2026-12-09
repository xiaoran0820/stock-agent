// 后端接口封装。写操作都带自定义请求头（后端据此拒绝跨站伪造的请求）。

export class ApiError extends Error {
  constructor(message, status, data = null) {
    super(message);
    this.status = status;
    this.data = data;           // 出错时后端回的整个 JSON（比如工作区 409 时带着别处存的那份 current）
  }
}

/** 发一个接口请求：写操作自动带防跨站的请求头，失败抛 ApiError（message 是给人看的中文，status 是 HTTP 状态码）。
 *  各模块的页面也用它（docs/terminal-ui-notes.md 第 1 节）。 */
export async function request(method, path, body) {
  const init = { method, headers: {}, credentials: "same-origin" };
  if (method !== "GET") init.headers["X-Requested-With"] = "stockagent";
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch(path, init);
  } catch (e) {
    // iPhone 版的服务就在 App 里，连不上多半是切到后台时被系统暂停了，重试就好
    throw new ApiError(window.kanpanShell ? "连接被打断了（App 切到后台时会被系统暂停），请重试"
      : "连不上服务，请检查网络或确认服务还在运行", 0);
  }
  let data = null;
  try {
    data = await resp.json();
  } catch (e) { /* 非 JSON 响应 */ }
  if (!resp.ok) {
    if (resp.status === 401 && path !== "/api/login") window.dispatchEvent(new Event("auth-required"));
    let message = data && data.error;
    if (!message && data && Array.isArray(data.detail)) message = "输入的内容不符合要求";
    throw new ApiError(message || `请求失败（${resp.status}）`, resp.status, data);
  }
  return data;
}

const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  return u.toString();
};

export const api = {
  status: () => request("GET", "/api/status"),
  login: (password) => request("POST", "/api/login", { password }),
  logout: () => request("POST", "/api/logout"),

  ai: () => request("GET", "/api/ai"),
  aiSave: (body) => request("PUT", "/api/ai", body),          // 后端会先实际连一次，连通了才保存
  aiClear: () => request("DELETE", "/api/ai"),
  aiModels: (body) => request("POST", "/api/ai/models", body),  // 照表单里现填的内容问服务商有哪些模型，不保存

  overview: () => request("GET", "/api/overview"),
  search: (q) => request("GET", "/api/search?" + qs({ q })),
  quotes: (symbols) => request("GET", "/api/quotes?" + qs({ symbols: symbols.join(",") })),
  history: (symbol, period = "day", count = 250) => request("GET", "/api/history?" + qs({ symbol, period, count })),
  indicators: (symbol) => request("GET", "/api/indicators?" + qs({ symbol })),
  stockNews: (symbol, limit = 20) => request("GET", "/api/news/stock?" + qs({ symbol, limit })),
  marketNews: (limit = 50, keyword, important) =>
    request("GET", "/api/news/market?" + qs({ limit, keyword, important: important ? "true" : undefined })),
  announcements: (symbol) => request("GET", "/api/announcements?" + qs({ symbol })),

  watchlist: () => request("GET", "/api/watchlist"),
  watchAdd: (symbol) => request("POST", "/api/watchlist", { symbol }),
  watchRemove: (symbol) => request("DELETE", "/api/watchlist/" + encodeURIComponent(symbol)),

  strategies: () => request("GET", "/api/strategies"),
  backtest: (body) => request("POST", "/api/backtest", body),
  compare: (body) => request("POST", "/api/backtest/compare", body),
  optimize: (body) => request("POST", "/api/backtest/optimize", body),
  rl: (body) => request("POST", "/api/backtest/rl", body),          // 强化学习：训练要几秒到十几秒
  artifacts: (kind) => request("GET", "/api/artifacts?" + qs({ kind })),
  artifact: (id) => request("GET", "/api/artifacts/" + encodeURIComponent(id)),

  // 选股和策略信号（docs/strategy-plan.md 第 6 节）。选股第一次取全部 A 股、港股主板要几秒到十几秒
  screenMeta: () => request("GET", "/api/screen/meta"),
  screen: (body) => request("POST", "/api/screen", body),
  screenRuns: (limit = 50) => request("GET", "/api/screen/runs?" + qs({ limit })),
  screenRun: (id) => request("GET", "/api/screen/runs/" + encodeURIComponent(id)),
  screenTrack: (id) => request("GET", `/api/screen/runs/${encodeURIComponent(id)}/track`),
  screenDelete: (id) => request("DELETE", "/api/screen/runs/" + encodeURIComponent(id)),
  signals: (symbol, strategy, params) =>
    request("GET", "/api/signals?" + qs({ symbol, strategy, params: params ? JSON.stringify(params) : undefined })),
  signalsWatchlist: (strategy, params) =>
    request("GET", "/api/signals/watchlist?" + qs({ strategy, params: params ? JSON.stringify(params) : undefined })),

  // 工具目录和调用记录（设置 → 外部 AI；后端 server/agent_api，iPhone 版没有）
  tools: () => request("GET", "/api/tools"),
  callsSummary: () => request("GET", "/api/calls/summary"),         // 设置页「外部 AI」那几行的小字；调用记录本身在「工具和调用记录」页

  conversations: () => request("GET", "/api/conversations"),
  createConversation: () => request("POST", "/api/conversations"),
  conversation: (id) => request("GET", "/api/conversations/" + encodeURIComponent(id)),
  deleteConversation: (id) => request("DELETE", "/api/conversations/" + encodeURIComponent(id)),
  sendMessage: (id, text) => request("POST", `/api/conversations/${encodeURIComponent(id)}/messages`, { text }),
  stop: (id) => request("POST", `/api/conversations/${encodeURIComponent(id)}/stop`),
};

/** 订阅一轮对话的实时事件（SSE）。返回取消订阅的函数。 */
export function subscribe(conversationId, after, onEvent, onDrop) {
  const es = new EventSource(`/api/conversations/${encodeURIComponent(conversationId)}/events?after=${after}`);
  let closed = false;
  es.onmessage = (e) => {
    let event;
    try {
      event = JSON.parse(e.data);
    } catch (err) {
      return;
    }
    onEvent(event);
    if (event.type === "done") {
      closed = true;
      es.close();
    }
  };
  es.onerror = () => {
    // 不用浏览器自带的自动重连：它会从旧的序号重放。交给上层按最新序号重新订阅。
    es.close();
    if (!closed) {
      closed = true;
      onDrop();
    }
  };
  return () => {
    closed = true;
    es.close();
  };
}
