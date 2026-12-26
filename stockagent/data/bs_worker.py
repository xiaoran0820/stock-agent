"""Baostock 的工作进程：`python -m stockagent.data.bs_worker`，由 `bs_client.py` 启动，别处不用。

为什么单开一个进程：Baostock 的客户端（`baostock` 包）收包的循环没有超时，对方断开时会一直空转，
卡住了从外面叫不醒；它还往标准输出打印、用模块级的全局连接。放在子进程里，卡住就整个杀掉，
也不会弄脏这边的输出。

协议：一行一个 JSON。启动后先登录（匿名，这是它公开的用法），回一行 `{"ok": true, "op": "login"}`；
之后读一行请求、回一行结果；读到 `{"op": "quit"}` 或输入结束就登出、退出。
请求只有一种：`{"op": "members", "index": "hs300" | "zz500" | "sz50", "date": "YYYY-MM-DD" 或空}`，
回 `{"ok": true, "fields": [...], "rows": [[更新日期, 代码, 名字], …]}`。
出错回 `{"ok": false, "code": 它的错误码, "message": 它的原话}`。

自己也计时：登录和每次请求各有一个期限（启动参数里的秒数、请求里的 `limit`，默认 `LIMIT` 秒），到点还没做完就
整个退出（`os._exit`）。那边超时了会来杀；这一道是给"杀不到"的情形留的——Windows 的虚拟环境里
`python.exe` 是个转发程序，那边杀掉的可能只是它；那边自己先没了也一样。

这个文件只用标准库和 `baostock`，不 import 项目里别的东西。
"""

from __future__ import annotations

import json
import os
import sys
import threading

LIMIT = 60.0             # 一次请求（或登录）最多做多久，到点自己退出
STUCK = 3                # 到点退出时的退出码

QUERIES = {"hs300": "query_hs300_stocks", "zz500": "query_zz500_stocks", "sz50": "query_sz50_stocks"}


def deadline(seconds) -> threading.Timer:
    """到点就退出整个进程；做完了调它的 cancel()。"""
    try:
        seconds = min(600.0, max(1.0, float(seconds)))
    except (TypeError, ValueError):
        seconds = LIMIT
    timer = threading.Timer(seconds, os._exit, args=(STUCK,))
    timer.daemon = True
    timer.start()
    return timer


def main() -> int:
    out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n")
    sys.stdout = sys.stderr                    # 库里的 print（login success! 之类）都去标准错误，不混进协议

    def reply(obj: dict) -> None:
        out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        out.flush()

    try:
        import baostock as bs
    except Exception as exc:  # noqa: BLE001  没装，或者装的版本在这个 Python 上导入不了
        reply({"ok": False, "code": "no_package", "message": f"{type(exc).__name__}: {exc}"})
        return 2
    timer = deadline(sys.argv[1] if len(sys.argv) > 1 else LIMIT)
    try:
        lg = bs.login()
    except Exception as exc:  # noqa: BLE001  连不上时它自己会抛各种错
        reply({"ok": False, "code": "connect", "message": f"{type(exc).__name__}: {exc}"})
        return 1
    finally:
        timer.cancel()
    if lg.error_code != "0":
        reply({"ok": False, "code": str(lg.error_code), "message": str(lg.error_msg)})
        return 1
    reply({"ok": True, "op": "login", "client": getattr(bs, "__version__", "")})
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError:
                reply({"ok": False, "code": "bad_request", "message": "请求不是 JSON"})
                continue
            if req.get("op") == "quit":
                break
            if req.get("op") != "members" or req.get("index") not in QUERIES:
                reply({"ok": False, "code": "bad_request", "message": "不认识的请求"})
                continue
            timer = deadline(req.get("limit") or LIMIT)
            try:
                rs = getattr(bs, QUERIES[req["index"]])(date=str(req.get("date") or ""))
                if rs.error_code != "0":
                    reply({"ok": False, "code": str(rs.error_code), "message": str(rs.error_msg)})
                    continue
                rows = []
                while rs.error_code == "0" and rs.next():
                    rows.append(rs.get_row_data())
                reply({"ok": True, "op": "members", "fields": list(rs.fields), "rows": rows})
            except Exception as exc:  # noqa: BLE001  返回的东西它自己解析不了
                reply({"ok": False, "code": "client_error", "message": f"{type(exc).__name__}: {exc}"})
            finally:
                timer.cancel()
    finally:
        try:
            bs.logout()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
