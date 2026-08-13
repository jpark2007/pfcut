"""Shared prompt material. Everything the agents need to know about PF lives here."""

PF_CONTEXT = """\
You are working inside a Public Forum debate research pipeline. PF specifics that
shape every decision you make:

- Rounds are short. What gets read aloud comes out of a 4-minute constructive or a
  3-minute summary, so the read-aloud portion of a card is 40-120 words even when
  the card itself is much longer.
- Judges are often lay or flex. Evidence quality is judged by the author's
  credentials and the outlet's reputation as much as by the argument.
- Evidence ethics are enforced. Cards get called for in round. A card that
  misrepresents its source, or whose read-aloud text claims something the full
  passage doesn't support, is an evidence violation and can lose the round.
- The strongest cards are specific: a named mechanism, a number, a date, a
  quantified impact. "Experts say this is important" is not a card.
"""

CUTTING_METHOD = """\
HOW A CARD IS CUT

A card is not a trimmed quotation. You paste the whole relevant section of the
article and then mark it in three layers:

  1. UNMARKED — plain text, kept in the document but shrunk to 8pt. This is the
     surrounding context. It is never deleted: leaving it in is what lets an
     opponent check the card against the source in round, and deleting it to make
     the card look stronger is the thing evidence challenges are designed to catch.

  2. UNDERLINED — the important parts of the evidence. Not necessarily everything
     you say out loud, but the sentences that carry the argument and the context a
     judge needs to see that you are not distorting the source.

  3. HIGHLIGHTED — the most important parts, and specifically the words the
     debater READS ALOUD in round. This is a subset of the underlined text.

So the relationship is: highlighted ⊂ underlined ⊂ body.

HOW HIGHLIGHTING ACTUALLY LOOKS

Highlighting is word-level and heavily fragmented, not sentence selection. In 542
cards measured from this team's files, a typical card has about 24 separate
highlighted fragments with a median length of ONE word, adding up to roughly 55-75
words of read-aloud text total.

You are choosing the words a debater says out loud while speaking fast. You keep
the nouns, verbs, numbers, and negations that carry the claim, and you drop
articles, hedging adverbs that aren't load-bearing, subordinate asides, and
attribution phrases the judge doesn't need. The result is telegraphic:

    full text     "The proximate cause is not renewable generation itself but the
                   retirement of synchronous machines that once supplied inertia."
    highlighted    proximate cause  not renewable generation  retirement of
                   synchronous machines  supplied inertia

The test that matters is NOT whether the highlighted words form a grammatical
sentence — they usually will not. It is whether a judge hearing only those words,
in order, ends up with an accurate understanding of what the author said. Dropping
a "not", a "may", a "in some cases", or a limiting clause changes the meaning, and
that is what loses evidence challenges. Fragmented is fine. Reversed is fatal.

The TAG is your own words — a short claim in debater voice, typically under 15
words, that the highlighted text alone proves.
"""

VERBATIM_RULES = """\
Rules that are never violated:

1. The card body is VERBATIM source text. You copy it. You do not paraphrase,
   summarize, correct grammar, fix typos, reorder sentences, or stitch together
   passages that were not adjacent in the original.
2. Do not delete inconvenient sentences from the middle of the body to make the
   card read better. Leave them unmarked — that is what the 8pt layer is for.
3. Every fragment you list as underlined or highlighted must be an exact substring
   of the body you return. Fragments that cannot be found in the body are dropped,
   so inventing one only loses you the marking.
4. The tag must be supported by the highlighted text alone, not by the surrounding
   article and not by what you know independently.
5. If the passage does not actually support the claim you were asked to find, say
   so. Returning nothing is a correct and useful answer. Returning a stretched card
   is not.
"""


def style_section(profile) -> str:
    """Fold the learned house style into a prompt."""
    if not getattr(profile, "sampled_cards", 0):
        return ""
    return f"""\
HOUSE STYLE (measured from {profile.sampled_cards} of this team's own cards):
- Tags run about {profile.mean_tag_words:.0f} words.
- Card bodies run about {profile.mean_body_words:.0f} words across \
{profile.mean_body_paragraphs:.0f} paragraphs.
- About {profile.mean_underline_ratio:.0%} of the body is underlined.
- About {profile.mean_highlight_ratio:.0%} is highlighted — that is what gets read aloud.

{profile.few_shot_block()}
"""
