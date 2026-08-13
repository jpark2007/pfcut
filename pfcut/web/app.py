"""Local web UI for pfcut.

Runs on your machine, talks to the same agents the CLI does. The reason it exists
is the card preview: percentages don't tell you whether a card reads right, but
seeing the highlighting rendered does.

    python -m pfcut.web
"""
from __future__ import annotations

import io
import json
import queue
import threading
import traceback
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel

from ..config import OUTPUT_DIR
from ..docxio import StyleProfile, VerbatimWriter
from ..models import Card, Cite
from ..store import CardStore

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="pfcut")

_jobs: dict[str, "Job"] = {}


# --- job plumbing ------------------------------------------------------------
class Job:
    """A long-running pipeline run, with its stdout streamed to the browser."""

    def __init__(self, kind: str):
        self.id = uuid.uuid4().hex[:12]
        self.kind = kind
        self.q: queue.Queue[dict[str, Any]] = queue.Queue()
        self.done = False
        self.result: dict[str, Any] | None = None

    def emit(self, kind: str, **data) -> None:
        self.q.put({"type": kind, **data})

    def run(self, fn) -> None:
        def target():
            stream = _LineStream(self.emit)
            try:
                with redirect_stdout(stream), redirect_stderr(stream):
                    self.result = fn()
                self.emit("done", result=self.result)
            except Exception as e:
                self.emit("log", line=f"!! {type(e).__name__}: {e}")
                for ln in traceback.format_exc().splitlines()[-6:]:
                    self.emit("log", line=ln)
                self.emit("done", result={"error": str(e)})
            finally:
                self.done = True

        threading.Thread(target=target, daemon=True).start()


class _LineStream(io.TextIOBase):
    """Turns agent print() calls into SSE log events, one per line."""

    def __init__(self, emit):
        self.emit = emit
        self.buf = ""

    def write(self, s: str) -> int:
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self.emit("log", line=line.rstrip())
        return len(s)

    def flush(self) -> None:
        if self.buf.strip():
            self.emit("log", line=self.buf.rstrip())
            self.buf = ""


def card_json(c: Card) -> dict[str, Any]:
    """A card in the shape the browser renders — body plus marked segments."""
    from ..docxio.verbatim import _paragraphs, _segment

    paras = []
    for text, spans, offset in _paragraphs(c.body, c.spans):
        paras.append(
            [
                {"text": t, "u": bool(s and s.underline), "h": bool(s and s.highlight)}
                for t, s in _segment(text, spans, offset)
                if t
            ]
        )
    u, h = c.ratios()
    return {
        "id": c.id,
        "tag": c.tag,
        "shortCite": c.cite.short(),
        "detail": c.cite.detail(),
        "url": c.cite.url,
        "paragraphs": paras,
        "reads": c.reads(),
        "words": c.word_count(),
        "underlineRatio": round(u, 3),
        "highlightRatio": round(h, 3),
        "strength": c.strength,
        "tier": c.source_tier,
        "topic": c.topic,
        "side": c.side,
        "unmatched": c.unmatched_fragments,
    }


# --- request models ----------------------------------------------------------
class CutReq(BaseModel):
    claim: str
    topic: str = ""
    side: str = "neutral"
    n: int = 3
    since: int | None = None
    reuse: bool = True


class CardReq(BaseModel):
    url: str
    claim: str
    topic: str = ""
    side: str = "neutral"


class FormatReq(BaseModel):
    marked: str
    tag: str
    url: str = ""
    author: str = ""
    year: str = ""
    quals: str = ""
    outlet: str = ""
    title: str = ""
    date: str = ""
    topic: str = ""
    side: str = "neutral"
    verify: bool = True


class CaseReq(BaseModel):
    topic: str
    side: str
    contentions: int = 2
    cards_per_claim: int = 2
    since: int | None = None


# --- routes ------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return (STATIC / "index.html").read_text()


@app.get("/api/status")
def status() -> dict:
    from .. import backends

    p = StyleProfile.load()
    try:
        backend, backend_err = backends.choose(), None
    except RuntimeError as e:
        backend, backend_err = None, str(e)
    store = CardStore()
    out = {
        "backend": backend,
        "backendError": backend_err,
        "hasApiKey": backends.has_api_key(),
        "hasCli": backends.has_cli(),
        "profile": {
            "cards": p.sampled_cards,
            "files": len(p.sampled_files),
            "examples": len(p.examples),
            "font": p.body_font,
            "unreadPt": p.unread_size_pt,
            "markedPt": p.marked_size_pt,
            "color": p.highlight_color,
            "initials": p.initials,
            "tagWords": p.mean_tag_words,
            "bodyWords": p.mean_body_words,
            "underline": p.mean_underline_ratio,
            "highlight": p.mean_highlight_ratio,
        },
        "library": store.count(),
        "topics": store.topics()[:12],
    }
    store.close()
    return out


@app.get("/api/cards")
def cards(q: str = "", topic: str = "", side: str = "", limit: int = 30) -> dict:
    store = CardStore()
    if q:
        found = [c for c, _ in store.search(q, topic=topic or None, side=side or None, limit=limit)]
    elif topic:
        found = store.by_topic(topic, side or None)[:limit]
    else:
        found = [c for c, _ in store.search("the", limit=limit)] or []
    store.close()
    return {"cards": [card_json(c) for c in found]}


@app.post("/api/cut")
def start_cut(req: CutReq) -> dict:
    from ..agents import Orchestrator

    def work():
        orch = Orchestrator()
        got = orch.cards_for_claim(
            req.claim, topic=req.topic, side=req.side, want=req.n,
            allow_reuse=req.reuse, min_year=req.since,
        )
        return _finish(got, orch.profile, req.claim, req.topic)

    return _launch("cut", work)


@app.post("/api/card")
def start_card(req: CardReq) -> dict:
    from ..agents import Orchestrator
    from ..models import SourceHit
    from ..sources import whitelist

    def work():
        orch = Orchestrator()
        hit = SourceHit(url=req.url, tier=whitelist.tier_of(req.url))
        got = orch.research.read(hit, req.claim, topic=req.topic)
        if not got:
            return {"error": "Source could not be read, or does not support the claim."}
        read, text, cite = got
        made = []
        for p in read.passages:
            c = orch.cutter.cut(passage=p.text, claim=req.claim, cite=cite, source_text=text,
                                topic=req.topic, side=req.side, source_tier=hit.tier,
                                warrant_hint=p.warrant)
            if c:
                made.append(c)
        orch.store.add_all(made)
        return _finish(made, orch.profile, req.claim, req.topic)

    return _launch("card", work)


@app.post("/api/format")
def start_format(req: FormatReq) -> dict:
    """Zero-model path: the user marked the text themselves."""
    import re

    from .. import spans
    from ..agents.cutter_agent import _appears_in

    def work():
        strip = lambda s: re.sub(r"\[\[|\]\]|<<|>>", "", s)  # noqa: E731
        body = strip(req.marked).strip()
        und = [strip(m) for m in re.findall(r"\[\[(.+?)\]\]", req.marked, re.S)]
        hil = [strip(m) for m in re.findall(r"<<(.+?)>>", req.marked, re.S)]
        if not hil:
            return {"error": "Nothing marked <<...>> — there'd be nothing to read in round."}
        if req.url and req.verify:
            from ..sources.fetch import FetchError, fetch_text

            try:
                ok = _appears_in(body, fetch_text(req.url))
                print("✓ verbatim check passed" if ok else
                      "! VERBATIM CHECK FAILED — this text was not found at that URL")
            except FetchError as e:
                print(f"! could not verify: {e}")
        resolved, unmatched = spans.resolve(body, und + hil, hil)
        if unmatched:
            print(f"~ {len(unmatched)} fragment(s) could not be located; dropped")
        prof = StyleProfile.load()
        c = Card(
            tag=req.tag, body=body, spans=resolved, topic=req.topic, side=req.side,
            unmatched_fragments=unmatched,
            cite=Cite(author_last=req.author or "Anon", quals=req.quals, outlet=req.outlet,
                      title=req.title, url=req.url, date_str=req.date, year=req.year,
                      initials=prof.initials),
        )
        CardStore().add(c)
        return _finish([c], prof, req.tag, req.topic)

    return _launch("format", work)


@app.post("/api/case")
def start_case(req: CaseReq) -> dict:
    from ..agents import Orchestrator

    def work():
        orch = Orchestrator()
        built, _plan = orch.build_case(
            req.topic, req.side, contentions=req.contentions,
            cards_per_claim=req.cards_per_claim, min_year=req.since,
        )
        name = _slug(f"{req.topic}-{req.side}") + ".docx"
        w = VerbatimWriter(orch.profile)
        w.write_case(built)
        w.save(OUTPUT_DIR / name)
        return {
            "cards": [card_json(c) for c in built.cards],
            "download": name,
            "case": {
                "framework": built.framework,
                "notes": built.notes,
                "contentions": [
                    {"title": c.title, "uniqueness": c.uniqueness, "link": c.link,
                     "internalLink": c.internal_link, "impact": c.impact,
                     "cardIds": c.card_ids}
                    for c in built.contentions
                ],
            },
        }

    return _launch("case", work)


@app.get("/api/jobs/{job_id}/events")
def events(job_id: str) -> StreamingResponse:
    job = _jobs.get(job_id)
    if not job:
        raise HTTPException(404, "no such job")

    def gen():
        while True:
            try:
                msg = job.q.get(timeout=30)
            except queue.Empty:
                yield ": keepalive\n\n"
                if job.done:
                    return
                continue
            yield f"data: {json.dumps(msg)}\n\n"
            if msg["type"] == "done":
                return

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/download/{name}")
def download(name: str) -> FileResponse:
    path = (OUTPUT_DIR / name).resolve()
    if not path.is_file() or OUTPUT_DIR.resolve() not in path.parents:
        raise HTTPException(404, "not found")
    return FileResponse(path, filename=name,
                        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")


# --- helpers -----------------------------------------------------------------
def _launch(kind: str, fn) -> dict:
    job = Job(kind)
    _jobs[job.id] = job
    job.run(fn)
    return {"jobId": job.id}


def _finish(cards: list[Card], profile: StyleProfile, label: str, topic: str) -> dict:
    if not cards:
        return {"error": "No card survived the verbatim and power-tag checks.", "cards": []}
    name = _slug(label) + ".docx"
    w = VerbatimWriter(profile, title=topic or label)
    w.write_cards(cards, hat=label)
    w.save(OUTPUT_DIR / name)
    return {"cards": [card_json(c) for c in cards], "download": name}


def _slug(s: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in " -_" else "" for ch in s).strip()
    return "-".join(keep.split())[:60].lower() or "cards"
