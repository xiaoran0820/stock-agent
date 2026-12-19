"""自选表的导入、导出（2026-12-19 起）。

导入分两步：
1. preview：粘贴一串代码或名称（空格、逗号、顿号、分号、竖线、换行隔开都行），或者一份 CSV（第一行是表头时按表头认
   「代码」「名称」「分组」这几列，别的列不管；导出的文件原样导得回来）。逐项去认（名称要搜索，要联网），列出认出来的
   和没认出来的给人核对：按名称认的标出来，并给出搜索到的其他几个候选，可以换；已经在表里的、同一只写了两遍的也标出来。
   这一步什么都不改。
2. import：页面把核对过的代码（和各自的分组）发回来，才往表里加。加还是走 Watchlists.add（每表 200 只的上限、已经在表里的
   跳过都在那里）；CSV 里写了表里没有的分组就新建（分组数到上限的，那一组的股票放进页面选的分组或未分组，并说明）。

导出：CSV，UTF-8 带 BOM（Excel 直接打开中文不乱码），列是 代码、名称、市场、类型、分组，按表里的顺序（先各分组，再未分组）。
代码写带后缀的全称（600519.SH）：Excel 不会把它当数字吞掉前面的 0；单元格以 = + - @ 开头的前面加一个 '，免得
Excel 当公式执行，导入时再去掉。

局限：代码写成纯数字的 CSV 用 Excel 存过以后，前面的 0 会没了（000858 变成 858，会被认成港股 00858），预览里看得出
名字不对，但软件没法替你改回来；名称里带空格的（美股英文名）粘贴时会被拆开，用代码或带表头的 CSV。
"""

from __future__ import annotations

import csv
import io
import re
from typing import Callable

from .db import MAX_ITEMS, NAME_MAX
from .watchlists import WatchlistError, Watchlists

MAX_TEXT = 200_000              # 粘贴或文件的最大字数（200 只的 CSV 远用不了这么多）
MAX_INPUT = 40                  # 一项最长几个字（再长的不会是代码或名称）

SPLIT = re.compile(r"[\s,，、;；|]+")
NUMBERISH = re.compile(r"^[+-]?(?:\d+\.\d+|\.\d+|\d+(?:\.\d+)?%)$|^[+-]\d+(?:\.\d+)?$")    # 价格、涨跌幅：不去查
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")

# 表头里认的列名（去掉空格、引号、大小写以后比）。别家软件导出的自选股表一般是「代码 / 名称」，自己导出的多一列「分组」
HEADERS = {
    "code": {"代码", "证券代码", "股票代码", "品种代码", "code", "symbol", "ticker", "stockcode"},
    "name": {"名称", "证券名称", "股票名称", "简称", "证券简称", "股票简称", "品种名称", "name", "stockname"},
    "group": {"分组", "自选分组", "组", "组名", "group"},
}
ALL_HEADERS = set().union(*HEADERS.values())

MARKET_LABELS = {"CN": "A 股", "HK": "港股", "US": "美股"}
KIND_LABELS = {"stock": "股票", "etf": "ETF", "index": "指数"}


def _norm(cell: str) -> str:
    return re.sub(r"\s+", "", str(cell or "").replace("﻿", "").strip().strip("\"'")).lower()


def _unescape(cell: str) -> str:
    """导出时为了防 Excel 公式加的 '：导入时去掉。"""
    cell = str(cell or "").strip()
    return cell[1:] if len(cell) > 1 and cell[0] == "'" and cell[1] in FORMULA_START else cell


def _group_name(raw) -> str:
    return " ".join(str(raw or "").split())[:NAME_MAX]


def _header(cells: list[str]) -> dict | None:
    keys = [_norm(c) for c in cells]
    cols: dict = {}
    for role, names in HEADERS.items():
        for i, k in enumerate(keys):
            if k in names:
                cols[role] = i
                break
    return cols if ("code" in cols or "name" in cols) else None


def parse(text: str) -> dict:
    """粘贴的文字或 CSV -> {"format": "csv" | "text", "entries": [{"input", "group", "name"}], "skipped": [...],
    "repeats": 写了两遍的项数}。entries 已去重（不分大小写），最多 MAX_ITEMS 项，后面的列进 skipped。"""
    text = str(text or "").replace("﻿", "")
    if len(text) > MAX_TEXT:
        raise WatchlistError(f"内容太长了（最多 {MAX_TEXT // 10000} 万字）；一个自选表最多 {MAX_ITEMS} 只")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise WatchlistError("没有要导入的内容：粘贴一串代码或名称，或者选一个 CSV 文件")
    raw: list[dict] = []
    fmt = "text"
    first = lines[0]
    delim = next((d for d in ("\t", ",", "，", ";") if d in first), None)
    cols = _header(next(csv.reader([first], delimiter=delim))) if delim else None
    if cols:
        fmt = "csv"
        for row in csv.reader(lines[1:], delimiter=delim):
            def cell(role: str) -> str:
                i = cols.get(role)
                return _unescape(row[i]) if i is not None and i < len(row) else ""
            code, name = cell("code"), cell("name")
            if code or name:
                raw.append({"input": code or name, "group": _group_name(cell("group")), "name": name if code else ""})
    else:
        if not delim and _norm(first) in ALL_HEADERS:          # 只有一列、第一行是表头（「代码」）
            lines = lines[1:]
            fmt = "csv"
        for tok in SPLIT.split("\n".join(lines)):
            tok = _unescape(tok)
            if tok:
                raw.append({"input": tok, "group": "", "name": ""})

    entries: list[dict] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    repeats = 0
    for e in raw:
        key = e["input"].casefold()
        if key in seen:
            repeats += 1
            continue
        seen.add(key)
        if len(e["input"]) > MAX_INPUT:
            skipped.append({"input": e["input"][:MAX_INPUT] + "…", "reason": "太长了，不像代码或名称"})
        elif NUMBERISH.match(e["input"]):
            skipped.append({"input": e["input"], "reason": "看着像价格或涨跌幅，没有去查"})
        elif len(entries) >= MAX_ITEMS:
            skipped.append({"input": e["input"], "reason": f"一次最多导入 {MAX_ITEMS} 项，后面的没有看"})
        else:
            entries.append(e)
    return {"format": fmt, "entries": entries, "skipped": skipped, "repeats": repeats}


def preview(wl: Watchlists, list_id: int, text: str, lookup: Callable[[list[str]], list[dict]]) -> dict:
    """认一遍，什么都不改。lookup 和 Watchlists 的一样，另外可以带 match（code / name）、exact（名称完全对得上）、
    options（按名称搜到的别的候选）。"""
    view = wl.view(list_id)
    parsed = parse(text)
    entries = parsed["entries"]
    found = {f.get("input"): f for f in (lookup([e["input"] for e in entries]) if entries else [])}
    have = {i["symbol"] for g in view["groups"] for i in g["items"]} | {i["symbol"] for i in view["ungrouped"]}
    recognized: list[dict] = []
    unrecognized = list(parsed["skipped"])
    by_symbol: dict[str, dict] = {}
    for e in entries:
        f = found.get(e["input"]) or {}
        if f.get("error") or not f.get("symbol"):
            unrecognized.append({"input": e["input"], "reason": f.get("error") or "认不出这只股票"})
            continue
        sym = f["symbol"]
        if sym in by_symbol:                                    # 代码和名称各写了一遍，认出来是同一只
            by_symbol[sym]["also"].append(e["input"])
            continue
        options = [o for o in (f.get("options") or []) if o.get("symbol") and o["symbol"] != sym][:5]
        item = {"input": e["input"], "symbol": sym, "name": f.get("name") or sym, "market": f.get("market") or "",
                "kind": f.get("kind") or "stock", "match": f.get("match") or "code",
                "exact": bool(f.get("exact", f.get("match") != "name")), "options": options,
                "group": e["group"], "file_name": e["name"], "in_list": sym in have, "also": []}
        by_symbol[sym] = item
        recognized.append(item)
    existing = {g["name"] for g in view["groups"]}
    wanted = list(dict.fromkeys(r["group"] for r in recognized if r["group"] and not r["in_list"]))   # 已经在表里的不会再加
    return {"list": view["list"], "format": parsed["format"], "recognized": recognized, "unrecognized": unrecognized,
            "repeats": parsed["repeats"], "new_groups": [g for g in wanted if g not in existing],
            "room": max(0, MAX_ITEMS - len(have))}


def import_items(wl: Watchlists, list_id: int, items: list[dict], group_id: int | None = None) -> dict:
    """把核对过的代码加进表：items = [{"symbol", "group"}]，group 是分组的名字（没有就新建）；没写分组的放进 group_id。"""
    view = wl.view(list_id)
    wl._check_group(list_id, group_id)
    items = [i for i in items if str(i.get("symbol") or "").strip()]
    if not items:
        raise WatchlistError("没有要导入的股票")
    if len(items) > MAX_ITEMS:
        raise WatchlistError(f"一次最多导入 {MAX_ITEMS} 只")
    by_name = {g["name"]: g["id"] for g in view["groups"]}
    buckets: dict = {}
    created: list[str] = []
    notes: list[str] = []
    for it in items:
        gname = _group_name(it.get("group"))
        gid = group_id
        if gname:
            if gname not in by_name:
                try:
                    v = wl.add_group(list_id, gname)
                    by_name.update({g["name"]: g["id"] for g in v["groups"]})
                    created.append(gname)
                except WatchlistError as exc:                   # 分组数到上限了：这一组放进选的分组或未分组
                    notes.append(f"分组「{gname}」没建成（{exc}），这一组的股票放在了{'选的分组' if group_id else '未分组'}")
                    by_name[gname] = group_id
            gid = by_name[gname]
        buckets.setdefault(gid, []).append(str(it["symbol"]).strip()[:MAX_INPUT])
    added: list[str] = []
    skipped: list[dict] = []
    result = view
    for gid, symbols in buckets.items():
        res = wl.add(list_id, symbols, gid)
        added += res["added"]
        skipped += res["skipped"]
        result = res["view"]
    return {"added": added, "skipped": skipped, "groups_created": created, "notes": notes, "view": result}


def _cell(text) -> str:
    text = str(text or "")
    return "'" + text if text.startswith(FORMULA_START) else text


def export_csv(wl: Watchlists, list_id: int) -> tuple[str, bytes]:
    """(文件名, 内容)。"""
    view = wl.view(list_id)
    buf = io.StringIO()
    out = csv.writer(buf, lineterminator="\r\n")
    out.writerow(["代码", "名称", "市场", "类型", "分组"])
    rows = [(i, g["name"]) for g in view["groups"] for i in g["items"]] + [(i, "") for i in view["ungrouped"]]
    for item, group in rows:
        out.writerow([_cell(item["symbol"]), _cell(item.get("name") or ""),
                      MARKET_LABELS.get(item.get("market") or "", item.get("market") or ""),
                      KIND_LABELS.get(item.get("kind") or "", item.get("kind") or ""), _cell(group)])
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", view["list"]["name"]).strip("_") or "watchlist"
    return f"{name}.csv", ("﻿" + buf.getvalue()).encode("utf-8")
