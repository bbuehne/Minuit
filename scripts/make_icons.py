"""Draw Minuit's app icons (a crescent moon: minuit is French for midnight).

Pure Python (zlib + struct), so no image library is needed. Writes PNGs into
src/minuit/static/icons; the outputs are committed. Run again only to change
the design:

    uv run python scripts/make_icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src" / "minuit" / "static" / "icons"
NIGHT = (15, 23, 42)  # slate-900
MOON = (250, 204, 21)  # amber-400
SAMPLES = 4  # supersampling per axis, for smooth edges


def png(path: Path, size: int, pixels: list[bytes]) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + row for row in pixels)
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # RGBA, 8 bits
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9))
                     + chunk(b"IEND", b""))


def draw(size: int, scale: float, rounded: bool) -> list[bytes]:
    """scale: the moon's size relative to the icon (smaller for maskable icons)."""
    cx = cy = size / 2
    r = size * 0.30 * scale
    # The crescent: the moon disc minus a disc shifted up and to the right.
    bx, by, br = cx + r * 0.42, cy - r * 0.30, r * 0.86
    corner = size * 0.22 if rounded else 0
    rows = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            moon = inside = 0
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    px, py = x + (sx + 0.5) / SAMPLES, y + (sy + 0.5) / SAMPLES
                    if corner:
                        dx = max(corner - px, 0, px - (size - corner))
                        dy = max(corner - py, 0, py - (size - corner))
                        if dx * dx + dy * dy > corner * corner:
                            continue
                    inside += 1
                    in_disc = (px - cx) ** 2 + (py - cy) ** 2 <= r * r
                    in_bite = (px - bx) ** 2 + (py - by) ** 2 <= br * br
                    if in_disc and not in_bite:
                        moon += 1
            n = SAMPLES * SAMPLES
            if not inside:
                row += b"\x00\x00\x00\x00"
                continue
            t = moon / inside
            colour = bytes(round(NIGHT[i] + (MOON[i] - NIGHT[i]) * t) for i in range(3))
            row += colour + bytes([round(255 * inside / n)])
        rows.append(bytes(row))
    return rows


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for size in (192, 512):
        png(OUT / f"icon-{size}.png", size, draw(size, 1.0, rounded=True))
        print(f"icons/icon-{size}.png")
    # Maskable: full-bleed background, moon inside the central safe zone.
    png(OUT / "maskable-512.png", 512, draw(512, 0.8, rounded=False))
    print("icons/maskable-512.png")
    png(OUT / "apple-touch-icon.png", 180, draw(180, 1.0, rounded=False))
    print("icons/apple-touch-icon.png")


if __name__ == "__main__":
    main()
