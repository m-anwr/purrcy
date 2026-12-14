#!/usr/bin/env python3
"""Repeatable mascot sprite-sheet slicer & exporter for Purrcy.

Slices the 3x3 raw sprite grids in assets/mascot/raw/, removes the outer white
canvas via border-connected flood fill (preserving the cat's white fur inside
the dark outline and the soft mint backdrop), aligns each sprite on a uniform
square canvas, and exports WebP + PNG assets.
"""

from __future__ import annotations

import json
import shutil
from collections import deque
from pathlib import Path
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = REPO_ROOT / "assets" / "mascot" / "raw"
OUT_DIR = REPO_ROOT / "assets" / "mascot" / "exported"
WEB_ICONS_DIR = REPO_ROOT / "web-client" / "public" / "icons"

SHEETS = {
    "sheet1": RAW_DIR / "Gemini_Generated_Image (1).jpeg",
    "sheet2": RAW_DIR / "Gemini_Generated_Image (2).jpeg",
    "sheet3": RAW_DIR / "Gemini_Generated_Image (3).jpeg",
}
APP_ICON = RAW_DIR / "Gemini_Generated_Image.jpeg"

# Curated multi-frame pools for all 7 canonical Mascot States
SPRITE_MAP: dict[str, tuple[str, int, int, str]] = {
    # greeting (3 frames)
    "greeting": ("sheet3", 0, 1, "Friendly wave with raised paw"),
    "greeting-sparkle": ("sheet1", 1, 2, "Starry sparkling eyes, both paws up"),
    "greeting-happy": ("sheet1", 0, 0, "Happy closed-eyes smile with green accent lines"),
    # thinking (3 frames)
    "thinking": ("sheet1", 0, 1, "Head tilted, paw on chin"),
    "thinking-reading": ("sheet3", 1, 0, "Round reading glasses peering at laptop"),
    "thinking-curious": ("sheet3", 1, 1, "Peeking curiously over laptop screen"),
    # executing (2 frames)
    "executing": ("sheet1", 0, 2, "Focused typing on paw-print laptop"),
    "executing-notes": ("sheet2", 0, 1, "Writing notes on clipboard"),
    # alert (2 frames)
    "alert": ("sheet1", 1, 0, "Wide eyes, upright ears, green exclamation mark"),
    "alert-bell": ("sheet3", 2, 1, "Ringing service bell next to laptop"),
    # completed (2 frames)
    "completed": ("sheet1", 2, 2, "Thumbs-up gesture with green checkmark"),
    "completed-cheer": ("sheet3", 2, 2, "Cheering with both paws up and green sparkles"),
    # dozing (2 frames)
    "dozing": ("sheet3", 0, 0, "Resting head on paw next to laptop with zZz"),
    "dozing-tired": ("sheet1", 2, 0, "Droopy tired eyes with zZz"),
    # embarrassed (2 frames)
    "embarrassed": ("sheet2", 1, 2, "Dizzy spiral eyes, sweat drop, flying papers"),
    "embarrassed-shocked": ("sheet2", 0, 2, "Shocked expression with sweat drop"),
}


def flood_fill_white_bg(img: Image.Image, threshold: int = 245) -> Image.Image:
    """Make border-connected near-white background transparent with soft edge."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    px = rgba.load()

    def is_bg(r: int, g: int, b: int) -> bool:
        return r >= threshold and g >= threshold and b >= threshold

    visited = bytearray(w * h)
    q: deque[tuple[int, int]] = deque()

    for x in range(w):
        for y in (0, h - 1):
            r, g, b, _ = px[x, y]
            if is_bg(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            r, g, b, _ = px[x, y]
            if is_bg(r, g, b):
                idx = y * w + x
                if not visited[idx]:
                    visited[idx] = 1
                    q.append((x, y))

    while q:
        x, y = q.popleft()
        px[x, y] = (255, 255, 255, 0)
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not visited[idx]:
                    r, g, b, _ = px[nx, ny]
                    if is_bg(r, g, b):
                        visited[idx] = 1
                        q.append((nx, ny))

    # Soften 1px anti-aliased white halo pixels adjacent to transparent background
    for y in range(1, h - 1):
        for x in range(1, w - 1):
            r, g, b, a = px[x, y]
            if a == 0:
                continue
            # Check if adjacent to a transparent pixel
            if (
                px[x - 1, y][3] == 0
                or px[x + 1, y][3] == 0
                or px[x, y - 1][3] == 0
                or px[x, y + 1][3] == 0
            ):
                lum = (r + g + b) // 3
                if lum > 225:
                    new_a = max(0, min(255, int((255 - lum) * 8)))
                    px[x, y] = (r, g, b, new_a)

    return rgba


def slice_and_normalize(
    sheet: Image.Image, row: int, col: int, out_size: int = 512, margin_ratio: float = 0.06
) -> Image.Image:
    w, h = sheet.size
    cw, ch = w / 3.0, h / 3.0
    box = (int(round(col * cw)), int(round(row * ch)), int(round((col + 1) * cw)), int(round((row + 1) * ch)))
    cell = sheet.crop(box)
    rgba = flood_fill_white_bg(cell)

    bbox = rgba.getbbox()
    if bbox is None:
        return Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))

    cropped = rgba.crop(bbox)
    bw, bh = cropped.size
    inner = int(out_size * (1.0 - 2 * margin_ratio))
    scale = min(inner / bw, inner / bh)
    nw, nh = max(1, int(round(bw * scale))), max(1, int(round(bh * scale)))
    resized = cropped.resize((nw, nh), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    # Horizontally centered, bottom-aligned to keep the laptop desk baseline steady
    offset_x = (out_size - nw) // 2
    offset_y = out_size - int(out_size * margin_ratio) - nh
    canvas.paste(resized, (offset_x, offset_y), resized)
    return canvas


def remove_accent_dashes(img: Image.Image) -> Image.Image:
    """Erase the 3 green accent dashes in the top-right corner via Coons-patch fill."""
    rgb = img.convert("RGB").copy()
    w, h = rgb.size
    # Dash region in normalized coordinates relative to the 2048x2048 raw icon
    x0 = int(round(1550 / 2048 * w))
    y0 = int(round(236 / 2048 * h))
    x1 = int(round(1868 / 2048 * w))
    y1 = int(round(580 / 2048 * h))

    px = rgb.load()
    tl = px[x0, y0]
    tr = px[x1, y0]
    bl = px[x0, y1]
    br = px[x1, y1]
    dx = max(1, x1 - x0)
    dy = max(1, y1 - y0)

    for y in range(y0 + 1, y1):
        v = (y - y0) / dy
        left = px[x0, y]
        right = px[x1, y]
        for x in range(x0 + 1, x1):
            u = (x - x0) / dx
            top = px[x, y0]
            bottom = px[x, y1]
            c = []
            for ch in range(3):
                val = (
                    (1.0 - u) * left[ch]
                    + u * right[ch]
                    + (1.0 - v) * top[ch]
                    + v * bottom[ch]
                    - (
                        (1.0 - u) * (1.0 - v) * tl[ch]
                        + u * (1.0 - v) * tr[ch]
                        + (1.0 - u) * v * bl[ch]
                        + u * v * br[ch]
                    )
                )
                c.append(max(0, min(255, int(round(val)))))
            px[x, y] = (c[0], c[1], c[2])

    return rgb


def crop_app_icon(img: Image.Image, target_fill: float, vertical_bias: float = 0.0) -> Image.Image:
    """Crop tightly around the cat mascot so it fills `target_fill` of the square icon."""
    rgb = img.convert("RGB")
    w, h = rgb.size
    px = rgb.load()

    min_x, min_y = w, h
    max_x, max_y = 0, 0
    for y in range(0, h, 2):
        for x in range(0, w, 2):
            r, g, b = px[x, y]
            if r < 80 and g < 80 and b < 90:
                if x < min_x:
                    min_x = x
                if x > max_x:
                    max_x = x
                if y < min_y:
                    min_y = y
                if y > max_y:
                    max_y = y

    cat_size = max(max_x - min_x, max_y - min_y)
    crop_size = min(w, h, int(round(cat_size / target_fill)))

    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0 + vertical_bias * crop_size

    left = int(round(cx - crop_size / 2.0))
    top = int(round(cy - crop_size / 2.0))
    left = max(0, min(w - crop_size, left))
    top = max(0, min(h - crop_size, top))

    return rgb.crop((left, top, left + crop_size, top + crop_size)).convert("RGBA")


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    loaded = {k: Image.open(p) for k, p in SHEETS.items()}

    manifest: dict[str, dict[str, object]] = {"states": {}, "alternates": {}, "icon": {}}

    for name, (sheet_key, row, col, desc) in SPRITE_MAP.items():
        img512 = slice_and_normalize(loaded[sheet_key], row, col, out_size=512)
        img256 = img512.resize((256, 256), Image.Resampling.LANCZOS)

        webp_path = OUT_DIR / f"{name}.webp"
        png_path = OUT_DIR / f"{name}.png"
        img256.save(webp_path, format="WEBP", quality=90, method=6)
        img512.save(png_path, format="PNG", optimize=True)

        bucket = "alternates" if "-" in name else "states"
        manifest[bucket][name] = {
            "source": SHEETS[sheet_key].name,
            "grid": [row, col],
            "description": desc,
            "webp": webp_path.name,
            "png": png_path.name,
        }

    # Export app icons (remove top-right 3-dash accent and scale mascot prominently)
    cleaned_icon = remove_accent_dashes(Image.open(APP_ICON))
    standard_icon = crop_app_icon(cleaned_icon, target_fill=0.87)
    maskable_icon = crop_app_icon(cleaned_icon, target_fill=0.74, vertical_bias=-0.008)

    icon_files: list[str] = []
    for sz in (512, 192, 64):
        fname = f"app-icon-{sz}.png"
        standard_icon.resize((sz, sz), Image.Resampling.LANCZOS).save(
            OUT_DIR / fname, format="PNG", optimize=True
        )
        icon_files.append(fname)

    apple_fname = "apple-touch-icon.png"
    standard_icon.resize((180, 180), Image.Resampling.LANCZOS).save(
        OUT_DIR / apple_fname, format="PNG", optimize=True
    )
    icon_files.append(apple_fname)

    for sz in (512, 192):
        fname = f"app-icon-maskable-{sz}.png"
        maskable_icon.resize((sz, sz), Image.Resampling.LANCZOS).save(
            OUT_DIR / fname, format="PNG", optimize=True
        )
        icon_files.append(fname)

    webp_fname = "app-icon.webp"
    standard_icon.resize((256, 256), Image.Resampling.LANCZOS).save(
        OUT_DIR / webp_fname, format="WEBP", quality=92, method=6
    )
    icon_files.append(webp_fname)

    if WEB_ICONS_DIR.exists():
        for fname in icon_files:
            shutil.copy2(OUT_DIR / fname, WEB_ICONS_DIR / fname)

    manifest["icon"] = {
        "source": APP_ICON.name,
        "files": icon_files,
    }

    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Exported {len(SPRITE_MAP)} sprites + {len(icon_files)} app icons to {OUT_DIR}")


if __name__ == "__main__":
    main()
