"""Central configuration: model routing, paths, tunables."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES_DIR = ROOT / "examples"
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"
STYLE_PROFILE_PATH = DATA_DIR / "style_profile.json"
CARD_DB_PATH = DATA_DIR / "cards.db"

for _d in (DATA_DIR, OUTPUT_DIR, EXAMPLES_DIR):
    _d.mkdir(exist_ok=True)


# --- Model routing -----------------------------------------------------------
# Each role gets the cheapest model that does the job well. Card cutting and
# synthesis are quality-critical and stay on Opus; triage and extraction do not.
class Models:
    ORCHESTRATOR = "claude-opus-5"
    SOURCE = "claude-sonnet-5"      # web search + source triage
    RESEARCH = "claude-sonnet-5"    # read article, pull candidate passages
    CUTTER = "claude-opus-5"        # cut + highlight the card
    SYNTHESIS = "claude-opus-5"     # contentions, blocks, case assembly
    TRIAGE = "claude-haiku-4-5"     # cheap yes/no relevance scoring


class Effort:
    ORCHESTRATOR = "high"
    SOURCE = "medium"
    RESEARCH = "medium"
    CUTTER = "high"
    SYNTHESIS = "high"
    TRIAGE = "low"


# --- Tunables ----------------------------------------------------------------
MAX_SOURCES_PER_CLAIM = int(os.getenv("PFCUT_MAX_SOURCES", "8"))
MAX_CARDS_PER_CLAIM = int(os.getenv("PFCUT_MAX_CARDS", "3"))

# Card body length. These come from measuring 465 cards across the example
# corpus: median 381 words, p10 119, p90 1559. The body is the whole relevant
# section of the article, not a trimmed excerpt — you keep the context so the
# card is checkable, and shrink what you don't read to 8pt.
MIN_CARD_WORDS = 100
MAX_CARD_WORDS = 1800

# Target marking ratios, also measured from the corpus (median 25% / 10%).
TARGET_UNDERLINE_RATIO = 0.25
TARGET_HIGHLIGHT_RATIO = 0.10
# A card whose highlighted text is this far outside the norm gets flagged.
HIGHLIGHT_RATIO_BOUNDS = (0.02, 0.35)

# Reuse: a library card scoring above this against the claim is used instead of
# researching fresh.
REUSE_SCORE_THRESHOLD = float(os.getenv("PFCUT_REUSE_THRESHOLD", "0.72"))
