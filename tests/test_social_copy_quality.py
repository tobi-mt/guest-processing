"""Regression coverage for editorial copy quality and show-notes enrichment."""

from __future__ import annotations

from guest_database_manager.content_amplification import ContentAmplification
from guest_database_manager.media_packs import caption_limit
from guest_database_manager.social_copy_quality import (
    clean_episode_title,
    display_guest_name,
    fetch_show_notes_context,
    is_name_only_title,
)

PAGE_URL = "https://mirrortalkpodcast.com/what-visiting-33-places-of-worship-teaches-us-about-faith-and-belonging-richard-g-riccardi/"

SAMPLE_HTML = """
<html><head>
<title>What Visiting 33 Places of Worship Teaches | Mirror Talk</title>
<meta name="description" content="What happens when we replace assumptions with curiosity? Author Richard G. Riccardi joins Mirror Talk to share lessons from visiting 33 places of worship.">
<meta property="og:title" content="What Visiting 33 Places of Worship Teaches | Mirror Talk">
</head><body>
<h1>What Visiting 33 Places of Worship Teaches Us About Faith and Belonging | Richard G. Riccardi</h1>
<h2>What If the People We Consider Different Are the Ones Who Teach Us Where We Belong?</h2>
<h2>What this conversation explores</h2>
<aside><ul>
<li>We live in a world where it has become remarkably easy to form opinions about people we have never met.</li>
<li>We categorise one another by religion, culture, race, politics, economic status and beliefs.</li>
<li>Sometimes, these distinctions become walls that prevent us from recognising the humanity on the other side.</li>
<li>Whom have I judged without taking the time to know them?</li>
</ul></aside>
<h2>From an Uninspired Churchgoer to the Wandering Worshipper</h2>
<p>What happens when we replace assumptions with curiosity? Author Richard G. Riccardi joins Mirror Talk to share lessons from visiting 33 places of worship and discovering the power of genuine human connection.</p>
<p>We live in a world where it has become remarkably easy to form opinions about people we have never met. We categorise one another by religion, culture, race, politics, economic status and beliefs. Sometimes, these distinctions become walls that prevent us from recognising the humanity on the other side.</p>
<h2>“Approach life with an open heart and mind, anticipate goodness.”</h2>
<p>Share this: Facebook X LinkedIn</p>
</body></html>
"""

SAMPLE_CONTEXT = {
    "url": PAGE_URL,
    "title": "What Visiting 33 Places of Worship Teaches Us About Faith and Belonging",
    "description": "What happens when we replace assumptions with curiosity? Author Richard G. Riccardi joins Mirror Talk to share lessons from visiting 33 places of worship.",
    "hook": "What If the People We Consider Different Are the Ones Who Teach Us Where We Belong?",
    "question": "Whom have I judged without taking the time to know them?",
    "guest_display": "Richard G. Riccardi",
    "headings": [
        "What If the People We Consider Different Are the Ones Who Teach Us Where We Belong?",
        "From an Uninspired Churchgoer to the Wandering Worshipper",
    ],
    "bullets": [
        "We live in a world where it has become remarkably easy to form opinions about people we have never met.",
        "We categorise one another by religion, culture, race, politics, economic status and beliefs.",
        "Sometimes, these distinctions become walls that prevent us from recognising the humanity on the other side.",
    ],
    "paragraphs": [
        "What happens when we replace assumptions with curiosity? Author Richard G. Riccardi joins Mirror Talk to share lessons from visiting 33 places of worship and discovering the power of genuine human connection.",
    ],
    "quotes": ["“Approach life with an open heart and mind, anticipate goodness.”"],
}


class FakeResponse:
    ok = True
    status_code = 200
    text = SAMPLE_HTML


def test_title_cleaning_strips_guest_host_and_auto_generated_shells():
    assert clean_episode_title("Richard Riccardi and Tobi Ojekunle", "richard riccardi") == ""
    assert clean_episode_title("What Visiting 33 Places of Worship Teaches Us About Faith and Belonging | Richard G. Riccardi", "richard riccardi") == (
        "What Visiting 33 Places of Worship Teaches Us About Faith and Belonging"
    )
    assert is_name_only_title("Richard Riccardi and Tobi Ojekunle", "richard riccardi") is True
    assert display_guest_name("richard riccardi") == "Richard Riccardi"
    assert display_guest_name("Garth Delikan") == "Garth Delikan"


def test_show_notes_context_parses_clean_editorial_material(monkeypatch):
    monkeypatch.setattr(
        "guest_database_manager.social_copy_quality.requests.get",
        lambda *args, **kwargs: FakeResponse(),
    )
    context = fetch_show_notes_context(PAGE_URL, guest_name="richard riccardi")
    assert context["title"] == "What Visiting 33 Places of Worship Teaches Us About Faith and Belonging"
    assert context["hook"].startswith("What If the People We Consider Different")
    assert "33 places of worship" in context["description"]
    assert context["guest_display"] == "Richard G. Riccardi"
    assert any("opinions about people we have never met" in item for item in context["bullets"])
    assert any("open heart and mind" in item for item in context["quotes"])
    assert all("Share this" not in item for item in context["paragraphs"])
    assert all(item != "What this conversation explores" for item in context["headings"])
    assert fetch_show_notes_context("https://example.com/episode", guest_name="richard riccardi") == {}


def test_sparse_episode_is_enriched_once_and_produces_editorial_captions(temp_db, monkeypatch):
    service = ContentAmplification(temp_db.db_path)
    import sqlite3

    with sqlite3.connect(temp_db.db_path) as conn:
        conn.execute(
            """INSERT INTO episodes
               (guest_name, episode_title, category, show_notes_url, release_date, release_status, production_status)
               VALUES (?, ?, ?, ?, ?, 'released', 'released')""",
            (
                "richard riccardi",
                "Richard Riccardi and Tobi Ojekunle",
                "Personal Development",
                PAGE_URL,
                "2026-10-20",
            ),
        )
        conn.commit()
        episode_id = int(conn.execute("SELECT id FROM episodes ORDER BY id DESC LIMIT 1").fetchone()[0])

    calls = []
    def fake_fetch(url, *, guest_name=""):
        calls.append(url)
        return dict(SAMPLE_CONTEXT)

    monkeypatch.setattr("guest_database_manager.content_amplification.fetch_show_notes_context", fake_fetch)
    record = service.episode_record(episode_id)
    enriched = service._enrich_record(record)
    assert enriched["episode_title"] == SAMPLE_CONTEXT["title"]
    assert enriched["guest_display_name"] == "Richard G. Riccardi"
    assert enriched["copy_hook"] == SAMPLE_CONTEXT["hook"]
    assert "33 places of worship" in enriched["published_description"]

    # A second enrichment reads the cached page context instead of refetching.
    service._enrich_record(service.episode_record(episode_id))
    assert len(calls) == 1

    links = {
        platform: f"https://guest-processing-production.up.railway.app/r/amplify?episode={episode_id}&platform={platform}"
        for platform in (
            "linkedin", "instagram", "facebook", "threads", "bluesky", "x", "youtube",
            "pinterest", "tumblr", "mastodon", "reddit", "medium", "substack",
            "flipboard", "telegram", "discord", "wordpress", "guest",
        )
    }
    drafts = service._drafts(
        enriched,
        {"summary": "", "social_caption": "", "quote_pull": ""},
        title=enriched["episode_title"],
        guest_name="richard riccardi",
        category="Personal Development",
        activity=None,
        median_activity=0,
        links=links,
    )
    all_captions = "\n".join(drafts.values())
    assert "Tobi Ojekunle" not in all_captions
    assert "joins us" not in all_captions.lower()
    assert "a slower, more honest conversation" not in all_captions.lower()
    for platform, text in drafts.items():
        assert text, platform
        if platform != "guest_co_promotion":
            name_limit = 2 if platform == "substack" else 1
            assert text.casefold().count("riccardi") <= name_limit, platform
        assert len(text) <= caption_limit(platform), platform

    instagram = drafts["instagram"]
    assert SAMPLE_CONTEXT["hook"] in instagram
    assert "33 places of worship" in instagram
    assert "genuine human connection" in instagram
    assert "link in bio" in instagram.lower() and "http" not in instagram
    assert "#Faith" in instagram and "#Belonging" in instagram
    assert "Richard G. Riccardi" in instagram

    assert "link in bio" in drafts["tiktok"].lower() and "http" not in drafts["tiktok"]
    assert "How might" not in drafts["instagram"] or "How might" in drafts["facebook"]
    for platform in ("linkedin", "facebook", "threads", "x", "bluesky", "mastodon", "pinterest", "tumblr", "telegram", "discord", "wordpress", "reddit", "medium", "substack", "flipboard"):
        assert f"/l/{episode_id}/{platform}" in drafts[platform], platform
    for platform in ("reddit", "medium", "substack", "discord"):
        assert "#" not in drafts[platform], platform
    assert "Richard G. Riccardi" in drafts["x"]
    assert not drafts["x"].endswith("G.")
    assert SAMPLE_CONTEXT["hook"] in drafts["bluesky"]

    art = service._artwork_copy({**service.episode_record(episode_id), "published_description": enriched["published_description"]})
    assert art["title"] == SAMPLE_CONTEXT["title"]
    assert art["cover_hook"] == "What Visiting 33 Places of Worship Teaches Us"
    assert art["cover_subtitle"] == "Faith and Belonging"
    assert art["guest"] == "Richard G. Riccardi"
    assert "Tobi Ojekunle" not in " ".join([art["title"], art["story_text"], *art["key_points"]])
    assert "33 places of worship" in art["story_text"]
    assert all("Richard" not in point for point in art["key_points"][:2])
    assert art["quote"].startswith("Approach life with an open heart")
    assert art["reflection_question"] == SAMPLE_CONTEXT["question"]


def test_editorial_sentences_continue_past_intro_block_and_linkedin_never_repeats_hook(temp_db):
    from guest_database_manager.content_amplification import ContentAmplification, _editorial_sentences

    hook = (
        "What if becoming whole requires you to release some of the identities, "
        "beliefs and versions of yourself that once made you feel safe?"
    )
    description = (
        f"<p>{hook}</p><p><br></p>"
        "<p>In this episode of <em>Mirror Talk: Soulful Conversations</em>, Tobi sits down "
        "with <strong>Cristine Hull</strong>, a writer and teacher whose life has been shaped "
        "by recovery, faith and personal reinvention.</p><p><br></p>"
        "<p>Cristine has lived through several profound transitions. At twenty, she experienced "
        "a dramatic shift from addiction toward Christian faith.</p>"
    )
    sentences = _editorial_sentences(description)
    assert sentences[0] == hook
    assert any("Cristine has lived through several profound transitions" in item for item in sentences)
    assert all("In this episode of" not in item for item in sentences)

    service = ContentAmplification(temp_db.db_path)
    links = {
        platform: f"https://go.mirrortalkpodcast.com/r/amplify?episode=1&platform={platform}"
        for platform in (
            "linkedin", "instagram", "facebook", "threads", "bluesky", "x", "youtube",
            "pinterest", "tumblr", "mastodon", "reddit", "medium", "substack",
            "flipboard", "telegram", "discord", "wordpress", "tiktok", "guest",
        )
    }
    episode = {"id": 1, "published_description": description, "guest_name": "Cristine Hull"}
    drafts = service._drafts(
        episode,
        {"summary": f"{hook} In this episode of Mirror Talk: Soulful Conversations, Tobi sits down with Cristine…",
         "social_caption": "", "quote_pull": ""},
        title="Spiritual Awakening, Surrender & Ego Management",
        guest_name="Cristine Hull",
        category="Spiritual Growth",
        activity=None,
        median_activity=0,
        links=links,
    )
    linkedin = drafts["linkedin"]
    assert linkedin.count("What if becoming whole") == 1
    assert "In this episode of Mirror Talk" not in linkedin
    assert "Cristine has lived through several profound transitions" in linkedin
    assert linkedin.count("Cristine Hull") <= 1
    for platform, text in drafts.items():
        assert text, platform
        if platform != "guest_co_promotion":
            assert text.casefold().count("what if becoming whole") <= 1, platform

    fallback = service._drafts(
        {"id": 2, "published_description": f"<p>{hook}</p>", "guest_name": "Cristine Hull"},
        {"summary": f"{hook} In this episode of Mirror Talk: Soulful Conversations, Tobi sits down with Cristine…",
         "social_caption": "", "quote_pull": ""},
        title="Spiritual Awakening, Surrender & Ego Management",
        guest_name="Cristine Hull",
        category="Spiritual Growth",
        activity=None,
        median_activity=0,
        links={key: value.replace("episode=1", "episode=2") for key, value in links.items()},
    )
    assert fallback["linkedin"].count("What if becoming whole") == 1
    assert "In this episode of Mirror Talk" not in fallback["linkedin"]
