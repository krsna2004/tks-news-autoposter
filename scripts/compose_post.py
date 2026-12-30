#!/usr/bin/env python3
"""Deterministic 4:5 (1080x1350) branded Instagram post compositor for TKS News.

Mirrors the official visual tokens from krsna2004/The-Kisan-Store-News/site/style.css:
  - Colors: #c92a2a -> #b91c1c (brand red), #ffd43b / #facc15 (gold),
    #101012 (dark surface), #f5f5f7 (light surface), #1d1d1f (ink)
  - Section accents: india (#1b4fa8), business (#0a6b46), technology (#0b6878),
    sports (#ad4300), entertainment (#7d2b86), viral (#b3245a), special (#b91c1c)
  - Mark: asymmetric rounded TKS pill with bottom gold stripe + bold 'News' wordmark
  - Footer: TKS News  •  Trusted Updates by The Kisan Store |
            news.thekisanstore.in  •  @tksnews786  •  Hindi & English

All text, brand marks, and contact details are overlaid deterministically via Pillow so
backgrounds never misspell handles, URLs, or publication names.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1350
TARGET_MAX_JPEG_BYTES = int(7.5 * 1024 * 1024)
MAX_IMAGE_BYTES = 8 * 1024 * 1024

BRAND_NAME = "TKS News"
BRAND_SHORT = "TKS"
BRAND_SUFFIX = "News"
BRAND_HANDLE = "@tksnews786"
BRAND_WEBSITE = "news.thekisanstore.in"
PARENT_BRAND = "The Kisan Store"

RED_TOP = (201, 42, 42)     # #c92a2a
RED = (185, 28, 28)         # #b91c1c
GOLD = (255, 212, 59)       # #ffd43b
GOLD_PILL = (250, 204, 21)  # #facc15
DARK_BG = (16, 16, 18)      # #101012
DARK_OUTLINE = (44, 44, 50)
INK = (20, 20, 20)          # #141414
INK_TEXT = (29, 29, 31)     # #1d1d1f
INK_SUB = (66, 66, 69)      # #424245
LIGHT_BG = (245, 245, 247)  # #f5f5f7
LINE_LIGHT = (210, 210, 215)  # #d2d2d7
MUTED_DARK = (212, 212, 216)  # #d4d4d8
MUTED_CUE_DARK = (161, 161, 166)  # #a1a1a6
MUTED_CUE_LIGHT = (110, 110, 115)  # #6e6e73
WHITE = (255, 255, 255)

SECTION_COLORS: dict[str, tuple[int, int, int]] = {
    "india": (27, 79, 168),          # #1b4fa8
    "business": (10, 107, 70),       # #0a6b46
    "technology": (11, 104, 120),    # #0b6878
    "sports": (173, 67, 0),          # #ad4300
    "entertainment": (125, 43, 134), # #7d2b86
    "viral": (179, 36, 90),          # #b3245a
    "special": (185, 28, 28),        # #b91c1c
}

SUPPORTED_STYLES = ("news_dark", "news_light", "hero")

FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
)
FONT_CANDIDATES_REGULAR = (
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
)


def _section_color(section: str) -> tuple[int, int, int]:
    return SECTION_COLORS.get(section.strip().lower(), RED)


def _load_font(candidates: tuple[str, ...], size: int) -> Any:
    for font_path in candidates:
        if Path(font_path).is_file():
            return ImageFont.truetype(font_path, size=size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _measure_text(draw: ImageDraw.ImageDraw, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: Any,
    max_width: int,
    max_lines: int | None = None,
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if _measure_text(draw, candidate, font)[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
            if max_lines is not None and len(lines) >= max_lines:
                break

    if max_lines is None or len(lines) < max_lines:
        lines.append(current)

    if max_lines is not None and len(lines) == max_lines:
        used_count = len(" ".join(lines).split())
        if used_count < len(words):
            last = lines[-1].rstrip(".,;:—- ")
            while last and _measure_text(draw, last + "…", font)[0] > max_width:
                if " " in last:
                    last = last.rsplit(" ", 1)[0].rstrip(".,;:—- ")
                else:
                    last = last[:-1]
            lines[-1] = f"{last}…" if last else "…"
    return lines


def _asymmetric_pill_mask(width: int, height: int) -> Image.Image:
    """Create the asymmetric TKS rounded-pill alpha mask matching site/style.css."""
    # border-radius: 10px 10px 10px 4px relative to 34px height
    r_lg = int(round(height * (10 / 34)))
    r_sm = int(round(height * (4 / 34)))

    mask = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(mask)

    draw.rectangle([r_lg, 0, width - r_lg, height], fill=255)
    draw.rectangle([0, r_lg, width, height - r_lg], fill=255)
    draw.rectangle([0, height - r_lg, r_lg, height - r_sm], fill=255)
    draw.rectangle([r_sm, height - r_lg, r_lg, height], fill=255)

    draw.ellipse([0, 0, 2 * r_lg, 2 * r_lg], fill=255)
    draw.ellipse([width - 2 * r_lg, 0, width, 2 * r_lg], fill=255)
    draw.ellipse([width - 2 * r_lg, height - 2 * r_lg, width, height], fill=255)
    draw.ellipse([0, height - 2 * r_sm, 2 * r_sm, height], fill=255)
    return mask


def draw_tks_brand_mark(height: int = 60) -> Image.Image:
    """Render the asymmetric red/gold TKS brand tile as an anti-aliased RGBA image."""
    scale = 4
    h = height * scale
    w = int(round(height * 1.52)) * scale
    tile = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)

    # Vertical gradient #c92a2a -> #b91c1c over top 60%, solid #b91c1c below
    grad_end = int(h * 0.60)
    for y in range(h):
        t = min(1.0, y / max(1, grad_end))
        r = int(round(RED_TOP[0] + (RED[0] - RED_TOP[0]) * t))
        g = int(round(RED_TOP[1] + (RED[1] - RED_TOP[1]) * t))
        b = int(round(RED_TOP[2] + (RED[2] - RED_TOP[2]) * t))
        draw.line([(0, y), (w, y)], fill=(r, g, b, 255))

    # Bottom gold stripe (~12% of height)
    stripe_h = max(1, int(round(h * 0.12)))
    stripe_y = h - stripe_h
    draw.rectangle([0, stripe_y, w, h], fill=(*GOLD, 255))

    # Bold centered white TKS letters
    font = _load_font(FONT_CANDIDATES_BOLD, int(round(h * 0.44)))
    bbox = draw.textbbox((0, 0), BRAND_SHORT, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (w - tw) // 2 - bbox[0]
    ty = (stripe_y - th) // 2 - bbox[1]
    draw.text((tx, ty), BRAND_SHORT, font=font, fill=(*WHITE, 255))

    mask = _asymmetric_pill_mask(w, h)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(tile, (0, 0), mask=mask)
    return out.resize((int(round(height * 1.52)), height), Image.Resampling.LANCZOS)


def _convert_to_rgb(im: Image.Image) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, WHITE)
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return im.convert("RGB")


def _smart_cover(src_path: Path, target_w: int, target_h: int) -> Image.Image:
    with Image.open(src_path) as raw:
        im = ImageOps.exif_transpose(raw)
        rgb = _convert_to_rgb(im)
        return ImageOps.fit(
            rgb,
            (target_w, target_h),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )


def _make_radial_backdrop(
    width: int,
    height: int,
    accent: tuple[int, int, int] = (150, 26, 26),
) -> Image.Image:
    """Sleek dark charcoal radial backdrop tinted gently with the section/brand accent."""
    small_w, small_h = 270, 338
    img = Image.new("RGB", (small_w, small_h), INK)
    px = img.load()
    cx, cy = small_w * 0.52, small_h * 0.36
    max_d = (small_w * 0.85) ** 2
    for y in range(small_h):
        for x in range(small_w):
            d2 = (x - cx) ** 2 + (y - cy) ** 2
            t = max(0.0, min(1.0, 1.0 - d2 / max_d))
            glow = t ** 1.7
            r = int(round(18 + (accent[0] - 18) * glow * 0.72))
            g = int(round(18 + (accent[1] - 18) * glow * 0.72))
            b = int(round(20 + (accent[2] - 20) * glow * 0.72))
            px[x, y] = (r, g, b)
    return img.resize((width, height), Image.Resampling.BICUBIC)


def _apply_vertical_scrim(
    canvas: Image.Image,
    y_start: int,
    y_end: int,
    alpha_start: int,
    alpha_end: int,
    color: tuple[int, int, int] = (12, 12, 14),
) -> Image.Image:
    height = max(1, y_end - y_start)
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    for i in range(height):
        t = i / max(1, height - 1)
        eased = t * t * (3 - 2 * t)
        alpha = int(round(alpha_start + (alpha_end - alpha_start) * eased))
        y = y_start + i
        draw.line([(0, y), (canvas.width, y)], fill=(*color, alpha))
    return Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")


def _draw_top_accent_bar(canvas: Image.Image, height: int = 8) -> None:
    draw = ImageDraw.Draw(canvas)
    draw.rectangle([0, 0, CANVAS_WIDTH, height], fill=RED_TOP)
    draw.rectangle([0, 0, int(CANVAS_WIDTH * 0.28), height], fill=GOLD)


def _draw_footer_bar(canvas: Image.Image) -> int:
    """Draw the fixed official bottom TKS News strip and return its top y coordinate."""
    footer_h = 108
    footer_y = CANVAS_HEIGHT - footer_h
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([0, footer_y, CANVAS_WIDTH, CANVAS_HEIGHT], fill=INK)
    draw.rectangle([0, footer_y, CANVAS_WIDTH, footer_y + 5], fill=RED_TOP)
    draw.rectangle([0, footer_y, int(CANVAS_WIDTH * 0.28), footer_y + 5], fill=GOLD)

    line1_font = _load_font(FONT_CANDIDATES_REGULAR, 22)
    contact_font = _load_font(FONT_CANDIDATES_BOLD, 25)

    line1 = f"{BRAND_NAME}  •  Trusted Updates by {PARENT_BRAND}"
    w1, h1 = _measure_text(draw, line1, line1_font)
    draw.text(
        ((CANVAS_WIDTH - w1) // 2, footer_y + 21),
        line1,
        font=line1_font,
        fill=MUTED_DARK,
    )

    segments = [
        (BRAND_WEBSITE, GOLD),
        ("   •   ", (140, 140, 148)),
        (BRAND_HANDLE, WHITE),
        ("   •   ", (140, 140, 148)),
        ("Hindi & English", GOLD),
    ]
    total_w = sum(_measure_text(draw, txt, contact_font)[0] for txt, _ in segments)
    cx = (CANVAS_WIDTH - total_w) // 2
    cy = footer_y + 21 + h1 + 14
    for txt, color in segments:
        draw.text((cx, cy), txt, font=contact_font, fill=color)
        cx += _measure_text(draw, txt, contact_font)[0]

    return footer_y


def _draw_top_brand_header(
    canvas: Image.Image,
    category: str,
    *,
    section: str = "",
    theme: str = "dark",
    margin_x: int = 56,
    top_y: int = 36,
) -> int:
    """Draw TKS tile + 'News' wordmark + section-colored pill; return bottom y."""
    mark_h = 60
    mark = draw_tks_brand_mark(mark_h)
    canvas.paste(mark, (margin_x, top_y), mask=mark)

    draw = ImageDraw.Draw(canvas)
    word_font = _load_font(FONT_CANDIDATES_BOLD, 34)
    word_color = WHITE if theme == "dark" else INK_TEXT
    bbox = draw.textbbox((0, 0), BRAND_SUFFIX, font=word_font)
    wh = bbox[3] - bbox[1]
    draw.text(
        (margin_x + mark.width + 14, top_y + (mark_h - wh) // 2 - bbox[1]),
        BRAND_SUFFIX,
        font=word_font,
        fill=word_color,
    )

    pill_label = (category.strip() or section.strip()).upper()
    if pill_label:
        cat_font = _load_font(FONT_CANDIDATES_BOLD, 20)
        max_pill_w = 360
        lines = _wrap_text(draw, pill_label, cat_font, max_pill_w - 40, max_lines=1)
        cat_text = lines[0] if lines else pill_label
        cb = draw.textbbox((0, 0), cat_text, font=cat_font)
        cw = cb[2] - cb[0]
        ch = cb[3] - cb[1]
        pad_x, pad_y = 22, 11
        pill_w = cw + pad_x * 2
        pill_h = ch + pad_y * 2
        px2 = CANVAS_WIDTH - margin_x
        px1 = px2 - pill_w
        py1 = top_y + (mark_h - pill_h) // 2
        py2 = py1 + pill_h
        sec_rgb = _section_color(section)

        draw.rounded_rectangle(
            [px1, py1, px2, py2],
            radius=pill_h // 2,
            fill=sec_rgb,
        )
        draw.text(
            (px1 + pad_x - cb[0], py1 + pad_y - cb[1]),
            cat_text,
            font=cat_font,
            fill=WHITE,
        )

    return top_y + mark_h


def _fit_headline(
    draw: ImageDraw.ImageDraw,
    headline: str,
    max_width: int,
    max_lines: int = 3,
    sizes: tuple[int, ...] = (56, 50, 46, 42, 38),
) -> tuple[Any, list[str], int]:
    chosen_font = _load_font(FONT_CANDIDATES_BOLD, sizes[-1])
    chosen_lines: list[str] = []
    chosen_step = 48
    for size in sizes:
        font = _load_font(FONT_CANDIDATES_BOLD, size)
        words = headline.split()
        lines = _wrap_text(draw, headline, font, max_width, max_lines=None)
        _, sample_h = _measure_text(draw, "Ag", font)
        step = int(round(sample_h * 1.24))
        chosen_font, chosen_lines, chosen_step = font, lines[:max_lines], step
        if len(lines) <= max_lines and words:
            break
    else:
        chosen_lines = _wrap_text(draw, headline, chosen_font, max_width, max_lines=max_lines)
    return chosen_font, chosen_lines, chosen_step


def _draw_cta_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    badge_text: str,
    max_width: int,
) -> int:
    cleaned = badge_text.strip().upper()
    if not cleaned:
        return y
    badge_font = _load_font(FONT_CANDIDATES_BOLD, 19)
    label = (_wrap_text(draw, cleaned, badge_font, max_width - 36, max_lines=1) or [cleaned])[0]
    bb = draw.textbbox((0, 0), label, font=badge_font)
    bw = bb[2] - bb[0]
    bh = bb[3] - bb[1]
    pad_x, pad_y = 18, 9
    pill_h = bh + pad_y * 2
    draw.rounded_rectangle(
        [x, y, x + bw + pad_x * 2, y + pill_h],
        radius=pill_h // 2,
        fill=GOLD_PILL,
    )
    draw.text((x + pad_x - bb[0], y + pad_y - bb[1]), label, font=badge_font, fill=INK)
    return y + pill_h + 22


def _compose_news_card(
    headline: str,
    *,
    subheadline: str,
    category: str,
    section: str,
    background_path: Path | None,
    cta_badge: str,
    theme: str,
) -> Image.Image:
    is_dark = theme == "dark"
    bg_color = DARK_BG if is_dark else LIGHT_BG
    headline_color = WHITE if is_dark else INK_TEXT
    sub_color = MUTED_DARK if is_dark else INK_SUB
    cue_color = MUTED_CUE_DARK if is_dark else MUTED_CUE_LIGHT
    frame_outline = DARK_OUTLINE if is_dark else LINE_LIGHT
    accent_bar_color = GOLD if is_dark else _section_color(section)

    canvas = Image.new("RGB", (CANVAS_WIDTH, CANVAS_HEIGHT), bg_color)
    _draw_top_accent_bar(canvas, height=8)

    margin_x = 56
    content_w = CANVAS_WIDTH - margin_x * 2
    header_bottom = _draw_top_brand_header(
        canvas,
        category,
        section=section,
        theme=theme,
        margin_x=margin_x,
        top_y=36,
    )
    footer_y = _draw_footer_bar(canvas)

    # Exact 16:9 frame so 1600x900 news.thekisanstore.in covers fit without side cropping.
    frame_top = header_bottom + 30
    frame_w = content_w  # 968
    frame_h = 544        # 968 * 9 / 16 = 544.5
    frame_bottom = frame_top + frame_h

    if background_path is not None:
        photo = _smart_cover(background_path, frame_w, frame_h)
    else:
        photo = _make_radial_backdrop(frame_w, frame_h, accent=_section_color(section))

    radius = 24
    mask = Image.new("L", (frame_w, frame_h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, frame_w, frame_h], radius=radius, fill=255)
    canvas.paste(photo, (margin_x, frame_top), mask=mask)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        [margin_x, frame_top, margin_x + frame_w, frame_bottom],
        radius=radius,
        outline=frame_outline,
        width=2,
    )

    cue_text = "Read full story in Hindi & English  •  Link in comment & bio"
    cue_font = _load_font(FONT_CANDIDATES_REGULAR, 21)
    cue_y = footer_y - 46
    draw.text((margin_x, cue_y), cue_text, font=cue_font, fill=cue_color)

    avail_bottom = cue_y - 22
    y = frame_bottom + 34

    if cta_badge.strip():
        y = _draw_cta_pill(draw, margin_x, y, cta_badge, content_w)

    headline_font, headline_lines, h_step = _fit_headline(
        draw,
        headline.strip() or BRAND_NAME,
        content_w,
        max_lines=3,
        sizes=(56, 50, 46, 42, 38),
    )
    for line in headline_lines:
        if y + h_step > avail_bottom:
            break
        draw.text((margin_x, y), line, font=headline_font, fill=headline_color)
        y += h_step

    if subheadline.strip() and y + 48 < avail_bottom:
        y += 14
        draw.rectangle([margin_x, y, margin_x + 104, y + 5], fill=accent_bar_color)
        y += 20
        sub_font = _load_font(FONT_CANDIDATES_REGULAR, 27)
        _, sh = _measure_text(draw, "Ag", sub_font)
        sub_step = int(round(sh * 1.35))
        max_sub_lines = max(1, min(3, (avail_bottom - y) // sub_step))
        sub_lines = _wrap_text(draw, subheadline.strip(), sub_font, content_w, max_lines=max_sub_lines)
        for line in sub_lines:
            if y + sh > avail_bottom:
                break
            draw.text((margin_x, y), line, font=sub_font, fill=sub_color)
            y += sub_step

    return canvas


def _compose_hero(
    headline: str,
    *,
    subheadline: str,
    category: str,
    section: str,
    background_path: Path | None,
    cta_badge: str,
) -> Image.Image:
    if background_path is not None:
        canvas = _smart_cover(background_path, CANVAS_WIDTH, CANVAS_HEIGHT)
    else:
        canvas = _make_radial_backdrop(CANVAS_WIDTH, CANVAS_HEIGHT, accent=_section_color(section))

    canvas = _apply_vertical_scrim(canvas, 0, 210, 180, 0, color=(12, 12, 14))
    canvas = _apply_vertical_scrim(canvas, 680, CANVAS_HEIGHT - 108, 0, 236, color=(12, 12, 14))

    margin_x = 58
    content_w = CANVAS_WIDTH - margin_x * 2

    _draw_top_brand_header(canvas, category, section=section, theme="dark", margin_x=margin_x, top_y=40)
    footer_y = _draw_footer_bar(canvas)

    draw = ImageDraw.Draw(canvas)
    headline_font, headline_lines, h_step = _fit_headline(
        draw,
        headline.strip() or BRAND_NAME,
        content_w,
        max_lines=3,
        sizes=(62, 56, 50, 46, 42),
    )
    sub_font = _load_font(FONT_CANDIDATES_REGULAR, 29)
    sub_lines = (
        _wrap_text(draw, subheadline.strip(), sub_font, content_w, max_lines=2)
        if subheadline.strip()
        else []
    )
    _, sub_h = _measure_text(draw, "Ag", sub_font)
    sub_step = int(round(sub_h * 1.32))

    badge_h = 0
    badge_gap = 0
    badge_clean = cta_badge.strip().upper()
    badge_font = _load_font(FONT_CANDIDATES_BOLD, 20)
    if badge_clean:
        badge_clean = (_wrap_text(draw, badge_clean, badge_font, content_w - 40, max_lines=1) or [badge_clean])[0]
        bb = draw.textbbox((0, 0), badge_clean, font=badge_font)
        badge_h = (bb[3] - bb[1]) + 18
        badge_gap = 20

    headline_block_h = len(headline_lines) * h_step
    accent_gap = 18 if sub_lines else 0
    sub_block_h = (len(sub_lines) * sub_step) if sub_lines else 0
    total_h = badge_h + badge_gap + headline_block_h + accent_gap + (5 + 18 if sub_lines else 0) + sub_block_h

    y = footer_y - 44 - total_h
    if badge_clean:
        bb = draw.textbbox((0, 0), badge_clean, font=badge_font)
        bw = bb[2] - bb[0]
        draw.rounded_rectangle(
            [margin_x, y, margin_x + bw + 36, y + badge_h],
            radius=badge_h // 2,
            fill=GOLD_PILL,
        )
        draw.text((margin_x + 18 - bb[0], y + 9 - bb[1]), badge_clean, font=badge_font, fill=INK)
        y += badge_h + badge_gap

    for line in headline_lines:
        draw.text((margin_x + 2, y + 2), line, font=headline_font, fill=(0, 0, 0))
        draw.text((margin_x, y), line, font=headline_font, fill=WHITE)
        y += h_step

    if sub_lines:
        y += accent_gap
        draw.rectangle([margin_x, y, margin_x + 108, y + 5], fill=GOLD)
        y += 23
        for line in sub_lines:
            draw.text((margin_x, y), line, font=sub_font, fill=(238, 238, 242))
            y += sub_step

    return canvas


def compose_post_image(
    output_path: Path,
    headline: str,
    *,
    subheadline: str = "",
    category: str = "",
    section: str = "",
    background_path: Path | None = None,
    style: str = "news_dark",
    cta_badge: str = "",
) -> Path:
    """Compose a 1080x1350 (4:5) baseline sRGB JPEG post for TKS News."""
    if style == "news_dark":
        canvas = _compose_news_card(
            headline,
            subheadline=subheadline,
            category=category,
            section=section,
            background_path=background_path,
            cta_badge=cta_badge,
            theme="dark",
        )
    elif style == "news_light":
        canvas = _compose_news_card(
            headline,
            subheadline=subheadline,
            category=category,
            section=section,
            background_path=background_path,
            cta_badge=cta_badge,
            theme="light",
        )
    elif style == "hero":
        canvas = _compose_hero(
            headline,
            subheadline=subheadline,
            category=category,
            section=section,
            background_path=background_path,
            cta_badge=cta_badge,
        )
    else:
        raise ValueError(
            f"Unsupported style {style!r}; expected one of {SUPPORTED_STYLES}."
        )

    rgb_canvas = canvas.convert("RGB")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    for quality in (92, 86, 78, 70, 62):
        rgb_canvas.save(
            output_path,
            format="JPEG",
            quality=quality,
            optimize=True,
            progressive=False,
        )
        if output_path.stat().st_size <= TARGET_MAX_JPEG_BYTES:
            break

    if output_path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError(f"Composed JPEG exceeds Instagram 8 MB limit: {output_path}")
    return output_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compose a 1080x1350 (4:5) branded Instagram JPEG for TKS News."
    )
    parser.add_argument("--background", type=Path, default=None, help="Optional background photo path.")
    parser.add_argument("--headline", required=True, help="Short punchy English/Hinglish headline.")
    parser.add_argument("--subheadline", default="", help="Optional 1-3 line supporting text.")
    parser.add_argument("--category", default="", help="Category badge label (e.g. SPORTS, INDIA).")
    parser.add_argument(
        "--section",
        default="",
        help="Section slug for accent color (india, business, technology, sports, entertainment, viral, special).",
    )
    parser.add_argument("--cta-badge", default="", help="Optional gold highlight pill label.")
    parser.add_argument(
        "--style",
        choices=SUPPORTED_STYLES,
        default="news_dark",
        help="Layout style: 'news_dark' (16:9 dark card), 'news_light' (16:9 light card), or 'hero' (4:5 full-bleed).",
    )
    parser.add_argument("--output", type=Path, required=True, help="Destination .jpg file path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.background is not None and not args.background.is_file():
        print(f"Error: background image not found: {args.background}", file=sys.stderr)
        return 1
    result = compose_post_image(
        output_path=args.output,
        headline=args.headline,
        subheadline=args.subheadline,
        category=args.category,
        section=args.section,
        background_path=args.background,
        style=args.style,
        cta_badge=args.cta_badge,
    )
    print(f"Composed 1080x1350 JPEG: {result} ({result.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
