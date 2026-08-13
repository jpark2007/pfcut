"""Learn the house style from real cut cards.

Card structure in the example corpus (465 cards measured across 35 case files):

    Heading 4   TAG        the claim, in debater voice — median 8 words
    Normal      CITE       short cite (bold, highlighted, ~12pt) + bracketed detail (8pt)
    Normal…     BODY       1-16 paragraphs, median 381 words, of the article verbatim
                             plain @ 8pt   kept for context, not read
                             underlined     important — median 25% of the body
                             highlighted    read aloud in round — median 10%

The measured numbers matter more than the defaults in this file: `build_profile`
overwrites them from whatever is actually in `examples/`.
"""
from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from ..config import EXAMPLES_DIR, STYLE_PROFILE_PATH

# "Fleming '24 [" / "Cornell 25 [" / "The Lancet Regional Health25 ["
_BRACKET_CITE = re.compile(r"^\s*[^\[\]]{2,120}?['’`]?\d{2}\s*\[")
# "Rameen Siddiqui, 3/29/2024, ..."
_TDG_CITE = re.compile(r"^\s*[A-Z][\w.\- ]+,\s*\d{1,2}[-/]\d{1,2}[-/]\d{2,4},")
_INITIALS = re.compile(r"//\s*\S+\s*$")
_YEAR = re.compile(r"\b(19|20)\d{2}\b")


# --- run-level helpers -------------------------------------------------------
# python-docx raises on the fractional w:sz values real documents contain, so we
# read the underlying XML directly.
def run_size(run) -> float | None:
    rPr = run._element.rPr
    if rPr is None:
        return None
    sz = rPr.find(qn("w:sz"))
    if sz is None:
        return None
    try:
        return round(float(sz.get(qn("w:val"))) / 2.0, 1)
    except (TypeError, ValueError):
        return None


def run_highlight(run) -> str | None:
    rPr = run._element.rPr
    if rPr is None:
        return None
    h = rPr.find(qn("w:highlight"))
    return h.get(qn("w:val")) if h is not None else None


@dataclass
class StyleProfile:
    """The visual template plus the measured cutting behavior."""

    # visual
    body_font: str = "Calibri"
    unread_size_pt: float = 8.0        # plain text, kept for context
    marked_size_pt: float = 12.0       # underlined and highlighted text
    tag_size_pt: float = 12.0
    cite_size_pt: float = 12.0
    highlight_color: str = "cyan"
    underline_bold: bool = True
    cite_format: str = "bracket"       # "bracket" | "tdg"
    initials: str = ""

    # measured cutting behavior
    mean_tag_words: float = 8.0
    mean_body_words: float = 380.0
    mean_body_paragraphs: float = 3.0
    mean_underline_ratio: float = 0.25
    mean_highlight_ratio: float = 0.10

    examples: list[dict] = field(default_factory=list)
    sampled_cards: int = 0
    sampled_files: list[str] = field(default_factory=list)

    def save(self, path: Path = STYLE_PROFILE_PATH) -> None:
        path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False))

    @classmethod
    def load(cls, path: Path = STYLE_PROFILE_PATH) -> "StyleProfile":
        if not path.exists():
            return cls()
        data = json.loads(path.read_text())
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def few_shot_block(self, n: int = 3, max_chars: int = 5000) -> str:
        """Render learned examples for the cutter prompt."""
        if not self.examples:
            return ""
        # Prefer mid-length cards: long enough to show judgment, short enough to fit.
        picked = sorted(self.examples, key=lambda e: abs(e["body_words"] - 350))[:n]
        out = [
            "REAL CARDS CUT BY THIS TEAM. Match this judgment — how short the tags "
            "are, how much of the body is underlined for context, and how sparingly "
            "the read-aloud text is highlighted.\n"
            "Markers: [[double brackets]] = underlined, <<angle brackets>> = "
            "highlighted (read aloud). Unmarked text is kept at 8pt but not read.\n"
        ]
        for i, ex in enumerate(picked, 1):
            body = ex["marked_body"]
            if len(body) > max_chars:
                body = body[:max_chars] + " […truncated for the prompt…]"
            out += [
                f"--- EXAMPLE {i} ---",
                f"TAG: {ex['tag']}",
                f"CITE: {ex['cite']}",
                f"BODY ({ex['body_words']} words, {ex['underline_ratio']:.0%} underlined, "
                f"{ex['highlight_ratio']:.0%} highlighted):",
                body,
                "",
            ]
        return "\n".join(out)


def mark_paragraph(p: Paragraph) -> str:
    """Re-render a paragraph with [[underline]] and <<highlight>> markers."""
    out = []
    for r in p.runs:
        t = r.text
        if not t:
            continue
        highlighted = run_highlight(r) is not None
        if highlighted:
            t = f"<<{t}>>"
        elif r.underline:
            t = f"[[{t}]]"
        out.append(t)
    return "".join(out)


def parse_docx(path: Path) -> tuple[list[dict], Counter, dict]:
    """Pull cards out of one document, anchored on Heading 4 tags.

    Falls back to underline-detection for documents that don't use heading styles.
    """
    doc = Document(str(path))
    paras = doc.paragraphs
    cards: list[dict] = []
    fonts: Counter = Counter()
    metrics = {"unread": Counter(), "marked": Counter(), "hl_color": Counter(),
               "cite_form": Counter(), "underline_bold": Counter()}

    def is_heading(p: Paragraph) -> bool:
        return p.style.name.lower().startswith("heading")

    i = 0
    while i < len(paras):
        p = paras[i]
        if p.style.name != "Heading 4" or not p.text.strip():
            i += 1
            continue
        tag = p.text.strip()

        j = i + 1
        while j < len(paras) and not paras[j].text.strip():
            j += 1
        if j >= len(paras) or is_heading(paras[j]):
            i = j
            continue
        cite = paras[j].text.strip()
        if _BRACKET_CITE.match(cite):
            metrics["cite_form"]["bracket"] += 1
        elif _TDG_CITE.match(cite):
            metrics["cite_form"]["tdg"] += 1

        k = j + 1
        body_paras, marked_paras = [], []
        chars = u_chars = h_chars = 0
        while k < len(paras) and not is_heading(paras[k]):
            q = paras[k]
            if q.text.strip():
                body_paras.append(q.text)
                marked_paras.append(mark_paragraph(q))
                for r in q.runs:
                    t = r.text
                    if not t.strip():
                        continue
                    chars += len(t)
                    size, color = run_size(r), run_highlight(r)
                    if r.font.name:
                        fonts[r.font.name] += len(t)
                    # Highlighted text is a subset of underlined text, so a run can
                    # be both. Count each layer independently or the underline
                    # ratio silently excludes everything that gets read aloud.
                    if color:
                        h_chars += len(t)
                        metrics["hl_color"][color] += len(t)
                    if r.underline:
                        u_chars += len(t)
                        metrics["underline_bold"][bool(r.bold)] += 1
                    if size:
                        bucket = "marked" if (color or r.underline) else "unread"
                        metrics[bucket][size] += len(t)
            k += 1

        if chars > 200:
            body = "\n\n".join(body_paras)
            cards.append(
                {
                    "tag": tag,
                    "cite": cite,
                    "body": body,
                    "marked_body": "\n\n".join(marked_paras),
                    "body_words": len(body.split()),
                    "body_paragraphs": len(body_paras),
                    "underline_ratio": round(u_chars / chars, 3),
                    "highlight_ratio": round(h_chars / chars, 3),
                    "initials": _initials_of(cite),
                    "source_file": path.name,
                }
            )
        i = k

    if not cards:
        cards = _fallback_parse(paras, path)
    return cards, fonts, metrics


def _fallback_parse(paras: list[Paragraph], path: Path) -> list[dict]:
    """For documents that mark cards without using Heading 4."""
    out = []
    for i, p in enumerate(paras):
        text = p.text.strip()
        if len(text.split()) < 40:
            continue
        total = sum(len(r.text) for r in p.runs) or 1
        u = sum(len(r.text) for r in p.runs if r.underline)
        h = sum(len(r.text) for r in p.runs if run_highlight(r))
        if (u + h) / total < 0.02:
            continue
        cite = tag = ""
        for j in range(i - 1, max(-1, i - 4), -1):
            t = paras[j].text.strip()
            if t and _YEAR.search(t) and len(t.split()) < 90:
                cite = t
                if j - 1 >= 0:
                    tag = paras[j - 1].text.strip()
                break
        out.append(
            {
                "tag": tag, "cite": cite, "body": text,
                "marked_body": mark_paragraph(p),
                "body_words": len(text.split()), "body_paragraphs": 1,
                "underline_ratio": round(u / total, 3),
                "highlight_ratio": round(h / total, 3),
                "initials": _initials_of(cite), "source_file": path.name,
            }
        )
    return out


def _initials_of(cite: str) -> str:
    """Pull the cutter's initials off the end of a cite line.

    Cites end several ways — "…accessed 1-27-2026] // kai", "…] scutie",
    "…link)// JZ" — and the URL inside the cite contains its own "//", so
    anchoring on the last bracket or paren comes first.
    """
    tail = ""
    if "]" in cite:
        tail = cite.rsplit("]", 1)[1]
    elif ")//" in cite:
        tail = cite.rsplit(")//", 1)[1]
    else:
        m = _INITIALS.search(cite)
        tail = m.group(0) if m else ""
    tail = tail.lstrip("/ ").strip(" .,;")
    # Anything long or URL-shaped is leftover citation text, not initials.
    if not tail or len(tail) > 24 or any(ch in tail for ch in "/:@") or "." in tail:
        return ""
    return tail


def build_profile(examples_dir: Path = EXAMPLES_DIR) -> StyleProfile:
    """Scan every .docx in `examples_dir` and derive the profile."""
    files = sorted(p for p in examples_dir.glob("**/*.docx") if not p.name.startswith("~$"))
    if not files:
        raise FileNotFoundError(
            f"No .docx files in {examples_dir}. Drop in some of your own cut cards "
            "(cases, block files — anything with real cards) and re-run."
        )

    all_cards: list[dict] = []
    fonts: Counter = Counter()
    agg = {"unread": Counter(), "marked": Counter(), "hl_color": Counter(),
           "cite_form": Counter(), "underline_bold": Counter()}
    read_ok: list[str] = []

    for f in files:
        try:
            cards, ff, mm = parse_docx(f)
        except Exception as e:
            print(f"  ! skipped {f.name}: {type(e).__name__}: {e}")
            continue
        all_cards += cards
        fonts += ff
        for key in agg:
            agg[key] += mm[key]
        read_ok.append(f.name)

    if not all_cards:
        raise ValueError(
            "Found .docx files but no recognizable cards. The parser anchors on "
            "'Heading 4' tag paragraphs, and falls back to looking for long "
            "paragraphs containing underlined or highlighted runs."
        )

    p = StyleProfile()
    if fonts:
        p.body_font = fonts.most_common(1)[0][0]
    if agg["unread"]:
        p.unread_size_pt = agg["unread"].most_common(1)[0][0]
    if agg["marked"]:
        p.marked_size_pt = agg["marked"].most_common(1)[0][0]
        p.tag_size_pt = p.cite_size_pt = p.marked_size_pt
    if agg["hl_color"]:
        p.highlight_color = agg["hl_color"].most_common(1)[0][0]
    if agg["cite_form"]:
        p.cite_format = agg["cite_form"].most_common(1)[0][0]
    if agg["underline_bold"]:
        p.underline_bold = agg["underline_bold"].most_common(1)[0][0]

    inits = Counter(c["initials"] for c in all_cards if c["initials"])
    if inits:
        p.initials = inits.most_common(1)[0][0]

    p.mean_tag_words = round(_med([len(c["tag"].split()) for c in all_cards if c["tag"]]) or 8, 1)
    p.mean_body_words = round(_med([c["body_words"] for c in all_cards]) or 380, 1)
    p.mean_body_paragraphs = round(_med([c["body_paragraphs"] for c in all_cards]) or 3, 1)
    p.mean_underline_ratio = round(_med([c["underline_ratio"] for c in all_cards]) or 0.25, 3)
    p.mean_highlight_ratio = round(_med([c["highlight_ratio"] for c in all_cards]) or 0.10, 3)
    p.sampled_cards = len(all_cards)
    p.sampled_files = read_ok

    # Keep well-formed examples: tag, cite, and both marking layers present.
    good = [
        c for c in all_cards
        if c["tag"] and c["cite"]
        and 0.05 < c["underline_ratio"] < 0.9
        and 0.01 < c["highlight_ratio"] < 0.5
        and 120 <= c["body_words"] <= 900
    ]
    p.examples = sorted(good, key=lambda c: abs(c["body_words"] - 350))[:24]
    return p


def _med(xs: list[float]) -> float:
    return statistics.median(xs) if xs else 0.0
