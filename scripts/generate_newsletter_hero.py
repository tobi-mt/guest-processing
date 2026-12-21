"""Generate the animated Mirror Talk newsletter hero artwork.

The email template references the resulting GIF at ``/static/newsletter-hero.gif``.
It is intentionally abstract typography-free artwork so it animates broadly in
email clients while the editorial headline remains live HTML text.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image


WIDTH = 1200
HEIGHT = 320
FRAMES = 18
FRAME_MS = 120


def _frame(t: float) -> Image.Image:
    x = np.linspace(0.0, 1.0, WIDTH, dtype=np.float32)[None, :]
    y = np.linspace(0.0, 1.0, HEIGHT, dtype=np.float32)[:, None]
    phase = 2.0 * np.pi * t

    # Deep plum canvas with a warm editorial vignette.
    red = 18.0 + 18.0 * y + 8.0 * np.exp(-((x - 0.5) ** 2) / 0.13)
    green = 15.0 + 10.0 * y + 4.0 * np.exp(-((x - 0.5) ** 2) / 0.16)
    blue = 25.0 + 12.0 * (1.0 - y) + 8.0 * np.exp(-((x - 0.55) ** 2) / 0.18)

    # Drifting ember-gold sun and soft amber afterglow.
    sun_x = 0.16 + 0.08 * np.sin(phase) + 0.03 * np.cos(phase * 2.0)
    sun_y = 0.48 + 0.07 * np.cos(phase * 0.8)
    sun = np.exp(-(((x - sun_x) / 0.14) ** 2 + ((y - sun_y) / 0.42) ** 2))
    halo = np.exp(-(((x - (sun_x + 0.08)) / 0.34) ** 2 + ((y - (sun_y + 0.04)) / 0.75) ** 2))
    red += 225.0 * sun + 38.0 * halo
    green += 92.0 * sun + 20.0 * halo
    blue += 32.0 * sun + 8.0 * halo

    # Three flowing silk ribbons of light with slow independent motion.
    for index in range(3):
        center = (
            0.52
            + 0.055 * np.sin(x * 2.9 * np.pi + phase + index * 0.9)
            + 0.032 * np.sin(x * 5.1 * np.pi - phase * 1.25 + index * 1.7)
        )
        thickness = 0.032 + 0.008 * index
        ribbon = np.exp(-((y - center) / thickness) ** 2)
        edge = np.exp(-((y - center - 0.018 * np.cos(phase + index)) / 0.008) ** 2)
        red += (95.0 if index != 1 else 60.0) * ribbon + 100.0 * edge
        green += (40.0 if index != 1 else 58.0) * ribbon + 70.0 * edge
        blue += (18.0 if index != 1 else 30.0) * ribbon + 38.0 * edge

    # Fine luminous dust that breathes gently.
    rng = np.random.default_rng(20261221)
    for _ in range(36):
        px = float(rng.uniform(0.02, 0.98))
        py = float(rng.uniform(0.08, 0.92))
        speed = float(rng.uniform(0.6, 1.8))
        twinkle = 0.35 + 0.65 * (0.5 + 0.5 * np.sin(phase * speed + px * 17.0))
        radius = float(rng.uniform(0.0015, 0.0042))
        point = np.exp(-(((x - px) / radius) ** 2 + ((y - py) / (radius * 2.4)) ** 2))
        red += 165.0 * twinkle * point
        green += 118.0 * twinkle * point
        blue += 76.0 * twinkle * point

    # Thin editorial horizon lines.
    for offset, alpha in ((0.075, 0.38), (0.925, 0.30)):
        line = np.exp(-((y - offset - 0.006 * np.sin(phase + offset * 20.0)) / 0.0022) ** 2)
        red += 118.0 * alpha * line
        green += 83.0 * alpha * line
        blue += 48.0 * alpha * line

    rgb = np.stack([red, green, blue], axis=-1)
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    destination = root / "src" / "guest_database_manager" / "static" / "newsletter-hero.gif"
    images = []
    for index in range(FRAMES):
        frame = _frame(index / FRAMES).quantize(
            colors=64, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
        )
        images.append(frame)
    images[0].save(
        destination,
        save_all=True,
        append_images=images[1:],
        duration=FRAME_MS,
        loop=0,
        optimize=True,
        disposal=2,
    )
    print(destination, destination.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
