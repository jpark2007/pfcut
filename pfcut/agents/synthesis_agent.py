"""Synthesis agent: turn a pile of cards into an argument.

Two jobs. Before research, it decomposes a resolution into the specific claims
worth finding evidence for. After research, it assembles the cards that came back
into contentions with real uniqueness/link/impact structure, and says plainly
which links are still uncarded.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from .. import llm
from ..config import Effort, Models
from ..models import Card, Case, Contention, Side
from .prompts import PF_CONTEXT


class ResearchPlan(BaseModel):
    class Claim(BaseModel):
        claim: str = Field(description="A specific, evidence-shaped claim — not a topic area")
        role: str = Field(description="uniqueness | link | internal_link | impact | framework | defense")
        contention: str = Field(description="Which contention this belongs to")
        priority: int = Field(description="1 = must have, 3 = nice to have")

    framework: str = Field(description="The weighing mechanism this case runs")
    contentions: list[str] = Field(description="2-3 contention titles")
    claims: list[Claim]
    notes: str = Field(default="", description="Strategic reasoning about this case's shape")


class Assembly(BaseModel):
    class Built(BaseModel):
        title: str
        uniqueness: str = ""
        link: str = ""
        internal_link: str = ""
        impact: str = ""
        card_ids: list[str] = Field(default_factory=list)

    framework: str = ""
    contentions: list[Built]
    gaps: list[str] = Field(description="Links that are asserted but not carded — the honest weak points")
    notes: str = ""


class SynthesisAgent:
    def plan(self, topic: str, side: Side, *, depth: int = 2) -> ResearchPlan:
        """Decompose a resolution into researchable claims."""
        return llm.structured(
            model=Models.SYNTHESIS,
            schema=ResearchPlan,
            effort=Effort.SYNTHESIS,
            max_tokens=16000,
            system=PF_CONTEXT
            + "\nYou build PF cases that win. A good case has 2-3 contentions with "
            "a clean uniqueness/link/impact chain, and every link in that chain is "
            "something a card can actually prove.",
            user=(
                f"Resolution: {topic}\n"
                f"Side: {side}\n\n"
                f"Build a research plan with {depth} contentions. For each, break the "
                "argument into the specific claims we need evidence for. A claim is "
                "researchable if you can imagine the sentence in the source that proves "
                "it — 'AI adoption reduced entry-level hiring in tech by a measurable "
                "amount in 2024' is researchable; 'AI is bad for jobs' is not.\n\n"
                "Include at least one impact-magnitude claim per contention, and mark "
                "priority honestly: the case fails without priority-1 claims."
            ),
        )

    def assemble(self, topic: str, side: Side, cards: list[Card], plan: ResearchPlan | None = None) -> Case:
        """Fit the cards we actually got into a case."""
        listing = "\n\n".join(
            f"[{c.id}] ({c.strength:.2f}, tier {c.source_tier}) {c.tag}\n"
            f"    cite: {c.cite.short()} — {c.cite.quals or c.cite.outlet}\n"
            f"    reads aloud: {c.reads()[:400]}\n"
            f"    warrant: {c.warrant[:200]}"
            for c in cards
        )
        planned = ""
        if plan:
            planned = f"\nThe original plan was:\nFramework: {plan.framework}\nContentions: {plan.contentions}\n"

        result = llm.structured(
            model=Models.SYNTHESIS,
            schema=Assembly,
            effort=Effort.SYNTHESIS,
            max_tokens=24000,
            system=PF_CONTEXT
            + "\nYou assemble cases from the evidence that actually exists, not the "
            "evidence you wish existed. Naming a gap is more valuable than papering "
            "over it — the debater needs to know where they will get pressed.",
            user=(
                f"Resolution: {topic}\nSide: {side}\n{planned}\n"
                f"CARDS AVAILABLE ({len(cards)}):\n{listing}\n\n"
                "Assemble these into contentions. Assign every card that earns a place; "
                "leave out cards that are weak or redundant. Write the analytical text "
                "connecting the cards — the uniqueness, link, internal link, and impact "
                "in your own words, referring to the cards by what they say.\n\n"
                "Then list the gaps: every step in your chain that rests on assertion "
                "rather than a card. Be blunt about this."
            ),
        )

        by_id = {c.id: c for c in cards}
        contentions = [
            Contention(
                title=b.title,
                uniqueness=b.uniqueness,
                link=b.link,
                internal_link=b.internal_link,
                impact=b.impact,
                card_ids=[cid for cid in b.card_ids if cid in by_id],
            )
            for b in result.contentions
        ]
        used = {cid for c in contentions for cid in c.card_ids}
        return Case(
            topic=topic,
            side=side,
            framework=result.framework,
            contentions=contentions,
            cards=[c for c in cards if c.id in used] + [c for c in cards if c.id not in used],
            notes=(result.notes + "\n\nGAPS:\n" + "\n".join(f"- {g}" for g in result.gaps)).strip(),
        )
