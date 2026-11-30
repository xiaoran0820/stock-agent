#!/usr/bin/env bash
# 给 iPhone 版编译 pandas（PyPI 上没有 iOS 版的安装包），再把 jiter 替身打成安装包，都放进 packaging/ios/wheels/。
#   packaging/ios/build_wheels.sh            约 5 分钟（M4 Pro）
# 需要：Xcode、python.org 的 Python 3.13（和 iPhone 版用的 Python 版本一致）。编译工具装在 build/venv-ioswheels。
#
# pandas 原样编译不过，要打两处补丁（只改编译用的源码副本）：
#   1. pandas/meson.build 用 `import numpy` 找头文件；交叉编译时装的是 iOS 版 numpy，在 Mac 上加载不了。
#      改成只定位 numpy 包的位置、不导入它。
#   2. iOS SDK 的 MacTypes.h 把 nil 定义成了宏，和 pandas/_libs/include/pandas/skiplist.h 里叫 nil 的成员冲突，改名。
# numpy 的 iOS 版在 BeeWare 的软件源上（不在 PyPI），编译时要用它的头文件。
set -euo pipefail
cd "$(dirname "$0")"
HERE="$(pwd)"
PANDAS_VERSION=3.1.1
PY="${PYTHON:-/Library/Frameworks/Python.framework/Versions/3.13/bin/python3}"
VENV="$HERE/../../build/venv-ioswheels"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check cibuildwheel ninja

URL="$("$VENV/bin/python" -c "import json, urllib.request; d = json.load(urllib.request.urlopen('https://pypi.org/pypi/pandas/$PANDAS_VERSION/json')); print([u['url'] for u in d['urls'] if u['packagetype'] == 'sdist'][0])")"
curl -sSL "$URL" | tar xz -C "$WORK"
SRC="$WORK/pandas-$PANDAS_VERSION"

"$VENV/bin/python" - "$SRC" <<'PY'
import sys
from pathlib import Path

src = Path(sys.argv[1])
meson = src / "pandas" / "meson.build"
text = meson.read_text()
old = "import numpy as np\n"
assert old in text, "pandas/meson.build 变了，补丁要重新写"
text = text.replace(old, "import importlib.util\n", 1).replace(
    "np.get_include()",
    'os.path.join(os.path.dirname(importlib.util.find_spec("numpy").origin), "_core", "include")')
meson.write_text(text)

skiplist = src / "pandas" / "_libs" / "include" / "pandas" / "skiplist.h"
text = skiplist.read_text()
for old, new in (("node_t *nil;", "node_t *nil_node;"), ("result->nil = NIL;", "result->nil_node = NIL;"),
                 ("skp->head->next[i] = skp->nil;", "skp->head->next[i] = skp->nil_node;")):
    assert old in text, "skiplist.h 变了，补丁要重新写"
    text = text.replace(old, new)
skiplist.write_text(text)
print("pandas 源码已打好补丁")
PY

mkdir -p "$HERE/wheels"
PATH="$VENV/bin:$PATH" \
CIBW_BUILD="cp313-*" \
CIBW_XBUILD_TOOLS="ninja" \
CIBW_ENVIRONMENT_IOS='CFLAGS="-g0" PIP_ONLY_BINARY="numpy" PIP_EXTRA_INDEX_URL="https://pypi.anaconda.org/beeware/simple"' \
CIBW_TEST_SKIP="*" \
  "$VENV/bin/cibuildwheel" --platform ios --output-dir "$HERE/wheels" "$SRC"

"$VENV/bin/python" -m pip wheel --quiet --disable-pip-version-check --no-deps -w "$HERE/wheels" "$HERE/jiter-shim"
rm -rf "$HERE/jiter-shim/build" "$HERE"/jiter-shim/*.egg-info
ls -1 "$HERE/wheels"
