# -*- mode: python ; coding: utf-8 -*-
# 电脑版安装包的 PyInstaller 配置，Mac 和 Windows 共用：
#   Mac：     dist/看盘助手.app            （build_mac.sh 再把它装进 .dmg）
#   Windows： dist/Kanpan/Kanpan.exe       （installer.iss 再做成安装程序）
# 在项目根目录运行：pyinstaller packaging/desktop/kanpan.spec --distpath dist --workpath build/pyinstaller
# Windows 的程序文件名用英文：个别安装、杀毒工具处理中文文件名有问题；界面上显示的名字仍是"看盘助手"。

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

HERE = Path(SPECPATH)
ROOT = HERE.parent.parent
VERSION = "0.1.0"
MAC = sys.platform == "darwin"
NAME = "看盘助手" if MAC else "Kanpan"

datas = [
    (str(ROOT / "stockagent" / "web"), "stockagent/web"),                         # 前端页面
    (str(ROOT / "stockagent" / "backtest" / "rl_universe.json"), "stockagent/backtest"),
]
# uvicorn 按字符串名字加载协议和事件循环的实现，静态分析看不到
hiddenimports = collect_submodules("stockagent") + collect_submodules("uvicorn")

a = Analysis(
    [str(HERE / "launch.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "IPython", "matplotlib", "PyInstaller"],
    noarchive=False,
)
pyz = PYZ(a.pure)

version_file = None
if not MAC:
    from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                      VarFileInfo, VarStruct, VSVersionInfo)
    nums = tuple(int(x) for x in VERSION.split(".")) + (0,)
    version_file = VSVersionInfo(
        ffi=FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[StringFileInfo([StringTable("080404B0", [
                  StringStruct("FileDescription", "看盘助手"), StringStruct("ProductName", "看盘助手"),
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
            "CFBundleDisplayName": "看盘助手",
            "CFBundleName": "看盘助手",
            "CFBundleShortVersionString": VERSION,
            "LSMinimumSystemVersion": "14.0",     # pip 在 Apple 芯片上装的 numpy 按 macOS 14 编译，更老的系统上打开就报错
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,          # 跟随系统的深色模式
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},   # 页面来自本机的 http://127.0.0.1
            "LSApplicationCategoryType": "public.app-category.finance",
        },
    )
