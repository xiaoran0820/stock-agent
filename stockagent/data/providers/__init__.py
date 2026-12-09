"""可登记的数据源（用户在看板「数据源」页自己打开的那些）。规矩写在 base.py 开头。

加一家：在这个包里写一个 Provider 的子类，再加进下面的 CLASSES（顺序就是页面上的顺序）。
"""

from __future__ import annotations

from .base import INTERVALS, Config, Field, NotConfigured, Provider, ProviderError
from .coingecko import CoinGecko
from .keyed import Alpaca, Databento, Sharadar, Tushare
from .local import MT5, FutuOpenD, IBGateway
from .precious import PreciousSpot
from .yahoo import Yahoo

CLASSES: tuple[type[Provider], ...] = (Yahoo, PreciousSpot, CoinGecko, Tushare, Alpaca, Sharadar, Databento,
                                       MT5, IBGateway, FutuOpenD)

KINDS = {"public": "不要密钥", "key": "要自己的密钥", "local": "本机程序"}


def create_all() -> list[Provider]:
    return [cls() for cls in CLASSES]


__all__ = ["CLASSES", "KINDS", "INTERVALS", "Config", "Field", "NotConfigured", "Provider", "ProviderError",
           "create_all"]
