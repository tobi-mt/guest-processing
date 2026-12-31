"""Editorial social artwork and carousel renderer for Mirror Talk.

Every card is a small editorial poster.  Episode artwork, when available from
the podcast feed, becomes the cover hero and the ambient photographic backdrop
for key-idea and call-to-action slides; otherwise richly layered procedural
illustrated scenes are used.  Copy is cleaned first so HTML tags never reach
the pixels.  Rendering uses Pillow and the bundled fonts and falls back cleanly
when artwork cannot be fetched.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, Optional
from urllib.parse import unquote, urlsplit

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from guest_database_manager.media_packs import MEDIA_PACKS, media_pack
from guest_database_manager.social_text import plain_line

STATIC_DIR = Path(__file__).resolve().parent / "static"
FONT_DIR = STATIC_DIR / "fonts"
LOGO_PATH = STATIC_DIR / "mirror-talk-logo.png"
ART_CACHE_DIR = Path(
    os.environ.get("MIRROR_TALK_SOCIAL_ART_CACHE_DIR", "/tmp/mirror_talk_social_art_cache")
)
ALLOWED_ART_HOSTS = (
    "cloudfront.net", "scdn.co", "spotifycdn.com", "anchor.fm", "megaphone.fm",
    "simplecast.com", "buzzsprout.com", "libsyn.com", "podbean.com", "blubrry.com",
    "art19.com", "omny.fm", "acast.com", "spreaker.com", "soundcloud.com", "castbox.fm",
)

PLATFORM_SIZES: Dict[str, tuple[int, int]] = {
    platform: tuple(profile["size"]) for platform, profile in MEDIA_PACKS.items()
}

# Carousel length per network is defined by the shared media-pack registry.
CAROUSEL_LENGTHS = {
    platform: int(profile["slide_count"])
    for platform, profile in MEDIA_PACKS.items()
    if int(profile["slide_count"]) != 1
}
DEFAULT_CAROUSEL_LENGTH = 5
SLIDE_KINDS = ("cover", "point", "cta")
SLIDE_LABELS = {
    "cover": "Cover",
    "point": "Key idea",
    "cta": "Like, save & subscribe",
}

# (name, vertical gradient stops, sun colour, accent)
THEMES: Dict[str, Dict[str, Any]] = {
    "dawn_lake": {
        "scene": "sunrise_lake",
        "sky": [
            (0.00, (9, 8, 26)),
            (0.30, (35, 18, 55)),
            (0.55, (104, 40, 68)),
            (0.74, (196, 76, 62)),
            (0.88, (242, 160, 92)),
            (1.00, (255, 214, 156)),
        ],
        "sun": (255, 230, 184),
        "glow": (255, 138, 72),
        "water_top": (126, 52, 74),
        "water_bottom": (14, 9, 24),
        "ridge_far": (84, 42, 78),
        "ridge_near": (30, 16, 42),
        "ridge_front": (14, 8, 22),
        "leaf": (12, 8, 22),
        "accent": (255, 140, 82),
    },
    "sanctuary": {
        "scene": "sanctuary",
        "sky": [
            (0.00, (7, 9, 30)),
            (0.34, (24, 22, 66)),
            (0.60, (66, 38, 92)),
            (0.80, (156, 72, 82)),
            (0.94, (240, 150, 96)),
            (1.00, (255, 204, 150)),
        ],
        "sun": (255, 236, 202),
        "glow": (255, 170, 104),
        "water_top": (82, 44, 90),
        "water_bottom": (12, 10, 30),
        "ridge_far": (60, 40, 92),
        "ridge_near": (24, 18, 52),
        "ridge_front": (12, 9, 26),
        "leaf": (10, 9, 26),
        "accent": (255, 196, 128),
    },
    "mountain_dawn": {
        "scene": "mountain_dawn",
        "sky": [
            (0.00, (8, 18, 34)),
            (0.32, (18, 52, 74)),
            (0.58, (86, 92, 112)),
            (0.76, (220, 132, 88)),
            (0.90, (249, 186, 116)),
            (1.00, (255, 224, 172)),
        ],
        "sun": (255, 238, 196),
        "glow": (255, 168, 92),
        "water_top": (86, 98, 118),
        "water_bottom": (10, 20, 32),
        "ridge_far": (62, 84, 106),
        "ridge_near": (26, 44, 62),
        "ridge_front": (11, 22, 34),
        "leaf": (10, 20, 28),
        "accent": (255, 186, 112),
    },
    "botanical_gold": {
        "scene": "botanical",
        "sky": [
            (0.00, (8, 26, 28)),
            (0.34, (14, 56, 54)),
            (0.62, (42, 88, 78)),
            (0.82, (188, 124, 78)),
            (0.94, (246, 190, 118)),
            (1.00, (255, 224, 166)),
        ],
        "sun": (255, 236, 188),
        "glow": (255, 174, 94),
        "water_top": (54, 92, 82),
        "water_bottom": (7, 20, 22),
        "ridge_far": (44, 82, 74),
        "ridge_near": (14, 44, 42),
        "ridge_front": (7, 22, 24),
        "leaf": (6, 26, 26),
        "accent": (255, 198, 120),
    },
    "rose_dusk": {
        "scene": "botanical",
        "sky": [
            (0.00, (22, 8, 28)),
            (0.34, (74, 24, 66)),
            (0.62, (138, 46, 84)),
            (0.82, (224, 104, 96)),
            (0.94, (249, 174, 126)),
            (1.00, (255, 220, 176)),
        ],
        "sun": (255, 230, 196),
        "glow": (255, 132, 108),
        "water_top": (128, 50, 82),
        "water_bottom": (16, 8, 22),
        "ridge_far": (104, 42, 82),
        "ridge_near": (44, 20, 48),
        "ridge_front": (16, 8, 22),
        "leaf": (18, 8, 24),
        "accent": (255, 164, 118),
    },
}

REFLECTION_QUESTIONS = {
    "healing": "Where in your life are you quietly asking for permission to rest and begin again?",
    "health": "What small, kind change could you make today to care for your body and mind?",
    "wellbeing": "What small ritual helps you return to yourself?",
    "faith": "What are you being invited to trust in this season?",
    "spirit": "Where do you notice grace showing up in ordinary moments?",
    "purpose": "What would you pursue if you trusted your life was already enough?",
    "relationship": "Where do your relationships need more honesty — and more grace?",
    "love": "What does it mean to love without losing yourself?",
    "family": "What would shift if you parented from connection instead of perfection?",
    "personal development": "What is one small step you could take this week toward the person you want to become?",
    "growth": "What is one small step you could take this week toward the person you want to become?",
    "resilience": "What has surviving taught you about how to live with an open heart?",
    "leadership": "What kind of leader do you want to be when the pressure rises?",
    "entrepreneurship": "What dream deserves your next brave step?",
    "business": "What would change if you led from your values, not your fear?",
    "career": "What work is quietly asking for more of your courage?",
    "mental health": "What thought are you ready to hold more gently?",
}
REFLECTION_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("betrayal", "confidence", "success", "identity", "reinvent", "reinvention"),
     "What would change if you measured success by who you are becoming, not what you have achieved?"),
    (("burnout", "rest", "healing", "heal", "recover", "recovery"),
     "Where in your life are you quietly asking for permission to rest and begin again?"),
    (("parent", "parenting", "child", "children", "mother", "father", "family"),
     "What would shift if you parented from connection instead of perfection?"),
    (("sleep", "circadian", "energy", "tired", "fatigue", "health", "body", "food", "fitness", "muscle", "weight", "wellness"),
     "What small, kind change could you make today to care for your body and mind?"),
    (("faith", "spirit", "purpose", "prayer", "hope", "trust", "god"),
     "What are you being invited to trust in this season?"),
    (("relationship", "love", "marriage", "dating", "friendship"),
     "Where do your relationships need more honesty — and more grace?"),
    (("leader", "leadership", "business", "entrepreneur", "team", "career", "work"),
     "What kind of leader do you want to be when the pressure rises?"),
    (("story", "storytelling", "creative", "art", "music", "writing", "book", "artist"),
     "What story are you ready to tell — or rewrite — in your own life?"),
    (("grief", "loss", "resilience", "anxiety", "depression", "fear", "survive"),
     "What has surviving taught you about how to live with an open heart?"),
    (("growth", "change", "habit", "mindset", "journey", "confidence"),
     "What is one small step you could take this week toward the person you want to become?"),
)
DEFAULT_REFLECTION = "What is one idea from this conversation you want to carry into your week?"

# ----------------------------------------------------------------- typography


class Fonts:
    _cache: Dict[tuple, ImageFont.FreeTypeFont] = {}

    @classmethod
    def get(cls, size: int, *, weight: str = "regular", serif: bool = False) -> ImageFont.FreeTypeFont:
        size = max(6, int(round(size)))
        key = (size, weight, serif)
        cached = cls._cache.get(key)
        if cached is not None:
            return cached
        if serif:
            font = ImageFont.truetype(str(FONT_DIR / "LibreBaskerville.ttf"), size)
            variation = {"black": "Bold", "bold": "Bold", "regular": "Regular"}.get(weight, "Regular")
            try:
                font.set_variation_by_name(variation)
            except Exception:  # pragma: no cover - static fallback font
                try:
                    font.set_variation_by_axes([700 if weight in {"bold", "black"} else 400])
                except Exception:
                    pass
        else:
            name = {
                "regular": "Lato-Regular.ttf",
                "bold": "Lato-Bold.ttf",
                "black": "Lato-Black.ttf",
                "italic": "Lato-Italic.ttf",
            }.get(weight, "Lato-Regular.ttf")
            font = ImageFont.truetype(str(FONT_DIR / name), size)
        if len(cls._cache) > 400:
            cls._cache.clear()
        cls._cache[key] = font
        return font


def _text_width(draw: ImageDraw.ImageDraw, text: str, font, tracking: float = 0.0) -> float:
    if not text:
        return 0.0
    if not tracking:
        return draw.textlength(text, font=font)
    return sum(draw.textlength(char, font=font) for char in text) + tracking * max(0, len(text) - 1)


def _draw_tracked(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    font,
    fill: tuple,
    *,
    tracking: float = 0.0,
) -> float:
    x, y = xy
    if not tracking:
        draw.text((x, y), text, font=font, fill=fill)
        return draw.textlength(text, font=font)
    for char in text:
        draw.text((x, y), char, font=font, fill=fill)
        x += draw.textlength(char, font=font) + tracking
    return x - xy[0]


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: float) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _wrap_balanced(draw: ImageDraw.ImageDraw, text: str, font, max_width: float) -> list[str]:
    """Greedy wrap, then even out line lengths to avoid orphan words."""
    lines = _wrap(draw, text, font, max_width)
    if len(lines) <= 1:
        return lines
    words = text.split()
    if len(words) <= len(lines):
        return lines
    target_count = len(lines)
    best = lines
    low = max_width * 0.58
    high = max_width
    for _ in range(9):
        width = (low + high) / 2
        candidate = _wrap(draw, text, font, width)
        if len(candidate) <= target_count:
            if len(candidate) == target_count:
                widths = [draw.textlength(line, font=font) for line in candidate]
                best_widths = [draw.textlength(line, font=font) for line in best]
                if (max(widths) - min(widths)) < (max(best_widths) - min(best_widths)):
                    best = candidate
            high = width
        else:
            low = width
    return best


def _fit_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: float,
    max_lines: int,
    max_size: int,
    min_size: int,
    *,
    serif: bool = True,
    weight: str = "regular",
    step: int = 2,
) -> tuple[list[str], ImageFont.FreeTypeFont, int]:
    """Pick the largest font size whose wrapped text fits the line budget."""
    cleaned = plain_line(text)
    if not cleaned:
        return [], Fonts.get(min_size, weight=weight, serif=serif), min_size
    size = max(8, int(max_size))
    min_size = max(8, int(min_size))
    while size >= min_size:
        font = Fonts.get(size, weight=weight, serif=serif)
        lines = _wrap_balanced(draw, cleaned, font, max_width)
        if len(lines) <= max_lines:
            return lines, font, size
        size -= step
    font = Fonts.get(min_size, weight=weight, serif=serif)
    lines = _wrap_balanced(draw, cleaned, font, max_width)
    if len(lines) > max_lines:
        kept = lines[:max_lines]
        last = kept[-1].rstrip(" ,.;:")
        while last and draw.textlength(last + "…", font=font) > max_width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        kept[-1] = (last or kept[-1][:1]) + "…"
        lines = kept
    return lines, font, min_size


def _fit_paragraph(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: float,
    max_height: float,
    max_lines: int,
    max_size: float,
    min_size: float,
    *,
    scale: int = 1,
    serif: bool = True,
    weight: str = "regular",
    line_factor: float = 1.3,
) -> tuple[list[str], ImageFont.FreeTypeFont, float, float]:
    """Fit a paragraph inside both a line count and a pixel height.

    Widths, heights and sizes are in final-resolution units; ``scale`` maps the
    font and wrap width to the supersampled canvas. Returns the wrapped lines,
    the font, the chosen size and the line height — all positions in final px.
    """
    cleaned = plain_line(text)
    width_px = max_width * scale
    max_size_i = int(round(max_size))
    min_size_i = int(round(min_size))
    size = max_size_i
    while size >= min_size_i:
        font = Fonts.get(size * scale, weight=weight, serif=serif)
        lines = _wrap_balanced(draw, cleaned, font, width_px)
        line_height = size * line_factor
        if len(lines) <= max_lines and len(lines) * line_height <= max_height:
            return lines, font, size, line_height
        size -= 1
    size = min_size_i
    font = Fonts.get(size * scale, weight=weight, serif=serif)
    line_height = size * line_factor
    lines = _wrap_balanced(draw, cleaned, font, width_px)
    limit = max(1, min(max_lines, int(max_height // max(1, line_height))))
    lines = lines[:limit]
    if len(lines):
        last = lines[-1].rstrip(" ,.;:")
        while last and draw.textlength(last + "…", font=font) > width_px:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = (last or lines[-1][:1]) + "…"
    return lines, font, size, line_height


# ---------------------------------------------------------------- art helpers


def _mix(first: tuple, second: tuple, ratio: float) -> tuple:
    ratio = max(0.0, min(1.0, ratio))
    return tuple(int(round(a + (b - a) * ratio)) for a, b in zip(first, second))


def _rgba(color: tuple, alpha: int = 255) -> tuple[int, int, int, int]:
    return (int(color[0]), int(color[1]), int(color[2]), int(alpha))


@lru_cache(maxsize=64)
def _gradient_strip(height: int, stops: tuple) -> Image.Image:
    strip = Image.new("RGB", (1, height))
    pixels = strip.load()
    stop_count = len(stops)
    for y in range(height):
        t = y / max(1, height - 1)
        color = stops[-1][1]
        for index in range(stop_count - 1):
            start, first = stops[index]
            end, second = stops[index + 1]
            if t <= end or index == stop_count - 2:
                span = max(1e-6, end - start)
                color = _mix(first, second, (t - start) / span)
                break
        pixels[0, y] = color
    return strip


def _vertical_gradient(size: tuple[int, int], stops: list[tuple[float, tuple]]) -> Image.Image:
    width, height = size
    strip = _gradient_strip(height, tuple(stops))
    return strip.resize((width, height), Image.Resampling.NEAREST).convert("RGBA")


@lru_cache(maxsize=32)
def _horizontal_alpha_strip(width: int, stops: tuple) -> Image.Image:
    strip = Image.new("L", (width, 1))
    pixels = strip.load()
    for x in range(width):
        t = x / max(1, width - 1)
        alpha = stops[-1][1]
        for index in range(len(stops) - 1):
            start, first = stops[index]
            end, second = stops[index + 1]
            if t <= end or index == len(stops) - 2:
                span = max(1e-6, end - start)
                alpha = first + (second - first) * (t - start) / span
                break
        pixels[x, 0] = int(max(0, min(255, alpha)))
    return strip


@lru_cache(maxsize=32)
def _vertical_alpha_strip(height: int, stops: tuple) -> Image.Image:
    strip = Image.new("L", (1, height))
    pixels = strip.load()
    for y in range(height):
        t = y / max(1, height - 1)
        alpha = stops[-1][1]
        for index in range(len(stops) - 1):
            start, first = stops[index]
            end, second = stops[index + 1]
            if t <= end or index == len(stops) - 2:
                span = max(1e-6, end - start)
                alpha = first + (second - first) * (t - start) / span
                break
        pixels[0, y] = int(max(0, min(255, alpha)))
    return strip


def _soft_glow(
    canvas: Image.Image,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    color: tuple,
    alpha: int,
    *,
    blur: float = 0.55,
    downscale: int = 6,
) -> None:
    """Composite a soft radial glow efficiently by blurring at low resolution."""
    width, height = canvas.size
    small_w = max(4, width // downscale)
    small_h = max(4, height // downscale)
    small = Image.new("RGBA", (small_w, small_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(small)
    sx, sy = cx / downscale, cy / downscale
    srx, sry = rx / downscale, ry / downscale
    draw.ellipse((sx - srx, sy - sry, sx + srx, sy + sry), fill=_rgba(color, alpha))
    radius = max(1.0, min(srx, sry) * blur)
    small = small.filter(ImageFilter.GaussianBlur(radius))
    large = small.resize((width, height), Image.Resampling.BILINEAR)
    canvas.alpha_composite(large)


def _overlay(canvas: Image.Image, painter: Callable[[ImageDraw.ImageDraw], None]) -> None:
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    painter(ImageDraw.Draw(layer))
    canvas.alpha_composite(layer)


def _stars(canvas: Image.Image, rng: random.Random, w: int, h: int, count: int, max_y: float, color=(255, 236, 214)) -> None:
    def paint(draw: ImageDraw.ImageDraw) -> None:
        for _ in range(count):
            x = rng.uniform(0, w)
            y = rng.uniform(0, max_y) ** 1.0
            radius = rng.choice([1, 1, 1, 1.6, 2.1])
            alpha = rng.randint(38, 168)
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=_rgba(color, alpha))
    _overlay(canvas, paint)


def _bokeh(canvas: Image.Image, rng: random.Random, w: int, h: int, count: int, color: tuple, y_min: float, y_max: float) -> None:
    def paint(draw: ImageDraw.ImageDraw) -> None:
        for _ in range(count):
            x = rng.uniform(0, w)
            y = rng.uniform(y_min, y_max)
            radius = rng.uniform(w * 0.004, w * 0.016)
            alpha = rng.randint(18, 62)
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=_rgba(color, alpha))
    _overlay(canvas, paint)


def _ridge(
    rng: random.Random,
    w: int,
    base_y: float,
    amplitude: float,
    peaks: float,
    phase: float,
    steps: int = 120,
) -> list[tuple[float, float]]:
    points = []
    secondary = rng.uniform(0.1, 0.35)
    for index in range(steps + 1):
        u = index / steps
        envelope = 0.55 + 0.45 * math.sin(math.pi * u) ** 0.6
        height = (
            0.62 * math.sin(2 * math.pi * peaks * u + phase)
            + 0.28 * math.sin(2 * math.pi * peaks * 2.17 * u + phase * 1.9 + 0.8)
            + secondary * math.sin(2 * math.pi * peaks * 4.3 * u + phase * 0.7)
        )
        y = base_y - amplitude * envelope * (0.55 + 0.45 * height)
        points.append((u * w, y))
    return points


def _birds(draw: ImageDraw.ImageDraw, rng: random.Random, w: int, h: int, cx: float, cy: float, count: int, color: tuple) -> None:
    for index in range(count):
        bx = cx + rng.uniform(-0.16, 0.20) * w
        by = cy + rng.uniform(-0.11, 0.08) * h
        size = rng.uniform(0.010, 0.020) * w
        tilt = rng.uniform(-0.35, 0.35)
        width = max(2, int(w * 0.0022))
        draw.arc((bx - size, by - size * 0.4 + tilt * size, bx, by + size * 0.55 + tilt * size), 200, 340, fill=color, width=width)
        draw.arc((bx, by - size * 0.4 - tilt * size, bx + size, by + size * 0.55 - tilt * size), 200, 340, fill=color, width=width)


def _tall_leaf(
    draw: ImageDraw.ImageDraw,
    origin: tuple[float, float],
    length: float,
    width: float,
    angle: float,
    fill: tuple,
    vein: Optional[tuple] = None,
) -> None:
    base_x, base_y = origin
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    perp_x, perp_y = -sin_a, cos_a
    left: list[tuple[float, float]] = []
    right: list[tuple[float, float]] = []
    steps = 22
    for index in range(steps + 1):
        t = index / steps
        # Leaf profile: generous belly near the base, tapering to a pointed tip.
        profile = (math.sin(math.pi * (t ** 0.82)) ** 0.9) * (1.0 - 0.18 * t)
        cx = base_x + cos_a * length * t
        cy = base_y + sin_a * length * t
        half = width * profile
        left.append((cx + perp_x * half, cy + perp_y * half))
        right.append((cx - perp_x * half, cy - perp_y * half))
    draw.polygon(left + right[::-1], fill=fill)
    if vein:
        vein_width = max(2, int(width * 0.055))
        draw.line((base_x, base_y, base_x + cos_a * length * 0.94, base_y + sin_a * length * 0.94), fill=vein, width=vein_width)
        for index in range(2, steps - 2, 3):
            t = index / steps
            cx = base_x + cos_a * length * t
            cy = base_y + sin_a * length * t
            reach = width * (math.sin(math.pi * (t ** 0.82)) ** 0.9) * 0.72
            for side in (1, -1):
                ex = cx + perp_x * reach * side + cos_a * length * 0.10
                ey = cy + perp_y * reach * side + sin_a * length * 0.10
                draw.line((cx, cy, ex, ey), fill=vein, width=max(1, vein_width // 2))


def _branch(draw: ImageDraw.ImageDraw, rng: random.Random, x: float, y: float, length: float, angle: float, color: tuple, leaf_color: tuple, *, curve: float = 0.35) -> None:
    """Draw a curved foreground branch with alternating leaves."""
    points = []
    for index in range(25):
        t = index / 24
        bend = math.sin(math.pi * t) * curve * length
        px = x + math.cos(angle) * length * t - math.sin(angle) * bend
        py = y + math.sin(angle) * length * t + math.cos(angle) * bend
        points.append((px, py))
    draw.line(points, fill=color, width=max(3, int(length * 0.024)), joint="curve")
    for index in range(3, 24, 3):
        t = index / 24
        px, py = points[index]
        side = 1 if (index // 3) % 2 else -1
        leaf_angle = angle + side * rng.uniform(0.65, 1.0)
        leaf_len = length * rng.uniform(0.14, 0.22) * (1.15 - 0.55 * t)
        _tall_leaf(
            draw, (px, py), leaf_len, leaf_len * 0.42, leaf_angle, leaf_color,
            vein=_rgba(_mix(leaf_color, (255, 220, 180), 0.35), 70),
        )
        _tall_leaf(draw, (px, py), leaf_len * 0.92, leaf_len * 0.36, angle - side * rng.uniform(0.25, 0.5), leaf_color)


def _texture(canvas: Image.Image, seed: int) -> None:
    """Add fine film grain and a gentle vignette for a printed-poster feel."""
    width, height = canvas.size
    # Subtle vignette.
    small = max(32, width // 12)
    ratio = height / width
    small_h = max(32, int(small * ratio))
    vignette = Image.new("L", (small, small_h), 0)
    vdraw = ImageDraw.Draw(vignette)
    vdraw.ellipse((-small * 0.18, -small_h * 0.18, small * 1.18, small_h * 1.18), fill=255)
    vignette = vignette.filter(ImageFilter.GaussianBlur(small * 0.10)).resize((width, height), Image.Resampling.BILINEAR)
    dark = Image.new("RGBA", (width, height), (4, 2, 8, 255))
    alpha = vignette.point(lambda value: int((255 - value) * 0.33))
    dark.putalpha(alpha)
    canvas.alpha_composite(dark)
    # Film grain.
    grain = Image.effect_noise((width, height), 16).convert("L")
    tint = Image.merge("RGBA", (grain, grain, grain, Image.new("L", (width, height), 10)))
    canvas.alpha_composite(tint)


# -------------------------------------------------------------------- scenes


def _scene_sunrise_lake(w: int, h: int, theme: Dict[str, Any], rng: random.Random, focal: tuple[float, float]) -> Image.Image:
    sky = theme["sky"]
    canvas = _vertical_gradient((w, h), sky)
    sun_u, sun_v = focal
    sun_x, sun_y = sun_u * w, sun_v * h
    horizon = min(0.80, sun_v + 0.085) * h
    sun_r = w * 0.064

    _stars(canvas, rng, w, h, 150, horizon * 0.72, color=(255, 240, 220))
    # Layered warm atmosphere around the sun.
    _soft_glow(canvas, sun_x, sun_y, w * 0.62, w * 0.62, theme["glow"], 86, blur=0.72)
    _soft_glow(canvas, sun_x, sun_y, w * 0.26, w * 0.26, theme["glow"], 150, blur=0.62)
    _soft_glow(canvas, sun_x, sun_y, sun_r * 2.2, sun_r * 2.2, theme["sun"], 210, blur=0.5)
    _overlay(canvas, lambda d: d.ellipse(
        (sun_x - sun_r, sun_y - sun_r, sun_x + sun_r, sun_y + sun_r), fill=_rgba(theme["sun"], 255)
    ))
    # Horizon haze.
    _overlay(canvas, lambda d: d.rectangle((0, horizon - h * 0.035, w, horizon + h * 0.01), fill=_rgba(theme["glow"], 42)))

    # Distant mountain ridges behind the lake.
    far_points = _ridge(rng, w, horizon + h * 0.006, h * 0.085, 1.7, rng.uniform(0, 6.2))
    _overlay(canvas, lambda d: d.polygon(
        far_points + [(w, horizon + h * 0.03), (0, horizon + h * 0.03)],
        fill=_rgba(_mix(theme["ridge_far"], sky[4][1], 0.35), 215),
    ))
    mid_points = _ridge(rng, w, horizon + h * 0.014, h * 0.060, 2.6, rng.uniform(0, 6.2))
    _overlay(canvas, lambda d: d.polygon(
        mid_points + [(w, horizon + h * 0.04), (0, horizon + h * 0.04)],
        fill=_rgba(theme["ridge_far"], 235),
    ))

    # Lake surface.
    water = _vertical_gradient((w, h), [
        (0.0, (0, 0, 0)),
        (max(0.0, horizon / h - 0.001), theme["water_top"]),
        (0.86, _mix(theme["water_top"], theme["water_bottom"], 0.72)),
        (1.0, theme["water_bottom"]),
    ])
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rectangle((0, int(horizon), w, h), fill=255)
    canvas.paste(water, (0, 0), mask)
    _overlay(canvas, lambda d: d.rectangle((0, horizon - 2, w, horizon + 2), fill=_rgba(theme["sun"], 70)))

    # Sun reflection column: shimmering horizontal streaks.
    def reflection(draw: ImageDraw.ImageDraw) -> None:
        streaks = 34
        for index in range(streaks):
            t = index / max(1, streaks - 1)
            y = horizon + (h - horizon) * (t ** 1.35) * 0.92 + h * 0.01
            spread = w * (0.035 + 0.16 * t)
            width = w * (0.11 + 0.28 * t) * rng.uniform(0.55, 1.15)
            x0 = sun_x - width / 2 + rng.uniform(-spread, spread) * 0.35
            height = max(2.0, h * (0.004 + 0.007 * t))
            alpha = int(165 * (1 - 0.74 * t))
            color = _mix(theme["sun"], theme["glow"], t * 0.8)
            draw.rounded_rectangle((x0, y, x0 + width, y + height), radius=height / 2, fill=_rgba(color, alpha))
        # A dark mirrored shoreline on the left balances the glow.
        mirror = [(x, horizon + (horizon - y) * 0.42) for x, y in mid_points]
        draw.polygon(mirror + [(w, horizon + h * 0.02), (0, horizon + h * 0.02)], fill=_rgba(theme["ridge_front"], 48))
    _overlay(canvas, reflection)
    # Ripple lines across the water.
    def ripples(draw: ImageDraw.ImageDraw) -> None:
        for _ in range(18):
            t = rng.uniform(0.05, 0.97)
            y = horizon + (h - horizon) * t
            x0 = rng.uniform(-0.05, 0.75) * w
            width = rng.uniform(0.10, 0.35) * w
            draw.line((x0, y, x0 + width, y), fill=_rgba((255, 232, 200), rng.randint(12, 38)), width=max(2, int(h * 0.0016)))
    _overlay(canvas, ripples)

    # Foreground silhouettes.
    front_points = _ridge(rng, w, h * 1.015, h * 0.035, 1.25, rng.uniform(0, 6.2))
    _overlay(canvas, lambda d: d.polygon(front_points + [(w, h), (0, h)], fill=_rgba(theme["ridge_front"], 245)))

    _overlay(canvas, lambda d: _birds(d, rng, w, h, sun_x, sun_y - h * 0.06, 4, _rgba(theme["ridge_front"], 190)))
    _bokeh(canvas, rng, w, h, 26, theme["glow"], horizon * 0.35, h * 0.9)

    def foliage(draw: ImageDraw.ImageDraw) -> None:
        _branch(draw, rng, -w * 0.01, h * 1.02, w * 0.30, -1.12, _rgba(theme["leaf"], 245), _rgba(theme["leaf"], 235), curve=0.22)
        _branch(draw, rng, w * 1.0, h * 0.32, w * 0.24, 2.35, _rgba(theme["leaf"], 235), _rgba(theme["leaf"], 225), curve=0.25)
    _overlay(canvas, foliage)
    return canvas


def _scene_mountain_dawn(w: int, h: int, theme: Dict[str, Any], rng: random.Random, focal: tuple[float, float]) -> Image.Image:
    canvas = _vertical_gradient((w, h), theme["sky"])
    sun_u, sun_v = focal
    sun_x, sun_y = sun_u * w, sun_v * h
    sun_r = w * 0.060
    ridge_base = sun_v + 0.075

    _stars(canvas, rng, w, h, 130, h * ridge_base * 0.68)
    _soft_glow(canvas, sun_x, sun_y, w * 0.58, w * 0.58, theme["glow"], 92, blur=0.72)
    _soft_glow(canvas, sun_x, sun_y, w * 0.25, w * 0.25, theme["glow"], 158, blur=0.62)
    _overlay(canvas, lambda d: d.ellipse(
        (sun_x - sun_r, sun_y - sun_r, sun_x + sun_r, sun_y + sun_r), fill=_rgba(theme["sun"], 255)
    ))

    # Four receding mountain layers with atmospheric colour mixing.
    layers = [
        (ridge_base, 0.085, 1.8, _mix(theme["ridge_far"], theme["sky"][4][1], 0.28), 205, 0.10),
        (ridge_base + 0.055, 0.095, 2.4, theme["ridge_far"], 230, 0.16),
        (ridge_base + 0.135, 0.120, 1.5, theme["ridge_near"], 242, 0.26),
        (ridge_base + 0.235, 0.115, 2.1, theme["ridge_front"], 250, 0.34),
    ]
    for base, amp, peaks, color, alpha, phase_offset in layers:
        phase = rng.uniform(0, 6.2) + phase_offset * 4
        points = _ridge(rng, w, base * h, amp * h, peaks, phase)
        _overlay(canvas, lambda d, pts=points, c=color, a=alpha, b=base: d.polygon(
            pts + [(w, h), (0, h)], fill=_rgba(c, a)
        ))
        # Mist pooling at the foot of each layer.
        mist_y = base * h + h * 0.012
        _soft_glow(canvas, rng.uniform(0.25, 0.75) * w, mist_y, w * 0.55, h * 0.035, theme["sun"], 44, blur=0.7)

    # Winding golden path leading the eye to the horizon.
    def path_paint(draw: ImageDraw.ImageDraw) -> None:
        def bezier(t: float) -> tuple[float, float]:
            p0 = (0.47 * w, h * 1.01)
            p1 = (0.20 * w, 0.80 * h)
            p2 = (0.76 * w, 0.66 * h)
            p3 = (sun_u * w, (sun_v + 0.075) * h)
            mt = 1 - t
            x = mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0]
            y = mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1]
            return x, y
        samples = [bezier(i / 46) for i in range(47)]
        for i in range(46):
            t = i / 46
            x0, y0 = samples[i]
            x1, y1 = samples[i + 1]
            half = (w * 0.036) * (1 - t) ** 1.15 + w * 0.0035
            dx, dy = x1 - x0, y1 - y0
            length = max(1e-3, math.hypot(dx, dy))
            nx, ny = -dy / length, dx / length
            polygon = [
                (x0 + nx * half, y0 + ny * half), (x1 + nx * half, y1 + ny * half),
                (x1 - nx * half, y1 - ny * half), (x0 - nx * half, y0 - ny * half),
            ]
            color = _mix((255, 224, 170), theme["glow"], t * 0.65)
            draw.polygon(polygon, fill=_rgba(color, 205))
            if i % 5 < 3:
                draw.line((x0, y0, x1, y1), fill=_rgba((255, 246, 224), 190), width=max(2, int(w * 0.003 * (1 - t) + 1)))
        for _ in range(24):
            t = rng.uniform(0.05, 0.92)
            x, y = bezier(t)
            r = rng.uniform(w * 0.002, w * 0.006)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=_rgba((255, 236, 196), rng.randint(50, 150)))
    _overlay(canvas, path_paint)

    _overlay(canvas, lambda d: _birds(d, rng, w, h, sun_x, sun_y - h * 0.045, 5, _rgba(theme["ridge_front"], 205)))
    _bokeh(canvas, rng, w, h, 22, theme["glow"], h * 0.28, h * 0.88)

    def foliage(draw: ImageDraw.ImageDraw) -> None:
        _branch(draw, rng, -w * 0.01, h * 1.03, w * 0.27, -1.18, _rgba(theme["leaf"], 248), _rgba(theme["leaf"], 238), curve=0.2)
        _branch(draw, rng, w * 1.01, h * 0.52, w * 0.22, 2.55, _rgba(theme["leaf"], 240), _rgba(theme["leaf"], 230), curve=0.26)
    _overlay(canvas, foliage)
    return canvas


def _scene_botanical(w: int, h: int, theme: Dict[str, Any], rng: random.Random, focal: tuple[float, float]) -> Image.Image:
    canvas = _vertical_gradient((w, h), theme["sky"])
    sun_u, sun_v = focal
    sun_x, sun_y = sun_u * w, sun_v * h
    sun_r = w * 0.085

    _stars(canvas, rng, w, h, 70, h * 0.42)
    _soft_glow(canvas, sun_x, sun_y, w * 0.66, w * 0.66, theme["glow"], 96, blur=0.72)
    _soft_glow(canvas, sun_x, sun_y, w * 0.30, w * 0.30, theme["glow"], 140, blur=0.62)
    _soft_glow(canvas, sun_x, sun_y, sun_r * 2.0, sun_r * 2.0, theme["sun"], 190, blur=0.5)

    # Halo rings around the sun orb.
    def rings(draw: ImageDraw.ImageDraw) -> None:
        for index, scale in enumerate((1.22, 1.48, 1.80)):
            r = sun_r * scale
            draw.ellipse((sun_x - r, sun_y - r, sun_x + r, sun_y + r), outline=_rgba(theme["sun"], 90 - index * 22), width=max(2, int(w * 0.0018)))
        draw.ellipse((sun_x - sun_r, sun_y - sun_r, sun_x + sun_r, sun_y + sun_r), fill=_rgba(theme["sun"], 250))
    _overlay(canvas, rings)

    # Soft distant hills to give the scene depth.
    for base, amp, peaks, color, alpha in (
        (sun_v + 0.11, 0.075, 1.6, _mix(theme["ridge_far"], theme["sky"][3][1], 0.3), 170),
        (sun_v + 0.19, 0.09, 2.2, theme["ridge_near"], 215),
        (sun_v + 0.30, 0.10, 1.3, theme["ridge_front"], 245),
    ):
        points = _ridge(rng, w, base * h, amp * h, peaks, rng.uniform(0, 6.2))
        _overlay(canvas, lambda d, pts=points, c=color, a=alpha: d.polygon(pts + [(w, h), (0, h)], fill=_rgba(c, a)))

    # Flowing organic stems and lush foreground leaves.
    def foliage(draw: ImageDraw.ImageDraw) -> None:
        base = theme["leaf"]
        vein = _rgba(_mix(base, theme["accent"], 0.45), 120)
        rng_leaf = random.Random(rng.randint(0, 1_000_000))
        # Big fronds sweeping in from the lower corners.
        for origin, angle, length, width, sweep in (
            ((-w * 0.02, h * 1.02), -1.10, 0.42 * w, 0.070 * w, 0.22),
            ((w * 1.02, h * 1.02), -2.02, 0.40 * w, 0.066 * w, -0.20),
            ((-w * 0.01, h * 0.62), -0.55, 0.30 * w, 0.050 * w, 0.16),
            ((w * 1.01, h * 0.66), -2.55, 0.28 * w, 0.046 * w, -0.18),
        ):
            ox, oy = origin
            stem_points = []
            for step in range(19):
                t = step / 18
                bend = math.sin(math.pi * t) * sweep * length
                px = ox + math.cos(angle) * length * t - math.sin(angle) * bend
                py = oy + math.sin(angle) * length * t + math.cos(angle) * bend
                stem_points.append((px, py))
            draw.line(stem_points, fill=_rgba(base, 250), width=max(3, int(w * 0.006)), joint="curve")
            for index in range(2, 19, 2):
                px, py = stem_points[index]
                t = index / 18
                side = 1 if (index // 2) % 2 else -1
                la = angle + side * rng_leaf.uniform(0.55, 0.9)
                ll = length * rng_leaf.uniform(0.16, 0.25) * (1.12 - 0.45 * t)
                _tall_leaf(draw, (px, py), ll, ll * 0.44, la, _rgba(base, 244), vein=vein)
                _tall_leaf(draw, (px, py), ll * 0.9, ll * 0.38, angle - side * rng_leaf.uniform(0.25, 0.55), _rgba(_mix(base, (0, 0, 0), 0.18), 238), vein=vein)
    _overlay(canvas, foliage)

    # Floating petals and golden dust.
    def petals(draw: ImageDraw.ImageDraw) -> None:
        for _ in range(16):
            x = rng.uniform(0.04, 0.96) * w
            y = rng.uniform(0.12, 0.88) * h
            length = rng.uniform(0.014, 0.030) * w
            angle = rng.uniform(0, math.tau)
            _tall_leaf(draw, (x, y), length, length * 0.38, angle, _rgba(_mix(theme["accent"], theme["glow"], rng.random()), rng.randint(70, 150)))
    _overlay(canvas, petals)
    _bokeh(canvas, rng, w, h, 30, theme["glow"], h * 0.22, h * 0.9)
    return canvas


def _scene_sanctuary(w: int, h: int, theme: Dict[str, Any], rng: random.Random, focal: tuple[float, float]) -> Image.Image:
    canvas = _vertical_gradient((w, h), theme["sky"])
    sun_u, sun_v = focal
    sun_x, sun_y = sun_u * w, sun_v * h
    sun_r = w * 0.066
    _stars(canvas, rng, w, h, 190, h * 0.72)

    # Radiating light rays from the focal point.
    def rays(draw: ImageDraw.ImageDraw) -> None:
        ray_count = 26
        for index in range(ray_count):
            angle = (index / ray_count) * math.tau + rng.uniform(-0.05, 0.05)
            spread = rng.uniform(0.018, 0.06)
            length = max(w, h) * 1.3
            p1 = (sun_x + math.cos(angle - spread) * length, sun_y + math.sin(angle - spread) * length)
            p2 = (sun_x + math.cos(angle + spread) * length, sun_y + math.sin(angle + spread) * length)
            draw.polygon([(sun_x, sun_y), p1, p2], fill=_rgba(theme["glow"], rng.randint(10, 34)))
    _overlay(canvas, rays)
    _soft_glow(canvas, sun_x, sun_y, w * 0.60, w * 0.60, theme["glow"], 96, blur=0.72)
    _soft_glow(canvas, sun_x, sun_y, w * 0.26, w * 0.26, theme["glow"], 160, blur=0.62)
    _overlay(canvas, lambda d: d.ellipse(
        (sun_x - sun_r, sun_y - sun_r, sun_x + sun_r, sun_y + sun_r), fill=_rgba(theme["sun"], 252)
    ))

    # Layered pointed arches anchored to the lower edge.
    def arch_path(center_x: float, bottom_y: float, half_width: float, top_y: float) -> list[tuple[float, float]]:
        points: list[tuple[float, float]] = []
        shoulder_y = top_y + half_width * 0.92
        left: list[tuple[float, float]] = []
        for step in range(25):
            t = step / 24
            # Quadratic curve from the bottom-left up to the apex.
            p0 = (center_x - half_width, bottom_y)
            p1 = (center_x - half_width, shoulder_y + (top_y - shoulder_y) * 0.15)
            p2 = (center_x, top_y)
            mt = 1 - t
            left.append((mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0], mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]))
        right = [(2 * center_x - x, y) for x, y in left]
        points = left + right[::-1]
        return points

    arch_center = 0.5 * w
    arch_bottom = h * 1.02
    def arches(draw: ImageDraw.ImageDraw) -> None:
        specs = [
            (0.46, 0.06, 210, 5),
            (0.385, 0.12, 170, 4),
            (0.31, 0.19, 130, 4),
            (0.235, 0.27, 92, 3),
        ]
        for half_w, top_ratio, alpha, width in specs:
            pts = arch_path(arch_center, arch_bottom, half_w * w, top_ratio * h)
            draw.line(pts + [pts[0]], fill=_rgba(theme["accent"], alpha), width=max(2, int(w * width / 2400)))
        inner = arch_path(arch_center, arch_bottom, 0.145 * w, 0.34 * h)
        draw.polygon(inner, fill=_rgba(_mix(theme["glow"], theme["sky"][2][1], 0.5), 78))
    _overlay(canvas, arches)

    # Ground silhouette and reflection pool.
    for base, amp, peaks, color, alpha in (
        (0.84, 0.055, 1.6, theme["ridge_near"], 220),
        (0.93, 0.05, 2.4, theme["ridge_front"], 248),
    ):
        points = _ridge(rng, w, base * h, amp * h, peaks, rng.uniform(0, 6.2))
        _overlay(canvas, lambda d, pts=points, c=color, a=alpha: d.polygon(pts + [(w, h), (0, h)], fill=_rgba(c, a)))

    def dust(draw: ImageDraw.ImageDraw) -> None:
        for _ in range(70):
            x = rng.uniform(0.08, 0.92) * w
            y = rng.uniform(0.10, 0.92) * h
            r = rng.uniform(w * 0.0012, w * 0.0048)
            draw.ellipse((x - r, y - r, x + r, y + r), fill=_rgba((255, 228, 190), rng.randint(40, 150)))
    _overlay(canvas, dust)
    _bokeh(canvas, rng, w, h, 22, theme["glow"], h * 0.20, h * 0.9)

    def foliage(draw: ImageDraw.ImageDraw) -> None:
        _branch(draw, rng, -w * 0.01, h * 0.95, w * 0.27, -1.22, _rgba(theme["leaf"], 248), _rgba(theme["leaf"], 240), curve=0.22)
        _branch(draw, rng, w * 1.01, h * 0.90, w * 0.26, 2.32, _rgba(theme["leaf"], 248), _rgba(theme["leaf"], 240), curve=0.22)
    _overlay(canvas, foliage)
    return canvas


SCENES = {
    "sunrise_lake": _scene_sunrise_lake,
    "mountain_dawn": _scene_mountain_dawn,
    "botanical": _scene_botanical,
    "sanctuary": _scene_sanctuary,
}


def select_theme(category: str, context: str = "") -> str:
    """Pick an illustrated scene/palette from category plus episode context."""
    category_key = plain_line(category).casefold()
    key = f"{category_key} {plain_line(context).casefold()}".strip()
    if any(word in key for word in ("relationship", "love", "marriage", "dating", "friendship", "parenting", "parent", "children", "family")):
        return "rose_dusk"
    if any(word in key for word in ("faith", "spirit", "prayer", "god", "soul", "sacred", "meditation", "devotion", "scripture")):
        return "sanctuary"
    if any(word in key for word in ("leader", "leadership", "business", "entrepreneur", "career", "work", "money", "finance", "wealth", "invest", "startup", "ambition", "success", "confidence", "betrayal", "rebuild", "identity", "resilience")):
        return "mountain_dawn"
    if any(word in key for word in ("health", "fitness", "body", "muscle", "food", "nutrition", "sleep", "circadian", "tired", "fatigue", "energy", "weight", "wellness", "wellbeing", "habit")):
        return "botanical_gold"
    if any(word in key for word in ("personal development", "growth", "mindset", "creativity", "purpose", "meaning", "courage")):
        return "mountain_dawn"
    if any(word in key for word in ("heal", "burnout", "rest", "recover", "peace", "anxiety", "grief", "loss", "hope")):
        return "dawn_lake"
    return "dawn_lake"


def reflection_question(category: str, context: str = "") -> str:
    category_key = plain_line(category).casefold()
    for needle, question in REFLECTION_QUESTIONS.items():
        if needle in category_key:
            return question
    context_key = f"{category_key} {plain_line(context).casefold()}".strip()
    for needles, question in REFLECTION_RULES:
        if any(needle in context_key for needle in needles):
            return question
    return DEFAULT_REFLECTION


# ------------------------------------------------------------------- metadata


def _seed(copy: Dict[str, Any]) -> int:
    material = "|".join(str(copy.get(key) or "") for key in ("episode_id", "title", "guest", "category"))
    return int(hashlib.sha256(material.encode("utf-8")).hexdigest()[:8], 16)


def carousel_specs(copy: Dict[str, Any], platform: str) -> list[Dict[str, str]]:
    """Describe one platform's tailored cover, key-idea and CTA slides."""
    profile = media_pack(platform)
    total = max(1, int(profile["slide_count"]) or CAROUSEL_LENGTHS.get(platform, DEFAULT_CAROUSEL_LENGTH))
    title = plain_line(copy.get("title")) or "Mirror Talk"
    guest = plain_line(copy.get("guest"))
    points = [plain_line(item) for item in (copy.get("key_points") or ())]
    if total == 1:
        hook = plain_line(copy.get("cover_hook")) or title
        subtitle = plain_line(copy.get("cover_subtitle"))
        alt = (
            f"{profile['label']} artwork for Mirror Talk: {hook}"
            + (f" — {subtitle}" if subtitle and subtitle.casefold() != hook.casefold() else "")
            + (f" with {guest}" if guest else "")
            + "."
        )[:300]
        return [{
            "index": 0,
            "total": 1,
            "kind": "cover",
            "label": profile["cta_label"],
            "alt_text": alt,
        }]
    key_count = max(1, total - 2)
    kinds = ["cover"] + ["point"] * key_count + ["cta"]
    slides: list[Dict[str, str]] = []
    for index, kind in enumerate(kinds):
        if kind == "cover":
            label = SLIDE_LABELS["cover"]
            hook = plain_line(copy.get("cover_hook")) or title
            subtitle = plain_line(copy.get("cover_subtitle"))
            alt = (
                f"{profile['label']} artwork: {hook}"
                + (f" — {subtitle}" if subtitle and subtitle.casefold() != hook.casefold() else "")
                + (f" with {guest}" if guest else "")
                + "."
            )[:300]
        elif kind == "point":
            point_number = index
            point_text = points[point_number - 1] if point_number - 1 < len(points) else ""
            label = f"Key idea {point_number}"
            alt = (
                f"Slide {index + 1} of {total}. Key idea {point_number} of {key_count}: {point_text}"
            )[:300]
        else:
            label = profile["cta_label"]
            alt = (
                f"Slide {index + 1} of {total} for {profile['label']}: {profile['cta_alt']}"
            )[:300]
        slides.append({
            "index": index,
            "total": total,
            "kind": kind,
            "label": label,
            "alt_text": alt,
        })
    return slides


# ------------------------------------------------------------------- layouts


class Poster:
    """Draw helper that renders at a supersampled scale then downsamples."""

    def __init__(self, final_size: tuple[int, int], *, scale: int = 2):
        self.final_size = final_size
        self.scale = scale
        self.w = final_size[0]
        self.h = final_size[1]
        self.W = self.w * scale
        self.H = self.h * scale
        self.portrait = self.h / self.w > 1.15
        self.landscape = self.w / self.h > 1.25
        self.square = not self.portrait and not self.landscape
        if self.portrait:
            self.margin = 84
        elif self.square:
            self.margin = 78
        else:
            self.margin = max(54, int(self.h * 0.096))

    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def box(self, *values: float) -> tuple[int, ...]:
        return tuple(int(round(value * self.scale)) for value in values)

    def font(self, size: float, *, weight: str = "regular", serif: bool = False):
        return Fonts.get(self.px(size), weight=weight, serif=serif)

    def text_width(self, draw: ImageDraw.ImageDraw, text: str, font, tracking: float = 0.0) -> float:
        return _text_width(draw, text, font, tracking * self.scale)

    def draw_text(self, draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill: tuple, *, tracking: float = 0.0, anchor: Optional[str] = None) -> None:
        if anchor:
            draw.text((self.px(x), self.px(y)), text, font=font, fill=fill, anchor=anchor)
            return
        _draw_tracked(draw, (self.px(x), self.px(y)), text, font, fill, tracking=tracking * self.scale)


@lru_cache(maxsize=48)
def _load_artwork(url: str) -> Optional[Image.Image]:
    """Load episode artwork from trusted podcast CDNs or generated local art."""
    url = str(url or "").strip()
    data: Optional[bytes] = None
    if url.startswith("file://"):
        try:
            path = Path(unquote(urlsplit(url).path)).resolve()
        except (ValueError, OSError):
            return None
        generated_root = Path(
            os.environ.get("MIRROR_TALK_SOCIAL_GENERATED_ART_DIR", "").strip() or "/tmp/mirror_talk_generated_art"
        ).resolve()
        if generated_root not in path.parents or not path.is_file():
            return None
        try:
            raw_bytes = path.read_bytes()
            image = Image.open(BytesIO(raw_bytes))
            image.load()
            image = image.convert("RGB")
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            return image
        except Exception:
            return None
    data = _artwork_bytes(url)
    if data is None:
        return None
    try:
        image = Image.open(BytesIO(data))
        image.load()
        image = image.convert("RGB")
        image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        return image
    except Exception:
        return None


def _artwork_bytes(url: str) -> Optional[bytes]:
    """Fetch and cache trusted https episode artwork bytes without re-encoding."""
    value = str(url or "").strip()
    if not value.startswith("https://"):
        return None
    try:
        host = (urlsplit(value).hostname or "").lower()
    except ValueError:
        return None
    if not host or not any(host == allowed or host.endswith("." + allowed) for allowed in ALLOWED_ART_HOSTS):
        return None
    cache_key = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    cache_path = ART_CACHE_DIR / f"{cache_key}.img"
    try:
        if cache_path.is_file() and cache_path.stat().st_size > 1024:
            return cache_path.read_bytes()
    except OSError:
        pass
    try:
        response = requests.get(
            value, timeout=(4, 12), stream=True,
            headers={"User-Agent": "MirrorTalkSocialBot/1.0"},
        )
        if not response.ok:
            return None
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > 12 * 1024 * 1024:
                return None
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            return None
        try:
            ART_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(data)
        except OSError:
            pass
        return data
    except requests.RequestException:
        return None


def episode_artwork_upload_bytes(url: str) -> bytes:
    """Return the actual trusted episode cover artwork bytes for publishing surfaces."""
    return _artwork_bytes(url) or b""


def _artwork_ambient_background(poster: Poster, artwork: Image.Image, variant: int = 0) -> Image.Image:
    """Heavily blurred, darkened photographic backdrop drawn from episode art."""
    width, height = poster.W, poster.H
    small_w = max(96, width // 6)
    small_h = max(96, height // 6)
    shift = ((variant % 3) - 1) * 0.06
    small = ImageOps.fit(
        artwork, (small_w, small_h), method=Image.Resampling.BILINEAR,
        centering=(min(0.75, max(0.25, 0.5 + shift)), 0.38),
    )
    small = small.filter(ImageFilter.GaussianBlur(radius=max(5, int(small_w * 0.065))))
    blurred = small.resize((width, height), Image.Resampling.BICUBIC).convert("RGB")
    tint = Image.new("RGB", (width, height), (19, 11, 24))
    graded = Image.blend(blurred, tint, 0.40)
    # Subtle top/bottom contrast bands so labels and footers stay legible.
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(layer)
    ldraw.rectangle((0, 0, width, int(height * 0.16)), fill=(12, 8, 18, 95))
    ldraw.rectangle((0, int(height * 0.80), width, height), fill=(12, 8, 18, 110))
    result = graded.convert("RGBA")
    result.alpha_composite(layer)
    return result


def _artwork_fullbleed_background(poster: Poster, artwork: Image.Image) -> Image.Image:
    """Full-bleed, lightly darkened bespoke artwork with our typography layered on top."""
    width, height = poster.W, poster.H
    fitted = ImageOps.fit(
        artwork, (width, height), method=Image.Resampling.LANCZOS, centering=(0.5, 0.46)
    ).convert("RGB")
    tint = Image.new("RGB", (width, height), (15, 10, 22))
    graded = Image.blend(fitted, tint, 0.20)
    result = graded.convert("RGBA")
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ldraw = ImageDraw.Draw(layer)
    ldraw.rectangle((0, 0, width, int(height * 0.17)), fill=(10, 7, 16, 105))
    result.alpha_composite(layer)
    return result


def _artwork_cover_canvas(
    poster: Poster,
    artwork: Image.Image,
    copy: Dict[str, Any],
    palette: Dict[str, tuple],
    index: int,
    total: int,
) -> Image.Image:
    """Compose the real episode artwork as a premium framed hero cover."""
    canvas = _artwork_ambient_background(poster, artwork, 0)
    draw = ImageDraw.Draw(canvas)
    width, height = poster.W, poster.H
    edition = plain_line(copy.get("edition_label")) or "NEW EPISODE"
    key_count = max(1, int(total) - 2)
    left = top = side = 0.0
    if poster.portrait:
        side = poster.w - 2 * poster.margin
        left = poster.margin
        top = (poster.h - side) / 2 - 24
        footer_y = poster.h - 92
    elif poster.square:
        side = poster.w - 2 * (poster.margin + 6)
        left = (poster.w - side) / 2
        top = (poster.h - side) / 2 - 14
        footer_y = poster.h - 58
    else:
        side = poster.h - 76
        left = (poster.w - side) / 2
        top = (poster.h - side) / 2

    # Soft shadow under the artwork.
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        poster.box(left - 10, top + 12, left + side + 10, top + side + 18),
        radius=poster.px(30), fill=(0, 0, 0, 185),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(poster.px(22)))
    canvas.alpha_composite(shadow)

    art_px = poster.px(side)
    resized = artwork.resize((art_px, art_px), Image.Resampling.LANCZOS).convert("RGBA")
    mask = Image.new("L", (art_px, art_px), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, art_px - 1, art_px - 1), radius=poster.px(26), fill=255
    )
    canvas.paste(resized, (poster.px(left), poster.px(top)), mask)
    _overlay(canvas, lambda d: d.rounded_rectangle(
        poster.box(left - 1, top - 1, left + side + 1, top + side + 1),
        radius=poster.px(26), outline=(255, 232, 204, 85), width=max(2, poster.px(1.4)),
    ))
    draw = ImageDraw.Draw(canvas)
    _draw_frame(canvas, poster)
    draw = ImageDraw.Draw(canvas)

    if poster.landscape:
        col_x = poster.margin
        col_right = poster.w - poster.margin
        center_y = poster.h * 0.38
        poster.draw_text(draw, col_x, center_y, edition, poster.font(15, weight="bold"), palette["accent"], tracking=2.6)
        if total > 1:
            poster.draw_text(draw, col_x, center_y + 28, f"{index + 1:02d} / {total:02d}", poster.font(14, weight="bold"), palette["muted"], tracking=2.2)
            prompt = "SWIPE FOR " + str(key_count) + " KEY IDEA" + ("S" if key_count != 1 else "")
            poster.draw_text(draw, col_x, center_y + 62, prompt, poster.font(13, weight="bold"), palette["peach"], tracking=1.8)
            poster.draw_text(draw, col_x, center_y + 84, "→", poster.font(26, weight="bold"), palette["accent"])
        poster.draw_text(draw, col_right, center_y + 6, "mirrortalkpodcast.com", poster.font(15, weight="bold"), palette["cream"], tracking=0.4, anchor="ra")
        return canvas

    m = poster.margin
    label_y = 92 if poster.portrait else 40
    poster.draw_text(draw, m, label_y, edition, poster.font(14.5, weight="bold"), palette["accent"], tracking=2.6)
    if total > 1:
        poster.draw_text(draw, poster.w - m, label_y, f"{index + 1:02d} / {total:02d}", poster.font(14, weight="bold"), palette["muted"], tracking=2.2, anchor="ra")
    if total > 1:
        swipe_text = f"SWIPE FOR {key_count} KEY IDEA{'S' if key_count != 1 else ''}  →"
        poster.draw_text(draw, m, footer_y, swipe_text, poster.font(18 if poster.portrait else 16, weight="bold"), palette["accent"], tracking=1.8)
    poster.draw_text(
        draw, poster.w - m, footer_y + (2 if poster.portrait else 1), "mirrortalkpodcast.com",
        poster.font(19 if poster.portrait else 16, weight="bold"), palette["cream"], tracking=0.3, anchor="ra",
    )
    return canvas


def _palette(theme: Dict[str, Any]) -> Dict[str, tuple]:
    return {
        "cream": (255, 248, 239),
        "peach": (255, 220, 200),
        "soft": (235, 222, 212),
        "muted": (206, 190, 178),
        "accent": theme["accent"],
        "gold": (240, 198, 124),
        "orange": (255, 116, 54),
    }


def _art_size(poster: Poster) -> tuple[int, int]:
    return poster.W, poster.H


def _focal_for(poster: Poster, variant: int) -> tuple[float, float]:
    if poster.landscape:
        us = (0.755, 0.80, 0.72, 0.82, 0.74)
        return us[variant % len(us)], 0.42
    if poster.square:
        us = (0.70, 0.30, 0.76, 0.26, 0.50)
        return us[variant % len(us)], 0.195
    us = (0.69, 0.31, 0.75, 0.27, 0.50)
    return us[variant % len(us)], 0.205


def _base_art(poster: Poster, theme_key: str, seed: int, variant: int) -> Image.Image:
    theme = THEMES[theme_key]
    rng = random.Random(seed + variant * 7919)
    canvas = SCENES[theme["scene"]](poster.W, poster.H, theme, rng, _focal_for(poster, variant))
    return canvas


def _apply_scrim(canvas: Image.Image, poster: Poster) -> None:
    width, height = canvas.size
    if poster.landscape:
        stops = ((0.0, 238), (0.42, 226), (0.62, 158), (0.78, 28), (1.0, 0))
        alpha = _horizontal_alpha_strip(1024, stops).resize((width, 1), Image.Resampling.BILINEAR).resize((width, height), Image.Resampling.NEAREST)
        scrim = Image.new("RGBA", (width, height), (9, 7, 16, 255))
        scrim.putalpha(alpha)
        canvas.alpha_composite(scrim)
        # Soft top and bottom framing gradients.
        top = _vertical_alpha_strip(256, ((0.0, 110), (0.28, 0), (1.0, 0))).resize((1, height // 2), Image.Resampling.BILINEAR).resize((width, height // 2), Image.Resampling.NEAREST)
        top_layer = Image.new("RGBA", (width, height // 2), (9, 7, 16, 255))
        top_layer.putalpha(top)
        canvas.alpha_composite(top_layer, (0, 0))
    else:
        if poster.square:
            stops = ((0.0, 72), (0.10, 0), (0.20, 22), (0.29, 122), (0.38, 204), (0.52, 226), (1.0, 232))
        else:
            stops = ((0.0, 82), (0.11, 0), (0.21, 22), (0.30, 118), (0.38, 198), (0.50, 224), (1.0, 232))
        alpha = _vertical_alpha_strip(1024, stops).resize((1, height), Image.Resampling.BILINEAR).resize((width, height), Image.Resampling.NEAREST)
        scrim = Image.new("RGBA", (width, height), (9, 7, 16, 255))
        scrim.putalpha(alpha)
        canvas.alpha_composite(scrim)


def _draw_logo(canvas: Image.Image, poster: Poster, x: float, y: float, size: float) -> None:
    """Draw the actual Mirror Talk heart logo inside a crisp cream brand badge."""
    size_px = poster.px(size)
    left, top = poster.px(x), poster.px(y)
    draw = ImageDraw.Draw(canvas)
    draw.ellipse(
        (left, top, left + size_px, top + size_px),
        fill=(255, 246, 236, 255),
        outline=(255, 137, 82, 255),
        width=max(2, int(size_px * 0.030)),
    )
    if LOGO_PATH.exists():
        try:
            logo = Image.open(LOGO_PATH).convert("RGBA")
            inner = max(8, int(size_px * 0.84))
            logo = ImageOps.contain(logo, (inner, inner), method=Image.Resampling.LANCZOS)
            offset_x = left + (size_px - logo.width) // 2
            offset_y = top + (size_px - logo.height) // 2
            canvas.alpha_composite(logo, (offset_x, offset_y))
            return
        except Exception:
            pass
    draw.ellipse(
        (left + size_px * 0.24, top + size_px * 0.24, left + size_px * 0.76, top + size_px * 0.76),
        outline=(255, 116, 54, 255), width=max(2, size_px // 14),
    )


def _draw_brand_header(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    poster: Poster,
    palette: Dict[str, tuple],
    *,
    compact: bool = False,
) -> None:
    if poster.landscape:
        m = poster.margin
        logo = 72 if not compact else 62
        top = 34
        _draw_logo(canvas, poster, m, top, logo)
        word_x = m + logo + 18
        word_size = 29 if not compact else 25
        poster.draw_text(draw, word_x, top + (11 if not compact else 10), "MIRROR TALK", poster.font(word_size, weight="black"), palette["cream"], tracking=1.4)
        poster.draw_text(draw, word_x, top + (46 if not compact else 42), "SOULFUL CONVERSATIONS", poster.font(11.5, weight="bold"), palette["muted"], tracking=2.4)
        return
    if poster.square:
        m, top, logo = poster.margin, 48, 88
        word_size, sub_size, word_y, sub_y = 30, 13.5, top + 14, top + 51
    else:
        m, top, logo = poster.margin, 56, 98
        word_size, sub_size, word_y, sub_y = 33, 15, top + 17, top + 60
    _draw_logo(canvas, poster, m, top, logo)
    word_x = m + logo + 20
    poster.draw_text(draw, word_x, word_y, "MIRROR TALK", poster.font(word_size, weight="black"), palette["cream"], tracking=1.6)
    poster.draw_text(draw, word_x, sub_y, "SOULFUL CONVERSATIONS", poster.font(sub_size, weight="bold"), palette["muted"], tracking=2.8)


def _pill_width(draw: ImageDraw.ImageDraw, poster: Poster, text: str, size: float, tracking: float, pad_x: float) -> float:
    font = poster.font(size, weight="bold")
    return _text_width(draw, text, font, tracking * poster.scale) / poster.scale + pad_x * 2


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    poster: Poster,
    text: str,
    x: float,
    y: float,
    *,
    size: float = 15,
    fg: tuple = (255, 220, 200),
    outline: tuple = (255, 116, 54),
    bg: Optional[tuple] = None,
    align_right: bool = False,
    tracking: float = 1.4,
    height: Optional[float] = None,
    pad_x: float = 20,
) -> float:
    font = poster.font(size, weight="bold")
    text_w = _text_width(draw, text, font, tracking * poster.scale) / poster.scale
    pill_h = height or (size + 26)
    pill_w = text_w + pad_x * 2
    left = x - pill_w if align_right else x
    box = poster.box(left, y, left + pill_w, y + pill_h)
    draw.rounded_rectangle(box, radius=poster.px(pill_h / 2), fill=bg, outline=outline, width=max(2, poster.px(1.6)))
    text_y = y + (pill_h - size * 1.22) / 2 - 1
    _draw_tracked(draw, (poster.px(left + pad_x), poster.px(text_y)), text, font, fg, tracking=tracking * poster.scale)
    return pill_w


def _draw_waveform(draw: ImageDraw.ImageDraw, poster: Poster, x: float, baseline: float, width: float, color: tuple, *, bars: int = 26, amplitude: float = 20) -> None:
    gap = 5.0
    bar_w = max(2.5, (width - gap * (bars - 1)) / bars)
    for index in range(bars):
        lift = 10 + amplitude * abs((index % 7) - 3) / 3 + (amplitude * 0.24 if index % 3 == 0 else 0)
        left = x + index * (bar_w + gap)
        box = poster.box(left, baseline - lift, left + bar_w, baseline + lift)
        draw.rounded_rectangle(box, radius=max(1, poster.px(bar_w / 2)), fill=color)


def _draw_frame(canvas: Image.Image, poster: Poster) -> None:
    draw = ImageDraw.Draw(canvas)
    inset = 18 if poster.landscape else 24
    box = poster.box(inset, inset, poster.w - inset, poster.h - inset)
    draw.rounded_rectangle(box, radius=poster.px(18), outline=(255, 240, 220, 32), width=max(2, poster.px(1)))
    # Corner ticks.
    tick = 18
    for cx, cy, dx, dy in (
        (inset + 22, inset + 22, 1, 1),
        (poster.w - inset - 22, inset + 22, -1, 1),
        (inset + 22, poster.h - inset - 22, 1, -1),
        (poster.w - inset - 22, poster.h - inset - 22, -1, -1),
    ):
        draw.line(poster.box(cx, cy, cx + dx * tick, cy), fill=(255, 200, 150, 120), width=max(2, poster.px(1.5)))
        draw.line(poster.box(cx, cy, cx, cy + dy * tick), fill=(255, 200, 150, 120), width=max(2, poster.px(1.5)))


def _bottom_row_y(poster: Poster) -> float:
    if poster.portrait:
        return poster.h - 78
    if poster.square:
        return poster.h - 58
    return poster.h - 54


def _draw_slim_footer(canvas: ImageDraw.ImageDraw, poster: Poster, palette: Dict[str, tuple]) -> None:
    """Minimal footer: only the site address, avoiding any repeated wordmark."""
    m = poster.margin
    y = _bottom_row_y(poster)
    poster.draw_text(
        canvas, m, y, "mirrortalkpodcast.com",
        poster.font(18 if poster.portrait else 16 if poster.square else 15, weight="bold"),
        palette["cream"], tracking=0.2,
    )


def _draw_top_meta(
    draw: ImageDraw.ImageDraw, poster: Poster, palette: Dict[str, tuple],
    edition: str, index: int, total: int,
) -> None:
    text = f"{edition}  ·  {index + 1:02d} / {total:02d}" if total > 1 else edition
    y = 70 if poster.portrait else 56 if poster.square else 44
    poster.draw_text(
        draw, poster.w - poster.margin, y, text, poster.font(13.5, weight="bold"),
        palette["peach"], tracking=2.0, anchor="ra",
    )


def _carousel_badge(draw: ImageDraw.ImageDraw, poster: Poster, palette: Dict[str, tuple], index: int, total: int, *, right: bool = True) -> None:
    """Quiet tracked slide counter; no pill chrome."""
    if total <= 1:
        return
    text = f"{index + 1:02d} / {total:02d}"
    if poster.landscape:
        poster.draw_text(draw, poster.w - poster.margin, 48, text, poster.font(14, weight="bold"), palette["muted"], tracking=2.0, anchor="ra")
    elif poster.square:
        poster.draw_text(draw, poster.w - poster.margin, 56, text, poster.font(14, weight="bold"), palette["muted"], tracking=2.0, anchor="ra")
    else:
        poster.draw_text(draw, poster.w - poster.margin, 68, text, poster.font(14, weight="bold"), palette["muted"], tracking=2.0, anchor="ra")


def _swipe_hint(draw: ImageDraw.ImageDraw, poster: Poster, palette: Dict[str, tuple], index: int, total: int) -> None:
    if total <= 1 or index >= total - 1:
        return
    y = _bottom_row_y(poster)
    poster.draw_text(
        draw, poster.w - poster.margin, y, "SWIPE  →",
        poster.font(17 if poster.portrait else 15, weight="bold"), palette["accent"],
        tracking=2.0, anchor="ra",
    )


def _split_cover_title(title: str) -> tuple[str, str]:
    value = plain_line(title)
    for sep in (":", "? ", " — ", " – ", " - "):
        index = value.find(sep)
        if index < 0:
            continue
        if sep == "? ":
            left, right = value[: index + 1].strip(), value[index + 2 :].strip()
        elif sep == ":":
            left, right = value[:index].strip(), value[index + 1 :].strip()
        else:
            left, right = value[:index].strip(), value[index + len(sep) :].strip()
        if len(left) >= 8 and len(right) >= 10:
            return left, right
    return value, ""


def _draw_cover(canvas: Image.Image, poster: Poster, copy: Dict[str, Any], palette: Dict[str, tuple], index: int, total: int) -> None:
    draw = ImageDraw.Draw(canvas)
    _draw_brand_header(canvas, draw, poster, palette)
    m = poster.margin
    edition = plain_line(copy.get("edition_label")) or "NEW EPISODE"
    category = plain_line(copy.get("category"))
    guest = plain_line(copy.get("guest"))
    is_series = bool(copy.get("is_series"))
    title = plain_line(copy.get("title")) or "Mirror Talk"
    hook = plain_line(copy.get("cover_hook")) or title
    subtitle = plain_line(copy.get("cover_subtitle"))
    if not subtitle and hook == title:
        hook, subtitle = _split_cover_title(title)
    key_count = max(1, int(total) - 2)

    if poster.landscape:
        _draw_top_meta(draw, poster, palette, edition, index, total)
        col_w = poster.w * 0.58 - m
        eyebrow = category.upper() if category else ("MIRROR TALK SERIES" if is_series else "MIRROR TALK CONVERSATION")
        eyebrow_y = poster.h * 0.245
        poster.draw_text(draw, m, eyebrow_y, _clip_line(eyebrow, 46), poster.font(16, weight="bold"), palette["accent"], tracking=2.4)
        lines, font, size = _fit_text(draw, hook, poster.px(col_w), 3, poster.px(50), poster.px(30), serif=True, weight="bold", step=poster.scale)
        y = eyebrow_y + 38
        line_h = size / poster.scale * 1.10
        for line in lines:
            poster.draw_text(draw, m, y, line, font, palette["cream"])
            y += line_h
        if subtitle:
            sub_lines, sub_font, sub_size = _fit_text(draw, subtitle, poster.px(col_w), 2, poster.px(24), poster.px(16), serif=False, weight="bold", step=poster.scale)
            y += 8
            for line in sub_lines:
                poster.draw_text(draw, m, y, line, sub_font, palette["peach"])
                y += sub_size / poster.scale * 1.22
        y += 10
        draw.line(poster.box(m, y, m + 74, y), fill=palette["gold"], width=poster.px(3))
        y += 18
        guest_line = "A Mirror Talk series" if is_series else (f"with {guest}" if guest else "")
        if guest_line:
            poster.draw_text(draw, m, y, guest_line[:62], poster.font(23, weight="bold"), palette["peach"])
        footer_site_y = poster.h - 78
        footer_cta_y = footer_site_y - 28
        cta_font = poster.font(13.5, weight="bold")
        site_font = poster.font(24, weight="bold")
        poster.draw_text(draw, m, footer_cta_y, "LISTEN WHEREVER YOU GET YOUR PODCASTS", cta_font, palette["accent"], tracking=1.9)
        poster.draw_text(draw, m, footer_site_y, "mirrortalkpodcast.com", site_font, palette["cream"])
        site_width = _text_width(draw, "mirrortalkpodcast.com", site_font) / poster.scale
        cta_width = _text_width(draw, "LISTEN WHEREVER YOU GET YOUR PODCASTS", cta_font, 1.9 * poster.scale) / poster.scale
        _draw_waveform(draw, poster, m + max(site_width, cta_width) + 34, footer_site_y + 10, 118, palette["accent"], bars=18, amplitude=14)
        if total > 1:
            swipe_text = f"SWIPE FOR {key_count} KEY IDEA{'S' if key_count != 1 else ''}  →"
            poster.draw_text(draw, poster.w - m, poster.h - 86, swipe_text, poster.font(14, weight="bold"), palette["accent"], tracking=1.6, anchor="ra")
        return

    _draw_top_meta(draw, poster, palette, edition, index, total)

    content_w = poster.w - 2 * m
    if poster.portrait:
        eyebrow_y, hook_top, hook_max, hook_min, hook_lines = 456, 504, 86, 56, 4
        sub_max_size, sub_min_size, guest_size = 33, 22, 31
        footer_margin, site_size = 86, 28
    else:
        eyebrow_y, hook_top, hook_max, hook_min, hook_lines = 350, 394, 74, 48, 3
        sub_max_size, sub_min_size, guest_size = 29, 20, 27
        footer_margin, site_size = 72, 25

    eyebrow = category.upper() if category else ("MIRROR TALK SERIES" if is_series else "MIRROR TALK CONVERSATION")
    poster.draw_text(draw, m, eyebrow_y, _clip_line(eyebrow, 46), poster.font(20, weight="bold"), palette["accent"], tracking=2.8)
    lines, font, size = _fit_text(draw, hook, poster.px(content_w), hook_lines, poster.px(hook_max), poster.px(hook_min), serif=True, weight="bold", step=poster.scale)
    y = hook_top
    line_h = (size / poster.scale) * 1.10
    for line in lines:
        poster.draw_text(draw, m, y, line, font, palette["cream"])
        y += line_h
    if subtitle:
        sub_lines, sub_font, sub_size = _fit_text(draw, subtitle, poster.px(content_w), 2, poster.px(sub_max_size), poster.px(sub_min_size), serif=False, weight="bold", step=poster.scale)
        y += 10
        for line in sub_lines:
            poster.draw_text(draw, m, y, line, sub_font, palette["peach"])
            y += (sub_size / poster.scale) * 1.22
    y += 12
    draw.line(poster.box(m, y, m + 88, y), fill=palette["gold"], width=poster.px(3.5))
    y += 22
    guest_line = "A Mirror Talk series" if is_series else (f"with {guest}" if guest else "")
    if guest_line:
        poster.draw_text(draw, m, y, guest_line[:56], poster.font(guest_size, weight="bold"), palette["peach"])

    footer_site_y = poster.h - footer_margin - 24
    cta_y = footer_site_y - 42
    wave_base = cta_y - 34
    _draw_waveform(draw, poster, m, wave_base, 220 if poster.portrait else 190, palette["accent"], bars=26, amplitude=17 if poster.portrait else 15)
    poster.draw_text(draw, m, cta_y, "LISTEN WHEREVER YOU GET YOUR PODCASTS", poster.font(16, weight="bold"), palette["accent"], tracking=1.8)
    poster.draw_text(draw, m, footer_site_y, "mirrortalkpodcast.com", poster.font(site_size, weight="bold"), palette["cream"])
    if total > 1:
        swipe_text = f"SWIPE FOR {key_count} KEY IDEA{'S' if key_count != 1 else ''}  →"
        poster.draw_text(draw, poster.w - m, footer_site_y + 4, swipe_text, poster.font(15, weight="bold"), palette["accent"], tracking=1.7, anchor="ra")


def _draw_point(canvas: Image.Image, poster: Poster, copy: Dict[str, Any], palette: Dict[str, tuple], index: int, total: int) -> None:
    draw = ImageDraw.Draw(canvas)
    _draw_brand_header(canvas, draw, poster, palette)
    _carousel_badge(draw, poster, palette, index, total)
    m = poster.margin
    key_count = max(1, int(total) - 2)
    point_number = max(1, index)
    points = list(copy.get("key_points") or ())
    point_text = plain_line(points[point_number - 1]) if point_number - 1 < len(points) else ""
    if not point_text:
        point_text = plain_line(copy.get("quote")) or "Every conversation is an invitation to see yourself a little more clearly."
    content_w = (poster.w * 0.58 - m) if poster.landscape else (poster.w - 2 * m)

    if poster.portrait:
        numeral_size, numeral_top, numeral_right = 190, 166, poster.w - m
        eyebrow_y, rule_y, area_top, area_bottom = 462, 496, 520, poster.h - 188
        max_size, min_size, max_lines = 62, 32, 6
    elif poster.square:
        numeral_size, numeral_top, numeral_right = 150, 142, poster.w - m
        eyebrow_y, rule_y, area_top, area_bottom = 338, 370, 392, poster.h - 158
        max_size, min_size, max_lines = 54, 30, 5
    else:
        numeral_size, numeral_top, numeral_right = 136, 108, poster.w - m
        eyebrow_y = poster.h * 0.215
        rule_y, area_top, area_bottom = eyebrow_y + 32, eyebrow_y + 54, poster.h - 96
        max_size, min_size, max_lines = 44, 22, 5
    numeral_font = poster.font(numeral_size, serif=True, weight="bold")
    poster.draw_text(
        draw, numeral_right, numeral_top, f"{point_number:02d}",
        numeral_font, _mix((255, 138, 82), (24, 12, 22), 0.70), anchor="ra",
    )

    eyebrow = f"KEY IDEA {point_number:02d}  ·  {point_number} OF {key_count}"
    poster.draw_text(draw, m, eyebrow_y, eyebrow, poster.font(20 if not poster.landscape else 16, weight="bold"), palette["accent"], tracking=2.8 if not poster.landscape else 2.4)
    draw.line(poster.box(m, rule_y, m + 72, rule_y), fill=palette["gold"], width=poster.px(3.2))

    lines, font, size, line_h = _fit_paragraph(
        draw, point_text, content_w, max(40, area_bottom - area_top), max_lines, max_size, min_size,
        scale=poster.scale, serif=True, weight="bold", line_factor=1.28,
    )
    block_h = len(lines) * line_h
    start_y = area_top + max(0.0, (area_bottom - area_top - block_h) * 0.40)
    y = start_y
    for line in lines:
        poster.draw_text(draw, m, y, line, font, palette["cream"])
        y += line_h
    rule2_y = min(area_bottom - 2, y + 26)
    if rule2_y > y + 8:
        draw.line(poster.box(m, rule2_y, m + 56, rule2_y), fill=palette["gold"], width=poster.px(2.5))
    _draw_slim_footer(draw, poster, palette)
    _swipe_hint(draw, poster, palette, index, total)


def _draw_icon(draw: ImageDraw.ImageDraw, poster: Poster, kind: str, cx: float, cy: float, size: float, color: tuple) -> None:
    """Draw simple, crisp vector action icons for the final CTA slide."""
    r = size / 2.0
    if kind == "heart":
        circle = r * 0.52
        draw.ellipse(poster.box(cx - r * 0.92, cy - r * 0.72, cx - r * 0.92 + circle * 2, cy - r * 0.72 + circle * 2), fill=color)
        draw.ellipse(poster.box(cx + r * 0.92 - circle * 2, cy - r * 0.72, cx + r * 0.92, cy - r * 0.72 + circle * 2), fill=color)
        draw.polygon(poster.box(cx - r * 1.06, cy - r * 0.18, cx + r * 1.06, cy - r * 0.18, cx, cy + r * 1.08), fill=color)
    elif kind == "bookmark":
        top, bottom, half = cy - r, cy + r, r * 0.74
        notch = cy + r * 0.34
        draw.polygon(
            poster.box(cx - half, top, cx + half, top, cx + half, bottom, cx, notch, cx - half, bottom),
            fill=color,
        )
    elif kind == "share":
        width = max(2, poster.px(r * 0.24))
        draw.line(poster.box(cx - r * 0.86, cy + r * 0.80, cx + r * 0.56, cy - r * 0.62), fill=color, width=width)
        draw.polygon(
            poster.box(cx + r * 0.88, cy - r * 0.94, cx + r * 0.14, cy - r * 0.82, cx + r * 0.76, cy - r * 0.08),
            fill=color,
        )
        draw.line(poster.box(cx - r * 0.92, cy + r * 0.32, cx - r * 0.92, cy + r * 0.84, cx - r * 0.38, cy + r * 0.84), fill=color, width=width)
    elif kind == "bell":
        draw.pieslice(poster.box(cx - r * 0.92, cy - r * 1.08, cx + r * 0.92, cy + r * 0.76), 180, 360, fill=color)
        draw.rounded_rectangle(poster.box(cx - r * 0.92, cy - r * 0.16, cx + r * 0.92, cy + r * 0.70), radius=poster.px(r * 0.18), fill=color)
        draw.rounded_rectangle(poster.box(cx - r * 1.06, cy + r * 0.58, cx + r * 1.06, cy + r * 0.82), radius=poster.px(r * 0.12), fill=color)
        draw.ellipse(poster.box(cx - r * 0.24, cy + r * 0.86, cx + r * 0.24, cy + r * 1.34), fill=color)
        draw.ellipse(poster.box(cx - r * 0.20, cy - r * 1.28, cx + r * 0.20, cy - r * 0.88), fill=color)
    else:
        draw.ellipse(poster.box(cx - r, cy - r, cx + r, cy + r), outline=color, width=max(2, poster.px(r * 0.2)))


_CTA_ACTIONS = (
    ("heart", "Like", "Show this conversation some love"),
    ("bookmark", "Save", "Keep it for a moment you need it"),
    ("share", "Share", "Send it to someone who needs it"),
    ("bell", "Subscribe", "New episodes every week"),
)


def _draw_cta_action(
    draw: ImageDraw.ImageDraw,
    poster: Poster,
    palette: Dict[str, tuple],
    x: float,
    y: float,
    width: float,
    height: float,
    *,
    icon: str,
    label: str,
    detail: str,
    icon_radius: float,
    label_size: float,
    detail_size: float,
    top_rule: bool = True,
) -> None:
    if top_rule:
        draw.line(
            poster.box(x, y, x + width, y),
            fill=_mix(palette["accent"], (40, 26, 28), 0.38),
            width=max(2, poster.px(1.4)),
        )
    content_top = y + (14 if top_rule else 0)
    content_h = height - (14 if top_rule else 0)
    cy = content_top + content_h / 2 - 4
    cx = x + icon_radius
    draw.ellipse(
        poster.box(cx - icon_radius, cy - icon_radius, cx + icon_radius, cy + icon_radius),
        outline=palette["accent"], width=max(2, poster.px(1.8)),
    )
    _draw_icon(draw, poster, icon, cx, cy, icon_radius * 0.84, palette["accent"])
    text_x = x + icon_radius * 2 + 18
    label_font = poster.font(label_size, weight="black")
    detail_font = poster.font(detail_size, weight="regular")
    block_h = label_size * 1.14 + detail_size * 1.30
    top = cy - block_h / 2 - 2
    poster.draw_text(draw, text_x, top, label, label_font, palette["cream"])
    poster.draw_text(draw, text_x, top + label_size * 1.14, detail, detail_font, palette["soft"])


def _draw_cta(canvas: Image.Image, poster: Poster, copy: Dict[str, Any], palette: Dict[str, tuple], index: int, total: int) -> None:
    draw = ImageDraw.Draw(canvas)
    _carousel_badge(draw, poster, palette, index, total)
    m = poster.margin
    actions = list(_CTA_ACTIONS)

    def draw_lockup(x: float, y: float, badge: float, word_size: float, sub_size: float) -> None:
        word_font = poster.font(word_size, weight="black")
        sub_font = poster.font(sub_size, weight="bold")
        word_w = _text_width(draw, "MIRROR TALK", word_font, 2.0 * poster.scale) / poster.scale
        sub_w = _text_width(draw, "SOULFUL CONVERSATIONS", sub_font, 3.0 * poster.scale) / poster.scale
        gap = badge * 0.20
        pad_x, pad_y = 20, badge * 0.16
        plaque_right = x + badge + gap + max(word_w, sub_w) + pad_x
        _overlay(canvas, lambda d: d.rounded_rectangle(
            poster.box(x - pad_x, y - pad_y, plaque_right, y + badge + pad_y),
            radius=poster.px(badge * 0.28),
            fill=(14, 10, 20, 185),
            outline=(255, 226, 198, 58),
            width=max(2, poster.px(1.4)),
        ))
        _draw_logo(canvas, poster, x, y, badge)
        word_x = x + badge + gap
        poster.draw_text(draw, word_x, y + badge * 0.16, "MIRROR TALK", word_font, palette["cream"], tracking=2.0)
        poster.draw_text(draw, word_x, y + badge * 0.62, "SOULFUL CONVERSATIONS", sub_font, palette["muted"], tracking=3.0)

    if poster.landscape:
        draw_lockup(m, 118, 72, 28, 12)
        col_w = poster.w * 0.50 - m
        eyebrow_y = 224
        poster.draw_text(draw, m, eyebrow_y, "KEEP THE CONVERSATION GOING", poster.font(15, weight="bold"), palette["accent"], tracking=2.4)
        lines, font, size = _fit_text(draw, "If this spoke to you, pass it on.", poster.px(col_w), 2, poster.px(37), poster.px(26), serif=True, weight="bold", step=poster.scale)
        y = eyebrow_y + 36
        for line in lines:
            poster.draw_text(draw, m, y, line, font, palette["cream"])
            y += (size / poster.scale) * 1.14
        y += 8
        poster.draw_text(draw, m, min(y, poster.h - 190), "Thank you for keeping the conversation alive.", poster.font(16, serif=True), palette["soft"])
        footer_site_y = poster.h - 78
        footer_cta_y = footer_site_y - 27
        site_font = poster.font(24, weight="bold")
        cta_font = poster.font(13.5, weight="bold")
        poster.draw_text(draw, m, footer_cta_y, "LISTEN WHEREVER YOU GET YOUR PODCASTS", cta_font, palette["accent"], tracking=1.8)
        poster.draw_text(draw, m, footer_site_y, "mirrortalkpodcast.com", site_font, palette["cream"])
        site_width = _text_width(draw, "mirrortalkpodcast.com", site_font) / poster.scale
        cta_width = _text_width(draw, "LISTEN WHEREVER YOU GET YOUR PODCASTS", cta_font, 1.8 * poster.scale) / poster.scale
        _draw_waveform(draw, poster, m + max(site_width, cta_width) + 26, footer_site_y + 10, 104, palette["accent"], bars=18, amplitude=13)
        grid_x = poster.w * 0.56
        grid_w = poster.w - m - grid_x
        row_h = 84
        total_h = 4 * row_h
        top = max(96, (poster.h - total_h) / 2 - 4)
        _overlay(canvas, lambda d: d.rounded_rectangle(
            poster.box(grid_x - 22, top - 22, grid_x + grid_w + 22, top + total_h + 20),
            radius=poster.px(24), fill=(13, 9, 18, 185), outline=(255, 226, 198, 48), width=max(2, poster.px(1.3)),
        ))
        for row, (icon, label, detail) in enumerate(actions):
            _draw_cta_action(
                draw, poster, palette, grid_x, top + row * row_h, grid_w, row_h,
                icon=icon, label=label, detail=detail,
                icon_radius=21, label_size=20, detail_size=14.5, top_rule=row > 0,
            )
        return

    if poster.portrait:
        draw_lockup(m, 206, 112, 39, 15)
        eyebrow_y, headline_y, headline_size, headline_line = 392, 438, 68, 78
        grid_top, row_h, row_gap = 654, 146, 20
        thanks_y = 1016
        footer_margin, site_size = 86, 28
        icon_radius, label_size, detail_size = 30, 28, 19.5
        gap_x = 28
    else:
        draw_lockup(m, 158, 92, 33, 13.5)
        eyebrow_y, headline_y, headline_size, headline_line = 300, 342, 54, 64
        grid_top, row_h, row_gap = 514, 122, 16
        thanks_y = 820
        footer_margin, site_size = 72, 25
        icon_radius, label_size, detail_size = 26, 24, 16.5
        gap_x = 28

    poster.draw_text(draw, m, eyebrow_y, "KEEP THE CONVERSATION GOING", poster.font(19 if poster.portrait else 17, weight="bold"), palette["accent"], tracking=2.7)
    headline_font = poster.font(headline_size, serif=True, weight="bold")
    poster.draw_text(draw, m, headline_y, "If this spoke to you,", headline_font, palette["cream"])
    poster.draw_text(draw, m, headline_y + headline_line, "pass it on.", headline_font, palette["cream"])

    content_w = poster.w - 2 * m
    cell_w = (content_w - gap_x) / 2
    for position, (icon, label, detail) in enumerate(actions):
        row, column = divmod(position, 2)
        _draw_cta_action(
            draw, poster, palette,
            m + column * (cell_w + gap_x), grid_top + row * (row_h + row_gap), cell_w, row_h,
            icon=icon, label=label, detail=detail,
            icon_radius=icon_radius, label_size=label_size, detail_size=detail_size,
        )
    poster.draw_text(draw, m, thanks_y, "Thank you for keeping the conversation alive.", poster.font(24 if poster.portrait else 21, serif=True), palette["soft"])

    footer_site_y = poster.h - footer_margin - 24
    cta_y = footer_site_y - 42
    wave_base = cta_y - 34
    _draw_waveform(draw, poster, m, wave_base, 220 if poster.portrait else 190, palette["accent"], bars=26, amplitude=17 if poster.portrait else 15)
    poster.draw_text(draw, m, cta_y, "LISTEN WHEREVER YOU GET YOUR PODCASTS", poster.font(16, weight="bold"), palette["accent"], tracking=1.8)
    poster.draw_text(draw, m, footer_site_y, "mirrortalkpodcast.com", poster.font(site_size, weight="bold"), palette["cream"])


def _clip_line(text: str, limit: int) -> str:
    text = plain_line(text)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def _wrap_text_px(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    return _wrap(draw, plain_line(text), font, max_width)


def _trim_lines(draw: ImageDraw.ImageDraw, lines: list[str], font, max_width: int, max_lines: int) -> list[str]:
    if len(lines) <= max_lines:
        return lines
    kept = lines[:max_lines]
    if kept:
        last = kept[-1].rstrip(" ,.;:")
        while last and draw.textlength(last + "…", font=font) > max_width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        kept[-1] = (last or kept[-1][:1]) + "…"
    return kept


LAYOUTS = {
    "cover": _draw_cover,
    "point": _draw_point,
    "cta": _draw_cta,
}


# ------------------------------------------------------------------ public API


def _render_png(copy: Dict[str, Any], platform: str, kind: str, index: int, total: int) -> bytes:
    size = PLATFORM_SIZES.get(platform, PLATFORM_SIZES["instagram"])
    poster = Poster(size, scale=2)
    category = plain_line(copy.get("category"))
    context = " ".join([
        plain_line(copy.get("title")), plain_line(copy.get("cover_hook")),
        plain_line(copy.get("cover_subtitle")), plain_line(copy.get("story_text")),
        " ".join(plain_line(item) for item in (copy.get("key_points") or ())),
    ])
    theme_key = select_theme(category, context)
    palette = _palette(THEMES[theme_key])
    artwork_url = plain_line(copy.get("artwork_url"))
    artwork = _load_artwork(artwork_url) if artwork_url else None
    generated_art = artwork_url.startswith("file://")
    art_arm = plain_line(copy.get("art_arm"))
    seed = _seed(copy)
    variant = index % 5
    if kind == "cover" and artwork is not None and not generated_art and art_arm != "immersive":
        canvas = _artwork_cover_canvas(poster, artwork, copy, palette, index, total)
        final = canvas.convert("RGB").resize((poster.w, poster.h), Image.Resampling.LANCZOS)
        output = BytesIO()
        final.save(output, format="PNG", compress_level=6)
        return output.getvalue()
    if artwork is not None:
        if kind == "cover" and (generated_art or art_arm == "immersive"):
            art = _artwork_fullbleed_background(poster, artwork)
        else:
            art = _artwork_ambient_background(poster, artwork, variant)
    else:
        art = _base_art(poster, theme_key, seed, variant)
    _texture(art, seed + index * 31)
    canvas = art.copy()
    _apply_scrim(canvas, poster)
    _draw_frame(canvas, poster)
    copy_with_platform = dict(copy)
    copy_with_platform["platform"] = platform
    draw = ImageDraw.Draw(canvas)
    draw._image = canvas  # type: ignore[attr-defined]
    LAYOUTS[kind](canvas, poster, copy_with_platform, palette, index, total)
    if total > 1 and not poster.landscape:
        dot_y = poster.h - (34 if poster.portrait else 40)
        dot_gap = 14
        start_x = poster.w / 2 - (total - 1) * dot_gap / 2
        for dot in range(total):
            cx = start_x + dot * dot_gap
            color = palette["accent"] if dot == index else (255, 240, 220, 90)
            radius = 4 if dot == index else 3
            draw.ellipse(poster.box(cx - radius, dot_y - radius, cx + radius, dot_y + radius), fill=color)
    final = canvas.convert("RGB").resize((poster.w, poster.h), Image.Resampling.LANCZOS)
    output = BytesIO()
    final.save(output, format="PNG", compress_level=6)
    return output.getvalue()


@lru_cache(maxsize=64)
def _cached_png(copy_key: tuple, platform: str, kind: str, index: int, total: int) -> bytes:
    keys = (
        "episode_id", "title", "cover_hook", "cover_subtitle", "guest", "category", "description",
        "story_text", "key_points", "quote", "quote_is_verbatim", "body", "summary",
        "edition_label", "is_series", "reflection_question", "release_date", "artwork_url", "art_arm",
    )
    copy = dict(zip(keys, copy_key))
    return _render_png(copy, platform, kind, index, total)


def _copy_key(copy: Dict[str, Any]) -> tuple:
    keys = (
        "episode_id", "title", "cover_hook", "cover_subtitle", "guest", "category", "description",
        "story_text", "key_points", "quote", "quote_is_verbatim", "body", "summary",
        "edition_label", "is_series", "reflection_question", "release_date", "artwork_url", "art_arm",
    )
    return tuple(
        tuple(copy.get(key) or ()) if key == "key_points" else copy.get(key)
        for key in keys
    )


def render_card_png(copy: Dict[str, Any], platform: str = "instagram") -> bytes:
    """Render the single editorial cover card (backwards-compatible art)."""
    platform = (platform or "instagram").strip().lower()
    if platform not in PLATFORM_SIZES:
        platform = "instagram"
    return _cached_png(_copy_key(copy), platform, "cover", 0, 1)


def render_carousel_pngs(copy: Dict[str, Any], platform: str = "instagram") -> list[Dict[str, Any]]:
    """Render the full multi-image carousel for one platform."""
    platform = (platform or "instagram").strip().lower()
    if platform not in PLATFORM_SIZES:
        platform = "instagram"
    specs = carousel_specs(copy, platform)
    key = _copy_key(copy)
    results: list[Dict[str, Any]] = []
    for spec in specs:
        index = int(spec["index"])
        total = int(spec["total"])
        png = _cached_png(key, platform, spec["kind"], index, total)
        results.append({**spec, "png": png})
    return results


def render_carousel_slide_png(
    copy: Dict[str, Any], platform: str = "instagram", index: int = 0
) -> Dict[str, Any]:
    """Render only one carousel slide so public media requests stay fast."""
    platform = (platform or "instagram").strip().lower()
    if platform not in PLATFORM_SIZES:
        platform = "instagram"
    specs = carousel_specs(copy, platform)
    wanted = int(index)
    for spec in specs:
        if int(spec["index"]) != wanted:
            continue
        total = int(spec["total"])
        png = _cached_png(_copy_key(copy), platform, spec["kind"], wanted, total)
        return {**spec, "png": png}
    raise IndexError("Carousel slide index is out of range.")


def carousel_slide_cache_token(copy: Dict[str, Any], platform: str, index: int) -> str:
    """Stable content digest for disk-caching a rendered carousel slide."""
    payload = repr((_copy_key(copy), str(platform or "instagram").strip().lower(), int(index)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
