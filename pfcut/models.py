"""Core data model. A Card is the atom of everything here."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

Side = Literal["pro", "con", "neutral"]


class Cite(BaseModel):
    """Everything needed to render a citation line.

    Two conventions are supported, both drawn from the example corpus:

      bracket (default, 229 of 465 sampled cards)
          Fleming '24 [Margaret Fleming, <quals>, <date>, <Title>, <Publication>,
          <URL>, accessed <date>] // initials

      tdg (the How-To-Cut-A-Card handout)
          Margaret Fleming, 3/29/2024, <quals>, "<Title>", <Publication>, <URL>)// initials
    """

    author_last: str = Field(description="Surname(s) only, e.g. 'Ramirez' or 'Ramirez & Chen'")
    author_full: str = ""
    quals: str = Field(default="", description="Author qualifications as the source states them")
    outlet: str = ""
    title: str = ""
    url: str = ""
    date_str: str = Field(default="", description="As printed, e.g. '3-14-2025'")
    year: str = ""
    accessed: str = Field(default_factory=lambda: date.today().strftime("%m-%d-%Y"))
    initials: str = Field(default="", description="Cutter's initials, appended after //")

    def short(self) -> str:
        """The bold short-cite that leads the line: \"Fleming '24\"."""
        yr = self.year[-2:] if len(self.year) == 4 else self.year
        return f"{self.author_last} '{yr}".strip() if yr else self.author_last

    def detail(self) -> str:
        """The bracketed remainder, printed small after the short cite."""
        bits = [
            self.author_full or self.author_last,
            self.quals or "*NO QUALS*",
            self.date_str or self.year or "xx-xx-xxxx",
            self.title,
            self.outlet or "No Publication",
            self.url,
        ]
        line = ", ".join(b for b in bits if b)
        if self.accessed:
            line += f", accessed {self.accessed}"
        tail = f" // {self.initials}" if self.initials else ""
        return f"[{line}]{tail}"

    def tdg_line(self) -> str:
        """The handout's single-line form."""
        bits = [
            self.author_full or self.author_last,
            self.date_str or self.year,
            self.quals,
            f'"{self.title}"' if self.title else "",
            self.outlet,
            self.url,
        ]
        line = ", ".join(b for b in bits if b)
        return f"{line})// {self.initials}" if self.initials else f"{line})"

    def full(self) -> str:
        return f"{self.short()} {self.detail()}"


class Span(BaseModel):
    """A character range in the card body and how it is marked.

    The two flags are not interchangeable — they carry the convention from the
    handout and from 465 sampled cards:

        underline=True   important for context; bold + underlined, full size.
        highlight=True   what the debater actually reads aloud in round.

    Unmarked body text is kept (evidence has to be checkable) but shrunk to 8pt.
    """

    start: int
    end: int
    underline: bool = True
    highlight: bool = False

    def overlaps(self, other: "Span") -> bool:
        return self.start < other.end and other.start < self.end


class Card(BaseModel):
    id: str = ""
    tag: str = Field(description="The claim the card proves, in debater voice")
    cite: Cite
    body: str = Field(description="Verbatim quoted text from the source. Never paraphrased.")
    spans: list[Span] = Field(default_factory=list)

    # provenance / retrieval metadata
    claim: str = Field(default="", description="The research claim this was cut for")
    topic: str = ""
    side: Side = "neutral"
    warrant: str = Field(default="", description="Why this proves the tag — used for synthesis, not printed")
    strength: float = Field(default=0.0, ge=0.0, le=1.0)
    source_tier: int = 3
    created: str = Field(default_factory=lambda: date.today().isoformat())
    unmatched_fragments: list[str] = Field(default_factory=list)

    def model_post_init(self, __ctx) -> None:  # noqa: D105
        if not self.id:
            self.id = self.fingerprint()

    def fingerprint(self) -> str:
        """Stable ID from cite URL + body — lets us dedupe re-cut cards."""
        h = hashlib.sha256()
        h.update((self.cite.url or self.cite.title).encode())
        h.update(b"\x00")
        h.update(" ".join(self.body.split()).encode())
        return h.hexdigest()[:16]

    def reads(self) -> str:
        """What the debater actually says out loud — the highlighted text only."""
        return " ".join(self.body[s.start : s.end] for s in self.spans if s.highlight)

    def underlined_text(self) -> str:
        """Underlined text: the argument in condensed form, including context."""
        return " ".join(self.body[s.start : s.end] for s in self.spans if s.underline)

    def ratios(self) -> tuple[float, float]:
        """(underline fraction, highlight fraction) of the body, by character."""
        n = len(self.body) or 1
        u = sum(s.end - s.start for s in self.spans if s.underline)
        h = sum(s.end - s.start for s in self.spans if s.highlight)
        return u / n, h / n

    def word_count(self) -> int:
        return len(self.body.split())

    def to_json(self) -> str:
        return json.dumps(self.model_dump(), ensure_ascii=False)


class SourceHit(BaseModel):
    """A candidate source before it has been read."""

    url: str
    title: str = ""
    outlet: str = ""
    author: str = ""
    date_str: str = ""
    snippet: str = ""
    tier: int = Field(default=3, description="1=best (peer-reviewed/major think tank), 4=avoid")
    why: str = ""
    relevance: float = 0.0


class Contention(BaseModel):
    title: str
    uniqueness: str = ""
    link: str = ""
    internal_link: str = ""
    impact: str = ""
    card_ids: list[str] = Field(default_factory=list)


class Case(BaseModel):
    topic: str
    side: Side
    framework: str = ""
    contentions: list[Contention] = Field(default_factory=list)
    cards: list[Card] = Field(default_factory=list)
    notes: str = ""

    def card(self, cid: str) -> Optional[Card]:
        return next((c for c in self.cards if c.id == cid), None)
