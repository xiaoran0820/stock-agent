"""新闻数据源：个股新闻（东方财富）、7x24 快讯（财联社 / 东方财富 / 新浪）、公告、正文读取。"""

from __future__ import annotations

import hashlib
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlencode, urljoin, urlsplit

import requests

from ..markets import CN_TZ, Symbol
from . import http
from .http import DataError

EM_STOCK_NEWS = "https://np-listapi.eastmoney.com/comm/wap/getListInfo"
EM_FLASH = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"
EM_NOTICE = "https://np-anotice-stock.eastmoney.com/api/security/ann"
CLS_ROLL = "https://www.cls.cn/v1/roll/get_roll_list"
SINA_FLASH = "https://zhibo.sina.com.cn/api/zhibo/feed"

# 允许读取正文的站点（工具入参来自模型，必须白名单，防止被诱导去抓任意地址）
ARTICLE_HOSTS = {"finance.eastmoney.com", "stock.eastmoney.com", "hk.eastmoney.com",
                 "global.eastmoney.com", "fund.eastmoney.com", "wap.eastmoney.com"}

_US_EM_MARKET = {"OQ": "105", "N": "106", "AM": "107"}


def eastmoney_secids(sym: Symbol, us_full_code: str | None = None) -> list[str]:
    """东方财富的 secid（市场号.代码）。美股交易所不确定时返回多个候选。"""
    if sym.market == "CN":
        return [("1." if sym.exchange == "SH" else "0.") + sym.code]
    if sym.market == "HK":
        return ["116." + sym.code] if sym.code.isdigit() else ["100." + sym.code]
    code = sym.code.replace(".", "_")
    suffix = (us_full_code or "").rsplit(".", 1)[-1].upper() if us_full_code and "." in us_full_code else ""
    first = _US_EM_MARKET.get(suffix)
    order = ([first] if first else []) + [m for m in ("105", "106", "107") if m != first]
    return [f"{m}.{code}" for m in order]


def _clean(text: str | None) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    return re.sub(r"\s+", " ", text.replace("　", " ")).strip()


def stock_news(sym: Symbol, limit: int = 20, us_full_code: str | None = None) -> list[dict]:
    """东方财富个股资讯列表（标题、时间、来源、链接）。"""
    for secid in eastmoney_secids(sym, us_full_code):
        data = http.get_json(EM_STOCK_NEWS, params={
            "client": "wap", "type": 1, "mTypeAndCode": secid, "pageSize": min(limit, 50),
            "pageIndex": 1, "cfh": 1, "req_trace": str(int(time.time() * 1000)),
        })
        rows = ((data.get("data") or {}).get("list") or []) if isinstance(data, dict) else []
        if not rows:
            continue
        out = []
        for r in rows[:limit]:
            title = _clean(r.get("Art_Title"))
            if not title:
                continue
            url = (r.get("Art_Url") or "").replace("http://", "https://")
            out.append({"title": title, "time": r.get("Art_ShowTime"), "source": r.get("Art_MediaName") or "东方财富",
                        "summary": "", "url": url, "provider": "eastmoney"})
        return out
    return []


def _flash_eastmoney(limit: int) -> list[dict]:
    data = http.get_json(EM_FLASH, params={
        "client": "web", "biz": "web_724", "fastColumn": "102", "sortEnd": "",
        "pageSize": str(min(limit, 100)), "req_trace": str(int(time.time() * 1000)),
    }, timeout=6, retries=0)
    rows = ((data.get("data") or {}).get("fastNewsList") or []) if isinstance(data, dict) else []
    out = []
    for r in rows:
        title, summary = _clean(r.get("title")), _clean(r.get("summary"))
        if not (title or summary):
            continue
        code = r.get("code")
        out.append({"title": title, "summary": summary, "time": r.get("showTime"), "source": "东方财富",
                    "url": f"https://finance.eastmoney.com/a/{code}.html" if code else None,
                    "important": bool(r.get("titleColor")), "provider": "eastmoney"})
    return out


def _flash_cls(limit: int) -> list[dict]:
    params = {"app": "CailianpressWeb", "category": "", "last_time": int(time.time()), "os": "web",
              "refresh_type": "1", "rn": str(min(limit, 50)), "sv": "8.4.6"}
    params["sign"] = hashlib.md5(hashlib.sha1(urlencode(params).encode()).hexdigest().encode()).hexdigest()
    data = http.get_json(CLS_ROLL, params=params, headers={"Referer": "https://www.cls.cn/telegraph"},
                         timeout=6, retries=0)
    rows = ((data.get("data") or {}).get("roll_data") or []) if isinstance(data, dict) else []
    out = []
    for r in rows:
        content = _clean(r.get("content"))
        title = _clean(r.get("title")) or content[:40]
        if not content:
            continue
        try:
            ts = datetime.fromtimestamp(int(r.get("ctime")), CN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            ts = None
        out.append({"title": title, "summary": content, "time": ts, "source": "财联社",
                    "url": r.get("shareurl"), "important": r.get("level") in ("A", "B"), "provider": "cls"})
    return out


def _flash_sina(limit: int) -> list[dict]:
    n = str(min(limit, 50))
    data = http.get_json(SINA_FLASH, params={"page": "1", "page_size": n, "zhibo_id": "152", "tag_id": "0",
                                             "dire": "f", "dpc": "1", "pagesize": n, "type": "1"},
                         timeout=6, retries=0)
    try:
        rows = data["result"]["data"]["feed"]["list"]
    except (KeyError, TypeError):
        rows = []
    out = []
    for r in rows:
        text = _clean(r.get("rich_text"))
        if not text:
            continue
        m = re.match(r"^【(.+?)】", text)
        out.append({"title": m.group(1) if m else text[:40], "summary": text, "time": r.get("create_time"),
                    "source": "新浪财经", "url": r.get("docurl"), "important": bool(r.get("is_focus")),
                    "provider": "sina"})
    return out


_FLASH_SOURCES = {"cls": _flash_cls, "eastmoney": _flash_eastmoney, "sina": _flash_sina}


def market_flash(limit: int = 30, sources: tuple[str, ...] = ("cls", "eastmoney")) -> tuple[list[dict], list[str]]:
    """合并多路 7x24 快讯，按时间倒序、标题去重。返回 (条目, 失败的来源)。"""
    items: list[dict] = []
    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:      # 几个来源同时取，谁慢都不拖累别人
        futures = {name: pool.submit(_FLASH_SOURCES[name], limit) for name in sources}
        for name, future in futures.items():
            try:
                items.extend(future.result())
            except DataError:
                failed.append(name)
    if not items and "sina" not in sources:
        try:
            items = _flash_sina(limit)
        except DataError:
            failed.append("sina")
    seen: set[str] = set()
    out = []
    for it in sorted(items, key=lambda x: x.get("time") or "", reverse=True):
        key = re.sub(r"\W+", "", it["title"])[:18]
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out[:limit], failed


def announcements(sym: Symbol, limit: int = 15) -> list[dict]:
    """A 股公司公告（东方财富）。"""
    if sym.market != "CN" or sym.kind != "stock":
        return []
    data = http.get_json(EM_NOTICE, params={
        "sr": -1, "page_size": min(limit, 50), "page_index": 1, "ann_type": "A",
        "client_source": "web", "stock_list": sym.code, "f_node": 0, "s_node": 0,
    })
    rows = ((data.get("data") or {}).get("list") or []) if isinstance(data, dict) else []
    out = []
    for r in rows[:limit]:
        art = r.get("art_code")
        cols = [c.get("column_name") for c in (r.get("columns") or []) if c.get("column_name")]
        out.append({"title": _clean(r.get("title")), "time": (r.get("notice_date") or "")[:10],
                    "category": "、".join(cols),
                    "url": f"https://data.eastmoney.com/notices/detail/{sym.code}/{art}.html" if art else None})
    return out


_RE_BODY = re.compile(r'<div[^>]+id="ContentBody"[^>]*>(.*?)<div[^>]+class="[^"]*(?:zwothers|em_xuangu|tgl|b-foot)', re.S)
_RE_P = re.compile(r"<p[^>]*>(.*?)</p>", re.S)


def _article_target(url: str) -> str | None:
    """白名单内的链接规范化成 https://主机/路径（去掉查询串和端口）；不在白名单返回 None。"""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:                      # 形如 http://[::1 的畸形地址
        return None
    if parts.scheme not in ("http", "https") or host not in ARTICLE_HOSTS:
        return None
    return "https://" + host + parts.path


def _fetch_article(target: str) -> requests.Response:
    """抓取正文页。跳转不交给 HTTP 库自动跟随：每一跳都要重新过白名单，
    否则白名单站点上的一个跳转链接就能把请求带到任意地址（包括本机和内网）。"""
    for _ in range(4):
        resp = http.get(target, timeout=10, allow_redirects=False)
        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp
        nxt = _article_target(urljoin(target, resp.headers.get("Location") or ""))
        if not nxt:
            raise DataError("这条新闻的链接跳转到了允许范围之外的站点，已停止读取")
        target = nxt
    raise DataError("这条新闻的链接跳转次数过多，已停止读取")


def read_article(url: str, max_chars: int = 6000) -> dict:
    """读取新闻正文（仅限白名单站点）。"""
    target = _article_target(url)
    if not target:
        raise DataError("只能读取东方财富资讯站点（finance.eastmoney.com 等）的新闻正文")
    resp = _fetch_article(target)
    resp.encoding = resp.apparent_encoding if resp.encoding in (None, "ISO-8859-1") else resp.encoding
    page = resp.text
    title = _clean((re.search(r"<title>(.*?)</title>", page, re.S) or [None, ""])[1]).split("_")[0]
    m = _RE_BODY.search(page)
    body_html = m.group(1) if m else ""
    if not body_html:
        m2 = re.search(r'id="ContentBody"[^>]*>(.*)', page, re.S)
        body_html = (m2.group(1) if m2 else "")[:60000]
    body_html = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", body_html, flags=re.S)
    paras = [_clean(p) for p in _RE_P.findall(body_html)]
    paras = [p for p in paras if len(p) > 1 and "郑重声明" not in p and "文章来源" not in p[:6]]
    text = "\n".join(paras)
    if not text:
        raise DataError("没有解析出正文，请直接打开链接查看")
    truncated = len(text) > max_chars
    return {"title": title, "url": url, "text": text[:max_chars], "truncated": truncated}
