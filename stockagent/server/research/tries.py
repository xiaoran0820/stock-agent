"""试过几组参数：每个策略（不含可调的数）跑过的每一组参数和夏普都记下来。

折算夏普（稳健性检查）要知道"挑出这个结果之前一共试了多少组、它们的夏普散得多开"：试得越多，
最好的那组看起来好的概率越大，就要折得越多。回测、参数扫描的每一组都记；稳健性检查自己跑的那些变体不记。
"""

from __future__ import annotations

from .common import now_iso
from .db import ResearchDB


class Tries:
    def __init__(self, db: ResearchDB) -> None:
        self.db = db

    def record(self, strategy_key: str, combo_key: str, sharpe: float | None) -> None:
        """同一组参数跑几次都只算一组；没有夏普的（滚动验证里的组合）不覆盖已经记下的夏普。"""
        self.db.execute("INSERT INTO tries (strategy_key, combo_key, sharpe, at) VALUES (?,?,?,?) "
                        "ON CONFLICT(strategy_key, combo_key) DO UPDATE SET sharpe=COALESCE(excluded.sharpe, tries.sharpe), "
                        "at=excluded.at", (strategy_key, combo_key, sharpe, now_iso()))

    def sharpes(self, strategy_key: str) -> list[float]:
        rows = self.db.rows("SELECT sharpe FROM tries WHERE strategy_key=? AND sharpe IS NOT NULL", (strategy_key,))
        return [float(r["sharpe"]) for r in rows]

    def count(self, strategy_key: str) -> int:
        row = self.db.row("SELECT COUNT(*) AS n FROM tries WHERE strategy_key=?", (strategy_key,))
        return int(row["n"]) if row else 0
