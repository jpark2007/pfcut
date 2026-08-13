"""Source agent: turn a research claim into a ranked list of sources worth reading.

It runs two channels in parallel — live web search (through the model's server-side
search tool, restricted to the tiered domain list) and the free academic indexes —
then triages the union down to what is actually cuttable.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from pydantic import BaseModel, Field

from .. import llm
from ..config import Effort, Models
from ..models import SourceHit
from ..sources import academic, fetch, whitelist
from .prompts import PF_CONTEXT


class _Queries(BaseModel):
    queries: list[str] = Field(description="3-5 search queries covering different angles on the claim")
    academic_query: str = Field(description="One keyword query suited to an academic index")


class _WebResults(BaseModel):
    hits: list[SourceHit]


class _Triaged(BaseModel):
    class Scored(BaseModel):
        url: str
        relevance: float = Field(description="0-1: does this source plausibly contain a card for the claim")
        why: str = Field(description="One sentence: what card you expect to find here")
        keep: bool

    scored: list[Scored]


class SourceAgent:
    def __init__(self, max_tier: int = 3):
        self.max_tier = max_tier

    def find(self, claim: str, topic: str = "", *, limit: int = 8,
             min_year: int | None = None) -> list[SourceHit]:
        plan = self._plan(claim, topic)
        with ThreadPoolExecutor(max_workers=2) as pool:
            web_f = pool.submit(self._web, claim, topic, plan.queries)
            acad_f = pool.submit(academic.search_all, plan.academic_query, limit=10, min_year=min_year)
            hits = web_f.result() + acad_f.result()

        hits = self._dedupe(hits)
        hits = [h for h in hits if not whitelist.is_blocked(h.url)]
        # A source we cannot read is not a source. Drop these before triage so a
        # research slot isn't spent discovering the block one fetch later.
        unreadable = [h for h in hits if fetch.is_blocked_domain(h.url)]
        if unreadable:
            print(f"  - skipped {len(unreadable)} source(s) that block automated access "
                  f"({', '.join(sorted({whitelist.domain(h.url) for h in unreadable}))})")
        hits = [h for h in hits if not fetch.is_blocked_domain(h.url)]
        for h in hits:
            h.tier = min(h.tier, whitelist.tier_of(h.url))
        hits = [h for h in hits if h.tier <= self.max_tier]
        if not hits:
            return []

        return self._triage(claim, hits)[:limit]

    # --- steps ---------------------------------------------------------------
    def _plan(self, claim: str, topic: str) -> _Queries:
        return llm.structured(
            model=Models.TRIAGE,
            schema=_Queries,
            effort=Effort.TRIAGE,
            thinking=False,
            max_tokens=2000,
            system=PF_CONTEXT + "\nYou write search queries that surface evidence, not explainers.",
            user=(
                f"Resolution/topic: {topic or '(unspecified)'}\n"
                f"Claim we need evidence for: {claim}\n\n"
                "Write search queries that would surface a source containing a "
                "quotable, specific, warranted passage supporting this claim. "
                "Favor terms an expert would use over terms a student would use."
            ),
        )

    def _web(self, claim: str, topic: str, queries: list[str]) -> list[SourceHit]:
        try:
            res = llm.with_web(
                model=Models.SOURCE,
                schema=_WebResults,
                effort=Effort.SOURCE,
                max_searches=min(6, len(queries) + 1),
                allowed_domains=whitelist.preferred_domains(self.max_tier),
                system=PF_CONTEXT + "\nYou find primary sources. You never invent a URL.",
                user=(
                    f"Topic: {topic or '(unspecified)'}\n"
                    f"Claim: {claim}\n\n"
                    f"Search for sources supporting this claim. Suggested queries: {queries}\n\n"
                    "For each promising result, record the URL, title, outlet, author, "
                    "publication date, and a snippet of the most relevant text you saw. "
                    "Only include results you actually retrieved."
                ),
            )
            return res.hits
        except Exception as e:
            print(f"  ! web search failed: {e}")
            return []

    def _triage(self, claim: str, hits: list[SourceHit]) -> list[SourceHit]:
        listing = "\n".join(
            f"[{i}] tier{h.tier} {h.url}\n    {h.title}\n    {h.author} | {h.outlet} | {h.date_str}\n"
            f"    {h.snippet[:300]}"
            for i, h in enumerate(hits)
        )
        try:
            triaged = llm.structured(
                model=Models.TRIAGE,
                schema=_Triaged,
                effort=Effort.TRIAGE,
                thinking=False,
                max_tokens=4000,
                system=PF_CONTEXT + "\nYou decide which sources are worth the cost of reading in full.",
                user=(
                    f"Claim: {claim}\n\nCandidate sources:\n{listing}\n\n"
                    "For each, judge whether it plausibly contains a cuttable passage "
                    "supporting the claim. Reject explainers, opinion columns with no "
                    "data, listicles, and anything where the snippet suggests the "
                    "source argues the opposite. Set keep=false generously — reading "
                    "a bad source is expensive."
                ),
            )
        except Exception:
            return sorted(hits, key=lambda h: h.tier)

        scores = {s.url: s for s in triaged.scored}
        kept = []
        for h in hits:
            s = scores.get(h.url)
            if s and not s.keep:
                continue
            h.relevance = s.relevance if s else 0.5
            h.why = s.why if s else h.why
            kept.append(h)
        # Rank by tier first (source quality is doing real work in PF), then relevance.
        return sorted(kept, key=lambda h: (h.tier, -h.relevance))

    @staticmethod
    def _dedupe(hits: list[SourceHit]) -> list[SourceHit]:
        seen: set[str] = set()
        out = []
        for h in hits:
            key = h.url.rstrip("/").lower().replace("https://", "").replace("http://", "")
            if not h.url or key in seen:
                continue
            seen.add(key)
            out.append(h)
        return out
