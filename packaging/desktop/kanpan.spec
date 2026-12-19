# -*- mode: python ; coding: utf-8 -*-
# 电脑版安装包的 PyInstaller 配置，Mac 和 Windows 共用：
#   Mac：     dist/QPan金融终端.app                   （build_mac.sh 再把它装进 .dmg）
#   Windows： dist/QPan-Terminal/QPan-Terminal.exe     （installer.iss 再做成安装程序）
# 在项目根目录运行：pyinstaller packaging/desktop/kanpan.spec --distpath dist --workpath build/pyinstaller
# Windows 的程序文件名用英文：个别安装、杀毒工具处理中文文件名有问题；界面上显示的名字仍是"QPan金融终端"。
# 2026-12-19 以前叫"看盘助手"（Windows 上是 Kanpan.exe）。bundle id 和图标文件名（kanpan.icns / .ico）没改：
# 靠同一个 bundle id 覆盖安装、留住窗口里的本地设置。

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

HERE = Path(SPECPATH)
ROOT = HERE.parent.parent
VERSION = "0.2.0"
MAC = sys.platform == "darwin"
NAME = "QPan金融终端" if MAC else "QPan-Terminal"

datas = [
    (str(ROOT / "stockagent" / "web"), "stockagent/web"),                         # 前端页面
    (str(ROOT / "stockagent" / "backtest" / "rl_universe.json"), "stockagent/backtest"),
]


def own_modules():
    """stockagent 里每一个 .py 对应的模块名，照文件数，一个不落。

    不用 collect_submodules("stockagent")：它在另一个进程里 import 这个包来数，那个进程的路径里没有项目目录，
    数出来是空的，也不报错。功能模块（server/pa、market、chart、research、workspace、runtime……）是注册表在运行时
    按名字加载的，静态分析看不到，只能靠这里列出来——2026-12-09 发现打出来的包里少了它们，注册表把"找不到"当成
    "还没做"，页面只是少了几个入口，自检还照样通过。下面 Analysis 之后再核对一遍，少一个就不让打。"""
    names = []
    for path in sorted((ROOT / "stockagent").rglob("*.py")):
        parts = path.relative_to(ROOT).with_suffix("").parts
        if "web" in parts:
            continue
        names.append(".".join(parts[:-1] if parts[-1] == "__init__" else parts))
    return names


# uvicorn 按字符串名字加载协议和事件循环的实现，静态分析看不到
hiddenimports = own_modules() + collect_submodules("uvicorn")

a = Analysis(
    [str(HERE / "launch.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    # stockagent 的模块除了编译好的那份，再原样带一份 .py 源码（2 MB 多）：导出到 Colab（server/runtime/colab.py）要把
    # colab_helper.py 和任务用到的 stockagent 模块的源码放进笔记本，安装包里默认只有编译好的，读不到源码。
    # 程序自己仍然从编译好的那份加载（PyInstaller 的 pyz+py 模式），源码只是摆在 <安装目录>/stockagent/… 给导出读。
    module_collection_mode={"stockagent": "pyz+py"},
    excludes=["tkinter", "pytest", "IPython", "matplotlib", "PyInstaller"],
    noarchive=False,
)
not_packed = sorted(set(own_modules()) - {entry[0] for entry in a.pure})
if not_packed:
    raise SystemExit("这些 stockagent 模块没有被打进包里（多半是它 import 的东西找不到）：" + "、".join(not_packed))
pyz = PYZ(a.pure)

version_file = None
if not MAC:
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                      VarFileInfo, VarStruct, VSVersionInfo)
    nums = tuple(int(x) for x in VERSION.split(".")) + (0,)
    version_file = VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[StringFileInfo([StringTable("080404B0", [
                  StringStruct("FileDescription", "QPan金融终端"), StringStruct("ProductName", "QPan金融终端"),
                  StringStruct("FileVersion", VERSION), StringStruct("ProductVersion", VERSION),
                  StringStruct("OriginalFilename", f"{NAME}.exe"), StringStruct("InternalName", NAME)])]),
              VarFileInfo([VarStruct("Translation", [0x0804, 1200])])])

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=NAME,
    console=False,                       # 不弹黑色的命令行窗口
    icon=str(HERE / ("kanpan.icns" if MAC else "kanpan.ico")),
    version=version_file,
    codesign_identity=None,              # Mac 上做"临时签名"（ad-hoc）；正式签名要 Developer ID 证书
)
coll = COLLECT(exe, a.binaries, a.datas, name=NAME)

if MAC:
    app = BUNDLE(
        coll,
        name=f"{NAME}.app",
        icon=str(HERE / "kanpan.icns"),
        bundle_identifier="com.kanpanassistant.desktop",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "QPan金融终端",
            "CFBundleName": "QPan金融终端",
            "CFBundleShortVersionString": VERSION,
            "LSMinimumSystemVersion": "14.0",     # pip 在 Apple 芯片上装的 numpy 按 macOS 14 编译，更老的系统上打开就报错
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,          # 跟随系统的深色模式
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},   # 页面来自本机的 http://127.0.0.1
            "LSApplicationCategoryType": "public.app-category.finance",
        },
    )
