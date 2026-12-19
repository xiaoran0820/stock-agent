// 盘面用的接口：后端在 stockagent/server/pulse/api.py，路由都在 /api/pulse/ 下，全部只读。
// 失败抛 ../api.js 的 ApiError，message 是后端给的中文原因（被限流、那天没有数……）。

import { request } from "../api.js";

const qs = (params) => {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") u.set(k, v);
  const s = u.toString();
  return s ? `?${s}` : "";
};

export const pulseApi = {
  meta: () => request("GET", "/api/pulse/meta"),
  limit: (date) => request("GET", `/api/pulse/limit${qs({ date })}`),
  billboard: (date) => request("GET", `/api/pulse/billboard${qs({ date })}`),
  seats: (date, symbol) => request("GET", `/api/pulse/billboard/seats${qs({ date, symbol })}`),
  stockBillboard: (symbol) => request("GET", `/api/pulse/billboard/stock${qs({ symbol })}`),
  sectors: (kind, limit) => request("GET", `/api/pulse/flow/sectors${qs({ kind, limit })}`),
  stockFlow: (symbol, days) => request("GET", `/api/pulse/flow/stock${qs({ symbol, days })}`),
};
