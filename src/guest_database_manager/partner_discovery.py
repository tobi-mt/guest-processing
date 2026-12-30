"""Curated, source-linked partner signals for the review workspace.

Live discovery is deliberately supplied through configured feeds/providers in production;
these independently researched seed signals give the team a safe initial queue.
"""

from __future__ import annotations

import re
from typing import Any


CURATED_SIGNALS: tuple[dict[str, Any], ...] = (
    {
        "organisation_name": "Institute for Spirituality and Health",
        "region": "north_america",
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
        "region": "north_america",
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
        "region": "north_america",
        "website": "https://bakerpublishinggroup.com",
        "partner_type": "author_publisher",
        "research_summary": "A current Christian parenting and resilience book launch with a clear Mirror Talk alignment.",
        "evidence": (
            {"source_url": "https://bakerpublishinggroup.com/pages/sissy-goff-and-david-thomass-capable-lands-on-nyt-bestsellers-list-and-usa-today-bestsellers-list", "source_title": "Capable press release", "published_at": "2026-05-01", "fact_text": "Bethany House released Capable by Sissy Goff and David Thomas on April 21, 2026, about helping children develop resilience and confidence."},
            {"source_url": "https://newassets.bakerpublishinggroup.com/misc/catalogs/catalog_sp26/SP26_Nonfiction_Catalog.pdf", "source_title": "Spring 2026 catalogue", "published_at": "2026", "fact_text": "The publisher catalogue presents Capable as guidance for parents helping children face challenges and develop resilience."},
        ),
    },
    {
        "organisation_name": "South African Depression and Anxiety Group (SADAG)",
        "region": "africa",
        "website": "https://www.sadag.org/",
        "partner_type": "charity",
        "research_summary": "South African non-profit mental health organisation providing support, education, advocacy and counselling through helplines and community programmes.",
        "evidence": (
            {"source_url": "https://www.sadag.org/", "source_title": "SADAG — South African Depression and Anxiety Group", "fact_text": "SADAG is a South African non-profit mental health organisation that provides support, education, advocacy and counselling through helplines and community programmes."},
            {"source_url": "https://en.wikipedia.org/wiki/South_African_Depression_and_Anxiety_Group", "source_title": "SADAG overview", "fact_text": "The South African Depression and Anxiety Group (SADAG) is a South African non-profit mental health organisation providing support, education and advocacy."},
        ),
    },
    {
        "organisation_name": "The Live Love Laugh Foundation",
        "region": "asia",
        "website": "https://www.thelivelovelaughfoundation.org/",
        "partner_type": "charity",
        "research_summary": "Indian mental health foundation and NGO working to reduce stigma and improve mental health awareness.",
        "evidence": (
            {"source_url": "https://www.thelivelovelaughfoundation.org/", "source_title": "Live Love Laugh — Mental Health Foundation & NGO in India", "fact_text": "The Live Love Laugh Foundation is a mental health foundation and NGO in India working to reduce stigma and improve mental health awareness."},
            {"source_url": "https://en.wikipedia.org/wiki/The_Live_Love_Laugh_Foundation", "source_title": "The Live Love Laugh Foundation overview", "fact_text": "The Live Love Laugh Foundation is a non-profit organisation that deals with mental health issues."},
        ),
    },
    {
        "organisation_name": "Mental Health Foundation",
        "region": "europe",
        "website": "https://www.mentalhealth.org.uk/",
        "partner_type": "wellbeing",
        "research_summary": "UK-based charity dedicated to promoting good mental health and addressing mental health issues.",
        "evidence": (
            {"source_url": "https://www.mentalhealth.org.uk/", "source_title": "Mental Health Foundation — Everyone deserves good mental health", "fact_text": "The Mental Health Foundation is a UK-based charity dedicated to promoting good mental health and addressing mental health issues."},
            {"source_url": "https://en.wikipedia.org/wiki/Mental_Health_Foundation", "source_title": "Mental Health Foundation overview", "fact_text": "The Mental Health Foundation is a UK-based charity dedicated to promoting good mental health and addressing mental health issues."},
        ),
    },
    {
        "organisation_name": "Samaritans",
        "region": "europe",
        "website": "https://www.samaritans.org/",
        "partner_type": "charity",
        "research_summary": "Registered charity providing emotional support to anyone in emotional distress or at risk of suicide through listening services.",
        "evidence": (
            {"source_url": "https://www.samaritans.org/", "source_title": "Samaritans — Here to listen", "fact_text": "Samaritans is a registered charity aimed at providing emotional support to anyone in emotional distress, struggling to cope, or at risk of suicide through listening services."},
            {"source_url": "https://en.wikipedia.org/wiki/Samaritans_(charity)", "source_title": "Samaritans (charity) overview", "fact_text": "Samaritans is a registered charity providing emotional support to anyone in emotional distress, struggling to cope or at risk of suicide through listening services."},
        ),
    },
    {
        "organisation_name": "Centro de Valorização da Vida (CVV)",
        "region": "latin_america",
        "website": "https://cvv.org.br/",
        "partner_type": "charity",
        "research_summary": "Brazilian non-profit civil association providing emotional support and suicide prevention services.",
        "evidence": (
            {"source_url": "https://cvv.org.br/", "source_title": "CVV — Centro de Valorização da Vida", "fact_text": "CVV is a Brazilian non-profit civil association providing emotional support and suicide prevention services."},
            {"source_url": "https://pt.wikipedia.org/wiki/Centro_de_Valoriza%C3%A7%C3%A3o_da_Vida", "source_title": "Centro de Valorização da Vida overview", "fact_text": "Centro de Valorização da Vida (CVV) is a Brazilian non-profit civil association founded in 1962 that offers emotional support and suicide prevention."},
        ),
    },
    {
        "organisation_name": "Embrace",
        "region": "middle_east",
        "website": "https://embracelebanon.org/",
        "partner_type": "charity",
        "research_summary": "Lebanese NGO working since 2013 to make mental health care accessible in Lebanon and operating the 1564 support helpline.",
        "evidence": (
            {"source_url": "https://embracelebanon.org/", "source_title": "Embrace — Mental health care for everyone in Lebanon", "fact_text": "Embrace is a Lebanese NGO working since 2013 so that mental health care reaches everyone in Lebanon and operates the 1564 support helpline."},
            {"source_url": "https://www.propeace.de/en/embrace-mental-health-care-and-suicide-prevention", "source_title": "Embrace: Mental Health Care and Suicide Prevention — Pro Peace", "fact_text": "Since 2013, the Lebanese non-profit organisation Embrace has worked in mental health care and suicide prevention."},
        ),
    },
    {
        "organisation_name": "Beyond Blue",
        "region": "oceania",
        "website": "https://www.beyondblue.org.au/",
        "partner_type": "wellbeing",
        "research_summary": "Australian mental health and wellbeing support organisation providing programmes for depression, anxiety and suicide prevention.",
        "evidence": (
            {"source_url": "https://www.beyondblue.org.au/", "source_title": "Beyond Blue — 24/7 Support for Anxiety, Depression and Suicide Prevention", "fact_text": "Beyond Blue is an Australian mental health and wellbeing support organisation providing support programmes for depression, anxiety and suicide prevention."},
            {"source_url": "https://en.wikipedia.org/wiki/Beyond_Blue", "source_title": "Beyond Blue overview", "fact_text": "Beyond Blue is an Australian mental health and wellbeing support organisation providing support programmes to address depression, anxiety and related issues."},
        ),
    },
    {
        "organisation_name": "Black Dog Institute",
        "region": "oceania",
        "website": "https://www.blackdoginstitute.org.au/",
        "partner_type": "wellbeing",
        "research_summary": "Australian not-for-profit research institute focused on diagnosis, treatment and prevention of mood disorders such as depression and anxiety.",
        "evidence": (
            {"source_url": "https://www.blackdoginstitute.org.au/", "source_title": "Black Dog Institute — Better Mental Health", "fact_text": "The Black Dog Institute is an Australian not-for-profit research institute focused on diagnosis, treatment and prevention of mood disorders such as depression and anxiety."},
            {"source_url": "https://en.wikipedia.org/wiki/Black_Dog_Institute", "source_title": "Black Dog Institute overview", "fact_text": "The Black Dog Institute is a not-for-profit facility for diagnosis, treatment and prevention of mood disorders such as depression, anxiety and bipolar disorder."},
        ),
    },
)


def curated_signals() -> list[dict[str, Any]]:
    """Return copy-safe, importable suggestions; no personal contacts are included."""
    return [dict(signal, evidence=[dict(item) for item in signal["evidence"]]) for signal in CURATED_SIGNALS]


class PartnerDiscoveryError(RuntimeError):
    """A discovery feed violated safety, validation, or freshness policy."""


DISCOVERY_REGION_EDITIONS: dict[str, dict[str, object]] = {
    "global": {
        "label": "Global",
        "editions": (("US:en", "US", "en-US", "global"),),
    },
    "africa": {
        "label": "Africa",
        "editions": (
            ("ZA:en", "ZA", "en-ZA", "South Africa"),
            ("NG:en", "NG", "en-NG", "Nigeria"),
            ("KE:en", "KE", "en-KE", "Kenya"),
        ),
    },
    "asia": {
        "label": "Asia",
        "editions": (("IN:en", "IN", "en-IN", "India"), ("SG:en", "SG", "en-SG", "Singapore")),
    },
    "europe": {
        "label": "Europe",
        "editions": (("GB:en", "GB", "en-GB", "UK"), ("IE:en", "IE", "en-IE", "Ireland")),
    },
    "latin_america": {
        "label": "Latin America",
        "editions": (("US:en", "US", "en-US", "Latin America"),),
    },
    "middle_east": {
        "label": "Middle East",
        "editions": (("AE:en", "AE", "en-AE", "UAE"),),
    },
    "north_america": {
        "label": "North America",
        "editions": (("CA:en", "CA", "en-CA", "Canada"),),
    },
    "oceania": {
        "label": "Oceania",
        "editions": (("AU:en", "AU", "en-AU", "Australia"), ("NZ:en", "NZ", "en-NZ", "New Zealand")),
    },
}

REGIONAL_QUERY_SPECS: tuple[tuple[str, str], ...] = (
    ("mental health advocate new book {terms}", "public_figure"),
    ("mental health charity founder {terms}", "charity"),
    ("wellness brand mental health campaign {terms}", "brand"),
    ("wellbeing founder {terms}", "public_figure"),
)

REGIONAL_LOOKALIKE_SPECS: tuple[tuple[str, str], ...] = (
    ("mental health advocate {terms} podcast interview", "public_figure"),
    ("{terms} wellness brand social impact partnership", "brand"),
)

REGION_PUBLISHER_HINTS: dict[str, tuple[str, ...]] = {
    "africa": (
        "premium times", "punch", "vanguard", "thisday", "guardian nigeria", "daily trust",
        "businessday", "east african", "the citizen", "daily nation", "nation africa", "news24",
        "timeslive", "sowetan", "iol", "south african", "mail & guardian", "allafrica",
        "ghanaweb", "myjoyonline", "citinewsroom", "the new times", "africanews", "kenyan",
        "nigeria", "ghana", "rwanda", "uganda",
    ),
    "asia": (
        "the hindu", "times of india", "indian express", "hindustan times", "economic times",
        "ndtv", "scroll.in", "the wire", "the print", "strait times", "channel news asia",
        "scmp", "south china morning post", "nikkei asia", "japan times", "korea herald",
        "korea times", "philippine star", "rappler", "jakarta post", "bangkok post",
        "the star", "malay mail", "dawn", "express tribune", "geo news", "daily star",
        "kathmandu post", "the diplomat", "asia times", "asiaone",
    ),
    "europe": (
        "bbc", "the guardian", "the times", "the telegraph", "the independent",
        "financial times", "sky news", "euronews", "deutsche welle", "dw.com", "der spiegel",
        "die zeit", "frankfurter allgemeine", "süddeutsche", "le monde", "france 24", "rfi",
        "le figaro", "rte", "irish times", "irish independent", "politico europe",
        "politico.eu", "the local", "dutchnews", "nltimes", "sifted", "tech.eu", "el país",
        "elpais", "la vanguardia", "corriere della sera", "la repubblica", "ansa", "publico",
        "expresso", "observador", "swissinfo", "the nordic", "sveriges radio", "mental health foundation",
    ),
    "latin_america": (
        "buenos aires herald", "rio times", "brazil report", "brazilian report",
        "mexico news daily", "tico times", "santiago times", "latinvex",
    ),
    "middle_east": (
        "arab news", "gulf news", "khaleej times", "the national", "jordan times",
        "egypt independent", "ahram online", "daily sabah", "hurriyet daily news",
        "the new arab", "middle east eye", "al arabiya english", "gulf times",
        "oman daily observer", "saudi gazette", "the peninsula", "kuwait times",
    ),
    "north_america": (
        "people", "forbes", "usa today", "time", "newsweek", "new york times",
        "los angeles times", "washington post", "wall street journal", "rolling stone",
        "pitchfork", "variety", "hollywood reporter", "publishers weekly", "shelf awareness",
        "billboard", "spin", "abc news", "npr", "cnn", "patriot ledger", "usa today",
        "globe and mail", "national post", "toronto star", "cbc", "ctv news", "global news",
        "st. albert gazette", "burlingtontoday", "oakville news", "retail times",
    ),
    "oceania": (
        "abc.net.au", "sydney morning herald", "the age", "the australian", "news.com.au",
        "the west australian", "sbs news", "rnz", "new zealand herald", "nz herald", "stuff",
    ),
}

CC_TLD_REGIONS: dict[str, str] = {
    "za": "africa", "ng": "africa", "ke": "africa", "gh": "africa", "ug": "africa", "rw": "africa",
    "tz": "africa", "eg": "africa", "ma": "africa",
    "in": "asia", "sg": "asia", "ph": "asia", "pk": "asia", "lk": "asia", "bd": "asia",
    "np": "asia", "my": "asia", "id": "asia", "th": "asia", "vn": "asia", "jp": "asia",
    "kr": "asia", "hk": "asia", "cn": "asia", "tw": "asia",
    "uk": "europe", "ie": "europe", "de": "europe", "fr": "europe", "es": "europe", "it": "europe",
    "nl": "europe", "be": "europe", "ch": "europe", "at": "europe", "se": "europe", "no": "europe",
    "dk": "europe", "fi": "europe", "pt": "europe", "pl": "europe",
    "au": "oceania", "nz": "oceania", "fj": "oceania",
    "ca": "north_america", "us": "north_america",
    "ae": "middle_east", "sa": "middle_east", "qa": "middle_east", "kw": "middle_east",
    "om": "middle_east", "bh": "middle_east", "jo": "middle_east", "lb": "middle_east", "il": "middle_east",
    "br": "latin_america", "mx": "latin_america", "ar": "latin_america", "cl": "latin_america",
    "co": "latin_america", "pe": "latin_america", "uy": "latin_america", "ec": "latin_america",
    "cr": "latin_america", "pa": "latin_america",
}


def infer_discovery_region(query_region: str, publisher: str, link: str) -> str:
    """Return a truthful region for an imported candidate, falling back to the query region."""
    from urllib.parse import urlparse
    text = _clean_text(publisher).casefold()
    for region, hints in REGION_PUBLISHER_HINTS.items():
        if any(hint in text for hint in hints):
            return region
    host = (urlparse(str(link or "")).hostname or "").casefold()
    parts = host.split(".")
    if len(parts) >= 2 and parts[-1] in CC_TLD_REGIONS:
        return CC_TLD_REGIONS[parts[-1]]
    if host.endswith(".co.uk") or host.endswith(".org.uk"):
        return "europe"
    normalized = str(query_region or "").strip().casefold()
    return normalized if normalized in DISCOVERY_REGION_EDITIONS else "global"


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
    "speaker", "creator", "purpose-led", "laureate", "mbe", "obe", "cbe", "order of",
    "commonwealth", "pan african", "pan-african", "african union", "asean",
    "european parliament", "unicef", "tedx", "forbes 30", "30 under 30",
    "100 most influential", "bbc 100 women", "paralympian", "world champion",
    "national bestseller", "celebrated", "acclaimed", "renowned", "pioneering",
    "trailblazing", "honorary doctorate", "knighted", "leading expert", "leading voice",
    "leading advocate", "industry leader", "thought leader",
    "advocate", "founder", "ceo", "chief executive", "professor", "psychologist",
    "therapist", "counsellor", "counselor", "researcher", "novelist", "journalist",
    "managing director", "medical director", "executive director", "president", "chair",
    "pastor", "gospel artist", "gospel singer", "gospel musician", "gospel minister",
    "worship leader", "faith leader", "evangelist", "preacher", "christian artist",
    "christian singer", "ministry leader",
)
DISCOVERY_TRUSTED_PUBLISHERS = (
    # Global wires and established international outlets
    "business wire", "pr newswire", "prnewswire", "reuters", "associated press", "ap news", "afp",
    "people", "forbes", "usa today", "time", "newsweek", "the new york times", "new york times",
    "los angeles times", "washington post", "the wall street journal", "rolling stone",
    "pitchfork", "variety", "hollywood reporter", "publishers weekly", "shelf awareness",
    "billboard", "spin", "abc news", "today", "npr", "bbc", "cnn", "the guardian", "harpercollins",
    "penguin random house", "baker publishing group", "euronews",
    # Africa (English-language)
    "premium times", "the punch", "punch", "vanguard", "thisday", "the guardian nigeria",
    "daily trust", "businessday", "the east african", "the citizen", "daily nation",
    "nation africa", "news24", "timeslive", "sowetan live", "iol", "the south african",
    "mail & guardian", "groundup", "allafrica", "ghanaweb", "myjoyonline", "citinewsroom",
    "the new times", "the monitor", "africanews", "bbc africa", "cnn africa", "the namibian",
    # Asia (English-language)
    "the hindu", "times of india", "the indian express", "hindustan times", "the economic times",
    "mint", "ndtv", "scroll.in", "the wire", "the print", "the strait times", "straitstimes",
    "channel news asia", "cna", "the business times", "scmp", "south china morning post",
    "nikkei asia", "the japan times", "korea herald", "the korea times", "the philippine star",
    "rappler", "the jakarta post", "the jakarta globe", "bangkok post", "the nation thailand",
    "the star", "malay mail", "the edge malaysia", "dawn", "the express tribune", "geo news",
    "the daily star", "the kathmandu post", "the diplomat", "asia times", "asiaone",
    # Europe
    "the times", "the telegraph", "the independent", "financial times", "sky news",
    "deutsche welle", "dw.com", "der spiegel", "die zeit", "frankfurter allgemeine",
    "süddeutsche", "le monde", "france 24", "rfi", "le figaro", "rte", "irish times",
    "the irish independent", "politico europe", "politico.eu", "the local", "dutchnews",
    "nltimes", "sifted", "tech.eu", "el país", "elpais", "la vanguardia", "corriere della sera",
    "la repubblica", "ansa", "publico", "expresso", "observador", "swissinfo", "the nordic",
    "sveriges radio",
    # Oceania
    "abc.net.au", "the sydney morning herald", "sydney morning herald", "the age",
    "the australian", "news.com.au", "the west australian", "sbs news", "rnz",
    "the new zealand herald", "nz herald", "stuff",
    # Latin America (English-language)
    "buenos aires herald", "the rio times", "rio times", "brazil report", "the brazilian report",
    "mexico news daily", "the tico times", "santiago times", "latinvex",
    # North America (Canada)
    "the globe and mail", "globe and mail", "national post", "the toronto star", "toronto star",
    "cbc", "ctv news", "global news",
    # Middle East (English-language)
    "arab news", "gulf news", "khaleej times", "the national", "the national news",
    "jordan times", "the jordan times", "egypt independent", "ahram online", "daily sabah",
    "hurriyet daily news", "the new arab", "middle east eye", "al arabiya english",
    "gulf times", "oman daily observer", "saudi gazette", "the peninsula", "kuwait times",
)
DISCOVERY_BLOCKED_TERMS = (
    "casino", "gambling", "betting", "payday loan", "adult content",
    "adult entertainment", "pornography", "porn", "escort", "crypto",
)


def _discovery_year() -> int:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).year


def default_discovery_queries() -> list[dict[str, Any]]:
    """Evergreen English-first discovery prompts across global and regional editions."""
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
    queries: list[dict[str, Any]] = [
        {
            "query_text": template.format(year=year, next_year=year + 1),
            "partner_type": partner_type,
            "source": "news_rss",
            "region": "global",
            "edition": "US:en",
        }
        for template, partner_type in specs
    ]
    for region, config in DISCOVERY_REGION_EDITIONS.items():
        if region == "global":
            continue
        for ceid, _gl, _hl, terms in config["editions"]:
            for template, partner_type in REGIONAL_QUERY_SPECS:
                queries.append({
                    "query_text": template.format(terms=terms),
                    "partner_type": partner_type,
                    "source": "regional_news_rss",
                    "region": region,
                    "edition": ceid,
                })
    return queries


FLAGSHIP_CALIBRE_QUERY_SPECS: tuple[tuple[str, str], ...] = (
    ("award-winning gospel artist interview {year}", "public_figure"),
    ("gospel singer faith hope interview {year}", "public_figure"),
    ("pastor faith hope healing interview {year}", "public_figure"),
    ('"bestselling author" faith hope new book {year}', "public_figure"),
    ("Christian singer hope mental health {year}", "public_figure"),
    ("gospel artist new album faith interview {year}", "public_figure"),
)

FLAGSHIP_CALIBRE_REGIONAL_QUERY_SPECS: tuple[tuple[str, str], ...] = (
    ("gospel artist faith {terms} interview {year}", "public_figure"),
    ("faith leader hope {terms} interview {year}", "public_figure"),
)


def flagship_calibre_queries(*, year: int | None = None) -> list[dict[str, str]]:
    """Standing sourcing prompts for established, high-calibre faith and purpose leaders.

    These prompts surface public signals for research review only. A lead still needs an
    official profile, independent supporting sources, a verified public recipient and a
    clean reputation review before it can be recommended.
    """
    year = year or _discovery_year()
    queries: list[dict[str, str]] = []
    for template, partner_type in FLAGSHIP_CALIBRE_QUERY_SPECS:
        queries.append({
            "query_text": template.format(year=year),
            "partner_type": partner_type,
            "source": "flagship_calibre_query",
            "region": "global",
            "edition": "US:en",
        })
    for region, config in DISCOVERY_REGION_EDITIONS.items():
        if region == "global":
            continue
        for ceid, _gl, _hl, terms in config["editions"]:
            for template, partner_type in FLAGSHIP_CALIBRE_REGIONAL_QUERY_SPECS:
                queries.append({
                    "query_text": template.format(terms=terms, year=year),
                    "partner_type": partner_type,
                    "source": "flagship_calibre_query",
                    "region": region,
                    "edition": ceid,
                })
    return queries


def regional_lookalike_queries(*, year: int | None = None) -> list[dict[str, str]]:
    """English-first regional lookalike research prompts for approved public feeds."""
    queries: list[dict[str, str]] = []
    for region, config in DISCOVERY_REGION_EDITIONS.items():
        if region == "global":
            continue
        for ceid, _gl, _hl, terms in config["editions"]:
            for template, partner_type in REGIONAL_LOOKALIKE_SPECS:
                queries.append({
                    "query_text": template.format(terms=terms),
                    "partner_type": partner_type,
                    "source": "regional_lookalike_query",
                    "region": region,
                    "edition": ceid,
                })
    return queries


def discovery_feed_url(query_text: str, *, region: str = "global", edition: str = "") -> str:
    from urllib.parse import quote_plus
    query = _clean_text(query_text)
    if "when:" not in query.casefold():
        query = f"{query} when:90d"
    config = DISCOVERY_REGION_EDITIONS.get(str(region or "").strip().casefold()) or DISCOVERY_REGION_EDITIONS["global"]
    editions = config["editions"]
    chosen = next((item for item in editions if item[0] == str(edition or "").strip()), editions[0])
    ceid, gl, hl = chosen[0], chosen[1], chosen[2]
    return (
        "https://news.google.com/rss/search?q="
        + quote_plus(query)
        + f"&hl={hl}&gl={gl}&ceid={ceid}"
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
        source_url = ""
        if source_node is not None:
            source_url = _clean_text(source_node.attrib.get("url") or "")
        if source_url and not source_url.startswith(("http://", "https://")):
            source_url = ""
        if not publisher and " - " in title:
            publisher = title.rsplit(" - ", 1)[-1].strip()
        items.append({
            "title": title,
            "link": link,
            "published_at": published,
            "summary": summary,
            "publisher": publisher,
            "source_url": source_url,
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


DISCOVERY_PROFILE_PATTERNS = (
    re.compile(
        r"\b(?:leading|prominent|influential|celebrated|acclaimed|renowned|pioneering|trailblazing|"
        r"award-winning|best-selling|bestselling|world-renowned|globally recognized)\s+"
        r"(?:[a-z-]+\s+){0,3}(?:author|advocate|expert|voice|figure|actor|actress|musician|singer|"
        r"songwriter|athlete|olympian|speaker|founder|ceo|leader|psychologist|therapist|doctor|"
        r"creator|designer|chef|presenter|journalist|broadcaster)\b",
        flags=re.I,
    ),
)
DISCOVERY_ANNOUNCEMENT_TERMS = (
    "announces", "announced", "launches", "launched", "releases", "released",
    "unveils", "unveiled", "named", "wins", "won", "honored", "honoured", "awarded",
    "receives", "received", "joins", "joined", "partners", "partnered", "celebrates",
    "celebrated", "introduces", "introduced", "appoints", "appointed", "publishes",
    "published", "debuts", "opens",
)
NON_NAME_WORDS = {
    "would", "could", "should", "says", "said", "adds", "add", "needs", "need",
    "forced", "forces", "announces", "announced", "launches", "launched", "releases",
    "released", "unveils", "unveiled", "named", "wins", "won", "awarded", "receives",
    "received", "joins", "joined", "celebrates", "discusses", "talks", "shares",
    "shared", "opens", "opened", "hosts", "hosted", "introduces", "appointed",
    "publishes", "published", "ministers", "minister", "government", "refugees",
    "refugee", "hockey", "fest", "festival", "mental", "campaign", "program",
    "programme", "initiative", "podcast", "interview", "book", "memoir", "latest",
    "news", "report", "reports", "update", "live", "watch", "video", "photos",
    "list", "best", "top", "more", "most", "new", "first", "last", "today", "week",
    "year", "as", "at", "on", "in", "to", "of", "for", "and", "or", "but", "the",
    "a", "an", "this", "that", "these", "those", "it", "its", "we", "our", "you",
    "your", "they", "their", "he", "she", "his", "her", "from", "with", "after",
    "before", "over", "under", "amid", "against", "into", "about", "by", "is",
    "are", "was", "were", "be", "been", "being", "has", "have", "had", "do",
    "does", "did", "not", "no", "yes", "here", "there", "how", "why", "what",
    "when", "where", "who", "which", "up", "down", "out", "off", "again",
    "men", "women", "people", "children", "kids", "youth", "students", "families",
    "patients", "workers", "volunteers", "advocates", "founders", "leaders",
    "experts", "researchers", "doctors", "therapists", "nurses", "teachers",
    "parents", "carers", "caregivers", "communities", "charities", "brands",
    "companies", "organisations", "organizations", "friend", "friends", "recovery", "resilience",
}
NAME_CONNECTORS = {"of", "the", "and", "for", "&", "de", "la", "van", "von", "da", "di", "du", "el", "al", "bin", "st", "saint"}


def _token_is_name_like(token: str, index: int, total: int) -> bool:
    raw = token.strip(".,'’\"()")
    if not raw:
        return False
    low = raw.casefold()
    if any(char.isdigit() for char in raw):
        return False
    if low in NAME_CONNECTORS:
        return 0 < index < total - 1
    if low in NON_NAME_WORDS:
        return False
    letters = [char for char in raw if char.isalpha()]
    if not letters:
        return False
    return any(char.isupper() for char in raw) or any(not char.isascii() for char in letters)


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
        r"gospel artist|gospel singer|gospel musician|gospel minister|worship leader|faith leader|"
        r"christian artist|christian singer|ministry leader|pastor|evangelist|preacher|"
        r"athlete|olympian|comedian|journalist|broadcaster|tv host|presenter|producer|director|model|"
        r"advocate|speaker|psychologist|therapist|dr\.?|dame|sir"
    )
    for _ in range(4):
        updated = re.sub(rf"^(?:{leading_descriptors})\s+", "", text, flags=re.I).strip()
        if updated == text:
            break
        text = updated
    role_prefix = (
        r"^(?:(?:mental|health|wellbeing|well-being|faith|leadership|business|brand|global|"
        r"international|community|social|media|television|tv|radio|senior|former|leading)\s+){0,4}"
        r"(?:advocate|activist|author|speaker|psychologist|therapist|coach|founder|leader|expert|"
        r"commentator|journalist|broadcaster|presenter|host)\s+"
    )
    for _ in range(2):
        updated = re.sub(role_prefix, "", text, flags=re.I).strip()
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
    if not (2 <= len(text) <= 80) or not (1 <= len(text.split()) <= 5):
        return ""
    if any(term in text.casefold() for term in DISCOVERY_BLOCKED_TERMS):
        return ""
    if not re.search(r"[^\W\d_]", text):
        return ""
    tokens = text.split()
    if not all(_token_is_name_like(token, index, len(tokens)) for index, token in enumerate(tokens)):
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
    profile_hit = (
        any(term in title_text for term in DISCOVERY_HIGH_PROFILE_TERMS)
        or any(pattern.search(title_text) for pattern in DISCOVERY_PROFILE_PATTERNS)
        or (publisher_hit and any(term in title_text for term in DISCOVERY_ANNOUNCEMENT_TERMS))
    )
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
        "partner_type": partner_type_hint if partner_type_hint in {
            "author_publisher", "public_figure", "brand", "wellbeing",
            "faith_community", "leadership", "education_tool", "charity",
        } else "public_figure",
        "source_url": link,
        "source_title": title,
        "publisher": publisher,
        "published_at": published.date().isoformat(),
        "fact_text": fact_text,
        "fingerprint_source": f"{candidate_name.casefold()}|{link}",
    }, ""
