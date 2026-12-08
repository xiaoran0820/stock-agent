"""示例模块的后端：GET /api/hello_echo/ping 把给的话回出来，记着一共被问了几次。

次数存在模块自己的数据目录（deps.module_data）里：卸载只删代码，数据留着，再装回来接着数。
停用、卸载时运行环境会调 close：这里写一个 closed.txt，测试据此核对 close 被调到了。
"""

from __future__ import annotations

import json
from pathlib import Path

GREETING = "你好"          # 测试会改这一行再「重新加载」，核对换上了新代码


def register(deps):
    data = Path(deps.module_data)
    count_file = data / "count.json"

    def bump() -> int:
        try:
            n = int(json.loads(count_file.read_text(encoding="utf-8"))["count"])
        except (OSError, ValueError, KeyError, TypeError):
            n = 0
        n += 1
        count_file.write_text(json.dumps({"count": n}), encoding="utf-8")
        return n

    @deps.app.get("/api/hello_echo/ping")
    def ping(text: str = ""):
        return {"echo": (text or GREETING)[:200], "count": bump(), "module": deps.module_id}

    def echo(args: dict) -> dict:
        return {"echo": str((args or {}).get("text") or GREETING)[:200]}

    def close() -> None:
        (data / "closed.txt").write_text("closed", encoding="utf-8")

    return {
        "features": ["hello_echo"],
        "tools": [{
            "name": "hello_echo_ping",
            "title": "示例模块：回一句话",
            "description": "示例模块（测试用）：把给的一句话原样回出来。",
            "effects": ["read"],
            "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}},
            "handler": echo,
        }],
        "close": close,
    }
