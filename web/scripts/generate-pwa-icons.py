"""Generate PWA raster icons from the HireEx mark.

The brand mark (`web/public/brand/hireex-mark.svg`) is a 104x104 rounded
terracotta tile with a knockout `Mx` glyph (white) and a marigold dot.
PIL renders the same shapes to PNG so iOS can install a fullscreen
home-screen icon (Apple won't accept SVG icons; PWA manifests need
192/512 PNGs at minimum).

Run once: `uv run python web/scripts/generate-pwa-icons.py`. The PNGs
land under `web/public/brand/icons/`. Re-run only when the brand mark
changes.

Outputs:
  - icon-192.png            (manifest, purpose: any)
  - icon-512.png            (manifest, purpose: any)
  - icon-maskable-192.png   (Android adaptive — 80% safe-area)
  - icon-maskable-512.png   (Android adaptive — 80% safe-area)
  - apple-touch-icon.png    (180x180, opaque — iOS strips alpha)
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

# Brand v2 tokens (mirror globals.css / hireex-mark.svg).
TERRACOTTA = (198, 90, 58)  # #C65A3A — primary
PAPER = (251, 247, 236)  # #FBF7EC — knockout / strokes
MARIGOLD = (214, 165, 69)  # #D6A545 — accent dot

ROOT = Path(__file__).resolve().parents[1]  # web/
OUT = ROOT / "public" / "brand" / "icons"
OUT.mkdir(parents=True, exist_ok=True)


def _draw_mark(
    size: int, padding_pct: float = 0.0, opaque: bool = False
) -> Image.Image:
    """Draw the HireEx brand mark at ``size`` × ``size``.

    The SVG canvas is 104×104; we scale every coordinate by ``size/104``.
    ``padding_pct`` shrinks the artwork inward (used for `maskable` so
    Android adaptive masks don't crop the glyph).
    """
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0) if not opaque else PAPER)
    draw = ImageDraw.Draw(img)

    # Effective canvas after padding (maskable wants ~80% safe-area).
    inset = int(size * padding_pct)
    canvas = size - 2 * inset

    def s(v: float) -> int:
        return round(v * canvas / 104) + inset

    # 1) Rounded square tile (rx=26 in 104-space).
    radius = s(26) - inset
    draw.rounded_rectangle(
        [(inset, inset), (size - inset, size - inset)],
        radius=radius,
        fill=TERRACOTTA,
    )

    # 2) Knockout `Mx` glyph — two strokes:
    #    a) vertical bar at x=30: M30 20 -> M30 84
    #    b) arch + leg: M30 48 C40 34 64 34 74 48 V84
    stroke_w = max(1, round(10 * canvas / 104))
    # Vertical bar.
    draw.line([(s(30), s(20)), (s(30), s(84))], fill=PAPER, width=stroke_w)
    # Arch — approximate the quadratic bezier with a polyline so we don't
    # need cairo. The control points (40,34)..(64,34) are symmetric, so
    # midpoint y ≈ 36 and the curve is wide and gentle. Sample 24 segments.
    segments = 24
    bx0, by0 = 30, 48
    cx, cy = 52, 31  # symmetric control midpoint near top of arch
    bx1, by1 = 74, 48
    pts = []
    for i in range(segments + 1):
        t = i / segments
        u = 1 - t
        x = u * u * bx0 + 2 * u * t * cx + t * t * bx1
        y = u * u * by0 + 2 * u * t * cy + t * t * by1
        pts.append((s(x), s(y)))
    draw.line(pts, fill=PAPER, width=stroke_w, joint="curve")
    # Right leg.
    draw.line([(s(74), s(48)), (s(74), s(84))], fill=PAPER, width=stroke_w)

    # 3) Marigold dot at (82, 24), r=8.
    cx_dot, cy_dot, r_dot = 82, 24, 8
    draw.ellipse(
        [
            (s(cx_dot - r_dot), s(cy_dot - r_dot)),
            (s(cx_dot + r_dot), s(cy_dot + r_dot)),
        ],
        fill=MARIGOLD,
    )

    return img


def _save(img: Image.Image, name: str) -> None:
    out = OUT / name
    img.save(out, "PNG", optimize=True)


def main() -> None:
    # Standard PWA icons — full bleed, transparent corners outside the tile.
    _save(_draw_mark(192), "icon-192.png")
    _save(_draw_mark(512), "icon-512.png")

    # Maskable variants — Android crops to a circle/squircle. Pad the
    # artwork inward so the brand survives the crop.
    _save(_draw_mark(192, padding_pct=0.10), "icon-maskable-192.png")
    _save(_draw_mark(512, padding_pct=0.10), "icon-maskable-512.png")

    # Apple touch icon — iOS strips alpha and applies its own corner mask;
    # ship 180×180 with an opaque paper backdrop so the corners read as
    # the brand canvas, not a transparent halo.
    _save(_draw_mark(180, opaque=True), "apple-touch-icon.png")


if __name__ == "__main__":
    main()
