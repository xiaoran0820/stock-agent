// 设置分两层（方案 8.5）：全局的存在这台设备上（localStorage），每个工作区可以单独改其中几项，存在工作区里、跟着它走
// （和面板一样，改了要保存）。
//
// 能按工作区单独改的只有 SCOPED 里这几项；后端 server/workspace/store.py 的 SETTINGS 是同一份，tests/test_workspace.py 核对两边。
// AI 接口、外部 AI、访问口令这些和这台电脑上的配置或共用的数据有关，只能全局设置。
//
// 生效的值：宽屏（内容区是工作区）时，当前工作区单独设了就用它的，没设就用全局的；窄屏一页一页地显示时没有工作区，只用全局的。
// 页面刚打开、脚本还没载完时 theme-init.js 就要知道当前工作区设了什么（不然先按全局的画一遍、再闪成工作区的），
// 所以当前工作区的这几项另存一份在本机（LOOK_KEY），由 main.js 跟着换。

import { readPref, writePref } from "../ui.js";

export const SCOPED = {
  theme: { label: "外观", pref: "sa-theme", fallback: "dark", values: ["dark", "light", "auto"],
    names: { dark: "深色", light: "浅色", auto: "跟随系统" } },
  updown: { label: "涨跌颜色", pref: "sa-updown", fallback: "red-up", values: ["red-up", "green-up"],
    names: { "red-up": "红涨绿跌", "green-up": "绿涨红跌" }, hint: "A 股、港股习惯红涨绿跌；美股习惯相反" },
};

export const LOOK_KEY = "sa-ws-look";

const valid = (key, v) => Boolean(SCOPED[key]) && SCOPED[key].values.includes(v);

/** 全局的值（这台设备上存的；没存过是默认值）。 */
export function globalValue(key) {
  const v = readPref(SCOPED[key].pref);
  return valid(key, v) ? v : SCOPED[key].fallback;
}

/** 工作区设置里合规矩的那几项（不认识的、值不对的丢掉）。 */
export function clean(settings) {
  const out = {};
  for (const [k, v] of Object.entries(settings || {})) if (valid(k, v)) out[k] = v;
  return out;
}

/** 这一项在工作区里单独设了没有。 */
export const overrides = (key, settings) => Boolean(settings) && valid(key, settings[key]);

/** 现在生效的值。settings 是当前工作区的设置；窄屏、没有工作区时传 null。 */
export const effective = (key, settings) => (overrides(key, settings) ? settings[key] : globalValue(key));

/** 把当前工作区单独设的那几项存给 theme-init.js（没有就删掉）。settings 为 null：现在不用工作区的。 */
export function publishLook(settings) {
  const look = clean(settings);
  writePref(LOOK_KEY, Object.keys(look).length ? JSON.stringify(look) : null);
}
