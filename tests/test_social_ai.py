from io import BytesIO

from PIL import Image

import guest_database_manager.content_amplification as amplification_module
import guest_database_manager.social_ai as social_ai
from guest_database_manager.social_ai import (
    art_prompt_for_episode,
    backfill_generated_artwork,
    generated_artwork_path,
    validate_ai_copy_payload,
)
from guest_database_manager.web_interface import GuestWebService


VALID_AI_COPY = {
    "cover_hook": "Success Wasn't Enough",
    "cover_subtitle": "Rebuilding confidence after betrayal",
    "key_points": [
        "Family support can become the turning point that helps you begin again.",
        "Fitness, faith and curiosity can help you find a new direction.",
        "Material success can enhance happiness, but it cannot replace purpose.",
    ],
    "reflection_question": "What would change if you measured success by who you are becoming?",
}


def test_validate_ai_copy_payload_rejects_weak_or_unsafe_output():
    assert validate_ai_copy_payload(None) is None
    assert validate_ai_copy_payload({"cover_hook": "Hook", "key_points": ["too short"]}) is None
    duplicate = dict(VALID_AI_COPY, key_points=[VALID_AI_COPY["key_points"][0]] * 3)
    assert validate_ai_copy_payload(duplicate) is None
    tagged = dict(VALID_AI_COPY, key_points=["This point includes #hashtag noise.", VALID_AI_COPY["key_points"][1], VALID_AI_COPY["key_points"][2]])
    assert validate_ai_copy_payload(tagged) is None
    cleaned = validate_ai_copy_payload({
        "cover_hook": "“Success Wasn't Enough”",
        "cover_subtitle": "Rebuilding confidence after betrayal",
        "key_points": ['"Family support can become the turning point that helps you begin again"', VALID_AI_COPY["key_points"][1], VALID_AI_COPY["key_points"][2]],
        "reflection_question": "What matters most now?",
    })
    assert cleaned is not None
    assert cleaned["cover_hook"] == "Success Wasn't Enough"
    assert cleaned["key_points"][0].endswith(".")
    assert cleaned["reflection_question"] == "What matters most now?"


def test_ai_copy_is_generated_once_cached_and_overlaid(temp_db, monkeypatch):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Garth Delikan",
            "episode_title": "Success and Betrayal",
            "category": "Personal Development",
            "published_description": "Garth built a business employing 71 people. Betrayal and upheaval left him rebuilding his identity. Family support and a morning routine helped him begin again.",
            "release_date": "2026-12-15",
            "release_status": "released",
            "production_status": "released",
        }
    )
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_COPY_AI_ENABLED", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    calls = []

    def fake_generate(**kwargs):
        calls.append(kwargs)
        return validate_ai_copy_payload(VALID_AI_COPY)

    monkeypatch.setattr(amplification_module, "generate_social_copy_with_ai", fake_generate)
    amplifier = service.content_amplification
    first = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))
    second = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))

    assert len(calls) == 1
    assert first["cover_hook"] == "Success Wasn't Enough"
    assert first["cover_subtitle"] == "Rebuilding confidence after betrayal"
    assert first["key_points"] == tuple(VALID_AI_COPY["key_points"])
    assert second["key_points"] == first["key_points"]
    with temp_db._connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM episode_social_copy WHERE episode_id = ?", (episode["id"],)).fetchone()[0]
    assert count == 1


def test_ai_copy_disabled_by_default_uses_deterministic_copy(temp_db, monkeypatch):
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "Deterministic Guest",
            "episode_title": "A Grounded Conversation",
            "published_description": "A complete sentence about building a calmer morning routine and keeping steady boundaries.",
        }
    )
    monkeypatch.delenv("MIRROR_TALK_SOCIAL_COPY_AI_ENABLED", raising=False)
    called = []
    monkeypatch.setattr(amplification_module, "generate_social_copy_with_ai", lambda **kwargs: called.append(kwargs) or None)
    copy = service.content_amplification._artwork_copy(service.content_amplification.episode_record(episode["id"]))
    assert not called
    assert len(copy["key_points"]) == 3


def test_art_prompt_selects_theme_motif_and_forbids_text():
    prompt = art_prompt_for_episode(
        title="Healing After Burnout", category="Health",
        description="A gentle conversation about rest, sleep and renewal.", guest="Guest",
    )
    assert "no text" in prompt
    assert "sunrise" in prompt.lower() or "lake" in prompt.lower()
    leadership = art_prompt_for_episode(
        title="Leading With Values", category="Leadership",
        description="A conversation about business, confidence and rebuilding after betrayal.",
    )
    assert "mountain ridge" in leadership.lower()


def test_generate_episode_artwork_saves_jpeg_and_is_used_locally(temp_db, monkeypatch, tmp_path):
    art_dir = tmp_path / "generated_art"
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_GENERATED_ART_DIR", str(art_dir))
    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode(
        {
            "guest_name": "No Art Guest",
            "episode_title": "An Older Episode Without Feed Artwork",
            "category": "Healing",
            "published_description": "A warm conversation about rest, healing and beginning again.",
            "release_date": "2024-01-10",
            "release_status": "released",
            "production_status": "released",
        }
    )
    buffer = BytesIO()
    Image.effect_noise((512, 512), 96).convert("RGB").save(buffer, format="PNG")
    png_bytes = buffer.getvalue()
    calls = []

    def fake_request(prompt, *, model, timeout=180.0):
        calls.append({"prompt": prompt, "model": model})
        return png_bytes

    monkeypatch.setattr(social_ai, "_request_generated_image", fake_request)
    result = social_ai.generate_episode_artwork({"id": episode["id"], "published_title": "An Older Episode", "category": "Healing", "published_description": "rest and healing"}, force=True)
    assert result["status"] == "generated"
    assert calls and "no text" in calls[0]["prompt"]
    path = generated_artwork_path(episode["id"])
    assert path is not None and path.is_file()
    assert Image.open(path).format == "JPEG"
    assert social_ai.generate_episode_artwork({"id": episode["id"], "published_title": "An Older Episode"}, force=False)["status"] == "exists"

    with temp_db._connect() as conn:
        conn.execute("UPDATE episodes SET rss_artwork_url = '' WHERE id = ?", (episode["id"],))
        conn.commit()
    amplifier = service.content_amplification
    copy = amplifier._artwork_copy(amplifier.episode_record(episode["id"]))
    assert copy["artwork_url"].startswith("file://")
    import guest_database_manager.social_artwork as artwork
    artwork._cached_png.cache_clear()
    slides = amplifier.carousel_pngs(episode["id"], "instagram")
    artwork._cached_png.cache_clear()
    assert len(slides) == 5
    assert all(len(slide["png"]) > 20_000 for slide in slides)


def test_backfill_generated_artwork_only_targets_episodes_without_feed_art(temp_db, monkeypatch, tmp_path):
    art_dir = tmp_path / "generated_art"
    monkeypatch.setenv("MIRROR_TALK_SOCIAL_GENERATED_ART_DIR", str(art_dir))
    service = GuestWebService(temp_db.db_path)
    with_feed = service.create_episode({"guest_name": "Feed Art", "episode_title": "Has Feed Art", "release_status": "released"})
    missing = service.create_episode({"guest_name": "Missing Art", "episode_title": "Needs Generated Art", "release_status": "released"})
    with temp_db._connect() as conn:
        conn.execute("UPDATE episodes SET rss_artwork_url = ? WHERE id = ?", ("https://d111.cloudfront.net/art.jpg", with_feed["id"]))
        conn.execute("UPDATE episodes SET rss_artwork_url = '' WHERE id = ?", (missing["id"],))
        conn.commit()
    summary = backfill_generated_artwork(temp_db.db_path, dry_run=True, log=None)
    ids = [item["episode_id"] for item in summary["results"]]
    assert missing["id"] in ids
    assert with_feed["id"] not in ids
