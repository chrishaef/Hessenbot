#!/usr/bin/env python3
"""Build the Hessenbot Funk/LoRa wordmark SVGs (and PNG exports).

Final design (Chris): "LoR" in bold rounded grotesk + lattice mast as "A"
with three wave arcs left and three right, blue→green gradient, no ®.
"""

from __future__ import annotations

import math
from pathlib import Path

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "static" / "portal"
DRAFTS = OUT / "logo-drafts"

FONT_CANDIDATES = [
    Path("/tmp/fonts/Nunito-ExtraBold.ttf"),
    Path("/usr/share/fonts/opentype/cantarell/Cantarell-ExtraBold.otf"),
]

GRAD_L = "#009DF8"
GRAD_R = "#00F652"
TEXT_ON_DARK = "#F0F2F4"
TEXT_ON_LIGHT = "#041226"


def _font_path() -> Path:
    for p in FONT_CANDIDATES:
        if p.is_file():
            return p
    raise SystemExit("No suitable bold font found for LoR outlines")


def _lor_path(font: TTFont, *, fs: float, text_x: float, baseline: float) -> tuple[str, float, float]:
    """Return SVG path for 'LoR', word width, and cap height in SVG units."""
    gs = font.getGlyphSet()
    cmap = font.getBestCmap()
    hmtx = font["hmtx"]
    scale = fs / font["head"].unitsPerEm
    sp = SVGPathPen(gs)
    x = 0.0
    for ch in "LoR":
        gname = cmap[ord(ch)]
        m = (scale, 0, 0, -scale, text_x + x * scale, baseline)
        gs[gname].draw(TransformPen(sp, m))
        x += hmtx[gname][0]
    # Cap height from L
    bp = BoundsPen(gs)
    gs[cmap[ord("L")]].draw(bp)
    cap_h = (bp.bounds[3] - bp.bounds[1]) * scale
    return sp.getCommands(), x * scale, cap_h


def _mast_and_waves(
    *,
    origin_x: float,
    baseline: float,
    cap_h: float,
    grad_id: str = "loraGrad",
) -> tuple[str, float, float, float, float]:
    """Lattice mast (A-frame) + circle head + 3+3 side arcs.

    Returns (paths_group_inner_svg, grad_x1, grad_x2, right_extent, top_extent).
    """
    # Geometry tuned to sit on the text baseline with apex near cap height.
    mast_w = cap_h * 0.72
    mast_h = cap_h * 0.92
    left = origin_x + cap_h * 0.08
    right = left + mast_w
    mid = (left + right) / 2
    apex_y = baseline - mast_h
    base_y = baseline
    # Horizontal crossbar ~35% up from base
    bar_y = baseline - mast_h * 0.35
    # Crossbar width at that height (intersect legs)
    t_bar = 0.35
    bar_half = (mast_w / 2) * (1 - t_bar)
    # Neck + circle head above apex
    neck_h = cap_h * 0.10
    head_r = cap_h * 0.095
    head_cy = apex_y - neck_h - head_r * 0.15
    head_cx = mid

    stroke = max(2.6, cap_h * 0.085)

    # Legs
    leg_l = f"M{left:.2f},{base_y:.2f} L{mid:.2f},{apex_y:.2f}"
    leg_r = f"M{right:.2f},{base_y:.2f} L{mid:.2f},{apex_y:.2f}"
    # Crossbar
    bar = f"M{mid - bar_half:.2f},{bar_y:.2f} L{mid + bar_half:.2f},{bar_y:.2f}"
    # Lattice X in lower bay (base → crossbar)
    # points on legs at ~12% and ~35% and mid
    def leg_pt(side: str, t: float) -> tuple[float, float]:
        # t=0 base, t=1 apex
        x0 = left if side == "L" else right
        return x0 + (mid - x0) * t, base_y + (apex_y - base_y) * t

    # Lower X
    p_l0 = leg_pt("L", 0.08)
    p_r0 = leg_pt("R", 0.08)
    p_l1 = leg_pt("L", 0.35)
    p_r1 = leg_pt("R", 0.35)
    x1 = f"M{p_l0[0]:.2f},{p_l0[1]:.2f} L{p_r1[0]:.2f},{p_r1[1]:.2f}"
    x2 = f"M{p_r0[0]:.2f},{p_r0[1]:.2f} L{p_l1[0]:.2f},{p_l1[1]:.2f}"
    # Upper small brace between bar and apex
    p_l2 = leg_pt("L", 0.55)
    p_r2 = leg_pt("R", 0.55)
    p_l3 = leg_pt("L", 0.78)
    p_r3 = leg_pt("R", 0.78)
    x3 = f"M{p_l2[0]:.2f},{p_l2[1]:.2f} L{p_r3[0]:.2f},{p_r3[1]:.2f}"
    x4 = f"M{p_r2[0]:.2f},{p_r2[1]:.2f} L{p_l3[0]:.2f},{p_l3[1]:.2f}"
    # Mid horizontals
    h1 = f"M{leg_pt('L', 0.18)[0]:.2f},{leg_pt('L', 0.18)[1]:.2f} L{leg_pt('R', 0.18)[0]:.2f},{leg_pt('R', 0.18)[1]:.2f}"
    h2 = f"M{p_l2[0]:.2f},{p_l2[1]:.2f} L{p_r2[0]:.2f},{p_r2[1]:.2f}"
    # Neck
    neck = f"M{mid:.2f},{apex_y:.2f} L{mid:.2f},{head_cy + head_r:.2f}"

    mast_paths = [leg_l, leg_r, bar, h1, x1, x2, h2, x3, x4, neck]

    # Waves: 3 arcs each side, centered on head
    r0 = head_r * 2.05
    dr = head_r * 1.15
    half_span = 48  # degrees from horizontal midline — side-facing arcs

    def side_arc(radius: float, left_side: bool) -> str:
        # Left arcs: centered near 180°, right near 0°
        if left_side:
            start = math.radians(180 - half_span)
            end = math.radians(180 + half_span)
        else:
            start = math.radians(-half_span)
            end = math.radians(half_span)

        def pt(ang: float) -> tuple[float, float]:
            return head_cx + radius * math.cos(ang), head_cy - radius * math.sin(ang)

        angs = [start, (start + end) / 2, end]
        p0, p1, p2 = pt(angs[0]), pt(angs[1]), pt(angs[2])

        def ctrls(a0: float, a1: float) -> tuple[tuple[float, float], tuple[float, float]]:
            pa, pb = pt(a0), pt(a1)
            da = a1 - a0
            k = (4 / 3) * math.tan(da / 4)
            d0 = (-radius * math.sin(a0), -radius * math.cos(a0))
            d1 = (-radius * math.sin(a1), -radius * math.cos(a1))
            return (pa[0] + k * d0[0], pa[1] + k * d0[1]), (pb[0] - k * d1[0], pb[1] - k * d1[1])

        c1, c2 = ctrls(angs[0], angs[1])
        c3, c4 = ctrls(angs[1], angs[2])
        return (
            f"M{p0[0]:.2f},{p0[1]:.2f} "
            f"C{c1[0]:.2f},{c1[1]:.2f} {c2[0]:.2f},{c2[1]:.2f} {p1[0]:.2f},{p1[1]:.2f} "
            f"C{c3[0]:.2f},{c3[1]:.2f} {c4[0]:.2f},{c4[1]:.2f} {p2[0]:.2f},{p2[1]:.2f}"
        )

    radii = [r0 + i * dr for i in range(3)]
    wave_paths = [side_arc(r, True) for r in radii] + [side_arc(r, False) for r in radii]

    # Circle head as filled path later (separate fill with gradient)
    head_circle = f"M{head_cx + head_r:.2f},{head_cy:.2f} A{head_r:.2f},{head_r:.2f} 0 1 1 {head_cx - head_r:.2f},{head_cy:.2f} A{head_r:.2f},{head_r:.2f} 0 1 1 {head_cx + head_r:.2f},{head_cy:.2f} Z"

    stroke_paths = "\n".join(f'      <path d="{d}"/>' for d in mast_paths + wave_paths)
    inner = f"""    <g fill="none" stroke="url(#{grad_id})" stroke-width="{stroke:.2f}" stroke-linecap="round" stroke-linejoin="round">
{stroke_paths}
    </g>
    <path fill="url(#{grad_id})" d="{head_circle}"/>"""

    outer_r = radii[-1]
    left_ext = head_cx - outer_r * math.cos(math.radians(180 - half_span))
    # leftmost wave tip
    left_ext = head_cx - outer_r
    right_ext = head_cx + outer_r
    top_ext = head_cy - outer_r * math.sin(math.radians(half_span))
    # actually side arcs: top of arc at ang=90 relative to side — approx head_cy - r*sin(half_span) for right side at +half_span? 
    # For right arc mid is ang=0 → (head_cx+r, head_cy); top tip at +half_span
    top_ext = min(head_cy - outer_r * math.sin(math.radians(half_span)), apex_y - neck_h - head_r * 2)
    top_ext = head_cy - outer_r * math.sin(math.radians(half_span))

    grad_x1 = left_ext
    grad_x2 = right_ext
    return inner, grad_x1, grad_x2, right_ext, top_ext


def _wordmark_svg(text_fill: str, *, gid: str = "loraGrad") -> str:
    font = TTFont(str(_font_path()))
    fs = 64.0
    text_x = 4.0
    baseline = 72.0
    lor_d, lor_w, cap_h = _lor_path(font, fs=fs, text_x=text_x, baseline=baseline)
    gap = cap_h * 0.14
    mast_origin = text_x + lor_w + gap
    mast_inner, gx1, gx2, right_ext, top_ext = _mast_and_waves(
        origin_x=mast_origin, baseline=baseline, cap_h=cap_h, grad_id=gid
    )
    pad = 6.0
    # Shift down if waves go above 0
    oy = max(0.0, pad - top_ext)
    vb_w = right_ext + pad
    vb_h = baseline + pad + oy
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb_w:.1f} {vb_h:.1f}" role="img" aria-label="LoRa">
  <!-- Hessenbot Funk mark: LoR + lattice mast; blue→green waves; no trademark -->
  <defs>
    <linearGradient id="{gid}" x1="{gx1:.1f}" y1="0" x2="{gx2:.1f}" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="{GRAD_L}"/>
      <stop offset="1" stop-color="{GRAD_R}"/>
    </linearGradient>
  </defs>
  <g transform="translate(0,{oy:.2f})">
    <path fill="{text_fill}" d="{lor_d}"/>
{mast_inner}
  </g>
</svg>
"""


def _favicon_svg(text_fill_unused: str = "", *, gid: str = "loraFavGrad") -> str:
    """Mast + waves only, square 64 viewBox (gradient icon; text_fill unused)."""
    _ = text_fill_unused
    # Build mast in a local coordinate system then scale into 64x64
    # Use synthetic cap_h
    cap_h = 40.0
    baseline = 52.0
    origin_x = 8.0
    inner, gx1, gx2, right_ext, top_ext = _mast_and_waves(
        origin_x=origin_x, baseline=baseline, cap_h=cap_h, grad_id=gid
    )
    # Fit into 64x64 with padding
    left = gx1
    width = right_ext - left
    height = baseline - top_ext
    pad = 4.0
    scale = min((64 - 2 * pad) / width, (64 - 2 * pad) / height)
    # translate so content centered
    cx = (left + right_ext) / 2
    cy = (top_ext + baseline) / 2
    tx = 32 - cx * scale
    ty = 32 - cy * scale
    # Remap gradient coords
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" role="img" aria-label="LoRa">
  <!-- Favicon: lattice mast + side waves -->
  <defs>
    <linearGradient id="{gid}" x1="{gx1:.1f}" y1="0" x2="{gx2:.1f}" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0" stop-color="{GRAD_L}"/>
      <stop offset="1" stop-color="{GRAD_R}"/>
    </linearGradient>
  </defs>
  <g transform="translate({tx:.2f},{ty:.2f}) scale({scale:.4f})">
{inner}
  </g>
</svg>
"""


def _rasterize(svg_path: Path, png_path: Path, *, width: int) -> None:
    """Rasterize SVG → PNG via cairosvg (transparent background)."""
    import cairosvg

    cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), output_width=width)


def main() -> None:
    DRAFTS.mkdir(parents=True, exist_ok=True)
    dark = _wordmark_svg(TEXT_ON_DARK, gid="loraGradD")
    light = _wordmark_svg(TEXT_ON_LIGHT, gid="loraGradL")
    # Production names: lora-logo.png = light theme (dark text), lora-logo-dark.png = dark theme (light text)
    (OUT / "lora-logo.svg").write_text(light, encoding="utf-8")
    (OUT / "lora-logo-dark.svg").write_text(dark, encoding="utf-8")
    fav_dark = _favicon_svg(gid="loraFavD")
    fav_light = _favicon_svg(gid="loraFavL")
    (OUT / "lora-favicon.svg").write_text(fav_light, encoding="utf-8")
    (OUT / "lora-favicon-dark.svg").write_text(fav_dark, encoding="utf-8")
    # Drafts copy / final name
    (DRAFTS / "final-lora-dark.svg").write_text(dark, encoding="utf-8")
    (DRAFTS / "final-lora-light.svg").write_text(light, encoding="utf-8")
    (DRAFTS / "final-lora-favicon.svg").write_text(fav_dark, encoding="utf-8")
    (DRAFTS / "README.md").write_text(
        """# LoRa / Funk mark (final)

Chris final: **LoR** + lattice mast as **A**, 3+3 side waves, blue→green, no ®.

Production files live in `static/portal/`:
- `lora-logo.svg` / `lora-logo-dark.svg` (and PNG exports)
- `lora-favicon.svg` / `lora-favicon-dark.svg`
""",
        encoding="utf-8",
    )
    print("wrote SVGs")
    # PNG exports for existing img pipeline
    for svg_name, png_name, w in (
        ("lora-logo.svg", "lora-logo.png", 420),
        ("lora-logo-dark.svg", "lora-logo-dark.png", 420),
        ("lora-favicon.svg", "lora-favicon.png", 128),
        ("lora-favicon-dark.svg", "lora-favicon-dark.png", 128),
    ):
        _rasterize(OUT / svg_name, OUT / png_name, width=w)
        print("png", png_name, (OUT / png_name).stat().st_size if (OUT / png_name).is_file() else "MISSING")


if __name__ == "__main__":
    main()
