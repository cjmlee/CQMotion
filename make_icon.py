#!/usr/bin/env python3
"""
Turn the Foo Lab logo  (assets/foo_lab.png | .jpg | .jpeg | .bmp | .tif | .webp)
into

    assets/foo_lab.ico   (multi-resolution app icon, for build_exe.bat)
    assets/logo.png      (256x256 trimmed square, transparent bg, for the GUI header)

Near-white pixels are made transparent and the uniform border is cropped.

Needs Pillow:   python -m pip install pillow
Run once after saving the logo:   python make_icon.py
"""
from __future__ import annotations

from pathlib import Path

try:
    from PIL import Image, ImageChops
except ImportError:
    raise SystemExit("Pillow not installed  ->  python -m pip install pillow")

HERE = Path(__file__).resolve().parent
WHITE_CUTOFF = 240        # pixels brighter than this on every channel -> transparent

exts = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp")
cands = [HERE / "assets" / f"foo_lab{e}" for e in exts]
SRC = next((p for p in cands if p.exists()), None)
if SRC is None:
    raise SystemExit("Save the Foo Lab logo as  assets/foo_lab.png  (or .jpg / .jpeg / "
                     ".bmp / .tif / .webp)  then run this again.")
print(f"source: {SRC.name}")

im = Image.open(SRC).convert("RGBA")
if max(im.size) > 1024:                       # keep the per-pixel pass cheap
    im.thumbnail((1024, 1024), Image.LANCZOS)

# crop the uniform (white) border
flat = Image.alpha_composite(Image.new("RGBA", im.size, (255, 255, 255, 255)), im).convert("RGB")
bbox = ImageChops.difference(flat, Image.new("RGB", im.size, (255, 255, 255))).getbbox()
if bbox:
    im = im.crop(bbox)

# near-white -> transparent
px = im.load()
for y in range(im.height):
    for x in range(im.width):
        r, g, b, a = px[x, y]
        if r >= WHITE_CUTOFF and g >= WHITE_CUTOFF and b >= WHITE_CUTOFF:
            px[x, y] = (r, g, b, 0)

# pad to a transparent square
side = max(im.size)
sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2), im)

logo = sq.resize((256, 256), Image.LANCZOS)
logo.save(HERE / "assets" / "logo.png")
sq.save(HERE / "assets" / "foo_lab.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("wrote assets/logo.png  and  assets/foo_lab.ico")
