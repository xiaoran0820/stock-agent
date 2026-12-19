// 看板（行情模块）用的接口：后端在 stockagent/server/market/api.py，路由都在 /api/market/ 下（分时用原来的 /api/minute）。
// 写操作经 ../api.js 的 request 自动带防跨站的请求头；失败抛 ApiError，message 是给人看的中文。

import { request } from "../api.js";

const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : "";
};

const enc = encodeURIComponent;

export const m2 = {
  meta: () => request("GET", "/api/market/meta"),

  // 总览
  board: (id) => request("GET", `/api/market/board/${enc(id)}`),
  breadth: (market) => request("GET", `/api/market/breadth${qs({ market })}`),
  movers: (market, kind, limit) => request("GET", `/api/market/movers${qs({ market, kind, limit })}`),
  heatmap: (market, kind, size) => request("GET", `/api/market/heatmap${qs({ market, kind, size })}`),
  sectorMembers: (code) => request("GET", `/api/market/heatmap/members${qs({ code })}`),
  minute: (symbol) => request("GET", `/api/minute${qs({ symbol })}`),
  crypto: (limit) => request("GET", `/api/market/crypto${qs({ limit })}`),
  cryptoKlines: (symbol, interval, limit) => request("GET", `/api/market/crypto/klines${qs({ symbol, interval, limit })}`),

  // 事件
  events: ({ start, days, types, markets, importance }) => request("GET", `/api/market/events${qs({
    start, days, types: types && types.join(","), markets: markets && markets.join(","), importance })}`),
  watchEvents: (listId, back, ahead) => request("GET", `/api/market/events/watchlist${qs({ list_id: listId, back, ahead })}`),

  // 自选表
  lists: () => request("GET", "/api/market/watchlists"),
  createList: (name) => request("POST", "/api/market/watchlists", { name }),
  renameList: (id, name) => request("PATCH", `/api/market/watchlists/${id}`, { name }),
  deleteList: (id) => request("DELETE", `/api/market/watchlists/${id}`),
  list: (id, quotes = false) => request("GET", `/api/market/watchlists/${id}${qs({ quotes: quotes ? "true" : null })}`),
  addItems: (id, symbols, groupId = null) => request("POST", `/api/market/watchlists/${id}/items`, { symbols, group_id: groupId }),
  removeItem: (id, symbol) => request("DELETE", `/api/market/watchlists/${id}/items/${enc(symbol)}`),
  addGroup: (id, name) => request("POST", `/api/market/watchlists/${id}/groups`, { name }),
  updateGroup: (id, gid, patch) => request("PATCH", `/api/market/watchlists/${id}/groups/${gid}`, patch),
  deleteGroup: (id, gid) => request("DELETE", `/api/market/watchlists/${id}/groups/${gid}`),
  layout: (id, groups, ungrouped) => request("PUT", `/api/market/watchlists/${id}/layout`, { groups, ungrouped }),
  // 导入先预览（什么都不改），核对好了再加；导出是 CSV 文件（watch_io.py）
  importPreview: (id, text) => request("POST", `/api/market/watchlists/${id}/import/preview`, { text }),
  importItems: (id, items, groupId = null) => request("POST", `/api/market/watchlists/${id}/import`, { items, group_id: groupId }),
  exportList: async (id) => {
    const resp = await fetch(`/api/market/watchlists/${id}/export.csv`, { credentials: "same-origin" });
    if (!resp.ok) {
      let message = `导出失败（${resp.status}）`;
      try { message = (await resp.json()).error || message; } catch (e) { /* 不是 JSON */ }
      throw new Error(message);
    }
    const m = (resp.headers.get("Content-Disposition") || "").match(/filename\*=UTF-8''([^;]+)/i);
    let filename = `watchlist-${id}.csv`;
    if (m) { try { filename = decodeURIComponent(m[1]); } catch (e) { /* 用默认的名字 */ } }
    return { blob: await resp.blob(), filename };
  },

  // 公式选股
  formulaMeta: () => request("GET", "/api/market/formula/meta"),
  formulaCheck: (formula, universe) => request("POST", "/api/market/formula/check", { formula, universe }),
  formulaRun: (body) => request("POST", "/api/market/formula/run", body),
  formulaRuns: (limit = 50) => request("GET", `/api/market/formula/runs${qs({ limit })}`),
  formulaRecord: (key) => request("GET", `/api/market/formula/runs/${enc(key)}`),

  // 数据源
  sources: () => request("GET", "/api/market/sources"),
  testSource: (id) => request("POST", `/api/market/sources/${enc(id)}/test`),

  // 可以登记的数据源（server/market/providers.py）：默认关着；密钥只写不读
  providers: () => request("GET", "/api/market/providers"),
  updateProvider: (id, patch) => request("PUT", `/api/market/providers/${enc(id)}`, patch),
  testProvider: (id) => request("POST", `/api/market/providers/${enc(id)}/test`),
  providerQuote: (id, symbols) => request("GET", `/api/market/providers/${enc(id)}/quote${qs({ symbols: symbols.join(",") })}`),
  providerBars: (id, symbol, interval, count) => request("GET", `/api/market/providers/${enc(id)}/bars${qs({ symbol, interval, count })}`),
  coingeckoTop: (limit) => request("GET", `/api/market/providers/coingecko/top${qs({ limit })}`),
  // 看板里用上登记的数据源（server/market/board_extras.py）：没打开的那家只回 offers
  boardExtras: (board, part) => request("GET", `/api/market/board/${enc(board)}/extras${qs({ part })}`),

  // 订单流的录制（字段见 docs/tx-market-notes.md 第 5 节）
  recordings: () => request("GET", "/api/market/recordings"),
  startRecording: (symbol, book = true, name = "") => request("POST", "/api/market/recordings", { symbol, book, name }),
  stopRecording: (symbol) => request("POST", `/api/market/recordings/${enc(symbol)}/stop`),
  deleteRecording: (symbol) => request("DELETE", `/api/market/recordings/${enc(symbol)}`),
};

/** 个股详情页的地址（原来的行情页）：名字、代码在各处都做成能点过去的链接。 */
export const stockHref = (symbol) => `#/market/${enc(symbol)}`;

// 把名字夹进一句中文里：只在名字的西文、数字那头挨着汉字的地方留空格，中文和中文之间不留（「测一下 Binance 公开行情」
// 「沪深300 的 300 只里」「已把贵州茅台加入默认自选」）；挨着全角标点的不留。
const latin = (ch) => /[A-Za-z0-9]/.test(ch || "");
const han = (ch) => /[\u3400-\u9fff]/.test(ch || "");

/** 名字两头要不要空格：[左, 右]，前后都是汉字时用。 */
export function spaces(name) {
  const s = String(name ?? "");
  return [latin(s[0]) ? " " : "", latin(s.slice(-1)) ? " " : ""];
}

/** before + name + after，只在名字的西文、数字那头挨着汉字时补空格。before、after 可以是空串。 */
export function around(before, name, after = "") {
  const s = String(name ?? "");
  return `${before}${han(before.slice(-1)) && latin(s[0]) ? " " : ""}${s}${han(after[0]) && latin(s.slice(-1)) ? " " : ""}${after}`;
}

/** 后端给的 ISO 时间（带时区）→ "12-08 19:23"。 */
export function shortTime(iso) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(iso || "");
  return m ? `${m[2]}-${m[3]} ${m[4]}:${m[5]}` : "";
}
