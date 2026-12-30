from guest_database_manager.content_amplification import ContentAmplification
from guest_database_manager.first_party_publisher import WordPressPublisher


def test_auto_publish_platforms_exclude_wordpress_to_prevent_jetpack_duplicates(monkeypatch):
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_AUTOPUBLISH_PLATFORMS", "mastodon,wordpress,linkedin")
    monkeypatch.delenv("MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", raising=False)
    settings = ContentAmplification.autopublish_settings()
    assert "wordpress" not in settings["allowed_platforms"]
    assert "mastodon" in settings["allowed_platforms"]
    monkeypatch.setenv("MIRROR_TALK_AMPLIFICATION_ENABLE_WORDPRESS_PROMO", "true")
    assert "wordpress" in ContentAmplification.autopublish_settings()["allowed_platforms"]


def test_wordpress_gallery_excerpt_does_not_cut_mid_word_or_repeat_title(monkeypatch):
    captured = {}

    class Response:
        ok = True

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    def fake_post(url, **kwargs):
        if url.endswith("/media"):
            return Response({"id": 1, "source_url": "https://site.example/a.png"})
        captured.update(kwargs["json"])
        return Response({"id": 9, "link": "https://site.example/post"})

    monkeypatch.setattr("guest_database_manager.first_party_publisher.requests.post", fake_post)
    publisher = WordPressPublisher({"base_url": "https://site.example", "username": "u", "app_password": "p w"})
    title = "Kris Land on rebuilding belief"
    body = title + " " + ("he believed " * 60)
    publisher.publish_gallery(title=title, body=body, images=[b"img"])
    excerpt = captured["excerpt"]
    assert len(excerpt) <= 281
    assert excerpt.endswith("…")
    assert "belie…" not in excerpt
    assert not excerpt.casefold().startswith(title.casefold())
