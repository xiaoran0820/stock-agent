"""生成应用图标（三根 K 线：两根空心阳线、一根实心阴线）。只依赖 numpy。

    python scripts/make_icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent.parent / "stockagent" / "web" / "icons"
INK = (20, 33, 58)
UP = (240, 82, 74)
DOWN = (22, 168, 138)
SS = 4  # 超采样倍数，用来抗锯齿


def _png(path: Path, rgba: np.ndarray) -> None:
    h, w, _ = rgba.shape
    raw = b"".join(b"\x00" + rgba[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _rounded_mask(n: int, radius: float) -> np.ndarray:
    y, x = np.mgrid[0:n, 0:n] + 0.5
    dx = np.maximum(np.maximum(radius - x, x - (n - radius)), 0)
    dy = np.maximum(np.maximum(radius - y, y - (n - radius)), 0)
    return (dx * dx + dy * dy) <= radius * radius


def render(size: int, rounded: bool, glyph_scale: float) -> np.ndarray:
    n = size * SS
    img = np.zeros((n, n, 4), dtype=np.float64)
    mask = _rounded_mask(n, n * 0.225) if rounded else np.ones((n, n), dtype=bool)
    img[mask] = (*INK, 255)

    def rect(x0: float, y0: float, x1: float, y1: float, color: tuple[int, int, int]) -> None:
        """坐标是以图标中心为原点、半边长为 1 的相对坐标。"""
        c, half = n / 2, n / 2 * glyph_scale
        xa, xb = int(round(c + x0 * half)), int(round(c + x1 * half))
        ya, yb = int(round(c + y0 * half)), int(round(c + y1 * half))
        img[ya:yb, xa:xb] = (*color, 255)

    def candle(cx: float, top: float, bottom: float, wick_top: float, wick_bottom: float,
               color: tuple[int, int, int], hollow: bool) -> None:
        w, wick, stroke = 0.15, 0.03, 0.045
        rect(cx - wick, wick_top, cx + wick, wick_bottom, color)
        rect(cx - w, top, cx + w, bottom, color)
        if hollow:
            rect(cx - w + stroke, top + stroke, cx + w - stroke, bottom - stroke, INK)

    candle(-0.46, 0.02, 0.44, -0.12, 0.60, UP, hollow=True)
    candle(0.00, -0.40, 0.14, -0.62, 0.30, UP, hollow=True)
    candle(0.46, -0.30, 0.08, -0.46, 0.24, DOWN, hollow=False)

    small = img.reshape(size, SS, size, SS, 4).mean(axis=(1, 3))
    return np.clip(np.round(small), 0, 255).astype(np.uint8)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    _png(OUT / "icon-192.png", render(192, True, 0.98))
    _png(OUT / "icon-512.png", render(512, True, 0.98))
    _png(OUT / "icon-maskable-512.png", render(512, False, 0.70))     # 可遮罩图标：内容留在安全区内
    _png(OUT / "apple-touch-icon.png", render(180, False, 0.92))      # iOS 自己裁圆角，不能有透明
    print("图标已生成：", ", ".join(p.name for p in sorted(OUT.glob("*.png"))))


if __name__ == "__main__":
    main()
