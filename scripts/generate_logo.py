#!/usr/bin/env python3
"""
NovaFetch v2.0 Liquid Glass Brand Logo Generator
================================================
Generates smoked-obsidian + pearl-white Liquid Glass vector SVG, supersampled
RGBA PNGs, and multi-resolution Windows .ico across:
  - assets/
  - novafetch-tauri/src-tauri/icons/ & novafetch-tauri/public/logo.png
  - novafetch-extension/icons/
"""

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

REPO_ROOT = Path(__file__).resolve().parent.parent
BRAND_ASSETS = REPO_ROOT / "assets"
TAURI_ICONS = REPO_ROOT / "novafetch-tauri" / "src-tauri" / "icons"
TAURI_PUBLIC = REPO_ROOT / "novafetch-tauri" / "public"
EXT_ICONS = REPO_ROOT / "novafetch-extension" / "icons"

SVG_CONTENT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
  <defs>
    <linearGradient id="obsidian" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1A1D24"/>
      <stop offset="52%" stop-color="#0B0D11"/>
      <stop offset="100%" stop-color="#050608"/>
    </linearGradient>
    <radialGradient id="pearlGlow" cx="30%" cy="18%" r="68%">
      <stop offset="0%" stop-color="#E6EBF5" stop-opacity="0.28"/>
      <stop offset="55%" stop-color="#A8B2C4" stop-opacity="0.06"/>
      <stop offset="100%" stop-color="#000000" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="glassRim" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#FFFFFF" stop-opacity="0.52"/>
      <stop offset="45%" stop-color="#FFFFFF" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#FFFFFF" stop-opacity="0.06"/>
    </linearGradient>
    <linearGradient id="pearlMark" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#FFFFFF"/>
      <stop offset="100%" stop-color="#D4D9E2"/>
    </linearGradient>
  </defs>
  <rect x="44" y="44" width="936" height="936" rx="224" fill="url(#obsidian)"/>
  <rect x="44" y="44" width="936" height="936" rx="224" fill="url(#pearlGlow)"/>
  <rect x="52" y="52" width="920" height="920" rx="216" fill="none" stroke="url(#glassRim)" stroke-width="14"/>
  <!-- Subtle concentric orbital ring echoing the Liquid Glass radar -->
  <circle cx="512" cy="512" r="326" fill="none" stroke="#FFFFFF" stroke-opacity="0.08" stroke-width="8"/>
  <!-- Pearl-White Download Arrow -->
  <polygon points="444,200 580,200 580,444 726,444 512,692 298,444 444,444" fill="url(#pearlMark)"/>
  <!-- Smoked Obsidian Diagonal Cut -->
  <polygon points="540,224 456,384 516,384 478,518 570,348 508,348" fill="#0B0D11"/>
  <!-- Frosted Pearl Base Capsule -->
  <rect x="284" y="746" width="456" height="68" rx="34" fill="url(#pearlMark)"/>
</svg>
"""


def _lerp(a: float, b: float, t: float) -> int:
    return int(round(a + (b - a) * t))


def _render_master(size: int = 1024) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    pad = int(size * 44 / 1024)
    radius = int(size * 224 / 1024)
    span = max(1, size - 2 * pad)

    # Squircle mask
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [pad, pad, size - pad, size - pad], radius=radius, fill=255
    )

    # Smoked obsidian base + top-left diffused pearl glow
    bg = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bpx = bg.load()
    c1 = (26, 29, 36)   # #1A1D24
    c2 = (11, 13, 17)   # #0B0D11
    c3 = (5, 6, 8)      # #050608
    glow_cx, glow_cy = size * 0.30, size * 0.18
    glow_r = size * 0.68

    for y in range(pad, size - pad):
        ny = (y - pad) / span
        for x in range(pad, size - pad):
            nx = (x - pad) / span
            t = 0.5 * (nx + ny)
            if t < 0.52:
                u = t / 0.52
                r, g, b = _lerp(c1[0], c2[0], u), _lerp(c1[1], c2[1], u), _lerp(c1[2], c2[2], u)
            else:
                u = (t - 0.52) / 0.48
                r, g, b = _lerp(c2[0], c3[0], u), _lerp(c2[1], c3[1], u), _lerp(c2[2], c3[2], u)

            dist = math.hypot(x - glow_cx, y - glow_cy)
            if dist < glow_r:
                gt = ((1.0 - dist / glow_r) ** 1.9) * 0.28
                r = _lerp(r, 232, gt)
                g = _lerp(g, 238, gt)
                b = _lerp(b, 248, gt)

            bpx[x, y] = (r, g, b, 255)

    img.paste(bg, (0, 0), mask)

    # Diagonal glass specular rim highlight
    rim = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rdraw = ImageDraw.Draw(rim)
    rp = pad + int(size * 8 / 1024)
    rr = radius - int(size * 8 / 1024)
    rw = max(2, int(size * 14 / 1024))
    rdraw.rounded_rectangle([rp, rp, size - rp, size - rp], radius=rr, outline=(255, 255, 255, 22), width=rw)
    # Bright top-left glass catchlight overlay masked to the rim
    rim_alpha = rim.getchannel("A")
    sheen = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    spx = sheen.load()
    for y in range(pad, size - pad):
        for x in range(pad, size - pad):
            a_base = rim_alpha.getpixel((x, y))
            if a_base:
                diag = max(0.0, 1.0 - ((x - pad) + (y - pad)) / (span * 1.45))
                alpha = int(min(255, 18 + (diag ** 1.6) * 140))
                spx[x, y] = (248, 250, 255, alpha)
    img = Image.alpha_composite(img, sheen)

    # Top frosted glass dome reflection (subtle horizon sheen)
    dome = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ddraw = ImageDraw.Draw(dome)
    ddraw.ellipse(
        [-size * 0.15, -size * 0.35, size * 1.15, size * 0.50],
        fill=(255, 255, 255, 16),
    )
    dome = dome.filter(ImageFilter.GaussianBlur(radius=size * 0.03))
    dome_masked = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    dome_masked.paste(dome, (0, 0), mask)
    img = Image.alpha_composite(img, dome_masked)

    # Whisper-faint concentric orbital ring
    s = size / 1024.0
    ring = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rad = 326 * s
    ImageDraw.Draw(ring).ellipse(
        [512 * s - rad, 512 * s - rad, 512 * s + rad, 512 * s + rad],
        outline=(255, 255, 255, 22),
        width=max(2, int(8 * s)),
    )
    img = Image.alpha_composite(img, ring)

    # Crisp Download Arrow + Smoked Cut + Frosted Pearl Capsule
    arrow_poly = [
        (444 * s, 200 * s),
        (580 * s, 200 * s),
        (580 * s, 444 * s),
        (726 * s, 444 * s),
        (512 * s, 692 * s),
        (298 * s, 444 * s),
        (444 * s, 444 * s),
    ]
    bolt_poly = [
        (540 * s, 224 * s),
        (456 * s, 384 * s),
        (516 * s, 384 * s),
        (478 * s, 518 * s),
        (570 * s, 348 * s),
        (508 * s, 348 * s),
    ]
    tray_box = [284 * s, 746 * s, 740 * s, 814 * s]
    tray_rad = 34 * s

    # Soft ambient drop shadow beneath mark
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    dy = 16 * s
    sdraw.polygon([(x, y + dy) for x, y in arrow_poly], fill=(0, 0, 0, 145))
    sdraw.rounded_rectangle(
        [tray_box[0], tray_box[1] + dy, tray_box[2], tray_box[3] + dy],
        radius=tray_rad,
        fill=(0, 0, 0, 145),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=18 * s))
    img = Image.alpha_composite(img, shadow)

    # Pearl-white foreground with subtle vertical silver gradient
    fg_mask = Image.new("L", (size, size), 0)
    fmd = ImageDraw.Draw(fg_mask)
    fmd.polygon(arrow_poly, fill=255)
    fmd.polygon(bolt_poly, fill=0)
    fmd.rounded_rectangle(tray_box, radius=tray_rad, fill=255)

    pearl = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ppx = pearl.load()
    y_top, y_bot = int(200 * s), int(814 * s)
    for y in range(y_top, min(size, y_bot + 1)):
        u = (y - y_top) / max(1, (y_bot - y_top))
        r = _lerp(255, 206, u)
        g = _lerp(255, 212, u)
        b = _lerp(255, 224, u)
        for x in range(int(270 * s), int(755 * s)):
            ppx[x, y] = (r, g, b, 255)

    img.paste(pearl, (0, 0), fg_mask)
    return img


def main() -> None:
    for d in (BRAND_ASSETS, TAURI_ICONS, TAURI_PUBLIC, EXT_ICONS):
        d.mkdir(parents=True, exist_ok=True)

    master = _render_master(1024)

    # Canonical brand assets
    master.resize((512, 512), Image.Resampling.LANCZOS).save(BRAND_ASSETS / "novafetch_512.png", "PNG")
    master.resize((256, 256), Image.Resampling.LANCZOS).save(BRAND_ASSETS / "novafetch.png", "PNG")
    master.resize((64, 64), Image.Resampling.LANCZOS).save(BRAND_ASSETS / "novafetch_64.png", "PNG")
    master.resize((32, 32), Image.Resampling.LANCZOS).save(BRAND_ASSETS / "novafetch_32.png", "PNG")
    ico_sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    master.save(BRAND_ASSETS / "novafetch.ico", format="ICO", sizes=ico_sizes)
    (BRAND_ASSETS / "novafetch.svg").write_text(SVG_CONTENT, encoding="utf-8")

    # Tauri v2 icons & web logo
    master.resize((512, 512), Image.Resampling.LANCZOS).save(TAURI_ICONS / "icon.png", "PNG")
    master.resize((128, 128), Image.Resampling.LANCZOS).save(TAURI_ICONS / "128x128.png", "PNG")
    master.resize((64, 64), Image.Resampling.LANCZOS).save(TAURI_ICONS / "64x64.png", "PNG")
    master.resize((32, 32), Image.Resampling.LANCZOS).save(TAURI_ICONS / "32x32.png", "PNG")
    master.save(TAURI_ICONS / "icon.ico", format="ICO", sizes=ico_sizes)
    master.resize((128, 128), Image.Resampling.LANCZOS).save(TAURI_PUBLIC / "logo.png", "PNG")

    # Browser extension icons
    for sz in (16, 48, 128):
        master.resize((sz, sz), Image.Resampling.LANCZOS).save(EXT_ICONS / f"icon{sz}.png", "PNG")

    print("Generated unified Liquid Glass logo assets across brand, Tauri, and extension.")


if __name__ == "__main__":
    main()
