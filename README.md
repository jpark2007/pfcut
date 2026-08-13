# pfcut

Agentic card cutting and case building for Public Forum debate. Learns your team's
cutting conventions from your own files, researches claims across web and academic
sources, cuts cards with verbatim guarantees, and exports Verbatim-compatible `.docx`.

## The agents

| Agent | Model | Job |
|---|---|---|
| **Orchestrator** | Opus 5 | Owns the pipeline. Decides reuse vs. fresh research. |
| **Synthesis** | Opus 5 | Decomposes a resolution into researchable claims; assembles cards into contentions. |
| **Source** | Sonnet 5 | Live web search + Semantic Scholar / Crossref / arXiv, then triage. |
| **Research** | Sonnet 5 | Reads the full article; pulls candidate passages and author quals. |
| **Cutter** | Opus 5 | Cuts the card, chooses underlining and highlighting, self-reviews for power-tagging. |
| **Triage** | Haiku 4.5 | Cheap relevance and reuse judgments. |

```
plan ──▶ for each claim ──▶ reuse from library?  ──yes──▶ done
                                  │no
                                  ▼
                        source ──▶ research ──▶ cut ──▶ verify ──▶ store
                                                                     │
                                                              assemble ──▶ .docx
```

## What a card is here

Per the How-To-Cut-A-Card handout and 542 cards measured out of `examples/`, a
card is not a trimmed quotation. It is the whole relevant section of the article,
marked in three layers:

| Layer | Meaning | Rendered as | Corpus median |
|---|---|---|---|
| **highlighted** | read aloud in round | bold + underline + cyan, 12pt | 10% of body |
| **underlined** | important context | bold + underline, 12pt | 24% of body |
| unmarked | kept, not read | 8pt | the rest |

`highlighted ⊂ underlined ⊂ body`. Unmarked text is **shrunk, never deleted** —
leaving it in is what lets an opponent check the card against the source in round.

Highlighting is word-level, not sentence selection. A typical corpus card has ~24
separate highlighted fragments with a **median length of one word**, totalling
~58 words of read-aloud text. So the standard the pipeline enforces isn't
"grammatical sentence" — it's *intelligible and faithful*: a judge hearing only
those words gets the claim, and no negation, hedge, or limiting clause was dropped
on the way.

## Four guarantees enforced in code, not by the prompt

1. **The card body appears verbatim in the fetched source.** The article is
   downloaded to disk and the model's body text is checked against it, paragraph
   by paragraph. A paraphrase is rejected outright, not printed with a warning.
2. **Every underline and highlight fragment is located in the body** by exact or
   near-exact match (`spans.py`). Fragments that can't be found are reported and
   dropped — the system cannot mark words the author didn't write.
3. **A second pass reads the highlighted text alone** and checks it for
   *faithfulness* (a dropped negation or hedge rejects the card) and for
   power-tagging (an overstated tag gets rewritten or rejected).
4. **Marking ratios are checked against the house norms**, so a card that
   highlights most of its body — i.e. wasn't really cut — gets flagged.

These matter because evidence challenges are decided on exactly these questions,
and a model asked politely to be verbatim is not the same thing as a pipeline
that checks.

## Setup

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
python -m pfcut.cli doctor      # shows how it will reach a model
```

### You do not need an API key

Two backends, same behavior, picked automatically:

| Backend | Needs | Notes |
|---|---|---|
| **`cli`** | the `claude` binary, already logged in | **No API key.** Runs on your existing Claude Code subscription. |
| `api` | `ANTHROPIC_API_KEY` or `ant auth login` | Server-enforced JSON schemas and server-side web search. |

If a key is set it uses the API; otherwise it falls back to the CLI. Force either
with `PFCUT_BACKEND=api` / `PFCUT_BACKEND=cli`.

The only real difference: the API can *guarantee* schema-valid JSON server-side,
while the CLI prompts for it and then validates and repairs client-side (up to 3
attempts). Web research uses the CLI's own WebSearch/WebFetch tools in place of
the server-side ones. Card quality is the same — every guarantee above is enforced
in our code, not by the backend.

### And these need no model at all

```bash
python -m pfcut.cli learn                 # measure your conventions from examples/
python -m pfcut.cli format marked.txt ... # format a card you marked up yourself
python -m pfcut.cli search / lib / export # query and export the library
```

`format` takes a text file where you've wrapped underlined text in `[[double
brackets]]` and read-aloud text in `<<angle brackets>>`, does the Verbatim
formatting, and — if you pass `--url` — checks your text really appears in the
live source. Zero model calls, so it costs nothing and works offline apart from
the verification fetch.

## Web UI

```bash
python -m pfcut.web          # http://127.0.0.1:8765
```

Forms for each action, live streaming of what the agents are doing, and — the
reason it exists — a **card preview that renders the actual highlighting**, so you
judge a card by looking at it rather than by reading a percentage. Each card shows
its underline/highlight ratio next to your house norm, flagged when it drifts.
Download the `.docx` from the same page.

## Cost

Where the tokens actually go, measured on one claim:

| | ~tokens | note |
|---|---|---|
| article → research agent | 20,000 **per source** | the whale; everything else rounds to zero |
| cutter system prompt | 3,400 per cut | cached after the first call |
| few-shot examples in it | 2,300 | part of the above |

Two savings are applied automatically, both lossless:

- **Back matter is stripped before the article is sent.** References,
  bibliographies, and repeated page furniture are 30–44% of a typical academic
  PDF and contain nothing quotable. Measured: 30,000 → 20,700 tokens on an NBER
  paper, 30,000 → 20,900 on an arXiv one.
- **Sources are read in waves**, not all at once. Producing 3 cards used to read
  up to 9 articles in full; now it reads 3, and only reaches for more if those
  didn't yield enough.

Together that's roughly **60% off a typical claim** with identical output.

The remaining levers all trade something. Lowering `Effort.CUTTER` from `high`
to `medium` in `config.py` is the biggest, and worth testing on your own evals
rather than assuming; card reuse is the other, and it gets better on its own as
the library fills.

## Teaching it your format

Drop your own cut cards — a case, a block file, anything real — into `examples/`
as `.docx`, then:

```bash
.venv/bin/python -m pfcut.cli learn
```

The parser anchors on `Heading 4` tag paragraphs (with a fallback for docs that
don't use heading styles) and measures:

- font, unread size, marked size, highlight color, cite format, your initials
- median tag length, card length, paragraph count
- underline and highlight ratios

and keeps up to 24 of your actual cards as few-shot examples in the cutting
agent's prompt. That last part is what transfers your *judgment*, not just your
formatting.

Current corpus (35 files, 542 cards): Calibri, 8pt unread / 12pt marked, cyan
highlight, bracketed cites, 8-word tags, 356-word bodies, 24% underlined, 10%
highlighted.

Re-run `learn` any time you add examples.

## Using it

```bash
# One claim
python -m pfcut.cli cut "AI adoption reduced entry-level tech hiring in 2024" \
    --topic "Resolved: The US should regulate AI" --side con -n 3

# One specific source you already found
python -m pfcut.cli card https://www.brookings.edu/articles/... \
    --claim "Export controls slowed Chinese chip production"

# A whole case
python -m pfcut.cli case "Resolved: NATO should admit Ukraine" --side pro --contentions 2

# The library
python -m pfcut.cli search "grid inertia"
python -m pfcut.cli lib
python -m pfcut.cli export --topic "NATO expansion"
```

## Card reuse

Every card ever cut goes into `data/cards.db` (SQLite + FTS5). Before researching
a claim, the orchestrator searches the library and asks a cheap model whether
anything already cut *actually proves this specific claim* — topical similarity
alone is rejected. A hit skips search, fetch, cut, and review entirely, so the
system gets faster and cheaper the more you use it.

## Source tiering

`sources/whitelist.py` tiers domains 1–4. Tier 1 is peer-reviewed journals and
government statistics; tier 2 major think tanks; tier 3 reputable journalism;
tier 4 is blocked outright (Wikipedia, Medium, Investopedia, social media). Web
search is restricted to the allowlist, and every card records its tier.

Edit that file to match your circuit's norms — it is meant to be tuned.

Separately, `sources/fetch.py` keeps a `NO_AUTOMATED_ACCESS` list: publishers that
403 every automated client, including Anthropic's own WebFetch (CBO, GAO, BLS, and
the big paywalled journal hosts). That's site policy, not something a better
client gets around, so the source agent skips them rather than spending a research
slot to discover the block one fetch later. Cards from those sources still work —
open the page yourself and use `pfcut format`.

## Layout

```
pfcut/
  config.py         model routing, tunables
  backends/         api vs. claude-CLI dispatch (backends/cli_backend.py)
  models.py         Card, Cite, Span, Case
  llm.py            Anthropic wrapper: structured outputs, server-side web search
  spans.py          the verbatim/underline integrity layer
  store.py          the card library (SQLite + FTS5)
  sources/          whitelist tiering, article+PDF fetch, academic APIs
  agents/           source, research, cutter, synthesis, orchestrator
  docxio/           style learning from your files; Verbatim .docx writer
  cli.py
tests/test_core.py  covers spans, verbatim checks, store, docx round-trip
```

## Cost

Roughly: one claim with 3 cards is ~2–6 model calls per candidate source plus a
review pass. Triage and source work run on cheaper models deliberately. Reuse is
the main cost lever — a mature library turns most claims into a single Haiku call.
