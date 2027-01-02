"""Coverage for the Mastodon, Reddit, Telegram, Discord, Medium, Substack and Flipboard connectors."""

from __future__ import annotations

from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image

from guest_database_manager.first_party_publisher import PublisherError
from guest_database_manager.social_providers import (
    DiscordPublisher,
    FlipboardPublisher,
    MastodonOAuth,
    MastodonPublisher,
    MediumPublisher,
    RedditOAuth,
    RedditPublisher,
    SubstackPublisher,
    TelegramPublisher,
)


def _png(width: int = 120, height: int = 80) -> bytes:
    image = Image.new("RGB", (width, height), (240, 240, 240))
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class FakeResponse:
    def __init__(self, status_code=200, payload=None, *, text=None, content=None):
        self.status_code = int(status_code)
        self._payload = payload
        self.ok = 200 <= self.status_code < 400
        if text is not None:
            self.text = text
        elif payload is not None:
            import json as _json

            self.text = _json.dumps(payload)
        else:
            self.text = ""
        self.content = content if content is not None else self.text.encode()

    def json(self):
        if self._payload is not None:
            return self._payload
        import json as _json

        return _json.loads(self.text)


def test_mastodon_oauth_and_media_publishing():
    oauth = MastodonOAuth({"client_id": "cid", "client_secret": "csec"}, instance="mastodon.social")
    url = oauth.authorize_url("https://example.test/callback", "state-1")
    assert url.startswith("https://mastodon.social/oauth/authorize?")
    assert "client_id=cid" in url and "write%3Astatuses" in url and "state-1" in url

    token = FakeResponse(200, {"access_token": "mastodon-token", "scope": "read:accounts write:statuses write:media"})
    with patch("guest_database_manager.social_providers.requests.post", return_value=token) as post:
        exchanged = oauth.exchange("auth-code", "https://example.test/callback")
    assert exchanged["access_token"] == "mastodon-token"
    assert post.call_args.kwargs["data"]["grant_type"] == "authorization_code"

    creds = {"access_token": "mastodon-token", "instance": "mastodon.social", "username": "mirrortalkTO"}
    publisher = MastodonPublisher(creds)
    with patch(
        "guest_database_manager.social_providers.requests.request",
        return_value=FakeResponse(200, {"id": "42", "username": "mirrortalkTO", "acct": "mirrortalkTO"}),
    ) as request:
        profile = publisher.verify()
    assert profile["username"] == "mirrortalkTO"
    assert request.call_args.args[1] == "https://mastodon.social/api/v1/accounts/verify_credentials"

    media_response = FakeResponse(200, {"id": "media-1"})
    status_response = FakeResponse(200, {"id": "99", "url": "https://mastodon.social/@mirrortalkTO/99"})
    with patch("guest_database_manager.social_providers.requests.post", return_value=media_response) as post, patch(
        "guest_database_manager.social_providers.requests.request", return_value=status_response
    ) as request:
        result = publisher.publish_images(
            text="A grounded conversation.",
            images=[_png()],
            alt_texts=["Cover artwork"],
        )
    assert result["provider_post_id"] == "99"
    assert result["provider_permalink"].endswith("/@mirrortalkTO/99")
    media_call = post.call_args
    status_call = request.call_args
    assert media_call.args[0] == "https://mastodon.social/api/v2/media"
    assert media_call.kwargs["data"]["description"] == "Cover artwork"
    assert status_call.args[0] == "POST"
    assert status_call.args[1] == "https://mastodon.social/api/v1/statuses"
    assert status_call.kwargs["data"]["media_ids[]"] == ["media-1"]


def test_reddit_oauth_refresh_and_submit():
    oauth = RedditOAuth({"client_id": "rid", "client_secret": "rsec"})
    url = oauth.authorize_url("https://example.test/reddit", "state-2")
    assert url.startswith("https://www.reddit.com/api/v1/authorize?")
    assert "scope=identity%20submit%20read" in url and "duration=permanent" in url

    with patch(
        "guest_database_manager.social_providers.requests.post",
        return_value=FakeResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600}),
    ) as post:
        tokens = oauth.exchange("code", "https://example.test/reddit")
    assert tokens["access_token"] == "at" and tokens["refresh_token"] == "rt"
    assert post.call_args.kwargs["data"]["grant_type"] == "authorization_code"
    assert post.call_args.kwargs["auth"] == ("rid", "rsec")

    creds = {"access_token": "at", "refresh_token": "rt", "expires_at": 9999999999, "username": "Only-Podcast"}
    publisher = RedditPublisher(creds)
    submit = FakeResponse(200, {"json": {"errors": [], "data": {"id": "abc123", "url": "https://www.reddit.com/r/podcasts/comments/abc123/"}}})
    with patch("guest_database_manager.social_providers.requests.request", return_value=submit) as request:
        result = publisher.publish_images(text="Episode reflection and link.", title="Rebuilding Confidence", link_url="https://mirrortalkpodcast.com/l/1/reddit")
    assert result["provider_post_id"] == "abc123"
    assert result["provider_permalink"].startswith("https://www.reddit.com/r/")
    call = request.call_args
    assert call.args[0] == "POST" and call.args[1] == "https://oauth.reddit.com/api/submit"
    assert call.kwargs["data"]["sr"] == "u_Only-Podcast"
    assert call.kwargs["data"]["title"] == "Rebuilding Confidence"
    assert call.kwargs["data"]["kind"] == "self"

    error_response = FakeResponse(200, {"json": {"errors": [["SUBREDDIT_NOEXIST", "that subreddit does not exist", "sr"]]}})
    with patch("guest_database_manager.social_providers.requests.request", return_value=error_response):
        with pytest.raises(PublisherError, match="Reddit rejected the post"):
            publisher.publish_images(text="Episode reflection.")


def test_reddit_session_cookie_fallback():
    html = (
        '<span class="user"><a href="https://old.reddit.com/user/Only-Podcast/">Only-Podcast</a></span>'
        '<form><input type="hidden" name="uh" value="modhash-value"></form>'
    )
    publisher = RedditPublisher({
        "session_cookie": "reddit_session=cookie-value",
        "subreddit": "u_Only-Podcast",
        "user_agent": "Browser UA",
    })
    with patch(
        "guest_database_manager.social_providers.curl_requests.get",
        return_value=FakeResponse(200, text=html),
    ) as get:
        identity = publisher.verify()
    assert identity["username"] == "Only-Podcast"
    assert identity["modhash"] == "modhash-value"
    assert get.call_args.kwargs["impersonate"] == "chrome"
    assert get.call_args.kwargs["headers"]["User-Agent"] == "Browser UA"

    submit = FakeResponse(200, {"json": {"errors": [], "data": {"id": "r1", "url": "https://www.reddit.com/r/u_Only-Podcast/comments/r1/"}}})
    with patch(
        "guest_database_manager.social_providers.curl_requests.request",
        return_value=submit,
    ) as request:
        result = publisher.publish_images(text="Episode reflection.", title="Rebuilding Confidence")
    assert result["provider_post_id"] == "r1"
    call = request.call_args
    assert call.args[1] == "https://old.reddit.com/api/submit"
    assert call.kwargs["data"]["uh"] == "modhash-value"
    assert call.kwargs["data"]["sr"] == "u_Only-Podcast"
    assert call.kwargs["headers"]["Cookie"] == "reddit_session=cookie-value"
    assert call.kwargs["impersonate"] == "chrome"


def test_telegram_verify_and_album_publish():
    publisher = TelegramPublisher({"bot_token": "123:abc", "chat_id": "@mirrortalk"})
    me = FakeResponse(200, {"ok": True, "result": {"id": 1, "username": "mirror_talk_bot"}})
    chat = FakeResponse(200, {"ok": True, "result": {"id": -1001, "username": "mirrortalk", "title": "Mirror Talk"}})
    with patch("guest_database_manager.social_providers.requests.get", return_value=me), patch(
        "guest_database_manager.social_providers.requests.post", return_value=chat
    ):
        identity = publisher.verify()
    assert identity["bot_username"] == "mirror_talk_bot"
    assert identity["chat_username"] == "mirrortalk"

    album = FakeResponse(200, {"ok": True, "result": [{"message_id": 777}]})
    with patch("guest_database_manager.social_providers.requests.post", return_value=album) as post:
        result = publisher.publish_images(text="A grounded conversation.", images=[_png(), _png()])
    assert result["provider_post_id"] == "777"
    assert result["provider_permalink"] == "https://t.me/mirrortalk/777"
    call = post.call_args
    assert call.args[0].endswith("/sendMediaGroup")
    media = __import__("json").loads(call.kwargs["data"]["media"])
    assert len(media) == 2 and media[0]["caption"] == "A grounded conversation."
    assert "file0" in call.kwargs["files"] and "file1" in call.kwargs["files"]


def test_discord_webhook_publish_and_verify():
    publisher = DiscordPublisher({"webhook_url": "https://discord.com/api/webhooks/111/token", "guild_id": "222", "channel_id": "333"})
    with patch(
        "guest_database_manager.social_providers.requests.get",
        return_value=FakeResponse(200, {"id": "111", "name": "Mirror Talk Publisher", "guild_id": "222", "channel_id": "333"}),
    ):
        identity = publisher.verify()
    assert identity["name"] == "Mirror Talk Publisher"

    response = FakeResponse(200, {"id": "999", "channel_id": "333", "guild_id": "222"})
    with patch("guest_database_manager.social_providers.requests.post", return_value=response) as post:
        result = publisher.publish_images(text="A grounded conversation.", images=[_png()], alt_texts=["Cover artwork"])
    assert result["provider_post_id"] == "999"
    assert result["provider_permalink"] == "https://discord.com/channels/222/333/999"
    call = post.call_args
    assert call.kwargs["params"] == {"wait": "true"}
    payload = __import__("json").loads(call.kwargs["data"]["payload_json"])
    assert payload["content"] == "A grounded conversation."
    assert payload["attachments"][0]["description"] == "Cover artwork"
    assert call.kwargs["files"][0][0] == "files[0]"


def test_medium_cookie_graphql_publish():
    publisher = MediumPublisher({"session_cookie": "sid=medium-sid; xsrf=medium-xsrf"})
    viewer = FakeResponse(200, {"data": {"viewer": {"id": "u1", "username": "mirrortalkpodcast", "name": "Mirror Talk"}}})
    create = FakeResponse(200, {"data": {"createPost": {"id": "p1", "mediumUrl": ""}}})
    deltas = FakeResponse(200, {"success": True, "payload": {"value": {"id": "p1"}}})
    publish = FakeResponse(200, {"data": {"publishPost": {"id": "p1", "mediumUrl": "https://medium.com/@mirrortalkpodcast/story"}}})
    with patch("guest_database_manager.social_providers.requests.post", side_effect=[viewer, create, deltas, publish]) as post:
        identity = publisher.verify()
        assert identity["username"] == "mirrortalkpodcast"
        result = publisher.publish_images(text="Rebuilding Confidence\n\nA grounded conversation about starting again.", title="Rebuilding Confidence")
    assert result["provider_post_id"] == "p1"
    assert result["provider_permalink"] == "https://medium.com/@mirrortalkpodcast/story"
    create_call, delta_call, publish_call = post.call_args_list[1:]
    assert create_call.kwargs["headers"]["graphql-operation"] == "CreatePostMutation"
    assert create_call.kwargs["headers"]["Cookie"] == "sid=medium-sid; xsrf=medium-xsrf"
    assert create_call.kwargs["headers"]["x-xsrf-token"] == "medium-xsrf"
    assert delta_call.args[0] == "https://medium.com/p/p1/deltas"
    assert delta_call.kwargs["json"]["baseRev"] == -1
    assert publish_call.kwargs["headers"]["graphql-operation"] == "PublishPostMutation"


def test_medium_retries_cloudflare_challenge():
    publisher = MediumPublisher({"session_cookie": "sid=medium-sid; xsrf=medium-xsrf"})
    challenge = FakeResponse(403, text="<html><title>Just a moment...</title></html>")
    viewer = FakeResponse(200, {"data": {"viewer": {"id": "u1", "username": "mirrortalkpodcast"}}})
    with patch("guest_database_manager.social_providers.requests.post", side_effect=[challenge, challenge, viewer]) as post, \
            patch("guest_database_manager.social_providers.time.sleep") as sleep:
        identity = publisher.verify()
    assert identity["username"] == "mirrortalkpodcast"
    assert post.call_count == 3
    assert sleep.call_count == 2


def test_substack_cookie_publish_web_only():
    publisher = SubstackPublisher({"publication": "mirrortalk", "session_cookie": "substack.sid=ss-secret"})
    profile = FakeResponse(200, {
        "id": 140191343,
        "handle": "mirrortalk",
        "publicationUsers": [{
            "id": 1554035,
            "is_primary": True,
            "publication": {"subdomain": "mirrortalk", "name": "Mirror Talk"},
        }],
    })
    draft = FakeResponse(200, {"id": "draft-1", "slug": "rebuilding-confidence", "canonical_url": "https://mirrortalk.substack.com/p/rebuilding-confidence"})
    publish = FakeResponse(200, {"id": "draft-1"})
    with patch("guest_database_manager.social_providers.requests.get", return_value=profile) as get:
        identity = publisher.verify()
    assert identity["publication"] == "mirrortalk"
    assert identity["publication_user_id"] == "1554035"
    assert get.call_args.kwargs["headers"]["Cookie"] == "substack.sid=ss-secret"
    with patch("guest_database_manager.social_providers.requests.request", side_effect=[draft, publish]) as request:
        result = publisher.publish_images(text="Rebuilding Confidence\n\nA grounded conversation.", title="Rebuilding Confidence")
    assert result["provider_post_id"] == "draft-1"
    assert result["provider_permalink"] == "https://mirrortalk.substack.com/p/rebuilding-confidence"
    create_call, publish_call = request.call_args_list
    assert create_call.args[0] == "POST" and create_call.args[1].endswith("/api/v1/drafts")
    draft_payload = create_call.kwargs["json"]
    assert draft_payload["editor_v2"] is True
    assert isinstance(draft_payload["draft_body"], str)
    assert "<p>" not in draft_payload["draft_body"]
    document = __import__("json").loads(draft_payload["draft_body"])
    assert document["type"] == "doc"
    paragraph_text = "".join(
        node.get("text", "")
        for block in document["content"]
        if block.get("type") == "paragraph"
        for node in block.get("content") or []
    )
    assert "A grounded conversation." in paragraph_text
    assert draft_payload["draft_bylines"] == [{"id": 140191343, "publicationUserId": 1554035}]
    assert draft_payload["audience"] == "everyone"
    assert publish_call.args[0] == "POST"
    assert publish_call.kwargs["json"] == {"send": False, "share_automatically": False}


def test_substack_image_upload_uses_json_data_uri_and_prosemirror_image_node():
    publisher = SubstackPublisher({
        "publication": "mirrortalk",
        "session_cookie": "substack.sid=ss-secret",
        "user_id": "140191343",
        "publication_user_id": "1554035",
    })
    upload = FakeResponse(200, {"url": "https://substack-post-media.s3.amazonaws.com/public/images/test.png"})
    with patch("guest_database_manager.social_providers.requests.post", return_value=upload) as post:
        url = publisher._image_url(_png(), "Cover artwork")
    assert url == "https://substack-post-media.s3.amazonaws.com/public/images/test.png"
    call = post.call_args
    assert call.args[0] == "https://mirrortalk.substack.com/api/v1/image"
    assert call.kwargs["json"]["image"].startswith("data:image/png;base64,")

    draft = FakeResponse(200, {"id": "draft-1", "slug": "rich-issue", "canonical_url": "https://mirrortalk.substack.com/p/rich-issue"})
    publish = FakeResponse(200, {"id": "draft-1"})
    with patch("guest_database_manager.social_providers.requests.post", return_value=upload), \
         patch("guest_database_manager.social_providers.requests.request", side_effect=[draft, publish]) as request:
        publisher.publish_images(
            text=(
                "A real Substack issue\n\nOpening paragraph with substance.\n\n"
                "WHAT WE EXPLORE\n• First grounded idea\n• Second grounded idea\n\n"
                "A QUESTION TO CARRY\nWhat will you carry forward?\n\n"
                "[Listen on Mirror Talk](https://go.mirrortalkpodcast.com/l/1/substack)"
            ),
            title="A Real Episode Title",
            subtitle="A thoughtful subtitle",
            images=[_png()],
            alt_texts=["Cover artwork"],
        )
    payload = request.call_args_list[0].kwargs["json"]
    document = __import__("json").loads(payload["draft_body"])
    assert payload["draft_title"] == "A Real Episode Title"
    assert payload["draft_subtitle"] == "A thoughtful subtitle"
    assert payload["editor_v2"] is True
    assert document["content"][0]["type"] == "image"
    assert document["content"][0]["attrs"]["src"].endswith("/test.png")
    assert any(block.get("type") == "heading" for block in document["content"])
    assert any(block.get("type") == "bulletList" for block in document["content"])
    assert any(block.get("type") == "blockquote" for block in document["content"]) is False
    link_nodes = [
        mark for block in document["content"]
        for node in block.get("content") or []
        for mark in node.get("marks") or []
        if mark.get("type") == "link"
    ]
    # The markdown link is converted into an inline link, never exposed as raw markup.
    assert link_nodes
    assert all("<" not in node.get("text", "") for block in document["content"] for node in block.get("content") or [])


def test_direct_substack_uses_actual_episode_cover_art_when_available(temp_db, monkeypatch):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Cover Guest",
        "episode_title": "Cover Episode",
        "published_description": "<p>A thoughtful episode description with enough real detail to read.</p>",
        "release_status": "released",
        "production_status": "released",
    })
    monkeypatch.setattr(service, "_connected_first_party_accounts", lambda platform: [])
    monkeypatch.setattr(
        service.content_amplification, "publish_slides",
        lambda *args, **kwargs: [{
            "index": 0, "alt_text": "Generated alternate artwork", "png": b"generated-card",
        }],
    )
    monkeypatch.setattr(
        service.content_amplification, "episode_cover_art_bytes",
        lambda episode_id: b"\xff\xd8\xff\xe0actual-jpeg-cover",
    )
    captured = {}

    def fake_publish_images(self, **kwargs):
        captured.update(kwargs)
        return {
            "provider": "substack", "provider_post_id": "draft-cover-1",
            "provider_permalink": "https://mirrortalk.substack.com/p/cover-episode",
        }

    monkeypatch.setattr(SubstackPublisher, "publish_images", fake_publish_images)
    service._direct_social_publish(
        episode["id"], "substack", "Cover Episode\n\nOpening paragraph.",
        {"publication": "mirrortalk", "session_cookie": "substack.sid=ss-secret"},
        actor="tester",
    )
    assert captured["images"] == [b"\xff\xd8\xff\xe0actual-jpeg-cover"]
    assert "cover art" in captured["alt_texts"][0].lower()
    assert captured["title"] == "Cover Episode"
    publisher = SubstackPublisher({
        "publication": "mirrortalk", "session_cookie": "substack.sid=ss-secret",
        "user_id": "140191343", "publication_user_id": "1554035",
    })
    upload = FakeResponse(200, {"url": "https://substack-post-media.s3.amazonaws.com/public/images/cover.jpg"})
    with patch("guest_database_manager.social_providers.requests.post", return_value=upload) as post:
        assert publisher._image_url(b"\xff\xd8\xff\xe0actual-jpeg-cover", "Cover art") == (
            "https://substack-post-media.s3.amazonaws.com/public/images/cover.jpg"
        )
    assert post.call_args.kwargs["json"]["image"].startswith("data:image/jpeg;base64,")


def test_substack_issue_content_is_structured_and_never_exposes_markup(temp_db):
    from guest_database_manager.web_interface import GuestWebService

    service = GuestWebService(temp_db.db_path)
    episode = service.create_episode({
        "guest_name": "Kris Land",
        "episode_title": "What a Near-Death Experience Taught Me About Fear and Purpose",
        "category": "Healing",
        "release_status": "released",
        "production_status": "released",
    })
    description = (
        "<p>What if the very things you spend your life avoiding are the experiences that teach you "
        "what it truly means to be alive?</p>"
        "<p>At seventeen, Kris Land had already built and sold his first company. Early success, "
        "personal loss and a near-death experience challenged everything he believed about himself.</p>"
        "<ul><li>How early achievement shaped his identity</li>"
        "<li>What a near-death experience revealed about fear and purpose</li>"
        "<li>How small daily practices help us meet pain with curiosity</li></ul>"
    )
    with temp_db._connect() as conn:
        conn.execute(
            "UPDATE episodes SET published_description = ?, transcript_text = ? WHERE id = ?",
            (
                description,
                "Kris Land: Fear is a signpost. When we stop fighting it, it points us toward what matters.",
                episode["id"],
            ),
        )
        conn.commit()
    record = service.content_amplification._enrich_record(
        service.content_amplification.episode_record(episode["id"])
    )
    issue = service.content_amplification._substack_issue(
        record,
        {"summary": "", "social_caption": "", "quote_pull": "Fear is a signpost pointing us toward what truly matters."},
        title=record["episode_title"],
        guest_name="Kris Land",
        category="Healing",
        links={"substack": f"https://go.mirrortalkpodcast.com/r/amplify?episode={episode['id']}&platform=substack"},
    )
    assert "<" not in issue and ">" not in issue.replace("> “", "").replace("”", "")
    assert "WHAT WE EXPLORE" in issue
    assert "A QUESTION TO CARRY" in issue
    assert "• How early achievement shaped his identity" in issue
    assert "[Listen on Mirror Talk](https://go.mirrortalkpodcast.com/l/" in issue
    assert len(issue) <= 4000
    assert "Kris Land: I" not in issue

    publisher = SubstackPublisher({
        "publication": "mirrortalk",
        "session_cookie": "substack.sid=ss-secret",
        "user_id": "140191343",
        "publication_user_id": "1554035",
    })
    document = publisher._prosemirror_doc(issue)
    types = [node["type"] for node in document["content"]]
    assert types[0] == "paragraph"
    assert "heading" in types
    assert "bulletList" in types
    assert "blockquote" in types
    assert types.count("heading") >= 3
    link_nodes = [
        mark for block in document["content"]
        for node in block.get("content") or []
        for mark in node.get("marks") or []
        if mark.get("type") == "link"
    ]
    assert link_nodes and link_nodes[0]["attrs"]["href"].startswith("https://go.mirrortalkpodcast.com/l/")
    serialized = __import__("json").dumps(document, ensure_ascii=False)
    assert "<p>" not in serialized and "<figure>" not in serialized and "&lt;" not in serialized


def test_flipboard_cookie_publish():
    publisher = FlipboardPublisher({
        "session_cookie": "sid=flip-cookie; userid=4188445866",
        "magazine_id": "flipboard/mag-abc:m:4188445866",
        "magazine_url": "https://flipboard.com/@tobiojekunle/mirror-talk-3n2mqedcy",
        "username": "tobiojekunle",
    })
    assert publisher.userid == "4188445866"
    info = FakeResponse(200, {"username": "tobiojekunle"})
    homepage = FakeResponse(200, text='<html><head><meta name="csrf-token" content="flip-csrf-token"></head></html>')
    with patch("guest_database_manager.social_providers.requests.get", return_value=info):
        identity = publisher.verify()
    assert identity["username"] == "tobiojekunle"
    share = FakeResponse(200, {
        "success": True,
        "targetResponses": {
            "flipboard/mag-abc:m:4188445866": {"success": True, "id": "flip-item-1"},
        },
    })
    with patch("guest_database_manager.social_providers.requests.get", return_value=homepage) as get, \
            patch("guest_database_manager.social_providers.requests.post", return_value=share) as post:
        result = publisher.publish_images(
            text="Soulful Conversations from Mirror Talk.",
            link_url="https://mirrortalkpodcast.com/l/12/flipboard",
        )
    assert result["provider_post_id"] == "flip-item-1"
    assert result["provider_permalink"] == "https://flipboard.com/@tobiojekunle/mirror-talk-3n2mqedcy"
    get.assert_called_once()
    assert get.call_args.args[0] == "https://flipboard.com/"
    call = post.call_args
    assert call.args[0] == "https://flipboard.com/api/v2/social/shareWithComment"
    assert call.kwargs["params"]["userid"] == "4188445866"
    assert call.kwargs["json"] == {
        "url": "https://mirrortalkpodcast.com/l/12/flipboard",
        "target": "flipboard/mag-abc:m:4188445866",
        "text": "Soulful Conversations from Mirror Talk.",
    }
    assert call.kwargs["headers"]["Cookie"] == "sid=flip-cookie; userid=4188445866"
    assert call.kwargs["headers"]["CSRF-Token"] == "flip-csrf-token"


def test_flipboard_rejected_target_is_an_error():
    publisher = FlipboardPublisher({
        "session_cookie": "sid=flip-cookie",
        "magazine_id": "flipboard/mag-abc:m:4188445866",
        "magazine_url": "https://flipboard.com/@tobiojekunle/mirror-talk-3n2mqedcy",
        "userid": "4188445866",
    })
    homepage = FakeResponse(200, text='<meta content="flip-csrf-token" name="csrf-token">')
    rejected = FakeResponse(200, {
        "success": False,
        "errormessage": "can't share to: flipboard/mag-abc:m:4188445866",
        "targetResponses": {
            "flipboard/mag-abc:m:4188445866": {
                "success": False,
                "errormessage": "can't share to: flipboard/mag-abc:m:4188445866",
            },
        },
    })
    with patch("guest_database_manager.social_providers.requests.get", return_value=homepage), \
            patch("guest_database_manager.social_providers.requests.post", return_value=rejected):
        with pytest.raises(PublisherError, match="can't share to"):
            publisher.publish_images(text="Caption", link_url="https://example.com/article")


def test_future_platforms_are_allowed_for_autopublish(monkeypatch):
    from guest_database_manager.content_amplification import ContentAmplification

    future = ("mastodon", "reddit", "telegram", "discord", "medium", "substack", "flipboard")
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", ",".join(future))
    settings = ContentAmplification.autopublish_settings()
    assert set(future) <= set(settings["allowed_platforms"])


def test_new_platform_credentials_are_saved_encrypted(temp_db):
    from guest_database_manager.first_party_publisher import SocialAccountStore

    store = SocialAccountStore(temp_db.db_path, encryption_key="test-key-for-new-platforms-123456")
    for platform in ("mastodon", "reddit", "telegram", "discord", "medium", "substack", "flipboard"):
        stored = store.save(
            platform=platform,
            account_label=f"Mirror Talk {platform}",
            username="mirrortalk",
            credentials={"token": f"{platform}-secret"},
        )
        assert stored["platform"] == platform
    assert store.credentials(store.list()[0]["id"]) == {"token": f"{store.list()[0]['platform']}-secret"}


def test_substack_publish_access_probe_rejects_reauth_challenge():
    publisher = SubstackPublisher({
        "publication": "mirrortalk", "session_cookie": "substack.sid=ss-secret",
    })
    challenge = FakeResponse(403, {
        "type": "reauthentication_required",
        "error": "For your security, please sign out and sign back in to do this.",
    })
    with patch("guest_database_manager.social_providers.requests.post", return_value=challenge):
        with pytest.raises(PublisherError, match="one-time confirmation code before publishing"):
            publisher.verify_publish_access()
    with patch(
        "guest_database_manager.social_providers.requests.post",
        return_value=FakeResponse(404, {"error": "Not found"}),
    ):
        assert publisher.verify_publish_access()["publish_access"] is True


def test_substack_step_up_start_and_complete_carry_rotated_cookie():
    publisher = SubstackPublisher({
        "publication": "mirrortalk", "session_cookie": "substack.sid=old-sid",
    })
    start_response = FakeResponse(200, {"method": "email", "email": "owner@example.com"})
    class RotatedResponse(FakeResponse):
        def __init__(self, status_code, payload, cookies):
            super().__init__(status_code, payload)
            self.cookies = cookies
    class FakeCookies:
        def __init__(self, values): self.values = values
        def items(self): return list(self.values.items())
    complete_response = RotatedResponse(200, {"ok": True}, FakeCookies({"substack.sid": "new-sid"}))
    with patch(
        "guest_database_manager.social_providers.requests.post",
        side_effect=[start_response, complete_response],
    ) as post:
        started = publisher.start_reauthentication()
        assert started["method"] == "email"
        assert post.call_args_list[0].args[0].endswith("/api/v1/reauthenticate/start")
        publisher.complete_reauthentication("123456")
        assert post.call_args_list[1].args[0].endswith("/api/v1/reauthenticate/complete")
        assert post.call_args_list[1].kwargs["json"] == {"code": "123456"}
    assert publisher.cookie_header == "substack.sid=new-sid"
    assert publisher.credentials["session_cookie"] == "substack.sid=new-sid"
