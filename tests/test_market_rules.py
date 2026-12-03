"""市场规则的几处修正（docs/bug-audit-2026-12-03.md 里归 strategy 的：代码解析、成交量单位、涨跌停幅度）。"""

from __future__ import annotations

import pytest

from stockagent.markets import parse_symbol


@pytest.mark.parametrize("text, canonical", [
    ("HKIT", "HKIT.US"), ("HKXCY", "HKXCY.US"), ("hkit", "HKIT.US"),          # 纳斯达克、港交所的美国存托凭证
    ("HKHSI", "HSI.HK"), ("hkHSI", "HSI.HK"), ("HKHSCEI", "HSCEI.HK"), ("HKHSTECH", "HSTECH.HK"), ("HKHSCCI", "HSCCI.HK"),
    ("HK700", "00700.HK"), ("hk00700", "00700.HK"), ("HSTECH.HK", "HSTECH.HK"), ("HKIT.US", "HKIT.US"),
])
def test_hk_prefix_with_letters_is_only_for_hang_seng_indexes(text, canonical):
    """A16："HK" 后面跟字母的写法只认恒生系列指数，其余是不带后缀的美股代码。"""
    assert parse_symbol(text).canonical == canonical
