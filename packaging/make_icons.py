"""生成各个安装包要用的应用图标，图案和网页图标相同（三根 K 线，见 scripts/make_icons.py）。

    python packaging/make_icons.py

输出：
  packaging/ios/icons/kanpan-<尺寸>.png     iPhone App：不透明、不带圆角（iOS 自己裁圆角）
  packaging/desktop/kanpan.ico             Windows：一个文件里放多个尺寸
  packaging/desktop/kanpan.icns            macOS：只在 Mac 上生成（要用系统自带的 iconutil）
"""

from __future__ import annotations

import importlib.util
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("web_icons", HERE.parent / "scripts" / "make_icons.py")
web_icons = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(web_icons)

IOS_SIZES = (20, 29, 40, 58, 60, 76, 80, 87, 120, 152, 167, 180, 1024)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
ICNS = {"16x16": 16, "16x16@2x": 32, "32x32": 32, "32x32@2x": 64, "128x128": 128, "128x128@2x": 256,
        "256x256": 256, "256x256@2x": 512, "512x512": 512, "512x512@2x": 1024}


def desktop_art(size: int) -> np.ndarray:
    """电脑上的图标：圆角方块四周留一圈透明边（macOS 的图标规范大约留 10%，Windows 上看着也协调）。"""
    inner = round(size * 0.82)
    art = web_icons.render(inner, True, 0.98)
    canvas = np.zeros((size, size, 4), dtype=art.dtype)
    off = (size - inner) // 2
    canvas[off:off + inner, off:off + inner] = art
    return canvas


def png_bytes(rgba: np.ndarray) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "x.png"
        web_icons._png(path, rgba)
        return path.read_bytes()


def write_ico(path: Path, sizes=ICO_SIZES) -> None:
    """ICO 文件：文件头 + 每个尺寸一条目录 + PNG 数据（Windows Vista 以后都认 PNG 格式的图标）。"""
    blobs = [(size, png_bytes(desktop_art(size))) for size in sizes]
    offset = 6 + 16 * len(blobs)
    head = struct.pack("<HHH", 0, 1, len(blobs))
    entries = b""
    for size, data in blobs:
        side = 0 if size >= 256 else size                     # 256 在目录里记作 0
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(head + entries + b"".join(data for _, data in blobs))


def write_icns(path: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "kanpan.iconset"
        iconset.mkdir()
        for name, size in ICNS.items():
            web_icons._png(iconset / f"icon_{name}.png", desktop_art(size))
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(path)], check=True)


def main() -> None:
    try:
        sys.stdout.reconfigure(errors="replace")      # Windows 的英文控制台（cp1252）打印不了中文，别因此报错
    except (AttributeError, ValueError):
        pass
    ios = HERE / "ios" / "icons"
    ios.mkdir(parents=True, exist_ok=True)
    for size in IOS_SIZES:
        web_icons._png(ios / f"kanpan-{size}.png", web_icons.render(size, False, 0.92))
    desktop = HERE / "desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    write_ico(desktop / "kanpan.ico")
    made = [f"ios/icons（{len(IOS_SIZES)} 个尺寸）", "desktop/kanpan.ico"]
    if sys.platform == "darwin" and shutil.which("iconutil"):
        write_icns(desktop / "kanpan.icns")
        made.append("desktop/kanpan.icns")
    print("已生成：" + "、".join(made))


if __name__ == "__main__":
    main()
