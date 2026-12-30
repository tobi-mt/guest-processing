"""AI copywriting and bespoke artwork helpers for the social carousel engine.

Both helpers are optional: tests and offline environments fall back to the
deterministic editorial copy and procedural artwork.  Generated results are
validated, cached in SQLite (copy) or on the application volume (artwork).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from PIL import Image

from guest_database_manager.db_connection import connect_database
from guest_database_manager.social_copy_quality import strip_host_names
from guest_database_manager.social_text import clean_post_text, plain_line

logger = logging.getLogger(__name__)

OPENAI_BASE = "https://api.openai.com/v1"
COPY_AI_ENABLED_ENV = "MIRROR_TALK_SOCIAL_COPY_AI_ENABLED"
COPY_MODEL_ENV = "MIRROR_TALK_SOCIAL_COPY_MODEL"
ART_MODEL_ENV = "MIRROR_TALK_SOCIAL_ART_MODEL"
GENERATED_ART_DIR_ENV = "MIRROR_TALK_SOCIAL_GENERATED_ART_DIR"
DEFAULT_COPY_MODEL = "gpt-6.1-sol"
DEFAULT_ART_MODEL = "gpt-image-2"
DEFAULT_ART_DIR = "/tmp/mirror_talk_generated_art"

SYSTEM_COPY_PROMPT = (
    "You are the senior social media manager and editorial copywriter for Mirror Talk: Soulful Conversations, "
    "a warm, thoughtful podcast about faith, resilience, purpose, relationships, healing and personal growth. "
    "Write like an experienced human editor, never like an SEO template or a press release. Return ONLY valid JSON "
    "with keys: cover_hook, cover_subtitle, key_points, reflection_question. Rules: cover_hook is a specific, "
    "curiosity-rich hook of at most 9 words that earns attention without clickbait; cover_subtitle is one clarifying "
    "line of at most 12 words and must add new information rather than restating the hook; key_points is an array "
    "of exactly 3 distinct, complete, genuinely useful sentences, one idea per slide, each 9 to 20 words, present "
    "tense, grounded in the supplied episode details, with no clichés, no hashtags, no emojis, no markdown, no "
    "quotation marks, no numbering. reflection_question is one short, open, specific question ending with '?' that "
    "invites reflection. Never repeat the guest's name across multiple fields: mention the guest naturally at most "
    "once in a key point, and omit their name from the hook and subtitle. Never mention the host's name (Tobi "
    "Ojekunle) or an auto-generated episode title made only of names. Never use filler such as 'joins us to "
    "explore', 'in this conversation', 'a slower, more honest conversation' or 'things that shape us'. Every field "
    "must add new information. Stay strictly grounded in the supplied episode details: never invent facts, "
    "statistics, names, quotes or promises. Prefer British spelling when natural. "
    "Attention principles for interest-graph feeds: earn the stop in the first two seconds with a concrete, "
    "specific hook that opens a clear curiosity gap; never use clickbait, rage-bait, insults or hype because "
    "negative feedback (mute/hide/report) is heavily penalised. Make the three key points useful enough to save "
    "or send to a friend, one meaningful idea per slide, readable outside the niche. Write the subtitle so it "
    "adds a specific clarifying detail rather than repeating the hook. Prefer a clear question or useful reframe "
    "that invites replies over a generic summary. Adapt the surface format early; do not recycle yesterday's "
    "template or hook."
)

ART_MOTIFS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("betrayal", "confidence", "success", "leader", "leadership", "business", "finance", "wealth", "invest", "career", "entrepreneur", "resilience", "purpose", "rebuild"),
        "a lone resilient tree on a mountain ridge at golden sunrise after a storm, a winding path climbing toward warm light on the horizon, layered misty hills",
    ),
    (
        ("relationship", "love", "marriage", "dating", "friendship", "parenting", "parent", "children", "family"),
        "warm golden-hour light filtering through leaves beside a quiet lake, two distant silhouetted figures walking together along a winding path, soft glow on the horizon",
    ),
    (
        ("faith", "spirit", "prayer", "god", "soul", "sacred", "meditation", "hope", "devotion"),
        "radiant light rays streaming through tall ancient forest trees onto a still reflective pool, a distant sanctuary silhouette on a hill, stars fading into dawn",
    ),
    (
        ("health", "fitness", "body", "muscle", "food", "nutrition", "sleep", "circadian", "tired", "fatigue", "energy", "weight", "wellness", "wellbeing", "healing", "burnout", "rest"),
        "serene sunrise over a calm mirror lake with soft mist, lush botanical leaves in the foreground catching golden light, gentle ripples of light across the water, a sense of renewal",
    ),
    (
        ("story", "storytelling", "creative", "art", "music", "writing", "book", "artist"),
        "warm sunrise streaming through a quiet studio window onto a wooden desk with a glowing lantern and a potted plant, an open path visible beyond the window",
    ),
)
DEFAULT_ART_MOTIF = (
    "atmospheric sunrise breaking through soft clouds over a still mirror lake with layered distant hills, "
    "a narrow winding path leading toward the warm light, gentle mist and a feeling of hope and beginning again"
)


def _api_key() -> str:
    return (
        os.environ.get("MIRROR_TALK_OPENAI_API_KEY", "").strip()
        or os.environ.get("OPENAI_API_KEY", "").strip()
    )


def social_copy_ai_enabled() -> bool:
    enabled = os.environ.get(COPY_AI_ENABLED_ENV, "false").strip().lower() in {"1", "true", "yes", "on"}
    return enabled and bool(_api_key())


def social_copy_model() -> str:
    return (
        os.environ.get(COPY_MODEL_ENV, "").strip()
        or os.environ.get("MIRROR_TALK_OPENAI_MODEL", "").strip()
        or DEFAULT_COPY_MODEL
    )


def social_art_model() -> str:
    return os.environ.get(ART_MODEL_ENV, "").strip() or DEFAULT_ART_MODEL


def generated_artwork_dir() -> Path:
    return Path(os.environ.get(GENERATED_ART_DIR_ENV, "").strip() or DEFAULT_ART_DIR)


def generated_artwork_path(episode_id: Any) -> Optional[Path]:
    try:
        number = int(episode_id)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    path = generated_artwork_dir() / f"episode_{number}.jpg"
    return path if path.is_file() and path.stat().st_size > 2048 else None


def _clean_ai_field(value: Any, limit: int) -> str:
    text = plain_line(strip_host_names(plain_line(value))).strip().strip('"“”').strip()
    text = re.sub(r"\s+", " ", text)
    if len(text) > limit:
        text = text[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "…"
    return text


def validate_ai_copy_payload(payload: Any) -> Optional[Dict[str, Any]]:
    """Validate and normalise the LLM JSON so poor output can never publish."""
    if not isinstance(payload, dict):
        return None
    hook = _clean_ai_field(payload.get("cover_hook"), 74)
    subtitle = _clean_ai_field(payload.get("cover_subtitle"), 92)
    raw_points = payload.get("key_points")
    if not isinstance(raw_points, list):
        return None
    points: list[str] = []
    for item in raw_points:
        if not isinstance(item, str):
            continue
        text = _clean_ai_field(item, 168)
        if not text or len(text.split()) < 6 or "<" in text or ">" in text or "#" in text:
            continue
        if re.search(r"(?i)\b(markdown|hashtag)\b", text):
            continue
        text = text.strip('"“”').rstrip(" ,;:-–—")
        if not re.search(r"[.!?]$", text):
            text += "."
        if len(text) > 172:
            text = text[:170].rsplit(" ", 1)[0].rstrip(" ,;:-–—") + "."
        if any(existing.casefold() == text.casefold() for existing in points):
            continue
        points.append(text)
        if len(points) >= 3:
            break
    if len(points) < 3:
        return None
    question = _clean_ai_field(payload.get("reflection_question"), 150)
    if question and not question.endswith("?"):
        question = ""
    if not hook or len(hook.split()) > 12:
        return None
    if len(subtitle.split()) > 15:
        subtitle = " ".join(subtitle.split()[:14]).rstrip(" ,;:-–—")
    return {
        "cover_hook": hook,
        "cover_subtitle": subtitle,
        "key_points": tuple(points),
        "reflection_question": question or None,
    }


def _parse_json_object(content: str) -> Optional[Dict[str, Any]]:
    text = str(content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def generate_social_copy_with_ai(
    *,
    title: str,
    guest: str,
    category: str,
    source_notes: str,
    base_copy: Dict[str, Any],
    copy_arm: str = "",
) -> Optional[Dict[str, Any]]:
    key = _api_key()
    if not key:
        return None
    episode_payload = {
        "episode_title": plain_line(title)[:200],
        "guest": plain_line(guest)[:120],
        "category": plain_line(category)[:80],
        "source_notes": clean_post_text(source_notes, keep_paragraphs=False)[:2400],
        "existing_ideas_for_context": [plain_line(p) for p in (base_copy.get("key_points") or ())][:3],
        "copy_arm": plain_line(copy_arm)[:40],
    }
    system_prompt = SYSTEM_COPY_PROMPT
    if plain_line(copy_arm) == "curiosity":
        system_prompt += (
            " For this experiment variation, make cover_hook a short, open, grounded wondering question "
            "of at most 8 words that invites reflection without clickbait or inventing facts."
        )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(episode_payload, ensure_ascii=False)},
    ]
    url = f"{OPENAI_BASE}/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def request_copy(use_json_format: bool) -> Optional[requests.Response]:
        body: Dict[str, Any] = {"model": social_copy_model(), "messages": messages}
        if use_json_format:
            body["response_format"] = {"type": "json_object"}
        try:
            return requests.post(url, headers=headers, json=body, timeout=(5, 45))
        except requests.RequestException:
            return None

    response = request_copy(True)
    if response is not None and response.status_code == 400 and "response_format" in response.text:
        response = request_copy(False)
    if response is None or not response.ok:
        logger.warning(
            "Social copy AI request failed (%s)",
            response.status_code if response is not None else "network",
        )
        return None
    try:
        content = str(response.json()["choices"][0]["message"]["content"] or "")
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    validated = validate_ai_copy_payload(_parse_json_object(content))
    if validated is None:
        logger.warning("Social copy AI response was rejected by validation")
    return validated


def apply_ai_copy(base_copy: Dict[str, Any], ai_copy: Dict[str, Any]) -> Dict[str, Any]:
    """Overlay validated AI fields while preserving deterministic fallbacks."""
    merged = dict(base_copy)
    if ai_copy.get("cover_hook"):
        merged["cover_hook"] = plain_line(ai_copy["cover_hook"])
    if ai_copy.get("cover_subtitle"):
        merged["cover_subtitle"] = plain_line(ai_copy["cover_subtitle"])
    points: list[str] = []
    for candidate in list(ai_copy.get("key_points") or ()) + list(base_copy.get("key_points") or ()):
        text = plain_line(candidate)
        if text and text.casefold() not in {existing.casefold() for existing in points}:
            points.append(text)
        if len(points) >= 3:
            break
    merged["key_points"] = tuple(points[:3])
    if ai_copy.get("reflection_question"):
        merged["reflection_question"] = plain_line(ai_copy["reflection_question"])
    return merged


COPY_PROMPT_VERSION = "2026-12-editorial-v2"


def copy_source_hash(base_copy: Dict[str, Any], source_notes: str) -> str:
    material = "|".join([
        COPY_PROMPT_VERSION,
        plain_line(base_copy.get("title")),
        plain_line(base_copy.get("guest")),
        plain_line(base_copy.get("category")),
        plain_line(source_notes),
        plain_line(base_copy.get("edition_label")),
    ])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


def get_cached_ai_copy(
    db_path: Any, episode_id: int, source_hash: str, variant_key: str = ""
) -> Optional[Dict[str, Any]]:
    try:
        with connect_database(db_path) as conn:
            row = conn.execute(
                """SELECT copy_json FROM episode_social_copy
                   WHERE episode_id = ? AND variant_key = ? AND source_hash = ?""",
                (int(episode_id), str(variant_key), str(source_hash)),
            ).fetchone()
        if not row:
            return None
        payload = json.loads(str(row[0]))
        validated = validate_ai_copy_payload(payload)
        return validated
    except Exception:
        return None


def save_cached_ai_copy(
    db_path: Any, episode_id: int, source_hash: str, ai_copy: Dict[str, Any],
    variant_key: str = "",
) -> None:
    try:
        serialisable = {
            "cover_hook": ai_copy.get("cover_hook") or "",
            "cover_subtitle": ai_copy.get("cover_subtitle") or "",
            "key_points": list(ai_copy.get("key_points") or ()),
            "reflection_question": ai_copy.get("reflection_question") or "",
        }
        with connect_database(db_path) as conn:
            conn.execute(
                """INSERT INTO episode_social_copy
                   (episode_id, variant_key, source_hash, copy_json, model, created_at)
                   VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(episode_id, variant_key) DO UPDATE SET
                     source_hash=excluded.source_hash, copy_json=excluded.copy_json,
                     model=excluded.model, created_at=CURRENT_TIMESTAMP""",
                (
                    int(episode_id), str(variant_key), str(source_hash),
                    json.dumps(serialisable, ensure_ascii=False), social_copy_model(),
                ),
            )
            conn.commit()
    except Exception:
        logger.warning("AI social copy could not be cached for episode %s", episode_id)


# ------------------------------------------------------------------ artwork


def art_motif_for_episode(title: str, category: str, description: str) -> str:
    key = f"{plain_line(title)} {plain_line(category)} {plain_line(description)}".casefold()
    for words, motif in ART_MOTIFS:
        if any(word in key for word in words):
            return motif
    return DEFAULT_ART_MOTIF


def art_prompt_for_episode(*, title: str, category: str, description: str, guest: str = "") -> str:
    motif = art_motif_for_episode(title, category, description)
    return (
        "Premium editorial podcast cover artwork, square 1:1 composition, absolutely no text, no letters, "
        "no words, no logos, no watermarks and no visible brand marks. "
        f"Scene: {motif}. "
        "Cinematic painterly realism with photographic depth, warm burnt orange and amber rim light against deep "
        "navy, charcoal and plum shadows, soulful hopeful mood, subtle atmospheric mist, fine 35mm film grain, "
        "rich colour depth, elegant and timeless. Composition: the main light and focal subject sit in the upper "
        "right and centre of the frame, with generous dark, uncluttered negative space across the lower left for "
        "typography. No border, no frame, no split panels."
    )


def _request_generated_image(prompt: str, *, model: str, timeout: float = 180.0) -> Optional[bytes]:
    key = _api_key()
    if not key:
        return None
    url = f"{OPENAI_BASE}/images/generations"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    body = {"model": model, "prompt": prompt, "size": "1024x1024", "n": 1}
    for attempt in range(3):
        try:
            response = requests.post(url, headers=headers, json=body, timeout=(10, timeout))
        except requests.RequestException:
            time.sleep(2 + attempt * 3)
            continue
        if response.status_code == 429 or response.status_code >= 500:
            time.sleep(min(30, 4 + attempt * 6))
            continue
        if not response.ok:
            logger.warning("Social artwork generation failed (HTTP %s)", response.status_code)
            return None
        try:
            data = (response.json().get("data") or [{}])[0]
        except (ValueError, AttributeError):
            return None
        raw: Optional[bytes] = None
        if data.get("b64_json"):
            try:
                raw = base64.b64decode(data["b64_json"])
            except Exception:
                raw = None
        elif data.get("url"):
            try:
                download = requests.get(str(data["url"]), timeout=60)
                raw = download.content if download.ok else None
            except requests.RequestException:
                raw = None
        if raw:
            return raw
        return None
    return None


def generate_episode_artwork(record: Dict[str, Any], *, force: bool = False) -> Dict[str, Any]:
    """Generate and save one bespoke JPEG artwork for an episode without feed art."""
    episode_id = int(record.get("id") or record.get("episode_id") or 0)
    if episode_id <= 0:
        return {"episode_id": episode_id, "status": "invalid"}
    target = generated_artwork_dir() / f"episode_{episode_id}.jpg"
    if target.is_file() and target.stat().st_size > 2048 and not force:
        return {"episode_id": episode_id, "status": "exists", "path": str(target)}
    description = clean_post_text(record.get("published_description") or "", keep_paragraphs=False)
    title = plain_line(
        record.get("published_title") or record.get("working_title") or record.get("episode_title") or record.get("title")
    )
    category = plain_line(record.get("category"))
    prompt = art_prompt_for_episode(
        title=title, category=category, description=description,
        guest=plain_line(record.get("guest_name") or record.get("guest")),
    )
    model = social_art_model()
    raw = _request_generated_image(prompt, model=model)
    if not raw:
        return {"episode_id": episode_id, "status": "failed", "prompt": prompt, "model": model}
    try:
        image = Image.open(BytesIO(raw)).convert("RGB")
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".part")
        image.save(temporary, format="JPEG", quality=94, optimize=True)
        temporary.replace(target)
        return {
            "episode_id": episode_id, "status": "generated", "path": str(target),
            "bytes": target.stat().st_size, "prompt": prompt, "model": model,
        }
    except Exception:
        logger.warning("Generated artwork could not be saved for episode %s", episode_id)
        return {"episode_id": episode_id, "status": "failed", "prompt": prompt, "model": model}


def backfill_generated_artwork(
    db_path: Any,
    *,
    limit: int = 0,
    workers: int = 4,
    force: bool = False,
    dry_run: bool = False,
    include_scheduled: bool = False,
    log: Any = print,
) -> Dict[str, Any]:
    """Generate artwork for episodes that have no feed artwork yet."""
    query = """SELECT id, guest_name, published_title, working_title, episode_title, category,
                      published_description, release_date, release_status, rss_artwork_url
               FROM episodes"""
    conditions: list[str] = []
    if not include_scheduled:
        conditions.append("release_status = 'released'")
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    with connect_database(db_path) as conn:
        conn.row_factory = __import__("sqlite3").Row
        rows = [dict(row) for row in conn.execute(f"{query} {where} ORDER BY release_date DESC, id DESC").fetchall()]
    targets = [row for row in rows if not plain_line(row.get("rss_artwork_url"))]
    if not force:
        targets = [
            row for row in targets
            if not (generated_artwork_dir() / f"episode_{int(row['id'])}.jpg").is_file()
        ]
    if limit and limit > 0:
        targets = targets[: int(limit)]
    summary: Dict[str, Any] = {
        "total_candidates": len(targets), "generated": 0, "failed": 0, "skipped": 0, "dry_run": dry_run,
        "model": social_art_model(), "dir": str(generated_artwork_dir()), "results": [],
    }
    if dry_run:
        summary["results"] = [
            {"episode_id": int(row["id"]), "title": plain_line(row.get("published_title") or row.get("episode_title"))[:80]}
            for row in targets
        ]
        return summary
    if not targets:
        return summary

    def task(row: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return generate_episode_artwork(row, force=force)
        except Exception as exc:  # noqa: BLE001 - isolate per-episode failure
            return {"episode_id": int(row["id"]), "status": "failed", "error": type(exc).__name__}

    with ThreadPoolExecutor(max_workers=max(1, min(8, int(workers)))) as pool:
        futures = [pool.submit(task, row) for row in targets]
        for index, future in enumerate(as_completed(futures), start=1):
            result = future.result()
            summary["results"].append(result)
            status = result.get("status")
            if status in {"generated", "exists"}:
                summary["generated"] += 1
            elif status == "failed":
                summary["failed"] += 1
            else:
                summary["skipped"] += 1
            if log:
                log(
                    f"[{index}/{len(targets)}] episode {result.get('episode_id')}: {status}"
                    + (f" ({result.get('bytes')} bytes)" if result.get("bytes") else "")
                )
    return summary
