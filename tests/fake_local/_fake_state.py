"""三个替身包共用：状态从环境变量 FAKE_LOCAL_DIR 指的目录里的 state.json 读，每次调用记进同一个目录的 calls.jsonl。"""

import json
import os


def state(program: str) -> dict:
    with open(os.path.join(os.environ["FAKE_LOCAL_DIR"], "state.json"), encoding="utf-8") as f:
        return json.load(f).get(program, {})


def log(name: str, **fields) -> None:
    with open(os.path.join(os.environ["FAKE_LOCAL_DIR"], "calls.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"fn": name, **fields}, ensure_ascii=False, default=str) + "\n")
