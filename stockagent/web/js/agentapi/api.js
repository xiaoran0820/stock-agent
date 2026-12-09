// 「工具和调用记录」页用的接口：后端是 server/agent_api（后端会话），说明在那个包 api.py 的开头。都是只读的 GET。

import { request } from "../api.js";

const qs = (q) => new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== null && v !== "")).toString();

export const tc = {
  /** 工具目录：tools（每个工具的标签、来源、外部 AI 能不能直接调）、labels（标签、结果的名字和说明）、mcp（怎么接）、limit_chars */
  tools: () => request("GET", "/api/tools"),
  /** 调用记录，最近的在前：{calls, more, retention_days}。q：limit、origin、tool、state、before（上一页最后一条的 id） */
  calls: (q = {}) => request("GET", `/api/calls?${qs(q)}`),
  /** 留着的这 30 天里的计数：{total, by_state, by_origin, tools: [{tool, calls, error, not_run, last}], last, retention_days} */
  summary: () => request("GET", "/api/calls/summary"),
};
