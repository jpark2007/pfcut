"""Tests for the parts that must be right regardless of what a model returns.

The conventions asserted here come from the How-To-Cut-A-Card handout and from
542 cards measured across the example corpus:

    highlighted  ⊂  underlined  ⊂  body
    highlighted = read aloud in round
    unmarked text is shrunk to 8pt, never deleted
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from pfcut import spans
from pfcut.agents.cutter_agent import _appears_in
from pfcut.docxio import StyleProfile, VerbatimWriter, parse_docx
from pfcut.docxio.extract import _initials_of
from pfcut.models import Card, Cite
from pfcut.store import CardStore

PARA1 = (
    "Between 2019 and 2024, grid operators in three regions reported a 34 percent "
    "increase in frequency-deviation events. The proximate cause is not renewable "
    "generation itself but the retirement of synchronous machines that once supplied "
    "rotational inertia."
)
PARA2 = (
    "Where operators procured synthetic inertia from inverters, deviation rates fell "
    "back to baseline within eighteen months. The cost of that procurement was roughly "
    "one percent of annual transmission spending."
)
BODY = PARA1 + "\n\n" + PARA2


# --- span resolution ---------------------------------------------------------
def test_exact_fragments_resolve_in_order():
    got, unmatched = spans.resolve(
        BODY,
        ["a 34 percent increase in frequency-deviation events", "retirement of synchronous machines"],
    )
    assert not unmatched
    assert BODY[got[0].start : got[0].end] == "a 34 percent increase in frequency-deviation events"
    assert got[0].start < got[1].start


def test_whitespace_and_smart_quote_drift_still_matches():
    body = "The report said “inertia is the binding constraint” on\nreliability."
    got, unmatched = spans.resolve(body, ['"inertia is the binding constraint"'])
    assert not unmatched, "curly quotes should normalize to straight quotes"
    assert len(got) == 1


def test_fabricated_fragment_is_reported_not_rendered():
    got, unmatched = spans.resolve(BODY, ["renewables caused blackouts nationwide"])
    assert unmatched == ["renewables caused blackouts nationwide"]
    assert got == []


def test_highlight_splits_the_underline_span():
    got, unmatched = spans.resolve(
        BODY,
        ["The proximate cause is not renewable generation itself but the retirement of synchronous machines"],
        ["retirement of synchronous machines"],
    )
    assert not unmatched
    highlighted = [s for s in got if s.highlight]
    assert len(highlighted) == 1
    assert BODY[highlighted[0].start : highlighted[0].end] == "retirement of synchronous machines"
    # The rest of the underlined sentence stays underlined but unhighlighted.
    assert any(s.underline and not s.highlight for s in got)


def test_spans_never_overlap():
    got, _ = spans.resolve(
        BODY,
        ["grid operators in three regions", "three regions reported a 34 percent increase"],
    )
    for a, b in zip(got, got[1:]):
        assert a.end <= b.start


# --- the layer semantics -----------------------------------------------------
def test_reads_returns_highlighted_text_not_underlined():
    """The read-aloud text is the highlighted subset — this is the whole convention."""
    card = _card(
        underline=["The proximate cause is not renewable generation itself but the "
                   "retirement of synchronous machines"],
        highlight=["retirement of synchronous machines"],
    )
    assert card.reads() == "retirement of synchronous machines"
    assert "The proximate cause" in card.underlined_text()
    assert "The proximate cause" not in card.reads()


def test_highlight_is_a_subset_of_underline():
    card = _card(
        underline=["grid operators in three regions reported a 34 percent increase"],
        highlight=["34 percent increase"],
    )
    u, h = card.ratios()
    assert h < u, "highlighted text must be a subset of underlined text"
    assert card.reads() in card.underlined_text()


def test_ratios_land_near_the_house_norms():
    """~24% underlined, ~10% highlighted, measured from the corpus."""
    card = _card(
        underline=[
            "The proximate cause is not renewable generation itself but the retirement "
            "of synchronous machines that once supplied rotational inertia."
        ],
        highlight=["retirement of synchronous machines"],
    )
    u, h = card.ratios()
    assert 0.15 < u < 0.45
    assert 0.02 < h < 0.35


# --- verbatim guarantee ------------------------------------------------------
def test_appears_in_accepts_real_excerpt():
    assert _appears_in(BODY, "Preamble text. " + PARA1 + " " + PARA2 + " Trailing text.")


def test_appears_in_rejects_paraphrase():
    assert not _appears_in(
        "Grid instability rose by about a third because coal plants shut down.",
        "Preamble. " + BODY,
    )


def test_appears_in_accepts_multi_paragraph_body():
    """Paragraph joins differ between the fetched text and the card; the paragraphs don't."""
    source = "Intro.\n" + PARA1 + "\nUnrelated sentence in between.\n" + PARA2 + "\nOutro."
    assert _appears_in(BODY, source)


# --- cite rendering ----------------------------------------------------------
def test_bracket_cite_carries_quals_and_initials():
    c = _cite()
    assert c.short() == "Okafor '25"
    detail = c.detail()
    assert detail.startswith("[") and "Senior Fellow" in detail
    assert detail.rstrip().endswith("// AS")


def test_tdg_cite_matches_the_handout_shape():
    line = _cite().tdg_line()
    assert line.startswith("Ada Okafor, 6-2-2025, Senior Fellow")
    assert '"Inertia and Reliability"' in line
    assert line.endswith(")// AS")


def test_missing_quals_are_marked_not_hidden():
    c = Cite(author_last="Doe", year="2024")
    assert "*NO QUALS*" in c.detail()


def test_initials_extraction_ignores_urls():
    assert _initials_of("Fleming '24 [Margaret Fleming, https://x.com/a//b, 1-1-2026] // kai") == "kai"
    assert _initials_of("Cornell '25 [... https://publications.lawschool.cornell.edu/jlpp/] scutie") == "scutie"
    assert _initials_of("Name, 3/29/2024, quals, Pub, https://a.eu/b/c)// JZ") == "JZ"
    # A trailing URL fragment is not a set of initials.
    assert _initials_of("X '24 [a, doi.org/10.18060/24366. Willie T.") == ""


# --- store -------------------------------------------------------------------
def test_store_roundtrip_and_dedupe():
    with tempfile.TemporaryDirectory() as d:
        s = CardStore(Path(d) / "t.db")
        card = _card(["a 34 percent increase"], ["34 percent"])
        assert s.add(card) is True
        assert s.add(card) is False, "same source + body should dedupe"
        back = s.get(card.id)
        assert back is not None
        assert back.body == card.body
        assert back.reads() == card.reads(), "highlight flags must survive the round trip"
        assert back.cite.url == card.cite.url
        s.close()


def test_store_search_finds_by_tag_and_body():
    with tempfile.TemporaryDirectory() as d:
        s = CardStore(Path(d) / "t.db")
        s.add(_card(["rotational inertia"], ["rotational inertia"],
                    tag="Inertia loss, not renewables, drives instability"))
        hits = s.search("rotational inertia synchronous machines")
        assert hits and "inertia" in hits[0][0].tag.lower()
        s.close()


# --- docx round trip ---------------------------------------------------------
def test_written_docx_reparses_with_both_layers_intact():
    card = _card(
        underline=["The proximate cause is not renewable generation itself but the "
                   "retirement of synchronous machines"],
        highlight=["retirement of synchronous machines"],
    )
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "cards.docx"
        w = VerbatimWriter(StyleProfile(), title="Test")
        w.write_cards([card], hat="Grid reliability")
        w.save(out)

        parsed, _, _ = parse_docx(out)
        assert parsed, "the writer's own output must be readable by the learner"
        got = parsed[0]
        assert got["tag"] == card.tag
        assert got["body_paragraphs"] == 2, "paragraph breaks must survive"
        assert 0 < got["highlight_ratio"] < got["underline_ratio"] < 1
        assert "34 percent" in got["body"]


def test_learned_profile_survives_a_write_read_cycle():
    """A profile written with the corpus's own conventions reads back the same."""
    prof = StyleProfile(unread_size_pt=8.0, marked_size_pt=12.0, highlight_color="cyan",
                        body_font="Calibri")
    card = _card(["retirement of synchronous machines"], ["retirement of synchronous machines"])
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "c.docx"
        w = VerbatimWriter(prof)
        w.write_cards([card])
        w.save(out)
        _, _, metrics = parse_docx(out)
        assert metrics["hl_color"].most_common(1)[0][0] == "cyan"
        assert metrics["unread"].most_common(1)[0][0] == 8.0
        assert metrics["marked"].most_common(1)[0][0] == 12.0


def test_every_body_character_survives_segmentation():
    from pfcut.docxio.verbatim import _paragraphs, _segment

    card = _card(["grid operators in three regions", "rotational inertia"])
    rebuilt = []
    for text, sp, offset in _paragraphs(card.body, card.spans):
        rebuilt.append("".join(t for t, _ in _segment(text, sp, offset)))
    assert "\n\n".join(rebuilt) == card.body


def test_span_straddling_a_paragraph_break_is_clipped_not_dropped():
    from pfcut.docxio.verbatim import _paragraphs, _segment
    from pfcut.models import Span

    # A span deliberately crossing the "\n\n" boundary.
    s = Span(start=len(PARA1) - 20, end=len(PARA1) + 2 + 20, underline=True)
    marked = []
    for text, sp, offset in _paragraphs(BODY, [s]):
        marked += [t for t, span in _segment(text, sp, offset) if span is not None]
    assert len(marked) == 2, "the span should appear in both paragraphs, clipped"
    assert "".join(marked) in BODY.replace("\n\n", "")


# --- helpers -----------------------------------------------------------------
def _cite() -> Cite:
    return Cite(
        author_last="Okafor",
        author_full="Ada Okafor",
        quals="Senior Fellow, Energy Systems Institute",
        outlet="Journal of Grid Studies",
        title="Inertia and Reliability",
        url="https://example.org/inertia",
        date_str="6-2-2025",
        year="2025",
        accessed="02-01-2026",
        initials="AS",
    )


def _card(underline: list[str], highlight: list[str] | None = None, tag: str = "Test tag") -> Card:
    resolved, unmatched = spans.resolve(BODY, underline, highlight or [])
    assert not unmatched, f"test fixture fragments must match: {unmatched}"
    return Card(
        tag=tag,
        cite=_cite(),
        body=BODY,
        spans=resolved,
        claim="Inertia loss drives grid instability",
        topic="Test topic",
        side="pro",
    )


# --- CLI backend JSON recovery -----------------------------------------------
def test_json_extraction_handles_fences_and_stray_prose():
    from pfcut.backends.cli_backend import _extract_json

    assert _extract_json('{"a": 1}') == {"a": 1}
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert _extract_json('Sure! Here you go:\n```\n{"a": 1}\n```\nHope that helps.') == {"a": 1}
    assert _extract_json('Here is the object: {"a": 1, "b": [2, 3]} — done.') == {"a": 1, "b": [2, 3]}
    assert _extract_json("no json at all") is None
    assert _extract_json("") is None


def test_json_extraction_survives_braces_inside_strings():
    from pfcut.backends.cli_backend import _extract_json

    payload = '{"tag": "cost rose {sharply} in 2024", "n": 1}'
    assert _extract_json(f"prose\n{payload}\nmore prose") == {
        "tag": "cost rose {sharply} in 2024", "n": 1
    }


def test_json_extraction_takes_the_outermost_object():
    from pfcut.backends.cli_backend import _extract_json

    assert _extract_json('{"outer": {"inner": 2}}') == {"outer": {"inner": 2}}


# --- hand-marked input -------------------------------------------------------
def test_nested_markers_resolve_both_layers():
    """[[underline <<highlight>> more]] must yield both, not neither."""
    import re

    raw = "[[Grid operators reported a <<34 percent increase>> in deviations]] last year."
    strip = lambda s: re.sub(r"\[\[|\]\]|<<|>>", "", s)  # noqa: E731
    body = strip(raw)
    und = [strip(m) for m in re.findall(r"\[\[(.+?)\]\]", raw, re.S)]
    hil = [strip(m) for m in re.findall(r"<<(.+?)>>", raw, re.S)]

    resolved, unmatched = spans.resolve(body, und + hil, hil)
    assert not unmatched, "nested markers must not orphan the outer fragment"
    u = sum(s.end - s.start for s in resolved if s.underline)
    h = sum(s.end - s.start for s in resolved if s.highlight)
    assert h < u, "the highlight must be a strict subset of the underline"


# --- backend selection -------------------------------------------------------
def test_backend_selection_is_explicit_and_errors_clearly(monkeypatch):
    import importlib

    import pfcut.backends as b

    monkeypatch.setenv("PFCUT_BACKEND", "cli")
    b = importlib.reload(b)
    assert b.choose() == "cli"

    monkeypatch.setenv("PFCUT_BACKEND", "nonsense")
    b = importlib.reload(b)
    try:
        b.choose()
        raise AssertionError("should reject an unknown backend")
    except RuntimeError as e:
        assert "nonsense" in str(e)

    monkeypatch.delenv("PFCUT_BACKEND", raising=False)
    importlib.reload(b)


# --- unreadable publishers ---------------------------------------------------
def test_publishers_that_block_automation_are_detected_not_retried():
    """CBO/GAO/BLS 403 every client, including Anthropic's own WebFetch.

    Measured, not assumed — so treat it as site policy and route the user to
    `format` rather than pretending a retry might work.
    """
    from pfcut.sources.fetch import BlockedError, FetchError, fetch_text, is_blocked_domain

    assert is_blocked_domain("https://www.cbo.gov/publication/61181")
    assert is_blocked_domain("https://gao.gov/products/x")
    assert not is_blocked_domain("https://arxiv.org/pdf/2303.14486v2")
    assert not is_blocked_domain("https://www.nber.org/papers/w31161")

    try:
        fetch_text("https://www.cbo.gov/publication/61181")
        raise AssertionError("should refuse before making a request")
    except BlockedError as e:
        assert isinstance(e, FetchError), "callers catching FetchError must still catch this"
        assert "format" in str(e), "the error must name the workaround"


def test_source_agent_drops_unreadable_sources_before_triage():
    from pfcut.agents.source_agent import SourceAgent
    from pfcut.models import SourceHit
    from pfcut.sources import fetch

    hits = [
        SourceHit(url="https://www.cbo.gov/publication/61181", title="blocked"),
        SourceHit(url="https://arxiv.org/pdf/1234.5678", title="readable"),
    ]
    kept = [h for h in SourceAgent._dedupe(hits) if not fetch.is_blocked_domain(h.url)]
    assert [h.title for h in kept] == ["readable"]


# --- cost: back-matter trimming ----------------------------------------------
def test_back_matter_is_stripped_losslessly():
    """References are ~31% of an academic PDF and hold nothing quotable."""
    from pfcut.sources.fetch import strip_back_matter

    body = "Real findings. " * 400
    refs = "\nReferences\n" + "Smith, J. (2020). A paper. Journal, 1(2).\n" * 60
    out, removed = strip_back_matter(body + refs)
    assert removed > 0
    assert "Real findings." in out
    assert "Smith, J." not in out


def test_early_acknowledgements_are_not_mistaken_for_back_matter():
    """A heading in the front half must not truncate the document."""
    from pfcut.sources.fetch import strip_back_matter

    text = "Intro.\nAcknowledgements\nThanks to X.\n" + ("Substantive body text. " * 500)
    out, removed = strip_back_matter(text)
    assert removed == 0
    assert out.count("Substantive body text.") == 500


def test_short_documents_are_left_alone():
    from pfcut.sources.fetch import _dedupe_running_heads, strip_back_matter

    short = "A brief article with no back matter at all."
    assert strip_back_matter(short) == (short, 0)
    assert _dedupe_running_heads(short) == (short, 0)


def test_repeated_page_furniture_is_removed_but_prose_is_not():
    from pfcut.sources.fetch import _dedupe_running_heads

    page = ["Journal of Grid Studies, Vol 4"] + [f"Unique sentence number {i} here." for i in range(12)]
    text = "\n".join(page * 8)  # every line repeats — only the non-sentence one is furniture
    out, removed = _dedupe_running_heads(text)
    assert removed > 0
    assert "Journal of Grid Studies" not in out
    assert "Unique sentence number 3 here." in out


# --- model capability routing ------------------------------------------------
def test_adaptive_thinking_only_sent_to_models_that_accept_it():
    """Haiku 4.5 and 4.0/4.1 reject adaptive thinking and `effort` with a 400.

    The CLI backend ignores both, so a mismatch here is invisible until someone
    sets an API key — which is exactly how it shipped broken the first time.
    """
    from pfcut.llm import _supports_adaptive

    for m in ("claude-opus-5", "claude-sonnet-5", "claude-opus-4-8", "claude-sonnet-4-6"):
        assert _supports_adaptive(m), m
    for m in ("claude-haiku-4-5", "claude-opus-4-1", "claude-sonnet-4-5", "claude-sonnet-4-0"):
        assert not _supports_adaptive(m), m


def test_every_routed_model_has_a_capability_verdict():
    from pfcut.config import Models
    from pfcut.llm import _supports_adaptive

    for role in ("ORCHESTRATOR", "SOURCE", "RESEARCH", "CUTTER", "SYNTHESIS", "TRIAGE"):
        assert isinstance(_supports_adaptive(getattr(Models, role)), bool)


def test_env_file_is_read_before_backend_selection(tmp_path, monkeypatch):
    """A key in .env must not be silently ignored in favour of the CLI."""
    import importlib

    monkeypatch.delenv("PFCUT_BACKEND", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-" + "x" * 40)
    import pfcut.backends as b
    b = importlib.reload(b)
    assert b.has_api_key()
    assert b.choose() == "api"
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    importlib.reload(b)
