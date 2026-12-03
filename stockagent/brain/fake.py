"""演示用的"大脑"：不调用任何大模型，按关键词走固定脚本、真实调用本地工具。

用途：没有 API 凭据时预览对话界面（STOCKAGENT_FAKE_BRAIN=1），以及自动化测试。
它的回复是模板拼出来的，不是 AI 分析——界面上会明确标注"演示模式"。
"""

from __future__ import annotations

import re
import threading
import time

from .. import tools
from ..data import service as ds
from ..tools import ToolContext
from . import TurnSink

_CODE = re.compile(r"(?<![A-Za-z0-9])(\d{6}|\d{5}|[A-Z]{2,5})(?![A-Za-z0-9])")


class FakeBrain:
    def __init__(self, ctx: ToolContext, delay: float = 0.02) -> None:
        self.ctx = ctx
        self.delay = delay

    def interrupt(self, conversation: dict) -> None:
        return None

    def forget(self, conversation: dict) -> None:
        return None

    def _symbol(self, text: str) -> str:
        m = _CODE.search(text)
        if m:
            return m.group(1)
        runs = re.findall(r"[一-鿿]{2,}", re.sub(r"回测|对比|新闻|行情|分析|帮我|一下|看看|最近|策略|信号|怎么样", " ", text))
        for run in runs[:2]:
            for size in (4, 3, 2):                      # 股票简称多为 2~4 个字，从长到短试
                if len(run) < size:
                    continue
                try:
                    found = ds.search(run[:size], 3)
                except Exception:  # noqa: BLE001
                    found = []
                hit = [r for r in found if r["kind"] != "index"] or found
                if hit:
                    return hit[0]["symbol"]
        return "600519"

    def _call(self, sink: TurnSink, n: int, name: str, args: dict):
        tool_id = f"demo_{int(time.time() * 1000)}_{n}"
        sink.tool_start(tool_id, name, args)
        result = tools.execute(name, args, self.ctx)
        sink.tool_end(tool_id, result)
        return result

    def _say(self, sink: TurnSink, text: str, stop: threading.Event) -> None:
        for i in range(0, len(text), 6):
            if stop.is_set():
                sink.notice("已停止。")
                return
            sink.delta(text[i:i + 6])
            time.sleep(self.delay)
        sink.message(text)

    def run_turn(self, conversation: dict, text: str, sink: TurnSink, stop: threading.Event) -> None:
        if not conversation.get("session_id"):
            sink.session("demo-session")
        screening = "选股" in text or "筛股" in text
        symbol = "" if screening else self._symbol(text)
        head = "**演示模式**：当前没有连接大模型，下面是固定脚本调用真实工具得到的结果，不是 AI 分析。\n\n"
        if screening:
            r = self._call(sink, 1, "screen_stocks", {"universe": "hs300", "preset": "value", "limit": 10})
            if r.is_error:
                body = f"选股失败：{r.data['error']}"
            else:
                d = r.data
                body = (f"按「{d['title']}」的规则筛了一遍（数据时间 {d['data_time']}）：{d['counts']['pool']} 只里"
                        f"符合条件的有 {d['counts']['matched']} 只，列表、规则和局限见上方卡片。"
                        "这是按写明的规则机械筛出来的，不是推荐。策略是纪律，不是预测。")
        elif "信号" in text:
            r = self._call(sink, 1, "get_strategy_signals", {"symbol": symbol})
            if r.is_error:
                body = f"没有算出信号：{r.data['error']}"
            else:
                d = r.data
                held = sum(1 for x in d["strategies"] if x["state"] != "空仓")
                body = (f"按 {len(d['strategies'])} 个内置策略的规则，截至 {d['as_of_close']} 收盘，**{d['name']}** "
                        f"处在持有或部分持有状态的有 {held} 个；各策略的状态、从哪天开始和近 3 年的回测见上方卡片。"
                        "信号是规则机械算出来的状态，不是买卖建议。策略是纪律，不是预测。")
        elif "对比" in text:
            r = self._call(sink, 1, "compare_backtests", {"symbols": [symbol], "variants": [
                {"strategy": "buy_hold"}, {"strategy": "ma_cross"}, {"strategy": "macd"}, {"strategy": "rsi"}]})
            body = "已在同一段时间上对比了 4 个方案，对比表和净值曲线见上方卡片。" if not r.is_error else f"对比失败：{r.data['error']}"
        elif "回测" in text:
            r = self._call(sink, 1, "run_backtest", {"symbol": symbol, "strategy": "ma_cross",
                                                      "params": {"fast": 5, "slow": 20}})
            if r.is_error:
                body = f"回测失败：{r.data['error']}"
            else:
                m = r.data["metrics"]
                body = (f"对 **{r.data['name']}** 回测了 5/20 日双均线策略（{r.data['period']['start']} 至 {r.data['period']['end']}）：\n\n"
                        f"| 指标 | 策略 | 买入持有 |\n|---|---|---|\n"
                        f"| 总收益 | {m['total_return_pct']}% | {m['benchmark']['total_return_pct']}% |\n"
                        f"| 最大回撤 | {m['max_drawdown_pct']}% | {m['benchmark']['max_drawdown_pct']}% |\n"
                        f"| 夏普比率 | {m['sharpe']} | {m['benchmark']['sharpe']} |\n\n"
                        f"共 {m['trades']} 笔交易。回测基于历史数据，不代表未来。")
        elif "新闻" in text or "快讯" in text or "消息" in text:
            r1 = self._call(sink, 1, "get_stock_news", {"symbol": symbol, "limit": 6})
            self._call(sink, 2, "get_market_news", {"limit": 8})
            n = len(r1.data.get("news", [])) if not r1.is_error else 0
            body = f"取到了 {n} 条个股新闻和最新的财经快讯，列表见上方卡片。连接大模型后，这里会是对这些新闻的归纳和解读。"
        else:
            r1 = self._call(sink, 1, "get_quotes", {"symbols": [symbol]})
            r2 = self._call(sink, 2, "get_technical_indicators", {"symbol": symbol})
            if r1.is_error or r2.is_error or r1.data["quotes"][0].get("error"):
                body = "没有查到这只股票，请换个代码或名称。"
            else:
                q = r1.data["quotes"][0]
                body = (f"**{q['name']}（{q['symbol']}）** 最新价 {q['price']}，涨跌幅 {q.get('change_pct')}%"
                        f"（行情时间 {q.get('quote_time', '')[:16].replace('T', ' ')}）。\n\n技术状态：\n"
                        + "\n".join(f"- {s}" for s in r2.data["states"]))
        self._say(sink, head + body, stop)
        sink.usage(0, 0)
