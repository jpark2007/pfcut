"""Free academic search: Semantic Scholar, arXiv, Crossref. No API keys required."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx

from ..models import SourceHit

TIMEOUT = httpx.Timeout(25.0, connect=10.0)
S2 = "https://api.semanticscholar.org/graph/v1/paper/search"
ARXIV = "https://export.arxiv.org/api/query"
CROSSREF = "https://api.crossref.org/works"

# arXiv and Crossref both redirect; without this every call silently returns [].
_CLIENT_ARGS = dict(timeout=TIMEOUT, follow_redirects=True)


def semantic_scholar(query: str, limit: int = 8, min_year: int | None = None) -> list[SourceHit]:
    params = {
        "query": query,
        "limit": limit,
        "fields": "title,abstract,year,authors,externalIds,openAccessPdf,venue,citationCount,url",
    }
    if min_year:
        params["year"] = f"{min_year}-"
    try:
        with httpx.Client(**_CLIENT_ARGS) as c:
            data = c.get(S2, params=params).raise_for_status().json()
    except httpx.HTTPError:
        return []

    hits = []
    for p in data.get("data", []):
        pdf = (p.get("openAccessPdf") or {}).get("url")
        doi = (p.get("externalIds") or {}).get("DOI")
        url = pdf or (f"https://doi.org/{doi}" if doi else p.get("url", ""))
        if not url:
            continue
        authors = [a["name"] for a in (p.get("authors") or [])]
        hits.append(
            SourceHit(
                url=url,
                title=p.get("title") or "",
                outlet=p.get("venue") or "",
                author=", ".join(authors[:3]),
                date_str=str(p.get("year") or ""),
                snippet=(p.get("abstract") or "")[:600],
                tier=1,
                why=f"peer-reviewed, {p.get('citationCount', 0)} citations",
            )
        )
    return hits


def arxiv(query: str, limit: int = 6) -> list[SourceHit]:
    params = {"search_query": f"all:{query}", "max_results": limit,
              "sortBy": "relevance", "sortOrder": "descending"}
    try:
        with httpx.Client(**_CLIENT_ARGS) as c:
            xml = c.get(ARXIV, params=params).raise_for_status().text
    except httpx.HTTPError:
        return []

    ns = {"a": "http://www.w3.org/2005/Atom"}
    hits = []
    for e in ET.fromstring(xml).findall("a:entry", ns):
        link = e.findtext("a:id", "", ns)
        authors = [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)]
        hits.append(
            SourceHit(
                url=link,
                title=re.sub(r"\s+", " ", e.findtext("a:title", "", ns)).strip(),
                outlet="arXiv preprint",
                author=", ".join(authors[:3]),
                date_str=(e.findtext("a:published", "", ns) or "")[:10],
                snippet=re.sub(r"\s+", " ", e.findtext("a:summary", "", ns)).strip()[:600],
                tier=2,  # preprint: not peer reviewed, so a notch below tier 1
                why="arXiv preprint (not peer reviewed — check before reading)",
            )
        )
    return hits


def crossref(query: str, limit: int = 6, min_year: int | None = None) -> list[SourceHit]:
    params: dict = {"query.bibliographic": query, "rows": limit, "sort": "relevance"}
    if min_year:
        params["filter"] = f"from-pub-date:{min_year}-01-01"
    try:
        with httpx.Client(**_CLIENT_ARGS, headers={"User-Agent": "pfcut/1.0 (debate research)"}) as c:
            data = c.get(CROSSREF, params=params).raise_for_status().json()
    except httpx.HTTPError:
        return []

    hits = []
    for it in data.get("message", {}).get("items", []):
        authors = [f"{a.get('given','')} {a.get('family','')}".strip() for a in it.get("author", [])[:3]]
        parts = (it.get("published-print") or it.get("published-online") or {}).get("date-parts", [[None]])
        year = str(parts[0][0]) if parts and parts[0] and parts[0][0] else ""
        hits.append(
            SourceHit(
                url=it.get("URL", ""),
                title=(it.get("title") or [""])[0],
                outlet=(it.get("container-title") or [""])[0],
                author=", ".join(authors),
                date_str=year,
                snippet=(it.get("abstract") or "")[:600],
                tier=1,
                why=f"{it.get('type','journal-article')}, {it.get('is-referenced-by-count', 0)} citations",
            )
        )
    return [h for h in hits if h.url]


def search_all(query: str, *, limit: int = 12, min_year: int | None = None) -> list[SourceHit]:
    """Query every academic index and dedupe by URL."""
    seen: set[str] = set()
    out: list[SourceHit] = []
    for fn in (lambda: semantic_scholar(query, 8, min_year),
               lambda: crossref(query, 6, min_year),
               lambda: arxiv(query, 4)):
        for h in fn():
            key = h.url.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(h)
    return out[:limit]
