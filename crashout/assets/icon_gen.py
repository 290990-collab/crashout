"""CRASHOUT icon: an angry bearded strongman's face (cap, frowning brows, gritted teeth, bushy jagged beard) as arcade
pixel art. Built from simple shapes on the left half of a 64-unit canvas and mirrored, with automatic black outline,
creases between parts, shading from above and a purple drop shadow (the same purple as the title's 3D shadow).
Pure Python, no Pillow.  Usage: python icon_gen.py preview.png [out.ico]"""
import struct
import sys
import zlib

PAL = {
    'K': (22, 12, 30), 'S': (244, 178, 126), 's': (204, 124, 82), 'h': (255, 226, 190), 'n': (226, 120, 96),
    'B': (54, 30, 20), 'b': (98, 60, 38), 'C': (44, 40, 110), 'c': (100, 96, 206), 'W': (255, 246, 230),
    'w': (200, 190, 200), 'Y': (255, 214, 40), 'D': (91, 42, 134),
}
SHADE = {'S': ('h', 's'), 'B': ('B', 'B'), 'C': ('c', 'C')}  # colour -> (lit from above, in shadow)


def ellipse(cx, cy, rx, ry):
    return lambda x, y: ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1


def tri(t):
    """Triangle wave 0..1, period 1: the beard's spikes."""
    return abs((t % 1) * 2 - 1)


def beard(x, y):
    if y < 33:
        return False
    rx = 21 - 2.6 * tri(y / 4.2)            # spiky sides
    ry = 18 - 3.2 * tri((x - 32) / 4.6)     # spiky bottom
    return ((x - 32) / rx) ** 2 + ((y - 41) / ry) ** 2 <= 1


# (group, colour, shape) back to front; x = 32 is the centre line
PARTS = [
    ("ear", 'S', ellipse(16.5, 31, 4, 5)),
    ("head", 'S', ellipse(32, 30, 14.5, 14.5)),
    ("beard", 'B', beard),
    ("cap", 'C', lambda x, y: ellipse(32, 19, 17.5, 11.5)(x, y) and y < 20),
]
LAST = {g: i for i, (g, *_) in enumerate(PARTS)}
# 16 px is drawn by hand (left half, mirrored): the shapes lose the face at that size.
HALF16 = ["........", "....KKKK", "..KKCCCC", ".KCCcccY", ".KCCCCCC", "KKKKKKKK", ".KhKKhhh", "KSSSKKSS",
          "KSSWKKSn", "KBBSSSnn", "KBBBBBBB", "KBBKKKKK", "KBBKWWKW", ".KBKKKKK", ".KBBBBBB", "..KBKBKB"]


def drop_shadow(img, o=1):
    n = len(img)
    for y in range(n - 1, o - 1, -1):
        for x in range(n - 1, o - 1, -1):
            if img[y][x] is None and img[y - o][x - o] not in (None, 'D'):
                img[y][x] = 'D'
    return img


def build16():
    return drop_shadow([[None if c == "." else c for c in r + r[::-1]] for r in HALF16])



def build(n):
    k = 64 / n
    half = (n + 1) // 2

    def hit(x, y):
        h = None
        for gi, (_, _, f) in enumerate(PARTS):
            if f((x + 0.5) * k, (y + 0.5) * k):
                h = gi
        return h

    part = [[hit(x, y) for x in range(half)] for y in range(n)]

    def grp(x, y):
        if not (0 <= x < n and 0 <= y < n):
            return None
        gi = part[y][x if x < half else n - 1 - x]
        return PARTS[gi][0] if gi is not None else None

    o = max(1, round(n / 32))
    img = [[None] * half for _ in range(n)]
    for y in range(n):
        for x in range(half):
            gi = part[y][x]
            if gi is None:
                continue
            g, c, _ = PARTS[gi]
            nb = [grp(x + dx, y + dy) for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
            if None in nb or any(m not in (None, g) and LAST[g] > LAST[m] for m in nb):
                img[y][x] = 'K'
            elif grp(x, y - 2 * o) != g:
                img[y][x] = SHADE[c][0]
            elif grp(x, y + 2 * o) != g:
                img[y][x] = SHADE[c][1]
            else:
                img[y][x] = c
    if n >= 32:
        details(img, n, k)
    return drop_shadow([row + row[:n - half][::-1] for row in img], o)


def details(img, n, k):
    """Cap, face, moustache and teeth, in 64-unit coordinates on the left half."""
    half = len(img[0])

    def fill(f, c, only=None):
        for y in range(n):
            for x in range(half):
                if f((x + 0.5) * k, (y + 0.5) * k) and img[y][x] is not None and (only is None or img[y][x] in only):
                    img[y][x] = c

    fill(lambda x, y: 18 <= y < 21.5 and x >= 15.5, 'K')                          # brim
    fill(lambda x, y: ellipse(32, 19, 13, 6.5)(x, y) and not ellipse(32, 19.5, 11, 5)(x, y) and y < 17, 'c')
    fill(lambda x, y: ellipse(32, 12.5, 2.6, 2.4)(x, y), 'Y')                     # badge
    # angry brows: thick, high at the outer end, sloping down to the nose
    fill(lambda x, y: 0 <= (y - (23.5 + (x - 20) * 0.38)) < 2.8 and 19 <= x <= 31, 'K')
    fill(ellipse(20.5, 23.5, 1.8, 1.8), 'K')
    fill(ellipse(26, 29.3, 3.2, 1.8), 'W')                                        # squinting eye
    fill(ellipse(27.8, 29.5, 1.3, 1.5), 'K')                                      # pupil, looking in
    fill(ellipse(32, 33, 3.6, 3.2), 'n')                                          # round nose
    fill(ellipse(31.2, 32, 1.4, 1.0), 'h')
    # moustache: thick curl from under the nose out to the cheek
    fill(lambda x, y: ellipse(26, 37, 7, 2.6)(x, y) or ellipse(19.5, 35, 2.4, 2.4)(x, y), 'B')
    fill(ellipse(26, 36.4, 5, 1.0), 'b')
    # gritted teeth: outlined block, wide middle tooth, one gap a side, a bite line
    fill(lambda x, y: 39.5 <= y < 49.5 and x >= 21, 'K')
    fill(lambda x, y: 41 <= y < 48 and x >= 22.5, 'W')
    fill(lambda x, y: 41 <= y < 48 and 26 <= x < 27.5, 'K')
    fill(lambda x, y: 44 <= y < 45.2 and x >= 22.5, 'K')
    fill(lambda x, y: 46.5 <= y < 48 and x >= 22.5, 'w')                          # lower teeth in shade
    for x0, y0 in ((15, 41), (18, 48), (24, 53), (14, 36)):                     # beard strands
        fill(lambda x, y, x0=x0, y0=y0: 0 <= y - y0 - (x - x0) * 0.8 < 1.1 and x0 <= x < x0 + 3, 'b', 'B')


def png(img, scale=1):
    n = len(img) * scale
    raw = bytearray()
    for y in range(n):
        raw += b"\0"
        for x in range(n):
            c = img[y // scale][x // scale]
            raw += bytes(PAL[c]) + b"\xff" if c else b"\0\0\0\0"
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def ico(path):
    big = build(64)
    imgs = [(256, png(big, 4)), (128, png(big, 2)), (64, png(big)), (48, png(build(48))), (32, png(build(32))),
            (16, png(build16()))]
    head = struct.pack("<HHH", 0, 1, len(imgs))
    off, dirs, data = 6 + 16 * len(imgs), b"", b""
    for n, d in imgs:
        dirs += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(d), off + len(data))
        data += d
    with open(path, "wb") as f:
        f.write(head + dirs + data)


if __name__ == "__main__":
    with open(sys.argv[1], "wb") as f:
        f.write(png(build(64), 6))
    if len(sys.argv) > 2:
        ico(sys.argv[2])
    if len(sys.argv) > 3:
        with open(sys.argv[3], "w", encoding="utf-8") as f:
            f.write("\n".join("".join(c or "." for c in row) for row in build16()) + "\n")
