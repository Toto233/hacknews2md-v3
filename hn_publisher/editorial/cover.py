"""Pure 16:9->21:9 cover crop, 1:1 share preview, and built-in deterministic Pillow cover."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH = 900
HEIGHT = 383
PALETTES: tuple[tuple[str, str, str, str], ...] = (
    ("#102027", "#203A43", "#F2C94C", "#F9FAF7"),
    ("#1B263B", "#415A77", "#E0A458", "#F7F3E8"),
    ("#18230F", "#394D2F", "#D9A441", "#FFF8E7"),
    ("#261C2C", "#3E2C41", "#F7B267", "#FFF7F0"),
    ("#0F172A", "#1E3A5F", "#38BDF8", "#F8FAFC"),
)


def center_crop_21_9(cover_path: Path, output_path: Path | None = None) -> Path:
    """Pure center-crop to 21:9 PNG without drawing text or mutating the original image."""
    src = Path(cover_path)
    dst = Path(output_path) if output_path is not None else src.with_name(f"{src.stem}_21x9.png")
    if dst.resolve() == src.resolve():
        raise ValueError("output_path must differ from cover_path to preserve the original image")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        w, h = img.size
        target = 21 / 9
        cur = w / h
        if cur < target:
            nh = max(1, round(w * 9 / 21))
            top = (h - nh) // 2
            box = (0, top, w, top + nh)
        elif cur > target:
            nw = max(1, round(h * 21 / 9))
            left = (w - nw) // 2
            box = (left, 0, left + nw, h)
        else:
            box = (0, 0, w, h)
        img.crop(box).save(dst, format="PNG")
    return dst


def create_share_preview(cover_path: Path) -> Path:
    """Create a centered 1:1 square share preview crop."""
    src = Path(cover_path)
    dst = src.with_name(f"{src.stem}_share_1x1.png")
    with Image.open(src) as img:
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img.crop((left, top, left + side, top + side)).save(dst, format="PNG")
    return dst


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        r"C:\Windows\Fonts\msyhbd.ttc" if bold else r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arialbd.ttf" if bold else r"C:\Windows\Fonts\arial.ttf",
    )
    for path in candidates:
        if os.path.isfile(path):
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def generate_deterministic_cover(
    markdown_path: Path,
    *,
    output_path: Path | None = None,
    title_override: str | None = None,
) -> Path:
    """Generate a clean 900x383 deterministic fallback cover using Pillow (no scripts/ import)."""
    md_path = Path(markdown_path)
    text = md_path.read_text(encoding="utf-8")
    m_title = re.search(r"^##\s+\d+\.\s+(.+?)\s*$", text, re.MULTILINE)
    title = (title_override or (m_title.group(1) if m_title else "Hacker News 摘要")).strip()
    title = re.sub(r"\s+\([^)]+\)\s*$", "", title).strip() or "Hacker News 摘要"

    dst = Path(output_path) if output_path else md_path.with_name(f"{md_path.stem}_cover.png")
    dst.parent.mkdir(parents=True, exist_ok=True)

    bg_from, bg_to, accent, ink = PALETTES[int(hashlib.md5(title.encode("utf-8")).hexdigest(), 16) % len(PALETTES)]
    img = Image.new("RGB", (WIDTH, HEIGHT), bg_from)
    draw = ImageDraw.Draw(img)
    rgb_a = tuple(int(bg_from.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    rgb_b = tuple(int(bg_to.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    for y in range(HEIGHT):
        t = y / max(1, HEIGHT - 1)
        col = tuple(int(rgb_a[i] * (1 - t) + rgb_b[i] * t) for i in range(3))
        draw.line([(0, y), (WIDTH, y)], fill=col)

    draw.rounded_rectangle((56, 52, 128, 58), radius=3, fill=accent)
    draw.text((56, 76), "HACKNEWS DAILY", font=_load_font(18), fill=(255, 255, 255))
    draw.text((56, 130), title[:26], font=_load_font(48, bold=True), fill=ink)
    if len(title) > 26:
        draw.text((56, 198), title[26:52], font=_load_font(44, bold=True), fill=ink)
    draw.text((748, 300), "HN", font=_load_font(62, bold=True), fill=(255, 255, 255))
    img.save(dst, format="PNG", optimize=True)
    return dst
