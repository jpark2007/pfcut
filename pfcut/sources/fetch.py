"""Retrieve the full text of a source so a card can be cut from real words.

The cutter never works from a search snippet. It gets the article body pulled
down here, which is also what makes the verbatim guarantee in `spans.py` mean
something: we hold the source text locally and check the quote against it.
"""
from __future__ import annotations

import io
import re

import httpx

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


BROWSER_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

# Publishers that refuse automated access outright. Verified by measurement: these
# return 403 to a plain client, to browser-like headers, and to Anthropic's own
# WebFetch. It is a site policy, not something a better client gets around — so
# the source agent skips them rather than burning a research slot on a source it
# cannot read. Cards from these still work via `pfcut format` with pasted text.
NO_AUTOMATED_ACCESS = {
    "cbo.gov", "gao.gov", "bls.gov", "sciencedirect.com", "jstor.org",
    "tandfonline.com", "wiley.com", "springer.com", "nejm.org", "thelancet.com",
}


class FetchError(RuntimeError):
    pass


class BlockedError(FetchError):
    """The publisher refused automated access. Not retryable."""


def is_blocked_domain(url: str) -> bool:
    from .whitelist import domain

    d = domain(url)
    return any(d == b or d.endswith("." + b) for b in NO_AUTOMATED_ACCESS)


def fetch_text(url: str, *, max_chars: int = 120_000) -> str:
    """Return readable article text for `url` (HTML or PDF)."""
    if is_blocked_domain(url):
        raise BlockedError(
            f"{url} — this publisher blocks automated access. Open it yourself and "
            "use `pfcut format` with the text pasted in."
        )
    try:
        with httpx.Client(follow_redirects=True, timeout=TIMEOUT, headers=BROWSER_HEADERS) as c:
            r = c.get(url)
            r.raise_for_status()
            ctype = r.headers.get("content-type", "").lower()
            raw = r.content
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code in (401, 402, 403, 429):
            raise BlockedError(
                f"{url} — publisher returned {code} (paywall or bot protection). "
                "Open it yourself and use `pfcut format` with the text pasted in."
            ) from e
        raise FetchError(f"could not fetch {url}: HTTP {code}") from e
    except httpx.HTTPError as e:
        raise FetchError(f"could not fetch {url}: {e}") from e

    if "pdf" in ctype or url.lower().endswith(".pdf"):
        text = _pdf_text(raw)
    else:
        text = _html_text(raw.decode(r.encoding or "utf-8", errors="replace"), url)

    text = _tidy(text)
    if len(text) < 400:
        raise FetchError(f"extracted too little text from {url} ({len(text)} chars) — likely paywalled")

    # Trim what the research agent would otherwise pay to read and never use.
    before = len(text)
    text, dropped_heads = _dedupe_running_heads(text)
    text, dropped_refs = strip_back_matter(text)
    saved = dropped_heads + dropped_refs
    if saved > 2000:
        print(f"  · trimmed {saved:,} chars (~{saved // 4:,} tokens) of references and page "
              f"furniture — {saved / before:.0%} of the document")
    return text[:max_chars]


def _html_text(html: str, url: str) -> str:
    try:
        import trafilatura

        out = trafilatura.extract(html, url=url, include_comments=False, include_tables=True,
                                  favor_precision=True)
        if out:
            return out
    except Exception:
        pass
    # Fallback: strip tags.
    html = re.sub(r"(?is)<(script|style|nav|header|footer|aside)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?s)<[^>]+>", " ", html)
    return re.sub(r"&[a-z]+;", " ", html)


def _pdf_text(raw: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw))
    return "\n\n".join(p.extract_text() or "" for p in reader.pages)


def _tidy(text: str) -> str:
    text = text.replace("­", "")            # soft hyphens
    text = re.sub(r"-\n(?=[a-z])", "", text)     # de-hyphenate PDF line breaks
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# Back matter that cannot contain a cuttable claim. Measured on the example
# corpus of academic PDFs: this is ~31% of a typical working paper, and every
# token of it is paid for on the research agent's call.
_BACK_MATTER = re.compile(
    r"\n[ \t]*(?:\d+[.\s]*)?"
    r"(references|bibliography|works\s+cited|literature\s+cited|"
    r"acknowledge?ments?|author\s+contributions|conflicts?\s+of\s+interest|"
    r"declaration\s+of\s+(?:competing\s+)?interests?|funding\s+statement|"
    r"supplementary\s+(?:material|information)|about\s+the\s+authors?)"
    r"[ \t]*:?[ \t]*\n",
    re.I,
)


def strip_back_matter(text: str, *, keep_fraction: float = 0.45) -> tuple[str, int]:
    """Drop the reference list and trailing boilerplate. Returns (text, chars_removed).

    Only cuts at a heading that appears in the back half of the document, so a
    paper that *discusses* references, or an article with an early
    "Acknowledgements" note, is left alone. This is lossless for card cutting:
    nothing quotable lives below the bibliography.
    """
    if not text:
        return text, 0
    floor = int(len(text) * keep_fraction)
    matches = [m for m in _BACK_MATTER.finditer(text) if m.start() >= floor]
    if not matches:
        return text, 0
    cut = matches[0].start()
    return text[:cut].rstrip(), len(text) - cut


def _dedupe_running_heads(text: str) -> tuple[str, int]:
    """Remove page headers/footers that PDF extraction repeats on every page.

    Deliberately conservative: deleting real evidence is far worse than paying
    for a few thousand extra tokens. A line is only treated as furniture if it
    is short, repeats often, AND is not a sentence — running heads are titles,
    journal names, and author lists, which don't end in sentence punctuation.
    That single rule is what keeps legitimately repeated prose (table rows,
    refrains, boilerplate disclaimers) in the document.
    """
    lines = text.split("\n")
    if len(lines) < 60:
        return text, 0
    from collections import Counter

    def furniture_shaped(s: str) -> bool:
        return 8 < len(s) < 70 and s[-1] not in ".!?:;\"'" and not s.endswith("…")

    counts = Counter(ln.strip() for ln in lines if furniture_shaped(ln.strip()))
    junk = {ln for ln, n in counts.items() if n >= 5}
    if not junk:
        return text, 0
    kept = [ln for ln in lines if ln.strip() not in junk]
    out = "\n".join(kept)
    return out, len(text) - len(out)
