// 价格行为模块的接口（后端 server/pa/api.py，形状照终端版方案 5.7 和 8.2~8.4）。

import { request } from "../api.js";

const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  return u.toString();
};
const id = (rid) => encodeURIComponent(rid);

export const pa = {
  /** 题目、字段解释、局限、四档倾向、周期……给人看的文字都在这里，页面不另写。 */
  meta: () => request("GET", "/api/pa/meta"),
  /** 分析一次（存成一条记录；同一只股票、同一天、同样的条件再分析一次是更新那一条）。 */
  analyze: (body) => request("POST", "/api/pa/analyze", body),
  runs: (symbol, limit = 50) => request("GET", "/api/pa/runs?" + qs({ symbol, limit })),
  run: (rid) => request("GET", `/api/pa/runs/${id(rid)}`),
  track: (rid) => request("GET", `/api/pa/runs/${id(rid)}/track`),
  remove: (rid) => request("DELETE", `/api/pa/runs/${id(rid)}`),
  experience: () => request("GET", "/api/pa/experience"),
  predictionStats: (symbol, timeframe) => request("GET", "/api/pa/predictions/stats?" + qs({ symbol, timeframe })),
};
