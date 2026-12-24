#!/usr/bin/env python3
"""
Render the CQMotion mark (a contraction-transient badge) to the raster files the
app uses:

    assets/logo.png          512x512 transparent - GUI header + window icon
    assets/cqmotion.ico      multi-resolution    - the .exe icon
    assets/logo_lockup.png   icon + "CQMotion" wordmark - for docs / slides

Pure Pillow (no SVG renderer needed).  Run once:  python make_logo.py
The editable vector source is  assets/cqmotion_icon.svg  /  cqmotion_logo.svg .
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    raise SystemExit("Pillow not installed  ->  python -m pip install pillow")

HERE = Path(__file__).resolve().parent
ASSETS = HERE / "assets"
ASSETS.mkdir(exist_ok=True)

BG_TOP = (27, 36, 48)
BG_BOT = (15, 19, 25)
CORAL = (242, 118, 75)
CORAL_DK = (226, 82, 59)
PULSE = (255, 230, 220)
BASE = (43, 55, 70)
INK = (27, 36, 48)
MUTE = (107, 118, 129)

SS = 4                       # supersampling


def _wave(x: float) -> float:
    """x in 0..1  ->  height fraction 0..1 (0 = baseline, 1 = peak)."""
    b, p = 0.0, 1.0
    if x < 0.18:
        return b
    if x < 0.36:                         # upstroke - smoothstep
        t = (x - 0.18) / 0.18
        return b + (p - b) * t * t * (3 - 2 * t)
    if x < 0.44:                         # brief plateau
        return p
    if x < 0.86:                         # relaxation - ease-out
        t = (x - 0.44) / 0.42
        return p + (b - p) * (1 - (1 - t) ** 1.9)
    return b


def _badge(size: int) -> Image.Image:
    W = size * SS
    # vertical gradient
    ys = np.linspace(0.0, 1.0, W)[:, None, None]
    grad = (np.array(BG_TOP) * (1 - ys) + np.array(BG_BOT) * ys).astype(np.uint8)
    grad = np.broadcast_to(grad, (W, W, 3)).copy()
    bg = Image.fromarray(grad, "RGB").convert("RGBA")

    mask = Image.new("L", (W, W), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, W - 1],
                                           radius=int(0.22 * W), fill=255)
    icon = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    icon.paste(bg, (0, 0), mask)
    d = ImageDraw.Draw(icon)

    # geometry
    x0, x1 = 0.15 * W, 0.85 * W
    y_base, y_peak = 0.62 * W, 0.31 * W
    pts = []
    for i in range(1201):
        x = i / 1200
        px = x0 + (x1 - x0) * x
        py = y_base + (y_peak - y_base) * _wave(x)
        pts.append((px, py))

    d.line([(x0, y_base), (x1, y_base)], fill=BASE + (255,),
           width=int(0.012 * W))

    # round stroke as a dense circle brush (no polyline joint artefacts)
    r = 0.031 * W
    stroke = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ds = ImageDraw.Draw(stroke)
    for px, py in pts:
        ds.ellipse([px - r, py - r, px + r, py + r], fill=CORAL + (255,))
    icon.alpha_composite(stroke)
    d = ImageDraw.Draw(icon)

    # systole pulse, centred on the apex (plateau midpoint, x = 0.40)
    px = x0 + (x1 - x0) * 0.40
    py = y_base + (y_peak - y_base) * _wave(0.40)
    d.ellipse([px - 0.072 * W, py - 0.072 * W, px + 0.072 * W, py + 0.072 * W],
              fill=CORAL + (55,))
    d.ellipse([px - 0.028 * W, py - 0.028 * W, px + 0.028 * W, py + 0.028 * W],
              fill=PULSE + (255,))

    # hairline rim
    ImageDraw.Draw(icon).rounded_rectangle(
        [SS, SS, W - 1 - SS, W - 1 - SS], radius=int(0.22 * W),
        outline=(255, 255, 255, 20), width=SS * 2)

    return icon.resize((size, size), Image.LANCZOS)


def _font(px: int, bold: bool):
    names = (["segoeuib.ttf", "seguisb.ttf", "arialbd.ttf"] if bold
             else ["segoeui.ttf", "arial.ttf"])
    for n in names:
        for p in (Path("C:/Windows/Fonts") / n, Path(n)):
            if p.exists():
                return ImageFont.truetype(str(p), px)
    return ImageFont.load_default()


def _lockup(icon: Image.Image) -> Image.Image:
    H = 360
    ic = icon.resize((300, 300), Image.LANCZOS)
    im = Image.new("RGBA", (1240, H), (255, 255, 255, 0))
    im.paste(ic, (16, (H - 300) // 2), ic)
    d = ImageDraw.Draw(im)
    x = 360
    f = _font(148, True)
    d.text((x, 78), "CQ", font=f, fill=CORAL_DK + (255,))
    wcq = d.textlength("CQ", font=f)
    d.text((x + wcq, 78), "Motion", font=_font(148, False), fill=INK + (255,))
    d.text((x + 6, 292), "C O N T R A C T I O N   A N A L Y S I S   \u00b7   C Q 1",
           font=_font(23, False), fill=MUTE + (255,))
    return im


def main() -> None:
    icon = _badge(512)
    icon.save(ASSETS / "logo.png")
    icon.save(ASSETS / "cqmotion.ico",
              sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                     (128, 128), (256, 256)])
    _lockup(icon).save(ASSETS / "logo_lockup.png")
    print("wrote assets/logo.png , assets/cqmotion.ico , assets/logo_lockup.png")


if __name__ == "__main__":
    main()
