"""Write cards and cases out as Verbatim-compatible .docx.

Structure is carried by heading levels — that is what makes the navigation pane
usable in round, and it matches the example corpus:

    Heading 1  Pocket   "AFF — Round 2" / "1AC"
    Heading 2  Hat
    Heading 3  Block    "1AC—Advertising"
    Heading 4  Tag      the card's claim

Under the tag: the cite line, then the body. The body carries three layers, and
the distinction is the whole point of the format:

    highlighted   read aloud in round     bold + underline + highlight, full size
    underlined    important context       bold + underline, full size
    unmarked      kept but not read       8pt

Unmarked text is never deleted. Shrinking rather than cutting is what lets an
opponent check the card against the source in round.
"""
from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from docx.shared import Pt, RGBColor

from ..models import Card, Case, Span
from .extract import StyleProfile

_HL = {
    "cyan": WD_COLOR_INDEX.TURQUOISE,
    "turquoise": WD_COLOR_INDEX.TURQUOISE,
    "green": WD_COLOR_INDEX.BRIGHT_GREEN,
    "brightGreen": WD_COLOR_INDEX.BRIGHT_GREEN,
    "yellow": WD_COLOR_INDEX.YELLOW,
    "magenta": WD_COLOR_INDEX.PINK,
    "pink": WD_COLOR_INDEX.PINK,
    "white": WD_COLOR_INDEX.WHITE,
    "darkYellow": WD_COLOR_INDEX.DARK_YELLOW,
}


class VerbatimWriter:
    def __init__(self, profile: StyleProfile | None = None, title: str = ""):
        self.p = profile or StyleProfile.load()
        self.doc = Document()
        self._setup_styles()
        if title:
            self.pocket(title)

    # --- structure -----------------------------------------------------------
    def pocket(self, text: str) -> None:
        self._heading(text, 1)

    def hat(self, text: str) -> None:
        self._heading(text, 2)

    def block(self, text: str) -> None:
        self._heading(text, 3)

    def analytic(self, text: str) -> None:
        """Un-carded argument text — printed at tag size, not marked."""
        para = self.doc.add_paragraph()
        r = para.add_run(text)
        r.font.name = self.p.body_font
        r.font.size = Pt(self.p.tag_size_pt - 1)
        r.italic = True

    # --- the card ------------------------------------------------------------
    def card(self, card: Card) -> None:
        self._heading(card.tag, 4)
        self._cite(card)
        self._body(card)

    def _cite(self, card: Card) -> None:
        para = self.doc.add_paragraph()
        para.paragraph_format.space_after = Pt(2)
        if self.p.cite_format == "tdg":
            r = para.add_run(card.cite.tdg_line())
            r.bold = True
            r.underline = True
            r.font.name = self.p.body_font
            r.font.size = Pt(self.p.cite_size_pt)
            return

        short = para.add_run(card.cite.short() + " ")
        short.bold = True
        short.font.name = self.p.body_font
        short.font.size = Pt(self.p.cite_size_pt)
        short.font.highlight_color = self._hl()

        detail = para.add_run(card.cite.detail())
        detail.font.name = self.p.body_font
        detail.font.size = Pt(self.p.unread_size_pt)
        detail.font.color.rgb = RGBColor(0x33, 0x33, 0x33)

    def _body(self, card: Card) -> None:
        """Emit one Word paragraph per body paragraph, preserving marking."""
        for text, spans, offset in _paragraphs(card.body, card.spans):
            para = self.doc.add_paragraph()
            para.paragraph_format.space_after = Pt(4)
            for chunk, span in _segment(text, spans, offset):
                if not chunk:
                    continue
                run = para.add_run(chunk)
                run.font.name = self.p.body_font
                if span is None:
                    run.font.size = Pt(self.p.unread_size_pt)
                    continue
                run.font.size = Pt(self.p.marked_size_pt)
                if span.underline:
                    run.underline = True
                    run.bold = self.p.underline_bold
                if span.highlight:
                    run.font.highlight_color = self._hl()
                    run.bold = True
                    run.underline = True

    # --- documents -----------------------------------------------------------
    def write_cards(self, cards: list[Card], hat: str = "") -> None:
        if hat:
            self.hat(hat)
        for c in cards:
            self.card(c)

    def write_case(self, case: Case) -> None:
        self.pocket(f"{case.side.upper()} — {case.topic}")
        if case.framework:
            self.hat("Framework")
            self.analytic(case.framework)
        for i, con in enumerate(case.contentions, 1):
            self.hat(f"Contention {i} — {con.title}")
            for label, text in (
                ("Uniqueness", con.uniqueness),
                ("Link", con.link),
                ("Internal link", con.internal_link),
                ("Impact", con.impact),
            ):
                if text:
                    self.block(label)
                    self.analytic(text)
            for cid in con.card_ids:
                c = case.card(cid)
                if c:
                    self.card(c)
        orphans = [c for c in case.cards if not any(c.id in con.card_ids for con in case.contentions)]
        if orphans:
            self.hat("Unassigned cards")
            for c in orphans:
                self.card(c)

    def save(self, path: Path | str) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(str(path))
        return path

    # --- internals -----------------------------------------------------------
    def _hl(self):
        return _HL.get(self.p.highlight_color, WD_COLOR_INDEX.TURQUOISE)

    def _heading(self, text: str, level: int) -> None:
        h = self.doc.add_heading(level=level)
        r = h.add_run(text)
        r.font.name = self.p.body_font
        r.font.size = Pt({1: 16, 2: 14, 3: 13, 4: self.p.tag_size_pt}[level])
        r.font.color.rgb = RGBColor(0, 0, 0)
        if level == 4:
            r.bold = True

    def _setup_styles(self) -> None:
        normal = self.doc.styles["Normal"]
        normal.font.name = self.p.body_font
        normal.font.size = Pt(self.p.unread_size_pt)


def _paragraphs(body: str, spans: list[Span]):
    """Split the body on blank lines, carrying each paragraph's spans with it."""
    out = []
    offset = 0
    for para in body.split("\n\n"):
        start, end = offset, offset + len(para)
        local = [s for s in spans if s.start < end and s.end > start]
        out.append((para, local, start))
        offset = end + 2
    return out


def _segment(text: str, spans: list[Span], offset: int) -> list[tuple[str, Span | None]]:
    """Slice one paragraph into (text, span-or-None) runs, covering every char.

    Spans are absolute offsets into the whole body; `offset` maps them local.
    Spans that straddle a paragraph break are clipped, not dropped.
    """
    ordered = sorted(spans, key=lambda s: s.start)
    out: list[tuple[str, Span | None]] = []
    cursor = 0
    for s in ordered:
        start = max(0, s.start - offset)
        end = min(len(text), s.end - offset)
        if end <= cursor:
            continue
        if start > cursor:
            out.append((text[cursor:start], None))
        out.append((text[max(start, cursor) : end], s))
        cursor = end
    if cursor < len(text):
        out.append((text[cursor:], None))
    return out
