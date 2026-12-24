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


def test_wordpress_rest_contacts_are_found_and_duplicate_emails_consolidated(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "wp-contacts.db")
    prospect = service.create_partner_prospect({
        "organisation_name": "Black Dog Institute",
        "website": "https://blackdog.example",
        "partner_type": "wellbeing",
        "region": "oceania",
    }, actor="tester")
    with service.partner_intelligence.database._connect() as conn:
        for url in ("https://blackdog.example/", "https://blackdog.example/about/team"):
            conn.execute(
                """INSERT INTO partner_contact_candidates
                   (prospect_id, contact_email, role_title, confidence, source_url, evidence_text, provider, verification_status)
                   VALUES (?, 'corporatepartners@blackdog.example', 'Published organisation contact', 'medium', ?, 'Old duplicate.', 'first_party', 'published')""",
                (prospect["id"], url),
            )
        for junk in ("info@example.com", "8c4075d5481d476e945486754f783364@sentry.io"):
            conn.execute(
                """INSERT INTO partner_contact_candidates
                   (prospect_id, contact_email, role_title, confidence, source_url, evidence_text, provider, verification_status)
                   VALUES (?, ?, 'Published organisation contact', 'medium', 'https://blackdog.example/', 'Junk DSN.', 'public_web', 'published')""",
                (prospect["id"], junk),
            )
        conn.commit()

    pages = {
        "https://blackdog.example/robots.txt": "User-agent: *\nAllow: /\n",
        "https://blackdog.example": (
            '<html><head><title>Black Dog Institute</title>'
            '<link rel="https://api.w.org/" href="https://blackdog.example/wp-json/" /></head>'
            '<body><p>Black Dog Institute is a mental health research organisation.</p>'
            '<a href="/contact-us">Contact us</a></body></html>'
        ),
        "https://blackdog.example/contact-us": (
            '<html><head><title>Contact us</title></head><body>'
            '<p>For general enquiries and media requests contact the team.</p>'
            '<a href="mailto:hello@blackdog.example">hello@blackdog.example</a>'
            '</body></html>'
        ),
    }
    wp_pages = {
        "contact": [{
            "link": "https://blackdog.example/contact-us/",
            "title": {"rendered": "Contact Us"},
            "content": {"rendered": "<p>Please email hello@blackdog.example for general enquiries.</p>"},
            "acf": {"fields": [{"value": "<p>For partnerships contact corporatepartners@blackdog.example.</p>"}]},
        }],
        "partnerships": [{
            "link": "https://blackdog.example/get-involved/corporate-partnerships/",
            "title": {"rendered": "Corporate partnerships"},
            "content": {"rendered": ""},
            "excerpt": {"rendered": ""},
            "acf": {"fields": [{"value": "<p>Corporate partnerships team: corporatepartners@blackdog.example</p>"}]},
        }],
    }

    def fake_urlopen(request, timeout=0):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if url in pages:
            return _FakePage(pages[url], url)
        if "/wp-json/wp/v2/pages" in url:
            if "search=contact" in url:
                import json as _json
                return _FakePage(_json.dumps(wp_pages["contact"]), url)
            if "search=partnerships" in url:
                import json as _json
                return _FakePage(_json.dumps(wp_pages["partnerships"]), url)
            return _FakePage("[]", url)
        raise URLError("not found")

    monkeypatch.setattr("guest_database_manager.partner_intelligence.urlopen", fake_urlopen)
    added = service.partner_intelligence._discover_public_contacts(
        prospect["id"], "https://blackdog.example", actor="tester"
    )
    assert added >= 2
    candidates = service.partner_intelligence.get_prospect(prospect["id"])["contact_candidates"]
    emails = [item["contact_email"] for item in candidates]
    assert emails.count("corporatepartners@blackdog.example") == 1
    corporate = next(item for item in candidates if item["contact_email"] == "corporatepartners@blackdog.example")
    assert corporate["role_title"] == "Corporate partnerships team"
    assert corporate["confidence"] == "high"
    assert corporate["source_url"].startswith("https://blackdog.example/get-involved/corporate-partnerships") or corporate["source_url"].rstrip("/") == "https://blackdog.example/contact-us"
    hello = next(item for item in candidates if item["contact_email"] == "hello@blackdog.example")
    assert hello["role_title"] == "General enquiries"
    assert "info@example.com" not in emails
    assert "8c4075d5481d476e945486754f783364@sentry.io" not in emails


def test_external_press_inbox_and_founder_context_from_official_pages(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "external-inbox.db")
    cvv = service.create_partner_prospect({
        "organisation_name": "Centro de Valorização da Vida (CVV)",
        "website": "https://cvv.example",
        "partner_type": "charity",
        "region": "latin_america",
    }, actor="tester")
    sadag = service.create_partner_prospect({
        "organisation_name": "South African Depression and Anxiety Group (SADAG)",
        "website": "https://sadag.example",
        "partner_type": "charity",
        "region": "africa",
    }, actor="tester")
    pages = {
        "https://cvv.example": '<html><head><title>CVV</title></head><body><p>O CVV oferece apoio emocional e prevenção do suicídio no Brasil.</p><a href="/imprensa/">Imprensa</a></body></html>',
        "https://cvv.example/imprensa": '<html><head><title>Imprensa</title></head><body><p>Para contatos com a imprensa e palestras: <a href="mailto:cvv@agency.example">cvv@agency.example</a>. Prevenção do suicídio e valorização da vida.</p></body></html>',
        "https://sadag.example": '<html><head><title>SADAG</title></head><body><p>SADAG offers support for depression and anxiety across South Africa.</p><a href="/contact">Contact</a> <a href="/partnerships">Partnerships</a></body></html>',
        "https://sadag.example/contact": '<html><head><title>Contact</title></head><body><p>SADAG office helplines and support groups across South Africa.</p><strong>SADAG FOUNDER</strong><p>Contact Founder: Zane@anxiety.example</p></body></html>',
        "https://sadag.example/partnerships": '<html><head><title>Partnerships</title></head><body><p>SADAG partners with schools, workplaces and community groups on mental health.</p><strong>SADAG FOUNDER</strong><p>Contact Founder: Zane@anxiety.example</p></body></html>',
    }

    def fake_urlopen(request, timeout=0):
        url = request.full_url if hasattr(request, "full_url") else str(request)
        if url in pages:
            return _FakePage(pages[url], url)
        raise URLError("not found")

    monkeypatch.setattr("guest_database_manager.partner_intelligence.urlopen", fake_urlopen)
    service.partner_intelligence._discover_public_contacts(cvv["id"], "https://cvv.example", actor="tester")
    cvv_candidates = service.partner_intelligence.get_prospect(cvv["id"])["contact_candidates"]
    press = next(item for item in cvv_candidates if item["contact_email"] == "cvv@agency.example")
    assert press["role_title"] == "Press / media team"
    assert press["confidence"] == "medium"

    service.partner_intelligence._discover_public_contacts(sadag["id"], "https://sadag.example", actor="tester")
    sadag_candidates = service.partner_intelligence.get_prospect(sadag["id"])["contact_candidates"]
    assert len(sadag_candidates) == 1
    founder = sadag_candidates[0]
    assert founder["contact_name"] == "Zane"
    assert founder["role_title"] == "Founder"
    assert founder["confidence"] == "high"


def test_article_research_filters_noise_purges_junk_and_uses_local_edition(tmp_path: Path, monkeypatch):
    service = GuestWebService(tmp_path / "article-noise.db")
    mhf = service.create_partner_prospect({
        "organisation_name": "Mental Health Foundation",
        "website": "https://www.mentalhealth.example",
        "partner_type": "charity",
        "region": "europe",
    }, actor="tester")
    cvv = service.create_partner_prospect({
        "organisation_name": "Centro de Valorização da Vida (CVV)",
        "website": "https://cvv.example.br",
        "partner_type": "charity",
        "region": "latin_america",
    }, actor="tester")
    with service.partner_intelligence.database._connect() as conn:
        conn.execute(
            """INSERT INTO partner_evidence
               (prospect_id, source_hash, source_url, source_title, fact_text, provider, evidence_type, confidence, verification_status)
               VALUES (?, 'junk-bbc', 'https://www.bbc.com', 'Doncaster tiger attack victim''s parents to start mental health foundation - BBC',
                       'BBC reported the launch of a local mental health foundation by parents in Doncaster.', 'media_feeds', 'news_article', 'medium', 'verified')""",
            (mhf["id"],),
        )
        conn.execute(
            """INSERT INTO partner_evidence
               (prospect_id, source_hash, source_url, source_title, fact_text, provider, evidence_type, confidence, verification_status)
               VALUES (?, 'good-charity-today', 'https://www.charitytoday.co.uk', 'Mental Health Foundation responds to Timms Review - Charity Today',
                       'Charity Today reported the Mental Health Foundation response to a UK mental health review.', 'media_feeds', 'news_article', 'medium', 'verified')""",
            (mhf["id"],),
        )
        conn.execute(
            """INSERT INTO partner_evidence
               (prospect_id, source_hash, source_url, source_title, fact_text, provider, evidence_type, confidence, verification_status)
               VALUES (?, 'own-old', 'https://www.mentalhealth.example', 'Mental Health Foundation news - Mental Health Foundation',
                       'Mental Health Foundation reported its own campaign update.', 'media_feeds', 'news_article', 'medium', 'verified')""",
            (mhf["id"],),
        )
        conn.commit()
    recent = _recent_pubdate(1)
    fetched: list[str] = []

    def fake_fetch(url: str):
        fetched.append(url)
        if "cvv.example.br" in url or "Centro" in url or "Centro" in url.replace("+", " "):
            return []
        if "Mental+Health+Foundation" in url and "ceid=GB:en" in url:
            return [
                {
                    "title": "Doncaster parents start mental health foundation after tiger attack - BBC",
                    "link": "https://news.google.com/rss/articles/junk-lowercase",
                    "source_url": "https://www.bbc.com",
                    "published_at": recent,
                    "publisher": "BBC",
                    "summary": "Parents launch a local mental health foundation.",
                },
                {
                    "title": "COOJ Mental Health Foundation - ItsGoa",
                    "link": "https://news.google.com/rss/articles/junk-cooj",
                    "source_url": "https://itsgoa.com",
                    "published_at": recent,
                    "publisher": "ItsGoa",
                    "summary": "Mental health foundation in Goa discusses wellbeing.",
                },
                {
                    "title": "Mental Health Foundation launches new UK strategy - Third Sector",
                    "link": "https://news.google.com/rss/articles/good-mhf",
                    "source_url": "https://www.thirdsector.co.uk",
                    "published_at": recent,
                    "publisher": "Third Sector",
                    "summary": "The UK charity sets out a prevention and wellbeing strategy.",
                },
                {
                    "title": "Mental Health Foundation news - Mental Health Foundation",
                    "link": "https://news.google.com/rss/articles/own-mhf",
                    "source_url": "https://www.mentalhealth.example",
                    "published_at": recent,
                    "publisher": "Mental Health Foundation",
                    "summary": "The charity announces a new campaign.",
                },
            ]
        if "cvv.example.br" in url:
            return []
        return []

    monkeypatch.setattr("guest_database_manager.partner_intelligence.fetch_discovery_feed", fake_fetch)
    added = service.partner_intelligence._discover_public_articles(mhf["id"], mhf, actor="tester")
    assert added == 1
    evidence = service.partner_intelligence.get_prospect(mhf["id"])["evidence"]
    titles = {item["source_title"] for item in evidence if item["evidence_type"] == "news_article"}
    assert "Mental Health Foundation launches new UK strategy - Third Sector" in titles
    assert "Doncaster tiger attack victim's parents to start mental health foundation - BBC" not in titles
    assert "COOJ Mental Health Foundation - ItsGoa" not in titles
    assert "Mental Health Foundation news - Mental Health Foundation" not in titles
    assert "Mental Health Foundation responds to Timms Review - Charity Today" in titles
    assert all("mentalhealth.example" not in item["source_url"] for item in evidence if item["evidence_type"] == "news_article")
    assert fetched and "ceid=GB:en" in fetched[0]

    fetched.clear()
    monkeypatch.setattr(
        "guest_database_manager.partner_intelligence.fetch_discovery_feed",
        lambda url: (fetched.append(url), [])[1],
    )
    service.partner_intelligence._discover_public_articles(cvv["id"], cvv, actor="tester")
    assert fetched and "ceid=BR:pt-419" in fetched[0]
