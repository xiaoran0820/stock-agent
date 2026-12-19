// 复盘模块的接口（后端 stockagent/server/review/api.py）。

import { request } from "../api.js";

const enc = encodeURIComponent;

export const reviewApi = {
  /** 最近一个收完盘的交易日的复盘：存过的直接给，没有就现生成（第一次要几十秒）。refresh：重新生成。 */
  latest: (refresh = false) => request("POST", "/api/review/daily", { refresh }),
  day: (date) => request("GET", `/api/review/daily/${enc(date)}`),
  list: (limit = 120, before = null) => request("GET", `/api/review/daily/list?limit=${limit}${before ? `&before=${enc(before)}` : ""}`),
  stock: (symbol, refresh = false) => request("GET", `/api/review/stock/${enc(symbol)}${refresh ? "?refresh=true" : ""}`),
  /** 「多空对照」能不能用：助手模块的技能里有没有开着的这一个（自带的，或者用户写的同名的）。 */
  skills: () => request("GET", "/api/agent/skills"),
};

/** 把一段文字存成文件（浏览器的下载）。 */
export function saveText(text, filename, type = "text/markdown;charset=utf-8") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}
