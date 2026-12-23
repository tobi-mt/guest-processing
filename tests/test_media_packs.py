"""Platform-tailored media pack profiles, drafts, and rendered artwork."""

from __future__ import annotations

from io import BytesIO

from PIL import Image

from guest_database_manager.media_packs import MEDIA_PACKS, media_pack, media_pack_brief
from guest_database_manager.social_artwork import PLATFORM_SIZES


def test_media_pack_catalog_covers_connected_and_missing_platforms():
    required = {
        "instagram", "facebook", "threads", "linkedin", "x", "bluesky", "tiktok",
        "youtube", "pinterest", "tumblr", "wordpress", "newsletter",
        "mastodon", "reddit", "medium", "substack", "flipboard", "telegram", "discord",
    }
    assert required <= set(MEDIA_PACKS)
    for platform, profile in MEDIA_PACKS.items():
        assert PLATFORM_SIZES[platform] == tuple(profile["size"])
        assert profile["slide_count"] >= 1
        assert profile["caption_limit"] > 0
        if profile["slide_count"] == 1:
            assert profile["format"] in {"single_image", "editorial_hero"}
    assert media_pack("instagram")["size"] == (1080, 1350)
    assert media_pack("tiktok")["size"] == (1080, 1920)
    assert media_pack("tiktok")["format"] == "short_video"
    assert media_pack("tiktok")["video_size"] == (1080, 1920)
    assert media_pack("tiktok")["slide_count"] == 5
    assert media_pack("linkedin")["slide_count"] == 1
    assert media_pack("pinterest")["slide_count"] == 1
    assert media_pack("x")["format"] == "single_image"
    assert media_pack("x")["slide_count"] == 1
    assert media_pack("x")["hashtag_count"] == 0
    assert media_pack("reddit")["hashtag_count"] == 0
    assert media_pack("missing-platform")["label"] == "Instagram"
    brief = media_pack_brief("mastodon")
    assert brief["format"] == "carousel"
    assert brief["slide_count"] == 4
    assert brief["link_strategy"] == "inline"


def test_missing_platform_drafts_are_tailored_and_within_limits(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Media Pack Guest",
        "episode_title": "A Conversation Worth Sharing",
        "category": "Healing",
        "published_description": "A grounded conversation about rebuilding after a hard season.",
        "release_status": "released",
        "production_status": "released",
    })
    platforms = (
        "instagram", "facebook", "threads", "linkedin", "x", "bluesky", "tiktok",
        "youtube", "pinterest", "tumblr", "wordpress", "newsletter",
        "mastodon", "reddit", "medium", "substack", "flipboard", "telegram", "discord",
        "guest_co_promotion",
    )
    links = {
        platform: f"https://example.com/r/amplify?episode={episode['id']}&platform={platform}"
        for platform in platforms
    }
    drafts = service.content_amplification._drafts(
        {
            "id": episode["id"],
            "published_description": "A grounded conversation about rebuilding after a hard season.",
        },
        {"summary": "A grounded conversation about rebuilding after a hard season."},
        title="A Conversation Worth Sharing",
        guest_name="Media Pack Guest",
        category="Healing",
        activity=None,
        median_activity=0.0,
        links=links,
    )
    assert set(platforms) <= set(drafts)
    for platform in platforms:
        assert drafts[platform], platform
        assert len(drafts[platform]) <= media_pack(platform)["caption_limit"], platform
        assert "<" not in drafts[platform] and "&lt;" not in drafts[platform], platform
    for platform in ("instagram", "facebook", "threads", "linkedin", "x", "bluesky", "pinterest", "tumblr", "mastodon", "reddit", "medium", "substack", "flipboard", "telegram", "discord"):
        if media_pack(platform)["link_strategy"] != "bio":
            assert "/l/" in drafts[platform] or "example.com" in drafts[platform], platform
        else:
            assert "link in bio" in drafts[platform].lower(), platform
    for platform in ("reddit", "medium", "substack", "discord"):
        assert "#" not in drafts[platform], platform
    assert "Mastodon" not in drafts["mastodon"] and len(drafts["mastodon"]) <= 500
    assert "Save this pin" in drafts["pinterest"] or "listen" in drafts["pinterest"].lower()
    assert "Tumblr" not in drafts["tumblr"]


def test_x_draft_does_not_repeat_the_hook_as_its_own_follow_up(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    hook = (
        "What if becoming whole requires you to release some of the identities, "
        "beliefs and versions of yourself that once made you feel safe?"
    )
    description = (
        f"{hook} Ego can hide inside spiritual certainty, making the need to be "
        "right worth examining. Cristine Hull invites listeners to return to neutrality."
    )
    episode = service.create_episode({
        "guest_name": "Cristine Hull",
        "episode_title": hook,
        "published_title": hook,
        "category": "Spiritual Growth",
        "published_description": description,
        "release_status": "released",
        "production_status": "released",
    })
    drafts = service.content_amplification._drafts(
        {"id": episode["id"], "published_description": description},
        {"summary": "A conversation about spiritual awakening and surrender."},
        title=hook,
        guest_name="Cristine Hull",
        category="Spiritual Growth",
        activity=None,
        median_activity=0.0,
        links={
            "x": (
                "https://go.mirrortalkpodcast.com/r/amplify?"
                f"episode={episode['id']}&platform=x"
            )
        },
    )
    draft = drafts["x"]
    assert draft.count("What if becoming whole") == 1
    assert len(draft) <= media_pack("x")["caption_limit"]
    assert "http" not in draft.split("Listen:", 1)[0]
    assert draft.index("Listen:") < draft.index("https://")
    assert "#" not in draft


def test_media_pack_manifest_and_single_vs_carousel_rendering(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Render Guest",
        "episode_title": "A Visual Conversation",
        "category": "Healing",
        "published_description": "A grounded conversation about rebuilding after a hard season.",
        "release_status": "released",
        "production_status": "released",
    })
    mastodon = service.content_amplification.carousel_manifest(episode["id"], "mastodon")
    assert mastodon["slide_count"] == 4
    assert mastodon["media_pack"]["platform"] == "mastodon"
    assert mastodon["media_pack"]["size"] == [1200, 675]
    assert mastodon["slides"][0]["kind"] == "cover"
    assert mastodon["slides"][-1]["label"] == "Boost & listen"

    x_manifest = service.content_amplification.carousel_manifest(episode["id"], "x")
    assert x_manifest["slide_count"] == 1
    assert x_manifest["slides"][0]["kind"] == "cover"
    assert "swipe" not in x_manifest["slides"][0]["alt_text"].casefold()
    x_slides = service.content_amplification.publish_slides(episode["id"], "x")
    assert len(x_slides) == 1
    assert Image.open(BytesIO(x_slides[0]["png"])).size == (1200, 675)

    reddit = service.content_amplification.carousel_manifest(episode["id"], "reddit")
    assert reddit["slide_count"] == 1
    assert reddit["media_pack"]["format"] == "single_image"
    slides = service.content_amplification.publish_slides(episode["id"], "reddit")
    assert len(slides) == 1
    assert Image.open(BytesIO(slides[0]["png"])).size == (1200, 630)

    medium = service.content_amplification.publish_slides(episode["id"], "medium")
    assert len(medium) == 1
    assert Image.open(BytesIO(medium[0]["png"])).size == (1200, 900)

    mastodon_slides = service.content_amplification.publish_slides(episode["id"], "mastodon")
    assert len(mastodon_slides) == 4
    assert Image.open(BytesIO(mastodon_slides[0]["png"])).size == (1200, 675)

    facebook = service.content_amplification.publish_slides(episode["id"], "facebook")
    assert len(facebook) == 4
    assert Image.open(BytesIO(facebook[0]["png"])).size == (1200, 630)
    tiktok = service.content_amplification.publish_slides(episode["id"], "tiktok")
    assert len(tiktok) == 5
    assert Image.open(BytesIO(tiktok[0]["png"])).size == (1080, 1920)
