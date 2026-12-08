// 图表页自己的图标：画线工具、回放、截图这些 ui.js 里没有的。照 ui.js 的规矩画：24 网格、线宽 1.7、圆头圆角，一条 path。
// 通用的（关闭、加减、删除、链接、旗子……）直接用 ui.js 的 icon()。

const PATHS = {
  cursor: "M7 4.5v13.3l3.5-3.4 2.5 5.3 2.1-1-2.5-5.2h4.9z",
  trendline: "M4.4 18a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M16.4 6a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M7.1 16.9L16.9 7.1",
  ray: "M4.4 18a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M7.1 16.9L20.5 3.5",
  extended: "M7.4 15a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M13.4 9a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M3 21l4.9-4.9M10.1 13.9l3.8-3.8M16.1 7.9L21 3",
  hline: "M10.4 12a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M3 12h7.4M13.6 12H21",
  hray: "M4.4 12a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M7.6 12H21",
  vline: "M10.4 12a1.6 1.6 0 1 0 3.2 0 1.6 1.6 0 1 0-3.2 0M12 3v7.4M12 13.6V21",
  channel: "M3.5 14.5L15 4M9 20L20.5 9.5",
  rect: "M5 6.5h14v11H5z",
  fib: "M4 5h16M4 10.5h16M4 14h16M4 19h16",
  text: "M6 6h12M12 6v13M9.5 19h5",
  measure: "M3.5 15.5l12-12 5 5-12 12zM7 12l2 2M10 9l2 2M13 6l2 2",
  vprofile: "M5 4.5v15M5 7h6M5 10.5h11M5 14h8M5 17.5h4",
  arrow: "M5 19L18 6M11 6h7v7",
  undo: "M9 6.5L5 10.5l4 4M5 10.5h9.5a4.5 4.5 0 0 1 0 9H12",
  redo: "M15 6.5l4 4-4 4M19 10.5H9.5a4.5 4.5 0 0 0 0 9H12",
  magnet: "M6 4.5h3.6V12a2.4 2.4 0 0 0 4.8 0V4.5H18V12a6 6 0 0 1-12 0zM6 8.5h3.6M14.4 8.5H18",
  eye: "M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12zM9.2 12a2.8 2.8 0 1 0 5.6 0 2.8 2.8 0 1 0-5.6 0",
  eyeOff: "M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12zM9.2 12a2.8 2.8 0 1 0 5.6 0 2.8 2.8 0 1 0-5.6 0M4 4l16 16",
  lock: "M7.5 11V8a4.5 4.5 0 0 1 9 0v3M5.5 11h13v9h-13z",
  unlock: "M7.5 11V8a4.5 4.5 0 0 1 8.7-1.6M5.5 11h13v9h-13z",
  camera: "M4 8h3.5L9 5.5h6L16.5 8H20v11H4zM8.8 13.2a3.2 3.2 0 1 0 6.4 0 3.2 3.2 0 1 0-6.4 0",
  download: "M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19.5h14",
  bell: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 2h-15zM10 20.5h4",
  play: "M8 5.5v13l10-6.5z",
  pause: "M8.5 5.5v13M15.5 5.5v13",
  stepFwd: "M6.5 5.5v13l8-6.5zM17.5 5.5v13",
  stepBack: "M17.5 5.5v13l-8-6.5zM6.5 5.5v13",
  replay: "M4.5 12a7.5 7.5 0 1 0 2.2-5.3M4.5 4.5v3h3M10 9v6l5-3z",
  compare: "M4 17l5-5 4 3 7-8M4 12.5l5 1.5 4-3.5 7 2.5",
  indicator: "M3 14c2.5 0 2.5-6 5-6s2.5 8 5 8 2.5-6 5-6 2.5 3 3 3",
  template: "M5 4.5h14v15H5zM8.5 8.5h7M8.5 12h7M8.5 15.5h4",
  book: "M6.5 4v16M17.5 4v16M6.5 8h11M6.5 12h11M6.5 16h11",
  scan: "M4 12a8 8 0 1 0 16 0 8 8 0 1 0-16 0M12 12l5-5M12 4v2M12 18v2M4 12h2M18 12h2",
  note: "M6 4.5h9l3.5 3.5v11.5H6zM15 4.5V8h3.5M9 12h6M9 15.5h4",
  maximize: "M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5",
  code: "M9 7l-5 5 5 5M15 7l5 5-5 5",
  footprint: "M6 4v16M18 4v16M12 4v16M6 8h12M6 12h12M6 16h12",
  heatmap: "M4 5h16v14H4zM4 9.7h16M4 14.3h16M9.3 5v14M14.7 5v14",
  layout: "M4 5h16v14H4zM12 5v14M4 12h16",
  crosshair: "M12 3v6M12 15v6M3 12h6M15 12h6",
  range: "M4 12h16M4 8v8M20 8v8",
  candles: "M8 4v3M8 15v5M6 7h4v8H6zM16 6v4M16 16v3M14 10h4v6h-4z",
};

export function cicon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.7");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", PATHS[name] || "");
  svg.append(path);
  return svg;
}

/** 布局按钮上的小图：几块格子怎么排（和 LAYOUTS 的 cols / rows 一致）。 */
export function layoutIcon(cols, rows) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.5");
  svg.setAttribute("aria-hidden", "true");
  const W = 16, H = 14, x0 = 4, y0 = 5;
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      rect.setAttribute("x", (x0 + (W / cols) * c).toFixed(2));
      rect.setAttribute("y", (y0 + (H / rows) * r).toFixed(2));
      rect.setAttribute("width", (W / cols).toFixed(2));
      rect.setAttribute("height", (H / rows).toFixed(2));
      rect.setAttribute("rx", "0.6");
      svg.append(rect);
    }
  }
  return svg;
}
