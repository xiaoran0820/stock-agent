"""第 5 项：用量账本和每月上限。

- 模型每回答一次记一笔：时间、哪段对话（或哪个功能在用：Bot、一次性补全的 purpose）、哪个服务、哪个模型、输入 / 输出 token。
- **价格由用户自己填**（每百万 token 多少钱，输入、输出分开，按「服务 + 模型」填），软件里不写任何一家的价格。
  金额按记账那一刻的价格算好存下，以后改价格不回头改旧账；没填价格的模型只记 token，金额空着。
- **只有一种币种**（用户选人民币或美元），价格和上限都按它填，不做换算。
- **每月上限**：按本地时间的自然月，本月已记的金额到了上限，新的一轮不开始、正在进行的一轮在下一次调工具之前停下（已经花钱
  拿到的回答照常显示），一次性补全也不发；都说明花了多少、上限多少、去哪里改。设了上限而现在用的模型没填价格时也不开始：
  算不出要花多少，就没法保证不超。
- 口径：Anthropic 格式的输入 token 包括读缓存、写缓存的部分（wire.py 把三项加在一起），这里一律按输入价算，用了缓存时
  会比服务商的账单高一些；服务商没报用量（0）的那次不记，也就不计入上限。
"""

from __future__ import annotations

import math
import time
from typing import Any

from .db import AgentDB

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    conversation_id TEXT NOT NULL DEFAULT '',
    purpose TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost REAL
);
CREATE INDEX IF NOT EXISTS usage_month ON usage_log(month);
CREATE TABLE IF NOT EXISTS usage_prices (
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input REAL NOT NULL,
    output REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (provider, model)
);
"""

CURRENCIES = {"CNY": "元", "USD": "美元"}
DEFAULT_CURRENCY = "CNY"
MAX_PRICE = 100_000.0           # 每百万 token 的价格上限（只防手误）
MAX_CAP = 10_000_000.0
MAX_NAME = 120
SETTINGS_PAGE = "「助手设置 → 用量」"


class UsageError(ValueError):
    status = 400


def money(amount: float | None, currency: str) -> str:
    if amount is None:
        return "—"
    digits = 4 if 0 < abs(amount) < 1 else 2
    return f"¥{amount:.{digits}f}" if currency == "CNY" else f"${amount:.{digits}f}"


def _number(value: Any, what: str, top: float, allow_zero: bool = True) -> float:
    try:
        x = float(value)
    except (TypeError, ValueError):
        raise UsageError(f"{what}要填数字") from None
    if math.isnan(x) or math.isinf(x) or x < 0 or (x == 0 and not allow_zero) or x > top:
        raise UsageError(f"{what}要在 {0 if allow_zero else '大于 0'} 到 {top:g} 之间")
    return x


def _name(value: Any, what: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > MAX_NAME or any(c.isspace() for c in text):
        raise UsageError(f"{what}不能为空、不能有空格，最长 {MAX_NAME} 个字符")
    return text


class Usage:
    def __init__(self, db: AgentDB) -> None:
        self.db = db
        db.script(SCHEMA)

    # ------------------------------------------------------------ 设置 ----
    def settings(self) -> dict:
        currency = self.db.get("usage_currency", DEFAULT_CURRENCY)
        cap = self.db.get("usage_cap")
        return {"currency": currency if currency in CURRENCIES else DEFAULT_CURRENCY,
                "cap": float(cap) if isinstance(cap, (int, float)) and cap > 0 else None}

    def set_settings(self, currency: Any = None, cap: Any = None, *, clear_cap: bool = False) -> dict:
        if currency is not None:
            if currency not in CURRENCIES:
                raise UsageError("币种只能是 CNY（人民币）或 USD（美元）")
            self.db.put("usage_currency", currency)
        if clear_cap:
            self.db.put("usage_cap", None)
        elif cap is not None:
            self.db.put("usage_cap", _number(cap, "每月上限", MAX_CAP, allow_zero=False))
        return self.settings()

    def prices(self) -> list[dict]:
        return [{"provider": r["provider"], "model": r["model"], "input": r["input"], "output": r["output"],
                 "updated_at": r["updated_at"]}
                for r in self.db.all("SELECT * FROM usage_prices ORDER BY provider, model")]

    def set_price(self, provider: Any, model: Any, input_price: Any, output_price: Any) -> dict:
        row = (_name(provider, "服务"), _name(model, "模型名"), _number(input_price, "输入价", MAX_PRICE),
               _number(output_price, "输出价", MAX_PRICE))
        self.db.run("INSERT INTO usage_prices VALUES (?,?,?,?,?) ON CONFLICT(provider, model) DO UPDATE SET "
                    "input=excluded.input, output=excluded.output, updated_at=excluded.updated_at", row + (time.time(),))
        return {"provider": row[0], "model": row[1], "input": row[2], "output": row[3]}

    def delete_price(self, provider: str, model: str) -> bool:
        return self.db.run("DELETE FROM usage_prices WHERE provider=? AND model=?", (provider, model)) > 0

    def price_for(self, provider: str, model: str) -> tuple[float, float] | None:
        row = self.db.one("SELECT input, output FROM usage_prices WHERE provider=? AND model=?", (provider, model))
        return (row["input"], row["output"]) if row else None

    # ------------------------------------------------------------ 记账 ----
    def record(self, provider: str, model: str, input_tokens: int, output_tokens: int, *,
               conversation_id: str = "", purpose: str = "", at: float | None = None) -> float | None:
        """记一笔，返回这笔的金额（没填价格时 None）。两项都是 0 的不记（服务商没报用量）。"""
        input_tokens, output_tokens = max(int(input_tokens or 0), 0), max(int(output_tokens or 0), 0)
        if not input_tokens and not output_tokens:
            return None
        price = self.price_for(provider, model)
        cost = (input_tokens * price[0] + output_tokens * price[1]) / 1_000_000 if price else None
        at = time.time() if at is None else at
        local = time.localtime(at)
        self.db.run("INSERT INTO usage_log(at, day, month, conversation_id, purpose, provider, model, input_tokens, "
                    "output_tokens, cost) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (at, time.strftime("%Y-%m-%d", local), time.strftime("%Y-%m", local), str(conversation_id or ""),
                     str(purpose or "")[:60], provider, model, input_tokens, output_tokens, cost))
        return cost

    @staticmethod
    def this_month() -> str:
        return time.strftime("%Y-%m", time.localtime())

    def spent(self, month: str | None = None) -> float:
        row = self.db.one("SELECT COALESCE(SUM(cost), 0) AS s FROM usage_log WHERE month=?", (month or self.this_month(),))
        return float(row["s"] if row else 0)

    def check(self, provider: str, model: str) -> str:
        """能不能再发一次请求：能就返回空字符串，不能就返回给人看的原因。"""
        s = self.settings()
        if s["cap"] is None:
            return ""
        spent, cur = self.spent(), s["currency"]
        if spent >= s["cap"]:
            return (f"本月用量已经到了你设的上限：{self.this_month()} 已记 {money(spent, cur)}，上限 {money(s['cap'], cur)}。"
                    f"所以停在这里，没有再请求模型。要继续用，可以在{SETTINGS_PAGE}里调高或去掉上限。")
        if self.price_for(provider, model) is None:
            return (f"你设了每月用量上限，但「{provider} / {model}」还没有填价格，算不出要花多少，所以没有请求模型。"
                    f"请在{SETTINGS_PAGE}里照服务商的价目表填上这个模型每百万 token 的输入价、输出价，或者去掉上限。")
        return ""

    # ------------------------------------------------------------ 查账 ----
    def months(self) -> list[str]:
        return [r["month"] for r in self.db.all("SELECT DISTINCT month FROM usage_log ORDER BY month DESC LIMIT 36")]

    def conversation_total(self, conversation_id: str) -> dict:
        row = self.db.one("SELECT COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o, "
                          "SUM(cost) AS c, COUNT(*) AS n, SUM(cost IS NULL) AS unpriced FROM usage_log "
                          "WHERE conversation_id=?", (str(conversation_id),))
        return {"input_tokens": int(row["i"]), "output_tokens": int(row["o"]), "cost": row["c"],
                "requests": int(row["n"]), "unpriced": int(row["unpriced"] or 0)}

    def summary(self, month: str | None = None, titles: Any = None) -> dict:
        """一个月的账：按天、按模型、按对话（或功能）分别合计。titles(cid) 给对话的标题（没有就空）。"""
        month = month or self.this_month()
        s = self.settings()
        group = ("COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens, "
                 "SUM(cost) AS cost, COUNT(*) AS requests, SUM(cost IS NULL) AS unpriced")
        by_day = self.db.all(f"SELECT day, {group} FROM usage_log WHERE month=? GROUP BY day ORDER BY day", (month,))
        by_model = self.db.all(f"SELECT provider, model, {group} FROM usage_log WHERE month=? GROUP BY provider, model "
                               "ORDER BY cost DESC, input_tokens DESC", (month,))
        by_conv = self.db.all(f"SELECT conversation_id, purpose, {group} FROM usage_log WHERE month=? "
                              "GROUP BY conversation_id, purpose ORDER BY cost DESC, input_tokens DESC LIMIT 100", (month,))
        for row in by_conv:
            row["title"] = (titles(row["conversation_id"]) if titles and row["conversation_id"] else "") or ""
        total = self.db.one(f"SELECT {group} FROM usage_log WHERE month=?", (month,)) or {}
        spent = float(total.get("cost") or 0)
        return {"month": month, "currency": s["currency"], "cap": s["cap"], "spent": spent,
                "left": None if s["cap"] is None else max(s["cap"] - spent, 0.0),
                "input_tokens": int(total.get("input_tokens") or 0), "output_tokens": int(total.get("output_tokens") or 0),
                "requests": int(total.get("requests") or 0), "unpriced_requests": int(total.get("unpriced") or 0),
                "by_day": by_day, "by_model": by_model, "by_conversation": by_conv, "months": self.months()}
