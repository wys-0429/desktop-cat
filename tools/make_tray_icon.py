"""Create the Windows notification-area icon from the sitting cat frame."""

from __future__ import annotations

import struct
from pathlib import Path

from prepare_sprites import read_rgba_png, write_rgba_png


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "assets" / "cats" / "orange_white" / "frames" / "frame_04.png"
PNG_TARGET = ROOT / "assets" / "tray_icon.png"
ICO_TARGET = ROOT / "assets" / "tray_icon.ico"


def main() -> None:
    width, height, pixels = read_rgba_png(SOURCE)
    visible = [index for index in range(width * height) if pixels[index * 4 + 3] > 24]
    xs = [index % width for index in visible]
    ys = [index // width for index in visible]
    left, right = min(xs), max(xs) + 1
    top, bottom = min(ys), max(ys) + 1

    size = 128
    padding = 8
    source_width, source_height = right - left, bottom - top
    scale = min((size - padding * 2) / source_width, (size - padding * 2) / source_height)
    draw_width = max(1, round(source_width * scale))
    draw_height = max(1, round(source_height * scale))
    offset_x = (size - draw_width) // 2
    offset_y = size - padding - draw_height
    target = bytearray(size * size * 4)

    for y in range(draw_height):
        source_y = min(bottom - 1, top + int(y / scale))
        for x in range(draw_width):
            source_x = min(right - 1, left + int(x / scale))
            source_index = (source_y * width + source_x) * 4
            target_index = ((offset_y + y) * size + offset_x + x) * 4
            target[target_index : target_index + 4] = pixels[source_index : source_index + 4]

    write_rgba_png(PNG_TARGET, size, size, target)
    png_data = PNG_TARGET.read_bytes()
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(png_data), 22)
    ICO_TARGET.write_bytes(header + entry + png_data)
    print(f"Created {ICO_TARGET}")


if __name__ == "__main__":
    main()
