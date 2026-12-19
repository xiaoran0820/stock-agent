#!/usr/bin/env bash
# 打 Mac 版安装包：dist/QPan-Terminal-<版本>-mac.dmg，里面是 QPan金融终端.app，拖进"应用程序"就装好了。
# dmg 的文件名用英文，和发到 GitHub release 上的一样（release 的文件名里有中文会被改掉）。
#   packaging/desktop/build_mac.sh            打包，并自检（服务能启动、页面文件齐全）
#   packaging/desktop/build_mac.sh --smoke    另外真的打开一次窗口，等页面显示出来再自动关掉
# 用单独的虚拟环境 build/venv-desktop 装 pywebview 和 PyInstaller，不动项目的 .venv。
set -euo pipefail
cd "$(dirname "$0")/../.."
VERSION=0.2.0
APP="dist/QPan金融终端.app"
DMG="dist/QPan-Terminal-$VERSION-mac.dmg"
VENV=build/venv-desktop
PY="${PYTHON:-python3}"

[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -r packaging/desktop/requirements.txt
"$VENV/bin/python" packaging/make_icons.py
rm -rf "$APP" build/pyinstaller
"$VENV/bin/pyinstaller" packaging/desktop/kanpan.spec --noconfirm --distpath dist --workpath build/pyinstaller

# 打好的程序自己检查一遍，用临时的数据目录，不碰你的自选股和对话
CHECK="$(mktemp -d)"
STOCKAGENT_DATA_DIR="$CHECK/data" "$APP/Contents/MacOS/QPan金融终端" --self-check "$CHECK/self-check.json"
if [ "${1:-}" = "--smoke" ]; then
  STOCKAGENT_DATA_DIR="$CHECK/data" "$APP/Contents/MacOS/QPan金融终端" --smoke-test "$CHECK/smoke.json"
fi
rm -rf "$CHECK"

STAGE="$(mktemp -d)"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
rm -f "$DMG"
hdiutil create -quiet -volname "QPan金融终端" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$STAGE"
echo "已生成：$DMG"
