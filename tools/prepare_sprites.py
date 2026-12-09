"""Split and clean a generated RGBA sprite sheet without third-party packages.

The image generator returns one 4x4 sheet.  This utility removes disconnected
generation speckles, then writes one equally-sized PNG per frame for Tkinter.
"""

from __future__ import annotations

import argparse
import binascii
import struct
import zlib
from collections import deque
from pathlib import Path


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def read_rgba_png(path: Path) -> tuple[int, int, bytearray]:
    data = path.read_bytes()
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError(f"{path} is not a PNG file")

    pos, chunks = 8, []
    width = height = bit_depth = color_type = interlace = None
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        kind = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                ">IIBBBBB", payload
            )
        elif kind == b"IDAT":
            chunks.append(payload)
        elif kind == b"IEND":
            break

    if bit_depth != 8 or color_type != 6 or interlace != 0:
        raise ValueError("Expected a non-interlaced, 8-bit RGBA PNG")

    packed = zlib.decompress(b"".join(chunks))
    stride, bytes_per_pixel = width * 4, 4
    pixels = bytearray(width * height * 4)
    src = dst = 0
    previous = bytearray(stride)
    for _ in range(height):
        filter_type = packed[src]
        src += 1
        scanline = bytearray(packed[src : src + stride])
        src += stride
        for x in range(stride):
            left = scanline[x - bytes_per_pixel] if x >= bytes_per_pixel else 0
            up = previous[x]
            upper_left = previous[x - bytes_per_pixel] if x >= bytes_per_pixel else 0
            if filter_type == 1:
                scanline[x] = (scanline[x] + left) & 0xFF
            elif filter_type == 2:
                scanline[x] = (scanline[x] + up) & 0xFF
            elif filter_type == 3:
                scanline[x] = (scanline[x] + ((left + up) // 2)) & 0xFF
            elif filter_type == 4:
                scanline[x] = (scanline[x] + _paeth(left, up, upper_left)) & 0xFF
            elif filter_type != 0:
                raise ValueError(f"Unsupported PNG filter {filter_type}")
        pixels[dst : dst + stride] = scanline
        previous = scanline
        dst += stride
    return width, height, pixels


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", binascii.crc32(kind + payload) & 0xFFFFFFFF)
    )


def encode_rgba_png(width: int, height: int, pixels: bytearray | bytes) -> bytes:
    stride = width * 4
    raw = b"".join(
        b"\x00" + bytes(pixels[y * stride : (y + 1) * stride])
        for y in range(height)
    )
    return (
        PNG_SIGNATURE
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def write_rgba_png(path: Path, width: int, height: int, pixels: bytearray) -> None:
    path.write_bytes(encode_rgba_png(width, height, pixels))


def resize_rgba_bilinear(
    pixels: bytearray | bytes,
    source_width: int,
    source_height: int,
    target_width: int,
    target_height: int,
) -> bytearray:
    """Resize RGBA pixels using smooth bilinear interpolation."""
    if source_width == target_width and source_height == target_height:
        return bytearray(pixels)
    output = bytearray(target_width * target_height * 4)
    x_samples: list[tuple[int, int, int]] = []
    for x in range(target_width):
        source_x = max(0.0, (x + 0.5) * source_width / target_width - 0.5)
        x0 = min(source_width - 1, int(source_x))
        x1 = min(source_width - 1, x0 + 1)
        x_weight = min(256, max(0, round((source_x - x0) * 256)))
        x_samples.append((x0, x1, x_weight))

    for y in range(target_height):
        source_y = max(0.0, (y + 0.5) * source_height / target_height - 0.5)
        y0 = min(source_height - 1, int(source_y))
        y1 = min(source_height - 1, y0 + 1)
        y_weight = min(256, max(0, round((source_y - y0) * 256)))
        inverse_y = 256 - y_weight
        for x, (x0, x1, x_weight) in enumerate(x_samples):
            inverse_x = 256 - x_weight
            top_left = (y0 * source_width + x0) * 4
            top_right = (y0 * source_width + x1) * 4
            bottom_left = (y1 * source_width + x0) * 4
            bottom_right = (y1 * source_width + x1) * 4
            target = (y * target_width + x) * 4
            for channel in range(4):
                top = (
                    pixels[top_left + channel] * inverse_x
                    + pixels[top_right + channel] * x_weight
                )
                bottom = (
                    pixels[bottom_left + channel] * inverse_x
                    + pixels[bottom_right + channel] * x_weight
                )
                output[target + channel] = (top * inverse_y + bottom * y_weight) >> 16
    return output


def fit_rgba_to_canvas(
    pixels: bytearray | bytes,
    source_width: int,
    source_height: int,
    canvas_width: int,
    canvas_height: int,
) -> bytearray:
    """Fit an RGBA image into a transparent canvas without distorting it."""
    scale = min(canvas_width / source_width, canvas_height / source_height)
    target_width = max(1, round(source_width * scale))
    target_height = max(1, round(source_height * scale))
    resized = resize_rgba_bilinear(
        pixels, source_width, source_height, target_width, target_height
    )
    output = bytearray(canvas_width * canvas_height * 4)
    offset_x = (canvas_width - target_width) // 2
    offset_y = canvas_height - target_height
    for y in range(target_height):
        source = y * target_width * 4
        target = ((offset_y + y) * canvas_width + offset_x) * 4
        output[target : target + target_width * 4] = resized[
            source : source + target_width * 4
        ]
    return output


def extract_cell(
    pixels: bytearray,
    sheet_width: int,
    x0: int,
    y0: int,
    width: int,
    height: int,
) -> bytearray:
    cell = bytearray(width * height * 4)
    for y in range(height):
        source = ((y0 + y) * sheet_width + x0) * 4
        target = y * width * 4
        cell[target : target + width * 4] = pixels[source : source + width * 4]
    return cell


def _looks_like_generation_speckle(r: int, g: int, b: int) -> bool:
    # The realistic render occasionally contains saturated red/yellow guide
    # remnants.  These ranges are deliberately narrow so ginger fur survives.
    return (r > 190 and g < 82 and b < 72) or (r > 205 and g > 178 and b < 58)


def keep_main_subject(pixels: bytearray, width: int, height: int) -> tuple[int, int]:
    foreground = bytearray(width * height)
    for i in range(width * height):
        r, g, b, a = pixels[i * 4 : i * 4 + 4]
        if a >= 24 and not _looks_like_generation_speckle(r, g, b):
            foreground[i] = 1

    seen = bytearray(width * height)
    largest: list[int] = []
    for start in range(width * height):
        if not foreground[start] or seen[start]:
            continue
        component: list[int] = []
        queue = deque([start])
        seen[start] = 1
        while queue:
            index = queue.popleft()
            component.append(index)
            x, y = index % width, index // width
            for ny in range(max(0, y - 1), min(height, y + 2)):
                row = ny * width
                for nx in range(max(0, x - 1), min(width, x + 2)):
                    candidate = row + nx
                    if foreground[candidate] and not seen[candidate]:
                        seen[candidate] = 1
                        queue.append(candidate)
        if len(component) > len(largest):
            largest = component

    keep = bytearray(width * height)
    for index in largest:
        keep[index] = 1

    # Keep anti-aliased edge pixels immediately surrounding the main opaque
    # component, while dropping distant disconnected debris.
    expanded = keep[:]
    for _ in range(2):
        newer = expanded[:]
        for index in range(width * height):
            if expanded[index]:
                continue
            if pixels[index * 4 + 3] == 0:
                continue
            x, y = index % width, index // width
            found = False
            for ny in range(max(0, y - 1), min(height, y + 2)):
                for nx in range(max(0, x - 1), min(width, x + 2)):
                    if expanded[ny * width + nx]:
                        found = True
                        break
                if found:
                    break
            if found:
                newer[index] = 1
        expanded = newer

    removed = 0
    for index in range(width * height):
        if not expanded[index]:
            if pixels[index * 4 + 3]:
                removed += 1
            pixels[index * 4 : index * 4 + 4] = b"\x00\x00\x00\x00"
    return len(largest), removed


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--columns", type=int, default=4)
    parser.add_argument("--rows", type=int, default=4)
    parser.add_argument("--fit-width", type=int)
    parser.add_argument("--fit-height", type=int)
    parser.add_argument("--start-index", type=int, default=0)
    args = parser.parse_args()

    width, height, pixels = read_rgba_png(args.source)
    args.destination.mkdir(parents=True, exist_ok=True)
    print(f"Source: {width}x{height} RGBA")
    for row in range(args.rows):
        y0, y1 = round(row * height / args.rows), round((row + 1) * height / args.rows)
        for column in range(args.columns):
            x0 = round(column * width / args.columns)
            x1 = round((column + 1) * width / args.columns)
            frame = extract_cell(pixels, width, x0, y0, x1 - x0, y1 - y0)
            kept, removed = keep_main_subject(frame, x1 - x0, y1 - y0)
            frame_width, frame_height = x1 - x0, y1 - y0
            if args.fit_width and args.fit_height:
                frame = fit_rgba_to_canvas(
                    frame,
                    frame_width,
                    frame_height,
                    args.fit_width,
                    args.fit_height,
                )
                frame_width, frame_height = args.fit_width, args.fit_height
            index = args.start_index + row * args.columns + column
            target = args.destination / f"frame_{index:02d}.png"
            write_rgba_png(target, frame_width, frame_height, frame)
            print(f"  {target.name}: subject={kept:,} removed={removed:,}")


if __name__ == "__main__":
    main()
