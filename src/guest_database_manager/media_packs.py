"""Platform-specific editorial media pack profiles.

Each profile describes the artwork dimensions, carousel length, caption budget,
hashtag count and link treatment for one publishing surface.  The renderer and
caption builders use this registry instead of treating every network as the
same generic image post.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Optional


def _pack(
    label: str,
    *,
    format: str,
    size: tuple[int, int],
    slide_count: int,
    caption_limit: int,
    hashtag_count: int,
    link_strategy: str,
    cta_label: str,
    cta_alt: str,
    visual_note: str,
    status: str = "supported",
    video_size: Optional[tuple[int, int]] = None,
) -> Dict[str, Any]:
    profile: Dict[str, Any] = {
        "label": label,
        "format": format,
        "size": size,
        "slide_count": int(slide_count),
        "caption_limit": int(caption_limit),
        "hashtag_count": int(hashtag_count),
        "link_strategy": link_strategy,
        "cta_label": cta_label,
        "cta_alt": cta_alt,
        "visual_note": visual_note,
        "status": status,
    }
    if video_size:
        profile["video_size"] = video_size
    return profile


MEDIA_PACKS: Dict[str, Dict[str, Any]] = {
    "instagram": _pack(
        "Instagram", format="carousel", size=(1080, 1350), slide_count=5,
        caption_limit=2200, hashtag_count=4, link_strategy="bio",
        cta_label="Like, save & subscribe",
        cta_alt=(
            "Like, save, share and subscribe to Mirror Talk. Listen wherever you get "
            "your podcasts at mirrortalkpodcast.com."
        ),
        visual_note="4:5 portrait carousel: cover, three key ideas, and a save/subscribe CTA.",
    ),
    "facebook": _pack(
        "Facebook", format="carousel", size=(1200, 630), slide_count=4,
        caption_limit=63206, hashtag_count=3, link_strategy="inline",
        cta_label="Listen & share",
        cta_alt="Listen to the full conversation and share this episode with someone who needs it.",
        visual_note="1.91:1 landscape link-friendly pack: cover, two key ideas, and a share CTA.",
    ),
    "threads": _pack(
        "Threads", format="carousel", size=(1080, 1080), slide_count=5,
        caption_limit=500, hashtag_count=2, link_strategy="inline",
        cta_label="Join the conversation",
        cta_alt="Join the conversation and listen to the full Mirror Talk episode.",
        visual_note="1:1 square conversational carousel with a short inline link.",
    ),
    "linkedin": _pack(
        "LinkedIn", format="single_image", size=(1200, 627), slide_count=1,
        caption_limit=3000, hashtag_count=3, link_strategy="inline",
        cta_label="Open the conversation",
        cta_alt="Open the full Mirror Talk conversation and listen to the episode.",
        visual_note="Single 1.91:1 cover card for the Company Page feed; one clear link.",
    ),
    "x": _pack(
        "X", format="carousel", size=(1200, 675), slide_count=4,
        caption_limit=280, hashtag_count=1, link_strategy="inline",
        cta_label="Listen now",
        cta_alt="Listen to the full Mirror Talk conversation.",
        visual_note="16:9 four-image pack kept inside the 280-character post budget.",
    ),
    "bluesky": _pack(
        "Bluesky", format="carousel", size=(1200, 675), slide_count=4,
        caption_limit=300, hashtag_count=1, link_strategy="inline",
        cta_label="Listen & subscribe",
        cta_alt="Listen to the full Mirror Talk conversation and follow for new episodes.",
        visual_note="16:9 four-image pack with a compact inline link and short caption.",
    ),
    "tiktok": _pack(
        "TikTok", format="carousel", size=(1080, 1920), slide_count=5,
        caption_limit=2200, hashtag_count=3, link_strategy="bio",
        cta_label="Follow & listen",
        cta_alt="Follow Mirror Talk and listen to the full conversation from the link in bio.",
        visual_note="9:16 vertical photo carousel with safe lower-third breathing room.",
    ),
    "youtube": _pack(
        "YouTube Shorts", format="short_video", size=(1280, 720), slide_count=5,
        video_size=(1080, 1920), caption_limit=5000, hashtag_count=3,
        link_strategy="inline", cta_label="Watch & subscribe",
        cta_alt="Watch the full conversation and subscribe for more Soulful Conversations.",
        visual_note="Five illustrated beats rendered as an animated 9:16 Short with ambient audio.",
    ),
    "pinterest": _pack(
        "Pinterest", format="single_image", size=(1000, 1500), slide_count=1,
        caption_limit=500, hashtag_count=3, link_strategy="link_field",
        cta_label="Save this pin",
        cta_alt="Save this pin and listen to the full Mirror Talk conversation.",
        visual_note="2:3 vertical pin with a dedicated destination link and save-first CTA.",
    ),
    "tumblr": _pack(
        "Tumblr", format="photo_post", size=(1080, 1350), slide_count=5,
        caption_limit=4000, hashtag_count=3, link_strategy="inline",
        cta_label="Reblog & listen",
        cta_alt="Reblog this photoset and listen to the full Mirror Talk conversation.",
        visual_note="4:5 five-image photoset with alt text on every image.",
    ),
    "wordpress": _pack(
        "WordPress", format="gallery", size=(1080, 1350), slide_count=5,
        caption_limit=20000, hashtag_count=3, link_strategy="article",
        cta_label="Read & listen",
        cta_alt="Read the editorial gallery and listen to the full conversation.",
        visual_note="Editorial gallery with uploaded media, alt text, and a listen button.",
    ),
    "newsletter": _pack(
        "Newsletter", format="editorial_hero", size=(1200, 630), slide_count=1,
        caption_limit=4000, hashtag_count=0, link_strategy="inline",
        cta_label="Listen & subscribe",
        cta_alt="Listen to the full conversation and subscribe for future episodes.",
        visual_note="Wide editorial hero card for the email issue and web archive.",
    ),
    "mastodon": _pack(
        "Mastodon", format="carousel", size=(1200, 675), slide_count=4,
        caption_limit=500, hashtag_count=3, link_strategy="inline",
        cta_label="Boost & listen",
        cta_alt="Boost this post and listen to the full Mirror Talk conversation.",
        visual_note="16:9 four-image pack for 500-character posts and four attachments.",
        status="pack_ready",
    ),
    "reddit": _pack(
        "Reddit", format="single_image", size=(1200, 630), slide_count=1,
        caption_limit=4000, hashtag_count=0, link_strategy="link_field",
        cta_label="Discuss & listen",
        cta_alt="Open the discussion and listen to the full Mirror Talk conversation.",
        visual_note="Single 1.91:1 discussion card; no hashtags, clear subreddit-safe link.",
        status="pack_ready",
    ),
    "medium": _pack(
        "Medium", format="editorial_hero", size=(1200, 900), slide_count=1,
        caption_limit=10000, hashtag_count=0, link_strategy="article",
        cta_label="Read & listen",
        cta_alt="Read the full editorial reflection and listen to the episode.",
        visual_note="4:3 essay hero with a long-form article draft and inline listen link.",
        status="pack_ready",
    ),
    "substack": _pack(
        "Substack", format="editorial_hero", size=(1200, 630), slide_count=1,
        caption_limit=4000, hashtag_count=0, link_strategy="inline",
        cta_label="Read & subscribe",
        cta_alt="Read the companion reflection and subscribe for future issues.",
        visual_note="Wide editorial companion cover and long-form note draft.",
        status="pack_ready",
    ),
    "flipboard": _pack(
        "Flipboard", format="single_image", size=(1080, 1080), slide_count=1,
        caption_limit=500, hashtag_count=2, link_strategy="inline",
        cta_label="Flip & read",
        cta_alt="Flip this story into your magazine and listen to the conversation.",
        visual_note="1:1 magazine card with a short curation caption.",
        status="pack_ready",
    ),
    "telegram": _pack(
        "Telegram", format="carousel", size=(1280, 720), slide_count=4,
        caption_limit=1024, hashtag_count=2, link_strategy="inline",
        cta_label="Join & listen",
        cta_alt="Join the channel and listen to the full conversation.",
        visual_note="16:9 four-image album with a compact channel caption.",
        status="pack_ready",
    ),
    "discord": _pack(
        "Discord", format="single_image", size=(1200, 630), slide_count=1,
        caption_limit=2000, hashtag_count=0, link_strategy="inline",
        cta_label="Join & listen",
        cta_alt="Join the community and listen to the full conversation.",
        visual_note="16:9 announcement card with a community-friendly link caption.",
        status="pack_ready",
    ),
    "guest_co_promotion": _pack(
        "Guest co-promotion kit", format="share_kit", size=(1080, 1350), slide_count=5,
        caption_limit=4000, hashtag_count=4, link_strategy="inline",
        cta_label="Share & listen",
        cta_alt="Share this episode with your audience and listen to the full conversation.",
        visual_note="Guest-ready Instagram pack plus short caption and newsletter blurb.",
    ),
}


def _normalize(platform: str) -> str:
    return str(platform or "").strip().casefold()


def media_pack(platform: str) -> Dict[str, Any]:
    """Return a copy of one platform media-pack profile."""
    key = _normalize(platform)
    return dict(MEDIA_PACKS.get(key) or MEDIA_PACKS["instagram"])


def media_pack_catalog(platforms: Optional[Iterable[str]] = None) -> list[Dict[str, Any]]:
    keys = [str(item).strip().casefold() for item in platforms] if platforms is not None else list(MEDIA_PACKS)
    result = []
    for key in keys:
        profile = MEDIA_PACKS.get(key)
        if not profile:
            continue
        result.append({"platform": key, **dict(profile)})
    return result


def media_pack_brief(platform: str) -> Dict[str, Any]:
    """Compact public metadata for API/UI responses and manifest headers."""
    key = _normalize(platform)
    profile = media_pack(key)
    return {
        "platform": key,
        "label": profile["label"],
        "format": profile["format"],
        "size": list(profile["size"]),
        "slide_count": int(profile["slide_count"]),
        "caption_limit": int(profile["caption_limit"]),
        "hashtag_count": int(profile["hashtag_count"]),
        "link_strategy": profile["link_strategy"],
        "cta_label": profile["cta_label"],
        "visual_note": profile["visual_note"],
        "status": profile.get("status", "supported"),
    }


def caption_limit(platform: str) -> int:
    return int(media_pack(platform)["caption_limit"])


def hashtag_limit(platform: str) -> int:
    return int(media_pack(platform)["hashtag_count"])
