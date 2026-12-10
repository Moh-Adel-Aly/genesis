"""Write a small GENESIS icon (.ico, 16/32/48 px, 32-bit BMP entries) with the stdlib only.

A ring with an opening (a "G" read loosely) and a dot: one Euclidean pulse on a cycle.
    python packaging/launcher/make_icon.py OUT.ico
"""
from __future__ import annotations

import math
import struct
import sys


def pixels(n: int) -> list[tuple[int, int, int, int]]:
    out = []
    c = (n - 1) / 2
    r_out, r_in = n * 0.46, n * 0.30
    for y in range(n):
        for x in range(n):
            dx, dy = x - c, c - y
            d = math.hypot(dx, dy)
            ang = math.degrees(math.atan2(dy, dx)) % 360
            px = (0, 0, 0, 0)
            if r_in <= d <= r_out and not (330 <= ang or ang <= 20):
                px = (0xDF, 0x6F, 0x2F, 255)  # BGRA blue ring
            if d <= n * 0.12:
                px = (0x3B, 0x9A, 0xF5, 255)  # amber pulse
            if r_in * 0.65 <= d <= r_out and -1.2 <= dy <= n * 0.06 and dx >= 0 and d <= r_out:
                px = (0xDF, 0x6F, 0x2F, 255)  # G bar
            out.append(px)
    return out


def bmp_entry(n: int) -> bytes:
    hdr = struct.pack("<IiiHHIIiiII", 40, n, n * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    px = pixels(n)
    rows = [b"".join(struct.pack("4B", *px[y * n + x]) for x in range(n)) for y in range(n)]
    xor = b"".join(reversed(rows))  # bottom-up
    mask_row = ((n + 31) // 32) * 4
    and_mask = b"\x00" * mask_row * n
    return hdr + xor + and_mask


def write_ico(path: str, sizes=(16, 32, 48)) -> None:
    images = [bmp_entry(n) for n in sizes]
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    dirs = b""
    for n, img in zip(sizes, images):
        dirs += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(img), offset)
        offset += len(img)
    with open(path, "wb") as f:
        f.write(head + dirs + b"".join(images))


if __name__ == "__main__":
    write_ico(sys.argv[1])
