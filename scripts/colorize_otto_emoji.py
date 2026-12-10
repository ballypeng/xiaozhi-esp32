#!/usr/bin/env python3
"""Recolour the Otto GIF emoji collection.

The upstream ``txp666/otto-emoji-gif-component`` GIFs are white-on-black
grayscale (16 gray levels in a single global colour table). This script
rewrites *only* the GIF colour tables, mapping every gray level onto a
per-expression colour ramp. Frames, LZW data, timing, disposal and
transparency stay byte-for-byte identical, so animation and file size are
unchanged.

Usage::

    python scripts/colorize_otto_emoji.py                    # default src/dst
    python scripts/colorize_otto_emoji.py --list             # print the themes
    python scripts/colorize_otto_emoji.py --background black # keep a black backdrop

The generated files live in ``main/boards/otto-robot/emoji`` and are packed by
``scripts/build_default_assets.py`` when the board selects the
``otto-gif-color`` emoji collection. Regenerate them after changing a theme
below, then rebuild the board so ``generated_assets.bin`` is refreshed.
"""

from __future__ import annotations

import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = ROOT / "managed_components" / "txp666__otto-emoji-gif-component" / "gifs"
DEFAULT_DST = ROOT / "main" / "boards" / "otto-robot" / "emoji"

# (deep colour, bright colour) per expression. The ramp runs
# background -> deep -> bright -> light tint of bright, so the face keeps its
# anti-aliased edges while every expression gets its own hue.
THEMES: dict[str, tuple[int, int]] = {
    "neutral": (0x4FC3F7, 0xB3E5FC),
    "happy": (0xFFB300, 0xFFEE58),
    "laughing": (0xFF7043, 0xFFD54F),
    "funny": (0x7CB342, 0xD4E157),
    "sad": (0x3D5AFE, 0x82B1FF),
    "angry": (0xD50000, 0xFF6D00),
    "crying": (0x0288D1, 0x81D4FA),
    "loving": (0xF50057, 0xFF80AB),
    "embarrassed": (0xFF5252, 0xFFCDD2),
    "surprised": (0xFF6F00, 0xFFD180),
    "shocked": (0xAA00FF, 0xEA80FC),
    "thinking": (0x00897B, 0x4DB6AC),
    "winking": (0x00C853, 0xB9F6CA),
    "cool": (0x304FFE, 0x8C9EFF),
    "relaxed": (0x26A69A, 0xA7FFEB),
    "delicious": (0xFF5722, 0xFFAB91),
    "kissy": (0xE91E63, 0xF8BBD0),
    "confident": (0xFFA000, 0xFFE082),
    "sleepy": (0x7E57C2, 0xD1C4E9),
    "silly": (0xAB47BC, 0xE1BEE7),
    "confused": (0x5C6BC0, 0xC5CAE9),
}
FALLBACK_THEME = (0x90A4AE, 0xCFD8DC)


def _rgb(value: int) -> tuple[int, int, int]:
    return ((value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def build_ramp(deep: int, bright: int, background: str):
    """Return a function mapping a gray level (0-255) to an RGB tuple."""
    deep_rgb = _rgb(deep)
    bright_rgb = _rgb(bright)
    black = (0, 0, 0)
    if background == "tint":
        backdrop = _mix(deep_rgb, black, 0.88)
    else:
        backdrop = black
    stops = [
        (0.00, backdrop),
        (0.30, _mix(deep_rgb, black, 0.45)),
        (0.65, bright_rgb),
        (1.00, _mix(bright_rgb, (255, 255, 255), 0.45)),
    ]

    def ramp(gray: int) -> tuple[int, int, int]:
        t = gray / 255.0
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                if t1 == t0:
                    return c0
                return _mix(c0, c1, (t - t0) / (t1 - t0))
        return stops[-1][1]

    return ramp


def find_color_tables(data: bytes) -> list[tuple[int, int]]:
    """Return ``(offset, entry_count)`` for every colour table in a GIF."""
    if data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("not a GIF file")
    flags = data[10]
    pos = 13
    tables: list[tuple[int, int]] = []
    if flags & 0x80:
        count = 2 << (flags & 7)
        tables.append((pos, count))
        pos += count * 3

    while pos < len(data):
        marker = data[pos]
        if marker == 0x21:  # extension: graphic control, application, comment...
            pos += 2
            while True:
                size = data[pos]
                pos += 1
                if size == 0:
                    break
                pos += size
        elif marker == 0x2C:  # image descriptor
            local_flags = data[pos + 9]
            pos += 10
            if local_flags & 0x80:
                count = 2 << (local_flags & 7)
                tables.append((pos, count))
                pos += count * 3
            pos += 1  # LZW minimum code size
            while True:
                size = data[pos]
                pos += 1
                if size == 0:
                    break
                pos += size
        elif marker == 0x3B:  # trailer
            break
        else:
            raise ValueError(f"unexpected block 0x{marker:02x} at offset {pos}")
    return tables


def recolor(data: bytes, ramp) -> bytes:
    """Rewrite every gray palette entry through ``ramp``; leave the rest as is."""
    tables = find_color_tables(data)
    if not tables:
        raise ValueError("GIF has no colour table")
    out = bytearray(data)
    for offset, count in tables:
        for index in range(count):
            entry = offset + index * 3
            red, green, blue = data[entry], data[entry + 1], data[entry + 2]
            if not red == green == blue:
                raise ValueError(f"palette entry {index} is not gray: {(red, green, blue)}")
            out[entry:entry + 3] = bytes(ramp(red))
    return bytes(out)


def _without_tables(data: bytes, tables: list[tuple[int, int]]) -> bytes:
    masked = bytearray(data)
    for offset, count in tables:
        masked[offset:offset + count * 3] = b"\x00" * (count * 3)
    return bytes(masked)


def colorize_file(src: Path, dst: Path, background: str) -> tuple[int, int]:
    """Recolour one GIF and return ``(source_size, output_size)``."""
    data = src.read_bytes()
    deep, bright = THEMES.get(src.stem, FALLBACK_THEME)
    recolored = recolor(data, build_ramp(deep, bright, background))
    # Self-check: only the colour tables may differ.
    src_tables = find_color_tables(data)
    dst_tables = find_color_tables(recolored)
    if src_tables != dst_tables or _without_tables(data, src_tables) != _without_tables(
        recolored, dst_tables
    ):
        raise ValueError("recoloured GIF differs outside its colour tables")
    dst.write_bytes(recolored)
    return len(data), len(recolored)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--src", type=Path, default=DEFAULT_SRC, help="grayscale GIF directory")
    parser.add_argument("--dst", type=Path, default=DEFAULT_DST, help="output directory")
    parser.add_argument(
        "--background",
        choices=("tint", "black"),
        default="tint",
        help="backdrop for the darkest gray level (default: dark tint of the theme)",
    )
    parser.add_argument("--list", action="store_true", help="print the colour themes and exit")
    args = parser.parse_args()

    if args.list:
        for name, (deep, bright) in sorted(THEMES.items()):
            print(f"{name:12s} deep=#{deep:06X} bright=#{bright:06X}")
        print(f"{'(fallback)':12s} deep=#{FALLBACK_THEME[0]:06X} bright=#{FALLBACK_THEME[1]:06X}")
        return 0

    if not args.src.is_dir():
        print(f"error: source directory not found: {args.src}", file=sys.stderr)
        print("hint: run a build once so the component manager downloads the GIFs", file=sys.stderr)
        return 1

    sources = sorted(args.src.glob("*.gif"))
    if not sources:
        print(f"error: no GIF files in {args.src}", file=sys.stderr)
        return 1

    args.dst.mkdir(parents=True, exist_ok=True)
    total_src = total_dst = 0
    for src in sources:
        theme = THEMES.get(src.stem)
        try:
            src_size, dst_size = colorize_file(src, args.dst / src.name, args.background)
        except ValueError as error:
            print(f"skip {src.name}: {error}", file=sys.stderr)
            continue
        total_src += src_size
        total_dst += dst_size
        marker = "" if theme else "  (fallback theme)"
        print(f"{src.name:18s} {src_size:7d} -> {dst_size:7d} bytes{marker}")

    print(f"wrote {len(sources)} files to {args.dst} ({total_src} -> {total_dst} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
