"""拿真实网络对照 Python 版和 Swift 版的接口：同时向两边发同一批请求，比较字段名、类型和数值。

    .venv/bin/python ios/compare_live.py --python http://127.0.0.1:8101 --swift http://127.0.0.1:8100

两边都要用临时数据目录起（Python 版：STOCKAGENT_DATA_DIR=临时目录 STOCKAGENT_PORT=8101 python -m stockagent；
Swift 版：swift run --package-path ios/KanpanCore kanpan-serve --port 8100），不碰正式数据：
这里会加、删自选股。

和 ios/fixtures.py 的区别：那边用录好的返回、冻结的时间，逐项比到 1e-9；这里走真实网络，检查 Swift 版的
网络层（编码、跳转、压缩、Cookie）真的能用。两边取数据有先后，盘中行情会变，所以数值不同只提示、
字段名和类型不同才算对不上。只用标准库。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

# 页面用到的阶段 1 接口（同一顺序发给两边；会改数据的放在最后）
REQUESTS: list[tuple] = [
    ("GET", "/api/status"),
    ("GET", "/api/overview"),
    ("GET", "/api/quotes?symbols=600519.SH,00700.HK,AAPL,000300.SH,510300,BRK.B,920819,HSI.HK,DJI.US,ZZZZZZ"),
    ("GET", "/api/search?q=%E8%8C%85%E5%8F%B0"),
    ("GET", "/api/search?q=%E8%85%BE%E8%AE%AF&limit=12"),
    ("GET", "/api/search?q=tesla"),
    ("GET", "/api/search?q=%E4%B8%AD%E8%AF%81500"),
    ("GET", "/api/history?symbol=600519&period=day&count=160"),
    ("GET", "/api/history?symbol=600519&period=week&count=520"),
    ("GET", "/api/history?symbol=600519&period=month&count=520"),
    ("GET", "/api/history?symbol=000001.SZ&period=day&count=520"),
    ("GET", "/api/history?symbol=00700.HK&period=day&count=520"),
    ("GET", "/api/history?symbol=AAPL&period=week&count=160"),
    ("GET", "/api/history?symbol=TSLA&period=month&count=160"),
    ("GET", "/api/history?symbol=000300.SH&period=day&count=160"),
    ("GET", "/api/history?symbol=159915&period=day&count=160"),
    ("GET", "/api/indicators?symbol=600519"),
    ("GET", "/api/indicators?symbol=00700.HK"),
    ("GET", "/api/indicators?symbol=NVDA"),
    ("GET", "/api/minute?symbol=600519"),
    ("GET", "/api/news/stock?symbol=600519&limit=25"),
    ("GET", "/api/news/stock?symbol=00700.HK&limit=25"),
    ("GET", "/api/news/stock?symbol=AAPL&limit=25"),
    ("GET", "/api/news/market?limit=60"),
    ("GET", "/api/news/market?limit=60&important=true"),
    ("GET", "/api/announcements?symbol=600519"),
    ("GET", "/api/announcements?symbol=000001"),
    ("GET", "/api/watchlist"),
    ("POST", "/api/watchlist", {"symbol": "招商银行"}),
    ("DELETE", "/api/watchlist/600036.SH"),
]

# 和取数时刻有关、两边必然不同的字段
VOLATILE = {"now", "local_time"}


def call(base: str, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"X-Requested-With": "stockagent", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "null")


def kind(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def compare(a, b, path: str, shape: list[str], values: list[str]) -> None:
    """shape：字段名、类型对不上；values：值不同（真实网络下可能只是取数时刻不同）。"""
    if path.rsplit("/", 1)[-1] in VOLATILE:
        return
    ka, kb = kind(a), kind(b)
    if ka != kb:
        (values if "null" in (ka, kb) else shape).append(f"{path}：Python 是 {ka}（{str(a)[:60]}），Swift 是 {kb}（{str(b)[:60]}）")
        return
    if ka == "object":
        for key in sorted(set(a) | set(b)):
            if key not in a or key not in b:
                shape.append(f"{path}/{key}：只有 {'Python' if key in a else 'Swift'} 有")
            else:
                compare(a[key], b[key], f"{path}/{key}", shape, values)
        if list(a) != list(b) and set(a) == set(b):
            values.append(f"{path}：字段顺序不同（不影响页面）")
    elif ka == "array":
        if len(a) != len(b):
            values.append(f"{path}：长度 Python {len(a)}，Swift {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            compare(x, y, f"{path}[{i}]", shape, values)
    elif ka == "number":
        if abs(a - b) > 1e-9 * max(1.0, abs(a), abs(b)):
            values.append(f"{path}：Python {a}，Swift {b}")
    elif a != b:
        values.append(f"{path}：Python {str(a)[:60]!r}，Swift {str(b)[:60]!r}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--python", default="http://127.0.0.1:8101")
    parser.add_argument("--swift", default="http://127.0.0.1:8100")
    args = parser.parse_args()
    bad = 0
    for item in REQUESTS:
        method, path = item[0], item[1]
        body = item[2] if len(item) > 2 else None
        sa, ja = call(args.python, method, path, body)
        sb, jb = call(args.swift, method, path, body)
        shape: list[str] = []
        values: list[str] = []
        if sa != sb:
            shape.append(f"状态码 Python {sa}，Swift {sb}（Python：{str(ja)[:120]}；Swift：{str(jb)[:120]}）")
        else:
            compare(ja, jb, "", shape, values)
        mark = "对不上" if shape else ("数值有差" if values else "一致")
        print(f"[{mark}] {method} {path}")
        for line in shape[:8] + values[:4]:
            print("    " + line)
        bad += bool(shape)
    print(f"\n{len(REQUESTS)} 个请求，字段名或类型对不上的 {bad} 个")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
