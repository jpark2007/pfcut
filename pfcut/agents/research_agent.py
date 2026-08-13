"""Research agent: read a source in full and pull out the passages worth cutting.

This is the step that keeps the cutter honest. It works on the real article text
fetched to disk, returns exact passages plus author qualifications, and refuses
when a source doesn't say what the search snippet implied it said.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from .. import llm
from ..config import Effort, Models
from ..models import Cite, SourceHit
from ..sources.fetch import FetchError, fetch_text
from .prompts import PF_CONTEXT


class Passage(BaseModel):
    text: str = Field(
        description="A whole relevant SECTION of the article, copied exactly — 150-1200 "
        "words, complete paragraphs separated by blank lines. Include the context "
        "around the key claim; the cutter shrinks what isn't read rather than deleting it."
    )
    supports: str = Field(description="The specific claim this passage proves, in one sentence")
    warrant: str = Field(description="The mechanism or evidence in the passage that does the proving")
    specificity: float = Field(description="0-1: how specific — numbers/mechanisms high, vibes low")
    caveats: str = Field(default="", description="Anything a hostile team could use against this card")


class SourceRead(BaseModel):
    supports_claim: bool = Field(description="False if the article does not actually support the claim")
    reason_if_not: str = ""
    author_full: str = ""
    author_last: str = ""
    quals: str = Field(default="", description="Credentials as stated in the article or its byline")
    outlet: str = ""
    title: str = ""
    date_str: str = ""
    year: str = ""
    passages: list[Passage] = Field(default_factory=list)


class ResearchAgent:
    def read(self, hit: SourceHit, claim: str, *, topic: str = "") -> tuple[SourceRead, str, Cite] | None:
        """Fetch and analyze one source. Returns (analysis, full_text, cite) or None."""
        try:
            text = fetch_text(hit.url)
        except FetchError as e:
            print(f"  ! {e}")
            return None

        try:
            read = llm.structured(
                model=Models.RESEARCH,
                schema=SourceRead,
                effort=Effort.RESEARCH,
                max_tokens=16000,
                system=PF_CONTEXT
                + "\nYou extract quotable passages. Every passage you return must be "
                "copied character-for-character from the article text you were given. "
                "If you cannot find the words in the text, you do not return them.",
                user=(
                    f"Topic: {topic or '(unspecified)'}\n"
                    f"Claim we need evidence for: {claim}\n"
                    f"Source URL: {hit.url}\n\n"
                    "ARTICLE TEXT:\n<<<\n" + text + "\n>>>\n\n"
                    "First decide honestly whether this article supports the claim. If it "
                    "doesn't — if it's about something adjacent, or argues the other way, "
                    "or only mentions the topic in passing — set supports_claim=false and "
                    "explain. That is a useful answer.\n\n"
                    "If it does support the claim, return up to 3 candidate sections, best "
                    "first. Copy each section exactly, as whole paragraphs — do not trim to "
                    "the single best sentence, because the card keeps its surrounding context "
                    "and shrinks it rather than deleting it. Prefer sections with numbers, "
                    "named mechanisms, or explicit causal language. Also extract the author's "
                    "qualifications as the article states them — this is what makes the "
                    "card survive a source indict."
                ),
            )
        except Exception as e:
            print(f"  ! analysis failed for {hit.url}: {e}")
            return None

        if not read.supports_claim:
            print(f"  - rejected {hit.url}: {read.reason_if_not[:120]}")
            return None

        cite = Cite(
            author_last=read.author_last or (hit.author.split(",")[0].split()[-1] if hit.author else "Anon"),
            author_full=read.author_full or hit.author,
            quals=read.quals,
            outlet=read.outlet or hit.outlet,
            title=read.title or hit.title,
            url=hit.url,
            date_str=read.date_str or hit.date_str,
            year=read.year or _year_from(read.date_str or hit.date_str),
        )
        return read, text, cite


def _year_from(date_str: str) -> str:
    import re

    m = re.search(r"(19|20)\d{2}", date_str or "")
    return m.group(0) if m else ""
