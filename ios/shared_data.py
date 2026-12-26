"""iPhone 版（Swift）和电脑版共用的数据表：由 Python 导出成 JSON，打进 App，两边只留一份。

    .venv/bin/python ios/shared_data.py export   重新导出
    .venv/bin/python ios/shared_data.py check    导出的文件和现在的代码一致吗（tests/test_ios_shared_data.py 也查）

导出的是「数据」：版本号、内置策略的说明和参数、自定义条件的语法说明、强化学习方案的数值和说明、
AI 服务预设（接口地址、模型、附加参数、读取模型列表的特殊做法）、系统提示词、给模型用的工具定义、
选股的说明（GET /api/screen/meta 的全部内容，加上股票池取数用的排行榜板块、指数代码、起码的只数，选股记录跟踪的固定说明）、
策略信号的固定提示、回测结果里实验记录的固定说明（server/quant/records.py：来源和复权办法的名字、行情摘要的前缀、
「试过几组」和折算夏普的说明）。算法、各家接口的特殊处理、动态拼出来的句子两边各自实现（用 ios/fixtures.py 的对照素材核对）。
文件：ios/KanpanCore/Sources/KanpanCore/Resources/shared.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUTPUT = ROOT / "ios" / "KanpanCore" / "Sources" / "KanpanCore" / "Resources" / "shared.json"


def build() -> dict:
    from stockagent import __version__, aiprofile, program
    from stockagent import screen
    from stockagent.backtest.expr import DOC as EXPR_DOC
    from stockagent.backtest.expr import MAX_LEN, MAX_NODES, MAX_WINDOW
    from stockagent.backtest import rl, signals
    from stockagent.backtest.strategies import list_strategies
    from stockagent.brain.prompts import SYSTEM_PROMPT
    from stockagent.server.quant import records
    from stockagent.tools import TOOLS

    return {
        "_comment": "由 ios/shared_data.py 从 Python 版导出，不要手改；改 Python 那边再重新导出。",
        "version": __version__,
        "strategies": list_strategies(),
        "expression": {"help": EXPR_DOC, "max_len": MAX_LEN, "max_nodes": MAX_NODES, "max_window": MAX_WINDOW},
        "rl": {"default_preset": rl.DEFAULT_PRESET, "presets": rl.presets_public(), "custom": rl.custom_public()},
        "ai": {
            "anthropic_host": aiprofile.ANTHROPIC_HOST,
            "limits": {"url": aiprofile.MAX_URL, "model": aiprofile.MAX_MODEL, "key": aiprofile.MAX_KEY},
            "presets": [{"id": p.id, "name": p.name, "format": p.format, "base_url": p.base_url, "models": list(p.models),
                         "note": p.note, "extra": p.extra, "echo_reasoning": p.echo_reasoning, "listing": p.listing}
                        for p in aiprofile.PRESETS],
        },
        "system_prompt": SYSTEM_PROMPT,
        "tools": [{"name": t.name, "title": t.title, "description": t.description, "input_schema": t.input_schema}
                  for t in TOOLS],
        "screen": {
            "meta": screen.meta(),
            # meta 里没有的：股票池怎么取（排行榜的板块、指数代码、从全部 A 股里挑哪个板块、起码该有几只）
            "universes": [{"id": u.id, "board": u.board, "index": u.index, "segment": u.segment, "min_total": u.min_total}
                          for u in screen.UNIVERSES.values()],
            # 选股记录的事后跟踪：固定的说明、一次最多按复权修正几只、核对除权除息的并发数
            "track": {"price_note": screen.TRACK_PRICE_NOTE, "weight_note": screen.TRACK_WEIGHT_NOTE,
                      "sample_note": screen.TRACK_SAMPLE_NOTE, "max_adjusted": screen.MAX_ADJUSTED,
                      "action_workers": screen.ACTION_WORKERS},
        },
        "signals": {
            "years": signals.YEARS, "max_params_len": signals.MAX_PARAMS_LEN, "watchlist_max": signals.WATCHLIST_MAX,
            "no_signal": signals.NO_SIGNAL, "needs_params": signals.NEEDS_PARAMS, "disclaimer": signals.DISCLAIMER,
            "signal_day_note": signals.SIGNAL_DAY_NOTE, "small_sample": signals.SMALL_SAMPLE,
        },
        "records": {
            "texts": records.TEXTS, "source": records.SOURCE, "source_names": records.SOURCE_NAMES,
            "adjust_names": records.ADJUST_NAMES, "fingerprint_tag": records.FINGERPRINT_TAG, "kinds": list(records.KINDS),
            "rl_title": records.RL_TITLE, "app_name": program.APP_NAME,
        },
    }


def render(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False) + "\n"


def check() -> bool:
    return OUTPUT.exists() and OUTPUT.read_text(encoding="utf-8") == render(build())


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "export":
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(render(build()), encoding="utf-8")
        print("已导出：" + str(OUTPUT))
    elif command == "check":
        ok = check()
        print("一致" if ok else "不一致：跑 ios/shared_data.py export，并检查 Swift 版是否要跟着改")
        sys.exit(0 if ok else 1)
    else:
        print(__doc__)
        sys.exit(2)
