"""Deep partner research: contact-page crawling, sitemaps, and fresh article evidence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError

from guest_database_manager.partner_discovery import parse_discovery_feed
from guest_database_manager.web_interface import GuestWebService


class _FakePage:
    def __init__(self, body: str, url: str):
        self._body = body
        self._url = url

    def read(self, limit: int = 400_000) -> bytes:
        return self._body.encode("utf-8")[:limit]

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _recent_pubdate(days_ago: int = 1) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
        "%a, %d %b %Y %H:%M:%S +0000"
    )


def test_deep_site_crawl_uses_sitemaps_and_records_evidence(tmp_path: Path, monkeypatch):
    pages = {
        "https://hope.example/robots.txt": "User-agent: *\nDisallow: /private\n",
        "https://hope.example/sitemap.xml": (
            "<urlset>"
            "<url><loc>https://hope.example/corporate-partnerships</loc></url>"
            "<url><loc>https://hope.example/media-centre</loc></url>"
            "<url><loc>https://hope.example/private/team</loc></url>"
            "</urlset>"
        ),
        "https://hope.example": (
            "<html><head><title>Hope Foundation</title></head><body>"
            "<p>Hope Foundation is a community mental health organisation supporting resilience and recovery.</p>"
            "<nav><a href='/who-we-are'>Who we are</a> <a href='/corporate-partnerships'>Corporate partnerships</a>"
            " <a href='/privacy'>Privacy</a></nav>"
            "<a href='mailto:hello@hope.example'>Hello</a></body></html>"
        ),
        "https://hope.example/who-we-are": (
            "<html><head><title>Who we are</title></head><body>"
            "<p>Hope Foundation works with communities across the country to expand access to mental health support and resilience programmes.</p>"
            "<p>Contact our communications team at <a href='mailto:press@hope.example'>press@hope.example</a>.</p>"
            "</body></html>"
        ),
        "https://hope.example/corporate-partnerships": (
            "<html><head><title>Corporate partnerships</title></head><body>"
            "<p>Hope Foundation partners with companies on mental health campaigns and community wellbeing programmes.</p>"
            "<a href='mailto:partners@hope.example'>Jordan Lee - Head of Partnerships</a>"
            "</body></html>"
        ),
        "https://hope.example/media-centre": (
            "<html><head><title>Media centre</title></head><body>"
            "<p>For media enquiries and spokesperson requests, contact the Hope Foundation press office.</p>"
            "<a href='mailto:media@hope.example'>media@hope.example</a>"
            "</body></html>"
        ),
        "https://hope.example/private/team": (
            "<html><body><p>Private team page should never be crawled because robots.txt disallows it.</p>"
            "<a href='mailto:private@hope.example'>private@hope.example</a></body></html>"
        ),
    }

    def fake_urlopen(request, timeout=0):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if url not in pages:
            raise URLError("not found")
        return _FakePage(pages[url], url)

    monkeypatch.setattr("guest_database_manager.partner_intelligence.urlopen", fake_urlopen)
    service = GuestWebService(tmp_path / "deep-contacts.db")
    prospect = service.create_partner_prospect({
        "organisation_name": "Hope Foundation",
        "website": "https://hope.example",
        "partner_type": "charity",
    }, actor="tester")
    added = service.partner_intelligence._discover_public_contacts(
        prospect["id"], "https://hope.example", actor="tester"
    )
    assert added >= 4
    updated = service.partner_intelligence.get_prospect(prospect["id"])
    candidates = {item["contact_email"]: item for item in updated["contact_candidates"]}
    assert {"hello@hope.example", "press@hope.example", "partners@hope.example", "media@hope.example"} <= set(candidates)
    assert "private@hope.example" not in candidates
    assert candidates["partners@hope.example"]["contact_name"] == "Jordan Lee"
    assert "Partnerships" in candidates["partners@hope.example"]["role_title"]
    assert candidates["press@hope.example"]["role_title"] == "Press / media team"
    evidence_urls = {item["source_url"] for item in updated["evidence"]}
    assert "https://hope.example/corporate-partnerships" in evidence_urls
    assert "https://hope.example/media-centre" in evidence_urls
    assert "https://hope.example/private/team" not in evidence_urls
    assert all(item["provider"] == "first_party" for item in updated["evidence"])


def test_fresh_articles_are_added_as_independent_media_evidence(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "deep-articles.db")
    prospect = service.create_partner_prospect({
        "organisation_name": "Hope Foundation",
        "website": "https://hopefoundation.example",
        "partner_type": "charity",
        "region": "europe",
        "research_summary": "UK mental health charity supporting community resilience programmes.",
    }, actor="tester")
    recent = _recent_pubdate(2)
    fetched_urls: list[str] = []

    def fake_fetch(url: str):
        fetched_urls.append(url)
        return [
            {
                "title": "Hope Foundation launches national resilience programme - The Guardian",
                "link": "https://news.google.com/rss/articles/story-1",
                "source_url": "https://www.theguardian.com/",
                "published_at": recent,
                "publisher": "The Guardian",
                "summary": "Hope Foundation announced a new community mental health programme.",
            },
            {
                "title": "Hope Foundation partners with NHS on community mental health - BBC News",
                "link": "https://news.google.com/rss/articles/story-2",
                "source_url": "https://www.bbc.co.uk/",
                "published_at": recent,
                "publisher": "BBC News",
                "summary": "A partnership expanding access to mental health support.",
            },
            {
                "title": "Unrelated charity launches campaign - The Guardian",
                "link": "https://news.google.com/rss/articles/story-3",
                "source_url": "https://www.theguardian.com/",
                "published_at": recent,
                "publisher": "The Guardian",
                "summary": "A different organisation working on housing.",
            },
        ]

    monkeypatch.setattr("guest_database_manager.partner_intelligence.fetch_discovery_feed", fake_fetch)
    added = service.partner_intelligence._discover_public_articles(
        prospect["id"], prospect, actor="tester"
    )
    assert added == 2
    assert fetched_urls and "ceid=GB:en" in fetched_urls[0]
    updated = service.partner_intelligence.get_prospect(prospect["id"])
    articles = [item for item in updated["evidence"] if item["evidence_type"] == "news_article"]
    assert {item["source_url"] for item in articles} == {"https://www.theguardian.com/", "https://www.bbc.co.uk/"}
    assert all(item["provider"] == "media_feeds" for item in articles)
    assert all(item["verification_status"] == "verified" for item in articles)
    assert any("Hope Foundation launched" in item["fact_text"] or "Hope Foundation partners" in item["fact_text"] for item in articles)


def test_discovery_feed_parser_keeps_publisher_source_url():
    xml = (
        "<rss version='2.0'><channel><item>"
        "<title>Hope Foundation launches resilience programme - The Guardian</title>"
        "<link>https://news.google.com/rss/articles/story-1</link>"
        "<pubDate>Wed, 02 Dec 2026 09:00:00 GMT</pubDate>"
        "<description>Hope Foundation programme</description>"
        "<source url='https://www.theguardian.com'>The Guardian</source>"
        "</item></channel></rss>"
    ).encode("utf-8")
    items = parse_discovery_feed(xml)
    assert len(items) == 1
    assert items[0]["publisher"] == "The Guardian"
    assert items[0]["source_url"] == "https://www.theguardian.com"
