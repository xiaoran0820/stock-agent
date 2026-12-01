"""iPhone 版（Swift）的对照素材还和现在的 Python 代码对得上吗（不联网）。

素材是 ios/fixtures.py 用 Python 版算出来的期望结果，Swift 测试读同一份。改了 iPhone 版会用到的后端代码
（docs/ios-swift-plan.md「要搬的东西」），这里会报错：跑 `.venv/bin/python ios/fixtures.py expect`
重新生成，并在 Swift 版里做同样的改动。

素材是在 Apple 芯片的 Mac 上生成的：pandas 在那里编译出来的代码用了乘加指令，别的平台上末位可能不同，
所以只在 Apple 芯片的 Mac 上检查。
"""

import importlib.util
import platform
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(not (platform.system() == "Darwin" and platform.machine() == "arm64"),
                                reason="对照素材是在 Apple 芯片的 Mac 上生成的")


def _fixtures_module():
    spec = importlib.util.spec_from_file_location("ios_fixtures", ROOT / "ios" / "fixtures.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ios_fixtures_match_current_python_code():
    problems = _fixtures_module().check()
    assert not problems, "iPhone 版的对照素材和现在的 Python 代码对不上，跑 ios/fixtures.py expect 重新生成，" \
                         "并在 Swift 版里做同样的改动：\n" + "\n".join(problems)
