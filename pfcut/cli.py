"""Command line interface.

    pfcut learn                       # learn your formatting from examples/*.docx
    pfcut cut  "<claim>"              # research + cut cards for one claim
    pfcut card <url> --claim "..."    # cut a card from one specific source
    pfcut case "<resolution>" --side pro
    pfcut search "<query>"            # search the card library
    pfcut lib                         # library stats
    pfcut export --topic "..."        # dump library cards to .docx
    pfcut doctor                      # which backend will be used
    pfcut format marked.txt --tag ... # format a card you marked yourself (no model)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from .config import OUTPUT_DIR, STYLE_PROFILE_PATH
from .docxio import StyleProfile, VerbatimWriter, build_profile
from .models import Card, Cite, Side
from .store import CardStore

app = typer.Typer(add_completion=False, help="Agentic card cutting for Public Forum.")
con = Console()


@app.command()
def learn(
    examples: Path = typer.Option(None, help="Directory of your .docx card files"),
):
    """Learn tag/underline/formatting conventions from your own cut cards."""
    from .config import EXAMPLES_DIR

    d = examples or EXAMPLES_DIR
    con.print(f"Reading example cards from [bold]{d}[/bold] ...")
    prof = build_profile(d)
    prof.save()

    t = Table(title="Learned style profile", show_header=False)
    t.add_row("Files scanned", f"{len(prof.sampled_files)}")
    t.add_row("Cards found", str(prof.sampled_cards))
    t.add_row("Font", prof.body_font)
    t.add_row("Unread text", f"{prof.unread_size_pt}pt")
    t.add_row("Underlined / highlighted", f"{prof.marked_size_pt}pt")
    t.add_row("Highlight color", prof.highlight_color)
    t.add_row("Cite format", prof.cite_format)
    t.add_row("Initials", prof.initials or "[dim](none found)[/dim]")
    t.add_row("Median tag length", f"{prof.mean_tag_words:.0f} words")
    t.add_row("Median card length", f"{prof.mean_body_words:.0f} words "
                                    f"({prof.mean_body_paragraphs:.0f} paragraphs)")
    t.add_row("Underlined", f"{prof.mean_underline_ratio:.0%} of body")
    t.add_row("Highlighted (read aloud)", f"{prof.mean_highlight_ratio:.0%} of body")
    t.add_row("Few-shot examples kept", str(len(prof.examples)))
    con.print(t)
    con.print(f"\nSaved to [dim]{STYLE_PROFILE_PATH}[/dim]. Every cut from now on matches this.")


@app.command()
def cut(
    claim: str = typer.Argument(..., help="The claim you need evidence for"),
    topic: str = typer.Option("", help="Resolution / topic for context and filing"),
    side: str = typer.Option("neutral", help="pro | con | neutral"),
    n: int = typer.Option(3, help="How many cards you want"),
    since: Optional[int] = typer.Option(None, help="Only sources from this year onward"),
    no_reuse: bool = typer.Option(False, help="Ignore the library, cut everything fresh"),
    out: Optional[Path] = typer.Option(None, help="Write a .docx here"),
):
    """Research a claim and cut cards for it."""
    from .agents import Orchestrator

    orch = Orchestrator()
    cards = orch.cards_for_claim(
        claim, topic=topic, side=side, want=n, allow_reuse=not no_reuse, min_year=since
    )
    if not cards:
        con.print("[red]No cards produced.[/red] Try a narrower claim or --since an earlier year.")
        raise typer.Exit(1)

    _print_cards(cards)
    path = out or OUTPUT_DIR / f"{_slug(claim)}.docx"
    w = VerbatimWriter(orch.profile, title=topic or claim)
    w.write_cards(cards, hat=claim)
    con.print(f"\n[green]Wrote[/green] {w.save(path)}")


@app.command()
def card(
    url: str = typer.Argument(..., help="Source URL to cut from"),
    claim: str = typer.Option(..., help="The claim the card must prove"),
    topic: str = typer.Option(""),
    side: str = typer.Option("neutral"),
    out: Optional[Path] = typer.Option(None),
):
    """Cut a card from one specific source you already found."""
    from .agents import Orchestrator
    from .models import SourceHit
    from .sources import whitelist

    orch = Orchestrator()
    hit = SourceHit(url=url, tier=whitelist.tier_of(url))
    got = orch.research.read(hit, claim, topic=topic)
    if not got:
        con.print("[red]Source could not be read, or does not support the claim.[/red]")
        raise typer.Exit(1)
    read, text, cite = got

    cards = []
    for p in read.passages:
        c = orch.cutter.cut(passage=p.text, claim=claim, cite=cite, source_text=text,
                            topic=topic, side=side, source_tier=hit.tier, warrant_hint=p.warrant)
        if c:
            cards.append(c)
    if not cards:
        con.print("[red]No card survived the verbatim and power-tag checks.[/red]")
        raise typer.Exit(1)

    orch.store.add_all(cards)
    _print_cards(cards)
    w = VerbatimWriter(orch.profile)
    w.write_cards(cards, hat=claim)
    con.print(f"\n[green]Wrote[/green] {w.save(out or OUTPUT_DIR / f'{_slug(claim)}.docx')}")


@app.command()
def case(
    topic: str = typer.Argument(..., help="The resolution"),
    side: str = typer.Option(..., help="pro | con"),
    contentions: int = typer.Option(2),
    cards_per_claim: int = typer.Option(2),
    since: Optional[int] = typer.Option(None),
    out: Optional[Path] = typer.Option(None),
):
    """Plan, research, cut, and assemble a full case."""
    from .agents import Orchestrator

    orch = Orchestrator()
    built, plan = orch.build_case(
        topic, side, contentions=contentions, cards_per_claim=cards_per_claim, min_year=since
    )

    con.print(f"\n[bold]Framework:[/bold] {built.framework}")
    for i, c in enumerate(built.contentions, 1):
        con.print(f"\n[bold cyan]Contention {i} — {c.title}[/bold cyan] ({len(c.card_ids)} cards)")
        for label, txt in (("U", c.uniqueness), ("L", c.link), ("IL", c.internal_link), ("!", c.impact)):
            if txt:
                con.print(f"  [dim]{label}[/dim] {txt}")
    if built.notes:
        con.print(f"\n[yellow]{built.notes}[/yellow]")

    path = out or OUTPUT_DIR / f"{_slug(topic)}-{side}.docx"
    w = VerbatimWriter(orch.profile)
    w.write_case(built)
    con.print(f"\n[green]Wrote[/green] {w.save(path)}")
    (path.with_suffix(".json")).write_text(built.model_dump_json(indent=2))


@app.command()
def doctor():
    """Show how pfcut will reach a model, and what works without one."""
    from . import backends

    t = Table(title="Backends", show_header=True)
    t.add_column("option")
    t.add_column("available")
    t.add_column("notes")
    t.add_row("Anthropic API", "yes" if backends.has_api_key() else "[dim]no key[/dim]",
              "ANTHROPIC_API_KEY / ant auth login · server-enforced JSON schemas")
    t.add_row("claude CLI", "yes" if backends.has_cli() else "[dim]not installed[/dim]",
              "your Claude Code subscription · no API key")
    con.print(t)
    try:
        con.print(f"\n[green]Active:[/green] {backends.describe()}")
        con.print("[dim]Override with PFCUT_BACKEND=api|cli[/dim]")
    except RuntimeError as e:
        con.print(f"\n[red]{e}[/red]")

    con.print("\n[bold]These need no model at all:[/bold]")
    for cmd, what in (
        ("learn", "measure your formatting and cutting conventions from examples/"),
        ("format", "build a card from text you marked up yourself"),
        ("search / lib / export", "query and export the card library"),
    ):
        con.print(f"  [cyan]{cmd:22}[/cyan] {what}")


@app.command()
def format(
    marked: Path = typer.Argument(..., help="Text file marked with [[underline]] and <<highlight>>"),
    tag: str = typer.Option(..., help="The card's tag"),
    url: str = typer.Option("", help="Source URL — also used to verify the text is verbatim"),
    author: str = typer.Option("", help="Author surname"),
    year: str = typer.Option(""),
    quals: str = typer.Option(""),
    outlet: str = typer.Option(""),
    title: str = typer.Option(""),
    date: str = typer.Option("", help="As printed, e.g. 3-14-2025"),
    topic: str = typer.Option(""),
    side: str = typer.Option("neutral"),
    no_verify: bool = typer.Option(False, help="Skip checking the text against the live source"),
    out: Optional[Path] = typer.Option(None),
):
    """Format a card you marked up yourself. Zero model calls.

    Write the body to a text file, wrapping underlined text in [[double brackets]]
    and read-aloud text in <<angle brackets>> — the same markers `learn` uses when
    it reads your files. This does the Verbatim formatting and the verbatim check.
    """
    import re

    from . import spans
    from .agents.cutter_agent import _appears_in

    raw = marked.read_text()
    strip = lambda s: re.sub(r"\[\[|\]\]|<<|>>", "", s)  # noqa: E731
    body = strip(raw).strip()
    # Highlights nest inside underlines, so each fragment must have the *other*
    # marker type stripped out before it can be located in the clean body.
    und = [strip(m) for m in re.findall(r"\[\[(.+?)\]\]", raw, re.S)]
    hil = [strip(m) for m in re.findall(r"<<(.+?)>>", raw, re.S)]
    if not hil:
        con.print("[red]Nothing marked <<...>> — there would be nothing to read in round.[/red]")
        raise typer.Exit(1)

    if url and not no_verify:
        from .sources.fetch import FetchError, fetch_text

        try:
            if _appears_in(body, fetch_text(url)):
                con.print("[green]✓ verbatim check passed[/green] — text found in the live source")
            else:
                con.print("[yellow]! verbatim check FAILED[/yellow] — this text was not found at "
                          "that URL. Check for edits, or pass --no-verify if the page changed.")
        except FetchError as e:
            con.print(f"[dim]! could not verify ({e})[/dim]")

    resolved, unmatched = spans.resolve(body, und + hil, hil)
    if unmatched:
        con.print(f"[yellow]! {len(unmatched)} fragment(s) could not be located; dropped[/yellow]")

    prof = StyleProfile.load()
    card = Card(
        tag=tag, body=body, spans=resolved, topic=topic, side=side,
        cite=Cite(author_last=author or "Anon", quals=quals, outlet=outlet, title=title,
                  url=url, date_str=date, year=year, initials=prof.initials),
    )
    CardStore().add(card)
    _print_cards([card])
    w = VerbatimWriter(prof)
    w.write_cards([card], hat=tag)
    con.print(f"\n[green]Wrote[/green] {w.save(out or OUTPUT_DIR / f'{_slug(tag)}.docx')}")


@app.command()
def search(
    query: str = typer.Argument(...),
    topic: str = typer.Option(""),
    side: str = typer.Option(""),
    limit: int = typer.Option(15),
):
    """Search the card library."""
    store = CardStore()
    results = store.search(query, topic=topic or None, side=side or None, limit=limit)
    if not results:
        con.print("[dim]No matches.[/dim]")
        return
    t = Table(title=f"{len(results)} match(es)")
    t.add_column("score", width=6)
    t.add_column("cite", width=18)
    t.add_column("tag")
    for c, s in results:
        t.add_row(f"{s:.2f}", c.cite.short(), c.tag[:90])
    con.print(t)


@app.command()
def lib():
    """Library statistics."""
    store = CardStore()
    con.print(f"[bold]{store.count()}[/bold] cards in the library.\n")
    t = Table("topic", "cards")
    for topic, n in store.topics():
        t.add_row(topic, str(n))
    con.print(t)


@app.command()
def export(
    topic: str = typer.Option("", help="Export a topic's cards"),
    query: str = typer.Option("", help="Or export search results"),
    side: str = typer.Option(""),
    out: Optional[Path] = typer.Option(None),
):
    """Dump library cards into a Verbatim .docx."""
    store = CardStore()
    if query:
        cards = [c for c, _ in store.search(query, topic=topic or None, side=side or None, limit=200)]
        label = query
    else:
        cards = store.by_topic(topic, side or None)
        label = topic
    if not cards:
        con.print("[dim]Nothing to export.[/dim]")
        raise typer.Exit(1)
    w = VerbatimWriter(StyleProfile.load(), title=label)
    w.write_cards(cards)
    con.print(f"[green]Wrote {len(cards)} cards →[/green] {w.save(out or OUTPUT_DIR / f'{_slug(label)}.docx')}")


def _print_cards(cards) -> None:
    for c in cards:
        u, h = c.ratios()
        con.print(f"\n[bold]{c.tag}[/bold]")
        con.print(f"[cyan]{c.cite.short()}[/cyan] [dim]{c.cite.detail()[:160]}[/dim]")
        con.print(f"[dim]reads aloud:[/dim] {c.reads()[:400]}")
        con.print(
            f"[dim]{c.word_count()} words · {u:.0%} underlined · {h:.0%} highlighted · "
            f"strength {c.strength:.2f} · tier {c.source_tier}[/dim]"
        )
        if c.unmatched_fragments:
            con.print(f"[yellow]  {len(c.unmatched_fragments)} unmatched fragment(s) dropped[/yellow]")


def _slug(s: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in " -_" else "" for ch in s).strip()
    return "-".join(keep.split())[:60].lower() or "cards"


if __name__ == "__main__":
    app()
