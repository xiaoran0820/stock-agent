"""iPhone 版（Swift）用的共用数据表（ios/KanpanCore/Sources/KanpanCore/Resources/shared.json）和现在的代码一致。

策略的说明和参数等由 Python 导出、打进 App，两边只留一份。改了这些数据（比如加了策略参数），
跑 `.venv/bin/python ios/shared_data.py export` 重新导出，并检查 Swift 版是否要跟着改。
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_ios_shared_data_is_current():
    spec = importlib.util.spec_from_file_location("ios_shared_data", ROOT / "ios" / "shared_data.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.check(), "iPhone 版的共用数据表过期了：跑 ios/shared_data.py export"
