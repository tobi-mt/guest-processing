"""Vertical animated slideshow videos for YouTube Shorts from episode image packs."""

from __future__ import annotations

import io
import math
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Tuple

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from guest_database_manager.social_providers import PublisherError


def _ffmpeg_executable() -> str:
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise PublisherError("Video rendering dependency imageio-ffmpeg is not installed.") from exc
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # noqa: BLE001 - bundled binary lookup failed
        raise PublisherError("The bundled video renderer binary is unavailable.") from exc


def _background(width: int, height: int, image: Image.Image) -> Image.Image:
    """Build a warm dark editorial canvas from the slide's blurred colors."""
    cover = ImageOps.fit(image.convert("RGB"), (width, height), centering=(0.5, 0.45))
    cover = cover.filter(ImageFilter.GaussianBlur(radius=max(12, width // 35)))
    overlay = Image.new("RGB", (width, height), (21, 18, 25))
    background = Image.blend(cover, overlay, 0.72)
    draw = ImageDraw.Draw(background, "RGBA")
    # Soft warm light glow at the top and a quiet horizon at the bottom.
    for radius, alpha in ((int(width * 0.62), 16), (int(width * 0.40), 18), (int(width * 0.22), 20)):
        cx, cy = int(width * 0.5), int(height * 0.17)
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(255, 116, 44, alpha))
    draw.rectangle((0, int(height * 0.86), width, height), fill=(13, 11, 17, 95))
    return background


def _slide_canvas(slide: Image.Image, *, width: int, height: int) -> Image.Image:
    canvas = _background(width, height, slide)
    target_width = int(width * 0.92)
    target_height = int(round(target_width * slide.height / max(1, slide.width)))
    max_height = int(height * 0.76)
    if target_height > max_height:
        scale = max_height / max(1, target_height)
        target_width = int(round(target_width * scale))
        target_height = max_height
    resized = slide.convert("RGB").resize((target_width, target_height), Image.Resampling.LANCZOS)
    x = (width - target_width) // 2
    y = (height - target_height) // 2
    draw = ImageDraw.Draw(canvas, "RGBA")
    radius = max(10, int(width * 0.028))
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    shadow_draw.rounded_rectangle(
        (x - 6, y + 10, x + target_width + 6, y + target_height + 18),
        radius=radius + 5, fill=(0, 0, 0, 120),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(8, width // 70)))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), shadow).convert("RGB")
    mask = Image.new("L", (target_width, target_height), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, target_width, target_height), radius=radius, fill=255)
    canvas.paste(resized, (x, y), mask)
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.rounded_rectangle(
        (x, y, x + target_width, y + target_height), radius=radius,
        outline=(245, 203, 139, 115), width=max(1, width // 540),
    )
    return canvas


def _write_ambient_audio(path: Path, *, duration: float, sample_rate: int = 44100) -> None:
    """Synthesize a gentle original ambient pad; no third-party music is used."""
    frames = int(max(1.0, duration) * sample_rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        chunks = bytearray()
        chord = (146.83, 220.0, 293.66, 369.99)  # D minor add9 colour, soft and warm
        for index in range(frames):
            t = index / sample_rate
            fade = min(1.0, t / 1.3, max(0.0, (duration - t) / 1.8))
            swell = 0.62 + 0.20 * math.sin(2.0 * math.pi * 0.08 * t)
            sample_l = 0.0
            sample_r = 0.0
            for voice, frequency in enumerate(chord):
                phase = 2.0 * math.pi * frequency * t
                shimmer = 0.16 * math.sin(2.0 * math.pi * (0.13 + voice * 0.02) * t + voice)
                tone = math.sin(phase) + 0.24 * math.sin(2.0 * phase) * (0.5 + shimmer)
                pan = 0.5 + 0.24 * math.sin(voice * 1.7)
                sample_l += tone * (1.0 - pan)
                sample_r += tone * pan
            chime = 0.0
            for boundary in range(2, int(duration // 3) + 1):
                dt = t - (boundary * 3.0 - 0.45)
                if 0.0 <= dt <= 1.9:
                    chime += 0.11 * math.sin(2.0 * math.pi * 587.33 * dt) * math.exp(-2.2 * dt)
            left = max(-1.0, min(1.0, 0.12 * fade * swell * sample_l + chime))
            right = max(-1.0, min(1.0, 0.12 * fade * swell * sample_r + chime * 0.85))
            chunks.extend(struct.pack("<hh", int(left * 32767), int(right * 32767)))
        handle.writeframes(bytes(chunks))


def render_pack_short(
    slides: List[Dict[str, Any]],
    *,
    size: Tuple[int, int] = (720, 1280),
    fps: int = 15,
    seconds_per_slide: float = 3.0,
    crossfade_seconds: float = 0.4,
) -> bytes:
    """Render image-pack slides into an H.264/AAC vertical Short video."""
    if len(slides) < 2:
        raise PublisherError("A YouTube Short needs at least two artwork slides.")
    width, height = int(size[0]), int(size[1])
    if width <= 0 or height <= 0 or fps < 1:
        raise PublisherError("Invalid video rendering dimensions.")
    stills: List[Image.Image] = []
    for slide in slides[:10]:
        raw = slide.get("png")
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            raise PublisherError("A slide image is missing for video rendering.")
        with Image.open(io.BytesIO(bytes(raw))) as opened:
            stills.append(_slide_canvas(opened.convert("RGB"), width=width, height=height))

    per_slide_frames = max(2, int(round(float(seconds_per_slide) * fps)))
    crossfade_frames = max(1, min(per_slide_frames // 2, int(round(float(crossfade_seconds) * fps))))
    frame_files: List[Path] = []
    with tempfile.TemporaryDirectory(prefix="mirror-talk-short-") as temp_dir:
        root = Path(temp_dir)
        frame_index = 0
        for slide_index, canvas in enumerate(stills):
            # Gentle push-in keeps each artwork alive without distracting motion.
            for local_index in range(per_slide_frames):
                progress = local_index / max(1, per_slide_frames - 1)
                scale = 1.0 + 0.018 * progress
                if scale > 1.001:
                    scaled_w, scaled_h = int(width * scale), int(height * scale)
                    zoomed = canvas.resize((scaled_w, scaled_h), Image.Resampling.BILINEAR)
                    left = (scaled_w - width) // 2
                    top = (scaled_h - height) // 2
                    frame = zoomed.crop((left, top, left + width, top + height))
                else:
                    frame = canvas
                if slide_index > 0 and local_index < crossfade_frames:
                    # Crossfade from the previous slide's final canvas.
                    previous = stills[slide_index - 1]
                    frame = Image.blend(previous, frame, (local_index + 1) / (crossfade_frames + 1))
                path = root / f"frame-{frame_index:05d}.jpg"
                frame.save(path, "JPEG", quality=87, optimize=True)
                frame_files.append(path)
                frame_index += 1
        duration = max(1.0, frame_index / fps)
        audio_path = root / "ambient.wav"
        _write_ambient_audio(audio_path, duration=duration)
        output_path = root / "short.mp4"
        command = [
            _ffmpeg_executable(), "-y", "-loglevel", "error",
            "-framerate", str(fps), "-i", str(root / "frame-%05d.jpg"),
            "-i", str(audio_path),
            "-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-pix_fmt", "yuv420p", "-profile:v", "main", "-level", "4.0",
            "-c:a", "aac", "-b:a", "128k", "-shortest",
            "-movflags", "+faststart", str(output_path),
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=240)
        if result.returncode != 0 or not output_path.is_file():
            detail = (result.stderr or "").strip().splitlines()[-1:] or ["video encoder failed"]
            raise PublisherError(f"Short video rendering failed: {detail[0][:180]}")
        return output_path.read_bytes()
