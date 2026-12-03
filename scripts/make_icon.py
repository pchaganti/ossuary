#!/usr/bin/env python3
"""Draw assets/icon.png: one transparent 1024 mark, three concepts, no image model.

  python3 scripts/make_icon.py                      write assets/icon.png (the chosen concept)
  python3 scripts/make_icon.py --variant ledger --out /tmp/a.png
  python3 scripts/make_icon.py --sizes              also write 128/64/32 previews on light and dark

The mark has to survive 32 px in a sidebar row, so every concept is a silhouette with at most one
accent: the app's own orange for the retired thing, a neutral for the live one. Drawn at 4x and
downsampled, because Pillow has no antialiasing of its own.

Needs Pillow, which the app venv does not have: run it with any Python that has Pillow installed. A palette is judged
at 32 px over both a light and a dark background, because the icon is shown on GitHub, in the light dashboard
and in the dark one, and an ivory mark disappears entirely on white.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

IVORY = (237, 233, 226, 255)      # warm off-white: reads on a dark theme, vanishes on a light one
SLATE = (110, 118, 129, 255)      # #6E7681: the compromise that holds on both
ORANGE = (219, 109, 40, 255)      # ui/src's accent, #DB6D28
S = 4                             # supersample factor
W = 1024
VARIANTS = ("two_stones", "cracked", "ledger")
# (live, retired). The icon is shown on GitHub, in a light dashboard and in a dark one, so a palette is judged
# at 32 px on both backgrounds, not at 1024 on a checkerboard.
PALETTES = {"ivory": (IVORY, ORANGE), "slate": (SLATE, ORANGE), "orange": (ORANGE, (243, 178, 122, 255))}


def _canvas() -> Image.Image:
    return Image.new("RGBA", (W * S, W * S), (0, 0, 0, 0))


def _stone(draw, cx: float, base_y: float, width: float, height: float, fill) -> None:
    """An arch: a body with a semicircular top, which is the whole of a headstone's outline.

    The body is a plain rectangle. Rounding its top corners leaves a step where the semicircle takes over, which
    reads as a notch at 1024 and disappears at 128, so it is the kind of defect only a full-size look catches.
    """
    r = width / 2
    top = base_y - height
    draw.rectangle([cx - r, top + r, cx + r, base_y], fill=fill)
    draw.pieslice([cx - r, top, cx + r, top + 2 * r], 180, 360, fill=fill)


def two_stones(live=IVORY, retired=ORANGE) -> Image.Image:
    """One stands, one has fallen. The product's story at 32 px: two masses, one accent."""
    img = _canvas()
    w, h, base = 300, 470, 830
    _stone(ImageDraw.Draw(img), 430 * S, base * S, w * S, h * S, live)

    # The fallen stone is drawn upright on its own tile, then laid down, so it rests on the same ground line.
    fw, fh = w * 0.72, h * 0.72
    pad = 80
    tile = Image.new("RGBA", (int(fw + 2 * pad) * S, int(fh + 2 * pad) * S), (0, 0, 0, 0))
    _stone(ImageDraw.Draw(tile), (fw / 2 + pad) * S, (fh + pad) * S, fw * S, fh * S, retired)
    tipped = tile.rotate(-62, resample=Image.BICUBIC, expand=True)
    left, _top, _right, bottom = tipped.getbbox()
    img.alpha_composite(tipped, (int(505 * S - left), int(872 * S - bottom)))
    return img


def cracked(live=IVORY, retired=ORANGE) -> Image.Image:
    """One stone broken along a diagonal, the lower piece slipped down and turned orange.

    A single silhouette, so it keeps its shape at 16 px where a two-stone composition becomes a blob and a dot.
    """
    cx, base, w, h = 500.0, 880.0, 380.0, 600.0
    top = base - h
    size = (W * S, W * S)

    stone = Image.new("L", size, 0)
    _stone(ImageDraw.Draw(stone), cx * S, base * S, w * S, h * S, 255)

    # The break runs from the lower left of the stone up to its right shoulder.
    p1, p2 = (cx - w / 2 - 40, top + h * 0.78), (cx + w / 2 + 40, top + h * 0.10)
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    length = (dx * dx + dy * dy) ** 0.5
    ux, uy = -dy / length, dx / length                     # unit normal to the break
    sign = 1 if (cx - p1[0]) * ux + (top - p1[1]) * uy > 0 else -1
    ux, uy = ux * sign, uy * sign                          # now points at the piece that stays put
    far = 3000.0
    half = 16.0

    def band(k: float, fill: int) -> Image.Image:
        m = Image.new("L", size, 0)
        ImageDraw.Draw(m).polygon([((p1[0] - ux * k) * S, (p1[1] - uy * k) * S), ((p2[0] - ux * k) * S, (p2[1] - uy * k) * S),
                                   ((p2[0] + ux * k) * S, (p2[1] + uy * k) * S), ((p1[0] + ux * k) * S, (p1[1] + uy * k) * S)],
                                  fill=fill)
        return m

    whole_minus_gap = ImageChops.subtract(stone, band(half, 255))
    stays = ImageChops.multiply(whole_minus_gap, band(-far, 255))
    slips = ImageChops.subtract(whole_minus_gap, stays)

    img = Image.new("RGBA", size, (0, 0, 0, 0))
    img.paste(live, (0, 0), stays)
    moved = Image.new("RGBA", size, (0, 0, 0, 0))
    moved.paste(retired, (0, 0), slips)
    img.alpha_composite(moved, (int(16 * S), int(20 * S)))
    return img


def ledger(live=IVORY, retired=ORANGE) -> Image.Image:
    """The arch as a frame, three rows inside it, the bottom row broken: closest to the old mark, tidier."""
    img = _canvas()
    d = ImageDraw.Draw(img)
    w, base, h = 380 * S, 846 * S, 560 * S
    _stone(d, 512 * S, base, w, h, live)
    inner = Image.new("RGBA", img.size, (0, 0, 0, 0))
    di = ImageDraw.Draw(inner)
    _stone(di, 512 * S, base - 46 * S, w - 116 * S, h - 120 * S, (0, 0, 0, 255))
    img.paste((0, 0, 0, 0), (0, 0), inner.getchannel("A"))   # punch the frame out, keep it transparent
    d = ImageDraw.Draw(img)
    x0, x1, r = 392 * S, 632 * S, 26 * S
    for y in (560, 664):
        d.rounded_rectangle([x0, y * S, x1, y * S + 40 * S], radius=r, fill=live)
    d.rounded_rectangle([x0, 768 * S, 512 * S, 768 * S + 40 * S], radius=r, fill=retired)
    d.rounded_rectangle([556 * S, 786 * S, x1, 786 * S + 40 * S], radius=r, fill=retired)  # slipped piece
    return img


BUILDERS = {"two_stones": two_stones, "cracked": cracked, "ledger": ledger}


def _normalise(img: Image.Image, fill: float = 0.76) -> Image.Image:
    """Crop to the mark's own bounds and centre it, so every concept lands at the same optical size.

    Without this the composition drifts with the drawing coordinates: one concept sits low and right, another
    fills the frame, and they do not look like the same family.
    """
    box = img.getbbox()
    if box is None:
        return img
    mark = img.crop(box)
    scale = fill * W * S / max(mark.size)
    mark = mark.resize((max(1, int(mark.size[0] * scale)), max(1, int(mark.size[1] * scale))), Image.LANCZOS)
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.alpha_composite(mark, ((img.size[0] - mark.size[0]) // 2, (img.size[1] - mark.size[1]) // 2))
    return out


def render(variant: str, size: int = W, palette: str = "slate") -> Image.Image:
    live, retired = PALETTES[palette]
    img = _normalise(BUILDERS[variant](live, retired))
    return img.resize((size, size), Image.LANCZOS)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--variant", choices=VARIANTS, default="two_stones")
    ap.add_argument("--palette", choices=tuple(PALETTES), default="slate")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "assets" / "icon.png")
    ap.add_argument("--sizes", action="store_true", help="also write 128/64/32 previews over light and dark")
    args = ap.parse_args(argv)
    icon = render(args.variant, palette=args.palette)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    icon.save(args.out)
    a = icon.getchannel("A")
    print(f"{args.out}: {icon.size[0]}x{icon.size[1]} {icon.mode}, alpha {a.getextrema()}, corner {icon.getpixel((0, 0))}")
    if args.sizes:
        out = args.out.parent
        for size in (128, 64, 32):
            small = render(args.variant, size, args.palette)
            for bg, name in (((246, 248, 250, 255), "light"), ((13, 17, 23, 255), "dark")):
                plate = Image.new("RGBA", (size + 24, size + 24), bg)
                plate.alpha_composite(small, (12, 12))
                plate.save(out / f"{args.variant}-{args.palette}-{size}-{name}.png")
            print(f"  {out}/{args.variant}-{args.palette}-{size}-<light|dark>.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
