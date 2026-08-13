"""Resolve model-supplied underline/highlight fragments to exact offsets in the card body.

This is the integrity layer. The cutting agent never rewrites the card body — it
returns fragments it claims are verbatim substrings, and we locate them here. A
fragment that can't be found is reported, not silently accepted, so a paraphrase
can never end up underlined as if it were the author's words.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .models import Span

_WS = re.compile(r"\s+")
# Characters a model routinely normalizes when echoing a quote back.
_NORMALIZE = {
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "…": "...", " ": " ",
}


def _canon(s: str) -> str:
    for a, b in _NORMALIZE.items():
        s = s.replace(a, b)
    return _WS.sub(" ", s).strip().lower()


def _index_map(body: str) -> tuple[str, list[int]]:
    """Canonical form of `body` plus a map from canonical index -> original index."""
    out: list[str] = []
    idx: list[int] = []
    prev_space = True
    for i, ch in enumerate(body):
        ch = _NORMALIZE.get(ch, ch)
        if ch.isspace():
            if prev_space:
                continue
            out.append(" ")
            idx.append(i)
            prev_space = True
        else:
            out.append(ch.lower())
            idx.append(i)
            prev_space = False
    return "".join(out), idx


def resolve(
    body: str,
    underline_fragments: list[str],
    highlight_fragments: list[str] | None = None,
    fuzzy_threshold: float = 0.92,
) -> tuple[list[Span], list[str]]:
    """Locate each fragment in `body`, in order.

    Returns (spans, unmatched_fragments). Spans are merged, sorted, and
    non-overlapping. Highlight fragments are expected to fall inside underlined
    regions (the standard convention: you underline what you read, and highlight
    the part you emphasize).
    """
    canon, idx = _index_map(body)
    highlight_fragments = highlight_fragments or []

    spans: list[Span] = []
    unmatched: list[str] = []

    cursor = 0
    for frag in underline_fragments:
        loc = _find(canon, _canon(frag), cursor, fuzzy_threshold)
        if loc is None:
            # Retry from the top — models sometimes emit fragments out of order.
            loc = _find(canon, _canon(frag), 0, fuzzy_threshold)
        if loc is None:
            unmatched.append(frag)
            continue
        cs, ce = loc
        spans.append(Span(start=idx[cs], end=idx[ce - 1] + 1, underline=True, highlight=False))
        cursor = ce

    merged = _merge(spans)

    for frag in highlight_fragments:
        loc = _find(canon, _canon(frag), 0, fuzzy_threshold)
        if loc is None:
            unmatched.append(frag)
            continue
        cs, ce = loc
        hs, he = idx[cs], idx[ce - 1] + 1
        merged = _apply_highlight(merged, hs, he)

    return merged, unmatched


def _find(hay: str, needle: str, start: int, threshold: float) -> tuple[int, int] | None:
    if not needle:
        return None
    pos = hay.find(needle, start)
    if pos >= 0:
        return pos, pos + len(needle)
    # Fuzzy fallback for minor transcription drift (ellipses, dropped articles).
    sm = SequenceMatcher(None, hay[start:], needle, autojunk=False)
    match = sm.find_longest_match(0, len(hay) - start, 0, len(needle))
    if match.size and match.size / len(needle) >= threshold:
        s = start + match.a - match.b
        e = s + len(needle)
        if 0 <= s < e <= len(hay):
            return s, e
    return None


def _merge(spans: list[Span]) -> list[Span]:
    if not spans:
        return []
    ordered = sorted(spans, key=lambda s: (s.start, s.end))
    out = [ordered[0].model_copy()]
    for s in ordered[1:]:
        last = out[-1]
        if s.start <= last.end:
            last.end = max(last.end, s.end)
            last.highlight = last.highlight or s.highlight
        else:
            out.append(s.model_copy())
    return out


def _apply_highlight(spans: list[Span], hs: int, he: int) -> list[Span]:
    """Split underline spans so the highlighted sub-range carries highlight=True."""
    out: list[Span] = []
    covered = False
    for s in spans:
        if he <= s.start or hs >= s.end:
            out.append(s)
            continue
        covered = True
        if s.start < hs:
            out.append(Span(start=s.start, end=hs, underline=s.underline, highlight=s.highlight))
        out.append(
            Span(start=max(s.start, hs), end=min(s.end, he), underline=s.underline, highlight=True)
        )
        if s.end > he:
            out.append(Span(start=he, end=s.end, underline=s.underline, highlight=s.highlight))
    if not covered:
        # Highlighted text outside any underline — keep it, flagged as read.
        out.append(Span(start=hs, end=he, underline=True, highlight=True))
    return _merge_preserving_flags(out)


def _merge_preserving_flags(spans: list[Span]) -> list[Span]:
    ordered = sorted(spans, key=lambda s: (s.start, s.end))
    out: list[Span] = []
    for s in ordered:
        if out and out[-1].end == s.start and out[-1].underline == s.underline and out[-1].highlight == s.highlight:
            out[-1].end = s.end
        else:
            out.append(s.model_copy())
    return out
