"""把存下来的每日复盘转成 Markdown（下载、复制、给助手看）和一段纯文字（发到通知渠道）。读的时候现转，不存。

只摆数，不加评语：用词守着 docs/qfin-plan.md 第 3 节，`tests/test_review_daily.py` 用 `_no_recommending` 查。
"""

from __future__ import annotations

from datetime import date, datetime

from ...markets import CN_TZ, DAY_BAR_FINAL
from . import texts

LIMIT_TEXT = {"up": "涨停", "down": "跌停", "broken": "炸板"}


# ---------------------------------------------------------------- 数字 ----

def pct(x, digits: int = 2, signed: bool = True) -> str:
    if x is None:
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:+.{digits}f}%" if signed else f"{v:.{digits}f}%"


def num(x, digits: int = 2) -> str:
    if x is None:
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    return f"{v:,.{digits}f}"


def big(x, signed: bool = False) -> str:
    """金额（元）写成「亿 / 万」。"""
    if x is None:
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "—"
    sign = ("+" if v > 0 else "-" if v < 0 else "") if signed else ("-" if v < 0 else "")
    a = abs(v)
    if a >= 1e8:
        body = f"{a / 1e8:.2f} 亿"
    elif a >= 1e4:
        body = f"{a / 1e4:.0f} 万"
    else:
        body = f"{a:.0f}"
    return sign + body


def _cell(x) -> str:
    return str(x if x is not None else "—").replace("|", "\\|").replace("\n", " ")


def _table(head: list[str], rows: list[list], right: set[int] = frozenset()) -> list[str]:
    out = ["| " + " | ".join(head) + " |",
           "|" + "|".join("---:" if i in right else "---" for i in range(len(head))) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out


# ---------------------------------------------------------------- 各段 ----

def _pulse_lines(sec: dict) -> list[str]:
    lines = []
    lim = sec.get("limit")
    if lim:
        rate = lim.get("broken_rate")
        rate_text = f"（炸板率 {rate * 100:.0f}%）" if isinstance(rate, (int, float)) else ""
        lines.append(f"涨停 {lim.get('up', '—')}、跌停 {lim.get('down', '—')}、炸板 {lim.get('broken', '—')}{rate_text}，"
                     f"最高 {lim.get('max_boards', '—')} 连板。")
        ladder = [x for x in lim.get("ladder") or [] if isinstance(x, dict)]
        if ladder:
            parts = []
            for x in ladder[:6]:
                names = "、".join(str(n) for n in (x.get("names") or [])[:5])
                more = "等" if len(x.get("names") or []) > 5 else ""
                parts.append(f"{x.get('boards')} 板 {x.get('count')} 只" + (f"（{names}{more}）" if names else ""))
            lines.append("连板梯队：" + "；".join(parts) + "。")
    else:
        lines.append("涨停梯队、炸板：没取到。")
    bb = sec.get("billboard")
    if bb:
        top = [x for x in bb.get("top") or [] if isinstance(x, dict)]
        text = f"龙虎榜 {bb.get('count', '—')} 只"
        if top:
            text += "，净买入最多的：" + "；".join(
                f"{x.get('name') or x.get('symbol')} {big(x.get('net_buy'), signed=True)}"
                + (f"（{x.get('reason')}）" if x.get("reason") else "") for x in top[:5])
        lines.append(text + "。")
    else:
        lines.append("龙虎榜：没取到。")
    flow = sec.get("flow")
    if flow:
        def side(rows):
            return "、".join(f"{r.get('name')} {big(r.get('net'), signed=True)}" for r in rows if isinstance(r, dict)) or "—"
        lines.append(f"行业主力资金（数据方估算）：净流入最多 {side(flow.get('industry_top') or [])}；"
                     f"净流出最多 {side(flow.get('industry_bottom') or [])}。")
    else:
        lines.append("行业资金：没取到。")
    return lines


def _sector_side(rows: list[dict]) -> str:
    return "、".join(f"{r.get('name')} {pct(r.get('change_pct'))}" for r in rows if isinstance(r, dict)) or "—"


def _signal_cell(it: dict) -> tuple[str, str]:
    s = it.get("signals") or {}
    total = s.get("total") or 0
    states = f"{s.get('hold', 0)} / {s.get('partial', 0)} / {s.get('flat', 0)}" if total else "—"
    changed = "；".join(f"{c.get('title')} {c.get('text')}" for c in s.get("changed") or []) or "—"
    return states, changed


def _missing_line(sec: dict) -> str:
    text = f"{texts.SKIPPED_SECTION}：{sec.get('reason')}"
    return text


def _reused_line(sec: dict) -> str | None:
    if not sec.get("reused_from"):
        return None
    when = str(sec["reused_from"]).replace("T", " ")[:16]
    return f"这一段是 {when} 生成时取到的（这次{sec.get('reuse_reason') or '没取到'}）。"


COMPACT_ROWS = 5                 # 紧凑写法里自选股表只列涨幅、跌幅前几只和信号变了的


def markdown(report: dict, compact: bool = False) -> str:
    """一份复盘的 Markdown。compact：给模型、结果太长时用，省掉各段的说明、分布表，自选股只列一部分。"""
    s = report["sections"]
    gen = str(report.get("generated_at") or "").replace("T", " ")[:16]
    out = [f"# 每日复盘 · {report['date']}（周{report.get('weekday', '')}）", ""]
    if report.get("headline"):
        out += [f"> {report['headline']}", ""]
    out.append(f"生成于 {gen}（北京时间），按写明的规则汇总，不用模型。")
    if report.get("missing"):
        out.append("没取到的段：" + "；".join(f"{m['title']}（{m['reason']}）" for m in report["missing"]) + "。")
    out.append("")

    def head(key: str) -> None:
        out.extend([f"## {texts.DAILY_SECTIONS[key]}", ""])
        line = _reused_line(s[key])
        if line:
            out.extend([f"*{line}*", ""])

    def notes(sec: dict) -> None:
        if compact:
            return
        extra = [n for n in sec.get("notes") or [] if n]
        if extra:
            out.extend([*(f"- 说明：{n}" for n in extra), ""])

    # 指数
    head("indexes")
    sec = s["indexes"]
    if sec.get("status") == "ok":
        out += _table(["指数", "日期", "收盘", "涨跌幅", "5 日"],
                      [[i["name"], i["date"], num(i["close"]), pct(i["change_pct"]), pct(i["change_5d_pct"])]
                       for i in sec["items"]], right={2, 3, 4})
        out.append("")
        notes(sec)
    else:
        out += [_missing_line(sec), ""]

    # 涨跌家数
    head("breadth")
    sec = s["breadth"]
    if sec.get("status") == "ok":
        b = sec["data"]
        line = (f"{b.get('universe') or '全部 A 股'}：上涨 {b.get('up')}、下跌 {b.get('down')}、平 {b.get('flat')}、"
                f"停牌 {b.get('suspended')}")
        if b.get("limit_up") is not None:
            line += f"；涨停 {b.get('limit_up')}、跌停 {b.get('limit_down')}"
        if b.get("median_change_pct") is not None:
            line += f"；涨跌幅中位数 {pct(b.get('median_change_pct'))}"
        if b.get("amount"):
            line += f"；成交额 {big(b.get('amount'))}"
        out += [line + "。", ""]
        buckets = [x for x in b.get("buckets") or [] if isinstance(x, dict)]
        if buckets and not compact:
            out += _table([x.get("label") or "" for x in buckets], [[x.get("count") for x in buckets]],
                          right=set(range(len(buckets))))
            out.append("")
        notes(sec)
    else:
        out += [_missing_line(sec), ""]

    # 行业
    head("sectors")
    sec = s["sectors"]
    if sec.get("status") == "ok":
        out += [f"{sec.get('title') or '行业'}，涨幅前 {len(sec['top'])}：{_sector_side(sec['top'])}。",
                f"跌幅前 {len(sec['bottom'])}：{_sector_side(sec['bottom'])}。", ""]
        notes(sec)
    else:
        out += [_missing_line(sec), ""]

    # 盘面
    head("pulse")
    sec = s["pulse"]
    if sec.get("status") == "ok":
        out += [*_pulse_lines(sec), ""]
        notes(sec)
    else:
        out += [_missing_line(sec), ""]

    # 自选股
    head("watchlist")
    sec = s["watchlist"]
    if sec.get("status") == "ok":
        rows = []
        shown = sec["items"]
        if compact and len(shown) > COMPACT_ROWS * 2:
            keep = {id(i) for i in shown[:COMPACT_ROWS] + shown[-COMPACT_ROWS:]}
            keep |= {id(i) for i in shown if (i.get("signals") or {}).get("changed")}
            shown = [i for i in shown if id(i) in keep]
        for it in shown:
            states, changed = _signal_cell(it)
            name = it["name"] + (f"（{LIMIT_TEXT[it['limit']]}）" if it.get("limit") in LIMIT_TEXT else "")
            rows.append([f"{name} {it['symbol']}", it["as_of"], num(it["close"]), pct(it["change_pct"]),
                         pct(it["change_5d_pct"]), num(it["volume_ratio"]), states, changed])
        out += _table(["股票", "截至", "收盘", "涨跌幅", "5 日", "量比", "持有 / 部分 / 空仓", "最近一根变了的信号"],
                      rows, right={2, 3, 4, 5})
        out.append("")
        if len(shown) < len(sec["items"]):
            out += [f"（只列了涨幅、跌幅前 {COMPACT_ROWS} 只和信号变了的，另外 {len(sec['items']) - len(shown)} 只在复盘页上。）", ""]
        odd = [f"{it['name']}：{it['note']}" for it in sec["items"] if it.get("note")]
        odd += [f"{e['name']}：没取到（{e['error']}）" for e in sec.get("errors") or []]
        if odd:
            out += [*(f"- {x}" for x in odd), ""]
        notes(sec)
    elif sec.get("status") == "empty":
        out += [sec.get("text") or "默认自选里还没有股票。", ""]
    else:
        out += [_missing_line(sec), ""]

    # 警报
    head("alerts")
    sec = s["alerts"]
    if sec.get("status") == "ok":
        if sec["items"]:
            out += [f"- {f['time']} {f['stock']}：{f['alert'] or '警报'}" + (f"，{f['message']}" if f.get("message") else "")
                    + (f"（价格 {num(f['price'])}）" if f.get("price") is not None else "") for f in sec["items"]]
        else:
            out.append(sec.get("text") or "这段时间没有警报触发。")
        out.append("")
        notes(sec)
    else:
        out += [_missing_line(sec), ""]

    # 事件
    head("events")
    sec = s["events"]
    if sec.get("status") == "ok":
        if sec["items"]:
            out += [f"- {e['date']}{(' ' + e['time']) if e.get('time') else ''} {e['name'] or e['symbol']}"
                    f" · {e['type_label']}：{e['title']}" + (f"（{e['detail']}）" if e.get("detail") else "")
                    for e in sec["items"]]
        else:
            out.append(sec.get("text") or "没有登记的事件。")
        out.append("")
        notes(sec)
    else:
        out += [_missing_line(sec), ""]

    out += ["---", "", "**口径和局限**", ""]
    out += [f"{i}. {n}" for i, n in enumerate(report.get("notes") or [], 1)]
    out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------- 通知 ----

def _top_bottom(items: list[dict], key: str, n: int, label) -> tuple[str, str]:
    valid = [i for i in items if i.get(key) is not None]
    top = sorted(valid, key=lambda i: -i[key])[:n]
    bottom = sorted(valid, key=lambda i: i[key])[:n]
    return "、".join(label(i) for i in top), "、".join(label(i) for i in bottom)


def holiday_line(report: dict, now: datetime | None = None) -> str | None:
    """工作日 15:35 以后，复盘的日期还不是今天：今天没有新的日 K（休市，或者数据源还没更新）。"""
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    t = DAY_BAR_FINAL["CN"]
    if now.weekday() >= 5 or (now.hour, now.minute) < (t.hour, t.minute):
        return None
    if report.get("date") == now.date().isoformat():
        return None
    return (f"今天（{now:%m-%d}）没有新的日 K（休市，或者数据源还没更新），下面是上一个交易日 {report.get('date')} 的复盘。")


def notify_text(report: dict, now: datetime | None = None, latest: bool = True) -> str:
    """发到通知渠道的纯文字：每段一两行，详细的在页面上。latest：这份是不是「最近一个收完盘的交易日」的那份
    （是的话，今天休市时开头说一句；查以前某一天的不说）。"""
    s = report["sections"]
    lines = [f"每日复盘 {report['date']}（周{report.get('weekday', '')}）"]
    hl = holiday_line(report, now) if latest else None
    if hl:
        lines.append(hl)

    sec = s["indexes"]
    if sec.get("status") == "ok":
        cn = [i for i in sec["items"] if i["market"] == "CN"]
        other = [i for i in sec["items"] if i["market"] != "CN"]
        lines.append("指数：" + "，".join(f"{i['name']} {pct(i['change_pct'])}" for i in cn))
        if other:
            lines.append("外围：" + "，".join(f"{i['name']} {pct(i['change_pct'])}（{i['date'][5:]}）" for i in other))
    sec = s["breadth"]
    if sec.get("status") == "ok":
        b = sec["data"]
        text = f"涨跌家数：上涨 {b.get('up')} / 下跌 {b.get('down')} / 平 {b.get('flat')}"
        if b.get("limit_up") is not None:
            text += f"，涨停 {b.get('limit_up')}、跌停 {b.get('limit_down')}"
        lines.append(text)
    sec = s["sectors"]
    if sec.get("status") == "ok":
        lines.append(f"行业：涨幅前三 {_sector_side(sec['top'][:3])}；跌幅前三 {_sector_side(sec['bottom'][:3])}")
    sec = s["pulse"]
    if sec.get("status") == "ok" and sec.get("limit"):
        lim = sec["limit"]
        rate = lim.get("broken_rate")
        lines.append(f"盘面：涨停 {lim.get('up')}、炸板 {lim.get('broken')}"
                     + (f"（炸板率 {rate * 100:.0f}%）" if isinstance(rate, (int, float)) else "")
                     + f"，最高 {lim.get('max_boards')} 连板")
    sec = s["watchlist"]
    if sec.get("status") == "ok":
        top, bottom = _top_bottom(sec["items"], "change_pct", 3, lambda i: f"{i['name']} {pct(i['change_pct'])}")
        lines.append(f"自选（{len(sec['items'])} 只）：涨幅前三 {top or '—'}；跌幅前三 {bottom or '—'}")
        changed = [f"{it['name']} {c['title']} {c['text']}" for it in sec["items"] for c in it["signals"]["changed"]]
        if changed:
            more = f" 等 {len(changed)} 个" if len(changed) > 6 else ""
            lines.append("最近一根变了的信号：" + "；".join(changed[:6]) + more)
        else:
            lines.append("最近一根变了的信号：没有")
    elif sec.get("status") == "empty":
        lines.append("自选：默认自选里还没有股票")
    sec = s["alerts"]
    if sec.get("status") == "ok" and sec["items"]:
        lines.append(f"警报：触发 {len(sec['items'])} 次（" + "；".join(
            f"{f['time'][6:]} {f['stock']} {f['alert']}".strip() for f in sec["items"][:4]) + ("…" if len(sec["items"]) > 4 else "") + "）")
    sec = s["events"]
    if sec.get("status") == "ok" and sec["items"]:
        lines.append(f"之后 7 天的事件 {len(sec['items'])} 件：" + "；".join(
            f"{e['date'][5:]} {e['name'] or e['symbol']} {e['type_label']}" for e in sec["items"][:5])
            + ("…" if len(sec["items"]) > 5 else ""))
    if report.get("missing"):
        lines.append("没取到：" + "、".join(m["title"] for m in report["missing"]) + "（原因在页面上）")
    lines.append("按规则汇总已经发生的事实，不是推荐，也不预测涨跌。")
    return "\n".join(lines)


def filename(report: dict) -> str:
    return f"daily-review-{report['date']}.md"


def is_date(text: str) -> bool:
    try:
        date.fromisoformat(str(text))
    except ValueError:
        return False
    return len(str(text)) == 10
