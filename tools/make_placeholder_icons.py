#!/usr/bin/env python3
"""Draw placeholder icons (a white T on a blue tile) until real artwork exists.

Standard library only. Real artwork replaces assets/app.ico and the PNG files in
assets/android/, which must keep their sizes.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
# Android density -> scale. A launcher icon is 48 units wide, an adaptive layer 108.
DENSITIES = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}
TILE = (0x1F, 0x5F, 0xBF)
INK = (0xFF, 0xFF, 0xFF)
SAMPLES = 4


def _inside_tile(x: float, y: float) -> bool:
    radius = 0.2
    cx = min(max(x, radius), 1 - radius)
    cy = min(max(y, radius), 1 - radius)
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius**2


def _inside_letter(x: float, y: float) -> bool:
    bar = 0.24 <= x <= 0.76 and 0.25 <= y <= 0.38
    stem = 0.43 <= x <= 0.57 and 0.25 <= y <= 0.77
    return bar or stem


def render(size: int) -> list[list[tuple[int, int, int, int]]]:
    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            tile = ink = 0
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    x = (px + (sx + 0.5) / SAMPLES) / size
                    y = (py + (sy + 0.5) / SAMPLES) / size
                    if _inside_tile(x, y):
                        tile += 1
                        ink += _inside_letter(x, y)
            if not tile:
                row.append((0, 0, 0, 0))
                continue
            mix = ink / tile
            rgb = tuple(round(t + (i - t) * mix) for t, i in zip(TILE, INK))
            row.append((*rgb, round(255 * tile / SAMPLES**2)))
        rows.append(row)
    return rows


def render_layer(size: int) -> list[list[tuple[int, int, int, int]]]:
    """The letter alone, for the middle 72 of the 108 units that Android shows."""
    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            ink = sum(
                _inside_letter(
                    ((px + (sx + 0.5) / SAMPLES) / size - 0.5) * 1.5 + 0.5,
                    ((py + (sy + 0.5) / SAMPLES) / size - 0.5) * 1.5 + 0.5,
                )
                for sy in range(SAMPLES)
                for sx in range(SAMPLES)
            )
            row.append((*TILE, round(255 * ink / SAMPLES**2)) if ink else (0, 0, 0, 0))
        rows.append(row)
    return rows


def as_bmp(rows) -> bytes:
    size = len(rows)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = b"".join(bytes((b, g, r, a)) for row in reversed(rows) for r, g, b, a in row)
    mask = bytes(((size + 31) // 32) * 4 * size)
    return header + pixels + mask


def as_png(rows) -> bytes:
    size = len(rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\0" + b"".join(bytes(p) for p in row) for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def as_ico(sizes: list[int]) -> bytes:
    images = [as_png(render(s)) if s >= 256 else as_bmp(render(s)) for s in sizes]
    offset = 6 + 16 * len(sizes)
    out = struct.pack("<HHH", 0, 1, len(sizes))
    for size, image in zip(sizes, images):
        out += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return out + b"".join(images)


def main() -> None:
    ASSETS.mkdir(exist_ok=True)
    # Compiled into the executable by patch_engine.py.
    (ASSETS / "app.ico").write_bytes(as_ico([16, 24, 32, 48, 64, 256]))
    for density, scale in DENSITIES.items():
        folder = ASSETS / "android" / density
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ic_launcher.png").write_bytes(as_png(render(round(48 * scale))))
        (folder / "ic_launcher_foreground.png").write_bytes(as_png(render_layer(round(108 * scale))))


if __name__ == "__main__":
    main()
