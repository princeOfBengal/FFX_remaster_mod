#!/usr/bin/env python3
"""PhyreEngine textures (.dds.phyre) of the FFX HD Remaster: read, decode to PNG, and write with a new image (plan
milestone C3, docs/maps.md "Textures of its own").

    texture.py info   <file.dds.phyre>
    texture.py png    <file.dds.phyre> <out.png> [--level N]
    texture.py make   <file.dds.phyre> <in.png> <out.dds.phyre>      the texture with a new image (same format)
    texture.py check  <file.dds.phyre> ...                            rewrite with the same data: same bytes?

A texture file is a small cluster (tools/phyre/phyre.py): a PAssetReference naming it and one PTexture2D whose format is
a user-fixup string ("DXT1", "DXT3", "DXT5", "ARGB8"), with m_width at +0x1C, m_height at +0x20, m_mipmapCount at +0x0C
and m_maxMipLevel at +0x10 (both the number of levels below the largest). The header's max_texture_buffer_size is the
largest level's size. After the cluster's fixup streams come the levels, largest first, back to back, nothing else
(checked on every map texture: the data is exactly mipmapCount + 1 levels).

Block formats (DirectX BC1-3): DXT1 = BC1 (8 bytes per 4x4 block, 1-bit alpha when colour 0 <= colour 1), DXT3 = BC2
(explicit 4-bit alpha + BC1 colour), DXT5 = BC3 (interpolated alpha + BC1 colour). ARGB8 is 4 bytes per pixel, B G R A.

The encoder is simple (endpoints from each block's colour range, inset; nearest palette entry), good enough for
textures the game shows at a distance; the mip levels are made by averaging 2x2 pixels. Only the standard library is
used, so it runs in Blender's Python too.
"""
from __future__ import annotations

import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from phyre import HEADER_FIELDS, Cluster  # noqa: E402
from model import Graph  # noqa: E402

BLOCK_BYTES = {"DXT1": 8, "DXT3": 16, "DXT5": 16}


def level_size(fmt: str, w: int, h: int) -> int:
    if fmt in BLOCK_BYTES:
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * BLOCK_BYTES[fmt]
    if fmt == "ARGB8":
        return w * h * 4
    raise ValueError(f"texture format {fmt} not handled")


def level_dims(w: int, h: int, n: int) -> list[tuple[int, int]]:
    out = []
    for _ in range(n):
        out.append((w, h))
        w, h = max(1, w // 2), max(1, h // 2)
    return out


@dataclass
class Texture:
    data: bytes          # the whole file
    fmt: str
    width: int
    height: int
    levels: int          # mipmapCount + 1
    obj: int             # file offset of the PTexture2D
    start: int           # file offset of the image data

    def level(self, i: int) -> tuple[int, int, bytes]:
        off = self.start
        for k, (w, h) in enumerate(level_dims(self.width, self.height, self.levels)):
            n = level_size(self.fmt, w, h)
            if k == i:
                return w, h, self.data[off: off + n]
            off += n
        raise IndexError(i)


def read(data: bytes, name: str = "<texture>") -> Texture:
    c = Cluster(name, data)
    g = Graph(c)
    lists = g.lists_by_class.get("PTexture2D")
    if not lists:
        raise ValueError(f"{name}: no PTexture2D ({', '.join(g.lists_by_class)})")
    tl = lists[0]
    fmt = g.user_value(g.pointer(tl, 0, 0))
    w, h, mips = g.u32(tl, 0, 0x1C), g.u32(tl, 0, 0x20), g.u32(tl, 0, 0x0C)
    t = Texture(data, fmt, w, h, mips + 1, g.obj_addr(tl, 0), c.buffers_start)
    want = sum(level_size(fmt, *d) for d in level_dims(w, h, t.levels))
    if len(data) - t.start != want:
        raise ValueError(f"{name}: {len(data) - t.start} bytes of image data, expected {want}")
    return t


def write(t: Texture, levels: list[bytes], width: int, height: int) -> bytes:
    """The file with new image levels (same format; the size may change)."""
    head = bytearray(t.data[:t.start])
    struct.pack_into("<I", head, t.obj + 0x1C, width)
    struct.pack_into("<I", head, t.obj + 0x20, height)
    struct.pack_into("<I", head, t.obj + 0x0C, len(levels) - 1)
    if struct.unpack_from("<I", head, t.obj + 0x10)[0] == t.levels - 1:   # (the colour-correction tables: 8 and 0)
        struct.pack_into("<I", head, t.obj + 0x10, len(levels) - 1)
    struct.pack_into("<I", head, 4 * HEADER_FIELDS.index("max_texture_buffer_size"), len(levels[0]))
    return bytes(head) + b"".join(levels)


# ================================================================ decoding
def _565(c: int) -> tuple[int, int, int]:
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _colour_palette(c0: int, c1: int, four: bool) -> list[tuple[int, int, int, int]]:
    a, b = _565(c0), _565(c1)
    if four or c0 > c1:
        return [a + (255,), b + (255,), tuple((2 * x + y) // 3 for x, y in zip(a, b)) + (255,),
                tuple((x + 2 * y) // 3 for x, y in zip(a, b)) + (255,)]
    return [a + (255,), b + (255,), tuple((x + y) // 2 for x, y in zip(a, b)) + (255,), (0, 0, 0, 0)]


def decode(fmt: str, w: int, h: int, data: bytes) -> bytearray:
    """RGBA, 4 bytes per pixel, rows top to bottom."""
    out = bytearray(w * h * 4)
    if fmt == "ARGB8":
        for i in range(w * h):
            b, g, r, a = data[4 * i: 4 * i + 4]
            out[4 * i: 4 * i + 4] = bytes((r, g, b, a))
        return out
    bb = BLOCK_BYTES[fmt]
    bw, bh = max(1, (w + 3) // 4), max(1, (h + 3) // 4)
    for by in range(bh):
        for bx in range(bw):
            p = (by * bw + bx) * bb
            alphas = None
            if fmt == "DXT3":
                bits = int.from_bytes(data[p:p + 8], "little")
                alphas = [((bits >> (4 * i)) & 15) * 17 for i in range(16)]
                p += 8
            elif fmt == "DXT5":
                a0, a1 = data[p], data[p + 1]
                bits = int.from_bytes(data[p + 2:p + 8], "little")
                pal = _alpha_palette(a0, a1)
                alphas = [pal[(bits >> (3 * i)) & 7] for i in range(16)]
                p += 8
            c0, c1, idx = struct.unpack_from("<HHI", data, p)
            pal = _colour_palette(c0, c1, fmt != "DXT1")
            for i in range(16):
                x, y = bx * 4 + (i & 3), by * 4 + (i >> 2)
                if x >= w or y >= h:
                    continue
                r, g, b, a = pal[(idx >> (2 * i)) & 3]
                if alphas is not None:
                    a = alphas[i]
                o = 4 * (y * w + x)
                out[o] = r
                out[o + 1] = g
                out[o + 2] = b
                out[o + 3] = a
    return out


def _alpha_palette(a0: int, a1: int) -> list[int]:
    if a0 > a1:
        return [a0, a1] + [((7 - k) * a0 + k * a1) // 7 for k in range(1, 7)]
    return [a0, a1] + [((5 - k) * a0 + k * a1) // 5 for k in range(1, 5)] + [0, 255]


# ================================================================ encoding
def _to565(r: int, g: int, b: int) -> int:
    return ((r * 31 + 127) // 255 << 11) | ((g * 63 + 127) // 255 << 5) | ((b * 31 + 127) // 255)


def _encode_colour(px: list[tuple], dxt1: bool) -> bytes:
    """px: 16 (r, g, b, a). A BC1 colour block (4-colour mode, or 3 colours + transparent for DXT1 with alpha)."""
    clear = dxt1 and any(p[3] < 128 for p in px)
    solid = [p for p in px if not clear or p[3] >= 128] or px
    lo = [min(p[k] for p in solid) for k in range(3)]
    hi = [max(p[k] for p in solid) for k in range(3)]
    inset = [(h - l) // 16 for h, l in zip(hi, lo)]
    lo = [min(255, l + i) for l, i in zip(lo, inset)]
    hi = [max(0, h - i) for h, i in zip(hi, inset)]
    c0, c1 = _to565(*hi), _to565(*lo)
    if clear:
        if c0 > c1:
            c0, c1 = c1, c0
    else:
        if c0 < c1:
            c0, c1 = c1, c0
        if c0 == c1:
            if c1 > 0:
                c1 -= 1
            else:
                c0 += 1
    pal = _colour_palette(c0, c1, False)
    n = 3 if clear else 4
    idx = 0
    for i, p in enumerate(px):
        if clear and p[3] < 128:
            k = 3
        else:
            k = min(range(n), key=lambda j: (pal[j][0] - p[0]) ** 2 + (pal[j][1] - p[1]) ** 2 + (pal[j][2] - p[2]) ** 2)
        idx |= k << (2 * i)
    return struct.pack("<HHI", c0, c1, idx)


def _encode_alpha5(px: list[tuple]) -> bytes:
    al = [p[3] for p in px]
    a0, a1 = max(al), min(al)
    if a0 == a1:
        return bytes((a0, a1)) + b"\0" * 6
    pal = _alpha_palette(a0, a1)
    bits = 0
    for i, a in enumerate(al):
        bits |= min(range(8), key=lambda j: abs(pal[j] - a)) << (3 * i)
    return bytes((a0, a1)) + bits.to_bytes(6, "little")


def _encode_alpha3(px: list[tuple]) -> bytes:
    bits = 0
    for i, p in enumerate(px):
        bits |= ((p[3] * 15 + 127) // 255) << (4 * i)
    return bits.to_bytes(8, "little")


def encode(fmt: str, w: int, h: int, rgba: bytes) -> bytes:
    if fmt == "ARGB8":
        out = bytearray(w * h * 4)
        for i in range(w * h):
            r, g, b, a = rgba[4 * i: 4 * i + 4]
            out[4 * i: 4 * i + 4] = bytes((b, g, r, a))
        return bytes(out)
    out = bytearray()
    for by in range(max(1, (h + 3) // 4)):
        for bx in range(max(1, (w + 3) // 4)):
            px = []
            for i in range(16):
                x, y = min(w - 1, bx * 4 + (i & 3)), min(h - 1, by * 4 + (i >> 2))
                o = 4 * (y * w + x)
                px.append(tuple(rgba[o: o + 4]))
            if fmt == "DXT3":
                out += _encode_alpha3(px)
            elif fmt == "DXT5":
                out += _encode_alpha5(px)
            out += _encode_colour(px, fmt == "DXT1")
    return bytes(out)


def half(w: int, h: int, rgba: bytes) -> tuple[int, int, bytes]:
    """The next mip level: 2x2 averages."""
    nw, nh = max(1, w // 2), max(1, h // 2)
    out = bytearray(nw * nh * 4)
    for y in range(nh):
        y0, y1 = min(h - 1, 2 * y), min(h - 1, 2 * y + 1)
        for x in range(nw):
            x0, x1 = min(w - 1, 2 * x), min(w - 1, 2 * x + 1)
            a, b, c, d = 4 * (y0 * w + x0), 4 * (y0 * w + x1), 4 * (y1 * w + x0), 4 * (y1 * w + x1)
            o = 4 * (y * nw + x)
            for k in range(4):
                out[o + k] = (rgba[a + k] + rgba[b + k] + rgba[c + k] + rgba[d + k] + 2) // 4
    return nw, nh, bytes(out)


def make(t: Texture, w: int, h: int, rgba: bytes) -> bytes:
    """The texture file with a new image (all levels down to 1x1, in the texture's own format)."""
    if w & (w - 1) or h & (h - 1):
        raise ValueError(f"the image is {w}x{h}; textures need sides that are powers of two")
    w0, h0 = w, h
    levels = [encode(t.fmt, w, h, rgba)]
    while (w, h) != (1, 1):
        w, h, rgba = half(w, h, rgba)
        levels.append(encode(t.fmt, w, h, rgba))
    return write(t, levels, w0, h0)


# ================================================================ PNG
def png_bytes(w: int, h: int, rgba: bytes) -> bytes:
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw += rgba[4 * w * y: 4 * w * (y + 1)]

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def png_write(path: str | Path, w: int, h: int, rgba: bytes) -> None:
    Path(path).write_bytes(png_bytes(w, h, rgba))


def png_read(path: str | Path) -> tuple[int, int, bytes]:
    """8-bit greyscale, grey+alpha, RGB, RGBA or palette PNG (not interlaced) -> (w, h, RGBA)."""
    d = Path(path).read_bytes()
    if d[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path}: not a PNG")
    p, idat, plte, trns = 8, bytearray(), b"", b""
    w = h = depth = ctype = interlace = 0
    while p < len(d):
        n, kind = struct.unpack_from(">I4s", d, p)
        body = d[p + 8: p + 8 + n]
        if kind == b"IHDR":
            w, h, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            plte = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
        p += 12 + n
    if depth != 8 or interlace:
        raise ValueError(f"{path}: only 8-bit, non-interlaced PNGs are read (this one: {depth}-bit, interlace "
                         f"{interlace}); save it again as 8-bit RGBA")
    chans = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(bytes(idat))
    stride = w * chans
    rows = []
    prev = bytearray(stride)
    o = 0
    for _ in range(h):
        f = raw[o]
        line = bytearray(raw[o + 1: o + 1 + stride])
        o += 1 + stride
        for i in range(stride):
            a = line[i - chans] if i >= chans else 0
            b = prev[i]
            c = prev[i - chans] if i >= chans else 0
            if f == 1:
                line[i] = (line[i] + a) & 255
            elif f == 2:
                line[i] = (line[i] + b) & 255
            elif f == 3:
                line[i] = (line[i] + (a + b) // 2) & 255
            elif f == 4:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        rows.append(line)
        prev = line
    out = bytearray(w * h * 4)
    for y, line in enumerate(rows):
        for x in range(w):
            q = 4 * (y * w + x)
            if ctype == 6:
                out[q: q + 4] = line[4 * x: 4 * x + 4]
            elif ctype == 2:
                out[q: q + 4] = bytes(line[3 * x: 3 * x + 3]) + b"\xff"
            elif ctype == 0:
                v = line[x]
                out[q: q + 4] = bytes((v, v, v, 255))
            elif ctype == 4:
                v, a = line[2 * x], line[2 * x + 1]
                out[q: q + 4] = bytes((v, v, v, a))
            else:
                k = line[x]
                out[q: q + 4] = bytes(plte[3 * k: 3 * k + 3]) + bytes((trns[k] if k < len(trns) else 255,))
    return w, h, bytes(out)


# ================================================================ commands
def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "info":
        t = read(Path(args[0]).read_bytes(), args[0])
        print(f"{args[0]}: {t.fmt} {t.width}x{t.height}, {t.levels} levels, image data at {t.start:#x}")
    elif cmd == "png":
        t = read(Path(args[0]).read_bytes(), args[0])
        lv = int(args[args.index("--level") + 1]) if "--level" in args else 0
        w, h, data = t.level(lv)
        png_write(args[1], w, h, decode(t.fmt, w, h, data))
        print(f"{args[1]}: level {lv} of {args[0]} ({w}x{h}, {t.fmt})")
    elif cmd == "make":
        t = read(Path(args[0]).read_bytes(), args[0])
        w, h, rgba = png_read(args[1])
        Path(args[2]).write_bytes(make(t, w, h, rgba))
        print(f"{args[2]}: {args[1]} ({w}x{h}) as {t.fmt}")
    elif cmd == "check":
        bad = 0
        for f in args:
            t = read(Path(f).read_bytes(), f)
            levels = [t.level(i)[2] for i in range(t.levels)]
            if write(t, levels, t.width, t.height) != t.data:
                print(f"{f}: differs")
                bad += 1
        print(f"{len(args)} textures, {bad} differ")
        sys.exit(1 if bad else 0)
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
