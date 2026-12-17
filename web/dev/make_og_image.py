"""The link-preview image (og:image) of the site: public/og-1200x630.png.

A picture of the corpus map: the dots of one zoom level of the public tiles, in the topic
colours of the app (src/map/colors.ts), on a transparent background, with no text. Some link
previews draw transparent pixels as black and some as white; the mid-lightness topic colours
stay visible on both. The picture holds no map data: only pixels, no tile or page records.

The tiles come from the public site (the live generation in /map/current.json, or
--generation). Nothing is written but the PNG. Run from web/ when a new generation goes live:

    uv run --python 3.12 --with pillow python -B dev/make_og_image.py --site https://<site domain>

Size: a palette PNG with 2 alpha levels (a dot pixel or a clear pixel) stays near 200 KB; some
chat apps refuse a preview image above about 300 KB.
"""
import argparse
import colorsys
import gzip
import json
import os
import struct
import urllib.request

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "public", "og-1200x630.png")
W, H = 1200, 630
SUPER = 2  # draw at 2x, then reduce: round dots
ZOOM = 3  # 55 tiles, about 235,000 dots for g1
BOX = (0.05, 0.27, 0.95, 0.74)  # map space (x0, y0, x1, y1): the middle band, 1.91:1
RADIUS = 1.8  # px in the output image
COLOURS = 96
TILE_HEADER, TILE_RECORD = 24, 12


def get(url):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=30) as res:
        body = res.read()
    return gzip.decompress(body) if body[:2] == b"\x1f\x8b" else body


def topic_rgb(topic):
    """colors.ts topicRgb: golden-angle hue, s 0.55, l 0.5."""
    r, g, b = colorsys.hls_to_rgb(((topic * 137.508) % 360) / 360, 0.5, 0.55)
    return round(r * 255), round(g * 255), round(b * 255)


def tile_dots(buf):
    """CMTL v1 (src/map/formats.ts parseTile) -> [(x, y, topic)] in map space."""
    if buf[:4] != b"CMTL" or struct.unpack_from("<H", buf, 4)[0] != 1:
        raise ValueError("not a CMTL v1 tile")
    if struct.unpack_from("<H", buf, 6)[0] != TILE_RECORD:
        raise ValueError("unexpected tile record size")
    z, tx, ty = struct.unpack_from("<HHH", buf, 8)
    (count,) = struct.unpack_from("<I", buf, 16)
    if len(buf) != TILE_HEADER + count * TILE_RECORD:
        raise ValueError("tile length does not match its header")
    n = 2**z
    out = []
    for i in range(count):
        u, v, topic = struct.unpack_from("<HHH", buf, TILE_HEADER + i * TILE_RECORD)
        out.append(((tx + (u + 0.5) / 65536) / n, (ty + (v + 0.5) / 65536) / n, topic))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--site", required=True, help="https://<site domain>")
    ap.add_argument("--generation", help="default: the live one (/map/current.json)")
    a = ap.parse_args()
    site = a.site.rstrip("/")
    gen = a.generation or json.loads(get(f"{site}/map/current.json"))["generation"]
    index = json.loads(get(f"{site}/map/{gen}/tiles/index.json"))
    if index.get("format") != "cmtile-index" or index.get("version") != 1:
        raise SystemExit("tiles/index.json: not cmtile-index v1")

    dots = []
    for tx, ty, _count, _total in sorted(index["levels"][str(ZOOM)]):
        # Records are in draw order (highest priority first): reverse, so those are drawn last.
        dots.extend(reversed(tile_dots(get(f"{site}/map/{gen}/tiles/{ZOOM}/{tx}/{ty}.bin"))))

    w, h, r = W * SUPER, H * SUPER, RADIUS * SUPER
    x0, y0, x1, y1 = BOX
    s = min(w / (x1 - x0), h / (y1 - y0))
    ox, oy = (w - (x1 - x0) * s) / 2, (h - (y1 - y0) * s) / 2
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for x, y, topic in dots:
        px, py = ox + (x - x0) * s, oy + (y - y0) * s
        if -r <= px <= w + r and -r <= py <= h + r:
            draw.ellipse((px - r, py - r, px + r, py + r), fill=topic_rgb(topic) + (255,))
    img = img.resize((W, H), Image.LANCZOS)
    # 2 alpha levels: the faint rim of a reduced dot would cost a palette entry per colour.
    img.putalpha(img.getchannel("A").point(lambda v: 255 if v >= 96 else 0))
    img.quantize(colors=COLOURS, method=Image.Quantize.FASTOCTREE).save(OUT, optimize=True)
    print(f"{os.path.relpath(OUT)}: generation {gen}, {len(dots)} dots, {os.path.getsize(OUT)} bytes")


if __name__ == "__main__":
    main()
