"""Curated, source-linked partner signals for the review workspace.

Live discovery is deliberately supplied through configured feeds/providers in production;
these independently researched seed signals give the team a safe initial queue.
"""

from __future__ import annotations

from typing import Any


CURATED_SIGNALS: tuple[dict[str, Any], ...] = (
    {
        "organisation_name": "Institute for Spirituality and Health",
        "website": "https://www.spiritualityandhealth.org",
        "partner_type": "faith_community",
        "research_summary": "Current faith-community leadership cohort connects spirituality, health, prevention, and whole-person well-being.",
        "evidence": (
            {"source_url": "https://www.spiritualityandhealth.org/pressreleasearchive/2026/7/24/cities-for-better-health-houston-welcomes-applications-for-healthy-body-healthy-mind-healthy-faith-community-leadership-cohort-2", "source_title": "Cohort 2 announcement", "published_at": "2026-07-24", "fact_text": "The Institute is recruiting Greater Houston faith communities for a two-year Healthy Body, Healthy Mind, Healthy Faith Community leadership cohort."},
            {"source_url": "https://www.spiritualityandhealth.org/pressreleasearchive/2025/10/31/the-institute-launches-two-year-healthy-body-healthy-mind-healthy-faith-community-leadership-program-for-nine-houston-area-communities-of-faith", "source_title": "Programme launch", "published_at": "2025-10-31", "fact_text": "The Institute launched the two-year leadership programme to build faith communities' capacity for health and well-being work."},
        ),
    },
    {
        "organisation_name": "Church World Service — Restore & Renew",
        "website": "https://cwsglobal.org/restore-and-renew/",
        "partner_type": "faith_community",
        "research_summary": "A timely leadership and renewal programme for refugee, immigrant, and denominational faith leaders.",
        "evidence": (
            {"source_url": "https://cwsglobal.org/restore-and-renew/", "source_title": "Restore & Renew programme", "published_at": "2026", "fact_text": "CWS is offering a 2026 Healing and Leading cohort for refugee and immigrant faith leaders focused on rest, renewal and leadership development."},
            {"source_url": "https://cwsglobal.org/restore-and-renew/", "source_title": "Programme approach", "published_at": "2026", "fact_text": "The nine-month programme includes trauma-informed care, healing-centered engagement, community organizing and leadership development."},
        ),
    },
    {
        "organisation_name": "Baker Publishing Group — Capable",
        "website": "https://bakerpublishinggroup.com",
        "partner_type": "author_publisher",
        "research_summary": "A current Christian parenting and resilience book launch with a clear Mirror Talk alignment.",
        "evidence": (
            {"source_url": "https://bakerpublishinggroup.com/pages/sissy-goff-and-david-thomass-capable-lands-on-nyt-bestsellers-list-and-usa-today-bestsellers-list", "source_title": "Capable press release", "published_at": "2026-05-01", "fact_text": "Bethany House released Capable by Sissy Goff and David Thomas on April 21, 2026, about helping children develop resilience and confidence."},
            {"source_url": "https://newassets.bakerpublishinggroup.com/misc/catalogs/catalog_sp26/SP26_Nonfiction_Catalog.pdf", "source_title": "Spring 2026 catalogue", "published_at": "2026", "fact_text": "The publisher catalogue presents Capable as guidance for parents helping children face challenges and develop resilience."},
        ),
    },
)


def curated_signals() -> list[dict[str, Any]]:
    """Return copy-safe, importable suggestions; no personal contacts are included."""
    return [dict(signal, evidence=[dict(item) for item in signal["evidence"]]) for signal in CURATED_SIGNALS]


class PartnerDiscoveryError(RuntimeError):
    """A discovery feed violated safety, validation, or freshness policy."""


DISCOVERY_THEME_TERMS = (
    "mental health", "resilience", "faith", "purpose", "healing", "grief", "wellbeing",
    "well-being", "wellness", "relationship", "family", "parenting", "leadership",
    "personal growth", "hope", "caregiver", "community", "mindfulness", "recovery",
    "anxiety", "depression", "care", "belonging",
)
DISCOVERY_HIGH_PROFILE_TERMS = (
    "celebrity", "bestselling", "best-selling", "bestseller", "new york times", "nyt", "award-winning",
    "award winning", "actor", "actress", "musician", "singer", "songwriter", "athlete",
    "olympian", "public figure", "global brand", "major brand", "leading brand", "grammy",
    "emmy", "oscar", "hall of famer", "nfl", "super bowl", "broadcaster", "anchor", "author",
    "speaker", "creator", "purpose-led",
)
DISCOVERY_TRUSTED_PUBLISHERS = (
    "business wire", "pr newswire", "prnewswire", "people", "forbes", "usa today",
    "the new york times", "new york times", "los angeles times", "rolling stone",
    "pitchfork", "variety", "hollywood reporter", "publishers weekly", "shelf awareness",
    "billboard", "spin", "abc news", "today", "npr", "bbc", "cnn", "the guardian",
    "harpercollins", "penguin random house", "baker publishing group",
)
DISCOVERY_BLOCKED_TERMS = ("casino", "gambling", "betting", "payday loan", "adult", "crypto")


def _discovery_year() -> int:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).year


def default_discovery_queries() -> list[dict[str, Any]]:
    """Evergreen high-profile discovery prompts refreshed for the current year."""
    year = _discovery_year()
    specs = (
        ("bestselling author new memoir resilience faith {year}", "public_figure"),
        ("celebrity mental health advocate new book {year}", "public_figure"),
        ("award-winning actor humanitarian memoir faith hope {year}", "public_figure"),
        ("award-winning musician mental health campaign {year}", "public_figure"),
        ("major wellness brand mental health campaign celebrity partnership {year}", "brand"),
        ("global beauty brand women's mental health initiative {year}", "brand"),
        ("purpose-led brand wellbeing podcast campaign {year}", "brand"),
        ("bestselling author healing grief memoir book tour {next_year}", "public_figure"),
    )
    return [
        {
            "query_text": template.format(year=year, next_year=year + 1),
            "partner_type": partner_type,
            "source": "news_rss",
        }
        for template, partner_type in specs
    ]


def discovery_feed_url(query_text: str) -> str:
    from urllib.parse import quote_plus
    query = _clean_text(query_text)
    if "when:" not in query.casefold():
        query = f"{query} when:90d"
    return (
        "https://news.google.com/rss/search?q="
        + quote_plus(query)
        + "&hl=en-US&gl=US&ceid=US:en"
    )


def _clean_text(value: Any) -> str:
    import html
    import re
    text = html.unescape(str(value or ""))
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_published(value: Any):
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime
    raw = _clean_text(value)
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    for candidate in (raw, raw.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            continue
    return None


def parse_discovery_feed(xml_bytes: bytes) -> list[dict[str, str]]:
    """Parse a bounded RSS/Atom payload into public, text-only feed items."""
    from xml.etree import ElementTree
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError as exc:
        raise PartnerDiscoveryError("Discovery feed was not valid RSS or Atom.") from exc
    items: list[dict[str, str]] = []
    seen_links: set[str] = set()
    nodes = list(root.findall(".//item")) + list(root.findall(".//{*}entry"))
    for node in nodes[:100]:
        title = _clean_text(node.findtext("title") or node.findtext("{*}title"))
        link_node = node.find("link")
        if link_node is None:
            link_node = node.find("{*}link")
        link = ""
        if link_node is not None:
            link = _clean_text(link_node.attrib.get("href") or link_node.text or "")
        if not link:
            link = _clean_text(node.findtext("{*}link"))
        if not title or not link or link in seen_links:
            continue
        seen_links.add(link)
        published = _clean_text(
            node.findtext("pubDate")
            or node.findtext("{*}published")
            or node.findtext("{*}updated")
            or ""
        )
        summary = _clean_text(
            node.findtext("description")
            or node.findtext("{*}summary")
            or node.findtext("{*}content")
            or ""
        )
        source_node = node.find("source")
        if source_node is None:
            source_node = node.find("{*}source")
        publisher = _clean_text(source_node.text if source_node is not None else "")
        if not publisher and " - " in title:
            publisher = title.rsplit(" - ", 1)[-1].strip()
        items.append({
            "title": title,
            "link": link,
            "published_at": published,
            "summary": summary,
            "publisher": publisher,
        })
    return items


def fetch_discovery_feed(
    url: str,
    *,
    timeout_seconds: float = 8.0,
    max_bytes: int = 600_000,
) -> list[dict[str, str]]:
    """Fetch one allowlisted public feed with SSRF, timeout, and size guards."""
    import os
    from urllib.parse import urlparse
    from urllib.request import Request, urlopen
    from guest_database_manager.partner_sources import PartnerSourceError, _safe_public_url

    parsed = urlparse(str(url or "").strip())
    allowed_hosts = {"news.google.com"}
    configured = {
        urlparse(value.strip()).hostname.casefold()
        for value in os.environ.get("MIRROR_TALK_PARTNER_DISCOVERY_FEEDS", "").split(",")
        if value.strip()
    }
    allowed_hosts.update(host for host in configured if host)
    host = (parsed.hostname or "").casefold()
    if parsed.scheme not in {"http", "https"} or host not in allowed_hosts:
        raise PartnerDiscoveryError("Discovery feed host is not approved.")
    try:
        safe_url = _safe_public_url(parsed.geturl())
    except PartnerSourceError as exc:
        raise PartnerDiscoveryError(str(exc)) from exc
    try:
        request = Request(
            safe_url,
            headers={
                "User-Agent": "MirrorTalkPartnerResearch/1.0",
                "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
            },
        )
        with urlopen(request, timeout=max(1.0, min(20.0, float(timeout_seconds)))) as response:
            raw = response.read(max_bytes + 1)
    except Exception as exc:
        raise PartnerDiscoveryError("Discovery feed request failed.") from exc
    if len(raw) > max_bytes:
        raise PartnerDiscoveryError("Discovery feed exceeded the bounded response size.")
    return parse_discovery_feed(raw)


def extract_candidate_name(title: str) -> str:
    """Conservatively extract the subject name from a discovery headline."""
    import re
    text = _clean_text(title)
    text = re.sub(r"^(?:exclusive|breaking|update|watch|interview|inside)\s*[:\-]\s*", "", text, flags=re.I)
    if " - " in text:
        head, tail = text.rsplit(" - ", 1)
        if 1 <= len(tail.split()) <= 6:
            text = head.strip()
    leading_descriptors = (
        r"bestselling|best-selling|award-winning|award winning|celebrity|acclaimed|beloved|global|"
        r"major|leading|iconic|famous|actor|actress|authors?|author|singer-songwriter|singer|musician|"
        r"athlete|olympian|comedian|journalist|broadcaster|tv host|presenter|producer|director|model|"
        r"advocate|speaker|psychologist|therapist|dr\.?|dame|sir"
    )
    for _ in range(4):
        updated = re.sub(rf"^(?:{leading_descriptors})\s+", "", text, flags=re.I).strip()
        if updated == text:
            break
        text = updated
    action_patterns = (
        r"\s*[’']s\s+",
        r"\s+to\s+",
        r"\s+(?:will|is|has|shares|shared|announces|announced|launches|launched|releases|released|reveals|revealed|unveils|unveiled|teams|partners|joins|brings|opens|celebrates|discusses|talks|named|receives|received|wins|won|earns|earned|honored|awarded|chosen)\b",
    )
    cuts = [
        match for match in (re.search(pattern, text, flags=re.I) for pattern in action_patterns)
        if match and match.start() >= 2
    ]
    if cuts:
        text = text[:min(cut.start() for cut in cuts)].strip()
    text = text.strip(" ,.;:—–-|\"'")
    text = re.sub(r"^(?:the|a|an)\s+", "", text, flags=re.I)
    if text.isupper() or sum(1 for word in text.split() if word.isupper() and len(word) > 2) >= 2:
        return ""
    if text.casefold().split() and text.casefold().split()[0] in {
        "how", "why", "what", "when", "where", "who", "one", "two", "three", "five", "watch",
        "inside", "exclusive", "breaking", "new", "review", "best", "top", "list", "photos", "video",
    }:
        return ""
    if not (2 <= len(text) <= 80) or not (1 <= len(text.split()) <= 6):
        return ""
    if any(term in text.casefold() for term in DISCOVERY_BLOCKED_TERMS):
        return ""
    if not re.search(r"[A-Za-z]", text):
        return ""
    return text


def classify_discovery_item(
    item: dict[str, Any],
    *,
    partner_type_hint: str = "public_figure",
    max_age_days: int = 90,
    now=None,
) -> tuple[dict[str, Any] | None, str]:
    """Return a safe candidate or a skip reason. Fresh, themed, high-profile only."""
    from datetime import datetime, timezone
    import re
    title = _clean_text(item.get("title"))
    link = _clean_text(item.get("link"))
    summary = _clean_text(item.get("summary"))
    publisher = _clean_text(item.get("publisher"))
    title_text = f"{title} {summary}".casefold()
    if not title or not link.startswith(("http://", "https://")):
        return None, "incomplete_item"
    if any(term in title_text for term in DISCOVERY_BLOCKED_TERMS):
        return None, "blocked_category"
    if not any(term in title_text for term in DISCOVERY_THEME_TERMS):
        return None, "theme_mismatch"
    publisher_hit = any(term in publisher.casefold() for term in DISCOVERY_TRUSTED_PUBLISHERS)
    profile_hit = any(term in title_text for term in DISCOVERY_HIGH_PROFILE_TERMS) or publisher_hit
    if not profile_hit:
        return None, "not_high_profile"
    published = _parse_published(item.get("published_at"))
    if published is None:
        return None, "missing_published_at"
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age_days = (current.astimezone(timezone.utc) - published).days
    if age_days > max_age_days or age_days < -2:
        return None, "stale_or_future"
    candidate_name = extract_candidate_name(title)
    if not candidate_name:
        return None, "no_subject_name"
    if len(title) > 300:
        title = title[:297].rstrip() + "..."
    if len(summary) > 300:
        summary = summary[:297].rstrip() + "..."
    fact_text = f"{publisher or 'Public source'} published “{title}”"
    if summary and summary.casefold() != title.casefold():
        fact_text += f": {summary}"
    if len(fact_text) > 800:
        fact_text = fact_text[:797].rstrip() + "..."
    if len(re.sub(r"\W", "", fact_text)) < 20:
        return None, "thin_fact"
    return {
        "candidate_name": candidate_name,
        "partner_type": partner_type_hint if partner_type_hint in {"public_figure", "brand"} else "public_figure",
        "source_url": link,
        "source_title": title,
        "publisher": publisher,
        "published_at": published.date().isoformat(),
        "fact_text": fact_text,
        "fingerprint_source": f"{candidate_name.casefold()}|{link}",
    }, ""
