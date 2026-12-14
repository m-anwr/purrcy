#!/usr/bin/env python3
"""Repeatable mascot sprite-sheet slicer & exporter for Purrcy.

Slices the 3x3 raw sprite grids in assets/mascot/raw/, removes the outer white
canvas via border-connected flood fill (preserving the cat's white fur inside
the dark outline and the soft mint backdrop), aligns each sprite on a uniform
square canvas, and exports WebP + PNG assets.
"""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = REPO_ROOT / "assets" / "mascot" / "raw"
OUT_DIR = REPO_ROOT / "assets" / "mascot" / "exported"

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

    # Export app icons
    icon_img = Image.open(APP_ICON).convert("RGBA")
    for sz in (512, 192, 64):
        resized = icon_img.resize((sz, sz), Image.Resampling.LANCZOS)
        resized.save(OUT_DIR / f"app-icon-{sz}.png", format="PNG", optimize=True)
    icon_img.resize((256, 256), Image.Resampling.LANCZOS).save(
        OUT_DIR / "app-icon.webp", format="WEBP", quality=92, method=6
    )
    manifest["icon"] = {
        "source": APP_ICON.name,
        "files": ["app-icon-512.png", "app-icon-192.png", "app-icon-64.png", "app-icon.webp"],
    }

    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Exported {len(SPRITE_MAP)} sprites + app icons to {OUT_DIR}")


if __name__ == "__main__":
    main()
