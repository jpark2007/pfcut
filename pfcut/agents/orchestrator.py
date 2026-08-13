"""The overarching agent. Owns the pipeline and the reuse decision.

    plan → [ per claim: reuse? → source → research → cut → store ] → assemble

Reuse is the piece worth understanding: before spending a research budget on a
claim, the orchestrator searches the card library and asks a cheap model whether
anything already cut covers it. A hit skips search, fetch, cut, and review
entirely — which is why the system gets faster and cheaper the more you use it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from pydantic import BaseModel, Field

from .. import llm
from ..config import (MAX_CARDS_PER_CLAIM, MAX_SOURCES_PER_CLAIM,
                      REUSE_SCORE_THRESHOLD, Effort, Models)
from ..docxio.extract import StyleProfile
from ..models import Card, Case, Side
from ..store import CardStore
from .cutter_agent import CutterAgent
from .prompts import PF_CONTEXT
from .research_agent import ResearchAgent
from .source_agent import SourceAgent
from .synthesis_agent import ResearchPlan, SynthesisAgent


class _ReuseVerdict(BaseModel):
    class Judged(BaseModel):
        card_id: str
        usable: bool = Field(description="Does this existing card prove the claim as written?")
        why: str = ""

    judged: list[Judged]


class Orchestrator:
    def __init__(self, store: CardStore | None = None, profile: StyleProfile | None = None,
                 *, max_tier: int = 3, workers: int = 4, review: bool = True):
        self.store = store or CardStore()
        self.profile = profile or StyleProfile.load()
        self.source = SourceAgent(max_tier=max_tier)
        self.research = ResearchAgent()
        self.cutter = CutterAgent(self.profile, review=review)
        self.synth = SynthesisAgent()
        self.workers = workers

    # --- one claim -----------------------------------------------------------
    def cards_for_claim(
        self,
        claim: str,
        *,
        topic: str = "",
        side: Side = "neutral",
        want: int = MAX_CARDS_PER_CLAIM,
        allow_reuse: bool = True,
        min_year: int | None = None,
    ) -> list[Card]:
        """Get `want` cards proving `claim`, reusing the library where possible."""
        print(f"\n▸ {claim}")

        reused: list[Card] = []
        if allow_reuse:
            reused = self._reuse(claim, topic, side, want)
            for c in reused:
                print(f"  ♻ reused: {c.cite.short()} — {c.tag[:70]}")
            if len(reused) >= want:
                return reused[:want]

        needed = want - len(reused)
        hits = self.source.find(claim, topic, limit=MAX_SOURCES_PER_CLAIM, min_year=min_year)
        if not hits:
            print("  ! no usable sources found")
            return reused
        print(f"  found {len(hits)} candidate source(s)")

        # Read sources in waves rather than all at once. Every source read is a
        # full-article call to the research agent — the most expensive thing in
        # the pipeline — so we only reach for more when the ones we already read
        # didn't produce enough cards. Same output, fewer articles paid for.
        fresh: list[Card] = []
        queue = list(hits[: needed * 3])
        while queue and len(fresh) < needed:
            wave, queue = queue[: max(1, needed - len(fresh))], queue[max(1, needed - len(fresh)):]
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = [pool.submit(self._one_source, h, claim, topic, side) for h in wave]
                for fut in as_completed(futures):
                    card = fut.result()
                    if card is None:
                        continue
                    fresh.append(card)
                    print(f"  ✓ cut: {card.cite.short()} ({card.strength:.2f}) — {card.tag[:70]}")
        if queue:
            print(f"  · {len(queue)} candidate source(s) left unread — already had enough")

        self.store.add_all(fresh)
        fresh.sort(key=lambda c: (-c.strength, c.source_tier))
        return (reused + fresh)[:want]

    def _one_source(self, hit, claim: str, topic: str, side: Side) -> Card | None:
        got = self.research.read(hit, claim, topic=topic)
        if not got:
            return None
        read, source_text, cite = got
        for p in read.passages:
            card = self.cutter.cut(
                passage=p.text,
                claim=claim,
                cite=cite,
                source_text=source_text,
                topic=topic,
                side=side,
                source_tier=hit.tier,
                warrant_hint=p.warrant,
            )
            if card:
                return card
        return None

    # --- reuse ---------------------------------------------------------------
    def _reuse(self, claim: str, topic: str, side: Side, want: int) -> list[Card]:
        candidates = self.store.search(claim, side=side, limit=12)
        candidates = [(c, s) for c, s in candidates if s >= REUSE_SCORE_THRESHOLD * 0.5]
        if not candidates:
            return []

        listing = "\n\n".join(
            f"[{c.id}] {c.tag}\n  reads aloud: {c.reads()[:300]}\n  cite: {c.cite.short()}"
            for c, _ in candidates
        )
        try:
            verdict = llm.structured(
                model=Models.TRIAGE,
                schema=_ReuseVerdict,
                effort=Effort.TRIAGE,
                thinking=False,
                max_tokens=4000,
                system=PF_CONTEXT + "\nYou decide whether existing evidence already covers a claim.",
                user=(
                    f"Claim we need to prove: {claim}\nTopic: {topic}\n\n"
                    f"Cards already in the library:\n{listing}\n\n"
                    "For each, decide whether the read-aloud text genuinely proves the "
                    "claim as written. 'Related to the same topic' is not enough — the "
                    "card has to do the specific work. When in doubt, say no; cutting a "
                    "fresh card is cheaper than losing a round on a stretched one."
                ),
            )
        except Exception:
            return []

        by_id = {c.id: c for c, _ in candidates}
        return [by_id[j.card_id] for j in verdict.judged if j.usable and j.card_id in by_id][:want]

    # --- whole case ----------------------------------------------------------
    def build_case(
        self,
        topic: str,
        side: Side,
        *,
        contentions: int = 2,
        cards_per_claim: int = 2,
        priority_cutoff: int = 2,
        min_year: int | None = None,
    ) -> tuple[Case, ResearchPlan]:
        print(f"\n═══ Planning {side.upper()} case: {topic}\n")
        plan = self.synth.plan(topic, side, depth=contentions)
        print(f"Framework: {plan.framework}")
        for c in plan.contentions:
            print(f"  • {c}")
        claims = [c for c in plan.claims if c.priority <= priority_cutoff]
        print(f"\n═══ Researching {len(claims)} claim(s)\n")

        all_cards: list[Card] = []
        for c in claims:
            all_cards += self.cards_for_claim(
                c.claim, topic=topic, side=side, want=cards_per_claim, min_year=min_year
            )

        print(f"\n═══ Assembling case from {len(all_cards)} card(s)\n")
        case = self.synth.assemble(topic, side, all_cards, plan)
        return case, plan
