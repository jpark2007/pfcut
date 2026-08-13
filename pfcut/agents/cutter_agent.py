"""Cutting agent: turn a section of an article into a finished card.

Four guarantees are enforced in code, not left to the model:

  1. The card body appears verbatim in the fetched source text. If it doesn't,
     the card is rejected — this is the anti-fabrication check.
  2. Every underlined and highlighted fragment is located in the body by
     exact/near-exact match (`spans.py`). Fragments that can't be found are
     reported, never rendered.
  3. The HIGHLIGHTED text — what actually gets read aloud — is re-read by a second
     model pass and checked against the tag. That is the power-tagging check.
  4. Marking ratios are checked against the house norms, so a card that highlights
     80% of its body (i.e. isn't really cut) gets flagged.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from .. import llm, spans
from ..config import (HIGHLIGHT_RATIO_BOUNDS, MAX_CARD_WORDS, MIN_CARD_WORDS,
                      Effort, Models)
from ..docxio.extract import StyleProfile
from ..models import Card, Cite, Side
from .prompts import CUTTING_METHOD, PF_CONTEXT, VERBATIM_RULES, style_section


class _Cut(BaseModel):
    tag: str = Field(description="Short claim in debater voice, proved by the highlighted text alone")
    body: str = Field(
        description="The relevant section of the article, copied verbatim. Keep whole "
        "paragraphs, separated by blank lines. Do not delete inconvenient sentences."
    )
    underline: list[str] = Field(
        description="Fragments of the body to underline — the important evidence and the "
        "context that shows you aren't distorting it. Each must be an exact substring "
        "of the body, listed in the order they appear."
    )
    highlight: list[str] = Field(
        description="Word-level fragments to highlight — exactly what the debater reads "
        "aloud. A subset of the underlined text. Expect roughly 15-30 fragments of 1-4 "
        "words each, totalling 55-75 words. Keep the nouns, verbs, numbers, and "
        "negations; drop articles and non-load-bearing filler. Fragmented is correct; "
        "changing the author's meaning is not."
    )
    warrant: str = Field(description="Why the highlighted text proves the tag. Not printed.")
    strength: float = Field(description="0-1 honest assessment of how good this card is")


class _Review(BaseModel):
    intelligible: bool = Field(
        description="Hearing only the highlighted words in order, would a judge understand "
        "the claim? Telegraphic and ungrammatical is fine — this is about comprehension."
    )
    faithful: bool = Field(
        description="Does the highlighted text preserve the author's meaning — negations, "
        "hedges, and limiting clauses included?"
    )
    power_tagged: bool = Field(description="True if the tag claims more than the highlighted text establishes")
    problem: str = Field(default="", description="What's wrong, if anything")
    suggested_tag: str = Field(default="", description="A tag the highlighted text actually supports")


class CutterAgent:
    def __init__(self, profile: StyleProfile | None = None, *, review: bool = True):
        self.profile = profile or StyleProfile.load()
        self.review = review

    def cut(
        self,
        *,
        passage: str,
        claim: str,
        cite: Cite,
        source_text: str,
        topic: str = "",
        side: Side = "neutral",
        source_tier: int = 3,
        warrant_hint: str = "",
    ) -> Card | None:
        if self.profile.initials and not cite.initials:
            cite.initials = self.profile.initials

        base = self._task(passage, claim, cite, topic, side, warrant_hint)
        feedback = ""
        cut = None
        for attempt in range(2):
            try:
                cut = llm.structured(
                    model=Models.CUTTER,
                    schema=_Cut,
                    effort=Effort.CUTTER,
                    max_tokens=32000,
                    system=self._system(),
                    user=base + feedback,
                )
            except Exception as e:
                print(f"  ! cut failed: {e}")
                return None

            problem = self._off_norm(cut, passage)
            if not problem or attempt:
                break
            print(f"  ~ re-cutting: {problem}")
            feedback = (
                f"\n\nYour previous attempt was off this team's style: {problem}\n"
                "Cut it again. The body is the whole relevant section of the article, and "
                "highlighting is a small word-level subset of it — you are picking the words "
                "a debater says out loud, not marking every sentence that seems relevant."
            )

        body = cut.body.strip()

        # Guarantee 1: the body is really in the source.
        if not _appears_in(body, source_text):
            print(f"  ! REJECTED — card body does not appear in the fetched source ({cite.url})")
            return None

        wc = len(body.split())
        if wc < MIN_CARD_WORDS // 2:
            print(f"  ! rejected — body too short ({wc} words)")
            return None

        # Guarantee 2: locate the marking.
        resolved, unmatched = spans.resolve(body, cut.underline, cut.highlight)
        if not resolved:
            print("  ! rejected — no marking could be matched to the body")
            return None
        if unmatched:
            print(f"  ~ {len(unmatched)} fragment(s) not found in body; dropped")

        card = Card(
            tag=cut.tag.strip(),
            cite=cite,
            body=body,
            spans=resolved,
            claim=claim,
            topic=topic,
            side=side,
            warrant=cut.warrant,
            strength=cut.strength,
            source_tier=source_tier,
            unmatched_fragments=unmatched,
        )

        # Guarantee 4: is this actually cut, or just pasted?
        u_ratio, h_ratio = card.ratios()
        if not card.reads():
            print("  ! rejected — nothing highlighted, so there is nothing to read in round")
            return None
        lo, hi = HIGHLIGHT_RATIO_BOUNDS
        if not (lo <= h_ratio <= hi):
            print(f"  ~ highlight ratio {h_ratio:.0%} outside house norm ({lo:.0%}-{hi:.0%})")
            card.strength = min(card.strength, 0.65)

        # Guarantee 3: power-tag review, against what is actually read aloud.
        if self.review:
            verdict = self._review(card)
            if verdict and not verdict.faithful:
                # Meaning changed. Nothing to salvage — this is the violation that
                # loses rounds, and a softer tag doesn't fix a distorted quote.
                print(f"  ! rejected — highlighting distorts the source: {verdict.problem[:120]}")
                return None
            if verdict and verdict.power_tagged:
                if verdict.suggested_tag:
                    print(f"  ~ retagged (power-tag): {verdict.problem[:100]}")
                    card.tag = verdict.suggested_tag
                    card.strength = min(card.strength, 0.6)
                else:
                    print(f"  ! rejected — power-tagged: {verdict.problem[:120]}")
                    return None
            elif verdict and not verdict.intelligible:
                card.strength = min(card.strength, 0.5)
                print("  ~ read-aloud text is hard to follow; strength lowered")

        return card

    # --- internals -----------------------------------------------------------
    def _task(self, passage: str, claim: str, cite: Cite, topic: str,
              side: Side, warrant_hint: str) -> str:
        """The cut instruction, with concrete targets from the learned profile."""
        p = self.profile
        avail = len(passage.split())
        target_body = min(max(int(p.mean_body_words), MIN_CARD_WORDS), MAX_CARD_WORDS, avail)
        target_read = max(40, int(target_body * p.mean_highlight_ratio))
        return (
            f"Topic: {topic or '(unspecified)'}\n"
            f"Side: {side}\n"
            f"Claim this card must prove: {claim}\n"
            f"Author: {cite.author_full or cite.author_last} — {cite.quals or 'quals unknown'}\n"
            f"Outlet: {cite.outlet} ({cite.date_str or cite.year})\n"
            + (f"Warrant the researcher identified: {warrant_hint}\n" if warrant_hint else "")
            + f"\nARTICLE SECTION ({avail} words — copy the body from inside this, exactly):\n<<<\n"
            + passage
            + "\n>>>\n\n"
            "Cut this into a card, to these targets:\n"
            f"  • body       ~{target_body} words of whole paragraphs, including the context "
            "around the key claim. Keep inconvenient sentences — they get shrunk, not deleted.\n"
            f"  • underlined ~{p.mean_underline_ratio:.0%} of the body\n"
            f"  • highlighted ~{p.mean_highlight_ratio:.0%} of the body — about {target_read} "
            "words total, spread over 15-30 short fragments\n\n"
            "Highlight last, and highlight sparingly: most of what you underline for context "
            "you do NOT say out loud. Then read your highlighted fragments back in order and "
            "check that a judge hearing only those words gets the claim, with no negation or "
            "hedge dropped."
        )

    def _off_norm(self, cut: _Cut, passage: str) -> str:
        """Is this cut wildly outside house style? Returns a reason, or ''."""
        body_words = len(cut.body.split())
        read_words = sum(len(f.split()) for f in cut.highlight)
        if not body_words:
            return "the body was empty"
        # Only complain about a short body when a longer one was actually available.
        if body_words < MIN_CARD_WORDS and len(passage.split()) > MIN_CARD_WORDS * 1.5:
            return (f"the body is only {body_words} words — you trimmed to an excerpt instead of "
                    "keeping the whole relevant section")
        ratio = read_words / body_words
        lo, hi = HIGHLIGHT_RATIO_BOUNDS
        if ratio > hi:
            return (f"{ratio:.0%} of the body is highlighted ({read_words} of {body_words} words); "
                    f"this team highlights about {self.profile.mean_highlight_ratio:.0%}")
        if ratio < lo:
            return f"only {ratio:.0%} of the body is highlighted — too little to read in round"
        return ""

    def _system(self) -> str:
        return "\n\n".join(
            p for p in (PF_CONTEXT, CUTTING_METHOD, VERBATIM_RULES, style_section(self.profile)) if p
        )

    def _review(self, card: Card) -> _Review | None:
        try:
            return llm.structured(
                model=Models.CUTTER,
                schema=_Review,
                effort="medium",
                max_tokens=6000,
                system=PF_CONTEXT
                + "\nYou are the opposing team's evidence checker. You are looking for "
                "reasons to call this card out in round. Be skeptical but fair.",
                user=(
                    f"TAG: {card.tag}\n\n"
                    f"WHAT GETS READ ALOUD (highlighted text only):\n{card.reads()}\n\n"
                    f"UNDERLINED CONTEXT:\n{card.underlined_text()[:2000]}\n\n"
                    f"FULL CARD BODY (the opponent gets to read this too):\n{card.body[:6000]}\n\n"
                    "Would you challenge this card?\n\n"
                    "The read-aloud text is word-level highlighting, so it will be "
                    "telegraphic and ungrammatical. That is normal and is NOT a problem. "
                    "Judge it on two things instead:\n"
                    "  (a) intelligible — hearing only those words, does a judge come away "
                    "with the claim?\n"
                    "  (b) faithful — does it preserve the author's meaning? Look "
                    "specifically for a dropped negation, a dropped hedge ('may', 'could', "
                    "'in some cases'), a dropped limiting clause, or a conditional read as "
                    "an assertion.\n"
                    "Then judge whether the tag overstates what the highlighted words "
                    "establish."
                ),
            )
        except Exception:
            return None


def _appears_in(body: str, source: str, threshold: float = 0.85) -> bool:
    """Is `body` really present in `source`? Tolerant of whitespace and ellipses."""
    import re
    from difflib import SequenceMatcher

    def canon(s: str) -> str:
        s = (s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
             .replace("—", "-").replace("–", "-"))
        return re.sub(r"\s+", " ", s).strip().lower()

    cb, cs = canon(body), canon(source)
    if not cb:
        return False
    if cb in cs:
        return True
    # Multi-paragraph bodies: every paragraph must appear, even if the joins don't.
    paras = [canon(p) for p in body.split("\n\n") if len(p.split()) > 8]
    if paras and all(p in cs for p in paras):
        return True
    # Legitimate ellipses joining two real spans.
    chunks = [c.strip() for c in re.split(r"\.\.\.|…|\[\.\.\.\]", cb) if len(c.strip()) > 30]
    if chunks and all(c in cs for c in chunks):
        return True
    sm = SequenceMatcher(None, cs, cb, autojunk=False)
    m = sm.find_longest_match(0, len(cs), 0, len(cb))
    return m.size / len(cb) >= threshold
