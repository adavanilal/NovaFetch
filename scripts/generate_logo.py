#!/usr/bin/env python3
"""
NovaFetch Brand Logo Generator
==============================
Generates vector-crisp, supersampled RGBA PNGs, multi-resolution Windows .ico,
and matching SVG assets across both novafetch-desktop/assets/ and novafetch-extension/icons/.
"""

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

REPO_ROOT = Path(__file__).resolve().parent.parent
DESKTOP_ASSETS = REPO_ROOT / "novafetch-desktop" / "assets"
EXT_ICONS = REPO_ROOT / "novafetch-extension" / "icons"

SVG_CONTENT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="nfBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#4338CA"/>
      <stop offset="50%" stop-color="#5B4DF5"/>
      <stop offset="100%" stop-color="#7C3AED"/>
    </linearGradient>
    <radialGradient id="nfGlow" cx="35%" cy="22%" r="65%">
      <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.38"/>
      <stop offset="100%" stop-color="#38BDF8" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="nfTray" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#22D3EE"/>
      <stop offset="100%" stop-color="#38BDF8"/>
    </linearGradient>
    <linearGradient id="nfBorder" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#A5B4FC" stop-opacity="0.75"/>
      <stop offset="100%" stop-color="#38BDF8" stop-opacity="0.35"/>
    </linearGradient>
  </defs>
  <rect x="48" y="48" width="928" height="928" rx="220" fill="url(#nfBg)"/>
  <rect x="48" y="48" width="928" height="928" rx="220" fill="url(#nfGlow)"/>
  <rect x="56" y="56" width="912" height="912" rx="212" fill="none" stroke="url(#nfBorder)" stroke-width="16"/>
  <!-- Bold White Download Arrow -->
  <polygon points="442,192 582,192 582,440 732,440 512,698 292,440 442,440" fill="#FFFFFF"/>
  <!-- Diagonal Cyan Lightning Bolt inside shaft -->
  <polygon points="542,212 456,376 518,376 476,520 572,342 510,342" fill="#22D3EE"/>
  <!-- Cyan Base Tray -->
  <rect x="272" y="746" width="480" height="78" rx="39" fill="url(#nfTray)"/>
</svg>
"""


def _lerp(a: float, b: float, t: float) -> int:
    return int(round(a + (b - a) * t))


def _render_master(size: int = 1024) -> Image.Image:
    # Render at 1024x1024 with smooth mathematical gradients and crisp polygons
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = img.load()

    pad = int(size * 48 / 1024)
    radius = int(size * 220 / 1024)
    badge_span = size - 2 * pad

    # 1. Rounded-squircle mask
    mask = Image.new("L", (size, size), 0)
    mdraw = ImageDraw.Draw(mask)
    mdraw.rounded_rectangle([pad, pad, size - pad, size - pad], radius=radius, fill=255)

    # 2. Rich diagonal gradient + top-left cyan radial glow
    bg = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bpx = bg.load()
    c1 = (67, 56, 202)    # #4338CA
    c2 = (91, 77, 245)    # #5B4DF5
    c3 = (124, 58, 237)   # #7C3AED
    glow_cx, glow_cy = size * 0.34, size * 0.22
    glow_r = size * 0.62

    for y in range(pad, size - pad):
        ny = (y - pad) / max(1, badge_span)
        for x in range(pad, size - pad):
            nx = (x - pad) / max(1, badge_span)
            t = 0.5 * (nx + ny)
            if t < 0.5:
                u = t * 2.0
                r = _lerp(c1[0], c2[0], u)
                g = _lerp(c1[1], c2[1], u)
                b = _lerp(c1[2], c2[2], u)
            else:
                u = (t - 0.5) * 2.0
                r = _lerp(c2[0], c3[0], u)
                g = _lerp(c2[1], c3[1], u)
                b = _lerp(c2[2], c3[2], u)

            dist = math.hypot(x - glow_cx, y - glow_cy)
            if dist < glow_r:
                gt = (1.0 - dist / glow_r) ** 1.8 * 0.34
                r = _lerp(r, 56, gt)
                g = _lerp(g, 189, gt)
                b = _lerp(b, 248, gt)

            bpx[x, y] = (r, g, b, 255)

    img.paste(bg, (0, 0), mask)

    # 3. Subtle inner rim highlight
    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(rim)
    rim_pad = pad + int(size * 8 / 1024)
    rim_rad = radius - int(size * 8 / 1024)
    rdraw.rounded_rectangle(
        [rim_pad, rim_pad, size - rim_pad, size - rim_pad],
        radius=rim_rad,
        outline=(165, 180, 252, 115),
        width=max(2, int(size * 14 / 1024)),
    )
    img = Image.alpha_composite(img, rim)

    # 4. Crisp Symmetrical Download Arrow + Inner Lightning Bolt + Cyan Tray (1024 space)
    s = size / 1024.0
    arrow_poly = [
        (438 * s, 188 * s),
        (586 * s, 188 * s),
        (586 * s, 438 * s),
        (736 * s, 438 * s),
        (512 * s, 700 * s),
        (288 * s, 438 * s),
        (438 * s, 438 * s),
    ]
    bolt_poly = [
        (542 * s, 212 * s),
        (456 * s, 376 * s),
        (518 * s, 376 * s),
        (476 * s, 520 * s),
        (572 * s, 342 * s),
        (510 * s, 342 * s),
    ]
    tray_box = [268 * s, 748 * s, 756 * s, 826 * s]
    tray_rad = 39 * s

    # Soft shadow under foreground mark
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    dy = 14 * s
    sdraw.polygon([(x, y + dy) for x, y in arrow_poly], fill=(12, 10, 38, 105))
    sdraw.rounded_rectangle(
        [tray_box[0], tray_box[1] + dy, tray_box[2], tray_box[3] + dy],
        radius=tray_rad,
        fill=(12, 10, 38, 105),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=14 * s))
    img = Image.alpha_composite(img, shadow)

    # Foreground White Download Arrow + Glowing Cyan Bolt & Tray
    fg = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    fdraw = ImageDraw.Draw(fg)
    fdraw.polygon(arrow_poly, fill=(255, 255, 255, 255))
    fdraw.polygon(bolt_poly, fill=(34, 211, 238, 255))  # #22D3EE electric cyan bolt inside arrow!

    # Electric Cyan Base Tray with horizontal gradient
    tray_mask = Image.new("L", (size, size), 0)
    tdraw = ImageDraw.Draw(tray_mask)
    tdraw.rounded_rectangle(tray_box, radius=tray_rad, fill=255)
    tray_grad = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    tpx = tray_grad.load()
    x0, x1 = int(tray_box[0]), int(tray_box[2])
    y0, y1 = int(tray_box[1]), int(tray_box[3])
    for x in range(x0, min(size, x1 + 1)):
        u = (x - x0) / max(1, (x1 - x0))
        tr = _lerp(34, 56, u)
        tg = _lerp(211, 189, u)
        tb = _lerp(238, 248, u)
        for y in range(y0, min(size, y1 + 1)):
            tpx[x, y] = (tr, tg, tb, 255)
    fg.paste(tray_grad, (0, 0), tray_mask)

    img = Image.alpha_composite(img, fg)
    return img


def main() -> None:
    DESKTOP_ASSETS.mkdir(parents=True, exist_ok=True)
    EXT_ICONS.mkdir(parents=True, exist_ok=True)

    master = _render_master(1024)

    # Save master & desktop PNGs
    master.resize((512, 512), Image.Resampling.LANCZOS).save(DESKTOP_ASSETS / "novafetch_512.png", "PNG")
    master.resize((256, 256), Image.Resampling.LANCZOS).save(DESKTOP_ASSETS / "novafetch.png", "PNG")
    master.resize((64, 64), Image.Resampling.LANCZOS).save(DESKTOP_ASSETS / "novafetch_64.png", "PNG")
    master.resize((32, 32), Image.Resampling.LANCZOS).save(DESKTOP_ASSETS / "novafetch_32.png", "PNG")

    # Save multi-resolution Windows ICO (taskbar, titlebar, explorer .exe)
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master.save(DESKTOP_ASSETS / "novafetch.ico", format="ICO", sizes=ico_sizes)

    # Save extension PNG icons
    for sz in (16, 48, 128):
        resized = master.resize((sz, sz), Image.Resampling.LANCZOS)
        resized.save(EXT_ICONS / f"icon{sz}.png", "PNG")

    # Save vector SVG for web/UI reference
    (DESKTOP_ASSETS / "novafetch.svg").write_text(SVG_CONTENT, encoding="utf-8")

    print("Generated NovaFetch logo assets:")
    for p in sorted(list(DESKTOP_ASSETS.glob("*")) + list(EXT_ICONS.glob("*"))):
        print(f"  - {p.relative_to(REPO_ROOT)} ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
