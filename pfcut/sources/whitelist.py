"""Source tiering for Public Forum.

Judges weigh evidence by who said it. Tier 1 domains produce cards that survive a
source indict; tier 4 domains lose the card and cost credibility. The source
agent prefers low tiers and the cutter records the tier on every card.
"""
from __future__ import annotations

from urllib.parse import urlparse

TIER_1 = {  # peer-reviewed, government statistics, top-flight research orgs
    "nature.com", "science.org", "sciencedirect.com", "pnas.org", "nejm.org",
    "thelancet.com", "jamanetwork.com", "bmj.com", "cell.com", "springer.com",
    "tandfonline.com", "wiley.com", "cambridge.org", "oup.com", "jstor.org",
    "nber.org", "arxiv.org", "ssrn.com", "semanticscholar.org", "doi.org",
    "bls.gov", "census.gov", "cbo.gov", "gao.gov", "crsreports.congress.gov",
    "federalreserve.gov", "imf.org", "worldbank.org", "oecd.org", "un.org",
    "who.int", "cdc.gov", "nih.gov", "eia.gov", "epa.gov", "iea.org",
}

TIER_2 = {  # major think tanks, policy journals
    "brookings.edu", "cfr.org", "rand.org", "csis.org", "carnegieendowment.org",
    "piie.com", "urban.org", "taxpolicycenter.org", "americanprogress.org",
    "aei.org", "cato.org", "heritage.org", "manhattan-institute.org",
    "foreignaffairs.com", "foreignpolicy.com", "lawfaremedia.org",
    "chathamhouse.org", "iiss.org", "sipri.org", "hrw.org", "amnesty.org",
    "pewresearch.org", "gallup.com", "kff.org", "commonwealthfund.org",
    "epi.org", "bipartisanpolicy.org", "newamerica.org", "stimson.org",
}

TIER_3 = {  # reputable journalism
    "nytimes.com", "washingtonpost.com", "wsj.com", "ft.com", "economist.com",
    "reuters.com", "apnews.com", "bloomberg.com", "theatlantic.com",
    "bbc.com", "bbc.co.uk", "npr.org", "politico.com", "axios.com",
    "vox.com", "theguardian.com", "cnbc.com", "sciencenews.org",
    "scientificamerican.com", "statnews.com", "propublica.org", "nikkei.com",
    "aljazeera.com", "defensenews.com", "militarytimes.com", "govexec.com",
}

TIER_4_BLOCK = {  # never cut from these
    "wikipedia.org", "quora.com", "reddit.com", "medium.com", "substack.com",
    "blogspot.com", "wordpress.com", "answers.com", "coursehero.com",
    "studocu.com", "ukessays.com", "gradesfixer.com", "investopedia.com",
    "britannica.com", "chatgpt.com", "linkedin.com", "facebook.com", "x.com",
    "twitter.com", "youtube.com", "tiktok.com", "buzzfeed.com",
}


def domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def tier_of(url: str) -> int:
    """1 = strongest, 4 = do not cut."""
    d = domain(url)
    for tier, group in ((1, TIER_1), (2, TIER_2), (3, TIER_3), (4, TIER_4_BLOCK)):
        if any(d == g or d.endswith("." + g) for g in group):
            return tier
    if d.endswith(".gov") or d.endswith(".int"):
        return 1
    if d.endswith(".edu"):
        return 2
    return 3


def is_blocked(url: str) -> bool:
    return tier_of(url) == 4


def preferred_domains(max_tier: int = 3) -> list[str]:
    """Domain allowlist to hand the web_search tool."""
    out = list(TIER_1)
    if max_tier >= 2:
        out += list(TIER_2)
    if max_tier >= 3:
        out += list(TIER_3)
    return sorted(out)
