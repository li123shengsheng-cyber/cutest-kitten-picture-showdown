#!/usr/bin/env python3
"""Cutest Kitten Picture Showdown — make.fun entry.

Draws one cute kitten picture and writes it to /output/entry.png
(1024x1024 PNG, well under the 1 MiB gate).

The picture is drawn entirely in code: pure Python standard library, no
Pillow, no image files. A tiny scanline rasterizer (circles, ellipses,
polygons, thick lines) renders the scene at 2x supersampling into a
bytearray framebuffer, which is then box-downsampled to 1024x1024 and
encoded as PNG by hand (zlib + struct + binascii, filter 0 scanlines).

Scene (original composition): a cream kitten with soft grey patches sits in
a woven basket on a sunny windowsill at golden hour, both paws resting on
the rim, gazing up at a yellow butterfly, a potted plant and a small stack
of books beside it, sunbeams and dust motes in warm light.

Deterministic: a fixed seed drives the fur speckles and dust motes, and
every shape is drawn from constants, so repeated runs — including with
PYTHONHASHSEED=0 under `python3 -P -s` — produce byte-identical PNGs.

Usage: python3 main.py [output-path]  (default /output/entry.png)
"""

import binascii
import math
import os
import random
import struct
import sys
import zlib

# ---------------------------------------------------------------- canvas
W = 1024          # output size
SS = 2            # supersampling factor
SW = W * SS       # framebuffer size (2048)
buf = bytearray(SW * SW * 3)


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _row_fill(sy, sx0, sx1, rgb):
    """Fill framebuffer row sy, columns [sx0, sx1), with an RGB colour."""
    if sy < 0 or sy >= SW:
        return
    sx0 = _clamp(sx0, 0, SW)
    sx1 = _clamp(sx1, 0, SW)
    if sx1 <= sx0:
        return
    base = (sy * SW + sx0) * 3
    buf[base:(sy * SW + sx1) * 3] = rgb * (sx1 - sx0)


def _ellipse_span(cx, cy, rx, ry, y):
    """Half-open x-span of an ellipse at row y (all in framebuffer px)."""
    dy = y - cy
    if abs(dy) >= ry:
        return None
    t = 1.0 - (dy * dy) / float(ry * ry)
    hw = rx * math.sqrt(t) if t > 0 else 0.0
    return (int(math.floor(cx - hw)), int(math.ceil(cx + hw)))


def ellipse(cx, cy, rx, ry, color, clip=None):
    """Filled ellipse. Coords in 1024 space; clip is an optional
    (ccx, ccy, crx, cry) ellipse in the same space to intersect with."""
    rgb = bytes(color)
    cx, cy, rx, ry = cx * SS, cy * SS, rx * SS, ry * SS
    if clip is not None:
        ccx, ccy, crx, cry = (clip[0] * SS, clip[1] * SS,
                              clip[2] * SS, clip[3] * SS)
    else:
        ccx = ccy = crx = cry = None
    y0 = max(0, int(math.floor(cy - ry)))
    y1 = min(SW, int(math.ceil(cy + ry)) + 1)
    for y in range(y0, y1):
        span = _ellipse_span(cx, cy, rx, ry, y)
        if span is None:
            continue
        x0, x1 = span
        if clip is not None:
            cspan = _ellipse_span(ccx, ccy, crx, cry, y)
            if cspan is None:
                continue
            x0 = max(x0, cspan[0])
            x1 = min(x1, cspan[1])
        _row_fill(y, x0, x1, rgb)


def circle(cx, cy, r, color, clip=None):
    ellipse(cx, cy, r, r, color, clip)


def rect(x0, y0, x1, y1, color):
    """Filled axis-aligned rectangle, 1024-space coords."""
    rgb = bytes(color)
    for y in range(max(0, int(y0 * SS)), min(SW, int(math.ceil(y1 * SS)))):
        _row_fill(y, int(x0 * SS), int(math.ceil(x1 * SS)), rgb)


def poly(points, color):
    """Filled polygon (even-odd scanline fill), 1024-space coords."""
    rgb = bytes(color)
    pts = [(x * SS, y * SS) for x, y in points]
    ys = [p[1] for p in pts]
    y0 = max(0, int(math.floor(min(ys))))
    y1 = min(SW, int(math.ceil(max(ys))) + 1)
    n = len(pts)
    for y in range(y0, y1):
        yc = y + 0.5
        xs = []
        for i in range(n):
            x0, y0p = pts[i]
            x1, y1p = pts[(i + 1) % n]
            if (y0p <= yc < y1p) or (y1p <= yc < y0p):
                t = (yc - y0p) / (y1p - y0p)
                xs.append(x0 + t * (x1 - x0))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            _row_fill(y, int(math.floor(xs[i])), int(math.ceil(xs[i + 1])), rgb)


def ellipse_poly(cx, cy, rx, ry, angle_deg, n=28):
    """Points of a rotated ellipse (for wings / leaves)."""
    a = math.radians(angle_deg)
    ca, sa = math.cos(a), math.sin(a)
    pts = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        x = rx * math.cos(t)
        y = ry * math.sin(t)
        pts.append((cx + x * ca - y * sa, cy + x * sa + y * ca))
    return pts


def line(x0, y0, x1, y1, width, color):
    """Thick line with round caps, by stamping circles along it."""
    dx, dy = x1 - x0, y1 - y0
    dist = math.hypot(dx, dy)
    steps = max(1, int(dist / (width * 0.4)) + 1)
    r = width / 2.0
    for i in range(steps + 1):
        t = i / steps
        circle(x0 + dx * t, y0 + dy * t, r, color)


def lerp(c0, c1, t):
    return tuple(int(round(c0[i] + (c1[i] - c0[i]) * t)) for i in range(3))


# ---------------------------------------------------------------- palette
SKY_TOP = (255, 211, 155)
SKY_BOT = (255, 243, 220)
SUN_CORE = (255, 249, 214)
CLOUD = (255, 251, 244)
BEAM = (255, 234, 186)
FRAME = (250, 240, 224)
FRAME_SH = (226, 206, 184)
WALL = (244, 224, 200)
SILL = (198, 142, 86)
SILL_DK = (168, 112, 62)
SILL_LT = (224, 174, 114)
BASKET = (198, 148, 88)
BASKET_DK = (168, 118, 64)
BASKET_LT = (224, 180, 118)
BASKET_IN = (122, 84, 48)
POT = (198, 104, 70)
POT_DK = (170, 84, 56)
LEAF = (96, 150, 86)
LEAF_LT = (122, 174, 102)
LEAF_DK = (76, 128, 72)
CREAM = (255, 247, 235)
CREAM_SH = (240, 228, 210)
GREY = (176, 178, 186)
GREY_DK = (150, 152, 162)
PINK_IN = (244, 178, 178)
NOSE = (235, 130, 140)
BLUSH = (250, 185, 180)
EYE_DK = (58, 38, 28)
IRIS = (150, 96, 44)
PUPIL = (24, 16, 12)
HIGHLIGHT = (255, 255, 255)
WHISKER = (160, 140, 125)
MOUTH = (150, 100, 95)
BFLY = (255, 205, 66)
BFLY_LT = (255, 228, 140)
BFLY_EDGE = (238, 158, 58)
BOOK_BLUE = (140, 165, 190)
BOOK_RED = (205, 120, 110)
BOOK_PAGES = (250, 242, 226)

HEAD = (512, 475, 150, 132)   # kitten head ellipse (cx, cy, rx, ry)
BODY = (512, 640, 150, 120)   # kitten body ellipse


def sky():
    for sy in range(SW):
        t = sy / float(SW)
        _row_fill(sy, 0, SW, bytes(lerp(SKY_TOP, SKY_BOT, t)))


def sun_and_clouds():
    # Sun glow: many concentric circles in tiny colour steps, so the glow
    # fades smoothly into the sky instead of banding.
    cx, cy = 830, 150
    steps = 30
    for i in range(steps + 1):
        t = i / steps
        r = 340 - (340 - 60) * t
        circle(cx, cy, r, lerp(SKY_TOP, SUN_CORE, t))
    # Soft clouds, two clusters.
    for (cx, cy, rx, ry) in [(180, 170, 90, 26), (252, 152, 104, 32),
                             (326, 176, 82, 24), (120, 92, 70, 20),
                             (185, 82, 78, 22)]:
        ellipse(cx, cy, rx, ry, CLOUD)


def sunbeams():
    poly([(700, 0), (1024, 0), (1024, 170), (770, 60)], BEAM)
    poly([(860, 0), (1024, 0), (1024, 85), (905, 28)], BEAM)


def window_frame():
    rect(0, 0, W, 36, FRAME)
    rect(0, 0, 36, W, FRAME)
    rect(W - 36, 0, W, W, FRAME)
    rect(0, 36, 36, 800, FRAME_SH)
    rect(W - 36, 36, W, 800, FRAME_SH)
    rect(36, 36, W - 36, 44, FRAME_SH)


def sill_and_wall():
    rect(0, 852, W, W, WALL)
    # soft shadow under the basket, on the sill
    ellipse(512, 846, 235, 16, (178, 128, 78))
    ellipse(172, 820, 72, 10, (178, 128, 78))
    rect(0, 800, W, 852, SILL)
    rect(0, 800, W, 807, SILL_LT)
    rect(0, 846, W, 852, SILL_DK)


def books():
    rect(825, 772, 950, 800, BOOK_BLUE)
    rect(825, 772, 950, 779, BOOK_PAGES)
    rect(835, 748, 940, 772, BOOK_RED)
    rect(835, 748, 940, 754, BOOK_PAGES)
    rect(940, 748, 950, 800, (120, 140, 165))


def plant():
    # leaves: rotated ellipses fanning out of the pot
    for (cx, cy, rx, ry, ang, col) in [
            (150, 690, 26, 62, -38, LEAF), (172, 672, 26, 70, -10, LEAF_LT),
            (196, 690, 26, 62, 18, LEAF), (132, 712, 22, 48, -58, LEAF_DK),
            (214, 712, 22, 48, 52, LEAF_LT), (172, 700, 20, 52, 0, LEAF)]:
        poly(ellipse_poly(cx, cy, rx, ry, ang), col)
    # pot
    poly([(130, 745), (216, 745), (206, 815), (140, 815)], POT)
    rect(122, 734, 224, 750, POT_DK)
    rect(130, 745, 216, 752, (214, 122, 88))


def basket():
    # body: trapezoid, wider at the top
    poly([(308, 650), (716, 650), (690, 830), (334, 830)], BASKET)
    # weave: horizontal bands, alternating tones, clipped to the trapezoid
    for i, y0 in enumerate(range(656, 824, 26)):
        y1 = y0 + 13
        # trapezoid edges: x goes 308->334 (left) and 716->690 (right)
        def xl(y):
            return 308 + (334 - 308) * (y - 650) / 180.0
        def xr(y):
            return 716 - (716 - 690) * (y - 650) / 180.0
        col = BASKET_LT if i % 2 == 0 else BASKET_DK
        poly([(xl(y0), y0), (xr(y0), y0), (xr(y1), y1), (xl(y1), y1)], col)
        # vertical weave ticks, staggered per band
        step = 34
        off = (step // 2) if i % 2 else 0
        x = xl(y0) + 14 + off
        while x < xr(y0) - 14:
            poly([(x, y0 + 2), (x + 7, y0 + 2), (x + 7, y1 - 2),
                  (x, y1 - 2)], BASKET_DK if i % 2 == 0 else BASKET_LT)
            x += step
    # rim: outer ellipse, then the dark opening
    ellipse(512, 650, 206, 34, BASKET_LT)
    ellipse(512, 650, 186, 26, BASKET_IN)
    ellipse(512, 652, 186, 22, (146, 106, 62))


def kitten_body():
    ellipse(*BODY, CREAM)
    # grey patch on the right shoulder
    ellipse(600, 580, 55, 45, GREY, clip=BODY)
    ellipse(612, 596, 30, 22, GREY_DK, clip=BODY)


def kitten_head():
    # ears first so the head covers their bases
    poly([(398, 392), (428, 298), (492, 386)], CREAM)
    poly([(626, 392), (596, 298), (532, 386)], CREAM)
    poly([(418, 372), (436, 322), (470, 372)], PINK_IN)
    poly([(606, 372), (588, 322), (554, 372)], PINK_IN)
    ellipse(512, 475, 150, 132, CREAM)
    # grey patch over the left ear and side of the head, clipped to the head
    ellipse(430, 380, 72, 86, GREY, clip=HEAD)
    # small grey cheek patch on the right, clipped to the head
    ellipse(622, 560, 56, 44, GREY, clip=HEAD)
    # forehead tuft
    poly([(496, 352), (512, 322), (528, 352)], CREAM_SH)
    poly([(500, 352), (512, 334), (524, 352)], CREAM)

    # eyes: dark outline, amber iris, pupil, two highlights
    for ecx in (452, 572):
        ellipse(ecx, 478, 37, 42, EYE_DK)
        ellipse(ecx, 478, 30, 36, IRIS)
        ellipse(ecx, 480, 15, 19, PUPIL)
        circle(ecx - 10, 466, 9, HIGHLIGHT)
        circle(ecx + 9, 490, 4, HIGHLIGHT)
        # eyelashes fanning from the top outer corner
        ox = -1 if ecx < 512 else 1
        for (dx, dy) in [(18, -22), (26, -14), (30, -4)]:
            line(ecx + ox * 14, 452, ecx + ox * (14 + dx), 452 + dy, 3, EYE_DK)
    # nose + mouth
    poly([(500, 536), (524, 536), (512, 552)], NOSE)
    for pts in [[(512, 552), (502, 566), (490, 568)],
                [(512, 552), (522, 566), (534, 568)]]:
        for i in range(len(pts) - 1):
            line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], 3, MOUTH)
    # blush
    ellipse(400, 540, 26, 15, BLUSH)
    ellipse(624, 540, 26, 15, BLUSH)
    # whiskers
    for (x0, y0, x1, y1) in [(412, 528, 330, 506), (412, 544, 328, 546),
                             (412, 560, 336, 582)]:
        line(x0, y0, x1, y1, 3, WHISKER)
        line(W - x0, y0, W - x1, y1, 3, WHISKER)


def kitten_paws():
    # both paws resting on the rim
    for pcx in (438, 586):
        ellipse(pcx, 654, 44, 28, CREAM)


def butterfly():
    cx, cy = 735, 385
    # wings: orange edge, yellow fill, tilted
    for (dx, ang) in [(-16, -32), (16, 32)]:
        poly(ellipse_poly(cx + dx, cy - 6, 26, 34, ang), BFLY_EDGE)
        poly(ellipse_poly(cx + dx, cy - 6, 20, 27, ang), BFLY)
        poly(ellipse_poly(cx + dx, cy - 6, 11, 15, ang), BFLY_LT)
    # lower wings
    for (dx, ang) in [(-12, -155), (12, 155)]:
        poly(ellipse_poly(cx + dx, cy + 14, 15, 20, ang), BFLY_EDGE)
        poly(ellipse_poly(cx + dx, cy + 14, 11, 15, ang), BFLY_LT)
    # body + antennae
    ellipse(cx, cy, 6, 17, (90, 70, 50))
    line(cx - 2, cy - 14, cx - 10, cy - 30, 2, (90, 70, 50))
    line(cx + 2, cy - 14, cx + 10, cy - 30, 2, (90, 70, 50))


def fur_and_motes():
    rng = random.Random(20261202)
    # soft fur speckles inside the head and body — sparse and low contrast
    for _ in range(260):
        ang = rng.uniform(0, 2 * math.pi)
        rr = math.sqrt(rng.random())
        x = HEAD[0] + math.cos(ang) * rr * HEAD[2]
        y = HEAD[1] + math.sin(ang) * rr * HEAD[3]
        if rng.random() < 0.5:
            circle(x, y, rng.uniform(1.5, 2.5), (243, 233, 218))
    for _ in range(120):
        ang = rng.uniform(0, 2 * math.pi)
        rr = math.sqrt(rng.random())
        x = BODY[0] + math.cos(ang) * rr * BODY[2]
        y = BODY[1] + math.sin(ang) * rr * BODY[3]
        if y < 640:  # only the part showing above the basket rim
            circle(x, y, rng.uniform(1.5, 3.5), CREAM_SH)
    # dust motes drifting in the sunbeams
    for _ in range(26):
        x = rng.uniform(700, 1020)
        y = rng.uniform(20, 420)
        circle(x, y, rng.uniform(1.5, 3.0), (255, 248, 224))


def draw_scene():
    sky()
    sun_and_clouds()
    sunbeams()
    window_frame()
    sill_and_wall()
    books()
    plant()
    kitten_body()
    basket()
    kitten_head()
    kitten_paws()
    butterfly()
    fur_and_motes()


# ---------------------------------------------------------------- PNG out
def downsample():
    """Box-average the 2x framebuffer down to 1024x1024 RGB bytes."""
    out = bytearray(W * W * 3)
    for oy in range(W):
        r0 = (oy * SS) * SW * 3
        r1 = r0 + SW * 3
        o = oy * W * 3
        for ox in range(W):
            i0 = r0 + ox * SS * 3
            i1 = i0 + 3
            j0 = r1 + ox * SS * 3
            j1 = j0 + 3
            for c in range(3):
                out[o + ox * 3 + c] = (
                    buf[i0 + c] + buf[i1 + c] + buf[j0 + c] + buf[j1 + c]
                ) // 4
    return bytes(out)


def _chunk(tag, data):
    return (struct.pack(">I", len(data)) + tag + data +
            struct.pack(">I", binascii.crc32(tag + data) & 0xFFFFFFFF))


def encode_png(rgb):
    ihdr = struct.pack(">IIBBBBB", W, W, 8, 2, 0, 0, 0)
    raw = bytearray()
    stride = W * 3
    for y in range(W):
        raw.append(0)  # filter: None
        raw += rgb[y * stride:(y + 1) * stride]
    png = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) +
           _chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + _chunk(b"IEND", b""))
    return png


def main(argv) -> int:
    out_path = argv[1] if len(argv) > 1 else "/output/entry.png"
    draw_scene()
    png = encode_png(downsample())
    parent = os.path.dirname(out_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_path, "wb") as fh:
        fh.write(png)
    if len(png) > 1048576:
        raise ValueError(f"entry.png is {len(png)} bytes, over the 1 MiB gate")
    print(f"Wrote {out_path}: {W}x{W} PNG, {len(png)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
