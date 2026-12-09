"""测试用的假 futu（futu-api）包（tests/test_market2_providers_local.py），只有行情的几样，签名照富途 OpenAPI 的文档。

没有任何交易的类（OpenSecTradeContext 之类）：工作进程要是去用，测试会直接报错。
state 里的 hang / crash 用来试工作进程卡住、退出时主进程怎么办（退出用 os._exit，不用会出崩溃报告的信号）。
"""

import os
import time

from _fake_state import log, state

RET_OK, RET_ERROR = 0, -1


class KLType:
    K_1M, K_5M, K_15M, K_60M, K_DAY = "K_1M", "K_5M", "K_15M", "K_60M", "K_DAY"


class AuType:
    QFQ, HFQ, NONE = "qfq", "hfq", "None"


class _Frame:
    def __init__(self, rows):
        self._rows = rows

    def to_dict(self, orient="dict"):
        assert orient == "records"
        return [dict(r) for r in self._rows]


class OpenQuoteContext:
    def __init__(self, host="127.0.0.1", port=11111, is_encrypt=None, security_firm=None):
        log("futu.open", host=host, port=port)

    def get_global_state(self):
        st = state("futu")
        if st.get("hang"):
            time.sleep(30)
        if st.get("crash"):
            os._exit(3)
        return RET_OK, {"qot_logined": st.get("qot_logined", True), "server_ver": "1002"}

    def request_history_kline(self, code, start=None, end=None, ktype=KLType.K_DAY, autype=AuType.QFQ, fields=None,
                              max_count=1000, page_req_key=None, extended_time=False):
        log("futu.request_history_kline", code=code, start=start, end=end, ktype=ktype, autype=autype,
            max_count=max_count, page=None if page_req_key is None else page_req_key.decode())
        pages = state("futu").get("pages", [])
        i = 0 if page_req_key is None else int(page_req_key.decode())
        rows = pages[i] if i < len(pages) else []
        key = str(i + 1).encode() if i + 1 < len(pages) else None
        return RET_OK, _Frame([dict(zip(("time_key", "open", "high", "low", "close", "volume"), r)) for r in rows]), key

    def get_market_snapshot(self, code_list):
        log("futu.get_market_snapshot", codes=list(code_list))
        snap = state("futu").get("snapshot", {})
        missing = [c for c in code_list if c not in snap]
        if missing:
            return RET_ERROR, f"未知股票 {missing[0]}"
        return RET_OK, _Frame([{"code": c, **snap[c]} for c in code_list])

    def close(self):
        log("futu.close")
